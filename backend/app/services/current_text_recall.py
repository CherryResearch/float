"""Collect independent local text and vector candidates for current-source recall."""

from app.services.recall_ranking import (
    memory_key_from_meta,
    merge_graph_memory_matches,
    rank_source_evidence,
)
from fastapi import HTTPException


def local_preview_index(service):
    """Only submit the unsent query to a backend known to search on this device."""
    remote = getattr(service, "_remote_retrieval", None)
    return callable(remote) and not remote()


def collect_text_candidates(
    service, query, limit, *, mode="hybrid", automatic=False, local_preview=False
):
    if not service:
        return [], ["knowledge"]
    if limit <= 0 or not query:
        return [], []
    searches = []
    if mode in {"hybrid", "canonical"}:
        search = getattr(service, "search_text_candidates", None)
        if mode == "canonical" or (not automatic and not callable(search)):
            search = getattr(service, "search_canonical", None)
        if callable(search) or not automatic:
            searches.append(("canonical", search))
    if mode in {"hybrid", "vector"} and (
        not local_preview or local_preview_index(service)
    ):
        search = getattr(service, "query_for_chat", None) if mode == "hybrid" else None
        searches.append(("vector", search or getattr(service, "query", None)))
    matches, unavailable = [], []
    for lane, search in searches:
        if not callable(search):
            unavailable.append(lane)
            continue
        try:
            results = search(query, top_k=limit) or []
        except Exception as exc:
            if isinstance(exc, HTTPException) and exc.status_code != 503:
                raise
            unavailable.append(lane)
            continue
        for row in results:
            if not isinstance(row, dict):
                continue
            meta = (
                dict(row["metadata"]) if isinstance(row.get("metadata"), dict) else {}
            )
            meta.pop("retrieval_methods", None)
            # Never confuse a fresh canonical text match with the provider's
            # authorized canonical-only fallback for an otherwise remote query.
            if lane == "canonical" and mode == "hybrid" and automatic:
                meta["retrieved_via"] = "lexical"
                matches.append(
                    {**row, "metadata": meta, "retrieved_via": "lexical_index"}
                )
            else:
                meta["retrieved_via"] = (
                    row.get("retrieved_via") or meta.get("retrieved_via") or lane
                )
                matches.append({**row, "metadata": meta})
    return matches, unavailable


def group_source_candidates(query, matches, graph_matches):
    """Keep the strongest eligible passage per source before spending prompt slots."""

    def identity(row):
        meta = row.get("metadata") or {}
        key = memory_key_from_meta(meta)
        if key:
            return ("memory", key)
        document = (
            meta.get("knowledge_id") or meta.get("root_source") or meta.get("source")
        )
        return ("document", document or row.get("id"))

    def score(row):
        value = row.get("score")
        return value if isinstance(value, (float, int)) else 0.0

    methods = {}
    for row in [*matches, *graph_matches]:
        source = identity(row)
        method = (row.get("metadata") or {}).get("retrieved_via")
        if source[1] and method:
            methods.setdefault(source, set()).add(method)

    rows = merge_graph_memory_matches(query, matches, graph_matches)
    seen, grouped = set(), []
    for row in sorted(rows, key=score, reverse=True):
        source = identity(row)
        if source[1]:
            if source in seen:
                continue
            seen.add(source)
        routes = methods.get(source, set())
        if len(routes) > 1:
            row = {
                **row,
                "metadata": {**row["metadata"], "retrieval_methods": sorted(routes)},
            }
        grouped.append(row)
    return grouped


def rank_text_among_images(query, matches):
    """Keep image slots in order while ranking and filtering text passages."""
    text = [hit for hit in matches if hit["metadata"].get("retrieved_via") != "clip"]
    ranked = iter(rank_source_evidence(query, text))
    combined = []
    for hit in matches:
        if hit["metadata"].get("retrieved_via") != "clip":
            hit = next(ranked, None)
        if hit is not None:
            combined.append(hit)
    return combined
