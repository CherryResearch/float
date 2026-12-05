import os
from pathlib import Path

import pytest
from app.tools import local_files
from app.utils import generate_signature


def _call(name, **kwargs):
    defaults = {
        "list_dir": {
            "path": ".",
            "workspace_only": False,
            "recursive": False,
            "include_hidden": False,
            "max_entries": 100,
            "name_contains": "",
            "offset": 0,
        },
        "read_file": {
            "start_line": 1,
            "start_column": 1,
            "line_count": 200,
            "max_chars": 12000,
        },
    }
    args = {**defaults[name], **kwargs}
    return getattr(local_files, name)(
        **args,
        user="file-discovery-test",
        signature=generate_signature("file-discovery-test", name, args),
    )


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(
        local_files.app_config, "load_config", lambda: {"data_dir": str(tmp_path)}
    )
    return tmp_path


def test_scratch_and_document_roots_remain_distinct_and_readable(data_dir):
    scratch = data_dir / "workspace"
    documents = data_dir / "files" / "workspace"
    scratch.mkdir()
    documents.mkdir(parents=True)
    (scratch / "scratch.md").write_text("Scratch observation", encoding="utf-8")
    (documents / "journal.md").write_text("Document observation", encoding="utf-8")
    (scratch / ".hidden.md").write_text("hidden", encoding="utf-8")

    root = _call("list_dir")
    assert "data root" in root["description"]
    assert "files/workspace" in root["path_help"]
    assert "knowledge_id:<id>" in root["path_help"]
    for path, workspace_only, filename, expected in [
        (".", True, "scratch.md", "Scratch observation"),
        ("files/workspace", False, "journal.md", "Document observation"),
    ]:
        listing = _call("list_dir", path=path, workspace_only=workspace_only)
        assert [entry["name"] for entry in listing["entries"]] == [filename]
        entry = listing["entries"][0]
        assert _call("read_file", path=entry["read_path"])["text"] == expected
    assert "Scratch files" in _call("list_dir", workspace_only=True)["description"]


@pytest.mark.parametrize("path", ["themes/philosophy.md", "Peer/workspace/journal.md"])
def test_missing_note_points_to_real_parent_and_recall_reference(data_dir, path):
    (data_dir / "themes").mkdir()
    (data_dir / "themes" / "blossom.json").write_text("{}", encoding="utf-8")
    expected_parent = '"themes"' if path.startswith("themes/") else '"."'

    with pytest.raises(FileNotFoundError) as caught:
        _call("read_file", path=path)

    error = str(caught.value)
    assert f"list_dir(path={expected_parent}, workspace_only=false)" in error
    assert "read_path" in error
    assert "recall(query='knowledge_id:<id>')" in error
    assert "source labels and memory keys are not filesystem paths" in error
    assert not (data_dir / path).exists()


def test_directory_and_file_confusion_has_actionable_errors(data_dir):
    (data_dir / "workspace").mkdir()
    (data_dir / "workspace" / "note.md").write_text("A note", encoding="utf-8")

    with pytest.raises(IsADirectoryError, match=r'list_dir\(path="workspace"'):
        _call("read_file", path="workspace")
    with pytest.raises(
        NotADirectoryError, match=r'read_file\(path="workspace/note.md"'
    ):
        _call("list_dir", path="workspace/note.md")
    with pytest.raises(FileNotFoundError, match=r'list_dir\(path="workspace"'):
        _call("list_dir", path="workspace/missing/deeper")
    with pytest.raises(PermissionError, match="filesystem root"):
        _call("read_file", path=Path(data_dir.anchor).as_posix())


def test_filename_search_and_paging_reach_files_beyond_the_first_page(data_dir):
    workspace = data_dir / "workspace"
    workspace.mkdir()
    nested = workspace / "drafts"
    nested.mkdir()
    for i in range(205):
        (nested / f"Report-{i:03}.md").write_text(f"Observation {i}", encoding="utf-8")
    (nested / ".Report-hidden.md").touch()
    (nested / "unrelated.txt").touch()
    page = _call(
        "list_dir",
        workspace_only=True,
        recursive=True,
        name_contains="REPORT-",
        max_entries=200,
    )
    assert len(page["entries"]) == 200
    assert page["next_offset"] == 200
    second = _call(page["next_call"]["tool"], **page["next_call"]["args"])
    assert len(second["entries"]) == 5
    assert second["truncated"] is False
    assert second["next_call"] is None
    names = [row["read_path"] for row in page["entries"] + second["entries"]]
    assert len(set(names)) == 205
    exact = _call(
        "list_dir", workspace_only=True, recursive=True, name_contains="report-204"
    )
    assert [row["read_path"] for row in exact["entries"]] == [
        "workspace/drafts/Report-204.md"
    ]
    assert (
        _call("read_file", path=exact["entries"][0]["read_path"])["text"]
        == "Observation 204"
    )


