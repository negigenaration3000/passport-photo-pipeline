"""
Silent Windows background launcher for Passport Photo Pipeline.

Usage:
  pyw run_background.pyw              -> Ensure server is running silently + open browser
  pyw run_background.pyw --no-browser -> Ensure server is running silently (for Windows Startup)
"""

import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser

BASE_DIR = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 8000
URL = f"http://{HOST}:{PORT}"
LOG_PATH = BASE_DIR / "outputs" / "server.log"


def is_port_open(host: str = HOST, port: int = PORT, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_until_ready(timeout_sec: float = 15.0) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{URL}/sheet/state", timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.35)
    return is_port_open()


def start_detached_server() -> None:
    if is_port_open():
        return

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    if not pythonw.is_file():
        pythonw = exe

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    log_file = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
    subprocess.Popen(
        [str(pythonw), "-m", "uvicorn", "server:app", "--host", HOST, "--port", str(PORT)],
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        creationflags=creation_flags,
        close_fds=True,
    )
    wait_until_ready(15.0)


def main() -> None:
    no_browser = "--no-browser" in sys.argv[1:]
    start_detached_server()
    if not no_browser:
        webbrowser.open(URL)


if __name__ == "__main__":
    main()
