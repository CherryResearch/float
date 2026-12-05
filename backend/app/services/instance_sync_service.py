from __future__ import annotations

import base64
import copy
import hashlib
import ipaddress
import json
import logging
import math
import socket
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse

import requests
from app import config as app_config
from app.services import rag_provider as rag_provider_module
from app.services.calendar_jobs import merge_external_calendar_update
from app.services.work_run_projection import delete_calendar_event_with_receipts
from app.services.work_run_store import WorkRunStore
from app.utils import blob_store, calendar_store, conversation_store
from app.utils import graph_store as graph_store_module
from app.utils import knowledge_store as knowledge_store_module
from app.utils import memory_store, sync_checkpoint_store, theme_store, user_settings
from app.utils.attachment_media import build_attachment_media_descriptor
from app.utils.attachment_metadata import (
    attachment_metadata_lock,
    delete_attachment_metadata,
    mutate_attachment_metadata,
    read_attachment_metadata,
    sanitize_attachment_source_url,
    write_attachment_metadata,
)
from app.utils.blob_store import BLOBS_DIR, find_asset_path
from app.utils.blob_store import iter_attachment_hashes as iter_stored_attachment_hashes
from app.utils.blob_store import managed_relative_path, resolve_managed_path
from app.utils.deployment_status import deployment_identity_summary
from app.utils.privacy_policy import project_knowledge_record
from app.utils.sync_paths import sync_attachment_relative_path
from app.utils.workspace_registry import (
    resolve_workspace_selection,
    workspace_item_exclusion_reason,
)

logger = logging.getLogger(__name__)


def _is_valid_attachment_hash(value: Any) -> bool:
    raw = str(value or "").strip()
    return (
        len(raw) == 64
        and raw == raw.lower()
        and all(character in "0123456789abcdef" for character in raw)
    )


SYNC_SECTION_LABELS: Dict[str, str] = {
    "conversations": "Conversations",
    "memories": "Memories",
    "knowledge": "Knowledge",
    "graph": "Knowledge graph",
    "attachments": "Attachments",
    "calendar": "Calendar",
    "settings": "Workspace preferences",
}
SYNC_SECTION_ORDER = list(SYNC_SECTION_LABELS.keys())
SYNC_NAMESPACE_TOKEN_SEPARATOR = "__"
SYNC_SOURCE_LINK_SECTIONS = {
    "conversations",
    "memories",
    "knowledge",
    "graph",
    "attachments",
    "calendar",
}
_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_LOCAL_SYNC_HOST_SUFFIXES = (".local", ".test", ".float")
ROOT_ATTACHMENT_PATH_SEGMENTS = {
    "uploads",
    "captured",
    "screenshots",
    "downloaded",
    "workspace",
}
SYNCABLE_USER_SETTING_KEYS = (
    "history",
    "approval_level",
    "theme",
    "visual_theme",
    "push_enabled",
    "calendar_notify_minutes",
    "tool_resolution_notifications",
    "user_timezone",
    "export_default_format",
    "export_default_include_chat",
    "export_default_include_thoughts",
    "export_default_include_tools",
    "system_prompt_base",
    "system_prompt_custom",
    "conversation_folders",
    "tool_display_mode",
    "tool_link_behavior",
    "live_transcript_enabled",
    "live_camera_default_enabled",
    "sync_link_to_source_device",
    "sync_source_namespace",
    "workspace_profiles",
    "active_workspace_id",
    "sync_selected_workspace_ids",
)
_ATTACHMENT_ORIGIN_DIRS = {
    "upload": "uploads",
    "captured": "captured",
    "screenshot": "screenshots",
}
_ATTACHMENT_SYNC_METADATA_SCHEMA_VERSION = 1
# Schema-versioned snapshots make these fields explicit so a newer peer can
# distinguish a deliberate clear from an omitted field in a legacy snapshot.
_ATTACHMENT_SYNC_EXPLICIT_FIELDS = {
    "caption",
    "caption_generated_at",
    "caption_model",
    "caption_status",
    "caption_updated_at",
    "display_name",
    "folder",
    "placeholder_caption",
    "source_url",
    "source_url_recorded_at",
}
_ATTACHMENT_LOCAL_PROTECTED_FIELDS = {
    "caption",
    "caption_generated_at",
    "caption_model",
    "caption_recorded_at",
    "caption_status",
    "caption_updated_at",
    "capture_id",
    "capture_sensitivity",
    "capture_source",
    "clip_embedding_dim",
    "clip_embedding_model",
    "clip_indexed_at",
    "content_type",
    "display_name",
    "embedding_dim",
    "embedding_model",
    "filename",
    "folder",
    "index_status",
    "index_warning",
    "indexed_at",
    "metadata_updated_at",
    "origin",
    "placeholder_caption",
    "relative_path",
    "sensitivity",
    "size",
    "source_path",
    "source_url",
    "source_url_recorded_at",
    "uploaded_at",
}
_SYNC_ATTACHMENT_CONTENT_TYPES = {
    "application/json",
    "application/octet-stream",
    "application/pdf",
    "audio/mpeg",
    "audio/wav",
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/svg+xml",
    "image/webp",
    "text/plain",
    "video/mp4",
    "video/webm",
}


def _now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _safe_float(value: Any) -> float:
    if value in (None, ""):
        return 0.0
    try:
        return float(value)
    except Exception:
        return 0.0


