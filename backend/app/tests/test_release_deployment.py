import json
import os
import subprocess
from pathlib import Path

import pytest
from app.utils import deployment_event_store

from scripts import create_release_snapshot, deploy_release_snapshot


def test_release_snapshot_preserves_test_collection_config(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    config = (
        "[pytest]\n"
        "testpaths =\n"
        "    backend/app/tests\n"
        "    backend/app/services/tests\n"
        "    backend/services/tests\n"
    )
    (source / "pytest.ini").write_text(config, encoding="utf-8")
    for relative in (
        "backend/app/tests/test_app.py",
        "backend/app/services/tests/test_services.py",
        "backend/services/tests/test_legacy_services.py",
        "data/workspace/export/test_runtime_copy.py",
    ):
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_placeholder(): pass\n", encoding="utf-8")
    monkeypatch.setattr(create_release_snapshot, "REPO_ROOT", source)
    files, _missing = create_release_snapshot.iter_manifest_files()

    snapshot = tmp_path / "snapshot"
    create_release_snapshot.copy_snapshot(files, snapshot, force=False)

    assert (snapshot / "pytest.ini").read_text(encoding="utf-8") == config
    assert (snapshot / "backend/app/tests/test_app.py").is_file()
    assert (snapshot / "backend/app/services/tests/test_services.py").is_file()
    assert (snapshot / "backend/services/tests/test_legacy_services.py").is_file()
    assert not (snapshot / "data").exists()


def _snapshot(tmp_path: Path) -> Path:
    snapshot = tmp_path / "snapshot"
    (snapshot / "backend").mkdir(parents=True)
    (snapshot / "backend" / "main.py").write_text(
        "print('new')\n",
        encoding="utf-8",
    )
    shipped = ["backend/main.py"]
    digest = deploy_release_snapshot._snapshot_digest(snapshot, shipped)
    (snapshot / create_release_snapshot.BUILD_RECEIPT_NAME).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "release_version": "0.1.0a1",
                "build_code": "b-test",
                "source_revision": "abc123",
                "snapshot_digest": digest,
            }
        ),
        encoding="utf-8",
    )
    return snapshot


def _directory_link(path: Path, destination: Path) -> None:
    try:
        path.symlink_to(destination, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        # Directory junctions do not require Windows symlink privileges.
        subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(path), str(destination)],
            check=True,
            capture_output=True,
            text=True,
        )


def _refresh_snapshot_digest(snapshot: Path) -> None:
    receipt_path = snapshot / create_release_snapshot.BUILD_RECEIPT_NAME
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    files = [
        path.relative_to(snapshot).as_posix()
        for path in snapshot.rglob("*")
        if path.is_file() and path != receipt_path
    ]
    receipt["snapshot_digest"] = deploy_release_snapshot._snapshot_digest(
        snapshot, files
    )
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")


def test_deploy_snapshot_preserves_runtime_and_prunes_bootstrap_stale_file(tmp_path):
    snapshot = _snapshot(tmp_path)
    target = tmp_path / "target"
    (target / "backend").mkdir(parents=True)
    (target / "backend" / "main.py").write_text("print('old')\n", encoding="utf-8")
    (target / "backend" / "stale.py").write_text("stale\n", encoding="utf-8")
    (target / "data").mkdir()
    (target / "data" / "deployment.json").write_text(
        '{"deployment_id":"stable"}\n',
        encoding="utf-8",
    )
    (target / ".env").write_text("SECRET=preserved\n", encoding="utf-8")

    plan = deploy_release_snapshot.build_deployment_plan(
        snapshot=snapshot,
        target=target,
        bootstrap_prune=True,
    )
    manifest = deploy_release_snapshot.apply_deployment_plan(plan)

    assert (target / "backend" / "main.py").read_text(encoding="utf-8") == (
        "print('new')\n"
    )
    assert not (target / "backend" / "stale.py").exists()
    assert (target / ".env").read_text(encoding="utf-8") == "SECRET=preserved\n"
    assert (
        json.loads((target / "data" / "deployment.json").read_text(encoding="utf-8"))[
            "deployment_id"
        ]
        == "stable"
    )
    assert manifest["build_code"] == "b-test"
    assert manifest["installed_files"] == [
        create_release_snapshot.BUILD_RECEIPT_NAME,
        "backend/main.py",
    ]
    events = deployment_event_store.list_events(data_root=target / "data")
    assert len(events) == 1
    assert events[0]["event_type"] == "software.install"
    assert events[0]["deployment_id"] == "stable"
    assert events[0]["software_after"]["build_code"] == "b-test"


