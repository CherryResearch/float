from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

_SKIP_IMPLICIT_DEFAULTS: Dict[str, set[str]] = {
    "memory.save": {
        "reflect_after_save",
        "reflection_prompt",
        "reflection_run_now",
    },
    "remember": {
        "reflect_after_save",
        "reflection_prompt",
        "reflection_run_now",
    },
}


def _coerce_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(float(text))
        except Exception:
            return None
    try:
        return int(value)
    except Exception:
        return None


def _coerce_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool):
        return float(int(value))
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except Exception:
            return None
    try:
        return float(value)
    except Exception:
        return None


def _coerce_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "y", "on"}:
            return True
        if lowered in {"false", "0", "no", "n", "off"}:
            return False
    return None


def _value_matches_json_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict) and not isinstance(value, list)
    if expected == "null":
        return value is None
    return False


def _schema_for_tool(tool_name: str) -> Optional[dict]:
    try:
        from app.tool_specs import BUILTIN_TOOL_SPECS

        spec = BUILTIN_TOOL_SPECS.get(tool_name)
        if not isinstance(spec, dict):
            return None
        params = spec.get("parameters")
        if isinstance(params, dict) and params.get("type") == "object":
            return params
    except Exception:
        return None
    return None


def normalize_memory_reference(tool_name: str, args: Dict[str, Any]) -> None:
    """Keep directed lookups exact, including a source_ref pasted from a prior hit."""
    reference = args.get("source_ref")
    query = args.get("query")
    if (
        tool_name == "recall"
        and isinstance(query, str)
        and query.startswith("memory_key:")
    ):
        if reference is not None or set(args).intersection(
            {"key", "search", "text", "content", "version_id", "proposal_id"}
        ):
            raise ValueError("Supply one exact memory reference.")
        args.pop("query")
        args["source_ref"] = {"key": query.removeprefix("memory_key:")}
    document_query = isinstance(query, str) and query.startswith("knowledge_id:")
    document_ref = isinstance(reference, dict) and "knowledge_id" in reference
    if tool_name == "recall" and (document_ref or document_query):
        if document_ref and (set(reference) != {"knowledge_id"} or "query" in args):
            raise ValueError("Supply one exact knowledge document reference.")
        if document_query and "source_ref" in args:
            raise ValueError("Supply one exact knowledge document reference.")
        if args.get("mode") not in (None, "exact") or set(args).intersection(
            {
                "key",
                "search",
                "text",
                "content",
                "id",
                "doc_id",
                "document_id",
                "version_id",
                "proposal_id",
            }
        ):
            raise ValueError("A document reference can only open its exact record.")
        identifier = (
            reference["knowledge_id"]
            if document_ref
            else query.removeprefix("knowledge_id:")
        )
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError(
                "The exact knowledge document ID must be a nonempty string."
            )
        args.pop("query", None)
        args["source_ref"] = {"knowledge_id": identifier}
        args["mode"] = "exact"
        return
    if "source_ref" in args:
        ref = args.pop("source_ref")
        if (
            not isinstance(ref, dict)
            or not isinstance(ref.get("key"), str)
            or not ref["key"].strip()
            or set(ref) - {"key", "version_id", "proposal_id"}
        ):
            raise ValueError("Use a returned memory source_ref with its exact key.")
        for field, value in ref.items():
            if field in args and (
                type(args[field]) is not type(value) or args[field] != value
            ):
                raise ValueError(f"Conflicting source_ref and {field} arguments.")
            args[field] = value
        if tool_name == "recall" and set(ref) == {"key"}:
            if args.get("mode") not in (None, "exact"):
                raise ValueError("Use exact mode when reopening a memory source_ref.")
            args["mode"] = "exact"
    if "key" in args and not isinstance(args["key"], str):
        raise ValueError("A memory key must be a string.")
    if tool_name == "search_memory_history" and set(args) - {
        "query",
        "key",
        "version_id",
        "proposal_id",
        "cursor",
    }:
        raise ValueError(
            "Use a returned source_ref or a literal query to search memory history."
        )
    if tool_name == "search_memory_history":
        for field in ("query", "cursor"):
            if field in args and not isinstance(args[field], str):
                raise ValueError(f"History {field} must be a string.")
    if tool_name == "recall" and set(args).intersection(
        {"id", "document_id", "doc_id", "knowledge_id"}
    ):
        raise ValueError(
            "For a memory use its source_ref. A knowledge document ID identifies a separate record."
        )
    ids = {"version_id", "proposal_id"}.intersection(args)
    if not ids:
        return
    if tool_name == "recall":
        raise ValueError("Use search_memory_history for a version or proposal ID.")
    if len(ids) != 1 or not (args.get("key") or "").strip():
        raise ValueError("An exact history lookup needs its source key and one ID.")
    if "version_id" in args:
        ident = args["version_id"]
        # Identifiers must never pass through numeric limit clamping or float rounding.
        if (
            isinstance(ident, str)
            and ident.isascii()
            and ident.isdecimal()
            and len(ident) <= 19
        ):
            ident = int(ident)
        if type(ident) is not int or not 1 <= ident <= 2**63 - 1:
            raise ValueError("Use the positive integer version_id returned by history.")
        args["version_id"] = ident
    elif not isinstance(args["proposal_id"], str) or not args["proposal_id"].strip():
        raise ValueError("Use the proposal_id string returned by history.")


