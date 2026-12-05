"""Opt-in real room test. Set FLOAT_LIVEKIT_TEST_SERVER to a LiveKit server executable."""

import os
import secrets
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient


def free_port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def loopback_room(tmp_path):
    from app.routers.voice import router
    from app.services.live.session import LiveSessionService

    port = free_port()
    secret = secrets.token_hex(32)
    config_file = tmp_path / "livekit.yaml"
    config_file.write_text(
        yaml.safe_dump(
            {
                "port": port,
                "bind_addresses": ["127.0.0.1"],
                "rtc": {
                    "tcp_port": 0,
                    "udp_port": free_port(socket.SOCK_DGRAM),
                    "enable_loopback_candidate": True,
                    "use_external_ip": False,
                    "ips": {"includes": ["127.0.0.1/32"]},
                },
                "keys": {"float-test": secret},
            }
        )
    )
    process = subprocess.Popen(
        [
            os.environ["FLOAT_LIVEKIT_TEST_SERVER"],
            "--config",
            str(config_file),
            "--node-ip",
            "127.0.0.1",
        ],
        cwd=tmp_path,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    class PageHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html></html>")

    page_server = ThreadingHTTPServer(("127.0.0.1", 0), PageHandler)
    threading.Thread(target=page_server.serve_forever, daemon=True).start()
    try:
        deadline = time.monotonic() + 20
        while True:
            assert (
                process.poll() is None
            ), "The loopback LiveKit server exited during startup."
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.state.livekit_service = LiveSessionService(
            {
                "stream_backend": "livekit",
                "livekit_url": f"ws://127.0.0.1:{port}",
                "livekit_api_key": "float-test",
                "livekit_secret": secret,
            }
        )
        yield TestClient(app), f"http://127.0.0.1:{page_server.server_port}/"
    finally:
        page_server.shutdown()
        page_server.server_close()
        process.terminate()
        process.wait(timeout=15)


@pytest.mark.skipif(
    not os.getenv("FLOAT_LIVEKIT_TEST_SERVER"),
    reason="Requires a local LiveKit server executable",
)
def test_two_browser_participants_exchange_audio(loopback_room):
    from playwright.sync_api import sync_playwright

    client, page_url = loopback_room
    sdk = (
        Path(__file__).resolve().parents[3]
        / "node_modules/livekit-client/dist/livekit-client.umd.js"
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel=os.getenv("FLOAT_LIVEKIT_TEST_BROWSER_CHANNEL") or None,
            args=["--autoplay-policy=no-user-gesture-required"],
        )
        pages = []
        for identity in ["listener", "speaker"]:
            page = browser.new_page()
            page.goto(page_url)
            page.add_script_tag(path=sdk)
            grant = client.post(
                "/api/voice/connect", json={"identity": identity, "room": "audio"}
            )
            assert grant.status_code == 200
            page.evaluate(
                """async ({token, url}) => {
                window.room = new LivekitClient.Room();
                window.context = new AudioContext();
                await context.resume();
                room.on(LivekitClient.RoomEvent.TrackSubscribed, (track, publication, peer) => {
                    window.receivedFrom = peer.identity;
                    const element = track.attach();
                    element.muted = true;
                    document.body.appendChild(element);
                    element.play().catch(() => {});
                    window.analyzer = context.createAnalyser();
                    window.receiver = context.createMediaStreamSource(new MediaStream([track.mediaStreamTrack]));
                    receiver.connect(analyzer);
                });
                await room.connect(url, token);
            }""",
                grant.json(),
            )
            pages.append(page)
        for page, frequency in zip(pages, [420, 920]):
            page.evaluate(
                """async frequency => {
                window.tone = context.createOscillator();
                const destination = context.createMediaStreamDestination();
                tone.frequency.value = frequency;
                tone.connect(destination);
                tone.start();
                window.microphone = destination.stream.getAudioTracks()[0];
                await room.localParticipant.publishTrack(microphone, {source: LivekitClient.Track.Source.Microphone});
            }""",
                frequency,
            )
        for page, frequency, sender in zip(pages, [920, 420], ["speaker", "listener"]):
            page.wait_for_function(
                """({frequency, sender}) => {
                if (!window.analyzer || window.receivedFrom !== sender) return false;
                const bins = new Float32Array(analyzer.frequencyBinCount);
                analyzer.getFloatFrequencyData(bins);
                const peak = bins.reduce((best, value, i) => value > bins[best] ? i : best, 0);
                const peakHz = peak * context.sampleRate / analyzer.fftSize;
                return bins[peak] > -55 && Math.abs(peakHz - frequency) < 60;
            }""",
                arg={"frequency": frequency, "sender": sender},
                timeout=30000,
            )
        for page in pages:
            page.evaluate(
                """async () => {
                tone.stop(); microphone.stop(); await room.disconnect(); await context.close();
            }"""
            )
            assert page.evaluate("microphone.readyState") == "ended"
        browser.close()
