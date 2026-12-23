#!/usr/bin/env python3
"""
JARVIS Viral Animation Studio v2 — Characters, Multi-Voice Comedy, Lip-Sync & LitRPG Engine.

Supports 3 proven viral animated formats (plus classic explainer compatibility):
  1. `pixar_comedy`      — @raydantoons / @nateassets style: recurring Pixar 3D cast,
                           tight 1.5–3s shot-reverse-shot dialogue, status-inversion twist,
                           silent reaction beat, bold white + yellow punchword captions.
  2. `blocky_relatable`  — @thehussworld style: glossy 3D blocky/LEGO mascot,
                           escalating relatable comedy rant, 2D comic sweat/rage FX,
                           bold uppercase yellow/white captions + comment-bait hook.
  3. `roblox_litrpg`     — @tiktokstory421 / @famous_viral67 / @the.longestshift style:
                           Roblox-meets-Anime underdog power fantasy, glowing aura pillars,
                           boss/dragon reveals, Solo-Leveling RPG stat popups (`STRENGTH x2`),
                           word-by-word color-coded captions (red/orange/cyan/white), Part 1 cliffhanger.

Dual Visual Pipeline:
  - ₹0 Local Animated Mode (default instant): renders animated expressive character puppets
    in Remotion with real 30fps audio-envelope lip-sync, multi-character free neural voices
    (`edge-tts` / Gemini TTS), procedural FFmpeg comic/RPG SFX, and viral captions.
  - AI 3D Cinema Mode (Kling AI / Gemini Omni 1.2 Flash): writes a shot-by-shot character
    consistency manifest (`ai_cinema_manifest.json`) and automatically composites any
    per-shot `.mp4` / `.png` files placed in `creator_studio/projects/reel_<id>/shots/`.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import platform_bridge
import sound_engine
import style_profile

VALID_ANIMATION_STYLES = ("pixar_comedy", "blocky_relatable", "roblox_litrpg", "classic")

STYLE_LABELS: dict[str, str] = {
    "pixar_comedy": "Pixar 3D Comedy Skit",
    "blocky_relatable": "Blocky 3D Relatable Comedy",
    "roblox_litrpg": "Roblox-Anime LitRPG Series",
    "classic": "Classic Explainer",
}

VALID_EMOTIONS = (
    "neutral",
    "smug",
    "shocked",
    "angry",
    "laughing",
    "deadpan",
    "determined",
    "awkward",
)

VALID_CAMERAS = (
    "two_shot",
    "close_up",
    "over_shoulder",
    "wide_reveal",
    "low_angle",
    "overhead",
)

VALID_BACKDROPS = (
    "tarmac_jet",
    "hangar_luxury",
    "city_street",
    "cozy_room",
    "cafe",
    "castle_courtyard",
    "dark_colosseum",
    "awakening_arena",
)

VALID_SFX = ("none", "whoosh", "vine_boom", "level_up", "chime", "gasp")

# Semantic word-highlight colors modeled on @raydantoons, @famous_viral67, and @the.longestshift
RED_EMPHASIS_WORDS = {
    "erase", "monster", "destroyed", "cursed", "curse", "prison", "red", "blood",
    "dead", "kill", "cancel", "banned", "kicked", "fired", "broke", "zero", "worst",
    "trap", "betrayed", "enemy", "boss", "titan", "abyss", "wrath", "fury", "rage",
}
ORANGE_EMPHASIS_WORDS = {
    "dragon", "fire", "flame", "lava", "inferno", "phoenix", "burn", "explode",
    "power", "awaken", "awakened", "blazing", "god", "king", "titan", "ultimate",
}
CYAN_EMPHASIS_WORDS = {
    "strength", "level", "xp", "experience", "system", "skill", "rank", "stats",
    "upgrade", "unlocked", "s-rank", "shadow", "ash", "gray", "ring", "mana",
}
YELLOW_EMPHASIS_WORDS = {
    "my", "own", "their", "private", "free", "bro", "wait", "what", "that", "never",
    "grand", "million", "thousand", "billion", "secret", "truth", "forever", "single",
    "brother", "back", "catch", "stop", "part", "useless", "laughed",
}


# ---------------------------------------------------------------------------
# Default Recurring Cast Bible (consistent characters across every episode!)
# ---------------------------------------------------------------------------
DEFAULT_CAST: list[dict[str, Any]] = [
    # --- Pixar Comedy Skit cast (@raydantoons / @nateassets archetype) ---
    {
        "id": "ravi",
        "name": "Ravi",
        "style": "pixar_comedy",
        "role": "Deadpan Protagonist",
        "archetype": "Calm, understated young founder/owner with dry comebacks",
        "appearance": (
            "3D Pixar-style stylized young man in his early 20s, curly dark hair, thin round glasses, "
            "fitted black polo shirt, small silver chain, wireless earbuds, warm golden-hour skin shading, slight smirk"
        ),
        "avatar": {
            "renderType": "pixar",
            "skin": "#d69c72",
            "hairStyle": "curly",
            "hairColor": "#1f1a18",
            "shirtColor": "#151821",
            "accentColor": "#facc15",
            "accessories": ["glasses", "earbuds", "chain"],
            "bodyType": "slim",
            "eyeStyle": "pixar",
        },
        "voice": {"edge": "en-US-AndrewNeural", "rate": "+2%", "pitch": "-2Hz", "macos": "Daniel"},
        "gemini_voice": "Puck",
        "kling_element_id": "",
        "portrait_path": "",
    },
    {
        "id": "arjun",
        "name": "Arjun",
        "style": "pixar_comedy",
        "role": "Chill Wingman",
        "archetype": "Tall, unbothered best friend with crisp reactions",
        "appearance": (
            "3D Pixar-style tall young man in his early 20s, voluminous curly dark hair, neat goatee, "
            "fitted black t-shirt, gold chain necklace, gold wristwatch, relaxed confident posture"
        ),
        "avatar": {
            "renderType": "pixar",
            "skin": "#c98b60",
            "hairStyle": "curly_tall",
            "hairColor": "#1a1514",
            "shirtColor": "#11131a",
            "accentColor": "#f59e0b",
            "accessories": ["goatee", "chain", "watch"],
            "bodyType": "tall",
            "eyeStyle": "pixar",
        },
        "voice": {"edge": "en-US-BrianNeural", "rate": "+0%", "pitch": "-4Hz", "macos": "Fred"},
        "gemini_voice": "Charon",
        "kling_element_id": "",
        "portrait_path": "",
    },
    {
        "id": "vikram",
        "name": "Vikram",
        "style": "pixar_comedy",
        "role": "Entitled Flexer (Antagonist)",
        "archetype": "Loud, arrogant rich guy who always flexes too early and gets humbled",
        "appearance": (
            "3D Pixar-style older man in his late 40s, slicked-back salt-and-pepper hair, sunglasses perched on forehead, "
            "flashy beige designer suit with open white collar, thick gold chain, exaggerated expressive eyebrows"
        ),
        "avatar": {
            "renderType": "pixar",
            "skin": "#e1ac86",
            "hairStyle": "slick_grey",
            "hairColor": "#64748b",
            "shirtColor": "#d6c5a3",
            "accentColor": "#ef4444",
            "accessories": ["sunglasses_top", "chain", "collar"],
            "bodyType": "broad",
            "eyeStyle": "pixar",
        },
        "voice": {"edge": "en-US-ChristopherNeural", "rate": "+10%", "pitch": "+2Hz", "macos": "Alex"},
        "gemini_voice": "Fenrir",
        "kling_element_id": "",
        "portrait_path": "",
    },
    {
        "id": "captain",
        "name": "Captain",
        "style": "pixar_comedy",
        "role": "Deadpan Authority / Mediator",
        "archetype": "Polite professional (pilot, manager, waiter, security) who drops the devastating twist",
        "appearance": (
            "3D Pixar-style uniformed captain/manager in crisp white dress shirt with gold shoulder epaulets, "
            "black tie, captain cap, composed polite expression"
        ),
        "avatar": {
            "renderType": "pixar",
            "skin": "#e8be9e",
            "hairStyle": "short",
            "hairColor": "#334155",
            "shirtColor": "#f8fafc",
            "accentColor": "#eab308",
            "accessories": ["cap", "tie", "epaulets"],
            "bodyType": "medium",
            "eyeStyle": "pixar",
        },
        "voice": {"edge": "en-GB-RyanNeural", "rate": "+2%", "pitch": "-3Hz", "macos": "Daniel"},
        "gemini_voice": "Algenib",
        "kling_element_id": "",
        "portrait_path": "",
    },
    {
        "id": "maya",
        "name": "Maya",
        "style": "pixar_comedy",
        "role": "Dramatic Reactor",
        "archetype": "Expressive bystander or companion who gasps and switches sides when the twist hits",
        "appearance": (
            "3D Pixar-style stylish woman with sleek bob hair, oversized white-frame sunglasses, "
            "beige tailored jacket, designer handbag, super expressive wide-eyed reactions"
        ),
        "avatar": {
            "renderType": "pixar",
            "skin": "#eec2a4",
            "hairStyle": "bob",
            "hairColor": "#eab308",
            "shirtColor": "#e7d8c1",
            "accentColor": "#f472b6",
            "accessories": ["white_shades"],
            "bodyType": "slim",
            "eyeStyle": "pixar",
        },
        "voice": {"edge": "en-US-EmmaNeural", "rate": "+8%", "pitch": "+4Hz", "macos": "Samantha"},
        "gemini_voice": "Aoede",
        "kling_element_id": "",
        "portrait_path": "",
    },
    # --- Blocky 3D Relatable Comedy cast (@thehussworld archetype) ---
    {
        "id": "huss",
        "name": "Dev",
        "style": "blocky_relatable",
        "role": "Unlucky Relatable Mascot",
        "archetype": "Over-expressive college/city guy who always catches hilarious Ls",
        "appearance": (
            "Glossy 3D blocky LEGO/Roblox-inspired toy character with rounded square head, molded spiky dark brown hair, "
            "thick printed cartoon eyebrows, light freckles, bright teal t-shirt with circular emblem"
        ),
        "avatar": {
            "renderType": "blocky",
            "skin": "#f0c097",
            "hairStyle": "spiky_block",
            "hairColor": "#3b2314",
            "shirtColor": "#14b8a6",
            "accentColor": "#facc15",
            "accessories": ["freckles", "logo_badge"],
            "bodyType": "blocky",
            "eyeStyle": "cartoon",
        },
        "voice": {"edge": "en-US-GuyNeural", "rate": "+9%", "pitch": "+3Hz", "macos": "Alex"},
        "gemini_voice": "Puck",
        "kling_element_id": "",
        "portrait_path": "",
    },
    {
        "id": "crush",
        "name": "Riya",
        "style": "blocky_relatable",
        "role": "Unintentional Heartbreaker / Friend",
        "archetype": "Cheerfully delivers devastating friend-zone or roommate requests",
        "appearance": (
            "Glossy 3D blocky LEGO/Roblox-inspired character with smooth dark ponytail hair, "
            "coral hoodie, bright cheerful smile while asking absurd favors"
        ),
        "avatar": {
            "renderType": "blocky",
            "skin": "#f3c7a5",
            "hairStyle": "bob",
            "hairColor": "#1e1b4b",
            "shirtColor": "#fb7185",
            "accentColor": "#fde047",
            "accessories": [],
            "bodyType": "blocky",
            "eyeStyle": "cartoon",
        },
        "voice": {"edge": "en-US-AvaNeural", "rate": "+6%", "pitch": "+4Hz", "macos": "Samantha"},
        "gemini_voice": "Aoede",
        "kling_element_id": "",
        "portrait_path": "",
    },
    {
        "id": "roommate",
        "name": "Sam",
        "style": "blocky_relatable",
        "role": "Chaotic Bro / Rival",
        "archetype": "Steals the spotlight effortlessly while Dev does all the work",
        "appearance": (
            "Glossy 3D blocky character with backwards cap, hoodie, sunglasses, eternal smug grin"
        ),
        "avatar": {
            "renderType": "blocky",
            "skin": "#d9a075",
            "hairStyle": "short",
            "hairColor": "#111827",
            "shirtColor": "#3b82f6",
            "accentColor": "#38bdf8",
            "accessories": ["cap"],
            "bodyType": "blocky",
            "eyeStyle": "cartoon",
        },
        "voice": {"edge": "en-US-EricNeural", "rate": "+6%", "pitch": "-2Hz", "macos": "Fred"},
        "gemini_voice": "Fenrir",
        "kling_element_id": "",
        "portrait_path": "",
    },
    # --- Roblox-Anime LitRPG cast (@tiktokstory421 / @famous_viral67 / @the.longestshift archetype) ---
    {
        "id": "kai",
        "name": "Kai",
        "style": "roblox_litrpg",
        "role": "Underdog Protagonist (Ash / Cursed Ring)",
        "archetype": "Mocked for having a 'useless' F-rank power until it secretly breaks the entire system",
        "appearance": (
            "3D Roblox-meets-Anime hybrid character with blocky torso, huge expressive glowing amber-gold anime eyes, "
            "spiky layered orange-brown anime hair, dark tactical jacket, glowing black/gray energy gauntlet"
        ),
        "avatar": {
            "renderType": "roblox_anime",
            "skin": "#f2c6a0",
            "hairStyle": "anime_spiky",
            "hairColor": "#c2592b",
            "shirtColor": "#1e293b",
            "accentColor": "#00f0ff",
            "auraColor": "#a855f7",
            "accessories": ["gauntlet", "scarf"],
            "bodyType": "roblox",
            "eyeStyle": "anime_glow",
        },
        "voice": {"edge": "en-US-SteffanNeural", "rate": "+8%", "pitch": "+1Hz", "macos": "Daniel"},
        "gemini_voice": "Puck",
        "kling_element_id": "",
        "portrait_path": "",
    },
    {
        "id": "drax",
        "name": "Lord Drax",
        "style": "roblox_litrpg",
        "role": "S-Rank Rival / Abyss Boss",
        "archetype": "Arrogant S-rank noble or colossal boss titan with fiery dragon aura",
        "appearance": (
            "Imposing 3D Roblox-Anime rival/boss with crimson spiked armor, glowing molten orange eyes, "
            "spiky crown, roaring fire-dragon aura hovering behind him"
        ),
        "avatar": {
            "renderType": "roblox_anime",
            "skin": "#e5b899",
            "hairStyle": "crown_spiky",
            "hairColor": "#dc2626",
            "shirtColor": "#450a0a",
            "accentColor": "#ff3b30",
            "auraColor": "#ff5500",
            "accessories": ["crown", "armor"],
            "bodyType": "boss",
            "eyeStyle": "boss_glow",
        },
        "voice": {"edge": "en-US-RogerNeural", "rate": "-2%", "pitch": "-8Hz", "macos": "Alex"},
        "gemini_voice": "Algenib",
        "kling_element_id": "",
        "portrait_path": "",
    },
    {
        "id": "narrator",
        "name": "System Narrator",
        "style": "roblox_litrpg",
        "role": "First-Person LitRPG Voice",
        "archetype": "Intense, fast-paced storytime narrator driving progression hooks",
        "appearance": "Cinematic invisible narrator framing wide awakening arenas and glowing system popups",
        "avatar": {
            "renderType": "roblox_anime",
            "skin": "#f2c6a0",
            "hairStyle": "anime_spiky",
            "hairColor": "#c2592b",
            "shirtColor": "#1e293b",
            "accentColor": "#22c55e",
            "auraColor": "#00f0ff",
            "accessories": ["gauntlet"],
            "bodyType": "roblox",
            "eyeStyle": "anime_glow",
        },
        "voice": {"edge": "en-US-SteffanNeural", "rate": "+10%", "pitch": "+0Hz", "macos": "Daniel"},
        "gemini_voice": "Charon",
        "kling_element_id": "",
        "portrait_path": "",
    },
]


def normalize_animation_style(raw: str | None) -> str:
    s = re.sub(r"[^a-z0-9]+", " ", str(raw or "").lower()).strip()
    if not s:
        return "pixar_comedy"
    if any(k in s for k in ("roblox", "litrpg", "anime", "rpg", "isekai", "dragon", "titan", "boss", "level", "awakening", "fantasy", "reborn")):
        return "roblox_litrpg"
    if any(k in s for k in ("blocky", "lego", "huss", "relatable", "rant", "brotherzoned", "single", "hostel", "roommate")):
        return "blocky_relatable"
    if any(k in s for k in ("classic", "explainer", "code", "terminal", "slides")):
        return "classic"
    if any(k in s for k in ("pixar", "comedy", "skit", "raydan", "nate", "cartoon", "funny", "character", "animated", "3d")):
        return "pixar_comedy"
    return "pixar_comedy"


# ---------------------------------------------------------------------------
# Recurring Cast Bible Storage (creator_studio/characters/cast.json)
# ---------------------------------------------------------------------------
class CastBible:
    """Manages persistent recurring characters across reels & multi-part episodes."""

    def __init__(self, studio_dir: Path) -> None:
        self.char_dir = Path(studio_dir).resolve() / "characters"
        self.portraits_dir = self.char_dir / "portraits"
        self.cast_path = self.char_dir / "cast.json"
        self.char_dir.mkdir(parents=True, exist_ok=True)
        self.portraits_dir.mkdir(parents=True, exist_ok=True)
        self.ensure_defaults()

    def ensure_defaults(self) -> list[dict[str, Any]]:
        if not self.cast_path.is_file():
            self.cast_path.write_text(json.dumps(DEFAULT_CAST, indent=2, ensure_ascii=False), encoding="utf-8")
            return [dict(c) for c in DEFAULT_CAST]
        try:
            data = json.loads(self.cast_path.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data
        except Exception:
            pass
        self.cast_path.write_text(json.dumps(DEFAULT_CAST, indent=2, ensure_ascii=False), encoding="utf-8")
        return [dict(c) for c in DEFAULT_CAST]

    def list_characters(self, style: str | None = None) -> list[dict[str, Any]]:
        items = self.ensure_defaults()
        if not style:
            return items
        norm = normalize_animation_style(style)
        filtered = [c for c in items if str(c.get("style") or "") == norm]
        return filtered or items[:4]

    def get_character(self, ref: str, style: str | None = None) -> dict[str, Any] | None:
        low = str(ref or "").strip().lower()
        if not low:
            return None
        pool = self.list_characters(style) + self.list_characters(None)
        for c in pool:
            if str(c.get("id") or "").lower() == low or str(c.get("name") or "").lower() == low:
                return c
        for c in pool:
            if low in str(c.get("name") or "").lower() or low in str(c.get("role") or "").lower():
                return c
        return None

    def upsert_character(self, char_data: dict[str, Any]) -> dict[str, Any]:
        items = self.ensure_defaults()
        name = re.sub(r"\s+", " ", str(char_data.get("name") or "").strip())
        if not name:
            raise ValueError("Character name is required.")
        cid = re.sub(r"[^a-z0-9_]+", "_", str(char_data.get("id") or name.lower())).strip("_") or "hero"
        style = normalize_animation_style(str(char_data.get("style") or "pixar_comedy"))

        # Pick clean defaults from style's first template character
        template = (self.list_characters(style) or DEFAULT_CAST)[0]
        entry = {
            "id": cid,
            "name": name,
            "style": style,
            "role": str(char_data.get("role") or "Recurring Character").strip(),
            "archetype": str(char_data.get("archetype") or "").strip(),
            "appearance": str(char_data.get("appearance") or template["appearance"]).strip(),
            "avatar": char_data.get("avatar") if isinstance(char_data.get("avatar"), dict) else dict(template["avatar"]),
            "voice": char_data.get("voice") if isinstance(char_data.get("voice"), dict) else dict(template["voice"]),
            "gemini_voice": str(char_data.get("gemini_voice") or template.get("gemini_voice", "Puck")),
            "kling_element_id": str(char_data.get("kling_element_id") or "").strip(),
            "portrait_path": str(char_data.get("portrait_path") or "").strip(),
        }

        replaced = False
        for i, existing in enumerate(items):
            if str(existing.get("id") or "").lower() == cid:
                items[i] = entry
                replaced = True
                break
        if not replaced:
            items.append(entry)
        self.cast_path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        return entry


# ---------------------------------------------------------------------------
# Viral Storyboard Prompting, Validation & Rich Offline Fallbacks
# ---------------------------------------------------------------------------
def _pick_word_color(word: str, style: str, explicit_highlights: dict[str, str]) -> str | None:
    clean = re.sub(r"[^a-z0-9\-]", "", str(word or "").lower())
    if not clean:
        return None
    if clean in explicit_highlights:
        return explicit_highlights[clean]
    if style == "roblox_litrpg":
        if clean in RED_EMPHASIS_WORDS:
            return "#FF3B30"
        if clean in ORANGE_EMPHASIS_WORDS:
            return "#FF8C00"
        if clean in CYAN_EMPHASIS_WORDS:
            return "#00F0FF"
        if clean in YELLOW_EMPHASIS_WORDS:
            return "#FFD60A"
        return None
    if style == "blocky_relatable":
        if clean in RED_EMPHASIS_WORDS:
            return "#FF453A"
        if clean in YELLOW_EMPHASIS_WORDS or word.isupper() and len(clean) >= 2:
            return "#FFD60A"
        return None
    # pixar_comedy: crisp white + warm gold-yellow punchwords
    if clean in YELLOW_EMPHASIS_WORDS or (word.isupper() and len(clean) >= 2):
        return "#FFD60A"
    if clean in RED_EMPHASIS_WORDS:
        return "#FFD60A"
    return None


def build_viral_script_prompts(
    topic: str,
    *,
    style: str,
    cast: list[dict[str, Any]],
    duration_seconds: int = 30,
    part_number: int = 1,
    previous_summary: str = "",
) -> tuple[str, str]:
    """Build tight, anti-slop JSON storyboard prompts tailored to each of the 3 viral styles."""
    norm = normalize_animation_style(style)
    cast_lines = "\n".join(
        f'- id="{c["id"]}" ({c["name"]}, {c["role"]}): {c.get("archetype", "")}'
        for c in cast[:5]
    )

    if norm == "pixar_comedy":
        style_guide = (
            "STYLE: @raydantoons / @nateassets Pixar 3D Comedy Skit (22–35 seconds total, 6–9 punchy rapid-fire shots).\n"
            "PACING & STRUCTURE:\n"
            "- Shot 1–2 (0–5s HOOK): Cold open straight into outrageous conflict or loud rich-flex.\n"
            "- Shot 3–4 (5–11s REVERSAL): Deadpan, ultra-short 2–6 word comeback from the calm protagonist.\n"
            "- Shot 5–6 (11–18s TWIST): Authority figure or third character drops the devastating status-inversion reveal.\n"
            "- Shot 7–8 (18–26s FINAL PUNCHLINE + REACTION): Double-down question -> killer punchline -> final silent stunned close-up (dialogue='' with pause_after_sec=1.2 and sfx='vine_boom').\n"
            "RULES:\n"
            "- Keep EVERY line of dialogue super short (2–10 words max!), sharp, hilarious, natural spoken English.\n"
            "- NEVER narrate visual directions aloud. Dialogue is ONLY what characters speak!\n"
            "- Use multiple speakers from the cast list so every character has a distinct voice.\n"
            "- Set highlight_words to 1–2 punchwords per line in '#FFD60A' (yellow)."
        )
        default_backdrops = "tarmac_jet, hangar_luxury, cafe, city_street"
    elif norm == "blocky_relatable":
        style_guide = (
            "STYLE: @thehussworld Blocky 3D Relatable Comedy Rant/Skit (30–45 seconds, 6–9 punchy shots).\n"
            "PACING & STRUCTURE:\n"
            "- Shot 1 (HOOK): Bold relatable setup ('In this town / college, everybody has X... except me.').\n"
            "- Shot 2–5 (ESCALATION): 3 escalating beats of hilarious indignity with quick interjections from another character.\n"
            "- Shot 6–7 (PUNCHLINE + COMMENT BAIT): Savage final twist + relatable closing line (caption ends with 'Tag the friend who...').\n"
            "RULES:\n"
            "- Conversational, punchy comedy timing with expressive emotions (awkward, shocked, angry, deadpan, laughing).\n"
            "- Highlight 1–2 comedic punchwords per shot in '#FFD60A' or '#FF453A'."
        )
        default_backdrops = "cozy_room, city_street, cafe"
    else:  # roblox_litrpg
        part_tag = f"Part {part_number}"
        cont_note = f"\nCONTINUATION CONTEXT FROM PART {part_number - 1}:\n{previous_summary}\n" if previous_summary else ""
        style_guide = (
            f"STYLE: @tiktokstory421 / @famous_viral67 / @the.longestshift Roblox-Anime LitRPG Underdog Series ({part_tag}, 40–60 seconds, 7–10 cinematic shots).\n"
            "PACING & STRUCTURE:\n"
            "- Shot 1 (HOOK): Immediate underdog mockery or shocking awakening ('Everyone laughed at my useless power...').\n"
            "- Shot 2–4 (DISCOVERY + SYSTEM DOPAMINE): Hidden mechanic activates! Include 2–3 `rpg_stat` popups (e.g. {\"label\": \"STRENGTH\", \"value\": \"x2\", \"color\": \"#22c55e\"} or {\"label\": \"CURSE ABSORBED\", \"value\": \"+999\", \"color\": \"#00f0ff\"}) with sfx='level_up'.\n"
            "- Shot 5–7 (BOSS / RIVAL CLASH): Arrogant S-rank rival or colossal dragon/titan speaks with anger/smugness; protagonist responds with ice-cold confidence.\n"
            f"- Final Shot (CLIFFHANGER): Massive power reveal ending on a sharp cliffhanger for Part {part_number + 1}!\n"
            "RULES:\n"
            "- Mix intense first-person narration (speaker='kai' or 'narrator') with direct villain dialogue (speaker='drax').\n"
            "- Color-code highlight_words: '#FF3B30' (red) for threats/erase/cursed, '#FF8C00' (orange) for dragon/fire/power, '#00F0FF' (cyan) for system/rank/skill.\n"
            + cont_note
        )
        default_backdrops = "awakening_arena, castle_courtyard, dark_colosseum"

    sys_prompt = (
        "You are an elite viral short-form animation showrunner (50M+ views on Instagram Reels & YouTube Shorts).\n"
        f"{style_guide}\n\n"
        f"AVAILABLE CAST (use exact `id` values for `speaker` and `characters_on_screen`):\n{cast_lines}\n\n"
        f"AVAILABLE BACKDROPS: {default_backdrops}\n"
        f"AVAILABLE EMOTIONS: {', '.join(VALID_EMOTIONS)}\n"
        f"AVAILABLE CAMERAS: {', '.join(VALID_CAMERAS)}\n"
        f"AVAILABLE SFX: {', '.join(VALID_SFX)}\n\n"
        "Output ONLY valid JSON matching this exact schema (no markdown fences, no commentary):\n"
        "{\n"
        '  "title": "<=68 chars catchy episode title",\n'
        '  "hook": "scroll-stopping opening 1-line hook",\n'
        '  "opening_banner": "optional 2-3 word cold-open hook like $100,000 IF or PART 1",\n'
        '  "caption": "viral IG/YouTube post caption with comment hook",\n'
        '  "hashtags": ["#aianimation", "#Shorts", "..."],\n'
        '  "scenes": [\n'
        "    {\n"
        '      "speaker": "cast_id",\n'
        '      "dialogue": "exact spoken words (empty string ONLY for a silent final reaction beat)",\n'
        '      "emotion": "smug|shocked|angry|deadpan|laughing|determined|awkward|neutral",\n'
        '      "camera": "two_shot|close_up|over_shoulder|wide_reveal|low_angle|overhead",\n'
        '      "backdrop": "backdrop_name",\n'
        '      "characters_on_screen": ["cast_id_1", "cast_id_2"],\n'
        '      "highlight_words": [{"word": "MY", "color": "#FFD60A"}],\n'
        '      "sfx": "none|whoosh|vine_boom|level_up|chime",\n'
        '      "rpg_stat": null,\n'
        '      "pause_after_sec": 0.15,\n'
        '      "visual_prompt": "Detailed 3D cinematic shot description for Kling AI / Gemini Omni video generation (NEVER shown as text on screen)"\n'
        "    }\n"
        "  ]\n"
        "}"
    )

    user_prompt = (
        f"Write a complete {STYLE_LABELS[norm]} episode (~{duration_seconds}s, Part {part_number}) about: {topic}\n"
        "Make it genuinely funny, fast-paced, punchy, and visually dramatic from second 0."
    )
    return sys_prompt, user_prompt


def build_fallback_viral_script(
    topic: str,
    *,
    style: str,
    cast: list[dict[str, Any]],
    part_number: int = 1,
) -> dict[str, Any]:
    """High-energy deterministic storyboard fallback (used offline or if LLM output fails)."""
    norm = normalize_animation_style(style)
    clean_topic = re.sub(r"\s+", " ", str(topic or "the big twist")).strip()[:60]

    if norm == "roblox_litrpg":
        return {
            "title": f"{clean_topic[:44]} | Part {part_number}",
            "hook": f"Everyone laughed at my F-rank power during {clean_topic}...",
            "opening_banner": f"PART {part_number}",
            "caption": f"Everyone mocked the useless F-rank power until the system broke. 🔥 Part {part_number} — follow for Part {part_number + 1}!",
            "hashtags": ["#Shorts", "#robloxanimation", "#rpg", "#levelup", "#aianimation"],
            "style": norm,
            "part_number": part_number,
            "scenes": [
                {
                    "speaker": "kai",
                    "dialogue": f"Everyone laughed when I unlocked a gray zero-rank power for {clean_topic}.",
                    "emotion": "determined",
                    "camera": "wide_reveal",
                    "backdrop": "awakening_arena",
                    "characters_on_screen": ["kai", "drax"],
                    "highlight_words": [{"word": "laughed", "color": "#FFD60A"}, {"word": "zero-rank", "color": "#FF3B30"}],
                    "sfx": "whoosh",
                    "rpg_stat": {"label": "CLASS AWAKENED", "value": "F-RANK: ASH", "color": "#94a3b8"},
                    "pause_after_sec": 0.2,
                    "visual_prompt": "3D Roblox-anime awakening arena packed with glowing bokeh crowd, cyan light pillar around spiky-haired boy Kai.",
                },
                {
                    "speaker": "drax",
                    "dialogue": "Pathetic! My RED DRAGON aura will erase you in one second!",
                    "emotion": "angry",
                    "camera": "low_angle",
                    "backdrop": "awakening_arena",
                    "characters_on_screen": ["drax"],
                    "highlight_words": [{"word": "RED", "color": "#FF3B30"}, {"word": "DRAGON", "color": "#FF8C00"}, {"word": "erase", "color": "#FF3B30"}],
                    "sfx": "vine_boom",
                    "rpg_stat": None,
                    "pause_after_sec": 0.18,
                    "visual_prompt": "Colossal lava fire dragon hovering behind Lord Drax in crimson awakening light beam, intense glowing orange eyes.",
                },
                {
                    "speaker": "kai",
                    "dialogue": "Wait... my ash skill doesn't attack. It ABSORBS every curse thrown at me.",
                    "emotion": "smug",
                    "camera": "close_up",
                    "backdrop": "dark_colosseum",
                    "characters_on_screen": ["kai"],
                    "highlight_words": [{"word": "ABSORBS", "color": "#00F0FF"}, {"word": "curse", "color": "#FF3B30"}],
                    "sfx": "level_up",
                    "rpg_stat": {"label": "STRENGTH", "value": "x10", "color": "#22c55e"},
                    "pause_after_sec": 0.22,
                    "visual_prompt": "Close-up on Kai's glowing cyan anime eyes as purple rune fissures light up the dark colosseum floor.",
                },
                {
                    "speaker": "drax",
                    "dialogue": "Impossible! Why is your power level still climbing?!",
                    "emotion": "shocked",
                    "camera": "close_up",
                    "backdrop": "dark_colosseum",
                    "characters_on_screen": ["drax"],
                    "highlight_words": [{"word": "Impossible!", "color": "#FF3B30"}, {"word": "power", "color": "#FF8C00"}],
                    "sfx": "vine_boom",
                    "rpg_stat": {"label": "EXPERIENCE GAIN", "value": "x50", "color": "#00f0ff"},
                    "pause_after_sec": 0.2,
                    "visual_prompt": "Lord Drax wide-eyed in disbelief as his dragon flames spiral straight into Kai's gauntlet.",
                },
                {
                    "speaker": "kai",
                    "dialogue": f"Thanks for the free upgrade. Now watch what happens in Part {part_number + 1}!",
                    "emotion": "smug",
                    "camera": "overhead",
                    "backdrop": "castle_courtyard",
                    "characters_on_screen": ["kai", "drax"],
                    "highlight_words": [{"word": "upgrade.", "color": "#22c55e"}, {"word": f"Part", "color": "#FFD60A"}],
                    "sfx": "level_up",
                    "rpg_stat": {"label": "HIDDEN TITLE", "value": "MONARCH", "color": "#facc15"},
                    "pause_after_sec": 0.4,
                    "visual_prompt": "Dramatic overhead colosseum shot as Kai floats in blazing gold-violet aura above stunned soldiers.",
                },
            ],
        }

    if norm == "blocky_relatable":
        return {
            "title": f"Why {clean_topic[:42]} Always Hits Me",
            "hook": f"Everybody handles {clean_topic} smoothly... except me.",
            "opening_banner": "RELATABLE L",
            "caption": f"Bro why does {clean_topic} always go wrong for me 😭 Tag the friend who lives this daily 👇",
            "hashtags": ["#Shorts", "#relatable", "#comedy", "#aianimation", "#cartoon"],
            "style": norm,
            "part_number": part_number,
            "scenes": [
                {
                    "speaker": "huss",
                    "dialogue": f"Everybody in this college handles {clean_topic} like a pro. Except me.",
                    "emotion": "deadpan",
                    "camera": "close_up",
                    "backdrop": "city_street",
                    "characters_on_screen": ["huss"],
                    "highlight_words": [{"word": "Everybody", "color": "#FFD60A"}, {"word": "me.", "color": "#FF453A"}],
                    "sfx": "whoosh",
                    "rpg_stat": None,
                    "pause_after_sec": 0.18,
                    "visual_prompt": "Glossy 3D blocky character Dev standing on sunlit sidewalk looking deadpan at camera.",
                },
                {
                    "speaker": "crush",
                    "dialogue": "OMG Dev, you're literally like a brother to me! Can you help with this?",
                    "emotion": "laughing",
                    "camera": "two_shot",
                    "backdrop": "cozy_room",
                    "characters_on_screen": ["huss", "crush"],
                    "highlight_words": [{"word": "brother", "color": "#FFD60A"}],
                    "sfx": "vine_boom",
                    "rpg_stat": None,
                    "pause_after_sec": 0.25,
                    "visual_prompt": "Blocky character Riya smiling cheerfully while Dev freezes with cartoon sweat drop.",
                },
                {
                    "speaker": "huss",
                    "dialogue": "I stayed up three hours fixing the whole thing for her.",
                    "emotion": "awkward",
                    "camera": "close_up",
                    "backdrop": "cozy_room",
                    "characters_on_screen": ["huss"],
                    "highlight_words": [{"word": "three", "color": "#FFD60A"}],
                    "sfx": "none",
                    "rpg_stat": None,
                    "pause_after_sec": 0.15,
                    "visual_prompt": "Dev exhausted with dark under-eye circles and tiny comic steam puff.",
                },
                {
                    "speaker": "roommate",
                    "dialogue": "Yo thanks bro! We're taking your notes to go get coffee now!",
                    "emotion": "smug",
                    "camera": "two_shot",
                    "backdrop": "cafe",
                    "characters_on_screen": ["roommate", "crush"],
                    "highlight_words": [{"word": "thanks", "color": "#FFD60A"}, {"word": "coffee", "color": "#FFD60A"}],
                    "sfx": "whoosh",
                    "rpg_stat": None,
                    "pause_after_sec": 0.22,
                    "visual_prompt": "Smug blocky Sam waving goodbye with Riya holding iced coffees.",
                },
                {
                    "speaker": "huss",
                    "dialogue": "Bro... they didn't even invite me. Tag your brother-zoned friend!",
                    "emotion": "shocked",
                    "camera": "close_up",
                    "backdrop": "cozy_room",
                    "characters_on_screen": ["huss"],
                    "highlight_words": [{"word": "invite", "color": "#FF453A"}, {"word": "brother-zoned", "color": "#FFD60A"}],
                    "sfx": "vine_boom",
                    "rpg_stat": None,
                    "pause_after_sec": 0.6,
                    "visual_prompt": "Extreme close-up of Dev staring blankly in disbelief as a tumbleweed rolls past.",
                },
            ],
        }

    # Default: pixar_comedy (@raydantoons style status-inversion skit!)
    return {
        "title": f"He Tried Flexing Over {clean_topic[:36]}",
        "hook": "Move! I paid FIFTY GRAND to be first in line!",
        "opening_banner": "",
        "caption": f"Bro tried flexing over {clean_topic} on the actual owners 😭✈️ #aianimation #comedy #dontjudge",
        "hashtags": ["#Shorts", "#aianimation", "#aistory", "#comedy", "#dontjudge"],
        "style": "pixar_comedy",
        "part_number": part_number,
        "scenes": [
            {
                "speaker": "vikram",
                "dialogue": "Excuse me! I paid FIFTY GRAND for VIP access here. Move!",
                "emotion": "angry",
                "camera": "two_shot",
                "backdrop": "tarmac_jet",
                "characters_on_screen": ["vikram", "ravi"],
                "highlight_words": [{"word": "FIFTY", "color": "#FFD60A"}, {"word": "GRAND", "color": "#FFD60A"}, {"word": "Move!", "color": "#FFD60A"}],
                "sfx": "whoosh",
                "rpg_stat": None,
                "pause_after_sec": 0.15,
                "visual_prompt": "Golden-hour sunlit airport tarmac, 3D Pixar-style entitled older man Vikram pointing angrily at calm curly-haired Ravi.",
            },
            {
                "speaker": "ravi",
                "dialogue": f"Bro... you're kicking us off our OWN {clean_topic}?",
                "emotion": "deadpan",
                "camera": "over_shoulder",
                "backdrop": "tarmac_jet",
                "characters_on_screen": ["ravi", "arjun"],
                "highlight_words": [{"word": "Bro...", "color": "#FFD60A"}, {"word": "OWN", "color": "#FFD60A"}],
                "sfx": "none",
                "rpg_stat": None,
                "pause_after_sec": 0.2,
                "visual_prompt": "Medium two-shot of Ravi and Arjun in black tees looking completely unbothered with slight deadpan smirks.",
            },
            {
                "speaker": "captain",
                "dialogue": "Gentlemen, excuse me — sir, you are renting THEIR jet.",
                "emotion": "neutral",
                "camera": "two_shot",
                "backdrop": "tarmac_jet",
                "characters_on_screen": ["captain", "vikram"],
                "highlight_words": [{"word": "THEIR", "color": "#FFD60A"}],
                "sfx": "vine_boom",
                "rpg_stat": None,
                "pause_after_sec": 0.25,
                "visual_prompt": "Uniformed Pixar Captain calmly stepping between Vikram and the two young owners, revealing the truth.",
            },
            {
                "speaker": "vikram",
                "dialogue": "Wait... THEIR jet?! Fine — how much to rent THAT black one?",
                "emotion": "shocked",
                "camera": "wide_reveal",
                "backdrop": "hangar_luxury",
                "characters_on_screen": ["vikram", "ravi"],
                "highlight_words": [{"word": "THEIR", "color": "#FFD60A"}, {"word": "THAT", "color": "#FFD60A"}],
                "sfx": "whoosh",
                "rpg_stat": None,
                "pause_after_sec": 0.2,
                "visual_prompt": "Wide hangar shot revealing a massive sleek matte-black and gold private jet dwarfing the white jet.",
            },
            {
                "speaker": "ravi",
                "dialogue": "Sorry uncle. That one's PRIVATE.",
                "emotion": "smug",
                "camera": "close_up",
                "backdrop": "hangar_luxury",
                "characters_on_screen": ["ravi", "arjun"],
                "highlight_words": [{"word": "PRIVATE.", "color": "#FFD60A"}],
                "sfx": "vine_boom",
                "rpg_stat": None,
                "pause_after_sec": 0.15,
                "visual_prompt": "Ravi casually gesturing toward the black-and-gold jet with an effortless smirk while Arjun chuckles.",
            },
            {
                "speaker": "vikram",
                "dialogue": "",
                "emotion": "shocked",
                "camera": "close_up",
                "backdrop": "hangar_luxury",
                "characters_on_screen": ["vikram"],
                "highlight_words": [],
                "sfx": "vine_boom",
                "rpg_stat": None,
                "pause_after_sec": 1.3,
                "visual_prompt": "Tight silent close-up on Vikram's completely stunned, defeated face as his sunglasses slip down.",
            },
        ],
    }


def validate_viral_script_json(
    obj: dict[str, Any],
    *,
    style: str,
    cast: list[dict[str, Any]],
    part_number: int = 1,
) -> tuple[bool, Any]:
    """Validate structured storyboard JSON returned by the LLM (strict anti-slop + schema cleanup)."""
    if not isinstance(obj, dict):
        return False, "Root must be a JSON object."
    norm = normalize_animation_style(style)
    title = style_profile.strip_ai_slop(str(obj.get("title") or "").strip())
    hook = style_profile.strip_ai_slop(str(obj.get("hook") or "").strip())
    caption = style_profile.strip_ai_slop(str(obj.get("caption") or "").strip())
    raw_scenes = obj.get("scenes")
    if not title or not isinstance(raw_scenes, list) or len(raw_scenes) < 3:
        return False, "Need a non-empty 'title' and at least 3 shots in 'scenes'."

    cast_ids = [str(c["id"]) for c in cast]
    default_speaker = cast_ids[0] if cast_ids else "ravi"
    default_bd = (
        "awakening_arena"
        if norm == "roblox_litrpg"
        else ("cozy_room" if norm == "blocky_relatable" else "tarmac_jet")
    )

    cleaned_scenes: list[dict[str, Any]] = []
    spoken_count = 0
    for idx, sc in enumerate(raw_scenes[:12]):
        if not isinstance(sc, dict):
            continue
        sp_raw = str(sc.get("speaker") or default_speaker).strip().lower()
        speaker = sp_raw if sp_raw in cast_ids else default_speaker
        # Fuzzy match speaker by name
        if sp_raw not in cast_ids:
            for c in cast:
                if sp_raw in str(c.get("name", "")).lower() or sp_raw in str(c.get("id", "")).lower():
                    speaker = str(c["id"])
                    break

        dialogue = style_profile.strip_ai_slop(str(sc.get("dialogue") or sc.get("narration") or "").strip())
        dialogue = re.sub(r"\s+", " ", dialogue).strip()
        if dialogue:
            spoken_count += 1

        emotion = str(sc.get("emotion") or "neutral").strip().lower()
        if emotion not in VALID_EMOTIONS:
            emotion = "neutral"
        camera = str(sc.get("camera") or ("close_up" if idx == len(raw_scenes) - 1 else "two_shot")).strip().lower()
        if camera not in VALID_CAMERAS:
            camera = "two_shot"
        backdrop = str(sc.get("backdrop") or default_bd).strip().lower()
        if backdrop not in VALID_BACKDROPS:
            backdrop = default_bd

        on_scr_chars = sc.get("characters_on_screen")
        if isinstance(on_scr_chars, list):
            chars_clean = [str(x).strip().lower() for x in on_scr_chars if str(x).strip().lower() in cast_ids]
        else:
            chars_clean = []
        if speaker not in chars_clean:
            chars_clean.insert(0, speaker)
        chars_clean = chars_clean[:3]

        hl_clean: list[dict[str, str]] = []
        for h in (sc.get("highlight_words") or []):
            if isinstance(h, dict) and str(h.get("word") or "").strip():
                hl_clean.append(
                    {
                        "word": str(h["word"]).strip()[:30],
                        "color": str(h.get("color") or "#FFD60A").strip(),
                    }
                )
            elif isinstance(h, str) and h.strip():
                hl_clean.append({"word": h.strip()[:30], "color": "#FFD60A"})

        sfx = str(sc.get("sfx") or "none").strip().lower()
        if sfx not in VALID_SFX:
            sfx = "none"

        rpg_stat = None
        if isinstance(sc.get("rpg_stat"), dict) and sc["rpg_stat"].get("label"):
            rpg_stat = {
                "label": str(sc["rpg_stat"].get("label") or "").strip().upper()[:28],
                "value": str(sc["rpg_stat"].get("value") or "+1").strip().upper()[:18],
                "color": str(sc["rpg_stat"].get("color") or "#22c55e").strip(),
            }

        try:
            pause_after = max(0.08, min(2.2, float(sc.get("pause_after_sec", 0.18 if dialogue else 1.2))))
        except Exception:
            pause_after = 0.18 if dialogue else 1.2

        vprompt = str(sc.get("visual_prompt") or sc.get("visual_cue") or "").strip()[:360]

        cleaned_scenes.append(
            {
                "shot_id": idx + 1,
                "speaker": speaker,
                "dialogue": dialogue,
                "narration": dialogue,  # Backward-compatible field for SRT / legacy helpers
                "on_screen_text": dialogue[:65] if dialogue else "",
                "emotion": emotion,
                "camera": camera,
                "backdrop": backdrop,
                "characters_on_screen": chars_clean,
                "highlight_words": hl_clean[:4],
                "sfx": sfx,
                "rpg_stat": rpg_stat,
                "pause_after_sec": round(pause_after, 2),
                "visual_prompt": vprompt,
            }
        )

    if spoken_count < 2:
        return False, "Storyboard needs at least 2 spoken dialogue shots."

    tags_raw = obj.get("hashtags")
    tags: list[str] = []
    if isinstance(tags_raw, list):
        for t in tags_raw:
            ts = str(t or "").strip()
            if ts:
                tags.append(ts if ts.startswith("#") else f"#{re.sub(r'[^a-zA-Z0-9_]', '', ts)}")
    if "#Shorts" not in tags:
        tags.insert(0, "#Shorts")
    if "#aianimation" not in [t.lower() for t in tags]:
        tags.append("#aianimation")

    return True, {
        "title": title[:70],
        "hook": (hook or cleaned_scenes[0]["dialogue"])[:220],
        "opening_banner": str(obj.get("opening_banner") or (f"PART {part_number}" if norm == "roblox_litrpg" else "")).strip()[:24],
        "style": norm,
        "part_number": int(part_number),
        "scenes": cleaned_scenes,
        "caption": caption or f"{title} {' '.join(tags[:5])}",
        "hashtags": tags[:8],
    }


# ---------------------------------------------------------------------------
# Multi-Character Neural Voice + 30fps Lip-Sync Envelope + Procedural SFX
# ---------------------------------------------------------------------------
async def _edge_tts_shot_async(
    text: str,
    out_mp3: Path,
    *,
    voice: str,
    rate: str = "+4%",
    pitch: str = "+0Hz",
) -> list[dict[str, Any]]:
    import edge_tts  # type: ignore[import-not-found]

    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    communicate = edge_tts.Communicate(text, voice=voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    words: list[dict[str, Any]] = []
    with out_mp3.open("wb") as fh:
        async for chunk in communicate.stream():
            ctype = chunk.get("type")
            if ctype == "audio" and chunk.get("data"):
                fh.write(chunk["data"])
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


def _probe_duration(ffprobe_bin: str | None, path: Path) -> float | None:
    if not ffprobe_bin or not path.is_file():
        return None
    proc = subprocess.run(
        [
            ffprobe_bin, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    try:
        v = float((proc.stdout or "").strip())
        return v if v > 0 else None
    except Exception:
        return None


def _estimate_words(text: str, dur: float) -> list[dict[str, Any]]:
    toks = [w for w in re.split(r"\s+", str(text or "").strip()) if w]
    if not toks:
        return []
    weights = [max(len(re.sub(r"[^A-Za-z0-9]", "", w)), 2) for w in toks]
    tw = sum(weights) or 1
    usable = max(0.35, dur - 0.12)
    cur = 0.04
    out: list[dict[str, Any]] = []
    for w, wt in zip(toks, weights):
        span = usable * (wt / tw)
        out.append({"text": w, "startSec": round(cur, 3), "endSec": round(cur + span, 3)})
        cur += span
    return out


def extract_mouth_envelope_30fps(audio_path: Path, ffmpeg_bin: str | None, fps: int = 30) -> list[float]:
    """
    Extract normalized 0.0–1.0 RMS speech amplitude at 30fps from any audio file via FFmpeg PCM.
    Drives crisp frame-accurate character mouth lip-sync in Remotion (zero external Python deps).
    """
    if not ffmpeg_bin or not audio_path.is_file():
        return []
    sample_rate = 6000
    proc = subprocess.run(
        [
            ffmpeg_bin, "-v", "error",
            "-i", str(audio_path),
            "-ac", "1", "-ar", str(sample_rate),
            "-f", "s16le", "-",
        ],
        capture_output=True,
        check=False,
        timeout=30,
    )
    raw = proc.stdout or b""
    if len(raw) < 4:
        return []
    samples_per_frame = max(1, sample_rate // fps)
    total_samples = len(raw) // 2
    vals = struct.unpack(f"<{total_samples}h", raw[: total_samples * 2])
    raw_rms: list[float] = []
    for i in range(0, total_samples, samples_per_frame):
        chunk = vals[i : i + samples_per_frame]
        if not chunk:
            break
        rms = math.sqrt(sum(s * s for s in chunk) / len(chunk)) / 32768.0
        raw_rms.append(rms)
    if not raw_rms:
        return []
    peak = max(max(raw_rms), 0.08)
    return [round(min(1.0, max(0.0, (r / peak) ** 0.72)), 2) for r in raw_rms]


def _find_custom_audio_file(audio_root: Path, *rel_candidates: str) -> Path | None:
    """Find the first user-supplied MP3/WAV/M4A asset inside creator_studio/audio/."""
    exts = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
    for rel in rel_candidates:
        target = audio_root / rel
        if target.is_file() and target.suffix.lower() in exts:
            return target.resolve()
        if target.is_dir():
            for p in sorted(target.iterdir()):
                if p.is_file() and p.suffix.lower() in exts:
                    return p.resolve()
    return None


def ensure_audio_asset_dirs(studio_dir: Path | None = None) -> Path:
    """Create drop-in creator_studio/audio/ folders for real Instagram music & SFX."""
    base = (studio_dir or (Path(__file__).resolve().parent / "creator_studio")) / "audio"
    for sub in (
        "sfx",
        "music",
        "music/pixar_comedy",
        "music/blocky_relatable",
        "music/roblox_litrpg",
    ):
        (base / sub).mkdir(parents=True, exist_ok=True)
    readme = base / "README.txt"
    if not readme.is_file():
        readme.write_text(
            "JARVIS Studio v2 Audio Library (Drop-In Real Music & SFX)\n"
            "=========================================================\n"
            "Drop any royalty-free or trending MP3/WAV files here — JARVIS automatically\n"
            "mixes them in with broadcast voice EQ and automatic music ducking:\n\n"
            "  music/pixar_comedy/      -> slowed-reverb / playful comedy tracks\n"
            "  music/blocky_relatable/  -> upbeat quirky / lo-fi tracks\n"
            "  music/roblox_litrpg/     -> epic dark fantasy / phonk / orchestral tracks\n"
            "  sfx/vine_boom.mp3        -> real sub-bass boom\n"
            "  sfx/whoosh.mp3           -> real cinematic whoosh\n"
            "  sfx/level_up.mp3         -> real RPG level-up chime\n"
            "  sfx/chime.mp3            -> notification/sparkle chime\n",
            encoding="utf-8",
        )
    return base


def _synthesize_sfx_wav(
    sfx_kind: str,
    out_wav: Path,
    ffmpeg_bin: str,
    audio_root: Path | None = None,
) -> bool:
    """
    Use a real drop-in SFX MP3/WAV from creator_studio/audio/sfx/<kind>.* when present;
    otherwise synthesize a mastered, EQ-shaped, reverb-tailed SFX via FFmpeg.
    """
    kind = str(sfx_kind or "none").lower()
    if kind == "none":
        return False

    if audio_root is not None:
        custom = _find_custom_audio_file(
            audio_root,
            f"sfx/{kind}.mp3",
            f"sfx/{kind}.wav",
            f"sfx/{kind}.m4a",
            f"sfx/{kind}",
        )
        if custom is not None:
            conv = subprocess.run(
                [ffmpeg_bin, "-y", "-v", "error", "-i", str(custom), "-ac", "2", "-ar", "44100", str(out_wav)],
                capture_output=True,
                check=False,
                timeout=15,
            )
            if conv.returncode == 0 and out_wav.is_file():
                return True

    return sound_engine.generate_sfx_wav(kind, out_wav)


def _synthesize_single_shot_audio(
    dialogue: str,
    voice_cfg: dict[str, str],
    out_wav: Path,
    ffmpeg_bin: str,
    ffprobe_bin: str | None,
) -> tuple[float, list[dict[str, Any]], str]:
    """Synthesize one character's spoken line -> 44.1kHz stereo WAV + word timestamps + engine name."""
    clean = re.sub(r"\s+", " ", str(dialogue or "")).strip()
    if not clean:
        return 0.0, [], "silent"

    edge_voice = str(voice_cfg.get("edge") or "en-US-AndrewNeural")
    rate = str(voice_cfg.get("rate") or "+4%")
    pitch = str(voice_cfg.get("pitch") or "+0Hz")
    macos_voice = str(voice_cfg.get("macos") or "Daniel")

    with tempfile.TemporaryDirectory(prefix="jarvis_shot_tts_") as td:
        tmp_mp3 = Path(td) / "shot.mp3"
        try:
            words = asyncio.run(_edge_tts_shot_async(clean, tmp_mp3, voice=edge_voice, rate=rate, pitch=pitch))
            if tmp_mp3.is_file() and tmp_mp3.stat().st_size > 400:
                conv = subprocess.run(
                    [ffmpeg_bin, "-y", "-v", "error", "-i", str(tmp_mp3), "-ar", "44100", "-ac", "2", str(out_wav)],
                    capture_output=True,
                    check=False,
                    timeout=30,
                )
                if conv.returncode == 0 and out_wav.is_file():
                    dur = _probe_duration(ffprobe_bin, out_wav) or (words[-1]["endSec"] + 0.15 if words else 2.2)
                    if not words:
                        words = _estimate_words(clean, dur)
                    return dur, words, "edge-tts"
        except Exception:
            pass

        # Fallback: macOS `say` with per-character voice
        say_bin = platform_bridge.find_cli_binary("say")
        if say_bin:
            aiff = Path(td) / "shot.aiff"
            p = subprocess.run([say_bin, "-v", macos_voice, "-r", "195", "-o", str(aiff), clean], capture_output=True)
            if p.returncode != 0:
                subprocess.run([say_bin, "-r", "195", "-o", str(aiff), clean], capture_output=True, check=False)
            if aiff.is_file():
                subprocess.run(
                    [ffmpeg_bin, "-y", "-v", "error", "-i", str(aiff), "-ar", "44100", "-ac", "2", str(out_wav)],
                    capture_output=True,
                    check=False,
                    timeout=30,
                )
                if out_wav.is_file():
                    dur = _probe_duration(ffprobe_bin, out_wav) or max(1.6, len(clean.split()) * 0.34)
                    return dur, _estimate_words(clean, dur), "macos-say"

    # Last-resort silence placeholder if completely offline without TTS binary
    dur = max(1.6, len(clean.split()) * 0.36)
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-v", "error",
            "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo",
            "-t", f"{dur:.3f}", str(out_wav),
        ],
        capture_output=True,
        check=False,
    )
    return dur, _estimate_words(clean, dur), "silent-fallback"