def _coerce_timestamp(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    raw = str(value or "").strip()
    if not raw:
        return 0.0
    try:
        return float(raw)
    except Exception:
        pass
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _json_dumps(value: Any) -> str:
    return json.dumps(
        value if value is not None else {},
        ensure_ascii=False,
        default=memory_store._default_serializer,
    )


def _format_sync_timestamp(value: Any) -> str:
    ts = _safe_float(value)
    if ts <= 0:
        return ""
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
    except Exception:
        return ""


def _format_byte_count(value: Any) -> str:
    try:
        size = int(value or 0)
    except Exception:
        size = 0
    if size <= 0:
        return ""
    units = ["B", "KB", "MB", "GB", "TB"]
    amount = float(size)
    unit_index = 0
    while amount >= 1024.0 and unit_index < len(units) - 1:
        amount /= 1024.0
        unit_index += 1
    if unit_index == 0:
        return f"{int(amount)} {units[unit_index]}"
    return f"{amount:.1f} {units[unit_index]}"


def _load_attachment_meta(content_hash: str) -> Dict[str, Any]:
    if not _is_valid_attachment_hash(content_hash):
        return {}
    try:
        payload = read_attachment_metadata(BLOBS_DIR, content_hash)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_attachment_meta(content_hash: str, metadata: Dict[str, Any]) -> None:
    if not _is_valid_attachment_hash(content_hash):
        raise ValueError("Invalid attachment content_hash")
    write_attachment_metadata(BLOBS_DIR, content_hash, metadata)


def _mutate_attachment_meta(
    content_hash: str,
    mutate: Any,
) -> Dict[str, Any]:
    if not _is_valid_attachment_hash(content_hash):
        raise ValueError("Invalid attachment content_hash")
    return mutate_attachment_metadata(BLOBS_DIR, content_hash, mutate)


def _attachment_metadata_without_source_credentials(
    metadata: Dict[str, Any],
) -> Dict[str, Any]:
    cleaned = dict(metadata or {})
    content_type = str(cleaned.get("content_type") or "").strip().lower()
    if content_type in _SYNC_ATTACHMENT_CONTENT_TYPES:
        cleaned["content_type"] = content_type
    else:
        cleaned.pop("content_type", None)
    # Absolute paths only describe the exporting host. ``relative_path`` is the
    # portable storage locator and is resolved inside the receiving data root.
    cleaned.pop("path", None)
    for field in (
        "relative_path",
        "source_path",
        "source_sync_relative_path",
        "source_sync_original_relative_path",
    ):
        if field not in cleaned:
            continue
        portable_path = _portable_attachment_relative_path(cleaned.get(field))
        if portable_path:
            cleaned[field] = portable_path
        else:
            cleaned.pop(field, None)
    raw_source_url = cleaned.get("source_url")
    try:
        source_url = sanitize_attachment_source_url(raw_source_url)
    except ValueError:
        source_url = ""
    if source_url:
        cleaned["source_url"] = source_url
    else:
        cleaned.pop("source_url", None)
        cleaned.pop("source_url_recorded_at", None)
    return cleaned


def _attachment_metadata_for_snapshot(metadata: Dict[str, Any]) -> Dict[str, Any]:
    cleaned = _attachment_metadata_without_source_credentials(metadata)
    for field in _ATTACHMENT_SYNC_EXPLICIT_FIELDS:
        cleaned.setdefault(field, None)
    return cleaned


def _merge_attachment_metadata_preserving_local(
    local_metadata: Dict[str, Any],
    incoming_metadata: Dict[str, Any],
    *,
    explicit_clears: Iterable[str] = (),
) -> Dict[str, Any]:
    """Merge an attachment record without treating legacy omission as deletion."""

    safe_local = _attachment_metadata_without_source_credentials(local_metadata)
    merged = dict(incoming_metadata)
    protected_fields = set(_ATTACHMENT_LOCAL_PROTECTED_FIELDS)
    protected_fields.update(
        key for key in safe_local if str(key).startswith("source_sync_")
    )
    cleared = {str(key) for key in explicit_clears}
    for key in protected_fields:
        if key not in merged and key not in cleared and key in safe_local:
            merged[key] = safe_local[key]
    for key in cleared:
        merged.pop(key, None)
    return merged


def _resolve_attachment_updated_at(
    metadata: Dict[str, Any],
    *,
    fallback_path: Optional[Path] = None,
) -> float:
    timestamps = [
        _coerce_timestamp(metadata.get(key))
        for key in (
            "metadata_updated_at",
            "caption_updated_at",
            "caption_generated_at",
            "source_url_recorded_at",
            "clip_indexed_at",
            "indexed_at",
            "uploaded_at",
            "updated_at",
        )
    ]
    latest = max(
        (
            timestamp
            for timestamp in timestamps
            if timestamp > 0 and math.isfinite(timestamp)
        ),
        default=0.0,
    )
    if latest > 0:
        return latest
    if fallback_path is not None and fallback_path.exists():
        try:
            return float(fallback_path.stat().st_mtime)
        except Exception:
            pass
    return 0.0


def _iter_attachment_hashes() -> List[str]:
    return sorted(
        hash_value for hash_value in iter_stored_attachment_hashes() if hash_value
    )


def _safe_attachment_filename(value: Any, fallback: str) -> str:
    name = Path(str(value or "").strip()).name
    return name or fallback


def _coerce_relative_files_path(value: str) -> str:
    raw = str(value or "").strip().replace("\\", "/").lstrip("/")
    if not raw:
        return ""
    parts = [
        segment for segment in raw.split("/") if segment and segment not in {".", ".."}
    ]
    return "/".join(parts)


def _portable_attachment_relative_path(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw or Path(raw).is_absolute() or urlparse(raw).scheme:
        return ""
    normalized = raw.replace("\\", "/")
    if normalized.startswith("/"):
        return ""
    parts = [segment for segment in normalized.split("/") if segment]
    if not parts or any(segment in {".", ".."} for segment in parts):
        return ""
    return "/".join(parts)


def _prefix_path(namespace: str, value: str) -> str:
    cleaned = _coerce_relative_files_path(value)
    if not cleaned:
        return namespace
    if cleaned == namespace or cleaned.startswith(f"{namespace}/"):
        return cleaned
    return f"{namespace}/{cleaned}"


def _prefix_token(namespace: str, value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return namespace
    token_prefix = f"{namespace}{SYNC_NAMESPACE_TOKEN_SEPARATOR}"
    if cleaned == namespace or cleaned.startswith(token_prefix):
        return cleaned
    return f"{token_prefix}{cleaned}"


def _namespace_from_prefixed_token(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw or SYNC_NAMESPACE_TOKEN_SEPARATOR not in raw:
        return ""
    namespace, _, _rest = raw.partition(SYNC_NAMESPACE_TOKEN_SEPARATOR)
    return _coerce_relative_files_path(namespace)


def _attachment_path_namespace(value: Any) -> Optional[str]:
    relative_path = _coerce_relative_files_path(value)
    if not relative_path:
        return None
    parts = relative_path.split("/")
    if len(parts) >= 4 and parts[0] == "sync" and parts[2] == "workspace":
        return ""
    namespace, _, _rest = relative_path.partition("/")
    if namespace in ROOT_ATTACHMENT_PATH_SEGMENTS:
        return ""
    return namespace


def _namespace_matches_selection(
    namespace: str,
    *,
    include_root: bool,
    namespaces: List[str],
) -> bool:
    cleaned = _coerce_relative_files_path(namespace)
    if not cleaned:
        return include_root
    return any(
        cleaned == candidate or cleaned.startswith(f"{candidate}/")
        for candidate in namespaces
    )


def _resolve_attachment_target(
    content_hash: str,
    *,
    filename: Optional[str] = None,
) -> Optional[Path]:
    if not _is_valid_attachment_hash(content_hash):
        return None
    metadata = _load_attachment_meta(content_hash)
    rel_candidate = _coerce_relative_files_path(
        str(metadata.get("relative_path") or metadata.get("source_path") or "").strip()
    )
    if rel_candidate:
        target = resolve_managed_path(rel_candidate)
        if target and target.exists() and target.is_file():
            return target
    abs_candidate = str(
        metadata.get("path") or metadata.get("source_path") or ""
    ).strip()
    if abs_candidate:
        target = Path(abs_candidate).expanduser()
        if not target.is_absolute():
            target = resolve_managed_path(abs_candidate)
        else:
            target = target.resolve()
        try:
            target.relative_to(blob_store._resolve_data_files_root().parent)
        except Exception:
            target = None
        if target and target.exists() and target.is_file():
            return target
    target = find_asset_path(content_hash, filename=filename)
    if target is not None and target.exists() and target.is_file():
        return target
    blob_target = BLOBS_DIR / content_hash
    if blob_target.exists() and blob_target.is_file():
        return blob_target
    return None


def _write_conversation_snapshot(
    *,
    name: str,
    messages: List[Dict[str, Any]],
    metadata: Dict[str, Any],
    trusted_restore: bool = False,
) -> None:
    with conversation_store._METADATA_LOCK:
        # Establish a fail-closed transcript/sidecar pair before any exact local
        # authority restore. If the second phase is interrupted, continuation stays
        # invalidated instead of pairing new content with stale runtime receipts.
        conversation_store.replace_conversation_content(name, messages)
        invalidated_receipts = conversation_store.get_metadata(name).get(
            conversation_store.SERVER_RUNTIME_RECEIPTS_KEY
        )
        if not trusted_restore:
            messages = conversation_store.load_conversation(name)
        else:
            target = conversation_store._path(name)
            target.parent.mkdir(parents=True, exist_ok=True)

            def _serialize(obj: Any) -> Any:
                if isinstance(obj, bytes):
                    return obj.decode("utf-8", errors="replace")
                raise TypeError(
                    f"Object of type {obj.__class__.__name__} is not JSON serializable"
                )

            temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            try:
                with temporary.open("w", encoding="utf-8") as handle:
                    json.dump(messages, handle, indent=2, default=_serialize)
                temporary.replace(target)
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        next_meta = copy.deepcopy(metadata or {})
        if not trusted_restore:
            next_meta.pop(conversation_store.SERVER_RUNTIME_RECEIPTS_KEY, None)
            if isinstance(invalidated_receipts, dict):
                next_meta[
                    conversation_store.SERVER_RUNTIME_RECEIPTS_KEY
                ] = copy.deepcopy(invalidated_receipts)
        next_meta["name"] = name
        next_meta.setdefault("id", str(uuid.uuid4()))
        next_meta.setdefault("created_at", next_meta.get("updated_at") or _now_iso())
        next_meta.setdefault("updated_at", next_meta.get("created_at") or _now_iso())
        next_meta.setdefault("display_name", next_meta.get("display_name") or name)
        next_meta.setdefault("auto_title_applied", False)
        next_meta.setdefault("manual_title", False)
        next_meta["message_count"] = len(messages)
        conversation_store._write_meta(name, next_meta)


def _portable_settings_snapshot() -> Dict[str, Any]:
    settings = user_settings.load_settings()
    return {
        key: settings.get(key) for key in SYNCABLE_USER_SETTING_KEYS if key in settings
    }


def _settings_data_updated_at() -> float:
    settings = user_settings.load_settings()
    ts = _coerce_timestamp(settings.get("updated_at"))
    if ts > 0:
        return ts
    try:
        return float(user_settings.USER_SETTINGS_PATH.stat().st_mtime)
    except Exception:
        return 0.0


def _iter_theme_files() -> List[Path]:
    try:
        return sorted(theme_store.themes_dir().glob("*.json"))
    except Exception:
        return []


def _theme_file_updated_at(theme_id: str) -> float:
    clean_id = str(theme_id or "").strip()
    if not clean_id:
        return 0.0
    for path in _iter_theme_files():
        if path.stem == clean_id:
            try:
                return float(path.stat().st_mtime)
            except Exception:
                return 0.0
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if (
            isinstance(payload, dict)
            and str(payload.get("id") or "").strip() == clean_id
        ):
            try:
                return float(path.stat().st_mtime)
            except Exception:
                return 0.0
    return 0.0


def _themes_updated_at() -> float:
    updated_at = 0.0
    for path in _iter_theme_files():
        try:
            updated_at = max(updated_at, float(path.stat().st_mtime))
        except Exception:
            continue
    return updated_at


def _theme_snapshot() -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for theme in theme_store.list_themes():
        if not isinstance(theme, dict):
            continue
        theme_id = str(theme.get("id") or "").strip()
        if not theme_id:
            continue
        record = {
            "sync_id": f"theme:{theme_id}",
            "id": theme_id,
            "label": str(theme.get("label") or theme_id).strip() or theme_id,
            "slots": dict(theme.get("slots") or {}),
            "updated_at": _theme_file_updated_at(theme_id),
        }
        records.append(record)
    return records


def _settings_updated_at() -> float:
    return max(_settings_data_updated_at(), _themes_updated_at())


def _write_settings_snapshot(payload: Dict[str, Any], updated_at: Any) -> None:
    current = user_settings.load_settings()
    next_settings = dict(current)
    next_settings.update(
        {key: payload.get(key) for key in SYNCABLE_USER_SETTING_KEYS if key in payload}
    )
    timestamp = str(updated_at or "")
    next_settings["updated_at"] = timestamp or _now_iso()
    user_settings.USER_SETTINGS_PATH.write_text(
        json.dumps(next_settings, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _merge_theme_snapshot(payload: Any) -> Dict[str, int]:
    if not isinstance(payload, list):
        return {"applied": 0, "skipped": 0}
    local_by_id = {
        str(theme.get("id") or "").strip(): theme
        for theme in theme_store.list_themes()
        if isinstance(theme, dict) and str(theme.get("id") or "").strip()
    }
    applied = 0
    skipped = 0
    for record in payload:
        if not isinstance(record, dict):
            continue
        theme_id = str(record.get("id") or "").strip()
        slots = record.get("slots")
        if not theme_id or not isinstance(slots, dict):
            skipped += 1
            continue
        label = str(record.get("label") or theme_id).strip() or theme_id
        incoming_ts = _coerce_timestamp(record.get("updated_at"))
        current_ts = _theme_file_updated_at(theme_id)
        existing = local_by_id.get(theme_id)
        theme_changed = (
            not existing
            or existing.get("label") != label
            or existing.get("slots") != slots
        )
        if existing and current_ts > incoming_ts and incoming_ts > 0 and theme_changed:
            skipped += 1
            continue
        if not theme_changed:
            continue
        try:
            theme_store.save_theme(theme_id=theme_id, label=label, slots=slots)
        except ValueError:
            skipped += 1
            continue
        applied += 1
    return {"applied": applied, "skipped": skipped}


def _theme_exists(theme_id: str) -> bool:
    clean_id = str(theme_id or "").strip()
    if not clean_id:
        return False
    return any(
        str(theme.get("id") or "").strip() == clean_id
        for theme in theme_store.list_themes()
        if isinstance(theme, dict)
    )


def _resolve_remote_urls(remote_url: str) -> Dict[str, str]:
    raw = str(remote_url or "").strip()
    if not raw:
        raise ValueError("Remote URL is required")
    if "://" not in raw:
        raw = f"http://{raw}"
    parsed = urlparse(raw)
    hostname = str(parsed.hostname or "").strip()
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not hostname:
        raise ValueError("Remote URL is invalid")
    if parsed.username or parsed.password:
        raise ValueError("Remote URL must not include credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Remote URL must not include a query or fragment")
    if all(char.isdigit() or char == "." for char in hostname):
        try:
            ipaddress.ip_address(hostname)
        except ValueError as exc:
            raise ValueError(
                "Remote URL looks incomplete. Use the full private address, for example 192.168.1.25:59185."
            ) from exc
    _validate_private_sync_host(hostname)
    path = parsed.path.rstrip("/")
    if path.endswith("/api"):
        api_path = path
        instance_path = path[:-4]
    else:
        api_path = f"{path}/api" if path else "/api"
        instance_path = path
    instance_base = (
        parsed._replace(path=instance_path, params="", query="", fragment="")
        .geturl()
        .rstrip("/")
    )
    api_base = (
        parsed._replace(path=api_path, params="", query="", fragment="")
        .geturl()
        .rstrip("/")
    )
    return {"instance_base": instance_base, "api_base": api_base}


def _sync_ip_is_private(value: ipaddress._BaseAddress) -> bool:
    return value in _TAILSCALE_CGNAT or (
        value.is_private
        and not value.is_loopback
        and not value.is_link_local
        and not value.is_multicast
        and not value.is_unspecified
        and not value.is_reserved
    )


def _validate_private_sync_host(hostname: str) -> None:
    host = str(hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost":
        raise ValueError("Remote sync requires a private LAN or tailnet address")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        if not _sync_ip_is_private(address):
            raise ValueError("Remote sync requires a private LAN or tailnet address")
        return
    resolved: List[ipaddress._BaseAddress] = []
    try:
        for info in socket.getaddrinfo(host, None):
            if len(info) < 5 or not info[4]:
                continue
            try:
                candidate = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
            except ValueError:
                continue
            if candidate not in resolved:
                resolved.append(candidate)
    except OSError:
        resolved = []
    if resolved:
        if not all(_sync_ip_is_private(candidate) for candidate in resolved):
            raise ValueError("Remote sync host resolved outside the private network")
        return
    if "." not in host or host.endswith(_LOCAL_SYNC_HOST_SUFFIXES):
        return
    raise ValueError(
        "Remote sync host did not resolve to a private LAN or tailnet address"
    )


class RemoteFloatClient:
    def __init__(
        self,
        remote_url: str,
        *,
        timeout: float = 45.0,
        session: Optional[requests.Session] = None,
        paired_device: Optional[Dict[str, Any]] = None,
        device_name: Optional[str] = None,
    ) -> None:
        urls = _resolve_remote_urls(remote_url)
        self.instance_base = urls["instance_base"]
        self.api_base = urls["api_base"]
        self.timeout = float(timeout)
        self.session = session or requests.Session()
        self._token: Optional[str] = None
        self._paired_device = (
            dict(paired_device) if isinstance(paired_device, dict) else {}
        )
        self._device_name = (
            str(device_name or "").strip() or f"float-sync-{socket.gethostname()}"
        )

    def get_pairing_state(self) -> Dict[str, Any]:
        return dict(self._paired_device)

    def _requested_scopes(self) -> List[str]:
        raw = self._paired_device.get("scopes")
        if not isinstance(raw, list):
            return ["sync"]
        normalized: List[str] = []
        seen: set[str] = set()
        for item in raw:
            scope = str(item or "").strip().lower()
            if scope not in {"sync", "stream", "files"} or scope in seen:
                continue
            seen.add(scope)
            normalized.append(scope)
        return normalized or ["sync"]

    def _device_capabilities(self) -> Dict[str, Any]:
        scopes = self._requested_scopes()
        return {
            "instance_sync": True,
            "requested_scopes": scopes,
            "sync": "sync" in scopes,
            "stream": "stream" in scopes,
            "files": "files" in scopes,
        }

    def _peer_log_label(self) -> str:
        return (
            str(
                self._paired_device.get("remote_device_name")
                or self._paired_device.get("label")
                or ""
            ).strip()
            or "unknown"
        )

    def _response_excerpt(self, response: Optional[requests.Response]) -> str:
        if response is None:
            return ""
        try:
            body = str(response.text or "").strip()
        except Exception:
            return ""
        if not body:
            return ""
        compact = " ".join(body.split())
        return compact[:280]

    def _log_request_failure(
        self,
        *,
        method: str,
        path: str,
        with_auth: bool,
        exc: requests.RequestException,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> None:
        response = getattr(exc, "response", None)
        status_code = response.status_code if response is not None else None
        logger.warning(
            "Remote sync request failed: method=%s path=%s api_base=%s instance_base=%s with_auth=%s peer_id=%s peer_label=%s remote_device_id=%s requested_scopes=%s body_keys=%s status=%s error=%s response=%s",
            method.upper(),
            path.lstrip("/"),
            self.api_base,
            self.instance_base,
            with_auth,
            str(self._paired_device.get("id") or "").strip() or "-",
            self._peer_log_label(),
            str(self._paired_device.get("remote_device_id") or "").strip() or "-",
            ",".join(self._requested_scopes()) or "-",
            ",".join(sorted((json_body or {}).keys())) or "-",
            status_code if status_code is not None else "-",
            exc,
            self._response_excerpt(response) or "-",
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Dict[str, Any]] = None,
        with_auth: bool = False,
    ) -> Dict[str, Any]:
        url = f"{self.api_base}/{path.lstrip('/')}"
        headers: Dict[str, str] = {}
        if with_auth:
            if not self._token:
                self._bootstrap_token()
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            response = self.session.request(
                method.upper(),
                url,
                json=json_body,
                headers=headers,
                timeout=self.timeout,
                allow_redirects=False,
            )
            if 300 <= int(getattr(response, "status_code", 0) or 0) < 400:
                raise requests.HTTPError(
                    "Remote redirects are not allowed",
                    response=response,
                )
            response.raise_for_status()
        except requests.RequestException as exc:
            self._log_request_failure(
                method=method,
                path=path,
                with_auth=with_auth,
                exc=exc,
                json_body=json_body,
            )
            raise
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    def get_sync_overview(self) -> Dict[str, Any]:
        return self._request("get", "sync/overview", with_auth=True)

    def sync_device_registration(self) -> Dict[str, Any]:
        scopes = self._requested_scopes()
        device_id = str(self._paired_device.get("remote_device_id") or "").strip()
        if not device_id:
            self._bootstrap_token()
            return self.get_pairing_state()
        payload = self._request(
            "patch",
            f"devices/{device_id}",
            json_body={
                "name": self._device_name,
                "capabilities": self._device_capabilities(),
            },
            with_auth=True,
        )
        device = (
            payload.get("device") if isinstance(payload.get("device"), dict) else {}
        )
        self._paired_device.update(
            {
                "remote_url": self.instance_base,
                "remote_device_id": str(device.get("id") or device_id).strip(),
                "public_key": str(self._paired_device.get("public_key") or "").strip(),
                "scopes": scopes,
            }
        )
        return self.get_pairing_state()

    def delete_remote_device(self) -> None:
        device_id = str(self._paired_device.get("remote_device_id") or "").strip()
        if not device_id:
            raise ValueError("Paired device is missing a remote device id")
        self._request("delete", f"devices/{device_id}", with_auth=True)

    def _bootstrap_token(self) -> None:
        scopes = self._requested_scopes()
        device_id = str(self._paired_device.get("remote_device_id") or "").strip()
        public_key = str(self._paired_device.get("public_key") or "").strip()
        if not device_id or not public_key:
            raise ValueError(
                "Remote pairing is required. Pair this device again with a one-time code."
            )
        try:
            issued = self._request(
                "post",
                "devices/token",
                json_body={
                    "device_id": device_id,
                    "scopes": scopes,
                    "ttl_seconds": 3600,
                    "public_key": public_key,
                },
            )
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in {400, 403, 404}:
                raise ValueError(
                    "Remote pairing is no longer valid. Pair this device again with a one-time code."
                ) from exc
            raise
        token = str(issued.get("token") or "").strip()
        if not token:
            raise ValueError("Remote token issuance failed")
        self._token = token

    def get_manifest(
        self,
        sections: Optional[List[str]] = None,
        *,
        workspace_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        return self._request(
            "post",
            "sync/manifest",
            json_body={
                "sections": sections or None,
                "workspace_ids": workspace_ids or None,
            },
            with_auth=True,
        )

    def _sections_include_settings(self, sections: Optional[List[str]]) -> bool:
        if not sections:
            return True
        return any(
            str(section or "").strip().lower() == "settings" for section in sections
        )

    def _fetch_remote_settings_extras(self) -> Dict[str, Any]:
        extras: Dict[str, Any] = {}
        try:
            settings = self._request("get", "user-settings", with_auth=True)
        except requests.RequestException:
            settings = {}
        if isinstance(settings, dict):
            extras["settings"] = settings
        try:
            themes_payload = self._request("get", "themes", with_auth=True)
        except requests.RequestException:
            themes_payload = {}
        themes = (
            themes_payload.get("themes") if isinstance(themes_payload, dict) else None
        )
        if isinstance(themes, list):
            extras["themes"] = themes
        return extras

    def _enrich_settings_snapshot(self, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        sections = snapshot.get("sections") if isinstance(snapshot, dict) else {}
        if not isinstance(sections, dict):
            return snapshot
        settings_section = sections.get("settings")
        if not isinstance(settings_section, dict):
            return snapshot
        needs_user_settings = not isinstance(settings_section.get("data"), dict) or any(
            key not in settings_section.get("data", {}) for key in ("visual_theme",)
        )
        needs_themes = not isinstance(settings_section.get("themes"), list)
        if not needs_user_settings and not needs_themes:
            return snapshot
        extras = self._fetch_remote_settings_extras()
        data = (
            settings_section.get("data")
            if isinstance(settings_section.get("data"), dict)
            else {}
        )
        data = dict(data)
        remote_settings = extras.get("settings")
        if isinstance(remote_settings, dict):
            for key in SYNCABLE_USER_SETTING_KEYS:
                if key not in data and key in remote_settings:
                    data[key] = remote_settings.get(key)
        settings_section["data"] = data
        if needs_themes:
            fallback_updated_at = settings_section.get("updated_at") or _now_iso()
            theme_records: List[Dict[str, Any]] = []
            for theme in extras.get("themes") or []:
                if not isinstance(theme, dict):
                    continue
                theme_id = str(theme.get("id") or "").strip()
                slots = theme.get("slots")
                if not theme_id or not isinstance(slots, dict):
                    continue
                theme_records.append(
                    {
                        "sync_id": f"theme:{theme_id}",
                        "id": theme_id,
                        "label": str(theme.get("label") or theme_id).strip()
                        or theme_id,
                        "slots": dict(slots),
                        "updated_at": theme.get("updated_at") or fallback_updated_at,
                    }
                )
            settings_section["themes"] = theme_records
        return snapshot

    def export_snapshot(
        self,
        sections: Optional[List[str]] = None,
        *,
        workspace_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        snapshot = self._request(
            "post",
            "sync/export",
            json_body={
                "sections": sections or None,
                "workspace_ids": workspace_ids or None,
            },
            with_auth=True,
        )
        if self._sections_include_settings(sections):
            return self._enrich_settings_snapshot(snapshot)
        return snapshot

    def ingest_snapshot(
        self,
        snapshot: Dict[str, Any],
        *,
        link_to_source: bool = False,
        source_namespace: Optional[str] = None,
        source_label: Optional[str] = None,
        target_namespace: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self._request(
            "post",
            "sync/ingest",
            json_body={
                "snapshot": snapshot,
                "link_to_source": link_to_source,
                "source_namespace": source_namespace,
                "source_label": source_label,
                "target_namespace": target_namespace,
            },
            with_auth=True,
        )


class InstanceSyncService:
    def _default_source_label(self) -> str:
        settings = user_settings.load_settings()
        display_name = str(settings.get("device_display_name") or "").strip()
        return display_name or socket.gethostname()

    def normalize_sections(self, sections: Optional[Iterable[str]]) -> List[str]:
        if not sections:
            return list(SYNC_SECTION_ORDER)
        seen: set[str] = set()
        normalized: List[str] = []
        for value in sections:
            key = str(value or "").strip().lower()
            if key not in SYNC_SECTION_LABELS or key in seen:
                continue
            seen.add(key)
            normalized.append(key)
        return normalized or list(SYNC_SECTION_ORDER)

    def resolve_source_namespace(
        self,
        *,
        link_to_source: bool = False,
        source_namespace: Optional[str] = None,
        source_label: Optional[str] = None,
    ) -> str:
        if not link_to_source:
            return ""
        candidate = _coerce_relative_files_path(source_namespace or "")
        if candidate:
            return candidate
        fallback = _coerce_relative_files_path(source_label or "")
        return fallback or "remote"

    def current_instance_identity(
        self,
        *,
        source_namespace: Optional[str] = None,
    ) -> Dict[str, Any]:
        hostname = socket.gethostname()
        display_name = self._default_source_label()
        settings = user_settings.load_settings()
        deployment = deployment_identity_summary(settings=settings)
        declared_namespace = self.resolve_source_namespace(
            link_to_source=True,
            source_namespace=source_namespace or settings.get("sync_source_namespace"),
            source_label=display_name or hostname,
        )
        return {
            "deployment_id": deployment.get("deployment_id"),
            "hostname": hostname,
            "display_name": display_name,
            "source_namespace": declared_namespace,
            "link_to_source_default": bool(settings.get("sync_link_to_source_device")),
            "software": deployment.get("software") or {},
        }

    def _manifest_item_namespace(self, section: str, item: Dict[str, Any]) -> str:
        if not isinstance(item, dict):
            return ""
        if section == "conversations":
            return _namespace_from_prefixed_token(item.get("sync_id")) or (
                _coerce_relative_files_path(item.get("source_sync_namespace"))
            )
        if section == "memories":
            return _namespace_from_prefixed_token(
                item.get("key") or item.get("sync_id")
            ) or (_coerce_relative_files_path(item.get("source_sync_namespace")))
        if section == "knowledge":
            return _namespace_from_prefixed_token(
                item.get("knowledge_id") or item.get("sync_id")
            ) or (_coerce_relative_files_path(item.get("source_sync_namespace")))
        if section == "graph":
            return _namespace_from_prefixed_token(item.get("sync_id")) or (
                _coerce_relative_files_path(item.get("source_sync_namespace"))
            )
        if section == "attachments":
            path_namespace = _attachment_path_namespace(
                item.get("relative_path") or item.get("source_path")
            )
            if path_namespace is not None:
                return path_namespace
            return _coerce_relative_files_path(item.get("source_sync_namespace"))
        if section == "calendar":
            return _namespace_from_prefixed_token(
                item.get("event_id") or item.get("sync_id")
            ) or (_coerce_relative_files_path(item.get("source_sync_namespace")))
        return ""

    def _snapshot_record_namespace(self, section: str, record: Dict[str, Any]) -> str:
        if not isinstance(record, dict):
            return ""
        if section == "conversations":
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            return _namespace_from_prefixed_token(
                metadata.get("id") or record.get("sync_id")
            ) or _coerce_relative_files_path(metadata.get("source_sync_namespace"))
        if section == "memories":
            payload = (
                record.get("payload") if isinstance(record.get("payload"), dict) else {}
            )
            return _namespace_from_prefixed_token(
                record.get("key") or record.get("sync_id")
            ) or _coerce_relative_files_path(payload.get("source_sync_namespace"))
        if section == "knowledge":
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            return _namespace_from_prefixed_token(
                record.get("knowledge_id") or record.get("sync_id")
            ) or _coerce_relative_files_path(metadata.get("source_sync_namespace"))
        if section == "graph":
            if "node_id" in record:
                attributes = (
                    record.get("attributes")
                    if isinstance(record.get("attributes"), dict)
                    else {}
                )
                return _namespace_from_prefixed_token(record.get("node_id")) or (
                    _coerce_relative_files_path(attributes.get("source_sync_namespace"))
                )
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            return _namespace_from_prefixed_token(record.get("claim_id")) or (
                _coerce_relative_files_path(metadata.get("source_sync_namespace"))
            )
        if section == "attachments":
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            path_namespace = _attachment_path_namespace(
                metadata.get("relative_path") or metadata.get("source_path")
            )
            if path_namespace is not None:
                return path_namespace
            return _coerce_relative_files_path(metadata.get("source_sync_namespace"))
        if section == "calendar":
            payload = (
                record.get("payload") if isinstance(record.get("payload"), dict) else {}
            )
            return _namespace_from_prefixed_token(
                record.get("event_id") or record.get("sync_id")
            ) or _coerce_relative_files_path(payload.get("source_sync_namespace"))
        return ""

    def _match_values(self, *values: Any) -> List[str]:
        normalized: List[str] = []
        seen: set[str] = set()
        for value in values:
            candidates: Iterable[Any]
            if isinstance(value, (list, tuple, set)):
                candidates = value
            else:
                candidates = [value]
            for candidate in candidates:
                if candidate is None or isinstance(candidate, dict):
                    continue
                text = str(candidate or "").strip().replace("\\", "/")
                if not text:
                    continue
                lowered = text.lower()
                if lowered in seen:
                    continue
                seen.add(lowered)
                normalized.append(text)
        return normalized

    def _namespace_from_profile_values(
        self,
        values: Optional[Iterable[Any]],
        profiles: Optional[List[Dict[str, Any]]],
    ) -> str:
        best_match = ""
        for value in values or []:
            cleaned_value = _coerce_relative_files_path(value)
            if not cleaned_value:
                continue
            for profile in profiles or []:
                namespace = _coerce_relative_files_path(profile.get("namespace"))
                if not namespace:
                    continue
                if cleaned_value == namespace or cleaned_value.startswith(
                    f"{namespace}/"
                ):
                    if len(namespace) > len(best_match):
                        best_match = namespace
        return best_match

    def _manifest_item_match_values(
        self, section: str, item: Dict[str, Any]
    ) -> List[str]:
        if not isinstance(item, dict):
            return []
        if section == "conversations":
            return self._match_values(
                item.get("name"),
                item.get("path"),
                item.get("display_name"),
                item.get("sync_id"),
                item.get("original_sync_id"),
            )
        if section == "memories":
            return self._match_values(
                item.get("key"),
                item.get("source_sync_relative_path"),
                item.get("source_path"),
                item.get("root_source"),
                item.get("sync_id"),
            )
        if section == "knowledge":
            return self._match_values(
                item.get("knowledge_id"),
                item.get("source"),
                item.get("root_source"),
                item.get("relative_path"),
                item.get("source_path"),
                item.get("title"),
            )
        if section == "graph":
            return self._match_values(
                item.get("sync_id"),
                item.get("node_id"),
                item.get("claim_id"),
                item.get("source_ref"),
                item.get("source_path"),
                item.get("label"),
            )
        if section == "attachments":
            return self._match_values(
                item.get("filename"),
                item.get("relative_path"),
                item.get("source_path"),
                item.get("content_hash"),
            )
        if section == "calendar":
            return self._match_values(
                item.get("event_id"),
                item.get("title"),
                item.get("source_path"),
                item.get("source"),
            )
        return []

    def _manifest_item_sensitivity(self, item: Dict[str, Any]) -> str:
        if not isinstance(item, dict):
            return ""
        return str(item.get("sensitivity") or "").strip().lower()

    def _snapshot_record_match_values(
        self, section: str, record: Dict[str, Any]
    ) -> List[str]:
        if not isinstance(record, dict):
            return []
        if section == "conversations":
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            return self._match_values(
                record.get("name"),
                metadata.get("id"),
                metadata.get("display_name"),
                metadata.get("source_sync_original_name"),
            )
        if section == "memories":
            payload = (
                record.get("payload") if isinstance(record.get("payload"), dict) else {}
            )
            return self._match_values(
                record.get("key"),
                payload.get("source_sync_relative_path"),
                payload.get("source_path"),
                payload.get("root_source"),
                payload.get("hint"),
            )
        if section == "knowledge":
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            return self._match_values(
                record.get("knowledge_id"),
                record.get("source"),
                metadata.get("source"),
                metadata.get("root_source"),
                metadata.get("relative_path"),
                metadata.get("source_path"),
                record.get("title"),
            )
        if section == "graph":
            if "node_id" in record:
                attributes = (
                    record.get("attributes")
                    if isinstance(record.get("attributes"), dict)
                    else {}
                )
                return self._match_values(
                    record.get("node_id"),
                    record.get("canonical_name"),
                    attributes.get("source_ref"),
                    attributes.get("source"),
                    attributes.get("root_source"),
                    attributes.get("source_path"),
                )
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            return self._match_values(
                record.get("claim_id"),
                record.get("predicate"),
                record.get("source_ref"),
                metadata.get("source"),
                metadata.get("root_source"),
                metadata.get("source_path"),
            )
        if section == "attachments":
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            return self._match_values(
                record.get("content_hash"),
                record.get("filename"),
                metadata.get("relative_path"),
                metadata.get("source_path"),
                metadata.get("path"),
            )
        if section == "calendar":
            payload = (
                record.get("payload") if isinstance(record.get("payload"), dict) else {}
            )
            return self._match_values(
                record.get("event_id"),
                payload.get("title"),
                payload.get("summary"),
                payload.get("source"),
                payload.get("source_path"),
            )
        return []

    def _snapshot_record_sensitivity(self, section: str, record: Dict[str, Any]) -> str:
        if not isinstance(record, dict):
            return ""
        if section == "conversations":
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            return str(metadata.get("sensitivity") or "").strip().lower()
        if section == "memories":
            payload = (
                record.get("payload") if isinstance(record.get("payload"), dict) else {}
            )
            return str(payload.get("sensitivity") or "").strip().lower()
        if section == "knowledge":
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            return str(metadata.get("sensitivity") or "").strip().lower()
        if section == "graph":
            metadata_key = "attributes" if "node_id" in record else "metadata"
            metadata = (
                record.get(metadata_key)
                if isinstance(record.get(metadata_key), dict)
                else {}
            )
            return str(metadata.get("sensitivity") or "").strip().lower()
        if section == "attachments":
            metadata = (
                record.get("metadata")
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            return str(metadata.get("sensitivity") or "").strip().lower()
        if section == "calendar":
            payload = (
                record.get("payload") if isinstance(record.get("payload"), dict) else {}
            )
            return str(payload.get("sensitivity") or "").strip().lower()
        return ""

    def _filter_manifest_by_workspaces(
        self, manifest: Dict[str, Any], workspace_ids: Optional[Iterable[str]]
    ) -> Dict[str, Any]:
        selection = resolve_workspace_selection(workspace_ids)
        sections = manifest.get("sections") if isinstance(manifest, dict) else {}
        if not isinstance(sections, dict):
            return manifest
        filtered = copy.deepcopy(manifest)
        filtered_sections = filtered.get("sections") or {}

        def _allowed(section: str, item: Dict[str, Any]) -> bool:
            values = self._manifest_item_match_values(section, item)
            namespace = self._manifest_item_namespace(section, item)
            if not namespace:
                namespace = self._namespace_from_profile_values(
                    values,
                    selection["profiles"],
                )
            if not _namespace_matches_selection(
                namespace,
                include_root=selection["include_root"],
                namespaces=selection["namespaces"],
            ):
                return False
            if self._manifest_item_sensitivity(item) in {"protected", "secret"}:
                return False
            return (
                workspace_item_exclusion_reason(
                    namespace=namespace,
                    values=values,
                    profiles=selection["profiles"],
                    purpose="sync",
                )
                is None
            )

        for section in self.normalize_sections(filtered_sections.keys()):
            if section == "settings":
                continue
            payload = filtered_sections.get(section)
            items = payload.get("items") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                continue
            payload["items"] = [item for item in items if _allowed(section, item)]
            payload["count"] = len(payload["items"])
        filtered["workspace_selection"] = {
            "workspace_ids": selection["selected_workspace_ids"],
            "include_root": selection["include_root"],
            "privacy_ignored_workspace_ids": selection["privacy_ignored_workspace_ids"],
        }
        return filtered

    def _filter_snapshot_by_workspaces(
        self, snapshot: Dict[str, Any], workspace_ids: Optional[Iterable[str]]
    ) -> Dict[str, Any]:
        selection = resolve_workspace_selection(workspace_ids)
        sections = snapshot.get("sections") if isinstance(snapshot, dict) else {}
        if not isinstance(sections, dict):
            return snapshot
        filtered = copy.deepcopy(snapshot)
        filtered_sections = filtered.get("sections") or {}

        def _allowed(section: str, record: Dict[str, Any]) -> bool:
            values = self._snapshot_record_match_values(section, record)
            namespace = self._snapshot_record_namespace(section, record)
            if not namespace:
                namespace = self._namespace_from_profile_values(
                    values,
                    selection["profiles"],
                )
            if not _namespace_matches_selection(
                namespace,
                include_root=selection["include_root"],
                namespaces=selection["namespaces"],
            ):
                return False
            if self._snapshot_record_sensitivity(section, record) in {
                "protected",
                "secret",
            }:
                return False
            return (
                workspace_item_exclusion_reason(
                    namespace=namespace,
                    values=values,
                    profiles=selection["profiles"],
                    purpose="sync",
                )
                is None
            )

        for section in self.normalize_sections(filtered_sections.keys()):
            if section == "settings":
                continue
            payload = filtered_sections.get(section)
            if section == "graph" and isinstance(payload, dict):
                payload["nodes"] = [
                    node
                    for node in payload.get("nodes") or []
                    if _allowed("graph", node)
                ]
                allowed_node_ids = {
                    str(node.get("node_id") or "").strip()
                    for node in payload["nodes"]
                    if isinstance(node, dict) and str(node.get("node_id") or "").strip()
                }
                payload["claims"] = [
                    claim
                    for claim in payload.get("claims") or []
                    if _allowed("graph", claim)
                    and all(
                        not str((role or {}).get("node_id") or "").strip()
                        or str((role or {}).get("node_id") or "").strip()
                        in allowed_node_ids
                        for role in claim.get("roles") or []
                    )
                ]
                continue
            if not isinstance(payload, list):
                continue
            filtered_sections[section] = [
                record for record in payload if _allowed(section, record)
            ]
        filtered["workspace_selection"] = {
            "workspace_ids": selection["selected_workspace_ids"],
            "include_root": selection["include_root"],
            "privacy_ignored_workspace_ids": selection["privacy_ignored_workspace_ids"],
        }
        return filtered

    def build_manifest(
        self,
        sections: Optional[Iterable[str]] = None,
        workspace_ids: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        selected = self.normalize_sections(sections)
        payload: Dict[str, Any] = {
            "version": 1,
            "generated_at": _now_iso(),
            "instance": self.current_instance_identity(),
            "sections": {},
        }
        for section in selected:
            items = self._manifest_items_for_section(section)
            payload["sections"][section] = {
                "label": SYNC_SECTION_LABELS[section],
                "count": len(items),
                "items": items,
            }
        filtered = self._filter_manifest_by_workspaces(payload, workspace_ids)
        revision = sync_checkpoint_store.manifest_revision(filtered, selected)
        filtered["data_revision"] = revision
        instance = (
            filtered.get("instance")
            if isinstance(filtered.get("instance"), dict)
            else {}
        )
        filtered["instance"] = {**instance, "data_revision": revision}
        return filtered

    def build_snapshot(
        self,
        sections: Optional[Iterable[str]] = None,
        workspace_ids: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        selected = self.normalize_sections(sections)
        payload: Dict[str, Any] = {
            "version": 1,
            "generated_at": _now_iso(),
            "instance": self.current_instance_identity(),
            "sections": {},
        }
        for section in selected:
            payload["sections"][section] = self._snapshot_for_section(section)
        filtered = self._filter_snapshot_by_workspaces(payload, workspace_ids)
        manifest = self.build_manifest(selected, workspace_ids=workspace_ids)
        revision = dict(manifest.get("data_revision") or {})
        filtered["data_revision"] = revision
        instance = (
            filtered.get("instance")
            if isinstance(filtered.get("instance"), dict)
            else {}
        )
        filtered["instance"] = {**instance, "data_revision": revision}
        return filtered

    def namespace_manifest(
        self,
        manifest: Dict[str, Any],
        *,
        namespace: str,
    ) -> Dict[str, Any]:
        if not namespace or not isinstance(manifest, dict):
            return manifest
        namespaced = copy.deepcopy(manifest)
        sections = namespaced.get("sections")
        if not isinstance(sections, dict):
            return namespaced
        for section, payload in list(sections.items()):
            items = payload.get("items") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                continue
            updated_items: List[Dict[str, Any]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                next_item = dict(item)
                sync_id = str(next_item.get("sync_id") or "").strip()
                original_sync_id = str(
                    next_item.get("original_sync_id") or sync_id
                ).strip()
                if original_sync_id:
                    next_item["original_sync_id"] = original_sync_id
                if section == "conversations":
                    if sync_id:
                        next_item["sync_id"] = _prefix_token(namespace, sync_id)
                    if next_item.get("name"):
                        next_item["name"] = _prefix_path(
                            namespace, str(next_item["name"])
                        )
                    if next_item.get("path"):
                        next_item["path"] = _prefix_path(
                            namespace, str(next_item["path"])
                        )
                elif section in {"memories", "knowledge", "graph", "calendar"}:
                    if sync_id:
                        next_item["sync_id"] = _prefix_token(namespace, sync_id)
                    if section == "calendar" and next_item.get("event_id"):
                        next_item["event_id"] = _prefix_token(
                            namespace,
                            str(next_item["event_id"]),
                        )
                updated_items.append(next_item)
            payload["items"] = updated_items
        return namespaced

    def namespace_snapshot(
        self,
        snapshot: Dict[str, Any],
        *,
        namespace: str,
        source_label: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not namespace or not isinstance(snapshot, dict):
            return snapshot
        namespaced = copy.deepcopy(snapshot)
        sections = namespaced.get("sections")
        if not isinstance(sections, dict):
            return namespaced
        for section, payload in list(sections.items()):
            if section == "conversations":
                updated = []
                for record in payload or []:
                    if not isinstance(record, dict):
                        continue
                    metadata = (
                        dict(record.get("metadata"))
                        if isinstance(record.get("metadata"), dict)
                        else {}
                    )
                    original_name = str(record.get("name") or "").strip()
                    original_id = str(
                        metadata.get("id") or record.get("sync_id") or original_name
                    ).strip()
                    metadata["id"] = _prefix_token(namespace, original_id)
                    metadata["source_sync_namespace"] = namespace
                    metadata["source_sync_label"] = source_label or namespace
                    metadata["source_sync_original_id"] = original_id
                    metadata["source_sync_original_name"] = original_name
                    updated.append(
                        {
                            **record,
                            "sync_id": metadata["id"],
                            "name": _prefix_path(namespace, original_name),
                            "metadata": metadata,
                        }
                    )
                sections[section] = updated
            elif section == "memories":
                updated = []
                for record in payload or []:
                    if not isinstance(record, dict):
                        continue
                    original_key = str(
                        record.get("key") or record.get("sync_id") or ""
                    ).strip()
                    payload_value = record.get("payload")
                    if isinstance(payload_value, dict):
                        payload_value = dict(payload_value)
                        payload_value["source_sync_namespace"] = namespace
                        payload_value["source_sync_label"] = source_label or namespace
                        payload_value["source_sync_original_key"] = original_key
                    updated.append(
                        {
                            **record,
                            "sync_id": _prefix_token(namespace, original_key),
                            "key": _prefix_token(namespace, original_key),
                            "payload": payload_value,
                        }
                    )
                sections[section] = updated
            elif section == "knowledge":
                updated = []
                for record in payload or []:
                    if not isinstance(record, dict):
                        continue
                    metadata = (
                        dict(record.get("metadata"))
                        if isinstance(record.get("metadata"), dict)
                        else {}
                    )
                    original_id = str(
                        record.get("knowledge_id") or record.get("sync_id") or ""
                    ).strip()
                    original_source = str(record.get("source") or "").strip()
                    namespaced_id = _prefix_token(namespace, original_id)
                    namespaced_source = _prefix_path(namespace, original_source)
                    metadata["source_sync_namespace"] = namespace
                    metadata["source_sync_label"] = source_label or namespace
                    metadata["source_sync_original_id"] = original_id
                    metadata["source_sync_original_source"] = original_source
                    metadata["source"] = namespaced_source
                    chunks = []
                    for chunk in record.get("chunks") or []:
                        if not isinstance(chunk, dict):
                            continue
                        chunk_metadata = (
                            dict(chunk.get("metadata"))
                            if isinstance(chunk.get("metadata"), dict)
                            else {}
                        )
                        chunk_metadata["source_sync_namespace"] = namespace
                        chunk_metadata["source"] = _prefix_path(
                            namespace,
                            str(chunk.get("source") or original_source),
                        )
                        chunk_metadata["root_source"] = namespaced_source
                        chunks.append(
                            {
                                **chunk,
                                "chunk_id": _prefix_token(
                                    namespace,
                                    str(chunk.get("chunk_id") or ""),
                                ),
                                "knowledge_id": namespaced_id,
                                "source": chunk_metadata["source"],
                                "root_source": namespaced_source,
                                "metadata": chunk_metadata,
                            }
                        )
                    updated.append(
                        {
                            **record,
                            "sync_id": namespaced_id,
                            "knowledge_id": namespaced_id,
                            "source": namespaced_source,
                            "metadata": metadata,
                            "chunks": chunks,
                        }
                    )
                sections[section] = updated
            elif section == "graph":
                if isinstance(payload, dict):
                    nodes = []
                    for node in payload.get("nodes") or []:
                        if not isinstance(node, dict):
                            continue
                        attributes = (
                            dict(node.get("attributes"))
                            if isinstance(node.get("attributes"), dict)
                            else {}
                        )
                        attributes["source_sync_namespace"] = namespace
                        nodes.append(
                            {
                                **node,
                                "node_id": _prefix_token(
                                    namespace,
                                    str(node.get("node_id") or ""),
                                ),
                                "attributes": attributes,
                            }
                        )
                    claims = []
                    for claim in payload.get("claims") or []:
                        if not isinstance(claim, dict):
                            continue
                        metadata = (
                            dict(claim.get("metadata"))
                            if isinstance(claim.get("metadata"), dict)
                            else {}
                        )
                        metadata["source_sync_namespace"] = namespace
                        roles = []
                        for role in claim.get("roles") or []:
                            if not isinstance(role, dict):
                                continue
                            roles.append(
                                {
                                    **role,
                                    "node_id": _prefix_token(
                                        namespace,
                                        str(role.get("node_id") or ""),
                                    )
                                    if role.get("node_id")
                                    else role.get("node_id"),
                                }
                            )
                        claims.append(
                            {
                                **claim,
                                "claim_id": _prefix_token(
                                    namespace,
                                    str(claim.get("claim_id") or ""),
                                ),
                                "source_ref": _prefix_path(
                                    namespace,
                                    str(claim.get("source_ref") or ""),
                                )
                                if claim.get("source_ref")
                                else claim.get("source_ref"),
                                "metadata": metadata,
                                "roles": roles,
                            }
                        )
                    sections[section] = {"nodes": nodes, "claims": claims}
            elif section == "attachments":
                updated = []
                for record in payload or []:
                    if not isinstance(record, dict):
                        continue
                    metadata = (
                        dict(record.get("metadata"))
                        if isinstance(record.get("metadata"), dict)
                        else {}
                    )
                    filename = _safe_attachment_filename(
                        record.get("filename"),
                        str(record.get("content_hash") or "file"),
                    )
                    namespaces = metadata.get("source_sync_namespaces")
                    if not isinstance(namespaces, list):
                        namespaces = []
                    if namespace not in namespaces:
                        namespaces = [*namespaces, namespace]
                    metadata["source_sync_namespaces"] = namespaces
                    metadata["source_sync_namespace"] = namespace
                    metadata["source_sync_label"] = source_label or namespace
                    original_relative_path = _coerce_relative_files_path(
                        str(
                            metadata.get("relative_path")
                            or metadata.get("source_path")
                            or ""
                        ).strip()
                    )
                    if original_relative_path:
                        metadata["source_sync_original_relative_path"] = (
                            metadata.get("source_sync_original_relative_path")
                            or original_relative_path
                        )
                        metadata["relative_path"] = _prefix_path(
                            namespace,
                            original_relative_path,
                        )
                        metadata["source_path"] = metadata["relative_path"]
                    metadata["source_sync_relative_path"] = metadata.get(
                        "source_sync_relative_path"
                    ) or sync_attachment_relative_path(
                        namespace,
                        record.get("content_hash"),
                        filename,
                    )
                    if not str(metadata.get("relative_path") or "").strip():
                        metadata["relative_path"] = metadata[
                            "source_sync_relative_path"
                        ]
                    updated.append({**record, "metadata": metadata})
                sections[section] = updated
            elif section == "calendar":
                updated = []
                for record in payload or []:
                    if not isinstance(record, dict):
                        continue
                    original_id = str(
                        record.get("event_id") or record.get("sync_id") or ""
                    ).strip()
                    event_payload = (
                        dict(record.get("payload"))
                        if isinstance(record.get("payload"), dict)
                        else {}
                    )
                    event_payload["source_sync_namespace"] = namespace
                    event_payload["source_sync_label"] = source_label or namespace
                    event_payload["source_sync_original_event_id"] = original_id
                    updated.append(
                        {
                            **record,
                            "sync_id": _prefix_token(namespace, original_id),
                            "event_id": _prefix_token(namespace, original_id),
                            "payload": event_payload,
                        }
                    )
                sections[section] = updated
        deletions = namespaced.get("deletions")
        if isinstance(deletions, dict):
            for section in ("conversations", "memories", "knowledge", "calendar"):
                raw_ids = deletions.get(section)
                if not isinstance(raw_ids, list):
                    continue
                deletions[section] = [
                    _prefix_token(namespace, str(item_id or "").strip())
                    for item_id in raw_ids
                    if str(item_id or "").strip()
                ]
        namespaced["namespace"] = {
            "namespace": namespace,
            "source_label": source_label or namespace,
        }
        return namespaced

    def annotate_snapshot_provenance(
        self,
        snapshot: Dict[str, Any],
        *,
        source_namespace: Optional[str] = None,
        source_label: Optional[str] = None,
        rewrite_attachment_paths: bool = False,
        preserve_namespace: bool = True,
    ) -> Dict[str, Any]:
        if not isinstance(snapshot, dict):
            return snapshot
        namespaced = copy.deepcopy(snapshot)
        sections = namespaced.get("sections")
        if not isinstance(sections, dict):
            return namespaced
        safe_namespace = (
            _coerce_relative_files_path(source_namespace or source_label or "")
            or "remote"
        )
        safe_label = str(source_label or safe_namespace).strip() or safe_namespace

        def _apply_namespace_marker(container: Dict[str, Any]) -> Dict[str, Any]:
            if preserve_namespace:
                container.setdefault("source_sync_namespace", safe_namespace)
            else:
                container.pop("source_sync_namespace", None)
            return container

        for section, payload in list(sections.items()):
            if section == "conversations":
                updated = []
                for record in payload or []:
                    if not isinstance(record, dict):
                        continue
                    metadata = (
                        dict(record.get("metadata"))
                        if isinstance(record.get("metadata"), dict)
                        else {}
                    )
                    metadata = _apply_namespace_marker(metadata)
                    metadata.setdefault("source_sync_label", safe_label)
                    metadata.setdefault(
                        "source_sync_original_id",
                        str(
                            metadata.get("id")
                            or record.get("sync_id")
                            or record.get("name")
                            or ""
                        ).strip(),
                    )
                    updated.append({**record, "metadata": metadata})
                sections[section] = updated
            elif section == "memories":
                updated = []
                for record in payload or []:
                    if not isinstance(record, dict):
                        continue
                    payload_value = (
                        dict(record.get("payload"))
                        if isinstance(record.get("payload"), dict)
                        else record.get("payload")
                    )
                    if isinstance(payload_value, dict):
                        payload_value = _apply_namespace_marker(payload_value)
                        payload_value.setdefault("source_sync_label", safe_label)
                        payload_value.setdefault(
                            "source_sync_original_key",
                            str(
                                record.get("key") or record.get("sync_id") or ""
                            ).strip(),
                        )
                    updated.append({**record, "payload": payload_value})
                sections[section] = updated
            elif section == "knowledge":
                updated = []
                for record in payload or []:
                    if not isinstance(record, dict):
                        continue
                    metadata = (
                        dict(record.get("metadata"))
                        if isinstance(record.get("metadata"), dict)
                        else {}
                    )
                    metadata = _apply_namespace_marker(metadata)
                    metadata.setdefault("source_sync_label", safe_label)
                    metadata.setdefault(
                        "source_sync_original_id",
                        str(
                            record.get("knowledge_id") or record.get("sync_id") or ""
                        ).strip(),
                    )
                    metadata.setdefault(
                        "source_sync_original_source",
                        str(record.get("source") or "").strip(),
                    )
                    chunks = []
                    for chunk in record.get("chunks") or []:
                        if not isinstance(chunk, dict):
                            continue
                        chunk_metadata = (
                            dict(chunk.get("metadata"))
                            if isinstance(chunk.get("metadata"), dict)
                            else {}
                        )
                        chunk_metadata = _apply_namespace_marker(chunk_metadata)
                        chunk_metadata.setdefault("source_sync_label", safe_label)
                        chunks.append({**chunk, "metadata": chunk_metadata})
                    updated.append({**record, "metadata": metadata, "chunks": chunks})
                sections[section] = updated
            elif section == "graph" and isinstance(payload, dict):
                nodes = []
                for node in payload.get("nodes") or []:
                    if not isinstance(node, dict):
                        continue
                    attributes = (
                        dict(node.get("attributes"))
                        if isinstance(node.get("attributes"), dict)
                        else {}
                    )
                    attributes = _apply_namespace_marker(attributes)
                    attributes.setdefault("source_sync_label", safe_label)
                    nodes.append({**node, "attributes": attributes})
                claims = []
                for claim in payload.get("claims") or []:
                    if not isinstance(claim, dict):
                        continue
                    metadata = (
                        dict(claim.get("metadata"))
                        if isinstance(claim.get("metadata"), dict)
                        else {}
                    )
                    metadata = _apply_namespace_marker(metadata)
                    metadata.setdefault("source_sync_label", safe_label)
                    claims.append({**claim, "metadata": metadata})
                sections[section] = {"nodes": nodes, "claims": claims}
            elif section == "attachments":
                updated = []
                for record in payload or []:
                    if not isinstance(record, dict):
                        continue
                    metadata = (
                        dict(record.get("metadata"))
                        if isinstance(record.get("metadata"), dict)
                        else {}
                    )
                    filename = _safe_attachment_filename(
                        record.get("filename"),
                        str(record.get("content_hash") or "file"),
                    )
                    metadata = _apply_namespace_marker(metadata)
                    metadata.setdefault("source_sync_label", safe_label)
                    original_relative_path = _coerce_relative_files_path(
                        str(
                            metadata.get("relative_path")
                            or metadata.get("source_path")
                            or ""
                        ).strip()
                    )
                    if original_relative_path:
                        metadata.setdefault(
                            "source_sync_original_relative_path", original_relative_path
                        )
                    custody_path = metadata.get(
                        "source_sync_relative_path"
                    ) or sync_attachment_relative_path(
                        safe_namespace,
                        record.get("content_hash"),
                        filename,
                    )
                    metadata["source_sync_relative_path"] = custody_path
                    if rewrite_attachment_paths:
                        metadata["relative_path"] = custody_path
                        metadata["source_path"] = custody_path
                    updated.append({**record, "metadata": metadata})
                sections[section] = updated
            elif section == "calendar":
                updated = []
                for record in payload or []:
                    if not isinstance(record, dict):
                        continue
                    event_payload = (
                        dict(record.get("payload"))
                        if isinstance(record.get("payload"), dict)
                        else {}
                    )
                    event_payload = _apply_namespace_marker(event_payload)
                    event_payload.setdefault("source_sync_label", safe_label)
                    event_payload.setdefault(
                        "source_sync_original_event_id",
                        str(
                            record.get("event_id") or record.get("sync_id") or ""
                        ).strip(),
                    )
                    updated.append({**record, "payload": event_payload})
                sections[section] = updated
        namespaced["source_custody"] = {
            "namespace": safe_namespace,
            "source_label": safe_label,
        }
        return namespaced

    def _snapshot_entries_for_section(
        self,
        section: str,
        payload: Any,
    ) -> Dict[str, Dict[str, Any]]:
        entries: Dict[str, Dict[str, Any]] = {}
        if section == "conversations" and isinstance(payload, list):
            for record in payload:
                if not isinstance(record, dict):
                    continue
                resource_id = str(
                    record.get("sync_id")
                    or (record.get("metadata") or {}).get("id")
                    or record.get("name")
                    or ""
                ).strip()
                if not resource_id:
                    continue
                label = (
                    (record.get("metadata") or {}).get("display_name")
                    or record.get("name")
                    or resource_id
                )
                entries[f"conversation:{resource_id}"] = {
                    "resource_type": "conversation",
                    "resource_id": resource_id,
                    "label": label,
                    "snapshot": record,
                }
        elif section == "memories" and isinstance(payload, list):
            for record in payload:
                if not isinstance(record, dict):
                    continue
                resource_id = str(
                    record.get("key") or record.get("sync_id") or ""
                ).strip()
                if not resource_id:
                    continue
                entries[f"memory:{resource_id}"] = {
                    "resource_type": "memory",
                    "resource_id": resource_id,
                    "label": resource_id,
                    "snapshot": record,
                }
        elif section == "knowledge" and isinstance(payload, list):
            for record in payload:
                if not isinstance(record, dict):
                    continue
                resource_id = str(
                    record.get("knowledge_id") or record.get("sync_id") or ""
                ).strip()
                if not resource_id:
                    continue
                label = record.get("title") or record.get("source") or resource_id
                entries[f"knowledge:{resource_id}"] = {
                    "resource_type": "knowledge",
                    "resource_id": resource_id,
                    "label": label,
                    "snapshot": record,
                }
        elif section == "graph" and isinstance(payload, dict):
            for node in payload.get("nodes") or []:
                if not isinstance(node, dict):
                    continue
                node_id = str(node.get("node_id") or "").strip()
                if not node_id:
                    continue
                resource_id = f"node:{node_id}"
                label = node.get("canonical_name") or node.get("node_type") or node_id
                entries[f"graph_node:{resource_id}"] = {
                    "resource_type": "graph_node",
                    "resource_id": resource_id,
                    "label": label,
                    "snapshot": node,
                }
            for claim in payload.get("claims") or []:
                if not isinstance(claim, dict):
                    continue
                claim_id = str(claim.get("claim_id") or "").strip()
                if not claim_id:
                    continue
                resource_id = f"claim:{claim_id}"
                label = claim.get("predicate") or claim_id
                entries[f"graph_claim:{resource_id}"] = {
                    "resource_type": "graph_claim",
                    "resource_id": resource_id,
                    "label": label,
                    "snapshot": claim,
                }
        elif section == "attachments" and isinstance(payload, list):
            for record in payload:
                if not isinstance(record, dict):
                    continue
                resource_id = str(
                    record.get("content_hash") or record.get("sync_id") or ""
                ).strip()
                if not resource_id:
                    continue
                label = record.get("filename") or resource_id
                entries[f"attachment:{resource_id}"] = {
                    "resource_type": "attachment",
                    "resource_id": resource_id,
                    "label": label,
                    "snapshot": record,
                }
        elif section == "calendar" and isinstance(payload, list):
            for record in payload:
                if not isinstance(record, dict):
                    continue
                resource_id = str(
                    record.get("event_id") or record.get("sync_id") or ""
                ).strip()
                if not resource_id:
                    continue
                payload_value = (
                    dict(record.get("payload"))
                    if isinstance(record.get("payload"), dict)
                    else {}
                )
                label = payload_value.get("title") or record.get("title") or resource_id
                entries[f"calendar_event:{resource_id}"] = {
                    "resource_type": "calendar_event",
                    "resource_id": resource_id,
                    "label": label,
                    "snapshot": record,
                }
        elif section == "settings" and isinstance(payload, dict):
            entries["settings:settings"] = {
                "resource_type": "settings",
                "resource_id": "settings",
                "label": "Workspace preferences",
                "snapshot": payload,
            }
        return entries

    def diff_snapshots(
        self,
        before_snapshot: Dict[str, Any],
        after_snapshot: Dict[str, Any],
        sections: Optional[Iterable[str]] = None,
    ) -> List[Dict[str, Any]]:
        selected = self.normalize_sections(sections)
        before_sections = (
            before_snapshot.get("sections") if isinstance(before_snapshot, dict) else {}
        )
        after_sections = (
            after_snapshot.get("sections") if isinstance(after_snapshot, dict) else {}
        )
        if not isinstance(before_sections, dict):
            before_sections = {}
        if not isinstance(after_sections, dict):
            after_sections = {}
        items: List[Dict[str, Any]] = []
        for section in selected:
            before_entries = self._snapshot_entries_for_section(
                section,
                before_sections.get(section),
            )
            after_entries = self._snapshot_entries_for_section(
                section,
                after_sections.get(section),
            )
            for resource_key in sorted(set(before_entries) | set(after_entries)):
                before_entry = before_entries.get(resource_key)
                after_entry = after_entries.get(resource_key)
                before_value = (
                    copy.deepcopy(before_entry["snapshot"]) if before_entry else None
                )
                after_value = (
                    copy.deepcopy(after_entry["snapshot"]) if after_entry else None
                )
                if before_value == after_value:
                    continue
                operation = (
                    "create"
                    if before_entry is None
                    else "delete"
                    if after_entry is None
                    else "update"
                )
                entry = after_entry or before_entry or {}
                items.append(
                    {
                        "id": f"{section}:{resource_key}",
                        "section": section,
                        "resource_type": entry.get("resource_type"),
                        "resource_id": entry.get("resource_id"),
                        "resource_key": resource_key,
                        "label": entry.get("label") or entry.get("resource_id"),
                        "operation": operation,
                        "before": before_value,
                        "after": after_value,
                        "revertible": True,
                    }
                )
        return items

    def _manifest_resource_type(self, section: str, item: Any) -> str:
        if not isinstance(item, dict):
            return section.rstrip("s")
        if section == "graph":
            kind = str(item.get("kind") or "").strip().lower()
            if kind == "claim":
                return "graph_claim"
            return "graph_node"
        if section == "calendar":
            return "calendar_event"
        if section == "conversations":
            return "conversation"
        if section == "memories":
            return "memory"
        if section == "attachments":
            return "attachment"
        return section.rstrip("s")

    def _manifest_item_label(self, section: str, item: Any, *, fallback: str) -> str:
        if not isinstance(item, dict):
            return fallback
        if section == "conversations":
            return str(item.get("display_name") or item.get("name") or fallback)
        if section == "memories":
            return str(item.get("key") or item.get("sync_id") or fallback)
        if section == "knowledge":
            return str(
                item.get("title")
                or item.get("source")
                or item.get("knowledge_id")
                or fallback
            )
        if section == "graph":
            return str(item.get("label") or item.get("predicate") or fallback)
        if section == "attachments":
            return str(item.get("filename") or item.get("content_hash") or fallback)
        if section == "calendar":
            return str(item.get("title") or item.get("event_id") or fallback)
        return fallback

    def _manifest_selection_id(self, item: Any, *, fallback: str) -> str:
        if not isinstance(item, dict):
            return fallback
        return str(item.get("original_sync_id") or item.get("sync_id") or fallback)

    def _manifest_item_detail(self, section: str, item: Any) -> str:
        if not isinstance(item, dict):
            return ""
        details: List[str] = []
        if section == "conversations":
            name = str(item.get("name") or "").strip()
            display_name = str(item.get("display_name") or "").strip()
            if name and name != display_name:
                details.append(name)
            message_count = int(item.get("message_count") or 0)
            if message_count > 0:
                details.append(
                    f"{message_count} message{'s' if message_count != 1 else ''}"
                )
        elif section == "memories":
            if item.get("archived"):
                details.append("archived")
        elif section == "knowledge":
            kind = str(item.get("kind") or "").strip()
            source = str(item.get("source") or "").strip()
            if kind:
                details.append(kind)
            if source:
                details.append(source)
        elif section == "graph":
            kind = str(item.get("kind") or "").strip()
            if kind:
                details.append(kind)
        elif section == "attachments":
            size_label = _format_byte_count(item.get("size"))
            if size_label:
                details.append(size_label)
        elif section == "calendar":
            event_id = str(item.get("event_id") or "").strip()
            title = str(item.get("title") or "").strip()
            if event_id and event_id != title:
                details.append(event_id)
        return " | ".join(detail for detail in details if detail)

    def _preview_item(
        self,
        section: str,
        *,
        status: str,
        sync_id: str,
        primary_item: Any,
        local_item: Any = None,
        remote_item: Any = None,
        baseline_available: bool = False,
        local_changed_since_sync: Optional[bool] = None,
        remote_changed_since_sync: Optional[bool] = None,
        interpretation: str = "",
    ) -> Dict[str, Any]:
        label_item = primary_item if isinstance(primary_item, dict) else {}
        local_ts = _safe_float((local_item or {}).get("updated_at"))
        remote_ts = _safe_float((remote_item or {}).get("updated_at"))
        return {
            "resource_id": sync_id,
            "selection_id": self._manifest_selection_id(primary_item, fallback=sync_id),
            "resource_type": self._manifest_resource_type(section, label_item),
            "label": self._manifest_item_label(
                section,
                label_item,
                fallback=sync_id,
            ),
            "detail": self._manifest_item_detail(section, label_item),
            "status": status,
            "local_label": self._manifest_item_label(
                section,
                local_item,
                fallback=sync_id,
            )
            if isinstance(local_item, dict)
            else "",
            "remote_label": self._manifest_item_label(
                section,
                remote_item,
                fallback=sync_id,
            )
            if isinstance(remote_item, dict)
            else "",
            "local_present": isinstance(local_item, dict),
            "remote_present": isinstance(remote_item, dict),
            "local_updated_at": local_ts or None,
            "remote_updated_at": remote_ts or None,
            "local_updated_at_label": _format_sync_timestamp(local_ts),
            "remote_updated_at_label": _format_sync_timestamp(remote_ts),
            "baseline_available": bool(baseline_available),
            "local_changed_since_sync": local_changed_since_sync,
            "remote_changed_since_sync": remote_changed_since_sync,
            "interpretation": str(interpretation or "").strip(),
        }

    def compare_manifests(
        self,
        local_manifest: Dict[str, Any],
        remote_manifest: Dict[str, Any],
        sections: Optional[Iterable[str]] = None,
        baseline: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        selected = self.normalize_sections(sections)
        comparison: List[Dict[str, Any]] = []
        local_sections = (
            local_manifest.get("sections") if isinstance(local_manifest, dict) else {}
        )
        remote_sections = (
            remote_manifest.get("sections") if isinstance(remote_manifest, dict) else {}
        )
        if not isinstance(local_sections, dict):
            local_sections = {}
        if not isinstance(remote_sections, dict):
            remote_sections = {}
        baseline_sections = (
            baseline.get("sections") if isinstance(baseline, dict) else {}
        )
        if not isinstance(baseline_sections, dict):
            baseline_sections = {}
        for section in selected:
            local_section = (
                local_sections.get(section)
                if isinstance(local_sections.get(section), dict)
                else {}
            )
            remote_section = (
                remote_sections.get(section)
                if isinstance(remote_sections.get(section), dict)
                else {}
            )
            local_items = (
                local_section.get("items") if isinstance(local_section, dict) else []
            )
            remote_items = (
                remote_section.get("items") if isinstance(remote_section, dict) else []
            )
            local_map = {
                str(item.get("sync_id")): item
                for item in local_items or []
                if isinstance(item, dict) and item.get("sync_id")
            }
            remote_map = {
                str(item.get("sync_id")): item
                for item in remote_items or []
                if isinstance(item, dict) and item.get("sync_id")
            }
            only_local = 0
            only_remote = 0
            local_newer = 0
            remote_newer = 0
            identical = 0
            local_new = 0
            remote_new = 0
            local_deleted = 0
            remote_deleted = 0
            conflicts = 0
            known_differences = 0
            preview_items: List[Dict[str, Any]] = []
            section_baseline = baseline_sections.get(section)
            baseline_items = (
                section_baseline.get("items")
                if isinstance(section_baseline, dict)
                else {}
            )
            baseline_complete = bool(
                section_baseline.get("complete")
                if isinstance(section_baseline, dict)
                else False
            )
            if not isinstance(baseline_items, dict):
                baseline_items = {}
            for sync_id in sorted(set(local_map) | set(remote_map)):
                local_item = local_map.get(sync_id)
                remote_item = remote_map.get(sync_id)
                primary_item = local_item or remote_item or {}
                selection_id = self._manifest_selection_id(
                    primary_item,
                    fallback=sync_id,
                )
                baseline_item = baseline_items.get(selection_id)
                if not isinstance(baseline_item, dict):
                    baseline_item = baseline_items.get(sync_id)
                has_baseline = isinstance(baseline_item, dict)
                if not has_baseline and baseline_complete:
                    baseline_item = {
                        "local_digest": "",
                        "remote_digest": "",
                        "local_present": False,
                        "remote_present": False,
                    }
                    has_baseline = True
                baseline_item = baseline_item if has_baseline else {}
                local_digest = (
                    sync_checkpoint_store.digest_value(local_item)
                    if local_item is not None
                    else ""
                )
                remote_digest = (
                    sync_checkpoint_store.digest_value(remote_item)
                    if remote_item is not None
                    else ""
                )
                local_changed = (
                    local_digest != str(baseline_item.get("local_digest") or "")
                    if has_baseline
                    else None
                )
                remote_changed = (
                    remote_digest != str(baseline_item.get("remote_digest") or "")
                    if has_baseline
                    else None
                )
                if local_item is None:
                    only_remote += 1
                    status = "only_remote"
                    interpretation = "untracked_presence"
                    if has_baseline:
                        base_local = str(baseline_item.get("local_digest") or "")
                        if base_local and local_changed:
                            if remote_changed:
                                status = "delete_conflict"
                                interpretation = "local_deleted_remote_changed"
                                conflicts += 1
                            else:
                                status = "local_deleted"
                                interpretation = "local_deleted_since_sync"
                                local_deleted += 1
                        elif not base_local and remote_changed:
                            status = "remote_new"
                            interpretation = "remote_created_since_sync"
                            remote_new += 1
                        else:
                            status = "known_difference"
                            interpretation = "unchanged_one_sided_state"
                            known_differences += 1
                    preview_items.append(
                        self._preview_item(
                            section,
                            status=status,
                            sync_id=sync_id,
                            primary_item=remote_item,
                            remote_item=remote_item,
                            baseline_available=has_baseline,
                            local_changed_since_sync=local_changed,
                            remote_changed_since_sync=remote_changed,
                            interpretation=interpretation,
                        )
                    )
                    continue
                if remote_item is None:
                    only_local += 1
                    status = "only_local"
                    interpretation = "untracked_presence"
                    if has_baseline:
                        base_remote = str(baseline_item.get("remote_digest") or "")
                        if base_remote and remote_changed:
                            if local_changed:
                                status = "delete_conflict"
                                interpretation = "remote_deleted_local_changed"
                                conflicts += 1
                            else:
                                status = "remote_deleted"
                                interpretation = "remote_deleted_since_sync"
                                remote_deleted += 1
                        elif not base_remote and local_changed:
                            status = "local_new"
                            interpretation = "local_created_since_sync"
                            local_new += 1
                        else:
                            status = "known_difference"
                            interpretation = "unchanged_one_sided_state"
                            known_differences += 1
                    preview_items.append(
                        self._preview_item(
                            section,
                            status=status,
                            sync_id=sync_id,
                            primary_item=local_item,
                            local_item=local_item,
                            baseline_available=has_baseline,
                            local_changed_since_sync=local_changed,
                            remote_changed_since_sync=remote_changed,
                            interpretation=interpretation,
                        )
                    )
                    continue
                local_ts = _safe_float(local_item.get("updated_at"))
                remote_ts = _safe_float(remote_item.get("updated_at"))
                if local_digest == remote_digest:
                    identical += 1
                elif has_baseline and local_changed and remote_changed:
                    conflicts += 1
                    preview_items.append(
                        self._preview_item(
                            section,
                            status="conflict",
                            sync_id=sync_id,
                            primary_item=local_item,
                            local_item=local_item,
                            remote_item=remote_item,
                            baseline_available=True,
                            local_changed_since_sync=True,
                            remote_changed_since_sync=True,
                            interpretation="both_changed_since_sync",
                        )
                    )
                elif has_baseline and local_changed:
                    local_newer += 1
                    preview_items.append(
                        self._preview_item(
                            section,
                            status="local_newer",
                            sync_id=sync_id,
                            primary_item=local_item,
                            local_item=local_item,
                            remote_item=remote_item,
                            baseline_available=True,
                            local_changed_since_sync=True,
                            remote_changed_since_sync=False,
                            interpretation="local_changed_since_sync",
                        )
                    )
                elif has_baseline and remote_changed:
                    remote_newer += 1
                    preview_items.append(
                        self._preview_item(
                            section,
                            status="remote_newer",
                            sync_id=sync_id,
                            primary_item=remote_item,
                            local_item=local_item,
                            remote_item=remote_item,
                            baseline_available=True,
                            local_changed_since_sync=False,
                            remote_changed_since_sync=True,
                            interpretation="remote_changed_since_sync",
                        )
                    )
                elif has_baseline:
                    known_differences += 1
                    preview_items.append(
                        self._preview_item(
                            section,
                            status="known_difference",
                            sync_id=sync_id,
                            primary_item=local_item,
                            local_item=local_item,
                            remote_item=remote_item,
                            baseline_available=True,
                            local_changed_since_sync=False,
                            remote_changed_since_sync=False,
                            interpretation="unchanged_known_difference",
                        )
                    )
                elif local_ts > remote_ts:
                    local_newer += 1
                    preview_items.append(
                        self._preview_item(
                            section,
                            status="local_newer",
                            sync_id=sync_id,
                            primary_item=local_item,
                            local_item=local_item,
                            remote_item=remote_item,
                        )
                    )
                else:
                    remote_newer += 1
                    preview_items.append(
                        self._preview_item(
                            section,
                            status="remote_newer",
                            sync_id=sync_id,
                            primary_item=remote_item,
                            local_item=local_item,
                            remote_item=remote_item,
                        )
                    )
            comparison.append(
                {
                    "key": section,
                    "label": SYNC_SECTION_LABELS[section],
                    "local_count": len(local_map),
                    "remote_count": len(remote_map),
                    "only_local": only_local,
                    "only_remote": only_remote,
                    "local_newer": local_newer,
                    "remote_newer": remote_newer,
                    "identical": identical,
                    "local_new": local_new,
                    "remote_new": remote_new,
                    "local_deleted": local_deleted,
                    "remote_deleted": remote_deleted,
                    "conflicts": conflicts,
                    "known_differences": known_differences,
                    "baseline_available": bool(baseline_items),
                    "change_count": len(preview_items),
                    "selected_by_default": bool(preview_items),
                    "items": preview_items[:12],
                    "all_items": preview_items,
                }
            )
        return comparison

    def normalize_item_selections(
        self,
        sections: Optional[Iterable[str]],
        selections: Any,
    ) -> Dict[str, List[str]]:
        selected_sections = self.normalize_sections(sections)
        if not isinstance(selections, dict):
            return {}
        normalized: Dict[str, List[str]] = {}
        for section in selected_sections:
            raw_items = selections.get(section)
            if not isinstance(raw_items, Iterable) or isinstance(
                raw_items, (str, bytes)
            ):
                continue
            seen: set[str] = set()
            chosen: List[str] = []
            for item in raw_items:
                sync_id = str(item or "").strip()
                if not sync_id or sync_id in seen:
                    continue
                seen.add(sync_id)
                chosen.append(sync_id)
            if chosen:
                normalized[section] = chosen
        return normalized

    def _snapshot_record_sync_id(self, section: str, record: Any) -> str:
        if not isinstance(record, dict):
            return ""
        if section == "graph":
            node_id = str(record.get("node_id") or "").strip()
            if node_id:
                return f"node:{node_id}"
            claim_id = str(record.get("claim_id") or "").strip()
            if claim_id:
                return f"claim:{claim_id}"
            return ""
        return str(
            record.get("sync_id")
            or record.get("knowledge_id")
            or record.get("content_hash")
            or record.get("event_id")
            or record.get("key")
            or ""
        ).strip()

    def filter_snapshot_by_item_selections(
        self,
        snapshot: Dict[str, Any],
        item_selections: Optional[Dict[str, List[str]]] = None,
    ) -> Dict[str, Any]:
        if not item_selections or not isinstance(snapshot, dict):
            return snapshot
        filtered = copy.deepcopy(snapshot)
        sections = filtered.get("sections")
        if not isinstance(sections, dict):
            return filtered
        for section, selected_items in item_selections.items():
            payload = sections.get(section)
            if payload is None:
                continue
            selected_ids = {
                str(item_id or "").strip()
                for item_id in selected_items
                if str(item_id or "").strip()
            }
            if section == "graph" and isinstance(payload, dict):
                selected_node_ids = {
                    item_id.partition(":")[2]
                    for item_id in selected_ids
                    if item_id.startswith("node:")
                }
                selected_claim_ids = {
                    item_id.partition(":")[2]
                    for item_id in selected_ids
                    if item_id.startswith("claim:")
                }
                next_claims: List[Dict[str, Any]] = []
                for claim in payload.get("claims") or []:
                    if not isinstance(claim, dict):
                        continue
                    claim_id = str(claim.get("claim_id") or "").strip()
                    if not claim_id or claim_id not in selected_claim_ids:
                        continue
                    next_claims.append(claim)
                    for role in claim.get("roles") or []:
                        if not isinstance(role, dict):
                            continue
                        node_id = str(role.get("node_id") or "").strip()
                        if node_id:
                            selected_node_ids.add(node_id)
                payload["claims"] = next_claims
                payload["nodes"] = [
                    node
                    for node in payload.get("nodes") or []
                    if isinstance(node, dict)
                    and str(node.get("node_id") or "").strip() in selected_node_ids
                ]
                continue
            if isinstance(payload, list):
                selected_records: List[Dict[str, Any]] = []
                existing_ids: set[str] = set()
                for record in payload:
                    record_id = self._snapshot_record_sync_id(section, record)
                    if record_id:
                        existing_ids.add(record_id)
                    if record_id in selected_ids and isinstance(record, dict):
                        selected_records.append(record)
                sections[section] = selected_records
                missing_ids = sorted(selected_ids - existing_ids)
                if missing_ids:
                    deletions = filtered.setdefault("deletions", {})
                    if isinstance(deletions, dict):
                        deletions[section] = missing_ids
                continue
            if isinstance(payload, dict):
                record_id = self._snapshot_record_sync_id(section, payload)
                sections[section] = (
                    payload if record_id and record_id in selected_ids else {}
                )
        return filtered

    def _snapshot_deletion_ids(
        self,
        snapshot: Dict[str, Any],
    ) -> Dict[str, List[str]]:
        raw_deletions = snapshot.get("deletions") if isinstance(snapshot, dict) else {}
        if not isinstance(raw_deletions, dict):
            return {}
        normalized: Dict[str, List[str]] = {}
        for section in self.normalize_sections(raw_deletions.keys()):
            raw_ids = raw_deletions.get(section)
            if not isinstance(raw_ids, Iterable) or isinstance(raw_ids, (str, bytes)):
                continue
            seen: set[str] = set()
            ids: List[str] = []
            for item_id in raw_ids:
                clean_id = str(item_id or "").strip()
                if not clean_id or clean_id in seen:
                    continue
                seen.add(clean_id)
                ids.append(clean_id)
            if ids:
                normalized[section] = ids
        return normalized

    def _conversation_name_for_sync_id(self, sync_id: str) -> str:
        needle = str(sync_id or "").strip()
        if not needle:
            return ""
        for entry in conversation_store.list_conversations(include_metadata=True):
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            if str(entry.get("id") or "").strip() == needle:
                return name
            if needle in {name, f"name:{name}"}:
                return name
        return ""

    def _delete_attachment_for_sync_id(self, sync_id: str) -> Dict[str, Any]:
        content_hash = str(sync_id or "").strip()
        if not _is_valid_attachment_hash(content_hash):
            return {
                "status": "failed",
                "deleted": False,
                "content_hash": content_hash,
                "files_deleted": 0,
                "metadata_deleted": False,
                "errors": ["invalid_attachment_id"],
            }
        files_deleted = 0
        metadata_deleted = False
        errors: List[str] = []
        with attachment_metadata_lock(BLOBS_DIR, content_hash):
            meta = _load_attachment_meta(content_hash)
            metadata_path = BLOBS_DIR / f"{content_hash}.json"
            metadata_exists = metadata_path.exists()
            filename = _safe_attachment_filename(meta.get("filename"), content_hash)
            target = _resolve_attachment_target(content_hash, filename=filename)
            file_candidates: List[Path] = []
            seen_candidates: set[str] = set()
            for candidate in (target, BLOBS_DIR / content_hash):
                if candidate is None or not candidate.exists():
                    continue
                candidate_key = str(candidate.resolve())
                if candidate_key in seen_candidates:
                    continue
                seen_candidates.add(candidate_key)
                file_candidates.append(candidate)
            if not file_candidates and not metadata_exists:
                return {
                    "status": "missing",
                    "deleted": False,
                    "content_hash": content_hash,
                    "files_deleted": 0,
                    "metadata_deleted": False,
                    "errors": [],
                }
            for candidate in file_candidates:
                try:
                    candidate.unlink()
                    files_deleted += 1
                except Exception:
                    errors.append("file_delete_failed")
                    logger.debug(
                        "Failed to delete synced attachment file", exc_info=True
                    )
            # The sidecar is the recovery record. Keep it intact whenever any
            # file could not be removed so a retry can resolve the same target.
            if errors:
                return {
                    "status": "partial" if files_deleted else "failed",
                    "deleted": False,
                    "content_hash": content_hash,
                    "files_deleted": files_deleted,
                    "metadata_deleted": False,
                    "errors": errors,
                }
        sources = {f"image:{content_hash}"}
        namespace = _coerce_relative_files_path(
            str(meta.get("source_sync_namespace") or "")
        )
        if namespace:
            sources.add(f"{namespace}/image:{content_hash}")
        for source in sources:
            try:
                knowledge_store_module.KnowledgeStore().delete_source(source)
            except Exception:
                errors.append("knowledge_mirror_delete_failed")
                logger.debug(
                    "Failed to delete attachment knowledge mirror", exc_info=True
                )
            for getter in (
                rag_provider_module.get_rag_service,
                rag_provider_module.get_clip_rag_service,
            ):
                try:
                    service = getter(raise_http=False)
                    if service is not None:
                        service.delete_source(source)
                except Exception:
                    errors.append("retrieval_mirror_delete_failed")
                    logger.debug(
                        "Failed to delete attachment retrieval mirror",
                        exc_info=True,
                    )
        if errors:
            try:
                _mutate_attachment_meta(
                    content_hash,
                    lambda current: {
                        **current,
                        "deletion_status": "cleanup_pending",
                        "cleanup_failed": list(dict.fromkeys(errors)),
                        "metadata_updated_at": _now_iso(),
                    },
                )
            except Exception:
                errors.append("cleanup_state_write_failed")
            return {
                "status": "partial",
                "deleted": False,
                "content_hash": content_hash,
                "files_deleted": files_deleted,
                "metadata_deleted": False,
                "errors": errors,
            }
        # Delete the sidecar last. Until file and mirror cleanup both succeed it
        # remains the durable retry record, including namespaced mirror sources.
        with attachment_metadata_lock(BLOBS_DIR, content_hash):
            latest_meta = _load_attachment_meta(content_hash)
            latest_filename = _safe_attachment_filename(
                latest_meta.get("filename"), content_hash
            )
            latest_target = _resolve_attachment_target(
                content_hash,
                filename=latest_filename,
            )
            if latest_meta != meta:
                errors.append("attachment_metadata_changed")
            elif (latest_target is not None and latest_target.exists()) or (
                BLOBS_DIR / content_hash
            ).exists():
                errors.append("attachment_reappeared")
            elif metadata_path.exists():
                try:
                    delete_attachment_metadata(BLOBS_DIR, content_hash)
                    metadata_deleted = True
                except Exception:
                    errors.append("metadata_delete_failed")
                    logger.debug(
                        "Failed to delete synced attachment metadata",
                        exc_info=True,
                    )
        return {
            "status": "partial" if errors else "deleted",
            "deleted": not errors,
            "content_hash": content_hash,
            "files_deleted": files_deleted,
            "metadata_deleted": metadata_deleted,
            "errors": errors,
        }

    def _delete_section_items(
        self, section: str, sync_ids: List[str]
    ) -> Dict[str, Any]:
        deleted_ids: List[str] = []
        skipped_ids: List[str] = []
        failed_ids: List[str] = []
        partial_ids: List[str] = []
        if not sync_ids:
            return {"deleted": 0, "skipped": 0, "deleted_ids": []}
        if section == "conversations":
            for sync_id in sync_ids:
                name = self._conversation_name_for_sync_id(sync_id)
                if not name:
                    skipped_ids.append(sync_id)
                    continue
                conversation_store.delete_conversation(name)
                deleted_ids.append(sync_id)
        elif section == "memories":
            previous = memory_store.load()
            store = dict(previous)
            requested = list(dict.fromkeys(sync_ids))
            removed = set(requested).intersection(previous)
            for sync_id in removed:
                store.pop(sync_id, None)
            if removed:
                memory_store.save(store, previous=previous)
            for sync_id in requested:
                try:
                    cleaned = knowledge_store_module.KnowledgeStore().delete_source(
                        f"memory:{sync_id}"
                    )
                except Exception:
                    partial_ids.append(sync_id)
                    logger.debug(
                        "Failed to delete memory knowledge mirror", exc_info=True
                    )
                else:
                    if sync_id in removed or cleaned:
                        deleted_ids.append(sync_id)
                    else:
                        skipped_ids.append(sync_id)
        elif section == "knowledge":
            store = knowledge_store_module.KnowledgeStore()
            for sync_id in sync_ids:
                if store.delete_identifier(sync_id):
                    deleted_ids.append(sync_id)
                else:
                    skipped_ids.append(sync_id)
        elif section == "attachments":
            for sync_id in sync_ids:
                outcome = self._delete_attachment_for_sync_id(sync_id)
                status = str(outcome.get("status") or "failed")
                if status == "deleted":
                    deleted_ids.append(sync_id)
                elif status == "partial":
                    partial_ids.append(sync_id)
                elif status == "failed":
                    failed_ids.append(sync_id)
                else:
                    skipped_ids.append(sync_id)
        elif section == "calendar":
            current = set(calendar_store.list_events())
            try:
                work_runs = WorkRunStore(app_config.load_config())
            except Exception:
                logger.exception(
                    "Calendar sync deletion could not inspect active Activity runs"
                )
                work_runs = None
            for sync_id in sync_ids:
                if sync_id not in current:
                    skipped_ids.append(sync_id)
                    continue

                try:
                    if work_runs is None:
                        raise calendar_store.CalendarEventActiveRunError(sync_id)
                    delete_calendar_event_with_receipts(work_runs, sync_id)
                except calendar_store.CalendarEventActiveRunError:
                    failed_ids.append(sync_id)
                    continue
                deleted_ids.append(sync_id)
                try:
                    knowledge_store_module.KnowledgeStore().delete_source(
                        f"calendar_event:{sync_id}"
                    )
                except Exception:
                    logger.debug(
                        "Failed to delete calendar knowledge mirror", exc_info=True
                    )
        else:
            skipped_ids.extend(sync_ids)
        result: Dict[str, Any] = {
            "deleted": len(deleted_ids),
            "skipped": len(skipped_ids),
            "deleted_ids": deleted_ids,
        }
        if skipped_ids:
            result["skipped_ids"] = skipped_ids
        if failed_ids:
            result["failed"] = len(failed_ids)
            result["failed_ids"] = failed_ids
        if partial_ids:
            result["partial"] = len(partial_ids)
            result["partial_ids"] = partial_ids
        return result

    def merge_snapshot(
        self,
        snapshot: Dict[str, Any],
        *,
        link_to_source: bool = False,
        source_namespace: Optional[str] = None,
        source_label: Optional[str] = None,
        target_namespace: Optional[str] = None,
    ) -> Dict[str, Any]:
        sections = snapshot.get("sections") if isinstance(snapshot, dict) else {}
        if not isinstance(sections, dict):
            raise ValueError("Snapshot payload is invalid")
        snapshot_instance = (
            snapshot.get("instance")
            if isinstance(snapshot.get("instance"), dict)
            else {}
        )
        source_label_value = (
            source_label
            or snapshot_instance.get("display_name")
            or snapshot_instance.get("hostname")
        )
        source_namespace_value = source_namespace or snapshot_instance.get(
            "source_namespace"
        )
        effective_namespace = _coerce_relative_files_path(target_namespace or "")
        if not effective_namespace and any(
            section in SYNC_SOURCE_LINK_SECTIONS for section in sections
        ):
            effective_namespace = self.resolve_source_namespace(
                link_to_source=link_to_source,
                source_namespace=source_namespace_value,
                source_label=source_label_value,
            )
        working_snapshot = self.annotate_snapshot_provenance(
            snapshot,
            source_namespace=source_namespace_value,
            source_label=source_label_value,
            rewrite_attachment_paths=not bool(effective_namespace),
            preserve_namespace=bool(effective_namespace),
        )
        sections = working_snapshot.get("sections") or {}
        snapshot_instance = (
            working_snapshot.get("instance")
            if isinstance(working_snapshot.get("instance"), dict)
            else snapshot_instance
        )
        if effective_namespace:
            working_snapshot = self.namespace_snapshot(
                working_snapshot,
                namespace=effective_namespace,
                source_label=source_label_value,
            )
            sections = working_snapshot.get("sections") or {}
        deletion_ids = self._snapshot_deletion_ids(working_snapshot)
        result: Dict[str, Any] = {
            "applied_at": _now_iso(),
            "sections": {},
            "notes": [],
            "effective_namespace": effective_namespace or None,
        }
        section_keys = list(sections.keys()) + list(deletion_ids.keys())
        for section in self.normalize_sections(section_keys):
            payload = sections.get(section)
            merged = (
                self._merge_section(section, payload)
                if payload is not None
                else {"applied": 0, "skipped": 0}
            )
            section_deletions = self._delete_section_items(
                section,
                deletion_ids.get(section) or [],
            )
            if any(
                section_deletions.get(key)
                for key in ("deleted", "skipped", "failed", "partial")
            ):
                merged["deleted"] = int(section_deletions.get("deleted") or 0)
                merged["delete_skipped"] = int(section_deletions.get("skipped") or 0)
                merged["delete_failed"] = int(section_deletions.get("failed") or 0)
                merged["delete_partial"] = int(section_deletions.get("partial") or 0)
                merged["deleted_ids"] = section_deletions.get("deleted_ids") or []
                if section_deletions.get("skipped_ids"):
                    merged["delete_skipped_ids"] = section_deletions["skipped_ids"]
                if section_deletions.get("failed_ids"):
                    merged["delete_failed_ids"] = section_deletions["failed_ids"]
                if section_deletions.get("partial_ids"):
                    merged["delete_partial_ids"] = section_deletions["partial_ids"]
            result["sections"][section] = merged
            notes = merged.get("notes")
            if isinstance(notes, list):
                result["notes"].extend(str(note) for note in notes if note)
        return result

    def _manifest_items_for_section(self, section: str) -> List[Dict[str, Any]]:
        if section == "conversations":
            return self._conversation_manifest()
        if section == "memories":
            return self._memory_manifest()
        if section == "knowledge":
            return self._knowledge_manifest()
        if section == "graph":
            return self._graph_manifest()
        if section == "attachments":
            return self._attachment_manifest()
        if section == "calendar":
            return self._calendar_manifest()
        if section == "settings":
            return self._settings_manifest()
        return []

    def _snapshot_for_section(self, section: str) -> Any:
        if section == "conversations":
            return self._conversation_snapshot()
        if section == "memories":
            return self._memory_snapshot()
        if section == "knowledge":
            return self._knowledge_snapshot()
        if section == "graph":
            return self._graph_snapshot()
        if section == "attachments":
            return self._attachment_snapshot()
        if section == "calendar":
            return self._calendar_snapshot()
        if section == "settings":
            return self._settings_snapshot()
        return []

    def _merge_section(self, section: str, payload: Any) -> Dict[str, Any]:
        if section == "conversations":
            return self._merge_conversations(payload)
        if section == "memories":
            return self._merge_memories(payload)
        if section == "knowledge":
            return self._merge_knowledge(payload)
        if section == "graph":
            return self._merge_graph(payload)
        if section == "attachments":
            return self._merge_attachments(payload)
        if section == "calendar":
            return self._merge_calendar(payload)
        if section == "settings":
            return self._merge_settings(payload)
        return {"applied": 0, "skipped": 0}

    def _conversation_manifest(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for entry in conversation_store.list_conversations(include_metadata=True):
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            sync_id = str(entry.get("id") or f"name:{name}")
            items.append(
                {
                    "sync_id": sync_id,
                    "name": name,
                    "display_name": entry.get("display_name") or name,
                    "source_sync_namespace": entry.get("source_sync_namespace") or "",
                    "updated_at": _coerce_timestamp(entry.get("updated_at")),
                    "message_count": int(entry.get("message_count") or 0),
                    "sensitivity": str(
                        entry.get("sensitivity")
                        or conversation_store.conversation_privacy_to_sensitivity(
                            entry.get("privacy_mode")
                        )
                    )
                    .strip()
                    .lower(),
                }
            )
        return items

    def _conversation_snapshot(
        self, *, include_runtime_authority: bool = False
    ) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for entry in conversation_store.list_conversations(include_metadata=True):
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            with conversation_store._METADATA_LOCK:
                metadata = conversation_store.get_metadata(name)
                messages = conversation_store.load_conversation(name)
            if not include_runtime_authority:
                metadata.pop(conversation_store.SERVER_RUNTIME_RECEIPTS_KEY, None)
                for message in messages:
                    if not isinstance(message, dict):
                        continue
                    message_metadata = message.get("metadata")
                    if isinstance(message_metadata, dict):
                        message_metadata.pop("capability_scope", None)
                        if not message_metadata:
                            message.pop("metadata", None)
                    tools = message.get("tools")
                    if not isinstance(tools, list):
                        continue
                    for tool in tools:
                        if not isinstance(tool, dict):
                            continue
                        tool.pop("server_recorded", None)
                        tool[conversation_store.CLIENT_SAVED_TOOL_MARKER] = True
            records.append(
                {
                    "sync_id": str(metadata.get("id") or f"name:{name}"),
                    "name": name,
                    "metadata": metadata,
                    "messages": messages,
                    **(
                        {"_trusted_local_restore": True}
                        if include_runtime_authority
                        else {}
                    ),
                }
            )
        return records

    def _merge_conversations(self, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, list):
            return {"applied": 0, "skipped": 0}
        local_entries = conversation_store.list_conversations(include_metadata=True)
        local_by_id: Dict[str, Dict[str, Any]] = {}
        local_by_name: Dict[str, Dict[str, Any]] = {}
        for entry in local_entries:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            local_by_name[name] = entry
            if entry.get("id"):
                local_by_id[str(entry["id"])] = entry
        applied = 0
        skipped = 0
        renamed = 0
        conflicts = 0
        for record in payload:
            if not isinstance(record, dict):
                continue
            name = str(record.get("name") or "").strip()
            metadata = (
                dict(record.get("metadata"))
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            messages = (
                list(record.get("messages"))
                if isinstance(record.get("messages"), list)
                else []
            )
            if not name:
                continue
            sync_id = str(metadata.get("id") or record.get("sync_id") or f"name:{name}")
            incoming_ts = _coerce_timestamp(metadata.get("updated_at"))
            current = local_by_id.get(sync_id) or local_by_name.get(name)
            current_ts = _coerce_timestamp((current or {}).get("updated_at"))
            if current and current_ts > incoming_ts and incoming_ts > 0:
                skipped += 1
                continue
            current_name = str((current or {}).get("name") or "").strip()
            target_name = name
            occupying = local_by_name.get(target_name)
            if (
                occupying
                and str(occupying.get("id") or "") != sync_id
                and target_name != current_name
            ):
                target_name = f"{target_name} ({sync_id[:8]})"
                conflicts += 1
            if current_name and current_name != target_name:
                conversation_store.rename_conversation(current_name, target_name)
                local_by_name.pop(current_name, None)
                renamed += 1
            _write_conversation_snapshot(
                name=target_name,
                messages=messages,
                metadata=metadata,
            )
            refreshed = conversation_store.get_metadata(target_name)
            local_by_name[target_name] = {
                "name": target_name,
                "id": refreshed.get("id"),
                "updated_at": refreshed.get("updated_at"),
            }
            local_by_id[str(refreshed.get("id") or sync_id)] = local_by_name[
                target_name
            ]
            applied += 1
        notes: List[str] = []
        if conflicts:
            notes.append(
                "Some conversation titles already existed locally, so synced copies were renamed with a short id suffix."
            )
        return {
            "applied": applied,
            "skipped": skipped,
            "renamed": renamed,
            "conflicts": conflicts,
            "notes": notes,
        }

    def _memory_manifest(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for key, payload in memory_store.load().items():
            item = payload if isinstance(payload, dict) else {"value": payload}
            items.append(
                {
                    "sync_id": str(key),
                    "key": str(key),
                    "source_sync_namespace": item.get("source_sync_namespace") or "",
                    "source_sync_relative_path": str(
                        item.get("source_sync_relative_path")
                        or item.get("source_path")
                        or item.get("root_source")
                        or ""
                    ).strip(),
                    "updated_at": _coerce_timestamp(item.get("updated_at")),
                    "archived": bool(item.get("archived")),
                    "sensitivity": str(item.get("sensitivity") or "").strip().lower(),
                }
            )
        return items

    def _memory_snapshot(self) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for key, payload in memory_store.load().items():
            records.append(
                {
                    "sync_id": str(key),
                    "key": str(key),
                    "payload": payload,
                }
            )
        return records

    def _merge_memories(self, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, list):
            return {"applied": 0, "skipped": 0}
        previous = memory_store.load()
        store = dict(previous)
        applied = 0
        skipped = 0
        for record in payload:
            if not isinstance(record, dict):
                continue
            key = str(record.get("key") or record.get("sync_id") or "").strip()
            if not key:
                continue
            incoming = record.get("payload")
            current = store.get(key)
            current_item = current if isinstance(current, dict) else {"value": current}
            incoming_item = (
                incoming if isinstance(incoming, dict) else {"value": incoming}
            )
            current_ts = _coerce_timestamp(current_item.get("updated_at"))
            incoming_ts = _coerce_timestamp(incoming_item.get("updated_at"))
            if current is not None and current_ts > incoming_ts and incoming_ts > 0:
                skipped += 1
                continue
            store[key] = incoming
            applied += 1
        if applied:
            memory_store.save(store, previous=previous)
        return {"applied": applied, "skipped": skipped}

    def _knowledge_manifest(self) -> List[Dict[str, Any]]:
        records = self._knowledge_records()
        items: List[Dict[str, Any]] = []
        for item in records:
            metadata = (
                item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            )
            items.append(
                {
                    "sync_id": item["knowledge_id"],
                    "knowledge_id": item["knowledge_id"],
                    "source": item["source"],
                    "root_source": str(
                        metadata.get("root_source") or item.get("source") or ""
                    ).strip(),
                    "relative_path": str(
                        metadata.get("relative_path")
                        or metadata.get("source_path")
                        or metadata.get("source")
                        or item.get("source")
                        or ""
                    ).strip(),
                    "source_path": str(
                        metadata.get("source_path")
                        or metadata.get("source")
                        or item.get("source")
                        or ""
                    ).strip(),
                    "kind": item["kind"],
                    "title": item.get("title"),
                    "source_sync_namespace": str(
                        metadata.get("source_sync_namespace") or ""
                    ).strip(),
                    "updated_at": _safe_float(item["updated_at"]),
                    "sensitivity": str(metadata.get("sensitivity") or "")
                    .strip()
                    .lower(),
                }
            )
        return items

    def _knowledge_snapshot(self) -> List[Dict[str, Any]]:
        return [
            project_knowledge_record(record) for record in self._knowledge_records()
        ]

    def _knowledge_records(self) -> List[Dict[str, Any]]:
        knowledge_store_module.KnowledgeStore()
        target = knowledge_store_module.resolve_path()
        with sqlite3.connect(str(target)) as conn:
            conn.row_factory = sqlite3.Row
            item_rows = conn.execute(
                """
                SELECT knowledge_id, source, kind, title, text, summary_text,
                       metadata_json, version, created_at, updated_at
                FROM knowledge_items
                ORDER BY updated_at DESC, knowledge_id ASC
                """
            ).fetchall()
            chunk_rows = conn.execute(
                """
                SELECT chunk_id, knowledge_id, chunk_index, chunk_count, source,
                       root_source, text, metadata_json, embedding_model,
                       created_at, updated_at
                FROM knowledge_chunks
                ORDER BY knowledge_id ASC, chunk_index ASC
                """
            ).fetchall()
        chunks_by_item: Dict[str, List[Dict[str, Any]]] = {}
        for row in chunk_rows:
            metadata = knowledge_store_module._safe_json_loads(row["metadata_json"])
            payload = {
                "chunk_id": row["chunk_id"],
                "knowledge_id": row["knowledge_id"],
                "chunk_index": int(row["chunk_index"]),
                "chunk_count": int(row["chunk_count"]),
                "source": row["source"],
                "root_source": row["root_source"],
                "text": row["text"],
                "metadata": metadata,
                "embedding_model": row["embedding_model"],
                "created_at": float(row["created_at"]),
                "updated_at": float(row["updated_at"]),
            }
            chunks_by_item.setdefault(str(row["knowledge_id"]), []).append(payload)
        records: List[Dict[str, Any]] = []
        for row in item_rows:
            metadata = knowledge_store_module._safe_json_loads(row["metadata_json"])
            records.append(
                {
                    "sync_id": row["knowledge_id"],
                    "knowledge_id": row["knowledge_id"],
                    "source": row["source"],
                    "kind": row["kind"],
                    "title": row["title"],
                    "text": row["text"],
                    "summary_text": row["summary_text"],
                    "metadata": metadata,
                    "version": int(row["version"] or 1),
                    "created_at": float(row["created_at"]),
                    "updated_at": float(row["updated_at"]),
                    "chunks": chunks_by_item.get(str(row["knowledge_id"]), []),
                }
            )
        return records

    def _merge_knowledge(self, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, list):
            return {"applied": 0, "skipped": 0}
        knowledge_store_module.KnowledgeStore()
        target = knowledge_store_module.resolve_path()
        applied = 0
        skipped = 0
        with sqlite3.connect(str(target)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            for record in payload:
                if not isinstance(record, dict):
                    continue
                record = project_knowledge_record(record)
                knowledge_id = str(
                    record.get("knowledge_id") or record.get("sync_id") or ""
                ).strip()
                source = str(record.get("source") or "").strip()
                if not knowledge_id or not source:
                    continue
                incoming_ts = _safe_float(record.get("updated_at"))
                current = conn.execute(
                    """
                    SELECT knowledge_id, updated_at
                    FROM knowledge_items
                    WHERE knowledge_id = ?
                    """,
                    (knowledge_id,),
                ).fetchone()
                current_ts = _safe_float(current["updated_at"]) if current else 0.0
                source_row = conn.execute(
                    """
                    SELECT knowledge_id, updated_at
                    FROM knowledge_items
                    WHERE source = ?
                    """,
                    (source,),
                ).fetchone()
                if current is not None and current_ts > incoming_ts and incoming_ts > 0:
                    skipped += 1
                    continue
                if (
                    source_row is not None
                    and str(source_row["knowledge_id"]) != knowledge_id
                ):
                    source_ts = _safe_float(source_row["updated_at"])
                    if source_ts > incoming_ts and incoming_ts > 0:
                        skipped += 1
                        continue
                    conn.execute(
                        "DELETE FROM knowledge_items WHERE knowledge_id = ?",
                        (str(source_row["knowledge_id"]),),
                    )
                conn.execute(
                    """
                    INSERT INTO knowledge_items (
                        knowledge_id, source, kind, title, text, summary_text,
                        metadata_json, version, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(knowledge_id) DO UPDATE SET
                        source=excluded.source,
                        kind=excluded.kind,
                        title=excluded.title,
                        text=excluded.text,
                        summary_text=excluded.summary_text,
                        metadata_json=excluded.metadata_json,
                        version=excluded.version,
                        created_at=excluded.created_at,
                        updated_at=excluded.updated_at
                    """,
                    (
                        knowledge_id,
                        source,
                        str(record.get("kind") or "document"),
                        record.get("title"),
                        str(record.get("text") or ""),
                        record.get("summary_text"),
                        _json_dumps(record.get("metadata") or {}),
                        int(record.get("version") or 1),
                        _safe_float(record.get("created_at")),
                        incoming_ts,
                    ),
                )
                conn.execute(
                    "DELETE FROM knowledge_chunks WHERE knowledge_id = ?",
                    (knowledge_id,),
                )
                for chunk in record.get("chunks") or []:
                    if not isinstance(chunk, dict):
                        continue
                    conn.execute(
                        """
                        INSERT INTO knowledge_chunks (
                            chunk_id, knowledge_id, chunk_index, chunk_count, source,
                            root_source, text, metadata_json, embedding_model,
                            created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(chunk.get("chunk_id") or ""),
                            knowledge_id,
                            int(chunk.get("chunk_index") or 0),
                            int(chunk.get("chunk_count") or 1),
                            str(chunk.get("source") or source),
                            str(chunk.get("root_source") or source),
                            str(chunk.get("text") or ""),
                            _json_dumps(chunk.get("metadata") or {}),
                            chunk.get("embedding_model"),
                            _safe_float(chunk.get("created_at")),
                            _safe_float(chunk.get("updated_at")),
                        ),
                    )
                applied += 1
            conn.commit()
        notes: List[str] = []
        if applied:
            notes.append("Knowledge rows were synced into the canonical SQLite store.")
        return {"applied": applied, "skipped": skipped, "notes": notes}

    def _graph_manifest(self) -> List[Dict[str, Any]]:
        snapshot = self._graph_snapshot()
        items: List[Dict[str, Any]] = []
        for node in snapshot.get("nodes", []):
            if not isinstance(node, dict):
                continue
            attributes = (
                node.get("attributes")
                if isinstance(node.get("attributes"), dict)
                else {}
            )
            items.append(
                {
                    "sync_id": f"node:{node.get('node_id')}",
                    "kind": "node",
                    "source_sync_namespace": str(
                        attributes.get("source_sync_namespace") or ""
                    ).strip(),
                    "updated_at": _safe_float(node.get("updated_at")),
                    "node_id": str(node.get("node_id") or "").strip(),
                    "source_ref": str(
                        attributes.get("source_ref")
                        or attributes.get("source")
                        or attributes.get("root_source")
                        or ""
                    ).strip(),
                    "source_path": str(attributes.get("source_path") or "").strip(),
                    "sensitivity": str(attributes.get("sensitivity") or "")
                    .strip()
                    .lower(),
                    "label": node.get("canonical_name")
                    or node.get("node_type")
                    or node.get("node_id"),
                }
            )
        for claim in snapshot.get("claims", []):
            if not isinstance(claim, dict):
                continue
            metadata = (
                claim.get("metadata") if isinstance(claim.get("metadata"), dict) else {}
            )
            items.append(
                {
                    "sync_id": f"claim:{claim.get('claim_id')}",
                    "kind": "claim",
                    "source_sync_namespace": str(
                        metadata.get("source_sync_namespace") or ""
                    ).strip(),
                    "updated_at": _safe_float(claim.get("updated_at")),
                    "claim_id": str(claim.get("claim_id") or "").strip(),
                    "source_ref": str(
                        claim.get("source_ref")
                        or metadata.get("source")
                        or metadata.get("root_source")
                        or ""
                    ).strip(),
                    "source_path": str(metadata.get("source_path") or "").strip(),
                    "sensitivity": str(metadata.get("sensitivity") or "")
                    .strip()
                    .lower(),
                    "label": claim.get("predicate") or claim.get("claim_id"),
                }
            )
        return items

    def _graph_snapshot(self) -> Dict[str, Any]:
        graph_store_module.GraphStore()
        target = graph_store_module.resolve_path()
        with sqlite3.connect(str(target)) as conn:
            conn.row_factory = sqlite3.Row
            node_rows = conn.execute(
                """
                SELECT node_id, node_kind, node_type, canonical_name, summary_text,
                       attributes_json, status, created_at, updated_at
                FROM graph_nodes
                ORDER BY updated_at DESC, node_id ASC
                """
            ).fetchall()
            claim_rows = conn.execute(
                """
                SELECT claim_id, claim_type, predicate, status, epistemic_status,
                       confidence, valid_from, valid_to, occurred_at, source_kind,
                       source_ref, metadata_json, created_at, updated_at
                FROM graph_claims
                ORDER BY updated_at DESC, claim_id ASC
                """
            ).fetchall()
            role_rows = conn.execute(
                """
                SELECT claim_id, role_name, ordinal, node_id, value_json, metadata_json
                FROM graph_claim_roles
                ORDER BY claim_id ASC, ordinal ASC, role_name ASC
                """
            ).fetchall()
        roles_by_claim: Dict[str, List[Dict[str, Any]]] = {}
        for role in role_rows:
            roles_by_claim.setdefault(str(role["claim_id"]), []).append(
                {
                    "role_name": role["role_name"],
                    "ordinal": int(role["ordinal"]),
                    "node_id": role["node_id"],
                    "value": graph_store_module._json_loads_any(role["value_json"]),
                    "value_present": role["value_json"] is not None,
                    "metadata": graph_store_module._json_loads(role["metadata_json"]),
                }
            )
        return {
            "nodes": [
                {
                    "node_id": row["node_id"],
                    "node_kind": row["node_kind"],
                    "node_type": row["node_type"],
                    "canonical_name": row["canonical_name"],
                    "summary_text": row["summary_text"],
                    "attributes": graph_store_module._json_loads(
                        row["attributes_json"]
                    ),
                    "status": row["status"],
                    "created_at": float(row["created_at"]),
                    "updated_at": float(row["updated_at"]),
                }
                for row in node_rows
            ],
            "claims": [
                {
                    "claim_id": row["claim_id"],
                    "claim_type": row["claim_type"],
                    "predicate": row["predicate"],
                    "status": row["status"],
                    "epistemic_status": row["epistemic_status"],
                    "confidence": float(row["confidence"]),
                    "valid_from": row["valid_from"],
                    "valid_to": row["valid_to"],
                    "occurred_at": row["occurred_at"],
                    "source_kind": row["source_kind"],
                    "source_ref": row["source_ref"],
                    "metadata": graph_store_module._json_loads(row["metadata_json"]),
                    "created_at": float(row["created_at"]),
                    "updated_at": float(row["updated_at"]),
                    "roles": roles_by_claim.get(str(row["claim_id"]), []),
                }
                for row in claim_rows
            ],
        }

    def _merge_graph(self, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"applied": 0, "skipped": 0}
        graph_store_module.GraphStore()
        target = graph_store_module.resolve_path()
        applied = 0
        skipped = 0
        with sqlite3.connect(str(target)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            for node in payload.get("nodes") or []:
                if not isinstance(node, dict):
                    continue
                node_id = str(node.get("node_id") or "").strip()
                if not node_id:
                    continue
                incoming_ts = _safe_float(node.get("updated_at"))
                current = conn.execute(
                    "SELECT updated_at FROM graph_nodes WHERE node_id = ?",
                    (node_id,),
                ).fetchone()
                current_ts = _safe_float(current["updated_at"]) if current else 0.0
                if current is not None and current_ts > incoming_ts and incoming_ts > 0:
                    skipped += 1
                    continue
                conn.execute(
                    """
                    INSERT INTO graph_nodes (
                        node_id, node_kind, node_type, canonical_name, summary_text,
                        attributes_json, status, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET
                        node_kind=excluded.node_kind,
                        node_type=excluded.node_type,
                        canonical_name=excluded.canonical_name,
                        summary_text=excluded.summary_text,
                        attributes_json=excluded.attributes_json,
                        status=excluded.status,
                        created_at=excluded.created_at,
                        updated_at=excluded.updated_at
                    """,
                    (
                        node_id,
                        str(node.get("node_kind") or "entity"),
                        str(node.get("node_type") or "unknown"),
                        node.get("canonical_name"),
                        node.get("summary_text"),
                        _json_dumps(node.get("attributes") or {}),
                        str(node.get("status") or "active"),
                        _safe_float(node.get("created_at")),
                        incoming_ts,
                    ),
                )
                applied += 1
            for claim in payload.get("claims") or []:
                if not isinstance(claim, dict):
                    continue
                claim_id = str(claim.get("claim_id") or "").strip()
                if not claim_id:
                    continue
                incoming_ts = _safe_float(claim.get("updated_at"))
                current = conn.execute(
                    "SELECT updated_at FROM graph_claims WHERE claim_id = ?",
                    (claim_id,),
                ).fetchone()
                current_ts = _safe_float(current["updated_at"]) if current else 0.0
                if current is not None and current_ts > incoming_ts and incoming_ts > 0:
                    skipped += 1
                    continue
                conn.execute(
                    """
                    INSERT INTO graph_claims (
                        claim_id, claim_type, predicate, status, epistemic_status,
                        confidence, valid_from, valid_to, occurred_at, source_kind,
                        source_ref, metadata_json, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(claim_id) DO UPDATE SET
                        claim_type=excluded.claim_type,
                        predicate=excluded.predicate,
                        status=excluded.status,
                        epistemic_status=excluded.epistemic_status,
                        confidence=excluded.confidence,
                        valid_from=excluded.valid_from,
                        valid_to=excluded.valid_to,
                        occurred_at=excluded.occurred_at,
                        source_kind=excluded.source_kind,
                        source_ref=excluded.source_ref,
                        metadata_json=excluded.metadata_json,
                        created_at=excluded.created_at,
                        updated_at=excluded.updated_at
                    """,
                    (
                        claim_id,
                        str(claim.get("claim_type") or "relation"),
                        str(claim.get("predicate") or ""),
                        str(claim.get("status") or "active"),
                        str(claim.get("epistemic_status") or "asserted"),
                        float(
                            1.0
                            if claim.get("confidence") is None
                            else claim["confidence"]
                        ),
                        claim.get("valid_from"),
                        claim.get("valid_to"),
                        claim.get("occurred_at"),
                        claim.get("source_kind"),
                        claim.get("source_ref"),
                        _json_dumps(claim.get("metadata") or {}),
                        _safe_float(claim.get("created_at")),
                        incoming_ts,
                    ),
                )
                conn.execute(
                    "DELETE FROM graph_claim_roles WHERE claim_id = ?",
                    (claim_id,),
                )
                for role in claim.get("roles") or []:
                    if not isinstance(role, dict):
                        continue
                    conn.execute(
                        """
                        INSERT INTO graph_claim_roles (
                            claim_id, role_name, ordinal, node_id, value_json, metadata_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            claim_id,
                            str(role.get("role_name") or ""),
                            int(role.get("ordinal") or 0),
                            role.get("node_id"),
                            json.dumps(
                                role.get("value"),
                                ensure_ascii=False,
                                default=memory_store._default_serializer,
                            )
                            if role.get("value_present", role.get("value") is not None)
                            else None,
                            _json_dumps(role.get("metadata") or {}),
                        ),
                    )
                applied += 1
            conn.commit()
        return {"applied": applied, "skipped": skipped}

    def _attachment_manifest(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for content_hash in _iter_attachment_hashes():
            meta = _load_attachment_meta(content_hash)
            if str(meta.get("deletion_status") or "").strip().lower() == (
                "cleanup_pending"
            ):
                cleanup = self._delete_attachment_for_sync_id(content_hash)
                if cleanup.get("status") in {"deleted", "missing"}:
                    continue
                meta = _load_attachment_meta(content_hash)
            filename = _safe_attachment_filename(meta.get("filename"), content_hash)
            target = _resolve_attachment_target(content_hash, filename=filename)
            if target is None or not target.exists():
                if str(meta.get("deletion_status") or "").strip().lower() == (
                    "cleanup_pending"
                ):
                    items.append(
                        {
                            "sync_id": content_hash,
                            "content_hash": content_hash,
                            "filename": filename,
                            "source_sync_namespace": str(
                                meta.get("source_sync_namespace") or ""
                            ).strip(),
                            "relative_path": "",
                            "source_path": "",
                            "updated_at": _resolve_attachment_updated_at(meta),
                            "size": 0,
                            "sensitivity": str(meta.get("sensitivity") or "")
                            .strip()
                            .lower(),
                            "deletion_status": "cleanup_pending",
                        }
                    )
                continue
            descriptor = build_attachment_media_descriptor(
                content_hash,
                target,
                metadata=meta,
                preferred_filename=filename,
            )
            if descriptor["metadata_changed"]:
                descriptor_metadata = dict(descriptor["metadata"])
                meta = _mutate_attachment_meta(
                    content_hash,
                    lambda current: {**current, **descriptor_metadata},
                )
            filename = str(descriptor["filename"] or "").strip() or filename
            path_namespace = _attachment_path_namespace(
                meta.get("relative_path") or meta.get("source_path")
            )
            manifest_namespace = (
                path_namespace
                if path_namespace is not None
                else str(meta.get("source_sync_namespace") or "").strip()
            )
            items.append(
                {
                    "sync_id": content_hash,
                    "content_hash": content_hash,
                    "filename": filename,
                    "source_sync_namespace": manifest_namespace,
                    "relative_path": _portable_attachment_relative_path(
                        meta.get("relative_path")
                    ),
                    "source_path": _portable_attachment_relative_path(
                        meta.get("source_path")
                    ),
                    "updated_at": _resolve_attachment_updated_at(
                        meta, fallback_path=target
                    ),
                    "size": int(meta.get("size") or target.stat().st_size),
                    "sensitivity": str(meta.get("sensitivity") or "").strip().lower(),
                }
            )
        return items

    def _attachment_snapshot(self) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for content_hash in _iter_attachment_hashes():
            meta = _load_attachment_meta(content_hash)
            filename = _safe_attachment_filename(meta.get("filename"), content_hash)
            target = _resolve_attachment_target(content_hash, filename=filename)
            if target is None or not target.exists():
                continue
            descriptor = build_attachment_media_descriptor(
                content_hash,
                target,
                metadata=meta,
                preferred_filename=filename,
            )
            if descriptor["metadata_changed"]:
                descriptor_metadata = dict(descriptor["metadata"])
                meta = _mutate_attachment_meta(
                    content_hash,
                    lambda current: {**current, **descriptor_metadata},
                )
            filename = str(descriptor["filename"] or "").strip() or filename
            records.append(
                {
                    "sync_id": content_hash,
                    "content_hash": content_hash,
                    "filename": filename,
                    "updated_at": _resolve_attachment_updated_at(
                        meta, fallback_path=target
                    ),
                    "metadata_schema_version": (
                        _ATTACHMENT_SYNC_METADATA_SCHEMA_VERSION
                    ),
                    "metadata": _attachment_metadata_for_snapshot(meta),
                    "content_b64": base64.b64encode(target.read_bytes()).decode(
                        "ascii"
                    ),
                }
            )
        return records

    def _write_attachment_file(
        self,
        *,
        content_hash: str,
        filename: str,
        metadata: Dict[str, Any],
        data: bytes,
    ) -> None:
        if not _is_valid_attachment_hash(content_hash):
            raise ValueError("Invalid attachment content_hash")
        with attachment_metadata_lock(BLOBS_DIR, content_hash):
            self._write_attachment_file_locked(
                content_hash=content_hash,
                filename=filename,
                metadata=metadata,
                data=data,
            )

    def _write_attachment_file_locked(
        self,
        *,
        content_hash: str,
        filename: str,
        metadata: Dict[str, Any],
        data: bytes,
    ) -> None:
        if not _is_valid_attachment_hash(content_hash):
            raise ValueError("Invalid attachment content_hash")
        rel_candidate = _coerce_relative_files_path(
            str(
                metadata.get("relative_path") or metadata.get("source_path") or ""
            ).strip()
        )
        if rel_candidate:
            target = resolve_managed_path(rel_candidate)
            if target is None:
                raise ValueError("Attachment relative_path escaped data/files root")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            normalized_meta = dict(metadata)
            normalized_meta["filename"] = target.name
            normalized_meta["relative_path"] = managed_relative_path(target)
            normalized_meta["path"] = str(target.resolve())
            _mutate_attachment_meta(content_hash, lambda _current: normalized_meta)
            return
        origin = str(metadata.get("origin") or "upload").strip().lower()
        dirname = _ATTACHMENT_ORIGIN_DIRS.get(origin)
        if dirname:
            files_dir = blob_store._resolve_data_files_root()
            target = (files_dir / dirname / content_hash / filename).resolve()
            try:
                target.relative_to(files_dir)
            except Exception as exc:
                raise ValueError("Attachment target escaped data/files root") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            normalized_meta = dict(metadata)
            normalized_meta["filename"] = filename
            normalized_meta["origin"] = origin
            normalized_meta["relative_path"] = managed_relative_path(target)
            normalized_meta["path"] = str(target.resolve())
            _mutate_attachment_meta(content_hash, lambda _current: normalized_meta)
            return
        target = BLOBS_DIR / content_hash
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        normalized_meta = dict(metadata)
        normalized_meta["filename"] = filename
        _mutate_attachment_meta(content_hash, lambda _current: normalized_meta)

    def _merge_attachments(self, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, list):
            return {"applied": 0, "skipped": 0}
        local_items = {
            str(item["sync_id"]): item
            for item in self._attachment_manifest()
            if isinstance(item, dict) and item.get("sync_id")
        }
        applied = 0
        applied_ids: List[str] = []
        skipped = 0
        for record in payload:
            if not isinstance(record, dict):
                continue
            content_hash = str(
                record.get("content_hash") or record.get("sync_id") or ""
            ).strip()
            if not _is_valid_attachment_hash(content_hash):
                skipped += 1
                continue
            incoming_ts = _safe_float(record.get("updated_at"))
            if not math.isfinite(incoming_ts):
                incoming_ts = 0.0
            current = local_items.get(content_hash)
            current_ts = _safe_float((current or {}).get("updated_at"))
            if current and incoming_ts <= 0:
                skipped += 1
                continue
            if current and current_ts > incoming_ts:
                skipped += 1
                continue
            try:
                data = base64.b64decode(
                    str(record.get("content_b64") or ""),
                    validate=True,
                )
            except Exception:
                skipped += 1
                continue
            if hashlib.sha256(data).hexdigest() != content_hash:
                skipped += 1
                continue
            raw_metadata = (
                dict(record.get("metadata"))
                if isinstance(record.get("metadata"), dict)
                else {}
            )
            raw_schema_version = _safe_float(record.get("metadata_schema_version"))
            schema_version = (
                int(raw_schema_version)
                if math.isfinite(raw_schema_version) and raw_schema_version > 0
                else 0
            )
            explicit_clears = {
                key
                for key in _ATTACHMENT_SYNC_EXPLICIT_FIELDS
                if schema_version >= _ATTACHMENT_SYNC_METADATA_SCHEMA_VERSION
                and key in raw_metadata
                and raw_metadata[key] is None
            }
            metadata = _attachment_metadata_without_source_credentials(raw_metadata)
            with attachment_metadata_lock(BLOBS_DIR, content_hash):
                latest_meta = _load_attachment_meta(content_hash)
                latest_filename = _safe_attachment_filename(
                    latest_meta.get("filename"), content_hash
                )
                latest_target = _resolve_attachment_target(
                    content_hash,
                    filename=latest_filename,
                )
                latest_ts = _resolve_attachment_updated_at(
                    latest_meta,
                    fallback_path=latest_target,
                )
                latest_exists = bool(latest_meta) or (
                    latest_target is not None and latest_target.exists()
                )
                if latest_exists and incoming_ts <= 0:
                    skipped += 1
                    continue
                if latest_exists and latest_ts > incoming_ts:
                    skipped += 1
                    continue
                metadata = _merge_attachment_metadata_preserving_local(
                    latest_meta,
                    metadata,
                    explicit_clears=explicit_clears,
                )
                filename = _safe_attachment_filename(
                    record.get("filename") or latest_meta.get("filename"),
                    content_hash,
                )
                self._write_attachment_file_locked(
                    content_hash=content_hash,
                    filename=filename,
                    metadata=metadata,
                    data=data,
                )
            local_items[content_hash] = {
                "sync_id": content_hash,
                "updated_at": incoming_ts,
            }
            applied += 1
            applied_ids.append(content_hash)
        notes: List[str] = []
        if applied:
            notes.append("Attachment files and captions were synced.")
        return {
            "applied": applied,
            "skipped": skipped,
            "notes": notes,
            "applied_ids": applied_ids,
        }

    def _calendar_manifest(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for event_id in calendar_store.list_events():
            event = calendar_store.load_event(event_id)
            path = calendar_store._path(event_id)
            ts = _coerce_timestamp(
                event.get("updated_at")
                or event.get("modified_at")
                or event.get("updatedAt")
            )
            if ts <= 0 and path.exists():
                ts = float(path.stat().st_mtime)
            items.append(
                {
                    "sync_id": event_id,
                    "event_id": event_id,
                    "source_sync_namespace": str(
                        event.get("source_sync_namespace") or ""
                    ).strip(),
                    "updated_at": ts,
                    "title": event.get("title") or event.get("summary") or event_id,
                    "source_path": str(
                        event.get("source_path") or event.get("source") or ""
                    ).strip(),
                    "source": str(event.get("source") or "").strip(),
                    "sensitivity": str(event.get("sensitivity") or "").strip().lower(),
                }
            )
        return items

    def _calendar_snapshot(self) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for event_id in calendar_store.list_events():
            event = calendar_store.load_event(event_id)
            records.append(
                {
                    "sync_id": event_id,
                    "event_id": event_id,
                    "payload": event,
                }
            )
        return records

    def _merge_calendar(self, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, list):
            return {"applied": 0, "skipped": 0}
        local_items = {
            str(item["sync_id"]): item
            for item in self._calendar_manifest()
            if isinstance(item, dict) and item.get("sync_id")
        }
        applied = 0
        skipped = 0
        for record in payload:
            if not isinstance(record, dict):
                continue
            event_id = str(
                record.get("event_id") or record.get("sync_id") or ""
            ).strip()
            payload_value = record.get("payload")
            if not event_id or not isinstance(payload_value, dict):
                continue
            incoming_ts = _coerce_timestamp(
                payload_value.get("updated_at")
                or payload_value.get("modified_at")
                or payload_value.get("updatedAt")
            )
            current_ts = _safe_float(
                (local_items.get(event_id) or {}).get("updated_at")
            )
            if (
                local_items.get(event_id)
                and current_ts > incoming_ts
                and incoming_ts > 0
            ):
                skipped += 1
                continue
            calendar_store.update_event(
                event_id,
                lambda existing: merge_external_calendar_update(
                    existing, payload_value
                ),
                create=True,
            )
            applied += 1
        notes: List[str] = []
        if applied:
            notes.append("Calendar files were synced.")
        return {"applied": applied, "skipped": skipped, "notes": notes}

    def _settings_manifest(self) -> List[Dict[str, Any]]:
        themes = _theme_snapshot()
        return [
            {
                "sync_id": "settings",
                "updated_at": _settings_updated_at(),
                "keys": len(_portable_settings_snapshot()),
                "themes": len(themes),
            }
        ]

    def _settings_snapshot(self) -> Dict[str, Any]:
        updated_at = _settings_updated_at()
        return {
            "sync_id": "settings",
            "updated_at": updated_at if updated_at > 0 else _now_iso(),
            "data": _portable_settings_snapshot(),
            "themes": _theme_snapshot(),
        }

    def _merge_settings(self, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            return {"applied": 0, "skipped": 0}
        incoming_data = payload.get("data")
        applied = 0
        skipped = 0
        notes: List[str] = []
        incoming_ts = _coerce_timestamp(payload.get("updated_at"))
        if isinstance(incoming_data, dict):
            current_ts = _settings_data_updated_at()
            if current_ts > incoming_ts and incoming_ts > 0:
                skipped += 1
            else:
                _write_settings_snapshot(incoming_data, payload.get("updated_at"))
                applied += 1
        themes_result = _merge_theme_snapshot(payload.get("themes"))
        applied += themes_result["applied"]
        skipped += themes_result["skipped"]
        incoming_visual_theme = (
            str((incoming_data or {}).get("visual_theme") or "").strip()
            if isinstance(incoming_data, dict)
            else ""
        )
        if (
            themes_result["applied"]
            and incoming_visual_theme
            and _theme_exists(incoming_visual_theme)
        ):
            current_settings = user_settings.load_settings()
            if current_settings.get("visual_theme") != incoming_visual_theme:
                user_settings.save_settings({"visual_theme": incoming_visual_theme})
                applied += 1
        if themes_result["applied"]:
            notes.append("Custom visual themes were synced.")
        return {"applied": applied, "skipped": skipped, "notes": notes}


__all__ = [
    "InstanceSyncService",
    "RemoteFloatClient",
    "SYNC_SECTION_LABELS",
    "SYNC_SECTION_ORDER",
]
