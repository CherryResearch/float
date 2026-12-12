"""Check a real Float chat and a two-step Workspace answer against local Maya."""

import argparse
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4


def require(condition, detail):
    if not condition:
        raise SystemExit(f"FAIL {detail}")


def check_answer(text, metadata, expected, *, tool_turn=False):
    require(metadata.get("status") == "complete", f"status={metadata.get('status')}")
    require(not metadata.get("error"), "provider returned an error")
    for flag in (
        "tool_response_pending",
        "tool_result_continuation_pending",
        "inline_tool_continuation_pending",
    ):
        require(not metadata.get(flag), f"still pending: {flag}")
    if tool_turn:
        require(
            metadata.get("tool_continuation_final_answer") is True, "no final answer"
        )
        require(
            set(re.findall(r"\b\d{6}\b", text)) == {expected},
            f"expected only pickup code {expected}, got {text[:120]!r}",
        )
        return
    require(
        re.search(rf"\b{re.escape(expected)}\b", text, re.I),
        f"expected {expected!r}, received {text[:120]!r}",
    )


def _run_chat_checks():
    # Only import Float inside the disposable copy. Some stores are repo-relative.
    logging.disable(logging.WARNING)
    import app as backend

    root = Path.cwd().resolve()
    require(
        root == Path(__file__).resolve().parent
        and Path(backend.__file__).resolve() == root / "backend/app/__init__.py",
        "wrong backend copy",
    )
    from app.main import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    model = os.environ["TRANSFORMER_MODEL"]

    def post(path, **payload):
        response = client.post("/api/" + path, json=payload)
        require(
            response.is_success,
            f"{path}: HTTP {response.status_code} {response.text[:200]}",
        )
        return response.json()

    def chat(message):
        turn = dict(
            session_id="smoke-" + uuid4().hex,
            message_id=uuid4().hex,
            mode="server",
            model=model,
            temperature=0.0,
            max_output_tokens=512,
            force_tool_review=True,
        )
        reply = post(
            "chat",
            **turn,
            message=message,
            use_rag=False,
            use_text_rag=False,
            use_vision_rag=False,
        )
        return turn, reply

    def verify_model(reply):
        meta = reply["metadata"]
        problem = meta.get("category") or meta.get("error")
        require(not meta.get("error"), f"provider error: {problem}")
        received = meta.get("model_received")
        require(received == model, f"expected model {model}, received {received!r}")

    _, plain = chat("Which planet is known as the Red Planet? Answer without tools.")
    verify_model(plain)
    require(not plain.get("tools_used"), "unexpected tool on ordinary chat")
    check_answer(plain["message"], plain["metadata"], "Mars")
    print("PASS ordinary chat", flush=True)

    folder = "workspace/dispatch"
    filename = f"pickup-{secrets.token_hex(4)}.txt"
    code = str(100000 + secrets.randbelow(900000))
    directory = Path("data") / folder
    directory.mkdir(parents=True)
    (directory / "hours.txt").write_text("Open every day.", encoding="utf-8")
    (directory / filename).write_text(f"Pickup code: {code}", encoding="utf-8")
    turn, reply = chat(
        "Use list_dir on workspace/dispatch. Then use read_file on the file "
        "whose name starts with pickup-. What is the six-digit pickup code?"
    )
    for name, path, evidence in [
        ("list_dir", folder, filename),
        ("read_file", f"{folder}/{filename}", code),
    ]:
        verify_model(reply)
        tools = reply.get("tools_used") or []
        require(len(tools) == 1, f"expected one {name} proposal, got {len(tools)}")
        tool = tools[0]
        require(tool["name"] == name, f"expected {name}, got {tool['name']}")
        require(tool.get("status") in {"pending", "proposed"}, f"{name} not pending")
        actual = tool["args"].get("path", "").removeprefix("data/").rstrip("/")
        require(actual == path, f"unexpected {name} path {actual!r}")
        decision = post(
            "tools/decision",
            request_id=tool["id"],
            decision="accept",
            name=name,
            args=tool["args"],
            session_id=turn["session_id"],
            message_id=turn["message_id"],
            chain_id=tool.get("chain_id"),
        )
        require(
            decision["status"] == "invoked" and decision["result"]["ok"],
            f"{name} failed",
        )
        data = decision["result"]["data"]
        found = (
            [entry["name"] for entry in data["entries"]]
            if name == "list_dir"
            else data["text"]
        )
        require(evidence in found, f"{name} missing evidence")
        event = {**tool, "status": decision["status"], "result": decision["result"]}
        reply = post("chat/continue", **turn, tools=[event])

    verify_model(reply)
    require(not reply.get("tools_used"), "extra tool requested after read")
    answer = reply["message"]
    check_answer(answer, reply["metadata"], code, tool_turn=True)
    print("PASS approved list and read returned the hidden pickup code", flush=True)

    replay = post("chat/continue", **turn, tools=[event])
    require(not replay.get("tools_used"), "replaying a result requested another tool")
    require(replay["message"] == answer, "replaying a result changed the answer")
    check_answer(replay["message"], replay["metadata"], code, tool_turn=True)
    response = client.get("/api/conversations/" + turn["session_id"])
    response.raise_for_status()
    saved = [m for m in response.json()["messages"] if m["id"] == turn["message_id"]]
    require(len(saved) == 1 and saved[0]["text"] == answer, "saved answer differs")
    check_answer(answer, saved[0]["metadata"], code, tool_turn=True)
    print("PASS replay and saved answer", flush=True)


def main():
    from create_release_snapshot import REPO_ROOT, iter_dir_files

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18000)
    parser.add_argument("--model", default="inkling-2-mini")
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}/v1"
    print(f"Checking {args.model} on {url}", flush=True)
    with tempfile.TemporaryDirectory(prefix="float-chat-smoke-") as temp:
        root = Path(temp)
        for name in ("backend", "modules"):
            for source in iter_dir_files(REPO_ROOT / name):
                target = root / source.relative_to(REPO_ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        shutil.copyfile(__file__, root / "chat_smoke.py")
        # Keep credentials, configured stores and provider overrides out of the run.
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG"}
        }
        env.update(
            PYTHONPATH=str(root / "backend"),
            PYTHONUTF8="1",
            HF_HUB_OFFLINE="1",
            FLOAT_TELEMETRY_ENABLED="false",
            FLOAT_METRICS_ENABLED="false",
            MODE="server",
            SERVER_URL=url,
            SERVER_PRESET_ID="maya-inkling-local" if args.port == 18000 else "",
            TRANSFORMER_MODEL=args.model,
        )
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from chat_smoke import _run_chat_checks; _run_chat_checks()",
            ],
            env=env,
            cwd=root,
            timeout=240,
        )
        return result.returncode


if __name__ == "__main__":
    sys.exit(main())
