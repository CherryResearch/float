"""Memory management tools (agent-invokable).

These functions require `user` and `signature` keyword arguments and will
raise `PermissionError` if the signature is invalid.

They operate on the global MemoryManager instance set via `set_manager`.

Sensitivity policy:
- Sensitivity levels: mundane, public, personal, protected, secret.
- protected/secret values must not be sent to external APIs by default.
  - protected can be explicitly allowed per call (allow_protected=true).
  - secret values are always redacted in external exports; store password
    hints via the optional `hint` at a protected level.
"""
from __future__ import annotations

import difflib
import hashlib
import html
import json
import re
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Optional

from app.services import privacy_filter_service
from app.services.current_text_recall import (
    collect_text_candidates,
    group_source_candidates,
)
from app.services.graph_memory_recall import graph_hit_is_current, graph_memory_matches
from app.services.graph_payload_service import apply_graph_payload
from app.services.rag_provider import (
    get_clip_rag_service,
    get_rag_service,
    try_ingest_text,
)
from app.services.recall_ranking import (
    memory_key_from_meta,
    memory_retrieval_value,
    rank_source_evidence,
    recall_terms,
    recall_word_score,
)
from app.services.reviewed_recall import reviewed_relationship
from app.services.temporal_recall import current_source_states
from app.utils import privacy_policy, verify_signature
from app.utils.graph_store import memory_source_revision
from app.utils.workspace_registry import (
    load_workspace_state,
    workspace_item_exclusion_reason,
)

_MANAGER = None
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_DEFAULT = object()
_SAVED_IMAGE_LOOKUP = re.compile(
    r"\b(?:find|fetch|show(?: me)?|retrieve|open|recall|display|bring up|pull up|look up|"
    r"locate|see|do (?:we|you) have|where (?:is|are))\s+"
    r"(?:(?:me|my|our|a|an|the|any|that|those|saved|stored|uploaded|recent|previous|last)\s+)*"
    r"(?:photo(?:graph)?|picture|image|screenshot|diagram|logo)s?\b",
    re.I,
)
_MEMORY_OVERVIEW = re.compile(
    r"(?:what do (?:you|u) (?:remember|recall)(?: about me)?|"
    r"(?:show|list)(?: me)? (?:my |your )?(?:recent |saved )?memories|"
    r"(?:my |your )?(?:recent|saved) memories|recent)[?!. ]*",
    re.I,
)
_OWNER_REVIEWED_RECALL = ContextVar("owner_reviewed_recall", default=False)


@contextmanager
def owner_reviewed_recall():
    """Bind an originating-owner check from the host for one tool invocation."""
    token = _OWNER_REVIEWED_RECALL.set(True)
    try:
        yield
    finally:
        _OWNER_REVIEWED_RECALL.reset(token)


def owner_reviewed_recall_active() -> bool:
    return _OWNER_REVIEWED_RECALL.get()


def set_manager(manager) -> None:  # set at app startup
    global _MANAGER
    _MANAGER = manager


def _slugify(value: str) -> str:
    return _SLUG_RE.sub("-", value.lower()).strip("-")


def _normalize_optional_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _derive_memory_key(
    manager, provided_key: Optional[str], namespace: Optional[str], text: str
) -> str:
    text_value = text.strip()
    if provided_key:
        base_key = provided_key.strip()
    else:
        slug = _slugify(text_value) if text_value else ""
        if not slug:
            slug = hashlib.sha1(text_value.encode("utf-8")).hexdigest()[:10]
        ns_prefix = None
        if namespace:
            ns_slug = _slugify(namespace)
            ns_prefix = ns_slug or namespace.strip()
        base_key = f"{ns_prefix}:{slug}" if ns_prefix else slug
    candidate = base_key or hashlib.sha1(text_value.encode("utf-8")).hexdigest()[:10]
    suffix = 2
    while manager.get_item(candidate) is not None:
        candidate = f"{base_key}-{suffix}"
        suffix += 1
    return candidate


def _privacy_to_sensitivity(level: Optional[str]) -> Optional[str]:
    if not level:
        return None
    lookup = {
        "public": "public",
        "external": "public",
        "local": "personal",
        "private": "personal",
        "personal": "personal",
        "protected": "protected",
        "secret": "secret",
    }
    return lookup.get(level.strip().lower())


def _html_unescape_deep(value: Any) -> Any:
    """Recursively unescape HTML entities in string fields."""
    if isinstance(value, str):
        return html.unescape(value)
    if isinstance(value, list):
        return [_html_unescape_deep(item) for item in value]
    if isinstance(value, dict):
        return {key: _html_unescape_deep(val) for key, val in value.items()}
    return value


