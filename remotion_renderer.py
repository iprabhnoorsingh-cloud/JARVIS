#!/usr/bin/env python3
"""
Zero-Video-Token Code-to-Video Orchestrator for JARVIS (Remotion + Free Neural TTS).

Pipeline ($0 cost, zero video-generation API tokens):
  1. Synthesize studio-grade Neural TTS voiceover using free `edge-tts`
     with exact millisecond `WordBoundary` timestamps (falling back to macOS `say` if offline).
  2. Convert structured scene blueprints into typed Remotion `ReelProps`
     (Hook, Stat Counter, Code Terminal, Before/After Compare, Staggered Steps, CTA)
     plus synchronized word-by-word kinetic captions.
  3. Render crisp 1080x1920 @ 30fps H.264 MP4 via `npx remotion render` + local Chrome/ffmpeg.
  4. Extract a clean thumbnail JPEG via `ffmpeg`.

CLI usage (for Antigravity or daily scheduled 1-2 Reels/day automation):
  .venv/bin/python remotion_renderer.py --spec path/to/reel_spec.json --out output.mp4
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import animation_studio
import platform_bridge

PROJECT_ROOT = Path(__file__).resolve().parent
REMOTION_STUDIO_DIR = PROJECT_ROOT / "remotion_studio"
DEFAULT_VOICE = "en-US-AndrewNeural"  # Warm, crisp studio narrator (100% free via edge-tts)
CHROME_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def _build_env() -> dict[str, str]:
    env = os.environ.copy()
    if platform_bridge.is_windows():
        return env
    extra = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    env["PATH"] = f"{extra}:{env.get('PATH', '')}"
    return env


def _find_bin(name: str) -> str | None:
    return platform_bridge.find_cli_binary(name)


def _find_browser_executable() -> str | None:
    if os.path.isfile(CHROME_BIN):
        return CHROME_BIN
    return platform_bridge.find_chrome_or_edge_binary()


def is_remotion_ready(studio_dir: Path = REMOTION_STUDIO_DIR) -> bool:
    return (
        studio_dir.is_dir()
        and (studio_dir / "node_modules" / "remotion").is_dir()
        and (studio_dir / "src" / "index.ts").is_file()
        and bool(_find_bin("npx"))
    )


def probe_media_duration(media_path: Path) -> float | None:
    ffprobe = _find_bin("ffprobe")
    if not ffprobe or not media_path.is_file():
        return None
    proc = subprocess.run(
        [
            ffprobe,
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


def _estimate_word_timings(text: str, total_duration: float) -> list[dict[str, Any]]:
    words = [w for w in re.split(r"\s+", str(text or "").strip()) if w]
    if not words:
        return []
    dur = max(1.5, float(total_duration))
    weights = [max(len(re.sub(r"[^A-Za-z0-9]", "", w)), 2) for w in words]
    total_w = sum(weights) or 1
    out: list[dict[str, Any]] = []
    cur = 0.08
    usable = max(0.8, dur - 0.25)
    for w, wt in zip(words, weights):
        span = usable * (wt / total_w)
        out.append({"text": w, "startSec": round(cur, 3), "endSec": round(cur + span, 3)})
        cur += span
    return out


async def _edge_tts_generate_async(
    text: str,
    out_mp3: Path,
    voice: str = DEFAULT_VOICE,
    rate: str = "+4%",
) -> list[dict[str, Any]]:
    import edge_tts  # type: ignore[import-not-found]

    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    communicate = edge_tts.Communicate(text, voice=voice, rate=rate, boundary="WordBoundary")
    words: list[dict[str, Any]] = []
    with out_mp3.open("wb") as audio_fh:
        async for chunk in communicate.stream():
            ctype = chunk.get("type")
            if ctype == "audio" and chunk.get("data"):
                audio_fh.write(chunk["data"])
            elif ctype == "WordBoundary":
                w_text = str(chunk.get("text") or "").strip()
                if not w_text:
                    continue
                offset_s = float(chunk.get("offset", 0)) / 10_000_000.0
                dur_s = float(chunk.get("duration", 0)) / 10_000_000.0
                words.append(
                    {
                        "text": w_text,
                        "startSec": round(offset_s, 3),
                        "endSec": round(offset_s + max(dur_s, 0.08), 3),
                    }
                )
    return words


def synthesize_neural_voiceover(
    text: str,
    out_mp3: Path,
    *,
    voice: str = DEFAULT_VOICE,
    rate: str = "+4%",
) -> dict[str, Any]:
    """
    Generate crisp studio-quality voiceover MP3 + exact word timestamps using free `edge-tts`.
    Falls back cleanly to macOS `say` + ffmpeg MP3 if offline.
    """
    clean_text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean_text:
        raise ValueError("Cannot synthesize empty narration text.")
    out_mp3.parent.mkdir(parents=True, exist_ok=True)

    # Primary: Microsoft Edge Neural TTS (100% free, human quality, exact WordBoundary timestamps)
    try:
        words = asyncio.run(_edge_tts_generate_async(clean_text, out_mp3, voice=voice, rate=rate))
        if out_mp3.is_file() and out_mp3.stat().st_size > 1000:
            dur = probe_media_duration(out_mp3) or (words[-1]["endSec"] + 0.4 if words else 12.0)
            if not words:
                words = _estimate_word_timings(clean_text, dur)
            return {
                "ok": True,
                "engine": "edge-tts",
                "voice": voice,
                "audio_path": str(out_mp3),
                "duration_sec": round(dur, 2),
                "words": words,
            }
    except Exception:
        pass

    # Fallback: Offline OS TTS (Windows SAPI on Windows, macOS `say` on macOS) + ffmpeg MP3
    ffmpeg_bin = _find_bin("ffmpeg")
    if platform_bridge.is_windows() and ffmpeg_bin:
        with tempfile.TemporaryDirectory(prefix="jarvis_tts_") as td:
            wav = Path(td) / "voice.wav"
            sapi_ok, sapi_err = platform_bridge.synthesize_windows_sapi_wav(clean_text, wav)
            if sapi_ok and wav.is_file():
                subprocess.run(
                    [ffmpeg_bin, "-y", "-i", str(wav), "-codec:a", "libmp3lame", "-qscale:a", "3", str(out_mp3)],
                    check=True,
                    capture_output=True,
                )
                dur = probe_media_duration(out_mp3) or 12.0
                words = _estimate_word_timings(clean_text, dur)
                return {
                    "ok": True,
                    "engine": "windows-sapi",
                    "voice": "Windows SAPI",
                    "audio_path": str(out_mp3),
                    "duration_sec": round(dur, 2),
                    "words": words,
                }
            raise RuntimeError(f"Neither edge-tts (online) nor Windows SAPI + ffmpeg succeeded: {sapi_err}")

    say_bin = _find_bin("say")
    if not ffmpeg_bin or not say_bin:
        raise RuntimeError("Neither edge-tts (online) nor offline OS TTS + ffmpeg succeeded.")

    with tempfile.TemporaryDirectory(prefix="jarvis_tts_") as td:
        aiff = Path(td) / "voice.aiff"
        proc = subprocess.run([say_bin, "-v", "Daniel", "-r", "185", "-o", str(aiff), clean_text], capture_output=True)
        if proc.returncode != 0:
            subprocess.run([say_bin, "-r", "185", "-o", str(aiff), clean_text], check=True, capture_output=True)
        subprocess.run(
            [ffmpeg_bin, "-y", "-i", str(aiff), "-codec:a", "libmp3lame", "-qscale:a", "3", str(out_mp3)],
            check=True,
            capture_output=True,
        )
    dur = probe_media_duration(out_mp3) or 12.0
    words = _estimate_word_timings(clean_text, dur)
    return {
        "ok": True,
        "engine": "macos-say",
        "voice": "Daniel",
        "audio_path": str(out_mp3),
        "duration_sec": round(dur, 2),
        "words": words,
    }


def _infer_scene_kind(idx: int, total: int, raw: dict[str, Any]) -> str:
    explicit = str(raw.get("kind") or "").strip().lower()
    if explicit in ("hook", "stat", "code", "compare", "steps", "cta"):
        return explicit
    if idx == 0:
        return "hook"
    if idx == total - 1 and total >= 3:
        return "cta"
    if raw.get("code_lines") or raw.get("codeLines"):
        return "code"
    if raw.get("stat_value") is not None or raw.get("statValue") is not None:
        return "stat"
    if raw.get("bullets") and isinstance(raw.get("bullets"), list) and len(raw["bullets"]) >= 2:
        return "steps"
    if raw.get("left_items") or raw.get("leftItems"):
        return "compare"
    text_blob = f"{raw.get('on_screen_text', '')} {raw.get('narration', '')}".lower()
    if re.search(r"\b(?:vs\.?|versus|instead\s+of|old\s+way|before)\b", text_blob):
        return "compare"
    if re.search(r"(?:\$\d+|\d+%|\d+x\b|\b\d{2,}\s+(?:hours?|minutes?|seconds?|times|percent))", text_blob):
        return "stat"
    return "steps" if idx % 2 == 1 else "code"


def build_remotion_props(
    *,
    title: str,
    raw_scenes: list[dict[str, Any]],
    words: list[dict[str, Any]],
    duration_sec: float,
    audio_public_name: str,
    theme: str = "cyber",
    accent_color: str = "#38bdf8",
    channel_tag: str = "J.A.R.V.I.S STUDIO",
) -> dict[str, Any]:
    """Convert raw scene specs into validated, evenly scaled Remotion ReelProps."""
    scenes_in = [s for s in (raw_scenes or []) if isinstance(s, dict)]
    if not scenes_in:
        scenes_in = [
            {"kind": "hook", "headline": title, "subtext": "Built 100% with code — $0 video tokens."},
            {"kind": "cta", "headline": "Follow for Daily Builds", "subtext": "Save & Subscribe"},
        ]

    # Normalize timestamps proportionally to exact audio duration
    total_dur = max(4.0, min(59.0, float(duration_sec) + 0.5))
    has_explicit_spans = all(
        s.get("start_sec") is not None and s.get("end_sec") is not None
        for s in scenes_in
    )
    raw_spans: list[tuple[float, float]] = []
    if has_explicit_spans:
        for s in scenes_in:
            st = float(s.get("start_sec", 0))
            en = float(s.get("end_sec", st + 4))
            raw_spans.append((st, max(st + 1.5, en)))
        max_end = max(en for _, en in raw_spans) or total_dur
        scale = total_dur / max_end
        spans = [(round(st * scale, 2), round(en * scale, 2)) for st, en in raw_spans]
    else:
        weights = [max(len(str(s.get("narration") or s.get("headline") or "").split()), 4) for s in scenes_in]
        tw = sum(weights) or 1
        cur = 0.0
        spans = []
        for wt in weights:
            ln = total_dur * (wt / tw)
            spans.append((round(cur, 2), round(cur + ln, 2)))
            cur += ln

    out_scenes: list[dict[str, Any]] = []
    n = len(scenes_in)
    for idx, (sc, (st_s, en_s)) in enumerate(zip(scenes_in, spans)):
        kind = _infer_scene_kind(idx, n, sc)
        headline = str(sc.get("headline") or sc.get("on_screen_text") or title).strip()[:90]
        subtext = str(sc.get("subtext") or sc.get("visual_cue") or "").strip()[:140]
        item: dict[str, Any] = {
            "kind": kind,
            "startSec": st_s,
            "endSec": en_s,
            "badge": str(sc.get("badge") or "").strip()[:32] or None,
            "headline": headline,
            "subtext": subtext or None,
        }
        if kind == "stat":
            val = sc.get("stat_value") if sc.get("stat_value") is not None else sc.get("statValue")
            prefix = str(sc.get("stat_prefix") or sc.get("statPrefix") or "")
            suffix = str(sc.get("stat_suffix") or sc.get("statSuffix") or "")
            if val is None:
                m_num = re.search(r"(\$?)(\d+(?:\.\d+)?)(%|x|\+|h|m)?", f"{headline} {sc.get('narration', '')}", re.I)
                if m_num:
                    prefix = prefix or m_num.group(1)
                    val = float(m_num.group(2)) if "." in m_num.group(2) else int(m_num.group(2))
                    suffix = suffix or (m_num.group(3) or "")
                else:
                    val = 100
                    suffix = "%"
            item["statValue"] = val
            item["statPrefix"] = prefix
            item["statSuffix"] = suffix
            item["statLabel"] = str(sc.get("stat_label") or sc.get("statLabel") or headline)
        elif kind == "code":
            c_lines = sc.get("code_lines") or sc.get("codeLines")
            if not isinstance(c_lines, list) or not c_lines:
                narr_snip = str(sc.get("narration") or headline)[:48]
                c_lines = [
                    f"// {headline[:40]}",
                    f'const pipeline = runJarvis("{narr_snip[:28]}");',
                    "await renderRemotion({ fps: 30, cost: '$0' });",
                ]
            item["codeTitle"] = str(sc.get("code_title") or sc.get("codeTitle") or "JarvisStudio.tsx")
            item["codeLines"] = [str(l) for l in c_lines[:7]]
        elif kind == "compare":
            item["leftLabel"] = str(sc.get("left_label") or sc.get("leftLabel") or "OLD WAY")
            item["leftItems"] = [str(x) for x in (sc.get("left_items") or sc.get("leftItems") or ["Manual editing", "Paid video credits"])][:3]
            item["rightLabel"] = str(sc.get("right_label") or sc.get("rightLabel") or "CODE-FIRST WAY")
            item["rightItems"] = [str(x) for x in (sc.get("right_items") or sc.get("rightItems") or [headline, "$0 video tokens"])][:3]
        elif kind == "steps":
            bullets = sc.get("bullets")
            if not isinstance(bullets, list) or not bullets:
                parts = [p.strip() for p in re.split(r"[.;!?]+", str(sc.get("narration") or headline)) if len(p.strip()) > 4]
                bullets = parts[:3] or [headline]
            item["bullets"] = [str(b)[:68] for b in bullets[:4]]

        # Remove None values cleanly
        out_scenes.append({k: v for k, v in item.items() if v is not None})

    return {
        "title": title,
        "channelTag": channel_tag,
        "theme": theme if theme in ("cyber", "obsidian", "emerald", "sunset") else "cyber",
        "accentColor": accent_color,
        "audioFile": audio_public_name,
        "durationInSeconds": round(total_dur, 2),
        "scenes": out_scenes,
        "words": words,
    }


def render_code_video(
    *,
    title: str,
    narration: str,
    scenes: list[dict[str, Any]],
    output_mp4: Path,
    thumbnail_jpg: Path | None = None,
    voice: str = DEFAULT_VOICE,
    theme: str = "cyber",
    accent_color: str = "#38bdf8",
    channel_tag: str = "J.A.R.V.I.S STUDIO",
    studio_dir: Path = REMOTION_STUDIO_DIR,
) -> dict[str, Any]:
    """
    Full zero-video-token Code-to-Video render:
      1. Neural TTS voiceover (`edge-tts`) with word-level timestamps
      2. Remotion React/TypeScript 1080x1920 @ 30fps H.264 render
      3. Thumbnail JPEG extraction
    """
    if not is_remotion_ready(studio_dir):
        return {
            "ok": False,
            "error": f"Remotion studio is not installed at {studio_dir}. Run `npm install` in remotion_studio/.",
        }

    npx_bin = _find_bin("npx")
    ffmpeg_bin = _find_bin("ffmpeg")
    if not npx_bin:
        return {"ok": False, "error": "npx not found on PATH."}

    output_mp4 = Path(output_mp4).resolve()
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    public_dir = studio_dir / "public"
    public_dir.mkdir(parents=True, exist_ok=True)

    audio_fname = f"_jarvis_tts_{os.getpid()}_{abs(hash(title)) % 100000}.mp3"
    audio_public_path = public_dir / audio_fname

    try:
        tts_res = synthesize_neural_voiceover(narration, audio_public_path, voice=voice)
        duration_sec = float(tts_res["duration_sec"])
        words = list(tts_res["words"])

        props = build_remotion_props(
            title=title,
            raw_scenes=scenes,
            words=words,
            duration_sec=duration_sec,
            audio_public_name=audio_fname,
            theme=theme,
            accent_color=accent_color,
            channel_tag=channel_tag,
        )

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as pf:
            json.dump(props, pf, ensure_ascii=False)
            props_file = Path(pf.name)

        try:
            cmd = [
                npx_bin,
                "remotion",
                "render",
                "src/index.ts",
                "JarvisReel",
                str(output_mp4),
                f"--props={props_file}",
                "--log=error",
            ]
            browser_exe = _find_browser_executable()
            if browser_exe:
                cmd.append(f"--browser-executable={browser_exe}")

            proc = subprocess.run(
                cmd,
                cwd=str(studio_dir),
                env=_build_env(),
                capture_output=True,
                text=True,
                check=False,
                timeout=360,
            )
            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or "Remotion render failed")[-500:]
                return {"ok": False, "error": f"Remotion render failed: {err_msg}"}
        finally:
            try:
                props_file.unlink(missing_ok=True)
            except Exception:
                pass

        # Extract crisp thumbnail frame
        thumb_written = ""
        if thumbnail_jpg is not None and ffmpeg_bin and output_mp4.is_file():
            thumbnail_jpg = Path(thumbnail_jpg).resolve()
            thumbnail_jpg.parent.mkdir(parents=True, exist_ok=True)
            snap_t = min(2.2, max(0.4, duration_sec * 0.25))
            subprocess.run(
                [ffmpeg_bin, "-y", "-ss", f"{snap_t:.2f}", "-i", str(output_mp4), "-frames:v", "1", "-q:v", "2", str(thumbnail_jpg)],
                capture_output=True,
                check=False,
                timeout=30,
            )
            if thumbnail_jpg.is_file():
                thumb_written = str(thumbnail_jpg)

        size_mb = round(output_mp4.stat().st_size / (1024 * 1024), 2) if output_mp4.is_file() else 0.0
        final_dur = probe_media_duration(output_mp4) or props["durationInSeconds"]
        return {
            "ok": True,
            "render_mode": "remotion_code_video",
            "tts_engine": tts_res["engine"],
            "tts_voice": tts_res["voice"],
            "word_count": len(words),
            "output_video_path": str(output_mp4),
            "thumbnail_path": thumb_written,
            "duration_sec": round(final_dur, 1),
            "size_mb": size_mb,
            "video_tokens_used": 0,
        }
    finally:
        try:
            audio_public_path.unlink(missing_ok=True)
        except Exception:
            pass


def build_animated_reel_props(
    *,
    title: str,
    style: str,
    timed_scenes: list[dict[str, Any]],
    words: list[dict[str, Any]],
    cast_map: dict[str, dict[str, Any]],
    duration_sec: float,
    audio_public_name: str,
    opening_banner: str = "",
    part_number: int = 1,
    shot_media_public: dict[int, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build typed ViralReelProps JSON for the Remotion `ViralReel` composition."""
    norm_style = animation_studio.normalize_animation_style(style)
    media_map = shot_media_public or {}
    out_scenes: list[dict[str, Any]] = []

    for idx, sc in enumerate(timed_scenes, start=1):
        speaker = str(sc.get("speaker") or "ravi").lower()
        chars = list(sc.get("characters_on_screen") or [speaker])
        if speaker not in chars:
            chars.insert(0, speaker)
        m_files = media_map.get(idx) or {}
        item: dict[str, Any] = {
            "shotId": idx,
            "startSec": round(float(sc.get("start_sec", 0.0)), 3),
            "endSec": round(float(sc.get("end_sec", 2.5)), 3),
            "speaker": speaker,
            "dialogue": str(sc.get("dialogue") or sc.get("narration") or ""),
            "emotion": str(sc.get("emotion") or "neutral"),
            "camera": str(sc.get("camera") or "two_shot"),
            "backdrop": str(sc.get("backdrop") or ("awakening_arena" if norm_style == "roblox_litrpg" else "tarmac_jet")),
            "characters": chars[:3],
            "sfx": str(sc.get("sfx") or "none"),
            "mouthLevels": list(sc.get("mouthLevels") or []),
        }
        if isinstance(sc.get("rpg_stat"), dict) and sc["rpg_stat"].get("label"):
            item["rpgStat"] = {
                "label": str(sc["rpg_stat"]["label"]),
                "value": str(sc["rpg_stat"].get("value") or "+1"),
                "color": str(sc["rpg_stat"].get("color") or "#22c55e"),
            }
        if m_files.get("video"):
            item["videoFile"] = m_files["video"]
        if m_files.get("image"):
            item["imageFile"] = m_files["image"]
        out_scenes.append(item)

    compact_cast: dict[str, dict[str, Any]] = {}
    for cid, c in cast_map.items():
        compact_cast[cid] = {
            "id": cid,
            "name": str(c.get("name") or cid.title()),
            "role": str(c.get("role") or ""),
            "avatar": c.get("avatar") if isinstance(c.get("avatar"), dict) else {},
        }

    total_dur = max(4.0, min(125.0, float(duration_sec) + 0.35))
    return {
        "title": title,
        "style": norm_style,
        "openingBanner": str(opening_banner or "").strip(),
        "partNumber": int(part_number or 1),
        "audioFile": audio_public_name,
        "durationInSeconds": round(total_dur, 2),
        "cast": compact_cast,
        "scenes": out_scenes,
        "words": words,
    }