def synthesize_multi_character_track(
    scenes: list[dict[str, Any]],
    cast_map: dict[str, dict[str, Any]],
    out_mp3: Path,
    *,
    style: str = "pixar_comedy",
    fps: int = 30,
) -> dict[str, Any]:
    """
    Synthesize every character's voice separately, align exact shot timings + word timestamps,
    compute 30fps lip-sync mouth envelopes, mix procedural comic/RPG SFX + subtle ambient bed,
    and output one mastered broadcast MP3!
    """
    ffmpeg_bin = platform_bridge.find_cli_binary("ffmpeg")
    ffprobe_bin = platform_bridge.find_cli_binary("ffprobe")
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg is required to assemble multi-character audio.")

    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    timed_scenes: list[dict[str, Any]] = []
    all_words: list[dict[str, Any]] = []
    sfx_events: list[tuple[float, str]] = []
    engines_used: set[str] = set()
    voices_used: list[str] = []

    with tempfile.TemporaryDirectory(prefix="jarvis_cast_audio_") as td:
        tmp = Path(td)
        segment_wavs: list[Path] = []
        cursor = 0.0

        for idx, sc in enumerate(scenes):
            speaker_id = str(sc.get("speaker") or "ravi").strip().lower()
            char_info = cast_map.get(speaker_id) or next(iter(cast_map.values()), DEFAULT_CAST[0])
            voice_cfg = dict(char_info.get("voice") if isinstance(char_info.get("voice"), dict) else {})
            # Tight, punchy storyteller cadence modeled on @tiktokstory421 reference audio
            if style == "roblox_litrpg":
                voice_cfg["rate"] = "+14%"
                if speaker_id in ("kai", "narrator"):
                    voice_cfg["edge"] = "en-US-AndrewNeural"
                    voice_cfg["pitch"] = "+2Hz"
            dialogue = str(sc.get("dialogue") or sc.get("narration") or "").strip()
            default_pause = 0.08 if (style == "roblox_litrpg" and dialogue) else (0.14 if dialogue else 1.1)
            raw_pause = float(sc.get("pause_after_sec", default_pause))
            pause_after = min(raw_pause, 0.14) if (style == "roblox_litrpg" and dialogue) else max(0.06, min(2.0, raw_pause))

            explicit_hl: dict[str, str] = {}
            for h in (sc.get("highlight_words") or []):
                if isinstance(h, dict) and h.get("word"):
                    k = re.sub(r"[^a-z0-9\-]", "", str(h["word"]).lower())
                    if k:
                        explicit_hl[k] = str(h.get("color") or "#FFD60A")

            shot_start = round(cursor, 3)
            shot_sfx = str(sc.get("sfx") or "none").lower()
            if shot_sfx != "none":
                sfx_events.append((shot_start, shot_sfx))

            speech_wav = tmp / f"shot_{idx:02d}_speech.wav"
            mouth_levels: list[float] = []

            if dialogue:
                dur, shot_words, eng = _synthesize_single_shot_audio(
                    dialogue, voice_cfg, speech_wav, ffmpeg_bin, ffprobe_bin
                )
                engines_used.add(eng)
                v_lbl = f'{char_info.get("name", speaker_id)} ({voice_cfg.get("edge", eng)})'
                if v_lbl not in voices_used:
                    voices_used.append(v_lbl)
                segment_wavs.append(speech_wav)
                mouth_levels = extract_mouth_envelope_30fps(speech_wav, ffmpeg_bin, fps=fps)

                for w in shot_words:
                    color = _pick_word_color(w["text"], style, explicit_hl)
                    w_abs_start = round(shot_start + float(w["startSec"]), 3)
                    w_entry: dict[str, Any] = {
                        "text": w["text"],
                        "startSec": w_abs_start,
                        "endSec": round(shot_start + float(w["endSec"]), 3),
                        "speaker": speaker_id,
                    }
                    if color:
                        w_entry["color"] = color
                    all_words.append(w_entry)
                    # Dynamic mid-line RPG SFX triggers right on key stat/twist words (@tiktokstory421 style!)
                    if style == "roblox_litrpg" and len(sfx_events) < 16:
                        wl = re.sub(r"[^a-z0-9]", "", w["text"].lower())
                        if wl in ("legendary", "monarch", "srank", "godlike"):
                            sfx_events.append((w_abs_start, "legendary"))
                        elif wl in ("weaker", "penalty", "useless", "pathetic", "minus", "debuff"):
                            sfx_events.append((w_abs_start, "debuff"))
                        elif wl in ("absorbs", "absorbed", "steals", "stealing", "surged", "explodes", "x50", "x100", "500"):
                            sfx_events.append((w_abs_start, "power_surge"))
                        elif wl in ("stronger", "doubles", "triples", "x2", "x10", "upgrade", "leveled"):
                            sfx_events.append((w_abs_start, "power_up"))
                cursor += dur
            else:
                dur = 0.0

            # Append comedic beat / reaction pause silence
            pause_wav = tmp / f"shot_{idx:02d}_pause.wav"
            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-t", f"{pause_after:.3f}",
                    str(pause_wav),
                ],
                capture_output=True,
                check=False,
            )
            if pause_wav.is_file():
                segment_wavs.append(pause_wav)
            mouth_levels.extend([0.0] * max(1, int(round(pause_after * fps))))
            cursor += pause_after

            shot_end = round(cursor, 3)
            merged = dict(sc)
            merged["start_sec"] = shot_start
            merged["end_sec"] = shot_end
            merged["mouthLevels"] = mouth_levels
            timed_scenes.append(merged)

        total_dur = max(3.0, cursor)

        # Concatenate all speech + pause segments into one clean dialogue bed
        concat_list = tmp / "concat.txt"
        concat_list.write_text(
            "\n".join(f"file '{p.resolve().as_posix()}'" for p in segment_wavs if p.is_file()) + "\n",
            encoding="utf-8",
        )
        dialogue_wav = tmp / "dialogue_all.wav"
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-v", "error",
                "-f", "concat", "-safe", "0", "-i", str(concat_list),
                "-ar", "44100", "-ac", "2",
                str(dialogue_wav),
            ],
            capture_output=True,
            check=True,
            timeout=60,
        )

        # Broadcast voice mastering chain (clean lows, warm chest, crisp phone clarity, punchy compression)
        audio_root = ensure_audio_asset_dirs()
        mix_inputs: list[str] = ["-i", str(dialogue_wav)]
        filter_parts: list[str] = [
            "[0:a]highpass=f=85,bass=g=2.4:f=145,treble=g=2.2:f=4200,"
            "acompressor=threshold=-18dB:ratio=3:attack=8:release=110,volume=1.12[dlg]"
        ]
        mix_labels: list[str] = ["[dlg]"]
        in_idx = 1

        # Real drop-in music track from creator_studio/audio/music/<style>/ (or /music/)
        # Otherwise generate a genuine catchy stereo synth RPG/comedy track via sound_engine.py!
        music_file = _find_custom_audio_file(audio_root, f"music/{style}", "music")
        music_used = ""
        if music_file is None:
            gen_music_wav = tmp / f"generated_music_{style}.wav"
            try:
                music_file = sound_engine.generate_background_music(style, total_dur + 0.5, gen_music_wav)
            except Exception:
                music_file = None

        if music_file is not None and music_file.is_file():
            fade_out_st = max(0.2, total_dur - 1.3)
            mix_inputs.extend(["-stream_loop", "-1", "-i", str(music_file)])
            mus_vol = "0.28" if style == "roblox_litrpg" else "0.22"
            filter_parts.append(
                f"[{in_idx}:a]atrim=0:{total_dur:.2f},asetpts=PTS-STARTPTS,"
                f"highpass=f=45,lowpass=f=14000,"
                f"afade=t=in:st=0:d=0.35,afade=t=out:st={fade_out_st:.2f}:d=1.2,"
                f"volume={mus_vol}[bed]"
            )
            mix_labels.append("[bed]")
            in_idx += 1
            music_used = music_file.name

        # Deduplicate close SFX cues (<0.35s apart) so cues stay crisp, never muddy
        sfx_events.sort(key=lambda pair: pair[0])
        dedup_sfx: list[tuple[float, str]] = []
        for t_s, s_k in sfx_events:
            if not dedup_sfx or (t_s - dedup_sfx[-1][0]) >= 0.35:
                dedup_sfx.append((t_s, s_k))

        for s_i, (t_sec, s_kind) in enumerate(dedup_sfx[:16]):
            sfx_w = tmp / f"sfx_{s_i:02d}_{s_kind}.wav"
            if _synthesize_sfx_wav(s_kind, sfx_w, ffmpeg_bin, audio_root=audio_root):
                delay_ms = max(0, int(round(t_sec * 1000)))
                mix_inputs.extend(["-i", str(sfx_w)])
                vol = "0.52" if s_kind in ("power_surge", "vine_boom") else "0.42"
                filter_parts.append(f"[{in_idx}:a]adelay={delay_ms}|{delay_ms},volume={vol}[sfx{s_i}]")
                mix_labels.append(f"[sfx{s_i}]")
                in_idx += 1

        amix_in = "".join(mix_labels)
        filter_parts.append(
            f"{amix_in}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,"
            "loudnorm=I=-14:TP=-1.5:LRA=7[aout]"
        )

        mix_cmd = [
            ffmpeg_bin, "-y", "-v", "error",
            *mix_inputs,
            "-filter_complex", ";".join(filter_parts),
            "-map", "[aout]",
            "-t", f"{total_dur:.2f}",
            "-codec:a", "libmp3lame", "-qscale:a", "2",
            str(out_mp3),
        ]
        p_mix = subprocess.run(mix_cmd, capture_output=True, text=True, check=False, timeout=90)
        if p_mix.returncode != 0 or not out_mp3.is_file():
            # Fallback to direct dialogue MP3 if complex mix fails
            subprocess.run(
                [ffmpeg_bin, "-y", "-v", "error", "-i", str(dialogue_wav), "-codec:a", "libmp3lame", "-qscale:a", "2", str(out_mp3)],
                capture_output=True,
                check=True,
                timeout=60,
            )

    final_dur = _probe_duration(ffprobe_bin, out_mp3) or total_dur
    return {
        "ok": True,
        "engine": "+".join(sorted(engines_used)) or "edge-tts",
        "voices": voices_used,
        "audio_path": str(out_mp3),
        "duration_sec": round(final_dur, 2),
        "scenes": timed_scenes,
        "words": all_words,
        "sfx_count": len(sfx_events),
    }


