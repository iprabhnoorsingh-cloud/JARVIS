#!/usr/bin/env python3
"""
JARVIS YouTube Shorts & Reels Creator Studio (100% Free-Tools-First).

Features:
  1. SQLite content pipeline (`creator_projects` in jarvis_state.db):
     idea -> scripted -> rendered -> scheduled -> published
  2. AI Idea Brainstorming & Timed Vertical Script/Hook/Caption Generator
     (uses active JARVIS brain — e.g. Colab L4 gemma4:26b or local Ollama —
     with strict JSON schema validation + style_profile + anti-AI-slop guard).
  3. Local 1080x1920 (9:16) Vertical Short Renderer via free ffmpeg + macOS `say`:
     - Mode A: Center-crop & verticalize any raw clip from ./creator_studio/raw/
       with normalized audio and burned-in viral-style SRT captions.
     - Mode B: Generate an instant voiceover + kinetic dark-space waveform Short
       with burned-in timed subtitles directly from a script (no footage required).
     - Auto-extracts crisp thumbnail frames into ./creator_studio/thumbnails/.
  4. Free YouTube Data API v3 Client (OAuth 2.0 Desktop flow):
     - Reads ./youtube_client_secret.json & stores ./youtube_token.json (both HTTP 403 blocked).
     - Pulls live channel + recent Shorts analytics (views, likes, comments, subscribers).
     - Performs resumable video uploads (defaults to privacyStatus='private' draft;
       ALWAYS gated behind JARVIS Tier 3 Raw Parameter confirmation).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import animation_studio
import style_profile
import platform_bridge
import remotion_renderer

try:
    from google.auth.transport.requests import Request as GoogleAuthRequest  # type: ignore[import-not-found]
    from google.oauth2.credentials import Credentials as GoogleCredentials  # type: ignore[import-not-found]
    from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore[import-not-found]
    from googleapiclient.discovery import build as yt_build  # type: ignore[import-not-found]
    from googleapiclient.http import MediaFileUpload  # type: ignore[import-not-found]

    YOUTUBE_LIBS_AVAILABLE = True
except Exception:  # pragma: no cover - optional if libraries missing
    GoogleAuthRequest = None  # type: ignore[assignment]
    GoogleCredentials = None  # type: ignore[assignment]
    InstalledAppFlow = None  # type: ignore[assignment]
    yt_build = None  # type: ignore[assignment]
    MediaFileUpload = None  # type: ignore[assignment]
    YOUTUBE_LIBS_AVAILABLE = False

YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]

VALID_STATUSES = ("idea", "scripted", "rendered", "scheduled", "published")
VALID_PLATFORMS = ("youtube_shorts", "instagram_reels", "both")
VALID_PRIVACY = ("private", "unlisted", "public")
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def find_ffmpeg_binaries() -> tuple[str | None, str | None]:
    """Locate ffmpeg and ffprobe cleanly across macOS/Homebrew, Windows (.exe), and Linux."""
    return platform_bridge.find_cli_binary("ffmpeg"), platform_bridge.find_cli_binary("ffprobe")


def _slugify(text: str, max_len: int = 44) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(text or "").strip().lower()).strip("_")
    return (slug[:max_len].strip("_") or "jarvis_short")


def _format_srt_timestamp(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    total_ms = int(round(sec * 1000))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt_from_scenes(
    scenes: list[dict[str, Any]],
    fallback_script: str = "",
    total_duration: float | None = None,
) -> str:
    """Build valid SubRip (.srt) captions from timed scenes or sentence-split script."""
    entries: list[tuple[float, float, str]] = []
    for idx, sc in enumerate(scenes or []):
        if not isinstance(sc, dict):
            continue
        text = str(sc.get("on_screen_text") or sc.get("narration") or "").strip()
        if not text:
            continue
        try:
            start = float(sc.get("start_sec", idx * 4.0))
            end = float(sc.get("end_sec", start + 4.0))
        except Exception:
            start = idx * 4.0
            end = start + 4.0
        if end <= start:
            end = start + 3.0
        entries.append((start, end, text))

    if not entries and fallback_script.strip():
        chunks = [
            s.strip()
            for s in re.split(r"(?<=[.!?])\s+|\n+", fallback_script.strip())
            if s.strip()
        ]
        if chunks:
            dur = float(total_duration) if (total_duration and total_duration > 1.0) else max(len(chunks) * 3.5, 12.0)
            total_words = sum(max(len(c.split()), 1) for c in chunks)
            cursor = 0.0
            for c in chunks:
                span = max(1.6, dur * (max(len(c.split()), 1) / total_words))
                entries.append((cursor, min(dur, cursor + span), c))
                cursor += span

    if total_duration and total_duration > 1.0 and entries:
        last_end = entries[-1][1]
        if last_end > 0 and abs(last_end - total_duration) > 1.5:
            scale = total_duration / last_end
            entries = [(st * scale, en * scale, txt) for st, en, txt in entries]

    lines: list[str] = []
    for idx, (st, en, txt) in enumerate(entries, start=1):
        # Wrap long caption lines for clean 9:16 vertical readability (~28 chars per line)
        words = txt.split()
        wrapped_rows: list[str] = []
        cur = ""
        for w in words:
            if cur and len(cur) + 1 + len(w) > 28:
                wrapped_rows.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            wrapped_rows.append(cur)
        caption_block = "\n".join(wrapped_rows[:3])
        lines.append(f"{idx}\n{_format_srt_timestamp(st)} --> {_format_srt_timestamp(en)}\n{caption_block}\n")
    return "\n".join(lines).strip() + ("\n" if lines else "")


def _escape_ffmpeg_subtitles_path(path: Path) -> str:
    """Escape a filesystem path (macOS, Windows C:\\..., Linux) for ffmpeg's libass subtitles filter."""
    raw = str(path.resolve()).replace("\\", "/")
    return raw.replace(":", "\\:").replace("'", "\\'").replace("[", "\\[").replace("]", "\\]")


def _ffmpeg_has_filter(ffmpeg_bin: str, filter_name: str) -> bool:
    """Detect whether the installed ffmpeg binary supports a specific video/audio filter."""
    try:
        proc = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if proc.returncode != 0:
            return False
        return bool(re.search(rf"\b{re.escape(filter_name)}\b", proc.stdout or ""))
    except Exception:
        return False


def _parse_srt_entries(srt_text: str) -> list[tuple[float, float, str]]:
    """Parse SubRip (.srt) text into [(start_sec, end_sec, caption_text), ...]."""
    out: list[tuple[float, float, str]] = []
    ts_re = re.compile(
        r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})"
    )
    for block in re.split(r"\r?\n\s*\r?\n", str(srt_text or "").strip()):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        m = ts_re.search(lines[1]) or ts_re.search(lines[0])
        if not m:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = [int(x) for x in m.groups()]
        st = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0
        en = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0
        txt_lines = lines[2:] if ts_re.search(lines[1]) else lines[1:]
        txt = "\n".join(txt_lines).strip()
        if txt and en > st:
            out.append((st, en, txt))
    return out


