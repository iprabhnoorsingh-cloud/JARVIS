#!/usr/bin/env python3
"""
Cross-Platform Everyday Desktop Pilot & Safe Computer-Control Tool Layer (macOS & Windows).

Gives EVERY JARVIS brain (Google Gemini, Claude, OpenAI/ChatGPT, Groq, Grok, DeepSeek,
OpenRouter, Colab Cloud GPU, and Local Ollama) unified, policy-enforced access to everyday
desktop actions using Python standard library only:

  - Smart Browser & Tabs: open new Chrome/Edge tabs, search Google/YouTube/GitHub/Reddit/Wiki,
    open named websites or URLs.
  - Music & Media: user-configurable default music app (`spotify`, `apple_music`, `youtube`,
    `youtube_music`), natural voice default-switching, per-command app override
    ("play X from YouTube" / "on Spotify"), direct track playback, and pause/resume/next/prev.
  - Universal App Launcher & Closer: open installed apps immediately (Tier 1), stage app close
    behind Tier 3 confirmation.
  - System & Hardware Controls: volume/mute (Tier 2 + undo), Dark Mode toggle (Tier 2 + undo),
    Desktop screenshots (Tier 2 + Trash undo), Battery/CPU/RAM/Disk telemetry (Tier 1),
    Lock Screen (Tier 3 confirmation).
  - Background Timers & Clipboard: countdown timers with spoken completion alerts, clipboard read.
  - Safe Scoped File Finder & Opener: Desktop / Downloads / Documents only, hard-blocking
    credentials/SSH/Keychain/secrets.
  - Screen Vision Capture: temporary JPEG capture (immediately deleted after base64 read) for
    multimodal "what's on my screen?" queries on Gemini / Claude / OpenAI / Ollama.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import platform_bridge

PROJECT_ROOT = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# 1. Music App Registry, Default Switching & Direct Playback
# ---------------------------------------------------------------------------

VALID_MUSIC_APPS: dict[str, str] = {
    "spotify": "Spotify",
    "apple_music": "Apple Music",
    "youtube": "YouTube",
    "youtube_music": "YouTube Music",
}

_MUSIC_APP_ALIASES: list[tuple[str, str]] = [
    ("youtube music", "youtube_music"),
    ("yt music", "youtube_music"),
    ("ytmusic", "youtube_music"),
    ("apple music", "apple_music"),
    ("itunes", "apple_music"),
    ("music app", "apple_music"),
    ("spotify", "spotify"),
    ("youtube", "youtube"),
    ("yt", "youtube"),
    ("music", "apple_music"),
]


def normalize_music_app(raw: str | None) -> str | None:
    """Normalize a spoken/typed music app name to canonical ID or None."""
    low = re.sub(r"\s+", " ", str(raw or "").strip().lower()).strip(" .,!?\"'")
    if not low:
        return None
    if low in VALID_MUSIC_APPS:
        return low
    # Longest alias first so "youtube music" wins over "youtube" and "music"
    for alias, canon in _MUSIC_APP_ALIASES:
        if re.search(rf"\b{re.escape(alias)}\b", low):
            return canon
    return None


def music_app_label(app_id: str | None) -> str:
    return VALID_MUSIC_APPS.get(str(app_id or "").strip().lower(), str(app_id or ""))


_MUSIC_APP_TOKEN_PAT = r"(?:youtube\s+music|yt\s+music|apple\s+music|spotify|youtube|itunes|music\s+app)"

_CHANGE_MUSIC_FROM_TO_RE = re.compile(
    r"(?:change|switch|swap|move|update|replace|set)\s+"
    r"(?:my\s+|the\s+)?(?:default\s+)?(?:music|song|audio)\s*(?:app|player|service|platform)?\s+"
    r"(?:from\s+(?:the\s+)?" + _MUSIC_APP_TOKEN_PAT + r"\s+)?to\s+(?:the\s+)?(?P<dest>" + _MUSIC_APP_TOKEN_PAT + r")\b",
    re.IGNORECASE,
)
_CHANGE_MUSIC_SET_AS_RE = re.compile(
    r"(?:set|make|use|keep|choose|pick)\s+(?:the\s+)?(?P<dest>" + _MUSIC_APP_TOKEN_PAT + r")\s+"
    r"(?:as\s+)?(?:my\s+|the\s+)?(?:default\s+)?(?:music|song|audio)\s*(?:app|player|service|platform)\b",
    re.IGNORECASE,
)
_CHANGE_MUSIC_USE_FOR_RE = re.compile(
    r"(?:from\s+now\s+on\s+|always\s+)?(?:use|play\s+(?:my\s+)?(?:music|songs?)\s+(?:on|in|from|with|via))\s+"
    r"(?:the\s+)?(?P<dest>" + _MUSIC_APP_TOKEN_PAT + r")(?:\s+(?:for\s+(?:my\s+)?music|instead\s+of\s+" + _MUSIC_APP_TOKEN_PAT + r"|by\s+default))?\b",
    re.IGNORECASE,
)
_CHANGE_MUSIC_DEFAULT_IS_RE = re.compile(
    r"(?:my\s+)?default\s+(?:music|song)\s*(?:app|player|service)?\s+(?:should\s+be|is|to)\s+(?:the\s+)?(?P<dest>" + _MUSIC_APP_TOKEN_PAT + r")\b",
    re.IGNORECASE,
)


def detect_change_music_app_intent(text: str) -> str | None:
    """
    Detect any natural spoken phrasing asking to change/set the default music app.
    Returns canonical music app ID ('spotify' | 'apple_music' | 'youtube' | 'youtube_music') or None.
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    # Guard: do NOT match one-off "play Starboy on Spotify" (contains a song name after play)
    if re.search(r"\bplay\s+(?!my\s+music\b)(?!music\b)(?!songs?\b)[a-z0-9]", raw, re.IGNORECASE) and not re.search(
        r"\b(?:default|from\s+now\s+on|always|change|switch|instead\s+of)\b", raw, re.IGNORECASE
    ):
        return None
    for pat in (_CHANGE_MUSIC_FROM_TO_RE, _CHANGE_MUSIC_SET_AS_RE, _CHANGE_MUSIC_DEFAULT_IS_RE, _CHANGE_MUSIC_USE_FOR_RE):
        m = pat.search(raw)
        if m:
            app_id = normalize_music_app(m.group("dest"))
            if app_id:
                return app_id
    # Broad grammar-tolerant fallback when BOTH "default/change/switch/prefer/want" + "music" + destination app appear
    low = raw.lower()
    if re.search(r"\b(?:music|song|songs)\b", low) and re.search(
        r"\b(?:default|change|switch|swap|prefer|instead\s+of|from\s+now\s+on|always)\b",
        low,
    ):
        # 1. Explicit "<dest> instead of / over <old>" (destination comes BEFORE preposition)
        inst_m = re.search(r"(?P<dest>" + _MUSIC_APP_TOKEN_PAT + r")\s+(?:instead\s+of|over)\b", low)
        if inst_m:
            app_id = normalize_music_app(inst_m.group("dest"))
            if app_id:
                return app_id
        # 2. Explicit "to <dest>" (destination comes AFTER "to")
        to_m = re.search(r"\bto\s+(?:the\s+)?(?P<dest>" + _MUSIC_APP_TOKEN_PAT + r")\b", low)
        if to_m:
            app_id = normalize_music_app(to_m.group("dest"))
            if app_id:
                return app_id
        # 3. Any explicit named music service mentioned ("I want YouTube to be my default music app", "make Spotify default for music", "change Spotify into Apple Music")
        named = [
            normalize_music_app(m.group(0))
            for m in re.finditer(r"(?:youtube\s+music|yt\s+music|apple\s+music|spotify|youtube|itunes)", low)
        ]
        named = [a for a in dict.fromkeys(named) if a]
        if named:
            return named[-1]
    return None


def detect_play_music_intent(text: str) -> dict[str, Any] | None:
    """
    Detect spoken requests to play a song/artist/playlist/video, supporting:
      - "play Starboy" -> query="Starboy", explicit_app=None (uses saved default)
      - "play Starboy from YouTube" / "on Spotify" / "in Apple Music" -> explicit_app set
      - "open the music app and play Kesariya" / "open Spotify and play Blinding Lights"
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    if detect_change_music_app_intent(raw):
        return None
    # Strip polite lead-ins
    cleaned = re.sub(
        r"^\s*(?:hey\s+jarvis|jarvis|ok\s+jarvis|please|can\s+you|could\s+you|would\s+you|i\s+want\s+you\s+to|go\s+ahead\s+and)\b[\s,:]*",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()
    cleaned = re.sub(r"^(?:please|can\s+you|could\s+you)\b[\s,:]*", "", cleaned, flags=re.IGNORECASE).strip()

    explicit_app: str | None = None
    query = ""

    # Pattern 1: "open <music app> and play <song>"
    m_open_play = re.match(
        r"^(?:open|launch|start)\s+(?:the\s+)?(?P<app>" + _MUSIC_APP_TOKEN_PAT + r")\s+(?:and\s+|to\s+)?play\s+(?P<q>.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_open_play:
        explicit_app = normalize_music_app(m_open_play.group("app"))
        query = m_open_play.group("q").strip()
    else:
        # Pattern 2: "play <song> [on/from/in/using/via <app>]"
        m_play = re.match(
            r"^(?:play|put\s+on)\s+(?P<q>.+)$",
            cleaned,
            re.IGNORECASE,
        )
        if not m_play:
            return None
        query = m_play.group("q").strip()

    # Do not hijack plain transport controls ("play", "play music", "play again", "play next")
    q_low = query.strip(" .!?").lower()
    if not q_low or q_low in ("music", "the music", "song", "a song", "it", "this", "resume", "next", "previous", "again"):
        return None

    # Extract trailing explicit app override: "... from YouTube", "... on Spotify", "... in Apple Music"
    m_trail = re.search(
        r"\s+(?:on|from|in|via|using|with)\s+(?:the\s+)?(?P<app>" + _MUSIC_APP_TOKEN_PAT + r")\s*[.!?]*$",
        query,
        re.IGNORECASE,
    )
    if m_trail:
        app_found = normalize_music_app(m_trail.group("app"))
        if app_found:
            explicit_app = app_found
            query = query[: m_trail.start()].strip()

    # Strip trailing filler like "song", "for me", "please"
    query = re.sub(r"\s+(?:for\s+me|please)\s*[.!?]*$", "", query, flags=re.IGNORECASE).strip(" .!?\"'")
    query = re.sub(r"^(?:the\s+)?(?:song|track|video)\s+(?:called\s+|named\s+)?", "", query, flags=re.IGNORECASE).strip(" .!?\"'")
    if not query:
        return None
    return {"query": query, "explicit_app": explicit_app}


def _resolve_youtube_video_id(query: str, timeout: float = 5.0) -> str | None:
    """Resolve the top YouTube watch videoId without any API key (fast HTTP scrape)."""
    q_enc = urllib.parse.quote_plus(str(query or "").strip())
    if not q_enc:
        return None
    url = f"https://www.youtube.com/results?search_query={q_enc}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html_chunk = resp.read(350_000).decode("utf-8", errors="replace")
        m = re.search(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"', html_chunk)
        if m:
            return m.group(1)
    except Exception:
        pass
    return None


def _resolve_itunes_song(query: str, timeout: float = 4.0) -> dict[str, str] | None:
    """Resolve top Apple Music track via Apple's free keyless iTunes Search API."""
    q_enc = urllib.parse.quote_plus(str(query or "").strip())
    if not q_enc:
        return None
    url = f"https://itunes.apple.com/search?term={q_enc}&entity=song&limit=1"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "JARVIS/1.3"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        results = data.get("results") or []
        if results and isinstance(results[0], dict):
            top = results[0]
            track_url = str(top.get("trackViewUrl") or "").strip()
            if track_url:
                return {
                    "title": str(top.get("trackName") or query),
                    "artist": str(top.get("artistName") or ""),
                    "url": track_url,
                }
    except Exception:
        pass
    return None


def _resolve_spotify_track_uri(query: str, timeout: float = 4.5) -> str | None:
    """Try finding a direct spotify:track:<id> URI via keyless web lookup (DDGS if installed)."""
    try:
        from ddgs import DDGS  # type: ignore[import-not-found]

        hits = list(DDGS(timeout=timeout).text(f"site:open.spotify.com/track {query}", max_results=3) or [])
        for h in hits:
            href = str((h or {}).get("href") or (h or {}).get("url") or "")
            m = re.search(r"open\.spotify\.com/track/([A-Za-z0-9]{22})", href)
            if m:
                return f"spotify:track:{m.group(1)}"
    except Exception:
        pass
    return None


MACOS_BROWSER_APPS: dict[str, str] = {
    "brave": "Brave Browser",
    "chrome": "Google Chrome",
    "safari": "Safari",
    "arc": "Arc",
    "firefox": "Firefox",
    "edge": "Microsoft Edge",
    "opera": "Opera",
}

_BROWSER_ALIASES: dict[str, str] = {
    "brave": "brave",
    "brave browser": "brave",
    "chrome": "chrome",
    "google chrome": "chrome",
    "safari": "safari",
    "apple safari": "safari",
    "arc": "arc",
    "arc browser": "arc",
    "firefox": "firefox",
    "mozilla firefox": "firefox",
    "edge": "edge",
    "microsoft edge": "edge",
    "msedge": "edge",
    "opera": "opera",
    "opera browser": "opera",
}

_NAMED_BROWSER_PAT = (
    r"(?:brave(?:\s+browser)?|(?:google\s+)?chrome|(?:apple\s+)?safari|"
    r"arc(?:\s+browser)?|(?:mozilla\s+)?firefox|(?:microsoft\s+)?edge|opera(?:\s+browser)?)"
)


def normalize_browser_name(raw: str | None) -> str | None:
    """Normalize spoken/typed browser names into canonical IDs ('brave', 'chrome', 'safari', 'arc', 'firefox', 'edge', 'opera')."""
    s = re.sub(r"\s+", " ", str(raw or "").strip().lower()).strip(" .!?\"'")
    if not s or s in ("default", "browser", "web browser", "none", "auto"):
        return None
    if s in _BROWSER_ALIASES:
        return _BROWSER_ALIASES[s]
    for alias, bid in _BROWSER_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", s):
            return bid
    return None


def browser_app_label(browser_id: str | None) -> str:
    """Return human-friendly macOS app display name for a browser ID."""
    bid = normalize_browser_name(browser_id)
    if bid and bid in MACOS_BROWSER_APPS:
        return MACOS_BROWSER_APPS[bid]
    return "your browser"


