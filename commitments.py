#!/usr/bin/env python3
"""
Bilateral "Waiting-On" & Commitment Tracker (Sprint 3 / F3).

Backed by a `commitments` table in jarvis_state.db with exact columns:
  id, direction ("owe_them" | "waiting_on_them"), counterparty, summary,
  source_uri, thread_key, created_at, followup_at,
  status ("open" | "nudged" | "resolved" | "dismissed"), last_seen_at.

Capabilities:
  - scan_commitments(hours=72): extracts explicit promises made by the user
    (owe_them) and unanswered outgoing emails/questions with >=48h no reply
    (waiting_on_them) using Sprint 1's call_brain_structured_json() (temp=0),
    deduplicating by thread_key and auto-resolving open items when a newer
    matching reply arrives.
  - Deterministic voice intent detectors for listing, scanning, resolving/
    dismissing/snoozing (Tier 2), and drafting style-matched follow-ups
    (Sprint 2 style_profile + strip_ai_slop, strictly Tier 3 gated in server.py).
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import mail_store
import platform_bridge
import style_profile

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DB_PATH = PROJECT_ROOT / "jarvis_state.db"

VALID_DIRECTIONS = {"owe_them", "waiting_on_them"}
VALID_STATUSES = {"open", "nudged", "resolved", "dismissed"}
WAITING_ON_NO_REPLY_HOURS = 48.0

_RE_PREFIX_RE = re.compile(r"^(?:\s*(?:re|fwd|fw)\s*:\s*)+", re.IGNORECASE)
_EMAIL_IN_ANGLE_RE = re.compile(r"<([^<>\s]+@[^<>\s]+)>")
_PLAIN_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b")
_AUTOMATED_SENDER_RE = re.compile(
    r"\b(?:no-?reply|donotreply|notifications?|newsletter|marketing|promo|mailer-daemon|postmaster)\b",
    re.IGNORECASE,
)
_USER_PROMISE_RE = re.compile(
    r"\b(?:i(?:'ll|\s+will)\s+(?:send|share|get\s+back|follow\s+up|reply|review|submit|forward|email|deliver|update|finish|prepare)|"
    r"will\s+(?:send|share|get\s+back|submit|deliver|update)|"
    r"let\s+me\s+(?:send|share|check\s+and\s+get\s+back)|"
    r"promised\s+to|i\s+owe\s+you)\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Voice Intent Regexes (strictly scoped so Mail/WhatsApp/Reminder never collide)
# ---------------------------------------------------------------------------
_WAITING_ON_INTENT_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:what\s+am\s+i\s+waiting\s+on|"
    r"who\s+owes\s+me\s+(?:a\s+)?(?:reply|response|update|answer)|"
    r"who\s+hasn't\s+replied(?:\s+to\s+me)?|"
    r"(?:check|show|list|read)\s+(?:my\s+)?waiting[\s-]on(?:\s+list)?|"
    r"any\s+waiting[\s-]on\s+(?:items|replies|emails))\s*[.!?]*$",
    re.IGNORECASE,
)

_COMMITMENTS_LIST_INTENT_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:what\s+do\s+i\s+owe(?:\s+people|\s+others|\s+everyone)?|"
    r"(?:check|show|list|read)\s+(?:my\s+)?(?:open\s+)?commitments?|"
    r"(?:do\s+i\s+have\s+)?any\s+(?:open\s+)?commitments?|"
    r"my\s+(?:open\s+)?commitments?)\s*[.!?]*$",
    re.IGNORECASE,
)

_COMMITMENTS_SCAN_INTENT_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:scan|refresh|update|sync)\s+(?:my\s+)?(?:commitments?|waiting[\s-]on(?:\s+list)?)\s*[.!?]*$",
    re.IGNORECASE,
)

_COMMITMENT_FOLLOWUP_INTENT_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:draft|write|prepare|compose)\s+(?:a\s+)?follow[\s-]?up(?:\s+(?:email|mail|message))?\s+"
    r"(?:for|on|about|to)\s+(?:commitment\s+#?|#)?(.+?)\s*[.!?]*$",
    re.IGNORECASE,
)

_COMMITMENT_STATUS_INTENT_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(resolve|dismiss|snooze|close|complete)\s+(?:the\s+)?commitment\s+#?(.+?)"
    r"(?:\s+for\s+(\d+)\s*(hours?|hrs?|days?))?\s*[.!?]*$",
    re.IGNORECASE,
)

# Rich Sent-mailbox AppleScript fallback (returns subject, recipient, date, body)
SENT_META_ROW_DELIM = "<<<JARVIS_CMT_ROW>>>"
SENT_META_FLD_DELIM = "<<<JARVIS_CMT_FLD>>>"
SENT_META_APPLESCRIPT = f"""
on run argv
  set maxMsgs to 40
  if (count of argv) >= 1 then
    try
      set maxMsgs to (item 1 of argv) as integer
    end try
  end if
  set rowDelim to "{SENT_META_ROW_DELIM}"
  set fldDelim to "{SENT_META_FLD_DELIM}"
  set outList to {{}}
  tell application "Mail"
    set sentMbs to {{}}
    repeat with acc in accounts
      try
        repeat with mb in mailboxes of acc
          set mbName to name of mb
          ignoring case
            if mbName contains "Sent" then
              set end of sentMbs to mb
            end if
          end ignoring
        end repeat
      end try
    end repeat
    try
      set end of sentMbs to sent mailbox
    end try
    repeat with mb in sentMbs
      if (count of outList) >= maxMsgs then exit repeat
      set msgCount to 0
      try
        set msgCount to count of messages of mb
      end try
      if msgCount > 0 then
        set scanLim to msgCount
        if scanLim > maxMsgs then set scanLim to maxMsgs
        set msgSlice to messages 1 thru scanLim of mb
        repeat with m in msgSlice
          if (count of outList) >= maxMsgs then exit repeat
          try
            set mm to contents of m
            set subj to ""
            try
              set subj to subject of mm as string
            end try
            set recip to ""
            try
              if (count of to recipients of mm) > 0 then
                set r1 to item 1 of to recipients of mm
                set rName to ""
                set rAddr to ""
                try
                  set rName to name of r1 as string
                end try
                try
                  set rAddr to address of r1 as string
                end try
                if rName is not "" and rAddr is not "" then
                  set recip to rName & " <" & rAddr & ">"
                else if rAddr is not "" then
                  set recip to rAddr
                else
                  set recip to rName
                end if
              end if
            end try
            set dtStr to ""
            try
              set dObj to date sent of mm
              set dtStr to (year of dObj as string) & "-" & text -2 thru -1 of ("0" & ((month of dObj as integer) as string)) & "-" & text -2 thru -1 of ("0" & (day of dObj as string)) & " " & text -2 thru -1 of ("0" & (hours of dObj as string)) & ":" & text -2 thru -1 of ("0" & (minutes of dObj as string)) & ":" & text -2 thru -1 of ("0" & (seconds of dObj as string))
            end try
            set bodyTxt to ""
            try
              set bodyTxt to content of mm as string
              if (length of bodyTxt) > 650 then
                set bodyTxt to text 1 thru 650 of bodyTxt
              end if
            end try
            set end of outList to (subj & fldDelim & recip & fldDelim & dtStr & fldDelim & bodyTxt)
          end try
        end repeat
      end if
    end repeat
  end tell
  if (count of outList) = 0 then return ""
  set AppleScript's text item delimiters to rowDelim
  set joinedOut to outList as string
  set AppleScript's text item delimiters to ""
  return joinedOut
