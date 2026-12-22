#!/usr/bin/env python3
"""
Cross-Platform OS & Native Windows Parity Bridge for JARVIS (v1.2.0).

Provides full feature parity between macOS and Windows 10/11 (plus Linux fallbacks)
using Python standard library modules only — zero extra OS-specific dependencies:

  1. Platform detection & console UTF-8 safety (Windows cp1252 fix).
  2. Cross-platform URL / app launching (macOS `open`, Windows `os.startfile`, Linux `xdg-open`).
  3. Cross-platform soft-delete to Recycle Bin (Windows `SHFileOperationW` FO_DELETE + FOF_ALLOWUNDO)
     with safe local trash fallback.
  4. Built-in SQLite Local Reminders & Calendar store (`local_reminders`, `local_calendar_events`
     in `jarvis_state.db`) + optional Windows Classic Outlook COM integration + Windows Toast alerts,
     giving instant zero-setup Reminders & Calendar CRUD + undo on Windows.
  5. Cross-platform IMAP / SMTP / Outlook Email Bridge (Gmail, Outlook/Hotmail, iCloud, Yahoo, Custom):
     24h inbox briefing, variant-expanded search ("Code Astra" <-> "CodeAstra"), Sent mailbox fetch
     (for Style Profiles & Commitment Tracker), and RFC822 Drafts append / Outlook COM / `mailto:`.
  6. Native Windows WhatsApp Desktop automation (message send via `whatsapp://` + PowerShell
     SendKeys, voice call via Windows UI Automation, and read-only sidebar briefing via Windows
     WhatsApp UWP SQLite or UI Automation).
  7. Offline Windows SAPI TTS (`System.Speech.Synthesis.SpeechSynthesizer`) fallback for Remotion Shorts.
"""

from __future__ import annotations

import ctypes
import email
import email.header
import email.message
import email.utils
import imaplib
import json
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DB_PATH = PROJECT_ROOT / "jarvis_state.db"


def current_platform() -> str:
    """Return normalized platform key: 'macos', 'windows', or 'linux'."""
    plat = str(sys.platform or "").lower()
    if plat == "darwin":
        return "macos"
    if plat.startswith("win"):
        return "windows"
    return "linux"


def is_macos() -> bool:
    return current_platform() == "macos"


def is_windows() -> bool:
    return current_platform() == "windows"


def is_linux() -> bool:
    return current_platform() == "linux"


def configure_utf8_console() -> None:
    """Ensure stdout/stderr never raise UnicodeEncodeError on Windows cp1252 consoles."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 1. Cross-Platform URL Launcher & Soft Delete (Recycle Bin / Trash)
# ---------------------------------------------------------------------------


def open_url_cross_platform(url: str, *, timeout: float = 8.0) -> tuple[bool, str]:
    """Open an http(s), mailto, or whatsapp:// URI using the OS native handler."""
    target = str(url or "").strip()
    if not target:
        return False, "Empty URL."

    plat = current_platform()
    if plat == "macos":
        try:
            proc = subprocess.run(
                ["open", target],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or f"open exited with code {proc.returncode}").strip()
                return False, err
            return True, ""
        except Exception as exc:
            return False, str(exc)

    if plat == "windows":
        try:
            startfile = getattr(os, "startfile", None)
            if callable(startfile):
                startfile(target)
                return True, ""
        except Exception as exc:
            # Fall back to webbrowser or cmd start
            try:
                if webbrowser.open(target):
                    return True, ""
            except Exception:
                pass
            return False, str(exc)
        try:
            if webbrowser.open(target):
                return True, ""
            return False, "webbrowser.open returned False on Windows."
        except Exception as exc:
            return False, str(exc)

    # Linux / other POSIX
    xdg = shutil.which("xdg-open")
    if xdg:
        try:
            proc = subprocess.run([xdg, target], capture_output=True, text=True, timeout=timeout, check=False)
            if proc.returncode == 0:
                return True, ""
        except Exception:
            pass
    try:
        if webbrowser.open(target):
            return True, ""
        return False, "Could not open URL with system browser."
    except Exception as exc:
        return False, str(exc)


def _move_to_windows_recycle_bin(target: Path) -> bool:
    """Move a file to the native Windows Recycle Bin via Shell32 SHFileOperationW (no external deps)."""
    if not is_windows():
        return False
    try:
        shell32 = getattr(ctypes, "windll", None)
        if shell32 is None:
            return False

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", ctypes.c_void_p),
                ("wFunc", ctypes.c_uint),
                ("pFrom", ctypes.c_wchar_p),
                ("pTo", ctypes.c_wchar_p),
                ("fFlags", ctypes.c_uint16),
                ("fAnyOperationsAborted", ctypes.c_int),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", ctypes.c_wchar_p),
            ]

        FO_DELETE = 3
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400

        op = SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        # Double null-terminated wide string required by SHFileOperationW
        op.pFrom = str(target) + "\0\0"
        op.pTo = None
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
        rc = shell32.shell32.SHFileOperationW(ctypes.byref(op))
        return rc == 0 and not op.fAnyOperationsAborted and not target.exists()
    except Exception:
        return False


