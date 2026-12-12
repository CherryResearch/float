"""Bounded management of a verified local Maya server, separate from inference."""

from __future__ import annotations

import ipaddress
import math
from typing import Any
from urllib.parse import urlsplit

import requests
from app.server_presets import find_server_preset, resolve_server_auth_token

_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


class MayaRuntimeError(Exception):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def _text(value: Any, limit: int = 240) -> str | None:
    if not isinstance(value, str):
        return None
    return "".join(char for char in value if char >= " " and char != "\x7f")[:limit]


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _mapping(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _reload_state(value):
    value = _mapping(value)
    return (
        {
            "state": _text(value.get("state"), 32),
            "from": _number(value.get("from")),
            "to": _number(value.get("to")),
            "error": _text(value.get("error")),
        }
        if value
        else None
    )


def _origin(target: str) -> tuple[str, ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        parsed = urlsplit(target)
        port = parsed.port
        host = parsed.hostname or ""
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/", "/v1", "/v1/"}
            or any(char.isspace() for char in target)
            or "%" in host
        ):
            raise ValueError
        # Pin localhost to an address rather than trusting DNS or environment proxies.
        address = ipaddress.ip_address(
            "127.0.0.1" if host.lower() == "localhost" else host
        )
        host = f"[{address}]" if address.version == 6 else str(address)
        return f"{parsed.scheme}://{host}{':' + str(port) if port else ''}", address
    except ValueError as exc:
        raise MayaRuntimeError(
            "Maya controls require a local IP URL, optionally ending in /v1.", 400
        ) from exc


def _target(cfg: dict, server_url: str | None, preset_id: str | None):
    target = str(server_url or cfg.get("server_url") or "").strip()
    origin, address = _origin(target)
    trusted = address.is_loopback
    if not trusted and any(address in net for net in _PRIVATE_NETWORKS):
        preset = find_server_preset(cfg, base_url=target, preset_id=preset_id)
        configured = str(cfg.get("server_url") or "").strip()
        trusted = bool(preset) or target.rstrip("/") == configured.rstrip("/")
    if not trusted:
        raise MayaRuntimeError(
            "Maya controls are available for localhost or a saved private-IP server.",
            400,
        )
    token = resolve_server_auth_token(cfg, target, preset_id=preset_id)
    return target, origin, {"Authorization": f"Bearer {token}"} if token else {}


def _request(client, origin, path, *, method="GET", payload=None, timeout=4):
    try:
        response = client.request(
            method,
            origin + path,
            json=payload,
            timeout=(2, timeout),
            allow_redirects=False,
        )
        if 300 <= response.status_code < 400:
            raise MayaRuntimeError("Maya runtime endpoints must not redirect.", 502)
        if len(response.content) > 256 * 1024:
            raise MayaRuntimeError(
                "Maya runtime response exceeded the size limit.", 502
            )
        try:
            data = _mapping(response.json())
        except ValueError as exc:
            raise MayaRuntimeError(
                "Maya returned an invalid runtime response.", 502
            ) from exc
        if not 200 <= response.status_code < 300:
            detail = data.get("error")
            detail = detail.get("message") if isinstance(detail, dict) else detail
            message = _text(detail) or f"Maya returned HTTP {response.status_code}."
            code = (
                response.status_code
                if response.status_code in {400, 401, 403, 404, 409}
                else 502
            )
            raise MayaRuntimeError(message, code)
        return data
    except requests.Timeout as exc:
        message = "Maya runtime request timed out."
        if method == "POST":
            message += (
                " Check its status before retrying; the action may still complete."
            )
        raise MayaRuntimeError(message, 504) from exc
    except requests.RequestException as exc:
        raise MayaRuntimeError("Could not reach the Maya runtime server.", 502) from exc


def _unsupported(target, error, *, reachable=False):
    return {
        "provider": None,
        "server_url": target,
        "supported": False,
        "reachable": reachable,
        "capabilities": {
            "load_unload": False,
            "context_length": False,
            "sampling": False,
        },
        "last_error": str(error),
    }


def _snapshot(client, origin, target):
    status = _request(client, origin, "/v1/status")
    model = _text(status.get("model"), 512)
    if status.get("service") != "maya" or not model:
        raise MayaRuntimeError("This server does not identify itself as Maya.")
    health = _request(client, origin, "/health")
    if health.get("model") != model or not isinstance(health.get("unloaded"), bool):
        raise MayaRuntimeError("Maya health and runtime identity do not match.")
    context = _request(client, origin, "/api/context")
    # Unlike health.unloaded, this inventory checks whether the engine is alive.
    loaded = None
    liveness_error = None
    try:
        inventory = _request(client, origin, "/v1/models")
        if not isinstance(inventory.get("data"), list):
            raise MayaRuntimeError("Maya returned an invalid model inventory.", 502)
        loaded = not health["unloaded"] and any(
            isinstance(item, dict)
            and item.get("id") == model
            and _mapping(item.get("status")).get("value") == "loaded"
            for item in inventory["data"]
        )
    except MayaRuntimeError:
        liveness_error = "Could not verify whether the Maya engine is loaded."
    try:
        shared = _request(client, origin, "/settings", timeout=1)
    except MayaRuntimeError:
        # Older servers can still expose health and management without settings.
        shared = {}
    try:
        management = (
            _request(client, origin, "/api/version").get("version") == "0.0.0-maya"
        )
    except MayaRuntimeError:
        management = False
    defaults = {**_mapping(health.get("defaults")), **_mapping(shared.get("defaults"))}
    defaults = {
        key: value
        for key, value in defaults.items()
        if key in {"temperature", "top_p", "top_k", "min_p", "max_tokens"}
        and _number(value) is not None
    } | {
        "reasoning_effort": _text(
            _mapping(shared.get("defaults")).get("reasoning_effort")
            or _mapping(health.get("defaults")).get("reasoning_effort"),
            32,
        )
    }
    machine = _mapping(status.get("machine"))
    card = _mapping(machine.get("gpu"))
    ram = _mapping(machine.get("ram"))

    def byte_value(data, key, unit):
        value = _number(data.get(key))
        return round(value * unit) if value is not None else None

    gpu = []
    if card:
        gpu.append(
            {
                "name": _text(card.get("name")),
                "used_bytes": byte_value(card, "used_mib", 1024**2),
                "total_bytes": byte_value(card, "total_mib", 1024**2),
                "util_pct": _number(card.get("util_pct")),
                "temp_c": _number(card.get("temp_c")),
            }
        )
    reload = _reload_state(context.get("reload"))
    minimum, maximum = _number(context.get("min")), _number(context.get("max"))
    runtime_status = _text(health.get("status"), 32)
    if loaded is None:
        runtime_status = "unknown"
    elif health["unloaded"]:
        runtime_status = "unloaded"
    elif not loaded and runtime_status not in {"reloading", "updating"}:
        runtime_status = "stopped"
        liveness_error = "The Maya server is reachable, but its engine is stopped."
    return {
        "provider": "maya",
        "server_url": target,
        "supported": True,
        "reachable": True,
        "model": model,
        "model_label": _text(health.get("model_label")) or model,
        "version": _text(health.get("version"), 40),
        "status": runtime_status,
        "loaded": loaded,
        "context_length": _number(context.get("context")),
        "context": {"min": minimum, "max": maximum, "reload": reload},
        "defaults": defaults,
        "defaults_scope": "server_reference" if shared else "model_reference",
        "resources": {
            "gpu": gpu,
            "system": {
                "used_bytes": byte_value(ram, "used_gib", 1024**3),
                "total_bytes": byte_value(ram, "total_gib", 1024**3),
            },
        },
        "capabilities": {
            "load_unload": management and loaded is not None,
            "context_length": loaded is not None
            and minimum is not None
            and maximum is not None
            and 0 < minimum <= maximum,
            "sampling": False,
        },
        "busy": bool(_number(_mapping(status.get("activity")).get("in_flight")))
        or bool(reload and reload["state"] in {"waiting", "running"})
        or health.get("status") in {"reloading", "updating"},
        "last_error": (reload["error"] if reload else None) or liveness_error,
    }


def maya_runtime(
    cfg,
    server_url=None,
    preset_id=None,
    *,
    action=None,
    model=None,
    context_length=None,
):
    try:
        target, origin, headers = _target(cfg, server_url, preset_id)
    except MayaRuntimeError as exc:
        if action:
            raise
        return _unsupported(str(server_url or cfg.get("server_url") or ""), exc)
    with requests.Session() as client:
        client.trust_env = False
        client.headers.update(headers)
        try:
            snapshot = _snapshot(client, origin, target)
        except MayaRuntimeError as exc:
            if action:
                raise
            return _unsupported(target, exc)
        if action is None:
            return snapshot
        if model and model != snapshot["model"]:
            raise MayaRuntimeError(
                "The selected model changed. Refresh before changing its runtime."
            )
        if snapshot["busy"]:
            raise MayaRuntimeError(
                "Maya is busy. Wait for its current work before changing the runtime."
            )
        if action in {"load", "unload"}:
            if not snapshot["capabilities"]["load_unload"]:
                raise MayaRuntimeError(
                    "This Maya server has model management disabled."
                )
            result = _request(
                client,
                origin,
                f"/models/{action}",
                method="POST",
                payload={"model": snapshot["model"]},
                timeout=240 if action == "load" else 10,
            )
        elif action == "context":
            minimum, maximum = snapshot["context"]["min"], snapshot["context"]["max"]
            if (
                not snapshot["capabilities"]["context_length"]
                or not minimum <= context_length <= maximum
            ):
                raise MayaRuntimeError(
                    f"Context must be between {minimum} and {maximum} tokens.", 400
                )
            result = _request(
                client,
                origin,
                "/api/context",
                method="POST",
                payload={"max_context": context_length},
            )
        else:
            raise MayaRuntimeError("Unsupported Maya runtime action.", 400)
        try:
            updated = _snapshot(client, origin, target)
        except MayaRuntimeError:
            updated = {
                **snapshot,
                "last_error": "The action was accepted, but refreshing Maya status failed.",
            }
            if action == "context" and isinstance(result.get("reload"), dict):
                # Keep the accepted reload visible if the follow-up read failed.
                reload = _reload_state(result["reload"])
                updated["context"]["reload"] = reload
                updated["busy"] = reload["state"] in {"waiting", "running"}
        return {**updated, "action": action, "accepted": True}
