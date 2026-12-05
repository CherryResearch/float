import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def file_runtime(monkeypatch, tmp_path):
    from app import routes
    from app.main import app
    from app.tools import local_files

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "note.md").write_text("Verified workspace note.\n", encoding="utf-8")
    monkeypatch.setattr(local_files, "_get_data_dirs", lambda: (tmp_path, workspace))
    monkeypatch.setitem(app.state._state, "pending_tools", {})
    monkeypatch.setitem(
        app.state._state, "agent_console_state", {"agents": {}, "resources": {}}
    )
    monkeypatch.setattr(routes, "log_tool_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, "_emit_tool_hook", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        routes.user_settings,
        "load_settings",
        lambda: {"approval_level": "all", "enabled_workflow_modules": []},
    )
    invoked = []

    async def invoke(_app, *, name, user, signature, args, **kwargs):
        invoked.append(dict(args))
        return getattr(local_files, name)(user=user, signature=signature, **args)

    monkeypatch.setattr(routes, "_invoke_registered_tool_in_thread", invoke)
    return TestClient(app), app, routes, local_files, invoked


def _invoke_file(runtime, route, name, args):
    client, app, _, _, _ = runtime
    if route == "invoke":
        return client.post("/tools/invoke", json={"name": name, "args": args})
    request_id = "synthetic-file-request"
    app.state.pending_tools[request_id] = {
        "id": request_id,
        "name": name,
        "args": args,
        "status": "proposed",
    }
    return client.post(
        "/tools/decision", json={"request_id": request_id, "decision": "accept"}
    )


@pytest.mark.parametrize("route", ["invoke", "decision"])
@pytest.mark.parametrize("name", ["read_file", "list_dir"])
def test_null_optional_file_args_invoke_with_valid_signature(file_runtime, route, name):
    from app.tool_specs import BUILTIN_TOOL_SPECS

    schema = BUILTIN_TOOL_SPECS[name]["parameters"]
    args = {
        key: None
        for key, field in schema["properties"].items()
        if "default" in field and key not in schema.get("required", [])
    }
    if name == "read_file":
        args["path"] = "workspace/note.md"
    response = _invoke_file(file_runtime, route, name, args)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["result"]["status"] == "invoked"
    result = payload["result"]["data"]
    if name == "read_file":
        assert result["text"] == "Verified workspace note."
        assert result["start_line"] == 1
    else:
        assert {entry["read_path"] for entry in result["entries"]} == {"workspace"}
    assert len(file_runtime[-1]) == 1
    assert all(value is not None for value in file_runtime[-1][0].values())


@pytest.mark.parametrize("route", ["invoke", "decision"])
def test_null_required_file_path_stops_before_invocation(file_runtime, route):
    response = _invoke_file(file_runtime, route, "read_file", {"path": None})
    if route == "invoke":
        assert response.status_code == 400
        detail = response.json()["detail"]
    else:
        assert response.status_code == 200
        assert response.json()["status"] == "error"
        detail = response.json()["error"]
    assert "Missing required argument(s): path" in detail
    assert file_runtime[-1] == []


@pytest.mark.parametrize("route", ["invoke", "decision"])
@pytest.mark.parametrize("failure", ["outside_root", "private_voice", "signature"])
def test_file_permission_failures_keep_the_real_reason(
    file_runtime, monkeypatch, route, failure
):
    _, app, routes, local_files, invoked = file_runtime
    if failure == "outside_root":
        path = "../outside.txt"
        expected = "Path is outside allowed root"
    elif failure == "private_voice":
        path = f"{local_files.VOICE_DIRECTORY}/voice.md"
        expected = "Use the voice controls"
    else:
        path = "workspace/note.md"
        expected = "Invalid signature"
        monkeypatch.setattr(routes, "generate_signature", lambda *args: "bad")
    response = _invoke_file(file_runtime, route, "read_file", {"path": path})
    if route == "invoke":
        assert response.status_code == 403, response.text
        detail = response.json()["detail"]
    else:
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["status"] == "error"
        detail = payload["error"]
        assert payload["result"]["message"] == detail
        assert app.state.pending_tools["synthetic-file-request"]["status"] == "error"
    assert expected in detail
    if failure != "signature":
        assert "Invalid signature" not in detail
    assert len(invoked) == 1
