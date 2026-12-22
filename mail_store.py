#!/usr/bin/env python3
"""
Read-Only Apple Mail SQLite Engine (Sprint 2 / R2).

Strictly read-only access to macOS Apple Mail's Envelope Index SQLite database:
  - Dynamically locates the highest ~/Library/Mail/V*/MailData/Envelope Index
  - Opens strictly read-only via sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
    immediately followed by PRAGMA query_only = ON;
  - Feature-detects schema columns via PRAGMA table_info to survive macOS upgrades
  - Defensively normalizes both Unix timestamps and Apple CoreData epoch timestamps (+978307200)
  - On-demand .emlx parser stripping RFC822/MIME/HTML safely to clean plain text
"""

from __future__ import annotations

import email
import email.policy
import html as html_lib
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

APPLE_EPOCH_OFFSET = 978307200  # 2001-01-01T00:00:00Z
APPLE_EPOCH_THRESHOLD = 1_000_000_000
DEFAULT_MAIL_ROOT = Path.home() / "Library" / "Mail"

_V_DIR_RE = re.compile(r"^V(\d+)$", re.IGNORECASE)
_STYLE_SCRIPT_RE = re.compile(r"<(?:script|style|head)\b[^>]*>[\s\S]*?</(?:script|style|head)>", re.IGNORECASE)
_BLOCK_TAG_RE = re.compile(r"</?(?:p|div|br|li|tr|h[1-6]|blockquote)\b[^>]*>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(r"<[^>]+>")


def find_envelope_index(mail_root: Path | str | None = None) -> tuple[Path | None, Path | None]:
    """
    Dynamically locate the highest ~/Library/Mail/V*/MailData/Envelope Index database.
    Returns (envelope_index_path, version_root_dir), or (None, None) if not found.
    Raises PermissionError if macOS Full Disk Access blocks directory enumeration.
    """
    root = Path(mail_root).expanduser() if mail_root is not None else DEFAULT_MAIL_ROOT
    if not root.exists():
        return None, None

    # Allow passing a version dir (e.g. .../V10) directly
    direct_env = root / "MailData" / "Envelope Index"
    if direct_env.is_file():
        return direct_env, root

    version_candidates: list[tuple[int, Path, Path]] = []
    for entry in os.listdir(root):
        m = _V_DIR_RE.match(entry)
        if not m:
            continue
        ver_num = int(m.group(1))
        ver_dir = root / entry
        env_path = ver_dir / "MailData" / "Envelope Index"
        if env_path.is_file():
            version_candidates.append((ver_num, env_path, ver_dir))

    if not version_candidates:
        return None, None

    version_candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_env, best_ver_dir = version_candidates[0]
    return best_env, best_ver_dir


def open_envelope_readonly(db_path: Path | str, timeout: float = 2.0) -> sqlite3.Connection:
    """
    Open Apple Mail's Envelope Index strictly read-only.
    NEVER opens read-write and immediately enforces PRAGMA query_only = ON.
    """
    resolved = Path(db_path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Envelope Index not found: {resolved}")

    # Verify read permission before handing off to SQLite URI loader
    with open(resolved, "rb") as fh:
        fh.read(16)

    uri = f"file:{resolved}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=float(timeout))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON;")
    except Exception:
        conn.close()
        raise
    return conn


def normalize_mail_timestamp(raw_ts: Any) -> float | None:
    """
    Defensively normalize Apple Mail timestamps into Unix epoch seconds.
    Adds Apple's 978307200 CoreData epoch offset ONLY when raw_ts < 1_000_000_000.
    """
    if raw_ts is None:
        return None
    try:
        val = float(raw_ts)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    # Guard against millisecond/nanosecond epoch values
    if val > 10_000_000_000_000:
        val = val / 1_000_000_000.0
    elif val > 10_000_000_000:
        val = val / 1_000.0
    if val < APPLE_EPOCH_THRESHOLD:
        val += APPLE_EPOCH_OFFSET
    return val


def _format_unix_timestamp(unix_ts: float | None) -> str:
    if unix_ts is None:
        return ""
    try:
        return datetime.fromtimestamp(unix_ts).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def _inspect_schema(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """Feature-detect existing tables and columns via PRAGMA table_info."""
    tables_rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    table_names = {str(r[0]) for r in tables_rows}
    schema: dict[str, set[str]] = {}
    for tbl in ("messages", "subjects", "addresses", "mailboxes", "summaries"):
        if tbl in table_names:
            cols = conn.execute(f"PRAGMA table_info({tbl})").fetchall()
            schema[tbl] = {str(c["name"]).lower() for c in cols}
    return schema


def _format_sender(comment: Any, address: Any) -> str:
    c = str(comment or "").strip()
    a = str(address or "").strip()
    if c and a and c.lower() != a.lower():
        return f"{c} <{a}>"
    return a or c or "Unknown Sender"


def _html_to_plain_text(html_content: str) -> str:
    text = _STYLE_SCRIPT_RE.sub(" ", html_content or "")
    text = _BLOCK_TAG_RE.sub("\n", text)
    text = _ANY_TAG_RE.sub(" ", text)
    text = html_lib.unescape(text)
    lines = [re.sub(r"[ \t\r]+", " ", ln).strip() for ln in text.splitlines()]
    cleaned = "\n".join(ln for ln in lines if ln)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _extract_mime_plain_text(rfc822_bytes: bytes) -> str:
    msg = email.message_from_bytes(rfc822_bytes, policy=email.policy.default)
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            disp = str(part.get_content_disposition() or "").lower()
            if disp == "attachment":
                continue
            ctype = str(part.get_content_type() or "").lower()
            try:
                content = part.get_content()
            except Exception:
                payload = part.get_payload(decode=True)
                if payload is None:
                    continue
                charset = part.get_content_charset() or "utf-8"
                content = payload.decode(charset, errors="replace")
            if not isinstance(content, str):
                continue
            if ctype == "text/plain":
                plain_parts.append(content)
            elif ctype == "text/html":
                html_parts.append(content)
    else:
        ctype = str(msg.get_content_type() or "text/plain").lower()
        try:
            content = msg.get_content()
        except Exception:
            payload = msg.get_payload(decode=True)
            charset = msg.get_content_charset() or "utf-8"
            content = payload.decode(charset, errors="replace") if payload else ""
        if isinstance(content, str):
            if ctype == "text/html":
                html_parts.append(content)
            else:
                plain_parts.append(content)

    if plain_parts:
        raw_plain = "\n\n".join(p.strip() for p in plain_parts if p and p.strip())
        lines = [re.sub(r"[ \t\r]+", " ", ln).strip() for ln in raw_plain.splitlines()]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(ln for ln in lines if ln)).strip()

    if html_parts:
        return _html_to_plain_text("\n".join(html_parts))

    return ""


def parse_emlx_bytes(raw_bytes: bytes, max_chars: int = 2500) -> str:
    """Parse raw .emlx bytes (Apple length-prefixed RFC822 + trailing plist) into clean plain text."""
    if not raw_bytes:
        return ""

    rfc822 = raw_bytes
    nl_idx = raw_bytes.find(b"\n")
    if 0 < nl_idx <= 24:
        first_line = raw_bytes[:nl_idx].strip()
        if first_line.isdigit():
            byte_len = int(first_line)
            start = nl_idx + 1
            if byte_len > 0 and start + byte_len <= len(raw_bytes):
                rfc822 = raw_bytes[start : start + byte_len]
            else:
                rfc822 = raw_bytes[start:]

    # Guard against trailing Apple plist footer if length header was absent/corrupt
    plist_marker = rfc822.find(b"<?xml")
    if plist_marker > 0 and b"<plist" in rfc822[plist_marker : plist_marker + 200]:
        rfc822 = rfc822[:plist_marker]

    text = _extract_mime_plain_text(rfc822)
    text = re.sub(r"\s+", " ", text).strip()
    if max_chars > 0 and len(text) > max_chars:
        text = text[:max_chars].rstrip() + "…"
    return text


def _find_emlx_file(rowid: int, search_root: Path) -> Path | None:
    """Locate <rowid>.emlx or <rowid>.partial.emlx under Apple Mail's version directory."""
    targets = {f"{int(rowid)}.emlx", f"{int(rowid)}.partial.emlx"}
    try:
        for dirpath, dirnames, filenames in os.walk(search_root):
            # Skip non-message directories for speed
            dirnames[:] = [
                d for d in dirnames
                if d not in ("MailData", "Attachments", "PersistenceInfo.plist")
                and not d.startswith(".")
            ]
            for fn in filenames:
                if fn in targets:
                    return Path(dirpath) / fn
    except (PermissionError, OSError):
        return None
    return None


def read_emlx_body(
    rowid: int | str,
    mail_root: Path | str | None = None,
    max_chars: int = 2500,
) -> str:
    """
    Locate and parse ONLY the targeted .emlx file on demand for a given Envelope Index ROWID,
    stripping MIME/HTML safely to clean plain text. Never modifies any file.
    """
    try:
        rid = int(rowid)
    except (TypeError, ValueError):
        return ""
    if rid <= 0:
        return ""

    search_root: Path | None = None
    if mail_root is not None:
        candidate = Path(mail_root).expanduser()
        if candidate.is_dir():
            # If caller passed ~/Library/Mail, narrow to highest V* when available
            try:
                _, ver_dir = find_envelope_index(candidate)
                search_root = ver_dir or candidate
            except PermissionError:
                return ""
    else:
        try:
            _, ver_dir = find_envelope_index(None)
            search_root = ver_dir
        except PermissionError:
            return ""

    if search_root is None or not search_root.is_dir():
        return ""

    emlx_path = _find_emlx_file(rid, search_root)
    if emlx_path is None:
        return ""

    try:
        raw_bytes = emlx_path.read_bytes()
    except (PermissionError, OSError):
        return ""
    return parse_emlx_bytes(raw_bytes, max_chars=max_chars)


def _resolve_db_and_root(
    mail_root: Path | str | None = None,
    db_path: Path | str | None = None,
) -> tuple[Path | None, Path | None]:
    if db_path is not None:
        p = Path(db_path).expanduser()
        if not p.is_file():
            return None, None
        root = Path(mail_root).expanduser() if mail_root is not None else p.parent.parent
        return p, root
    return find_envelope_index(mail_root)


def _build_base_select(schema: dict[str, set[str]]) -> tuple[str, list[str], dict[str, Any]]:
    """
    Build a schema-adaptive SELECT + JOIN clause for messages, subjects, addresses,
    mailboxes, and optional summaries based on PRAGMA table_info detection.
    """
    msg_cols = schema.get("messages", set())
    subj_cols = schema.get("subjects", set())
    addr_cols = schema.get("addresses", set())
    mb_cols = schema.get("mailboxes", set())
    sum_cols = schema.get("summaries", set())

    date_col = "date_received" if "date_received" in msg_cols else ("date_sent" if "date_sent" in msg_cols else "")
    has_subjects = bool(subj_cols and "subject" in subj_cols and "subject" in msg_cols)
    has_addresses = bool(addr_cols and ("address" in addr_cols or "comment" in addr_cols) and "sender" in msg_cols)
    has_mailboxes = bool(mb_cols and "url" in mb_cols and "mailbox" in msg_cols)
    has_summaries = bool(sum_cols and "summary" in sum_cols and "summary" in msg_cols)
    has_deleted = "deleted" in msg_cols
    has_read = "read" in msg_cols
    has_flags = "flags" in msg_cols

    select_fields = [
        "m.ROWID AS rowid",
        f"m.{date_col} AS raw_date" if date_col else "NULL AS raw_date",
        "m.read AS is_read" if has_read else ("(m.flags & 1) AS is_read" if has_flags else "0 AS is_read"),
        "s.subject AS subject_text" if has_subjects else "'' AS subject_text",
        "a.address AS sender_address" if (has_addresses and "address" in addr_cols) else "'' AS sender_address",
        "a.comment AS sender_comment" if (has_addresses and "comment" in addr_cols) else "'' AS sender_comment",
        "mb.url AS mailbox_url" if has_mailboxes else "'' AS mailbox_url",
        "sm.summary AS summary_text" if has_summaries else "'' AS summary_text",
    ]

    joins = ["FROM messages m"]
    if has_subjects:
        joins.append("LEFT JOIN subjects s ON m.subject = s.ROWID")
    if has_addresses:
        joins.append("LEFT JOIN addresses a ON m.sender = a.ROWID")
    if has_mailboxes:
        joins.append("LEFT JOIN mailboxes mb ON m.mailbox = mb.ROWID")
    if has_summaries:
        joins.append("LEFT JOIN summaries sm ON m.summary = sm.ROWID")

    sql = "SELECT " + ", ".join(select_fields) + " " + " ".join(joins)
    meta = {
        "date_col": date_col,
        "has_subjects": has_subjects,
        "has_addresses": has_addresses,
        "has_mailboxes": has_mailboxes,
        "has_summaries": has_summaries,
        "has_deleted": has_deleted,
    }
    return sql, joins, meta


def _row_to_email_dict(row: sqlite3.Row, version_root: Path | None, load_emlx_if_empty: bool = False) -> dict[str, Any]:
    rowid = int(row["rowid"])
    norm_ts = normalize_mail_timestamp(row["raw_date"])
    subject = str(row["subject_text"] or "").strip() or "(No Subject)"
    sender = _format_sender(row["sender_comment"], row["sender_address"])
    read_flag = bool(row["is_read"])
    body = re.sub(r"\s+", " ", str(row["summary_text"] or "")).strip()
    if not body and load_emlx_if_empty and version_root is not None:
        body = read_emlx_body(rowid, version_root, max_chars=700)
    date_str = _format_unix_timestamp(norm_ts)
    return {
        "rowid": rowid,
        "subject": subject,
        "sender": sender,
        "date_received": date_str,
        "date": date_str,
        "timestamp": norm_ts or 0.0,
        "is_read": read_flag,
        "read": read_flag,
        "content": body,
        "body": body,
        "mailbox_url": str(row["mailbox_url"] or ""),
        "mail_root": str(version_root) if version_root is not None else "",
        "source": "sqlite",
    }


def fetch_recent_emails_sqlite(
    hours: int = 24,
    limit: int = 50,
    mail_root: Path | str | None = None,
    db_path: Path | str | None = None,
    now_unix: float | None = None,
) -> dict[str, Any]:
    """
    Fetch recent Inbox emails from Apple Mail's Envelope Index strictly read-only.
    Returns a dict compatible with server.fetch_recent_emails_applescript(), plus
    'fallback_needed': True whenever FDA is denied, DB is missing/locked, or schema fails.
    """
    safe_hours = max(1, min(int(hours or 24), 168))
    safe_limit = max(1, min(int(limit or 50), 250))

    try:
        resolved_db, version_root = _resolve_db_and_root(mail_root=mail_root, db_path=db_path)
        if resolved_db is None:
            return {
                "ok": False,
                "fallback_needed": True,
                "inbox_empty": False,
                "hours": safe_hours,
                "emails": [],
                "source": "sqlite",
                "error": "Apple Mail Envelope Index not found on disk.",
            }
        conn = open_envelope_readonly(resolved_db, timeout=2.0)
    except PermissionError as exc:
        return {
            "ok": False,
            "fallback_needed": True,
            "inbox_empty": False,
            "hours": safe_hours,
            "emails": [],
            "source": "sqlite",
            "error": f"Full Disk Access denied for Envelope Index: {exc}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "fallback_needed": True,
            "inbox_empty": False,
            "hours": safe_hours,
            "emails": [],
            "source": "sqlite",
            "error": f"SQLite Mail store unavailable: {exc}",
        }

    try:
        schema = _inspect_schema(conn)
        if "messages" not in schema:
            return {
                "ok": False,
                "fallback_needed": True,
                "inbox_empty": False,
                "hours": safe_hours,
                "emails": [],
                "source": "sqlite",
                "error": "Envelope Index missing expected 'messages' table.",
            }

        base_sql, _, meta = _build_base_select(schema)
        where_clauses: list[str] = []
        params: list[Any] = []

        if meta["has_deleted"]:
            where_clauses.append("COALESCE(m.deleted, 0) = 0")
        if meta["has_mailboxes"]:
            where_clauses.append("(LOWER(mb.url) LIKE '%/inbox' OR LOWER(mb.url) LIKE '%/inbox/')")

        # Check if inbox has ANY non-deleted messages at all
        inbox_where = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
        count_sql = "SELECT COUNT(*) FROM messages m"
        if meta["has_mailboxes"]:
            count_sql += " LEFT JOIN mailboxes mb ON m.mailbox = mb.ROWID"
        total_inbox = int(conn.execute(count_sql + inbox_where).fetchone()[0])
        if total_inbox == 0:
            return {
                "ok": True,
                "fallback_needed": False,
                "inbox_empty": True,
                "hours": safe_hours,
                "emails": [],
                "source": "sqlite",
                "error": "",
            }

        current_ts = float(now_unix) if now_unix is not None else time.time()
        unix_cutoff = current_ts - (safe_hours * 3600.0)
        apple_cutoff = unix_cutoff - APPLE_EPOCH_OFFSET

        date_col = meta["date_col"]
        if date_col:
            where_clauses.append(
                f"(m.{date_col} >= ? OR (m.{date_col} < {APPLE_EPOCH_THRESHOLD} AND m.{date_col} >= ?))"
            )
            params.extend([unix_cutoff, apple_cutoff])

        where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
        order_sql = f" ORDER BY m.{date_col} DESC" if date_col else " ORDER BY m.ROWID DESC"
        query_sql = f"{base_sql}{where_sql}{order_sql} LIMIT ?"
        params.append(safe_limit * 2)

        rows = conn.execute(query_sql, params).fetchall()
        emails: list[dict[str, Any]] = []
        for row in rows:
            item = _row_to_email_dict(row, version_root, load_emlx_if_empty=False)
            if item["timestamp"] >= unix_cutoff or not date_col:
                emails.append(item)

        emails.sort(key=lambda e: float(e.get("timestamp") or 0.0), reverse=True)
        emails = emails[:safe_limit]

        # On-demand .emlx snippets only for top 6 recent emails that lacked a SQLite summary
        emlx_reads = 0
        for item in emails:
            if not item["body"] and emlx_reads < 6 and version_root is not None:
                snippet = read_emlx_body(item["rowid"], version_root, max_chars=700)
                if snippet:
                    item["body"] = snippet
                    item["content"] = snippet
                emlx_reads += 1

        return {
            "ok": True,
            "fallback_needed": False,
            "inbox_empty": False,
            "hours": safe_hours,
            "emails": emails,
            "source": "sqlite",
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "fallback_needed": True,
            "inbox_empty": False,
            "hours": safe_hours,
            "emails": [],
            "source": "sqlite",
            "error": f"SQLite Mail query failed: {exc}",
        }
    finally:
        conn.close()


def search_emails_sqlite(
    variants: list[str],
    tokens: list[str] | None = None,
    limit: int = 5,
    mail_root: Path | str | None = None,
    db_path: Path | str | None = None,
    inbox_only: bool = True,
) -> dict[str, Any]:
    """
    Search Apple Mail's Envelope Index strictly read-only using expanded phrase variants
    (e.g. ['Code Astra', 'CodeAstra', 'Code-Astra']) and optional all-token AND matching
    (e.g. ['code', 'astra']) across subject and sender fields.
    """
    clean_variants = [str(v).strip() for v in (variants or []) if str(v).strip()]
    clean_tokens = [str(t).strip().lower() for t in (tokens or []) if str(t).strip()]
    safe_limit = max(1, min(int(limit or 5), 50))
    primary_term = clean_variants[0] if clean_variants else " ".join(clean_tokens)

    if not clean_variants and not clean_tokens:
        return {
            "ok": False,
            "fallback_needed": False,
            "inbox_empty": False,
            "search_term": "",
            "emails": [],
            "source": "sqlite",
            "error": "No search term provided.",
        }

    try:
        resolved_db, version_root = _resolve_db_and_root(mail_root=mail_root, db_path=db_path)
        if resolved_db is None:
            return {
                "ok": False,
                "fallback_needed": True,
                "inbox_empty": False,
                "search_term": primary_term,
                "emails": [],
                "source": "sqlite",
                "error": "Apple Mail Envelope Index not found on disk.",
            }
        conn = open_envelope_readonly(resolved_db, timeout=2.0)
    except PermissionError as exc:
        return {
            "ok": False,
            "fallback_needed": True,
            "inbox_empty": False,
            "search_term": primary_term,
            "emails": [],
            "source": "sqlite",
            "error": f"Full Disk Access denied for Envelope Index: {exc}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "fallback_needed": True,
            "inbox_empty": False,
            "search_term": primary_term,
            "emails": [],
            "source": "sqlite",
            "error": f"SQLite Mail store unavailable: {exc}",
        }

    try:
        schema = _inspect_schema(conn)
        if "messages" not in schema:
            return {
                "ok": False,
                "fallback_needed": True,
                "inbox_empty": False,
                "search_term": primary_term,
                "emails": [],
                "source": "sqlite",
                "error": "Envelope Index missing expected 'messages' table.",
            }

        base_sql, _, meta = _build_base_select(schema)
        where_clauses: list[str] = []
        params: list[Any] = []

        if meta["has_deleted"]:
            where_clauses.append("COALESCE(m.deleted, 0) = 0")
        if meta["has_mailboxes"]:
            if inbox_only:
                where_clauses.append("(LOWER(mb.url) LIKE '%/inbox' OR LOWER(mb.url) LIKE '%/inbox/')")
            else:
                where_clauses.append(
                    "LOWER(mb.url) NOT LIKE '%/trash%' AND LOWER(mb.url) NOT LIKE '%/junk%' AND LOWER(mb.url) NOT LIKE '%/spam%'"
                )

        # Build combined searchable expression across subject + sender comment + sender address
        expr_parts: list[str] = []
        if meta["has_subjects"]:
            expr_parts.append("COALESCE(s.subject, '')")
        addr_cols = schema.get("addresses", set())
        if meta["has_addresses"]:
            if "comment" in addr_cols:
                expr_parts.append("COALESCE(a.comment, '')")
            if "address" in addr_cols:
                expr_parts.append("COALESCE(a.address, '')")

        if not expr_parts:
            return {
                "ok": False,
                "fallback_needed": True,
                "inbox_empty": False,
                "search_term": primary_term,
                "emails": [],
                "source": "sqlite",
                "error": "Envelope Index missing searchable subject/sender columns.",
            }

        combined_expr = "LOWER(" + " || ' ' || ".join(expr_parts) + ")"
        match_branches: list[str] = []

        for variant in clean_variants:
            match_branches.append(f"{combined_expr} LIKE ?")
            params.append(f"%{variant.lower()}%")

        if len(clean_tokens) >= 2:
            tok_parts = [f"{combined_expr} LIKE ?" for _ in clean_tokens]
            match_branches.append("(" + " AND ".join(tok_parts) + ")")
            params.extend(f"%{tok}%" for tok in clean_tokens)

        where_clauses.append("(" + " OR ".join(match_branches) + ")")
        where_sql = " WHERE " + " AND ".join(where_clauses)
        date_col = meta["date_col"]
        order_sql = f" ORDER BY m.{date_col} DESC" if date_col else " ORDER BY m.ROWID DESC"
        query_sql = f"{base_sql}{where_sql}{order_sql} LIMIT ?"
        params.append(safe_limit * 2)

        rows = conn.execute(query_sql, params).fetchall()
        emails = [_row_to_email_dict(r, version_root, load_emlx_if_empty=True) for r in rows]
        emails.sort(key=lambda e: float(e.get("timestamp") or 0.0), reverse=True)
        emails = emails[:safe_limit]

        return {
            "ok": True,
            "fallback_needed": False,
            "inbox_empty": False,
            "search_term": primary_term,
            "emails": emails,
            "source": "sqlite",
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "fallback_needed": True,
            "inbox_empty": False,
            "search_term": primary_term,
            "emails": [],
            "source": "sqlite",
            "error": f"SQLite Mail search failed: {exc}",
        }
    finally:
        conn.close()


def fetch_sent_emails_sqlite(
    limit: int = 40,
    mail_root: Path | str | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """
    Fetch recent messages from Sent mailboxes strictly read-only for voice-matched
    style profile extraction (style_profile.py).
    """
    safe_limit = max(1, min(int(limit or 40), 100))
    try:
        resolved_db, version_root = _resolve_db_and_root(mail_root=mail_root, db_path=db_path)
        if resolved_db is None:
            return {"ok": False, "fallback_needed": True, "emails": [], "source": "sqlite", "error": "Envelope Index not found."}
        conn = open_envelope_readonly(resolved_db, timeout=2.0)
    except Exception as exc:
        return {"ok": False, "fallback_needed": True, "emails": [], "source": "sqlite", "error": str(exc)}

    try:
        schema = _inspect_schema(conn)
        if "messages" not in schema or "mailboxes" not in schema:
            return {"ok": False, "fallback_needed": True, "emails": [], "source": "sqlite", "error": "Missing messages/mailboxes tables."}

        base_sql, _, meta = _build_base_select(schema)
        where_clauses = [
            "(LOWER(mb.url) LIKE '%/sent%' OR LOWER(mb.url) LIKE '%sent%20mail%' OR LOWER(mb.url) LIKE '%sent%20messages%')",
            "LOWER(mb.url) NOT LIKE '%/trash%'",
            "LOWER(mb.url) NOT LIKE '%/junk%'",
        ]
        if meta["has_deleted"]:
            where_clauses.append("COALESCE(m.deleted, 0) = 0")

        date_col = meta["date_col"]
        order_sql = f" ORDER BY m.{date_col} DESC" if date_col else " ORDER BY m.ROWID DESC"
        query_sql = f"{base_sql} WHERE {' AND '.join(where_clauses)}{order_sql} LIMIT ?"
        rows = conn.execute(query_sql, [safe_limit]).fetchall()
        emails = [_row_to_email_dict(r, version_root, load_emlx_if_empty=True) for r in rows]
        emails.sort(key=lambda e: float(e.get("timestamp") or 0.0), reverse=True)
        return {
            "ok": True,
            "fallback_needed": False,
            "emails": emails[:safe_limit],
            "source": "sqlite",
            "error": "",
        }
    except Exception as exc:
        return {"ok": False, "fallback_needed": True, "emails": [], "source": "sqlite", "error": str(exc)}
    finally:
        conn.close()