def test_long_line_continuation_does_not_skip_or_repeat_content(data_dir):
    text = "Observation-" + "é🍒" * 260 + "-end"
    (data_dir / "long.txt").write_text(text + "\nFollowing line", encoding="utf-8")
    page = _call("read_file", path="long.txt", max_chars=200, line_count=1)
    chunks = [page["text"]]
    assert page["next_start_line"] == 1
    assert page["next_start_column"] == 201
    while page["next_start_line"] == 1:
        page = _call(page["next_call"]["tool"], **page["next_call"]["args"])
        chunks.append(page["text"])
    assert "".join(chunks) == text
    page = _call(page["next_call"]["tool"], **page["next_call"]["args"])
    assert page["text"] == "Following line"
    assert page["next_call"] is None


def test_character_limit_after_complete_lines_resumes_on_next_line(data_dir):
    (data_dir / "lines.txt").write_text("first\n" + "x" * 240, encoding="utf-8")
    page = _call("read_file", path="lines.txt", max_chars=200)
    assert page["text"] == "first"
    assert (page["next_start_line"], page["next_start_column"]) == (2, 1)
    followup = _call(page["next_call"]["tool"], **page["next_call"]["args"])
    assert followup["text"] == "x" * 200
    assert (followup["next_start_line"], followup["next_start_column"]) == (2, 201)


@pytest.mark.parametrize(
    "tool,new_args",
    [
        ("list_dir", {"offset": 1}),
        ("list_dir", {"name_contains": "note"}),
        ("read_file", {"start_column": 2}),
    ],
)
def test_old_file_signature_cannot_authorize_new_nondefault_options(
    data_dir, tool, new_args
):
    (data_dir / "note.txt").write_text("Observation", encoding="utf-8")
    args = (
        {
            "path": ".",
            "workspace_only": False,
            "recursive": False,
            "include_hidden": False,
            "max_entries": 100,
        }
        if tool == "list_dir"
        else {
            "path": "note.txt",
            "start_line": 1,
            "line_count": 200,
            "max_chars": 12000,
        }
    )
    signature = generate_signature("legacy", tool, args)
    assert getattr(local_files, tool)(**args, user="legacy", signature=signature)
    with pytest.raises(PermissionError, match="Invalid signature"):
        getattr(local_files, tool)(
            **args, **new_args, user="legacy", signature=signature
        )


def _link_directory(link, target):
    if os.name == "nt":
        import _winapi

        try:
            _winapi.CreateJunction(str(target), str(link))
        except PermissionError:
            pytest.skip("This Windows environment cannot create a junction fixture.")
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("redirect_workspace", [False, True])
def test_listing_never_descends_into_outside_or_private_directories(
    data_dir, tmp_path, monkeypatch, redirect_workspace
):
    sandbox = data_dir / "data"
    sandbox.mkdir()
    monkeypatch.setattr(
        local_files.app_config, "load_config", lambda: {"data_dir": str(sandbox)}
    )
    outside = tmp_path / "outside"
    private = sandbox / local_files.VOICE_DIRECTORY
    outside.mkdir()
    private.mkdir()
    (outside / "outside-secret.md").write_text("secret", encoding="utf-8")
    (private / "private.md").write_text("secret", encoding="utf-8")
    link = sandbox / ("workspace" if redirect_workspace else "linked")
    _link_directory(link, outside)
    hidden = sandbox / ".hidden"
    hidden.mkdir()
    (sandbox / "visible.md").write_text("visible", encoding="utf-8")
    iter_dir = Path.iterdir

    def guarded_iter_dir(path):
        assert path.resolve() not in {outside, private, hidden}
        return iter_dir(path)

    monkeypatch.setattr(Path, "iterdir", guarded_iter_dir)
    listing = _call("list_dir", recursive=True)
    assert [entry["name"] for entry in listing["entries"]] == ["visible.md"]
    if redirect_workspace:
        with pytest.raises(PermissionError):
            _call("list_dir", workspace_only=True)


def test_hidden_entries_still_require_explicit_listing_request(data_dir):
    (data_dir / ".hidden.md").write_text("hidden", encoding="utf-8")
    assert _call("list_dir")["entries"] == []
    assert _call("list_dir", include_hidden=True)["entries"][0]["name"] == ".hidden.md"


@pytest.mark.parametrize("recursive", [False, True])
def test_visible_link_to_hidden_directory_respects_hidden_opt_in(
    data_dir, monkeypatch, recursive
):
    hidden = data_dir / ".hidden"
    hidden.mkdir()
    (hidden / "secret.md").write_text("hidden note", encoding="utf-8")
    _link_directory(data_dir / "visible-link", hidden)
    iter_dir = Path.iterdir

    def guarded_iter_dir(path):
        assert path.resolve() != hidden
        return iter_dir(path)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "iterdir", guarded_iter_dir)
        assert _call("list_dir", recursive=recursive)["entries"] == []

    listing = _call("list_dir", recursive=recursive, include_hidden=True)
    names = {entry["name"] for entry in listing["entries"]}
    assert names == (
        {".hidden", "visible-link", "secret.md"}
        if recursive
        else {".hidden", "visible-link"}
    )
    # Naming a hidden directory directly still requires the existing opt-in.
    assert _call("list_dir", path=".hidden")["entries"] == []
    direct = _call("list_dir", path=".hidden", include_hidden=True)
    assert [entry["name"] for entry in direct["entries"]] == ["secret.md"]
