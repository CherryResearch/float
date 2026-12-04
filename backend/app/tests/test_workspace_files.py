import os

import pytest
from app.routers.workspace_files import router
from app.tools import local_files
from app.utils import generate_signature
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOAT_DATA_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_written_note_can_be_found_and_previewed_without_ingest(client, tmp_path):
    user = "scratch-test"
    args = {"path": "drafts/crop.md", "content": "First take\n\nNarrow crop."}
    local_files.write_file(
        **args, user=user, signature=generate_signature(user, "write_file", args)
    )
    listing = {
        "path": ".",
        "workspace_only": True,
        "recursive": True,
        "include_hidden": False,
        "max_entries": 100,
    }
    entries = local_files.list_dir(
        **listing, user=user, signature=generate_signature(user, "list_dir", listing)
    )["entries"]
    note = next(entry for entry in entries if entry["name"] == "crop.md")
    assert note["read_path"] == "workspace/drafts/crop.md"
    read = {
        "path": note["read_path"],
        "start_line": 1,
        "line_count": 200,
        "max_chars": 12000,
    }
    result = local_files.read_file(
        **read, user=user, signature=generate_signature(user, "read_file", read)
    )
    assert result["text"] == args["content"]

    (tmp_path / "other.md").write_text("private")
    (tmp_path / "workspace" / ".hidden").write_text("private")
    assert client.get("/documents/workspace", params={"q": "CROP"}).json() == {
        "files": [note["path"]],
        "truncated": False,
    }
    assert client.get("/documents/workspace", params={"path": note["path"]}).json() == {
        "text": (tmp_path / note["read_path"]).read_bytes().decode("utf-8"),
        "truncated": False,
    }
    for path in ["../other.md", ".hidden", str(tmp_path / "other.md")]:
        assert (
            client.get("/documents/workspace", params={"path": path}).status_code == 404
        )


def test_preview_is_bounded_and_handles_binary_and_missing_files(client, tmp_path):
    assert client.get("/scratch").json() == client.get("/documents/workspace").json()
    assert client.get("/documents/workspace").json() == {
        "files": [],
        "truncated": False,
    }
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "long.md").write_bytes(b"a" * 16383 + "é".encode())
    assert client.get("/documents/workspace", params={"path": "long.md"}).json() == {
        "text": "a" * 16383,
        "truncated": True,
    }
    (root / "image.bin").write_bytes(b"\x00\xfe")
    assert (
        client.get("/documents/workspace", params={"path": "image.bin"}).status_code
        == 415
    )
    assert (
        client.get("/documents/workspace", params={"path": "missing"}).status_code
        == 404
    )


def test_workspace_denies_remote_browser_behind_local_proxy(client):
    headers = {"x-float-frontend-proxy": "1", "x-float-frontend-client": "192.168.1.8"}
    assert client.get("/documents/workspace", headers=headers).status_code == 403
    assert (
        client.get(
            "/documents/workspace", params={"path": "crop.md"}, headers=headers
        ).status_code
        == 403
    )


def test_name_filter_can_find_files_after_the_first_page(client, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for index in range(101):
        (workspace / f"draft-{index:03}.md").touch()
    assert client.get("/documents/workspace").json()["truncated"] is True
    assert client.get("/documents/workspace", params={"q": "100.md"}).json() == {
        "files": ["draft-100.md"],
        "truncated": False,
    }


@pytest.mark.parametrize("redirect_root", [False, True])
def test_workspace_ignores_linked_directories(client, tmp_path, redirect_root):
    private = tmp_path / local_files.VOICE_DIRECTORY
    private.mkdir()
    (private / "private.md").write_text("private")
    workspace = tmp_path / "workspace"
    if not redirect_root:
        workspace.mkdir()
    link = workspace if redirect_root else workspace / "linked"
    if os.name == "nt":
        import _winapi

        try:
            _winapi.CreateJunction(str(private), str(link))
        except PermissionError:
            pytest.skip("This Windows environment cannot create a junction fixture.")
    else:
        link.symlink_to(private, target_is_directory=True)

    (tmp_path / "visible.md").touch()
    for recursive in (False, True):
        args = {
            "path": ".",
            "workspace_only": False,
            "recursive": recursive,
            "include_hidden": True,
            "max_entries": 100,
        }
        listing = local_files.list_dir(
            **args,
            user="tester",
            signature=generate_signature("tester", "list_dir", args),
        )
        paths = {entry["path"] for entry in listing["entries"]}
        assert "visible.md" in paths
        assert private.name not in paths
        assert link.relative_to(tmp_path).as_posix() not in paths
        assert all(not path.endswith("private.md") for path in paths)

    if redirect_root:
        assert client.get("/documents/workspace").status_code == 403
        assert (
            client.get(
                "/documents/workspace", params={"path": "private.md"}
            ).status_code
            == 403
        )
    else:
        assert client.get("/documents/workspace").json()["files"] == []
        assert (
            client.get(
                "/documents/workspace", params={"path": "linked/private.md"}
            ).status_code
            == 404
        )