def detect_change_browser_intent(text: str) -> str | None:
    """
    Detect natural voice commands to change the saved default browser:
      - "use Brave as my default browser"
      - "change my default browser to Safari"
      - "change default browser from Chrome to Brave"
      - "make Brave my default browser"
      - "switch my browser to Arc"
    Returns canonical browser ID or None.
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    low = _strip_lazy_prefixes(raw).lower()
    if not re.search(r"\bbrowser\b", low):
        return None
    if not re.search(
        r"\b(?:change|switch|set|make|use|update|prefer|default|from\s+now\s+on|always)\b",
        low,
    ):
        return None
    m_to = re.search(rf"\b(?:to|into)\s+(?P<b1>{_NAMED_BROWSER_PAT})\b", low)
    if m_to:
        return normalize_browser_name(m_to.group("b1"))
    m_as = re.search(
        rf"\b(?:set|make|use|prefer|switch\s+to)\s+(?P<b2>{_NAMED_BROWSER_PAT})\s+(?:as\s+)?(?:my\s+)?(?:new\s+)?(?:default\s+)?(?:web\s+)?browser\b",
        low,
    )
    if m_as:
        return normalize_browser_name(m_as.group("b2"))
    m_is = re.search(
        rf"\bdefault\s+(?:web\s+)?browser\s+(?:to\s+|should\s+be\s+|is\s+|be\s+)?(?P<b3>{_NAMED_BROWSER_PAT})\b",
        low,
    )
    if m_is:
        return normalize_browser_name(m_is.group("b3"))
    return None


def open_url_in_chrome_or_default(
    url: str,
    *,
    prefer_chrome: bool = True,
    browser: str = "",
) -> tuple[bool, str]:
    """
    Open a URL in a requested macOS browser (Brave Browser, Google Chrome, Safari, Arc, Firefox, Edge, Opera),
    or fall back to Google Chrome (when installed & preferred) / system default browser.
    """
    target = str(url or "").strip()
    if not target:
        return False, "Empty URL."

    bid = normalize_browser_name(browser)

    if platform_bridge.is_macos():
        if bid and bid in MACOS_BROWSER_APPS:
            app_name = MACOS_BROWSER_APPS[bid]
            try:
                proc = subprocess.run(
                    ["open", "-a", app_name, target],
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                )
                if proc.returncode == 0:
                    return True, ""
                err = (proc.stderr or proc.stdout or f"Could not open {app_name}.").strip()
                return False, err
            except Exception as exc:
                return False, str(exc)

        chrome_app = Path("/Applications/Google Chrome.app")
        if prefer_chrome and chrome_app.is_dir():
            try:
                proc = subprocess.run(
                    ["open", "-a", "Google Chrome", target],
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                )
                if proc.returncode == 0:
                    return True, ""
            except Exception:
                pass
        return platform_bridge.open_url_cross_platform(target)

    if platform_bridge.is_windows() and prefer_chrome:
        browser_exe = platform_bridge.find_chrome_or_edge_binary()
        if browser_exe:
            try:
                subprocess.Popen([browser_exe, target], close_fds=True)
                return True, ""
            except Exception:
                pass
    return platform_bridge.open_url_cross_platform(target)


def play_music(query: str, app_id: str) -> dict[str, Any]:
    """
    Play a song/artist/video on the requested music app across macOS & Windows.
    Supported app_id: 'spotify', 'apple_music', 'youtube', 'youtube_music'.
    """
    clean_q = re.sub(r"\s+", " ", str(query or "")).strip()
    app = normalize_music_app(app_id) or "youtube"
    if not clean_q:
        return {"ok": False, "app": app, "error": "Please tell me which song or artist to play."}

    label = music_app_label(app)

    if app == "youtube":
        vid = _resolve_youtube_video_id(clean_q)
        url = f"https://www.youtube.com/watch?v={vid}" if vid else f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(clean_q)}"
        ok, err = open_url_in_chrome_or_default(url, prefer_chrome=True)
        return {
            "ok": ok,
            "app": "youtube",
            "app_label": label,
            "query": clean_q,
            "url": url,
            "direct_play": bool(vid),
            "answer": (
                f'Playing "{clean_q}" on YouTube now, sir.'
                if (ok and vid)
                else (f'Opened YouTube search for "{clean_q}", sir.' if ok else f"Could not open YouTube: {err}")
            ),
            "error": err,
        }

    if app == "youtube_music":
        vid = _resolve_youtube_video_id(f"{clean_q} audio")
        url = (
            f"https://music.youtube.com/watch?v={vid}"
            if vid
            else f"https://music.youtube.com/search?q={urllib.parse.quote_plus(clean_q)}"
        )
        ok, err = open_url_in_chrome_or_default(url, prefer_chrome=True)
        return {
            "ok": ok,
            "app": "youtube_music",
            "app_label": label,
            "query": clean_q,
            "url": url,
            "direct_play": bool(vid),
            "answer": (
                f'Playing "{clean_q}" on YouTube Music now, sir.'
                if (ok and vid)
                else (f'Opened YouTube Music for "{clean_q}", sir.' if ok else f"Could not open YouTube Music: {err}")
            ),
            "error": err,
        }

    if app == "spotify":
        track_uri = _resolve_spotify_track_uri(clean_q)
        search_uri = f"spotify:search:{urllib.parse.quote(clean_q)}"
        web_url = (
            f"https://open.spotify.com/track/{track_uri.split(':')[-1]}"
            if track_uri
            else f"https://open.spotify.com/search/{urllib.parse.quote(clean_q)}"
        )
        if platform_bridge.is_macos() and Path("/Applications/Spotify.app").is_dir():
            if track_uri:
                osa = f'tell application "Spotify"\n  activate\n  play track "{track_uri}"\nend tell'
                proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=10, check=False)
                if proc.returncode == 0:
                    return {
                        "ok": True,
                        "app": "spotify",
                        "app_label": label,
                        "query": clean_q,
                        "url": web_url,
                        "direct_play": True,
                        "answer": f'Playing "{clean_q}" on Spotify now, sir.',
                        "error": "",
                    }
            ok, err = platform_bridge.open_url_cross_platform(track_uri or search_uri)
            if ok:
                return {
                    "ok": True,
                    "app": "spotify",
                    "app_label": label,
                    "query": clean_q,
                    "url": web_url,
                    "direct_play": bool(track_uri),
                    "answer": f'Opened "{clean_q}" in Spotify, sir.',
                    "error": "",
                }
        elif platform_bridge.is_windows():
            ok, _ = platform_bridge.open_url_cross_platform(track_uri or search_uri)
            if ok:
                return {
                    "ok": True,
                    "app": "spotify",
                    "app_label": label,
                    "query": clean_q,
                    "url": web_url,
                    "direct_play": bool(track_uri),
                    "answer": f'Opened "{clean_q}" in Spotify, sir.',
                    "error": "",
                }
        # Fallback to Spotify Web in Chrome/default browser
        ok, err = open_url_in_chrome_or_default(web_url, prefer_chrome=True)
        return {
            "ok": ok,
            "app": "spotify",
            "app_label": label,
            "query": clean_q,
            "url": web_url,
            "direct_play": False,
            "answer": f'Opened "{clean_q}" on Spotify Web, sir.' if ok else f"Could not open Spotify: {err}",
            "error": err,
        }

    # Apple Music
    if platform_bridge.is_macos():
        safe_q = clean_q.replace("\\", "\\\\").replace('"', '\\"')
        osa_lib = (
            'tell application "Music"\n'
            "  activate\n"
            "  try\n"
            f'    set foundTracks to (every track of library playlist 1 whose name contains "{safe_q}")\n'
            "    if (count of foundTracks) > 0 then\n"
            "      play item 1 of foundTracks\n"
            '      return "PLAYED:" & (name of item 1 of foundTracks)\n'
            "    end if\n"
            "  end try\n"
            '  return "NOT_IN_LIB"\n'
            "end tell"
        )
        proc = subprocess.run(["osascript", "-e", osa_lib], capture_output=True, text=True, timeout=10, check=False)
        out = (proc.stdout or "").strip()
        if proc.returncode == 0 and out.startswith("PLAYED:"):
            played_name = out.split(":", 1)[1].strip() or clean_q
            return {
                "ok": True,
                "app": "apple_music",
                "app_label": label,
                "query": clean_q,
                "url": "",
                "direct_play": True,
                "answer": f'Playing "{played_name}" in Apple Music now, sir.',
                "error": "",
            }
        # Not in local library -> open exact Apple Music catalog URL via free iTunes Search API
        hit = _resolve_itunes_song(clean_q)
        if hit and hit.get("url"):
            music_uri = re.sub(r"^https?://", "music://", hit["url"])
            ok_m, _ = platform_bridge.open_url_cross_platform(music_uri)
            if ok_m:
                who = f" by {hit['artist']}" if hit.get("artist") else ""
                return {
                    "ok": True,
                    "app": "apple_music",
                    "app_label": label,
                    "query": clean_q,
                    "url": hit["url"],
                    "direct_play": False,
                    "answer": f'Opened "{hit["title"]}"{who} in Apple Music, sir.',
                    "error": "",
                }
        web_url = f"https://music.apple.com/search?term={urllib.parse.quote_plus(clean_q)}"
        ok, err = open_url_in_chrome_or_default(web_url, prefer_chrome=True)
        return {
            "ok": ok,
            "app": "apple_music",
            "app_label": label,
            "query": clean_q,
            "url": web_url,
            "direct_play": False,
            "answer": f'Opened Apple Music search for "{clean_q}", sir.' if ok else f"Could not open Apple Music: {err}",
            "error": err,
        }

    # Windows / Linux Apple Music
    hit = _resolve_itunes_song(clean_q)
    web_url = (hit or {}).get("url") or f"https://music.apple.com/search?term={urllib.parse.quote_plus(clean_q)}"
    ok, err = open_url_in_chrome_or_default(web_url, prefer_chrome=True)
    return {
        "ok": ok,
        "app": "apple_music",
        "app_label": label,
        "query": clean_q,
        "url": web_url,
        "direct_play": False,
        "answer": f'Opened "{clean_q}" in Apple Music, sir.' if ok else f"Could not open Apple Music: {err}",
        "error": err,
    }


def _send_windows_vk(vk_code: int) -> bool:
    """Send a single Win32 virtual media/volume key cleanly via stdlib ctypes."""
    if not platform_bridge.is_windows():
        return False
    try:
        user32 = getattr(ctypes, "windll", None)
        if user32 is None:
            return False
        KEYEVENTF_KEYUP = 0x0002
        user32.user32.keybd_event(vk_code, 0, 0, 0)
        user32.user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)
        return True
    except Exception:
        return False


_MEDIA_CTRL_MAP: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you)?[\s,]*(?:pause|stop)\s+(?:the\s+)?(?:music|song|track|spotify|apple\s+music|audio|playback)\s*[.!?]*$", re.IGNORECASE), "pause"),
    (re.compile(r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you)?[\s,]*(?:resume|unpause|continue)\s+(?:the\s+)?(?:music|song|track|spotify|apple\s+music|audio|playback)\s*[.!?]*$", re.IGNORECASE), "resume"),
    (re.compile(r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you)?[\s,]*(?:next|skip)\s+(?:the\s+)?(?:song|track|music)\s*[.!?]*$", re.IGNORECASE), "next"),
    (re.compile(r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you)?[\s,]*(?:previous|last|go\s+back\s+to\s+the\s+previous)\s+(?:song|track)\s*[.!?]*$", re.IGNORECASE), "previous"),
]


def detect_media_control_intent(text: str) -> str | None:
    raw = str(text or "").strip()
    for pat, action in _MEDIA_CTRL_MAP:
        if pat.match(raw):
            return action
    return None


def media_control(action: str) -> dict[str, Any]:
    """Pause, resume, skip to next track, or go to previous track across macOS & Windows."""
    act = str(action or "").strip().lower()
    if act not in ("pause", "resume", "play", "next", "previous"):
        return {"ok": False, "error": f"Unknown media action: {action}"}
    norm = "resume" if act == "play" else act

    if platform_bridge.is_macos():
        osa_cmd = {
            "pause": "pause",
            "resume": "play",
            "next": "next track",
            "previous": "previous track",
        }[norm]
        osa = (
            'tell application "System Events"\n'
            '  set spRunning to (exists process "Spotify")\n'
            '  set muRunning to (exists process "Music")\n'
            "end tell\n"
            "if spRunning then\n"
            f'  tell application "Spotify" to {osa_cmd}\n'
            '  return "Spotify"\n'
            "else if muRunning then\n"
            f'  tell application "Music" to {osa_cmd}\n'
            '  return "Music"\n'
            "else\n"
            '  return "NONE"\n'
            "end if"
        )
        proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=8, check=False)
        who = (proc.stdout or "").strip()
        if proc.returncode == 0 and who in ("Spotify", "Music"):
            verb = {"pause": "Paused", "resume": "Resumed", "next": "Skipped to the next track in", "previous": "Went back to the previous track in"}[norm]
            return {"ok": True, "action": norm, "player": who, "answer": f"{verb} {who}, sir."}
        return {"ok": False, "action": norm, "answer": "Neither Spotify nor Apple Music is currently open, sir.", "error": proc.stderr.strip()}

    if platform_bridge.is_windows():
        vk_map = {"pause": 0xB3, "resume": 0xB3, "next": 0xB0, "previous": 0xB1}
        ok = _send_windows_vk(vk_map[norm])
        verb = {"pause": "Toggled pause on", "resume": "Resumed", "next": "Skipped to the next track in", "previous": "Went to the previous track in"}[norm]
        return {
            "ok": ok,
            "action": norm,
            "player": "Windows Media",
            "answer": f"{verb} your media player, sir." if ok else "Could not send media control key on Windows.",
        }

    return {"ok": False, "action": norm, "answer": "Media transport control is supported on macOS and Windows."}


# ---------------------------------------------------------------------------
# 2. Browser Tabs, Websites & Multi-Engine Search
# ---------------------------------------------------------------------------

KNOWN_WEBSITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "youtube music": "https://music.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "google drive": "https://drive.google.com",
    "drive": "https://drive.google.com",
    "google docs": "https://docs.google.com",
    "google calendar": "https://calendar.google.com",
    "google maps": "https://maps.google.com",
    "maps": "https://maps.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "gemini": "https://gemini.google.com",
    "google ai studio": "https://aistudio.google.com",
    "ai studio": "https://aistudio.google.com",
    "colab": "https://colab.research.google.com",
    "google colab": "https://colab.research.google.com",
    "netflix": "https://www.netflix.com",
    "prime video": "https://www.primevideo.com",
    "spotify web": "https://open.spotify.com",
    "whatsapp web": "https://web.whatsapp.com",
    "instagram": "https://www.instagram.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "reddit": "https://www.reddit.com",
    "linkedin": "https://www.linkedin.com",
    "notion": "https://www.notion.so",
    "leetcode": "https://leetcode.com",
    "stackoverflow": "https://stackoverflow.com",
    "stack overflow": "https://stackoverflow.com",
    "wikipedia": "https://en.wikipedia.org",
    "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com",
    "canva": "https://www.canva.com",
    "figma": "https://www.figma.com",
    "discord web": "https://discord.com/app",
}


def browser_search(
    query: str,
    *,
    engine: str = "google",
    prefer_chrome: bool = True,
    browser: str = "",
) -> dict[str, Any]:
    """Open a new browser tab (in a specific browser if requested) searching Google, YouTube, GitHub, Wikipedia, Reddit, or Amazon."""
    clean_q = re.sub(r"\s+", " ", str(query or "")).strip()
    eng = str(engine or "google").strip().lower()
    bid = normalize_browser_name(browser)
    app_label = MACOS_BROWSER_APPS.get(bid, "") if bid else ""
    enc = urllib.parse.quote_plus(clean_q)
    url_map = {
        "google": f"https://www.google.com/search?q={enc}",
        "youtube": f"https://www.youtube.com/results?search_query={enc}",
        "github": f"https://github.com/search?q={enc}",
        "wikipedia": f"https://en.wikipedia.org/wiki/Special:Search?search={enc}",
        "reddit": f"https://www.reddit.com/search/?q={enc}",
        "amazon": f"https://www.amazon.in/s?k={enc}",
        "maps": f"https://www.google.com/maps/search/{urllib.parse.quote(clean_q)}",
    }
    url = url_map.get(eng, url_map["google"])
    ok, err = open_url_in_chrome_or_default(url, prefer_chrome=prefer_chrome, browser=bid or "")
    eng_label = eng.capitalize() if eng != "github" else "GitHub"
    if eng == "youtube":
        eng_label = "YouTube"
    if ok:
        if app_label:
            ans = f'Opened {app_label} searching {eng_label} for "{clean_q}", sir.'
        else:
            ans = f'Opened a new tab searching {eng_label} for "{clean_q}", sir.'
    else:
        ans = f"Could not open {app_label or 'browser tab'}: {err}"
    return {
        "ok": ok,
        "engine": eng,
        "query": clean_q,
        "url": url,
        "browser": bid or "",
        "browser_label": app_label or eng_label,
        "answer": ans,
        "error": err,
    }


def open_new_chrome_tab(url: str = "", *, browser: str = "") -> dict[str, Any]:
    """Open a fresh tab (blank new tab or specified URL) in the requested macOS browser or Chrome/default."""
    target = str(url or "").strip()
    bid = normalize_browser_name(browser)
    app_label = MACOS_BROWSER_APPS.get(bid, "") if bid else ""

    if target:
        if not re.match(r"^https?://", target, re.IGNORECASE):
            target = f"https://{target}"
        ok, err = open_url_in_chrome_or_default(target, prefer_chrome=True, browser=bid or "")
        if ok:
            ans = (
                f"Opened {target} in {app_label}, sir."
                if app_label
                else f"Opened {target} in a new browser tab, sir."
            )
        else:
            ans = f"Could not open {target} in {app_label or 'your browser'}: {err}"
        return {
            "ok": ok,
            "url": target,
            "browser": bid or "",
            "browser_label": app_label or "Browser",
            "answer": ans,
            "error": err,
        }

    # Blank new tab in the requested browser (or Google Chrome if installed)
    if platform_bridge.is_macos():
        target_app = app_label or ("Google Chrome" if Path("/Applications/Google Chrome.app").is_dir() else "")
        if target_app == "Safari":
            osa = (
                'tell application "Safari"\n'
                "  activate\n"
                "  if (count of windows) = 0 then\n"
                "    make new document\n"
                "  else\n"
                "    tell front window to set current tab to (make new tab at end of tabs)\n"
                "  end if\n"
                "end tell"
            )
            proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=8, check=False)
            if proc.returncode == 0:
                return {
                    "ok": True,
                    "url": "about:newtab",
                    "browser": "safari",
                    "browser_label": "Safari",
                    "answer": "Opened a new Safari tab, sir.",
                    "error": "",
                }
        elif target_app in ("Google Chrome", "Brave Browser", "Microsoft Edge", "Arc", "Opera"):
            osa = (
                f'tell application "{target_app}"\n'
                "  activate\n"
                "  if (count of windows) = 0 then\n"
                "    make new window\n"
                "  else\n"
                "    make new tab at end of tabs of front window\n"
                "  end if\n"
                "end tell"
            )
            proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=8, check=False)
            if proc.returncode == 0:
                ans = f"Opened a new {target_app} tab, sir." if bid else "Opened a new Chrome tab, sir."
                return {
                    "ok": True,
                    "url": "chrome://newtab" if not bid else "about:newtab",
                    "browser": bid or "chrome",
                    "browser_label": target_app,
                    "answer": ans,
                    "error": "",
                }
        if bid:
            ok, err = open_url_in_chrome_or_default("https://www.google.com", prefer_chrome=False, browser=bid)
            return {
                "ok": ok,
                "url": "https://www.google.com",
                "browser": bid,
                "browser_label": app_label,
                "answer": f"Opened a new {app_label} tab, sir." if ok else f"Could not open {app_label}: {err}",
                "error": err,
            }

    ok, err = open_url_in_chrome_or_default("https://www.google.com", prefer_chrome=True)
    return {
        "ok": ok,
        "url": "https://www.google.com",
        "browser": "",
        "browser_label": "Browser",
        "answer": "Opened a new browser tab, sir." if ok else f"Could not open a new browser tab: {err}",
        "error": err,
    }


def _clean_browser_search_query(raw_q: str) -> tuple[str, str, str]:
    """
    Strip trailing fillers ('on it', 'in it', 'there', 'please') and extract any trailing
    search engine ('on youtube', 'on github') or browser ('on brave', 'in safari').
    Returns (clean_query, trailing_engine, trailing_browser).
    """
    q = str(raw_q or "").strip(" .!?\"'")
    trailing_browser = ""
    trailing_engine = ""
    for _ in range(3):
        prev = q
        q = re.sub(
            r"\s+(?:on\s+it|in\s+it|on\s+there|in\s+there|there|for\s+me|please|right\s+now)\s*$",
            "",
            q,
            flags=re.IGNORECASE,
        ).strip(" .!?\"'")
        m_tb = re.search(rf"\s+(?:in|on|using|via|with)\s+(?P<b>{_NAMED_BROWSER_PAT})\s*$", q, re.IGNORECASE)
        if m_tb:
            bid = normalize_browser_name(m_tb.group("b"))
            if bid:
                trailing_browser = trailing_browser or bid
                q = q[: m_tb.start()].strip(" .!?\"'")
        m_te = re.search(
            r"\s+(?:on|in)\s+(?P<e>google|youtube|github|wikipedia|reddit|amazon)\s*$",
            q,
            re.IGNORECASE,
        )
        if m_te:
            trailing_engine = trailing_engine or m_te.group("e").lower()
            q = q[: m_te.start()].strip(" .!?\"'")
        if q == prev:
            break
    return q, trailing_engine, trailing_browser


def detect_browser_action_intent(text: str) -> dict[str, Any] | None:
    """
    Detect natural multi-browser tab, website, and search commands (Brave, Chrome, Safari, Arc, Firefox, Edge, Opera):
      - "open brave and search GTA5 on it"
      - "open brave and search youtube for GTA5"
      - "search for GTA5 on Brave" / "search YouTube for GTA5 in Safari"
      - "open a new chrome/brave/safari tab [and search for <query>]"
      - "open github in Brave" / "open Safari and go to leetcode.com"
      - "search youtube for <query>" / "open github / gmail / chatgpt / https://..."
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    cleaned = _strip_lazy_prefixes(raw)
    if not cleaned:
        return None

    # 0. Browser-first phrasing: "in Brave search for GTA5", "on Safari open github"
    m_br_first = re.match(
        rf"^(?:in|on|using|via)\s+(?P<br>{_NAMED_BROWSER_PAT})[\s,]+(?P<rest>.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_br_first:
        br_id = normalize_browser_name(m_br_first.group("br")) or ""
        rest = m_br_first.group("rest").strip()
        m_bf_search = re.match(
            r"^(?:search(?:\s+(?:on\s+)?(?P<eng>google|youtube|github|wikipedia|reddit|amazon))?(?:\s+(?:for|about))?|google|look\s+up)\s+(?P<q>.+)$",
            rest,
            re.IGNORECASE,
        )
        if m_bf_search:
            q_clean, t_eng, t_br = _clean_browser_search_query(m_bf_search.group("q"))
            if q_clean:
                eng = (m_bf_search.group("eng") or t_eng or "google").lower()
                return {
                    "kind": "browser_search",
                    "engine": eng,
                    "query": q_clean,
                    "browser": br_id or t_br,
                    "prefer_chrome": True,
                }
        m_bf_open = re.match(r"^(?:open|go\s+to|visit|load)\s+(?:the\s+)?(?P<dest>.+?)\s*[.!?]*$", rest, re.IGNORECASE)
        if m_bf_open:
            dest = m_bf_open.group("dest").strip(" .!?\"'")
            d_low = dest.lower()
            if d_low in KNOWN_WEBSITES:
                return {"kind": "new_tab", "url": KNOWN_WEBSITES[d_low], "browser": br_id}
            if re.match(r"^(?:https?://\S+|[a-z0-9-]+\.(?:com|org|net|io|ai|dev|edu|gov|in|co)(?:/\S*)?)$", dest, re.IGNORECASE):
                return {"kind": "new_tab", "url": dest, "browser": br_id}

    # 1. "open a new [brave/chrome/safari/...] tab [in <browser>] and search [for] <query>"
    m_tab_search = re.match(
        rf"^(?:open|start|create)\s+(?:a\s+)?new\s+(?:(?P<br1>{_NAMED_BROWSER_PAT}|browser)\s+)?tab"
        rf"(?:\s+(?:in|on)\s+(?P<br2>{_NAMED_BROWSER_PAT}|browser))?"
        r"(?:\s+(?:and|then|to)\s+|\s*,\s*(?:and\s+|then\s+)?)"
        r"(?:search(?:\s+(?:on\s+)?(?P<eng>google|youtube|github|wikipedia|reddit|amazon))?(?:\s+(?:for|about))?|google|look\s+up)\s+(?P<q>.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_tab_search:
        q_clean, t_eng, t_br = _clean_browser_search_query(m_tab_search.group("q"))
        if q_clean:
            br_id = normalize_browser_name(m_tab_search.group("br1") or m_tab_search.group("br2")) or t_br or ""
            eng = (m_tab_search.group("eng") or t_eng or "google").lower()
            return {"kind": "browser_search", "engine": eng, "query": q_clean, "browser": br_id, "prefer_chrome": True}

    # 2A. "open <browser> and/then/to search [for] <query> [on it]"
    m_br_search = re.match(
        rf"^(?:open|launch|start)\s+(?P<br>{_NAMED_BROWSER_PAT}|browser)"
        r"(?:\s+(?:and|then|to)\s+|\s*,\s*(?:and\s+|then\s+)?)"
        r"(?:search(?:\s+(?:on\s+)?(?P<eng>google|youtube|github|wikipedia|reddit|amazon))?(?:\s+(?:for|about))?|google|look\s+up)\s+(?P<q>.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_br_search:
        q_clean, t_eng, t_br = _clean_browser_search_query(m_br_search.group("q"))
        if q_clean:
            br_id = normalize_browser_name(m_br_search.group("br")) or t_br or ""
            eng = (m_br_search.group("eng") or t_eng or "google").lower()
            return {"kind": "browser_search", "engine": eng, "query": q_clean, "browser": br_id, "prefer_chrome": True}

    # 2B. "open <browser> and go to / open / visit <site or url>"
    m_br_goto = re.match(
        rf"^(?:open|launch|start)\s+(?P<br>{_NAMED_BROWSER_PAT})"
        r"(?:\s+(?:and|then|to)\s+|\s*,\s*(?:and\s+|then\s+)?)"
        r"(?:open|go\s+to|visit|load|navigate\s+to)\s+(?:the\s+)?(?P<dest>.+?)\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_br_goto:
        br_id = normalize_browser_name(m_br_goto.group("br")) or ""
        dest = re.sub(
            r"\s+(?:on\s+it|in\s+it|there|website|site)\s*$",
            "",
            m_br_goto.group("dest").strip(" .!?\"'"),
            flags=re.IGNORECASE,
        ).strip(" .!?\"'")
        if dest:
            d_low = dest.lower()
            if d_low in KNOWN_WEBSITES:
                return {"kind": "new_tab", "url": KNOWN_WEBSITES[d_low], "browser": br_id}
            if re.match(r"^(?:https?://\S+|[a-z0-9-]+\.[a-z]{2,}(?:/\S*)?)$", dest, re.IGNORECASE):
                return {"kind": "new_tab", "url": dest, "browser": br_id}

    # 2C. "search [youtube/github/...] [for] <query> in/on/using <named browser>"
    m_search_in_br = re.match(
        r"^(?:search(?:\s+(?:on\s+)?(?P<eng>google|youtube|github|wikipedia|reddit|amazon))?(?:\s+(?:for|about))?|google|look\s+up)\s+"
        rf"(?P<q>.+?)\s+(?:in|on|using|via)\s+(?P<br>{_NAMED_BROWSER_PAT})\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_search_in_br:
        q_clean, t_eng, _ = _clean_browser_search_query(m_search_in_br.group("q"))
        br_id = normalize_browser_name(m_search_in_br.group("br")) or ""
        if q_clean and br_id:
            eng = (m_search_in_br.group("eng") or t_eng or "google").lower()
            return {"kind": "browser_search", "engine": eng, "query": q_clean, "browser": br_id, "prefer_chrome": True}

    # 3. "open a new [brave/chrome/safari/browser] tab [in <browser>] [to/for <site/url>]"
    m_new_tab = re.match(
        rf"^(?:open|create|start)\s+(?:a\s+)?new\s+(?:(?P<br1>{_NAMED_BROWSER_PAT}|browser)\s+)?tab"
        rf"(?:\s+(?:in|on)\s+(?P<br2>{_NAMED_BROWSER_PAT}|browser))?"
        r"(?:\s+(?:for|to|with|at)\s+(?P<dest>.+))?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_new_tab:
        br_id = normalize_browser_name(m_new_tab.group("br1") or m_new_tab.group("br2")) or ""
        dest = (m_new_tab.group("dest") or "").strip(" .!?")
        if dest:
            m_tail_br = re.search(rf"\s+(?:in|on|using|via)\s+(?P<b3>{_NAMED_BROWSER_PAT})\s*$", dest, re.IGNORECASE)
            if m_tail_br:
                br_id = br_id or (normalize_browser_name(m_tail_br.group("b3")) or "")
                dest = dest[: m_tail_br.start()].strip(" .!?")
        if not dest:
            return {"kind": "new_tab", "url": "", "browser": br_id}
        if dest.lower() in KNOWN_WEBSITES:
            return {"kind": "new_tab", "url": KNOWN_WEBSITES[dest.lower()], "browser": br_id}
        if re.match(r"^(?:https?://|[a-z0-9-]+\.[a-z]{2,})", dest, re.IGNORECASE):
            return {"kind": "new_tab", "url": dest, "browser": br_id}
        return {"kind": "browser_search", "engine": "google", "query": dest, "browser": br_id, "prefer_chrome": True}

    # 4. "open youtube/github/reddit/wikipedia/amazon and search [for] <query>" or "search youtube for <query>"
    m_site_search = re.match(
        r"^(?:(?:open\s+(?P<eng1>youtube|github|wikipedia|reddit|amazon)\s+(?:and|to)\s+)?search(?:\s+(?:on\s+)?(?P<eng2>youtube|github|wikipedia|reddit|amazon))?\s+(?:for\s+)?)(?P<q>.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_site_search:
        eng = (m_site_search.group("eng1") or m_site_search.group("eng2") or "").lower()
        if eng:
            q_clean, _, t_br = _clean_browser_search_query(m_site_search.group("q"))
            if q_clean:
                return {"kind": "browser_search", "engine": eng, "query": q_clean, "browser": t_br, "prefer_chrome": True}

    # 5. "open <known website or explicit domain/URL> [in <browser>]"
    m_open_site = re.match(
        r"^(?:open|go\s+to|visit|launch)\s+(?:the\s+)?(?P<target>.+?)"
        r"(?:\s+(?:website|site))?"
        rf"(?:\s+(?:in|on|using|via)\s+(?P<br>{_NAMED_BROWSER_PAT}|browser))?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_open_site:
        target = m_open_site.group("target").strip(" .!?")
        br_id = normalize_browser_name(m_open_site.group("br")) or ""
        t_low = target.lower()
        if t_low in KNOWN_WEBSITES:
            return {"kind": "new_tab", "url": KNOWN_WEBSITES[t_low], "browser": br_id}
        if re.match(r"^(?:https?://\S+|[a-z0-9-]+\.(?:com|org|net|io|ai|dev|edu|gov|in|co)(?:/\S*)?)$", target, re.IGNORECASE):
            return {"kind": "new_tab", "url": target, "browser": br_id}

    return None


# ---------------------------------------------------------------------------
# 3. Universal App Launcher & Closer (macOS & Windows)
# ---------------------------------------------------------------------------

MACOS_APP_ALIASES: dict[str, str] = {
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "safari": "Safari",
    "firefox": "Firefox",
    "brave": "Brave Browser",
    "brave browser": "Brave Browser",
    "arc": "Arc",
    "arc browser": "Arc",
    "opera": "Opera",
    "edge": "Microsoft Edge",
    "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "visual studio code": "Visual Studio Code",
    "code": "Visual Studio Code",
    "terminal": "Terminal",
    "iterm": "iTerm",
    "finder": "Finder",
    "notes": "Notes",
    "apple notes": "Notes",
    "calculator": "Calculator",
    "settings": "System Settings",
    "system settings": "System Settings",
    "system preferences": "System Settings",
    "spotify": "Spotify",
    "music": "Music",
    "apple music": "Music",
    "whatsapp": "WhatsApp",
    "discord": "Discord",
    "slack": "Slack",
    "notion": "Notion",
    "mail": "Mail",
    "apple mail": "Mail",
    "calendar": "Calendar",
    "reminders": "Reminders",
    "messages": "Messages",
    "facetime": "FaceTime",
    "photos": "Photos",
    "preview": "Preview",
    "activity monitor": "Activity Monitor",
    "steam": "Steam",
    "zoom": "zoom.us",
    "obsidian": "Obsidian",
    "figma": "Figma",
    "xcode": "Xcode",
}

WINDOWS_APP_ALIASES: dict[str, str] = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "firefox": "firefox",
    "vs code": "code",
    "vscode": "code",
    "visual studio code": "code",
    "code": "code",
    "terminal": "wt",
    "command prompt": "cmd",
    "cmd": "cmd",
    "powershell": "powershell",
    "file explorer": "explorer",
    "explorer": "explorer",
    "finder": "explorer",
    "notepad": "notepad",
    "notes": "notepad",
    "calculator": "calc",
    "settings": "ms-settings:",
    "system settings": "ms-settings:",
    "task manager": "taskmgr",
    "activity monitor": "taskmgr",
    "spotify": "spotify:",
    "whatsapp": "whatsapp:",
    "discord": "discord",
    "paint": "mspaint",
    "snipping tool": "snippingtool",
    "mail": "mailto:",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "steam": "steam:",
}


def open_application(app_name: str) -> dict[str, Any]:
    """Launch a desktop application cleanly on macOS or Windows."""
    raw = re.sub(r"\s+", " ", str(app_name or "")).strip(" .!?\"'")
    if not raw:
        return {"ok": False, "error": "Application name is required."}
    low = raw.lower()

    if platform_bridge.is_macos():
        resolved = MACOS_APP_ALIASES.get(low)
        if not resolved:
            # Fuzzy match inside /Applications & /System/Applications
            for app_dir in (Path("/Applications"), Path("/System/Applications"), Path.home() / "Applications"):
                if not app_dir.is_dir():
                    continue
                for entry in app_dir.iterdir():
                    if entry.suffix.lower() == ".app":
                        stem = entry.stem
                        if stem.lower() == low or low in stem.lower():
                            resolved = stem
                            break
                if resolved:
                    break
        target = resolved or raw
        proc = subprocess.run(["open", "-a", target], capture_output=True, text=True, timeout=10, check=False)
        if proc.returncode == 0:
            return {"ok": True, "app": target, "answer": f"Opened {target}, sir."}
        err = (proc.stderr or proc.stdout or f"Could not find application '{target}'.").strip()
        return {"ok": False, "app": target, "answer": f"I could not find or open {target}, sir.", "error": err}

    if platform_bridge.is_windows():
        target = WINDOWS_APP_ALIASES.get(low, raw)
        if target.endswith(":"):
            ok, err = platform_bridge.open_url_cross_platform(target)
            return {
                "ok": ok,
                "app": raw,
                "answer": f"Opened {raw}, sir." if ok else f"Could not open {raw}: {err}",
                "error": err,
            }
        exe = platform_bridge.find_cli_binary(target)
        if exe:
            try:
                subprocess.Popen([exe], close_fds=True)
                return {"ok": True, "app": raw, "answer": f"Opened {raw}, sir."}
            except Exception as exc:
                return {"ok": False, "app": raw, "error": str(exc), "answer": f"Could not open {raw}, sir."}
        # Try Windows Start-Process fallback (resolves App Paths registry & Start Menu shortcuts)
        safe = target.replace("'", "''")
        ok, _, stderr = platform_bridge._run_powershell(f"Start-Process '{safe}'", timeout=8.0)
        return {
            "ok": ok,
            "app": raw,
            "answer": f"Opened {raw}, sir." if ok else f"I could not find or open {raw}, sir.",
            "error": stderr,
        }

    exe = shutil.which(low)
    if exe:
        subprocess.Popen([exe], close_fds=True)
        return {"ok": True, "app": raw, "answer": f"Opened {raw}, sir."}
    return {"ok": False, "app": raw, "answer": f"Could not open {raw}, sir.", "error": "Unsupported platform."}


def close_application(app_name: str) -> dict[str, Any]:
    """Politely quit a running desktop application (invoked ONLY after Tier 3 user confirmation!)."""
    raw = re.sub(r"\s+", " ", str(app_name or "")).strip(" .!?\"'")
    if not raw:
        return {"ok": False, "error": "Application name is required."}
    low = raw.lower()

    if platform_bridge.is_macos():
        target = MACOS_APP_ALIASES.get(low, raw)
        safe = target.replace('"', '\\"')
        proc = subprocess.run(
            ["osascript", "-e", f'tell application "{safe}" to quit'],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0:
            return {"ok": True, "app": target, "answer": f"Closed {target}, sir."}
        return {"ok": False, "app": target, "error": proc.stderr.strip(), "answer": f"Could not close {target}, sir."}

    if platform_bridge.is_windows():
        proc_name = WINDOWS_APP_ALIASES.get(low, low).rstrip(":")
        safe = re.sub(r"[^A-Za-z0-9_.\-]", "", proc_name)
        ok, _, stderr = platform_bridge._run_powershell(
            f"Get-Process -Name '{safe}' -ErrorAction SilentlyContinue | ForEach-Object {{ $_.CloseMainWindow() | Out-Null }}",
            timeout=8.0,
        )
        return {
            "ok": ok,
            "app": raw,
            "answer": f"Requested {raw} to close, sir." if ok else f"Could not close {raw}, sir.",
            "error": stderr,
        }

    return {"ok": False, "app": raw, "error": "Unsupported OS."}


def detect_app_intent(text: str) -> dict[str, str] | None:
    """Detect simple 'open <app>' / 'close <app>' intents without hijacking web/mail/study commands."""
    raw = str(text or "").strip()
    if not raw:
        return None
    cleaned = re.sub(
        r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)\b[\s,:]*",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()
    m_open = re.match(r"^(?:open|launch|start)\s+(?:the\s+)?(?P<app>[A-Za-z0-9][A-Za-z0-9 .+\-]{1,40})(?:\s+app)?\s*[.!?]*$", cleaned, re.IGNORECASE)
    if m_open:
        cand = m_open.group("app").strip()
        low = cand.lower()
        # Don't hijack browser sites, "my emails", "google for ...", "a new tab"
        if low in KNOWN_WEBSITES or low.startswith(("my ", "a ", "the ", "google for ", "new ")):
            return None
        if low in MACOS_APP_ALIASES or low in WINDOWS_APP_ALIASES or re.search(r"\bapp\b", cleaned, re.IGNORECASE):
            return {"action": "open_app", "app": cand}
    m_close = re.match(r"^(?:close|quit|exit)\s+(?:the\s+)?(?P<app>[A-Za-z0-9][A-Za-z0-9 .+\-]{1,40})(?:\s+app)?\s*[.!?]*$", cleaned, re.IGNORECASE)
    if m_close:
        cand = m_close.group("app").strip()
        low = cand.lower()
        if low not in ("it", "this", "that", "drawer", "panel", "tab"):
            return {"action": "close_app", "app": cand}
    return None


# ---------------------------------------------------------------------------
# 4. Hardware & System Controls (Volume, Dark Mode, Screenshot, Stats, Lock)
# ---------------------------------------------------------------------------


def get_volume_state() -> dict[str, Any]:
    if platform_bridge.is_macos():
        proc = subprocess.run(
            ["osascript", "-e", "set s to get volume settings\nreturn (output volume of s as text) & \"|\" & (output muted of s as text)"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and "|" in (proc.stdout or ""):
            vol_s, mute_s = proc.stdout.strip().split("|", 1)
            return {"ok": True, "volume": int(float(vol_s)), "muted": mute_s.strip().lower() == "true"}
    return {"ok": False, "volume": 50, "muted": False}


def set_volume(level: int | None = None, *, delta: int | None = None, muted: bool | None = None) -> dict[str, Any]:
    """Set or adjust system master volume (or mute/unmute) across macOS & Windows, returning previous state for undo."""
    prev = get_volume_state()
    prev_vol = int(prev.get("volume", 50))
    prev_muted = bool(prev.get("muted", False))

    if platform_bridge.is_macos():
        if muted is not None:
            flag = "true" if muted else "false"
            proc = subprocess.run(["osascript", "-e", f"set volume output muted {flag}"], capture_output=True, text=True, timeout=5, check=False)
            ok = proc.returncode == 0
            return {
                "ok": ok,
                "previous": {"volume": prev_vol, "muted": prev_muted},
                "muted": muted,
                "answer": ("Muted system audio, sir." if muted else "Unmuted system audio, sir.") if ok else "Could not change mute state.",
            }
        target = prev_vol + int(delta) if delta is not None else int(level if level is not None else 50)
        target = max(0, min(100, target))
        proc = subprocess.run(["osascript", "-e", f"set volume output volume {target}"], capture_output=True, text=True, timeout=5, check=False)
        ok = proc.returncode == 0
        return {
            "ok": ok,
            "previous": {"volume": prev_vol, "muted": prev_muted},
            "volume": target,
            "answer": f"Set system volume to {target} percent, sir." if ok else "Could not adjust system volume.",
        }

    if platform_bridge.is_windows():
        if muted is not None:
            ok = _send_windows_vk(0xAD)  # VK_VOLUME_MUTE
            return {
                "ok": ok,
                "previous": {"volume": prev_vol, "muted": prev_muted},
                "muted": muted,
                "answer": ("Toggled mute on Windows, sir." if ok else "Could not toggle mute on Windows."),
            }
        if delta is not None:
            steps = max(1, min(25, abs(int(delta)) // 2))
            vk = 0xAF if int(delta) > 0 else 0xAE
            ok = all(_send_windows_vk(vk) for _ in range(steps))
            direction = "up" if int(delta) > 0 else "down"
            return {"ok": ok, "previous": {"volume": prev_vol, "muted": prev_muted}, "answer": f"Turned volume {direction}, sir."}
        target = max(0, min(100, int(level if level is not None else 50)))
        # Reset to 0 then step up in 2% increments via native Win32 keys (zero external deps)
        for _ in range(50):
            _send_windows_vk(0xAE)
        for _ in range(target // 2):
            _send_windows_vk(0xAF)
        return {
            "ok": True,
            "previous": {"volume": prev_vol, "muted": prev_muted},
            "volume": target,
            "answer": f"Set Windows volume to approximately {target} percent, sir.",
        }

    return {"ok": False, "answer": "System volume control is supported on macOS and Windows."}


def toggle_dark_mode(enable: bool | None = None) -> dict[str, Any]:
    """Toggle or set macOS / Windows Dark Mode, returning previous state for Tier 2 undo."""
    if platform_bridge.is_macos():
        prev_proc = subprocess.run(
            ["osascript", "-e", 'tell application "System Events" to tell appearance preferences to get dark mode'],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        prev_dark = (prev_proc.stdout or "").strip().lower() == "true"
        new_dark = (not prev_dark) if enable is None else bool(enable)
        flag = "true" if new_dark else "false"
        proc = subprocess.run(
            ["osascript", "-e", f'tell application "System Events" to tell appearance preferences to set dark mode to {flag}'],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        ok = proc.returncode == 0
        mode_word = "Dark Mode" if new_dark else "Light Mode"
        return {
            "ok": ok,
            "previous_dark": prev_dark,
            "dark_mode": new_dark,
            "answer": f"Switched macOS to {mode_word}, sir." if ok else "Could not toggle Dark Mode.",
        }

    if platform_bridge.is_windows():
        reg_path = r"HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ok_r, out_r, _ = platform_bridge._run_powershell(
            f"(Get-ItemProperty -Path '{reg_path}' -Name AppsUseLightTheme -ErrorAction SilentlyContinue).AppsUseLightTheme",
            timeout=6.0,
        )
        prev_dark = (out_r.strip() == "0") if ok_r else True
        new_dark = (not prev_dark) if enable is None else bool(enable)
        val = 0 if new_dark else 1
        ok_w, _, err_w = platform_bridge._run_powershell(
            f"Set-ItemProperty -Path '{reg_path}' -Name AppsUseLightTheme -Value {val}; "
            f"Set-ItemProperty -Path '{reg_path}' -Name SystemUsesLightTheme -Value {val}",
            timeout=6.0,
        )
        mode_word = "Dark Mode" if new_dark else "Light Mode"
        return {
            "ok": ok_w,
            "previous_dark": prev_dark,
            "dark_mode": new_dark,
            "answer": f"Switched Windows to {mode_word}, sir." if ok_w else f"Could not toggle Dark Mode: {err_w}",
        }

    return {"ok": False, "answer": "Dark Mode switching is supported on macOS and Windows."}


def take_screenshot(save_dir: Path | None = None) -> dict[str, Any]:
    """Capture a full-screen PNG screenshot to Desktop (Tier 2 undoable via Trash/Recycle Bin)."""
    dest_dir = Path(save_dir) if save_dir is not None else (Path.home() / "Desktop")
    dest_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = dest_dir / f"JARVIS_Screenshot_{ts}.png"

    if platform_bridge.is_macos():
        proc = subprocess.run(["/usr/sbin/screencapture", "-x", str(out_path)], capture_output=True, text=True, timeout=10, check=False)
        ok = proc.returncode == 0 and out_path.is_file()
        return {
            "ok": ok,
            "path": str(out_path) if ok else "",
            "answer": f"Saved a screenshot to Desktop ({out_path.name}), sir." if ok else "Could not capture screenshot (check macOS Screen Recording permission).",
            "error": proc.stderr.strip(),
        }

    if platform_bridge.is_windows():
        safe = str(out_path).replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms\n"
            "Add-Type -AssemblyName System.Drawing\n"
            "$bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds\n"
            "$bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height\n"
            "$gfx = [System.Drawing.Graphics]::FromImage($bmp)\n"
            "$gfx.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)\n"
            f"$bmp.Save('{safe}', [System.Drawing.Imaging.ImageFormat]::Png)\n"
            "$gfx.Dispose(); $bmp.Dispose()\n"
            "Write-Output 'OK'\n"
        )
        ok, stdout, err = platform_bridge._run_powershell(ps, timeout=12.0)
        saved = ok and "OK" in stdout and out_path.is_file()
        return {
            "ok": saved,
            "path": str(out_path) if saved else "",
            "answer": f"Saved a screenshot to Desktop ({out_path.name}), sir." if saved else f"Could not capture screenshot: {err}",
            "error": err,
        }

    return {"ok": False, "path": "", "answer": "Screenshot capture is supported on macOS and Windows."}


def capture_screen_jpeg_b64() -> dict[str, Any]:
    """
    Capture the current screen into a compact temporary JPEG (max 1600px wide),
    return base64 string, and immediately delete the temp file so nothing lingers on disk.
    """
    with tempfile.TemporaryDirectory(prefix="jarvis_vision_") as td:
        tmp_jpg = Path(td) / "screen.jpg"
        if platform_bridge.is_macos():
            proc = subprocess.run(
                ["/usr/sbin/screencapture", "-x", "-t", "jpg", str(tmp_jpg)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode != 0 or not tmp_jpg.is_file():
                return {
                    "ok": False,
                    "error": (
                        "Could not capture screen. Grant Screen Recording permission in "
                        "System Settings > Privacy & Security > Screen Recording."
                    ),
                }
            # Resize down to max 1600px width for fast, low-token multimodal upload
            if Path("/usr/bin/sips").is_file():
                subprocess.run(["/usr/bin/sips", "-Z", "1600", str(tmp_jpg)], capture_output=True, check=False, timeout=8)
            b64 = base64.b64encode(tmp_jpg.read_bytes()).decode("ascii")
            return {"ok": True, "mime_type": "image/jpeg", "data_b64": b64, "size_kb": round(tmp_jpg.stat().st_size / 1024, 1)}

        if platform_bridge.is_windows():
            safe = str(tmp_jpg).replace("'", "''")
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms\n"
                "Add-Type -AssemblyName System.Drawing\n"
                "$bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds\n"
                "$bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height\n"
                "$gfx = [System.Drawing.Graphics]::FromImage($bmp)\n"
                "$gfx.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)\n"
                f"$bmp.Save('{safe}', [System.Drawing.Imaging.ImageFormat]::Jpeg)\n"
                "$gfx.Dispose(); $bmp.Dispose()\n"
                "Write-Output 'OK'\n"
            )
            ok, stdout, err = platform_bridge._run_powershell(ps, timeout=12.0)
            if not ok or "OK" not in stdout or not tmp_jpg.is_file():
                return {"ok": False, "error": f"Windows screen capture failed: {err}"}
            b64 = base64.b64encode(tmp_jpg.read_bytes()).decode("ascii")
            return {"ok": True, "mime_type": "image/jpeg", "data_b64": b64, "size_kb": round(tmp_jpg.stat().st_size / 1024, 1)}

    return {"ok": False, "error": "Screen capture is supported on macOS and Windows."}


def get_system_stats() -> dict[str, Any]:
    """Return battery, disk, CPU load, and memory telemetry across macOS & Windows."""
    stats: dict[str, Any] = {"platform": platform_bridge.current_platform()}
    try:
        du = shutil.disk_usage(str(Path.home()))
        stats["disk_total_gb"] = round(du.total / (1024 ** 3), 1)
        stats["disk_free_gb"] = round(du.free / (1024 ** 3), 1)
        stats["disk_used_pct"] = round(((du.total - du.free) / max(du.total, 1)) * 100.0, 1)
    except Exception:
        pass

    if platform_bridge.is_macos():
        try:
            batt = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=4, check=False)
            m_pct = re.search(r"(\d+)%", batt.stdout or "")
            if m_pct:
                stats["battery_pct"] = int(m_pct.group(1))
                low_b = (batt.stdout or "").lower()
                stats["charging"] = ("charging" in low_b and "discharging" not in low_b) or ("ac power" in low_b and "charged" in low_b)
        except Exception:
            pass
        try:
            load1, _, _ = os.getloadavg()
            cores = os.cpu_count() or 1
            stats["cpu_load_1m"] = round(load1, 2)
            stats["cpu_cores"] = cores
        except Exception:
            pass
        try:
            mem_b = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=3, check=False)
            if mem_b.returncode == 0 and mem_b.stdout.strip().isdigit():
                stats["ram_total_gb"] = round(int(mem_b.stdout.strip()) / (1024 ** 3), 1)
        except Exception:
            pass
    elif platform_bridge.is_windows():
        ps = (
            "$os = Get-CimInstance Win32_OperatingSystem\n"
            "$cpu = Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average\n"
            "$bat = Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue | Select-Object -First 1\n"
            "[pscustomobject]@{\n"
            "  ram_total_gb = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)\n"
            "  ram_free_gb  = [math]::Round($os.FreePhysicalMemory / 1MB, 1)\n"
            "  cpu_pct      = [math]::Round($cpu.Average, 1)\n"
            "  battery_pct  = if ($bat) { [int]$bat.EstimatedChargeRemaining } else { $null }\n"
            "  charging     = if ($bat) { $bat.BatteryStatus -eq 2 } else { $null }\n"
            "} | ConvertTo-Json -Compress\n"
        )
        ok, stdout, _ = platform_bridge._run_powershell(ps, timeout=8.0)
        if ok and stdout:
            try:
                stats.update({k: v for k, v in json.loads(stdout).items() if v is not None})
            except Exception:
                pass

    parts: list[str] = []
    if "battery_pct" in stats:
        chg = " (charging)" if stats.get("charging") else ""
        parts.append(f"battery is at {stats['battery_pct']}%{chg}")
    if "cpu_pct" in stats:
        parts.append(f"CPU load is {stats['cpu_pct']}%")
    elif "cpu_load_1m" in stats:
        parts.append(f"CPU load average is {stats['cpu_load_1m']} across {stats.get('cpu_cores', 1)} cores")
    if "ram_free_gb" in stats and "ram_total_gb" in stats:
        parts.append(f"{stats['ram_free_gb']} GB of {stats['ram_total_gb']} GB RAM free")
    elif "ram_total_gb" in stats:
        parts.append(f"{stats['ram_total_gb']} GB total memory")
    if "disk_free_gb" in stats:
        parts.append(f"{stats['disk_free_gb']} GB of {stats['disk_total_gb']} GB storage free")
    spoken = "System status, sir: " + ", ".join(parts) + "." if parts else "System diagnostics retrieved, sir."
    return {"ok": True, "stats": stats, "answer": spoken}


def lock_screen() -> dict[str, Any]:
    """Lock the user's computer screen (invoked ONLY after Tier 3 user confirmation!)."""
    if platform_bridge.is_macos():
        proc = subprocess.run(
            ["osascript", "-e", 'tell application "System Events" to keystroke "q" using {control down, command down}'],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            subprocess.run(["pmset", "displaysleepnow"], capture_output=True, check=False, timeout=5)
        return {"ok": True, "answer": "Locking your Mac screen now, sir."}

    if platform_bridge.is_windows():
        proc = subprocess.run(["rundll32.exe", "user32.dll,LockWorkStation"], capture_output=True, check=False, timeout=5)
        return {"ok": proc.returncode == 0, "answer": "Locking your Windows PC now, sir."}

    return {"ok": False, "answer": "Screen lock is supported on macOS and Windows."}


# ---------------------------------------------------------------------------
# 5. Clipboard & Safe Scoped Local File Search/Open
# ---------------------------------------------------------------------------

_FORBIDDEN_FILE_PAT = re.compile(
    r"(?:^|[/\\])(?:\.ssh|\.aws|\.gnupg|\.env|keychain|id_rsa|id_ed25519|"
    r"config\.json|contacts\.json|aliases\.json|jarvis_state\.db[^/\\]*|"
    r"youtube_client_secret\.json|youtube_token\.json|[^/\\]+\.pem|[^/\\]+\.key|[^/\\]+\.p12)(?:$|[/\\])",
    re.IGNORECASE,
)


def read_clipboard(max_chars: int = 4000) -> dict[str, Any]:
    """Read plain text from the OS clipboard across macOS & Windows."""
    if platform_bridge.is_macos():
        proc = subprocess.run(["/usr/bin/pbpaste"], capture_output=True, text=True, timeout=5, check=False)
        txt = (proc.stdout or "")[:max_chars]
        return {"ok": proc.returncode == 0, "text": txt, "empty": not bool(txt.strip())}
    if platform_bridge.is_windows():
        ok, stdout, err = platform_bridge._run_powershell("Get-Clipboard -Raw", timeout=5.0)
        txt = (stdout or "")[:max_chars]
        return {"ok": ok, "text": txt, "empty": not bool(txt.strip()), "error": err}
    return {"ok": False, "text": "", "empty": True, "error": "Clipboard reading is supported on macOS and Windows."}


def _is_safe_user_path(path: Path) -> bool:
    resolved = path.resolve()
    raw = str(resolved)
    if _FORBIDDEN_FILE_PAT.search(raw):
        return False
    allowed_roots = [
        (Path.home() / "Desktop").resolve(),
        (Path.home() / "Downloads").resolve(),
        (Path.home() / "Documents").resolve(),
        (Path.home() / "Movies").resolve(),
        (Path.home() / "Pictures").resolve(),
        (Path.home() / "Music").resolve(),
        (PROJECT_ROOT / "study_docs").resolve(),
        (PROJECT_ROOT / "notes").resolve(),
    ]
    for root in allowed_roots:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


_SAFE_NAMED_DIRS: dict[str, str] = {
    "desktop": "Desktop",
    "downloads": "Downloads",
    "download": "Downloads",
    "documents": "Documents",
    "docs": "Documents",
    "movies": "Movies",
    "pictures": "Pictures",
    "photos": "Pictures",
    "music": "Music",
}

_FILE_TYPE_EXTENSIONS: dict[str, set[str]] = {
    "pdf": {".pdf"},
    "pdfs": {".pdf"},
    "image": {".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif", ".svg"},
    "images": {".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif", ".svg"},
    "photo": {".png", ".jpg", ".jpeg", ".heic", ".webp"},
    "photos": {".png", ".jpg", ".jpeg", ".heic", ".webp"},
    "screenshot": {".png", ".jpg", ".jpeg"},
    "screenshots": {".png", ".jpg", ".jpeg"},
    "video": {".mp4", ".mov", ".mkv", ".webm", ".avi"},
    "videos": {".mp4", ".mov", ".mkv", ".webm", ".avi"},
    "audio": {".mp3", ".m4a", ".wav", ".aac", ".flac"},
    "doc": {".doc", ".docx", ".pages", ".rtf", ".txt", ".md"},
    "docs": {".doc", ".docx", ".pages", ".rtf", ".txt", ".md"},
    "document": {".doc", ".docx", ".pages", ".rtf", ".txt", ".md", ".pdf"},
    "documents": {".doc", ".docx", ".pages", ".rtf", ".txt", ".md", ".pdf"},
    "word": {".doc", ".docx"},
    "ppt": {".ppt", ".pptx", ".key"},
    "slides": {".ppt", ".pptx", ".key"},
    "excel": {".xls", ".xlsx", ".csv", ".numbers"},
    "sheet": {".xls", ".xlsx", ".csv", ".numbers"},
    "zip": {".zip", ".tar", ".gz", ".rar", ".7z", ".dmg"},
    "archive": {".zip", ".tar", ".gz", ".rar", ".7z", ".dmg"},
    "code": {".py", ".js", ".ts", ".tsx", ".jsx", ".swift", ".c", ".cpp", ".h", ".java", ".go", ".rs", ".html", ".css", ".json"},
    "python": {".py"},
    "text": {".txt", ".md"},
    "markdown": {".md"},
}


def _sanitize_single_name(name: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(name or "")).strip(" .")
    clean = re.sub(r"\s+", " ", clean)
    if clean in ("", ".", ".."):
        return ""
    return clean[:120]


def _resolve_safe_directory(location: str = "", *, create_if_subpath: bool = False) -> Path | None:
    """
    Resolve a spoken/typed folder reference ('Desktop', 'the Downloads folder', 'COLLEGE', 'Desktop/COLLEGE/OS')
    strictly inside allowed macOS user directories (Desktop, Downloads, Documents, Movies, Pictures, Music).
    """
    raw = str(location or "").strip(" \t\r\n.,!?\"'")
    raw = re.sub(r"^(?:in|on|inside|into|to|under|from)\s+", "", raw, flags=re.IGNORECASE).strip()
    raw = re.sub(r"^(?:my|the|this)\s+", "", raw, flags=re.IGNORECASE).strip()
    raw = re.sub(r"\s+(?:folder|directory)$", "", raw, flags=re.IGNORECASE).strip()
    raw = re.sub(r"^(?:my|the|this)\s+", "", raw, flags=re.IGNORECASE).strip()
    if not raw:
        return (Path.home() / "Desktop").resolve()

    low = raw.lower()
    if low in _SAFE_NAMED_DIRS:
        return (Path.home() / _SAFE_NAMED_DIRS[low]).resolve()
    if low in ("study", "study_docs"):
        return (PROJECT_ROOT / "study_docs").resolve()

    if os.path.isabs(raw) or raw.startswith("/"):
        cand = Path(raw).expanduser().resolve()
        if _is_safe_user_path(cand) and (cand.is_dir() or create_if_subpath):
            return cand
        return None

    # Handle explicit nested path like "Desktop/COLLEGE/OS" or "~/Desktop/Hackathon"
    if raw.startswith("~/"):
        cand = Path(raw).expanduser().resolve()
        return cand if _is_safe_user_path(cand) else None

    if "/" in raw:
        parts = [p.strip() for p in raw.split("/") if p.strip()]
        if parts and parts[0].lower() in _SAFE_NAMED_DIRS:
            base = Path.home() / _SAFE_NAMED_DIRS[parts[0].lower()]
            safe_parts = [_sanitize_single_name(p) for p in parts[1:]]
            if all(safe_parts):
                cand = (base.joinpath(*safe_parts)).resolve()
                if _is_safe_user_path(cand) and (cand.is_dir() or create_if_subpath):
                    return cand

    # Search existing named folders directly inside Desktop, Documents, Downloads (case-insensitive)
    for root_name in ("Desktop", "Documents", "Downloads"):
        root = Path.home() / root_name
        if not root.is_dir():
            continue
        try:
            for entry in root.iterdir():
                if entry.is_dir() and not entry.name.startswith(".") and _is_safe_user_path(entry):
                    if entry.name.lower() == low:
                        return entry.resolve()
        except Exception:
            continue
    # Partial folder-name match inside Desktop, Documents, Downloads
    for root_name in ("Desktop", "Documents", "Downloads"):
        root = Path.home() / root_name
        if not root.is_dir():
            continue
        try:
            for entry in root.iterdir():
                if entry.is_dir() and not entry.name.startswith(".") and _is_safe_user_path(entry):
                    if low in entry.name.lower():
                        return entry.resolve()
        except Exception:
            continue

    if create_if_subpath:
        safe_leaf = _sanitize_single_name(raw)
        if safe_leaf:
            cand = (Path.home() / "Desktop" / safe_leaf).resolve()
            if _is_safe_user_path(cand):
                return cand
    return None


def _entry_metadata(p: Path) -> dict[str, Any]:
    try:
        st = p.stat()
        size_kb = round(st.st_size / 1024.0, 1) if p.is_file() else 0.0
        mtime = st.st_mtime
        mtime_iso = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
    except Exception:
        size_kb = 0.0
        mtime = 0.0
        mtime_iso = ""
    return {
        "name": p.name,
        "path": str(p),
        "parent": p.parent.name,
        "is_dir": p.is_dir(),
        "size_kb": size_kb,
        "mtime": mtime,
        "mtime_iso": mtime_iso,
    }


def _collapse_spaced_acronyms(text: str) -> str:
    """Collapse spoken spelled-out letter sequences like 'g o w' -> 'gow' or 'd s a' -> 'dsa'."""
    return re.sub(
        r"\b[A-Za-z](?:\s+[A-Za-z]){1,5}\b",
        lambda m: re.sub(r"\s+", "", m.group(0)),
        str(text or ""),
    )


def _tokens_match_name(query: str, name: str) -> bool:
    q_raw = _collapse_spaced_acronyms(str(query or ""))
    q = re.sub(r"[_\-\.\s]+", " ", q_raw.lower()).strip()
    n = re.sub(r"[_\-\.\s]+", " ", str(name or "").lower()).strip()
    if not q:
        return True
    if q in n:
        return True
    # Compact alphanumeric match: "God of War" matches "GodOfWar", "g o w" matches "GoW.exe"
    q_compact = re.sub(r"[^a-z0-9]+", "", q)
    n_compact = re.sub(r"[^a-z0-9]+", "", n)
    if len(q_compact) >= 2 and q_compact in n_compact:
        return True
    toks = [t for t in q.split() if len(t) >= 2 and t not in ("the", "my", "file", "folder", "called", "named")]
    return bool(toks) and all(t in n for t in toks)


def search_mac_files(
    query: str = "",
    folder: str = "",
    file_type: str = "",
    recent_only: bool = False,
    limit: int = 10,
) -> dict[str, Any]:
    """
    Fast Mac-wide Spotlight (mdfind) + bounded recursive walk across safe user folders.
    NEVER touches credentials, hidden files, or system paths.
    """
    clean_q = _collapse_spaced_acronyms(str(query or "").strip(" \t\r\n.,!?\"'"))
    ft_low = str(file_type or "").strip().lower()
    want_dirs_only = ft_low in ("folder", "folders", "dir", "directory", "directories")
    want_files_only = ft_low in ("file_only", "files_only", "only_files")
    allowed_exts = _FILE_TYPE_EXTENSIONS.get(ft_low)

    roots: list[Path] = []
    if folder:
        resolved = _resolve_safe_directory(folder)
        if resolved and resolved.is_dir():
            roots = [resolved]
        else:
            return {
                "ok": False,
                "files": [],
                "answer": f'I could not find a folder named "{folder}" in your Mac user directories, sir.',
                "error": "Folder not found.",
            }
    else:
        for nm in ("Desktop", "Downloads", "Documents", "Movies", "Pictures", "Music"):
            d = Path.home() / nm
            if d.is_dir():
                roots.append(d.resolve())

    found_paths: dict[str, Path] = {}

    # Pass 1: Native macOS Spotlight (mdfind) — sub-200ms index query when searching by keyword
    if platform_bridge.is_macos() and Path("/usr/bin/mdfind").is_file() and clean_q and not recent_only:
        safe_md_q = clean_q.replace("\\", "").replace('"', "").replace("'", "")
        compact_md_q = re.sub(r"[^A-Za-z0-9]+", "", safe_md_q)
        md_expr = f'kMDItemFSName == "*{safe_md_q}*"cdw'
        if len(compact_md_q) >= 2 and compact_md_q.lower() != safe_md_q.lower():
            md_expr = f'({md_expr} || kMDItemFSName == "*{compact_md_q}*"cdw)'
        for rdir in roots[:4]:
            try:
                proc = subprocess.run(
                    ["/usr/bin/mdfind", "-onlyin", str(rdir), md_expr],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                for line in (proc.stdout or "").splitlines():
                    p = Path(line.strip())
                    if not p.exists() or any(part.startswith(".") for part in p.parts):
                        continue
                    if not _is_safe_user_path(p):
                        continue
                    if "/node_modules/" in str(p) or "/.venv/" in str(p) or "/.git/" in str(p):
                        continue
                    found_paths[str(p.resolve())] = p.resolve()
            except Exception:
                continue

    # Pass 2: Fast bounded filesystem walk with a PER-ROOT budget (so a busy Desktop never starves Downloads/Documents)
    skip_dirs = {"node_modules", ".git", ".venv", "__pycache__", "build", "dist", ".next", "Pods", "DerivedData"}
    max_depth = 1 if (recent_only and folder) else 4
    for rdir in roots:
        base_depth = len(rdir.parts)
        walked_root = 0
        try:
            for cur_root, dirnames, filenames in os.walk(rdir):
                cur_p = Path(cur_root)
                depth = len(cur_p.parts) - base_depth
                dirnames[:] = [
                    d for d in dirnames
                    if not d.startswith(".") and d not in skip_dirs and not d.endswith(".app") and not d.endswith(".photoslibrary")
                ]
                if depth > max_depth or walked_root > 2500:
                    dirnames[:] = []
                    continue
                if not want_files_only:
                    for dn in dirnames:
                        dp = cur_p / dn
                        walked_root += 1
                        if _is_safe_user_path(dp) and _tokens_match_name(clean_q, dn):
                            found_paths[str(dp.resolve())] = dp.resolve()
                if not want_dirs_only:
                    for fn in filenames:
                        if fn.startswith("."):
                            continue
                        fp = cur_p / fn
                        walked_root += 1
                        if _is_safe_user_path(fp) and _tokens_match_name(clean_q, fn):
                            found_paths[str(fp.resolve())] = fp.resolve()
        except Exception:
            continue

    # Filter by requested file type and sort (exact/stem match first, then newest mtime)
    metas: list[dict[str, Any]] = []
    for p in found_paths.values():
        if want_dirs_only and not p.is_dir():
            continue
        if want_files_only and p.is_dir():
            continue
        if allowed_exts is not None:
            if p.is_dir() or p.suffix.lower() not in allowed_exts:
                continue
            if ft_low in ("screenshot", "screenshots") and "screenshot" not in p.name.lower():
                continue
        metas.append(_entry_metadata(p))

    q_low = clean_q.lower()
    q_compact = re.sub(r"[^a-z0-9]+", "", q_low)
    metas.sort(
        key=lambda m: (
            1 if (q_low and m["name"].lower() == q_low) else 0,
            1 if (q_low and Path(m["name"]).stem.lower() == q_low) else 0,
            1 if (q_compact and re.sub(r"[^a-z0-9]+", "", Path(m["name"]).stem.lower()) == q_compact) else 0,
            m["mtime"],
        ),
        reverse=True,
    )
    top = metas[: max(1, min(20, int(limit)))]

    scope_label = roots[0].name if len(roots) == 1 else "your Mac folders (Desktop, Downloads, Documents)"
    if not top:
        what = f'matching "{clean_q}"' if clean_q else (f"{ft_low} files" if ft_low else "files")
        return {
            "ok": True,
            "files": [],
            "answer": f"I searched {scope_label} and found no {what}, sir.",
        }

    if len(top) == 1:
        item = top[0]
        kind = "folder" if item["is_dir"] else "file"
        ans = (
            f'Found the {kind} "{item["name"]}" in {item["parent"]}, sir '
            f'(modified {item["mtime_iso"]}). Say "open it", "show it in Finder", or "move it to <folder>" anytime.'
        )
    else:
        shown = top[:5]
        desc = ", ".join(f'{i + 1}. {m["name"]} ({m["parent"]})' for i, m in enumerate(shown))
        extra = f" and {len(top) - len(shown)} more" if len(top) > len(shown) else ""
        ans = (
            f'Found {len(top)} match(es) in {scope_label}, sir: {desc}{extra}. '
            'Say "open the first one", "show #1 in Finder", or "move #1 to <folder>".'
        )
    return {"ok": True, "files": top, "answer": ans}


def create_safe_folder(
    name: str,
    location: str = "Desktop",
    subfolders: list[str] | None = None,
    open_in_finder: bool = False,
) -> dict[str, Any]:
    """Create a folder (and optional nested subfolders) safely inside user directories. Never deletes."""
    raw_name = str(name or "").strip(" \t\r\n.,!?\"'")
    if not raw_name:
        return {"ok": False, "answer": "Please tell me what to name the new folder, sir.", "error": "Missing folder name."}

    parent = _resolve_safe_directory(location or "Desktop", create_if_subpath=True)
    if parent is None:
        return {
            "ok": False,
            "answer": f'I can only create folders inside your safe user directories (Desktop, Downloads, Documents), sir — "{location}" is outside that scope.',
            "error": "Unsafe target location.",
        }

    rel_parts = [_sanitize_single_name(p) for p in raw_name.split("/") if p.strip()]
    if not rel_parts or not all(rel_parts):
        return {"ok": False, "answer": "That folder name contains invalid characters, sir.", "error": "Invalid folder name."}

    target = (parent.joinpath(*rel_parts)).resolve()
    if not _is_safe_user_path(target):
        return {"ok": False, "answer": "Creating a folder at that path is restricted by safety policy, sir.", "error": "Policy blocked."}

    already_existed = target.exists()
    try:
        target.mkdir(parents=True, exist_ok=True)
        created_subs: list[str] = []
        for sub in (subfolders or [])[:12]:
            s_clean = _sanitize_single_name(sub)
            if not s_clean:
                continue
            sp = (target / s_clean).resolve()
            if _is_safe_user_path(sp):
                sp.mkdir(parents=True, exist_ok=True)
                created_subs.append(s_clean)
    except Exception as exc:
        return {"ok": False, "answer": f"Could not create folder {target.name}, sir: {exc}", "error": str(exc)}

    if open_in_finder:
        platform_bridge.open_url_cross_platform(str(target))

    sub_note = f" with subfolders {', '.join(created_subs)}" if created_subs else ""
    if already_existed and not created_subs:
        ans = f'The folder "{target.name}" already exists in {target.parent.name}, sir.'
    else:
        ans = f'Created folder "{target.name}" in {target.parent.name}{sub_note}, sir.'
    return {
        "ok": True,
        "path": str(target),
        "name": target.name,
        "created_subfolders": created_subs,
        "files": [_entry_metadata(target)],
        "answer": ans,
    }


def create_safe_file(
    filename: str,
    location: str = "Desktop",
    content: str = "",
    open_after: bool = False,
) -> dict[str, Any]:
    """Create a new file safely inside user directories without ever overwriting or deleting existing files."""
    raw_name = _sanitize_single_name(filename)
    if not raw_name:
        return {"ok": False, "answer": "Please tell me what to name the new file, sir.", "error": "Missing filename."}
    if "." not in raw_name:
        raw_name = f"{raw_name}.txt"

    parent = _resolve_safe_directory(location or "Desktop", create_if_subpath=True)
    if parent is None:
        return {
            "ok": False,
            "answer": f'I can only create files inside Desktop, Downloads, or Documents, sir — "{location}" is outside that scope.',
            "error": "Unsafe location.",
        }
    if not _is_safe_user_path(parent / raw_name):
        return {"ok": False, "answer": "Creating a file with that name or path is restricted by policy, sir.", "error": "Policy blocked."}

    parent.mkdir(parents=True, exist_ok=True)
    target = (parent / raw_name).resolve()
    if target.exists():
        stem = target.stem
        suf = target.suffix
        for idx in range(2, 100):
            cand = (parent / f"{stem}_{idx}{suf}").resolve()
            if not cand.exists():
                target = cand
                break

    try:
        target.write_text(str(content or ""), encoding="utf-8")
    except Exception as exc:
        return {"ok": False, "answer": f"Could not create file {target.name}, sir: {exc}", "error": str(exc)}

    if open_after:
        platform_bridge.open_url_cross_platform(str(target))

    content_note = " with your requested content" if str(content or "").strip() else ""
    return {
        "ok": True,
        "path": str(target),
        "name": target.name,
        "files": [_entry_metadata(target)],
        "answer": f'Created "{target.name}" in {parent.name}{content_note}, sir.',
    }


def _resolve_existing_safe_item(query_or_path: str, folder: str = "") -> Path | None:
    raw = str(query_or_path or "").strip(" \t\r\n.,!?\"'")
    if not raw:
        return None
    p_direct = Path(raw).expanduser()
    if p_direct.is_absolute() and p_direct.exists() and _is_safe_user_path(p_direct):
        return p_direct.resolve()
    srch = search_mac_files(query=raw, folder=folder, limit=3)
    hits = srch.get("files") or []
    if hits:
        p = Path(hits[0]["path"]).resolve()
        if p.exists() and _is_safe_user_path(p):
            return p
    return None


def reveal_in_finder(query_or_path: str, folder: str = "") -> dict[str, Any]:
    """Reveal and highlight a file or folder directly in macOS Finder (`open -R`)."""
    target = _resolve_existing_safe_item(query_or_path, folder=folder)
    if target is None:
        return {
            "ok": False,
            "answer": f'I could not find "{query_or_path}" in your Mac folders to reveal in Finder, sir.',
            "error": "Not found.",
        }
    if platform_bridge.is_macos():
        proc = subprocess.run(["open", "-R", str(target)], capture_output=True, text=True, timeout=6, check=False)
        ok = proc.returncode == 0
        err = (proc.stderr or "").strip()
    else:
        ok, err = platform_bridge.open_url_cross_platform(str(target.parent))
    return {
        "ok": ok,
        "path": str(target),
        "name": target.name,
        "files": [_entry_metadata(target)],
        "answer": f'Revealed "{target.name}" in Finder, sir.' if ok else f"Could not reveal {target.name}: {err}",
        "error": err,
    }


def find_and_move_safe_file(
    query: str,
    dest_folder: str,
    source_folder: str = "",
    file_type: str = "",
    prefer_kind: str = "",
) -> dict[str, Any]:
    """
    Compound safe Find + Move/Transfer in one turn:
    - Searches user folders (honoring file-only preference when the user asked for a 'file').
    - Supports spaced-acronym queries ('g o w' -> GoW.exe) and acronym-inside-matching-folder fallback
      ('God of War' -> GoW.exe inside GodOfWar/).
    - Never picks the destination folder itself as the source, never creates empty folders on search miss,
      and records exact from_path/to_path for instant Undo.
    """
    clean_q = _collapse_spaced_acronyms(str(query or "").strip(" \t\r\n.,!?\"'"))
    clean_dst = str(dest_folder or "").strip(" \t\r\n.,!?\"'")
    if not clean_q:
        return {"ok": False, "answer": "Please tell me which file or folder you want me to find and transfer, sir.", "error": "Missing source query."}
    if not clean_dst:
        return {"ok": False, "answer": "Please tell me which folder you want me to transfer it into, sir.", "error": "Missing destination."}

    existing_dst = _resolve_safe_directory(clean_dst, create_if_subpath=False)
    existing_dst_res = existing_dst.resolve() if existing_dst is not None else None
    pref = str(prefer_kind or "").strip().lower()
    ft_eff = str(file_type or "").strip().lower()
    if pref == "file" and not ft_eff:
        ft_eff = "file_only"
    elif pref == "folder" and not ft_eff:
        ft_eff = "folder"

    def _valid_candidates(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in items:
            p = Path(str(item.get("path") or "")).resolve()
            if not p.exists() or not _is_safe_user_path(p):
                continue
            if existing_dst_res is not None:
                if p == existing_dst_res:
                    continue
                if p.is_dir() and p in existing_dst_res.parents:
                    continue
            out.append(item)
        return out

    sr = search_mac_files(query=clean_q, folder=source_folder, file_type=ft_eff, limit=15)
    candidates = _valid_candidates(list(sr.get("files") or []))

    # Secondary fallback when user asked for a 'file' by multi-word title (e.g. "God of War")
    # and the actual file inside the matching folder uses its initials (e.g. GodOfWar/GoW.exe).
    if not candidates and pref == "file":
        words = [w for w in re.split(r"[\s_\-]+", clean_q) if w]
        acronym = "".join(w[0].lower() for w in words) if len(words) >= 2 else ""
        if len(acronym) >= 2:
            folder_hits = _valid_candidates(
                list(search_mac_files(query=clean_q, folder=source_folder, file_type="folder", limit=5).get("files") or [])
            )
            acro_matches: list[dict[str, Any]] = []
            for fh in folder_hits:
                f_dir = Path(str(fh["path"])).resolve()
                try:
                    for cur_root, dirnames, filenames in os.walk(f_dir):
                        cur_p = Path(cur_root)
                        if len(cur_p.parts) - len(f_dir.parts) > 2:
                            dirnames[:] = []
                            continue
                        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                        for fn in filenames:
                            if fn.startswith("."):
                                continue
                            fp = (cur_p / fn).resolve()
                            if _is_safe_user_path(fp) and re.sub(r"[^a-z0-9]+", "", fp.stem.lower()) == acronym:
                                acro_matches.append(_entry_metadata(fp))
                except Exception:
                    continue
            if acro_matches:
                acro_matches.sort(key=lambda m: m["mtime"], reverse=True)
                candidates = acro_matches

    # Final fallback if user said "file" casually to refer to a folder (only when not self-containing)
    if not candidates and ft_eff == "file_only":
        any_sr = search_mac_files(query=clean_q, folder=source_folder, file_type="", limit=10)
        candidates = _valid_candidates(list(any_sr.get("files") or []))

    if not candidates:
        scope = source_folder if source_folder else "your Mac folders (Desktop, Downloads, Documents)"
        noun = "file" if pref == "file" else ("folder" if pref == "folder" else "item")
        return {
            "ok": False,
            "files": [],
            "answer": f'I searched {scope} and found no {noun} matching "{clean_q}" to transfer, sir.',
            "error": "Source not found.",
        }

    picked = candidates[0]
    src_path = Path(str(picked["path"])).resolve()
    src_parent = src_path.parent.name
    created_new_dst = existing_dst is None

    mv_res = move_safe_file(str(src_path), clean_dst, source_folder=source_folder)
    if not mv_res.get("ok"):
        return mv_res

    dst_path = Path(str(mv_res.get("to_path") or "")).resolve()
    dst_parent = dst_path.parent.name
    if str(mv_res.get("from_path") or "") == str(mv_res.get("to_path") or ""):
        return mv_res

    if created_new_dst:
        ans = (
            f'Found "{src_path.name}" in {src_parent}, created folder "{dst_parent}" on Desktop, '
            f'and moved it inside, sir. Say "undo that" if you want it moved back.'
        )
    else:
        ans = (
            f'Found "{src_path.name}" in {src_parent} and moved it into {dst_parent}, sir. '
            'Say "undo that" if you want it moved back.'
        )
    mv_res["answer"] = ans
    return mv_res


def move_safe_file(source_query_or_path: str, dest_folder: str, source_folder: str = "") -> dict[str, Any]:
    """Move a file or folder safely between allowed user folders (never deletes, never overwrites, undoable)."""
    src = _resolve_existing_safe_item(source_query_or_path, folder=source_folder)
    if src is None:
        return {
            "ok": False,
            "answer": f'I could not find "{source_query_or_path}" to move, sir.',
            "error": "Source not found.",
        }
    dst_dir = _resolve_safe_directory(dest_folder, create_if_subpath=True)
    if dst_dir is None:
        return {
            "ok": False,
            "answer": f'Destination "{dest_folder}" is outside your safe user directories, sir.',
            "error": "Unsafe destination.",
        }
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst_dir_res = dst_dir.resolve()
    src_res = src.resolve()
    if src_res.is_dir() and (dst_dir_res == src_res or src_res in dst_dir_res.parents):
        return {
            "ok": False,
            "answer": f'I cannot move folder "{src.name}" inside itself, sir.',
            "error": "Cannot move folder into itself.",
        }
    dst = (dst_dir / src.name).resolve()
    if dst == src:
        return {"ok": True, "from_path": str(src), "to_path": str(dst), "answer": f'"{src.name}" is already inside {dst_dir.name}, sir.'}
    if dst.exists():
        stem = src.stem if src.is_file() else src.name
        suf = src.suffix if src.is_file() else ""
        for idx in range(2, 100):
            cand = (dst_dir / f"{stem}_{idx}{suf}").resolve()
            if not cand.exists():
                dst = cand
                break
    if not _is_safe_user_path(dst):
        return {"ok": False, "answer": "Destination path is restricted by policy, sir.", "error": "Policy blocked."}
    try:
        shutil.move(str(src), str(dst))
    except Exception as exc:
        return {"ok": False, "answer": f'Could not move "{src.name}", sir: {exc}', "error": str(exc)}
    return {
        "ok": True,
        "from_path": str(src),
        "to_path": str(dst),
        "files": [_entry_metadata(dst)],
        "answer": f'Moved "{src.name}" into {dst_dir.name}, sir. Say "undo that" if you want it moved back.',
    }


def rename_safe_file(source_query_or_path: str, new_name: str, folder: str = "") -> dict[str, Any]:
    """Rename a file or folder safely in place (never deletes or overwrites, undoable)."""
    src = _resolve_existing_safe_item(source_query_or_path, folder=folder)
    if src is None:
        return {"ok": False, "answer": f'I could not find "{source_query_or_path}" to rename, sir.', "error": "Not found."}
    clean_new = _sanitize_single_name(new_name)
    if not clean_new:
        return {"ok": False, "answer": "Please provide a valid new name, sir.", "error": "Invalid name."}
    if src.is_file() and src.suffix and "." not in clean_new:
        clean_new = f"{clean_new}{src.suffix}"
    dst = (src.parent / clean_new).resolve()
    if not _is_safe_user_path(dst):
        return {"ok": False, "answer": "Renaming to that name is restricted by safety policy, sir.", "error": "Policy blocked."}
    if dst.exists():
        return {"ok": False, "answer": f'A file or folder named "{clean_new}" already exists there, sir, so I did not overwrite it.', "error": "Already exists."}
    try:
        src.rename(dst)
    except Exception as exc:
        return {"ok": False, "answer": f'Could not rename "{src.name}", sir: {exc}', "error": str(exc)}
    return {
        "ok": True,
        "from_path": str(src),
        "to_path": str(dst),
        "files": [_entry_metadata(dst)],
        "answer": f'Renamed "{src.name}" to "{dst.name}", sir. Say "undo that" to revert.',
    }


_ORGANIZE_BUCKETS: list[tuple[str, set[str]]] = [
    ("PDFs", {".pdf"}),
    ("Images", {".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif", ".svg"}),
    ("Documents", {".doc", ".docx", ".pages", ".txt", ".md", ".rtf", ".ppt", ".pptx", ".key", ".xls", ".xlsx", ".csv", ".numbers"}),
    ("Videos", {".mp4", ".mov", ".mkv", ".webm", ".avi"}),
    ("Audio", {".mp3", ".m4a", ".wav", ".aac", ".flac"}),
    ("Archives", {".zip", ".tar", ".gz", ".rar", ".7z", ".dmg", ".pkg"}),
    ("Code", {".py", ".js", ".ts", ".tsx", ".jsx", ".swift", ".c", ".cpp", ".java", ".go", ".rs", ".html", ".css", ".json", ".sql"}),
]


def organize_folder_by_type(folder: str = "Downloads", screenshots_only: bool = False) -> dict[str, Any]:
    """
    Organize loose top-level files in Downloads or Desktop into clean subfolders by file type.
    ZERO deletion, ZERO overwrites, returns exact move manifest so 'undo that' restores every file.
    """
    base = _resolve_safe_directory(folder or "Downloads")
    if base is None or not base.is_dir():
        return {"ok": False, "moves": [], "answer": f'I could not find the "{folder}" folder to organize, sir.', "error": "Folder not found."}

    moves: list[dict[str, str]] = []
    bucket_counts: dict[str, int] = {}
    for entry in sorted(base.iterdir()):
        if not entry.is_file() or entry.name.startswith("."):
            continue
        if not _is_safe_user_path(entry):
            continue
        is_shot = "screenshot" in entry.name.lower() or "screen shot" in entry.name.lower()
        if screenshots_only and not is_shot:
            continue
        if is_shot and entry.suffix.lower() in {".png", ".jpg", ".jpeg"}:
            bucket = "Screenshots"
        else:
            ext = entry.suffix.lower()
            bucket = "Other"
            for bname, exts in _ORGANIZE_BUCKETS:
                if ext in exts:
                    bucket = bname
                    break
        dst_dir = (base / bucket).resolve()
        if not _is_safe_user_path(dst_dir):
            continue
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = (dst_dir / entry.name).resolve()
        if dst.exists():
            for idx in range(2, 100):
                cand = (dst_dir / f"{entry.stem}_{idx}{entry.suffix}").resolve()
                if not cand.exists():
                    dst = cand
                    break
        try:
            shutil.move(str(entry), str(dst))
            moves.append({"from_path": str(entry), "to_path": str(dst)})
            bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
        except Exception:
            continue

    if not moves:
        what = "screenshots" if screenshots_only else "loose files"
        return {"ok": True, "moves": [], "answer": f"Your {base.name} folder had no {what} to organize, sir."}

    summary_parts = [f"{cnt} into {b}" for b, cnt in sorted(bucket_counts.items())]
    ans = (
        f"Organized {len(moves)} file(s) in {base.name}, sir: "
        + ", ".join(summary_parts)
        + '. Nothing was deleted — say "undo that" if you want them put back.'
    )
    return {"ok": True, "folder": str(base), "moves": moves, "answer": ans}


def extract_local_file_text(query_or_path: str, folder: str = "", max_chars: int = 8000) -> dict[str, Any]:
    """Safely extract plain text from a local user PDF, Markdown, code, or text file (never credentials)."""
    target = _resolve_existing_safe_item(query_or_path, folder=folder)
    if target is None or not target.is_file():
        return {"ok": False, "error": f'Could not find file "{query_or_path}" in your Mac folders.'}
    ext = target.suffix.lower()
    text = ""
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(target))
            chunks: list[str] = []
            for idx, page in enumerate(reader.pages[:15], start=1):
                ptxt = (page.extract_text() or "").strip()
                if ptxt:
                    chunks.append(f"[Page {idx}]\n{ptxt}")
                if sum(len(c) for c in chunks) >= max_chars:
                    break
            text = "\n\n".join(chunks)[:max_chars]
        except Exception as exc:
            return {"ok": False, "error": f"Failed to read PDF {target.name}: {exc}"}
    elif ext in {
        ".txt", ".md", ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".csv", ".html",
        ".css", ".swift", ".c", ".cpp", ".h", ".java", ".go", ".rs", ".sh", ".yaml", ".yml", ".xml", ".log",
    }:
        try:
            text = target.read_text(encoding="utf-8", errors="replace")[:max_chars]
        except Exception as exc:
            return {"ok": False, "error": f"Failed to read {target.name}: {exc}"}
    else:
        return {"ok": False, "error": f"Cannot extract text from binary file type '{ext}' ({target.name})."}

    if not text.strip():
        return {"ok": False, "error": f'"{target.name}" appears to be empty or image-only.'}
    return {"ok": True, "path": str(target), "name": target.name, "text": text, "files": [_entry_metadata(target)]}


# ---------------------------------------------------------------------------
# 5b. Native macOS "Lazy Mode" Power Tools (Clipboard, Apple Notes, Windows, Brightness, Wi-Fi)
# ---------------------------------------------------------------------------


def copy_to_clipboard(text: str) -> dict[str, Any]:
    """Copy text directly onto the macOS clipboard via pbcopy."""
    val = str(text or "")
    if not val:
        return {"ok": False, "answer": "There was no text to copy to your clipboard, sir."}
    if platform_bridge.is_macos():
        proc = subprocess.run(["/usr/bin/pbcopy"], input=val, text=True, capture_output=True, timeout=5, check=False)
        ok = proc.returncode == 0
    else:
        safe = val.replace("'", "''")
        ok, _, _ = platform_bridge._run_powershell(f"Set-Clipboard -Value '{safe}'", timeout=5.0)
    preview = val if len(val) <= 80 else (val[:77] + "...")
    return {
        "ok": ok,
        "answer": f'Copied to your clipboard, sir: "{preview}"' if ok else "Could not write to clipboard, sir.",
    }


def create_apple_note(title: str, body: str = "") -> dict[str, Any]:
    """Create a real note inside macOS Apple Notes."""
    if not platform_bridge.is_macos():
        return {"ok": False, "answer": "Apple Notes is available on macOS only, sir."}
    clean_title = str(title or "").strip() or "JARVIS Note"
    clean_body = str(body or "").strip()
    html_title = clean_title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    html_body = clean_body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>")
    full_html = f"<h1>{html_title}</h1><p>{html_body}</p>" if html_body else f"<h1>{html_title}</h1>"
    esc_html = full_html.replace("\\", "\\\\").replace('"', '\\"')
    osa = (
        'tell application "Notes"\n'
        f'  make new note at folder "Notes" with properties {{body:"{esc_html}"}}\n'
        "end tell"
    )
    proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=8, check=False)
    if proc.returncode == 0:
        return {"ok": True, "title": clean_title, "answer": f'Created an Apple Note titled "{clean_title}", sir.'}
    err = (proc.stderr or proc.stdout or "").strip()
    return {"ok": False, "answer": f"Could not create Apple Note, sir: {err}", "error": err}


def manage_macos_window(action: str, app_name: str = "") -> dict[str, Any]:
    """Tile, maximize, minimize, or clean up windows on macOS via System Events Accessibility."""
    if not platform_bridge.is_macos():
        return {"ok": False, "answer": "Window tiling is supported on macOS, sir."}
    act = str(action or "maximize").strip().lower()
    raw_app = str(app_name or "").strip()
    resolved_app = MACOS_APP_ALIASES.get(raw_app.lower(), raw_app) if raw_app else ""

    if act == "hide_others":
        osa = (
            'tell application "System Events"\n'
            "  set frontApp to name of first application process whose frontmost is true\n"
            "  set visible of (every application process whose name is not frontApp and visible is true) to false\n"
            "end tell"
        )
        proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=6, check=False)
        return {
            "ok": proc.returncode == 0,
            "answer": "Hidden other apps so you can focus, sir." if proc.returncode == 0 else "Could not hide other apps, sir.",
        }

    esc_app = resolved_app.replace("\\", "\\\\").replace('"', '\\"')
    target_block = (
        f'tell application "{esc_app}" to activate\ndelay 0.2\nset targetProc to "{esc_app}"\n'
        if esc_app
        else 'tell application "System Events" to set targetProc to name of first application process whose frontmost is true\n'
    )

    if act == "minimize":
        osa = (
            target_block
            + 'tell application "System Events"\n'
            + '  tell process targetProc\n'
            + '    if (count of windows) > 0 then set value of attribute "AXMinimized" of window 1 to true\n'
            + "  end tell\n"
            + "end tell"
        )
        proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=6, check=False)
        lbl = resolved_app or "the current window"
        return {"ok": proc.returncode == 0, "answer": f"Minimized {lbl}, sir." if proc.returncode == 0 else f"Could not minimize {lbl}, sir."}

    # Left half / right half / maximize / center using real Finder desktop bounds
    osa = (
        'tell application "Finder" to set b to bounds of window of desktop\n'
        "set sw to item 3 of b\n"
        "set sh to item 4 of b\n"
        "set menuH to 32\n"
        "set usableH to sh - menuH\n"
        + target_block
        + 'tell application "System Events"\n'
        + "  tell process targetProc\n"
        + "    if (count of windows) = 0 then error \"No window open\"\n"
        + "    set w to window 1\n"
    )
    if act in ("left", "left_half"):
        osa += "    set position of w to {0, menuH}\n    set size of w to {sw / 2, usableH}\n"
        desc = "the left half of your screen"
    elif act in ("right", "right_half"):
        osa += "    set position of w to {sw / 2, menuH}\n    set size of w to {sw / 2, usableH}\n"
        desc = "the right half of your screen"
    elif act == "center":
        osa += "    set position of w to {sw * 0.12, menuH + usableH * 0.08}\n    set size of w to {sw * 0.76, usableH * 0.84}\n"
        desc = "the center of your screen"
    else:  # maximize / full
        osa += "    set position of w to {0, menuH}\n    set size of w to {sw, usableH}\n"
        desc = "full screen width"
    osa += "  end tell\nend tell"

    proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=7, check=False)
    lbl = resolved_app or "the active window"
    if proc.returncode == 0:
        return {"ok": True, "answer": f"Positioned {lbl} to {desc}, sir."}
    return {"ok": False, "answer": f"Could not resize {lbl}, sir: {(proc.stderr or '').strip()}", "error": (proc.stderr or "").strip()}


def set_macos_brightness(direction: str = "up", steps: int = 3) -> dict[str, Any]:
    """Adjust macOS display brightness cleanly via native brightness key codes (144=up, 145=down)."""
    if not platform_bridge.is_macos():
        return {"ok": False, "answer": "Display brightness control is supported on macOS, sir."}
    kcode = 144 if str(direction).lower() in ("up", "increase", "brighter", "higher") else 145
    n = max(1, min(10, int(steps)))
    osa = f'tell application "System Events"\n  repeat {n} times\n    key code {kcode}\n    delay 0.05\n  end repeat\nend tell'
    proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=6, check=False)
    word = "increased" if kcode == 144 else "decreased"
    return {
        "ok": proc.returncode == 0,
        "answer": f"I've {word} your screen brightness, sir." if proc.returncode == 0 else "Could not adjust screen brightness, sir.",
    }


def list_running_apps() -> dict[str, Any]:
    """List visible running GUI applications on macOS."""
    if not platform_bridge.is_macos():
        return {"ok": False, "apps": [], "answer": "Running app listing is supported on macOS, sir."}
    osa = 'tell application "System Events" to get name of every application process whose background only is false'
    proc = subprocess.run(["osascript", "-e", osa], capture_output=True, text=True, timeout=6, check=False)
    apps = [a.strip() for a in (proc.stdout or "").split(",") if a.strip()]
    if not apps:
        return {"ok": False, "apps": [], "answer": "Could not read running apps right now, sir."}
    return {"ok": True, "apps": apps, "answer": f"You currently have {len(apps)} apps open, sir: {', '.join(apps[:12])}."}


def get_macos_wifi_info() -> dict[str, Any]:
    """Return current Wi-Fi network name and local LAN IP on macOS."""
    if not platform_bridge.is_macos():
        return {"ok": False, "answer": "Wi-Fi info is supported on macOS, sir."}
    ip = ""
    ssid = ""
    for iface in ("en0", "en1"):
        p = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True, timeout=3, check=False)
        if p.returncode == 0 and p.stdout.strip():
            ip = p.stdout.strip()
            break
    p_ssid = subprocess.run(["networksetup", "-getairportnetwork", "en0"], capture_output=True, text=True, timeout=4, check=False)
    if p_ssid.returncode == 0 and ":" in (p_ssid.stdout or ""):
        ssid = p_ssid.stdout.split(":", 1)[1].strip()
    parts = []
    if ssid and "not associated" not in ssid.lower():
        parts.append(f"connected to Wi-Fi '{ssid}'")
    if ip:
        parts.append(f"local IP is {ip}")
    ans = "Network status, sir: " + ", ".join(parts) + "." if parts else "Could not read active Wi-Fi status, sir."
    return {"ok": bool(parts), "ssid": ssid, "ip": ip, "answer": ans}


def sleep_macos_display() -> dict[str, Any]:
    """Put the Mac display to sleep immediately (without shutting down apps)."""
    if not platform_bridge.is_macos():
        return {"ok": False, "answer": "Display sleep is supported on macOS, sir."}
    proc = subprocess.run(["pmset", "displaysleepnow"], capture_output=True, text=True, timeout=5, check=False)
    return {"ok": proc.returncode == 0, "answer": "Putting your display to sleep now, sir."}


def list_safe_files(folder: str = "Desktop", query: str = "", limit: int = 12) -> dict[str, Any]:
    """List or search files strictly inside Desktop, Downloads, Documents, or safe subfolders (never credentials)."""
    base = _resolve_safe_directory(folder or "Desktop")
    if base is None or not base.is_dir():
        return {"ok": False, "folder": str(folder), "files": [], "error": f"Folder not found: {folder}"}
    q_low = str(query or "").strip().lower()
    items: list[dict[str, Any]] = []
    for entry in sorted(base.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True):
        if entry.name.startswith("."):
            continue
        if not _is_safe_user_path(entry):
            continue
        if q_low and not _tokens_match_name(q_low, entry.name):
            continue
        items.append(_entry_metadata(entry))
        if len(items) >= limit:
            break
    return {"ok": True, "folder": base.name, "files": items}


def open_safe_file_or_folder(query: str, folder: str = "") -> dict[str, Any]:
    """Locate and open a file or folder inside Desktop, Downloads, Documents, Movies, Pictures, or Music."""
    clean_q = str(query or "").strip(" .!?\"'")
    if not clean_q:
        return {"ok": False, "error": "Please specify which file or folder to open."}

    low_q = clean_q.lower()
    if low_q in _SAFE_NAMED_DIRS:
        target_dir = (Path.home() / _SAFE_NAMED_DIRS[low_q]).resolve()
        if target_dir.is_dir():
            ok, err = platform_bridge.open_url_cross_platform(str(target_dir))
            return {
                "ok": ok,
                "path": str(target_dir),
                "files": [_entry_metadata(target_dir)],
                "answer": f"Opened your {target_dir.name} folder, sir." if ok else f"Could not open folder: {err}",
                "error": err,
            }

    target = _resolve_existing_safe_item(clean_q, folder=folder)
    if target is not None:
        ok, err = platform_bridge.open_url_cross_platform(str(target))
        return {
            "ok": ok,
            "path": str(target),
            "name": target.name,
            "files": [_entry_metadata(target)],
            "answer": f'Opened "{target.name}" from {target.parent.name}, sir.' if ok else f"Could not open {target.name}: {err}",
            "error": err,
        }
    return {
        "ok": False,
        "answer": f'I could not find any file or folder matching "{clean_q}" on your Mac, sir.',
        "error": "Not found.",
    }


# ---------------------------------------------------------------------------
# 5c. Deterministic macOS Files, Folders & Lazy-Mode Intent Detector
# ---------------------------------------------------------------------------

_DELETE_FILE_OR_FOLDER_RE = re.compile(
    r"\b(?:delete|remove|erase|trash|wipe|clear\s+out)\s+(?:the\s+|my\s+|all\s+|this\s+|that\s+)?"
    r"(?:folder|folders|directory|directories|file|files|pdf|pdfs|screenshots?|downloads?|desktop\s+files?)\b"
    r"|\bempty\s+(?:the\s+|my\s+)?trash\b",
    re.IGNORECASE,
)


def detect_prohibited_delete_intent(text: str) -> bool:
    """Strictly detect requests to delete files/folders/trash (NEVER hijack reminders/timers/reels/facts)."""
    low = str(text or "").strip().lower()
    if not low:
        return False
    if re.search(r"\b(?:reminder|timer|reel|fact|memory|commitment|alarm|event|calendar)\b", low):
        return False
    return bool(_DELETE_FILE_OR_FOLDER_RE.search(low))


_CACHED_ITEM_REF_RE = re.compile(
    r"^(?:it|that|this|that\s+(?:file|folder|directory|pdf|document|item)|"
    r"the\s+(?:file|folder|directory|pdf|document|item)|"
    r"the\s+(?:first|second|third|fourth|fifth|last)(?:\s+(?:one|file|folder|pdf|item))?|"
    r"(?:#|number\s+|file\s+)\d+)$",
    re.IGNORECASE,
)


def is_cached_item_reference(text: str) -> bool:
    """Return True when text refers anaphorically to the most recently searched/found file or folder."""
    s = re.sub(r"\s+", " ", str(text or "").strip(" \t\r\n.,!?\"'"))
    return bool(not s or _CACHED_ITEM_REF_RE.match(s))


def _parse_create_folder_clause(rest_raw: str, default_location: str = "Desktop") -> tuple[str, str]:
    """
    Parse the body after 'create/make a new folder ...' into (folder_name, location).
    Supports 'called GOW', 'named GOW on Downloads', 'on Desktop called GOW',
    'called GOW in the same folder', etc.
    """
    rest = str(rest_raw or "").strip(" .!?\"'")
    loc = default_location or "Desktop"
    nm = rest

    def _norm_loc(raw_l: str) -> str:
        s = str(raw_l or "").strip(" .!?\"'")
        if re.match(r"^(?:the\s+)?same\s+(?:folder|directory|place)$|^here$|^there$", s, re.IGNORECASE):
            return "__same_parent__"
        return s

    m_loc_first = re.match(
        r"^(?:in|on|inside|under|at)\s+(?:my\s+|the\s+|this\s+)?(?P<loc2>.+?)\s+(?:called|named|with\s+(?:the\s+)?name|for)\s+(?P<name2>.+)$",
        rest,
        re.IGNORECASE,
    )
    m_loc_last = re.match(
        r"^(?:(?:called|named|with\s+(?:the\s+)?name|for)\s+)?(?P<name1>.+?)\s+(?:in|on|inside|under|at)\s+(?:my\s+|the\s+|this\s+)?"
        r"(?P<loc1>desktop|downloads?|documents?|movies|pictures|music|same\s+(?:folder|directory|place)|[A-Za-z0-9_\- /]+?(?:\s+folder)?)$",
        rest,
        re.IGNORECASE,
    )
    if m_loc_first:
        loc = _norm_loc(m_loc_first.group("loc2"))
        nm = m_loc_first.group("name2").strip(" .!?\"'")
    elif m_loc_last:
        nm = m_loc_last.group("name1").strip(" .!?\"'")
        loc = _norm_loc(m_loc_last.group("loc1"))
    else:
        nm = re.sub(r"^(?:called|named|with\s+(?:the\s+)?name|for)\s+", "", rest, flags=re.IGNORECASE).strip(" .!?\"'")
    nm = re.sub(r"^(?:called|named|with\s+(?:the\s+)?name)\s+", "", nm, flags=re.IGNORECASE).strip(" .!?\"'")
    return nm, (loc or default_location or "Desktop")


def _strip_compound_move_tail(mv_rest_raw: str) -> str:
    """Extract the source item phrase from '... and add <src> in this/into it/inside/in that folder'."""
    s = str(mv_rest_raw or "").strip(" .!?\"'")
    s = re.sub(
        r"\s+(?:(?:to|into|inside|in)\s+(?:it|this(?:\s+(?:new\s+)?(?:folder|directory))?|that(?:\s+(?:new\s+)?(?:folder|directory))?|the\s+new\s+(?:folder|directory)|there|here)|inside|in\s+there|in\s+here)(?:\s+too)?\s*$",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip(" .!?\"'")
    return s


def _pick_cached_file(text: str, cached_files: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not cached_files:
        return None
    low = str(text or "").lower()
    m_num = re.search(r"(?:#|number\s+|file\s+)(\d+)\b", low)
    if m_num:
        idx = int(m_num.group(1)) - 1
        if 0 <= idx < len(cached_files):
            return cached_files[idx]
    ordinals = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": len(cached_files) - 1}
    for word, idx in ordinals.items():
        if re.search(rf"\b{word}\b", low) and 0 <= idx < len(cached_files):
            return cached_files[idx]
    return cached_files[0]


def _strip_lazy_prefixes(text: str) -> str:
    """Repeatedly strip conversational lead-ins ('can you please help me ...') without touching the payload."""
    cleaned = str(text or "").strip()
    pat = re.compile(
        r"^(?:hey\s+jarvis|jarvis|ok\s+jarvis|okay\s+jarvis|please|kindly|just|"
        r"can\s+you|could\s+you|would\s+you|will\s+you|"
        r"i\s+want\s+(?:you\s+)?to|i\s+need\s+(?:you\s+)?to|"
        r"help\s+me(?:\s+to)?|go\s+ahead\s+and)\b[\s,:]*",
        re.IGNORECASE,
    )
    for _ in range(5):
        nxt = pat.sub("", cleaned).strip()
        if nxt == cleaned:
            break
        cleaned = nxt
    return cleaned


_LOCAL_DEVICE_LOC_PAT = (
    r"(?:mac|macbook|computer|laptop|pc|system|machine|local\s+(?:files|storage|drive)|"
    r"desktop|downloads?|documents?|movies|pictures|music|[A-Za-z0-9_\- ]+?\s+(?:folder|directory))"
)
_KNOWN_EXT_RE = re.compile(
    r"\b[A-Za-z0-9_\-\.]+\.(?:pdf|png|jpg|jpeg|webp|heic|txt|md|py|js|ts|tsx|jsx|docx?|pptx?|xlsx?|csv|zip|rar|dmg|json|html|swift|c|cpp|java)\b",
    re.IGNORECASE,
)


def _normalize_search_loc_and_type(loc_raw: str, ftype_raw: str, query_raw: str) -> tuple[str, str, str]:
    loc = re.sub(r"^(?:my|the|this)\s+", "", str(loc_raw or "").strip(" .!?\"'"), flags=re.IGNORECASE).strip()
    if loc.lower() in ("mac", "macbook", "computer", "laptop", "pc", "system", "machine", "local files", "local storage", "local drive"):
        loc = ""
    else:
        loc = re.sub(r"\s+(?:folder|directory)$", "", loc, flags=re.IGNORECASE).strip()
        loc = re.sub(r"^(?:my|the|this)\s+", "", loc, flags=re.IGNORECASE).strip()

    ft = str(ftype_raw or "").strip().lower()
    if ft in ("file", "files", "item", "items", "something", "anything"):
        ft = ""

    q = str(query_raw or "").strip(" \t\r\n.,!?\"':-")
    # Strip spoken mid-sentence fillers like "this in my computer: <actual query>" or "on my mac: <actual>"
    q = re.sub(
        r"^(?:this\s+|that\s+)?(?:(?:on|in|inside)\s+(?:my\s+|this\s+|the\s+)?"
        r"(?:mac|macbook|computer|laptop|pc|system|machine))[\s,:\-]+",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip(" \t\r\n.,!?\"':-")
    q = re.sub(
        r"^(?:a|an|the|my|this|that|some|any)\s+(?:(?:file|folder|directory|document|pdf|item|thing)\s+)?",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip(" .!?\"'")
    q = re.sub(
        r"^(?:called|named|titled|matching|about|for|with\s+(?:the\s+)?name)\s+",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip(" .!?\"'")
    q = re.sub(
        r"\s+(?:file|folder|directory|document|on\s+(?:my\s+|this\s+|the\s+)?(?:mac|macbook|computer|laptop|system)|in\s+(?:my\s+|this\s+|the\s+)?(?:mac|macbook|computer|laptop|system))$",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip(" .!?\"'")
    q = _collapse_spaced_acronyms(q)
    # If the user only asked for a type ("find all pdfs on Desktop"), query string should be ""
    if ft and q.lower() in (ft, ft.rstrip("s"), "files", "file", "all"):
        q = ""
    return q, loc, ft


def _parse_find_subject_clause(find_body: str) -> tuple[str, str, str, str]:
    """
    Parse the search half of a compound command like:
      - 'the file gow in my computer'
      - 'a file called g o w in my computer'
      - 'my Downloads for resume.pdf'
      - 'a file call God of War on my Mac'
    Returns (query, folder, file_type, prefer_kind) where prefer_kind is 'file' | 'folder' | ''.
    """
    fb = str(find_body or "").strip(" \t\r\n.,!?\"'")
    loc_raw = ""
    ftype_raw = ""
    rest = fb

    # Location-first form: "my computer for a file called gow" / "in Downloads for resume.pdf"
    m_lf = re.match(
        r"^(?:(?:on|in|inside|through|across)\s+)?(?:my\s+|the\s+|this\s+)?"
        r"(?P<loc>mac|macbook|computer|laptop|pc|system|machine|local\s+(?:files|storage|drive)|"
        r"desktop|downloads?|documents?|movies|pictures|music|[A-Za-z0-9_\- ]+?\s+(?:folder|directory))"
        r"\s+(?:for|about)\s+(?P<rest>.+)$",
        rest,
        re.IGNORECASE,
    )
    if m_lf:
        loc_raw = m_lf.group("loc") or ""
        rest = (m_lf.group("rest") or "").strip()
    else:
        # Trailing location form: "a file called gow in my computer" / "resume.pdf in Downloads"
        m_lt = re.match(
            r"^(?P<rest>.+?)\s+(?:on|in|inside|from|across)\s+(?:my\s+|the\s+|this\s+)?(?P<loc>" + _LOCAL_DEVICE_LOC_PAT + r")$",
            rest,
            re.IGNORECASE,
        )
        if m_lt:
            rest = (m_lt.group("rest") or "").strip()
            loc_raw = m_lt.group("loc") or ""

    m_ft = re.match(
        r"^(?:(?:a|an|the|my|all|any|this|that)\s+)?"
        r"(?P<ftype>file|files|folder|folders|directory|pdf|pdfs|image|images|photo|photos|screenshot|screenshots|video|videos|document|documents|doc|docs|ppt|slides|excel|zip|python)\b\s*"
        r"(?P<after>.*)$",
        rest,
        re.IGNORECASE,
    )
    if m_ft:
        ftype_raw = (m_ft.group("ftype") or "").strip().lower()
        rest = (m_ft.group("after") or "").strip()
        # Handle STT dropping '-ed' in "a file call God of War"
        rest = re.sub(r"^(?:called|call|named|titled|with\s+(?:the\s+)?name|matching)\s+", "", rest, flags=re.IGNORECASE).strip()
    else:
        rest = re.sub(r"^(?:(?:a|an|the|my|this|that)\s+)?(?:called|named|titled|with\s+(?:the\s+)?name)\s+", "", rest, flags=re.IGNORECASE).strip()

    prefer_kind = ""
    if ftype_raw in ("folder", "folders", "directory"):
        prefer_kind = "folder"
    elif ftype_raw:
        prefer_kind = "file"

    q_val, loc_val, ft_val = _normalize_search_loc_and_type(loc_raw, ftype_raw, rest)
    return q_val, loc_val, ft_val, prefer_kind


def detect_mac_files_and_lazy_intent(
    text: str,
    cached_files: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """
    Deterministic fast-path detector for natural conversational Mac file/folder search, creation,
    move, rename, organize, Finder reveal, file summary, clipboard copy, Apple Notes, window tiling,
    brightness, Wi-Fi, running apps, display sleep, and strict NO-DELETE policy guard.
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    cleaned = _strip_lazy_prefixes(raw)
    if not cleaned:
        return None
    low = cleaned.lower()
    cache = list(cached_files or [])

    # 0. Hard No-Delete Guard (Tier 4: user explicitly wants create/search/organize, NEVER delete files/folders)
    if detect_prohibited_delete_intent(cleaned):
        return {"tool": "prohibited_delete"}

    # 1. Cached follow-ups on last found/created file ("open it", "open the first one", "show it in Finder", "move/add/put it to/in COLLEGE", "copy its path", "summarize that file")
    if cache:
        if re.match(r"^(?:open|launch)\s+(?:it|that|this|that\s+(?:file|folder|directory|pdf)|the\s+(?:first|second|third|fourth|fifth|last)(?:\s+(?:one|file|folder|pdf))?|(?:#|number\s+)\d+)\s*[.!?]*$", low):
            picked = _pick_cached_file(low, cache)
            if picked:
                return {"tool": "open_file", "query": picked["path"]}
        if re.match(r"^(?:show|reveal|locate|find)\s+(?:it|that|this|that\s+(?:file|folder|directory)|the\s+(?:first|second|third|last)(?:\s+one)?|(?:#|number\s+)\d+)\s+in\s+finder\s*[.!?]*$", low):
            picked = _pick_cached_file(low, cache)
            if picked:
                return {"tool": "reveal_in_finder", "query": picked["path"]}
        if re.match(r"^copy\s+(?:its|the|that)\s+(?:file\s+)?path\s*[.!?]*$", low):
            picked = _pick_cached_file(low, cache)
            if picked:
                return {"tool": "copy_to_clipboard", "text": picked["path"]}
        m_move_it = re.match(
            r"^(?:move|transfer|add|put|place|shift|store|drop)\s+"
            r"(?P<ref>it|that|this|that\s+(?:file|folder|directory|pdf|document|item)|the\s+(?:file|folder)|"
            r"the\s+(?:first|second|third|fourth|fifth|last)(?:\s+(?:one|file|folder|pdf|item))?|(?:#|number\s+)\d+)\s+"
            r"(?:to|into|inside|in)\s+(?:my\s+|the\s+|this\s+)?"
            r"(?!a\s+new\s+(?:folder|directory)\b)(?P<dst>.+?)\s*[.!?]*$",
            cleaned,
            re.IGNORECASE,
        )
        if m_move_it:
            picked = _pick_cached_file(m_move_it.group("ref"), cache)
            if picked:
                return {"tool": "move_file", "source": picked["path"], "destination": m_move_it.group("dst").strip()}
        m_ren_it = re.match(
            r"^rename\s+(?:it|that|this|that\s+(?:file|folder))\s+to\s+(?P<new>.+?)\s*[.!?]*$",
            cleaned,
            re.IGNORECASE,
        )
        if m_ren_it:
            picked = _pick_cached_file(low, cache)
            if picked:
                return {"tool": "rename_file", "source": picked["path"], "new_name": m_ren_it.group("new").strip()}
        if re.match(r"^(?:summarize|read|what(?:'s|\s+is)\s+in(?:side)?)\s+(?:it|that\s+(?:file|pdf|document)|the\s+(?:first|second|third)\s+(?:file|pdf|one))\s*[.!?]*$", low):
            picked = _pick_cached_file(low, cache)
            if picked and not picked.get("is_dir"):
                return {"tool": "summarize_file", "query": picked["path"], "question": raw}

    # 2A. Compound Create Folder + Move/Add/Transfer Item ("make a new folder called GOW and add/transfer that file in this/that folder")
    m_mk_and_mv = re.match(
        r"^(?:(?:in|on|inside|under)\s+(?:my\s+|the\s+|this\s+)?(?P<loc_pre>desktop|downloads?|documents?|movies|pictures|music|same\s+(?:folder|directory|place)|[A-Za-z0-9_\- ]+?\s+folder)\s*,?\s*)?"
        r"(?:create|make|add|new)\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\s+(?P<mk_rest>.+?)"
        r"(?:\s*,?\s*(?:and|then)\s+|\s*,\s*)"
        r"(?:add|put|move|transfer|place|shift|store|drop|keep)\s+(?P<mv_rest>.+?)\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_mk_and_mv:
        def_loc = (m_mk_and_mv.group("loc_pre") or "Desktop").strip(" .!?\"'")
        if re.match(r"^(?:the\s+)?same\s+(?:folder|directory|place)$", def_loc, re.IGNORECASE):
            def_loc = "__same_parent__"
        nm, loc = _parse_create_folder_clause(m_mk_and_mv.group("mk_rest"), default_location=def_loc or "Desktop")
        src_ref = _strip_compound_move_tail(m_mk_and_mv.group("mv_rest"))
        if nm and nm.lower() not in ("a", "the", "new", "called", "named") and src_ref:
            return {
                "tool": "create_folder_and_move",
                "name": nm,
                "location": loc,
                "source": src_ref,
            }

    m_mv_to_new = re.match(
        r"^(?:add|put|move|transfer|place|shift|store|drop)\s+(?P<src>.+?)\s+(?:to|into|inside|in)\s+"
        r"(?:a\s+)?new\s+(?:folder|directory)\s+(?P<mk_rest>.+?)\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_mv_to_new and not re.search(r"\b(?:left\s+half|right\s+half|center|screen|window)\b", low):
        src_ref = m_mv_to_new.group("src").strip(" .!?\"'")
        nm, loc = _parse_create_folder_clause(m_mv_to_new.group("mk_rest"), default_location="Desktop")
        if nm and nm.lower() not in ("a", "the", "new", "called", "named") and src_ref:
            return {
                "tool": "create_folder_and_move",
                "name": nm,
                "location": loc,
                "source": src_ref,
            }

    # 2A-2. Compound Find/Search + Action ("find the file gow in my computer and transfer it inside God of War",
    #       "find a file called g o w in my computer and transfer rate into God of War",
    #       "search Downloads for resume.pdf and move it to COLLEGE", "find GoW.exe and open it / show it in Finder")
    m_find_act = re.match(
        r"^(?:search(?:\s+for)?|look\s+(?:for|up)|find(?:\s+(?:me|out\s+where))?|locate)\s+"
        r"(?P<find_body>.+?)"
        r"(?:\s*,?\s*(?:and\s+then|and|then)\s+)"
        r"(?P<act_body>(?:move|transfer|put|add|place|shift|store|drop|open|launch|show|reveal|rename)\b.+?)\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if (
        m_find_act
        and not re.search(
            r"\b(?:google|youtube|web|online|internet|github|wikipedia|reddit|amazon|email|e-mail|mail|inbox|whatsapp|spotify|apple\s+music|weather|news|study\s+docs?|money|funds|rupees|dollars|bank|upi|payment)\b"
            rf"|\b(?:in|on|using|via)\s+{_NAMED_BROWSER_PAT}\b",
            low,
        )
    ):
        q_val, loc_val, ft_val, pref_kind = _parse_find_subject_clause(m_find_act.group("find_body"))
        act_body = (m_find_act.group("act_body") or "").strip(" .!?\"'")
        if q_val:
            # A) Move/transfer into a NEW folder -> create_folder_and_move
            m_fa_new = re.match(
                r"^(?:move|transfer|put|add|place|shift|store|drop)\s+"
                r"(?:(?:it|that|this|rate|that\s+(?:file|folder|one)|the\s+(?:file|folder|one)|this\s+(?:file|folder))\s+)?"
                r"(?:to|into|inside|in)\s+(?:a\s+)?new\s+(?:folder|directory)\s+(?P<mk_rest>.+)$",
                act_body,
                re.IGNORECASE,
            )
            if m_fa_new:
                nm, loc_new = _parse_create_folder_clause(m_fa_new.group("mk_rest"), default_location="Desktop")
                if nm and nm.lower() not in ("a", "the", "new", "called", "named"):
                    return {
                        "tool": "create_folder_and_move",
                        "name": nm,
                        "location": loc_new,
                        "source": q_val,
                        "source_folder": loc_val,
                        "prefer_kind": pref_kind,
                    }

            # B) Move/transfer into a destination folder (handles STT "transfer rate into ..." as "transfer it into ...")
            m_fa_mv = re.match(
                r"^(?:move|transfer|put|add|place|shift|store|drop)\s+"
                r"(?:(?:it|that|this|rate|that\s+(?:file|folder|one)|the\s+(?:file|folder|one)|this\s+(?:file|folder))\s+)?"
                r"(?:to|into|inside|in)\s+(?:my\s+|the\s+|this\s+|that\s+)?"
                r"(?:(?:folder|directory)\s+(?:called\s+|named\s+)?)?(?P<dst>.+)$",
                act_body,
                re.IGNORECASE,
            )
            if m_fa_mv:
                dst_clean = m_fa_mv.group("dst").strip(" .!?\"'")
                if dst_clean:
                    return {
                        "tool": "find_and_move_file",
                        "query": q_val,
                        "source_folder": loc_val,
                        "file_type": ft_val,
                        "prefer_kind": pref_kind,
                        "destination": dst_clean,
                    }

            # C) Open it
            if re.match(r"^(?:open|launch)\s+(?:it|that|this|that\s+(?:file|folder)|the\s+(?:file|folder))$", act_body, re.IGNORECASE):
                return {"tool": "open_file", "query": q_val, "folder": loc_val}

            # D) Reveal/show it in Finder
            if re.match(r"^(?:show|reveal)\s+(?:it|that|this|that\s+(?:file|folder))\s+in\s+finder$", act_body, re.IGNORECASE):
                return {"tool": "reveal_in_finder", "query": q_val, "folder": loc_val}

            # E) Rename it to <new_name>
            m_fa_rn = re.match(
                r"^rename\s+(?:it|that|this|that\s+(?:file|folder)|the\s+(?:file|folder))\s+to\s+(?P<new>.+)$",
                act_body,
                re.IGNORECASE,
            )
            if m_fa_rn:
                return {"tool": "rename_file", "source": q_val, "folder": loc_val, "new_name": m_fa_rn.group("new").strip(" .!?\"'")}

    # 2B. Create Folder(s) ("create a folder called/named Hackathon on Desktop", "make a folder on Desktop named OS", "make a new folder for DSA")
    m_mk_multi = re.match(
        r"^(?:create|make)\s+(?:new\s+)?folders\s+(?P<names>.+?)\s+(?:in|on|inside|under)\s+(?:my\s+|the\s+|this\s+)?(?P<loc>.+?)\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_mk_multi:
        raw_names = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", m_mk_multi.group("names"), flags=re.IGNORECASE)
        names = [re.sub(r"^and\s+", "", n.strip(" .!?\"'"), flags=re.IGNORECASE).strip() for n in raw_names]
        names = [n for n in names if n]
        if names:
            return {"tool": "create_folder", "name": names[0], "siblings": names[1:], "location": m_mk_multi.group("loc").strip()}

    m_mk_dir = re.match(
        r"^(?:create|make|add|new)\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\s+"
        r"(?P<rest>.+?)(?:\s+and\s+(?P<and_open>open\s+it))?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_mk_dir:
        nm, loc = _parse_create_folder_clause(m_mk_dir.group("rest"), default_location="Desktop")
        if nm and nm.lower() not in ("a", "the", "new", "called", "named"):
            return {
                "tool": "create_folder",
                "name": nm,
                "location": loc or "Desktop",
                "open_in_finder": bool(m_mk_dir.group("and_open")),
            }

    # 3. Create File ("create a text/markdown/python file called/named X on Desktop [with/saying ...]")
    m_mk_file = re.match(
        r"^(?:create|make|write)\s+(?:a\s+)?(?:new\s+)?(?:(?P<ftype>text|markdown|md|python|py|json|html|csv|note)\s+)?file\s+"
        r"(?:(?:called|named|with\s+(?:the\s+)?name)\s+)?(?P<name>.+?)"
        r"(?:\s+(?:in|on|inside|under)\s+(?:my\s+|the\s+|this\s+)?(?P<loc>desktop|downloads?|documents?|[A-Za-z0-9_\- ]+?(?:\s+folder)?))?"
        r"(?:\s+(?:with|containing|about|saying)\s+(?P<body>.+))?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_mk_file:
        fname = m_mk_file.group("name").strip(" .!?\"'")
        ftype = (m_mk_file.group("ftype") or "").lower()
        loc = (m_mk_file.group("loc") or "Desktop").strip(" .!?\"'")
        body = (m_mk_file.group("body") or "").strip()
        ext_map = {"text": ".txt", "markdown": ".md", "md": ".md", "python": ".py", "py": ".py", "json": ".json", "html": ".html", "csv": ".csv", "note": ".md"}
        if "." not in fname and ftype in ext_map:
            fname = f"{fname}{ext_map[ftype]}"
        return {"tool": "create_file", "filename": fname, "location": loc, "content_prompt": body}

    # 4. Organize folder by file type ("organize my Downloads folder", "clean up my Desktop screenshots")
    if re.search(r"\b(?:organize|sort|tidy(?:\s+up)?|clean\s+up)\s+(?:my\s+|the\s+|all\s+(?:files\s+)?(?:in|on)\s+(?:my\s+|the\s+)?)?(?:downloads?|desktop|documents?)(?:\s+(?:folder|files|screenshots?))?\b", low):
        fld = "Downloads"
        if "desktop" in low:
            fld = "Desktop"
        elif "document" in low:
            fld = "Documents"
        return {"tool": "organize_folder", "folder": fld, "screenshots_only": "screenshot" in low}

    # 5. Reveal in Finder ("show X in Finder", "reveal X in Finder")
    m_rev = re.match(
        r"^(?:show|reveal|locate)\s+(?:the\s+|my\s+)?(?:(?:file|folder|pdf)\s+(?:called\s+|named\s+)?)?(?P<q>.+?)\s+in\s+finder\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_rev:
        return {"tool": "reveal_in_finder", "query": m_rev.group("q").strip(" .!?\"'")}

    # 6. Direct Open File / Folder ("open the file named Term 2 Math", "open folder COLLEGE", "open Term 2 Math.pdf", "open my Downloads folder")
    m_open_explicit = re.match(
        r"^(?:open|launch)\s+(?:the\s+|my\s+)?(?P<kind>file|folder|directory|pdf|document)\s+"
        r"(?:(?:called|named)\s+)?(?P<q>.+?)(?:\s+(?:on|in|from)\s+(?:my\s+|the\s+)?(?P<loc>desktop|downloads?|documents?|[A-Za-z0-9_\- ]+?\s+folder))?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_open_explicit and not re.search(r"\bstudy\s+docs?\b", low):
        return {
            "tool": "open_file",
            "query": m_open_explicit.group("q").strip(" .!?\"'"),
            "folder": (m_open_explicit.group("loc") or "").strip(),
        }

    m_open_folder_tail = re.match(
        r"^(?:open|launch)\s+(?:the\s+|my\s+)?(?P<q>desktop|downloads?|documents?|movies|pictures|music|[A-Za-z0-9_\- ]+?\s+folder)\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_open_folder_tail and not re.search(r"\bstudy\s+docs?\b", low):
        return {"tool": "open_file", "query": re.sub(r"\s+folder$", "", m_open_folder_tail.group("q"), flags=re.IGNORECASE).strip()}

    m_open_ext = re.match(r"^(?:open|launch)\s+(?:the\s+|my\s+)?(?P<q>.+\.[a-z0-9]{2,5})\s*[.!?]*$", cleaned, re.IGNORECASE)
    if (
        m_open_ext
        and not re.search(r"https?://|\.(?:com|org|net|io|ai|dev|edu|gov|in|co|xyz|gg|tv|me)\b", m_open_ext.group("q"), re.IGNORECASE)
        and not re.search(rf"^{_NAMED_BROWSER_PAT}\b|\b(?:in|on|using|via)\s+{_NAMED_BROWSER_PAT}\b", m_open_ext.group("q"), re.IGNORECASE)
    ):
        return {"tool": "open_file", "query": m_open_ext.group("q").strip(" .!?\"'")}

    # 7. Move / Transfer file/folder ("move Term 2 Math to COLLEGE folder", "transfer GoW.exe to God of War")
    m_mv = re.match(
        r"^(?:move|transfer)\s+(?:the\s+|my\s+)?(?:(?:file|folder|pdf)\s+(?:called\s+|named\s+)?)?(?P<src>.+?)\s+(?:to|into|inside|in)\s+(?:my\s+|the\s+)?(?P<dst>.+?)\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_mv and not re.search(r"\b(?:left\s+half|right\s+half|center|screen|window|money|funds|rupees|dollars|bank|upi|payment)\b", low):
        src_q = m_mv.group("src").strip(" .!?\"'")
        dst_q = m_mv.group("dst").strip(" .!?\"'")
        if re.search(r"\b(?:latest|last|newest|most\s+recent)\s+(?:file\s+i\s+)?download", src_q, re.IGNORECASE):
            return {"tool": "move_latest_download", "destination": dst_q}
        return {"tool": "move_file", "source": src_q, "destination": dst_q}

    # 8. Rename file/folder ("rename X [on Desktop] to Y")
    m_rn = re.match(
        r"^rename\s+(?:the\s+|my\s+)?(?:(?:file|folder)\s+(?:called\s+|named\s+)?)?(?P<src>.+?)(?:\s+(?:in|on)\s+(?:my\s+|the\s+)?(?P<loc>desktop|downloads?|documents?))?\s+to\s+(?P<new>.+?)\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_rn:
        return {
            "tool": "rename_file",
            "source": m_rn.group("src").strip(" .!?\"'"),
            "folder": (m_rn.group("loc") or "").strip(),
            "new_name": m_rn.group("new").strip(" .!?\"'"),
        }

    # 9. Summarize / read a local file ("summarize the file X", "read the pdf X on Desktop")
    m_sum_f = re.match(
        r"^(?:summarize|read|explain|what(?:'s|\s+is)\s+in(?:side)?)\s+(?:the\s+|my\s+)?(?P<kind>file|pdf|text\s+file|markdown\s+file|document)\s+(?:(?:called|named)\s+)?(?P<q>.+?)(?:\s+(?:on|in|from)\s+(?:my\s+|the\s+)?(?P<loc>desktop|downloads?|documents?))?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_sum_f and not re.search(r"\b(?:study\s+docs?|syllabus|email|mail)\b", low):
        return {
            "tool": "summarize_file",
            "query": m_sum_f.group("q").strip(" .!?\"'"),
            "folder": (m_sum_f.group("loc") or "").strip(),
            "question": raw,
        }

    # 10. Latest / recent downloads or Desktop files
    if re.search(
        r"\b(?:latest|last|newest|most\s+recent)\s+(?:files?\s+)?(?:i\s+)?(?:downloaded|downloads?|on\s+(?:my\s+)?desktop|in\s+(?:my\s+)?(?:downloads?|documents?))\b"
        r"|\bwhat(?:'s|\s+is|\s+are)\s+(?:the\s+)?(?:latest|recent|newest)\s+(?:files?|pdfs?|downloads?)\b",
        low,
    ):
        fld = "Downloads" if "download" in low else ("Desktop" if "desktop" in low else ("Documents" if "document" in low else "Downloads"))
        ft = "pdf" if "pdf" in low else ("image" if re.search(r"\b(?:images?|photos?|screenshots?)\b", low) else "")
        return {"tool": "search_files", "query": "", "folder": fld, "file_type": ft, "recent_only": True}

    # 11. List contents of a folder ("what's in my Desktop/Downloads/COLLEGE folder", "list files in Downloads")
    m_list_f = re.match(
        r"^(?:what(?:'s|\s+is|\s+are)\s+(?:in|inside|on)|list\s+(?:all\s+)?(?:the\s+)?(?:files|folders|pdfs|items)\s+(?:in|inside|on)|show\s+(?:me\s+)?(?:the\s+)?(?:files|folders|pdfs)\s+(?:in|inside|on))\s+(?:my\s+|the\s+)?(?P<loc>.+?)\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_list_f and not re.search(r"\b(?:inbox|email|mail|whatsapp|calendar|clipboard|study\s+docs?)\b", low):
        loc_raw = m_list_f.group("loc").strip(" .!?\"'")
        if re.search(r"\b(?:desktop|downloads?|documents?|movies|pictures|music|folder)\b", loc_raw, re.IGNORECASE) or _resolve_safe_directory(loc_raw) is not None:
            ft = "pdf" if "pdf" in low else ("folder" if "folders" in low else "")
            return {"tool": "search_files", "query": "", "folder": loc_raw, "file_type": ft, "recent_only": True}

    # 12. Spotlight / Mac File Search (handles ALL natural conversational grammar!)
    not_other_domain = not re.search(
        r"\b(?:google|youtube|web|online|internet|github|wikipedia|reddit|amazon|email|e-mail|mail|inbox|whatsapp|spotify|apple\s+music|weather|news|study\s+docs?)\b"
        rf"|\b(?:in|on|using|via)\s+{_NAMED_BROWSER_PAT}\b",
        low,
    )
    has_compound_action_tail = bool(
        re.search(
            r"\b(?:and|then)\s+(?:move|transfer|put|add|place|shift|store|drop|open|launch|show|reveal|rename|create|make)\b",
            low,
        )
    )
    if not_other_domain and not has_compound_action_tail:
        # 12A. Location-first: "search my computer for X", "search in Downloads for a pdf called Y", "check my Desktop for notes", "look inside COLLEGE folder for X"
        _loc_first_pat = (
            r"(?:(?:(?:on|in|inside|through|across)\s+)?(?:my\s+|the\s+|this\s+)?"
            r"(?P<loc_std>mac|macbook|computer|laptop|pc|system|machine|local\s+(?:files|storage|drive)|"
            r"desktop|downloads?|documents?|movies|pictures|music)|"
            r"(?:on|in|inside|through|across)\s+(?:my\s+|the\s+|this\s+)?(?P<loc_dir>[A-Za-z0-9_\- ]+?\s+(?:folder|directory)))"
        )
        m_loc_srch = re.match(
            r"^(?:search|check|scan|browse|look)\s+"
            + _loc_first_pat
            + r"\s+(?:to\s+(?:see|find|check)\s+if\s+(?:i\s+have|there(?:'s|\s+is))\s+|for\s+|about\s+)?"
            r"(?:(?:a|an|the|my|all|any|this|that)\s+)?"
            r"(?:(?P<ftype>file|files|folder|folders|directory|pdf|pdfs|image|images|photo|photos|screenshot|screenshots|video|videos|document|documents|doc|docs|ppt|slides|excel|zip|python)\s+)?"
            r"(?:(?:called|named|titled|with\s+(?:the\s+)?name|matching)\s+)?(?P<q>.+?)\s*[.!?]*$",
            cleaned,
            re.IGNORECASE,
        )
        if m_loc_srch:
            q_val, loc_val, ft_val = _normalize_search_loc_and_type(
                m_loc_srch.group("loc_std") or m_loc_srch.group("loc_dir") or "",
                m_loc_srch.group("ftype") or "",
                m_loc_srch.group("q"),
            )
            if q_val or ft_val:
                return {"tool": "search_files", "query": q_val, "folder": loc_val, "file_type": ft_val}

        # 12B. "do I have / is there / where did I save / see if I have a file called X [on my mac]"
        m_exist = re.match(
            r"^(?:(?:do\s+i\s+have|is\s+there|are\s+there|check\s+(?:if|whether)\s+(?:i\s+have|there(?:'s|\s+is))|"
            r"see\s+if\s+(?:i\s+have|there(?:'s|\s+is))|where\s+(?:did\s+i\s+(?:save|put|store|download)|is))\s+)"
            r"(?:(?:a|an|the|my|any)\s+)?(?:(?P<ftype>file|files|folder|folders|directory|pdf|pdfs|image|images|photo|photos|document|documents|doc|docs)\s+)?"
            r"(?:(?:called|named|titled|with\s+(?:the\s+)?name)\s+)?(?P<q>.+?)"
            r"(?:\s+(?:on|in|inside|from|saved\s+in)\s+(?:my\s+|the\s+|this\s+)?(?P<loc>" + _LOCAL_DEVICE_LOC_PAT + r"))?\s*[.!?]*$",
            cleaned,
            re.IGNORECASE,
        )
        if m_exist and (
            m_exist.group("ftype")
            or m_exist.group("loc")
            or _KNOWN_EXT_RE.search(cleaned)
            or re.search(r"\b(?:did\s+i\s+(?:save|put|store|download)|called|named|file|folder)\b", low)
        ):
            q_val, loc_val, ft_val = _normalize_search_loc_and_type(
                m_exist.group("loc") or "",
                m_exist.group("ftype") or "",
                m_exist.group("q"),
            )
            if q_val or ft_val:
                return {"tool": "search_files", "query": q_val, "folder": loc_val, "file_type": ft_val}

        # 12C. Subject-first: "search for a file named X", "search for X in my computer", "look for X on my Mac", "find all pdfs in Downloads"
        m_srch = re.match(
            r"^(?:search(?:\s+for)?|look\s+(?:for|up)|find(?:\s+(?:me|all|out\s+where))?|locate)\s+"
            r"(?:(?:a|an|the|my|all|any|this|that)\s+)?"
            r"(?:(?P<ftype>file|files|folder|folders|directory|pdf|pdfs|image|images|photo|photos|screenshot|screenshots|video|videos|document|documents|doc|docs|ppt|slides|excel|zip|python)\b\s*)?"
            r"(?:(?:on|in|inside)\s+(?:my\s+|the\s+|this\s+)?(?P<loc_mid>desktop|downloads?|documents?|mac|computer|laptop)\b\s*)?"
            r"(?:(?:called|named|titled|with\s+(?:the\s+)?name|about|for|matching)\b\s*)?"
            r"(?P<q>.*?)"
            r"(?:\s+(?:on|in|inside|from|across)\s+(?:my\s+|the\s+|this\s+)?(?P<loc>" + _LOCAL_DEVICE_LOC_PAT + r"))?\s*[.!?]*$",
            cleaned,
            re.IGNORECASE,
        )
        if m_srch:
            loc_raw = m_srch.group("loc") or m_srch.group("loc_mid") or ""
            has_file_signal = bool(
                m_srch.group("ftype")
                or loc_raw
                or _KNOWN_EXT_RE.search(cleaned)
                or re.search(
                    r"\b(?:file|files|folder|folders|directory|pdf|pdfs|docx?|pptx?|xlsx?|desktop|downloads?|documents?|"
                    r"on\s+(?:my\s+|this\s+)?(?:mac|macbook|computer|laptop)|in\s+(?:my\s+|this\s+)?(?:mac|macbook|computer|laptop))\b",
                    low,
                )
            )
            if has_file_signal:
                raw_q_part = m_srch.group("q")
                if m_srch.group("ftype"):
                    # Handle STT dropping '-ed' in "find a file call God of War"
                    raw_q_part = re.sub(r"^call\s+", "", raw_q_part.strip(), flags=re.IGNORECASE)
                q_val, loc_val, ft_val = _normalize_search_loc_and_type(
                    loc_raw,
                    m_srch.group("ftype") or "",
                    raw_q_part,
                )
                if q_val or ft_val:
                    return {"tool": "search_files", "query": q_val, "folder": loc_val, "file_type": ft_val}

    # 12. Copy to clipboard ("copy <text> to my clipboard")
    m_cp = re.match(
        r"^(?:copy|put)\s+(?P<txt>.+?)\s+(?:to|into|in|on)\s+(?:my\s+|the\s+)?clipboard\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_cp:
        return {"tool": "copy_to_clipboard", "text": m_cp.group("txt").strip(" \"'")}

    # 13. Create Apple Note ("create an Apple Note titled X with Y", "make a note in Apple Notes about X")
    m_note = re.match(
        r"^(?:create|make|add|write)\s+(?:a\s+|an\s+)?(?:new\s+)?(?:apple\s+note|note\s+in\s+apple\s+notes)\s*"
        r"(?:(?:titled|called|named|about)\s+)?(?P<title>.+?)(?:\s+(?:with|saying|containing|body)\s+(?P<body>.+))?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_note:
        return {
            "tool": "create_apple_note",
            "title": m_note.group("title").strip(" .!?\"'"),
            "body": (m_note.group("body") or "").strip(),
        }

    # 14. Window Management ("put Chrome on the left half", "maximize VS Code", "minimize this window", "hide other apps")
    if re.search(r"\bhide\s+(?:all\s+)?other\s+(?:apps?|windows?)\b", low):
        return {"tool": "manage_window", "action": "hide_others", "app": ""}
    m_tile = re.match(
        r"^(?:put|move|snap|tile|place)\s+(?:(?P<app>.+?)\s+)?(?:to\s+|on\s+)?(?:the\s+)?(?P<side>left|right)(?:\s+half|\s+side)?(?:\s+of\s+(?:my\s+|the\s+)?screen)?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_tile:
        app_raw = (m_tile.group("app") or "").strip(" .!?\"'")
        if app_raw.lower() in ("this", "this window", "the window", "window", "current window"):
            app_raw = ""
        return {"tool": "manage_window", "action": m_tile.group("side").lower(), "app": app_raw}
    m_max = re.match(
        r"^(?P<act>maximize|minimize|center)\s+(?:the\s+)?(?P<app>.+?)(?:\s+window)?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_max:
        app_raw = m_max.group("app").strip(" .!?\"'")
        if app_raw.lower() in ("this", "this window", "the window", "window", "current", "current window"):
            app_raw = ""
        return {"tool": "manage_window", "action": m_max.group("act").lower(), "app": app_raw}

    # 15. Display Brightness / Running Apps / Wi-Fi / Display Sleep
    if re.search(r"\b(?:turn\s+up|increase|raise|higher)\s+(?:the\s+|my\s+)?(?:screen\s+)?brightness\b|\bbrightness\s+up\b|\bbrighter\s+screen\b", low):
        return {"tool": "set_brightness", "direction": "up", "steps": 3}
    if re.search(r"\b(?:turn\s+down|decrease|lower|dim)\s+(?:the\s+|my\s+)?(?:screen\s+)?(?:brightness|screen)\b|\bbrightness\s+down\b|\bdim\s+(?:the\s+|my\s+)?screen\b", low):
        return {"tool": "set_brightness", "direction": "down", "steps": 3}
    if re.search(r"\b(?:what\s+apps?\s+are\s+(?:open|running)|list\s+(?:my\s+)?(?:open|running)\s+apps?)\b", low):
        return {"tool": "list_running_apps"}
    if re.search(r"\b(?:what(?:'s|\s+is)\s+my\s+(?:wi-?fi|local\s+ip|ip\s+address)|which\s+wi-?fi\s+am\s+i\s+on)\b", low):
        return {"tool": "get_wifi_info"}
    if re.search(r"\b(?:put\s+(?:my\s+|the\s+)?(?:display|screen)\s+to\s+sleep|turn\s+off\s+(?:my\s+|the\s+)?(?:display|screen)|sleep\s+display)\b", low):
        return {"tool": "sleep_display"}

    return None


# ---------------------------------------------------------------------------
# 6. Background Countdown Timer Manager
# ---------------------------------------------------------------------------


class TimerManager:
    """Thread-safe background countdown timers with spoken HUD completion notifications."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._timers: dict[str, dict[str, Any]] = {}
        self._completed_alerts: list[dict[str, Any]] = []

    def start_timer(self, seconds: int, label: str = "") -> dict[str, Any]:
        secs = max(1, min(86400, int(seconds)))
        clean_label = str(label or "").strip() or self._format_duration(secs)
        tid = f"tmr-{uuid.uuid4().hex[:8]}"
        now = time.time()
        ends_at = now + secs

        def _on_fire() -> None:
            alert = {
                "id": tid,
                "label": clean_label,
                "duration_sec": secs,
                "fired_at": datetime.now(timezone.utc).isoformat(),
                "message": f"Sir, your {clean_label} timer is up!",
            }
            with self._lock:
                self._timers.pop(tid, None)
                self._completed_alerts.append(alert)
                self._completed_alerts = self._completed_alerts[-10:]
            if platform_bridge.is_windows():
                platform_bridge.send_windows_toast("JARVIS Timer Complete", alert["message"])
            elif platform_bridge.is_macos():
                safe_msg = alert["message"].replace('"', '\\"')
                subprocess.run(
                    ["osascript", "-e", f'display notification "{safe_msg}" with title "J.A.R.V.I.S" sound name "Glass"'],
                    capture_output=True,
                    check=False,
                    timeout=5,
                )

        t_obj = threading.Timer(secs, _on_fire)
        t_obj.daemon = True
        with self._lock:
            self._timers[tid] = {
                "id": tid,
                "label": clean_label,
                "duration_sec": secs,
                "ends_at": ends_at,
                "timer": t_obj,
            }
        t_obj.start()
        return {
            "ok": True,
            "id": tid,
            "label": clean_label,
            "duration_sec": secs,
            "answer": f"Started a {self._format_duration(secs)} timer" + (f" for {label}" if label else "") + ", sir.",
        }

    def list_active(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            out: list[dict[str, Any]] = []
            for item in self._timers.values():
                rem = max(0, int(round(item["ends_at"] - now)))
                out.append(
                    {
                        "id": item["id"],
                        "label": item["label"],
                        "duration_sec": item["duration_sec"],
                        "remaining_sec": rem,
                        "remaining_display": self._format_duration(rem),
                    }
                )
            return out

    def cancel_all(self) -> int:
        with self._lock:
            count = len(self._timers)
            for item in self._timers.values():
                try:
                    item["timer"].cancel()
                except Exception:
                    pass
            self._timers.clear()
            return count

    def pop_due_alerts(self) -> list[dict[str, Any]]:
        with self._lock:
            alerts = list(self._completed_alerts)
            self._completed_alerts.clear()
            return alerts

    @staticmethod
    def _format_duration(seconds: int) -> str:
        s = max(0, int(seconds))
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        parts: list[str] = []
        if h:
            parts.append(f"{h} hour" + ("s" if h != 1 else ""))
        if m:
            parts.append(f"{m} minute" + ("s" if m != 1 else ""))
        if sec and not h:
            parts.append(f"{sec} second" + ("s" if sec != 1 else ""))
        return " ".join(parts) or "0 seconds"


DEFAULT_TIMERS = TimerManager()


def parse_timer_duration_seconds(text: str) -> int | None:
    low = str(text or "").lower()
    total = 0
    for val, unit in re.findall(r"(\d+)\s*(hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b", low):
        n = int(val)
        if unit.startswith("h"):
            total += n * 3600
        elif unit.startswith("m"):
            total += n * 60
        elif unit.startswith("s"):
            total += n
    return total if total > 0 else None


def detect_system_fast_intent(text: str) -> dict[str, Any] | None:
    """Fast-path deterministic detector for volume, dark mode, screenshot, battery/stats, lock, timer, clipboard, and screen vision."""
    raw = str(text or "").strip()
    if not raw:
        return None
    low = raw.lower()

    # Screen Vision ("what's on my screen", "look at my screen", "explain this error on my screen")
    if re.search(
        r"\b(?:what(?:'s|\s+is)\s+on\s+my\s+screen|look\s+at\s+(?:my\s+)?screen|see\s+my\s+screen|"
        r"read\s+my\s+screen|analyze\s+my\s+screen|check\s+my\s+screen|"
        r"(?:explain|summarize|fix|debug|help\s+with)\s+(?:this|the)\s+(?:error|code|page|screen|window)?\s*(?:on\s+my\s+screen|i(?:'m|\s+am)\s+looking\s+at))\b",
        low,
    ):
        return {"tool": "screen_vision", "question": raw}

    # Volume set / up / down / mute / unmute
    m_vol = re.search(r"\b(?:set\s+(?:the\s+)?volume\s+to|volume\s+to|volume)\s+(\d{1,3})\s*%?", low)
    if m_vol and re.search(r"\bvolume\b", low):
        return {"tool": "set_volume", "level": max(0, min(100, int(m_vol.group(1))))}
    if re.search(r"\b(?:unmute(?:\s+(?:the\s+)?(?:volume|audio|sound|mac|pc|computer))?)\b", low):
        return {"tool": "set_volume", "muted": False}
    if re.search(r"\b(?:mute(?:\s+(?:the\s+)?(?:volume|audio|sound|mac|pc|computer))?)\b", low) and "tab" not in low:
        return {"tool": "set_volume", "muted": True}
    if re.search(r"\b(?:turn\s+up\s+(?:the\s+)?volume|volume\s+up|increase\s+(?:the\s+)?volume|louder)\b", low):
        return {"tool": "set_volume", "delta": 15}
    if re.search(r"\b(?:turn\s+down\s+(?:the\s+)?volume|volume\s+down|decrease\s+(?:the\s+)?volume|lower\s+(?:the\s+)?volume|quieter)\b", low):
        return {"tool": "set_volume", "delta": -15}

    # Dark Mode / Light Mode
    if re.search(r"\b(?:enable|turn\s+on|switch\s+to)\s+dark\s+mode\b", low):
        return {"tool": "toggle_dark_mode", "enable": True}
    if re.search(r"\b(?:disable|turn\s+off)\s+dark\s+mode\b|\b(?:switch\s+to|turn\s+on|enable)\s+light\s+mode\b", low):
        return {"tool": "toggle_dark_mode", "enable": False}
    if re.search(r"\b(?:toggle|switch)\s+dark\s+mode\b", low):
        return {"tool": "toggle_dark_mode", "enable": None}

    # Screenshot
    if re.search(r"\b(?:take|capture|grab|save)\s+(?:a\s+)?screenshot\b", low):
        return {"tool": "take_screenshot"}

    # System stats (battery, CPU, RAM, disk)
    if re.search(
        r"\b(?:battery\s+(?:level|percentage|status)|how\s+much\s+battery|what(?:'s|\s+is)\s+my\s+battery|"
        r"system\s+stats|cpu\s+(?:usage|load)|ram\s+usage|memory\s+usage|how\s+much\s+(?:storage|disk\s+space)\s+(?:is\s+left|do\s+i\s+have))\b",
        low,
    ):
        return {"tool": "get_system_stats"}

    # Lock screen (Tier 3 confirmed!)
    if re.search(r"\b(?:lock\s+(?:my\s+|the\s+)?(?:screen|mac|pc|computer|laptop))\b", low):
        return {"tool": "lock_screen"}

    # Timers
    if re.search(r"\b(?:cancel|stop|clear)\s+(?:all\s+|my\s+|the\s+)?timers?\b", low):
        return {"tool": "cancel_timers"}
    if re.search(r"\b(?:how\s+much\s+time\s+(?:is\s+)?left|check\s+(?:my\s+)?timers?|active\s+timers?)\b", low):
        return {"tool": "list_timers"}
    if re.search(r"\b(?:set|start|create)\s+(?:a\s+)?(?:pomodoro\s+|study\s+)?(?:\d+\s*(?:hours?|hrs?|minutes?|mins?|seconds?|secs?)\s+)?(?:pomodoro\s+|study\s+)?timer\b", low):
        secs = parse_timer_duration_seconds(low)
        if not secs and "pomodoro" in low:
            secs = 25 * 60
        if secs:
            m_lbl = re.search(
                r"\btimer(?:\s+for\s+\d+\s*(?:hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s))?"
                r"\s+(?:for|called|named|to)\s+"
                r"(?!\d+\s*(?:hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b)(?P<lbl>.+?)\s*[.!?]*$",
                raw,
                re.IGNORECASE,
            )
            lbl = m_lbl.group("lbl").strip(" .!?\"'") if m_lbl else ""
            if not lbl:
                lbl = "Pomodoro" if "pomodoro" in low else ("study" if "study" in low else "")
            return {"tool": "set_timer", "seconds": secs, "label": lbl}

    # Clipboard summary / read
    if re.search(r"\b(?:my\s+clipboard|what(?:'s|\s+is)\s+(?:in|on)\s+my\s+clipboard|what\s+i\s+(?:just\s+)?copied)\b", low):
        return {"tool": "read_clipboard", "question": raw}

    return None


# ---------------------------------------------------------------------------
# 7. Universal LLM Tool-Calling Catalog & Heuristic Trigger
# ---------------------------------------------------------------------------

COMPUTER_ACTION_HINT_RE = re.compile(
    r"\b(?:open|launch|start|close|quit|play|pause|resume|skip|search|find|locate|browse|tab|browser|brave|chrome|edge|safari|arc|firefox|opera|"
    r"spotify|youtube|apple\s+music|music|volume|mute|unmute|dark\s+mode|light\s+mode|screenshot|brightness|"
    r"battery|cpu|ram|storage|disk|timer|pomodoro|clipboard|copied|copy|screen|lock|sleep|wi-?fi|ip\s+address|"
    r"folder|directory|desktop|downloads?|documents?|finder|reveal|create|make|move|transfer|rename|organize|tidy|sort|"
    r"apple\s+note|window|maximize|minimize|tile|left\s+half|right\s+half|hide\s+other|running\s+apps|"
    r"file|files|pdf|pdfs)\b",
    re.IGNORECASE,
)

UNIVERSAL_TOOL_CATALOG_PROMPT = """You are JARVIS's macOS computer-action planner.
If the user is asking to perform one or more concrete computer tasks on their Mac, output STRICT JSON ONLY:
{
  "use_tools": true,
  "actions": [
    {"tool": "<tool_name>", "args": { ... }}
  ]
}
If the user is simply asking a general knowledge question, chatting, or no computer action is requested, output:
{"use_tools": false, "actions": []}

Available safe tools (maximum 5 chained actions — NEVER delete any file or folder!):
1. "open_browser_tab": {"url": "https://...", "browser": "optional default|brave|chrome|safari|arc|firefox|edge|opera"} (empty url opens a blank new tab in that browser)
2. "browser_search": {"query": "...", "engine": "google|youtube|github|wikipedia|reddit|amazon", "browser": "optional default|brave|chrome|safari|arc|firefox|edge|opera"}
3. "set_default_browser": {"browser": "brave|chrome|safari|arc|firefox|edge|opera"}
4. "play_music": {"query": "song or artist", "app": "default|spotify|apple_music|youtube|youtube_music"}
5. "set_default_music_app": {"app": "spotify|apple_music|youtube|youtube_music"}
6. "media_control": {"action": "pause|resume|next|previous"}
7. "open_app": {"app": "Visual Studio Code|Brave Browser|Google Chrome|Safari|Spotify|Discord|Terminal|Calculator|Notes|Finder|..."}
8. "close_app": {"app": "..."}  (Tier 3 confirmation required)
9. "set_volume": {"level": 0-100} OR {"delta": -20..20} OR {"muted": true|false}
10. "toggle_dark_mode": {"enable": true|false|null}
11. "take_screenshot": {}
12. "get_system_stats": {}
13. "set_timer": {"seconds": 300, "label": "study"}
14. "read_clipboard": {}
15. "copy_to_clipboard": {"text": "exact text to copy"}
16. "search_files": {"query": "optional filename/topic", "folder": "optional Desktop|Downloads|Documents|<folderName>", "file_type": "optional pdf|image|video|folder|doc|code", "recent_only": false}
17. "list_files": {"folder": "Desktop|Downloads|Documents|<folderName>", "query": "optional filter"}
18. "open_file": {"query": "filename or folder name", "folder": "optional Desktop|Downloads|Documents"}
19. "reveal_in_finder": {"query": "filename or folder name", "folder": "optional"}
20. "create_folder": {"name": "folder name or nested/path", "location": "Desktop|Downloads|Documents|<existingFolder>", "subfolders": ["optional", "subfolders"], "open_in_finder": false}
21. "create_folder_and_move": {"name": "new folder name", "location": "Desktop|Downloads|Documents|<existingFolder>", "source": "filename, path, or 'that file'/'it' from recent search", "open_in_finder": false}
22. "create_file": {"filename": "ideas.txt", "location": "Desktop|Downloads|Documents|<existingFolder>", "content_prompt": "optional description of content to write", "open_after": false}
23. "move_file": {"source": "filename", "destination": "Desktop|Downloads|Documents|<folderName>"}
23b. "find_and_move_file": {"query": "filename to search", "destination": "Desktop|Downloads|Documents|<folderName>", "source_folder": "optional Desktop|Downloads|Documents", "prefer_kind": "optional file|folder"}
24. "rename_file": {"source": "old filename", "new_name": "new filename", "folder": "optional"}
25. "organize_folder": {"folder": "Downloads|Desktop|Documents", "screenshots_only": false}
26. "summarize_file": {"query": "filename", "folder": "optional", "question": "optional focus"}
27. "create_apple_note": {"title": "Note Title", "body": "optional content or prompt"}
28. "manage_window": {"action": "left|right|maximize|center|minimize|hide_others", "app": "optional app name"}
29. "set_brightness": {"direction": "up|down", "steps": 3}
30. "list_running_apps": {}
31. "get_wifi_info": {}
32. "sleep_display": {}
33. "screen_vision": {"question": "what to inspect on screen"}
34. "lock_screen": {}  (Tier 3 confirmation required)

Rules:
- If the user specifies a browser (e.g. "open brave and search GTA5 on it", "open github in Safari"), ALWAYS pass `"browser": "brave"` (or `"safari"`, `"chrome"`, etc.) into `browser_search` or `open_browser_tab` instead of splitting into separate `open_app` + Chrome calls.
- NEVER delete, remove, erase, or trash files or folders (there is NO delete tool!).
- NEVER invent tools outside this list.
- NEVER request credential reading or payments.
- Output ONLY valid JSON with no markdown fences or commentary."""