def _render_caption_card_png(
    text: str,
    out_png: Path,
    *,
    width: int = 1080,
    height: int = 340,
) -> bool:
    """
    Render a crisp, modern CapCut-style transparent RGBA caption pill PNG using
    native macOS Cocoa typography (zero libass/freetype dependency in ffmpeg).
    """
    try:
        import Cocoa  # type: ignore[import-not-found]
    except Exception:
        return False

    try:
        rep = Cocoa.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, width, height, 8, 4, True, False, Cocoa.NSCalibratedRGBColorSpace, 0, 0
        )
        if rep is None:
            return False
        rep.setSize_(Cocoa.NSMakeSize(width, height))
        ctx = Cocoa.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
        if ctx is None:
            return False

        Cocoa.NSGraphicsContext.saveGraphicsState()
        Cocoa.NSGraphicsContext.setCurrentContext_(ctx)
        ctx.setShouldAntialias_(True)

        Cocoa.NSColor.clearColor().setFill()
        Cocoa.NSRectFill(Cocoa.NSMakeRect(0, 0, width, height))

        para = Cocoa.NSMutableParagraphStyle.alloc().init()
        para.setAlignment_(Cocoa.NSTextAlignmentCenter)
        para.setLineBreakMode_(Cocoa.NSLineBreakByWordWrapping)
        para.setLineSpacing_(6.0)

        font = (
            Cocoa.NSFont.fontWithName_size_("HelveticaNeue-Bold", 50.0)
            or Cocoa.NSFont.boldSystemFontOfSize_(50.0)
        )
        shadow = Cocoa.NSShadow.alloc().init()
        shadow.setShadowOffset_(Cocoa.NSMakeSize(0, -3))
        shadow.setShadowBlurRadius_(8.0)
        shadow.setShadowColor_(Cocoa.NSColor.colorWithSRGBRed_green_blue_alpha_(0.0, 0.0, 0.0, 0.85))

        attrs = {
            Cocoa.NSFontAttributeName: font,
            Cocoa.NSForegroundColorAttributeName: Cocoa.NSColor.whiteColor(),
            Cocoa.NSParagraphStyleAttributeName: para,
            Cocoa.NSShadowAttributeName: shadow,
        }
        ns_str = Cocoa.NSAttributedString.alloc().initWithString_attributes_(str(text), attrs)
        max_text_w = width - 120.0
        bounds = ns_str.boundingRectWithSize_options_(
            Cocoa.NSMakeSize(max_text_w, height - 40.0),
            Cocoa.NSStringDrawingUsesLineFragmentOrigin | Cocoa.NSStringDrawingUsesFontLeading,
        )
        tw = min(max_text_w, max(220.0, float(bounds.size.width) + 28.0))
        th = min(height - 32.0, max(72.0, float(bounds.size.height) + 18.0))

        # Sleek translucent pill backdrop behind bold white caption text
        pad_x, pad_y = 36.0, 22.0
        pill_w = min(width - 48.0, tw + pad_x * 2.0)
        pill_h = min(height - 16.0, th + pad_y * 2.0)
        pill_x = (width - pill_w) * 0.5
        pill_y = (height - pill_h) * 0.5
        pill_rect = Cocoa.NSMakeRect(pill_x, pill_y, pill_w, pill_h)
        pill = Cocoa.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(pill_rect, 28.0, 28.0)
        Cocoa.NSColor.colorWithSRGBRed_green_blue_alpha_(0.03, 0.06, 0.14, 0.78).setFill()
        pill.fill()
        Cocoa.NSColor.colorWithSRGBRed_green_blue_alpha_(0.22, 0.74, 0.97, 0.45).setStroke()
        pill.setLineWidth_(3.0)
        pill.stroke()

        draw_rect = Cocoa.NSMakeRect(
            (width - tw) * 0.5,
            (height - float(bounds.size.height)) * 0.5 - 4.0,
            tw,
            float(bounds.size.height) + 16.0,
        )
        ns_str.drawInRect_(draw_rect)

        Cocoa.NSGraphicsContext.restoreGraphicsState()
        png_data = rep.representationUsingType_properties_(Cocoa.NSBitmapImageFileTypePNG, None)
        if png_data is None:
            return False
        png_data.writeToFile_atomically_(str(out_png), True)
        return out_png.is_file()
    except Exception:
        return False


def _probe_duration_seconds(ffprobe_bin: str | None, media_path: Path) -> float | None:
    if not ffprobe_bin or not media_path.is_file():
        return None
    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    try:
        val = float((proc.stdout or "").strip())
        return val if val > 0 else None
    except Exception:
        return None