end run
""".strip()


def detect_waiting_on_intent(question: str) -> bool:
    return bool(_WAITING_ON_INTENT_RE.match(str(question or "").strip()))


def detect_commitments_list_intent(question: str) -> bool:
    return bool(_COMMITMENTS_LIST_INTENT_RE.match(str(question or "").strip()))


def detect_commitment_scan_intent(question: str) -> bool:
    return bool(_COMMITMENTS_SCAN_INTENT_RE.match(str(question or "").strip()))


def detect_commitment_followup_intent(question: str) -> str | None:
    q = str(question or "").strip()
    m = _COMMITMENT_FOLLOWUP_INTENT_RE.match(q)
    if not m:
        return None
    # Require either explicit "commitment" word OR a numeric id so we never hijack normal emails
    if "commitment" not in q.lower() and not re.match(r"^#?\d+$", m.group(1).strip()):
        return None
    target = m.group(1).strip(" \t.,;:!?\"'#")
    return target or None


def detect_commitment_status_intent(question: str) -> tuple[str, str, int] | None:
    m = _COMMITMENT_STATUS_INTENT_RE.match(str(question or "").strip())
    if not m:
        return None
    verb = m.group(1).strip().lower()
    target = m.group(2).strip(" \t.,;:!?\"'#")
    if not target:
        return None
    snooze_hours = 24
    if m.group(3):
        qty = max(1, int(m.group(3)))
        unit = (m.group(4) or "hours").lower()
        snooze_hours = qty * 24 if unit.startswith("day") else qty
    action = "resolved" if verb in ("resolve", "close", "complete") else ("dismissed" if verb == "dismiss" else "snooze")
    return action, target, snooze_hours


def _utc_now(now_dt: datetime | None = None) -> datetime:
    if now_dt is None:
        return datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        return now_dt.replace(tzinfo=timezone.utc)
    return now_dt.astimezone(timezone.utc)


def _parse_any_datetime(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return _utc_now(raw)
    if isinstance(raw, (int, float)) and raw > 0:
        ts = mail_store.normalize_mail_timestamp(raw)
        if ts:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text.replace(" ", "T") if "T" not in text and len(text) == 19 else text)
        return _utc_now(dt)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%a, %d %b %Y %H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=timezone.utc)
        except Exception:
            continue
    return None


def _normalize_subject(subject: str) -> str:
    cleaned = _RE_PREFIX_RE.sub("", str(subject or "").strip())
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()
    return cleaned[:90]


def _extract_email_address(raw: str) -> str:
    txt = str(raw or "").strip()
    m = _EMAIL_IN_ANGLE_RE.search(txt)
    if m:
        return m.group(1).strip().lower()
    m2 = _PLAIN_EMAIL_RE.search(txt)
    if m2:
        return m2.group(1).strip().lower()
    return ""


def _normalize_counterparty(raw: str) -> str:
    addr = _extract_email_address(raw)
    if addr:
        return addr
    cleaned = re.sub(r"[^a-z0-9]+", " ", str(raw or "").lower()).strip()
    return cleaned[:80]


def _display_counterparty(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return "Unknown"
    if "<" in txt:
        name = txt.split("<", 1)[0].strip().strip('"')
        if name:
            return name
    return txt


def build_thread_key(channel: str, counterparty: str, subject_or_topic: str) -> str:
    cp_norm = _normalize_counterparty(counterparty) or "unknown"
    subj_norm = _normalize_subject(subject_or_topic)
    if not subj_norm:
        subj_norm = hashlib.sha1(f"{channel}:{cp_norm}".encode("utf-8")).hexdigest()[:12]
    return f"{channel.lower()}:{cp_norm}:{subj_norm}"


def _format_age(created_iso: str, now_dt: datetime | None = None) -> tuple[float, str]:
    now = _utc_now(now_dt)
    dt = _parse_any_datetime(created_iso)
    if dt is None:
        return 0.0, "recently"
    delta_hours = max(0.0, (now - dt).total_seconds() / 3600.0)
    if delta_hours < 1.0:
        mins = max(1, int(round(delta_hours * 60)))
        return delta_hours, f"{mins} min ago"
    if delta_hours < 48.0:
        return delta_hours, f"{int(round(delta_hours))} hours ago"
    days = int(round(delta_hours / 24.0))
    return delta_hours, f"{days} days ago"


def fetch_sent_emails_with_meta_applescript(limit: int = 40) -> dict[str, Any]:
    safe_limit = max(1, min(int(limit or 40), 50))
    try:
        proc = subprocess.run(
            ["osascript", "-e", SENT_META_APPLESCRIPT, str(safe_limit)],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception as exc:
        return {"ok": False, "emails": [], "source": "applescript", "error": str(exc)}
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"osascript exited {proc.returncode}").strip()
        return {"ok": False, "emails": [], "source": "applescript", "error": err}
    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        return {"ok": True, "emails": [], "source": "applescript", "error": ""}
    emails: list[dict[str, Any]] = []
    for row in raw_out.split(SENT_META_ROW_DELIM):
        row = row.strip()
        if not row:
            continue
        parts = row.split(SENT_META_FLD_DELIM)
        subj = parts[0].strip() if len(parts) > 0 else "(No Subject)"
        recip = parts[1].strip() if len(parts) > 1 else ""
        dt_str = parts[2].strip() if len(parts) > 2 else ""
        body = parts[3].strip() if len(parts) > 3 else ""
        dt_obj = _parse_any_datetime(dt_str)
        emails.append(
            {
                "subject": subj or "(No Subject)",
                "recipient": recip,
                "sender": recip,
                "date_received": dt_str,
                "timestamp": dt_obj.timestamp() if dt_obj else 0.0,
                "content": body,
                "body": body,
                "source": "applescript",
            }
        )
    return {"ok": True, "emails": emails[:safe_limit], "source": "applescript", "error": ""}


class CommitmentStore:
    """Thread-safe SQLite commitment tracker stored inside jarvis_state.db."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS commitments (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        direction TEXT NOT NULL,
                        counterparty TEXT NOT NULL,
                        summary TEXT NOT NULL,
                        source_uri TEXT NOT NULL DEFAULT '',
                        thread_key TEXT NOT NULL UNIQUE,
                        created_at TEXT NOT NULL,
                        followup_at TEXT,
                        status TEXT NOT NULL DEFAULT 'open',
                        last_seen_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_commitments_status_dir
                        ON commitments(status, direction);
                    """
                )
                conn.commit()
            finally:
                conn.close()

    def upsert_commitment(
        self,
        direction: str,
        counterparty: str,
        summary: str,
        source_uri: str,
        thread_key: str,
        created_at: str | None = None,
        followup_at: str | None = None,
        now_dt: datetime | None = None,
    ) -> tuple[int, bool]:
        """
        Insert a new commitment or deduplicate cleanly against an existing thread_key.
        Returns (commitment_id, is_new). Never reopens dismissed/resolved items from old scans.
        """
        dir_clean = str(direction or "").strip().lower()
        if dir_clean not in VALID_DIRECTIONS:
            raise ValueError(f"Invalid commitment direction: {direction!r}")
        cp_clean = str(counterparty or "").strip() or "Unknown"
        sum_clean = str(summary or "").strip()
        if not sum_clean:
            raise ValueError("Commitment summary cannot be empty.")
        tkey = str(thread_key or "").strip() or build_thread_key("mail", cp_clean, sum_clean)

        now_iso = _utc_now(now_dt).isoformat()
        created_iso = created_at or now_iso

        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT id, status, created_at FROM commitments WHERE thread_key = ?",
                    (tkey,),
                ).fetchone()
                if existing is not None:
                    cid = int(existing["id"])
                    if str(existing["status"]) in ("open", "nudged"):
                        conn.execute(
                            """
                            UPDATE commitments
                            SET summary = ?, source_uri = COALESCE(NULLIF(?, ''), source_uri), last_seen_at = ?
                            WHERE id = ?
                            """,
                            (sum_clean, str(source_uri or ""), now_iso, cid),
                        )
                        conn.commit()
                    return cid, False

                cur = conn.execute(
                    """
                    INSERT INTO commitments
                        (direction, counterparty, summary, source_uri, thread_key, created_at, followup_at, status, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)
                    """,
                    (dir_clean, cp_clean, sum_clean, str(source_uri or ""), tkey, created_iso, followup_at, now_iso),
                )
                conn.commit()
                return int(cur.lastrowid or 0), True
            finally:
                conn.close()

    def list_commitments(
        self,
        direction: str | None = None,
        statuses: tuple[str, ...] = ("open", "nudged"),
        include_snoozed: bool = True,
        now_dt: datetime | None = None,
    ) -> list[dict[str, Any]]:
        now = _utc_now(now_dt)
        with self._lock:
            conn = self._connect()
            try:
                clauses: list[str] = []
                params: list[Any] = []
                if statuses:
                    placeholders = ",".join("?" for _ in statuses)
                    clauses.append(f"status IN ({placeholders})")
                    params.extend(statuses)
                if direction:
                    clauses.append("direction = ?")
                    params.append(direction)
                where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
                rows = conn.execute(
                    f"""
                    SELECT id, direction, counterparty, summary, source_uri, thread_key,
                           created_at, followup_at, status, last_seen_at
                    FROM commitments
                    {where_sql}
                    ORDER BY created_at ASC, id ASC
                    """,
                    params,
                ).fetchall()
            finally:
                conn.close()

        items: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            f_dt = _parse_any_datetime(item.get("followup_at"))
            is_snoozed = bool(f_dt is not None and f_dt > now)
            if not include_snoozed and is_snoozed:
                continue
            age_hours, age_text = _format_age(item["created_at"], now)
            item["age_hours"] = round(age_hours, 1)
            item["age_text"] = age_text
            item["snoozed"] = is_snoozed
            item["overdue"] = bool(
                (item["direction"] == "waiting_on_them" and age_hours >= WAITING_ON_NO_REPLY_HOURS)
                or (f_dt is not None and f_dt <= now)
            )
            items.append(item)
        return items

    def find_commitment(self, query_or_id: str, include_closed: bool = False) -> dict[str, Any] | None:
        raw = str(query_or_id or "").strip().lstrip("#")
        if not raw:
            return None
        statuses = ("open", "nudged", "resolved", "dismissed") if include_closed else ("open", "nudged")
        items = self.list_commitments(statuses=statuses, include_snoozed=True)
        if raw.isdigit():
            target_id = int(raw)
            for item in items:
                if int(item["id"]) == target_id:
                    return item
            return None

        low = raw.lower()
        # Exact counterparty match first, then substring on counterparty/summary
        for item in items:
            if item["counterparty"].lower() == low:
                return item
        for item in items:
            if low in item["counterparty"].lower() or low in item["summary"].lower():
                return item
        return None

    def update_status(
        self,
        commitment_id: int,
        status: str,
        followup_at: str | None = None,
        now_dt: datetime | None = None,
    ) -> dict[str, Any] | None:
        clean_status = str(status or "").strip().lower()
        if clean_status not in VALID_STATUSES:
            raise ValueError(f"Invalid commitment status: {status!r}")
        now_iso = _utc_now(now_dt).isoformat()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM commitments WHERE id = ?", (int(commitment_id),)).fetchone()
                if row is None:
                    return None
                if followup_at is not None:
                    conn.execute(
                        "UPDATE commitments SET status = ?, followup_at = ?, last_seen_at = ? WHERE id = ?",
                        (clean_status, followup_at, now_iso, int(commitment_id)),
                    )
                else:
                    conn.execute(
                        "UPDATE commitments SET status = ?, last_seen_at = ? WHERE id = ?",
                        (clean_status, now_iso, int(commitment_id)),
                    )
                conn.commit()
                updated = conn.execute("SELECT * FROM commitments WHERE id = ?", (int(commitment_id),)).fetchone()
                return dict(updated) if updated is not None else None
            finally:
                conn.close()

    def snooze_commitment(
        self,
        commitment_id: int,
        hours: int = 24,
        now_dt: datetime | None = None,
    ) -> dict[str, Any] | None:
        now = _utc_now(now_dt)
        until_iso = (now + timedelta(hours=max(1, int(hours)))).isoformat()
        return self.update_status(commitment_id, "nudged", followup_at=until_iso, now_dt=now)


def _match_email_to_commitment(email_item: dict[str, Any], commitment: dict[str, Any]) -> bool:
    """Return True if an email corresponds to the same thread_key or counterparty+subject."""
    cp = str(email_item.get("sender") or email_item.get("recipient") or "")
    subj = str(email_item.get("subject") or "")
    tkey = build_thread_key("mail", cp, subj)
    if tkey == commitment["thread_key"]:
        return True

    cp_norm = _normalize_counterparty(cp)
    cmt_cp_norm = _normalize_counterparty(commitment["counterparty"])
    if not cp_norm or not cmt_cp_norm:
        return False

    cp_match = (cp_norm == cmt_cp_norm) or (cp_norm in cmt_cp_norm) or (cmt_cp_norm in cp_norm)
    if not cp_match:
        return False

    subj_norm = _normalize_subject(subj)
    if subj_norm and (subj_norm in commitment["thread_key"] or subj_norm in commitment["summary"].lower()):
        return True
    return False


def _validate_extracted_commitments(parsed: dict[str, Any]) -> tuple[bool, Any]:
    items = parsed.get("commitments")
    if not isinstance(items, list):
        return False, "Top-level key 'commitments' must be a JSON array."
    cleaned: list[dict[str, str]] = []
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict):
            return False, f"commitments[{idx}] must be an object."
        direction = str(entry.get("direction") or "").strip().lower()
        if direction not in VALID_DIRECTIONS:
            return False, f"commitments[{idx}].direction must be 'owe_them' or 'waiting_on_them'."
        cp = str(entry.get("counterparty") or "").strip()
        summary = str(entry.get("summary") or "").strip()
        if not cp or not summary:
            return False, f"commitments[{idx}] requires non-empty 'counterparty' and 'summary'."
        cleaned.append(
            {
                "direction": direction,
                "counterparty": cp[:120],
                "summary": summary[:240],
                "source_uri": str(entry.get("source_uri") or "").strip()[:200],
                "subject": str(entry.get("subject") or "").strip()[:140],
                "thread_key": str(entry.get("thread_key") or "").strip()[:180],
            }
        )
    return True, cleaned


def scan_commitments(
    hours: int = 72,
    store: CommitmentStore | None = None,
    brain_entry: dict[str, Any] | None = None,
    structured_json_caller: Callable[..., Any] | None = None,
    inbox_fetcher: Callable[..., dict[str, Any]] | None = None,
    sent_fetcher: Callable[..., dict[str, Any]] | None = None,
    whatsapp_fetcher: Callable[..., dict[str, Any]] | None = None,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """
    Scan recent Inbox + Sent emails (via mail_store with AppleScript fallback) and optional
    WhatsApp sidebar snippets to:
      1. Auto-resolve open commitments when a newer matching reply arrives.
      2. Detect unanswered outgoing emails/questions with >=48h no reply (waiting_on_them).
      3. Extract explicit commitments via Sprint 1's call_brain_structured_json() (temp=0).
      4. Deduplicate strictly by thread_key inside jarvis_state.db.
    """
    target_store = store or DEFAULT_STORE
    now = _utc_now(now_dt)
    safe_hours = max(24, min(int(hours or 72), 336))

    sources_checked: list[str] = []
    sources_not_checked: list[dict[str, str]] = []
    inbox_emails: list[dict[str, Any]] = []
    sent_emails: list[dict[str, Any]] = []
    wa_chats: list[dict[str, Any]] = []

    # 1. Fetch Inbox emails
    try:
        if inbox_fetcher is not None:
            in_res = inbox_fetcher(hours=safe_hours)
        else:
            in_res = mail_store.fetch_recent_emails_sqlite(hours=safe_hours, limit=60)
        if in_res.get("ok"):
            inbox_emails = list(in_res.get("emails") or [])
            sources_checked.append(f"Apple Mail Inbox ({in_res.get('source', 'mail')})")
        else:
            sources_not_checked.append({"source": "Apple Mail Inbox", "reason": str(in_res.get("error") or "unavailable")})
    except Exception as exc:
        sources_not_checked.append({"source": "Apple Mail Inbox", "reason": str(exc)})

    # 2. Fetch Sent emails (SQLite -> AppleScript on macOS; IMAP fallback cross-platform)
    try:
        if sent_fetcher is not None:
            s_res = sent_fetcher(limit=40)
        elif platform_bridge.is_macos():
            s_res = mail_store.fetch_sent_emails_sqlite(limit=40)
            if not s_res.get("ok") or s_res.get("fallback_needed"):
                s_res = fetch_sent_emails_with_meta_applescript(limit=40)
            if not s_res.get("ok"):
                try:
                    cfg_path = PROJECT_ROOT / "config.json"
                    imap_cfg = platform_bridge.get_imap_config(json.loads(cfg_path.read_text(encoding="utf-8"))) if cfg_path.is_file() else None
                except Exception:
                    imap_cfg = None
                if imap_cfg:
                    s_res = platform_bridge.fetch_sent_emails_imap(imap_cfg, limit=40)
        else:
            try:
                cfg_path = PROJECT_ROOT / "config.json"
                imap_cfg = platform_bridge.get_imap_config(json.loads(cfg_path.read_text(encoding="utf-8"))) if cfg_path.is_file() else None
            except Exception:
                imap_cfg = None
            if imap_cfg:
                s_res = platform_bridge.fetch_sent_emails_imap(imap_cfg, limit=40)
            else:
                s_res = {"ok": False, "emails": [], "source": "imap", "error": "Connect Gmail/Outlook IMAP in JARVIS to scan Sent commitments."}
        if s_res.get("ok"):
            sent_emails = list(s_res.get("emails") or [])
            sources_checked.append(f"Mail Sent ({s_res.get('source', 'mail')})")
        else:
            sources_not_checked.append({"source": "Mail Sent", "reason": str(s_res.get("error") or "unavailable")})
    except Exception as exc:
        sources_not_checked.append({"source": "Mail Sent", "reason": str(exc)})

    # 3. Optional WhatsApp sidebar snippets
    if whatsapp_fetcher is not None:
        try:
            wa_res = whatsapp_fetcher()
            if wa_res.get("ok"):
                wa_chats = list(wa_res.get("chats") or [])
                sources_checked.append("WhatsApp Sidebar")
            else:
                sources_not_checked.append({"source": "WhatsApp Sidebar", "reason": str(wa_res.get("error") or "unavailable")})
        except Exception as exc:
            sources_not_checked.append({"source": "WhatsApp Sidebar", "reason": str(exc)})

    # 4. Auto-resolve existing open/nudged commitments when a newer matching reply arrives
    auto_resolved: list[dict[str, Any]] = []
    open_existing = target_store.list_commitments(statuses=("open", "nudged"), include_snoozed=True, now_dt=now)
    for cmt in open_existing:
        cmt_created = _parse_any_datetime(cmt["created_at"]) or datetime.fromtimestamp(0, tz=timezone.utc)
        candidates = inbox_emails if cmt["direction"] == "waiting_on_them" else sent_emails
        resolved_hit = False
        for em in candidates:
            em_dt = _parse_any_datetime(em.get("timestamp") or em.get("date_received") or em.get("date"))
            if em_dt is not None and em_dt <= cmt_created:
                continue
            if _match_email_to_commitment(em, cmt):
                updated = target_store.update_status(int(cmt["id"]), "resolved", now_dt=now)
                if updated is not None:
                    auto_resolved.append(updated)
                resolved_hit = True
                break
        if resolved_hit:
            continue

    # Index latest Inbox reply timestamp per thread_key and per normalized counterparty+subject
    inbox_latest_by_tkey: dict[str, datetime] = {}
    for em in inbox_emails:
        em_dt = _parse_any_datetime(em.get("timestamp") or em.get("date_received") or em.get("date")) or now
        tk = build_thread_key("mail", str(em.get("sender") or ""), str(em.get("subject") or ""))
        if tk not in inbox_latest_by_tkey or em_dt > inbox_latest_by_tkey[tk]:
            inbox_latest_by_tkey[tk] = em_dt

    added_count = 0
    deduped_count = 0

    # 5. Deterministic 48h+ unanswered outgoing email detector -> waiting_on_them
    for em in sent_emails:
        recip = str(em.get("recipient") or em.get("sender") or "").strip()
        if not recip or _AUTOMATED_SENDER_RE.search(recip):
            continue
        subj = str(em.get("subject") or "(No Subject)").strip()
        body = str(em.get("content") or em.get("body") or "").strip()
        em_dt = _parse_any_datetime(em.get("timestamp") or em.get("date_received") or em.get("date"))
        if em_dt is None:
            continue
        age_hours = (now - em_dt).total_seconds() / 3600.0
        if age_hours < WAITING_ON_NO_REPLY_HOURS or age_hours > max(safe_hours, 168) * 2:
            continue

        tkey = build_thread_key("mail", recip, subj)
        reply_dt = inbox_latest_by_tkey.get(tkey)
        if reply_dt is not None and reply_dt > em_dt:
            continue  # Already answered!

        has_question_or_request = (
            "?" in body
            or bool(re.search(r"\b(?:please\s+(?:confirm|let\s+me\s+know|share|send|review|advise|reply)|waiting\s+for|could\s+you|can\s+you|any\s+update)\b", body, re.IGNORECASE))
            or len(body) >= 12
        )
        if not has_question_or_request:
            continue

        rowid = em.get("rowid")
        src_uri = f"mail://rowid/{rowid}" if rowid else f"mail://sent/{_normalize_subject(subj)}"
        summary_txt = f'No reply after {int(round(age_hours))}h to "{subj}"'
        _cid, is_new = target_store.upsert_commitment(
            direction="waiting_on_them",
            counterparty=recip,
            summary=summary_txt,
            source_uri=src_uri,
            thread_key=tkey,
            created_at=em_dt.isoformat(),
            followup_at=(em_dt + timedelta(hours=WAITING_ON_NO_REPLY_HOURS)).isoformat(),
            now_dt=now,
        )
        if is_new:
            added_count += 1
        else:
            deduped_count += 1

    # 6. Structured LLM extraction (temperature=0 via Sprint 1 call_brain_structured_json)
    digest_lines: list[str] = []
    for idx, em in enumerate(sent_emails[:15], 1):
        recip = str(em.get("recipient") or em.get("sender") or "Unknown").strip()
        subj = str(em.get("subject") or "(No Subject)").strip()
        dt_str = str(em.get("date_received") or em.get("date") or "")
        body = str(em.get("content") or em.get("body") or "").strip()[:260]
        rowid = em.get("rowid")
        uri = f"mail://rowid/{rowid}" if rowid else f"mail://sent/{idx}"
        digest_lines.append(f"[SENT {idx} | uri={uri} | to={recip} | date={dt_str} | subject={subj}] {body}")

    for idx, em in enumerate(inbox_emails[:15], 1):
        sender = str(em.get("sender") or "Unknown").strip()
        if _AUTOMATED_SENDER_RE.search(sender):
            continue
        subj = str(em.get("subject") or "(No Subject)").strip()
        dt_str = str(em.get("date_received") or em.get("date") or "")
        body = str(em.get("content") or em.get("body") or "").strip()[:260]
        rowid = em.get("rowid")
        uri = f"mail://rowid/{rowid}" if rowid else f"mail://inbox/{idx}"
        digest_lines.append(f"[INBOX {idx} | uri={uri} | from={sender} | date={dt_str} | subject={subj}] {body}")

    for idx, ch in enumerate(wa_chats[:8], 1):
        cname = str(ch.get("chat_name") or "").strip()
        preview = str(ch.get("preview") or "").strip()[:180]
        if cname and preview:
            digest_lines.append(f"[WHATSAPP {idx} | uri=whatsapp://{cname} | chat={cname}] {preview}")

    llm_extracted: list[dict[str, str]] = []
    if digest_lines and structured_json_caller is not None and brain_entry is not None:
        temp0_entry = dict(brain_entry)
        eb = dict(temp0_entry.get("extra_body") or {}) if isinstance(temp0_entry.get("extra_body"), dict) else {}
        eb["temperature"] = 0
        eb["max_tokens"] = max(int(eb.get("max_tokens") or 0), 420)
        temp0_entry["extra_body"] = eb

        sys_prompt = (
            "You extract bilateral commitments from the user's recent messages as strict JSON.\n"
            "Rules:\n"
            '- direction="owe_them": explicit promises the user made to someone (e.g., "I will send the deck", "I\'ll share notes by Friday") or direct human requests clearly awaiting the user\'s delivery.\n'
            '- direction="waiting_on_them": explicit questions or deliverables the user sent that are still waiting for a reply/action from the other party.\n'
            "- Ignore newsletters, OTPs, marketing promos, and automated alerts.\n"
            '- Respond ONLY with JSON matching: {"commitments": [{"direction": "owe_them"|"waiting_on_them", "counterparty": "<name or email>", "summary": "<concise 1-line summary>", "subject": "<subject or topic>", "source_uri": "<uri from input>"}]}\n'
            '- If none exist, return {"commitments": []}.'
        )
        user_blob = f"Current UTC time: {now.isoformat()}\nMessages:\n" + "\n".join(digest_lines)
        parsed_list = structured_json_caller(
            temp0_entry,
            sys_prompt,
            user_blob,
            validator=_validate_extracted_commitments,
            max_retries=2,
        )
        if isinstance(parsed_list, list):
            llm_extracted = parsed_list
    elif digest_lines:
        # Lightweight deterministic fallback when no LLM caller is provided
        for em in sent_emails[:15]:
            body = str(em.get("content") or em.get("body") or "").strip()
            recip = str(em.get("recipient") or em.get("sender") or "").strip()
            subj = str(em.get("subject") or "(No Subject)").strip()
            if recip and body and _USER_PROMISE_RE.search(body):
                rowid = em.get("rowid")
                llm_extracted.append(
                    {
                        "direction": "owe_them",
                        "counterparty": recip,
                        "summary": f'Promised in "{subj}": {body[:120]}',
                        "subject": subj,
                        "source_uri": f"mail://rowid/{rowid}" if rowid else f"mail://sent/{_normalize_subject(subj)}",
                        "thread_key": "",
                    }
                )

    for ext in llm_extracted:
        channel = "whatsapp" if ext["source_uri"].startswith("whatsapp://") else "mail"
        tkey = ext["thread_key"] or build_thread_key(channel, ext["counterparty"], ext["subject"] or ext["summary"])
        # Skip creating a waiting_on_them item if an Inbox reply already exists for this thread
        if ext["direction"] == "waiting_on_them" and tkey in inbox_latest_by_tkey:
            # Check if there was a matching sent email older than the inbox reply
            matched_sent_older = any(
                build_thread_key("mail", str(s.get("recipient") or s.get("sender") or ""), str(s.get("subject") or "")) == tkey
                and (_parse_any_datetime(s.get("timestamp") or s.get("date_received") or s.get("date")) or now) < inbox_latest_by_tkey[tkey]
                for s in sent_emails
            )
            if matched_sent_older:
                continue
        _cid, is_new = target_store.upsert_commitment(
            direction=ext["direction"],
            counterparty=ext["counterparty"],
            summary=ext["summary"],
            source_uri=ext["source_uri"],
            thread_key=tkey,
            created_at=now.isoformat(),
            now_dt=now,
        )
        if is_new:
            added_count += 1
        else:
            deduped_count += 1

    open_all = target_store.list_commitments(statuses=("open", "nudged"), include_snoozed=True, now_dt=now)
    return {
        "ok": True,
        "scanned_hours": safe_hours,
        "added": added_count,
        "deduped": deduped_count,
        "auto_resolved": len(auto_resolved),
        "auto_resolved_items": auto_resolved,
        "open_count": len(open_all),
        "commitments": open_all,
        "sources_checked": sources_checked,
        "sources_not_checked": sources_not_checked,
    }


def format_commitments_spoken(
    items: list[dict[str, Any]],
    direction_filter: str | None = None,
) -> str:
    """Format concise, spoken-friendly plain-prose summary of open commitments."""
    if not items:
        if direction_filter == "waiting_on_them":
            return "You have no open waiting-on replies right now, sir — nobody owes you a response."
        return "Your commitments ledger is clear right now, sir — no open promises or overdue replies."

    if direction_filter == "waiting_on_them":
        lines = [
            f"#{c['id']} {_display_counterparty(c['counterparty'])} ({c['age_text']}): {c['summary']}"
            for c in items[:5]
        ]
        return (
            f"You are waiting on {len(items)} item(s), sir. "
            + "; ".join(lines)
            + '. Say "draft a follow-up for commitment <number>" or "resolve commitment <number>" anytime.'
        )

    owe = [c for c in items if c["direction"] == "owe_them"]
    waiting = [c for c in items if c["direction"] == "waiting_on_them"]
    parts: list[str] = []
    if owe:
        owe_lines = [f"#{c['id']} to {_display_counterparty(c['counterparty'])} ({c['age_text']}): {c['summary']}" for c in owe[:4]]
        parts.append(f"You owe {len(owe)} item(s): " + "; ".join(owe_lines) + ".")
    else:
        parts.append("You do not currently owe any open promises.")
    if waiting:
        w_lines = [f"#{c['id']} from {_display_counterparty(c['counterparty'])} ({c['age_text']}): {c['summary']}" for c in waiting[:4]]
        parts.append(f"Waiting on others ({len(waiting)}): " + "; ".join(w_lines) + ".")
    return " ".join(parts)


def build_followup_draft(
    commitment: dict[str, Any],
    style_path: Path | str = style_profile.DEFAULT_PROFILE_PATH,
    ollama_caller: Callable[..., tuple[str, dict[str, Any]]] | None = None,
    ollama_endpoint: str = "http://localhost:11434/api/chat",
    model_name: str = "dolphin3:8b",
) -> dict[str, Any]:
    """
    Draft a concise, voice-matched follow-up message/email for a commitment using
    Sprint 2's style_profile + strip_ai_slop(). Callers MUST route the returned draft
    through Sprint 1's Tier 3 Raw Parameter confirmation gate — never auto-send.
    """
    cp = str(commitment.get("counterparty") or "there").strip()
    cp_name = _display_counterparty(cp)
    cp_email = _extract_email_address(cp)
    summary = str(commitment.get("summary") or "").strip()
    source_uri = str(commitment.get("source_uri") or "").strip()
    direction = str(commitment.get("direction") or "waiting_on_them")

    channel = "whatsapp" if source_uri.startswith("whatsapp://") and not cp_email else "email"
    subject = f"Follow-up: {summary[:55]}" if summary else "Quick follow-up"

    profiles_doc = style_profile.load_style_profiles(style_path)
    _key, chosen = style_profile.select_style_profile(
        channel="whatsapp" if channel == "whatsapp" else "mail",
        recipient=cp,
        subject=subject,
        message=summary,
        profiles_doc=profiles_doc,
    )
    style_block = style_profile.format_style_prompt_block(chosen)

    if direction == "waiting_on_them":
        fallback_body = f"Hi {cp_name}, just checking in on {summary} when you have a moment. Thanks!"
        intent_desc = f"Write a short polite follow-up checking in with {cp_name} on: {summary}"
    else:
        fallback_body = f"Hi {cp_name}, quick update on {summary} — I am working on it and will share it shortly. Thanks!"
        intent_desc = f"Write a brief update to {cp_name} fulfilling or updating on our commitment: {summary}"

    draft_body = ""
    if ollama_caller is not None:
        payload = {
            "model": model_name,
            "stream": False,
            "options": {"temperature": 0.2, "num_predict": 160},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"You draft a brief, natural follow-up {channel} FROM the user TO {cp_name}.\n"
                        f"{style_block}\n"
                        "Output ONLY the final 1-3 sentence message text with zero quotes, no Subject line, and no meta commentary."
                    ),
                },
                {"role": "user", "content": intent_desc},
            ],
        }
        try:
            raw_out, _meta = ollama_caller(ollama_endpoint, payload, timeout=6.0)
            if raw_out:
                draft_body = raw_out.strip().strip('"').strip("'")
        except Exception:
            draft_body = ""

    final_body = style_profile.strip_ai_slop(draft_body or fallback_body) or fallback_body
    return {
        "channel": channel,
        "counterparty": cp,
        "counterparty_name": cp_name,
        "counterparty_email": cp_email,
        "subject": subject,
        "body": final_body,
        "commitment_id": int(commitment["id"]),
    }


DEFAULT_STORE = CommitmentStore()
