#!/usr/bin/env python3
"""
Create native Windows Desktop and Start Menu shortcuts (`JARVIS.lnk`) with the
glowing JARVIS icon (`app\\JARVIS.ico`), launching silently via `JARVIS.vbs`.

Run on Windows:
    .venv\\Scripts\\python.exe scripts\\create_windows_shortcut.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import platform_bridge


def build_shortcut_powershell(
    shortcut_path: Path,
    *,
    vbs_path: Path,
    icon_path: Path,
    working_dir: Path,
) -> str:
    s_lnk = str(shortcut_path).replace("'", "''")
    s_vbs = str(vbs_path).replace("'", "''")
    s_ico = str(icon_path).replace("'", "''")
    s_cwd = str(working_dir).replace("'", "''")
    return (
        "$ErrorActionPreference='Stop'\n"
        "$WshShell = New-Object -ComObject WScript.Shell\n"
        f"$Shortcut = $WshShell.CreateShortcut('{s_lnk}')\n"
        "$Shortcut.TargetPath = 'wscript.exe'\n"
        f"$Shortcut.Arguments = '//B \"{s_vbs}\"'\n"
        f"$Shortcut.WorkingDirectory = '{s_cwd}'\n"
        "$Shortcut.Description = 'J.A.R.V.I.S — Personal AI Assistant & 3D Knowledge Galaxy'\n"
        + (f"$Shortcut.IconLocation = '{s_ico},0'\n" if icon_path.is_file() else "")
        + "$Shortcut.Save()\n"
        "Write-Output 'OK'\n"
    )


def create_windows_shortcuts(
    project_root: Path = PROJECT_ROOT,
    *,
    desktop: bool = True,
    start_menu: bool = True,
) -> list[Path]:
    if not platform_bridge.is_windows():
        raise RuntimeError("create_windows_shortcuts() must be run on Windows.")

    vbs_path = (project_root / "JARVIS.vbs").resolve()
    icon_path = (project_root / "app" / "JARVIS.ico").resolve()
    created: list[Path] = []

    targets: list[Path] = []
    if desktop:
        desk = Path(os.environ.get("USERPROFILE") or Path.home()) / "Desktop"
        if desk.is_dir():
            targets.append(desk / "JARVIS.lnk")
    if start_menu:
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            sm = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            if sm.is_dir():
                targets.append(sm / "JARVIS.lnk")

    for lnk in targets:
        ps = build_shortcut_powershell(
            lnk,
            vbs_path=vbs_path,
            icon_path=icon_path,
            working_dir=project_root.resolve(),
        )
        ok, stdout, stderr = platform_bridge._run_powershell(ps, timeout=10.0)
        if ok and "OK" in stdout:
            created.append(lnk)
        else:
            print(f"[warn] Could not create shortcut {lnk}: {stderr}", file=sys.stderr)
    return created


def main() -> int:
    platform_bridge.configure_utf8_console()
    if not platform_bridge.is_windows():
        print("This script creates Windows Desktop & Start Menu shortcuts and should be run on Windows 10/11.")
        return 0
    created = create_windows_shortcuts()
    if created:
        for p in created:
            print(f"[JARVIS] Created shortcut: {p}")
    else:
        print("[JARVIS] No shortcuts created. You can launch JARVIS directly via JARVIS.bat or JARVIS.vbs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
