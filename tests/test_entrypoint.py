"""Tests for the container entrypoint (docker/entrypoint.py).

The entrypoint replaced `sh -c "Xvfb … & sleep 1; exec python main.py"`, so the decision
"does this container need an X server?" is now testable Python instead of shell logic.
"""

import importlib.util
from pathlib import Path

import pytest

ENTRYPOINT_PATH = Path(__file__).resolve().parent.parent / "docker" / "entrypoint.py"


def _load():
    spec = importlib.util.spec_from_file_location("docker_entrypoint", ENTRYPOINT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


entrypoint = _load()


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (None, True),
        ("", True),
        ("false", True),
        ("FALSE", True),
        (" true ", False),
        ("virtual", False),
        ("VIRTUAL", False),
    ],
)
def test_xvfb_is_started_only_when_a_display_is_needed(mode, expected):
    assert entrypoint.should_start_xvfb(mode) is expected


@pytest.mark.parametrize(
    ("display", "socket_name"),
    [(":99", "X99"), (":0", "X0"), (":99.0", "X99"), ("unix:5", "X5")],
)
def test_display_socket_is_derived_from_display(display, socket_name):
    assert entrypoint.display_socket(display).name == socket_name


def test_wait_for_display_polls_until_the_socket_appears():
    calls = []

    def exists(path):
        calls.append(path)
        return len(calls) >= 3

    assert entrypoint.wait_for_display(Path("/tmp/.X11-unix/X99"), 2.0, poll=lambda _: None, exists=exists) is True
    assert len(calls) == 3


def test_wait_for_display_gives_up_on_timeout():
    assert entrypoint.wait_for_display(Path("/nope"), 0, poll=lambda _: None, exists=lambda path: False) is False


@pytest.fixture
def harness(monkeypatch):
    state = {"popen": [], "exec": []}
    monkeypatch.setattr(entrypoint.subprocess, "Popen", lambda *args, **kwargs: state["popen"].append(args[0]) or object())
    monkeypatch.setattr(entrypoint.os, "execvp", lambda file, argv: state["exec"].append((file, argv)))
    return state


def test_headless_mode_executes_the_app_without_xvfb(monkeypatch, harness):
    monkeypatch.setenv("BROWSER_HEADLESS", "true")

    assert entrypoint.main(["/app/venv/bin/python", "/app/main.py"]) == 0

    assert harness["popen"] == []
    assert harness["exec"] == [("/app/venv/bin/python", ["/app/venv/bin/python", "/app/main.py"])]


def test_virtual_display_mode_leaves_xvfb_to_camoufox(monkeypatch, harness):
    monkeypatch.setenv("BROWSER_HEADLESS", "virtual")

    assert entrypoint.main(["python", "main.py"]) == 0

    assert harness["popen"] == []
    assert len(harness["exec"]) == 1


def test_windowed_mode_starts_xvfb_and_then_executes(monkeypatch, harness):
    monkeypatch.setenv("BROWSER_HEADLESS", "false")
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setattr(entrypoint, "wait_for_display", lambda *args, **kwargs: True)

    assert entrypoint.main(["/app/venv/bin/python", "/app/main.py"]) == 0

    assert len(harness["popen"]) == 1
    command = harness["popen"][0]
    assert command[0] == "Xvfb" and ":99" in command and "1365x900x24" in command
    assert len(harness["exec"]) == 1


def test_windowed_mode_fails_fast_when_the_display_never_appears(monkeypatch, harness, capsys):
    monkeypatch.setenv("BROWSER_HEADLESS", "false")
    monkeypatch.setattr(entrypoint, "wait_for_display", lambda *args, **kwargs: False)

    assert entrypoint.main(["python", "main.py"]) == 1

    assert harness["exec"] == [], "the app must not start without the display it needs"
    assert "Xvfb did not create" in capsys.readouterr().err


def test_missing_command_is_reported(harness, capsys):
    assert entrypoint.main([]) == 2
    assert harness["exec"] == []
    assert "no command" in capsys.readouterr().err
