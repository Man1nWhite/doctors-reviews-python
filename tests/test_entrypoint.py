from unittest.mock import Mock

import pytest

from docker import entrypoint


@pytest.mark.parametrize("mode,starts", [("true", False), ("virtual", False), ("false", True)])
def test_entrypoint_starts_xvfb_only_for_headed_mode(monkeypatch, mode, starts):
    monkeypatch.setenv("BROWSER_HEADLESS", mode)
    start = Mock()
    execute = Mock()
    monkeypatch.setattr(entrypoint, "start_xvfb", start)
    monkeypatch.setattr(entrypoint.os, "execv", execute)
    entrypoint.main()
    assert start.called is starts
    execute.assert_called_once()


def test_entrypoint_rejects_unknown_mode(monkeypatch):
    monkeypatch.setenv("BROWSER_HEADLESS", "wrong")
    with pytest.raises(ValueError):
        entrypoint.main()


def test_xvfb_exits_early_is_reported(monkeypatch):
    process = Mock()
    process.poll.return_value = 1
    monkeypatch.setattr(entrypoint.subprocess, "Popen", Mock(return_value=process))
    with pytest.raises(RuntimeError, match="exited"):
        entrypoint.start_xvfb(timeout=1)
    process.terminate.assert_called_once()
