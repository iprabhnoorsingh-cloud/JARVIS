#!/usr/bin/env python3
"""
Local Citation-Grounded PDF/Syllabus Study Workspace & Read-Only Obsidian/Zotero Sync
(Sprint 4 / F5).

Uses SQLite FTS5 (`study_chunks` + `study_chunks_fts`) inside `jarvis_state.db` so
retrieval uses zero extra GPU/Unified RAM and never evicts the active Ollama model
(`OLLAMA_MAX_LOADED_MODELS=1`).

Supports:
  - Incremental mtime/SHA-256 indexing of `.pdf` (via pypdf), `.md` (section headings,
    including read-only external Obsidian vaults from config.json `study_paths`), and
    `.bib` (Zotero BibTeX exports, strictly read-only).
  - Mode 1 (`study · qa`): Citation-grounded Q&A with inline `[filename.pdf, p. N]`
    citations and structured `citations: [{"file", "page", "excerpt"}]`.
  - Mode 2 (`study · quiz`): Socratic active-recall quizzing (1 question at a time),
    reasoning grading, SQLite `study_quiz_misses` tracking, and Anki CSV export to
    `./study_docs/exports/anki_missed.csv`.
  - Mode 3 (`study · deadlines`): Verified syllabus/deadline extraction attaching the
    exact verbatim source sentence and `[file, p. N]` citation to every item, staged
    for explicit batch confirmation before writing to EventKit / JXA.
"""

from __future__ import annotations

import csv
import hashlib
import os
import re
import sqlite3
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    from pypdf import PdfReader as _PdfReader  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - fallback when pypdf unavailable
    _PdfReader = None

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DB_PATH = PROJECT_ROOT / "jarvis_state.db"
DEFAULT_STUDY_DIR = PROJECT_ROOT / "study_docs"

SUPPORTED_STUDY_EXTS = {".pdf", ".md", ".bib"}
CHUNK_TARGET_CHARS = 900
CHUNK_OVERLAP_CHARS = 120

_STOPWORDS = {
    "a", "about", "an", "and", "any", "are", "as", "at", "be", "been", "being",
    "but", "by", "can", "could", "did", "do", "does", "docs", "document", "documents",
    "explain", "find", "for", "from", "get", "give", "had", "has", "have", "hey",
    "how", "i", "if", "in", "into", "is", "it", "its", "jarvis", "just", "know",
    "lecture", "me", "my", "notes", "of", "on", "or", "our", "pdf", "please",
    "say", "says", "search", "show", "slides", "some", "study", "syllabus", "tell",
    "textbook", "that", "the", "their", "them", "there", "these", "they", "this",
    "those", "to", "us", "was", "we", "were", "what", "when", "where", "which",
    "who", "why", "will", "with", "would", "you", "your",
}

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# ---------------------------------------------------------------------------
# Voice Intent Detectors (strictly scoped so Mail/WhatsApp/Calendar/Reminders/Notes never collide)
# ---------------------------------------------------------------------------
_STUDY_REINDEX_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:re-?index|index|refresh|rescan|scan)\s+(?:my\s+)?(?:study\s+(?:docs?|documents?|files?|workspace)|pdfs?|syllabus(?:es)?)\s*[.!?]*$",
    re.IGNORECASE,
)

_STUDY_ANKI_EXPORT_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"export\s+(?:my\s+)?(?:missed\s+flashcards?|anki\s+(?:cards?|flashcards?|csv)|quiz\s+misses)\s*[.!?]*$",
    re.IGNORECASE,
)

_STUDY_DEADLINES_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:extract|pull|find|get|list)\s+(?:all\s+|the\s+)?(?:syllabus\s+|course\s+|assignment\s+|exam\s+)?deadlines?\s+"
    r"(?:from|in)\s+(.+?)\s*[.!?]*$",
    re.IGNORECASE,
)

_STUDY_QUIZ_START_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:(?:start\s+(?:a\s+)?)?(?:socratic\s+)?quiz\s+me\s+(?:on|about|from)|"
    r"test\s+me\s+(?:on|about|from)|"
    r"socratic\s+quiz\s+(?:on|about|from))\s+(.+?)\s*[.!?]*$",
    re.IGNORECASE,
)

_STUDY_QUIZ_STOP_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please)?[\s,:]*"
    r"(?:stop|end|exit|quit|finish)\s+(?:the\s+|this\s+)?quiz\s*[.!?]*$",
    re.IGNORECASE,
)

_STUDY_QA_TRIGGER_RE = re.compile(
    r"(?:"
    r"\bin\s+my\s+(?:study\s+(?:docs?|documents?|notes?|files?)|pdfs?|syllabus(?:es)?|textbooks?|lecture\s+slides?)\b|"
    r"\bfrom\s+my\s+(?:study\s+(?:docs?|documents?|notes?|files?)|pdfs?|syllabus(?:es)?|textbooks?|lecture\s+slides?)\b|"
    r"\bsearch\s+my\s+(?:study\s+(?:docs?|documents?|notes?|files?)|pdfs?|syllabus(?:es)?|textbooks?)\s+(?:for|about)\b|"
    r"\baccording\s+to\s+my\s+(?:study\s+(?:docs?|notes?)|pdfs?|syllabus|textbook)\b"
    r")",
    re.IGNORECASE,
)

