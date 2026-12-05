import json
import os
import subprocess

import pytest

from scripts import create_release_snapshot as release


@pytest.fixture
def source(tmp_path, monkeypatch):
    root = tmp_path / "source"
    (root / "backend").mkdir(parents=True)
    (root / "backend/main.py").write_text("print('release')\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[tool.poetry]\nversion = "0.1.0a1"\n', encoding="utf-8"
    )
    monkeypatch.setattr(release, "REPO_ROOT", root)
    monkeypatch.setattr(release, "INCLUDE_PATHS", ["backend", "pyproject.toml"])
    monkeypatch.setattr(release, "OPTIONAL_PATHS", set())
    monkeypatch.setattr(release, "source_revision", lambda: "a" * 40)
    monkeypatch.setattr(release, "snapshot_source_dirty", lambda: False)
    return root


def _make_link(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if not directory or os.name != "nt":
            pytest.skip(f"Symlink creation unavailable: {exc}")
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            pytest.skip("Directory junction creation unavailable")


def _remove_directory_link(link):
    if link.is_symlink():
        link.unlink()
    else:
        # Remove only the fixture's junction entry, never its target contents.
        assert link.lstat().st_file_attributes & 0x400
        os.rmdir(link)


@pytest.mark.parametrize("target_kind", ["outside", "runtime", "loop"])
def test_source_walk_rejects_directory_links_before_traversal(
    source, tmp_path, target_kind
):
    target = {
        "outside": tmp_path / "outside",
        "runtime": source / "data",
        "loop": source / "backend",
    }[target_kind]
    target.mkdir(exist_ok=True)
    marker = target / "private.txt"
    marker.write_text("SYNTHETIC_PRIVATE_MARKER", encoding="utf-8")
    link = source / "backend/linked"
    _make_link(link, target, directory=True)
    try:
        with pytest.raises(ValueError, match="linked/reparse"):
            release.iter_manifest_files()
        assert marker.read_text(encoding="utf-8") == "SYNTHETIC_PRIVATE_MARKER"
    finally:
        _remove_directory_link(link)


@pytest.mark.parametrize("operation", ["walk", "scan", "digest", "copy"])
def test_source_file_links_are_rejected_at_each_read_boundary(
    source, tmp_path, operation
):
    private = tmp_path / "private.txt"
    private.write_text("SYNTHETIC_PRIVATE_MARKER", encoding="utf-8")
    linked = source / "backend/linked.py"
    _make_link(linked, private)
    output = tmp_path / "snapshot"
    actions = {
        "walk": release.iter_manifest_files,
        "scan": lambda: release.scan_text_files([linked], source),
        "digest": lambda: release.snapshot_digest([linked]),
        "copy": lambda: release.copy_snapshot([linked], output, force=False),
    }
    with pytest.raises(ValueError, match="linked/reparse"):
        actions[operation]()
    assert not output.exists()


@pytest.mark.parametrize("operation", ["scan", "digest", "copy"])
def test_linked_parent_is_rejected_at_each_read_boundary(source, tmp_path, operation):
    private = tmp_path / "private"
    private.mkdir()
    (private / "main.py").write_text("SYNTHETIC_PRIVATE_MARKER", encoding="utf-8")
    link = source / "backend/linked"
    _make_link(link, private, directory=True)
    linked_file = link / "main.py"
    output = tmp_path / "snapshot"
    actions = {
        "scan": lambda: release.scan_text_files([linked_file], source),
        "digest": lambda: release.snapshot_digest([linked_file]),
        "copy": lambda: release.copy_snapshot([linked_file], output, force=False),
    }
    try:
        with pytest.raises(ValueError, match="linked/reparse"):
            actions[operation]()
        assert not output.exists()
    finally:
        _remove_directory_link(link)


@pytest.mark.parametrize(
    "relative",
    [
        "backend/nested/.env",
        "backend/nested/.ENV.production",
        "backend/nested/user_settings.json",
        "backend/nested/AGENTS.md",
        "backend/nested/.dev_state.json",
        "backend/nested/data/private.json",
        "backend/nested/logs/private.txt",
        "backend/nested/conversations/private.json",
        "backend/nested/blobs/private.bin",
        "backend/nested/models/weights.bin",
        "backend/Logs/private.txt",
        "backend/Models/private.bin",
        "backend/Conversations/private.json",
        "backend/Node_Modules/private.txt",
        "backend/Nested/User_Settings.json",
        "backend/Nested/AGENTS.MD",
        "backend/Logs./private.txt",
        "backend/nested/User_Settings.json.",
        "backend/nested/user_settings.json:stream",
    ],
)
def test_nested_runtime_files_are_not_shipped(source, relative):
    private = source / relative
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_text("SYNTHETIC_PRIVATE_MARKER", encoding="utf-8")
    files, missing = release.iter_manifest_files()
    assert missing == []
    assert private not in files
    assert not release.is_manifest_relative_path(relative)


def _verified_snapshot(source, output):
    files, missing = release.iter_manifest_files()
    assert missing == []
    release.copy_snapshot(files, output, force=False)
    release.write_build_receipt(output, files, "test-build")
    return files


def test_force_can_replace_an_unchanged_verified_snapshot(source, tmp_path):
    output = tmp_path / "snapshot"
    files = _verified_snapshot(source, output)
    (source / "backend/main.py").write_text("print('updated')\n", encoding="utf-8")
    release.copy_snapshot(files, output, force=True)
    assert (output / "backend/main.py").read_text(
        encoding="utf-8"
    ) == "print('updated')\n"


@pytest.mark.parametrize("change", ["no_receipt", "modified", "extra", "runtime"])
def test_force_preserves_unowned_or_changed_output(source, tmp_path, change):
    output = tmp_path / "snapshot"
    files = _verified_snapshot(source, output)
    if change == "no_receipt":
        (output / release.BUILD_RECEIPT_NAME).unlink()
    elif change == "modified":
        (output / "backend/main.py").write_text("user edit", encoding="utf-8")
    else:
        extra = output / (
            "data/user.txt" if change == "runtime" else "backend/extra.py"
        )
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text("preserve", encoding="utf-8")
    before = {
        path.relative_to(output): path.read_bytes()
        for path in output.rglob("*")
        if path.is_file()
    }
    with pytest.raises(ValueError):
        release.copy_snapshot(files, output, force=True)
    assert {
        path.relative_to(output): path.read_bytes()
        for path in output.rglob("*")
        if path.is_file()
    } == before


@pytest.mark.parametrize("output_kind", ["source", "ancestor", "shipped"])
def test_force_cannot_replace_source_or_a_shipped_subdirectory(source, output_kind):
    files, _missing = release.iter_manifest_files()
    output = {
        "source": source,
        "ancestor": source.parent,
        "shipped": source / "backend",
    }[output_kind]
    with pytest.raises(ValueError, match="source"):
        release.copy_snapshot(files, output, force=True)
    assert (source / "backend/main.py").read_text(
        encoding="utf-8"
    ) == "print('release')\n"


def test_force_refuses_a_linked_output_even_with_a_valid_receipt(source, tmp_path):
    target = tmp_path / "previous"
    files = _verified_snapshot(source, target)
    link = tmp_path / "linked-output"
    _make_link(link, target, directory=True)
    try:
        with pytest.raises(ValueError, match="linked/reparse"):
            release.copy_snapshot(files, link, force=True)
        assert (target / release.BUILD_RECEIPT_NAME).is_file()
    finally:
        _remove_directory_link(link)


def test_source_change_to_link_is_checked_before_replacing_snapshot(source, tmp_path):
    output = tmp_path / "snapshot"
    files = _verified_snapshot(source, output)
    source_file = source / "backend/main.py"
    source_file.unlink()
    (source / "backend").rmdir()
    _make_link(source / "backend", output / "backend", directory=True)
    try:
        with pytest.raises(ValueError, match="linked/reparse"):
            release.copy_snapshot(files, output, force=True)
        assert (output / release.BUILD_RECEIPT_NAME).is_file()
    finally:
        _remove_directory_link(source / "backend")


def test_build_receipt_describes_copied_bytes_even_if_source_changes(source, tmp_path):
    output = tmp_path / "snapshot"
    files, _missing = release.iter_manifest_files()
    release.copy_snapshot(files, output, force=False)
    copied_digest = release.snapshot_digest(
        [output / path.relative_to(source) for path in files], root=output
    )
    (source / "backend/main.py").write_text(
        "source changed after copy", encoding="utf-8"
    )
    receipt = release.write_build_receipt(output, files, "test-build")
    assert receipt["snapshot_digest"] == copied_digest
    assert receipt["snapshot_digest"] != release.snapshot_digest(files)
    assert (
        json.loads((output / release.BUILD_RECEIPT_NAME).read_text(encoding="utf-8"))
        == receipt
    )
