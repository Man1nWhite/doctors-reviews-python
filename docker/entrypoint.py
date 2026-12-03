"""Launch Xvfb only for headed mode and wait for its X11 socket."""
import os
import socket
import subprocess
import sys
import time


def start_xvfb(display: str = ":99", timeout: float = 10.0):
    if not display.startswith(":") or not display[1:].isdigit():
        raise ValueError("DISPLAY must be a local display such as :99")
    process = subprocess.Popen(["Xvfb", display, "-screen", "0", "1365x900x24", "-nolisten", "tcp"])
    deadline = time.monotonic() + timeout
    socket_path = f"/tmp/.X11-unix/X{display[1:]}"
    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("Xvfb exited before it was ready")
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(0.2)
                    probe.connect(socket_path)
                return process
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("Xvfb did not become ready before the deadline")
    except BaseException:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        raise


def main():
    mode = os.getenv("BROWSER_HEADLESS", "true").lower()
    if mode not in {"true", "false", "virtual"}:
        raise ValueError("BROWSER_HEADLESS must be true, false or virtual")
    if mode == "false":
        start_xvfb(os.getenv("DISPLAY", ":99"))
    os.execv(sys.executable, [sys.executable, "/app/main.py"])


if __name__ == "__main__":
    main()