def _apply_aliases(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name in {"recall", "search_memory_history"}:
        normalize_memory_reference(tool_name, args)
    if tool_name == "search_web":
        alias_map = {
            "topn": "max_results",
            "top_n": "max_results",
            "top_k": "max_results",
            "num_results": "max_results",
            "limit": "max_results",
        }
        for alias, canonical in alias_map.items():
            if alias in args and canonical not in args:
                args[canonical] = args.get(alias)
        for alias in list(alias_map.keys()):
            args.pop(alias, None)
        # Common non-schema args emitted by some models/providers.
        args.pop("source", None)
    elif tool_name == "tool_info":
        if "tool_name" not in args:
            tools_value = args.get("tools")
            if isinstance(tools_value, str) and tools_value.strip():
                args["tool_name"] = tools_value.strip()
            elif (
                isinstance(tools_value, list)
                and len(tools_value) == 1
                and isinstance(tools_value[0], str)
                and tools_value[0].strip()
            ):
                args["tool_name"] = tools_value[0].strip()
            elif isinstance(args.get("name"), str) and str(args.get("name")).strip():
                args["tool_name"] = str(args["name"]).strip()
        args.pop("tools", None)
        args.pop("name", None)
    elif tool_name == "memory.save":
        if "text" not in args:
            for alias in ("content", "value", "note", "body"):
                if alias in args:
                    args["text"] = args.get(alias)
                    break
        for alias in ("content", "value", "note", "body"):
            if alias != "text":
                args.pop(alias, None)
    elif tool_name == "remember":
        if "value" not in args:
            for alias in ("content", "text", "note", "body"):
                if alias in args:
                    args["value"] = args.get(alias)
                    break
        for alias in ("content", "text", "note", "body"):
            args.pop(alias, None)
    elif tool_name == "graph.update":
        if "nodes" not in args and "graph_nodes" in args:
            args["nodes"] = args.get("graph_nodes")
        if "claims" not in args and "graph_claims" in args:
            args["claims"] = args.get("graph_claims")
        args.pop("graph_nodes", None)
        args.pop("graph_claims", None)
    elif tool_name == "recall":
        if "query" in args and not set(args).intersection(
            {"key", "search", "text", "content"}
        ):
            if not isinstance(args["query"], str):
                raise ValueError("A recall search must be text or an exact source_ref.")
            return args
        if "key" not in args or not str(args.get("key") or "").strip():
            for alias in ("query", "search", "text", "content"):
                if (
                    alias in args
                    and args[alias] is not None
                    and not isinstance(args[alias], str)
                ):
                    raise ValueError(
                        "A recall search must be text or an exact source_ref."
                    )
                if alias in args and str(args.get(alias) or "").strip():
                    args["key"] = args.get(alias)
                    break
        for alias in ("query", "search", "text", "content"):
            args.pop(alias, None)
    elif tool_name == "write_file":
        if "content" not in args:
            for alias in ("text", "value", "body"):
                if alias in args:
                    args["content"] = args.get(alias)
                    break
        for alias in ("text", "value", "body"):
            args.pop(alias, None)
    elif tool_name == "subchat":
        if "action" not in args:
            if (
                _coerce_bool(args.get("continue")) is True
                or _coerce_bool(args.get("more_time")) is True
            ):
                args["action"] = "continue"
            elif _coerce_bool(args.get("stop")) is True:
                args["action"] = "stop"
        args.pop("continue", None)
        args.pop("more_time", None)
        args.pop("stop", None)
    return args


def _normalize_tool_help_detail(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return "names"
    aliases = {
        "name": "names",
        "names": "names",
        "list": "names",
        "brief": "brief",
        "short": "brief",
        "summary": "brief",
        "rich": "rich",
        "full": "rich",
        "schema": "rich",
        "schemas": "rich",
    }
    return aliases.get(text, "names")


def normalize_tool_args(tool_name: str, raw_args: Any) -> Dict[str, Any]:
    """Normalize + validate tool args before signature generation/invocation.

    Why: tool functions may verify signatures against a canonical arg set (incl. defaults),
    and Python will raise TypeError if unexpected keys slip through. This helper keeps
    tool execution resilient across model variants (e.g., `topn` vs `max_results`).
    """

    if not isinstance(tool_name, str) or not tool_name.strip():
        raise ValueError("Tool name is required")

    base: Dict[str, Any] = {}
    if isinstance(raw_args, dict):
        base = dict(raw_args)
    else:
        base = {}

    normalized_tool_name = tool_name.strip()
    base = _apply_aliases(normalized_tool_name, base)
    if normalized_tool_name in {"help", "tool_help"}:
        base["detail"] = _normalize_tool_help_detail(base.get("detail"))
    schema = _schema_for_tool(normalized_tool_name)
    if not schema:
        return base

    props = schema.get("properties")
    properties: Dict[str, Any] = props if isinstance(props, dict) else {}
    required = schema.get("required")
    required_keys = [str(k) for k in required] if isinstance(required, list) else []

    if normalized_tool_name == "graph.query":
        # Graph dates and limits are strict: do not turn True into a date,
        # clamp an invalid limit, or silently ignore unsupported history.
        from app.utils.graph_store import validate_graph_query_filters

        validate_graph_query_filters(base)

    additional = schema.get("additionalProperties")
    if additional is False:
        base = {k: v for k, v in base.items() if k in properties}

    # Fill defaults so signatures match tool-side canonicalization.
    skip_defaults = _SKIP_IMPLICIT_DEFAULTS.get(normalized_tool_name, set())
    if normalized_tool_name == "recall":
        if "source_ref" in base or "query" in base:
            skip_defaults = skip_defaults | {"key"}
        if "query" in base:
            # The advertised question can describe an image. Preserve an explicit opt-out.
            skip_defaults = skip_defaults | {"include_images"}
    for key, prop_schema in properties.items():
        if key in skip_defaults:
            continue
        if key in base:
            expected = (
                prop_schema.get("type") if isinstance(prop_schema, dict) else None
            )
            nonnullable = bool(expected) and (
                expected != "null"
                if isinstance(expected, str)
                else isinstance(expected, list) and "null" not in expected
            )
            if base[key] is not None or key in required_keys or not nonnullable:
                continue
            # Providers may fill unused optional fields with null. Sign the same
            # default values that the tool will use, without changing required nulls.
        if isinstance(prop_schema, dict) and "default" in prop_schema:
            base[key] = prop_schema.get("default")

    missing = []
    for key in required_keys:
        if key not in base:
            missing.append(key)
            continue
        value = base.get(key)
        if value is None:
            missing.append(key)
            continue
        if isinstance(value, str) and not value.strip():
            missing.append(key)
    if missing:
        raise ValueError(f"Missing required argument(s): {', '.join(missing)}")

    # Coerce simple scalar types to match JSON-schema expectations.
    for key, prop_schema in properties.items():
        if key not in base or not isinstance(prop_schema, dict):
            continue
        value = base.get(key)
        expected = prop_schema.get("type")
        if isinstance(expected, list):
            expected_types = [str(item) for item in expected if item]
            if any(
                _value_matches_json_type(value, expected_type)
                for expected_type in expected_types
            ):
                continue
            expected = expected_types[0] if expected_types else None
        if not expected:
            continue
        if value is None:
            continue
        if expected == "integer":
            coerced = _coerce_int(value)
            if coerced is None:
                raise ValueError(f"Argument '{key}' must be an integer")
            minimum = _coerce_int(prop_schema.get("minimum"))
            maximum = _coerce_int(prop_schema.get("maximum"))
            if minimum is not None:
                coerced = max(minimum, coerced)
            if maximum is not None:
                coerced = min(maximum, coerced)
            base[key] = coerced
        elif expected == "number":
            coerced = _coerce_float(value)
            if coerced is None:
                raise ValueError(f"Argument '{key}' must be a number")
            minimum = _coerce_float(prop_schema.get("minimum"))
            maximum = _coerce_float(prop_schema.get("maximum"))
            if minimum is not None:
                coerced = max(minimum, coerced)
            if maximum is not None:
                coerced = min(maximum, coerced)
            base[key] = coerced
        elif expected == "boolean":
            coerced = _coerce_bool(value)
            if coerced is None:
                raise ValueError(f"Argument '{key}' must be true/false")
            base[key] = coerced
        elif expected == "string":
            if not isinstance(value, str):
                base[key] = str(value)
        elif expected == "array":
            if not isinstance(value, list):
                raise ValueError(f"Argument '{key}' must be a list")
        elif expected == "object":
            if not isinstance(value, dict) or isinstance(value, list):
                raise ValueError(f"Argument '{key}' must be an object")

    return base


def normalize_and_sanitize_tool_args(
    tool_name: str, raw_args: Any
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Return (normalized_args, sanitized_args)."""

    from app.utils.security import sanitize_args

    normalized = normalize_tool_args(tool_name, raw_args)
    sanitized = sanitize_args(normalized)
    return normalized, sanitized