# ---------------------------------------------------------------------------
# AI 3D Cinema Manifest & Per-Shot Asset Auto-Discovery (Kling AI + Gemini Omni)
# ---------------------------------------------------------------------------
def build_ai_cinema_manifest(
    project: dict[str, Any],
    cast_map: dict[str, dict[str, Any]],
    project_assets_dir: Path,
) -> Path:
    """
    Generate a ready-to-execute AI 3D Cinema shot sheet for Kling AI (Elements + Kling 4.0/Flash)
    and Gemini Omni 1.2 Flash (`--image` R2V) inside `creator_studio/projects/reel_<id>/`.
    Any MP4/PNG dropped into `shots/shot_01.mp4` (or `shot_01.png`) is auto-composited on render!
    """
    shots_dir = project_assets_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    style = normalize_animation_style(str(project.get("style") or "pixar_comedy"))

    style_prefix = {
        "pixar_comedy": "3D Pixar/Disney animated cinema style, warm golden-hour volumetric lighting, smooth subsurface skin, expressive stylized eyebrows, 9:16 vertical, ",
        "blocky_relatable": "Glossy 3D blocky LEGO/Roblox toy animation style, vibrant lighting, expressive printed cartoon face, subtle 2D comic sweat fx, 9:16 vertical, ",
        "roblox_litrpg": "3D Roblox-meets-Anime hybrid cinematic style, blocky character with huge glowing anime eyes, spiky anime hair, volumetric energy pillars and bokeh particles, 9:16 vertical, ",
    }.get(style, "3D stylized animation, 9:16 vertical, ")

    used_ids: list[str] = []
    shots_manifest: list[dict[str, Any]] = []
    for idx, sc in enumerate(project.get("scenes") or [], start=1):
        chars = list(sc.get("characters_on_screen") or [sc.get("speaker") or "ravi"])
        for cid in chars:
            if cid not in used_ids:
                used_ids.append(cid)
        char_descs = [
            f"{cast_map[cid]['name']} ({cast_map[cid].get('appearance', '')})"
            for cid in chars
            if cid in cast_map
        ]
        full_prompt = (
            f"{style_prefix}"
            f"Camera: {sc.get('camera', 'two_shot').replace('_', ' ')}. "
            f"Emotion: {sc.get('emotion', 'neutral')}. "
            f"Characters: {'; '.join(char_descs)}. "
            f"Action: {sc.get('visual_prompt') or sc.get('dialogue') or 'expressive reaction shot'}."
        )
        expected_mp4 = shots_dir / f"shot_{idx:02d}.mp4"
        expected_png = shots_dir / f"shot_{idx:02d}.png"
        shots_manifest.append(
            {
                "shot_id": idx,
                "speaker": sc.get("speaker", ""),
                "dialogue": sc.get("dialogue", ""),
                "camera": sc.get("camera", "two_shot"),
                "emotion": sc.get("emotion", "neutral"),
                "prompt": full_prompt,
                "kling_elements": [
                    cast_map[cid].get("kling_element_id", "")
                    for cid in chars
                    if cid in cast_map and cast_map[cid].get("kling_element_id")
                ],
                "expected_video_path": str(expected_mp4),
                "expected_image_path": str(expected_png),
                "video_ready": expected_mp4.is_file(),
                "image_ready": expected_png.is_file(),
            }
        )

    manifest = {
        "project_id": project.get("id"),
        "title": project.get("title"),
        "style": style,
        "aspect_ratio": "9:16",
        "shots_dir": str(shots_dir),
        "how_to_upgrade_to_pixar_3d": (
            "Generate each shot via Kling AI MCP (Elements + Kling 4.0/Flash) or Gemini Omni 1.2 Flash "
            "and save them as shots/shot_01.mp4, shot_02.mp4, ... (or shot_01.png keyframes), then run render again! "
            "JARVIS automatically composites your AI 3D shots with multi-character voices, SFX, RPG stat popups, and viral captions."
        ),
        "characters": [
            {
                "id": cid,
                "name": cast_map[cid]["name"],
                "appearance": cast_map[cid].get("appearance", ""),
                "kling_element_id": cast_map[cid].get("kling_element_id", ""),
                "portrait_path": cast_map[cid].get("portrait_path", ""),
            }
            for cid in used_ids
            if cid in cast_map
        ],
        "shots": shots_manifest,
    }
    manifest_path = project_assets_dir / "ai_cinema_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest_path


def discover_shot_media(project_assets_dir: Path, shot_count: int) -> dict[int, dict[str, Path]]:
    """Find any user/Kling/Gemini generated shot_XX.mp4 or shot_XX.png assets for a project."""
    shots_dir = project_assets_dir / "shots"
    found: dict[int, dict[str, Path]] = {}
    if not shots_dir.is_dir():
        return found
    for idx in range(1, shot_count + 1):
        entry: dict[str, Path] = {}
        for ext in (".mp4", ".mov", ".webm"):
            cand = shots_dir / f"shot_{idx:02d}{ext}"
            if cand.is_file():
                entry["video"] = cand.resolve()
                break
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            cand = shots_dir / f"shot_{idx:02d}{ext}"
            if cand.is_file():
                entry["image"] = cand.resolve()
                break
        if entry:
            found[idx] = entry
    return found
