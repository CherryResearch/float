from __future__ import annotations

import subprocess
from unittest.mock import Mock

from app.local_providers.ollama import OllamaAdapter


def test_ollama_capabilities_expose_context_length_and_load_controls():
    adapter = OllamaAdapter()
    capabilities = adapter.capabilities({"local_provider_mode": "remote-unmanaged"})
    assert capabilities["start_stop"] is False
    assert capabilities["load_unload"] is True
    assert capabilities["context_length"] is True
    assert capabilities["logs_stream"] is False


def test_failed_ollama_stop_keeps_the_process_for_retry():
    adapter = OllamaAdapter()
    process = Mock(pid=25)
    process.poll.return_value = None
    process.wait.side_effect = subprocess.TimeoutExpired("ollama", 8)
    process.kill.side_effect = PermissionError("still running")
    adapter._managed_process = process

    result = adapter.stop_server({})

    assert result["ok"] is False
    assert "still running" in result["error"]
    assert adapter._managed_process is process

    process.wait.side_effect = None
    assert adapter.stop_server({})["ok"] is True
    assert adapter._managed_process is None