def test_deploy_snapshot_uses_installed_manifest_for_later_stale_cleanup(tmp_path):
    snapshot = _snapshot(tmp_path)
    target = tmp_path / "target"
    target.mkdir()
    (target / "README.md").write_text("unmanaged\n", encoding="utf-8")
    (target / "backend").mkdir()
    (target / "backend" / "retired.py").write_text("old\n", encoding="utf-8")
    (target / create_release_snapshot.DEPLOYMENT_MANIFEST_NAME).write_text(
        json.dumps(
            {
                "installed_files": [
                    create_release_snapshot.BUILD_RECEIPT_NAME,
                    "backend/retired.py",
                ]
            }
        ),
        encoding="utf-8",
    )

    plan = deploy_release_snapshot.build_deployment_plan(
        snapshot=snapshot,
        target=target,
    )
    deploy_release_snapshot.apply_deployment_plan(plan)

    assert not (target / "backend" / "retired.py").exists()
    assert (target / "README.md").read_text(encoding="utf-8") == "unmanaged\n"


@pytest.mark.parametrize(
    "retired_relative",
    [
        "backend/app/services/tests/test_threads_embedding_bakeoff_eval.py",
        "backend/app/tests/test_tool_confusion_api_eval.py",
    ],
)
def test_deploy_snapshot_prunes_explicitly_retired_shipped_path(
    tmp_path, retired_relative
):
    snapshot = _snapshot(tmp_path)
    target = tmp_path / "target"
    retired = target / retired_relative
    retired.parent.mkdir(parents=True)
    retired.write_text("internal eval\n", encoding="utf-8")
    (target / create_release_snapshot.DEPLOYMENT_MANIFEST_NAME).write_text(
        json.dumps(
            {
                "installed_files": [
                    create_release_snapshot.BUILD_RECEIPT_NAME,
                    retired_relative,
                ]
            }
        ),
        encoding="utf-8",
    )

    plan = deploy_release_snapshot.build_deployment_plan(
        snapshot=snapshot,
        target=target,
    )
    assert plan["stale_files"] == [retired_relative]

    deploy_release_snapshot.apply_deployment_plan(plan)

    assert not retired.exists()


@pytest.mark.parametrize(
    "unsafe_relative",
    [
        ".env",
        "backend/Logs/private.log",
        "backend/Conversations/private.json",
        "frontend/Node_Modules/runtime/package.json",
        "backend/user_settings.json:stream",
    ],
)
def test_deploy_snapshot_rejects_non_shipped_paths(tmp_path, unsafe_relative):
    snapshot = _snapshot(tmp_path)
    unsafe_path = snapshot / unsafe_relative
    unsafe_path.parent.mkdir(parents=True, exist_ok=True)
    unsafe_path.write_text("SECRET=bad\n", encoding="utf-8")
    target = tmp_path / "target"
    target.mkdir()

    with pytest.raises(ValueError, match="non-shipped path"):
        deploy_release_snapshot.build_deployment_plan(
            snapshot=snapshot,
            target=target,
        )