# Deadline date parsing patterns (verbatim sentence extraction)
_MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_DEADLINE_CUE_RE = re.compile(
    r"\b(?:due|deadline|submit|submission|exam|midterm|final|quiz|project|assignment|"
    r"homework|lab|presentation|report|paper|milestone|defense|viva|deliverable)\b",
    re.IGNORECASE,
)

_DATE_MONTH_FIRST_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+"
    r"(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(\d{4}))?\b",
    re.IGNORECASE,
)
_DATE_DAY_FIRST_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+"
    r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
    r"(?:,?\s*(\d{4}))?\b",
    re.IGNORECASE,
)
_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_TIME_IN_SENT_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.IGNORECASE)


def detect_study_reindex_intent(question: str) -> bool:
    return bool(_STUDY_REINDEX_RE.match(str(question or "").strip()))


def detect_export_anki_intent(question: str) -> bool:
    return bool(_STUDY_ANKI_EXPORT_RE.match(str(question or "").strip()))


def detect_study_deadlines_intent(question: str) -> str | None:
    m = _STUDY_DEADLINES_RE.match(str(question or "").strip())
    if not m:
        return None
    target = m.group(1).strip(" \t.,;:!?\"'")
    target = re.sub(r"^(?:the|my)\s+", "", target, flags=re.IGNORECASE).strip()
    return target or None


def detect_study_quiz_start_intent(question: str) -> str | None:
    m = _STUDY_QUIZ_START_RE.match(str(question or "").strip())
    if not m:
        return None
    topic = m.group(1).strip(" \t.,;:!?\"'")
    return topic or None


def detect_study_quiz_stop_intent(question: str) -> bool:
    return bool(_STUDY_QUIZ_STOP_RE.match(str(question or "").strip()))


