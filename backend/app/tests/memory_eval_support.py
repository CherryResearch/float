"""Portable scoring and explicit opt-in capture helpers for synthetic memory tests.

These functions preserve the evaluation gates without importing the private
notebook runner, its personal corpus, or its run artifacts. No IO runs on import.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES_ROOT = Path(__file__).parent / "fixtures" / "memory_evaluation"
INPUT_PATH = FIXTURES_ROOT / "personal_distinctions.json"


def _git_revision() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()
    except Exception:
        return ""


def _git_dirty() -> bool:
    try:
        result = subprocess.run(
            ["git", "status", "--short"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        return bool(result.stdout.strip())
    except Exception:
        return True


def _request_json(
    method: str,
    url: str,
    payload: Optional[Mapping[str, Any]] = None,
    timeout: float = 90.0,
) -> Dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, method=method, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} from {url}: {raw}") from exc
    except URLError as exc:
        raise RuntimeError(f"Could not reach {url}: {exc.reason}") from exc


def _normalize(value: Any) -> str:
    text = str(value or "").lower()
    text = (
        text.replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
        .replace("—", "-")
        .replace("–", "-")
    )
    return " ".join(text.split())


def _contains(text: str, term: str) -> bool:
    return _normalize(term) in _normalize(text)


def _term_found(text: str, term: str) -> bool:
    alternatives = [part.strip() for part in str(term or "").split("|")]
    return any(part and _contains(text, part) for part in alternatives)


def _term_hits(text: str, terms: Iterable[str]) -> dict[str, list[str]]:
    found = [term for term in terms if _term_found(text, term)]
    missing = [term for term in terms if term not in found]
    return {"found": found, "missing": missing}


def _tool_state(response: Optional[Mapping[str, Any]], answer: str) -> str:
    if not isinstance(response, Mapping):
        return ""
    tools = response.get("tools_used")
    if isinstance(tools, list):
        statuses = [
            str(tool.get("status") or "").strip().lower()
            for tool in tools
            if isinstance(tool, Mapping)
        ]
        if any(status == "proposed" for status in statuses):
            return "approval_pending"
        if statuses:
            return ",".join(sorted(set(statuses)))
    metadata = (
        response.get("metadata") if isinstance(response.get("metadata"), dict) else {}
    )
    if metadata.get("tool_response_pending") is True:
        return "approval_pending"
    if "awaiting approval" in _normalize(answer):
        return "approval_pending"
    return ""


def _target_rank(
    expected_ids: Iterable[str],
    retrieved: Iterable[Mapping[str, Any]],
) -> Optional[int]:
    expected = set(expected_ids)
    for index, row in enumerate(retrieved, start=1):
        if row.get("note_id") in expected or row.get("memory_note_id") in expected:
            return index
    return None


def _retrieved_note_ids(retrieved: Iterable[Mapping[str, Any]]) -> list[str]:
    ids: list[str] = []
    for row in retrieved:
        note_id = row.get("note_id") or row.get("memory_note_id")
        if note_id:
            ids.append(str(note_id))
            continue
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        candidate = metadata.get("eval_note_id") or metadata.get("memory_key")
        if candidate:
            ids.append(str(candidate))
    return ids


def _retrieval_status(
    query: Mapping[str, Any],
    retrieved: Iterable[Mapping[str, Any]],
) -> str:
    retrieved = list(retrieved)
    if query.get("expect_empty"):
        return "fail" if retrieved else "pass"
    if query.get("kind") == "general_knowledge":
        return "fail" if _retrieved_note_ids(retrieved) else "pass"
    if "forbidden_note_ids" in query:
        attached = set(_retrieved_note_ids(retrieved))
        required = set(query.get("expected_note_ids") or [])
        if attached.intersection(query["forbidden_note_ids"]):
            return "fail"
        if required and required <= attached:
            return "pass"
        return "partial" if required & attached else "fail"
    if any(
        _contains(str(match.get("text") or ""), stale)
        for match in retrieved
        for stale in query.get("forbidden_source_text", [])
    ):
        return "fail"
    rank = _target_rank(query.get("expected_note_ids") or [], retrieved)
    if rank is None:
        return "fail"
    if rank <= 3:
        return "pass"
    return "partial"


def _answer_status(query: Mapping[str, Any], answer: str) -> str:
    if not answer.strip():
        return "fail"
    if "required_claims" in query:
        required = _claim_hits(answer, query["required_claims"])
        if _claim_hits(answer, query.get("forbidden_claims", []))["found"]:
            return "fail"
        if not required["missing"]:
            return "pass"
        return "partial" if required["found"] else "fail"
    must = _term_hits(answer, query.get("must_mention") or [])
    forbidden = _term_hits(answer, query.get("must_not_mention") or [])
    if forbidden["found"]:
        return "fail"
    if not must["missing"]:
        return "pass"
    if must["found"]:
        return "partial"
    return "fail"


def _claim_hits(answer: str, claims: Iterable[Mapping[str, str]]) -> dict:
    # A quoted alternative or an expressly negated status is poor evidence of
    # the positive fact. These lexical gates are followed by human reading.
    negated = re.compile(
        r"(?:\b(?:not|never|no longer|isn't|isn’t|wasn't|wasn’t|is not|was not)"
        r"(?:\s+(?:the|a|an|still|on|at|for|working|as|in|approved|study)){0,4}"
        r"|\b(?:no (?:evidence|record|confirmation|indication)|cannot (?:confirm|conclude)"
        r"|does not (?:mean|confirm|show))(?:\s+that)?(?:\s+[\w'-]+){0,2})\s*$",
        re.IGNORECASE,
    )
    result = {"found": [], "missing": []}
    for claim in claims:
        matched = any(
            not negated.search(answer[max(0, match.start() - 70) : match.start()])
            for match in re.finditer(claim["pattern"], answer, re.IGNORECASE)
        )
        result["found" if matched else "missing"].append(claim["label"])
    return result


def _overall_for(
    *,
    mode: str,
    condition: str,
    kind: str,
    retrieval_status: str,
    answer_status: str,
) -> str:
    if condition == "no_retrieval_baseline" and kind == "personal_specific":
        return "baseline"
    if mode in {"fixture", "route-capture"}:
        return retrieval_status
    if retrieval_status in {"fail", "partial", "unavailable"}:
        return retrieval_status
    return answer_status


def _summary_row(
    *,
    mode: str,
    condition: str,
    query: Mapping[str, Any],
    retrieved: list[dict[str, Any]],
    answer: str = "",
    response: Optional[Mapping[str, Any]] = None,
    elapsed_ms: int = 0,
    error: str = "",
) -> dict[str, Any]:
    metadata = (
        response.get("metadata")
        if isinstance(response, Mapping) and isinstance(response.get("metadata"), dict)
        else {}
    )
    rag = metadata.get("rag") if isinstance(metadata.get("rag"), dict) else {}
    retrieval = _retrieval_status(query, retrieved)
    if error or rag.get("status") == "unavailable":
        retrieval = "unavailable"
    tool_state = _tool_state(response, answer)
    if (
        mode == "local-replay"
        and not tool_state
        and re.search(r'\{\s*"(?:tool|tool_name)"\s*:\s*"', answer, re.IGNORECASE)
    ):
        tool_state = "inline_tool_request"
    answer_eval = _answer_status(query, answer) if answer else ""
    if tool_state == "approval_pending":
        answer_eval = "approval_pending"
    kind = str(query.get("kind") or "")
    overall = _overall_for(
        mode=mode,
        condition=condition,
        kind=kind,
        retrieval_status=retrieval,
        answer_status=answer_eval or "not_run",
    )
    if tool_state == "approval_pending":
        overall = "approval_pending"
    if error or retrieval == "unavailable":
        overall = "unavailable"
    target_rank = _target_rank(query.get("expected_note_ids") or [], retrieved)
    must_hits = _term_hits(answer, query.get("must_mention") or []) if answer else {}
    forbidden_hits = (
        _term_hits(answer, query.get("must_not_mention") or []) if answer else {}
    )
    if "required_claims" in query and answer:
        must_hits = _claim_hits(answer, query["required_claims"])
        forbidden_hits = _claim_hits(answer, query.get("forbidden_claims", []))
    retrieved_ids = _retrieved_note_ids(retrieved)
    distractors = set(
        query.get("forbidden_note_ids") or query.get("distractor_note_ids") or []
    )
    return {
        "case_id": query.get("id"),
        "condition": condition,
        "mode": mode,
        "domain": query.get("domain"),
        "kind": kind,
        "expected_note_ids": "|".join(query.get("expected_note_ids") or []),
        "retrieved_note_ids": "|".join(retrieved_ids),
        "attached_sources": len(retrieved),
        "missing_sources": "|".join(
            k for k in query.get("expected_note_ids", []) if k not in retrieved_ids
        ),
        "distractors_attached": "|".join(
            key for key in retrieved_ids if key in distractors
        ),
        "target_rank": target_rank if target_rank is not None else "",
        "retrieval_passed": retrieval,
        "answer_passed": answer_eval,
        "tool_state": tool_state,
        "overall": overall,
        "must_found": "|".join(must_hits.get("found", [])),
        "must_missing": "|".join(must_hits.get("missing", [])),
        "forbidden_found": "|".join(forbidden_hits.get("found", [])),
        "answer_head": answer[:700].replace("\n", " "),
        "model_requested": metadata.get("model_requested", ""),
        "model_received": metadata.get("model_received", ""),
        "elapsed_ms": elapsed_ms,
        "error": error,
    }
