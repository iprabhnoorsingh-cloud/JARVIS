#!/usr/bin/env python3
"""
Build, ad-hoc codesign, and register /Applications/JARVIS.app so JARVIS can be
launched with a single click from macOS Launchpad, /Applications, Spotlight, or Dock.

Usage:
    .venv/bin/python scripts/build_jarvis_app.py
    .venv/bin/python scripts/build_jarvis_app.py --output /tmp/JARVIS.app --no-register
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_SRC_DIR = ROOT / "app"
SWIFT_SRC = APP_SRC_DIR / "JarvisLauncher.swift"
ICON_SCRIPT = APP_SRC_DIR / "generate_icon.py"
DEFAULT_OUTPUT = Path("/Applications/JARVIS.app")
BUNDLE_ID = "com.davinder.jarvis"
LSREGISTER_BIN = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)


def build_info_plist() -> dict:
    """Return Info.plist metadata with stable bundle ID and macOS TCC usage descriptions."""
    return {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleDisplayName": "JARVIS",
        "CFBundleExecutable": "JARVIS",
        "CFBundleIconFile": "AppIcon",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "JARVIS",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "1",
        "JarvisProjectDir": str(ROOT),
        "LSApplicationCategoryType": "public.app-category.productivity",
        "LSMinimumSystemVersion": "13.0",
        "LSUIElement": False,
        "NSHighResolutionCapable": True,
        "NSPrincipalClass": "NSApplication",
        "NSAppleEventsUsageDescription": (
            "JARVIS uses macOS Automation to interact with Apple Mail, Calendar, "
            "Reminders, Contacts, and WhatsApp when you explicitly ask."
        ),
        "NSDesktopFolderUsageDescription": (
            "JARVIS runs its local server and reads your Knowledge Galaxy notes inside ~/Desktop/JARVIS."
        ),
        "NSCalendarsFullAccessUsageDescription": (
            "JARVIS reads your upcoming events for morning and pre-meeting briefings "
            "and creates calendar events when you request them."
        ),
        "NSRemindersFullAccessUsageDescription": (
            "JARVIS creates, reads, and undoes Apple Reminders on your behalf."
        ),
        "NSContactsUsageDescription": (
            "JARVIS looks up contact names and phone numbers for WhatsApp messages and calls."
        ),
        "NSMicrophoneUsageDescription": (
            "JARVIS uses your microphone for push-to-talk and hands-free voice commands."
        ),
    }


def build_jarvis_app(
    output_app: Path = DEFAULT_OUTPUT,
    register_launchservices: bool = True,
) -> Path:
    """Compile Swift launcher, generate AppIcon.icns, assemble .app bundle, codesign, and register."""
    if not SWIFT_SRC.is_file():
        raise FileNotFoundError(f"Missing Swift launcher source: {SWIFT_SRC}")
    if not ICON_SCRIPT.is_file():
        raise FileNotFoundError(f"Missing icon generator script: {ICON_SCRIPT}")

    output_app = output_app.expanduser().resolve()
    output_app.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="jarvis_app_build_") as td:
        stage_app = Path(td) / "JARVIS.app"
        macos_dir = stage_app / "Contents" / "MacOS"
        resources_dir = stage_app / "Contents" / "Resources"
        macos_dir.mkdir(parents=True, exist_ok=True)
        resources_dir.mkdir(parents=True, exist_ok=True)

        # 1. Generate high-DPI AppIcon.icns
        icns_path = resources_dir / "AppIcon.icns"
        py_bin = ROOT / ".venv" / "bin" / "python"
        if not py_bin.is_file():
            py_bin = Path(sys.executable)
        subprocess.run(
            [str(py_bin), str(ICON_SCRIPT), str(icns_path)],
            check=True,
        )

        # 2. Compile native macOS launcher binary
        bin_path = macos_dir / "JARVIS"
        subprocess.run(
            [
                "/usr/bin/swiftc",
                "-O",
                "-framework",
                "Cocoa",
                str(SWIFT_SRC),
                "-o",
                str(bin_path),
            ],
            check=True,
        )
        os.chmod(bin_path, 0o755)

        # 3. Write Contents/PkgInfo & Contents/Info.plist
        (stage_app / "Contents" / "PkgInfo").write_text("APPL????", encoding="utf-8")
        plist_bytes = plistlib.dumps(build_info_plist(), fmt=plistlib.FMT_XML, sort_keys=True)
        plist_path = stage_app / "Contents" / "Info.plist"
        plist_path.write_bytes(plist_bytes)

        # Validate Info.plist with plutil
        subprocess.run(["/usr/bin/plutil", "-lint", str(plist_path)], check=True)

        # 4. Ad-hoc codesign staged bundle before installing
        subprocess.run(
            [
                "/usr/bin/codesign",
                "--force",
                "--deep",
                "--sign",
                "-",
                "--identifier",
                BUNDLE_ID,
                str(stage_app),
            ],
            check=True,
        )

        # 5. Atomically swap into destination (e.g. /Applications/JARVIS.app)
        if output_app.exists():
            shutil.rmtree(output_app)
        shutil.copytree(stage_app, output_app, symlinks=True)

    # Re-verify codesign at final destination
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(output_app)],
        check=True,
    )

    # Touch bundle mtime & refresh LaunchServices + Spotlight so Launchpad/Spotlight pick up app + icon immediately
    os.utime(output_app, None)
    if register_launchservices:
        if Path(LSREGISTER_BIN).is_file():
            subprocess.run([LSREGISTER_BIN, "-f", str(output_app)], check=False)
        if Path("/usr/bin/mdimport").is_file():
            subprocess.run(["/usr/bin/mdimport", str(output_app)], check=False, capture_output=True)

    return output_app


def prompt_default_music_app_if_unset(config_path: Path | None = None) -> str:
    """Interactively ask first-time macOS installers for their default music app if unset."""
    cfg_path = config_path or (ROOT / "config.json")
    if not cfg_path.is_file():
        example = ROOT / "config.example.json"
        if example.is_file():
            shutil.copyfile(example, cfg_path)
        else:
            return ""
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    if str(data.get("default_music_app") or "").strip():
        return str(data["default_music_app"]).strip()
    print("\nChoose your default Music App for JARVIS voice playback:")
    print("  1. Spotify")
    print("  2. Apple Music")
    print("  3. YouTube")
    print("  4. YouTube Music")
    print("  [Enter] Ask me later (you can change anytime by voice)")
    try:
        choice = input("Enter 1-4 or press Enter: ").strip()
    except EOFError:
        return ""
    mapping = {"1": "spotify", "2": "apple_music", "3": "youtube", "4": "youtube_music"}
    chosen = mapping.get(choice, "")
    if not chosen:
        return ""
    data["default_music_app"] = chosen
    cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"Saved default_music_app = {chosen} in {cfg_path.name}")
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and install /Applications/JARVIS.app")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Destination .app bundle path (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--no-register",
        action="store_true",
        help="Skip LaunchServices lsregister refresh",
    )
    parser.add_argument(
        "--no-prompt",
        action="store_true",
        help="Skip interactive first-time default music app prompt",
    )
    args = parser.parse_args()

    if not args.no_prompt and args.output.expanduser().resolve() == DEFAULT_OUTPUT.resolve() and sys.stdin.isatty():
        prompt_default_music_app_if_unset()

    built = build_jarvis_app(
        output_app=args.output,
        register_launchservices=not args.no_register,
    )
    print(f"Built and signed: {built}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
