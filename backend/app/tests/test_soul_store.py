import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from app.routers.soul import router
from app.services import soul_store as soul
from app.tools import local_files
from app.utils import generate_signature
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def device(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOAT_DATA_DIR", str(tmp_path))
    return tmp_path


def test_owner_controls_edits_and_restores_independently(device):
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    assert client.get("/soul").json() == {**soul.EMPTY, "revisions": []}
    assert not (device / "identity").exists()
    client.headers["sec-fetch-site"] = "cross-site"
    assert client.get("/soul/revisions/0").status_code == 403
    assert (
        client.patch(
            "/soul", json={"expected_revision": 0, "enabled": True}
        ).status_code
        == 403
    )
    del client.headers["sec-fetch-site"]

    def edit(revision, **fields):
        return client.patch("/soul", json={"expected_revision": revision, **fields})

    assert edit(0, use_in_chat=False).json()["revision"] == 1
    assert (device / "identity/soul.md").read_bytes() == b""
    note = "I like the space between these figures."
    assert soul.save_note(note, expected_revision=1, source="drawing/turn-2") == {
        "revision": 2
    }
    assert soul.chat_excerpt(hosted=False) == ("", False)
    assert soul.chat_excerpt(hosted=True) == ("", False)
    saved = edit(2, use_in_chat=True, enabled=False).json()
    assert saved["revisions"][1]["source"] == "drawing/turn-2"
    assert saved["revisions"][1]["author"] == "float"
    assert soul.chat_excerpt(hosted=False) == (note, False)
    assert soul.chat_excerpt(hosted=True) == (note, False)
    with pytest.raises(PermissionError):
        soul.save_note("Changed.", expected_revision=3, source="drawing/turn-4")
    assert edit(2, text="Stale draft").status_code == 409
    assert edit(3, text="An owner edit").json()["text"] == "An owner edit"
    assert client.get("/soul/revisions/2").json()["text"] == note
    restored = edit(4, restore_revision=2).json()
    assert (restored["text"], restored["enabled"], restored["revision"]) == (
        note,
        False,
        5,
    )
    assert edit(5, restore_revision=99).status_code == 404
    assert edit(5, text="x" * 4001).status_code == 422


def test_editor_changes_and_pending_publication(device, monkeypatch):
    soul.update(0, enabled=True, text="Original")
    path = device / "identity/soul.md"
    path.write_bytes("User edit\r\nwith spacing  ".encode())
    with pytest.raises(soul.RevisionConflict):
        soul.save_note("stale", expected_revision=1, source="source")
    assert soul.read_revision(2)["text"] == "User edit\r\nwith spacing  "

    def interrupted(*_args):
        raise OSError("write interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(soul, "_publish", interrupted)
        with pytest.raises(OSError):
            soul.save_note("I changed my mind.", expected_revision=2, source="later")
    restored = soul.read_state()
    assert restored["text"] == "User edit\r\nwith spacing  \n\nI changed my mind."
    assert path.read_bytes() == restored["text"].encode()
    assert [r["author"] for r in restored["revisions"]] == ["float", "user", "user"]


def test_float_can_revise_its_own_intact_passage(device):
    soul.update(0, enabled=True, text="Owner's paragraph.")
    first = soul.save_note("I prefer wide.", expected_revision=1, source="crop:1")
    soul.save_note("A separate observation.", expected_revision=2, source="other")
    soul.save_note(
        "I now prefer narrow.",
        replaces_revision=first["revision"],
        expected_revision=3,
        source="crop:5",
    )
    state = soul.read_state()
    assert (
        state["text"]
        == "Owner's paragraph.\n\nI now prefer narrow.\n\nA separate observation."
    )
    assert soul.read_revision(2)["text"].endswith("I prefer wide.")
    with pytest.raises(ValueError, match="editable Float note"):
        soul.save_note(
            "Changed", replaces_revision=1, expected_revision=4, source="crop:6"
        )
    soul.update(4, text="The owner rewrote the note.")
    soul.update(5, restore_revision=4)
    with pytest.raises(ValueError, match="editable Float note"):
        soul.save_note(
            "Changed", replaces_revision=4, expected_revision=6, source="crop:7"
        )


def test_two_writers_preserve_the_winning_observation(device):
    def write(text):
        try:
            return soul.save_note(text, expected_revision=0, source="turn")["revision"]
        except soul.RevisionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(write, ["One", "Two"]))
    assert set(outcomes) == {1, None}
    assert soul.read_state()["text"] in {"One", "Two"}


def test_revising_by_text_requires_a_whole_intact_float_observation(device):
    owner = "Keep the opening question."
    original = "I read the wide crop as lonely.\r\nI want to revisit that."
    revised = "I now see how the narrow crop changes that reading."
    soul.update(0, text=owner)
    soul.save_note(original, expected_revision=1, source="first")
    for invalid in (owner, original.splitlines()[0]):
        with pytest.raises(ValueError, match="editable Float note"):
            soul.save_note(
                revised, replaces=invalid, expected_revision=2, source="second"
            )
    with pytest.raises(ValueError, match="previous observation or its revision"):
        soul.save_note(
            revised,
            replaces=original,
            replaces_revision=2,
            expected_revision=2,
            source="second",
        )
    result = soul.save_note(
        revised,
        replaces=original.replace("\r\n", "\n"),
        expected_revision=2,
        source="second",
    )
    assert result == {"revision": 3}
    assert soul.read_state()["text"] == f"{owner}\n\n{revised}"
    with pytest.raises(ValueError, match="editable Float note"):
        soul.save_note(revised, replaces=original, expected_revision=3, source="third")


def test_external_save_or_deletion_wins_over_a_pending_publication(device, monkeypatch):
    soul.update(0, enabled=True, text="Earlier.")
    publish = soul._publish
    path = device / "identity/soul.md"

    def editor_writes_during_save(db, target, state):
        path.write_text("Edited on disk.", encoding="utf-8")
        return publish(db, target, state)

    with monkeypatch.context() as patch:
        patch.setattr(soul, "_publish", editor_writes_during_save)
        with pytest.raises(soul.RevisionConflict):
            soul.update(1, text="App draft.", use_in_chat=False)
    head = soul.read_state()
    assert head["text"] == "Edited on disk."
    assert head["use_in_chat"] is True
    assert soul.read_revision(2)["text"] == "App draft."

    def editor_deletes_during_save(db, target, state):
        path.unlink()
        return publish(db, target, state)

    with monkeypatch.context() as patch:
        patch.setattr(soul, "_publish", editor_deletes_during_save)
        with pytest.raises(soul.RevisionConflict):
            soul.update(3, text="Another draft.")
    assert soul.read_state()["text"] == ""
    assert not path.exists()


def test_windows_editor_preserves_float_ownership_and_flag_edits_skip_file_rewrite(
    device, monkeypatch
):
    soul.update(0, enabled=True, text="Owner.")
    soul.save_note("I noticed\na pattern.", expected_revision=1, source="a")
    path = device / "identity/soul.md"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert soul.read_state()["revision"] == 3
    with monkeypatch.context() as patch:
        patch.setattr(
            soul, "_publish", lambda *_: pytest.fail("flags rewrote the Markdown")
        )
        soul.update(3, use_in_chat=False)
    soul.save_note(
        "I reconsidered.", replaces_revision=2, expected_revision=4, source="b"
    )
    assert path.read_bytes() == b"Owner.\r\n\r\nI reconsidered."


def test_disclosure_is_bounded_and_ordinary_file_tools_cannot_read_it(device):
    text = "a" * 801 + "\n\nI revised that interpretation."
    soul.update(0, text=text, use_in_chat=True)
    assert soul.chat_excerpt(hosted=True) == ("I revised that interpretation.", False)
    user = "test"
    args = {
        "path": "identity/soul.md",
        "start_line": 1,
        "line_count": 200,
        "max_chars": 12000,
    }
    with pytest.raises(PermissionError):
        local_files.read_file(
            **args, user=user, signature=generate_signature(user, "read_file", args)
        )
    query = {
        "path": ".",
        "workspace_only": False,
        "recursive": True,
        "include_hidden": True,
        "max_entries": 200,
    }
    items = local_files.list_dir(
        **query, user=user, signature=generate_signature(user, "list_dir", query)
    )
    assert all(entry["path"].split("/")[0] != "identity" for entry in items["entries"])


def test_empty_default_and_first_self_note(device):
    assert soul.access_state() == {"revision": 0, "enabled": True, "use_in_chat": True}
    assert soul.chat_excerpt(hosted=True) == ("", False)
    assert not (device / "identity").exists()
    note = "When a sketch is ambiguous, I prefer to leave room for two readings."
    soul.save_note(note, expected_revision=0, source="sketch/turn-1")
    assert soul.chat_excerpt(hosted=True) == (note, False)
    assert soul.chat_excerpt(hosted=False) == (note, False)
    soul.update(1, local_only=True)
    assert soul.chat_excerpt(hosted=True) == ("", False)
    assert soul.chat_excerpt(hosted=False) == (note, True)


@pytest.mark.parametrize("previously_enabled", [True, False])
def test_older_local_preferences_survive_upgrade(device, previously_enabled):
    folder = device / "identity"
    folder.mkdir()
    (folder / "soul.md").write_text("Earlier note.", encoding="utf-8")
    with sqlite3.connect(folder / "versions.sqlite3") as db:
        db.execute(
            "CREATE TABLE versions (revision INTEGER PRIMARY KEY, text TEXT, enabled INTEGER, "
            "use_in_chat INTEGER, author TEXT, source TEXT, created_at TEXT, pending INTEGER)"
        )
        db.execute(
            "INSERT INTO versions VALUES (1, 'Earlier note.', ?, ?, 'user', NULL, '', 0)",
            (previously_enabled, previously_enabled),
        )
    assert soul.chat_excerpt(hosted=True) == ("", False)
    state = soul.read_state()
    assert state["enabled"] is state["use_in_chat"] is previously_enabled
    assert state["local_only"] is True
    assert state["revision"] == 1
    assert soul.chat_excerpt(hosted=False) == (
        ("Earlier note.", True) if previously_enabled else ("", False)
    )
    soul.update(1, use_in_chat=True, local_only=False)
    assert soul.chat_excerpt(hosted=True) == ("Earlier note.", False)


def test_long_paragraph_ends_at_whole_word_within_context_budget(device):
    text = "An observation worth revisiting. " * 30
    soul.update(0, text=text)
    excerpt, _ = soul.chat_excerpt(hosted=True)
    assert len(excerpt) <= 600
    assert excerpt.endswith("…")
    assert text[len(excerpt) - 1].isspace()


def test_unreadable_self_notes_leave_chat_available(device):
    folder = device / "identity"
    folder.mkdir()
    (folder / "versions.sqlite3").write_bytes(b"unreadable journal")
    assert soul.chat_excerpt(hosted=False) == ("", False)
    assert not soul.access_state()["enabled"]
    with pytest.raises(sqlite3.DatabaseError):
        soul.read_state()
