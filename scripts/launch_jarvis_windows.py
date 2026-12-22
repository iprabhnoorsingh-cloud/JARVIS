#!/usr/bin/env python3
"""
Native Desktop App Launcher for JARVIS on Windows 10 / 11.

Mirrors macOS `JARVIS.app` (`app/JarvisLauncher.swift`):
  1. Checks if JARVIS server is already healthy at http://127.0.0.1:4700/health.
  2. If not, launches `.venv\\Scripts\\pythonw.exe server.py` silently in the background
     with PYTHONUTF8=1 and OLLAMA_MAX_LOADED_MODELS=1 (logs to %LOCALAPPDATA%\\JARVIS\\server.log).
  3. Waits up to 15 seconds until http://127.0.0.1:4700/health responds.
  4. Opens Google Chrome or Microsoft Edge in frameless desktop `--app` window mode
     (falling back to default browser if neither is found).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import platform_bridge

URL = "http://127.0.0.1:4700"
HEALTH_URL = f"{URL}/health"


def is_server_healthy(timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=timeout) as resp:
            return int(getattr(resp, "status", 0)) == 200
    except Exception:
        return False


def find_venv_python(prefer_windowless: bool = True) -> Path:
    scripts_dir = PROJECT_ROOT / ".venv" / "Scripts"
    if prefer_windowless and (scripts_dir / "pythonw.exe").is_file():
        return scripts_dir / "pythonw.exe"
    if (scripts_dir / "python.exe").is_file():
        return scripts_dir / "python.exe"
    return Path(sys.executable)


def start_server_background() -> None:
    py_exe = find_venv_python(prefer_windowless=True)
    server_py = PROJECT_ROOT / "server.py"
    log_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "JARVIS"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "server.log"

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("OLLAMA_MAX_LOADED_MODELS", "1")

    kwargs: dict[str, object] = {
        "cwd": str(PROJECT_ROOT),
        "env": env,
        "close_fds": True,
    }
    if platform_bridge.is_windows():
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        kwargs["creationflags"] = create_no_window | detached

    with log_file.open("ab") as fh:
        subprocess.Popen(
            [str(py_exe), str(server_py)],
            stdout=fh,
            stderr=fh,
            **kwargs,  # type: ignore[arg-type]
        )


def open_desktop_app_window() -> bool:
    browser = platform_bridge.find_chrome_or_edge_binary()
    if browser:
        profile_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "JARVIS" / "app_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            browser,
            f"--app={URL}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1360,860",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        try:
            subprocess.Popen(cmd, close_fds=True)
            return True
        except Exception:
            pass
    ok, _ = platform_bridge.open_url_cross_platform(URL)
    if ok:
        return True
    return webbrowser.open(URL)


def main() -> int:
    if not is_server_healthy():
        start_server_background()
        deadline = time.time() + 18.0
        while time.time() < deadline:
            if is_server_healthy(timeout=1.0):
                break
            time.sleep(0.35)
    open_desktop_app_window()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
