"""Zero-Terminal Industrial Launcher for PLUTO SCADA & FACTORY MANAGEMENT SYSTEM."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser

import uvicorn

from pluto_scada.config import LOG_DIR


def _is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _launch_scada_window(url: str) -> None:
    """Open SCADA in standalone Industrial App Window (Edge/Chrome --app) on Windows, fallback to browser."""
    if sys.platform.startswith("win"):
        candidates = [
            shutil.which("msedge"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            shutil.which("chrome"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        ]
        for exe in candidates:
            if exe and os.path.exists(exe):
                try:
                    subprocess.Popen([exe, f"--app={url}", "--start-maximized"])
                    return
                except Exception:
                    pass
    webbrowser.open(url)


def main() -> None:
    parser = argparse.ArgumentParser(description="PLUTO SCADA Server Launcher")
    parser.add_argument("--host", default=os.environ.get("PLUTO_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PLUTO_PORT", "8000")))
    parser.add_argument("--open-browser", action="store_true", help="Open SCADA UI window")
    args = parser.parse_args()

    url = f"http://127.0.0.1:{args.port}"

    # If background SCADA runtime is already running on this PC, simply open the workstation window!
    if _is_port_open(args.port):
        if args.open_browser:
            _launch_scada_window(url)
        return

    log_file = LOG_DIR / "pluto_scada.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.FileHandler(log_file, encoding="utf-8")],
    )

    is_windowless = sys.stdout is None or sys.stderr is None
    if sys.stdout is None:
        sys.stdout = open(log_file, "a", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(log_file, "a", encoding="utf-8")

    if args.open_browser:
        def _wait_and_open() -> None:
            for _ in range(30):
                if _is_port_open(args.port):
                    _launch_scada_window(url)
                    return
                time.sleep(0.25)
            _launch_scada_window(url)

        threading.Thread(target=_wait_and_open, daemon=True).start()

    uvicorn.run(
        "pluto_scada.main:app",
        host=args.host,
        port=args.port,
        log_level="info",
        log_config=None if is_windowless else uvicorn.config.LOGGING_CONFIG,
    )


if __name__ == "__main__":
    main()
