#!/usr/bin/env python3
"""Container entrypoint: start Xvfb only when the browser actually needs a display.

    BROWSER_HEADLESS=true     Camoufox runs headless — no X server.
    BROWSER_HEADLESS=virtual  Camoufox starts its own virtual display — no extra Xvfb.
    BROWSER_HEADLESS=false    A real display is required — start Xvfb and wait for its socket.

The old `sh -c "Xvfb … & sleep 1; exec python main.py"` always started Xvfb (even in headless
mode) and paid a fixed 1 s sleep; here we poll the socket instead, so startup is as fast as the
server allows.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

XVFB_READY_TIMEOUT = 10.0
XVFB_SCREEN = "1365x900x24"


def should_start_xvfb(mode: str | None) -> bool:
    return (mode or "false").strip().lower() not in {"true", "virtual"}


def display_socket(display: str) -> Path:
    """Map DISPLAY (`:99`, `:99.0`, `host:0.0`) to the X11 unix socket Xvfb creates."""
    number = display.rsplit(":", 1)[-1].split(".")[0] or "0"
    return Path(f"/tmp/.X11-unix/X{number}")


def wait_for_display(
    path: Path,
    timeout: float = XVFB_READY_TIMEOUT,
    *,
    poll=time.sleep,
    exists: object = None,
) -> bool:
    check = exists or Path.exists
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check(path):
            return True
        poll(0.05)
    return bool(check(path))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("entrypoint: no command to run", file=sys.stderr)
        return 2

    display = os.getenv("DISPLAY", ":99")
    if should_start_xvfb(os.getenv("BROWSER_HEADLESS")):
        subprocess.Popen(
            ["Xvfb", display, "-screen", "0", XVFB_SCREEN, "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        socket_path = display_socket(display)
        if not wait_for_display(socket_path):
            print(f"entrypoint: Xvfb did not create {socket_path} in time", file=sys.stderr)
            return 1

    os.execvp(argv[0], argv)
    return 0  # pragma: no cover - execvp does not return


if __name__ == "__main__":
    raise SystemExit(main())