def detect_study_qa_intent(question: str) -> str | None:
    q = str(question or "").strip()
    if not q or not _STUDY_QA_TRIGGER_RE.search(q):
        return None
    return q


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            blk = fh.read(65536)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def _split_text_chunks(text: str, target_chars: int = CHUNK_TARGET_CHARS, overlap: int = CHUNK_OVERLAP_CHARS) -> list[str]:
    clean = re.sub(r"[ \t\r]+", " ", str(text or ""))
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    if not clean:
        return []
    if len(clean) <= target_chars:
        return [clean]

    chunks: list[str] = []
    start = 0
    n = len(clean)
    while start < n:
        end = min(n, start + target_chars)
        if end < n:
            # Prefer breaking on paragraph or sentence boundary
            para = clean.rfind("\n\n", start + target_chars // 2, end)
            if para > start:
                end = para
            else:
                sent = clean.rfind(". ", start + target_chars // 2, end)
                if sent > start:
                    end = sent + 1
        seg = clean[start:end].strip()
        if seg:
            chunks.append(seg)
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return chunks


def extract_pdf_chunks(path: Path) -> list[dict[str, Any]]:
    """Extract page-numbered text chunks from a .pdf using pypdf (strictly read-only)."""
    if _PdfReader is None:
        return []
    reader = _PdfReader(str(path))
    out: list[dict[str, Any]] = []
    for p_idx, page in enumerate(reader.pages, start=1):
        try:
            raw_txt = page.extract_text() or ""
        except Exception:
            raw_txt = ""
        raw_txt = raw_txt.strip()
        if not raw_txt:
            continue
        for c_idx, chunk in enumerate(_split_text_chunks(raw_txt)):
            out.append(
                {
                    "page_num": p_idx,
                    "chunk_index": c_idx,
                    "section_title": f"Page {p_idx}",
                    "content": chunk,
                }
            )
    return out


def extract_markdown_chunks(path: Path) -> list[dict[str, Any]]:
    """Extract section-numbered chunks from a .md file (strictly read-only)."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    sections: list[tuple[str, str]] = []
    cur_heading = path.stem
    cur_lines: list[str] = []

    for line in raw.splitlines():
        hm = re.match(r"^(#{1,6})\s+(.+)$", line.strip())
        if hm:
            body = "\n".join(cur_lines).strip()
            if body:
                sections.append((cur_heading, body))
            cur_heading = hm.group(2).strip()
            cur_lines = []
        else:
            cur_lines.append(line)
    tail = "\n".join(cur_lines).strip()
    if tail:
        sections.append((cur_heading, tail))

    out: list[dict[str, Any]] = []
    for sec_idx, (heading, body) in enumerate(sections, start=1):
        full_sec = f"{heading}\n{body}" if heading else body
        for c_idx, chunk in enumerate(_split_text_chunks(full_sec)):
            out.append(
                {
                    "page_num": sec_idx,
                    "chunk_index": c_idx,
                    "section_title": heading[:120],
                    "content": chunk,
                }
            )
    return out


def extract_bibtex_chunks(path: Path) -> list[dict[str, Any]]:
    """Extract entry-numbered citation records from a Zotero .bib export (strictly read-only)."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    entries = re.split(r"(?=@[A-Za-z]+\s*\{)", raw)
    out: list[dict[str, Any]] = []
    entry_num = 0
    for block in entries:
        block = block.strip()
        hm = re.match(r"^@([A-Za-z]+)\s*\{\s*([^,\s]+)\s*,([\s\S]*)\}\s*$", block)
        if not hm:
            continue
        entry_type, cite_key, fields_blob = hm.group(1), hm.group(2).strip(), hm.group(3)
        entry_num += 1

        def _get_field(name: str) -> str:
            fm = re.search(
                rf"\b{name}\s*=\s*(?:\{{([^{{}}]*(?:\{{[^{{}}]*\}}[^{{}}]*)*)\}}|\"([^\"]*)\"|(\d+))",
                fields_blob,
                re.IGNORECASE,
            )
            if not fm:
                return ""
            val = fm.group(1) or fm.group(2) or fm.group(3) or ""
            return re.sub(r"\s+", " ", val.replace("{", "").replace("}", "")).strip()

        title = _get_field("title")
        author = _get_field("author")
        year = _get_field("year")
        abstract = _get_field("abstract")
        note = _get_field("note")

        parts = [f"[{cite_key}] ({entry_type}{', ' + year if year else ''})"]
        if title:
            parts.append(f"Title: {title}")
        if author:
            parts.append(f"Authors: {author}")
        if abstract:
            parts.append(f"Abstract: {abstract}")
        if note:
            parts.append(f"Note: {note}")
        summary_text = "\n".join(parts)
        for c_idx, chunk in enumerate(_split_text_chunks(summary_text)):
            out.append(
                {
                    "page_num": entry_num,
                    "chunk_index": c_idx,
                    "section_title": cite_key[:120],
                    "content": chunk,
                }
            )
    return out


def _extract_file_chunks(path: Path) -> tuple[str, list[dict[str, Any]]]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return "pdf", extract_pdf_chunks(path)
    if ext == ".md":
        return "md", extract_markdown_chunks(path)
    if ext == ".bib":
        return "bib", extract_bibtex_chunks(path)
    return "", []


def _format_citation(doc_name: str, page_num: int) -> str:
    return f"[{doc_name}, p. {int(page_num)}]"


def _build_fts_query(query: str) -> str:
    tokens = [t for t in _TOKEN_RE.findall(str(query or "").lower()) if len(t) >= 2 and t not in _STOPWORDS]
    deduped: list[str] = []
    seen: set[str] = set()
    for t in tokens:
        if t not in seen:
            seen.add(t)
            deduped.append(f'"{t}"')
    if not deduped:
        return ""
    return " OR ".join(deduped[:12])


class StudyWorkspace:
    """
    Thread-safe SQLite FTS5 study workspace for citation-grounded Q&A, Socratic
    active-recall quizzing, Anki missed-card CSV export, and verified deadline extraction.
    """

    def __init__(
        self,
        db_path: Path | str = DEFAULT_DB_PATH,
        study_dir: Path | str = DEFAULT_STUDY_DIR,
    ) -> None:
        self.db_path = Path(db_path)
        self.study_dir = Path(study_dir)
        self._lock = threading.Lock()
        self.active_quiz: dict[str, Any] | None = None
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
                    CREATE TABLE IF NOT EXISTS study_chunks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        doc_path TEXT NOT NULL,
                        doc_name TEXT NOT NULL,
                        doc_type TEXT NOT NULL,
                        page_num INTEGER NOT NULL,
                        chunk_index INTEGER NOT NULL,
                        section_title TEXT NOT NULL DEFAULT '',
                        content TEXT NOT NULL,
                        mtime REAL NOT NULL,
                        file_hash TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_study_chunks_doc_path
                        ON study_chunks(doc_path);
                    CREATE INDEX IF NOT EXISTS idx_study_chunks_doc_name
                        ON study_chunks(doc_name);

                    CREATE VIRTUAL TABLE IF NOT EXISTS study_chunks_fts USING fts5(
                        doc_name,
                        section_title,
                        content,
                        content='study_chunks',
                        content_rowid='id'
                    );

                    CREATE TRIGGER IF NOT EXISTS study_chunks_ai AFTER INSERT ON study_chunks BEGIN
                        INSERT INTO study_chunks_fts(rowid, doc_name, section_title, content)
                        VALUES (new.id, new.doc_name, new.section_title, new.content);
                    END;
                    CREATE TRIGGER IF NOT EXISTS study_chunks_ad AFTER DELETE ON study_chunks BEGIN
                        INSERT INTO study_chunks_fts(study_chunks_fts, rowid, doc_name, section_title, content)
                        VALUES('delete', old.id, old.doc_name, old.section_title, old.content);
                    END;
                    CREATE TRIGGER IF NOT EXISTS study_chunks_au AFTER UPDATE ON study_chunks BEGIN
                        INSERT INTO study_chunks_fts(study_chunks_fts, rowid, doc_name, section_title, content)
                        VALUES('delete', old.id, old.doc_name, old.section_title, old.content);
                        INSERT INTO study_chunks_fts(rowid, doc_name, section_title, content)
                        VALUES (new.id, new.doc_name, new.section_title, new.content);
                    END;

                    CREATE TABLE IF NOT EXISTS study_quiz_misses (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        topic TEXT NOT NULL,
                        question TEXT NOT NULL,
                        expected_answer TEXT NOT NULL,
                        user_answer TEXT NOT NULL,
                        citation TEXT NOT NULL,
                        doc_name TEXT NOT NULL,
                        page_num INTEGER NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Incremental Re-Indexing (strictly read-only on external vaults)
    # ------------------------------------------------------------------
    def _discover_files(self, extra_paths: list[str | Path] | None = None) -> list[Path]:
        roots: list[Path] = []
        if self.study_dir.exists():
            roots.append(self.study_dir)
        for p in extra_paths or []:
            ep = Path(str(p)).expanduser()
            if ep.exists():
                roots.append(ep)

        found: list[Path] = []
        seen: set[str] = set()
        for root in roots:
            if root.is_file():
                if root.suffix.lower() in SUPPORTED_STUDY_EXTS:
                    res = str(root.resolve())
                    if res not in seen:
                        seen.add(res)
                        found.append(root.resolve())
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                # Skip hidden dirs (.obsidian, .git) and generated Anki exports dir
                dirnames[:] = [
                    d for d in dirnames
                    if not d.startswith(".") and d.lower() not in ("exports", "__pycache__", "node_modules")
                ]
                for fn in sorted(filenames):
                    if fn.startswith("."):
                        continue
                    fp = Path(dirpath) / fn
                    if fp.suffix.lower() in SUPPORTED_STUDY_EXTS:
                        res = str(fp.resolve())
                        if res not in seen:
                            seen.add(res)
                            found.append(fp.resolve())
        return found

    def reindex(
        self,
        extra_paths: list[str | Path] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """
        Incrementally index .pdf, .md, and .bib files into SQLite FTS5.
        Skips unchanged files via (mtime, file_hash); never writes to external study_paths.
        """
        self.study_dir.mkdir(parents=True, exist_ok=True)
        files = self._discover_files(extra_paths=extra_paths)
        current_paths = {str(p) for p in files}

        indexed_files = 0
        skipped_files = 0
        removed_files = 0
        total_chunks_added = 0
        errors: list[str] = []

        with self._lock:
            conn = self._connect()
            try:
                # Snapshot existing doc_path -> (mtime, file_hash)
                existing_rows = conn.execute(
                    "SELECT doc_path, MAX(mtime) AS mtime, MAX(file_hash) AS file_hash FROM study_chunks GROUP BY doc_path"
                ).fetchall()
                existing_map = {
                    str(r["doc_path"]): (float(r["mtime"]), str(r["file_hash"]))
                    for r in existing_rows
                }

                # Remove deleted files from index
                for stale_path in set(existing_map.keys()) - current_paths:
                    conn.execute("DELETE FROM study_chunks WHERE doc_path = ?", (stale_path,))
                    removed_files += 1

                for fp in files:
                    path_str = str(fp)
                    try:
                        st = fp.stat()
                        mtime = float(st.st_mtime)
                        prev = existing_map.get(path_str)
                        if not force and prev is not None and abs(prev[0] - mtime) < 1e-6:
                            skipped_files += 1
                            continue
                        fhash = _sha256_file(fp)
                        if not force and prev is not None and prev[1] == fhash:
                            conn.execute("UPDATE study_chunks SET mtime = ? WHERE doc_path = ?", (mtime, path_str))
                            skipped_files += 1
                            continue

                        doc_type, chunks = _extract_file_chunks(fp)
                        conn.execute("DELETE FROM study_chunks WHERE doc_path = ?", (path_str,))
                        for ch in chunks:
                            conn.execute(
                                """
                                INSERT INTO study_chunks
                                    (doc_path, doc_name, doc_type, page_num, chunk_index, section_title, content, mtime, file_hash)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    path_str,
                                    fp.name,
                                    doc_type,
                                    int(ch["page_num"]),
                                    int(ch["chunk_index"]),
                                    str(ch.get("section_title") or ""),
                                    str(ch["content"]),
                                    mtime,
                                    fhash,
                                ),
                            )
                        indexed_files += 1
                        total_chunks_added += len(chunks)
                    except Exception as exc:
                        errors.append(f"{fp.name}: {exc}")

                conn.commit()
                total_chunks = int(conn.execute("SELECT COUNT(*) FROM study_chunks").fetchone()[0])
                total_docs = int(conn.execute("SELECT COUNT(DISTINCT doc_path) FROM study_chunks").fetchone()[0])
            finally:
                conn.close()

        return {
            "ok": True,
            "indexed_files": indexed_files,
            "skipped_files": skipped_files,
            "removed_files": removed_files,
            "chunks_added": total_chunks_added,
            "total_docs": total_docs,
            "total_chunks": total_chunks,
            "errors": errors,
        }

    # ------------------------------------------------------------------
    # FTS5 Retrieval
    # ------------------------------------------------------------------
    def search_chunks(
        self,
        query: str,
        doc_filter: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit or 5), 25))
        fts_q = _build_fts_query(query)
        clean_filter = str(doc_filter or "").strip().lower()

        with self._lock:
            conn = self._connect()
            try:
                rows: list[sqlite3.Row] = []
                if fts_q:
                    sql = """
                        SELECT sc.id, sc.doc_path, sc.doc_name, sc.doc_type, sc.page_num,
                               sc.chunk_index, sc.section_title, sc.content,
                               bm25(study_chunks_fts) AS rank
                        FROM study_chunks_fts
                        JOIN study_chunks sc ON study_chunks_fts.rowid = sc.id
                        WHERE study_chunks_fts MATCH ?
                    """
                    params: list[Any] = [fts_q]
                    if clean_filter:
                        sql += " AND LOWER(sc.doc_name) LIKE ?"
                        params.append(f"%{clean_filter}%")
                    sql += " ORDER BY rank ASC, sc.page_num ASC LIMIT ?"
                    params.append(safe_limit)
                    try:
                        rows = conn.execute(sql, params).fetchall()
                    except sqlite3.OperationalError:
                        rows = []

                if not rows and clean_filter:
                    rows = conn.execute(
                        """
                        SELECT id, doc_path, doc_name, doc_type, page_num, chunk_index, section_title, content, 0.0 AS rank
                        FROM study_chunks
                        WHERE LOWER(doc_name) LIKE ?
                        ORDER BY page_num ASC, chunk_index ASC
                        LIMIT ?
                        """,
                        (f"%{clean_filter}%", safe_limit),
                    ).fetchall()

                return [dict(r) for r in rows]
            finally:
                conn.close()

    def get_doc_chunks(self, filename_query: str, limit: int = 60) -> list[dict[str, Any]]:
        clean = str(filename_query or "").strip().lower()
        with self._lock:
            conn = self._connect()
            try:
                if not clean or clean in ("all", "my study docs", "study docs", "syllabus", "my syllabus"):
                    if clean in ("syllabus", "my syllabus"):
                        rows = conn.execute(
                            "SELECT * FROM study_chunks WHERE LOWER(doc_name) LIKE '%syllabus%' ORDER BY doc_name, page_num, chunk_index LIMIT ?",
                            (limit,),
                        ).fetchall()
                        if rows:
                            return [dict(r) for r in rows]
                    rows = conn.execute(
                        "SELECT * FROM study_chunks ORDER BY doc_name, page_num, chunk_index LIMIT ?",
                        (limit,),
                    ).fetchall()
                    return [dict(r) for r in rows]

                rows = conn.execute(
                    "SELECT * FROM study_chunks WHERE LOWER(doc_name) LIKE ? ORDER BY page_num, chunk_index LIMIT ?",
                    (f"%{clean}%", limit),
                ).fetchall()
                if not rows:
                    stem = Path(clean).stem
                    if stem:
                        rows = conn.execute(
                            "SELECT * FROM study_chunks WHERE LOWER(doc_name) LIKE ? ORDER BY page_num, chunk_index LIMIT ?",
                            (f"%{stem}%", limit),
                        ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Mode 1: Citation-Grounded Q&A (study · qa)
    # ------------------------------------------------------------------
    def answer_question(
        self,
        question: str,
        doc_filter: str | None = None,
        llm_caller: Callable[[str, str], str] | None = None,
        limit: int = 4,
    ) -> dict[str, Any]:
        chunks = self.search_chunks(question, doc_filter=doc_filter, limit=limit)
        if not chunks:
            return {
                "ok": True,
                "grounded": False,
                "mode": "study · qa",
                "citations": [],
                "answer": (
                    "I searched your indexed study documents, sir, but none of them contain information "
                    "supporting an answer to that question. Drop the PDF, Markdown, or BibTeX file into "
                    'study_docs/ and say "reindex my study docs".'
                ),
            }

        citations: list[dict[str, Any]] = []
        seen_cites: set[tuple[str, int]] = set()
        ctx_blocks: list[str] = []
        for ch in chunks:
            dname = str(ch["doc_name"])
            pnum = int(ch["page_num"])
            cite_tag = _format_citation(dname, pnum)
            excerpt = re.sub(r"\s+", " ", str(ch["content"] or "")).strip()[:220]
            if (dname, pnum) not in seen_cites:
                seen_cites.add((dname, pnum))
                citations.append({"file": dname, "page": pnum, "excerpt": excerpt, "tag": cite_tag})
            ctx_blocks.append(f"SOURCE {cite_tag}:\n{ch['content']}")

        top_cite = citations[0]["tag"]
        det_answer = f"According to {top_cite}: {citations[0]['excerpt']}"
        answer_text = det_answer

        if llm_caller is not None:
            sys_prompt = (
                "You are JARVIS in Study Q&A mode. Answer strictly from the provided source chunks ONLY.\n"
                "Rules:\n"
                "- Include explicit inline citations in the exact format [filename.pdf, p. N] for every factual claim.\n"
                "- Keep the reply concise (2-4 plain-prose sentences).\n"
                "- If the sources do not actually answer the question, say so plainly and invent nothing."
            )
            try:
                raw_ans = llm_caller(sys_prompt, f"QUESTION: {question}\n\n" + "\n\n".join(ctx_blocks))
                if raw_ans and raw_ans.strip():
                    answer_text = raw_ans.strip()
                    if "[" not in answer_text or ", p." not in answer_text:
                        answer_text = f"{answer_text} {top_cite}"
            except Exception:
                answer_text = det_answer

        return {
            "ok": True,
            "grounded": True,
            "mode": "study · qa",
            "citations": citations,
            "answer": answer_text,
        }

    # ------------------------------------------------------------------
    # Mode 2: Socratic Active-Recall Quizzing (study · quiz) + Anki CSV
    # ------------------------------------------------------------------
    def start_quiz(
        self,
        topic: str,
        llm_caller: Callable[[str, str], str] | None = None,
    ) -> dict[str, Any]:
        clean_topic = str(topic or "").strip()
        chunks = self.search_chunks(clean_topic, limit=4)
        if not chunks:
            chunks = self.get_doc_chunks(clean_topic, limit=4)
        if not chunks:
            self.active_quiz = None
            return {
                "ok": False,
                "mode": "study · quiz",
                "citations": [],
                "answer": (
                    f'I could not find any indexed study material matching "{clean_topic}", sir. '
                    'Add your PDF or Markdown notes to study_docs/ and say "reindex my study docs".'
                ),
            }

        chosen = chunks[0]
        doc_name = str(chosen["doc_name"])
        page_num = int(chosen["page_num"])
        cite_tag = _format_citation(doc_name, page_num)
        content = str(chosen["content"] or "").strip()
        excerpt = re.sub(r"\s+", " ", content)[:220]

        q_text = f"Based on {doc_name} (page {page_num}), can you explain the key concept of {clean_topic} in your own words?"
        if llm_caller is not None:
            sys_prompt = (
                "You are a Socratic active-recall tutor. Ask ONE sharp conceptual question grounded strictly "
                "in the excerpt below so the student explains the mechanism or reasoning. Do NOT reveal the answer. "
                "Output ONLY the single question sentence."
            )
            try:
                gen = llm_caller(sys_prompt, f"TOPIC: {clean_topic}\nSOURCE {cite_tag}:\n{content[:900]}")
                if gen and gen.strip():
                    q_text = gen.strip().splitlines()[0].strip()
            except Exception:
                pass

        self.active_quiz = {
            "topic": clean_topic,
            "question": q_text,
            "source_content": content,
            "doc_name": doc_name,
            "page_num": page_num,
            "citation": cite_tag,
            "excerpt": excerpt,
        }
        return {
            "ok": True,
            "quiz_active": True,
            "mode": "study · quiz",
            "question": q_text,
            "citations": [{"file": doc_name, "page": page_num, "excerpt": excerpt, "tag": cite_tag}],
            "answer": f"Socratic quiz on {clean_topic} {cite_tag}: {q_text}",
        }

    def grade_quiz_answer(
        self,
        user_answer: str,
        llm_caller: Callable[[str, str], str] | None = None,
    ) -> dict[str, Any]:
        if not self.active_quiz:
            return {
                "ok": False,
                "quiz_active": False,
                "mode": "study · quiz",
                "citations": [],
                "answer": 'There is no active study quiz right now, sir. Say "quiz me on <topic>" to begin.',
            }

        q_state = dict(self.active_quiz)
        ans_clean = str(user_answer or "").strip()
        src = q_state["source_content"]
        cite_tag = q_state["citation"]
        doc_name = q_state["doc_name"]
        page_num = int(q_state["page_num"])

        # Deterministic overlap baseline + optional LLM reasoning grade
        src_tokens = {t for t in _TOKEN_RE.findall(src.lower()) if len(t) >= 4 and t not in _STOPWORDS}
        ans_tokens = {t for t in _TOKEN_RE.findall(ans_clean.lower()) if len(t) >= 4 and t not in _STOPWORDS}
        is_idk = bool(re.match(r"^(?:i\s+don'?t\s+know|idk|no\s+idea|skip|pass|not\s+sure)\b", ans_clean, re.IGNORECASE))
        overlap_count = len(src_tokens & ans_tokens)
        correct = (not is_idk) and (overlap_count >= 2)
        expected_summary = re.sub(r"\s+", " ", src)[:240]
        feedback = (
            f"Well reasoned, sir — your answer aligns with {cite_tag}."
            if correct
            else f"Not quite, sir. According to {cite_tag}: {expected_summary}"
        )

        if llm_caller is not None:
            sys_prompt = (
                "Grade the student's active-recall answer strictly against the source excerpt.\n"
                "Begin your response with either 'VERDICT: CORRECT' or 'VERDICT: MISSED', followed by a concise "
                "1-2 sentence explanation citing the exact source tag [file, p. N]."
            )
            try:
                raw_grade = llm_caller(
                    sys_prompt,
                    f"QUESTION: {q_state['question']}\nSOURCE {cite_tag}: {src[:900]}\nSTUDENT ANSWER: {ans_clean}",
                )
                if raw_grade and raw_grade.strip():
                    low_g = raw_grade.lower()
                    if "verdict: correct" in low_g:
                        correct = True
                    elif "verdict: missed" in low_g or "verdict: incorrect" in low_g:
                        correct = False
                    cleaned_fb = re.sub(r"^verdict\s*:\s*(?:correct|missed|incorrect)\s*[:\-—]*\s*", "", raw_grade.strip(), flags=re.IGNORECASE).strip()
                    if cleaned_fb:
                        feedback = cleaned_fb if cite_tag in cleaned_fb else f"{cleaned_fb} {cite_tag}"
            except Exception:
                pass

        miss_id: int | None = None
        if not correct:
            miss_id = self.record_quiz_miss(
                topic=q_state["topic"],
                question=q_state["question"],
                expected_answer=expected_summary,
                user_answer=ans_clean,
                citation=cite_tag,
                doc_name=doc_name,
                page_num=page_num,
            )

        self.active_quiz = None
        return {
            "ok": True,
            "quiz_active": False,
            "correct": correct,
            "miss_id": miss_id,
            "mode": "study · quiz",
            "citations": [{"file": doc_name, "page": page_num, "excerpt": q_state["excerpt"], "tag": cite_tag}],
            "answer": feedback,
        }

    def stop_quiz(self) -> dict[str, Any]:
        self.active_quiz = None
        return {
            "ok": True,
            "quiz_active": False,
            "mode": "study · quiz",
            "citations": [],
            "answer": "Ended the active study quiz, sir.",
        }

    def record_quiz_miss(
        self,
        topic: str,
        question: str,
        expected_answer: str,
        user_answer: str,
        citation: str,
        doc_name: str,
        page_num: int,
    ) -> int:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO study_quiz_misses
                        (topic, question, expected_answer, user_answer, citation, doc_name, page_num, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (topic, question, expected_answer, user_answer, citation, doc_name, int(page_num), _utc_now_iso()),
                )
                conn.commit()
                return int(cur.lastrowid or 0)
            finally:
                conn.close()

    def list_quiz_misses(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM study_quiz_misses ORDER BY id DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def export_missed_flashcards_csv(self) -> dict[str, Any]:
        """Export missed quiz items to ./study_docs/exports/anki_missed.csv (Anki-compatible CSV)."""
        misses = self.list_quiz_misses(limit=500)
        export_dir = self.study_dir / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        csv_path = export_dir / "anki_missed.csv"
        with open(csv_path, "w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["Front", "Back", "Citation", "Tags"])
            for m in misses:
                tag = re.sub(r"[^a-zA-Z0-9_]+", "_", str(m["topic"] or "study")).strip("_") or "study"
                writer.writerow(
                    [
                        m["question"],
                        f"{m['expected_answer']} {m['citation']}",
                        m["citation"],
                        f"jarvis_study {tag}",
                    ]
                )
        return {
            "ok": True,
            "count": len(misses),
            "path": str(csv_path),
            "mode": "study · quiz",
            "answer": (
                f"Exported {len(misses)} missed flashcard(s) to study_docs/exports/anki_missed.csv, sir."
                if misses
                else "There are no missed quiz items to export yet, sir — created an empty Anki template at study_docs/exports/anki_missed.csv."
            ),
        }

    # ------------------------------------------------------------------
    # Mode 3: Verified Syllabus / Deadline Extractor (study · deadlines)
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_date_in_sentence(sentence: str, default_year: int) -> tuple[str, str] | None:
        yr = default_year
        mon = day = 0

        m_iso = _DATE_ISO_RE.search(sentence)
        if m_iso:
            yr, mon, day = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        else:
            m1 = _DATE_MONTH_FIRST_RE.search(sentence)
            if m1:
                mon = _MONTH_MAP.get(m1.group(1).lower(), 0)
                day = int(m1.group(2))
                if m1.group(3):
                    yr = int(m1.group(3))
            else:
                m2 = _DATE_DAY_FIRST_RE.search(sentence)
                if m2:
                    day = int(m2.group(1))
                    mon = _MONTH_MAP.get(m2.group(2).lower(), 0)
                    if m2.group(3):
                        yr = int(m2.group(3))

        if not (1 <= mon <= 12 and 1 <= day <= 31):
            return None

        hour, minute = 17, 0  # Default 5:00 PM for syllabus deadlines when no time is stated
        mt = _TIME_IN_SENT_RE.search(sentence)
        if mt:
            h = int(mt.group(1))
            minute = int(mt.group(2) or 0)
            ampm = mt.group(3).lower()
            if ampm == "pm" and h != 12:
                h += 12
            elif ampm == "am" and h == 12:
                h = 0
            hour = max(0, min(23, h))

        try:
            dt = datetime(yr, mon, day, hour, minute, 0)
        except ValueError:
            return None
        return dt.isoformat(), dt.strftime("%A, %b %d, %Y at %I:%M %p").replace(" 0", " ")

    def extract_deadlines(
        self,
        filename_query: str,
        default_year: int | None = None,
    ) -> dict[str, Any]:
        """
        Extract dates/deadlines from matching study documents, attaching the exact
        verbatim source sentence and [file, p. N] citation to every item.
        NEVER writes to Calendar/Reminders directly — callers MUST stage behind batch confirmation.
        """
        chunks = self.get_doc_chunks(filename_query, limit=80)
        if not chunks:
            return {
                "ok": False,
                "mode": "study · deadlines",
                "deadlines": [],
                "citations": [],
                "answer": (
                    f'I could not find an indexed document matching "{filename_query}", sir. '
                    'Place the syllabus PDF/Markdown in study_docs/ and say "reindex my study docs".'
                ),
            }

        year_ref = int(default_year or date.today().year)
        deadlines: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()
        seen_cites: set[tuple[str, int]] = set()

        for ch in chunks:
            dname = str(ch["doc_name"])
            pnum = int(ch["page_num"])
            cite_tag = _format_citation(dname, pnum)
            # Split into sentences/lines preserving exact verbatim source sentence
            raw_sents = re.split(r"(?<=[.!?])\s+|\n+", str(ch["content"] or ""))
            for sent in raw_sents:
                verbatim = re.sub(r"\s+", " ", sent).strip()
                if len(verbatim) < 8:
                    continue
                if not _DEADLINE_CUE_RE.search(verbatim):
                    continue
                parsed_dt = self._parse_date_in_sentence(verbatim, year_ref)
                if parsed_dt is None:
                    continue
                due_iso, due_display = parsed_dt
                # Build clean title from leading clause before date/due marker
                title_clean = re.sub(r"^\s*[-*•\d.)]+\s*", "", verbatim)
                title_clean = re.split(r"\s+(?:is\s+due|due\s+on|due\s+by|due|on)\s+", title_clean, maxsplit=1, flags=re.IGNORECASE)[0].strip(" :;-")
                if len(title_clean) < 3 or len(title_clean) > 80:
                    title_clean = verbatim[:72].rstrip(" .")
                dedup_k = (title_clean.lower(), due_iso[:10])
                if dedup_k in seen_keys:
                    continue
                seen_keys.add(dedup_k)

                deadlines.append(
                    {
                        "title": title_clean,
                        "due_iso": due_iso,
                        "due_display": due_display,
                        "source_sentence": verbatim,
                        "citation": cite_tag,
                        "file": dname,
                        "page": pnum,
                    }
                )
                if (dname, pnum) not in seen_cites:
                    seen_cites.add((dname, pnum))
                    citations.append({"file": dname, "page": pnum, "excerpt": verbatim[:220], "tag": cite_tag})

        if not deadlines:
            return {
                "ok": True,
                "mode": "study · deadlines",
                "deadlines": [],
                "citations": [],
                "answer": f'I scanned "{filename_query}", sir, but found no explicit dated deadlines.',
            }

        lines = [
            f'{idx}. "{d["title"]}" ({d["due_display"]}) — source {d["citation"]}: "{d["source_sentence"]}"'
            for idx, d in enumerate(deadlines[:10], 1)
        ]
        summary = (
            f"I extracted {len(deadlines)} verified deadline(s) from {filename_query}, sir:\n"
            + "\n".join(lines)
            + '\nSay "confirm" to add them to Apple Reminders, or "cancel" to discard them.'
        )
        return {
            "ok": True,
            "mode": "study · deadlines",
            "deadlines": deadlines,
            "citations": citations,
            "answer": summary,
        }


DEFAULT_STUDY_WORKSPACE = StudyWorkspace()
