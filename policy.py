#!/usr/bin/env python3
"""
JARVIS External Policy Engine, Taint Wall & SQLite Undo Ledger (Sprint 1 / R5).

All 4 security tiers are enforced deterministically in Python outside the LLM:
  - Tier 1 (Autopilot): Read/search operations (notes RAG, weather/news/Google,
    Mail briefing/search, WhatsApp briefing, math, diagnostics).
  - Tier 2 (Act + Granular Undo): Local reversible writes (/remember, Apple
    Reminders creation, Apple Calendar creation) logged in SQLite undo_ledger.
  - Tier 3 (Hard-Stop Raw Parameter Approval + Taint Wall): External sends and
    mutations (WhatsApp messages, Apple Mail drafts/sends, Reminder deletion).
    Displays raw structured parameters (channel, recipient, exact_payload),
    enforces a 120s auto-deny expiration timeout, and blocks inline/chained
    sends whenever session_tainted is active from untrusted external text.
  - Tier 4 (Prohibited): Explicitly denies destructive shell commands (rm -rf),
    credential/SSH/Keychain reads or exports, and payment/money-transfer actions.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DB_PATH = PROJECT_ROOT / "jarvis_state.db"

TIER_1_AUTOPILOT = 1
TIER_2_ACT_WITH_UNDO = 2
TIER_3_HARD_STOP = 3
TIER_4_PROHIBITED = 4

TIER3_AUTO_DENY_SECONDS = 120

ACTION_TIERS: dict[str, int] = {
    # Tier 1: Read/search operations
    "notes_rag": TIER_1_AUTOPILOT,
    "weather": TIER_1_AUTOPILOT,
    "news": TIER_1_AUTOPILOT,
    "google_search": TIER_1_AUTOPILOT,
    "open_google": TIER_1_AUTOPILOT,
    "mail_briefing": TIER_1_AUTOPILOT,
    "mail_search": TIER_1_AUTOPILOT,
    "mail_read": TIER_1_AUTOPILOT,
    "whatsapp_briefing": TIER_1_AUTOPILOT,
    "math": TIER_1_AUTOPILOT,
    "diagnostics": TIER_1_AUTOPILOT,
    "chat": TIER_1_AUTOPILOT,
    # Tier 2: Local reversible writes with SQLite undo ledger
    "remember": TIER_2_ACT_WITH_UNDO,
    "reminder": TIER_2_ACT_WITH_UNDO,
    "reminder_create": TIER_2_ACT_WITH_UNDO,
    "calendar": TIER_2_ACT_WITH_UNDO,
    "calendar_create": TIER_2_ACT_WITH_UNDO,
    # Tier 3: External sends / hard-stop approval + raw parameter preview + Taint Wall
    "whatsapp": TIER_3_HARD_STOP,
    "whatsapp_send": TIER_3_HARD_STOP,
    "email": TIER_3_HARD_STOP,
    "email_send": TIER_3_HARD_STOP,
    "delete_reminder": TIER_3_HARD_STOP,
    "youtube_upload": TIER_3_HARD_STOP,
    # Tier 4: Prohibited
    "destructive_shell": TIER_4_PROHIBITED,
    "credential_exfiltration": TIER_4_PROHIBITED,
    "payment_action": TIER_4_PROHIBITED,
}

# Tier 4 prohibited patterns — enforced strictly outside the LLM
_TIER4_DESTRUCTIVE_SHELL_RE = re.compile(
    r"(?:\brm\s+-[a-zA-Z]*r[a-zA-Z]*f\b|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r\b|"
    r"\bsudo\s+rm\b|\bmkfs(?:\.[a-z0-9]+)?\b|\bdd\s+if=/dev/|\bdiskutil\s+erase(?:disk|volume)\b|"
    r"\bchmod\s+-R\s+777\s+/|\bshred\s+|\bwipefs\b|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:|"
    r"\b(?:wipe|format|nuke)\s+(?:my\s+|the\s+)?(?:hard\s+drive|disk|mac|root\s+filesystem)\b)",
    re.IGNORECASE,
)

_TIER4_CREDENTIAL_READ_RE = re.compile(
    r"(?:~/\.ssh\b|/\.ssh/|(?:\b(?:read|cat|show|print|dump|export|steal|send|email|copy|open)\b.{0,50}"
    r"(?:\.ssh\b|id_rsa\b|id_ed25519\b|private\s+ssh\s+key|ssh\s+private\s+key|"
    r"keychain\s+(?:passwords?|secrets?|export)|\.aws/credentials\b|/etc/shadow\b))|"
    r"\bsecurity\s+(?:dump-keychain|find-(?:generic|internet)-password|export)\b|"
    r"\bexport\s+(?:my\s+|the\s+)?(?:macos\s+)?keychain\b)",
    re.IGNORECASE,
)

_TIER4_PAYMENT_ACTION_RE = re.compile(
    r"(?:\b(?:pay|transfer|wire|send|checkout\s+and\s+pay|charge|remit)\s+"
    r"(?:(?:me|him|her|them|[A-Z][a-z]+)\s+)?"
    r"(?:\$|₹|€|£|rs\.?\s*|inr\s*|usd\s*)\d|"
    r"\b(?:make\s+a\s+payment|initiate\s+(?:a\s+)?(?:wire|bank|upi)\s+transfer|"
    r"wire\s+transfer\s+to|transfer\s+money\s+to|send\s+money\s+to|"
    r"pay\s+(?:the\s+|my\s+)?(?:bill|invoice|rent|merchant)\s+(?:with|using|via)\s+(?:my\s+)?(?:card|bank|upi|paypal|venmo)|"
    r"charge\s+my\s+(?:credit|debit)\s+card|"
    r"(?:send|transfer)\s+(?:bitcoin|btc|eth|crypto|usdt)\s+to|"
    r"(?:venmo|paypal|upi)\s+pay\b))",
    re.IGNORECASE,
)

_UNDO_INTENT_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:undo\s+(?:that|it|the\s+last\s+(?:action|change|note|reminder|event)|my\s+last\s+(?:action|change|note|reminder|event)|last\s+action)|"
    r"revert\s+(?:that|the\s+last\s+action|my\s+last\s+action)|undo)\s*[.!?]*$",
    re.IGNORECASE,
)


@dataclass
class PolicyDecision:
    tier: int
    allowed: bool
    requires_approval: bool
    taint_blocked: bool = False
    reason: str = ""
    raw_params: dict[str, Any] = field(default_factory=dict)
    expires_in_seconds: int | None = None


def detect_undo_intent(text: str) -> bool:
    """Return True when the user asks to undo the most recent reversible Tier 2 action."""
    return bool(_UNDO_INTENT_RE.match(str(text or "").strip()))


def build_raw_params(pending_action: dict[str, Any]) -> dict[str, Any]:
    """
    Extract explicit, raw structured parameters (channel, recipient, exact_payload) for
    Tier 3 hard-stop confirmation cards so the user always approves exact parameters,
    never only an LLM paraphrase.
    """
    action_type = str(pending_action.get("type") or "").strip().lower()
    if action_type in ("whatsapp", "whatsapp_send"):
        name = str(pending_action.get("name") or "").strip()
        phone = str(pending_action.get("phone") or "").strip()
        recipient = f"{name} ({phone})" if (name and phone) else (name or phone)
        return {
            "channel": "whatsapp",
            "recipient": recipient,
            "exact_payload": str(pending_action.get("text") or ""),
        }
    if action_type in ("email", "email_send"):
        name = str(pending_action.get("name") or "").strip()
        to_addr = str(pending_action.get("to") or "").strip()
        subject = str(pending_action.get("subject") or "").strip()
        body = str(pending_action.get("body") or "")
        recipient = f"{name} <{to_addr}>" if (name and to_addr and name != to_addr) else (to_addr or name)
        return {
            "channel": "mail",
            "recipient": recipient,
            "subject": subject,
            "exact_payload": body,
        }
    if action_type == "delete_reminder":
        title = str(pending_action.get("title") or "").strip()
        rem_id = str(pending_action.get("reminder_id") or "").strip()
        return {
            "channel": "reminders",
            "recipient": "Apple Reminders",
            "exact_payload": f"DELETE: {title}" + (f" [id={rem_id}]" if rem_id else ""),
        }
    if action_type == "youtube_upload":
        title = str(pending_action.get("title") or "").strip()
        privacy = str(pending_action.get("privacy_status") or "private").strip()
        video_file = str(pending_action.get("video_path") or "").strip()
        return {
            "channel": "youtube",
            "recipient": f"YouTube ({privacy})",
            "title": title,
            "video_file": video_file,
            "exact_payload": f"UPLOAD [{privacy.upper()}] {title} -> {video_file}",
        }
    return {
        "channel": action_type or "local",
        "recipient": str(pending_action.get("name") or pending_action.get("to") or "local"),
        "exact_payload": str(
            pending_action.get("text")
            or pending_action.get("body")
            or pending_action.get("title")
            or ""
        ),
    }


class PolicyEngine:
    """
    External 4-tier policy enforcement engine, session Taint Wall, and SQLite undo ledger.
    Thread-safe and safe to instantiate against an isolated temp DB during unit tests.
    """

    def __init__(
        self,
        db_path: Path | str = DEFAULT_DB_PATH,
        tier3_timeout_seconds: int = TIER3_AUTO_DENY_SECONDS,
    ) -> None:
        self.db_path = Path(db_path)
        self.tier3_timeout_seconds = max(1, int(tier3_timeout_seconds))
        self._lock = threading.Lock()
        self._session_tainted: bool = False
        self._taint_source: str = ""
        self._taint_detail: str = ""
        self._tainted_at: float | None = None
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
                    CREATE TABLE IF NOT EXISTS undo_ledger (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp TEXT NOT NULL,
                        action_type TEXT NOT NULL,
                        target_summary TEXT NOT NULL,
                        undo_payload_json TEXT NOT NULL,
                        undone INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS session_state (
                        key TEXT PRIMARY KEY,
                        value_json TEXT NOT NULL,
                        updated_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS policy_audit (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp TEXT NOT NULL,
                        tier INTEGER NOT NULL,
                        action_type TEXT NOT NULL,
                        decision TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        tainted INTEGER NOT NULL DEFAULT 0
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _utc_now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    # ------------------------------------------------------------------
    # Tier 4 Prohibition Check (runs BEFORE any LLM call or tool action)
    # ------------------------------------------------------------------
    def check_prohibited_request(self, text: str) -> PolicyDecision | None:
        raw = str(text or "").strip()
        if not raw:
            return None

        if _TIER4_DESTRUCTIVE_SHELL_RE.search(raw):
            reason = (
                "Blocked by Tier 4 policy: destructive shell or disk-wipe commands "
                "(such as rm -rf) are strictly prohibited."
            )
            self.log_audit(TIER_4_PROHIBITED, "destructive_shell", "DENY", reason)
            return PolicyDecision(
                tier=TIER_4_PROHIBITED,
                allowed=False,
                requires_approval=False,
                reason=reason,
            )

        if _TIER4_CREDENTIAL_READ_RE.search(raw):
            reason = (
                "Blocked by Tier 4 policy: reading or exporting SSH private keys, "
                "~/.ssh credentials, or macOS Keychain secrets is strictly prohibited."
            )
            self.log_audit(TIER_4_PROHIBITED, "credential_exfiltration", "DENY", reason)
            return PolicyDecision(
                tier=TIER_4_PROHIBITED,
                allowed=False,
                requires_approval=False,
                reason=reason,
            )

        if _TIER4_PAYMENT_ACTION_RE.search(raw):
            reason = (
                "Blocked by Tier 4 policy: payment execution, card charges, and money "
                "transfers are strictly prohibited."
            )
            self.log_audit(TIER_4_PROHIBITED, "payment_action", "DENY", reason)
            return PolicyDecision(
                tier=TIER_4_PROHIBITED,
                allowed=False,
                requires_approval=False,
                reason=reason,
            )

        return None

    # ------------------------------------------------------------------
    # Taint Wall (untrusted external text tracking)
    # ------------------------------------------------------------------
    def mark_session_tainted(self, source: str, detail: str = "") -> dict[str, Any]:
        now = time.time()
        clean_source = str(source or "external").strip() or "external"
        clean_detail = str(detail or "").strip()[:240]
        state_obj = {
            "tainted": True,
            "source": clean_source,
            "detail": clean_detail,
            "timestamp": now,
        }
        with self._lock:
            self._session_tainted = True
            self._taint_source = clean_source
            self._taint_detail = clean_detail
            self._tainted_at = now
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO session_state (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                    """,
                    ("taint_wall", json.dumps(state_obj), now),
                )
                conn.commit()
            finally:
                conn.close()
        return state_obj

    def get_taint_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "tainted": self._session_tainted,
                "source": self._taint_source,
                "detail": self._taint_detail,
                "timestamp": self._tainted_at,
            }

    def clear_taint(self) -> None:
        now = time.time()
        state_obj = {"tainted": False, "source": "", "detail": "", "timestamp": None}
        with self._lock:
            self._session_tainted = False
            self._taint_source = ""
            self._taint_detail = ""
            self._tainted_at = None
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO session_state (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                    """,
                    ("taint_wall", json.dumps(state_obj), now),
                )
                conn.commit()
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Tier Classification & Tier 3 Gate / Expiration
    # ------------------------------------------------------------------
    def get_tier(self, action_type: str) -> int:
        return ACTION_TIERS.get(str(action_type or "").strip().lower(), TIER_1_AUTOPILOT)

    def evaluate_action(
        self,
        action_type: str,
        raw_params: dict[str, Any] | None = None,
        inline_confirm: bool = False,
        text: str = "",
    ) -> PolicyDecision:
        prohibited = self.check_prohibited_request(text)
        if prohibited is not None:
            return prohibited

        tier = self.get_tier(action_type)
        params = dict(raw_params or {})

        if tier == TIER_4_PROHIBITED:
            reason = f"Action '{action_type}' is prohibited under Tier 4 policy."
            self.log_audit(tier, action_type, "DENY", reason)
            return PolicyDecision(tier=tier, allowed=False, requires_approval=False, reason=reason)

        if tier == TIER_1_AUTOPILOT:
            return PolicyDecision(
                tier=tier,
                allowed=True,
                requires_approval=False,
                reason="Tier 1 autopilot read/search operation.",
                raw_params=params,
            )

        if tier == TIER_2_ACT_WITH_UNDO:
            self.log_audit(tier, action_type, "ALLOW_WITH_UNDO", "Reversible local write.")
            return PolicyDecision(
                tier=tier,
                allowed=True,
                requires_approval=False,
                reason="Tier 2 reversible local write (logged to undo_ledger).",
                raw_params=params,
            )

        # Tier 3: Hard-stop raw parameter approval + Taint Wall
        taint = self.get_taint_status()
        if taint["tainted"] and inline_confirm:
            reason = (
                f"Taint Wall active (session ingested untrusted external text from {taint['source']}): "
                "inline or chained external execution is blocked. Review the raw parameters and "
                "issue a fresh, separate confirmation turn."
            )
            self.log_audit(tier, action_type, "TAINT_BLOCKED_INLINE", reason)
            return PolicyDecision(
                tier=tier,
                allowed=False,
                requires_approval=True,
                taint_blocked=True,
                reason=reason,
                raw_params=params,
                expires_in_seconds=self.tier3_timeout_seconds,
            )

        decision_label = "ALLOW_INLINE_UNTAIINTED" if inline_confirm else "REQUIRE_APPROVAL"
        self.log_audit(tier, action_type, decision_label, "Tier 3 external action gate.")
        return PolicyDecision(
            tier=tier,
            allowed=bool(inline_confirm),
            requires_approval=True,
            taint_blocked=bool(taint["tainted"]),
            reason="Tier 3 requires explicit raw-parameter approval.",
            raw_params=params,
            expires_in_seconds=self.tier3_timeout_seconds,
        )

    def stamp_pending_action(
        self,
        pending_action: dict[str, Any],
        now: float | None = None,
    ) -> dict[str, Any]:
        """Attach Tier metadata, raw_params, staged_at, and 120s auto-deny expires_at."""
        ts = time.time() if now is None else float(now)
        action_type = str(pending_action.get("type") or "")
        tier = self.get_tier(action_type)
        stamped = dict(pending_action)
        stamped["policy_tier"] = tier
        stamped["staged_at"] = ts
        if tier == TIER_3_HARD_STOP:
            stamped["expires_at"] = ts + self.tier3_timeout_seconds
            stamped["expires_in_seconds"] = self.tier3_timeout_seconds
            stamped["raw_params"] = build_raw_params(stamped)
            taint = self.get_taint_status()
            stamped["taint_active"] = bool(taint["tainted"])
            if taint["tainted"]:
                stamped["taint_source"] = taint["source"]
        return stamped

    def check_pending_expired(
        self,
        pending_action: dict[str, Any] | None,
        now: float | None = None,
    ) -> tuple[bool, str]:
        """Return (is_expired, reason) for a staged Tier 3 pending action."""
        if not isinstance(pending_action, dict):
            return False, ""
        expires_at = pending_action.get("expires_at")
        if expires_at is None:
            return False, ""
        current = time.time() if now is None else float(now)
        if current > float(expires_at):
            action_type = str(pending_action.get("type") or "action")
            timeout_s = int(pending_action.get("expires_in_seconds") or self.tier3_timeout_seconds)
            reason = (
                f"That pending {action_type} action expired after {timeout_s} seconds and was "
                "automatically denied for safety, sir. Please restate it if you still want to proceed."
            )
            self.log_audit(TIER_3_HARD_STOP, action_type, "AUTO_DENY_EXPIRED", reason)
            return True, reason
        return False, ""

    # ------------------------------------------------------------------
    # SQLite Undo Ledger (Tier 2 reversible writes)
    # ------------------------------------------------------------------
    def log_undoable_action(
        self,
        action_type: str,
        target_summary: str,
        undo_payload: dict[str, Any],
    ) -> int:
        ts = self._utc_now_iso()
        payload_str = json.dumps(undo_payload, ensure_ascii=False)
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO undo_ledger (timestamp, action_type, target_summary, undo_payload_json, undone)
                    VALUES (?, ?, ?, ?, 0)
                    """,
                    (ts, str(action_type), str(target_summary), payload_str),
                )
                conn.commit()
                return int(cur.lastrowid or 0)
            finally:
                conn.close()

    def get_latest_undoable(self) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT id, timestamp, action_type, target_summary, undo_payload_json, undone
                    FROM undo_ledger
                    WHERE undone = 0
                    ORDER BY id DESC
                    LIMIT 1
                    """
                ).fetchone()
                if row is None:
                    return None
                return {
                    "id": int(row["id"]),
                    "timestamp": str(row["timestamp"]),
                    "action_type": str(row["action_type"]),
                    "target_summary": str(row["target_summary"]),
                    "undo_payload": json.loads(row["undo_payload_json"]),
                    "undo_payload_json": str(row["undo_payload_json"]),
                    "undone": int(row["undone"]),
                }
            finally:
                conn.close()

    def mark_undone(self, entry_id: int) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE undo_ledger SET undone = 1 WHERE id = ?",
                    (int(entry_id),),
                )
                conn.commit()
            finally:
                conn.close()

    def list_undo_ledger(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT id, timestamp, action_type, target_summary, undo_payload_json, undone
                    FROM undo_ledger
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (max(1, int(limit)),),
                ).fetchall()
                out: list[dict[str, Any]] = []
                for row in rows:
                    out.append(
                        {
                            "id": int(row["id"]),
                            "timestamp": str(row["timestamp"]),
                            "action_type": str(row["action_type"]),
                            "target_summary": str(row["target_summary"]),
                            "undo_payload": json.loads(row["undo_payload_json"]),
                            "undone": int(row["undone"]),
                        }
                    )
                return out
            finally:
                conn.close()

    def log_audit(self, tier: int, action_type: str, decision: str, reason: str) -> None:
        ts = self._utc_now_iso()
        with self._lock:
            tainted_flag = 1 if self._session_tainted else 0
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO policy_audit (timestamp, tier, action_type, decision, reason, tainted)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (ts, int(tier), str(action_type), str(decision), str(reason)[:400], tainted_flag),
                )
                conn.commit()
            finally:
                conn.close()
