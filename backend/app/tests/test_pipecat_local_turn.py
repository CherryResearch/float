"""Run with the optional Pipecat SDK and pytest in the same environment."""

import asyncio
import base64
import io
import json
import runpy
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

pytest.importorskip("pipecat", minversion="1.17.0")
ROOT = Path(__file__).resolve().parents[3]
run_turn = runpy.run_path(str(ROOT / "scripts/try_pipecat_local_turn.py"))["run_turn"]


def test_recorded_local_turn_with_image(tmp_path):
    calls = []

    class LoopbackProvider(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            calls.append((self.path, body))
            if self.path == "/api/voice/transcribe":
                output = json.dumps(
                    {"provider": "local", "text": "What is shown?"}
                ).encode()
                content_type = "application/json"
            elif self.path == "/v1/chat/completions":
                delta = {
                    "id": "fixture",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "fixture-vlm",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": "A logo."},
                            "finish_reason": None,
                        }
                    ],
                }
                output = f"data: {json.dumps(delta)}\n\ndata: [DONE]\n\n".encode()
                content_type = "text/event-stream"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)

    audio_path = tmp_path / "clip.wav"
    with wave.open(str(audio_path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(range(100)))
    with ThreadingHTTPServer(("127.0.0.1", 0), LoopbackProvider) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            args = SimpleNamespace(
                text=None,
                audio=audio_path,
                image=ROOT / "docs/resources/floatlogo.png",
                model="fixture-vlm",
                model_port=server.server_port,
                max_tokens=12,
                stt_model="whisper-small",
                float_port=server.server_port,
            )
            assert asyncio.run(run_turn(args)) == "A logo."
        finally:
            server.shutdown()
            thread.join()

    assert [path for path, _ in calls] == [
        "/api/voice/transcribe",
        "/v1/chat/completions",
    ]
    assert audio_path.read_bytes() in calls[0][1]
    assert b"local:whisper-small" in calls[0][1]
    request = json.loads(calls[1][1])
    assert request["model"] == "fixture-vlm"
    assert request["stream"] is True
    text, image = request["messages"][-1]["content"]
    assert text == {"type": "text", "text": "What is shown?"}
    prefix, data = image["image_url"]["url"].split(",", 1)
    assert prefix == "data:image/jpeg;base64"
    with Image.open(io.BytesIO(base64.b64decode(data))) as decoded:
        assert decoded.size == (1280, 1280)
        darkest, brightest = decoded.convert("L").getextrema()
        assert darkest < brightest
