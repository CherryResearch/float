import sys
from importlib import reload
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    backend_dir = Path(__file__).resolve().parents[2]
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    from app.main import app
    from app.utils import user_settings

    test_file = tmp_path / "user_settings.json"
    monkeypatch.setattr(user_settings, "USER_SETTINGS_PATH", test_file)
    return TestClient(app)


def test_workspace_private_patterns_preserve_dotfile_names():
    from app.utils.workspace_registry import workspace_item_exclusion_reason

    settings = {
        "workspace_profiles": [
            {
                "id": "work",
                "namespace": "work",
                "private_patterns": ["./.draft", ".notes/*"],
            }
        ]
    }
    for path in ["work/nested/.draft", "./work/.notes/a.txt", ".notes/a.txt"]:
        assert (
            workspace_item_exclusion_reason(
                namespace="work", values=[path], settings=settings
            )
            == "private_pattern"
        )
    for path in ["work/nested/draft", "notes/a.txt"]:
        assert (
            workspace_item_exclusion_reason(
                namespace="work", values=[path], settings=settings
            )
            is None
        )
    legacy_profile = {"id": "root", "private_patterns": ["draft"]}
    assert (
        workspace_item_exclusion_reason(
            namespace="", values=["./.draft"], profiles=[legacy_profile]
        )
        == "private_pattern"
    )


def test_user_settings_persist(client, tmp_path, monkeypatch):
    payload = {
        "history": ["sess-1"],
        "approval_level": "auto",
        "theme": "dark",
        "visual_theme": "cappucino",
        "user_timezone": "America/New_York",
        "live_transcript_enabled": False,
        "live_camera_default_enabled": True,
        "tool_resolution_notifications": False,
        "capture_retention_days": 14,
        "capture_default_sensitivity": "protected",
        "capture_allow_model_raw_image_access": False,
        "capture_allow_summary_fallback": True,
        "default_workflow": "mini_execution",
        "enabled_workflow_modules": ["computer_use", "camera_capture"],
        "workspace_profiles": [
            {
                "id": "root",
                "name": "Main workspace",
                "privacy_mode": "protected",
                "private_patterns": ["notes/private/*"],
            },
            {
                "id": "work",
                "name": "Work",
                "slug": "work",
                "namespace": "work",
                "root_path": "data/files/workspace/work",
                "privacy_mode": "default",
                "private_patterns": ["drafts/*", "*.pem"],
            },
        ],
        "active_workspace_id": "root",
        "sync_selected_workspace_ids": ["root", "work"],
    }
    r = client.post("/user-settings", json=payload)
    assert r.status_code == 200

    # Simulate repo update by reloading module
    from app.utils import user_settings

    reload(user_settings)
    monkeypatch.setattr(
        user_settings, "USER_SETTINGS_PATH", tmp_path / "user_settings.json"
    )
    data = user_settings.load_settings()
    for key, value in payload.items():
        assert data[key] == value
    assert data["export_default_format"] == "md"
    assert data["export_default_include_chat"] is True
    assert data["export_default_include_thoughts"] is True
    assert data["export_default_include_tools"] is True
    assert data["live_transcript_enabled"] is False
    assert data["live_camera_default_enabled"] is True
    assert data["tool_resolution_notifications"] is False
    assert data["capture_retention_days"] == 14
    assert data["capture_default_sensitivity"] == "protected"
    assert data["capture_allow_model_raw_image_access"] is False
    assert data["capture_allow_summary_fallback"] is True
    assert data["default_workflow"] == "mini_execution"
    assert data["enabled_workflow_modules"] == ["computer_use", "camera_capture"]
    assert data["workspace_profiles"][0]["privacy_mode"] == "protected"
    assert data["workspace_profiles"][0]["private_patterns"] == ["notes/private/*"]
    assert data["workspace_profiles"][1]["private_patterns"] == [
        "drafts/*",
        "*.pem",
    ]
    assert data["sync_selected_workspace_ids"] == ["root", "work"]

    r2 = client.get("/user-settings")
    assert r2.status_code == 200
    assert r2.json()["history"] == ["sess-1"]
    assert r2.json()["system_prompt_custom"] == ""
    assert r2.json()["visual_theme"] == "cappucino"
    assert r2.json()["user_timezone"] == "America/New_York"
    assert r2.json()["live_transcript_enabled"] is False
    assert r2.json()["live_camera_default_enabled"] is True
    assert r2.json()["tool_resolution_notifications"] is False
    assert r2.json()["capture_retention_days"] == 14
    assert r2.json()["capture_default_sensitivity"] == "protected"
    assert r2.json()["default_workflow"] == "mini_execution"
    assert r2.json()["enabled_workflow_modules"] == ["computer_use", "camera_capture"]
    assert r2.json()["workspace_profiles"][0]["privacy_mode"] == "protected"
    assert r2.json()["workspace_profiles"][1]["private_patterns"] == [
        "drafts/*",
        "*.pem",
    ]


def test_user_settings_default_tool_review_notifications_enabled(tmp_path, monkeypatch):
    from app.utils import user_settings

    monkeypatch.setattr(
        user_settings, "USER_SETTINGS_PATH", tmp_path / "user_settings.json"
    )

    data = user_settings.load_settings()
    assert data["tool_resolution_notifications"] is True
    assert data["visual_theme"] == "spring"