def move_to_system_trash(file_path: Path) -> str:
    """
    Safely move a file to the OS Trash / Recycle Bin (never permanent rm / unlink).
    On macOS: Finder AppleScript -> ~/.Trash.
    On Windows: Win32 Recycle Bin -> ~/.jarvis_trash.
    On Linux: ~/.local/share/Trash/files -> ~/.jarvis_trash.
    """
    target = Path(file_path).resolve()
    if not target.exists():
        raise FileNotFoundError(f"File not found for Trash undo: {target}")

    plat = current_platform()
    if plat == "macos":
        trash_script = (
            "on run argv\n"
            "  set targetPath to item 1 of argv\n"
            '  tell application "Finder" to delete (POSIX file targetPath as alias)\n'
            '  return "TRASHED"\n'
            "end run"
        )
        try:
            subprocess.run(
                ["osascript", "-e", trash_script, str(target)],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
            return "macOS Trash"
        except Exception:
            trash_dir = Path.home() / ".Trash"
            trash_dir.mkdir(parents=True, exist_ok=True)
            dest = trash_dir / target.name
            if dest.exists():
                dest = trash_dir / f"{target.stem}_{int(time.time())}{target.suffix}"
            shutil.move(str(target), str(dest))
            return f"~/.Trash/{dest.name}"

    if plat == "windows":
        if _move_to_windows_recycle_bin(target):
            return "Windows Recycle Bin"
        trash_dir = Path.home() / ".jarvis_trash"
        trash_dir.mkdir(parents=True, exist_ok=True)
        dest = trash_dir / target.name
        if dest.exists():
            dest = trash_dir / f"{target.stem}_{int(time.time())}{target.suffix}"
        shutil.move(str(target), str(dest))
        return f"~/.jarvis_trash/{dest.name}"

    trash_dir = Path.home() / ".local" / "share" / "Trash" / "files"
    trash_dir.mkdir(parents=True, exist_ok=True)
    dest = trash_dir / target.name
    if dest.exists():
        dest = trash_dir / f"{target.stem}_{int(time.time())}{target.suffix}"
    shutil.move(str(target), str(dest))
    return f"Trash/{dest.name}"


# ---------------------------------------------------------------------------
# 2. Windows Toast Notifications & PowerShell Runner
# ---------------------------------------------------------------------------


def _find_powershell() -> str | None:
    for cand in ("pwsh", "powershell", "powershell.exe"):
        hit = shutil.which(cand)
        if hit:
            return hit
    return None


def _run_powershell(script: str, *, timeout: float = 15.0) -> tuple[bool, str, str]:
    """Run an inline PowerShell script safely without opening a console window."""
    ps = _find_powershell()
    if not ps:
        return False, "", "PowerShell not found."
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "check": False,
    }
    if is_windows():
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        kwargs["creationflags"] = create_no_window
    try:
        proc = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", script],
            **kwargs,
        )
        return proc.returncode == 0, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return False, "", f"PowerShell timed out after {int(timeout)}s."
    except Exception as exc:
        return False, "", str(exc)


def send_windows_toast(title: str, body: str) -> bool:
    """Best-effort native Windows 10/11 Toast notification when a reminder/event is created."""
    if not is_windows():
        return False
    safe_title = str(title or "JARVIS").replace("'", "''").replace('"', "").replace("<", "").replace(">", "")[:80]
    safe_body = str(body or "").replace("'", "''").replace('"', "").replace("<", "").replace(">", "")[:180]
    ps_script = (
        "try {\n"
        "  [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null\n"
        "  [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null\n"
        f"  $xml = '<toast><visual><binding template=\"ToastText02\"><text id=\"1\">{safe_title}</text><text id=\"2\">{safe_body}</text></binding></visual></toast>'\n"
        "  $doc = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
        "  $doc.LoadXml($xml)\n"
        "  $toast = New-Object Windows.UI.Notifications.ToastNotification $doc\n"
        "  [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('JARVIS').Show($toast)\n"
        "} catch {}\n"
    )
    ok, _, _ = _run_powershell(ps_script, timeout=5.0)
    return ok


# ---------------------------------------------------------------------------
# 3. Cross-Platform Local Reminders & Calendar SQLite Store (Windows Parity)
# ---------------------------------------------------------------------------


def _parse_iso_utc(value: str | None) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


