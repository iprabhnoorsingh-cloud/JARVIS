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


def open_url_in_chrome_or_default(url: str, *, prefer_chrome: bool = True) -> tuple[bool, str]:
    """Open a URL in a new tab in Google Chrome (when installed & preferred) or default browser."""
    target = str(url or "").strip()
    if not target:
        return False, "Empty URL."

    if platform_bridge.is_macos():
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


def browser_search(query: str, *, engine: str = "google", prefer_chrome: bool = True) -> dict[str, Any]:
    """Open a new browser tab searching Google, YouTube, GitHub, Wikipedia, Reddit, or Amazon."""
    clean_q = re.sub(r"\s+", " ", str(query or "")).strip()
    eng = str(engine or "google").strip().lower()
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
    ok, err = open_url_in_chrome_or_default(url, prefer_chrome=prefer_chrome)
    eng_label = eng.capitalize() if eng != "github" else "GitHub"
    if eng == "youtube":
        eng_label = "YouTube"
    return {
        "ok": ok,
        "engine": eng,
        "query": clean_q,
        "url": url,
        "answer": (
            f'Opened a new tab searching {eng_label} for "{clean_q}", sir.'
            if ok
            else f"Could not open browser tab: {err}"
        ),
        "error": err,
    }


def open_new_chrome_tab(url: str = "") -> dict[str, Any]:
    """Open a fresh Chrome tab (blank new tab or specified URL)."""
    target = str(url or "").strip()
    if target:
        if not re.match(r"^https?://", target, re.IGNORECASE):
            target = f"https://{target}"
        ok, err = open_url_in_chrome_or_default(target, prefer_chrome=True)
        return {
            "ok": ok,
            "url": target,
            "answer": f"Opened {target} in a new browser tab, sir." if ok else f"Could not open {target}: {err}",
            "error": err,
        }

    # Blank new Chrome tab
    if platform_bridge.is_macos() and Path("/Applications/Google Chrome.app").is_dir():
        osa = (
            'tell application "Google Chrome"\n'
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
            return {"ok": True, "url": "chrome://newtab", "answer": "Opened a new Chrome tab, sir.", "error": ""}
    ok, err = open_url_in_chrome_or_default("https://www.google.com", prefer_chrome=True)
    return {
        "ok": ok,
        "url": "https://www.google.com",
        "answer": "Opened a new browser tab, sir." if ok else f"Could not open a new browser tab: {err}",
        "error": err,
    }


def detect_browser_action_intent(text: str) -> dict[str, Any] | None:
    """
    Detect natural browser/tab/website commands:
      - "open a new chrome tab and search for <query>"
      - "open a new tab in chrome"
      - "search youtube for <query>" / "open youtube and search <query>"
      - "open github / gmail / chatgpt / https://..."
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    cleaned = re.sub(
        r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you|would\s+you)\b[\s,:]*",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()
    cleaned = re.sub(r"^(?:please|can\s+you|could\s+you)\b[\s,:]*", "", cleaned, flags=re.IGNORECASE).strip()

    # 1. "open a new [chrome/browser/edge] tab and search [for] <query>"
    m_tab_search = re.match(
        r"^(?:open|start)\s+(?:a\s+)?new\s+(?:(?:google\s+)?chrome|edge|browser)?\s*tab\s+"
        r"(?:in\s+(?:google\s+)?chrome\s+)?(?:and|to)\s+"
        r"(?:search(?:\s+(?:on\s+)?(?P<eng>google|youtube|github|wikipedia|reddit|amazon))?(?:\s+for)?|google|look\s+up)\s+(?P<q>.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_tab_search:
        q = m_tab_search.group("q").strip(" .!?")
        eng = (m_tab_search.group("eng") or "google").lower()
        return {"kind": "browser_search", "engine": eng, "query": q, "prefer_chrome": True}

    # 2. "open [google] chrome and search [for] <query>"
    m_chrome_search = re.match(
        r"^(?:open|launch)\s+(?:google\s+)?(?:chrome|edge|browser)\s+(?:and|to)\s+"
        r"(?:search(?:\s+(?:on\s+)?(?P<eng>google|youtube|github|wikipedia|reddit|amazon))?(?:\s+for)?|google|look\s+up)\s+(?P<q>.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_chrome_search:
        q = m_chrome_search.group("q").strip(" .!?")
        eng = (m_chrome_search.group("eng") or "google").lower()
        return {"kind": "browser_search", "engine": eng, "query": q, "prefer_chrome": True}

    # 3. "open a new [chrome/browser] tab [to/for <site/url>]"
    m_new_tab = re.match(
        r"^(?:open|create|start)\s+(?:a\s+)?new\s+(?:(?:google\s+)?chrome|edge|browser)?\s*tab(?:\s+in\s+(?:google\s+)?chrome)?(?:\s+(?:for|to|with|at)\s+(?P<dest>.+))?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_new_tab:
        dest = (m_new_tab.group("dest") or "").strip(" .!?")
        if not dest:
            return {"kind": "new_tab", "url": ""}
        if dest.lower() in KNOWN_WEBSITES:
            return {"kind": "new_tab", "url": KNOWN_WEBSITES[dest.lower()]}
        if re.match(r"^(?:https?://|[a-z0-9-]+\.[a-z]{2,})", dest, re.IGNORECASE):
            return {"kind": "new_tab", "url": dest}
        return {"kind": "browser_search", "engine": "google", "query": dest, "prefer_chrome": True}

    # 4. "open youtube/github/reddit/wikipedia/amazon and search [for] <query>" or "search youtube for <query>"
    m_site_search = re.match(
        r"^(?:(?:open\s+(?P<eng1>youtube|github|wikipedia|reddit|amazon)\s+(?:and|to)\s+)?search(?:\s+(?:on\s+)?(?P<eng2>youtube|github|wikipedia|reddit|amazon))?\s+(?:for\s+)?)(?P<q>.+)$",
        cleaned,
        re.IGNORECASE,
    )
    if m_site_search:
        eng = (m_site_search.group("eng1") or m_site_search.group("eng2") or "").lower()
        if eng:
            return {"kind": "browser_search", "engine": eng, "query": m_site_search.group("q").strip(" .!?"), "prefer_chrome": True}

    # 5. "open <known website or explicit domain/URL>"
    m_open_site = re.match(
        r"^(?:open|go\s+to|visit|launch)\s+(?:the\s+)?(?P<target>.+?)(?:\s+(?:website|site|in\s+(?:google\s+)?chrome|in\s+browser))?\s*[.!?]*$",
        cleaned,
        re.IGNORECASE,
    )
    if m_open_site:
        target = m_open_site.group("target").strip(" .!?")
        t_low = target.lower()
        if t_low in KNOWN_WEBSITES:
            return {"kind": "new_tab", "url": KNOWN_WEBSITES[t_low]}
        if re.match(r"^(?:https?://\S+|[a-z0-9-]+\.(?:com|org|net|io|ai|dev|edu|gov|in|co)(?:/\S*)?)$", target, re.IGNORECASE):
            return {"kind": "new_tab", "url": target}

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


def list_safe_files(folder: str = "Desktop", query: str = "", limit: int = 12) -> dict[str, Any]:
    """List or search files strictly inside Desktop, Downloads, or Documents (never credentials)."""
    f_low = str(folder or "desktop").strip().lower()
    folder_map = {
        "desktop": Path.home() / "Desktop",
        "downloads": Path.home() / "Downloads",
        "documents": Path.home() / "Documents",
        "study": PROJECT_ROOT / "study_docs",
        "study_docs": PROJECT_ROOT / "study_docs",
    }
    base = folder_map.get(f_low, Path.home() / "Desktop")
    if not base.is_dir():
        return {"ok": False, "folder": str(base), "files": [], "error": f"Folder not found: {base}"}
    q_low = str(query or "").strip().lower()
    items: list[dict[str, Any]] = []
    for entry in sorted(base.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True):
        if entry.name.startswith("."):
            continue
        if not _is_safe_user_path(entry):
            continue
        if q_low and q_low not in entry.name.lower():
            continue
        items.append({"name": entry.name, "path": str(entry), "is_dir": entry.is_dir()})
        if len(items) >= limit:
            break
    return {"ok": True, "folder": base.name, "files": items}


def open_safe_file_or_folder(query: str, folder: str = "") -> dict[str, Any]:
    """Locate and open a file or folder inside Desktop, Downloads, or Documents."""
    clean_q = str(query or "").strip(" .!?\"'")
    if not clean_q:
        return {"ok": False, "error": "Please specify which file or folder to open."}

    low_q = clean_q.lower()
    direct_folders = {
        "desktop": Path.home() / "Desktop",
        "downloads": Path.home() / "Downloads",
        "documents": Path.home() / "Documents",
    }
    if low_q in direct_folders and direct_folders[low_q].is_dir():
        ok, err = platform_bridge.open_url_cross_platform(str(direct_folders[low_q]))
        return {
            "ok": ok,
            "path": str(direct_folders[low_q]),
            "answer": f"Opened your {direct_folders[low_q].name} folder, sir." if ok else f"Could not open folder: {err}",
            "error": err,
        }

    search_folders = [folder] if folder else ["desktop", "downloads", "documents", "study_docs"]
    for fld in search_folders:
        res = list_safe_files(folder=fld, query=clean_q, limit=3)
        hits = res.get("files") or []
        if hits:
            target = Path(hits[0]["path"])
            if not _is_safe_user_path(target):
                return {"ok": False, "error": "Access to sensitive files is prohibited by policy."}
            ok, err = platform_bridge.open_url_cross_platform(str(target))
            return {
                "ok": ok,
                "path": str(target),
                "name": target.name,
                "answer": f'Opened "{target.name}" from {res["folder"]}, sir.' if ok else f"Could not open {target.name}: {err}",
                "error": err,
            }
    return {
        "ok": False,
        "answer": f'I could not find any file matching "{clean_q}" in your Desktop, Downloads, or Documents folders, sir.',
        "error": "Not found.",
    }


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
    r"\b(?:open|launch|start|close|quit|play|pause|resume|skip|search|browse|tab|chrome|edge|safari|"
    r"spotify|youtube|apple\s+music|music|volume|mute|unmute|dark\s+mode|light\s+mode|screenshot|"
    r"battery|cpu|ram|storage|disk|timer|pomodoro|clipboard|copied|screen|lock|folder|desktop|downloads|documents|"
    r"file|pdf)\b",
    re.IGNORECASE,
)

UNIVERSAL_TOOL_CATALOG_PROMPT = """You are JARVIS's cross-platform computer-action planner (macOS & Windows).
If the user is asking to perform one or more concrete computer tasks, output STRICT JSON ONLY:
{
  "use_tools": true,
  "actions": [
    {"tool": "<tool_name>", "args": { ... }}
  ]
}
If the user is simply asking a general knowledge question, chatting, or no computer action is requested, output:
{"use_tools": false, "actions": []}

Available safe tools (maximum 4 chained actions):
1. "open_browser_tab": {"url": "https://..."} (empty url opens a blank new Chrome tab)
2. "browser_search": {"query": "...", "engine": "google|youtube|github|wikipedia|reddit|amazon"}
3. "play_music": {"query": "song or artist", "app": "default|spotify|apple_music|youtube|youtube_music"}
4. "set_default_music_app": {"app": "spotify|apple_music|youtube|youtube_music"}
5. "media_control": {"action": "pause|resume|next|previous"}
6. "open_app": {"app": "Visual Studio Code|Google Chrome|Spotify|Discord|Terminal|Calculator|Notes|..."}
7. "close_app": {"app": "..."}  (Tier 3 confirmation required)
8. "set_volume": {"level": 0-100} OR {"delta": -20..20} OR {"muted": true|false}
9. "toggle_dark_mode": {"enable": true|false|null}
10. "take_screenshot": {}
11. "get_system_stats": {}
12. "set_timer": {"seconds": 300, "label": "study"}
13. "read_clipboard": {}
14. "list_files": {"folder": "Desktop|Downloads|Documents", "query": "optional filter"}
15. "open_file": {"query": "filename or folder name", "folder": "optional Desktop|Downloads|Documents"}
16. "screen_vision": {"question": "what to inspect on screen"}
17. "lock_screen": {}  (Tier 3 confirmation required)

Rules:
- NEVER invent tools outside this list.
- NEVER request destructive file deletion, credential reading, or payments.
- Output ONLY valid JSON with no markdown fences or commentary."""