def _value_to_text(value: Any) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False)
        except Exception:
            text = str(value)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _make_snippet(
    text: str,
    query: str,
    limit: int = 250,
    max_sentences: int = 2,
) -> str:
    if not text or limit <= 0:
        return ""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return ""

    def _split_sentences(value: str) -> list[str]:
        parts = re.split(r"(?<=[.!?])\s+", value)
        return [part.strip() for part in parts if part and part.strip()]

    sentences = _split_sentences(cleaned) or [cleaned]
    snippet = ""
    if query:
        q = query.lower()
        match_idx = -1
        for idx, sentence in enumerate(sentences):
            if q in sentence.lower():
                match_idx = idx
                break
        if match_idx != -1:
            start_idx = match_idx
            end_idx = min(start_idx + max_sentences, len(sentences))
            snippet = " ".join(sentences[start_idx:end_idx])
            if start_idx > 0:
                snippet = "..." + snippet
            if end_idx < len(sentences):
                snippet = snippet + "..."
        else:
            lowered = cleaned.lower()
            idx = lowered.find(q)
            if idx != -1:
                half = max(limit // 2, 1)
                start = max(idx - half, 0)
                end = min(start + limit, len(cleaned))
                snippet = cleaned[start:end]
                if start > 0:
                    snippet = "..." + snippet.lstrip()
                if end < len(cleaned):
                    snippet = snippet.rstrip() + "..."
            else:
                snippet = " ".join(sentences[:max_sentences])
    else:
        snippet = " ".join(sentences[:max_sentences])

    if len(snippet) > limit:
        snippet = snippet[:limit].rstrip()
        if not snippet.endswith("..."):
            snippet = snippet.rstrip(".") + "..."
    return snippet


def _vectorize_memory_entry(
    key: str,
    value: Any,
    *,
    namespace: Optional[str] = None,
    tags: Optional[list[str]] = None,
    mirror_vector: bool = True,
    hint: Optional[str] = None,
    sensitivity: Optional[str] = None,
    importance: Optional[float] = None,
    pinned: Optional[bool] = None,
    importance_floor: Optional[float] = None,
    lifecycle: Optional[str] = None,
    grounded_at: Optional[float] = None,
    occurs_at: Optional[float] = None,
    review_at: Optional[float] = None,
    decay_at: Optional[float] = None,
    last_confirmed_at: Optional[float] = None,
    pruned_at: Optional[float] = None,
    rag_excluded: Optional[bool] = None,
    privacy_metadata: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    secret = str(sensitivity or "").strip().lower() == "secret"
    if secret:
        mirror_vector = False
    value_text = (
        privacy_policy.SECRET_MEMORY_REFERENCE
        if secret
        else _value_to_text(memory_retrieval_value(value))
    )
    if not value_text:
        return None
    parts = [f"key: {key}"]
    if hint:
        parts.append(f"hint: {hint}")
    parts.append(value_text)
    cleaned = "\n".join(parts).strip()
    metadata: Dict[str, Any] = {
        "kind": "memory",
        "type": "memory",
        "memory_key": key,
        "key": key,
        "title": key,
        "source": f"memory:{key}",
    }
    if namespace:
        metadata["namespace"] = namespace
    if tags:
        metadata["tags"] = tags
    if sensitivity is not None:
        metadata["sensitivity"] = sensitivity
    if hint is not None:
        metadata["hint"] = hint
    if importance is not None:
        metadata["importance"] = importance
    if pinned is not None:
        metadata["pinned"] = pinned
    if importance_floor is not None:
        metadata["importance_floor"] = importance_floor
    if lifecycle is not None:
        metadata["lifecycle"] = lifecycle
    if grounded_at is not None:
        metadata["grounded_at"] = grounded_at
    if occurs_at is not None:
        metadata["occurs_at"] = occurs_at
    if review_at is not None:
        metadata["review_at"] = review_at
    if decay_at is not None:
        metadata["decay_at"] = decay_at
    if last_confirmed_at is not None:
        metadata["last_confirmed_at"] = last_confirmed_at
    if pruned_at is not None:
        metadata["pruned_at"] = pruned_at
    if rag_excluded is not None:
        metadata["rag_excluded"] = rag_excluded
    for field, value in dict(privacy_metadata or {}).items():
        if field == "sensitivity_source" or str(field).startswith("privacy_filter_"):
            metadata[field] = value
    if secret:
        cleaned = privacy_policy.SECRET_MEMORY_REFERENCE
        metadata = privacy_policy.secret_memory_metadata(metadata, f"memory:{key}")
    elif str(sensitivity or "").strip().lower() == "protected" and mirror_vector:
        service = get_rag_service(raise_http=False)
        if service is not None and not service._mirror_allowed(metadata):
            mirror_vector = False
    doc_id = try_ingest_text(cleaned, metadata, mirror_vector=mirror_vector)
    if _MANAGER is not None and doc_id:
        try:
            _MANAGER.update_item_fields(
                key,
                {
                    "vectorize": bool(mirror_vector),
                    "vectorized_at": time.time() if mirror_vector else None,
                    "rag_doc_id": doc_id,
                },
            )
        except privacy_policy.PrivacyCleanupError:
            raise
        except Exception:
            pass
    return doc_id


def _maybe_queue_reflection_after_save(
    *,
    key: str,
    prompt: Optional[str],
    run_now: bool,
    source_tool: str,
) -> Optional[Dict[str, Any]]:
    try:
        item = _MANAGER.get_item(key, include_pruned=True, touch=False)
    except TypeError:
        item = _MANAGER.get_item(key) if _MANAGER is not None else None
    except Exception:
        item = None
    if isinstance(item, dict):
        sensitivity = str(item.get("sensitivity") or "mundane").lower()
        if sensitivity in {"protected", "secret"}:
            return {
                "status": "skipped",
                "reason": f"{sensitivity}_memory_not_reflected",
            }
    try:
        from app.tools import reflections as reflection_tools

        service = reflection_tools._service()  # type: ignore[attr-defined]
        question = (
            _normalize_optional_str(prompt)
            or f"Review this newly saved memory for one useful follow-up: {key}"
        )
        task = service.create_task(
            title=f"Reflect on memory: {key}",
            question=question,
            source="tool",
            patience=1,
            memory_keys=[key],
            metadata={"created_by": source_tool, "memory_key": key},
        )
        result: Dict[str, Any] = {"status": "queued", "task_id": task.get("id")}
        if run_now:
            run = service.run_task(str(task.get("id")), force=True)
            result["run"] = run
            result["status"] = run["status"]
            if run.get("error"):
                result["error"] = run["error"]
            if run.get("reason"):
                result["reason"] = run["reason"]
        return result
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}


def _persist_graph_updates(
    *,
    memory_key: str,
    saved_memory_revision: str | None,
    graph_nodes: Any = None,
    graph_claims: Any = None,
) -> Optional[Dict[str, Any]]:
    if not graph_nodes and not graph_claims:
        return None
    graph_store = getattr(_MANAGER, "_graph_store", None)
    return apply_graph_payload(
        graph_store,
        graph_nodes=graph_nodes,
        graph_claims=graph_claims,
        default_source_kind="memory",
        default_source_ref=memory_key,
        memory_key=memory_key,
        saved_memory_revision=saved_memory_revision,
    )


def legacy_memory_save(*, user: str, signature: str, **payload: Any) -> Dict[str, Any]:
    """Compatibility tool that accepts the older `memory.save` schema."""

    args = dict(payload)
    verify_signature(signature, user, "memory.save", args)
    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("memory.save requires a non-empty 'text' field")
    namespace = _normalize_optional_str(args.get("namespace"))
    key_hint = _normalize_optional_str(args.get("key"))
    tags = args.get("tags")
    normalized_tags = None
    if isinstance(tags, list):
        normalized_tags = [str(tag) for tag in tags if isinstance(tag, str)]
    vectorize = args.get("vectorize")
    graph_triples = (
        args.get("graph_triples")
        if isinstance(args.get("graph_triples"), list)
        else None
    )
    graph_nodes = (
        args.get("graph_nodes") if isinstance(args.get("graph_nodes"), list) else None
    )
    graph_claims = (
        args.get("graph_claims") if isinstance(args.get("graph_claims"), list) else None
    )
    privacy = _normalize_optional_str(args.get("privacy"))
    source = _normalize_optional_str(args.get("source"))
    reflect_after_save = bool(args.get("reflect_after_save"))
    reflection_prompt = _normalize_optional_str(args.get("reflection_prompt"))
    reflection_run_now = bool(args.get("reflection_run_now"))

    if _MANAGER is None:
        raise RuntimeError("memory manager not available")
    explicit_sensitivity = _privacy_to_sensitivity(privacy)
    privacy_decision = privacy_filter_service.decide_sensitivity(
        text,
        explicit_sensitivity=explicit_sensitivity,
        purpose="memory.save",
    )
    effective_sensitivity = (
        privacy_decision.applied_sensitivity
        if privacy_decision.applied_sensitivity is not None
        else explicit_sensitivity
    )

    if not key_hint and effective_sensitivity == "secret":
        key_hint = f"secret-{uuid.uuid4().hex}"
    key = _derive_memory_key(_MANAGER, key_hint, namespace, text)
    record: Dict[str, Any] = {"text": text.strip()}
    if namespace:
        record["namespace"] = namespace
    if normalized_tags is not None:
        record["tags"] = normalized_tags
    if vectorize is not None:
        record["vectorize"] = bool(vectorize)
    if graph_triples:
        record["graph_triples"] = graph_triples
    if graph_nodes:
        record["graph_nodes"] = graph_nodes
    if graph_claims:
        record["graph_claims"] = graph_claims
    if privacy:
        record["privacy"] = privacy
    if source:
        record["source"] = source

    saved_item = _MANAGER.upsert_item(
        key,
        record,
        None,
        None,
        None,
        None,
        effective_sensitivity,
        None,
        source_value={**record, "text": text},
    )
    revision = memory_source_revision(saved_item) if graph_claims else None
    privacy_updates = privacy_filter_service.metadata_updates(privacy_decision)
    if privacy_updates:
        try:
            _MANAGER.update_item_fields(key, privacy_updates)
        except Exception:
            pass
    try:
        indexed_item = _MANAGER.get_item(key, include_pruned=True, touch=False) or {}
    except TypeError:
        indexed_item = _MANAGER.get_item(key) or {}
    _vectorize_memory_entry(
        key,
        record,
        namespace=namespace,
        tags=normalized_tags,
        mirror_vector=bool(record.get("vectorize")),
        sensitivity=effective_sensitivity,
        privacy_metadata=indexed_item if isinstance(indexed_item, dict) else None,
    )
    result = {"status": "ok", "key": key}
    privacy_notice = privacy_filter_service.notice(privacy_decision)
    if privacy_notice:
        result["privacy_filter_notice"] = privacy_notice
    if reflect_after_save:
        result["reflection"] = _maybe_queue_reflection_after_save(
            key=key,
            prompt=reflection_prompt,
            run_now=reflection_run_now,
            source_tool="memory.save",
        )
    graph_update = _persist_graph_updates(
        memory_key=key,
        saved_memory_revision=revision,
        graph_nodes=graph_nodes,
        graph_claims=graph_claims,
    )
    if graph_update:
        result["graph_update"] = graph_update
    return result


def remember(
    key: str,
    value: Any,
    importance: Optional[float] | object = _DEFAULT,
    *,
    user: str,
    signature: str,
    sensitivity: Optional[str] | object = _DEFAULT,
    hint: Optional[str] | object = _DEFAULT,
    pinned: Optional[bool] | object = _DEFAULT,
    importance_floor: Optional[float] | object = _DEFAULT,
    vectorize: Optional[bool] | object = _DEFAULT,
    lifecycle: Optional[str] | object = _DEFAULT,
    grounded_at: Optional[float] | object = _DEFAULT,
    occurs_at: Optional[float] | object = _DEFAULT,
    review_at: Optional[float] | object = _DEFAULT,
    decay_at: Optional[float] | object = _DEFAULT,
    graph_nodes: Optional[list] | object = _DEFAULT,
    graph_claims: Optional[list] | object = _DEFAULT,
    reflect_after_save: bool | object = _DEFAULT,
    reflection_prompt: Optional[str] | object = _DEFAULT,
    reflection_run_now: bool | object = _DEFAULT,
) -> str:
    """Store a memory item with optional importance, pinning, and sensitivity levels.

    Sensitivity levels: mundane, public, personal, protected, secret.
    - protected/secret: never included in external API exports; protected can be
      optionally allowed per request; secret values are always redacted and
      encouraged to be encrypted at rest. A password hint can be stored via
      the 'hint' parameter at a protected level.
    """
    payload: Dict[str, Any] = {"key": key, "value": value}
    if importance is not _DEFAULT:
        payload["importance"] = importance
    if sensitivity is not _DEFAULT:
        payload["sensitivity"] = sensitivity
    if hint is not _DEFAULT:
        payload["hint"] = hint
    if pinned is not _DEFAULT:
        payload["pinned"] = pinned
    if importance_floor is not _DEFAULT:
        payload["importance_floor"] = importance_floor
    if vectorize is not _DEFAULT:
        payload["vectorize"] = vectorize
    if lifecycle is not _DEFAULT:
        payload["lifecycle"] = lifecycle
    if grounded_at is not _DEFAULT:
        payload["grounded_at"] = grounded_at
    if occurs_at is not _DEFAULT:
        payload["occurs_at"] = occurs_at
    if review_at is not _DEFAULT:
        payload["review_at"] = review_at
    if decay_at is not _DEFAULT:
        payload["decay_at"] = decay_at
    if graph_nodes is not _DEFAULT:
        payload["graph_nodes"] = graph_nodes
    if graph_claims is not _DEFAULT:
        payload["graph_claims"] = graph_claims
    if reflect_after_save is not _DEFAULT:
        payload["reflect_after_save"] = reflect_after_save
    if reflection_prompt is not _DEFAULT:
        payload["reflection_prompt"] = reflection_prompt
    if reflection_run_now is not _DEFAULT:
        payload["reflection_run_now"] = reflection_run_now
    verify_signature(
        signature,
        user,
        "remember",
        payload,
    )
    if _MANAGER is None:
        raise RuntimeError("memory manager not available")
    stored_value = _html_unescape_deep(value)
    explicit_sensitivity = None if sensitivity is _DEFAULT else sensitivity
    try:
        existing_item = _MANAGER.get_item(key, include_pruned=True, touch=False) or {}
    except TypeError:
        existing_item = _MANAGER.get_item(key) or {}
    privacy_decision = privacy_filter_service.decide_sensitivity(
        _value_to_text(stored_value),
        explicit_sensitivity=explicit_sensitivity,
        existing_sensitivity=existing_item.get("sensitivity")
        if isinstance(existing_item, dict)
        else None,
        existing_sensitivity_source=existing_item.get("sensitivity_source")
        if isinstance(existing_item, dict)
        else None,
        purpose="memory_tool",
    )
    effective_sensitivity = (
        privacy_decision.applied_sensitivity
        if privacy_decision.applied_sensitivity is not None
        else explicit_sensitivity
    )
    extra_kwargs = {}
    if pinned is not _DEFAULT:
        extra_kwargs["pinned"] = pinned
    if importance_floor is not _DEFAULT:
        extra_kwargs["importance_floor"] = importance_floor
    if lifecycle is not _DEFAULT:
        extra_kwargs["lifecycle"] = lifecycle
    if grounded_at is not _DEFAULT:
        extra_kwargs["grounded_at"] = grounded_at
    if occurs_at is not _DEFAULT:
        extra_kwargs["occurs_at"] = occurs_at
    if review_at is not _DEFAULT:
        extra_kwargs["review_at"] = review_at
    if decay_at is not _DEFAULT:
        extra_kwargs["decay_at"] = decay_at
    saved_item = _MANAGER.upsert_item(
        key,
        stored_value,
        None if importance is _DEFAULT else importance,
        None,
        None,
        None,
        effective_sensitivity,
        None if hint is _DEFAULT else hint,
        source_value=value,
        **extra_kwargs,
    )
    revision = (
        memory_source_revision(saved_item)
        if graph_claims is not _DEFAULT and graph_claims
        else None
    )
    privacy_updates = privacy_filter_service.metadata_updates(privacy_decision)
    if privacy_updates:
        try:
            _MANAGER.update_item_fields(key, privacy_updates)
        except Exception:
            pass
    try:
        item = _MANAGER.get_item(key, include_pruned=True, touch=False) or {}
    except TypeError:
        item = _MANAGER.get_item(key) or {}
    sensitivity_level = str(item.get("sensitivity", "mundane")).lower()
    default_vectorize = sensitivity_level not in {"protected", "secret"}
    should_vectorize = (
        bool(vectorize) if vectorize is not _DEFAULT else default_vectorize
    )
    if item.get("pruned_at") is None:
        _vectorize_memory_entry(
            key,
            item.get("value", stored_value),
            mirror_vector=should_vectorize,
            hint=item.get("hint"),
            sensitivity=item.get("sensitivity"),
            importance=item.get("importance"),
            pinned=item.get("pinned"),
            importance_floor=item.get("importance_floor"),
            lifecycle=item.get("lifecycle"),
            grounded_at=item.get("grounded_at"),
            occurs_at=item.get("occurs_at"),
            review_at=item.get("review_at"),
            decay_at=item.get("decay_at"),
            last_confirmed_at=item.get("last_confirmed_at"),
            pruned_at=item.get("pruned_at"),
            rag_excluded=item.get("rag_excluded"),
            privacy_metadata=item,
        )
    privacy_notice = privacy_filter_service.notice(privacy_decision)
    status_text = f"ok ({privacy_notice})" if privacy_notice else "ok"
    graph_update = _persist_graph_updates(
        memory_key=key,
        saved_memory_revision=revision,
        graph_nodes=None if graph_nodes is _DEFAULT else graph_nodes,
        graph_claims=None if graph_claims is _DEFAULT else graph_claims,
    )
    if graph_update:
        status_text = (
            f"{status_text}; graph {graph_update.get('node_count', 0)} nodes/"
            f"{graph_update.get('claim_count', 0)} claims"
        )
        if graph_update.get("errors"):
            status_text = f"{status_text} ({len(graph_update['errors'])} errors)"
    if reflect_after_save is not _DEFAULT and bool(reflect_after_save):
        reflection = _maybe_queue_reflection_after_save(
            key=key,
            prompt=None
            if reflection_prompt is _DEFAULT
            else _normalize_optional_str(reflection_prompt),
            run_now=False
            if reflection_run_now is _DEFAULT
            else bool(reflection_run_now),
            source_tool="remember",
        )
        if isinstance(reflection, dict):
            reflection_status = reflection.get("status") or "unknown"
            task_id = reflection.get("task_id")
            if task_id:
                status_text = (
                    f"{status_text}; reflection {reflection_status}: {task_id}"
                )
            else:
                status_text = f"{status_text}; reflection {reflection_status}"
    return status_text


def recall(
    key: Optional[str] | object = _DEFAULT,
    *,
    user: str,
    signature: str,
    query: str | object = _DEFAULT,
    source_ref: dict | object = _DEFAULT,
    for_external: bool | object = _DEFAULT,
    allow_protected: bool | object = _DEFAULT,
    mode: str | object = _DEFAULT,
    top_k: int | object = _DEFAULT,
    include_images: bool | object = _DEFAULT,
    image_top_k: int | object = _DEFAULT,
    include_source_ref: bool | object = _DEFAULT,
) -> Any:
    """Return a memory value or a hybrid recall search result.

    If for_external is True, secret values are redacted and protected values
    are omitted unless allow_protected=True.
    """
    payload: Dict[str, Any] = {}
    if key is not _DEFAULT:
        payload["key"] = key
    if query is not _DEFAULT:
        payload["query"] = query
    if source_ref is not _DEFAULT:
        payload["source_ref"] = source_ref
    if for_external is not _DEFAULT:
        payload["for_external"] = for_external
    if allow_protected is not _DEFAULT:
        payload["allow_protected"] = allow_protected
    if mode is not _DEFAULT:
        payload["mode"] = mode
    if top_k is not _DEFAULT:
        payload["top_k"] = top_k
    if include_images is not _DEFAULT:
        payload["include_images"] = include_images
    if image_top_k is not _DEFAULT:
        payload["image_top_k"] = image_top_k
    if include_source_ref is not _DEFAULT:
        payload["include_source_ref"] = include_source_ref
    verify_signature(signature, user, "recall", payload)
    document_ref = None
    if source_ref is not _DEFAULT or (
        isinstance(query, str) and query.startswith(("knowledge_id:", "memory_key:"))
    ):
        from app.utils.tool_args import normalize_memory_reference

        normalize_memory_reference("recall", payload)
        document_ref = payload.get("source_ref")
        key = payload.get("key", _DEFAULT)
        mode = payload.get("mode", _DEFAULT)
        query = payload.get("query", _DEFAULT)
    if query is not _DEFAULT:
        from app.services.private_memory_investigation import historical_question

        if not isinstance(query, str) or (key is not _DEFAULT and key != query):
            raise ValueError("Supply one search question or an exact key.")
        if historical_question("recall", payload):
            raise PermissionError(
                "Memory history requires an approved owner-local chat proposal."
            )
        key = query
    if _MANAGER is None:
        raise RuntimeError("memory manager not available")
    for_external_flag = bool(for_external) if for_external is not _DEFAULT else False
    allow_protected_flag = (
        bool(allow_protected) if allow_protected is not _DEFAULT else False
    )
    policy = privacy_policy.current_data_policy()
    if policy is not None and policy.external:
        for_external_flag = True
        # Tool arguments are model-controlled, not independent user consent.
        allow_protected_flag = False
    normalized_mode = (
        str(mode or "hybrid").strip().lower() if mode is not _DEFAULT else "hybrid"
    )
    if normalized_mode not in {
        "hybrid",
        "canonical",
        "vector",
        "memory",
        "clip",
        "exact",
    }:
        normalized_mode = "hybrid"
    try:
        search_limit = int(top_k) if top_k is not _DEFAULT else 5
    except Exception:
        search_limit = 5
    search_limit = max(1, min(search_limit, 10))
    include_images_flag = (
        bool(include_images)
        if include_images is not _DEFAULT
        else normalized_mode == "hybrid"
        and isinstance(query, str)
        and bool(_SAVED_IMAGE_LOOKUP.search(query))
    )
    try:
        image_limit = int(image_top_k) if image_top_k is not _DEFAULT else search_limit
    except Exception:
        image_limit = search_limit
    image_limit = max(1, min(image_limit, 10))
    requested_key = "" if key is _DEFAULT else str(key or "")
    candidate_key = requested_key.strip()
    # Broad questions get citable examples without a second key lookup.
    overview = (
        query is not _DEFAULT
        and normalized_mode == "hybrid"
        and (not candidate_key or bool(_MEMORY_OVERVIEW.fullmatch(candidate_key)))
    )
    workspace_recall_profiles = load_workspace_state()[0]
    unavailable_sources: list[str] = []
    ungrounded_legacy_keys: set[str] = set()
    owner_local = (
        owner_reviewed_recall_active()
        and policy is not None
        and policy.external is False
        and not for_external_flag
    )

    def _with_supporting_source(result, keys):
        if unavailable_sources and include_source_ref is True:
            result.update(
                lookup_status="partial", unavailable_sources=unavailable_sources
            )
        if owner_local:
            supporting = reviewed_relationship(
                store_path, keys, workspace_profiles=workspace_recall_profiles
            )
            if supporting:
                result["supporting_source"] = supporting
        return result

    def _memory_recall_candidates(key_name: str, item: Any) -> list[str]:
        payload = item if isinstance(item, dict) else {}
        values = [
            key_name,
            payload.get("source_sync_relative_path"),
            payload.get("source_path"),
            payload.get("source"),
            payload.get("root_source"),
            payload.get("title"),
            payload.get("hint"),
        ]
        normalized: list[str] = []
        seen: set[str] = set()
        for value in values:
            text = str(value or "").strip().replace("\\", "/")
            if not text:
                continue
            lowered = text.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            normalized.append(text)
        return normalized

    def _item_allowed(item: Any, key_name: str = "") -> bool:
        if selection.get(key_name) not in {None, "current"}:
            return False
        if isinstance(item, dict) and (
            item.get("archived") or item.get("rag_excluded")
        ):
            return False
        if isinstance(item, dict) and (
            workspace_item_exclusion_reason(
                namespace=item.get("source_sync_namespace"),
                values=_memory_recall_candidates(key_name, item),
                profiles=workspace_recall_profiles,
                purpose="default_recall",
            )
            is not None
        ):
            return False
        if not for_external_flag:
            return True
        if not isinstance(item, dict):
            return True
        lvl = str(item.get("sensitivity", "mundane")).lower()
        if lvl == "secret":
            return False
        if lvl == "protected" and not allow_protected_flag:
            return False
        return True

    def _item_text(item: Any) -> str:
        if not isinstance(item, dict):
            return _value_to_text(item)
        sensitivity = str(item.get("sensitivity", "mundane")).lower()
        hint = item.get("hint")
        if sensitivity == "secret":
            if isinstance(hint, str) and hint.strip():
                return hint.strip()
            return ""
        value = item.get("value")
        if item.get("encrypted") and isinstance(hint, str) and hint.strip():
            return hint.strip()
        return _value_to_text(memory_retrieval_value(value))

    def _item_timestamp(item: Any) -> float:
        if not isinstance(item, dict):
            return 0.0
        for field in ("last_confirmed_at", "updated_at", "created_at"):
            ts = item.get(field)
            if isinstance(ts, (int, float)):
                return float(ts)
        return 0.0

    def _lifecycle_multiplier(item: Any) -> float:
        if not isinstance(item, dict):
            return 1.0
        if hasattr(_MANAGER, "lifecycle_multiplier"):
            try:
                return float(_MANAGER.lifecycle_multiplier(item))
            except Exception:
                return 1.0
        return 1.0

    def _score_match(query: str, text: str) -> float:
        if not query or not text:
            return 0.0
        ratio = difflib.SequenceMatcher(None, query, text).ratio()
        if query in text:
            ratio = max(ratio, 0.88)
        return ratio

    raw_store = getattr(_MANAGER, "store", {}) or {}
    store_path = getattr(_MANAGER, "_store_path", None)
    selection = current_source_states(store_path, (candidate_key,))
    if candidate_key and selection.get(candidate_key) not in {None, "current"}:
        return {
            "error": "not_current",
            "requested_key": requested_key,
            "source_ref": {"key": candidate_key},
        }
    item = None
    if candidate_key and normalized_mode not in {"vector", "clip"}:
        item = _MANAGER.get_item(candidate_key)
    if (
        item is not None
        and include_source_ref is True
        and not _item_allowed(item, candidate_key)
    ):
        return {"error": "not_found", "requested_key": requested_key}
    if normalized_mode == "exact" and document_ref is None:
        if item is None or not _item_allowed(item, candidate_key):
            return {"error": "not_found", "requested_key": requested_key}
        value = item.get("value") if isinstance(item, dict) else item
        return {
            "key": candidate_key,
            "source_ref": {"key": candidate_key},
            "value": value,
        }
    graph_matches = []
    if (
        owner_local
        and normalized_mode == "hybrid"
        and candidate_key
        and item is None
        and not overview
    ):
        graph_matches = graph_memory_matches(
            store_path,
            candidate_key,
            workspace_profiles=workspace_recall_profiles,
            limit=search_limit,
        )
    if document_ref is None and (item is None or include_images_flag):
        store_keys = raw_store.keys() if isinstance(raw_store, dict) else ()
        selection = current_source_states(store_path, store_keys)
    store_items: list[tuple[str, Any]] = []
    if document_ref is None and (
        overview
        or not candidate_key
        or (
            item is None
            and normalized_mode not in {"vector", "clip"}
            and not graph_matches
        )
    ):
        # Only fuzzy or recent lookup needs to inspect other eligible values.
        held = {k for k, state in selection.items() if state != "current"}
        try:
            if hasattr(_MANAGER, "iter_items"):
                options = {"exclude_keys": held} if held else {}
                store_items = _MANAGER.iter_items(
                    include_pruned=False, touch=False, **options
                )
            elif isinstance(raw_store, dict):
                store_items = [
                    (str(k), v) for k, v in raw_store.items() if k not in held
                ]
        except Exception:
            store_items = []

    def _collect_recent(limit: int = 5) -> tuple[list[str], list[dict[str, Any]]]:
        ranked: list[tuple[float, float, str, Any]] = []
        for key_str, raw_item in store_items:
            item = raw_item if isinstance(raw_item, dict) else {"value": raw_item}
            if not _item_allowed(item, key_str):
                continue
            multiplier = _lifecycle_multiplier(item)
            if multiplier <= 0:
                continue
            if overview and (
                item.get("encrypted") or item.get("sensitivity") == "secret"
            ):
                continue
            ranked.append(
                (
                    _item_timestamp(item) * multiplier,
                    _item_timestamp(item),
                    key_str,
                    item,
                )
            )
        ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
        recent_keys = [row[2] for row in ranked[:limit]]
        details: list[dict[str, Any]] = []
        for _scored_ts, _ts, key_str, item in ranked[:limit]:
            snippet = _make_snippet(_item_text(item), "", 250)
            entry: Dict[str, Any] = {
                "key": key_str,
                "source_ref": {"key": key_str},
                "match": "recent",
            }
            if snippet:
                entry["snippet"] = snippet
            details.append(entry)
        return recent_keys, details

    def _collect_matches(
        query: str, limit: int = 5
    ) -> tuple[list[str], list[dict[str, Any]], list[tuple[str, float]]]:
        matches: list[tuple[float, float, str, Any, str]] = []
        key_scores: list[tuple[str, float]] = []
        q = query.lower()
        for key_str, raw_item in store_items:
            item = raw_item if isinstance(raw_item, dict) else {"value": raw_item}
            if not _item_allowed(item, key_str):
                continue
            multiplier = _lifecycle_multiplier(item)
            if multiplier <= 0:
                continue
            key_lower = key_str.lower()
            key_score = _score_match(q, key_lower)
            value_text = _item_text(item)
            value_lower = value_text.lower() if value_text else ""
            value_score = _score_match(q, value_lower)
            key_scores.append((key_str, key_score))
            score = max(key_score, value_score) * multiplier
            if score <= 0:
                continue
            match_type = "value" if value_score > key_score else "key"
            matches.append(
                (
                    score,
                    _item_timestamp(item),
                    key_str,
                    item,
                    match_type,
                )
            )
        matches.sort(key=lambda row: (row[0], row[1]), reverse=True)
        details: list[dict[str, Any]] = []
        seen: set[str] = set()
        for score, _ts, key_str, item, match_type in matches[:limit]:
            if key_str in seen:
                continue
            seen.add(key_str)
            snippet = _make_snippet(_item_text(item), query, 250)
            entry: Dict[str, Any] = {
                "key": key_str,
                "source_ref": {"key": key_str},
                "match": match_type,
                "score": round(score, 4),
            }
            if snippet:
                entry["snippet"] = snippet
            details.append(entry)
        return [entry["key"] for entry in details], details, key_scores

    def _canonical_memory_item(
        meta: Dict[str, Any]
    ) -> tuple[Optional[str], Optional[dict[str, Any]]]:
        memory_key = memory_key_from_meta(meta)
        if not memory_key:
            return None, None
        try:
            item = _MANAGER.get_item(memory_key, include_pruned=True, touch=False)
        except TypeError:
            item = _MANAGER.get_item(memory_key)
        if not isinstance(item, dict):
            return memory_key, None
        return memory_key, item

    def _knowledge_allowed(meta: Dict[str, Any], *, text_hit=None) -> bool:
        if not isinstance(meta, dict):
            return True
        if meta.get("rag_excluded") or meta.get("excluded"):
            return False
        if selection.get(memory_key_from_meta(meta)) not in {None, "current"}:
            return False
        memory_key, canonical_item = _canonical_memory_item(meta)
        if memory_key:
            if canonical_item is None:
                return False
            if _lifecycle_multiplier(canonical_item) <= 0:
                return False
            meta.setdefault("memory_key", memory_key)
            for field in (
                "lifecycle",
                "grounded_at",
                "occurs_at",
                "review_at",
                "decay_at",
                "pruned_at",
                "last_confirmed_at",
                "updated_at",
            ):
                value = canonical_item.get(field)
                if value is not None:
                    meta[field] = value
            if canonical_item.get("rag_excluded"):
                return False
            lvl = str(canonical_item.get("sensitivity", "mundane")).lower()
            if lvl == "secret" and for_external_flag:
                return False
            if lvl == "protected" and for_external_flag and not allow_protected_flag:
                return False
            if (
                workspace_item_exclusion_reason(
                    namespace=canonical_item.get("source_sync_namespace")
                    or meta.get("source_sync_namespace"),
                    values=_memory_recall_candidates(memory_key, canonical_item)
                    + [
                        value
                        for value in (
                            meta.get("source"),
                            meta.get("root_source"),
                            meta.get("source_path"),
                            meta.get("relative_path"),
                        )
                        if value
                    ],
                    profiles=workspace_recall_profiles,
                    purpose="default_recall",
                )
                is not None
            ):
                return False
            value = canonical_item.get("value")
            wording = memory_retrieval_value(value)
            if text_hit is not None and wording is not value:
                # An older index may have embedded the entire memory.save request,
                # including private graph labels that are absent from the note.
                hint = canonical_item.get("hint")
                projection = (
                    f"key: {memory_key}\n"
                    + (f"hint: {hint}\n" if hint else "")
                    + wording
                )
                indexed = " ".join(str(text_hit.get("text") or "").split())
                if not indexed or indexed not in " ".join(projection.split()):
                    grounded = recall_word_score(
                        recall_terms(candidate_key), wording, memory_key, hint
                    )
                    if not grounded:
                        ungrounded_legacy_keys.add(memory_key)
                        return False
                    text_hit["score"] = grounded
                text_hit["text"] = wording
            return True
        lvl = str(meta.get("sensitivity", "mundane")).lower()
        if lvl == "secret" and for_external_flag:
            return False
        if lvl == "protected" and for_external_flag and not allow_protected_flag:
            return False
        if (
            workspace_item_exclusion_reason(
                namespace=meta.get("source_sync_namespace"),
                values=[
                    value
                    for value in (
                        meta.get("source"),
                        meta.get("root_source"),
                        meta.get("source_path"),
                        meta.get("relative_path"),
                        meta.get("content_hash"),
                        meta.get("filename"),
                        meta.get("key"),
                        meta.get("title"),
                    )
                    if value
                ],
                profiles=workspace_recall_profiles,
                purpose="default_recall",
            )
            is not None
        ):
            return False
        return True

    if document_ref is not None:
        identifier = document_ref["knowledge_id"]
        try:
            service = get_rag_service(raise_http=False)
            store = getattr(service, "canonical_store", None)
            if store is None:
                return {
                    "error": "retrieval_unavailable",
                    "unavailable_sources": ["canonical"],
                }
            document = store.get_item(identifier)
        except Exception:
            return {
                "error": "retrieval_unavailable",
                "unavailable_sources": ["canonical"],
            }
        if document and document.get("knowledge_id") == identifier:
            meta = document.get("metadata")
            # The canonical store also holds memory projections. A document ID
            # must never bypass the live memory record's current/review rules.
            if (
                isinstance(meta, dict)
                and not memory_key_from_meta(meta)
                and meta.get("kind") != "memory"
                and meta.get("type") != "memory"
                and not meta.get("archived")
                and _knowledge_allowed(meta)
            ):
                return {
                    "source_ref": document_ref,
                    "kind": meta.get("kind") or "document",
                    "version": document["version"],
                    "value": document["text"],
                }
        return {"error": "not_found", "source_ref": document_ref}

    def _knowledge_score(
        match: Dict[str, Any], meta: Dict[str, Any]
    ) -> Optional[float]:
        raw_score = match.get("score")
        if not isinstance(raw_score, (int, float)):
            return None
        score = float(raw_score)
        _memory_key, canonical_item = _canonical_memory_item(meta)
        if canonical_item is not None:
            score *= _lifecycle_multiplier(canonical_item)
        return score

    def _search_knowledge(query: str) -> list[dict[str, Any]]:
        if normalized_mode in {"memory", "clip"}:
            return []
        service = get_rag_service(raise_http=False)
        candidate_limit = (
            max(10, search_limit * 5) if normalized_mode == "hybrid" else search_limit
        )
        raw_matches, failed = collect_text_candidates(
            service, query, candidate_limit, mode=normalized_mode
        )
        unavailable_sources.extend(failed)
        candidate_keys = {memory_key_from_meta(hit["metadata"]) for hit in raw_matches}
        candidate_keys.discard(None)
        states = current_source_states(store_path, candidate_keys)
        for key_name in candidate_keys:
            selection.pop(key_name, None)
        selection.update(states)
        eligible = []
        for match in raw_matches:
            if not isinstance(match, dict):
                continue
            meta = match.get("metadata")
            meta = dict(meta) if isinstance(meta, dict) else {}
            hit = {**match, "metadata": meta}
            if _knowledge_allowed(meta, text_hit=hit):
                _, current = _canonical_memory_item(meta)
                if current:
                    # Rank and quote the current wording, including when an
                    # older mirror matched a previous version of this memory.
                    hit["text"] = _item_text(current)
                    hit["score"] = _knowledge_score(hit, meta)
                eligible.append(hit)
        # The index search above can outlive a correction or a review decision.
        graph_sources = {}
        if graph_matches:
            graph_states = current_source_states(
                store_path, [hit["metadata"]["memory_key"] for hit in graph_matches]
            )
            for hit in graph_matches:
                key_name = hit["metadata"]["memory_key"]
                if graph_states.get(key_name) not in {None, "current"}:
                    continue
                _, current = _canonical_memory_item(hit["metadata"])
                if graph_hit_is_current(hit, current) and _item_allowed(
                    current, key_name
                ):
                    graph_sources[key_name] = hit
        normalized_matches: list[dict[str, Any]] = []
        seen: set[str] = set()
        candidates = group_source_candidates(
            query, eligible, list(graph_sources.values())
        )
        if normalized_mode == "hybrid":
            candidates = rank_source_evidence(query, candidates)
        for match in candidates:
            meta = match["metadata"]
            match_id = str(match.get("id") or meta.get("knowledge_id") or "")
            dedupe_key = match_id or str(
                meta.get("source") or meta.get("root_source") or ""
            )
            if dedupe_key and dedupe_key in seen:
                continue
            if dedupe_key:
                seen.add(dedupe_key)
            excerpt = str(match.get("text") or "")
            resolved_memory_key = memory_key_from_meta(meta)
            if resolved_memory_key in graph_sources:
                excerpt = graph_sources[resolved_memory_key]["text"]
            elif resolved_memory_key:
                _, current_item = _canonical_memory_item(meta)
                excerpt = _item_text(current_item) if current_item else ""
            snippet = _make_snippet(excerpt, query, 250)
            adjusted_score = match.get("score")
            entry: Dict[str, Any] = {
                "id": match_id or None,
                "match": str(
                    match.get("retrieved_via") or meta.get("retrieved_via") or "vector"
                ),
                "kind": meta.get("kind") or meta.get("type"),
                "source": meta.get("source") or meta.get("root_source"),
                "score": round(adjusted_score, 4)
                if isinstance(adjusted_score, (int, float))
                else None,
            }
            if meta.get("retrieval_methods"):
                entry["retrieval_methods"] = meta["retrieval_methods"]
            if resolved_memory_key:
                entry["key"] = resolved_memory_key
                entry["source_ref"] = {"key": resolved_memory_key}
            elif meta.get("knowledge_id"):
                entry["source_ref"] = {"knowledge_id": meta["knowledge_id"]}
            if snippet:
                entry["snippet"] = snippet
            normalized_matches.append(entry)
            if len(normalized_matches) >= search_limit:
                break
        return normalized_matches

    def _guess_image_mime(name: Any, url: Any) -> Optional[str]:
        for candidate in (name, url):
            text = str(candidate or "").strip()
            if not text:
                continue
            lowered = text.lower()
            if lowered.endswith((".png", ".apng")):
                return "image/png"
            if lowered.endswith((".jpg", ".jpeg")):
                return "image/jpeg"
            if lowered.endswith(".webp"):
                return "image/webp"
            if lowered.endswith(".gif"):
                return "image/gif"
            if lowered.endswith(".bmp"):
                return "image/bmp"
            if lowered.endswith(".svg"):
                return "image/svg+xml"
        return None

    def _build_image_attachment(meta: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(meta, dict):
            return None
        content_hash = str(meta.get("content_hash") or "").strip()
        filename = str(meta.get("filename") or content_hash or "image").strip()
        url = str(meta.get("url") or "").strip()
        content_type = (
            str(meta.get("content_type") or meta.get("mime_type") or "").strip()
            or _guess_image_mime(filename, url)
            or ""
        )
        if content_type and not content_type.lower().startswith("image/"):
            return None
        if not url and content_hash:
            url = f"/api/attachments/{content_hash}/{filename}"
        if not url and not content_hash:
            return None
        attachment: Dict[str, Any] = {"name": filename}
        if url:
            attachment["url"] = url
        if content_hash:
            attachment["content_hash"] = content_hash
        if content_type:
            attachment["type"] = content_type
        for field in ("origin", "relative_path", "capture_source"):
            value = meta.get(field)
            if isinstance(value, str) and value.strip():
                attachment[field] = value.strip()
        return attachment

    def _search_image_knowledge(
        query: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if not query:
            return [], []
        clip_service = get_clip_rag_service(raise_http=False)
        if not clip_service:
            unavailable_sources.append("images")
            return [], []
        caption_service = get_rag_service(raise_http=False)
        try:
            raw_matches = clip_service.query(query, top_k=image_limit) or []
        except Exception:
            unavailable_sources.append("images")
            raw_matches = []
        normalized: list[dict[str, Any]] = []
        attachments: list[dict[str, Any]] = []
        seen: set[str] = set()
        for match in raw_matches:
            if not isinstance(match, dict):
                continue
            meta = match.get("metadata")
            meta = dict(meta) if isinstance(meta, dict) else {}
            caption_id = meta.get("caption_doc_id") or match.get("id")
            trace = None
            if caption_service and caption_id:
                try:
                    trace = caption_service.trace(str(caption_id))
                except Exception:
                    trace = None
            trace_meta = (
                trace.get("metadata")
                if isinstance(trace, dict) and isinstance(trace.get("metadata"), dict)
                else {}
            )
            merged_meta = dict(trace_meta)
            for field in (
                "source",
                "root_source",
                "filename",
                "content_hash",
                "content_type",
                "url",
                "origin",
                "relative_path",
                "capture_source",
                "caption_model",
                "placeholder",
            ):
                if field in meta and field not in merged_meta:
                    merged_meta[field] = meta[field]
            merged_meta["retrieved_via"] = "clip"
            if not _knowledge_allowed(merged_meta):
                continue
            attachment = _build_image_attachment(merged_meta)
            dedupe_key = (
                str(merged_meta.get("content_hash") or "").strip().lower()
                or str((attachment or {}).get("url") or "").strip().lower()
                or str(merged_meta.get("source") or "").strip().lower()
                or str(caption_id or match.get("id") or "").strip().lower()
            )
            if dedupe_key and dedupe_key in seen:
                continue
            if dedupe_key:
                seen.add(dedupe_key)
            caption_text = ""
            if isinstance(trace, dict):
                caption_text = str(trace.get("text") or "")
            if not caption_text:
                caption_text = str(match.get("text") or "")
            entry: Dict[str, Any] = {
                "id": str(caption_id or match.get("id") or "") or None,
                "match": "clip",
                "kind": merged_meta.get("kind") or merged_meta.get("type") or "image",
                "source": merged_meta.get("source") or merged_meta.get("root_source"),
                "score": (
                    round(float(match.get("score")), 4)
                    if isinstance(match.get("score"), (int, float))
                    else None
                ),
                "caption": caption_text,
                "filename": merged_meta.get("filename"),
                "content_hash": merged_meta.get("content_hash"),
                "url": merged_meta.get("url"),
                "content_type": merged_meta.get("content_type"),
                "caption_model": merged_meta.get("caption_model"),
                "placeholder": bool(merged_meta.get("placeholder")),
            }
            if attachment:
                entry["attachment"] = attachment
                attachments.append(dict(attachment))
            if memory_key := memory_key_from_meta(merged_meta):
                entry.update(key=memory_key, source_ref={"key": memory_key})
            normalized.append(entry)
            if len(normalized) >= image_limit:
                break
        return normalized, attachments

    if overview:
        _, recent = _collect_recent(search_limit)
        return {
            "query": requested_key,
            "selection": "recent_memories",
            "matches": recent,
        }
    if not candidate_key:
        recent_keys, recent_details = _collect_recent()
        return {
            "error": "missing_key",
            "requested_key": requested_key,
            "suggestions": recent_keys,
            "suggestions_detail": recent_details,
            "recent_keys": recent_keys,
            "mode": normalized_mode,
        }

    resolved_key = candidate_key
    resolved_via: str | None = None
    suggestions: list[str] = []
    suggestions_detail: list[dict[str, Any]] = []
    recent_keys: list[str] = []
    if not item and normalized_mode not in {"vector", "clip"} and not graph_matches:
        suggestions, suggestions_detail, key_scores = _collect_matches(candidate_key)
        recent_keys, recent_details = _collect_recent()
        if not suggestions_detail and recent_details:
            suggestions_detail = recent_details
            suggestions = [entry["key"] for entry in suggestions_detail]

        query = candidate_key.lower()
        allowed_keys: list[str] = []
        for key_str, raw_item in store_items:
            entry = raw_item if isinstance(raw_item, dict) else {"value": raw_item}
            if _item_allowed(entry, key_str):
                allowed_keys.append(key_str)
        prefix_hits = [k for k in allowed_keys if k.lower().startswith(query)]
        fuzzy_key: str | None = None
        exact_casefold = [k for k in prefix_hits if k.lower() == query]
        if len(exact_casefold) == 1:
            fuzzy_key = exact_casefold[0]
        elif len(prefix_hits) == 1:
            fuzzy_key = prefix_hits[0]
        elif not prefix_hits and key_scores:
            top = sorted(key_scores, key=lambda row: row[1], reverse=True)[:2]
            # A typo between two near-identical source keys needs a selection.
            if top[0][1] >= 0.9 and (len(top) == 1 or top[0][1] - top[1][1] >= 0.05):
                fuzzy_key = top[0][0]

        if fuzzy_key:
            resolved_key = fuzzy_key
            resolved_via = "fuzzy"
            item = _MANAGER.get_item(resolved_key)

    image_search_requested = include_images_flag or normalized_mode == "clip"
    if not item:
        knowledge_matches = _search_knowledge(candidate_key)
        if ungrounded_legacy_keys:
            # A stale graph-only hit is not a suggestion for the same query.
            suggestions = [
                key for key in suggestions if key not in ungrounded_legacy_keys
            ]
            suggestions_detail = [
                row
                for row in suggestions_detail
                if row["key"] not in ungrounded_legacy_keys
            ]
            recent_keys = [
                key for key in recent_keys if key not in ungrounded_legacy_keys
            ]
        image_matches: list[dict[str, Any]] = []
        image_attachments: list[dict[str, Any]] = []
        if image_search_requested:
            image_matches, image_attachments = _search_image_knowledge(candidate_key)
        if knowledge_matches or image_matches:
            return _with_supporting_source(
                {
                    "query": requested_key,
                    "mode": normalized_mode,
                    "matches": knowledge_matches,
                    "image_matches": image_matches,
                    "image_attachments": image_attachments,
                    "suggestions": suggestions,
                    "suggestions_detail": suggestions_detail,
                    "recent_keys": recent_keys,
                },
                [m["key"] for m in knowledge_matches if m.get("key")],
            )
        if unavailable_sources and include_source_ref is True:
            return {
                "error": "retrieval_unavailable",
                "unavailable_sources": unavailable_sources,
                "requested_key": requested_key,
                "mode": normalized_mode,
                "suggestions_detail": suggestions_detail,
            }
        if suggestions or suggestions_detail or recent_keys:
            return {
                "error": "not_found",
                "requested_key": requested_key,
                "suggestions": suggestions,
                "suggestions_detail": suggestions_detail,
                "recent_keys": recent_keys,
                "mode": normalized_mode,
            }
        if include_source_ref is True:
            return {
                "error": "not_found",
                "requested_key": requested_key,
                "mode": normalized_mode,
            }
        return None
    if not isinstance(item, dict):
        if include_source_ref is True:
            return {
                "key": resolved_key,
                "value": item,
                "source_ref": {"key": resolved_key},
            }
        return item
    lvl = str(item.get("sensitivity", "mundane")).lower()
    if for_external_flag:
        if lvl == "secret":
            return None
        if lvl == "protected" and not allow_protected_flag:
            return None
    value = item.get("value")
    if resolved_via:
        value = memory_retrieval_value(value)
    image_matches: list[dict[str, Any]] = []
    image_attachments: list[dict[str, Any]] = []
    if image_search_requested:
        image_matches, image_attachments = _search_image_knowledge(candidate_key)
    if include_images_flag:
        response: Dict[str, Any] = {
            "value": value,
            "key": resolved_key,
            "source_ref": {"key": resolved_key},
            "mode": normalized_mode,
            "image_matches": image_matches,
            "image_attachments": image_attachments,
        }
        if resolved_via:
            response["match"] = resolved_via
            response["requested_key"] = requested_key
            response["resolved_key"] = resolved_key
        return _with_supporting_source(response, [resolved_key])
    if resolved_via:
        return _with_supporting_source(
            {
                "match": resolved_via,
                "requested_key": requested_key,
                "resolved_key": resolved_key,
                "key": resolved_key,
                "source_ref": {"key": resolved_key},
                "value": value,
                "mode": normalized_mode,
            },
            [resolved_key],
        )
    if include_source_ref is True:
        return _with_supporting_source(
            {
                "key": resolved_key,
                "value": value,
                "source_ref": {"key": resolved_key},
            },
            [resolved_key],
        )
    return value


def decay_memories(
    rate: float | object = _DEFAULT, *, user: str, signature: str
) -> str:
    payload: Dict[str, Any] = {}
    if rate is not _DEFAULT:
        payload["rate"] = rate
    verify_signature(signature, user, "decay_memories", payload)
    if _MANAGER is None:
        raise RuntimeError("memory manager not available")
    return "deprecated: memory lifecycle is automatic"