class LocalOrganizerStore:
    """
    Thread-safe SQLite Reminders & Calendar store backed by `jarvis_state.db`.
    Gives Windows (and Linux) instant, reliable Reminders & Calendar parity with macOS
    EventKit/Apple Reminders/Calendar — zero sign-in required, full undo support, and
    seamless integration with Morning Briefings, Pre-Meeting Briefs, and Study Deadlines.
    """

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS local_reminders (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        due_iso TEXT,
                        completed INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS local_calendar_events (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        start_iso TEXT NOT NULL,
                        end_iso TEXT NOT NULL,
                        calendar TEXT NOT NULL DEFAULT 'JARVIS',
                        attendees_json TEXT NOT NULL DEFAULT '[]',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_local_rem_completed ON local_reminders(completed, due_iso)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_local_cal_start ON local_calendar_events(start_iso)"
                )
                conn.commit()
            finally:
                conn.close()

    # -- Reminders CRUD --

    def create_reminder(self, title: str, due_iso: str | None = None) -> dict[str, Any]:
        clean_title = str(title or "").strip()
        if not clean_title:
            return {"ok": False, "error": "Reminder title is required.", "source": "local_sqlite"}
        clean_due = str(due_iso or "").strip() or None
        now_iso = datetime.now(timezone.utc).isoformat()
        rem_id = f"rem-{uuid.uuid4().hex[:12]}"
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO local_reminders (id, title, due_iso, completed, created_at, updated_at)
                    VALUES (?, ?, ?, 0, ?, ?)
                    """,
                    (rem_id, clean_title, clean_due, now_iso, now_iso),
                )
                conn.commit()
            finally:
                conn.close()
        return {
            "ok": True,
            "source": "local_sqlite",
            "reminder_id": rem_id,
            "calendar_item_id": rem_id,
            "title": clean_title,
            "due_iso": clean_due,
            "last_modified": now_iso,
        }

    def list_incomplete_reminders(self) -> list[dict[str, str | None]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT id, title, due_iso
                    FROM local_reminders
                    WHERE completed = 0
                    ORDER BY CASE WHEN due_iso IS NULL OR due_iso = '' THEN 1 ELSE 0 END, due_iso ASC, created_at DESC
                    """
                ).fetchall()
            finally:
                conn.close()
        return [
            {
                "id": str(r["id"]),
                "name": str(r["title"]),
                "dueDate": str(r["due_iso"]) if r["due_iso"] else None,
            }
            for r in rows
        ]

    def delete_reminder(self, reminder_id: str) -> dict[str, Any]:
        rid = str(reminder_id or "").strip()
        if not rid:
            return {"ok": False, "error": "Missing reminder_id.", "source": "local_sqlite"}
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM local_reminders WHERE id = ?", (rid,))
                conn.commit()
                deleted = cur.rowcount > 0
            finally:
                conn.close()
        if not deleted:
            return {"ok": False, "error": f"Reminder {rid} not found.", "source": "local_sqlite"}
        return {"ok": True, "reminder_id": rid, "source": "local_sqlite"}

    # -- Calendar CRUD --

    def create_calendar_event(
        self,
        title: str,
        start_iso: str,
        end_iso: str,
        *,
        calendar: str = "JARVIS",
        attendees: list[str] | None = None,
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()
        clean_start = str(start_iso or "").strip()
        clean_end = str(end_iso or "").strip() or clean_start
        if not clean_title or not clean_start:
            return {"ok": False, "error": "Calendar event title and start_iso are required.", "source": "local_sqlite"}
        now_iso = datetime.now(timezone.utc).isoformat()
        ev_id = f"cal-{uuid.uuid4().hex[:12]}"
        att_json = json.dumps([str(a).strip() for a in (attendees or []) if str(a).strip()], ensure_ascii=False)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO local_calendar_events (id, title, start_iso, end_iso, calendar, attendees_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (ev_id, clean_title, clean_start, clean_end, str(calendar or "JARVIS"), att_json, now_iso, now_iso),
                )
                conn.commit()
            finally:
                conn.close()
        return {
            "ok": True,
            "source": "local_sqlite",
            "event_id": ev_id,
            "calendar_item_id": ev_id,
            "title": clean_title,
            "start_iso": clean_start,
            "end_iso": clean_end,
            "last_modified": now_iso,
        }

    def list_calendar_events(self, start_iso: str, end_iso: str) -> dict[str, Any]:
        start_dt = _parse_iso_utc(start_iso)
        end_dt = _parse_iso_utc(end_iso)
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT id, title, start_iso, end_iso, calendar, attendees_json
                    FROM local_calendar_events
                    ORDER BY start_iso ASC
                    """
                ).fetchall()
            finally:
                conn.close()
        events: list[dict[str, Any]] = []
        for r in rows:
            ev_dt = _parse_iso_utc(str(r["start_iso"] or ""))
            if start_dt and ev_dt and ev_dt < start_dt:
                continue
            if end_dt and ev_dt and ev_dt > end_dt:
                continue
            try:
                atts = json.loads(str(r["attendees_json"] or "[]"))
                if not isinstance(atts, list):
                    atts = []
            except Exception:
                atts = []
            events.append(
                {
                    "event_id": str(r["id"]),
                    "title": str(r["title"]),
                    "start_iso": str(r["start_iso"]),
                    "end_iso": str(r["end_iso"]),
                    "calendar": str(r["calendar"] or "JARVIS"),
                    "attendees": atts,
                    "source": "local_sqlite",
                }
            )
        return {"ok": True, "source": "local_sqlite", "events": events, "error": ""}

    def delete_calendar_event(
        self,
        *,
        event_id: str = "",
        title: str = "",
        start_iso: str = "",
    ) -> dict[str, Any]:
        eid = str(event_id or "").strip()
        with self._lock:
            conn = self._connect()
            try:
                if eid:
                    cur = conn.execute("DELETE FROM local_calendar_events WHERE id = ?", (eid,))
                elif title and start_iso:
                    cur = conn.execute(
                        "DELETE FROM local_calendar_events WHERE title = ? AND start_iso = ?",
                        (str(title), str(start_iso)),
                    )
                elif title:
                    cur = conn.execute("DELETE FROM local_calendar_events WHERE title = ?", (str(title),))
                else:
                    return {"ok": False, "error": "Missing event_id or title.", "source": "local_sqlite"}
                conn.commit()
                deleted = cur.rowcount > 0
            finally:
                conn.close()
        if not deleted:
            return {"ok": False, "error": "Calendar event not found.", "source": "local_sqlite"}
        return {"ok": True, "event_id": eid, "source": "local_sqlite"}


# Optional Classic Windows Outlook COM Calendar sync (best-effort; LocalOrganizerStore always works!)
def outlook_com_list_calendar_events(start_iso: str, end_iso: str) -> dict[str, Any]:
    if not is_windows():
        return {"ok": False, "events": [], "source": "outlook_com", "error": "Not on Windows."}
    s_dt = _parse_iso_utc(start_iso)
    e_dt = _parse_iso_utc(end_iso)
    if not s_dt or not e_dt:
        return {"ok": False, "events": [], "source": "outlook_com", "error": "Invalid date bounds."}
    s_str = s_dt.astimezone().strftime("%m/%d/%Y %I:%M %p")
    e_str = e_dt.astimezone().strftime("%m/%d/%Y %I:%M %p")
    ps = (
        "$ErrorActionPreference='Stop'\n"
        "$ol = New-Object -ComObject Outlook.Application\n"
        "$ns = $ol.GetNamespace('MAPI')\n"
        "$cal = $ns.GetDefaultFolder(9)\n"
        "$items = $cal.Items\n"
        "$items.IncludeRecurrences = $true\n"
        "$items.Sort('[Start]')\n"
        f"$restricted = $items.Restrict(\"[Start] >= '{s_str}' AND [Start] <= '{e_str}'\")\n"
        "$out = @()\n"
        "foreach ($it in $restricted) {\n"
        "  $atts = @()\n"
        "  if ($it.RequiredAttendees) { $atts += ($it.RequiredAttendees -split ';' | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }\n"
        "  $out += [pscustomobject]@{\n"
        "    event_id = [string]$it.EntryID\n"
        "    title = [string]$it.Subject\n"
        "    start_iso = $it.Start.ToUniversalTime().ToString('o')\n"
        "    end_iso = $it.End.ToUniversalTime().ToString('o')\n"
        "    calendar = 'Outlook'\n"
        "    attendees = $atts\n"
        "    source = 'outlook_com'\n"
        "  }\n"
        "}\n"
        "$out | ConvertTo-Json -Depth 4 -Compress\n"
    )
    ok, stdout, stderr = _run_powershell(ps, timeout=10.0)
    if not ok:
        return {"ok": False, "events": [], "source": "outlook_com", "error": stderr or "Outlook COM unavailable."}
    if not stdout:
        return {"ok": True, "events": [], "source": "outlook_com", "error": ""}
    try:
        parsed = json.loads(stdout)
        if isinstance(parsed, dict):
            parsed = [parsed]
        return {"ok": True, "events": parsed if isinstance(parsed, list) else [], "source": "outlook_com", "error": ""}
    except Exception as exc:
        return {"ok": False, "events": [], "source": "outlook_com", "error": str(exc)}


# ---------------------------------------------------------------------------
# 4. Cross-Platform IMAP / SMTP / Outlook Email Bridge
# ---------------------------------------------------------------------------

IMAP_PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "gmail": {
        "label": "Gmail (App Password)",
        "imap_host": "imap.gmail.com",
        "imap_port": 993,
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 465,
        "sent_folders": ['"[Gmail]/Sent Mail"', '"[Google Mail]/Sent Mail"', "Sent"],
        "draft_folders": ['"[Gmail]/Drafts"', '"[Google Mail]/Drafts"', "Drafts"],
    },
    "outlook": {
        "label": "Outlook / Hotmail / Live",
        "imap_host": "outlook.office365.com",
        "imap_port": 993,
        "smtp_host": "smtp.office365.com",
        "smtp_port": 587,
        "sent_folders": ['"Sent"', '"Sent Items"', '"Sent Messages"'],
        "draft_folders": ['"Drafts"'],
    },
    "icloud": {
        "label": "iCloud Mail (App Password)",
        "imap_host": "imap.mail.me.com",
        "imap_port": 993,
        "smtp_host": "smtp.mail.me.com",
        "smtp_port": 587,
        "sent_folders": ['"Sent Messages"', '"Sent"'],
        "draft_folders": ['"Drafts"'],
    },
    "yahoo": {
        "label": "Yahoo Mail (App Password)",
        "imap_host": "imap.mail.yahoo.com",
        "imap_port": 993,
        "smtp_host": "smtp.mail.yahoo.com",
        "smtp_port": 465,
        "sent_folders": ['"Sent"', '"Sent Mail"'],
        "draft_folders": ['"Draft"', '"Drafts"'],
    },
    "custom": {
        "label": "Custom IMAP Server",
        "imap_host": "",
        "imap_port": 993,
        "smtp_host": "",
        "smtp_port": 465,
        "sent_folders": ['"Sent"', '"Sent Items"', '"Sent Messages"', '"[Gmail]/Sent Mail"'],
        "draft_folders": ['"Drafts"', '"[Gmail]/Drafts"'],
    },
}


def get_imap_config(cfg: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract active IMAP credentials from config.json if configured (ignores placeholders)."""
    if not isinstance(cfg, dict):
        return None
    raw = cfg.get("mail_imap")
    if not isinstance(raw, dict):
        return None
    if raw.get("enabled") is False:
        return None
    provider = str(raw.get("provider") or "gmail").strip().lower()
    preset = IMAP_PROVIDER_PRESETS.get(provider, IMAP_PROVIDER_PRESETS["custom"])
    user = str(raw.get("email") or raw.get("username") or "").strip()
    pw = str(raw.get("password") or raw.get("app_password") or "").strip()
    host = str(raw.get("imap_host") or preset.get("imap_host") or "").strip()
    port = int(raw.get("imap_port") or preset.get("imap_port") or 993)
    if not user or not pw or not host:
        return None
    if user.upper().startswith("PUT-YOUR-") or pw.upper().startswith("PUT-YOUR-"):
        return None
    return {
        "provider": provider if provider in IMAP_PROVIDER_PRESETS else "custom",
        "label": preset["label"],
        "email": user,
        "password": pw,
        "imap_host": host,
        "imap_port": port,
        "smtp_host": str(raw.get("smtp_host") or preset.get("smtp_host") or "").strip(),
        "smtp_port": int(raw.get("smtp_port") or preset.get("smtp_port") or 465),
        "sent_folders": list(preset.get("sent_folders") or ['"Sent"']),
        "draft_folders": list(preset.get("draft_folders") or ['"Drafts"']),
    }


def _decode_mime_header(raw_val: str | None) -> str:
    if not raw_val:
        return ""
    try:
        parts = email.header.decode_header(str(raw_val))
        chunks: list[str] = []
        for data, charset in parts:
            if isinstance(data, bytes):
                chunks.append(data.decode(charset or "utf-8", errors="replace"))
            else:
                chunks.append(str(data))
        return re.sub(r"\s+", " ", "".join(chunks)).strip()
    except Exception:
        return str(raw_val).strip()


def _strip_html_basic(raw_html: str) -> str:
    txt = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", str(raw_html or ""))
    txt = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", txt)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = (
        txt.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
    )
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def _extract_email_plain_body(msg: email.message.Message, max_chars: int = 1200) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not isinstance(payload, (bytes, bytearray)):
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if isinstance(payload, (bytes, bytearray)):
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)
        elif isinstance(payload, str):
            plain_parts.append(payload)

    body = "\n".join(plain_parts).strip() if plain_parts else _strip_html_basic("\n".join(html_parts))
    body = re.sub(r"\r\n|\r", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return body[:max_chars]


def _imap_connect(imap_cfg: dict[str, Any], timeout: float = 15.0) -> imaplib.IMAP4_SSL:
    ctx = ssl.create_default_context()
    client = imaplib.IMAP4_SSL(imap_cfg["imap_host"], int(imap_cfg["imap_port"]), ssl_context=ctx, timeout=timeout)
    client.login(imap_cfg["email"], imap_cfg["password"])
    return client


def verify_imap_connection(imap_cfg: dict[str, Any]) -> tuple[bool, str]:
    """Verify IMAP login and INBOX readability cleanly."""
    client = None
    try:
        client = _imap_connect(imap_cfg, timeout=12.0)
        typ, data = client.select("INBOX", readonly=True)
        if typ != "OK":
            return False, "Connected to IMAP server, but could not open INBOX."
        count = data[0].decode("utf-8", errors="replace") if data and isinstance(data[0], bytes) else "0"
        return True, f"Connected to {imap_cfg['label']} ({imap_cfg['email']}) — {count} message(s) in INBOX."
    except Exception as exc:
        return False, f"IMAP login failed: {exc}"
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


def fetch_recent_emails_imap(
    imap_cfg: dict[str, Any],
    *,
    hours: int = 24,
    limit: int = 50,
) -> dict[str, Any]:
    """Fetch recent INBOX emails via IMAP matching the exact schema used by mail_store.py / server.py."""
    safe_hours = max(1, min(168, int(hours or 24)))
    safe_limit = max(1, min(150, int(limit or 50)))
    cutoff_utc = datetime.now(timezone.utc) - timedelta(hours=safe_hours)
    client = None
    try:
        client = _imap_connect(imap_cfg, timeout=20.0)
        typ, _ = client.select("INBOX", readonly=True)
        if typ != "OK":
            return {"ok": False, "inbox_empty": False, "hours": safe_hours, "emails": [], "source": "imap", "error": "Could not select INBOX."}

        # Use IMAP SINCE (day granularity, minus 1 day buffer for timezones)
        since_date = (cutoff_utc - timedelta(days=1)).strftime("%d-%b-%Y")
        typ, search_data = client.search(None, "SINCE", since_date)
        if typ != "OK":
            return {"ok": False, "inbox_empty": False, "hours": safe_hours, "emails": [], "source": "imap", "error": "IMAP search failed."}
        msg_nums = (search_data[0] or b"").split() if search_data else []
        if not msg_nums:
            return {"ok": True, "inbox_empty": True, "hours": safe_hours, "emails": [], "source": "imap", "error": ""}

        # Newest first, capped to safe_limit
        recent_nums = list(reversed(msg_nums))[:safe_limit]
        emails_out: list[dict[str, Any]] = []
        for num in recent_nums:
            ftyp, fdata = client.fetch(num, "(FLAGS BODY.PEEK[])")
            if ftyp != "OK" or not fdata:
                continue
            raw_bytes = b""
            flags_str = ""
            for item in fdata:
                if isinstance(item, tuple):
                    flags_str += item[0].decode("utf-8", errors="replace") if isinstance(item[0], bytes) else str(item[0])
                    if isinstance(item[1], (bytes, bytearray)):
                        raw_bytes = bytes(item[1])
            if not raw_bytes:
                continue
            msg = email.message_from_bytes(raw_bytes)
            date_hdr = str(msg.get("Date") or "").strip()
            dt_obj = None
            try:
                parsed_dt = email.utils.parsedate_to_datetime(date_hdr)
                if parsed_dt is not None:
                    if parsed_dt.tzinfo is None:
                        parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                    dt_obj = parsed_dt.astimezone(timezone.utc)
            except Exception:
                dt_obj = None
            if dt_obj is not None and dt_obj < cutoff_utc:
                continue

            subj = _decode_mime_header(msg.get("Subject")) or "(No Subject)"
            sender = _decode_mime_header(msg.get("From")) or "(Unknown Sender)"
            body = _extract_email_plain_body(msg, max_chars=1200)
            is_read = "\\Seen" in flags_str
            emails_out.append(
                {
                    "subject": subj,
                    "sender": sender,
                    "date_received": dt_obj.astimezone().strftime("%a, %d %b %Y %I:%M %p") if dt_obj else date_hdr,
                    "timestamp": dt_obj.timestamp() if dt_obj else 0.0,
                    "read": is_read,
                    "content": body,
                    "body": body,
                    "source": "imap",
                }
            )
        return {
            "ok": True,
            "inbox_empty": False,
            "hours": safe_hours,
            "emails": emails_out,
            "source": "imap",
            "error": "",
        }
    except Exception as exc:
        return {"ok": False, "inbox_empty": False, "hours": safe_hours, "emails": [], "source": "imap", "error": str(exc)}
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


def search_emails_imap(
    imap_cfg: dict[str, Any],
    *,
    variants: list[str],
    tokens: list[str] | None = None,
    search_term: str = "",
    max_scan: int = 200,
    max_matches: int = 5,
) -> dict[str, Any]:
    """Search newest INBOX headers via IMAP with full variant & token matching ('Code Astra' <-> 'CodeAstra')."""
    clean_variants = [str(v).strip().lower() for v in (variants or []) if str(v).strip()]
    clean_tokens = [str(t).strip().lower() for t in (tokens or []) if str(t).strip()]
    safe_matches = max(1, min(20, int(max_matches or 5)))
    safe_scan = max(1, min(400, int(max_scan or 200)))
    if not clean_variants and not clean_tokens:
        return {"ok": True, "inbox_empty": False, "search_term": search_term, "emails": [], "source": "imap", "error": ""}

    client = None
    try:
        client = _imap_connect(imap_cfg, timeout=20.0)
        typ, data = client.select("INBOX", readonly=True)
        if typ != "OK":
            return {"ok": False, "inbox_empty": False, "search_term": search_term, "emails": [], "source": "imap", "error": "Could not select INBOX."}
        total = int((data[0] or b"0").decode("utf-8", errors="replace").strip() or "0")
        if total <= 0:
            return {"ok": True, "inbox_empty": True, "search_term": search_term, "emails": [], "source": "imap", "error": ""}

        start_seq = max(1, total - safe_scan + 1)
        # Fetch lightweight headers first for speed
        htyp, hdata = client.fetch(f"{start_seq}:{total}", "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
        if htyp != "OK" or not hdata:
            return {"ok": True, "inbox_empty": False, "search_term": search_term, "emails": [], "source": "imap", "error": ""}

        matched_seqs: list[tuple[str, bool]] = []
        for item in reversed(hdata):
            if not isinstance(item, tuple) or len(item) < 2:
                continue
            meta = item[0].decode("utf-8", errors="replace") if isinstance(item[0], bytes) else str(item[0])
            seq_m = re.match(r"^\s*(\d+)\b", meta)
            if not seq_m:
                continue
            seq_id = seq_m.group(1)
            hdr_bytes = item[1] if isinstance(item[1], (bytes, bytearray)) else str(item[1]).encode("utf-8", errors="replace")
            msg = email.message_from_bytes(bytes(hdr_bytes))
            sender = _decode_mime_header(msg.get("From"))
            subj = _decode_mime_header(msg.get("Subject"))
            s_low = sender.lower()
            subj_low = subj.lower()
            combined = f"{s_low} {subj_low}"
            hit = any((v in s_low or v in subj_low) for v in clean_variants)
            if not hit and len(clean_tokens) >= 2:
                hit = all(tok in combined for tok in clean_tokens)
            if hit:
                matched_seqs.append((seq_id, "\\Seen" in meta))
                if len(matched_seqs) >= safe_matches:
                    break

        results: list[dict[str, Any]] = []
        for seq_id, is_read in matched_seqs:
            ftyp, fdata = client.fetch(seq_id, "(BODY.PEEK[])")
            if ftyp != "OK" or not fdata:
                continue
            raw_bytes = b""
            for part in fdata:
                if isinstance(part, tuple) and isinstance(part[1], (bytes, bytearray)):
                    raw_bytes = bytes(part[1])
            if not raw_bytes:
                continue
            msg = email.message_from_bytes(raw_bytes)
            date_hdr = str(msg.get("Date") or "").strip()
            dt_obj = None
            try:
                parsed_dt = email.utils.parsedate_to_datetime(date_hdr)
                if parsed_dt is not None:
                    if parsed_dt.tzinfo is None:
                        parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                    dt_obj = parsed_dt.astimezone(timezone.utc)
            except Exception:
                dt_obj = None
            body = _extract_email_plain_body(msg, max_chars=1500)
            results.append(
                {
                    "subject": _decode_mime_header(msg.get("Subject")) or "(No Subject)",
                    "sender": _decode_mime_header(msg.get("From")) or "(Unknown Sender)",
                    "date_received": dt_obj.astimezone().strftime("%a, %d %b %Y %I:%M %p") if dt_obj else date_hdr,
                    "timestamp": dt_obj.timestamp() if dt_obj else 0.0,
                    "read": is_read,
                    "content": body,
                    "body": body,
                    "source": "imap",
                }
            )
        return {
            "ok": True,
            "inbox_empty": False,
            "search_term": search_term,
            "emails": results,
            "source": "imap",
            "error": "",
        }
    except Exception as exc:
        return {"ok": False, "inbox_empty": False, "search_term": search_term, "emails": [], "source": "imap", "error": str(exc)}
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


def fetch_sent_emails_imap(imap_cfg: dict[str, Any], *, limit: int = 40) -> dict[str, Any]:
    """Fetch recent Sent messages via IMAP (for Style Profiles & Bilateral Commitment Tracker)."""
    safe_limit = max(1, min(60, int(limit or 40)))
    client = None
    try:
        client = _imap_connect(imap_cfg, timeout=20.0)
        selected = False
        total = 0
        for folder in imap_cfg.get("sent_folders") or ['"[Gmail]/Sent Mail"', '"Sent"', '"Sent Items"']:
            try:
                typ, data = client.select(folder, readonly=True)
                if typ == "OK":
                    selected = True
                    total = int((data[0] or b"0").decode("utf-8", errors="replace").strip() or "0")
                    break
            except Exception:
                continue
        if not selected:
            return {"ok": False, "emails": [], "source": "imap", "error": "Could not locate Sent mailbox on IMAP server."}
        if total <= 0:
            return {"ok": True, "emails": [], "source": "imap", "error": ""}

        start_seq = max(1, total - safe_limit + 1)
        out: list[dict[str, Any]] = []
        for seq in range(total, start_seq - 1, -1):
            ftyp, fdata = client.fetch(str(seq), "(BODY.PEEK[])")
            if ftyp != "OK" or not fdata:
                continue
            raw_bytes = b""
            for item in fdata:
                if isinstance(item, tuple) and isinstance(item[1], (bytes, bytearray)):
                    raw_bytes = bytes(item[1])
            if not raw_bytes:
                continue
            msg = email.message_from_bytes(raw_bytes)
            subj = _decode_mime_header(msg.get("Subject")) or "(No Subject)"
            recip = _decode_mime_header(msg.get("To")) or ""
            date_hdr = str(msg.get("Date") or "").strip()
            dt_obj = None
            try:
                parsed_dt = email.utils.parsedate_to_datetime(date_hdr)
                if parsed_dt is not None:
                    if parsed_dt.tzinfo is None:
                        parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                    dt_obj = parsed_dt.astimezone(timezone.utc)
            except Exception:
                dt_obj = None
            body = _extract_email_plain_body(msg, max_chars=1200)
            out.append(
                {
                    "subject": subj,
                    "recipient": recip,
                    "sender": recip,
                    "date_received": dt_obj.astimezone().strftime("%a, %d %b %Y %I:%M %p") if dt_obj else date_hdr,
                    "timestamp": dt_obj.timestamp() if dt_obj else 0.0,
                    "content": body,
                    "body": body,
                    "source": "imap",
                }
            )
        return {"ok": True, "emails": out, "source": "imap", "error": ""}
    except Exception as exc:
        return {"ok": False, "emails": [], "source": "imap", "error": str(exc)}
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


def append_email_draft_imap(
    imap_cfg: dict[str, Any],
    *,
    to_addr: str,
    subject: str,
    body: str,
) -> tuple[bool, str]:
    """Save a pre-filled RFC822 draft into the user's IMAP Drafts folder (never auto-sent!)."""
    client = None
    try:
        msg = email.message.EmailMessage()
        msg["From"] = imap_cfg["email"]
        msg["To"] = str(to_addr or "").strip()
        msg["Subject"] = str(subject or "").strip()
        msg["Date"] = email.utils.formatdate(localtime=True)
        msg.set_content(str(body or ""))
        raw = msg.as_bytes()

        client = _imap_connect(imap_cfg, timeout=15.0)
        for folder in imap_cfg.get("draft_folders") or ['"[Gmail]/Drafts"', '"Drafts"']:
            try:
                typ, _ = client.append(folder, "\\Draft", imaplib.Time2Internaldate(time.time()), raw)
                if typ == "OK":
                    clean_folder = folder.strip('"')
                    return True, f"Saved draft in {imap_cfg['label']} Drafts ({clean_folder})."
            except Exception:
                continue
        return False, "Could not append message to IMAP Drafts folder."
    except Exception as exc:
        return False, str(exc)
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


def create_email_draft_windows(
    to_addr: str,
    subject: str,
    body: str,
    *,
    imap_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Create a pre-filled email draft on Windows (never auto-sent):
      1. If IMAP is configured -> append real RFC822 Draft to Gmail/Outlook Drafts folder.
      2. Else try Classic Outlook Desktop COM (`$mail.Display()`).
      3. Fallback -> open OS default mail app / browser handler via `mailto:`.
    """
    if imap_cfg:
        ok, detail = append_email_draft_imap(imap_cfg, to_addr=to_addr, subject=subject, body=body)
        if ok:
            return {"ok": True, "backend": "imap_draft", "detail": detail}

    if is_windows():
        safe_to = str(to_addr or "").replace("'", "''")
        safe_subj = str(subject or "").replace("'", "''")
        safe_body = str(body or "").replace("'", "''")
        ps = (
            "$ErrorActionPreference='Stop'\n"
            "$ol = New-Object -ComObject Outlook.Application\n"
            "$mail = $ol.CreateItem(0)\n"
            f"$mail.To = '{safe_to}'\n"
            f"$mail.Subject = '{safe_subj}'\n"
            f"$mail.Body = '{safe_body}'\n"
            "$mail.Display()\n"
            "Write-Output 'OK'\n"
        )
        ok, stdout, _ = _run_powershell(ps, timeout=8.0)
        if ok and "OK" in stdout:
            return {"ok": True, "backend": "outlook_com", "detail": "Opened pre-filled draft in Outlook Desktop."}

    # Universal mailto: fallback (opens Windows Mail / New Outlook / Gmail handler)
    params = urllib.parse.urlencode({"subject": subject, "body": body}, quote_via=urllib.parse.quote)
    mailto_url = f"mailto:{urllib.parse.quote(str(to_addr or '').strip())}?{params}"
    ok, err = open_url_cross_platform(mailto_url)
    if ok:
        return {"ok": True, "backend": "mailto", "detail": "Opened pre-filled draft in your default email app."}
    return {"ok": False, "backend": "mailto", "error": err or "Could not open email composer."}


def outlook_com_fetch_recent_emails(hours: int = 24, limit: int = 50) -> dict[str, Any]:
    """Best-effort Classic Outlook Desktop inbox reader on Windows when IMAP isn't configured."""
    if not is_windows():
        return {"ok": False, "inbox_empty": False, "hours": hours, "emails": [], "source": "outlook_com", "error": "Not on Windows."}
    safe_hours = max(1, min(168, int(hours or 24)))
    safe_limit = max(1, min(100, int(limit or 50)))
    ps = (
        "$ErrorActionPreference='Stop'\n"
        "$ol = New-Object -ComObject Outlook.Application\n"
        "$ns = $ol.GetNamespace('MAPI')\n"
        "$inbox = $ns.GetDefaultFolder(6)\n"
        "$items = $inbox.Items\n"
        "$items.Sort('[ReceivedTime]', $true)\n"
        f"$cutoff = (Get-Date).AddHours(-{safe_hours})\n"
        "$out = @()\n"
        "$seen = 0\n"
        "foreach ($it in $items) {\n"
        f"  if ($seen -ge {safe_limit}) {{ break }}\n"
        "  $seen++\n"
        "  if ($it.ReceivedTime -lt $cutoff) { break }\n"
        "  $body = [string]$it.Body\n"
        "  if ($body.Length -gt 1000) { $body = $body.Substring(0, 1000) }\n"
        "  $out += [pscustomobject]@{\n"
        "    subject = [string]$it.Subject\n"
        "    sender = ([string]$it.SenderName + ' <' + [string]$it.SenderEmailAddress + '>').Trim()\n"
        "    date_received = $it.ReceivedTime.ToString('ddd, dd MMM yyyy hh:mm tt')\n"
        "    timestamp = [DateTimeOffset]$it.ReceivedTime | ForEach-Object { $_.ToUnixTimeSeconds() }\n"
        "    read = (-not [bool]$it.UnRead)\n"
        "    content = $body\n"
        "    body = $body\n"
        "    source = 'outlook_com'\n"
        "  }\n"
        "}\n"
        "$out | ConvertTo-Json -Depth 4 -Compress\n"
    )
    ok, stdout, stderr = _run_powershell(ps, timeout=15.0)
    if not ok:
        return {"ok": False, "inbox_empty": False, "hours": safe_hours, "emails": [], "source": "outlook_com", "error": stderr or "Outlook Desktop not running."}
    if not stdout:
        return {"ok": True, "inbox_empty": False, "hours": safe_hours, "emails": [], "source": "outlook_com", "error": ""}
    try:
        parsed = json.loads(stdout)
        if isinstance(parsed, dict):
            parsed = [parsed]
        return {"ok": True, "inbox_empty": False, "hours": safe_hours, "emails": parsed if isinstance(parsed, list) else [], "source": "outlook_com", "error": ""}
    except Exception as exc:
        return {"ok": False, "inbox_empty": False, "hours": safe_hours, "emails": [], "source": "outlook_com", "error": str(exc)}


# ---------------------------------------------------------------------------
# 5. Native Windows WhatsApp Automation (Send, Voice Call, Sidebar Briefing)
# ---------------------------------------------------------------------------


def windows_whatsapp_send(phone: str, text: str) -> dict[str, Any]:
    """
    Open WhatsApp Desktop on Windows with pre-filled text (`whatsapp://send?...`)
    and send via PowerShell WScript.Shell `{ENTER}` (matching macOS Accessibility).
    Falls back cleanly to WhatsApp Web if the desktop URI handler fails.
    """
    clean_phone = re.sub(r"\D", "", str(phone or ""))
    encoded = urllib.parse.quote(str(text or "").strip())
    desktop_url = f"whatsapp://send?phone={clean_phone}&text={encoded}"
    web_url = f"https://web.whatsapp.com/send?phone={clean_phone}&text={encoded}"

    ok, err = open_url_cross_platform(desktop_url)
    used_web = False
    if not ok:
        ok_web, err_web = open_url_cross_platform(web_url)
        if not ok_web:
            return {"ok": False, "partial": False, "error": err or err_web}
        used_web = True

    if used_web:
        return {
            "ok": True,
            "partial": True,
            "backend": "whatsapp_web",
            "detail": "Opened WhatsApp Web with your message pre-filled — press Enter to send.",
        }

    # Poll up to ~5s for the green Send button in WhatsApp UIA, click it directly, fallback to {ENTER}
    ps = (
        "$ErrorActionPreference='SilentlyContinue'\n"
        "Add-Type -AssemblyName UIAutomationClient\n"
        "Add-Type -AssemblyName UIAutomationTypes\n"
        "Start-Sleep -Milliseconds 900\n"
        "$deadline = (Get-Date).AddSeconds(5)\n"
        "$root = [System.Windows.Automation.AutomationElement]::RootElement\n"
        "$cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, 'WhatsApp')\n"
        "$btnCond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)\n"
        "while ((Get-Date) -lt $deadline) {\n"
        "  $win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)\n"
        "  if ($win) {\n"
        "    $btns = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $btnCond)\n"
        "    foreach ($b in $btns) {\n"
        "      $nm = ([string]$b.Current.Name).Trim()\n"
        "      if ($nm -match '(?i)^send(\\s+message)?$') {\n"
        "        try {\n"
        "          $inv = $b.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)\n"
        "          $inv.Invoke()\n"
        "          Write-Output 'SENT'\n"
        "          exit 0\n"
        "        } catch {}\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  Start-Sleep -Milliseconds 350\n"
        "}\n"
        "$wshell = New-Object -ComObject WScript.Shell\n"
        "$focused = $wshell.AppActivate('WhatsApp')\n"
        "if ($focused) {\n"
        "  Start-Sleep -Milliseconds 400\n"
        "  $wshell.SendKeys('{ENTER}')\n"
        "  Write-Output 'SENT'\n"
        "} else {\n"
        "  Write-Output 'NOT_FOCUSED'\n"
        "}\n"
    )
    ps_ok, stdout, stderr = _run_powershell(ps, timeout=16.0)
    if ps_ok and "SENT" in stdout:
        return {"ok": True, "partial": False, "backend": "windows_whatsapp"}
    return {
        "ok": True,
        "partial": True,
        "backend": "windows_whatsapp",
        "detail": stderr or "WhatsApp opened with draft pre-filled — press Enter to send.",
    }


def windows_whatsapp_call(phone: str) -> dict[str, Any]:
    """Open contact chat in Windows WhatsApp Desktop and invoke Voice Call via UI Automation."""
    clean_phone = re.sub(r"\D", "", str(phone or ""))
    url = f"whatsapp://send?phone={clean_phone}"
    ok, err = open_url_cross_platform(url)
    if not ok:
        return {"ok": False, "partial": False, "error": err or "Could not open WhatsApp Desktop."}

    ps = (
        "$ErrorActionPreference='SilentlyContinue'\n"
        "Start-Sleep -Milliseconds 1800\n"
        "Add-Type -AssemblyName UIAutomationClient\n"
        "Add-Type -AssemblyName UIAutomationTypes\n"
        "$root = [System.Windows.Automation.AutomationElement]::RootElement\n"
        "$cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, 'WhatsApp')\n"
        "$win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)\n"
        "if (-not $win) { Write-Output 'NO_WIN'; exit 0 }\n"
        "$btnCond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)\n"
        "$btns = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $btnCond)\n"
        "foreach ($b in $btns) {\n"
        "  $nm = [string]$b.Current.Name\n"
        "  if ($nm -match '(?i)^(voice\\s*call|audio\\s*call|call)$|voice\\s*call') {\n"
        "    try {\n"
        "      $inv = $b.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)\n"
        "      $inv.Invoke()\n"
        "      Write-Output 'CALLED'\n"
        "      exit 0\n"
        "    } catch {}\n"
        "  }\n"
        "}\n"
        "Write-Output 'NO_BUTTON'\n"
    )
    ps_ok, stdout, stderr = _run_powershell(ps, timeout=14.0)
    if ps_ok and "CALLED" in stdout:
        return {"ok": True, "partial": False, "backend": "windows_whatsapp_uia"}
    return {
        "ok": True,
        "partial": True,
        "backend": "windows_whatsapp_uia",
        "detail": stderr or "Opened chat in WhatsApp Desktop — click the Voice Call button to start the call.",
    }


def windows_whatsapp_sidebar_raw() -> dict[str, Any]:
    """
    Read visible WhatsApp Desktop chat sidebar text on Windows via UI Automation,
    returning row blocks separated by '<<<JARVIS_WA_ROW>>>' for server.py's shared parser.
    """
    if not is_windows():
        return {"ok": False, "raw": "", "error": "Not on Windows."}

    open_url_cross_platform("whatsapp://")
    ps = (
        "$ErrorActionPreference='SilentlyContinue'\n"
        "Start-Sleep -Milliseconds 1400\n"
        "Add-Type -AssemblyName UIAutomationClient\n"
        "Add-Type -AssemblyName UIAutomationTypes\n"
        "$root = [System.Windows.Automation.AutomationElement]::RootElement\n"
        "$cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, 'WhatsApp')\n"
        "$win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)\n"
        "if (-not $win) { Write-Output '<<<JARVIS_WA_NOWIN>>>'; exit 0 }\n"
        "$itemCond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::ListItem)\n"
        "$items = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $itemCond)\n"
        "$rows = @()\n"
        "$count = 0\n"
        "foreach ($it in $items) {\n"
        "  if ($count -ge 35) { break }\n"
        "  $nm = ([string]$it.Current.Name).Trim()\n"
        "  if ($nm.Length -ge 3) { $rows += $nm; $count++ }\n"
        "}\n"
        "($rows -join '<<<JARVIS_WA_ROW>>>')\n"
    )
    ok, stdout, stderr = _run_powershell(ps, timeout=18.0)
    if not ok:
        return {"ok": False, "raw": "", "error": stderr or "Windows UI Automation failed to read WhatsApp."}
    return {"ok": True, "raw": stdout, "error": ""}


# ---------------------------------------------------------------------------
# 6. Windows Offline SAPI TTS Fallback (Parity with macOS `say`)
# ---------------------------------------------------------------------------


def synthesize_windows_sapi_wav(text: str, out_wav: Path, *, rate: int = 1) -> tuple[bool, str]:
    """Synthesize offline voiceover WAV on Windows using built-in System.Speech SAPI."""
    if not is_windows():
        return False, "Windows SAPI TTS is only available on Windows."
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return False, "Empty narration text."
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    # Write narration to a temp UTF-8 file so quotes/special chars never break PowerShell
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False, encoding="utf-8") as tf:
        tf.write(clean)
        txt_path = Path(tf.name)
    try:
        safe_txt = str(txt_path).replace("'", "''")
        safe_wav = str(out_wav.resolve()).replace("'", "''")
        ps = (
            "$ErrorActionPreference='Stop'\n"
            "Add-Type -AssemblyName System.Speech\n"
            "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
            f"$synth.Rate = {int(max(-5, min(5, rate)))}\n"
            f"$synth.SetOutputToWaveFile('{safe_wav}')\n"
            f"$content = Get-Content -Raw -Encoding UTF8 '{safe_txt}'\n"
            "$synth.Speak($content)\n"
            "$synth.Dispose()\n"
            "Write-Output 'OK'\n"
        )
        ok, stdout, stderr = _run_powershell(ps, timeout=90.0)
        if ok and out_wav.is_file() and out_wav.stat().st_size > 1000:
            return True, ""
        return False, stderr or stdout or "Windows SAPI TTS produced no audio."
    finally:
        try:
            txt_path.unlink(missing_ok=True)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 7. Windows Binary Discovery (Chrome/Edge/ffmpeg/npx.cmd)
# ---------------------------------------------------------------------------


def find_chrome_or_edge_binary() -> str | None:
    """Locate Chrome or Edge executable across macOS, Windows, and Linux."""
    plat = current_platform()
    if plat == "macos":
        for cand in (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ):
            if os.path.isfile(cand):
                return cand
        return None

    if plat == "windows":
        env_dirs = [
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        rel_cands = (
            r"Google\Chrome\Application\chrome.exe",
            r"Microsoft\Edge\Application\msedge.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        )
        for base in env_dirs:
            if not base:
                continue
            for rel in rel_cands:
                full = os.path.join(base, rel)
                if os.path.isfile(full):
                    return full
        for exe in ("chrome.exe", "msedge.exe", "brave.exe"):
            hit = shutil.which(exe)
            if hit:
                return hit
        return None

    for exe in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        hit = shutil.which(exe)
        if hit:
            return hit
    return None


def find_cli_binary(name: str) -> str | None:
    """Locate a CLI binary cleanly across macOS/Homebrew, Windows (.exe/.cmd/.bat), and Linux."""
    if is_windows():
        for variant in (name, f"{name}.cmd", f"{name}.exe", f"{name}.bat"):
            hit = shutil.which(variant)
            if hit:
                return hit
        return None
    hit = shutil.which(name)
    if hit:
        return hit
    for cand in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}", f"/usr/bin/{name}"):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


DEFAULT_LOCAL_ORGANIZER = LocalOrganizerStore()
