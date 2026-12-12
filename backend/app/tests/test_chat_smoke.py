"""Run the release smoke against a scripted loopback model in ordinary CI."""

import json
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from scripts import chat_smoke


def test_chat_smoke_through_float():
    calls = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, payload["model"]))
            # Derive each next step from the evidence Float actually forwarded.
            prompt = json.dumps(payload["messages"])
            file = re.search(r"workspace/dispatch/pickup-[a-f0-9]+\.txt", prompt)
            code = re.search(r"Pickup code: (\d{6})", prompt)
            if "Red Planet" in prompt:
                answer = "Mars."
            elif code:
                answer = f"The pickup code is {code[1]}."
            elif file:
                answer = json.dumps({"tool": "read_file", "args": {"path": file[0]}})
            else:
                answer = '{"tool":"list_dir","args":{"path":"workspace/dispatch"}}'

            stream = payload.get("stream", False)
            message = {"role": "assistant", "content": answer}
            choice = {"index": 0, "finish_reason": "stop"}
            choice["delta" if stream else "message"] = message
            chunk = json.dumps({"model": "fixture-model", "choices": [choice]})
            self.send_response(200)
            self.send_header(
                "Content-Type", "text/event-stream" if stream else "application/json"
            )
            self.end_headers()
            body = f"data: {chunk}\n\ndata: [DONE]\n\n" if stream else chunk
            self.wfile.write(body.encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    chat_smoke.__file__,
                    "--port",
                    str(server.server_port),
                    "--model",
                    "fixture-model",
                ],
                capture_output=True,
                text=True,
                timeout=300,
            )
        finally:
            server.shutdown()
            thread.join()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS replay and saved answer" in result.stdout
    # Replaying the completed batch must not generate a fifth response.
    assert calls == [("/v1/chat/completions", "fixture-model")] * 4


@pytest.mark.parametrize(
    "text, flags",
    [
        ("", {}),
        ("2 results", {}),
        ("123456", {}),
        ("654321 or 123456", {}),
        ("654321", {"status": "partial"}),
        ("654321", {"tool_response_pending": True}),
        ("654321", {"tool_result_continuation_pending": True}),
        ("654321", {"tool_continuation_final_answer": False}),
    ],
)
def test_unfinished_or_ungrounded_answers_fail(text, flags):
    meta = {"status": "complete", "tool_continuation_final_answer": True, **flags}
    with pytest.raises(SystemExit, match="^FAIL "):
        chat_smoke.check_answer(text, meta, "654321", tool_turn=True)