def render_animated_reel(
    *,
    title: str,
    style: str,
    scenes: list[dict[str, Any]],
    cast_map: dict[str, dict[str, Any]],
    output_mp4: Path,
    thumbnail_jpg: Path | None = None,
    project_assets_dir: Path | None = None,
    opening_banner: str = "",
    part_number: int = 1,
    studio_dir: Path = REMOTION_STUDIO_DIR,
) -> dict[str, Any]:
    """
    Full Viral Animated Reel render (Characters + Multi-Voice Dialogue + 30fps Lip-Sync + SFX + Viral Captions):
      - Automatically composites any Kling AI / Gemini Omni per-shot `.mp4` or `.png` files
        found in `project_assets_dir/shots/shot_XX.*` when present.
      - Otherwise renders expressive animated 3D-styled puppets in Remotion at $0 video tokens!
    """
    if not is_remotion_ready(studio_dir):
        return {
            "ok": False,
            "error": f"Remotion studio is not installed at {studio_dir}. Run `npm install` in remotion_studio/.",
        }

    npx_bin = _find_bin("npx")
    ffmpeg_bin = _find_bin("ffmpeg")
    if not npx_bin:
        return {"ok": False, "error": "npx not found on PATH."}

    norm_style = animation_studio.normalize_animation_style(style)
    output_mp4 = Path(output_mp4).resolve()
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    public_dir = studio_dir / "public"
    public_dir.mkdir(parents=True, exist_ok=True)

    run_tag = f"_jarvis_anim_{os.getpid()}_{abs(hash(title)) % 100000}"
    audio_fname = f"{run_tag}.mp3"
    audio_public_path = public_dir / audio_fname
    copied_public_files: list[Path] = [audio_public_path]

    try:
        audio_res = animation_studio.synthesize_multi_character_track(
            scenes,
            cast_map,
            audio_public_path,
            style=norm_style,
            fps=30,
        )
        duration_sec = float(audio_res["duration_sec"])
        timed_scenes = list(audio_res["scenes"])
        words = list(audio_res["words"])

        # Auto-discover optional Kling AI / Gemini Omni per-shot MP4 or PNG files
        shot_media_public: dict[int, dict[str, str]] = {}
        ai_shots_used = 0
        if project_assets_dir is not None:
            discovered = animation_studio.discover_shot_media(project_assets_dir, len(timed_scenes))
            for s_idx, files_dict in discovered.items():
                pub_entry: dict[str, str] = {}
                for media_key, src_p in files_dict.items():
                    dst_name = f"{run_tag}_shot_{s_idx:02d}{src_p.suffix.lower()}"
                    dst_p = public_dir / dst_name
                    shutil.copy2(str(src_p), str(dst_p))
                    copied_public_files.append(dst_p)
                    pub_entry[media_key] = dst_name
                if pub_entry:
                    shot_media_public[s_idx] = pub_entry
                    ai_shots_used += 1

        props = build_animated_reel_props(
            title=title,
            style=norm_style,
            timed_scenes=timed_scenes,
            words=words,
            cast_map=cast_map,
            duration_sec=duration_sec,
            audio_public_name=audio_fname,
            opening_banner=opening_banner,
            part_number=part_number,
            shot_media_public=shot_media_public,
        )

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as pf:
            json.dump(props, pf, ensure_ascii=False)
            props_file = Path(pf.name)

        try:
            cmd = [
                npx_bin,
                "remotion",
                "render",
                "src/index.ts",
                "ViralReel",
                str(output_mp4),
                f"--props={props_file}",
                "--log=error",
            ]
            browser_exe = _find_browser_executable()
            if browser_exe:
                cmd.append(f"--browser-executable={browser_exe}")

            proc = subprocess.run(
                cmd,
                cwd=str(studio_dir),
                env=_build_env(),
                capture_output=True,
                text=True,
                check=False,
                timeout=420,
            )
            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or "Remotion ViralReel render failed")[-600:]
                return {"ok": False, "error": f"Remotion ViralReel render failed: {err_msg}"}
        finally:
            try:
                props_file.unlink(missing_ok=True)
            except Exception:
                pass

        thumb_written = ""
        if thumbnail_jpg is not None and ffmpeg_bin and output_mp4.is_file():
            thumbnail_jpg = Path(thumbnail_jpg).resolve()
            thumbnail_jpg.parent.mkdir(parents=True, exist_ok=True)
            snap_t = min(2.4, max(0.5, duration_sec * 0.22))
            subprocess.run(
                [ffmpeg_bin, "-y", "-ss", f"{snap_t:.2f}", "-i", str(output_mp4), "-frames:v", "1", "-q:v", "2", str(thumbnail_jpg)],
                capture_output=True,
                check=False,
                timeout=30,
            )
            if thumbnail_jpg.is_file():
                thumb_written = str(thumbnail_jpg)

        size_mb = round(output_mp4.stat().st_size / (1024 * 1024), 2) if output_mp4.is_file() else 0.0
        final_dur = probe_media_duration(output_mp4) or props["durationInSeconds"]
        return {
            "ok": True,
            "render_mode": "remotion_ai_cinema_composite" if ai_shots_used > 0 else "remotion_viral_animation",
            "style": norm_style,
            "tts_engine": audio_res["engine"],
            "voices": audio_res["voices"],
            "sfx_count": audio_res["sfx_count"],
            "ai_shots_used": ai_shots_used,
            "word_count": len(words),
            "output_video_path": str(output_mp4),
            "thumbnail_path": thumb_written,
            "duration_sec": round(final_dur, 1),
            "size_mb": size_mb,
            "video_tokens_used": 0,
            "timed_scenes": timed_scenes,
        }
    finally:
        for p in copied_public_files:
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render a 1080x1920 Reel using Remotion + free Neural TTS ($0 video tokens).")
    parser.add_argument("--spec", type=Path, required=True, help="Path to JSON reel specification")
    parser.add_argument("--out", type=Path, required=True, help="Destination MP4 file path")
    parser.add_argument("--thumb", type=Path, default=None, help="Optional thumbnail JPG path")
    parser.add_argument("--voice", default=DEFAULT_VOICE, help="edge-tts neural voice name")
    args = parser.parse_args(argv)

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    scenes = spec.get("scenes") or []
    narration = str(spec.get("narration") or " ".join(str(s.get("narration") or "") for s in scenes)).strip()
    res = render_code_video(
        title=str(spec.get("title") or "JARVIS Reel"),
        narration=narration,
        scenes=scenes,
        output_mp4=args.out,
        thumbnail_jpg=args.thumb,
        voice=str(spec.get("voice") or args.voice),
        theme=str(spec.get("theme") or "cyber"),
        accent_color=str(spec.get("accent_color") or "#38bdf8"),
        channel_tag=str(spec.get("channel_tag") or "J.A.R.V.I.S STUDIO"),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