@pytest.mark.parametrize(
    "runtime_path",
    [
        ".dev_state.json",
        ".env",
        "AGENTS.md",
        "blobs/private.bin",
        "conversations/private.json",
        "data/conversations/private.json",
        "logs/server.log",
        "models/local-model.bin",
        "node_modules/runtime/package.json",
        "user_settings.json",
        "unmanaged/private.txt",
        "backend/app/tests/test_tool_confusion_api_eval.py.backup",
        "backend/Logs/private.log",
        "backend/Conversations/private.json",
        "frontend/Node_Modules/runtime/package.json",
        "backend/user_settings.json:stream",
    ],
)
def test_deploy_snapshot_rejects_runtime_paths_in_installed_manifest(
    tmp_path, runtime_path
):
    snapshot = _snapshot(tmp_path)
    target = tmp_path / "target"
    target.mkdir()
    protected = target / runtime_path
    protected.parent.mkdir(parents=True, exist_ok=True)
    protected.write_text("preserved\n", encoding="utf-8")
    (target / create_release_snapshot.DEPLOYMENT_MANIFEST_NAME).write_text(
        json.dumps(
            {
                "installed_files": [
                    create_release_snapshot.BUILD_RECEIPT_NAME,
                    runtime_path,
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="non-shipped path"):
        deploy_release_snapshot.build_deployment_plan(
            snapshot=snapshot,
            target=target,
        )

    assert protected.read_text(encoding="utf-8") == "preserved\n"


def test_deploy_plan_rejects_shipped_directory_redirected_to_runtime(tmp_path):
    snapshot = _snapshot(tmp_path)
    target = tmp_path / "target"
    runtime = target / "data"
    runtime.mkdir(parents=True)
    protected = runtime / "main.py"
    protected.write_text("preserved\n", encoding="utf-8")
    _directory_link(target / "backend", runtime)

    with pytest.raises(ValueError, match="linked/reparse"):
        deploy_release_snapshot.build_deployment_plan(snapshot=snapshot, target=target)

    assert protected.read_text(encoding="utf-8") == "preserved\n"
    assert not (target / create_release_snapshot.BUILD_RECEIPT_NAME).exists()


def test_deploy_plan_rejects_stale_path_redirected_to_runtime(tmp_path):
    snapshot = _snapshot(tmp_path)
    target = tmp_path / "target"
    (target / "backend").mkdir(parents=True)
    runtime = target / "data"
    runtime.mkdir()
    protected = runtime / "private.txt"
    protected.write_text("preserved\n", encoding="utf-8")
    _directory_link(target / "backend" / "old", runtime)
    (target / create_release_snapshot.DEPLOYMENT_MANIFEST_NAME).write_text(
        json.dumps({"installed_files": ["backend/old/private.txt"]}), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="linked/reparse"):
        deploy_release_snapshot.build_deployment_plan(snapshot=snapshot, target=target)

    assert protected.read_text(encoding="utf-8") == "preserved\n"


@pytest.mark.parametrize("bootstrap_prune", [False, True])
def test_snapshot_inspection_rejects_linked_source_before_traversal(
    tmp_path, bootstrap_prune
):
    snapshot = _snapshot(tmp_path)
    private = tmp_path / "private"
    private.mkdir()
    (private / "private.txt").write_text("preserved\n", encoding="utf-8")
    _directory_link(snapshot / "backend" / "linked", private)
    target = tmp_path / "target"
    target.mkdir()

    with pytest.raises(ValueError, match="linked/reparse"):
        deploy_release_snapshot.build_deployment_plan(
            snapshot=snapshot, target=target, bootstrap_prune=bootstrap_prune
        )

    assert list(target.iterdir()) == []


@pytest.mark.parametrize("redirect_stale", [False, True])
def test_apply_rechecks_all_paths_before_first_write(
    tmp_path, monkeypatch, redirect_stale
):
    snapshot = _snapshot(tmp_path)
    target = tmp_path / "target"
    (target / "backend").mkdir(parents=True)
    previous_main = target / "backend" / "main.py"
    previous_main.write_text("old main\n", encoding="utf-8")
    relative = "backend/late/private.txt"
    if redirect_stale:
        (target / create_release_snapshot.DEPLOYMENT_MANIFEST_NAME).write_text(
            json.dumps({"installed_files": [relative]}), encoding="utf-8"
        )
    else:
        source = snapshot / relative
        source.parent.mkdir()
        source.write_text("new shipped text\n", encoding="utf-8")
        _refresh_snapshot_digest(snapshot)
    plan = deploy_release_snapshot.build_deployment_plan(
        snapshot=snapshot, target=target
    )
    runtime = target / "data"
    runtime.mkdir()
    protected = runtime / "private.txt"
    protected.write_text("preserved\n", encoding="utf-8")
    _directory_link(target / "backend" / "late", runtime)
    copies = []
    monkeypatch.setattr(
        deploy_release_snapshot, "_copy_atomic", lambda *args: copies.append(args)
    )

    with pytest.raises(ValueError, match="linked/reparse"):
        deploy_release_snapshot.apply_deployment_plan(plan)

    assert copies == []
    assert previous_main.read_text(encoding="utf-8") == "old main\n"
    assert protected.read_text(encoding="utf-8") == "preserved\n"
    assert not (target / create_release_snapshot.BUILD_RECEIPT_NAME).exists()


def test_apply_rejects_snapshot_modified_after_planning(tmp_path, monkeypatch):
    snapshot = _snapshot(tmp_path)
    target = tmp_path / "target"
    target.mkdir()
    plan = deploy_release_snapshot.build_deployment_plan(
        snapshot=snapshot, target=target
    )
    (snapshot / "backend" / "main.py").write_text(
        "unreviewed change\n", encoding="utf-8"
    )
    _refresh_snapshot_digest(snapshot)
    copies = []
    monkeypatch.setattr(
        deploy_release_snapshot, "_copy_atomic", lambda *args: copies.append(args)
    )

    with pytest.raises(ValueError, match="Snapshot changed"):
        deploy_release_snapshot.apply_deployment_plan(plan)

    assert copies == []
    assert list(target.iterdir()) == []


def test_bootstrap_discovery_leaves_excluded_runtime_links_alone(tmp_path, monkeypatch):
    snapshot = _snapshot(tmp_path)
    target = tmp_path / "target"
    (target / "backend").mkdir(parents=True)
    private = tmp_path / "private"
    private.mkdir()
    protected = private / "private.txt"
    protected.write_text("preserved\n", encoding="utf-8")
    _directory_link(target / "backend" / "logs", private)
    original_guard = create_release_snapshot.reject_linked_path

    def guard(root, path):
        assert path != target / "backend" / "logs"
        return original_guard(root, path)

    monkeypatch.setattr(create_release_snapshot, "reject_linked_path", guard)
    plan = deploy_release_snapshot.build_deployment_plan(
        snapshot=snapshot, target=target, bootstrap_prune=True
    )
    deploy_release_snapshot.apply_deployment_plan(plan)

    assert protected.read_text(encoding="utf-8") == "preserved\n"
    assert (target / "backend" / "logs").exists()
