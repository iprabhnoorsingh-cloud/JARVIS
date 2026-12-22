#!/usr/bin/env python3
"""
Bi-Temporal, Editable 3-Layer Memory Engine (Sprint 4 / R3).

Layer 1: Editable `profile.md` (strictly capped at < 800 tokens, HTTP 403 blocked).
Layer 2: SQLite `memory_facts` table in `jarvis_state.db` enforcing
         "supersede, never overwrite" (valid_from / superseded_at) + clean
         Markdown mirror at `./memory_mirror/facts.md` (zero DB lock-in).
Layer 3: Lightweight scoped prefetch (`prefetch_scoped_facts`) + contradiction
         review (`detect_memory_contradictions` / `distill_memory`) that flags
         conflicting active facts for explicit user approval rather than
         silently overwriting them.
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DB_PATH = PROJECT_ROOT / "jarvis_state.db"
DEFAULT_PROFILE_PATH = PROJECT_ROOT / "profile.md"
DEFAULT_MIRROR_PATH = PROJECT_ROOT / "memory_mirror" / "facts.md"

MAX_PROFILE_TOKENS = 800
VALID_SCOPES = ("personal", "college", "projects", "general")

_STOPWORDS = {
    "a", "about", "an", "and", "any", "are", "as", "at", "be", "been", "being",
    "but", "by", "can", "could", "did", "do", "does", "for", "from", "get",
    "give", "had", "has", "have", "hey", "how", "i", "if", "in", "into", "is",
    "it", "its", "jarvis", "just", "know", "like", "me", "my", "of", "on",
    "or", "our", "please", "remember", "should", "show", "some", "tell",
    "that", "the", "their", "them", "there", "these", "they", "this", "those",
    "to", "us", "was", "we", "were", "what", "when", "where", "which", "who",
    "why", "will", "with", "would", "you", "your",
}

_TOKEN_RE = re.compile(r"[a-z0-9]+")

_COLLEGE_SCOPE_RE = re.compile(
    r"\b(?:college|university|campus|course|class|semester|syllabus|exam|midterm|final|"
    r"lecture|professor|prof\.?|assignment|homework|lab|gpa|grade|study|textbook|quiz)\b",
    re.IGNORECASE,
)
_PROJECTS_SCOPE_RE = re.compile(
    r"\b(?:project|jarvis|hackathon|codeastra|devfolio|github|repo|code|server|api|"
    r"sqlite|python|sprint|deploy|architecture|startup|internship|app|feature|bug)\b",
    re.IGNORECASE,
)
_PERSONAL_SCOPE_RE = re.compile(
    r"\b(?:my\s+(?:mom|dad|mother|father|brother|sister|family|home|room|birthday|doctor|"
    r"favorite|favourite|allergy|diet|gym|phone|address|friend|roommate)|"
    r"prefer|prefers|allergic|vegetarian|coffee|sleep|wake\s+up)\b",
    re.IGNORECASE,
)

_CONTRADICTION_INTENT_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:(?:check|find|show|review|scan)\s+(?:my\s+)?(?:memory\s+)?(?:contradictions?|conflicts?)|"
    r"distill\s+(?:my\s+)?memory|"
    r"(?:do\s+i\s+have\s+)?any\s+memory\s+(?:contradictions?|conflicts?))\s*[.!?]*$",
    re.IGNORECASE,
)

_NEGATION_RE = re.compile(r"\b(?:not|no|never|don't|doesn't|isn't|aren't|hate|hates|dislike|dislikes|stopped|quit)\b", re.IGNORECASE)
_DATE_OR_TIME_RE = re.compile(
    r"\b(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+\d{1,2}|"
    r"\d{4}-\d{2}-\d{2}|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)


class ProfileCapExceededError(ValueError):
    """Raised when profile.md content exceeds the <800-token budget."""


def estimate_tokens(text: str) -> int:
    """
    Conservative BPE-approximating token estimate (max of word-based 1.3x and char/4).
    Guarantees profile.md stays strictly below 800 tokens across tokenizers.
    """
    raw = str(text or "").strip()
    if not raw:
        return 0
    word_est = int(math.ceil(len(raw.split()) * 1.32))
    char_est = int(math.ceil(len(raw) / 4.0))
    return max(word_est, char_est)


def detect_memory_contradictions_intent(question: str) -> bool:
    return bool(_CONTRADICTION_INTENT_RE.match(str(question or "").strip()))


def _utc_now_iso(now_dt: datetime | None = None) -> str:
    if now_dt is None:
        return datetime.now(timezone.utc).isoformat()
    if now_dt.tzinfo is None:
        return now_dt.replace(tzinfo=timezone.utc).isoformat()
    return now_dt.astimezone(timezone.utc).isoformat()


def _normalize_key(val: str) -> str:
    return re.sub(r"\s+", " ", str(val or "").strip().lower())


def infer_scope_tag(text: str, explicit_scope: str | None = None) -> str:
    if explicit_scope and str(explicit_scope).strip().lower() in VALID_SCOPES:
        return str(explicit_scope).strip().lower()
    raw = str(text or "")
    if _COLLEGE_SCOPE_RE.search(raw):
        return "college"
    if _PROJECTS_SCOPE_RE.search(raw):
        return "projects"
    if _PERSONAL_SCOPE_RE.search(raw):
        return "personal"
    return "general"


def extract_structured_fact_from_text(
    text: str,
    title: str = "",
    scope_tag: str | None = None,
) -> dict[str, str]:
    """
    Deterministically extract (entity, attribute, fact, scope_tag) from natural
    '/remember' or 'remember that...' capture text with zero LLM latency.
    """
    cleaned = re.sub(r"^\s*(?:please\s+)?remember\s+(?:that\s+)?", "", str(text or "").strip(), flags=re.IGNORECASE).strip()
    fact = cleaned or str(title or "").strip()
    scope = infer_scope_tag(f"{title} {fact}", explicit_scope=scope_tag)

    # Pattern 1: "my <attribute> is/are <value>"
    m_my = re.match(r"^my\s+([a-zA-Z0-9 _\-]{2,45}?)\s+(?:is|are|was)\s+(.+)$", fact, re.IGNORECASE)
    if m_my:
        return {
            "entity": "user",
            "attribute": _normalize_key(m_my.group(1)),
            "fact": fact,
            "scope_tag": scope,
        }

    # Pattern 2: "I prefer / like / use / live / study <value>"
    m_i = re.match(r"^i\s+(prefer|like|love|hate|dislike|use|live\s+in|study|work\s+on|am\s+taking)\s+(.+)$", fact, re.IGNORECASE)
    if m_i:
        return {
            "entity": "user",
            "attribute": _normalize_key(m_i.group(1)),
            "fact": fact,
            "scope_tag": scope,
        }

    # Pattern 3: "<Entity>'s <attribute> is <value>"
    m_poss = re.match(r"^([A-Za-z0-9 ._\-]{2,40}?)'s\s+([a-zA-Z0-9 _\-]{2,40}?)\s+(?:is|are|was)\s+(.+)$", fact, re.IGNORECASE)
    if m_poss:
        return {
            "entity": m_poss.group(1).strip(),
            "attribute": _normalize_key(m_poss.group(2)),
            "fact": fact,
            "scope_tag": scope,
        }

    # Pattern 4: "<Entity> (is|has|uses|prefers|due|on) <value>"
    m_svo = re.match(r"^([A-Za-z0-9 ._\-]{2,40}?)\s+(is|are|uses|prefers|has|due\s+on|starts\s+on|meets\s+on)\s+(.+)$", fact, re.IGNORECASE)
    if m_svo:
        ent = m_svo.group(1).strip()
        verb = _normalize_key(m_svo.group(2))
        if ent.lower() not in ("it", "this", "that", "there"):
            return {
                "entity": ent,
                "attribute": verb if verb not in ("is", "are") else "status",
                "fact": fact,
                "scope_tag": scope,
            }

    # Fallback: use capture title or first 3 significant words as entity
    ent_fallback = str(title or "").strip()[:50]
    if not ent_fallback:
        words = [w for w in _TOKEN_RE.findall(fact) if w not in _STOPWORDS][:3]
        ent_fallback = " ".join(words) if words else "note"
    return {
        "entity": ent_fallback,
        "attribute": "note",
        "fact": fact,
        "scope_tag": scope,
    }


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".mem_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class MemoryGraph:
    """
    Thread-safe 3-layer bi-temporal memory manager:
      - Layer 1: editable profile.md (< 800 tokens)
      - Layer 2: SQLite memory_facts (supersede, never overwrite) + ./memory_mirror/facts.md
      - Layer 3: scoped prefetch + contradiction detection/distillation
    """

    def __init__(
        self,
        db_path: Path | str = DEFAULT_DB_PATH,
        profile_path: Path | str = DEFAULT_PROFILE_PATH,
        mirror_path: Path | str = DEFAULT_MIRROR_PATH,
        max_profile_tokens: int = MAX_PROFILE_TOKENS,
    ) -> None:
        self.db_path = Path(db_path)
        self.profile_path = Path(profile_path)
        self.mirror_path = Path(mirror_path)
        self.max_profile_tokens = int(max_profile_tokens)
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
                    CREATE TABLE IF NOT EXISTS memory_facts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        entity TEXT NOT NULL,
                        attribute TEXT NOT NULL,
                        fact TEXT NOT NULL,
                        scope_tag TEXT NOT NULL DEFAULT 'general',
                        source_uri TEXT NOT NULL DEFAULT '',
                        valid_from TEXT NOT NULL,
                        superseded_at TEXT,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_memory_facts_active
                        ON memory_facts(superseded_at, scope_tag);
                    CREATE INDEX IF NOT EXISTS idx_memory_facts_ent_attr
                        ON memory_facts(entity, attribute);
                    CREATE TABLE IF NOT EXISTS chat_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        role TEXT NOT NULL,
                        content TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Layer 1: Editable profile.md (< 800 tokens)
    # ------------------------------------------------------------------
    def load_profile_md(self) -> str:
        if not self.profile_path.is_file():
            return ""
        try:
            text = self.profile_path.read_text(encoding="utf-8").strip()
        except Exception:
            return ""
        if estimate_tokens(text) >= self.max_profile_tokens:
            # Trim defensively on read so prompt budget is never blown
            words = text.split()
            max_words = max(50, int((self.max_profile_tokens - 10) / 1.32))
            text = " ".join(words[:max_words]).rstrip() + "…"
        return text

    def save_profile_md(self, content: str) -> dict[str, Any]:
        cleaned = str(content or "").strip()
        toks = estimate_tokens(cleaned)
        if toks >= self.max_profile_tokens:
            raise ProfileCapExceededError(
                f"profile.md exceeds the <{self.max_profile_tokens}-token limit ({toks} estimated tokens). "
                "Please keep Layer 1 profile concise."
            )
        with self._lock:
            _atomic_write_text(self.profile_path, cleaned + ("\n" if cleaned else ""))
        return {
            "ok": True,
            "tokens": toks,
            "max_tokens": self.max_profile_tokens,
            "profile_md": cleaned,
        }

    # ------------------------------------------------------------------
    # Layer 2: Bi-Temporal memory_facts + Markdown Mirror
    # ------------------------------------------------------------------
    def upsert_fact(
        self,
        entity: str,
        attribute: str,
        fact: str,
        scope_tag: str = "general",
        source_uri: str = "",
        now_dt: datetime | None = None,
        supersede_existing: bool = True,
    ) -> dict[str, Any]:
        """
        Add or update a fact using bi-temporal 'supersede, never overwrite' semantics:
        any active row matching (entity, attribute) gets superseded_at = now() and a new
        row is inserted with valid_from = now() and superseded_at = NULL.
        """
        ent = str(entity or "").strip()
        attr = str(attribute or "").strip()
        fact_txt = str(fact or "").strip()
        if not ent or not attr or not fact_txt:
            raise ValueError("entity, attribute, and fact must all be non-empty.")
        scope = infer_scope_tag(fact_txt, explicit_scope=scope_tag)
        now_iso = _utc_now_iso(now_dt)

        superseded_ids: list[int] = []
        with self._lock:
            conn = self._connect()
            try:
                active_matches = conn.execute(
                    """
                    SELECT id, entity, attribute, fact, scope_tag, source_uri, valid_from, superseded_at, created_at
                    FROM memory_facts
                    WHERE LOWER(entity) = LOWER(?) AND LOWER(attribute) = LOWER(?) AND superseded_at IS NULL
                    ORDER BY id ASC
                    """,
                    (ent, attr),
                ).fetchall()

                # Deduplicate if exact same active fact is already stored
                for row in active_matches:
                    if _normalize_key(row["fact"]) == _normalize_key(fact_txt):
                        return {
                            "id": int(row["id"]),
                            "fact": dict(row),
                            "created": False,
                            "superseded_ids": [],
                        }

                if supersede_existing and active_matches:
                    for row in active_matches:
                        rid = int(row["id"])
                        superseded_ids.append(rid)
                        conn.execute(
                            "UPDATE memory_facts SET superseded_at = ? WHERE id = ?",
                            (now_iso, rid),
                        )

                cur = conn.execute(
                    """
                    INSERT INTO memory_facts
                        (entity, attribute, fact, scope_tag, source_uri, valid_from, superseded_at, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                    """,
                    (ent, attr, fact_txt, scope, str(source_uri or ""), now_iso, now_iso),
                )
                new_id = int(cur.lastrowid or 0)
                conn.commit()
                new_row = conn.execute("SELECT * FROM memory_facts WHERE id = ?", (new_id,)).fetchone()
            finally:
                conn.close()

        self.write_markdown_mirror()
        return {
            "id": new_id,
            "fact": dict(new_row) if new_row is not None else {},
            "created": True,
            "superseded_ids": superseded_ids,
        }

    def supersede_fact(
        self,
        fact_id: int,
        replacement_fact: str | None = None,
        scope_tag: str | None = None,
        source_uri: str = "",
        now_dt: datetime | None = None,
    ) -> dict[str, Any] | None:
        """
        Mark an active fact as superseded (superseded_at = now()) without ever deleting
        history; optionally inserts a replacement active row inheriting entity/attribute.
        """
        now_iso = _utc_now_iso(now_dt)
        new_row_dict: dict[str, Any] | None = None

        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM memory_facts WHERE id = ?", (int(fact_id),)).fetchone()
                if row is None:
                    return None
                conn.execute(
                    "UPDATE memory_facts SET superseded_at = COALESCE(superseded_at, ?) WHERE id = ?",
                    (now_iso, int(fact_id)),
                )
                repl_clean = str(replacement_fact or "").strip()
                if repl_clean:
                    new_scope = infer_scope_tag(repl_clean, explicit_scope=scope_tag or str(row["scope_tag"]))
                    cur = conn.execute(
                        """
                        INSERT INTO memory_facts
                            (entity, attribute, fact, scope_tag, source_uri, valid_from, superseded_at, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                        """,
                        (
                            str(row["entity"]),
                            str(row["attribute"]),
                            repl_clean,
                            new_scope,
                            str(source_uri or row["source_uri"] or ""),
                            now_iso,
                            now_iso,
                        ),
                    )
                    new_id = int(cur.lastrowid or 0)
                    nr = conn.execute("SELECT * FROM memory_facts WHERE id = ?", (new_id,)).fetchone()
                    new_row_dict = dict(nr) if nr is not None else None
                conn.commit()
                old_row = conn.execute("SELECT * FROM memory_facts WHERE id = ?", (int(fact_id),)).fetchone()
            finally:
                conn.close()

        self.write_markdown_mirror()
        return {
            "ok": True,
            "superseded": dict(old_row) if old_row is not None else None,
            "replacement": new_row_dict,
        }

    def undo_fact_write(
        self,
        fact_id: int,
        previously_superseded_ids: list[int] | None = None,
        now_dt: datetime | None = None,
    ) -> bool:
        """Tier 2 reversal: supersedes a newly inserted fact and restores any prior active rows."""
        now_iso = _utc_now_iso(now_dt)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE memory_facts SET superseded_at = COALESCE(superseded_at, ?) WHERE id = ?",
                    (now_iso, int(fact_id)),
                )
                for old_id in previously_superseded_ids or []:
                    conn.execute(
                        "UPDATE memory_facts SET superseded_at = NULL WHERE id = ?",
                        (int(old_id),),
                    )
                conn.commit()
            finally:
                conn.close()
        self.write_markdown_mirror()
        return True

    def list_facts(
        self,
        include_history: bool = False,
        scope_tag: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                clauses: list[str] = []
                params: list[Any] = []
                if not include_history:
                    clauses.append("superseded_at IS NULL")
                if scope_tag and scope_tag.lower() in VALID_SCOPES:
                    clauses.append("scope_tag = ?")
                    params.append(scope_tag.lower())
                where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
                params.append(max(1, min(int(limit), 1000)))
                rows = conn.execute(
                    f"""
                    SELECT id, entity, attribute, fact, scope_tag, source_uri, valid_from, superseded_at, created_at
                    FROM memory_facts
                    {where_sql}
                    ORDER BY (superseded_at IS NOT NULL) ASC, valid_from DESC, id DESC
                    LIMIT ?
                    """,
                    params,
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def write_markdown_mirror(self) -> Path:
        """Mirror all active facts (superseded_at IS NULL) to ./memory_mirror/facts.md."""
        active = self.list_facts(include_history=False, limit=1000)
        lines: list[str] = [
            "# JARVIS Active Memory Facts Mirror",
            "",
            f"*Updated: {_utc_now_iso()} | Active facts: {len(active)}*",
            "",
        ]
        by_scope: dict[str, list[dict[str, Any]]] = {s: [] for s in VALID_SCOPES}
        for row in active:
            sc = str(row.get("scope_tag") or "general").lower()
            by_scope.setdefault(sc, []).append(row)

        for scope in VALID_SCOPES:
            rows = by_scope.get(scope) or []
            if not rows:
                continue
            lines.append(f"## {scope.capitalize()}")
            lines.append("")
            for r in rows:
                vf = str(r.get("valid_from") or "")[:19]
                src = f" *(source: {r['source_uri']})*" if r.get("source_uri") else ""
                lines.append(f"- **[#{r['id']}] {r['entity']} · {r['attribute']}**: {r['fact']} *(valid_from: {vf})*{src}")
            lines.append("")

        if not active:
            lines.append("_No active facts stored yet._\n")

        with self._lock:
            _atomic_write_text(self.mirror_path, "\n".join(lines).rstrip() + "\n")
        return self.mirror_path

    # ------------------------------------------------------------------
    # Layer 3: Scoped Prefetch & Contradiction Detection / Distillation
    # ------------------------------------------------------------------
    def prefetch_scoped_facts(self, query: str, limit: int = 6) -> list[dict[str, Any]]:
        """
        Lightweight token/entity matching over active memory_facts (superseded_at IS NULL)
        to inject relevant remembered facts into /chat context.
        """
        q_raw = str(query or "").strip()
        if not q_raw:
            return []
        active = self.list_facts(include_history=False, limit=500)
        if not active:
            return []

        q_low = q_raw.lower()
        q_tokens = {t for t in _TOKEN_RE.findall(q_low) if len(t) >= 2 and t not in _STOPWORDS}
        inferred_scope = infer_scope_tag(q_raw)

        scored: list[tuple[float, dict[str, Any]]] = []
        for row in active:
            ent_low = str(row["entity"] or "").lower()
            attr_low = str(row["attribute"] or "").lower()
            fact_low = str(row["fact"] or "").lower()
            score = 0.0

            if len(ent_low) >= 3 and ent_low != "user" and ent_low in q_low:
                score += 6.0
            if len(attr_low) >= 3 and attr_low != "note" and attr_low in q_low:
                score += 4.5

            row_tokens = {
                t for t in _TOKEN_RE.findall(f"{ent_low} {attr_low} {fact_low}") if len(t) >= 2 and t not in _STOPWORDS
            }
            overlap = q_tokens & row_tokens
            score += 2.0 * len(overlap)

            if score > 0 and inferred_scope != "general" and row["scope_tag"] == inferred_scope:
                score += 1.25

            if score >= 2.0:
                scored.append((score, row))

        scored.sort(key=lambda pair: (pair[0], str(pair[1].get("valid_from") or "")), reverse=True)
        return [r for _, r in scored[: max(1, int(limit))]]

    def detect_memory_contradictions(self) -> list[dict[str, Any]]:
        """
        Detect conflicting active facts (superseded_at IS NULL) for explicit user review —
        NEVER silently overwrites conflicting facts.
        """
        active = self.list_facts(include_history=False, limit=1000)
        conflicts: list[dict[str, Any]] = []
        seen_pairs: set[tuple[int, int]] = set()

        # 1. Direct (entity, attribute) duplicate active rows with differing fact text
        by_ent_attr: dict[tuple[str, str], list[dict[str, Any]]] = {}
        by_entity: dict[str, list[dict[str, Any]]] = {}
        for row in active:
            ek = _normalize_key(row["entity"])
            ak = _normalize_key(row["attribute"])
            by_ent_attr.setdefault((ek, ak), []).append(row)
            by_entity.setdefault(ek, []).append(row)

        for (ek, ak), rows in by_ent_attr.items():
            if len(rows) >= 2:
                distinct_facts = {_normalize_key(r["fact"]) for r in rows}
                if len(distinct_facts) >= 2:
                    ids = tuple(sorted(int(r["id"]) for r in rows[:2]))
                    seen_pairs.add(ids)
                    conflicts.append(
                        {
                            "conflict_id": f"ea:{ids[0]}:{ids[1]}",
                            "entity": rows[0]["entity"],
                            "attribute": rows[0]["attribute"],
                            "reason": f'Multiple active facts exist for ({rows[0]["entity"]}, {rows[0]["attribute"]}) with different values.',
                            "facts": rows,
                            "suggested_action": "Review and supersede the outdated fact via POST /memory/<id>/supersede.",
                        }
                    )

        # 2. Semantic polarity or date/time conflict on same entity with overlapping topic tokens
        for ek, rows in by_entity.items():
            if len(rows) < 2:
                continue
            for i in range(len(rows)):
                for j in range(i + 1, len(rows)):
                    r1, r2 = rows[i], rows[j]
                    pair_key = tuple(sorted((int(r1["id"]), int(r2["id"]))))
                    if pair_key in seen_pairs:
                        continue
                    f1, f2 = str(r1["fact"]), str(r2["fact"])
                    t1 = {t for t in _TOKEN_RE.findall(f1.lower()) if len(t) >= 3 and t not in _STOPWORDS}
                    t2 = {t for t in _TOKEN_RE.findall(f2.lower()) if len(t) >= 3 and t not in _STOPWORDS}
                    shared = t1 & t2
                    if len(shared) < 1:
                        continue

                    # Negation polarity conflict (e.g. "I like coffee" vs "I don't like coffee")
                    neg1 = bool(_NEGATION_RE.search(f1))
                    neg2 = bool(_NEGATION_RE.search(f2))
                    if neg1 != neg2 and len(shared) >= 1:
                        seen_pairs.add(pair_key)
                        conflicts.append(
                            {
                                "conflict_id": f"pol:{pair_key[0]}:{pair_key[1]}",
                                "entity": r1["entity"],
                                "attribute": f"{r1['attribute']} / {r2['attribute']}",
                                "reason": f'Potential polarity contradiction on "{r1["entity"]}" (shared terms: {", ".join(sorted(shared)[:4])}).',
                                "facts": [r1, r2],
                                "suggested_action": "Confirm which fact is currently true and supersede the older one.",
                            }
                        )
                        continue

                    # Conflicting date/time on same entity + shared topic (e.g. exam on Dec 10 vs Dec 15)
                    d1 = {m.lower() for m in _DATE_OR_TIME_RE.findall(f1)}
                    d2 = {m.lower() for m in _DATE_OR_TIME_RE.findall(f2)}
                    if d1 and d2 and d1 != d2 and len(shared) >= 2:
                        seen_pairs.add(pair_key)
                        conflicts.append(
                            {
                                "conflict_id": f"dt:{pair_key[0]}:{pair_key[1]}",
                                "entity": r1["entity"],
                                "attribute": f"{r1['attribute']} / {r2['attribute']}",
                                "reason": f'Conflicting dates/times on "{r1["entity"]}" ({", ".join(sorted(d1))} vs {", ".join(sorted(d2))}).',
                                "facts": [r1, r2],
                                "suggested_action": "Confirm the current schedule and supersede the outdated fact.",
                            }
                        )

        return conflicts

    def distill_memory(self) -> dict[str, Any]:
        """Refresh mirror and return active counts + flagged contradictions for user approval."""
        active = self.list_facts(include_history=False, limit=1000)
        all_rows = self.list_facts(include_history=True, limit=1000)
        conflicts = self.detect_memory_contradictions()
        mirror_file = self.write_markdown_mirror()
        if conflicts:
            summary = (
                f"I reviewed {len(active)} active memory facts and flagged {len(conflicts)} potential "
                "contradiction(s) for your approval, sir. Open the Memory Inspector or supersede the outdated fact — nothing was silently overwritten."
            )
        else:
            summary = (
                f"I reviewed {len(active)} active memory facts ({len(all_rows) - len(active)} historical superseded) "
                "and found zero contradictions, sir. Your Markdown mirror is up to date."
            )
        return {
            "ok": True,
            "active_count": len(active),
            "superseded_count": max(0, len(all_rows) - len(active)),
            "contradiction_count": len(conflicts),
            "contradictions": conflicts,
            "mirror_path": str(mirror_file),
            "summary": summary,
        }

    # ------------------------------------------------------------------
    # Persistent Cross-Restart Chat History & Automatic Fact Extraction
    # ------------------------------------------------------------------
    def append_chat_turn(
        self,
        user_text: str,
        assistant_text: str,
        *,
        max_keep: int = 200,
    ) -> None:
        """Persist a (user, assistant) chat turn to SQLite so history survives app restarts."""
        u = str(user_text or "").strip()
        a = str(assistant_text or "").strip()
        if not u and not a:
            return
        now = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                if u:
                    conn.execute(
                        "INSERT INTO chat_history (role, content, created_at) VALUES (?, ?, ?)",
                        ("user", u, now),
                    )
                if a:
                    conn.execute(
                        "INSERT INTO chat_history (role, content, created_at) VALUES (?, ?, ?)",
                        ("assistant", a, now),
                    )
                conn.execute(
                    """
                    DELETE FROM chat_history
                    WHERE id NOT IN (
                        SELECT id FROM chat_history ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (max(20, int(max_keep)),),
                )
                conn.commit()
            finally:
                conn.close()

    def load_recent_chat_history(self, limit: int = 20) -> list[dict[str, str]]:
        """Load the most recent persisted chat messages in chronological order."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT role, content FROM chat_history ORDER BY id DESC LIMIT ?",
                    (max(2, int(limit)),),
                ).fetchall()
            finally:
                conn.close()
        out = [
            {"role": str(r["role"]), "content": str(r["content"])}
            for r in reversed(rows)
            if r["role"] in ("user", "assistant") and str(r["content"] or "").strip()
        ]
        while out and out[0]["role"] != "user":
            out.pop(0)
        return out

    def clear_chat_history(self) -> int:
        """Clear persisted conversational turns (preserving long-term memory_facts)."""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM chat_history")
                conn.commit()
                return int(cur.rowcount)
            finally:
                conn.close()

    def auto_remember_from_user_message(self, user_text: str) -> dict[str, Any] | None:
        """
        Deterministically capture clear, declarative personal facts spoken in normal
        conversation without saving questions, commands, or noisy chatter.
        """
        raw = re.sub(r"\s+", " ", str(user_text or "").strip())
        if not raw or len(raw) < 12 or len(raw) > 220 or "?" in raw:
            return None
        low = raw.lower()
        if re.match(
            r"^(?:what|who|where|when|why|how|can|could|would|will|do|did|does|is|are|was|were|"
            r"send|text|message|call|email|mail|remind|set|create|write|render|upload|publish|"
            r"search|google|open|check|show|list|read|summarize|undo|confirm|cancel|run|play|stop|"
            r"quiz|extract|brainstorm|switch|disconnect|please\s+(?:send|check|set|remind|write))\b",
            low,
        ):
            return None
        declarative_match = re.match(
            r"^(?:by\s+the\s+way[,\s]+|fyi[,\s]+)?"
            r"(?:my\s+[a-z][a-z0-9 _\-]{1,36}\s+(?:is|are)\s+.+|"
            r"i\s+(?:live\s+in|study|studied|work\s+(?:at|on|as)|prefer|love|hate|dislike|"
            r"am\s+(?:studying|taking|building|working\s+on|allergic\s+to|from)|"
            r"'m\s+(?:studying|taking|building|working\s+on|allergic\s+to|from))\s+.+)$",
            raw,
            re.IGNORECASE,
        )
        if not declarative_match:
            return None
        cleaned = re.sub(r"^(?:by\s+the\s+way|fyi)[,\s]+", "", raw, flags=re.IGNORECASE).strip().rstrip(".")
        parsed = extract_structured_fact_from_text(cleaned)
        if not parsed.get("fact"):
            return None
        return self.upsert_fact(
            entity=parsed["entity"],
            attribute=parsed["attribute"],
            fact=parsed["fact"],
            scope_tag=parsed["scope_tag"],
            source_uri="auto_chat",
        )


DEFAULT_MEMORY_GRAPH = MemoryGraph()
