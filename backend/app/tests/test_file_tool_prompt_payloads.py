import copy
import json

import pytest
from app import routes
from app.utils.tool_args import normalize_and_sanitize_tool_args


def _listing(path="workspace", *, names=None, truncated=False):
    names = names or [("imports", "directory"), ("journal.md", "file")]
    return {
        "name": "list_dir",
        "status": "invoked",
        "args": {"path": path, "workspace_only": False, "recursive": False},
        "result": {
            "ok": True,
            "status": "invoked",
            "data": {
                "path": path,
                "scope": "data",
                "root": "D:/synthetic/data",
                "recursive": False,
                "include_hidden": False,
                "count": len(names),
                "truncated": truncated,
                "entries": [
                    {
                        "name": name,
                        "path": f"{path}/{name}",
                        "read_path": f"{path}/{name}",
                        "type": kind,
                        "size_bytes": 42,
                        "modified_at": 123,
                    }
                    for name, kind in names
                ],
                "description": "Scratch files.",
                "path_help": "Use the returned file read_path.",
            },
        },
    }


def _json_payload(events, budget=4000):
    prompt = routes._tool_events_prompt_text(events, result_char_budget=budget)
    encoded = prompt.split("```json\n", 1)[1].split("\n```", 1)[0]
    assert len(encoded) <= budget
    return json.loads(encoded), prompt


@pytest.mark.parametrize("max_items", [1, 3])
def test_small_file_payload_preserves_exact_entries_and_omission_state(max_items):
    event = _listing(names=[(f"note-{i}.md", "file") for i in range(5)])
    original = copy.deepcopy(event)

    entry = routes._tool_events_prompt_payload(
        [event], max_items=max_items, max_string=20
    )[0]

    data = entry["result"]["data"]
    assert data["entries"] == [
        {"read_path": f"workspace/note-{i}.md", "type": "file"}
        for i in range(max_items)
    ]
    assert data["count"] == 5
    assert data["entries_omitted"] == 5 - max_items
    assert data["truncated"] is False
    assert entry["result"]["ok"] is True
    assert event == original


def test_repeated_listing_chain_keeps_latest_actual_files_in_default_budget():
    old = _listing(".", names=[(f"directory-{i}", "directory") for i in range(30)])
    latest = _listing(
        names=[("imports", "directory")]
        + [(f"diagnostic-{i}.log", "file") for i in range(6)]
    )
    events = [copy.deepcopy(old) for _ in range(10)] + [latest]

    payload, prompt = _json_payload(events)

    data = payload[-1]["result"]["data"]
    assert data["path"] == "workspace"
    assert data["entries"] == [
        {"read_path": row["read_path"], "type": row["type"]}
        for row in latest["result"]["data"]["entries"]
    ]
    assert data["entries_omitted"] == 0
    assert "Do not guess filenames" in prompt
    assert "workspace/note.md" not in prompt


def test_default_followup_distinguishes_recall_handles_from_local_file_paths():
    memory_key = "Peer/workspace/project-plan.md"
    document_id = "document-4b7"
    events = [
        {
            "name": "recall",
            "status": "invoked",
            "args": {"query": "project plan"},
            "result": {
                "ok": True,
                "data": {
                    "key": memory_key,
                    "source_ref": {"key": memory_key},
                    "value": "The saved plan uses the east entrance.",
                },
            },
        },
        {
            "name": "recall",
            "status": "invoked",
            "args": {"query": "project document"},
            "result": {
                "ok": True,
                "data": {
                    "matches": [
                        {
                            "id": "document-4b7:chunk-2",
                            "source": "Peer/workspace/project-document.md",
                            "source_ref": {"knowledge_id": document_id},
                            "snippet": "The document describes the east entrance.",
                        }
                    ]
                },
            },
        },
        _listing(".", names=[("workspace", "directory")]),
        _listing(names=[("verified-local.md", "file")]),
    ]
    snapshot = copy.deepcopy(events)

    prompt = routes._tool_events_prompt_text(events)
    encoded = prompt.split("```json\n", 1)[1].split("\n```", 1)[0]
    payload = json.loads(encoded)

    assert len(encoded) <= routes.DEFAULT_TOOL_RESULT_PROMPT_CHAR_BUDGET
    assert len(payload) == 4
    memory_ref = payload[0]["result"]["data"]["source_ref"]
    document_ref = payload[1]["result"]["data"]["matches"][0]["source_ref"]
    assert memory_ref == {"key": memory_key}
    assert document_ref == {"knowledge_id": document_id}
    assert payload[-1]["result"]["data"]["entries"] == [
        {"read_path": "workspace/verified-local.md", "type": "file"}
    ]
    assert "recall(query='memory_key:<key>')" in prompt
    assert "recall(query='knowledge_id:<id>')" in prompt
    assert (
        "source display label or memory key is not a verified local file path" in prompt
    )
    assert "read_file only with a file read_path from list_dir" in prompt

    # Execute the documented conversions through the actual argument normalizer.
    memory_args = normalize_and_sanitize_tool_args(
        "recall", {"query": "memory_key:" + memory_ref["key"]}
    )[1]
    document_args = normalize_and_sanitize_tool_args(
        "recall", {"query": "knowledge_id:" + document_ref["knowledge_id"]}
    )[1]
    file_args = normalize_and_sanitize_tool_args(
        "read_file", {"path": payload[-1]["result"]["data"]["entries"][0]["read_path"]}
    )[1]
    assert memory_args["key"] == memory_key and memory_args["mode"] == "exact"
    assert document_args["source_ref"] == {"knowledge_id": document_id}
    assert document_args["mode"] == "exact"
    assert file_args["path"] == "workspace/verified-local.md"
    assert events == snapshot


