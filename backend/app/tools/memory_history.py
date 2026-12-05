"""Deliberate investigation of retained local memory wording."""

import json
from contextlib import contextmanager
from contextvars import ContextVar

from app.utils import verify_signature
from app.utils.privacy_policy import current_data_policy

_STORE = ContextVar("owner_history_investigation_store", default=None)
_DEFAULT = object()


@contextmanager
def owner_history_store(path):
    """Bind the host's store for one approved local tool invocation."""
    token = _STORE.set(path)
    try:
        yield
    finally:
        _STORE.reset(token)


def search_memory_history(
    query=_DEFAULT,
    key=_DEFAULT,
    cursor=_DEFAULT,
    version_id=_DEFAULT,
    proposal_id=_DEFAULT,
    *,
    user,
    signature
):
    """Find retained wording and return bounded, attributable excerpts."""
    args = {
        k: v
        for k, v in {
            "query": query,
            "key": key,
            "cursor": cursor,
            "version_id": version_id,
            "proposal_id": proposal_id,
        }.items()
        if v is not _DEFAULT
    }
    verify_signature(signature, user, "search_memory_history", args)
    policy = current_data_policy()
    path = _STORE.get()
    if path is None or policy is None or policy.external:
        raise PermissionError(
            "Memory history requires an owner-authorized local model turn."
        )
    from app.services.memory_history_search import search_history

    term = str(args.get("query") or "").strip()
    if len(term) > 200 or not (term or args.get("key")):
        raise ValueError("Supply a source key or literal text of up to 200 characters.")
    options = dict(args, query=term or None, limit=5)
    chain_limited = False
    for _ in range(3):
        result = search_history(path, **options)
        chain_limited = chain_limited or bool(result.get("chain_limited"))
        if result["results"] or not result.get("next_cursor"):
            break
        options["cursor"] = result["next_cursor"]
    excerpts = []
    for hit in result["results"]:
        value = hit["value"]
        wording = (
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        )
        # Show the neighborhood of the literal match, even in long source notes.
        pos = max(0, wording.casefold().find(term.casefold()))
        width = 2400 if "version_id" in args or "proposal_id" in args else 600
        start = max(0, pos - min(500, width // 6))
        excerpt = wording[start : start + width]
        provenance = {
            k: hit[k]
            for k in (
                "key",
                "kind",
                "version_id",
                "saved_at",
                "origin",
                "subject",
                "relation",
                "target",
                "previous",
                "previous_from",
                "superseded_on",
                "proposal_id",
            )
            if k in hit
        }
        excerpts.append(
            {
                **provenance,
                "source_ref": hit["source_ref"],
                "excerpt": excerpt,
                "truncated": len(excerpt) != len(wording),
            }
        )
    return {
        "results": excerpts,
        "next_cursor": result.get("next_cursor"),
        "chain_limited": chain_limited,
        "incomplete": bool(result.get("next_cursor")) or chain_limited,
    }