# =============================================================================
# SQLite Content Pipeline & Studio Workspace
# =============================================================================
class CreatorStudio:
    """Manages YouTube Shorts / Reels projects, ffmpeg rendering, and YouTube Data API v3."""

    def __init__(
        self,
        db_path: Path,
        project_root: Path,
        studio_dir: Path | None = None,
    ) -> None:
        self.db_path = Path(db_path).resolve()
        self.project_root = Path(project_root).resolve()
        self.studio_dir = (studio_dir or (self.project_root / "creator_studio")).resolve()
        self.raw_dir = self.studio_dir / "raw"
        self.renders_dir = self.studio_dir / "renders"
        self.thumbs_dir = self.studio_dir / "thumbnails"
        self.projects_dir = self.studio_dir / "projects"
        self.cast_bible = animation_studio.CastBible(self.studio_dir)
        self.client_secret_path = self.project_root / "youtube_client_secret.json"
        self.token_path = self.project_root / "youtube_token.json"
        self._lock = threading.Lock()
        self._ensure_dirs()
        self._init_db()

    def _ensure_dirs(self) -> None:
        for d in (self.studio_dir, self.raw_dir, self.renders_dir, self.thumbs_dir, self.projects_dir):
            d.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS creator_projects (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        title TEXT NOT NULL,
                        topic TEXT NOT NULL DEFAULT '',
                        platform TEXT NOT NULL DEFAULT 'youtube_shorts',
                        status TEXT NOT NULL DEFAULT 'idea',
                        hook TEXT NOT NULL DEFAULT '',
                        script TEXT NOT NULL DEFAULT '',
                        scenes_json TEXT NOT NULL DEFAULT '[]',
                        caption TEXT NOT NULL DEFAULT '',
                        hashtags_json TEXT NOT NULL DEFAULT '[]',
                        source_video_path TEXT NOT NULL DEFAULT '',
                        output_video_path TEXT NOT NULL DEFAULT '',
                        srt_path TEXT NOT NULL DEFAULT '',
                        thumbnail_path TEXT NOT NULL DEFAULT '',
                        youtube_video_id TEXT NOT NULL DEFAULT '',
                        privacy_status TEXT NOT NULL DEFAULT 'private',
                        scheduled_for TEXT NOT NULL DEFAULT '',
                        style TEXT NOT NULL DEFAULT 'pixar_comedy',
                        opening_banner TEXT NOT NULL DEFAULT '',
                        part_number INTEGER NOT NULL DEFAULT 1,
                        series_parent_id INTEGER NOT NULL DEFAULT 0,
                        manifest_path TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                # Safe non-destructive schema migration for existing SQLite databases
                existing_cols = {
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(creator_projects)").fetchall()
                }
                migrations = [
                    ("style", "TEXT NOT NULL DEFAULT 'pixar_comedy'"),
                    ("opening_banner", "TEXT NOT NULL DEFAULT ''"),
                    ("part_number", "INTEGER NOT NULL DEFAULT 1"),
                    ("series_parent_id", "INTEGER NOT NULL DEFAULT 0"),
                    ("manifest_path", "TEXT NOT NULL DEFAULT ''"),
                ]
                for col_name, col_def in migrations:
                    if col_name not in existing_cols:
                        conn.execute(f"ALTER TABLE creator_projects ADD COLUMN {col_name} {col_def}")
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["scenes"] = json.loads(d.pop("scenes_json", "[]") or "[]")
        except Exception:
            d["scenes"] = []
        try:
            d["hashtags"] = json.loads(d.pop("hashtags_json", "[]") or "[]")
        except Exception:
            d["hashtags"] = []
        return d

    def create_project(
        self,
        title: str,
        *,
        topic: str = "",
        platform: str = "youtube_shorts",
        status: str = "idea",
        hook: str = "",
        script: str = "",
        scenes: list[dict[str, Any]] | None = None,
        caption: str = "",
        hashtags: list[str] | None = None,
        source_video_path: str = "",
        output_video_path: str = "",
        srt_path: str = "",
        thumbnail_path: str = "",
        privacy_status: str = "private",
        scheduled_for: str = "",
        style: str = "pixar_comedy",
        opening_banner: str = "",
        part_number: int = 1,
        series_parent_id: int = 0,
        manifest_path: str = "",
    ) -> dict[str, Any]:
        clean_title = re.sub(r"\s+", " ", str(title or "")).strip()[:120]
        if not clean_title:
            raise ValueError("Project title cannot be empty.")
        plat = platform if platform in VALID_PLATFORMS else "youtube_shorts"
        st = status if status in VALID_STATUSES else "idea"
        priv = privacy_status if privacy_status in VALID_PRIVACY else "private"
        norm_style = animation_studio.normalize_animation_style(style)
        now = _now_iso()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO creator_projects (
                        title, topic, platform, status, hook, script, scenes_json,
                        caption, hashtags_json, source_video_path, output_video_path,
                        srt_path, thumbnail_path, youtube_video_id, privacy_status,
                        scheduled_for, style, opening_banner, part_number,
                        series_parent_id, manifest_path, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_title,
                        str(topic or "").strip(),
                        plat,
                        st,
                        str(hook or "").strip(),
                        str(script or "").strip(),
                        json.dumps(scenes or [], ensure_ascii=False),
                        str(caption or "").strip(),
                        json.dumps(hashtags or [], ensure_ascii=False),
                        str(source_video_path or "").strip(),
                        str(output_video_path or "").strip(),
                        str(srt_path or "").strip(),
                        str(thumbnail_path or "").strip(),
                        priv,
                        str(scheduled_for or "").strip(),
                        norm_style,
                        str(opening_banner or "").strip()[:32],
                        max(1, int(part_number or 1)),
                        max(0, int(series_parent_id or 0)),
                        str(manifest_path or "").strip(),
                        now,
                        now,
                    ),
                )
                pid = int(cur.lastrowid)
                conn.commit()
                row = conn.execute("SELECT * FROM creator_projects WHERE id = ?", (pid,)).fetchone()
                return self._row_to_dict(row)
            finally:
                conn.close()

    def get_project(self, project_id: int) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM creator_projects WHERE id = ?", (int(project_id),)).fetchone()
                return self._row_to_dict(row) if row is not None else None
            finally:
                conn.close()

    def list_projects(self, status: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                if status and status in VALID_STATUSES:
                    rows = conn.execute(
                        "SELECT * FROM creator_projects WHERE status = ? ORDER BY id DESC LIMIT ?",
                        (status, int(limit)),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM creator_projects ORDER BY id DESC LIMIT ?",
                        (int(limit),),
                    ).fetchall()
                return [self._row_to_dict(r) for r in rows]
            finally:
                conn.close()

    def update_project(self, project_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "title", "topic", "platform", "status", "hook", "script", "caption",
            "source_video_path", "output_video_path", "srt_path", "thumbnail_path",
            "youtube_video_id", "privacy_status", "scheduled_for",
            "style", "opening_banner", "manifest_path",
        }
        int_allowed = {"part_number", "series_parent_id"}
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k == "scenes":
                updates["scenes_json"] = json.dumps(v or [], ensure_ascii=False)
            elif k == "hashtags":
                updates["hashtags_json"] = json.dumps(v or [], ensure_ascii=False)
            elif k in int_allowed and v is not None:
                updates[k] = int(v)
            elif k in allowed and v is not None:
                updates[k] = str(v)
        if not updates:
            return self.get_project(project_id)
        updates["updated_at"] = _now_iso()
        cols_sql = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [int(project_id)]
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(f"UPDATE creator_projects SET {cols_sql} WHERE id = ?", params)
                conn.commit()
                row = conn.execute("SELECT * FROM creator_projects WHERE id = ?", (int(project_id),)).fetchone()
                return self._row_to_dict(row) if row is not None else None
            finally:
                conn.close()

    def delete_project(self, project_id: int) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM creator_projects WHERE id = ?", (int(project_id),))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def list_raw_videos(self) -> list[dict[str, Any]]:
        self._ensure_dirs()
        items: list[dict[str, Any]] = []
        for p in sorted(self.raw_dir.iterdir(), key=lambda x: x.name.lower()):
            if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
                st = p.stat()
                items.append(
                    {
                        "name": p.name,
                        "path": str(p.resolve()),
                        "size_mb": round(st.st_size / (1024 * 1024), 2),
                    }
                )
        return items

    # -------------------------------------------------------------------------
    # AI Idea & Timed Short Script Generation
    # -------------------------------------------------------------------------
    def brainstorm_ideas(
        self,
        topic: str,
        *,
        count: int = 5,
        brain_entry: dict[str, Any],
        structured_json_caller: Callable[..., Any],
        save_ideas: bool = True,
    ) -> dict[str, Any]:
        clean_topic = str(topic or "").strip() or "tech & productivity"
        n = max(1, min(int(count), 8))

        def _validate(obj: dict[str, Any]) -> tuple[bool, Any]:
            raw = obj.get("ideas")
            if not isinstance(raw, list) or not raw:
                return False, "Missing non-empty 'ideas' list."
            cleaned: list[dict[str, str]] = []
            for it in raw[:n]:
                if not isinstance(it, dict):
                    continue
                t = style_profile.strip_ai_slop(str(it.get("title") or "").strip())
                h = style_profile.strip_ai_slop(str(it.get("hook") or "").strip())
                a = style_profile.strip_ai_slop(str(it.get("angle") or "").strip())
                if t and h:
                    cleaned.append({"title": t[:90], "hook": h[:180], "angle": a[:200]})
            if not cleaned:
                return False, "Each idea needs a non-empty 'title' and 'hook'."
            return True, cleaned

        sys_prompt = (
            "You are a sharp YouTube Shorts & Instagram Reels creative strategist. "
            "Output ONLY valid JSON matching: "
            '{"ideas": [{"title": "...", "hook": "scroll-stopping first 3 seconds", "angle": "1-sentence payoff"}]}. '
            "Avoid cliches, generic clickbait, and corporate filler. Keep hooks punchy and direct."
        )
        user_prompt = f"Generate {n} distinct, high-retention 45-second YouTube Shorts / Reels ideas about: {clean_topic}"
        ideas = structured_json_caller(brain_entry, sys_prompt, user_prompt, _validate, max_retries=2)
        if not ideas:
            ideas = [
                {
                    "title": f"3 Mistakes Everyone Makes With {clean_topic[:35]}",
                    "hook": f"Stop wasting hours on {clean_topic} — here's the fix nobody talks about.",
                    "angle": "Fast 3-point breakdown with one concrete takeaway.",
                },
                {
                    "title": f"How {clean_topic[:40]} Actually Works in 40 Seconds",
                    "hook": f"Most people completely misunderstand {clean_topic}. Let me show you in 40 seconds.",
                    "angle": "Crisp mental model + real-world example.",
                },
                {
                    "title": f"The Underrated Trick for {clean_topic[:35]}",
                    "hook": f"I changed one tiny thing about {clean_topic} and it saved me hours.",
                    "angle": "Before/after comparison with immediate actionable tip.",
                },
            ][:n]

        saved_ids: list[int] = []
        if save_ideas:
            for item in ideas:
                proj = self.create_project(
                    item["title"],
                    topic=clean_topic,
                    status="idea",
                    hook=item["hook"],
                    caption=item.get("angle", ""),
                    hashtags=["#Shorts"],
                )
                saved_ids.append(int(proj["id"]))

        return {
            "ok": True,
            "topic": clean_topic,
            "ideas": ideas,
            "saved_ids": saved_ids,
        }

    def generate_script(
        self,
        topic: str,
        *,
        duration_seconds: int = 35,
        platform: str = "youtube_shorts",
        brain_entry: dict[str, Any],
        structured_json_caller: Callable[..., Any],
        project_id: int | None = None,
        style: str = "pixar_comedy",
        part_number: int = 1,
        series_parent_id: int = 0,
        previous_summary: str = "",
    ) -> dict[str, Any]:
        clean_topic = str(topic or "").strip()
        if not clean_topic:
            raise ValueError("Please specify a topic for the Reel / Short script.")
        norm_style = animation_studio.normalize_animation_style(style)
        max_dur = 90 if norm_style == "roblox_litrpg" else 55
        dur = max(18, min(int(duration_seconds), max_dur))

        cast = self.cast_bible.list_characters(norm_style)
        cast_map = {str(c["id"]): c for c in self.cast_bible.list_characters(None)}

        if norm_style != "classic":
            sys_prompt, user_prompt = animation_studio.build_viral_script_prompts(
                clean_topic,
                style=norm_style,
                cast=cast,
                duration_seconds=dur,
                part_number=part_number,
                previous_summary=previous_summary,
            )

            def _validate_anim(obj: dict[str, Any]) -> tuple[bool, Any]:
                return animation_studio.validate_viral_script_json(
                    obj,
                    style=norm_style,
                    cast=cast,
                    part_number=part_number,
                )

            generated = structured_json_caller(brain_entry, sys_prompt, user_prompt, _validate_anim, max_retries=2)
            if not generated:
                generated = animation_studio.build_fallback_viral_script(
                    clean_topic,
                    style=norm_style,
                    cast=cast,
                    part_number=part_number,
                )
        else:
            def _validate_classic(obj: dict[str, Any]) -> tuple[bool, Any]:
                title = style_profile.strip_ai_slop(str(obj.get("title") or "").strip())
                hook = style_profile.strip_ai_slop(str(obj.get("hook") or "").strip())
                caption = style_profile.strip_ai_slop(str(obj.get("caption") or "").strip())
                raw_scenes = obj.get("scenes")
                if not title or not hook:
                    return False, "Missing required 'title' or 'hook'."
                if not isinstance(raw_scenes, list) or len(raw_scenes) < 2:
                    return False, "Provide at least 2 timed items in 'scenes'."
                scenes_c: list[dict[str, Any]] = []
                cursor = 0.0
                for sc in raw_scenes[:10]:
                    if not isinstance(sc, dict):
                        continue
                    narr = style_profile.strip_ai_slop(str(sc.get("narration") or "").strip())
                    on_scr = style_profile.strip_ai_slop(str(sc.get("on_screen_text") or narr[:42]).strip())
                    cue = str(sc.get("visual_cue") or "").strip()
                    if not narr:
                        continue
                    try:
                        st = float(sc.get("start_sec", cursor))
                        en = float(sc.get("end_sec", st + 6.0))
                    except Exception:
                        st, en = cursor, cursor + 6.0
                    if en <= st:
                        en = st + 5.0
                    cursor = en
                    scenes_c.append(
                        {
                            "start_sec": round(st, 1),
                            "end_sec": round(en, 1),
                            "narration": narr,
                            "on_screen_text": on_scr[:65],
                            "visual_cue": cue[:140],
                        }
                    )
                if not scenes_c:
                    return False, "No valid narrated scenes found."
                tags_raw = obj.get("hashtags")
                tags_c: list[str] = []
                if isinstance(tags_raw, list):
                    for t in tags_raw:
                        ts = str(t or "").strip()
                        if ts:
                            tags_c.append(ts if ts.startswith("#") else f"#{re.sub(r'[^a-zA-Z0-9_]', '', ts)}")
                if "#Shorts" not in tags_c:
                    tags_c.insert(0, "#Shorts")
                return True, {
                    "title": title[:70],
                    "hook": hook[:220],
                    "scenes": scenes_c,
                    "caption": caption or f"{title} {' '.join(tags_c[:5])}",
                    "hashtags": tags_c[:8],
                }

            sys_prompt = (
                f"You write high-retention {dur}-second vertical video scripts for YouTube Shorts and Instagram Reels. "
                "Output ONLY valid JSON with keys: "
                '{"title": "<=70 chars", "hook": "first 3s spoken hook", '
                '"scenes": [{"start_sec": 0, "end_sec": 4, "narration": "spoken words", "on_screen_text": "3-6 punchy caption words", "visual_cue": "b-roll or framing note"}], '
                '"caption": "short engaging post description", "hashtags": ["#Shorts", "#tag2", ...]}. '
                "Write natural spoken prose with zero fluff, zero cliches, and crisp pacing."
            )
            user_prompt = f"Write a complete {dur}-second YouTube Short / Reel script about: {clean_topic}"
            generated = structured_json_caller(brain_entry, sys_prompt, user_prompt, _validate_classic, max_retries=2)
            if not generated:
                generated = {
                    "title": f"{clean_topic[:55]} Explained Fast",
                    "hook": f"Here is the one thing about {clean_topic} that actually matters.",
                    "scenes": [
                        {
                            "start_sec": 0.0,
                            "end_sec": 4.0,
                            "narration": f"Here is the one thing about {clean_topic} that actually matters.",
                            "on_screen_text": f"{clean_topic[:32]} — The Truth",
                            "visual_cue": "Tight opener",
                        },
                        {
                            "start_sec": 4.0,
                            "end_sec": float(dur),
                            "narration": f"Focus on one measurable step for {clean_topic} today and save this Short.",
                            "on_screen_text": "Save & try this today",
                            "visual_cue": "Closing callout",
                        },
                    ],
                    "caption": f"Quick breakdown on {clean_topic}. #Shorts",
                    "hashtags": ["#Shorts", "#Productivity", "#Tech"],
                }

        gen_scenes = list(generated.get("scenes") or [])
        full_script = " ".join(
            str(sc.get("dialogue") or sc.get("narration") or "").strip()
            for sc in gen_scenes
            if isinstance(sc, dict) and str(sc.get("dialogue") or sc.get("narration") or "").strip()
        ).strip()
        srt_text = build_srt_from_scenes(gen_scenes, fallback_script=full_script)
        opening_banner = str(generated.get("opening_banner") or "").strip()

        if project_id is not None:
            proj = self.update_project(
                project_id,
                title=generated["title"],
                topic=clean_topic,
                platform=platform,
                status="scripted",
                hook=generated["hook"],
                script=full_script,
                scenes=gen_scenes,
                caption=generated["caption"],
                hashtags=generated["hashtags"],
                style=norm_style,
                opening_banner=opening_banner,
                part_number=part_number,
                series_parent_id=series_parent_id,
            )
            if proj is None:
                raise ValueError(f"Creator project #{project_id} not found.")
        else:
            proj = self.create_project(
                generated["title"],
                topic=clean_topic,
                platform=platform,
                status="scripted",
                hook=generated["hook"],
                script=full_script,
                scenes=gen_scenes,
                caption=generated["caption"],
                hashtags=generated["hashtags"],
                style=norm_style,
                opening_banner=opening_banner,
                part_number=part_number,
                series_parent_id=series_parent_id,
            )

        slug = f"reel_{proj['id']}_{_slugify(proj['title'])}"
        srt_file = self.renders_dir / f"{slug}.srt"
        srt_file.write_text(srt_text, encoding="utf-8")
        script_file = self.renders_dir / f"{slug}_script.txt"
        script_lines = [
            f"TITLE: {proj['title']}",
            f"STYLE: {animation_studio.STYLE_LABELS.get(norm_style, norm_style)} (Part {part_number})",
            f"HOOK: {proj['hook']}",
            f"HASHTAGS: {' '.join(proj['hashtags'])}",
            "",
            "STORYBOARD SHOTS:",
        ]
        for idx, sc in enumerate(proj["scenes"], start=1):
            sp = sc.get("speaker") or "narrator"
            dlg = sc.get("dialogue") or sc.get("narration") or "(silent reaction)"
            emo = sc.get("emotion", "neutral")
            cam = sc.get("camera", "two_shot")
            vnote = sc.get("visual_prompt") or sc.get("visual_cue") or ""
            script_lines.append(f"  Shot {idx} [{sp} | {emo} | {cam}]: {dlg}  ||  VISUAL: {vnote}")
        script_lines.extend(["", "CAPTION:", proj["caption"]])
        script_file.write_text("\n".join(script_lines) + "\n", encoding="utf-8")

        manifest_str = ""
        if norm_style != "classic":
            proj_assets_dir = self.projects_dir / f"reel_{proj['id']}"
            manifest_p = animation_studio.build_ai_cinema_manifest(proj, cast_map, proj_assets_dir)
            manifest_str = str(manifest_p)

        proj = self.update_project(int(proj["id"]), srt_path=str(srt_file), manifest_path=manifest_str) or proj
        return {
            "ok": True,
            "project": proj,
            "style": norm_style,
            "script_file": str(script_file),
            "srt_file": str(srt_file),
            "manifest_path": manifest_str,
        }

    def generate_part_two(
        self,
        parent_project_id: int,
        *,
        brain_entry: dict[str, Any],
        structured_json_caller: Callable[..., Any],
    ) -> dict[str, Any]:
        """Generate the next serialized episode (Part 2, Part 3...) continuing a previous reel's cast & cliffhanger."""
        parent = self.get_project(parent_project_id)
        if parent is None:
            raise ValueError(f"Parent Reel #{parent_project_id} not found.")
        next_part = int(parent.get("part_number") or 1) + 1
        prev_style = str(parent.get("style") or "roblox_litrpg")
        prev_scenes = parent.get("scenes") or []
        tail_lines = "; ".join(
            f"{s.get('speaker', 'hero')}: {s.get('dialogue') or s.get('narration') or '(reaction)'}"
            for s in prev_scenes[-3:]
            if isinstance(s, dict)
        )
        prev_summary = (
            f"Previous Episode: {parent['title']} (Part {next_part - 1})\n"
            f"Topic: {parent.get('topic') or parent['title']}\n"
            f"Ending beats: {tail_lines}"
        )
        return self.generate_script(
            f"{parent.get('topic') or parent['title']} (Part {next_part} continuation)",
            duration_seconds=50 if prev_style == "roblox_litrpg" else 32,
            platform=str(parent.get("platform") or "youtube_shorts"),
            brain_entry=brain_entry,
            structured_json_caller=structured_json_caller,
            style=prev_style,
            part_number=next_part,
            series_parent_id=int(parent["id"]),
            previous_summary=prev_summary,
        )

    # -------------------------------------------------------------------------
    # Local 9:16 Vertical Short Renderer (ffmpeg + optional macOS `say` voiceover)
    # -------------------------------------------------------------------------
    def render_short(
        self,
        project_id: int,
        *,
        source_video: str | None = None,
        start_sec: float = 0.0,
        max_duration_sec: float = 58.0,
        voice: str = "Daniel",
    ) -> dict[str, Any]:
        """
        Render a 1080x1920 vertical YouTube Short / Reel MP4 using local ffmpeg:
          - If `source_video` (or project.source_video_path) is supplied, center-crops
            and scales the clip to 1080x1920, normalizes audio, and burns in SRT subtitles.
          - Otherwise synthesizes a free macOS voiceover via `/usr/bin/say` + animated
            dark-space 1080x1920 audio-waveform backdrop + burned-in timed subtitles.
        """
        proj = self.get_project(project_id)
        if proj is None:
            return {"ok": False, "error": f"Reel project #{project_id} not found."}

        ffmpeg_bin, ffprobe_bin = find_ffmpeg_binaries()
        if not ffmpeg_bin:
            return {
                "ok": False,
                "error": "ffmpeg is not installed yet. Install it with `brew install ffmpeg` and retry.",
            }

        self._ensure_dirs()
        slug = f"reel_{proj['id']}_{_slugify(proj['title'])}"
        out_mp4 = self.renders_dir / f"{slug}.mp4"
        thumb_jpg = self.thumbs_dir / f"{slug}.jpg"
        srt_path = Path(proj["srt_path"]) if proj.get("srt_path") else (self.renders_dir / f"{slug}.srt")

        # Resolve optional raw video path (allowing bare filename inside creator_studio/raw/)
        raw_src_str = str(source_video or proj.get("source_video_path") or "").strip()
        src_path: Path | None = None
        if raw_src_str:
            cand = Path(raw_src_str).expanduser()
            if not cand.is_file():
                cand = self.raw_dir / raw_src_str
            if not cand.is_file():
                return {
                    "ok": False,
                    "error": f"Source video not found: {raw_src_str} (place raw clips inside {self.raw_dir}).",
                }
            src_path = cand.resolve()

        subtitle_style = (
            "FontName=Helvetica Neue,FontSize=15,Bold=1,"
            "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
            "BorderStyle=1,Outline=2,Shadow=1,Alignment=2,MarginV=70"
        )
        has_libass = _ffmpeg_has_filter(ffmpeg_bin, "subtitles")

        def _build_cocoa_caption_overlays(
            srt_file: Path,
            work_dir: Path,
            base_video_label: str,
            first_input_idx: int,
        ) -> tuple[list[str], str, str]:
            """Render Cocoa caption PNGs and return (extra_ffmpeg_inputs, filter_chain_suffix, final_label)."""
            if not srt_file.is_file():
                return [], "", base_video_label
            entries = _parse_srt_entries(srt_file.read_text(encoding="utf-8", errors="replace"))
            if not entries:
                return [], "", base_video_label
            extra_inputs: list[str] = []
            chain_parts: list[str] = []
            cur_label = base_video_label
            img_idx = first_input_idx
            for c_i, (st_s, en_s, txt) in enumerate(entries[:12]):
                card_png = work_dir / f"cap_{c_i:02d}.png"
                if not _render_caption_card_png(txt, card_png):
                    continue
                extra_inputs.extend(["-i", str(card_png)])
                next_label = f"[vc{c_i}]"
                chain_parts.append(
                    f"{cur_label}[{img_idx}:v]overlay=0:1260:enable='between(t,{st_s:.2f},{en_s:.2f})'{next_label}"
                )
                cur_label = next_label
                img_idx += 1
            return extra_inputs, (";" + ";".join(chain_parts) if chain_parts else ""), cur_label

        if src_path is not None:
            # Mode A: Clip + 9:16 vertical crop + burned-in captions (libass or Cocoa pill overlays)
            src_dur = _probe_duration_seconds(ffprobe_bin, src_path) or max_duration_sec
            clip_dur = min(float(max_duration_sec), max(1.0, src_dur - max(0.0, float(start_sec))))
            if not srt_path.is_file() and (proj.get("scenes") or proj.get("script")):
                srt_path.write_text(
                    build_srt_from_scenes(proj.get("scenes") or [], proj.get("script") or "", total_duration=clip_dur),
                    encoding="utf-8",
                )

            with tempfile.TemporaryDirectory(prefix="jarvis_clip_") as td:
                if has_libass and srt_path.is_file() and srt_path.stat().st_size > 0:
                    vf = (
                        "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,"
                        f"subtitles='{_escape_ffmpeg_subtitles_path(srt_path)}':force_style='{subtitle_style}'"
                    )
                    cmd = [
                        ffmpeg_bin, "-y",
                        "-ss", str(max(0.0, float(start_sec))),
                        "-t", f"{clip_dur:.2f}",
                        "-i", str(src_path),
                        "-vf", vf,
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "128k", "-af", "loudnorm",
                        "-movflags", "+faststart",
                        str(out_mp4),
                    ]
                else:
                    extra_in, cap_chain, final_v = _build_cocoa_caption_overlays(srt_path, Path(td), "[vbase]", 1)
                    fcomplex = (
                        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[vbase]"
                        + cap_chain
                    )
                    cmd = [
                        ffmpeg_bin, "-y",
                        "-ss", str(max(0.0, float(start_sec))),
                        "-t", f"{clip_dur:.2f}",
                        "-i", str(src_path),
                        *extra_in,
                        "-filter_complex", fcomplex,
                        "-map", final_v, "-map", "0:a?",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "128k", "-af", "loudnorm",
                        "-movflags", "+faststart",
                        str(out_mp4),
                    ]
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=300)
                if proc.returncode != 0:
                    return {"ok": False, "error": f"ffmpeg clip render failed: {(proc.stderr or '')[-300:]}"}
            render_mode = "raw_clip_vertical"
            final_dur = _probe_duration_seconds(ffprobe_bin, out_mp4) or clip_dur
        else:
            # Mode B (Default): Zero-Video-Token Remotion React/TypeScript + Free Neural TTS (`edge-tts`)
            narration = str(proj.get("script") or proj.get("hook") or proj.get("title") or "").strip()
            if not narration:
                return {"ok": False, "error": "Project has no script text to synthesize. Generate a script first."}

            if remotion_renderer.is_remotion_ready():
                proj_style = str(proj.get("style") or "pixar_comedy")
                proj_scenes = list(proj.get("scenes") or [])
                is_animated_proj = (
                    proj_style in ("pixar_comedy", "blocky_relatable", "roblox_litrpg")
                    and any(isinstance(s, dict) and ("speaker" in s or "emotion" in s or "dialogue" in s) for s in proj_scenes)
                )
                if is_animated_proj:
                    cast_map = {str(c["id"]): c for c in self.cast_bible.list_characters(None)}
                    proj_assets_dir = self.projects_dir / f"reel_{proj['id']}"
                    rem_res = remotion_renderer.render_animated_reel(
                        title=str(proj.get("title") or "JARVIS Animated Reel"),
                        style=proj_style,
                        scenes=proj_scenes,
                        cast_map=cast_map,
                        output_mp4=out_mp4,
                        thumbnail_jpg=thumb_jpg,
                        project_assets_dir=proj_assets_dir,
                        opening_banner=str(proj.get("opening_banner") or ""),
                        part_number=int(proj.get("part_number") or 1),
                    )
                else:
                    rem_res = remotion_renderer.render_code_video(
                        title=str(proj.get("title") or "JARVIS Short"),
                        narration=narration,
                        scenes=proj_scenes,
                        output_mp4=out_mp4,
                        thumbnail_jpg=thumb_jpg,
                        voice=remotion_renderer.DEFAULT_VOICE,
                    )
                if not rem_res.get("ok"):
                    return {"ok": False, "error": str(rem_res.get("error") or "Remotion render failed.")}

                final_dur = float(rem_res.get("duration_sec") or 18.0)
                if rem_res.get("timed_scenes"):
                    srt_path.write_text(
                        build_srt_from_scenes(rem_res["timed_scenes"], fallback_script=narration, total_duration=final_dur),
                        encoding="utf-8",
                    )
                elif not srt_path.is_file():
                    srt_path.write_text(
                        build_srt_from_scenes(proj_scenes, fallback_script=narration, total_duration=final_dur),
                        encoding="utf-8",
                    )
                updated = self.update_project(
                    project_id,
                    status="rendered",
                    output_video_path=str(out_mp4),
                    srt_path=str(srt_path),
                    thumbnail_path=str(thumb_jpg) if thumb_jpg.is_file() else "",
                )
                rem_res["project"] = updated
                rem_res["srt_path"] = str(srt_path)
                return rem_res

            # Fallback Mode B2 (if Remotion node_modules unavailable): OS TTS (edge-tts / Windows SAPI / macOS say) + ffmpeg waveform
            with tempfile.TemporaryDirectory(prefix="jarvis_reel_") as td:
                tmp = Path(td)
                aiff_path = tmp / "voice.aiff"
                raw_mp3 = tmp / "voice.mp3"
                wav_path = tmp / "voice.wav"

                audio_source: Path | None = None
                # 1. Try cross-platform edge-tts / Windows SAPI / macOS say via remotion_renderer helper
                if platform_bridge.is_windows():
                    try:
                        tts_fallback = remotion_renderer.synthesize_neural_voiceover(
                            narration,
                            raw_mp3,
                            voice=remotion_renderer.DEFAULT_VOICE,
                        )
                        if tts_fallback.get("ok") and raw_mp3.is_file():
                            audio_source = raw_mp3
                    except Exception:
                        sapi_ok, sapi_err = platform_bridge.synthesize_windows_sapi_wav(narration, wav_path)
                        if not sapi_ok:
                            return {"ok": False, "error": f"Windows voiceover synthesis failed: {sapi_err}"}
                        audio_source = wav_path
                else:
                    say_bin = shutil.which("say") or "/usr/bin/say"
                    if os.path.isfile(say_bin):
                        say_proc = subprocess.run(
                            [say_bin, "-v", voice, "-r", "185", "-o", str(aiff_path), narration],
                            capture_output=True,
                            text=True,
                            check=False,
                            timeout=90,
                        )
                        if say_proc.returncode != 0:
                            say_proc = subprocess.run(
                                [say_bin, "-r", "185", "-o", str(aiff_path), narration],
                                capture_output=True,
                                text=True,
                                check=False,
                                timeout=90,
                            )
                            if say_proc.returncode != 0:
                                return {"ok": False, "error": f"macOS voiceover synthesis failed: {say_proc.stderr}"}
                        audio_source = aiff_path
                    else:
                        try:
                            tts_fallback = remotion_renderer.synthesize_neural_voiceover(
                                narration,
                                raw_mp3,
                                voice=remotion_renderer.DEFAULT_VOICE,
                            )
                            if tts_fallback.get("ok") and raw_mp3.is_file():
                                audio_source = raw_mp3
                        except Exception as exc:
                            return {"ok": False, "error": f"Offline voiceover TTS unavailable: {exc}"}

                if audio_source is None:
                    return {"ok": False, "error": "Could not synthesize local voiceover audio."}

                # Convert synthesized audio -> clean 44.1kHz stereo WAV
                if audio_source != wav_path:
                    conv = subprocess.run(
                        [ffmpeg_bin, "-y", "-i", str(audio_source), "-ar", "44100", "-ac", "2", str(wav_path)],
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=60,
                    )
                    if conv.returncode != 0:
                        return {"ok": False, "error": f"Audio conversion failed: {(conv.stderr or '')[-250:]}"}

                audio_dur = _probe_duration_seconds(ffprobe_bin, wav_path) or 20.0
                final_dur = min(float(max_duration_sec), max(3.0, audio_dur + 0.6))

                # Regenerate SRT timed cleanly to the exact voiceover duration
                srt_content = build_srt_from_scenes(
                    proj.get("scenes") or [],
                    fallback_script=narration,
                    total_duration=final_dur,
                )
                srt_path.write_text(srt_content, encoding="utf-8")

                # Sleek dark-space 1080x1920 background + live cyan audio waveform + crisp burned-in captions
                if has_libass:
                    sub_esc = _escape_ffmpeg_subtitles_path(srt_path)
                    filter_complex = (
                        f"[0:v]format=yuv420p[bg];"
                        f"[1:a]showwaves=s=960x300:mode=cline:rate=30:colors=0x38bdf8|0x818cf8[waves];"
                        f"[bg][waves]overlay=(W-w)/2:(H-h)/2-140:shortest=1,"
                        f"subtitles='{sub_esc}':force_style='{subtitle_style}'[vout]"
                    )
                    extra_in = []
                    final_v = "[vout]"
                else:
                    extra_in, cap_chain, final_v = _build_cocoa_caption_overlays(srt_path, tmp, "[vwave]", 2)
                    filter_complex = (
                        "[0:v]format=yuv420p[bg];"
                        "[1:a]showwaves=s=960x300:mode=cline:rate=30:colors=0x38bdf8|0x818cf8[waves];"
                        "[bg][waves]overlay=(W-w)/2:(H-h)/2-140:shortest=1[vwave]"
                        + cap_chain
                    )

                cmd = [
                    ffmpeg_bin, "-y",
                    "-f", "lavfi", "-i", f"color=c=0x070b17:s=1080x1920:r=30:d={final_dur:.2f}",
                    "-i", str(wav_path),
                    *extra_in,
                    "-filter_complex", filter_complex,
                    "-map", final_v, "-map", "1:a",
                    "-t", f"{final_dur:.2f}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    str(out_mp4),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=300)
                if proc.returncode != 0:
                    return {"ok": False, "error": f"ffmpeg voiceover Short render failed: {(proc.stderr or '')[-300:]}"}
                render_mode = "voiceover_kinetic_short"

        # Extract a clean thumbnail frame at ~1.5s (or midpoint for very short clips)
        thumb_t = min(1.5, max(0.2, final_dur * 0.35))
        subprocess.run(
            [ffmpeg_bin, "-y", "-ss", f"{thumb_t:.2f}", "-i", str(out_mp4), "-frames:v", "1", "-q:v", "3", str(thumb_jpg)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

        updated = self.update_project(
            project_id,
            status="rendered",
            source_video_path=str(src_path) if src_path else proj.get("source_video_path", ""),
            output_video_path=str(out_mp4),
            srt_path=str(srt_path),
            thumbnail_path=str(thumb_jpg) if thumb_jpg.is_file() else "",
        )
        size_mb = round(out_mp4.stat().st_size / (1024 * 1024), 2) if out_mp4.is_file() else 0.0
        return {
            "ok": True,
            "project": updated,
            "render_mode": render_mode,
            "output_video_path": str(out_mp4),
            "srt_path": str(srt_path),
            "thumbnail_path": str(thumb_jpg) if thumb_jpg.is_file() else "",
            "duration_sec": round(final_dur, 1),
            "size_mb": size_mb,
        }

    # -------------------------------------------------------------------------
    # Free YouTube Data API v3 (OAuth 2.0 + Analytics + Tier 3 Draft Upload)
    # -------------------------------------------------------------------------
    def _load_youtube_credentials(self) -> Any:
        if not YOUTUBE_LIBS_AVAILABLE or not self.token_path.is_file():
            return None
        try:
            creds = GoogleCredentials.from_authorized_user_file(str(self.token_path), YOUTUBE_SCOPES)
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(GoogleAuthRequest())
                self.token_path.write_text(creds.to_json(), encoding="utf-8")
            return creds if (creds and creds.valid) else None
        except Exception:
            return None

    def get_youtube_status(self) -> dict[str, Any]:
        creds = self._load_youtube_credentials()
        ffmpeg_bin, ffprobe_bin = find_ffmpeg_binaries()
        return {
            "libs_installed": YOUTUBE_LIBS_AVAILABLE,
            "remotion_ready": remotion_renderer.is_remotion_ready(),
            "remotion_dir": str(remotion_renderer.REMOTION_STUDIO_DIR),
            "ffmpeg_installed": bool(ffmpeg_bin),
            "ffmpeg_path": ffmpeg_bin or "",
            "ffprobe_installed": bool(ffprobe_bin),
            "client_secret_present": self.client_secret_path.is_file(),
            "client_secret_path": str(self.client_secret_path),
            "authenticated": creds is not None,
            "raw_dir": str(self.raw_dir),
            "renders_dir": str(self.renders_dir),
            "setup_steps": [
                "Open Google Cloud Console -> APIs & Services -> Enable 'YouTube Data API v3' (free).",
                "Create Credentials -> OAuth client ID -> Desktop app -> Download JSON.",
                f"Save the downloaded JSON as: {self.client_secret_path}",
                "Click 'Connect YouTube Account' in JARVIS Studio to sign in once.",
            ],
        }

    def authorize_youtube(self) -> dict[str, Any]:
        if not YOUTUBE_LIBS_AVAILABLE:
            return {
                "ok": False,
                "error": "YouTube API Python libraries are not installed in .venv.",
            }
        if not self.client_secret_path.is_file():
            return {
                "ok": False,
                "error": (
                    f"Missing OAuth client file at {self.client_secret_path}. "
                    "Download a free Desktop OAuth client JSON from Google Cloud Console (YouTube Data API v3) and save it there."
                ),
                "setup_steps": self.get_youtube_status()["setup_steps"],
            }
        try:
            flow = InstalledAppFlow.from_client_secrets_file(str(self.client_secret_path), YOUTUBE_SCOPES)
            creds = flow.run_local_server(port=0, open_browser=True)
            self.token_path.write_text(creds.to_json(), encoding="utf-8")
            return {
                "ok": True,
                "authenticated": True,
                "message": "YouTube account connected cleanly! You can now fetch analytics and stage Short uploads.",
            }
        except Exception as exc:
            return {"ok": False, "error": f"YouTube OAuth sign-in failed: {exc}"}

    def fetch_youtube_analytics(self, max_videos: int = 5) -> dict[str, Any]:
        """Pull live channel metrics and recent uploads via YouTube Data API v3."""
        creds = self._load_youtube_credentials()
        if creds is None:
            st = self.get_youtube_status()
            return {
                "ok": False,
                "needs_auth": True,
                "error": (
                    "YouTube account is not connected yet. Save your free Google Cloud OAuth Desktop JSON as "
                    "youtube_client_secret.json and click Connect YouTube Account in the Studio panel."
                ),
                "setup": st,
            }
        try:
            yt = yt_build("youtube", "v3", credentials=creds)
            ch_resp = yt.channels().list(part="snippet,statistics,contentDetails", mine=True).execute()
            items = ch_resp.get("items") or []
            if not items:
                return {"ok": False, "error": "No YouTube channel found on the authenticated Google account."}
            ch = items[0]
            snippet = ch.get("snippet") or {}
            stats = ch.get("statistics") or {}
            uploads_pl = ((ch.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")

            recent_videos: list[dict[str, Any]] = []
            if uploads_pl:
                pl_resp = yt.playlistItems().list(
                    part="snippet,contentDetails",
                    playlistId=uploads_pl,
                    maxResults=max(1, min(int(max_videos), 10)),
                ).execute()
                vid_ids = [
                    (it.get("contentDetails") or {}).get("videoId")
                    for it in (pl_resp.get("items") or [])
                    if (it.get("contentDetails") or {}).get("videoId")
                ]
                if vid_ids:
                    v_resp = yt.videos().list(part="snippet,statistics", id=",".join(vid_ids)).execute()
                    for v in (v_resp.get("items") or []):
                        vs = v.get("snippet") or {}
                        vst = v.get("statistics") or {}
                        recent_videos.append(
                            {
                                "video_id": v.get("id", ""),
                                "title": vs.get("title", ""),
                                "published_at": str(vs.get("publishedAt", ""))[:10],
                                "views": int(vst.get("viewCount") or 0),
                                "likes": int(vst.get("likeCount") or 0),
                                "comments": int(vst.get("commentCount") or 0),
                                "url": f"https://youtube.com/shorts/{v.get('id', '')}",
                            }
                        )

            channel_info = {
                "title": snippet.get("title", "Your Channel"),
                "subscribers": int(stats.get("subscriberCount") or 0),
                "total_views": int(stats.get("viewCount") or 0),
                "video_count": int(stats.get("videoCount") or 0),
            }
            return {
                "ok": True,
                "channel": channel_info,
                "recent_videos": recent_videos,
            }
        except Exception as exc:
            return {"ok": False, "error": f"YouTube Data API error: {exc}"}

    def upload_youtube_short(
        self,
        project_id: int,
        *,
        privacy_status: str = "private",
        title_override: str | None = None,
        description_override: str | None = None,
    ) -> dict[str, Any]:
        """
        Execute resumable YouTube Short upload (MUST only be called after explicit Tier 3 confirmation).
        Defaults to privacy_status='private' so uploads land safely as reviewable drafts.
        """
        proj = self.get_project(project_id)
        if proj is None:
            return {"ok": False, "error": f"Reel project #{project_id} not found."}
        video_path = Path(str(proj.get("output_video_path") or ""))
        if not video_path.is_file():
            return {"ok": False, "error": f"Project #{project_id} has not been rendered yet. Render it first."}

        creds = self._load_youtube_credentials()
        if creds is None:
            return {
                "ok": False,
                "needs_auth": True,
                "error": "YouTube account is not connected yet. Connect it in the Studio panel first.",
            }

        priv = privacy_status if privacy_status in VALID_PRIVACY else "private"
        title = (title_override or proj["title"] or "JARVIS Short").strip()[:100]
        if "#shorts" not in title.lower() and len(title) <= 92:
            title = f"{title} #Shorts"
        tags = [t.lstrip("#") for t in (proj.get("hashtags") or []) if str(t).strip()]
        if "Shorts" not in tags:
            tags.insert(0, "Shorts")
        desc = (description_override or proj.get("caption") or proj.get("hook") or title).strip()
        if "#Shorts" not in desc:
            desc = f"{desc}\n\n#Shorts"

        try:
            yt = yt_build("youtube", "v3", credentials=creds)
            body = {
                "snippet": {
                    "title": title,
                    "description": desc,
                    "tags": tags[:15],
                    "categoryId": "22",
                },
                "status": {
                    "privacyStatus": priv,
                    "selfDeclaredMadeForKids": False,
                },
            }
            media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
            req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
            resp = None
            while resp is None:
                _, resp = req.next_chunk()
            vid_id = str((resp or {}).get("id") or "")
            new_status = "published" if priv == "public" else "scheduled"
            updated = self.update_project(
                project_id,
                youtube_video_id=vid_id,
                privacy_status=priv,
                status=new_status,
            )
            return {
                "ok": True,
                "video_id": vid_id,
                "privacy_status": priv,
                "url": f"https://studio.youtube.com/video/{vid_id}/edit" if vid_id else "",
                "project": updated,
            }
        except Exception as exc:
            return {"ok": False, "error": f"YouTube upload failed: {exc}"}


# =============================================================================
# Deterministic Voice Intent Detectors (Zero hijacking of Mail/WA/Reminders/Web)
# =============================================================================
_CREATOR_IDEAS_RE = re.compile(
    r"(?:brainstorm|give\s+me|generate|suggest|come\s+up\s+with)\s+"
    r"(?:(?:some|\d+)\s+)?(?:youtube\s+shorts?|shorts?|reels?|video)\s+ideas?"
    r"(?:\s+(?:about|on|for)\s+(.+))?$",
    re.IGNORECASE,
)

_CREATOR_SCRIPT_RE = re.compile(
    r"(?:write|create|draft|make|generate)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?"
    r"(?:youtube\s+short|short|reel)(?:\s+script)?\s+(?:about|on|for)\s+(.+)$",
    re.IGNORECASE,
)

_CREATOR_RENDER_RE = re.compile(
    r"\b(?:render|export|build|generate\s+video\s+for)\s+(?:the\s+)?(?:youtube\s+)?(?:reel|short|project)\s*(?:#|number\s+)?(\d+)\b",
    re.IGNORECASE,
)

_CREATOR_CLIP_RE = re.compile(
    r"\b(?:clip|convert|turn)\s+([A-Za-z0-9_.\-]+\.(?:mp4|mov|m4v|mkv|webm))\s+into\s+(?:a\s+)?(?:youtube\s+)?(?:short|reel)\b",
    re.IGNORECASE,
)

_CREATOR_PIPELINE_RE = re.compile(
    r"\b(?:show|list|check|what(?:'s|\s+is)\s+in)\s+(?:my\s+)?(?:content\s+pipeline|reels?(?:\s+pipeline|\s+drafts?)?|youtube\s+(?:shorts?\s+)?drafts?|creator\s+studio)\b",
    re.IGNORECASE,
)

_CREATOR_ANALYTICS_RE = re.compile(
    r"\b(?:youtube\s+(?:analytics|stats|statistics|channel\s+stats)|how\s+is\s+my\s+youtube\s+channel\s+doing|check\s+my\s+youtube\s+(?:channel|analytics|views))\b",
    re.IGNORECASE,
)

_CREATOR_UPLOAD_RE = re.compile(
    r"\b(?:upload|publish|post)\s+(?:the\s+)?(?:youtube\s+)?(?:reel|short|project)\s*(?:#|number\s+)?(\d+)"
    r"(?:\s+to\s+youtube)?(?:\s+as\s+(?:a\s+)?(private|unlisted|public|draft))?\b",
    re.IGNORECASE,
)


_CREATOR_ANIMATED_REEL_RE = re.compile(
    r"(?:make|create|generate|build|write|draft)\s+(?:me\s+)?(?:a\s+|an\s+)?(?:new\s+)?"
    r"(?P<style>(?:pixar(?:\s+3d)?|3d|comedy|funny|animated|cartoon|skit|blocky|lego|relatable|roblox(?:\s+anime)?|litrpg|anime\s+(?:rpg|litrpg|story)|isekai)"
    r"(?:\s+(?:comedy|skit|cartoon|animated|story|rpg|litrpg|3d|relatable))*)\s+"
    r"(?:youtube\s+short|short|reel|video|episode|story)(?P<script_only>\s+script)?\s+"
    r"(?:about|on|for|where|with)\s+(?P<topic>.+)$",
    re.IGNORECASE,
)

_CREATOR_PART_TWO_RE = re.compile(
    r"(?:make|create|write|generate|continue)\s+(?:me\s+)?(?:the\s+)?(?:part\s+\d+|next\s+part|sequel)\s+"
    r"(?:of|for|to)\s+(?:the\s+)?(?:youtube\s+)?(?:reel|short|project)\s*(?:#|number\s+)?(\d+)\b"
    r"|\bcontinue\s+(?:the\s+)?(?:youtube\s+)?(?:reel|short|project)\s*(?:#|number\s+)?(\d+)\b",
    re.IGNORECASE,
)

_CREATOR_CAST_LIST_RE = re.compile(
    r"\b(?:show|list|who\s+are|view|check)\s+(?:my\s+|the\s+)?(?:character\s+cast|recurring\s+characters|reel\s+characters|studio\s+characters|characters|cast)\b",
    re.IGNORECASE,
)

_CREATOR_CAST_ADD_RE = re.compile(
    r"(?:add|create|make)\s+(?:a\s+)?(?:new\s+)?(?:recurring\s+)?character\s+(?:named|called)\s+"
    r"(?P<name>[A-Za-z0-9 _\-]{2,32}?)(?:\s+(?:for|in)\s+(?P<style>pixar(?:\s+comedy)?|blocky(?:\s+relatable)?|roblox(?:\s+litrpg)?|comedy|anime|relatable))?"
    r"(?:\s+(?:as|who\s+is|with)\s+(?P<desc>.+))?$",
    re.IGNORECASE,
)


def detect_creator_intent(text: str) -> tuple[str, dict[str, Any]] | None:
    """Detect deterministic Creator Studio voice intents without hijacking personal actions."""
    q = str(text or "").strip().rstrip("?!.")
    if not q:
        return None
    low = q.lower()
    # Guard: never hijack WhatsApp/Email/Reminder commands
    if re.search(r"\b(?:whatsapp|remind\s+me|set\s+a\s+reminder|send\s+(?:an?\s+)?e?mail)\b", low):
        return None

    m = _CREATOR_UPLOAD_RE.search(q)
    if m:
        priv_raw = (m.group(2) or "private").lower()
        priv = "private" if priv_raw == "draft" else priv_raw
        return ("upload", {"project_id": int(m.group(1)), "privacy_status": priv})

    m = _CREATOR_PART_TWO_RE.search(q)
    if m:
        pid = int(m.group(1) or m.group(2))
        return ("part_two", {"project_id": pid, "auto_render": "script" not in low})

    m = _CREATOR_CAST_ADD_RE.search(q)
    if m:
        return (
            "cast_add",
            {
                "name": m.group("name").strip(),
                "style": animation_studio.normalize_animation_style(m.group("style") or "pixar_comedy"),
                "description": (m.group("desc") or "").strip(),
            },
        )

    if _CREATOR_CAST_LIST_RE.search(q):
        return ("cast_list", {})

    m = _CREATOR_RENDER_RE.search(q)
    if m:
        return ("render", {"project_id": int(m.group(1))})

    m = _CREATOR_CLIP_RE.search(q)
    if m:
        return ("clip", {"filename": m.group(1)})

    m = _CREATOR_ANIMATED_REEL_RE.search(q)
    if m:
        topic = m.group("topic").strip()
        if topic:
            style_norm = animation_studio.normalize_animation_style(m.group("style"))
            auto_render = not bool(m.group("script_only")) and not re.match(r"^(?:write|draft)\b", low)
            return ("animated_reel", {"topic": topic, "style": style_norm, "auto_render": auto_render})

    m = _CREATOR_SCRIPT_RE.search(q)
    if m:
        topic = m.group(1).strip()
        if topic:
            return ("script", {"topic": topic})

    m = _CREATOR_IDEAS_RE.search(q)
    if m:
        topic = (m.group(1) or "tech & productivity").strip()
        return ("ideas", {"topic": topic})

    if _CREATOR_ANALYTICS_RE.search(q):
        return ("analytics", {})

    if _CREATOR_PIPELINE_RE.search(q):
        return ("pipeline", {})

    return None