def test_tiny_budget_keeps_recent_failure_and_usable_prior_file_path():
    listing = _listing(names=[("verified.md", "file")])
    failure = {
        "name": "read_file",
        "status": "error",
        "args": {"path": "workspace/guessed.md"},
        "result": {"ok": False, "error": "File not found. Use a returned read_path."},
    }

    payload, _ = _json_payload([listing, failure], budget=800)

    assert payload[-1]["status"] == "error"
    assert payload[-1]["result"]["ok"] is False
    assert "File not found" in payload[-1]["result"]["error"]
    assert payload[0]["result"]["data"]["entries"] == [
        {"read_path": "workspace/verified.md", "type": "file"}
    ]


def test_tiny_budget_distinguishes_listing_limit_from_prompt_omissions():
    event = _listing(
        names=[(f"verified-{i}.md", "file") for i in range(20)], truncated=True
    )

    payload, _ = _json_payload([event], budget=800)

    data = payload[0]["result"]["data"]
    assert 0 < len(data["entries"]) < 20
    assert data["count"] == 20
    assert data["truncated"] is True
    assert data["entries_omitted"] == 20 - len(data["entries"])


@pytest.mark.parametrize("text_field", ["text", "content"])
def test_file_text_preserves_tail_and_pages_from_before_omitted_middle(text_field):
    text = "first line\nsecond line\n" + "middle filler\n" * 20 + "last line"
    result = {
        "ok": True,
        "data": {
            "path": "workspace/verified.md",
            "start_line": 10,
            "end_line": 32,
            "total_lines": 32,
            "truncated": False,
            "has_more": False,
            "next_start_line": None,
            text_field: text,
        },
    }

    data = routes._file_result_for_prompt("read_file", result, 1, 80)["data"]

    assert data[text_field].startswith("first line\nsecond line\n")
    assert data[text_field].endswith("last line")
    assert "[content omitted]" in data[text_field]
    assert len(data[text_field]) <= 80
    assert data["text_omitted_chars"] > 0
    assert data["start_line"] == 10
    assert data["end_line"] == 32
    assert data["has_more"] is False
    assert data["prompt_next_start_line"] == 12
    complete = routes._file_result_for_prompt("read_file", result, 1, 1000)["data"]
    assert complete[text_field] == text
    assert "prompt_next_start_line" not in complete


def test_legacy_wrapped_file_text_remains_available():
    result = routes._file_result_for_prompt(
        "read_file", {"ok": True, "data": "hello"}, 1, 80
    )
    assert result == {"ok": True, "data": "hello"}


def test_latest_read_text_fits_before_older_repeated_listings():
    old = _listing(".", names=[(f"directory-{i}", "directory") for i in range(30)])
    text = "A complete saved observation. " * 35
    latest = {
        "name": "read_file",
        "status": "invoked",
        "args": {"path": "workspace/verified.md"},
        "result": {"ok": True, "data": {"path": "workspace/verified.md", "text": text}},
    }

    payload, _ = _json_payload([copy.deepcopy(old) for _ in range(10)] + [latest])

    assert payload[-1]["result"]["data"]["text"] == text
    assert "text_omitted_chars" not in payload[-1]["result"]["data"]


@pytest.mark.parametrize(
    "path", ["workspace/notes with spaces.md", "D:/synthetic/data/workspace/journal.md"]
)
def test_file_prompt_never_shortens_callable_paths(path):
    event = _listing()
    event["args"]["path"] = path
    event["result"]["data"]["entries"] = [{"read_path": path, "type": "file"}]
    payload = routes._tool_events_prompt_payload([event], max_items=1, max_string=8)
    assert payload[0]["args"]["path"] == path
    assert payload[0]["result"]["data"]["entries"][0]["read_path"] == path


def test_path_larger_than_budget_is_omitted_as_a_whole_with_explicit_notice():
    path = "workspace/" + "long-component/" * 100 + "verified.md"
    event = _listing(path)

    payload, _ = _json_payload([event], budget=800)

    assert payload == [
        {
            "name": "list_dir",
            "status": "invoked",
            "note": "Result omitted from this prompt; it is not an empty result.",
        }
    ]
    assert "long-component" not in json.dumps(payload)


def test_shortened_listing_resumes_before_entries_hidden_from_the_prompt():
    event = _listing(
        names=[(f"note-{i}.md", "file") for i in range(20)], truncated=True
    )
    data = event["result"]["data"]
    data.update(offset=40, name_contains="note", next_offset=60)
    data["next_call"] = {
        "tool": "list_dir",
        "args": {"path": "workspace", "offset": 60},
    }
    compact = routes._file_result_for_prompt("list_dir", event["result"], 3, 100)[
        "data"
    ]
    assert compact["next_call"]["args"]["offset"] == 60
    assert compact["prompt_next_call"]["args"]["offset"] == 43
    assert compact["prompt_next_call"]["args"]["name_contains"] == "note"
    assert compact["prompt_next_call"]["args"]["workspace_only"] is False


def test_shortened_long_line_keeps_a_forward_character_cursor():
    result = {
        "ok": True,
        "data": {
            "path": "workspace/long.txt",
            "start_line": 3,
            "start_column": 201,
            "text": "x" * 300,
        },
    }
    compact = routes._file_result_for_prompt("read_file", result, 1, 80)["data"]
    head = compact["text"].split("\n... [content omitted] ...\n", 1)[0]
    assert compact["prompt_next_start_line"] == 3
    assert compact["prompt_next_start_column"] == 201 + len(head)
