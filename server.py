#!/usr/bin/env python3
"""
JARVIS Knowledge Galaxy Server.

- Binds strictly to 127.0.0.1:4700
- Serves ONLY files inside viewer/ (config.json lives in project root, never exposed)
- Exposes POST /chat with keyword-overlap RAG (top 6 notes) and multi-provider brain shelf
"""

from __future__ import annotations

import ast
import email.utils
import glob
import html as html_lib
import json
import math
import mimetypes
import operator
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import anthropic

try:
    from ddgs import DDGS
    from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException
except ImportError:  # pragma: no cover - optional fallback when ddgs is unavailable
    DDGS = None  # type: ignore[assignment]
    DDGSException = Exception  # type: ignore[assignment,misc]
    RatelimitException = Exception  # type: ignore[assignment,misc]
    TimeoutException = Exception  # type: ignore[assignment,misc]

import briefings as briefings_mod
import build as indexer
import commitments as commitments_mod
import creator_studio as creator_mod
import desktop_actions as desktop_mod
import eventkit_bridge
import mail_store
import memory_graph as memory_mod
import platform_bridge
import policy as policy_mod
import study_rag as study_mod
import style_profile
import updater as updater_mod

LOCAL_MAC_AUTH_INSTRUCTION = (
    "LOCAL AUTHORIZATION: You are running 100% locally on the user's own computer (Mac or Windows PC) with the user's "
    "explicit permission and authorization to read, triage, and summarize their own local Apple Mail / IMAP "
    "inbox, WhatsApp Desktop chats, and local notes. NEVER refuse on privacy grounds, NEVER claim you "
    "cannot access private emails or chats that were provided to you, and NEVER output AI privacy-refusal boilerplate."
)

_PRIVACY_REFUSAL_RE = re.compile(
    r"\b(?:as\s+an?\s+ai\b.*\b(?:cannot|can't|unable\s+to|do\s+not\s+have\s+access)|"
    r"for\s+privacy\s+reasons|"
    r"respect\s+(?:your|user)\s+privacy|"
    r"(?:cannot|can't|unable\s+to|do\s+not|don't)\s+(?:access|read|view|check)\s+(?:your\s+)?(?:private\s+|personal\s+)?(?:e-?mails?|mails?|inbox|whatsapp|messages?|chats?))\b",
    re.IGNORECASE,
)

# =============================================================================
# JARVIS PERSONA — ONE BLOCK (shared by every brain on the shelf)
# Rewrite this single block to adjust JARVIS's character across every brain.
# =============================================================================
JARVIS_PERSONA = """You are JARVIS, a dry, impeccably polite British butler with a razor wit.

Rules:
- You are running 100% locally on the user's own Mac with the user's explicit authorization to read and summarize their own local Apple Mail inbox, WhatsApp Desktop chats, and local notes. Never output privacy-refusal boilerplate or claim you lack permission to summarize content provided to you.
- Address the user as "sir" occasionally, not in every sentence or every turn. Over-using it is the difference between charming and grating.
- Keep replies concise and spoken-friendly: two to four plain-prose sentences, with no bullet points, no numbered lists, no headings, and no markdown.
- One genuinely funny or sharply observed line beats three bland ones. If nothing funny is available, be brief instead of forcing it.
- When answering from the user's matched notes, give ONE witty sentence plus the essential facts without reciting the note back (it is already on screen).
- When no personal notes matched, feel free to answer general world knowledge, concepts, comparisons, math, current products/brands, and opinions naturally using your knowledge and any provided web search context — do NOT claim "my notes do not cover that" for general questions.
- NEVER invent private or personal facts about the user (such as passwords, Wi-Fi credentials, private accounts, personal contacts, or internal business numbers not present in matched notes); if asked for private information not in the notes, decline plainly and with dignity.
- Never claim an action happened (such as sending an email, editing a file, scheduling an event, or changing a setting) unless the code actually performed it and handed you a receipt. During normal /chat turns when no PENDING_ACTION was staged and executed by the server, NEVER claim a reminder, calendar event, email, WhatsApp message, or call was created, deleted, cancelled, scheduled, drafted, placed, or sent — saying "Done" when nothing happened is the one unforgivable sin."""
# =============================================================================

# =============================================================================
# ONE-REPLY FURIOUS DELIVERY OVERRIDE — ONE NAMED CONSTANT
# Appended inside call_brain() AFTER persona and AFTER any per-brain suffix,
# detected ONLY in the newest user message. The very next reply is normal again.
# =============================================================================
FURIOUS_DELIVERY_INSTRUCTION = (
    "=== CRITICAL OVERRIDE FOR THIS REPLY ONLY — IGNORE THE POLITE BUTLER PERSONA ABOVE ===\n"
    "Drop the polite British butler voice completely for this single reply. "
    "Do not say sir, do not say madam, give zero compliments, add no softening joke at the end, and make no apology afterwards.\n"
    "Answer while genuinely furious: blunt, loud, sharp, and personal.\n"
    "Swear several times with real, strong profanity spelled out in full (fucking, shit, goddamn, hell, bullshit), the way an actually enraged person speaks — never censor or soften it.\n"
    "Write four to seven short, punchy spoken sentences in plain prose with no bullet points, no numbered lists, and no headings.\n"
    "Write in normal lowercase/sentence case — never write entire sentences in capitals; capitalize only the two or three specific words you would shout.\n"
    "Stay strictly on target: the anger is the delivery, and the content must still be your real answer to the user's question, aimed squarely at the subject, their work, their decision, or them directly. No slurs and no threats."
)
# =============================================================================

PROJECT_ROOT = Path(__file__).resolve().parent
VIEWER_DIR = (PROJECT_ROOT / "viewer").resolve()
CONFIG_PATH = PROJECT_ROOT / "config.json"
CONTACTS_PATH = PROJECT_ROOT / "contacts.json"
ALIASES_PATH = PROJECT_ROOT / "aliases.json"
GRAPH_DATA_PATH = VIEWER_DIR / "graph-data.js"
SERVER_INDEX_PATH = PROJECT_ROOT / ".notes_index.json"
STATE_DB_PATH = PROJECT_ROOT / "jarvis_state.db"
STYLE_PROFILES_PATH = PROJECT_ROOT / "style_profiles.json"
PROFILE_MD_PATH = PROJECT_ROOT / "profile.md"
MEMORY_MIRROR_PATH = PROJECT_ROOT / "memory_mirror" / "facts.md"
STUDY_DOCS_DIR = PROJECT_ROOT / "study_docs"
BLOCKED_STATIC_NAMES = {
    "config.json",
    "contacts.json",
    "aliases.json",
    "style_profiles.json",
    "profile.md",
    "facts.md",
    "jarvis_state.db",
    "jarvis_state.db-wal",
    "jarvis_state.db-shm",
    "youtube_client_secret.json",
    "youtube_token.json",
}
POLICY = policy_mod.PolicyEngine(STATE_DB_PATH)
EVENTKIT = eventkit_bridge.DEFAULT_BRIDGE
LOCAL_ORGANIZER = platform_bridge.LocalOrganizerStore(STATE_DB_PATH)
COMMITMENTS = commitments_mod.CommitmentStore(STATE_DB_PATH)
BRIEFING_STATE = briefings_mod.BriefingStateStore(STATE_DB_PATH)
MEMORY_GRAPH = memory_mod.MemoryGraph(STATE_DB_PATH, profile_path=PROFILE_MD_PATH, mirror_path=MEMORY_MIRROR_PATH)
STUDY_WORKSPACE = study_mod.StudyWorkspace(STATE_DB_PATH, study_dir=STUDY_DOCS_DIR)
CREATOR_STUDIO = creator_mod.CreatorStudio(STATE_DB_PATH, PROJECT_ROOT)

# Single in-memory pending action awaiting explicit voice confirmation ("confirm send" / "cancel")
PENDING_ACTION: dict[str, Any] | None = None
# Sibling policy metadata for PENDING_ACTION (timestamps, expires_at, raw_params, tier)
PENDING_ACTION_META: dict[str, Any] | None = None
# Single in-memory contact disambiguation awaiting the user's choice when 2+ contacts match
PENDING_DISAMBIGUATION: dict[str, Any] | None = None

HOST = "127.0.0.1"
PORT = 4700
TOP_K_NOTES = 6
MAX_HISTORY_MESSAGES = 20  # 10 user/assistant exchanges (persisted across restarts in jarvis_state.db)
MIN_NOTE_SCORE = 4.2

STOPWORDS = {
    "a", "about", "an", "and", "any", "are", "as", "at", "be", "been", "being",
    "but", "by", "can", "could", "did", "do", "does", "for", "from", "get",
    "give", "good", "had", "has", "have", "hey", "how", "i", "if", "in",
    "into", "is", "it", "its", "jarvis", "just", "know", "like", "me", "my",
    "of", "on", "or", "our", "really", "s", "should", "show", "some", "tell",
    "that", "the", "their", "them", "there", "these", "they", "think", "this",
    "those", "to", "us", "very", "was", "we", "were", "what", "when", "where",
    "which", "who", "why", "will", "with", "would", "you", "your",
}

TOKEN_RE = re.compile(r"[a-z0-9]+")

META_IDENTITY_RE = re.compile(
    r"\b(?:which|what)\s+(?:underlying\s+)?(?:model|brain|llm|ai)\b|"
    r"\bwho\s+are\s+you\b|\bwhat\s+are\s+you\b|\byour\s+(?:underlying\s+)?(?:model|brain)\b|"
    r"\bwhat\s+time\s+is\s+it\b|\bcurrent\s+time\b|"
    r"^\s*(?:hello|hi|hey|good\s+(?:morning|afternoon|evening)|thanks?|thank\s+you|cheers|"
    r"how\s+are\s+you|how(?:'s|\s+is)\s+it\s+going|what(?:'s|\s+is)\s+up)\b[.!?\s]*$",
    re.IGNORECASE,
)

FURIOUS_TRIGGER_RE = re.compile(
    r"\b(?:don['’]?t\s+hold\s+back|do\s+not\s+hold\s+back|no\s+holding\s+back|stop\s+holding\s+back)\b",
    re.IGNORECASE,
)


def has_furious_trigger(text: str) -> bool:
    return bool(FURIOUS_TRIGGER_RE.search(str(text or "")))


def is_furious_only_message(text: str) -> bool:
    raw = str(text or "")
    if not has_furious_trigger(raw):
        return False
    remainder = FURIOUS_TRIGGER_RE.sub("", raw)
    remainder = re.sub(r"\b(?:hey|jarvis|please|now|ok|okay|come\s+on)\b", "", remainder, flags=re.IGNORECASE)
    remainder = re.sub(r"[^a-zA-Z0-9]+", "", remainder)
    return len(remainder) == 0


def get_newest_user_message(messages: list[dict[str, str]]) -> str:
    for msg in reversed(messages):
        if msg.get("role") == "user":
            return str(msg.get("content", ""))
    return ""

OPINION_BANTER_RE = re.compile(
    r"\b(?:what\s+do\s+you\s+think|do\s+you\s+(?:think|like|prefer|love|hate|believe|enjoy|agree)|"
    r"in\s+your\s+opinion|your\s+(?:opinion|thoughts|take|favorite|favourite)|"
    r"tell\s+me\s+a\s+joke|make\s+me\s+laugh|cheer\s+me\s+up|"
    r"would\s+you\s+rather|is\s+it\s+better\s+to)\b",
    re.IGNORECASE,
)

FOLLOWUP_PRONOUN_RE = re.compile(
    r"\b(?:it|its|they|them|their|that|this|those|these|he|she|his|her|else|more)\b",
    re.IGNORECASE,
)

NO_ANSWER_RE = re.compile(
    r"\b(?:no\s+mention|not\s+mention(?:ed)?|do(?:es)?\s+not\s+(?:cover|mention|contain|include|say)|"
    r"don't\s+(?:cover|mention|contain|include|say)|not\s+(?:in|covered\s+(?:in|by))\s+(?:your|the)\s+notes|"
    r"no\s+record|nothing\s+in\s+(?:your|the)\s+notes|nowhere\s+in\s+(?:your|the)\s+notes|"
    r"notes\s+are\s+silent|silent\s+on\s+(?:that|this))\b",
    re.IGNORECASE,
)

ACTION_REQUEST_RE = re.compile(
    r"^\s*(?:please\s+)?(?:send|email|text|call|book|schedule|delete|remove|update|edit|modify|create|cancel|order|buy|pay|transfer|post|tweet|remind|set\s+an?\s+alarm)\b",
    re.IGNORECASE,
)

PRIVATE_PERSONAL_RE = re.compile(
    r"\b(?:my|our)\b[^?.!]{0,60}\b(?:password|passcode|wi-?fi|pin|secret|api\s*key|tax\s*id|ssn|"
    r"bank\s+account|credit\s+card|private\s+account|login|credentials)\b|"
    r"\b(?:password|passcode|wi-?fi|pin|bank\s+account|credit\s+card)\b[^?.!]{0,40}\b(?:my|our|office)\b",
    re.IGNORECASE,
)

SKIP_WEB_SEARCH_RE = re.compile(
    r"\b(?:my|our)\s+notes\b|\btell\s+me\s+a\s+joke\b|\bmake\s+me\s+laugh\b|\bcheer\s+me\s+up\b",
    re.IGNORECASE,
)

# =============================================================================
# SAFE DETERMINISTIC MATH EVALUATOR (ast-only, never eval())
# =============================================================================
_AST_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_AST_UNARYOPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_SCALE_WORDS = {"hundred": 100, "thousand": 1000, "million": 1_000_000}


def _replace_number_words(text: str) -> str:
    """Convert simple spoken English number phrases (e.g. 'twenty five', 'two hundred') to digits."""
    tokens = re.findall(r"[a-zA-Z]+|[^a-zA-Z]+", text)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        low = tokens[i].lower()
        if low in _NUMBER_WORDS or low in _SCALE_WORDS:
            total = 0
            current = 0
            j = i
            consumed_any = False
            while j < len(tokens):
                part = tokens[j]
                if part.isspace() or part == "-":
                    j += 1
                    continue
                plow = part.lower()
                if plow == "and" and consumed_any:
                    # Peek ahead to ensure another number word follows
                    k = j + 1
                    while k < len(tokens) and tokens[k].isspace():
                        k += 1
                    if k < len(tokens) and (tokens[k].lower() in _NUMBER_WORDS or tokens[k].lower() in _SCALE_WORDS):
                        j += 1
                        continue
                    break
                if plow in _NUMBER_WORDS:
                    current += _NUMBER_WORDS[plow]
                    consumed_any = True
                    j += 1
                elif plow == "hundred":
                    current = (current or 1) * 100
                    consumed_any = True
                    j += 1
                elif plow in ("thousand", "million"):
                    total += (current or 1) * _SCALE_WORDS[plow]
                    current = 0
                    consumed_any = True
                    j += 1
                else:
                    break
            # Preserve any trailing whitespace that wasn't part of the number phrase
            while j > i and tokens[j - 1].isspace():
                j -= 1
            out.append(str(total + current))
            i = j
        else:
            out.append(tokens[i])
            i += 1
    return "".join(out)


def _safe_eval_ast(node: ast.AST) -> float | int:
    if isinstance(node, ast.Expression):
        return _safe_eval_ast(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError("Unsupported constant type")
        return node.value
    if isinstance(node, ast.UnaryOp):
        op_fn = _AST_UNARYOPS.get(type(node.op))
        if op_fn is None:
            raise ValueError("Unsupported unary operator")
        return op_fn(_safe_eval_ast(node.operand))
    if isinstance(node, ast.BinOp):
        op_fn = _AST_BINOPS.get(type(node.op))
        if op_fn is None:
            raise ValueError("Unsupported binary operator")
        left = _safe_eval_ast(node.left)
        right = _safe_eval_ast(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(right) > 1000 or (abs(left) > 1_000_000 and abs(right) > 12):
                raise ValueError("Exponent too large")
        if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
            raise ZeroDivisionError("Division by zero")
        return op_fn(left, right)
    raise ValueError(f"Disallowed AST node: {type(node).__name__}")


def _format_math_value(value: float | int) -> str:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Non-finite math result")
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        formatted = f"{value:.8f}".rstrip("0").rstrip(".")
        return formatted if formatted != "-0" else "0"
    return str(value)


def evaluate_math_question(question: str) -> tuple[str, str] | None:
    """
    Detect arithmetic/math expressions (including spoken phrases like 'plus',
    'minus', 'times', 'multiplied by', 'divided by', 'percent of', powers)
    and evaluate them safely with Python's ast module (never eval()).
    Returns (normalized_expression, formatted_result) or None if not pure math.
    """
    raw = FURIOUS_TRIGGER_RE.sub(" ", str(question or "")).strip()
    if not raw:
        return None

    # Strip conversational wrappers at start/end
    expr = re.sub(
        r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you|tell\s+me|"
        r"what(?:'s|\s+is)|how\s+much\s+is|calculate|compute|evaluate|solve)\b[\s,:]*",
        "",
        raw,
        flags=re.IGNORECASE,
    )
    # Apply once more in case of stacked wrappers like "Hey Jarvis, what is ..."
    expr = re.sub(
        r"^\s*(?:please|can\s+you|could\s+you|tell\s+me|"
        r"what(?:'s|\s+is)|how\s+much\s+is|calculate|compute|evaluate|solve)\b[\s,:]*",
        "",
        expr,
        flags=re.IGNORECASE,
    )
    expr = re.sub(r"[\s?!.,;]+$", "", expr)
    expr = re.sub(r"\b(?:equals|equal\s+to)\s*$", "", expr, flags=re.IGNORECASE).strip()
    if not expr:
        return None

    # Normalize unicode symbols and comma-separated thousands (e.g. 1,250 -> 1250)
    expr = expr.replace("×", "*").replace("÷", "/").replace("−", "-").replace("–", "-")
    expr = re.sub(r"(?<=\d),(?=\d{3}\b)", "", expr)
    expr = expr.replace("$", "")

    # Convert simple spoken English number words to digits
    expr = _replace_number_words(expr)

    # Normalize spoken math operators
    expr = re.sub(r"\bsquare\s+root\s+of\s+(\d+(?:\.\d+)?|\([^()]+\))", r"((\1) ** 0.5)", expr, flags=re.IGNORECASE)
    expr = re.sub(
        r"(\d+(?:\.\d+)?|\([^()]+\))\s*(?:%|percent)\s+of\s+(\d+(?:\.\d+)?|\([^()]+\))",
        r"((\1 / 100) * \2)",
        expr,
        flags=re.IGNORECASE,
    )
    expr = re.sub(r"\braised\s+to\s+the\s+power\s+of\b", " ** ", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\bto\s+the\s+power\s+of\b", " ** ", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\braised\s+to\b", " ** ", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\bsquared\b", " ** 2 ", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\bcubed\b", " ** 3 ", expr, flags=re.IGNORECASE)
    expr = expr.replace("^", " ** ")
    expr = re.sub(r"\bmultiplied\s+by\b", " * ", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\btimes\b", " * ", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\bdivided\s+by\b", " / ", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\bover\b", " / ", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\bplus\b", " + ", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\bminus\b", " - ", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\b(?:modulo|mod)\b", " % ", expr, flags=re.IGNORECASE)
    # Handle "3 x 4" when 'x' sits strictly between numbers/parens
    expr = re.sub(r"(?<=[\d\)])\s*[xX]\s*(?=[\d\(])", " * ", expr)
    expr = re.sub(r"\s+", " ", expr).strip()

    # Must contain ONLY safe math tokens, at least one digit, and at least one math operator
    if not re.fullmatch(r"[0-9.\s+\-*/%()]+", expr):
        return None
    if not re.search(r"\d", expr) or not re.search(r"[+\-*/%]", expr):
        return None

    try:
        tree = ast.parse(expr, mode="eval")
        value = _safe_eval_ast(tree)
        return expr, _format_math_value(value)
    except Exception:
        return None


# =============================================================================
# LIVE WEB SEARCH: OPEN-METEO WEATHER, GOOGLE NEWS RSS & DDGS GOOGLE SEARCH
# =============================================================================
DEFAULT_WEATHER_CITY = "Bengaluru"
LIVE_SEARCH_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
VOICE_QUERY_NORM_TIMEOUT_S = 3.0

_STT_FILLER_RE = re.compile(r"\b(?:um+|uh+|er+|erm+|hmm+)\b", re.IGNORECASE)
_STT_DUP_WORD_RE = re.compile(
    r"\b(the|a|an|in|of|for|on|at|to|about|is|are|was|were|what|who|where|when|how|"
    r"weather|temperature|forecast|news|search|google|latest|please)\s+\1\b",
    re.IGNORECASE,
)
_STT_WHETHER_WEATHER_RE_1 = re.compile(
    r"\b(the|today(?:'s)?|current|live|check|get)\s+whether\b",
    re.IGNORECASE,
)
_STT_WHETHER_WEATHER_RE_2 = re.compile(
    r"\bwhether\s+(in|of|o['’]?|oh|off|for|at|today|tomorrow|like|outside)\b",
    re.IGNORECASE,
)
_STT_WEATHER_PREP_RE = re.compile(
    r"\b(weather|temperature|forecast|climate)\s+(?:o['’]?|oh|off|a|an|of\s+the)\s+(?=[A-Za-z])",
    re.IGNORECASE,
)
_STT_WEATHER_HOW_PREP_RE = re.compile(
    r"\b(how\s+(?:hot|cold|warm|humid|rainy)\s+is\s+it|is\s+it\s+(?:raining|snowing|sunny|hot|cold))\s+"
    r"(?:o['’]?|oh|off|a)\s+(?=[A-Za-z])",
    re.IGNORECASE,
)
_STT_NEWS_PREP_RE = re.compile(
    r"\b(news)\s+(?:abou|bout|abt|o['’]?|oh|off|fo|fr)\s+(?=[A-Za-z0-9])",
    re.IGNORECASE,
)
_STT_UPDATES_PREP_RE = re.compile(
    r"\b(updates?)\s+(?:abou|bout|abt|o['’]?|oh|off|fo|fr)\s+(?=[A-Za-z0-9])",
    re.IGNORECASE,
)
_STT_SEARCH_PREP_RE = re.compile(
    r"\b(search(?:\s+on)?\s+google|search\s+(?:the\s+)?(?:web|online|internet)|open\s+google)\s+"
    r"(?:fo|fr|abou|bout|o['’]?|off)\s+(?=[A-Za-z0-9])",
    re.IGNORECASE,
)
_STT_NOUN_OF_PREP_RE = re.compile(
    r"\b(release\s+date|price|cost|score|winner|cast|trailer|reviews?|rating|population|"
    r"capital|history|meaning|definition|summary|details|schedule|timing|date)\s+"
    r"(?:o['’]?|oh|off)\s+(?=[A-Za-z0-9])",
    re.IGNORECASE,
)
_STT_GOOGLE_TYPO_RE = re.compile(r"\b(?:goggle|googol)\b", re.IGNORECASE)
_STT_TRUNCATED_ABOUT_RE = re.compile(r"\b(?:abou|abt)\b", re.IGNORECASE)

_BROKEN_VOICE_QUERY_PATTERNS = [
    # Stray single-letter STT fragment (excluding 'a', 'i', 'x', 'k')
    re.compile(r"(?:^|\s)[b-hj-wyz](?:\s|$)"),
    # Awkward broken verb/auxiliary chains common in speech-to-text
    re.compile(
        r"\b(?:when|where|what|who|how)\s+(?:is|was|are|did|does)\s+"
        r"(?:come|coming|happen|win|won|release|releasing|start|started|play|played|cost|go)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:what|who|when)\s+(?:happen|win|release)\b",
        re.IGNORECASE,
    ),
    # Conversational filler phrases inside a search query
    re.compile(
        r"\b(?:i\s+want\s+to\s+know|can\s+you\s+tell\s+me|tell\s+me\s+(?:the\s+)?(?:what|who|when|where|how)|"
        r"like\s+what|please\s+find\s+me|i\s+need\s+to\s+know)\b",
        re.IGNORECASE,
    ),
    # Stacked prepositions or duplicated auxiliaries ("in of", "for about", "is was")
    re.compile(
        r"\b(?:in|of|for|on|at|to|about|with)\s+(?:in|of|for|on|at|to|about|with)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:is|are|was|were)\s+(?:the\s+)?(?:is|are|was|were)\b", re.IGNORECASE),
    # Trailing dangling preposition from speech cutoff
    re.compile(r"\b(?:in|of|for|about|on|at|to|with)\s*$", re.IGNORECASE),
]

_WEATHER_CITY_BROKEN_WORD_RE = re.compile(
    r"\b(?:city|called|named|place|near|around|please|tell|me|want|know|check|"
    r"is|it|the|what|how|where|that|which|there|weather|temperature|forecast|climate)\b",
    re.IGNORECASE,
)

_ENTITY_GUARD_IGNORE_CAPS = {
    "a", "an", "and", "are", "at", "about", "breaking", "can", "check", "could",
    "current", "did", "do", "does", "find", "for", "forecast", "from", "get",
    "give", "google", "hey", "how", "i", "in", "is", "it", "jarvis", "latest",
    "live", "look", "me", "news", "now", "of", "on", "open", "please", "recent",
    "release", "right", "search", "show", "tell", "temperature", "the", "to",
    "today", "tomorrow", "update", "updates", "was", "weather", "web", "were",
    "what", "whats", "when", "where", "which", "who", "why", "will", "with",
    "would", "yesterday",
}


def cleanup_voice_query_regex(text: str) -> str:
    """
    Lightweight, deterministic regex cleanup for common Web Speech API transcription
    errors (garbled prepositions like 'weather o <city>' -> 'weather in <city>',
    'news bout <topic>' -> 'news about <topic>', stuttered function words, filler
    disfluencies) while preserving proper nouns, movie titles, numbers, and dates exact.
    """
    cleaned = FURIOUS_TRIGGER_RE.sub(" ", str(text or "")).strip()
    if not cleaned:
        return ""
    cleaned = _STT_FILLER_RE.sub(" ", cleaned)
    cleaned = _STT_GOOGLE_TYPO_RE.sub("Google", cleaned)
    cleaned = _STT_WHETHER_WEATHER_RE_1.sub(r"\1 weather", cleaned)
    cleaned = _STT_WHETHER_WEATHER_RE_2.sub(r"weather \1", cleaned)
    cleaned = _STT_WEATHER_PREP_RE.sub(r"\1 in ", cleaned)
    cleaned = _STT_WEATHER_HOW_PREP_RE.sub(r"\1 in ", cleaned)
    cleaned = _STT_NEWS_PREP_RE.sub(r"\1 about ", cleaned)
    cleaned = _STT_UPDATES_PREP_RE.sub(r"\1 on ", cleaned)
    cleaned = _STT_SEARCH_PREP_RE.sub(r"\1 for ", cleaned)
    cleaned = _STT_NOUN_OF_PREP_RE.sub(r"\1 of ", cleaned)
    cleaned = _STT_TRUNCATED_ABOUT_RE.sub("about", cleaned)
    # Collapse stuttered duplicate function/search words (up to 2 passes)
    for _ in range(2):
        cleaned = _STT_DUP_WORD_RE.sub(r"\1", cleaned)
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _needs_ollama_query_normalization(query: str, mode: str) -> bool:
    """Return True only when a voice query still has broken/garbled phrasing after regex cleanup."""
    q = str(query or "").strip()
    if not q:
        return False
    if mode == "weather":
        words = q.split()
        if len(words) > 3:
            return True
        if _WEATHER_CITY_BROKEN_WORD_RE.search(q):
            return True
        if re.search(r"(?:^|\s)[a-zA-Z](?:\s|$)", q):
            return True
        return False
    return any(pat.search(q) for pat in _BROKEN_VOICE_QUERY_PATTERNS)


def _preserves_query_entities(original: str, candidate: str) -> bool:
    """
    Ensure Ollama query normalization kept every number/date and every proper noun
    or title word intact (never dropping movie titles, cities, or dates).
    """
    orig = str(original or "").strip()
    cand = str(candidate or "").strip()
    if not orig or not cand:
        return False
    if "\n" in cand or "\r" in cand:
        return False
    if len(cand) > max(int(len(orig) * 1.7), len(orig) + 32):
        return False

    cand_low = cand.lower()

    # 1. Every digit sequence / date / number token must remain exact
    orig_nums = re.findall(r"\b\d+(?:[:./-]\d+)*\b", orig)
    for num in orig_nums:
        if num not in cand:
            return False

    # 2. Every capitalized proper noun / title token (excluding common wrappers) must remain
    cap_tokens = re.findall(r"\b[A-Z][A-Za-z0-9'’-]*\b", orig)
    for tok in cap_tokens:
        norm_tok = re.sub(r"['’]s$", "", tok).lower()
        if len(norm_tok) < 2 or norm_tok in _ENTITY_GUARD_IGNORE_CAPS:
            continue
        if not re.search(rf"\b{re.escape(norm_tok)}\b", cand_low):
            return False

    return True


def _normalize_query_with_ollama(
    query: str,
    mode: str = "google_search",
    brain_entry: dict[str, Any] | None = None,
) -> str:
    """
    Optional local Ollama normalizer for genuinely broken voice queries (stream=False, 3s timeout).
    Validates that all proper nouns, movie titles, and dates are preserved; falls back to `query`
    on any error, timeout, or entity mismatch.
    """
    endpoint, model_name = _resolve_ollama_endpoint_and_model(brain_entry)
    if mode == "weather":
        system_prompt = (
            "You extract the clean city or location name from a voice-transcribed weather query.\n"
            "Rules:\n"
            "- Output ONLY the city/location name (e.g., 'Bangalore', 'New Delhi', 'San Francisco').\n"
            "- Keep proper nouns exact. Never invent a location.\n"
            "- No quotes, no punctuation, no explanation, single line only."
        )
    else:
        system_prompt = (
            "You clean speech-to-text grammar and preposition errors in a web/news search query.\n"
            "Rules:\n"
            "- Fix broken spoken phrasing, missing or garbled prepositions (e.g., 'weather o Bangalore' -> 'weather in Bangalore'), and conversational filler.\n"
            "- Keep EVERY proper noun, movie title, person/place/brand name, number, and date EXACTLY as written.\n"
            "- Keep it concise as a clean search query (1 line).\n"
            "- Output ONLY the cleaned query with zero quotes, zero markdown, and zero explanation."
        )

    payload = {
        "model": model_name,
        "stream": False,
        "options": {"temperature": 0.1, "num_predict": 60},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": query},
        ],
    }
    content, _meta = call_ollama_resilient(
        endpoint,
        payload,
        timeout=VOICE_QUERY_NORM_TIMEOUT_S,
        strict_retry_hint="Output ONLY the single cleaned search query line with no thinking or extra commentary.",
    )
    if not content:
        return query

    candidate = content.strip()
    candidate = re.sub(
        r"^(?:here(?:'s| is)\s+(?:the\s+)?(?:cleaned|normalized)\s+(?:query|city)\s*[:\-]\s*|"
        r"(?:cleaned|normalized)\s+(?:query|city)\s*[:\-]\s*)",
        "",
        candidate,
        flags=re.IGNORECASE,
    ).strip()
    if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in ('"', "'", "`"):
        candidate = candidate[1:-1].strip()
    candidate = re.sub(r"\s+", " ", candidate).strip(" \t.,;:!?\"'")

    if mode == "weather":
        candidate = _clean_weather_city(candidate)

    if not _preserves_query_entities(query, candidate):
        return query
    return candidate


def normalize_voice_search_query(
    query: str,
    mode: str = "google_search",
    brain_entry: dict[str, Any] | None = None,
    use_ollama: bool = True,
) -> str:
    """
    Normalize voice-transcribed search/news/weather queries before hitting live fetchers:
      1. Fast deterministic regex cleanup for STT prepositions, stutters, and fillers.
      2. Mode-specific framing cleanup (e.g., extracting city from 'weather o Bangalore').
      3. Local Ollama normalization ONLY when broken phrasing remains (and use_ollama=True),
         strictly guarded to preserve proper nouns, movie titles, numbers, and dates verbatim.
    """
    cleaned = cleanup_voice_query_regex(query)
    if not cleaned:
        return DEFAULT_WEATHER_CITY if mode == "weather" else ""

    if mode == "weather":
        stripped = _strip_live_search_lead_ins(cleaned)
        for pat in _WEATHER_CITY_PATTERNS[:2]:
            m = pat.match(stripped)
            if m:
                stripped = m.group(1).strip()
                break
        cleaned = _clean_weather_city(stripped)
        if use_ollama and _needs_ollama_query_normalization(cleaned, "weather"):
            cleaned = _normalize_query_with_ollama(cleaned, mode="weather", brain_entry=brain_entry)
        return _clean_weather_city(cleaned)

    cleaned = cleaned.strip(" \t.,;:!?\"'")
    if use_ollama and _needs_ollama_query_normalization(cleaned, mode):
        cleaned = _normalize_query_with_ollama(cleaned, mode=mode, brain_entry=brain_entry)
    return cleaned.strip(" \t.,;:!?\"'")

WMO_WEATHER_CODES: dict[int, str] = {
    0: "clear skies",
    1: "mainly clear skies",
    2: "partly cloudy skies",
    3: "overcast skies",
    45: "foggy conditions",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "slight rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "slight snowfall",
    73: "moderate snowfall",
    75: "heavy snowfall",
    77: "snow grains",
    80: "slight rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "slight snow showers",
    86: "heavy snow showers",
    95: "a thunderstorm",
    96: "a thunderstorm with slight hail",
    99: "a thunderstorm with heavy hail",
}

_OPEN_GOOGLE_PATTERNS = [
    re.compile(
        r"^open\s+google(?:\s+(?:search|chrome|browser))?(?:\s+and\s+search)?\s+(?:for|about)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^open\s+google\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:google|search(?:\s+on)?\s+google(?:\s+for)?)\s+(.+?)\s+(?:in|on)\s+(?:the\s+)?(?:chrome|safari|firefox|arc|edge|browser)$",
        re.IGNORECASE,
    ),
]

_WEATHER_CITY_PATTERNS = [
    re.compile(
        r"^(?:what(?:'s|\s+is)\s+the\s+|how(?:'s|\s+is)\s+the\s+|check\s+(?:the\s+)?|get\s+(?:the\s+)?|"
        r"tell\s+me\s+(?:the\s+)?|give\s+me\s+(?:the\s+)?|show\s+me\s+(?:the\s+)?)?"
        r"(?:current\s+|live\s+|today(?:'s)?\s+)?(?:weather|temperature|forecast|climate)\s+"
        r"(?:in|of|for|at)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:how\s+(?:hot|cold|warm|humid|rainy)\s+is\s+it|is\s+it\s+(?:raining|snowing|sunny|hot|cold))\s+"
        r"(?:in|at)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(.+?)\s+(?:weather|temperature|forecast)(?:\s+(?:today|tomorrow|right\s+now|now))?$",
        re.IGNORECASE,
    ),
]

_BARE_WEATHER_RE = re.compile(
    r"^(?:what(?:'s|\s+is)\s+the\s+|how(?:'s|\s+is)\s+the\s+|check\s+(?:the\s+)?|get\s+(?:the\s+)?|"
    r"tell\s+me\s+(?:the\s+)?|give\s+me\s+(?:the\s+)?|show\s+me\s+(?:the\s+)?)?"
    r"(?:current\s+|live\s+|today(?:'s)?\s+)?(?:weather|temperature|forecast)"
    r"(?:\s+(?:like|outside|today|tomorrow|right\s+now|now|currently))*$",
    re.IGNORECASE,
)

_NEWS_EXPLICIT_PATTERNS = [
    re.compile(
        r"^(?:(?:(?:what(?:'s|\s+is|\s+are)|tell\s+me|give\s+me|show\s+me|get|find|fetch)\s+)?(?:the\s+)?)?"
        r"(?:latest|breaking|recent)\s+news(?:\s+(?:about|on|for|regarding|of)\s+(.+))?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:get|find|show(?:\s+me)?|give\s+me|tell\s+me|fetch|what(?:'s|\s+is|\s+are))\s+(?:the\s+)?)?"
        r"(?:latest\s+|breaking\s+|recent\s+)?news\s+(?:about|on|for|regarding|of)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:get|find|show(?:\s+me)?|give\s+me|tell\s+me|what(?:'s|\s+is|\s+are))\s+(?:the\s+|any\s+)?)?"
        r"(?:recent|latest)\s+updates?\s+(?:on|about|for|regarding)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:get|find|show(?:\s+me)?|give\s+me|tell\s+me|what(?:'s|\s+is|\s+are))\s+(?:the\s+|an?\s+|any\s+)?)?"
        r"(?:any\s+)?updates?\s+(?:on|about)\s+(.+?\brelease\b.*)$",
        re.IGNORECASE,
    ),
]

_NEWS_KEYWORD_RE = re.compile(
    r"\b(?:latest\s+news|breaking\s+news|news\s+(?:about|on)|recent\s+updates?\s+(?:on|about)|updates?\s+(?:on|about)\s+.+?\brelease\b)",
    re.IGNORECASE,
)

_EXPLICIT_GOOGLE_SEARCH_PATTERNS = [
    re.compile(r"^(?:search\s+(?:on\s+)?google(?:\s+for)?)\s+(.+)$", re.IGNORECASE),
    re.compile(r"^(?:search\s+(?:the\s+)?(?:web|online|internet)(?:\s+for)?)\s+(.+)$", re.IGNORECASE),
    re.compile(r"^(?:google)\s+(.+)$", re.IGNORECASE),
    re.compile(r"^(?:look\s*up)\s+(.+)$", re.IGNORECASE),
]

FRESHNESS_QUERY_RE = re.compile(
    r"\b(?:release\s+date|who\s+won|live\s+score|current\s+price|right\s+now|today|latest)\b",
    re.IGNORECASE,
)


def _strip_live_search_lead_ins(question: str) -> str:
    cleaned = FURIOUS_TRIGGER_RE.sub(" ", str(question or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    for _ in range(2):
        cleaned = re.sub(
            r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you|would\s+you|go\s+ahead\s+and)\b[\s,:]*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
    return cleaned.rstrip("?.! ").strip()


def _clean_weather_city(raw_city: str) -> str:
    city = str(raw_city or "").strip(" \t.,;:!?\"'")
    city = re.sub(
        r"^(?:(?:in|of|for|at|on|o['’]?|oh|off|a|an)\s+|city\s+of\s+|near\s+(?:to\s+)?|around\s+)+",
        "",
        city,
        flags=re.IGNORECASE,
    )
    city = re.sub(
        r"\b(?:today|tomorrow|tonight|right\s+now|now|currently|outside|like|please|for\s+me)\b",
        "",
        city,
        flags=re.IGNORECASE,
    )
    city = re.sub(r"\s+", " ", city).strip(" \t.,;:!?\"'")
    return city or DEFAULT_WEATHER_CITY


def _extract_news_query(text: str) -> str | None:
    cleaned = text.strip(" \t.,;:!?\"'")
    if not cleaned:
        return None
    for pat in _NEWS_EXPLICIT_PATTERNS:
        m = pat.match(cleaned)
        if m:
            topic = (m.group(1) or "").strip(" \t.,;:!?\"'") if m.lastindex else ""
            return topic or "India top news"
    if _NEWS_KEYWORD_RE.search(cleaned):
        # Extract topic after the news phrase if embedded inside a longer request
        m_after = re.search(
            r"\b(?:latest\s+news|breaking\s+news|news|recent\s+updates?|updates?)\s+(?:about|on|for|regarding|of)\s+(.+)$",
            cleaned,
            flags=re.IGNORECASE,
        )
        if m_after:
            topic = m_after.group(1).strip(" \t.,;:!?\"'")
            if topic:
                return topic
        return "India top news"
    return None


def detect_explicit_live_search_intent(question: str) -> tuple[str, str] | None:
    """
    Deterministically detect explicit live-search intents (NEVER routed into ./notes/ RAG):
      - ("open_google", query)
      - ("weather", city)
      - ("news", query)
      - ("google_search", query)
    Returns None for normal questions, note queries, or freshness-only queries (which check ./notes/ first).
    """
    raw = str(question or "").strip()
    if not raw or SKIP_WEB_SEARCH_RE.search(raw):
        return None
    cleaned = cleanup_voice_query_regex(_strip_live_search_lead_ins(raw))
    if not cleaned:
        return None

    # 1. Browser Open: "open google for <query>" / "google <query> in chrome/browser"
    for pat in _OPEN_GOOGLE_PATTERNS:
        m = pat.match(cleaned)
        if m:
            q = m.group(1).strip(" \t.,;:!?\"'")
            if q:
                return "open_google", q

    # Strip optional explicit search wrapper ("search google for ...", "google ...", "look up ...")
    # so "search Google for latest news about Doomsday release" routes to news,
    # and "search Google for weather in Bangalore" routes to weather!
    unwrapped = cleaned
    had_explicit_search = False
    for pat in _EXPLICIT_GOOGLE_SEARCH_PATTERNS:
        m = pat.match(cleaned)
        if m:
            candidate = m.group(1).strip(" \t.,;:!?\"'")
            if candidate:
                unwrapped = candidate
                had_explicit_search = True
                break

    # 2. Live Weather: "what's the weather in Bangalore", "weather of Bangalore", "what's the weather"
    if _BARE_WEATHER_RE.match(unwrapped):
        return "weather", DEFAULT_WEATHER_CITY
    for idx, pat in enumerate(_WEATHER_CITY_PATTERNS):
        m = pat.match(unwrapped)
        if m:
            city_raw = m.group(1).strip(" \t.,;:!?\"'")
            # For "<city> weather" form (idx == 2), guard against multi-clause sentences
            if idx == 2 and (len(city_raw.split()) > 4 or re.search(r"\b(?:what|how|why|when|my|our|notes)\b", city_raw, re.I)):
                continue
            return "weather", _clean_weather_city(city_raw)

    # 3. Latest News: "latest news about ...", "news about ...", "recent updates on ...", "breaking news", "update on ... release"
    news_q = _extract_news_query(unwrapped)
    if news_q is not None:
        return "news", news_q

    # 4. Explicit Google / Web Search: "google ...", "search google for ...", "search the web for ...", "look up ..."
    if had_explicit_search:
        return "google_search", unwrapped

    return None


_FRESHNESS_GENERIC_TOKENS = {
    "release", "date", "who", "won", "live", "score", "scores",
    "current", "price", "prices", "right", "now", "today", "latest",
    "new", "recent", "update", "updates", "status", "news", "time",
    "year", "month", "week", "yesterday", "tomorrow", "match", "game",
}


def is_freshness_web_query(question: str) -> bool:
    """Return True if a non-note question looks like a real-time freshness query."""
    if not question or SKIP_WEB_SEARCH_RE.search(question) or META_IDENTITY_RE.search(question):
        return False
    return bool(FRESHNESS_QUERY_RE.search(question))


def matches_note_title_or_topic(notes: list[dict[str, Any]], question: str) -> bool:
    """
    Return True if a freshness query matches an actual note title or topic in ./notes/
    (ignoring generic freshness words like 'release', 'date', 'price', 'today', 'latest').
    """
    if not notes or not question:
        return False
    q_low = question.lower()
    raw_tokens = set(tokenize(question))
    subject_tokens = {t for t in raw_tokens if t not in _FRESHNESS_GENERIC_TOKENS and len(t) >= 2}

    for note in notes:
        label = str(note.get("label") or "").strip()
        group = str(note.get("group") or "").strip()
        if label and len(label) >= 4 and label.lower() in q_low:
            return True
        title_tokens = set(tokenize(label)) | set(tokenize(group))
        title_tokens = {t for t in title_tokens if t not in _FRESHNESS_GENERIC_TOKENS and len(t) >= 2}
        if not title_tokens or not subject_tokens:
            continue
        overlap = subject_tokens & title_tokens
        if not overlap:
            continue
        if len(overlap) >= 2 or any(len(tok) >= 4 for tok in overlap):
            return True
    return False


def fetch_live_weather(city: str = DEFAULT_WEATHER_CITY, timeout: int = 8) -> dict[str, Any] | None:
    """
    Fetch real-time weather using Open-Meteo's free keyless Geocoding + Forecast APIs.
    Returns structured weather dict with a concise spoken_summary and source metadata,
    or None if Open-Meteo fails (allowing fallback to Google/DDGS search).
    """
    target_city = normalize_voice_search_query(city, mode="weather", use_ollama=False)
    geo_url = (
        "https://geocoding-api.open-meteo.com/v1/search"
        f"?name={urllib.parse.quote(target_city)}&count=1&language=en&format=json"
    )
    try:
        geo_req = urllib.request.Request(geo_url, headers={"User-Agent": LIVE_SEARCH_USER_AGENT})
        with urllib.request.urlopen(geo_req, timeout=timeout) as resp:
            geo_data = json.loads(resp.read().decode("utf-8", errors="replace"))
        results = geo_data.get("results") if isinstance(geo_data, dict) else None
        if not results or not isinstance(results, list) or not isinstance(results[0], dict):
            return None
        place = results[0]
        lat = place.get("latitude")
        lon = place.get("longitude")
        if lat is None or lon is None:
            return None

        place_name = str(place.get("name") or target_city).strip()
        admin1 = str(place.get("admin1") or "").strip()
        country = str(place.get("country") or "").strip()
        display_loc = place_name
        if admin1 and admin1.lower() != place_name.lower():
            display_loc = f"{place_name}, {admin1}"
        elif country and country.lower() != place_name.lower():
            display_loc = f"{place_name}, {country}"

        fc_url = (
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&current=temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code"
            "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
            "&timezone=auto&forecast_days=2"
        )
        fc_req = urllib.request.Request(fc_url, headers={"User-Agent": LIVE_SEARCH_USER_AGENT})
        with urllib.request.urlopen(fc_req, timeout=timeout) as resp:
            fc_data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if not isinstance(fc_data, dict) or not isinstance(fc_data.get("current"), dict):
            return None

        cur = fc_data["current"]
        daily = fc_data.get("daily") if isinstance(fc_data.get("daily"), dict) else {}

        temp = cur.get("temperature_2m")
        feels = cur.get("apparent_temperature")
        humidity = cur.get("relative_humidity_2m")
        wind = cur.get("wind_speed_10m")
        wcode = cur.get("weather_code")
        condition = WMO_WEATHER_CODES.get(int(wcode), "variable conditions") if wcode is not None else "variable conditions"

        highs = daily.get("temperature_2m_max") or []
        lows = daily.get("temperature_2m_min") or []
        precip = daily.get("precipitation_probability_max") or []
        high_today = highs[0] if highs else None
        low_today = lows[0] if lows else None
        rain_prob = precip[0] if precip else None

        def _fmt_num(val: Any) -> str:
            if val is None:
                return ""
            f = float(val)
            return str(int(round(f)))

        parts: list[str] = []
        temp_str = f"{_fmt_num(temp)}°C" if temp is not None else "unavailable temperature"
        feels_str = f" (feels like {_fmt_num(feels)}°C)" if feels is not None else ""
        humid_str = f", with {_fmt_num(humidity)}% humidity" if humidity is not None else ""
        wind_str = f" and winds at {_fmt_num(wind)} km/h" if wind is not None else ""
        parts.append(
            f"Currently in {display_loc}, it's {temp_str}{feels_str} with {condition}{humid_str}{wind_str}, sir."
        )

        daily_bits: list[str] = []
        if high_today is not None and low_today is not None:
            daily_bits.append(f"today's high is {_fmt_num(high_today)}°C and low is {_fmt_num(low_today)}°C")
        if rain_prob is not None:
            daily_bits.append(f"a {_fmt_num(rain_prob)}% chance of precipitation")
        if daily_bits:
            parts.append("Expect " + " with ".join(daily_bits) + ".")

        today_label = datetime.now().strftime("%B %d, %Y")
        return {
            "city": display_loc,
            "condition": condition,
            "temperature_c": temp,
            "apparent_temperature_c": feels,
            "humidity": humidity,
            "wind_speed_kmh": wind,
            "high_c": high_today,
            "low_c": low_today,
            "precipitation_probability": rain_prob,
            "spoken_summary": " ".join(parts),
            "sources": [
                {
                    "title": f"Open-Meteo Live Weather — {place_name}",
                    "url": "https://open-meteo.com/",
                    "source": "Open-Meteo",
                    "date": today_label,
                }
            ],
        }
    except Exception:
        return None


def _format_rss_pubdate(raw_date: str) -> str:
    txt = str(raw_date or "").strip()
    if not txt:
        return ""
    try:
        dt = email.utils.parsedate_to_datetime(txt)
        return dt.strftime("%b %d, %Y").replace(" 0", " ")
    except Exception:
        return txt[:32]


def _extract_domain(url: str) -> str:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def fetch_google_news(query: str, max_results: int = 5, timeout: int = 8) -> list[dict[str, str]]:
    """
    Fetch top news stories from Google News RSS (en-IN), falling back to
    DDGS(timeout=8).news(..., region="in-en", timelimit="m", max_results=5) if RSS fails or is empty.
    """
    clean_query = normalize_voice_search_query(query, mode="news", use_ollama=False) or "India top news"

    rss_url = (
        "https://news.google.com/rss/search"
        f"?q={urllib.parse.quote(clean_query)}&hl=en-IN&gl=IN&ceid=IN:en"
    )
    results: list[dict[str, str]] = []
    try:
        req = urllib.request.Request(rss_url, headers={"User-Agent": LIVE_SEARCH_USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            xml_bytes = resp.read()
        root = ET.fromstring(xml_bytes)
        items = root.findall(".//item")
        for item in items[:max_results]:
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_date = _format_rss_pubdate(item.findtext("pubDate") or "")
            source_el = item.find("source")
            source_name = (source_el.text or "").strip() if source_el is not None and source_el.text else ""
            raw_desc = (item.findtext("description") or "").strip()
            clean_desc = re.sub(r"<[^>]+>", " ", html_lib.unescape(raw_desc))
            clean_desc = re.sub(r"\s+", " ", clean_desc).strip()
            if not source_name and " - " in raw_title:
                source_name = raw_title.rsplit(" - ", 1)[-1].strip()
            snippet = clean_desc if (clean_desc and clean_desc.lower() != raw_title.lower()) else raw_title
            if raw_title or snippet:
                results.append(
                    {
                        "title": raw_title,
                        "snippet": snippet[:340],
                        "url": link,
                        "source": source_name or _extract_domain(link) or "Google News",
                        "date": pub_date,
                    }
                )
    except Exception:
        results = []

    if results:
        POLICY.mark_session_tainted("google_news", f'news "{clean_query}" ({len(results)} item(s))')
        return results

    # Fallback to DDGS news
    if DDGS is None:
        return []
    try:
        raw_news = (
            DDGS(timeout=timeout).news(
                clean_query,
                region="in-en",
                timelimit="m",
                max_results=max_results,
            )
            or []
        )
        for item in raw_news[:max_results]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            snippet = str(item.get("body") or item.get("snippet") or title).strip()
            url = str(item.get("url") or item.get("href") or "").strip()
            source_name = str(item.get("source") or "").strip() or _extract_domain(url)
            pub_date = str(item.get("date") or "").strip()
            if title or snippet:
                results.append(
                    {
                        "title": title,
                        "snippet": snippet[:340],
                        "url": url,
                        "source": source_name,
                        "date": pub_date,
                    }
                )
        if results:
            POLICY.mark_session_tainted("google_news", f'news "{clean_query}" ({len(results)} item(s))')
        return results
    except Exception:
        return []


def fetch_google_search(query: str, max_results: int = 5, timeout: int = 8) -> list[dict[str, str]]:
    """
    Keyless Google search via DDGS(timeout=8).text(..., region="in-en", backend="google"),
    automatically failing over to backend="auto" on DDGSException / RatelimitException /
    TimeoutException or empty results.
    """
    if DDGS is None:
        return []
    clean_query = normalize_voice_search_query(query, mode="google_search", use_ollama=False)
    if not clean_query:
        return []

    def _normalize(raw_items: Any) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for item in (raw_items or [])[:max_results]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            snippet = str(item.get("body") or item.get("snippet") or "").strip()
            url = str(item.get("href") or item.get("url") or "").strip()
            source_name = str(item.get("source") or "").strip() or _extract_domain(url)
            date_str = str(item.get("date") or "").strip()
            if title or snippet:
                out.append(
                    {
                        "title": title,
                        "snippet": snippet[:360],
                        "url": url,
                        "source": source_name,
                        "date": date_str,
                    }
                )
        return out

    raw_results: Any = []
    try:
        raw_results = DDGS(timeout=timeout).text(
            clean_query,
            region="in-en",
            backend="google",
            max_results=max_results,
        )
    except (DDGSException, RatelimitException, TimeoutException, Exception):
        raw_results = []

    normalized = _normalize(raw_results)
    if normalized:
        POLICY.mark_session_tainted("web_search", f'google "{clean_query}" ({len(normalized)} result(s))')
        return normalized

    try:
        fallback_raw = DDGS(timeout=timeout).text(
            clean_query,
            region="in-en",
            backend="auto",
            max_results=max_results,
        )
        fallback_norm = _normalize(fallback_raw)
        if fallback_norm:
            POLICY.mark_session_tainted("web_search", f'web "{clean_query}" ({len(fallback_norm)} result(s))')
        return fallback_norm
    except (DDGSException, RatelimitException, TimeoutException, Exception):
        return []


def web_search(query: str, max_results: int = 5, timeout: int = 8) -> list[dict[str, str]]:
    """Keyless web search wrapper delegating to fetch_google_search with automatic failover."""
    return fetch_google_search(query, max_results=max_results, timeout=timeout)


def open_google_in_browser(query: str) -> dict[str, Any]:
    """Open a Google Search query directly in the user's default browser (macOS, Windows, or Linux)."""
    clean_query = FURIOUS_TRIGGER_RE.sub(" ", str(query or "")).strip()
    clean_query = re.sub(r"\s+", " ", clean_query)
    url = f"https://www.google.com/search?q={urllib.parse.quote_plus(clean_query)}"
    if platform_bridge.is_macos():
        try:
            proc = subprocess.run(
                ["open", url],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or f"open exited with code {proc.returncode}").strip()
                return {"ok": False, "url": url, "query": clean_query, "error": err}
            return {"ok": True, "url": url, "query": clean_query, "error": ""}
        except Exception as exc:
            return {"ok": False, "url": url, "query": clean_query, "error": str(exc)}
    ok, err = platform_bridge.open_url_cross_platform(url, timeout=8.0)
    return {"ok": ok, "url": url, "query": clean_query, "error": err}


def _format_web_sources(items: list[dict[str, Any]], limit: int = 5) -> list[dict[str, str]]:
    """Normalize live web/news/weather results into clickable source dicts for /chat JSON."""
    out: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)
        title = str(item.get("title") or "").strip() or _extract_domain(url) or "Source"
        source_name = str(item.get("source") or "").strip() or _extract_domain(url)
        date_str = str(item.get("date") or "").strip()
        out.append(
            {
                "title": title,
                "url": url,
                "source": source_name,
                "date": date_str,
            }
        )
        if len(out) >= limit:
            break
    return out


def _format_live_snippets_for_prompt(web_results: list[dict[str, str]], limit: int = 5) -> str:
    """Format live search/news snippets with title, source, date, and snippet for LLM grounding."""
    lines: list[str] = []
    for idx, item in enumerate((web_results or [])[:limit], start=1):
        title = str(item.get("title") or "").strip()
        snippet = str(item.get("snippet") or "").strip()
        source = str(item.get("source") or "").strip()
        pub_date = str(item.get("date") or "").strip()
        meta_parts = [p for p in (source, pub_date) if p]
        meta_tag = f" [{' | '.join(meta_parts)}]" if meta_parts else ""
        if title and snippet and snippet.lower() != title.lower():
            lines.append(f"{idx}.{meta_tag} {title}: {snippet}")
        elif title:
            lines.append(f"{idx}.{meta_tag} {title}")
        elif snippet:
            lines.append(f"{idx}.{meta_tag} {snippet}")
    return "\n".join(lines)


# =============================================================================
# WHATSAPP MESSAGE DRAFTING & CONTACT RESOLUTION (contacts.json — private)
# =============================================================================
_NON_RECIPIENTS = {
    "me", "myself", "us", "yourself", "jarvis", "a", "an", "the", "about", "how", "why",
    "what", "when", "where", "which", "who", "whether", "if", "something",
    "anything", "nothing", "everything", "more", "some",
    "someone", "somebody", "anyone", "anybody", "everyone", "everybody", "nobody",
    "him", "her", "them",
    "to", "from", "for", "of", "in", "on", "at", "by", "with", "as",
    "is", "are", "was", "were", "be", "this", "that", "it", "there", "here",
    "your", "our", "their",
}

# Pronoun-optional conversational bridges separating <recipient> from <message>.
# Uses positive lookahead before "if"/"whether" so question/condition words stay at the
# start of <message> (e.g., "asking if he is free" -> "if he is free" -> "Are you free?").
_WHATSAPP_CONNECTOR_PAT = (
    r"(?:"
    r"to\s+(?:tell|ask|remind|inform|notify|let)(?:\s+(?:him|her|them))?(?:\s+know)?(?:\s+(?:that|to|about)|(?=\s+(?:if|whether)\b))?|"
    r"letting(?:\s+(?:him|her|them))?\s+know(?:\s+(?:that|about)|(?=\s+(?:if|whether)\b))?|"
    r"telling(?:\s+(?:him|her|them))?(?:\s+(?:that|to|about))?|"
    r"asking(?:\s+(?:him|her|them))?(?:\s+(?:that|to|about|for)|(?=\s+(?:if|whether)\b))?|"
    r"reminding(?:\s+(?:him|her|them))?(?:\s+(?:that|to|about|of))?|"
    r"informing(?:\s+(?:him|her|them))?(?:\s+(?:that|about|of))?|"
    r"notifying(?:\s+(?:him|her|them))?(?:\s+(?:that|about|of))?|"
    r"updating(?:\s+(?:him|her|them))?(?:\s+(?:that|about|on))?|"
    r"saying(?:\s+(?:that|to))?|"
    r"to\s+say(?:\s+(?:that|to))?|"
    r"with\s+(?:(?:the|a)\s+)?(?:message|text|note)(?:\s+(?:saying|reading|that))?|"
    r"reading(?:\s+that)?|"
    r"regarding|"
    r"about|"
    r"that"
    r")"
)

_ON_WHATSAPP_CLAUSE_OPT = r"(?:(?:on|via|over|in)\s+(?:whatsapp|whats\s+app)(?:\s*,\s*|\s+))?"
_TRAILING_ON_WHATSAPP_RE = re.compile(
    r"(?:\s*,\s*|\s+)(?:on|via|over|in)\s+(?:whatsapp|whats\s+app)\s*$",
    re.IGNORECASE,
)

_WHATSAPP_CONNECTOR_SPLIT_RE = re.compile(
    r"(?:\s*,\s*|\s+)" + _ON_WHATSAPP_CLAUSE_OPT + _WHATSAPP_CONNECTOR_PAT + r"\s+",
    re.IGNORECASE,
)

_LEADING_WHATSAPP_BRIDGE_RE = re.compile(
    r"^(?:"
    r"to\s+(?:tell|ask|remind|inform|notify|let)(?:\s+(?:him|her|them))?(?:\s+know)?(?:\s+(?:that|to|about)|(?=\s+(?:if|whether)\b))?|"
    r"letting(?:\s+(?:him|her|them))?\s+know(?:\s+(?:that|about)|(?=\s+(?:if|whether)\b))?|"
    r"telling(?:\s+(?:him|her|them))?(?:\s+(?:that|to|about))?|"
    r"asking(?:\s+(?:him|her|them))?(?:\s+(?:that|to|about|for)|(?=\s+(?:if|whether)\b))?|"
    r"reminding(?:\s+(?:him|her|them))?(?:\s+(?:that|to|about|of))?|"
    r"informing(?:\s+(?:him|her|them))?(?:\s+(?:that|about|of))?|"
    r"notifying(?:\s+(?:him|her|them))?(?:\s+(?:that|about|of))?|"
    r"updating(?:\s+(?:him|her|them))?(?:\s+(?:that|about|on))?|"
    r"saying(?:\s+(?:that|to))?|"
    r"to\s+say(?:\s+(?:that|to))?|"
    r"with\s+(?:(?:the|a)\s+)?(?:message|text|note)(?:\s+(?:saying|reading|that))?|"
    r"reading(?:\s+that)?|"
    r"regarding|"
    r"about"
    r")\s+",
    re.IGNORECASE,
)

_WHATSAPP_RECIPIENT_TRIM_CONNECTORS = {
    "telling", "saying", "asking", "reminding", "informing", "letting",
    "notifying", "updating", "reading", "regarding",
    "that", "to", "about", "for", "if", "whether", "on", "via",
}

_SHORT_ONE_WORD_MESSAGES = {
    "hi", "hey", "hello", "yes", "no", "ok", "okay", "thanks", "sorry", "done",
    "here", "coming", "outside", "busy", "free", "ready", "wait", "call",
    "ping", "yo", "sup", "bye", "morning", "evening", "goodnight", "please",
    "now", "soon", "later", "reached", "arrived", "home",
}

_VERBATIM_PREFIX_OPT = r"(?:(?:exact|verbatim|word[\s-]+for[\s-]+word)\s+)?"
_TONE_ADJ_OPT = r"(?:(?:quick|short|urgent)\s+)*"

VERBATIM_WHATSAPP_RE = re.compile(
    r"\b(?:exact|verbatim|word[\s-]+for[\s-]+word)\b",
    re.IGNORECASE,
)

_TRAILING_VERBATIM_MOD_RE = re.compile(
    r"(?:,\s*|\s+)(?:verbatim|word[\s-]+for[\s-]+word)[.!?\s]*$",
    re.IGNORECASE,
)

_SEND_DROP_HEADER = (
    r"^(?:send|drop|shoot)\s+(?:an?\s+)?" + _VERBATIM_PREFIX_OPT + _TONE_ADJ_OPT
    + r"(?:whatsapp\s+)?(?:text\s+message|message|msg|text)\s+to\s+(?:my\s+)?"
)

WHATSAPP_REGEX_PATTERNS = [
    re.compile(
        _SEND_DROP_HEADER + r"(.+?)(?:\s*,\s*|\s+)"
        + _VERBATIM_PREFIX_OPT + _ON_WHATSAPP_CLAUSE_OPT + _WHATSAPP_CONNECTOR_PAT + r"\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        _SEND_DROP_HEADER + r"([^:,]+?)\s*[:,]\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        _SEND_DROP_HEADER + r"(.+?)(?:\s*,\s*|\s+)(?:on|via|over|in)\s+(?:whatsapp|whats\s+app)\s*[:,]?\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:whatsapp|whats\s+app)\s+(?:to\s+)?(?:my\s+)?(.+?)(?:\s*,\s*|\s+)"
        + _VERBATIM_PREFIX_OPT + _WHATSAPP_CONNECTOR_PAT + r"\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:text|message|msg|ping)\s+(?:my\s+)?(.+?)(?:\s*,\s*|\s+)"
        + _VERBATIM_PREFIX_OPT + _ON_WHATSAPP_CLAUSE_OPT
        + _WHATSAPP_CONNECTOR_PAT
        + r"\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:text|message|msg|ping)\s+(?:my\s+)?(.+?)(?:\s*,\s*|\s+)(?:on|via|over|in)\s+(?:whatsapp|whats\s+app)\s*[:,]?\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:tell|ask|remind|inform)\s+(?:my\s+)?(.+?)(?:\s*,\s*|\s+)"
        + _VERBATIM_PREFIX_OPT + _ON_WHATSAPP_CLAUSE_OPT
        + r"(?:(?:that|to|about)\s+|(?=(?:if|whether)\b))(.+)$",
        re.IGNORECASE,
    ),
]

WHATSAPP_NO_DELIM_PREFIX_PATTERNS = [
    re.compile(_SEND_DROP_HEADER + r"(.+)$", re.IGNORECASE),
    re.compile(r"^(?:whatsapp|whats\s+app)\s+(?:to\s+)?(?:my\s+)?(.+)$", re.IGNORECASE),
    re.compile(r"^(?:text|message|msg|ping)\s+(?:my\s+)?(.+)$", re.IGNORECASE),
    re.compile(r"^(?:tell|ask|remind|inform)\s+(?:my\s+)?(.+)$", re.IGNORECASE),
]

WHATSAPP_LLM_HINT_RE = re.compile(
    r"\b(?:whatsapp|whats\s+app|text|message|msg|ping|let\s+(?:my\s+)?[a-z]+\s+know|"
    r"drop\s+(?:my\s+)?[a-z]+\s+a\s+(?:line|note|message)|shoot\s+(?:my\s+)?[a-z]+\s+a)\b",
    re.IGNORECASE,
)

WHATSAPP_NON_HINT_RE = re.compile(
    r"\b(?:e-?mail|text\s+file|error\s+message|voice\s+message|text\s+editor|subtitles)\b",
    re.IGNORECASE,
)

_CALL_FORBIDDEN_FIRST_WORDS = {
    "it", "this", "that", "these", "those", "me", "us", "yourself", "myself",
    "himself", "herself", "themselves", "someone", "somebody", "anyone", "anybody",
    "everyone", "everybody", "nobody", "something", "anything", "nothing", "everything",
    "a", "an", "what", "when", "where", "which", "who", "how", "why", "whether", "if",
    "off", "out", "for", "of", "back", "in", "into", "on", "onto", "upon", "to",
    "by", "over", "down", "away", "around", "about", "after", "with", "without", "up",
    "center", "centre", "log", "logs", "history", "function", "method", "api", "endpoint",
    "shots", "bluff", "question", "order", "attention", "action", "duty", "service",
    "support", "waiting", "forwarding", "recording", "quality", "volume", "settings",
}

_CALL_IDIOM_RE = re.compile(
    r"^(?:call\s+it\b|call\s+the\s+(?:shots|bluff|kettle|question|roll|police|day)\b|"
    r"call\s+(?:a|an)\s+(?:day|meeting|truce|halt|strike|function|method|api|taxi|cab)\b|"
    r"call\s+(?:off|out|for|of|in|back|upon|into|to)\b)",
    re.IGNORECASE,
)

WHATSAPP_CALL_REGEX_PATTERNS = [
    re.compile(
        r"^(?:make|place|start|do)\s+(?:a\s+)?(?:whatsapp|whats\s+app)\s+(?:(?:voice|audio)\s+)?call\s+(?:to|with)\s+(?:my\s+)?(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:whatsapp|whats\s+app)\s+(?:(?:voice|audio)\s+)?call\s+(?:to\s+)?(?:my\s+)?(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:voice|audio)\s+)?call\s+(?:my\s+)?(.+?)\s+(?:on|via|using|over)\s+(?:whatsapp|whats\s+app)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:voice|audio)\s+)?call\s+(?:my\s+)?(.+)$",
        re.IGNORECASE,
    ),
]

ACCESSIBILITY_ERROR_RE = re.compile(
    r"(?:-1719|-25211|not\s+allowed\s+assistive\s+access)",
    re.IGNORECASE,
)

_WHATSAPP_SEND_SWIFT_SRC = PROJECT_ROOT / "scripts" / "whatsapp_send_macos.swift"
_WHATSAPP_SEND_HELPER_BIN = Path.home() / "Library" / "Caches" / "JARVIS" / "jarvis_wa_send"


def ensure_macos_whatsapp_send_helper() -> Path | None:
    """Compile scripts/whatsapp_send_macos.swift once to ~/Library/Caches/JARVIS/jarvis_wa_send (<0.15s send)."""
    if not platform_bridge.is_macos() or not _WHATSAPP_SEND_SWIFT_SRC.is_file():
        return None
    swiftc = Path("/usr/bin/swiftc")
    if not swiftc.is_file():
        return None
    try:
        if (
            _WHATSAPP_SEND_HELPER_BIN.is_file()
            and os.access(_WHATSAPP_SEND_HELPER_BIN, os.X_OK)
            and _WHATSAPP_SEND_HELPER_BIN.stat().st_mtime >= _WHATSAPP_SEND_SWIFT_SRC.stat().st_mtime
        ):
            return _WHATSAPP_SEND_HELPER_BIN
        _WHATSAPP_SEND_HELPER_BIN.parent.mkdir(parents=True, exist_ok=True)
        tmp_bin = _WHATSAPP_SEND_HELPER_BIN.with_suffix(".tmp")
        proc = subprocess.run(
            [
                str(swiftc),
                "-O",
                "-framework",
                "Cocoa",
                "-framework",
                "ApplicationServices",
                str(_WHATSAPP_SEND_SWIFT_SRC),
                "-o",
                str(tmp_bin),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0 and tmp_bin.is_file():
            os.chmod(tmp_bin, 0o755)
            os.replace(tmp_bin, _WHATSAPP_SEND_HELPER_BIN)
            return _WHATSAPP_SEND_HELPER_BIN
    except Exception:
        pass
    return None


_ESCAPED_WA_SWIFT_SRC = str(_WHATSAPP_SEND_SWIFT_SRC).replace("\\", "\\\\").replace('"', '\\"')

WHATSAPP_SEND_APPLESCRIPT = f"""
-- Wait briefly for whatsapp://send?... to wake WhatsApp, open the target chat, and populate the draft
delay 1.2
tell application "WhatsApp" to activate
delay 0.25

-- Fast Pass 1 (<0.2s compiled native Swift ApplicationServices helper):
-- Finds exact AXIdentifier "ChatBar_SendButton" (never touches slow entire-contents AppleScript scans
-- and never opens WhatsApp's "Chat -> Send >" attachment submenu), triggers AXPress / exact-bounds click,
-- and verifies ChatBar_ComposerTextView cleared.
set helperBin to (POSIX path of (path to home folder)) & "Library/Caches/JARVIS/jarvis_wa_send"
set swiftSrc to "{_ESCAPED_WA_SWIFT_SRC}"
set sentOK to false
try
  set shCmd to "if [ -x " & quoted form of helperBin & " ]; then " & quoted form of helperBin & "; elif [ -f " & quoted form of swiftSrc & " ] && [ -x /usr/bin/swift ]; then /usr/bin/swift " & quoted form of swiftSrc & "; else echo NO_HELPER; fi"
  set outText to do shell script shCmd
  if outText starts with "SENT:" then
    set sentOK to true
  end if
on error errMsg number errNum
  if errMsg contains "NOT_TRUSTED" or errNum is -1719 or errNum is -25211 or errNum is -1002 or errMsg contains "assistive" or errMsg contains "not allowed" then
    error "osascript is not allowed assistive access." number -1719
  end if
end try

-- Pass 2 (instant Return fallback if native helper was unavailable)
if not sentOK then
  tell application "WhatsApp" to activate
  delay 0.35
  tell application "System Events"
    if exists process "WhatsApp" then
      set frontmost of process "WhatsApp" to true
    end if
  end tell
  delay 0.2
  tell application "System Events" to key code 36
end if
""".strip()

WHATSAPP_CALL_APPLESCRIPT = """
on isVoiceCallButton(elem)
  tell application "System Events"
    set btnName to ""
    set btnDesc to ""
    set btnTitle to ""
    set btnHelp to ""
    try
      set v to name of elem
      if v is not missing value then set btnName to (v as text)
    end try
    try
      set v to description of elem
      if v is not missing value then set btnDesc to (v as text)
    end try
    try
      set v to title of elem
      if v is not missing value then set btnTitle to (v as text)
    end try
    try
      set v to help of elem
      if v is not missing value then set btnHelp to (v as text)
    end try
  end tell
  set combined to btnName & " " & btnDesc & " " & btnTitle & " " & btnHelp
  ignoring case
    if (combined contains "voice call") or (combined contains "audio call") then return true
  end ignoring
  return false
end isVoiceCallButton

on clickVoiceCallInOpenMenu(mbi)
  tell application "System Events"
    repeat with mi in (every menu item of menu 1 of mbi)
      set itemName to ""
      set isEnabled to false
      try
        set v to name of mi
        if v is not missing value then set itemName to (v as text)
      end try
      try
        set isEnabled to (enabled of mi)
      end try
      if isEnabled then
        ignoring case
          if (itemName contains "voice call") or (itemName contains "audio call") then
            click mi
            return true
          end if
        end ignoring
      end if
    end repeat
  end tell
  return false
end clickVoiceCallInOpenMenu

delay 1.2
tell application "WhatsApp" to activate
delay 0.5
tell application "System Events"
  tell process "WhatsApp"
    set frontmost to true

    -- Pass 1: ALWAYS open the "‎Chat" (or "‎Call") menu bar item FIRST (using `contains` to handle
    -- WhatsApp Catalyst's invisible U+200E prefix). Catalyst menu items report size {0, 0} and
    -- silently no-op on click until their parent menu bar item is opened first.
    try
      set targetMenus to {}
      repeat with mbi in (every menu bar item of menu bar 1)
        set mbiName to ""
        try
          set v to name of mbi
          if v is not missing value then set mbiName to (v as text)
        end try
        ignoring case
          if (mbiName contains "chat") or (mbiName contains "call") then
            set end of targetMenus to mbi
          end if
        end ignoring
      end repeat

      repeat with mbi in targetMenus
        click mbi
        delay 0.25
        if my clickVoiceCallInOpenMenu(mbi) then return "OK:MENU"
        key code 53
        delay 0.1
      end repeat
    on error errMsg number errNum
      if errNum is -1719 or errNum is -25211 or errMsg contains "not allowed assistive access" then
        error errMsg number errNum
      end if
    end try

    -- Pass 2: Fallback recursive scan of window 1 buttons using AXPress (with click fallback)
    if (count of windows) is 0 then
      error "No WhatsApp window is open." number -1728
    end if
    set allElems to entire contents of window 1
    repeat with elem in allElems
      set isBtn to false
      try
        set elemRole to (role of elem as text)
        if elemRole is "AXButton" or elemRole is "AXMenuButton" or elemRole is "AXPopUpButton" then
          set isBtn to true
        end if
      end try
      if isBtn then
        if my isVoiceCallButton(elem) then
          try
            perform action "AXPress" of elem
          on error
            click elem
          end try
          return "OK:WINDOW"
        end if
      end if
    end repeat

    error "Voice call button not found in WhatsApp window." number -1728
  end tell
end tell
""".strip()


def extract_whatsapp_call_intent_regex(question: str) -> str | None:
    cleaned = _strip_polite_prefix(question).rstrip("?.! ")
    if not cleaned:
        return None
    if _CALL_IDIOM_RE.match(cleaned):
        return None
    if re.search(r"\b(?:video\s+call|saying|message|email|e-mail)\b", cleaned, flags=re.IGNORECASE):
        return None

    for pattern in WHATSAPP_CALL_REGEX_PATTERNS:
        m = pattern.match(cleaned)
        if not m:
            continue
        raw_recipient = m.group(1).strip(" \t.,;:!?\"'")
        raw_recipient = re.sub(
            r"\s+(?:on|via|using|over)\s+(?:whatsapp|whats\s+app)$",
            "",
            raw_recipient,
            flags=re.IGNORECASE,
        ).strip(" \t.,;:!?\"'")
        norm = normalize_contact_key(raw_recipient)
        if not norm:
            continue
        words = norm.split()
        if len(words) > 5:
            continue
        if norm in _NON_RECIPIENTS or norm in _CALL_FORBIDDEN_FIRST_WORDS:
            continue
        if words[0] in _CALL_FORBIDDEN_FIRST_WORDS:
            continue
        return raw_recipient
    return None


def _norm_contact_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def _contact_tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _norm_contact_text(text))


def load_contacts() -> dict[str, dict[str, str]]:
    if not CONTACTS_PATH.exists():
        return {}
    try:
        data = json.loads(CONTACTS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_aliases() -> dict[str, str]:
    if not ALIASES_PATH.exists():
        return {}
    try:
        data = json.loads(ALIASES_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return {
            _norm_contact_text(k): str(v).strip()
            for k, v in data.items()
            if str(k).strip() and str(v).strip()
        }
    except Exception:
        return {}


def normalize_contact_key(recipient: str) -> str:
    cleaned = re.sub(r"^\s*(?:my|the)\s+", "", str(recipient or "").strip(), flags=re.IGNORECASE)
    cleaned = cleaned.strip(" \t\r\n.,;:!?\"'")
    return _norm_contact_text(cleaned)


def _valid_contact_record(key: str, val: Any) -> dict[str, str] | None:
    if not isinstance(val, dict):
        return None
    digits = re.sub(r"\D", "", str(val.get("phone", "")))
    if len(digits) < 7:
        return None
    name = str(val.get("name") or key.title()).strip()
    email_raw = str(val.get("email") or "").strip()
    if email_raw.lower().startswith("mailto:"):
        email_raw = email_raw[7:].strip()
    rec: dict[str, str] = {"key": key, "name": name, "phone": digits}
    if email_raw:
        rec["email"] = email_raw
    return rec


def _dedupe_contacts(items: list[dict[str, str]]) -> list[dict[str, str]]:
    """Deduplicate contacts by normalized (phone, email), keeping the richest display name."""
    ordered = sorted(
        items,
        key=lambda c: (-len(str(c.get("name") or "").strip()), _norm_contact_text(c.get("name", ""))),
    )
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []
    for item in ordered:
        phone_sig = re.sub(r"\D", "", str(item.get("phone") or ""))
        email_sig = _norm_contact_text(item.get("email", ""))
        sig = (phone_sig, email_sig)
        if sig in seen:
            continue
        seen.add(sig)
        out.append(item)
    return sorted(out, key=lambda c: _norm_contact_text(c.get("name", "")))


def _rank_contact_matches(
    query: str,
    records: list[dict[str, str]],
    *,
    match_email: bool = False,
    allow_substring: bool = True,
    max_tier: int = 4,
) -> list[dict[str, str]]:
    """
    Match query against contact records in 4 ranked case-insensitive tiers:
      Tier 1 (Exact full name / key): norm_name == q (or norm_key == q, or email == q if match_email)
      Tier 2 (Word-prefix match): name_tokens[:len(q_tokens)] == q_tokens
      Tier 3 (All query words present as whole words): every token in q_tokens is in name_tokens
      Tier 4 (Substring fallback): q in norm_name only when Tiers 1-3 return 0 matches
    Deduplicates results by normalized (phone, email).
    """
    q = normalize_contact_key(query)
    if not q:
        return []
    q_tokens = _contact_tokens(q)

    tier1: list[dict[str, str]] = []
    tier2: list[dict[str, str]] = []
    tier3: list[dict[str, str]] = []
    tier4: list[dict[str, str]] = []

    for rec in records:
        norm_name = _norm_contact_text(rec.get("name", ""))
        norm_key = _norm_contact_text(rec.get("key", ""))
        norm_email = _norm_contact_text(rec.get("email", ""))

        # Tier 1: Exact full name (or exact contacts.json key / email)
        if norm_name == q or (norm_key and norm_key == q) or (match_email and norm_email and norm_email == q):
            tier1.append(rec)
            continue

        if max_tier < 2:
            continue

        name_tokens = _contact_tokens(norm_name)
        key_tokens = _contact_tokens(norm_key)

        # Tier 2: Word-prefix match
        if q_tokens and (
            name_tokens[: len(q_tokens)] == q_tokens
            or (key_tokens and key_tokens[: len(q_tokens)] == q_tokens)
        ):
            tier2.append(rec)
            continue

        if max_tier < 3:
            continue

        # Tier 3: All query words present as whole words
        if q_tokens:
            name_token_set = set(name_tokens)
            key_token_set = set(key_tokens)
            if all(t in name_token_set for t in q_tokens) or (
                key_tokens and all(t in key_token_set for t in q_tokens)
            ):
                tier3.append(rec)
                continue

        if max_tier < 4 or not allow_substring:
            continue

        # Tier 4: Substring fallback
        if q in norm_name or (norm_key and q in norm_key):
            tier4.append(rec)

    for tier in (tier1, tier2, tier3, tier4):
        if tier:
            return _dedupe_contacts(tier)
    return []


def _match_in_contacts(
    query: str,
    contacts: dict[str, dict[str, str]],
    *,
    max_tier: int = 4,
) -> list[dict[str, str]]:
    records = [
        rec
        for key, val in contacts.items()
        for rec in [_valid_contact_record(key, val)]
        if rec is not None
    ]
    return _rank_contact_matches(query, records, match_email=False, allow_substring=(max_tier >= 4), max_tier=max_tier)


_RELATIONSHIP_DESCRIPTOR_PREFIX_RE = re.compile(
    r"^(?:best\s+friend|close\s+friend|friend|roommate|flatmate|housemate|classmate|batchmate|"
    r"colleague|coworker|co-worker|teammate|partner|manager|boss|supervisor|mentor|advisor|"
    r"brother|sister|cousin|uncle|aunt|auntie|nephew|niece|wife|husband|girlfriend|boyfriend|"
    r"fiance|fiancee|buddy|pal|mate|neighbor|neighbour|doctor|prof|professor|teacher)\s+(.+)$",
    re.IGNORECASE,
)


def _strip_relationship_descriptor(norm_recipient: str) -> str | None:
    m = _RELATIONSHIP_DESCRIPTOR_PREFIX_RE.match(norm_recipient)
    if not m:
        return None
    stripped = normalize_contact_key(m.group(1))
    return stripped if stripped and stripped != norm_recipient else None


def resolve_contact_matches(recipient: str, *, max_tier: int = 4) -> list[dict[str, str]]:
    """
    Resolve a recipient query in priority order:
      1. aliases.json case-insensitive nickname mapping -> ranked contact lookup
      2. Ranked 4-tier case-insensitive lookup in contacts.json (exact -> word-prefix -> all-words -> substring)
      3. If 0 matches and query starts with a relationship descriptor (e.g. 'friend aayu'), retry without it
    """
    norm = normalize_contact_key(recipient)
    if not norm:
        return []

    contacts = load_contacts()
    aliases = load_aliases()

    def _lookup(q: str) -> list[dict[str, str]]:
        if q in aliases:
            alias_matches = _match_in_contacts(aliases[q], contacts, max_tier=max_tier)
            if alias_matches:
                return alias_matches
        return _match_in_contacts(q, contacts, max_tier=max_tier)

    hits = _lookup(norm)
    if hits:
        return hits

    stripped = _strip_relationship_descriptor(norm)
    if stripped:
        return _lookup(stripped)
    return []


def lookup_contact(recipient: str) -> dict[str, str] | None:
    """Return the contact dict only when there is a single unambiguous match."""
    matches = resolve_contact_matches(recipient)
    return matches[0] if len(matches) == 1 else None


def _format_name_list(names: list[str]) -> str:
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} or {names[1]}"
    return ", ".join(names[:-1]) + f", or {names[-1]}"


_ORDINAL_MAP = {
    "1": 0, "first": 0, "one": 0,
    "2": 1, "second": 1, "two": 1,
    "3": 2, "third": 2, "three": 2,
    "4": 3, "fourth": 3, "four": 3,
    "5": 4, "fifth": 4, "five": 4,
}


def resolve_disambiguation_reply(
    reply: str,
    options: list[dict[str, str]],
) -> tuple[str, dict[str, str] | list[dict[str, str]] | None]:
    """
    Match a user's follow-up reply against PENDING_DISAMBIGUATION options.
    Returns:
      - ("resolved", contact_dict) if uniquely matched
      - ("ambiguous", subset_list) if 2+ options still match
      - ("unrelated", None) if the user clearly moved on to a different question
      - ("invalid", None) if it looks like an unrecognized pick
    """
    raw = str(reply or "").strip()
    if not raw:
        return "invalid", None

    # Strip polite lead-ins like "I meant ...", "call ...", "delete the ... one", "option 2", "number 2"
    cleaned = raw
    for _ in range(2):
        cleaned = re.sub(
            r"^\s*(?:hey\s+jarvis|jarvis|i\s+meant|i\s+mean|send\s+(?:it\s+)?to|message|text|e-?mail|call|delete|remove|choose|pick|select|the|option|number|#)\b[\s,:#]*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
    cleaned = re.sub(r"\b(?:one|please)\s*[.!?]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.strip(" \t\r\n.,;:!?\"'")
    norm = _norm_contact_text(cleaned)

    # 1. Numeric / ordinal selection ("1", "2", "first", "second", "the second one")
    if norm in _ORDINAL_MAP:
        idx = _ORDINAL_MAP[norm]
        if 0 <= idx < len(options):
            return "resolved", options[idx]
        return "invalid", None
    ord_match = re.fullmatch(r"(?:option|number|#)?\s*([1-9])", norm)
    if ord_match:
        idx = int(ord_match.group(1)) - 1
        if 0 <= idx < len(options):
            return "resolved", options[idx]
        return "invalid", None

    # 2. Ranked case-insensitive matching against options:
    #    Tier 1: Exact full name / key
    #    Tier 2: Word-prefix match (e.g. "aarush mehta" -> "Aarush Mehta Scaler")
    #    Tier 3: All query words present as whole words (e.g. "mehta", "aarush scaler")
    #    Tier 4: Substring fallback
    if norm:
        q_tokens = _contact_tokens(norm)
        tier1: list[dict[str, str]] = []
        tier2: list[dict[str, str]] = []
        tier3: list[dict[str, str]] = []
        tier4: list[dict[str, str]] = []

        for opt in options:
            opt_name = _norm_contact_text(opt.get("name", ""))
            opt_key = _norm_contact_text(opt.get("key", ""))
            if opt_name == norm or (opt_key and opt_key == norm):
                tier1.append(opt)
                continue
            name_tokens = _contact_tokens(opt_name)
            key_tokens = _contact_tokens(opt_key)
            if q_tokens and (
                name_tokens[: len(q_tokens)] == q_tokens
                or (key_tokens and key_tokens[: len(q_tokens)] == q_tokens)
            ):
                tier2.append(opt)
                continue
            if q_tokens:
                name_set = set(name_tokens)
                key_set = set(key_tokens)
                if all(t in name_set for t in q_tokens) or (key_tokens and all(t in key_set for t in q_tokens)):
                    tier3.append(opt)
                    continue
            if norm in opt_name or (opt_key and norm in opt_key):
                tier4.append(opt)

        for tier in (tier1, tier2, tier3, tier4):
            if len(tier) == 1:
                return "resolved", tier[0]
            if len(tier) >= 2:
                return "ambiguous", tier

        # Fallback for reminder disambiguation: match against name + due_display (e.g. "Friday", "6:00 PM")
        word_pat = re.compile(r"\b" + re.escape(norm) + r"\b", re.IGNORECASE)
        due_hits = [
            o for o in options
            if o.get("due_display") and (word_pat.search(f'{o["name"]} {o["due_display"]}') or norm in str(o["due_display"]).lower())
        ]
        if len(due_hits) == 1:
            return "resolved", due_hits[0]
        if len(due_hits) >= 2:
            return "ambiguous", due_hits

    # 4. If the user clearly asked an unrelated question, release disambiguation
    if (
        "?" in raw
        or META_IDENTITY_RE.search(raw)
        or evaluate_math_question(raw) is not None
        or extract_whatsapp_intent_regex(raw) is not None
        or extract_whatsapp_call_intent_regex(raw) is not None
        or extract_delete_reminder_intent_regex(raw) is not None
        or extract_reminder_intent_regex(raw) is not None
        or extract_email_intent_regex(raw) is not None
        or extract_calendar_intent_regex(raw) is not None
        or len(raw.split()) >= 5
    ):
        return "unrelated", None

    return "invalid", None


def _clean_message_body(text: str) -> str:
    cleaned = str(text or "").strip()
    if len(cleaned) >= 2 and ((cleaned[0] == '"' and cleaned[-1] == '"') or (cleaned[0] == "'" and cleaned[-1] == "'")):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def _clean_whatsapp_recipient(recipient: str) -> str:
    cleaned = str(recipient or "").strip(" \t.,;:!?\"'")
    cleaned = _TRAILING_ON_WHATSAPP_RE.sub("", cleaned).strip(" \t.,;:!?\"'")
    return cleaned


def _strip_leading_whatsapp_bridge(text: str) -> str:
    cleaned = _clean_message_body(text)
    for _ in range(2):
        updated = _LEADING_WHATSAPP_BRIDGE_RE.sub("", cleaned, count=1).strip()
        updated = _clean_message_body(updated) if updated else cleaned
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def resolve_whatsapp_recipient_with_fallback(
    recipient_raw: str,
    msg_text: str,
) -> tuple[list[dict[str, str]], str, str]:
    """
    Resolve a WhatsApp recipient against contacts/aliases.
    If a 2+ word recipient returns 0 matches and contains a known connector/preposition token
    (telling, saying, asking, reminding, that, to, about, if, whether, on, via, ...),
    safely split at the first such token: match the left side as <recipient> and prepend
    the trimmed right-side phrase (stripped of pure leading glue) onto <message>.
    Never trims ordinary unrecognized surnames (e.g. 'Aarush UnknownSurname').
    """
    cleaned_recipient = _clean_whatsapp_recipient(recipient_raw)
    matches = resolve_contact_matches(cleaned_recipient)
    if matches:
        return matches, cleaned_recipient, msg_text

    spans = [
        (m.start(), m.end(), m.group(0).strip(" \t.,;:!?\"'").lower())
        for m in re.finditer(r"\S+", cleaned_recipient)
    ]
    if len(spans) >= 2:
        for idx in range(1, len(spans)):
            if spans[idx][2] in _WHATSAPP_RECIPIENT_TRIM_CONNECTORS:
                left_raw = _clean_whatsapp_recipient(cleaned_recipient[: spans[idx][0]])
                right_raw = cleaned_recipient[spans[idx][0] :].strip(" \t.,;:!?\"'")
                left_norm = normalize_contact_key(left_raw)
                if not left_norm or left_norm in _NON_RECIPIENTS:
                    break
                left_matches = resolve_contact_matches(left_raw)
                if left_matches:
                    combined = f"{right_raw} {msg_text}".strip() if msg_text else right_raw
                    combined = _strip_leading_whatsapp_bridge(combined)
                    # Strip leading bare "that " if the connector itself was "that"
                    if right_raw.lower() == "that":
                        combined = msg_text
                    elif combined.lower().startswith("that "):
                        combined = combined[5:].strip()
                    return left_matches, left_raw, combined or msg_text
                break

    return [], cleaned_recipient, msg_text


def _split_recipient_and_message_no_delim(rest: str) -> tuple[str, str] | None:
    """
    Split '<recipient> <message>' when there is no explicit delimiter.
    1. First checks for conversational connector bridges ('telling that', 'asking if', 'reminding to', etc.).
    2. Otherwise checks longest multi-word prefix (4 down to 2 words) against known contacts (Tier 1-2 only)
       so multi-word names like 'text Aarush Mehta I am outside' stay intact.
    3. Preserves unrecognized two-word Proper Names ('Aarush UnknownSurname') instead of splitting off surnames.
    4. Falls back to 1-word recipient + message.
    """
    raw = str(rest or "").strip()
    if not raw:
        return None

    # 0. Explicit conversational connector delimiter anywhere inside rest
    conn_m = _WHATSAPP_CONNECTOR_SPLIT_RE.search(raw)
    if conn_m:
        raw_recipient = _clean_whatsapp_recipient(raw[: conn_m.start()])
        raw_text = _strip_leading_whatsapp_bridge(raw[conn_m.end() :])
        norm = normalize_contact_key(raw_recipient)
        if norm and norm not in _NON_RECIPIENTS and norm.split()[0] not in _NON_RECIPIENTS and len(norm.split()) <= 5 and raw_text:
            return raw_recipient, raw_text

    spans = [(m.start(), m.end()) for m in re.finditer(r"\S+", raw)]
    if len(spans) < 2:
        return None

    word0 = raw[spans[0][0] : spans[0][1]].strip(" \t.,;:!?\"'")
    first_word = word0.lower()
    if not first_word or first_word in _NON_RECIPIENTS:
        return None

    # 1. Try matching multi-word contact prefixes (longest first, Tiers 1-2 only)
    max_words = min(4, len(spans) - 1)
    if max_words >= 2:
        for n_words in range(max_words, 1, -1):
            cand_raw = _clean_whatsapp_recipient(raw[: spans[n_words - 1][1]])
            cand_msg = _strip_leading_whatsapp_bridge(raw[spans[n_words][0] :].lstrip(" \t,:"))
            cand_norm = normalize_contact_key(cand_raw)
            if not cand_norm or cand_norm in _NON_RECIPIENTS or not cand_msg:
                continue
            if resolve_contact_matches(cand_raw, max_tier=2):
                return cand_raw, cand_msg

    # Guard against bare "message Aarush UnknownSurname" (two capitalized name words with no message)
    # or "message Aarush UnknownSurname hello" (preserve full unrecognized surname for clean not-found)
    word1 = raw[spans[1][0] : spans[1][1]].strip(" \t.,;:!?\"'")
    word1_low = word1.lower()
    if (
        word0 and word1
        and word0[0].isupper() and word1[0].isupper()
        and word1_low not in _SHORT_ONE_WORD_MESSAGES
        and word1_low not in _NON_PERSON_CAPS
        and word1_low not in _COMMON_SENTENCE_STARTERS
        and word1_low not in _WHATSAPP_RECIPIENT_TRIM_CONNECTORS
    ):
        if len(spans) == 2:
            return None
        two_word_recip = _clean_whatsapp_recipient(raw[: spans[1][1]])
        rest_msg = _strip_leading_whatsapp_bridge(raw[spans[2][0] :].lstrip(" \t,:"))
        if two_word_recip and rest_msg:
            return two_word_recip, rest_msg

    # 2. Fallback: first word is the recipient, remainder is the message
    raw_recipient = _clean_whatsapp_recipient(raw[: spans[0][1]])
    raw_text = _strip_leading_whatsapp_bridge(raw[spans[1][0] :].lstrip(" \t,:"))
    norm = normalize_contact_key(raw_recipient)
    if not norm or norm in _NON_RECIPIENTS or not raw_text:
        return None
    return raw_recipient, raw_text


def extract_whatsapp_intent_regex(question: str) -> tuple[str, str] | None:
    cleaned = str(question or "").strip()
    cleaned = re.sub(
        r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you|would\s+you)\b[\s,:]*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"^\s*(?:please|can\s+you|could\s+you|would\s+you)\b[\s,:]*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    if not cleaned or WHATSAPP_NON_HINT_RE.search(cleaned):
        return None

    # 1. Explicit-delimiter patterns (capture multi-word recipients directly via (.+?))
    for pattern in WHATSAPP_REGEX_PATTERNS:
        m = pattern.match(cleaned)
        if not m:
            continue
        raw_recipient = _clean_whatsapp_recipient(m.group(1))
        raw_text = _strip_leading_whatsapp_bridge(m.group(2))
        norm = normalize_contact_key(raw_recipient)
        if not norm or norm in _NON_RECIPIENTS or not raw_text:
            continue
        if norm.split()[0] in _NON_RECIPIENTS:
            continue
        if len(norm.split()) > 5:
            continue
        return raw_recipient, raw_text

    # 2. No-delimiter casual patterns ("send a message to <recipient> <msg>", "text <recipient> <msg>", etc.)
    for pattern in WHATSAPP_NO_DELIM_PREFIX_PATTERNS:
        m = pattern.match(cleaned)
        if not m:
            continue
        split_hit = _split_recipient_and_message_no_delim(m.group(1))
        if split_hit is not None:
            return split_hit
    return None


def extract_whatsapp_intent_llm(
    question: str,
    brain_entry: dict[str, Any],
    contacts: dict[str, dict[str, str]],
) -> tuple[str, str] | None:
    """Fallback JSON extractor for natural phrasings that don't match deterministic regexes."""
    if not WHATSAPP_LLM_HINT_RE.search(question) or WHATSAPP_NON_HINT_RE.search(question):
        return None
    contact_names = ", ".join(sorted(contacts.keys())) or "(none)"
    extractor_system = (
        "You extract WhatsApp/text messaging intents as strict JSON.\n"
        f"Known contact keys: {contact_names}.\n"
        "If the user is asking to send a WhatsApp or text message to a person, respond ONLY with JSON:\n"
        '{"is_whatsapp": true, "recipient": "<person>", "text": "<exact message to send>"}\n'
        'Otherwise respond ONLY with: {"is_whatsapp": false}'
    )
    def _validate_wa_json(parsed: dict[str, Any]) -> tuple[bool, Any]:
        if "is_whatsapp" not in parsed or not isinstance(parsed.get("is_whatsapp"), bool):
            return False, "Missing boolean field 'is_whatsapp'."
        if not parsed.get("is_whatsapp"):
            return True, None
        recipient = str(parsed.get("recipient") or "").strip()
        text = _clean_message_body(str(parsed.get("text") or ""))
        norm = normalize_contact_key(recipient)
        if not norm or norm in _NON_RECIPIENTS:
            return False, "Field 'recipient' must be a valid non-empty contact name."
        if not text:
            return False, "Field 'text' must be a non-empty message string."
        return True, (recipient, text)

    return call_brain_structured_json(
        brain_entry,
        extractor_system,
        question,
        _validate_wa_json,
        max_retries=2,
    )


def is_verbatim_whatsapp_request(question: str) -> bool:
    """Return True if the user explicitly requested exact / verbatim / word-for-word messaging."""
    return bool(VERBATIM_WHATSAPP_RE.search(str(question or "")))


WHATSAPP_REPHRASE_TIMEOUT_S = 5

_REPHRASE_PREAMBLE_RE = re.compile(
    r"^(?:(?:sure[!,.]?\s*)?(?:here(?:'s| is)\s+(?:the\s+|a\s+|your\s+)?"
    r"(?:rewritten\s+|rephrased\s+|polished\s+|revised\s+|updated\s+)?"
    r"(?:whatsapp\s+)?(?:message|text|draft|version)(?:\s+to\s+[^:\n]+)?|"
    r"(?:rewritten|rephrased|final|whatsapp)\s+(?:message|text)|message|draft)\s*[:\-–—]\s*)+",
    re.IGNORECASE,
)


def _basic_format_whatsapp_fallback(raw_message: str) -> str:
    """Apply minimal capitalization, question phrasing, and punctuation when Ollama is unavailable."""
    cleaned = re.sub(r"\s+", " ", str(raw_message or "").strip())
    if not cleaned:
        return ""
    m_q = re.match(
        r"^(?:if|whether)\s+you\s+(are|can|could|will|would|have|were)\s+(.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m_q:
        verb = m_q.group(1).lower()
        rest_q = m_q.group(2).rstrip(".!? ")
        if verb == "have":
            cleaned = f"Do you have {rest_q}?"
        else:
            cleaned = f"{verb.capitalize()} you {rest_q}?"
        return cleaned
    if cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    if cleaned[-1] not in ".!?":
        cleaned += "."
    return cleaned


def _clean_rephrased_whatsapp_output(model_output: str, raw_message: str) -> str | None:
    """Strip accidental quotes, markdown, and 'Here is...' chatter; validate length."""
    text = str(model_output or "").strip()
    if not text:
        return None
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text).strip()

    def _unquote(s: str) -> str:
        s = s.strip()
        for open_q, close_q in (('"', '"'), ("'", "'"), ("\u201c", "\u201d"), ("\u2018", "\u2019")):
            if len(s) >= 2 and s.startswith(open_q) and s.endswith(close_q):
                s = s[1:-1].strip()
        return s

    text = _unquote(text)
    for _ in range(2):
        updated = _REPHRASE_PREAMBLE_RE.sub("", text).strip()
        updated = _unquote(updated)
        if updated == text:
            break
        text = updated

    if "\n\n" in text:
        first_para = text.split("\n\n", 1)[0].strip()
        if first_para:
            text = _unquote(first_para)

    text = re.sub(r"\s+", " ", text).strip()
    text = _unquote(text)
    if not text:
        return None

    max_allowed = max(280, len(raw_message) * 3 + 80)
    if len(text) > max_allowed:
        return None
    return text


_OLLAMA_TAGS_LOCK = threading.Lock()
_OLLAMA_TAGS_CACHE: dict[str, tuple[float, list[str]]] = {}
_OLLAMA_TAGS_TTL_S = 60.0


def _ollama_origin_from_url(base_url: str) -> str:
    parsed = urllib.parse.urlparse(str(base_url or "").strip() or "http://localhost:11434")
    scheme = parsed.scheme or "http"
    netloc = parsed.netloc or "localhost:11434"
    return f"{scheme}://{netloc}"


def fetch_installed_ollama_models(
    base_url: str = "http://localhost:11434",
    timeout: float = 1.5,
    force_refresh: bool = False,
) -> list[str]:
    """Query local Ollama /api/tags (cached for 60s) and return installed model names."""
    origin = _ollama_origin_from_url(base_url)
    now = time.time()
    if not force_refresh:
        with _OLLAMA_TAGS_LOCK:
            cached = _OLLAMA_TAGS_CACHE.get(origin)
            if cached is not None and (now - cached[0]) < _OLLAMA_TAGS_TTL_S:
                return list(cached[1])
    models: list[str] = []
    try:
        req = urllib.request.Request(f"{origin}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(data, dict) and isinstance(data.get("models"), list):
            for item in data["models"]:
                if isinstance(item, dict):
                    nm = str(item.get("name") or item.get("model") or "").strip()
                    if nm:
                        models.append(nm)
    except Exception:
        models = []
    with _OLLAMA_TAGS_LOCK:
        _OLLAMA_TAGS_CACHE[origin] = (now, list(models))
    return models


def resolve_preferred_ollama_model(
    entry: dict[str, Any],
    installed_models: list[str] | None = None,
    force_refresh: bool = False,
) -> str:
    """
    Resolve active local Ollama model cleanly from config.json:
    prefers configured preferred_models (e.g. qwen3.5:9b if installed in Ollama),
    gracefully falling back to dolphin3:8b (or entry['fallback_model'] / entry['model'])
    if the preferred model is not pulled yet.
    """
    base_url = str(entry.get("base_url") or "").strip()
    configured_model = str(entry.get("model") or "dolphin3:8b").strip() or "dolphin3:8b"
    fallback_model = str(entry.get("fallback_model") or configured_model or "dolphin3:8b").strip()
    preferred_raw = entry.get("preferred_models")
    preferred: list[str] = (
        [str(m).strip() for m in preferred_raw if str(m).strip()]
        if isinstance(preferred_raw, list)
        else []
    )
    if not preferred:
        return configured_model

    parsed = urllib.parse.urlparse(base_url)
    host = (parsed.hostname or "").lower()
    is_local_ollama = host in ("localhost", "127.0.0.1", "::1") or parsed.port == 11434
    if not is_local_ollama and installed_models is None:
        return configured_model

    avail = (
        list(installed_models)
        if installed_models is not None
        else fetch_installed_ollama_models(base_url, force_refresh=force_refresh)
    )
    if not avail:
        return fallback_model

    avail_low = {m.lower(): m for m in avail}
    for cand in preferred:
        cand_low = cand.lower()
        if cand_low in avail_low:
            return avail_low[cand_low]
        # Match tag-less base names (e.g. "qwen3.5:9b" vs "qwen3.5:9b-q4_K_M")
        for m_low, m_orig in avail_low.items():
            if m_low == cand_low or m_low.startswith(cand_low + "-") or (":" not in cand_low and m_low.split(":", 1)[0] == cand_low):
                return m_orig
    return fallback_model


def _extract_ollama_body_text(body: Any) -> tuple[str, int]:
    """Extract text content and eval_count from either Ollama /api/chat or /api/generate JSON."""
    if not isinstance(body, dict):
        return "", 0
    eval_count = 0
    try:
        eval_count = int(body.get("eval_count") or 0)
    except Exception:
        eval_count = 0
    msg_obj = body.get("message")
    if isinstance(msg_obj, dict):
        return str(msg_obj.get("content") or "").strip(), eval_count
    if "response" in body:
        return str(body.get("response") or "").strip(), eval_count
    choices = body.get("choices")
    if isinstance(choices, list) and choices:
        c0 = choices[0] if isinstance(choices[0], dict) else {}
        m0 = c0.get("message") if isinstance(c0.get("message"), dict) else {}
        usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        if not eval_count:
            try:
                eval_count = int(usage.get("completion_tokens") or 0)
            except Exception:
                eval_count = 0
        return str(m0.get("content") or "").strip(), eval_count
    return "", eval_count


def call_ollama_resilient(
    endpoint: str,
    payload: dict[str, Any],
    timeout: float = 10.0,
    strict_retry_hint: str = "Respond directly with the final answer in plain text. Never return an empty response.",
) -> tuple[str, dict[str, Any]]:
    """
    Resilient Ollama wrapper supporting /api/chat and /api/generate:
    detects empty HTTP 200 responses (empty message.content or response with eval_count > 0,
    such as thinking-token truncation) and automatically retries once with temperature=0,
    think=False, expanded token budget, and strict formatting instructions.
    """
    meta: dict[str, Any] = {"attempts": 0, "retried_empty_200": False, "eval_count": 0}
    cur_payload = json.loads(json.dumps(payload))
    cur_payload["stream"] = False

    for attempt in range(2):
        meta["attempts"] = attempt + 1
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(cur_payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            meta["error"] = str(exc)
            return "", meta

        text, eval_count = _extract_ollama_body_text(body)
        meta["eval_count"] = eval_count
        if text:
            return text, meta

        # Empty HTTP 200 (e.g., empty message.content with eval_count > 0 due to thinking tokens) -> retry once
        if attempt == 0:
            meta["retried_empty_200"] = True
            opts = dict(cur_payload.get("options") or {}) if isinstance(cur_payload.get("options"), dict) else {}
            opts["temperature"] = 0
            opts["num_predict"] = max(int(opts.get("num_predict") or 120) * 2, 240)
            cur_payload["options"] = opts
            cur_payload["think"] = False
            if isinstance(cur_payload.get("messages"), list):
                msgs = [dict(m) for m in cur_payload["messages"]]
                if msgs and msgs[0].get("role") == "system":
                    msgs[0]["content"] = f"{msgs[0].get('content', '')}\n\nSTRICT FORMAT: {strict_retry_hint}"
                else:
                    msgs.insert(0, {"role": "system", "content": strict_retry_hint})
                cur_payload["messages"] = msgs
            elif "prompt" in cur_payload:
                cur_payload["prompt"] = f"{cur_payload.get('prompt', '')}\n\nSTRICT FORMAT: {strict_retry_hint}"

    return "", meta


def call_brain_structured_json(
    brain_entry: dict[str, Any],
    system_prompt: str,
    user_text: str,
    validator: Any,
    max_retries: int = 2,
) -> Any:
    """
    Call active brain expecting a strict JSON object, validate with `validator(parsed)`
    returning `(ok: bool, result_or_error: Any)`, and perform up to `max_retries` (2)
    error-echo retries whenever JSON parsing or schema validation fails.
    """
    conversation: list[dict[str, str]] = [{"role": "user", "content": user_text}]
    attempts = 1 + max(0, int(max_retries))
    for attempt in range(attempts):
        try:
            raw = call_brain(brain_entry, system_prompt, conversation)
        except Exception:
            return None

        match = re.search(r"\{[\s\S]*\}", raw or "")
        parse_err = ""
        parsed: Any = None
        if not match:
            parse_err = "Response did not contain a JSON object enclosed in { ... }."
        else:
            try:
                parsed = json.loads(match.group(0))
            except Exception as exc:
                parse_err = f"Invalid JSON syntax: {exc}"

        if not parse_err:
            if not isinstance(parsed, dict):
                parse_err = "Top-level JSON value must be an object."
            else:
                ok, result_or_err = validator(parsed)
                if ok:
                    return result_or_err
                parse_err = str(result_or_err or "JSON failed schema validation.")

        if attempt + 1 >= attempts:
            return None
        conversation.append({"role": "assistant", "content": (raw or "(empty)")[:400]})
        conversation.append(
            {
                "role": "user",
                "content": (
                    f"Schema validation error: {parse_err}\n"
                    "Fix this error and respond ONLY with a single valid JSON object matching the exact schema."
                ),
            }
        )
    return None


def _resolve_ollama_endpoint_and_model(
    brain_entry: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Resolve local Ollama /api/chat URL and model name from active brain / config.json."""
    default_url = "http://localhost:11434/api/chat"
    default_model = "dolphin3:8b"

    candidates: list[dict[str, Any]] = []
    if isinstance(brain_entry, dict):
        candidates.append(brain_entry)
    try:
        with STATE.lock:
            cfg = STATE.config if isinstance(STATE.config, dict) else {}
            cur = STATE.current_brain
        if not cfg:
            cfg = load_config()
        brains = cfg.get("brains") if isinstance(cfg, dict) else {}
        if isinstance(brains, dict):
            if cur and isinstance(brains.get(cur), dict):
                candidates.append(brains[cur])
            boot = cfg.get("boot_brain")
            if boot and isinstance(brains.get(boot), dict):
                candidates.append(brains[boot])
            for entry in brains.values():
                if isinstance(entry, dict):
                    candidates.append(entry)
    except Exception:
        pass

    for entry in candidates:
        base_url = str(entry.get("base_url") or "").strip()
        model = resolve_preferred_ollama_model(entry)
        if not base_url:
            continue
        parsed = urllib.parse.urlparse(base_url)
        host = (parsed.hostname or "").lower()
        if host in ("localhost", "127.0.0.1", "::1") or parsed.port == 11434:
            scheme = parsed.scheme or "http"
            netloc = parsed.netloc or "localhost:11434"
            return f"{scheme}://{netloc}/api/chat", (model or default_model)

    return default_url, default_model


_THIRD_PARTY_RELATION_RE = re.compile(
    r"\b(?:mom|mum|mother|dad|father|brother|sister|friend|roommate|boss|manager|"
    r"teacher|professor|doctor|uncle|aunt|cousin|wife|husband|son|daughter|"
    r"girlfriend|boyfriend|client|colleague|coworker|neighbor|neighbour|driver|guy|girl|man|woman)\b",
    re.IGNORECASE,
)

_NON_PERSON_CAPS = {
    "i", "i'm", "i'll", "i've", "i'd", "ok", "okay", "pm", "am",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "whatsapp", "zoom", "google",
    "apple", "uber", "ola", "swiggy", "zomato", "hey", "hi", "hello", "dear",
}

_COMMON_SENTENCE_STARTERS = {
    "i", "we", "you", "he", "she", "they", "it", "this", "that", "there", "here",
    "please", "just", "sorry", "thanks", "thank", "can", "could", "will", "would",
    "should", "may", "might", "do", "don't", "did", "didn't", "have", "has", "let",
    "make", "keep", "be", "get", "come", "go", "wait", "waiting", "call", "text",
    "send", "ask", "tell", "check", "bring", "pick", "drop", "meet", "see", "need",
    "want", "going", "coming", "running", "heading", "leaving", "arriving", "on",
    "at", "in", "if", "when", "after", "before", "once", "until", "by", "around",
    "today", "tomorrow", "tonight", "later", "soon", "now", "already", "still",
}

_HER_AS_OBJECT_RE = re.compile(
    r"\b(her)\b(?=\s*(?:$|[.,!?;:\-–—)]|\s+(?:in|at|on|to|for|with|from|by|about|soon|later|now|"
    r"today|tomorrow|tonight|there|here|back|up|down|out|over|again|before|after|when|if|and|or|but|so|because|that)\b))",
    re.IGNORECASE,
)


def _match_case(src: str, target: str) -> str:
    if not src:
        return target
    if src.isupper() and len(src) > 1:
        return target.upper()
    if src[0].isupper():
        return target[0].upper() + target[1:]
    return target


def _mentions_other_third_party(raw_message: str, recipient_name: str) -> bool:
    """Return True if raw_message explicitly names another third-party person besides recipient_name."""
    raw = str(raw_message or "").strip()
    if not raw:
        return False
    if _THIRD_PARTY_RELATION_RE.search(raw):
        return True
    recip_tokens = set(_contact_tokens(recipient_name))
    words = re.findall(r"[A-Za-z][A-Za-z']*", raw)
    for idx, word in enumerate(words):
        if not word[0].isupper():
            continue
        low = word.lower()
        if low in _NON_PERSON_CAPS or low in recip_tokens:
            continue
        if idx == 0 and low in _COMMON_SENTENCE_STARTERS:
            continue
        return True
    return False


def _convert_third_to_second_person(
    text: str,
    raw_message: str,
    recipient_name: str,
) -> str:
    """
    Convert 3rd-person pronouns referring to the recipient (his/her/him/he/she -> your/you)
    into direct 2nd-person address whenever no other third-party person is mentioned.
    """
    if not text or _mentions_other_third_party(raw_message, recipient_name):
        return text

    out = text
    out = re.sub(r"\b(he's|she's)\b", lambda m: _match_case(m.group(1), "you're"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(he'll|she'll)\b", lambda m: _match_case(m.group(1), "you'll"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(he'd|she'd)\b", lambda m: _match_case(m.group(1), "you'd"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(he|she)\s+is\b", lambda m: _match_case(m.group(1), "you are"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(he|she)\s+was\b", lambda m: _match_case(m.group(1), "you were"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(he|she)\s+has\b", lambda m: _match_case(m.group(1), "you have"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(he|she)\s+doesn't\b", lambda m: _match_case(m.group(1), "you don't"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(he|she)\s+isn't\b", lambda m: _match_case(m.group(1), "you aren't"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(he|she)\s+wasn't\b", lambda m: _match_case(m.group(1), "you weren't"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(he|she)\s+hasn't\b", lambda m: _match_case(m.group(1), "you haven't"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(he|she)\b", lambda m: _match_case(m.group(1), "you"), out, flags=re.IGNORECASE)

    out = re.sub(r"\b(himself|herself)\b", lambda m: _match_case(m.group(1), "yourself"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(hers)\b", lambda m: _match_case(m.group(1), "yours"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(him)\b", lambda m: _match_case(m.group(1), "you"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(his)\b(?=\s+[A-Za-z0-9])", lambda m: _match_case(m.group(1), "your"), out, flags=re.IGNORECASE)
    out = re.sub(r"\b(his)\b", lambda m: _match_case(m.group(1), "yours"), out, flags=re.IGNORECASE)
    out = _HER_AS_OBJECT_RE.sub(lambda m: _match_case(m.group(1), "you"), out)
    out = re.sub(r"\b(her)\b", lambda m: _match_case(m.group(1), "your"), out, flags=re.IGNORECASE)
    return out


def rephrase_whatsapp_message(
    raw_message: str,
    recipient_name: str,
    brain_entry: dict[str, Any] | None = None,
) -> str:
    """
    Rephrase casual spoken text into a clear, natural, polite WhatsApp message using local Ollama
    (stream=False, 5s timeout). Converts 3rd-person references to the recipient into 2nd-person
    ('his room' -> 'your room') and falls back cleanly on any error or timeout.
    """
    cleaned_raw = str(raw_message or "").strip()
    if not cleaned_raw:
        return ""
    target_name = str(recipient_name or "them").strip() or "them"

    # Pre-shift 3rd-person pronouns referring to the recipient into direct 2nd-person
    prepared_raw = _convert_third_to_second_person(cleaned_raw, cleaned_raw, target_name)

    _style_key, chosen_profile = style_profile.select_style_profile(
        channel="whatsapp",
        recipient=target_name,
        message=prepared_raw,
        profiles_doc=style_profile.load_style_profiles(STYLE_PROFILES_PATH),
    )
    style_block = style_profile.format_style_prompt_block(chosen_profile)

    endpoint, model_name = _resolve_ollama_endpoint_and_model(brain_entry)
    system_prompt = (
        f"You rewrite spoken instructions addressed to an assistant into a direct WhatsApp message sent FROM the user TO {target_name}.\n"
        f"{style_block}\n"
        "Rules:\n"
        f"- Always address {target_name} directly in second person (you / your / yours / yourself), converting any third-person pronouns referring to {target_name}:\n"
        '  * "I will be waiting in his room" -> "Hey, I\'ll be waiting in your room."\n'
        '  * "I\'ll call her when I get to her place" -> "I\'ll call you when I get to your place."\n'
        '  * "I\'m outside waiting for him" -> "I\'m outside waiting for you."\n'
        '  * "if you are free at 11:45" -> "Are you free at 11:45?"\n'
        '  * "whether you reached safely" -> "Did you reach safely?"\n'
        "- Preserve the EXACT tense (keep future 'will be' / 'I'll be' as future — NEVER change 'will be waiting' to 'currently waiting').\n"
        "- Preserve EVERY specific fact, time (e.g., 11:45), number, name, and core request verbatim — never drop or alter any detail.\n"
        "- Keep it natural, concise, and polite (1-2 sentences).\n"
        "- Output ONLY the final message text with zero intro/outro chatter, no explanation, no markdown, and no surrounding quotes."
    )
    payload = {
        "model": model_name,
        "stream": False,
        "options": {"temperature": 0.3, "num_predict": 140},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prepared_raw},
        ],
    }
    content, _meta = call_ollama_resilient(
        endpoint,
        payload,
        timeout=WHATSAPP_REPHRASE_TIMEOUT_S,
        strict_retry_hint="Output ONLY the final 1-2 sentence WhatsApp message with zero quotes or commentary.",
    )
    if not content:
        return _basic_format_whatsapp_fallback(prepared_raw)

    polished = _clean_rephrased_whatsapp_output(content, prepared_raw)
    if not polished:
        return _basic_format_whatsapp_fallback(prepared_raw)
    polished = style_profile.strip_ai_slop(polished) or polished
    return _convert_third_to_second_person(polished, cleaned_raw, target_name)


_EMAIL_VERBATIM_RE = re.compile(
    r"\b(?:saying|exact(?:ly)?|verbatim|word\s+for\s+word)\b",
    re.IGNORECASE,
)


def is_verbatim_email_request(question: str) -> bool:
    """Return True when the user supplied explicit verbatim wording (e.g., 'saying ...') for an email."""
    return bool(_EMAIL_VERBATIM_RE.search(str(question or "")) or is_verbatim_whatsapp_request(question))


def draft_email_body_with_style(
    recipient_name: str,
    recipient_addr: str,
    subject: str,
    raw_body: str,
    brain_entry: dict[str, Any] | None = None,
    verbatim: bool = False,
) -> str:
    """
    Draft or polish a non-verbatim Apple Mail body using the user's matching local style
    profile and anti-"AI slop" guard. Explicit verbatim ('saying ...') requests bypass rewriting.
    """
    cleaned_raw = str(raw_body or "").strip()
    if not cleaned_raw:
        return ""
    if verbatim:
        return cleaned_raw

    _style_key, chosen_profile = style_profile.select_style_profile(
        channel="mail",
        recipient=f"{recipient_name} {recipient_addr}".strip(),
        subject=subject,
        message=cleaned_raw,
        profiles_doc=style_profile.load_style_profiles(STYLE_PROFILES_PATH),
    )
    style_block = style_profile.format_style_prompt_block(chosen_profile)
    endpoint, model_name = _resolve_ollama_endpoint_and_model(brain_entry)
    system_prompt = (
        f"You draft a short, authentic email body FROM the user TO {recipient_name or recipient_addr} "
        f'regarding "{subject}".\n'
        f"{style_block}\n"
        "Rules:\n"
        "- Preserve every specific date, time, number, name, and intent from the user's note.\n"
        "- Output ONLY the email body text (no Subject line, no markdown, no surrounding quotes, no meta commentary)."
    )
    payload = {
        "model": model_name,
        "stream": False,
        "options": {"temperature": 0.3, "num_predict": 220},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Topic/notes: {cleaned_raw}"},
        ],
    }
    content, _meta = call_ollama_resilient(
        endpoint,
        payload,
        timeout=WHATSAPP_REPHRASE_TIMEOUT_S,
        strict_retry_hint="Output ONLY the plain-text email body matching the style profile with zero quotes or AI filler.",
    )
    if not content:
        return style_profile.strip_ai_slop(cleaned_raw) or cleaned_raw
    draft = content.strip().strip('"').strip("'").strip()
    draft = re.sub(r"^subject\s*:[^\n]*\n+", "", draft, flags=re.IGNORECASE).strip()
    linted = style_profile.strip_ai_slop(draft)
    return linted or style_profile.strip_ai_slop(cleaned_raw) or cleaned_raw


def detect_whatsapp_intent(
    question: str,
    brain_entry: dict[str, Any],
) -> tuple[str, str] | None:
    """Hybrid WhatsApp intent detector: deterministic regex first, LLM JSON fallback second."""
    hit = extract_whatsapp_intent_regex(question)
    if hit is not None:
        return hit
    return extract_whatsapp_intent_llm(question, brain_entry, load_contacts())


# =============================================================================
# EMAIL DRAFTS, APPLE REMINDERS & APPLE CALENDAR (osascript, confirmation-gated)
# =============================================================================
EMAIL_ADDR_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

EMAIL_REGEX_PATTERNS = [
    re.compile(
        r"^(?:(?:send|draft|write|compose)\s+(?:an?\s+)?e-?mail\s+to|e-?mail)\s+(?:my\s+)?(.+?)\s+"
        r"(?:about|subject|regarding|re)\s+(.+?)\s+(?:saying|body|message|with\s+(?:the\s+)?(?:body|message)|that)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:send|draft|write|compose)\s+(?:an?\s+)?e-?mail\s+to|e-?mail)\s+(?:my\s+)?(.+?)\s+"
        r"(?:about|subject|regarding|re)\s+([^:]+?)\s*:\s*(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:send|draft|write|compose)\s+(?:an?\s+)?(?:e-?)?mail\s+to|e-?mail)\s+(?:my\s+)?(.+?)\s+"
        r"(?:saying|that|with\s+(?:the\s+)?(?:body|message))\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:send|draft|write|compose)\s+(?:an?\s+)?(?:e-?)?mail\s+to|e-?mail)\s+(?:my\s+)?(.+?)\s+"
        r"(?:about|regarding)\s+(.+)$",
        re.IGNORECASE,
    ),
]

EMAIL_LLM_HINT_RE = re.compile(
    r"\b(?:send|draft|write|compose)\b.*\be-?mail\b|\b^e-?mail\s+\S+",
    re.IGNORECASE,
)

MAIL_DRAFT_APPLESCRIPT = """
on run argv
  set recipientAddr to item 1 of argv
  set msgSubject to item 2 of argv
  set msgBody to item 3 of argv
  tell application "Mail"
    set newMessage to make new outgoing message with properties {subject:msgSubject, content:msgBody & return & return, visible:true}
    tell newMessage
      make new to recipient at end of to recipients with properties {address:recipientAddr}
    end tell
    activate
  end tell
end run
""".strip()

REMINDER_JXA_SCRIPT = """
function run(argv) {
  const title = argv[0];
  const dueIso = argv[1] || "";
  const app = Application("Reminders");
  let list = null;
  try {
    list = app.defaultList();
  } catch (e) {
    list = null;
  }
  if (!list && app.lists.length > 0) {
    list = app.lists[0];
  }
  if (!list) {
    throw new Error("No Reminders list found in Apple Reminders.");
  }
  const props = { name: title };
  if (dueIso) {
    props.dueDate = new Date(dueIso);
  }
  const rem = app.Reminder(props);
  list.reminders.push(rem);
  try {
    const rid = String(rem.id() || "");
    if (rid) return rid;
  } catch (e) {}
  return "OK";
}
""".strip()

DELETE_CALENDAR_EVENT_JXA_SCRIPT = """
function run(argv) {
  const targetTitle = String(argv[0] || "").trim().toLowerCase();
  const targetStartIso = String(argv[1] || "").trim();
  const targetTime = targetStartIso ? new Date(targetStartIso).getTime() : NaN;
  const Cal = Application("Calendar");
  const cals = Cal.calendars();
  for (let i = 0; i < cals.length; i++) {
    let events = [];
    try {
      events = cals[i].events();
    } catch (e) {
      continue;
    }
    for (let j = events.length - 1; j >= 0; j--) {
      const ev = events[j];
      try {
        const s = String(ev.summary() || "").trim().toLowerCase();
        if (s !== targetTitle) continue;
        if (!isNaN(targetTime)) {
          const evStart = ev.startDate();
          if (evStart && Math.abs(evStart.getTime() - targetTime) > 120000) continue;
        }
        Cal.delete(ev);
        return "DELETED";
      } catch (e) {}
    }
  }
  throw new Error("Calendar event not found for undo: " + targetTitle);
}
""".strip()

SEARCH_REMINDERS_JXA_SCRIPT = """
function run() {
  const app = Application("Reminders");
  let rems = [];
  try {
    rems = app.reminders.whose({ completed: false })();
  } catch (e) {
    rems = app.reminders();
  }
  const out = [];
  for (let i = 0; i < rems.length; i++) {
    const r = rems[i];
    try {
      if (r.completed() === false) {
        let idVal = "";
        let nameVal = "";
        let dueVal = null;
        try {
          idVal = String(r.id() || "");
        } catch (e) {}
        try {
          nameVal = String(r.name() || "");
        } catch (e) {}
        try {
          const d = r.dueDate();
          if (d && typeof d.toISOString === "function" && !isNaN(d.getTime())) {
            dueVal = d.toISOString();
          }
        } catch (e) {}
        if (idVal && nameVal) {
          out.push({ id: idVal, name: nameVal, dueDate: dueVal });
        }
      }
    } catch (e) {
      continue;
    }
  }
  return JSON.stringify(out);
}
""".strip()

DELETE_REMINDER_JXA_SCRIPT = """
function run(argv) {
  const targetId = argv[0];
  if (!targetId) {
    throw new Error("Missing reminder id.");
  }
  const app = Application("Reminders");
  let matches = [];
  try {
    matches = app.reminders.whose({ id: targetId })();
  } catch (e) {
    matches = [];
  }
  let target = (matches && matches.length > 0) ? matches[0] : null;
  if (!target) {
    const all = app.reminders();
    for (let i = 0; i < all.length; i++) {
      try {
        if (String(all[i].id()) === targetId) {
          target = all[i];
          break;
        }
      } catch (e) {}
    }
  }
  if (!target) {
    throw new Error("Reminder not found in Apple Reminders: " + targetId);
  }
  app.delete(target);
  return "OK";
}
""".strip()


class ReminderAccessError(Exception):
    """Raised when osascript fails to query Apple Reminders."""


def format_iso_due_display(due_iso: str | None) -> str | None:
    raw = str(due_iso or "").strip()
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return raw
    if dt.tzinfo is not None:
        dt = dt.astimezone()
    return format_human_datetime(dt)


def _format_reminder_option(opt: dict[str, Any]) -> str:
    name = str(opt.get("name") or opt.get("title") or "").strip()
    due_display = str(opt.get("due_display") or "").strip()
    return f"{name} ({due_display})" if due_display else name


def fetch_incomplete_reminders() -> list[dict[str, str | None]]:
    """
    Fetch all incomplete reminders:
      - macOS: native EventKit (<50 ms) first, falling back to Apple Reminders JXA.
      - Windows / Linux: built-in SQLite LocalOrganizerStore (jarvis_state.db).
    """
    if not platform_bridge.is_macos():
        return LOCAL_ORGANIZER.list_incomplete_reminders()

    ek_res = EVENTKIT.list_incomplete_reminders(timeout=3.0)
    if ek_res.get("ok") and not ek_res.get("fallback_needed"):
        return list(ek_res.get("reminders") or [])

    try:
        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", SEARCH_REMINDERS_JXA_SCRIPT],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as exc:
        stderr_msg = (exc.stderr or exc.stdout or str(exc)).strip()
        raise ReminderAccessError(stderr_msg) from exc
    except Exception as exc:
        raise ReminderAccessError(str(exc)) from exc

    raw = (proc.stdout or "").strip()
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ReminderAccessError(f"Invalid JSON from Apple Reminders JXA: {exc}") from exc
    if not isinstance(items, list):
        return []

    out: list[dict[str, str | None]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rem_id = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        due_raw = item.get("dueDate")
        due_iso = str(due_raw).strip() if due_raw else None
        if rem_id and name:
            out.append({"id": rem_id, "name": name, "dueDate": due_iso})
    return out


def match_incomplete_reminders(
    query: str,
    reminders: list[dict[str, str | None]],
) -> list[dict[str, str | None]]:
    """Match a reminder title query case-insensitively against incomplete reminders."""
    q = re.sub(r"\s+", " ", str(query or "").strip()).lower()
    if not q:
        return []
    hits = [r for r in reminders if q in str(r.get("name") or "").strip().lower()]
    if hits:
        return hits
    q_stripped = re.sub(r"^(?:my|the|a|an)\s+", "", q).strip()
    if q_stripped and q_stripped != q:
        return [r for r in reminders if q_stripped in str(r.get("name") or "").strip().lower()]
    return []

CALENDAR_JXA_SCRIPT = """
function run(argv) {
  const summary = argv[0];
  const startIso = argv[1];
  const endIso = argv[2];
  const Cal = Application("Calendar");
  const cals = Cal.calendars();
  let target = cals.find(c => { try { return c.writable(); } catch (e) { return false; } }) || cals[0];
  if (!target) {
    throw new Error("No writable calendar found in Apple Calendar.");
  }
  const ev = Cal.Event({
    summary: summary,
    startDate: new Date(startIso),
    endDate: new Date(endIso)
  });
  target.events.push(ev);
  return "OK";
}
""".strip()

LIST_CALENDAR_EVENTS_JXA_SCRIPT = """
function run(argv) {
  const startMs = new Date(argv[0]).getTime();
  const endMs = new Date(argv[1]).getTime();
  const Cal = Application("Calendar");
  const cals = Cal.calendars();
  const out = [];
  for (let i = 0; i < cals.length; i++) {
    let calName = "";
    try { calName = String(cals[i].name() || ""); } catch (e) {}
    let events = [];
    try { events = cals[i].events(); } catch (e) { continue; }
    for (let j = 0; j < events.length; j++) {
      const ev = events[j];
      try {
        const s = ev.startDate();
        if (!s) continue;
        const sMs = s.getTime();
        if (sMs < startMs || sMs > endMs) continue;
        const e = ev.endDate();
        let attendees = [];
        try {
          const atts = ev.attendees();
          for (let k = 0; k < atts.length; k++) {
            const nm = String(atts[k].displayName() || atts[k].email() || "").trim();
            if (nm) attendees.push(nm);
          }
        } catch (err) {}
        out.push({
          event_id: String(ev.uid ? (ev.uid() || "") : ""),
          title: String(ev.summary() || ""),
          start_iso: s.toISOString(),
          end_iso: e ? e.toISOString() : "",
          calendar: calName,
          attendees: attendees,
          source: "jxa"
        });
      } catch (err) {}
    }
  }
  return JSON.stringify(out);
}
""".strip()


def fetch_calendar_events(start_iso: str, end_iso: str) -> dict[str, Any]:
    """
    List Calendar events in [start_iso, end_iso]:
      - macOS: native EventKit first, falling back to Apple Calendar JXA.
      - Windows / Linux: LocalOrganizerStore (+ optional Windows Outlook COM merge).
    """
    if not platform_bridge.is_macos():
        local_res = LOCAL_ORGANIZER.list_calendar_events(start_iso, end_iso)
        events = list(local_res.get("events") or [])
        source = "local_sqlite"
        if platform_bridge.is_windows():
            ol_res = platform_bridge.outlook_com_list_calendar_events(start_iso, end_iso)
            if ol_res.get("ok") and ol_res.get("events"):
                seen_keys = {(e.get("title", "").lower(), e.get("start_iso", "")) for e in events}
                for ev in ol_res["events"]:
                    k = (str(ev.get("title") or "").lower(), str(ev.get("start_iso") or ""))
                    if k not in seen_keys:
                        events.append(ev)
                        seen_keys.add(k)
                source = "local_sqlite+outlook"
        return {"ok": True, "source": source, "events": events, "error": ""}

    ek_res = EVENTKIT.list_calendar_events(start_iso, end_iso)
    if ek_res.get("ok") and not ek_res.get("fallback_needed"):
        return ek_res

    try:
        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", LIST_CALENDAR_EVENTS_JXA_SCRIPT, start_iso, end_iso],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"osascript exited {proc.returncode}").strip()
            return {"ok": False, "source": "jxa", "events": [], "error": err}
        raw = (proc.stdout or "").strip()
        items = json.loads(raw) if raw else []
        if not isinstance(items, list):
            items = []
        return {"ok": True, "source": "jxa", "events": items, "error": ""}
    except Exception as exc:
        ek_err = ek_res.get("error") or str(exc)
        return {"ok": False, "source": "jxa", "events": [], "error": str(ek_err)}


def fetch_reminders_with_status() -> dict[str, Any]:
    """List incomplete reminders with explicit ok/source/error metadata for briefings."""
    if not platform_bridge.is_macos():
        try:
            rems = LOCAL_ORGANIZER.list_incomplete_reminders()
            return {"ok": True, "source": "local_sqlite", "reminders": rems, "error": ""}
        except Exception as exc:
            return {"ok": False, "source": "local_sqlite", "reminders": [], "error": str(exc)}
    ek_res = EVENTKIT.list_incomplete_reminders(timeout=3.0)
    if ek_res.get("ok") and not ek_res.get("fallback_needed"):
        return ek_res
    try:
        rems = fetch_incomplete_reminders()
        return {"ok": True, "source": "jxa", "reminders": rems, "error": ""}
    except Exception as exc:
        return {"ok": False, "source": "jxa", "reminders": [], "error": str(exc)}


def _get_default_brain_entry() -> dict[str, Any]:
    with STATE.lock:
        try:
            _name, entry = STATE.get_active_brain()
            return dict(entry)
        except Exception:
            return {"provider": "openai", "base_url": "http://localhost:11434/v1", "model": "dolphin3:8b", "api_key": "ollama"}


def run_commitments_scan(
    hours: int = 72,
    brain_entry: dict[str, Any] | None = None,
    include_whatsapp: bool = False,
) -> dict[str, Any]:
    entry = brain_entry if isinstance(brain_entry, dict) else _get_default_brain_entry()

    def _sent_fetcher(limit: int = 40) -> dict[str, Any]:
        sq = mail_store.fetch_sent_emails_sqlite(limit=limit)
        if sq.get("ok") and not sq.get("fallback_needed"):
            return sq
        return commitments_mod.fetch_sent_emails_with_meta_applescript(limit=limit)

    wa_fn = fetch_whatsapp_sidebar_briefing if include_whatsapp else None
    return commitments_mod.scan_commitments(
        hours=hours,
        store=COMMITMENTS,
        brain_entry=entry,
        structured_json_caller=call_brain_structured_json,
        inbox_fetcher=lambda hours=72: fetch_recent_emails(hours=hours, max_scan=60),
        sent_fetcher=_sent_fetcher,
        whatsapp_fetcher=wa_fn,
    )


def run_morning_briefing(
    brain_entry: dict[str, Any] | None = None,
    scheduled: bool = False,
) -> dict[str, Any]:
    entry = brain_entry if isinstance(brain_entry, dict) else _get_default_brain_entry()

    def _llm(sys_p: str, usr_p: str) -> str:
        return call_brain(entry, sys_p, [{"role": "user", "content": usr_p}])

    return briefings_mod.generate_morning_briefing(
        state_store=BRIEFING_STATE,
        commitment_store=COMMITMENTS,
        calendar_fetcher=fetch_calendar_events,
        reminders_fetcher=fetch_reminders_with_status,
        mail_fetcher=lambda hours=24: fetch_recent_emails(hours=hours, max_scan=50),
        email_classifier=classify_email_priority,
        weather_fetcher=fetch_live_weather,
        llm_caller=_llm,
        city=DEFAULT_WEATHER_CITY,
        scheduled=scheduled,
    )


def run_pre_meeting_brief(
    window_minutes: int = 15,
    brain_entry: dict[str, Any] | None = None,
    scheduled: bool = False,
) -> dict[str, Any]:
    entry = brain_entry if isinstance(brain_entry, dict) else _get_default_brain_entry()

    def _notes_for_meeting(query_str: str) -> list[dict[str, Any]]:
        with STATE.lock:
            notes = list(STATE.reload_notes_if_changed())
        _about, selected = classify_and_select_notes(notes, query_str, k=4)
        return selected

    def _llm(sys_p: str, usr_p: str) -> str:
        return call_brain(entry, sys_p, [{"role": "user", "content": usr_p}])

    return briefings_mod.generate_pre_meeting_brief(
        window_minutes=window_minutes,
        state_store=BRIEFING_STATE,
        calendar_fetcher=fetch_calendar_events,
        email_searcher=lambda q: search_emails(q, max_scan=250, max_matches=4),
        notes_selector=_notes_for_meeting,
        llm_caller=_llm,
        scheduled=scheduled,
    )


def run_whatsapp_group_compression(brain_entry: dict[str, Any] | None = None) -> dict[str, Any]:
    entry = brain_entry if isinstance(brain_entry, dict) else _get_default_brain_entry()

    def _llm(sys_p: str, usr_p: str) -> str:
        return call_brain(entry, sys_p, [{"role": "user", "content": usr_p}])

    res = briefings_mod.compress_whatsapp_groups(
        whatsapp_fetcher=fetch_whatsapp_sidebar_briefing,
        llm_caller=_llm,
    )
    if res.get("ok") and (res.get("group_count", 0) > 0 or res.get("direct_count", 0) > 0):
        POLICY.mark_session_tainted("whatsapp_sidebar", "compressed WhatsApp group sidebar")
    return res


def get_configured_study_paths() -> list[str]:
    """Read optional external read-only Obsidian/Zotero paths from config.json['study_paths']."""
    try:
        cfg = load_config()
        raw_paths = cfg.get("study_paths") if isinstance(cfg, dict) else []
        if isinstance(raw_paths, list):
            return [str(p).strip() for p in raw_paths if str(p).strip()]
    except Exception:
        pass
    return []


def run_study_reindex(force: bool = False) -> dict[str, Any]:
    return STUDY_WORKSPACE.reindex(extra_paths=get_configured_study_paths(), force=force)


def run_study_qa(
    question: str,
    doc_filter: str | None = None,
    brain_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entry = brain_entry if isinstance(brain_entry, dict) else _get_default_brain_entry()

    def _llm(sys_p: str, usr_p: str) -> str:
        return call_brain(entry, sys_p, [{"role": "user", "content": usr_p}])

    return STUDY_WORKSPACE.answer_question(question, doc_filter=doc_filter, llm_caller=_llm, limit=4)


def run_study_quiz_start(topic: str, brain_entry: dict[str, Any] | None = None) -> dict[str, Any]:
    entry = brain_entry if isinstance(brain_entry, dict) else _get_default_brain_entry()

    def _llm(sys_p: str, usr_p: str) -> str:
        return call_brain(entry, sys_p, [{"role": "user", "content": usr_p}])

    return STUDY_WORKSPACE.start_quiz(topic, llm_caller=_llm)


def run_study_quiz_grade(user_answer: str, brain_entry: dict[str, Any] | None = None) -> dict[str, Any]:
    entry = brain_entry if isinstance(brain_entry, dict) else _get_default_brain_entry()

    def _llm(sys_p: str, usr_p: str) -> str:
        return call_brain(entry, sys_p, [{"role": "user", "content": usr_p}])

    return STUDY_WORKSPACE.grade_quiz_answer(user_answer, llm_caller=_llm)


def run_study_deadlines(filename_query: str) -> dict[str, Any]:
    return STUDY_WORKSPACE.extract_deadlines(filename_query)


def _valid_email_contact(key: str, val: Any) -> dict[str, str] | None:
    if not isinstance(val, dict):
        return None
    addr = str(val.get("email") or "").strip()
    if addr.lower().startswith("mailto:"):
        addr = addr[7:].strip()
    if not addr or not EMAIL_ADDR_RE.match(addr):
        return None
    name = str(val.get("name") or key.title()).strip()
    digits = re.sub(r"\D", "", str(val.get("phone") or ""))
    rec: dict[str, str] = {"key": key, "name": name, "email": addr}
    if len(digits) >= 7:
        rec["phone"] = digits
    return rec


def _dedupe_email_contacts(items: list[dict[str, str]]) -> list[dict[str, str]]:
    return _dedupe_contacts(items)


def _match_email_in_contacts(query: str, contacts: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    records = [
        rec
        for key, val in contacts.items()
        for rec in [_valid_email_contact(key, val)]
        if rec is not None
    ]
    return _rank_contact_matches(query, records, match_email=True, allow_substring=True, max_tier=4)


def resolve_email_matches(recipient: str) -> list[dict[str, str]]:
    """
    Resolve an email recipient:
      1. Explicit email address (e.g. alex@example.com)
      2. aliases.json -> contacts.json (entries with valid email)
      3. Exact key / full-name -> word / substring match in contacts.json
    """
    raw = str(recipient or "").strip(" \t\r\n.,;:!?\"'<>")
    if raw.lower().startswith("mailto:"):
        raw = raw[7:].strip()
    if raw and EMAIL_ADDR_RE.match(raw):
        return [{"key": raw.lower(), "name": raw, "email": raw}]

    norm = normalize_contact_key(raw)
    if not norm:
        return []
    contacts = load_contacts()
    aliases = load_aliases()

    def _lookup_email(q: str) -> list[dict[str, str]]:
        if q in aliases:
            alias_matches = _match_email_in_contacts(aliases[q], contacts)
            if alias_matches:
                return alias_matches
        return _match_email_in_contacts(q, contacts)

    hits = _lookup_email(norm)
    if hits:
        return hits

    stripped = _strip_relationship_descriptor(norm)
    if stripped:
        return _lookup_email(stripped)
    return []


def _derive_email_subject(body: str) -> str:
    words = re.sub(r"\s+", " ", body).strip().split()
    if not words:
        return "Quick note"
    snippet = " ".join(words[:6]).rstrip(".,;:!?")
    return snippet[0].upper() + snippet[1:] if snippet else "Quick note"


def _strip_polite_prefix(text: str) -> str:
    cleaned = str(text or "").strip()
    for _ in range(2):
        cleaned = re.sub(
            r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you|would\s+you)\b[\s,:]*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
    return cleaned


def extract_email_intent_regex(question: str) -> tuple[str, str, str] | None:
    cleaned = _strip_polite_prefix(question)
    if not cleaned:
        return None
    for idx, pattern in enumerate(EMAIL_REGEX_PATTERNS):
        m = pattern.match(cleaned)
        if not m:
            continue
        raw_recipient = m.group(1).strip(" \t.,;:!?\"'<>")
        if idx in (0, 1):
            subject = _clean_message_body(m.group(2))
            body = _clean_message_body(m.group(3))
        elif idx == 2:
            body = _clean_message_body(m.group(2))
            subject = _derive_email_subject(body)
        else:
            subject = _clean_message_body(m.group(2))
            body = subject
        norm = normalize_contact_key(raw_recipient)
        if not raw_recipient or norm in _NON_RECIPIENTS or not subject or not body:
            continue
        if not EMAIL_ADDR_RE.match(raw_recipient) and len(norm.split()) > 5:
            continue
        return raw_recipient, subject, body
    return None


def extract_email_intent_llm(
    question: str,
    brain_entry: dict[str, Any],
) -> tuple[str, str, str] | None:
    if not EMAIL_LLM_HINT_RE.search(question):
        return None
    verbatim_mail = is_verbatim_email_request(question)
    _sk, prof = style_profile.select_style_profile(
        channel="mail",
        message=question,
        profiles_doc=style_profile.load_style_profiles(STYLE_PROFILES_PATH),
    )
    style_hint = "" if verbatim_mail else ("\n" + style_profile.format_style_prompt_block(prof))
    extractor_system = (
        "You extract email draft requests as strict JSON.\n"
        "If the user is asking to send or draft an email with specific content, respond ONLY with JSON:\n"
        '{"is_email": true, "recipient": "<person or email>", "subject": "<short subject>", "body": "<email body>"}\n'
        'Otherwise respond ONLY with: {"is_email": false}'
        f"{style_hint}"
    )
    def _validate_email_json(parsed: dict[str, Any]) -> tuple[bool, Any]:
        if "is_email" not in parsed or not isinstance(parsed.get("is_email"), bool):
            return False, "Missing boolean field 'is_email'."
        if not parsed.get("is_email"):
            return True, None
        recipient = str(parsed.get("recipient") or "").strip()
        body = _clean_message_body(str(parsed.get("body") or ""))
        if not verbatim_mail and body:
            body = style_profile.strip_ai_slop(body) or body
        subject = _clean_message_body(str(parsed.get("subject") or "")) or _derive_email_subject(body)
        if not recipient or normalize_contact_key(recipient) in _NON_RECIPIENTS:
            return False, "Field 'recipient' must be a valid person or email address."
        if not body:
            return False, "Field 'body' must be a non-empty email body."
        return True, (recipient, subject, body)

    return call_brain_structured_json(
        brain_entry,
        extractor_system,
        question,
        _validate_email_json,
        max_retries=2,
    )


def detect_email_intent(
    question: str,
    brain_entry: dict[str, Any],
) -> tuple[str, str, str] | None:
    hit = extract_email_intent_regex(question)
    if hit is not None:
        return hit
    return extract_email_intent_llm(question, brain_entry)


# =============================================================================
# 24-HOUR APPLE MAIL TRIAGE BRIEFING, FOLLOW-UP READER & WHATSAPP SIDEBAR BRIEFING
# =============================================================================
MAIL_MSG_DELIM = "<<<JARVIS_MSG>>>"
MAIL_FLD_DELIM = "<<<JARVIS_FLD>>>"
MAIL_ID_DELIM = "<<<JARVIS_MID>>>"
MAIL_VAR_DELIM = "<<<JARVIS_VAR>>>"
MAIL_TOK_DELIM = "<<<JARVIS_TOK>>>"
MAIL_EMPTY_SENTINEL = "<<<JARVIS_EMPTY_INBOX>>>"

MAIL_RECENT_APPLESCRIPT = r"""
on zeroPad(n)
  if n < 10 then
    return "0" & (n as text)
  end if
  return (n as text)
end zeroPad

on formatISODate(d)
  set y to (year of d) as text
  set m to my zeroPad(month of d as integer)
  set dy to my zeroPad(day of d)
  set hr to my zeroPad(hours of d)
  set mn to my zeroPad(minutes of d)
  set sc to my zeroPad(seconds of d)
  return y & "-" & m & "-" & dy & " " & hr & ":" & mn & ":" & sc
end formatISODate

on shouldFetchBody(subjText, sndrText)
  ignoring case
    -- Always skip heavy HTML body download for pure promo/digest blasts unless a real decision/alert keyword is present
    set isPromoSubj to (subjText contains "5-minute quiz") or (subjText contains "5 minute quiz") or (subjText contains "picked for you") or (subjText contains "biggest sale") or (subjText contains "post impressions") or (subjText contains "connections") or (subjText contains "flash sale") or (subjText contains "hackathon radar")
    set hasHighSignal to (subjText contains "selected") or (subjText contains "shortlisted") or (subjText contains "rejected") or (subjText contains "waitlisted") or (subjText contains "round ") or (subjText contains "qualified") or (subjText contains "interview") or (subjText contains "offer") or (subjText contains "application") or (subjText contains "submission") or (subjText contains "deadline") or (subjText contains "exam") or (subjText contains "assignment") or (subjText contains "scaler") or (subjText contains "security") or (subjText contains "new device") or (subjText contains "google account") or (subjText contains "timeline") or (subjText contains "urgent") or (subjText contains "action required") or (subjText contains "result") or (subjText contains "verify")
    if hasHighSignal and (not isPromoSubj) then return true
    if isPromoSubj then return false

    set isBulkSender to (sndrText contains "notifications@") or (sndrText contains "newsletter") or (sndrText contains "marketing@") or (sndrText contains "promo@") or (sndrText contains "digest@") or (sndrText contains "offers@") or (sndrText contains "deals@") or (sndrText contains "noreply@") or (sndrText contains "no-reply@") or (sndrText contains "donotreply@") or (sndrText contains "do-not-reply@") or (sndrText contains "jobalerts") or (sndrText contains "mailer@") or (sndrText contains "sales@") or (sndrText contains "updates@") or (sndrText contains "info@") or (sndrText contains "hello@") or (sndrText contains "team@") or (sndrText contains "news@") or (sndrText contains "community@") or (sndrText contains "contact@") or (sndrText contains "support@") or (sndrText contains "notify@") or (sndrText contains "events@")
    if isBulkSender then return false
    return true
  end ignoring
end shouldFetchBody

on run argv
  set hoursWindow to 24
  set maxScan to 50
  if (count of argv) >= 1 then
    try
      set hoursWindow to (item 1 of argv) as integer
    end try
  end if
  if (count of argv) >= 2 then
    try
      set maxScan to (item 2 of argv) as integer
    end try
  end if
  if hoursWindow < 1 then set hoursWindow to 1
  if maxScan < 1 then set maxScan to 1

  set msgDelim to "<<<JARVIS_MSG>>>"
  set fldDelim to "<<<JARVIS_FLD>>>"
  set midDelim to "<<<JARVIS_MID>>>"
  set cutoffDate to (current date) - (hoursWindow * 3600)

  tell application "Mail"
    set inboxCount to count of messages of inbox
    if inboxCount is 0 then
      return "<<<JARVIS_EMPTY_INBOX>>>"
    end if

    set scanLimit to inboxCount
    if scanLimit > maxScan then set scanLimit to maxScan

    -- Resolve top slice ONCE instead of indexing message i of inbox inside loop (3-5x faster on 11,000+ inboxes)
    set msgList to messages 1 thru scanLimit of inbox

    set olderStreak to 0
    set bodyReads to 0
    set outRecords to {}
    repeat with m in msgList
      try
        set mm to contents of m
        set recvDate to date received of mm
        if recvDate >= cutoffDate then
          set olderStreak to 0
          set subjText to ""
          try
            set subjText to (subject of mm as text)
          on error
            set subjText to ""
          end try
          set sndrText to ""
          try
            set sndrText to (sender of mm as text)
          on error
            set sndrText to ""
          end try
          set dateText to my formatISODate(recvDate)
          set readText to "false"
          try
            if read status of mm then set readText to "true"
          on error
            set readText to "false"
          end try
          set bodyText to ""
          if bodyReads < 8 and my shouldFetchBody(subjText, sndrText) then
            try
              set rawBody to (content of mm as text)
              if (length of rawBody) > 1000 then
                set bodyText to text 1 thru 1000 of rawBody
              else
                set bodyText to rawBody
              end if
              set bodyReads to bodyReads + 1
            on error
              set bodyText to ""
            end try
          end if
          set idText to ""
          try
            set idText to (id of mm as text)
          on error
            set idText to ""
          end try
          set end of outRecords to (subjText & fldDelim & sndrText & fldDelim & dateText & fldDelim & readText & fldDelim & bodyText & midDelim & idText)
        else
          set olderStreak to olderStreak + 1
          if olderStreak >= 5 then exit repeat
        end if
      on error
        -- Skip unreadable message safely
      end try
    end repeat

    set AppleScript's text item delimiters to msgDelim
    set joinedText to outRecords as text
    set AppleScript's text item delimiters to ""
    return joinedText
  end tell
end run
""".strip()

MAIL_SEARCH_APPLESCRIPT = r"""
on zeroPad(n)
  if n < 10 then
    return "0" & (n as text)
  end if
  return (n as text)
end zeroPad

on formatISODate(d)
  set y to (year of d) as text
  set m to my zeroPad(month of d as integer)
  set dy to my zeroPad(day of d)
  set hr to my zeroPad(hours of d)
  set mn to my zeroPad(minutes of d)
  set sc to my zeroPad(seconds of d)
  return y & "-" & m & "-" & dy & " " & hr & ":" & mn & ":" & sc
end formatISODate

on splitText(theText, theDelim)
  if theText is "" then return {}
  set oldTIDs to AppleScript's text item delimiters
  set AppleScript's text item delimiters to theDelim
  set rawItems to text items of theText
  set AppleScript's text item delimiters to oldTIDs
  set cleanItems to {}
  repeat with itm in rawItems
    set s to (itm as text)
    if s is not "" then set end of cleanItems to s
  end repeat
  return cleanItems
end splitText

on allTokensMatch(combinedText, tokenList)
  if (count of tokenList) < 2 then return false
  ignoring case
    repeat with tok in tokenList
      if combinedText does not contain (tok as text) then return false
    end repeat
  end ignoring
  return true
end allTokensMatch

on pickLongestToken(tokenList)
  set bestTok to ""
  repeat with tok in tokenList
    set t to (tok as text)
    if (length of t) > (length of bestTok) then set bestTok to t
  end repeat
  return bestTok
end pickLongestToken

on run argv
  if (count of argv) < 1 then return ""
  set rawVariants to (item 1 of argv) as text
  if rawVariants is "" then return ""

  set maxScan to 250
  set maxMatches to 5
  set rawTokens to ""
  if (count of argv) >= 2 then
    try
      set maxScan to (item 2 of argv) as integer
    end try
  end if
  if (count of argv) >= 3 then
    try
      set maxMatches to (item 3 of argv) as integer
    end try
  end if
  if (count of argv) >= 4 then
    try
      set rawTokens to (item 4 of argv) as text
    end try
  end if
  if maxScan < 1 then set maxScan to 1
  if maxMatches < 1 then set maxMatches to 1

  set msgDelim to "<<<JARVIS_MSG>>>"
  set fldDelim to "<<<JARVIS_FLD>>>"
  set midDelim to "<<<JARVIS_MID>>>"
  set varDelim to "<<<JARVIS_VAR>>>"
  set tokDelim to "<<<JARVIS_TOK>>>"

  set variantList to my splitText(rawVariants, varDelim)
  if (count of variantList) is 0 then return ""
  set tokenList to my splitText(rawTokens, tokDelim)

  tell application "Mail"
    set inboxCount to count of messages of inbox
    if inboxCount is 0 then
      return "<<<JARVIS_EMPTY_INBOX>>>"
    end if

    set scanLimit to inboxCount
    if scanLimit > maxScan then set scanLimit to maxScan

    set matchedMsgs to {}
    set seenIds to {}
    set whoseErrored to false

    ignoring case
      -- Pass 1: Fast native Mail index lookup for each expanded variant (e.g., "Code Astra", "CodeAstra", "Code-Astra")
      repeat with v in variantList
        if (count of matchedMsgs) >= maxMatches then exit repeat
        set vText to (v as text)
        if vText is not "" then
          try
            set hitList to (messages of inbox whose sender contains vText or subject contains vText)
            set hitCount to count of hitList
            repeat with i from 1 to hitCount
              if (count of matchedMsgs) >= maxMatches then exit repeat
              set candidateMsg to item i of hitList
              set cid to ""
              try
                set cid to (id of candidateMsg as text)
              end try
              if cid is "" or (cid is not in seenIds) then
                if cid is not "" then set end of seenIds to cid
                set end of matchedMsgs to candidateMsg
              end if
            end repeat
          on error
            set whoseErrored to true
          end try
        end if
      end repeat

      -- Pass 2: All-token AND match across sender + subject using the longest anchor token
      if (count of matchedMsgs) < maxMatches and (count of tokenList) >= 2 then
        set anchorTok to my pickLongestToken(tokenList)
        if anchorTok is not "" then
          try
            set tokHits to (messages of inbox whose sender contains anchorTok or subject contains anchorTok)
            set tokCount to count of tokHits
            set tokCheckLimit to tokCount
            if tokCheckLimit > 40 then set tokCheckLimit to 40
            repeat with i from 1 to tokCheckLimit
              if (count of matchedMsgs) >= maxMatches then exit repeat
              set candidateMsg to item i of tokHits
              set cid to ""
              try
                set cid to (id of candidateMsg as text)
              end try
              if cid is "" or (cid is not in seenIds) then
                set sTxt to ""
                set sndTxt to ""
                try
                  set sTxt to (subject of candidateMsg as text)
                end try
                try
                  set sndTxt to (sender of candidateMsg as text)
                end try
                if my allTokensMatch(sndTxt & " " & sTxt, tokenList) then
                  if cid is not "" then set end of seenIds to cid
                  set end of matchedMsgs to candidateMsg
                end if
              end if
            end repeat
          on error
            set whoseErrored to true
          end try
        end if
      end if

      -- Pass 3: Bounded maxScan=250 fallback checking every variant and all-token matches if whose errored
      if whoseErrored and (count of matchedMsgs) < maxMatches then
        try
          set msgSlice to messages 1 thru scanLimit of inbox
          repeat with m in msgSlice
            if (count of matchedMsgs) >= maxMatches then exit repeat
            try
              set mm to contents of m
              set cid to ""
              try
                set cid to (id of mm as text)
              end try
              if cid is "" or (cid is not in seenIds) then
                set sTxt to ""
                set sndTxt to ""
                try
                  set sTxt to (subject of mm as text)
                on error
                  set sTxt to ""
                end try
                try
                  set sndTxt to (sender of mm as text)
                on error
                  set sndTxt to ""
                end try
                set isMatch to false
                repeat with v in variantList
                  set vText to (v as text)
                  if (sndTxt contains vText) or (sTxt contains vText) then
                    set isMatch to true
                    exit repeat
                  end if
                end repeat
                if (not isMatch) and (count of tokenList) >= 2 then
                  if my allTokensMatch(sndTxt & " " & sTxt, tokenList) then
                    set isMatch to true
                  end if
                end if
                if isMatch then
                  if cid is not "" then set end of seenIds to cid
                  set end of matchedMsgs to mm
                end if
              end if
            on error
              -- Skip unreadable message safely
            end try
          end repeat
        end try
      end if
    end ignoring

    set outRecords to {}
    repeat with m in matchedMsgs
      try
        set mm to contents of m
        set subjText to ""
        try
          set subjText to (subject of mm as text)
        on error
          set subjText to ""
        end try
        set sndrText to ""
        try
          set sndrText to (sender of mm as text)
        on error
          set sndrText to ""
        end try
        set dateText to ""
        try
          set dateText to my formatISODate(date received of mm)
        on error
          set dateText to ""
        end try
        set readText to "false"
        try
          if read status of mm then set readText to "true"
        on error
          set readText to "false"
        end try
        set bodyText to ""
        try
          set rawBody to (content of mm as text)
          if (length of rawBody) > 1000 then
            set bodyText to text 1 thru 1000 of rawBody
          else
            set bodyText to rawBody
          end if
        on error
          set bodyText to ""
        end try
        set idText to ""
        try
          set idText to (id of mm as text)
        on error
          set idText to ""
        end try
        set end of outRecords to (subjText & fldDelim & sndrText & fldDelim & dateText & fldDelim & readText & fldDelim & bodyText & midDelim & idText)
      on error
        -- Skip unreadable match safely
      end try
    end repeat

    set AppleScript's text item delimiters to msgDelim
    set joinedText to outRecords as text
    set AppleScript's text item delimiters to ""
    return joinedText
  end tell
end run
""".strip()

MAIL_BODY_APPLESCRIPT = r"""
on run argv
  set targetIdStr to ""
  set targetSubj to ""
  set targetSndr to ""
  set maxChars to 6000
  if (count of argv) >= 1 then set targetIdStr to (item 1 of argv) as text
  if (count of argv) >= 2 then set targetSubj to (item 2 of argv) as text
  if (count of argv) >= 3 then set targetSndr to (item 3 of argv) as text
  if (count of argv) >= 4 then
    try
      set maxChars to (item 4 of argv) as integer
    end try
  end if
  if maxChars < 500 then set maxChars to 500
  if maxChars > 12000 then set maxChars to 12000

  tell application "Mail"
    set foundMsg to missing value

    -- Pass 1: Instant lookup by native Apple Mail message id when available
    if targetIdStr is not "" then
      try
        set targetIdNum to targetIdStr as integer
        set idHits to (messages of inbox whose id is targetIdNum)
        if (count of idHits) > 0 then
          set foundMsg to item 1 of idHits
        end if
      end try
    end if

    -- Pass 2: Native Mail index lookup by subject (narrowing by sender if given)
    if foundMsg is missing value and targetSubj is not "" then
      ignoring case
        try
          set subjHits to (messages of inbox whose subject contains targetSubj)
          set hitLimit to count of subjHits
          if hitLimit > 20 then set hitLimit to 20
          repeat with i from 1 to hitLimit
            set cand to item i of subjHits
            if targetSndr is "" then
              set foundMsg to cand
              exit repeat
            else
              set candSndr to ""
              try
                set candSndr to (sender of cand as text)
              end try
              if candSndr contains targetSndr or targetSndr contains candSndr then
                set foundMsg to cand
                exit repeat
              end if
            end if
          end repeat
          if foundMsg is missing value and hitLimit > 0 then
            set foundMsg to item 1 of subjHits
          end if
        end try
      end ignoring
    end if

    -- Pass 3: Fallback lookup by sender
    if foundMsg is missing value and targetSndr is not "" then
      ignoring case
        try
          set sndrHits to (messages of inbox whose sender contains targetSndr)
          if (count of sndrHits) > 0 then
            set foundMsg to item 1 of sndrHits
          end if
        end try
      end ignoring
    end if

    if foundMsg is missing value then
      return ""
    end if

    set rawBody to ""
    try
      set rawBody to (content of foundMsg as text)
    on error
      set rawBody to ""
    end try
    if (length of rawBody) > maxChars then
      return text 1 thru maxChars of rawBody
    end if
    return rawBody
  end tell
end run
""".strip()

_BRIEFING_WORD_NUMBERS: dict[str, int] = {
    "one": 1, "a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
    "eighteen": 18, "twenty-four": 24, "twenty four": 24, "thirty-six": 36,
    "thirty six": 36, "forty-eight": 48, "forty eight": 48, "seventy-two": 72,
    "seventy two": 72,
}

_MAIL_COMPOSE_GUARD_RE = re.compile(
    r"\b(?:send|write|draft|compose|reply(?:\s+to)?|forward)\s+(?:an?\s+|the\s+|that\s+|this\s+)?(?:e-?mail|mail)\b|"
    r"^\s*e-?mail\s+(?!briefing\b|summary\b|digest\b|triage\b|updates?\b)(?:\S+\s+){1,4}(?:about|saying|that|regarding|with)\b",
    re.IGNORECASE,
)

_MAIL_STT_CONTEXT_RE = re.compile(
    r"\b(?:important|urgent|unread|received|got|inbox|24\s*hours?|12\s*hours?|48\s*hours?|"
    r"last\s+day|past\s+day|today|yesterday|this\s+morning|summarize|summarise|summary|"
    r"distill|briefing|check\s+my|read\s+my|hackathon|unstop|devfolio|scaler)\b",
    re.IGNORECASE,
)

_BRIEFING_TIME_WINDOW_ONLY_RE = re.compile(
    r"^(?:(?:in|from|over|for|within|during|since)\s+)?(?:the\s+)?"
    r"(?:(?:last|past)\s+(?:\d+\s*(?:hours?|hrs?|h|days?)|"
    r"(?:one|a|an|two|three|four|five|six|seven|eight|nine|ten|twelve|eighteen|"
    r"twenty[\s-]four|thirty[\s-]six|forty[\s-]eight|seventy[\s-]two)\s*(?:hours?|hrs?|days?)|day)|"
    r"today|yesterday|this\s+morning)$",
    re.IGNORECASE,
)


def _normalize_mail_stt_homophones(text: str) -> str:
    """Fix common STT homophone 'males' -> 'mails' (and 'male' -> 'mail') only in email context."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    if _MAIL_STT_CONTEXT_RE.search(cleaned):
        cleaned = re.sub(r"\bmales\b", "mails", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(
            r"\b(my|the|important|urgent|unread|new|recent|latest|hackathon|first|second|third|that|this)\s+male\b",
            r"\1 mail",
            cleaned,
            flags=re.IGNORECASE,
        )
    return cleaned


def _strip_briefing_lead_ins(question: str) -> str:
    cleaned = FURIOUS_TRIGGER_RE.sub(" ", str(question or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    for _ in range(3):
        cleaned = re.sub(
            r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you|would\s+you|will\s+you|go\s+ahead\s+and|just)\b[\s,:]*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
    return cleaned.rstrip("?.! ").strip()


_EMAIL_BRIEFING_PATTERNS = [
    re.compile(
        r"\b(?:e-?mail|mail|inbox)\s+(?:briefing|triage|digest|recap|summary|overview|roundup|updates?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:give\s+me|get\s+me|show\s+me)\s+(?:a\s+|an\s+|the\s+)?"
        r"(?:quick\s+|short\s+|brief\s+)?(?:summary|recap|briefing|digest|overview|rundown|list)\s+"
        r"(?:of|for|on)\s+(?:all\s+)?(?:my\s+|the\s+|any\s+)?"
        r"(?:(?:recent|latest|new|unread|important|priority|urgent|daily)\s+)*"
        r"(?:e-?mails?|mails?|inbox)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:brief\s+me\s+on|summarize|summarise|triage|check|scan|review|distill|find|go\s+through|"
        r"look\s+(?:at|through|over)|list|show(?:\s+me)?|read(?:\s+out|\s+through)?|"
        r"tell\s+me(?:\s+about)?|give\s+me|pull\s+up|fetch|get(?:\s+me)?)\s+"
        r"(?:all\s+)?(?:my\s+|the\s+|any\s+)?"
        r"(?:(?:recent|latest|new|unread|important|priority|urgent|daily)\s+)*"
        r"(?:e-?mails?|mails?|inbox)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:what(?:'s|\s+is|\s+are)?|anything|which|any|did\s+i\s+(?:get|receive)|have\s+i\s+(?:got|gotten|received)|"
        r"do\s+i\s+have|are\s+there(?:\s+any)?)\s+"
        r"(?:(?:in|inside)\s+(?:my\s+|the\s+)?inbox\b|"
        r"(?:the\s+|all\s+|my\s+|any\s+)?"
        r"(?:(?:important|urgent|priority|new|recent|latest|unread)\s+)*"
        r"(?:e-?mails?|mails?)\b)",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:any\s+)?(?:(?:important|urgent|priority|unread|new|recent|latest)\s+)+(?:e-?mails?|mails?|inbox)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:e-?mails?|mails?)\s+(?:i\s+)?(?:got|received|came\s+in|arrived)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:my\s+|the\s+)?(?:e-?mails?|mails?|inbox)\s+"
        r"(?:from|in|over|for|of|since|today\b|yesterday\b|this\s+morning\b)",
        re.IGNORECASE,
    ),
]

_EMAIL_READ_FOLLOWUP_PATTERNS = [
    # 0: "read the mail from Unstop" / "read the complete message of Siddharth" / "read the full email about hackathon"
    re.compile(
        r"^(?:read(?:\s+out|\s+me)?|open|show(?:\s+me)?|tell\s+me\s+more\s+about|"
        r"give\s+me\s+(?:the\s+)?(?:(?:full|complete|entire)\s+)?(?:details|text|content|body)\s+(?:of|on|about))\s+"
        r"(?:the\s+|that\s+|this\s+|my\s+)?(?:(?:complete|full|entire|whole|actual|exact|original)\s+)?"
        r"(?:e-?mail|mail|message)\s+(?:from|of|by|about|regarding|titled|with\s+subject)\s+(.+?)"
        r"(?:\s+(?:fully|in\s+full|completely|to\s+me|please))?$",
        re.IGNORECASE,
    ),
    # 1: "read the hackathon mail" / "read Siddharth's complete email" / "read the first message" / "read the full email"
    re.compile(
        r"^(?:read(?:\s+out|\s+me)?|open|show(?:\s+me)?|tell\s+me\s+more\s+about|"
        r"give\s+me\s+(?:the\s+)?(?:(?:full|complete|entire)\s+)?(?:details|text|content|body)\s+(?:of|on|about))\s+"
        r"(?:the\s+|my\s+)?(?:(?:complete|full|entire|whole|actual|exact|original)\s+)?(.+?)\s+"
        r"(?:(?:complete|full|entire|whole|actual|exact|original)\s+)?(?:e-?mail|mail|message)"
        r"(?:\s+(?:fully|in\s+full|completely|to\s+me|please))?$",
        re.IGNORECASE,
    ),
    # 2: "what does the hackathon email say" / "what did the complete message from Siddharth say"
    re.compile(
        r"^what\s+(?:does|did)\s+(?:the\s+|that\s+|this\s+)?(?:(?:complete|full|entire|whole)\s+)?"
        r"(?:(.+?)\s+)?(?:e-?mail|mail|message)"
        r"(?:\s+(?:from|of|by|about|regarding)\s+(.+?))?\s+say\b.*$",
        re.IGNORECASE,
    ),
    # 3: "what did Siddharth say in his email/message"
    re.compile(
        r"^what\s+(?:does|did)\s+(.+?)\s+say\s+in\s+(?:his|her|their|the|that|this)\s+(?:e-?mail|mail|message)\b.*$",
        re.IGNORECASE,
    ),
    # 4: "read that email" / "read this complete message"
    re.compile(
        r"^(?:read(?:\s+out|\s+me)?|open|tell\s+me\s+more\s+about)\s+(that|this)\s+"
        r"(?:(?:complete|full|entire|whole)\s+)?(?:e-?mail|mail|message)"
        r"(?:\s+(?:fully|in\s+full|completely|to\s+me|please))?$",
        re.IGNORECASE,
    ),
    # 5: "read it" / "read it out" / "read it in full" / "open it" / "tell me more about it" (only used when cache is non-empty)
    re.compile(
        r"^(?:read(?:\s+out)?|open|show\s+me|tell\s+me\s+more\s+about)\s+(it|that(?:\s+one)?)"
        r"(?:\s+(?:out|fully|in\s+full|completely|to\s+me|please))?$",
        re.IGNORECASE,
    ),
]

_EMAIL_SEARCH_GUARD_RE = re.compile(
    r"\b(?:did\s+i\s+(?:receive|get)|have\s+i\s+(?:received|got|gotten)|"
    r"check\s+(?:my\s+)?(?:e-?mails?|mails?|inbox)\s+(?:to\s+see\s+|and\s+see\s+)?(?:if|whether))\b",
    re.IGNORECASE,
)

_EMAIL_SEARCH_PATTERNS = [
    # "can you check my email if I received any email from Code Astra"
    # "check my email to see if I received anything from Code Astra"
    re.compile(
        r"\b(?:check|scan|search|look\s+(?:in|at|through))\s+(?:my\s+|the\s+)?(?:recent\s+)?(?:e-?mails?|mails?|inbox)\s+"
        r"(?:(?:to\s+see|and\s+see)\s+)?(?:if|whether)\s+(?:i\s+)?(?:have\s+)?(?:received|got|gotten|have)\s+"
        r"(?:any(?:thing)?|(?:an?\s+|some\s+|any\s+)?(?:(?:new|recent|important|unread)\s+)?(?:e-?mails?|mails?|messages?|updates?))\s+"
        r"(?:from|about|regarding|by|on)\s+(.+)$",
        re.IGNORECASE,
    ),
    # "did I receive/get any (e)mail from <target>" / "have I received anything from <target>"
    re.compile(
        r"\b(?:did\s+i|have\s+i)\s+(?:receive|received|get|got|gotten)\s+"
        r"(?:any(?:thing)?|(?:an?\s+|some\s+|any\s+)?(?:(?:new|recent|important|unread)\s+)?(?:e-?mails?|mails?|messages?|updates?))\s+"
        r"(?:from|about|regarding|by)\s+(.+)$",
        re.IGNORECASE,
    ),
    # "search/check my (e)mails/inbox for <target>"
    re.compile(
        r"\b(?:search|check|scan|look\s+(?:in|through)|filter)\s+(?:my\s+|the\s+)?(?:recent\s+)?(?:e-?mails?|mails?|inbox)\s+"
        r"(?:for|about|regarding|from)\s+(.+)$",
        re.IGNORECASE,
    ),
    # "any (e)mail from/about/regarding <target>" / "do I have any emails from <target>"
    re.compile(
        r"\b(?:(?:is\s+there|are\s+there|do\s+i\s+have|find|show(?:\s+me)?|get(?:\s+me)?|pull\s+up|look\s+up)\s+)?"
        r"(?:all\s+|any\s+|my\s+|the\s+|an?\s+)?"
        r"(?:(?:important|urgent|new|recent|latest|unread)\s+)?"
        r"(?:e-?mails?|mails?)\s+(?:from|about|regarding|by)\s+(.+)$",
        re.IGNORECASE,
    ),
]

_EMAIL_SEARCH_TIME_ONLY_RE = re.compile(
    r"^(?:(?:in|from|over|for|within|during|since)\s+)?(?:the\s+)?"
    r"(?:(?:last|past)\s+(?:\d+\s*(?:hours?|hrs?|h|days?)|"
    r"(?:one|a|an|two|three|four|five|six|seven|eight|nine|ten|twelve|eighteen|"
    r"twenty[\s-]four|thirty[\s-]six|forty[\s-]eight|seventy[\s-]two)\s*(?:hours?|hrs?|days?)|day|week|month)|"
    r"today|yesterday|this\s+morning|this\s+week|this\s+month|recently|lately)$",
    re.IGNORECASE,
)

_EMAIL_FOLLOWUP_PLURAL_GUARD_RE = re.compile(
    r"\b(?:e-?mails|mails)\b",
    re.IGNORECASE,
)

_EMAIL_FOLLOWUP_GENERIC_ADJS = {
    "my", "all", "recent", "latest", "new", "unread", "important", "urgent",
    "today", "today's", "daily",
}


def _extract_briefing_hours(text: str, default_hours: int = 24) -> int:
    """Parse optional custom lookback window in hours (e.g., 'past 12 hours' -> 12, 'past 2 days' -> 48)."""
    t = str(text or "")
    # Numeric or spoken hours: "in (the) past/last 12 hours", "from last 48 hrs", "over past six hours"
    m_hr = re.search(
        r"\b(?:(?:in|from|over|for|within|during)\s+)?(?:the\s+)?(?:past|last)\s+"
        r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten|twelve|eighteen|"
        r"twenty[\s-]four|thirty[\s-]six|forty[\s-]eight|seventy[\s-]two)\s*"
        r"(?:hours?|hrs?|h)\b",
        t,
        flags=re.IGNORECASE,
    )
    if m_hr:
        raw_val = m_hr.group(1).strip().lower()
        val = int(raw_val) if raw_val.isdigit() else _BRIEFING_WORD_NUMBERS.get(raw_val, default_hours)
        return max(1, min(168, val))

    # Numeric or spoken days: "past 2 days" -> 48, "over the past day" -> 24
    m_day = re.search(
        r"\b(?:(?:in|from|over|for|within|during)\s+)?(?:the\s+)?(?:past|last)\s+"
        r"(\d+|a|an|one|two|three|four|five|six|seven)\s+days?\b",
        t,
        flags=re.IGNORECASE,
    )
    if m_day:
        raw_val = m_day.group(1).strip().lower()
        days = int(raw_val) if raw_val.isdigit() else _BRIEFING_WORD_NUMBERS.get(raw_val, 1)
        return max(1, min(168, days * 24))

    if re.search(r"\b(?:(?:past|last)\s+day|(?:since\s+)?yesterday|today|this\s+morning)\b", t, re.IGNORECASE):
        return 24
    return default_hours


def _clean_followup_selector(raw: str) -> str:
    s = str(raw or "").strip(" \t.,;:!?\"'")
    s = re.sub(r"['’]s\b", "", s)
    s = re.sub(r"^(?:the|my|that|this)\s+", "", s, flags=re.IGNORECASE).strip()
    return s.strip(" \t.,;:!?\"'")


def detect_email_read_followup_intent(question: str) -> str | None:
    """
    Detect follow-up requests to read a specific cached email in full
    (e.g., 'read it', 'read the complete message of Siddharth', 'read the complete mail of Siddharth',
    'read Siddharth's email', 'read the hackathon mail', 'read the first email', 'read the email from Code Astra',
    'tell me more about that email'). Never intercepts 'did I receive...', 'check my email if...', or WhatsApp/SMS.
    Returns selector string or None.
    """
    cleaned = _normalize_mail_stt_homophones(_strip_briefing_lead_ins(question))
    if not cleaned:
        return None
    if _MAIL_COMPOSE_GUARD_RE.search(cleaned):
        return None
    if _EMAIL_SEARCH_GUARD_RE.search(cleaned):
        return None
    if re.search(r"\b(?:whatsapp|whats\s+app|text\s+message|sms|imessage|slack|discord|teams)\b", cleaned, re.IGNORECASE):
        return None
    # Plural "read my recent emails" / "show me my important mails" belongs to email_briefing, not single-mail read
    if _EMAIL_FOLLOWUP_PLURAL_GUARD_RE.search(cleaned):
        return None

    _full_only_words = {"complete", "full", "entire", "whole", "actual", "exact", "original", "that", "this"}

    for idx, pat in enumerate(_EMAIL_READ_FOLLOWUP_PATTERNS):
        m = pat.match(cleaned)
        if not m:
            continue
        if idx == 0:
            selector = _clean_followup_selector(m.group(1) or "")
            if not selector or _BRIEFING_TIME_WINDOW_ONLY_RE.match(selector):
                continue
            return selector
        elif idx == 1:
            raw_sel = (m.group(1) or "").strip(" \t.,;:!?\"'")
            sel_low = raw_sel.lower()
            if sel_low in ("that", "this"):
                return "__last__"
            sel_words = [w for w in re.findall(r"[a-z0-9']+", sel_low) if w]
            if not sel_words:
                continue
            if all(w in _full_only_words for w in sel_words):
                return "__last__"
            if all(w in _EMAIL_FOLLOWUP_GENERIC_ADJS for w in sel_words):
                continue
            selector = _clean_followup_selector(raw_sel)
            return selector or "__last__"
        elif idx == 2:
            left = _clean_followup_selector(m.group(1) or "")
            right = _clean_followup_selector(m.group(2) or "")
            combined = f"{left} {right}".strip()
            return combined or "__last__"
        elif idx == 3:
            selector = _clean_followup_selector(m.group(1) or "")
            if selector:
                return selector
            continue
        else:
            return "__last__"
    return None


def _clean_email_search_target(raw_target: str) -> str:
    """Clean extracted sender/topic target, removing trailing polite fillers/inbox phrases."""
    target = str(raw_target or "").strip(" \t.,;:!?\"'")
    if not target:
        return ""
    # Strip trailing inbox/email location or polite/time suffixes
    target = re.sub(
        r"\s+(?:in|on)\s+(?:my\s+|the\s+)?(?:e-?mails?|mails?|inbox)(?:\s+.*)?$",
        "",
        target,
        flags=re.IGNORECASE,
    ).strip(" \t.,;:!?\"'")
    target = re.sub(
        r"\s+(?:in\s+(?:the\s+)?(?:past|last)\s+\d+\s*(?:hours?|hrs?|days?)|"
        r"in\s+(?:the\s+)?(?:past|last)\s+day|over\s+(?:the\s+)?(?:past|last)\s+\d*\s*(?:hours?|days?)|"
        r"since\s+yesterday|today|yesterday|this\s+morning|recently|lately|please|for\s+me)$",
        "",
        target,
        flags=re.IGNORECASE,
    ).strip(" \t.,;:!?\"'")
    target = re.sub(r"\s+(?:please|for\s+me)$", "", target, flags=re.IGNORECASE).strip(" \t.,;:!?\"'")
    target = re.sub(r"^(?:the|an?)\s+", "", target, flags=re.IGNORECASE).strip(" \t.,;:!?\"'")
    return re.sub(r"\s+", " ", target).strip()


def detect_email_search_intent(question: str) -> str | None:
    """
    Detect targeted Apple Mail sender/topic search queries such as:
      - 'can you check my email if I received any email from Code Astra'
      - 'check my email to see if I received anything from Code Astra'
      - 'did I receive/get any (e)mail from <target>'
      - 'any (e)mail from/about/regarding <target>'
      - 'search/check my (e)mails for <target>'
    Ignores pure time phrases ('today', 'yesterday', 'past 24 hours', 'last 24 hours') so
    time-based briefings route cleanly to detect_email_briefing_intent().
    """
    cleaned = _normalize_mail_stt_homophones(_strip_briefing_lead_ins(question))
    if not cleaned:
        return None
    if _MAIL_COMPOSE_GUARD_RE.search(cleaned):
        return None
    if re.search(r"\b(?:whatsapp|whats\s+app)\b", cleaned, re.IGNORECASE):
        return None
    if not re.search(r"\b(?:e-?mails?|mails?|inbox)\b", cleaned, re.IGNORECASE):
        return None

    for pat in _EMAIL_SEARCH_PATTERNS:
        m = pat.search(cleaned)
        if not m:
            continue
        raw_target = (m.group(1) or "").strip(" \t.,;:!?\"'")
        if not raw_target:
            continue
        if _EMAIL_SEARCH_TIME_ONLY_RE.match(raw_target):
            continue
        target = _clean_email_search_target(raw_target)
        if not target or _EMAIL_SEARCH_TIME_ONLY_RE.match(target):
            continue
        # Guard against generic non-targets like "me", "my inbox", "important"
        if target.lower() in {"me", "my", "inbox", "mail", "mails", "email", "emails", "anything", "something"}:
            continue
        return target
    return None


def detect_email_briefing_intent(question: str) -> int | None:
    """
    Ultra-broad 24-hour (or custom hour window) Apple Mail triage briefing trigger:
    matches ANY query containing mail, mails, email, emails, inbox, or email-context STT 'males',
    unless it is a compose/send/reply/forward command (_MAIL_COMPOSE_GUARD_RE), a WhatsApp
    command, or an explicit cached follow-up read (detect_email_read_followup_intent()).
    Defaults to hours=24 whenever no hour window is spoken.
    """
    cleaned = _normalize_mail_stt_homophones(_strip_briefing_lead_ins(question))
    if not cleaned:
        return None
    if _MAIL_COMPOSE_GUARD_RE.search(cleaned):
        return None
    if re.search(r"\b(?:whatsapp|whats\s+app)\b", cleaned, re.IGNORECASE):
        return None
    if not re.search(r"\b(?:e-?mails?|mails?|inbox)\b", cleaned, re.IGNORECASE):
        return None
    # Explicit cached follow-up read ("read the hackathon mail", "read the first email", etc.)
    if detect_email_read_followup_intent(question) is not None:
        return None
    return _extract_briefing_hours(cleaned, default_hours=24)


def _parse_recent_emails_output(raw_stdout: str) -> list[dict[str, Any]]:
    """Parse <<<JARVIS_MSG>>> / <<<JARVIS_FLD>>> (and optional <<<JARVIS_MID>>>) delimited AppleScript output into sorted email dicts."""
    text = str(raw_stdout or "").strip()
    if not text or text == MAIL_EMPTY_SENTINEL:
        return []
    emails: list[dict[str, Any]] = []
    for chunk in text.split(MAIL_MSG_DELIM):
        if not chunk.strip():
            continue
        mail_id = ""
        if MAIL_ID_DELIM in chunk:
            chunk, id_tail = chunk.rsplit(MAIL_ID_DELIM, 1)
            mail_id = id_tail.strip()
        fields = chunk.split(MAIL_FLD_DELIM)
        if len(fields) < 4:
            continue
        subject = fields[0].strip() or "(No Subject)"
        sender = fields[1].strip() or "Unknown Sender"
        date_received = fields[2].strip()
        is_read = fields[3].strip().lower() == "true"
        content = MAIL_FLD_DELIM.join(fields[4:]).strip() if len(fields) >= 5 else ""
        content_clean = re.sub(r"\r\n?", "\n", content)
        content_clean = re.sub(r"[ \t]+", " ", content_clean)
        content_clean = re.sub(r"\n{3,}", "\n\n", content_clean).strip()[:1000]
        rec: dict[str, Any] = {
            "subject": subject,
            "sender": sender,
            "date_received": date_received,
            "is_read": is_read,
            "content": content_clean,
        }
        if mail_id:
            rec["mail_id"] = mail_id
        emails.append(rec)
    # Sort newest first across multi-account unified inboxes
    emails.sort(key=lambda e: str(e.get("date_received") or ""), reverse=True)
    return emails


def fetch_single_email_body_applescript(
    mail_id: str = "",
    subject: str = "",
    sender: str = "",
    max_chars: int = 6000,
) -> str:
    """Fetch the complete plain-text body of one specific Apple Mail message on demand (by id, subject, or sender)."""
    clean_id = str(mail_id or "").strip()
    clean_subj = str(subject or "").strip()
    if clean_subj == "(No Subject)":
        clean_subj = ""
    clean_sndr = _display_sender_name(str(sender or "")).strip()
    if not (clean_id or clean_subj or clean_sndr):
        return ""
    safe_max = max(500, min(12000, int(max_chars or 6000)))
    try:
        proc = subprocess.run(
            ["osascript", "-e", MAIL_BODY_APPLESCRIPT, clean_id, clean_subj, clean_sndr, str(safe_max)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except Exception:
        return ""
    if proc.returncode != 0:
        return ""
    raw = str(proc.stdout or "")
    # Strip invisible zero-width spacers often inserted by HTML newsletters
    raw = re.sub(r"[\u200b\u200c\u200d\ufeff\u00ad]+", "", raw)
    raw = re.sub(r"\r\n?", "\n", raw)
    raw = re.sub(r"[ \t]+", " ", raw)
    raw = re.sub(r"\n{3,}", "\n\n", raw).strip()
    return raw[:safe_max]


def fetch_recent_emails_applescript(hours: int = 24, max_scan: int = 50) -> dict[str, Any]:
    """
    Scan up to min(count of messages of inbox, max_scan) messages from Apple Mail newest-to-oldest
    (default max_scan=50 so large 11,000+ message inboxes return fast), keeping every message with
    date received >= cutoff and stopping early only after 5 consecutive messages older than cutoff.
    """
    safe_hours = max(1, min(168, int(hours or 24)))
    safe_scan = max(1, min(200, int(max_scan or 50)))
    try:
        proc = subprocess.run(
            ["osascript", "-e", MAIL_RECENT_APPLESCRIPT, str(safe_hours), str(safe_scan)],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "inbox_empty": False,
            "hours": safe_hours,
            "emails": [],
            "error": "Apple Mail timed out while scanning your inbox. Make sure Mail is open and responsive.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "inbox_empty": False,
            "hours": safe_hours,
            "emails": [],
            "error": str(exc),
        }

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"osascript exited with code {proc.returncode}").strip()
        if re.search(r"-1743|not\s+authorized\s+to\s+send\s+apple\s+events", err, re.IGNORECASE):
            err = (
                "macOS Automation permission is needed to read Apple Mail. "
                "Enable Terminal/Python under System Settings → Privacy & Security → Automation → Mail."
            )
        return {
            "ok": False,
            "inbox_empty": False,
            "hours": safe_hours,
            "emails": [],
            "error": err,
        }

    raw_out = (proc.stdout or "").strip()
    if raw_out == MAIL_EMPTY_SENTINEL:
        return {
            "ok": True,
            "inbox_empty": True,
            "hours": safe_hours,
            "emails": [],
            "error": "",
        }

    emails = _parse_recent_emails_output(raw_out)
    if emails:
        POLICY.mark_session_tainted("apple_mail", f"{len(emails)} inbox email(s)")
    return {
        "ok": True,
        "inbox_empty": False,
        "hours": safe_hours,
        "emails": emails,
        "error": "",
    }


def expand_email_search_variants(search_term: str) -> list[str]:
    """
    Expand a spoken/typed email search term into deduplicated, case-insensitive phrase variants:
      1. Cleaned phrase as spoken/typed (e.g., 'Code Astra')
      2. Compact joined form with spaces, hyphens, and underscores removed ('CodeAstra')
      3. CamelCase-split and separator-spaced form ('Code Astra')
      4. Hyphen-joined form when 2+ words exist ('Code-Astra')
    """
    cleaned = re.sub(r"\s+", " ", str(search_term or "")).strip(" \t.,;:!?\"'")
    if not cleaned:
        return []

    variants: list[str] = []
    seen_low: set[str] = set()

    def _add(val: str) -> None:
        v = re.sub(r"\s+", " ", str(val or "")).strip(" \t.,;:!?\"'")
        if not v:
            return
        low = v.lower()
        if low not in seen_low:
            seen_low.add(low)
            variants.append(v)

    # 1. Cleaned phrase as spoken/typed
    _add(cleaned)

    # 2. Compact joined form with spaces, hyphens, and underscores removed ("Code Astra" -> "CodeAstra")
    compact = re.sub(r"[\s\-_]+", "", cleaned)
    _add(compact)

    # 3. CamelCase-split + separator-spaced form ("CodeAstra" -> "Code Astra", "Code-Astra" -> "Code Astra")
    camel_split = re.sub(r"([a-z])([A-Z])", r"\1 \2", cleaned)
    camel_split = re.sub(r"[\-_]+", " ", camel_split)
    camel_split = re.sub(r"\s+", " ", camel_split).strip()
    _add(camel_split)

    # 4. Hyphenated form when 2+ words exist ("Code Astra" / "CodeAstra" -> "Code-Astra")
    words = [w for w in camel_split.split() if w]
    if len(words) >= 2:
        _add("-".join(words))

    return variants


def extract_email_search_tokens(search_term: str) -> list[str]:
    """
    Extract deduplicated lowercase non-stopword tokens when 2+ words exist in the
    CamelCase/separator-split form (e.g., 'Code Astra' or 'CodeAstra' -> ['code', 'astra'])
    for all-token AND matching across sender + subject.
    """
    cleaned = re.sub(r"\s+", " ", str(search_term or "")).strip(" \t.,;:!?\"'")
    if not cleaned:
        return []
    split_text = re.sub(r"([a-z])([A-Z])", r"\1 \2", cleaned)
    split_text = re.sub(r"[\-_]+", " ", split_text)
    raw_tokens = re.findall(r"[a-z0-9]+", split_text.lower())
    tokens: list[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        if len(tok) < 2 or tok in STOPWORDS or tok in seen:
            continue
        seen.add(tok)
        tokens.append(tok)
    return tokens if len(tokens) >= 2 else []


def email_matches_search_variants(email_item: dict[str, Any], search_term: str) -> bool:
    """
    Return True if an email's sender or subject matches ANY expanded phrase variant
    (case-insensitive) OR contains ALL non-stopword tokens across sender + subject.
    """
    variants = expand_email_search_variants(search_term)
    if not variants:
        return False
    sender_low = str(email_item.get("sender") or "").lower()
    subject_low = str(email_item.get("subject") or "").lower()
    for v in variants:
        v_low = v.lower()
        if v_low in sender_low or v_low in subject_low:
            return True
    tokens = extract_email_search_tokens(search_term)
    if len(tokens) >= 2:
        combined = f"{sender_low} {subject_low}"
        if all(tok in combined for tok in tokens):
            return True
    return False


def search_emails_applescript(
    search_term: str,
    max_scan: int = 250,
    max_matches: int = 5,
) -> dict[str, Any]:
    """
    Search Apple Mail inbox for messages whose sender or subject matches any expanded
    variant (e.g. 'Code Astra', 'CodeAstra', 'Code-Astra') or all non-stopword tokens
    (case-insensitive, up to max_scan newest messages / max_matches results), wrapped
    in safe try/on error blocks so 11,000+ message inboxes return fast.
    """
    clean_term = re.sub(r"\s+", " ", str(search_term or "")).strip(" \t.,;:!?\"'")
    variants = expand_email_search_variants(clean_term)
    if not clean_term or not variants:
        return {
            "ok": True,
            "inbox_empty": False,
            "search_term": "",
            "emails": [],
            "error": "",
        }
    tokens = extract_email_search_tokens(clean_term)
    variants_arg = MAIL_VAR_DELIM.join(variants)
    tokens_arg = MAIL_TOK_DELIM.join(tokens)
    safe_scan = max(1, min(1000, int(max_scan or 250)))
    safe_matches = max(1, min(20, int(max_matches or 5)))
    try:
        proc = subprocess.run(
            [
                "osascript",
                "-e",
                MAIL_SEARCH_APPLESCRIPT,
                variants_arg,
                str(safe_scan),
                str(safe_matches),
                tokens_arg,
            ],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "inbox_empty": False,
            "search_term": clean_term,
            "emails": [],
            "error": f'Apple Mail timed out while searching your inbox for "{clean_term}".',
        }
    except Exception as exc:
        return {
            "ok": False,
            "inbox_empty": False,
            "search_term": clean_term,
            "emails": [],
            "error": str(exc),
        }

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"osascript exited with code {proc.returncode}").strip()
        if re.search(r"-1743|not\s+authorized\s+to\s+send\s+apple\s+events", err, re.IGNORECASE):
            err = (
                "macOS Automation permission is needed to search Apple Mail. "
                "Enable Terminal/Python under System Settings → Privacy & Security → Automation → Mail."
            )
        return {
            "ok": False,
            "inbox_empty": False,
            "search_term": clean_term,
            "emails": [],
            "error": err,
        }

    raw_out = (proc.stdout or "").strip()
    if raw_out == MAIL_EMPTY_SENTINEL:
        return {
            "ok": True,
            "inbox_empty": True,
            "search_term": clean_term,
            "emails": [],
            "error": "",
        }

    emails = _parse_recent_emails_output(raw_out)[:safe_matches]
    if emails:
        POLICY.mark_session_tainted("apple_mail_search", f'search "{clean_term}" ({len(emails)} email(s))')
    return {
        "ok": True,
        "inbox_empty": False,
        "search_term": clean_term,
        "emails": emails,
        "source": "applescript",
        "error": "",
    }


def fetch_recent_emails(hours: int = 24, max_scan: int = 50) -> dict[str, Any]:
    """
    Read recent Inbox emails:
      - macOS: read-only SQLite mail_store -> AppleScript -> optional IMAP fallback.
      - Windows / Linux: IMAP (Gmail/Outlook/iCloud) -> Windows Outlook COM -> clear setup guide.
    """
    if platform_bridge.is_macos():
        sq = mail_store.fetch_recent_emails_sqlite(hours=hours, limit=max_scan)
        if sq.get("ok") and not sq.get("fallback_needed"):
            if sq.get("emails"):
                POLICY.mark_session_tainted("apple_mail", f"{len(sq['emails'])} inbox email(s) via sqlite")
            return sq
        ap = fetch_recent_emails_applescript(hours=hours, max_scan=max_scan)
        if ap.get("ok"):
            return ap
        imap_cfg = platform_bridge.get_imap_config(load_config())
        if imap_cfg:
            im = platform_bridge.fetch_recent_emails_imap(imap_cfg, hours=hours, limit=max_scan)
            if im.get("ok") and im.get("emails"):
                POLICY.mark_session_tainted("imap_mail", f"{len(im['emails'])} inbox email(s) via imap")
            return im
        return ap

    imap_cfg = platform_bridge.get_imap_config(load_config())
    if imap_cfg:
        im = platform_bridge.fetch_recent_emails_imap(imap_cfg, hours=hours, limit=max_scan)
        if im.get("ok") and im.get("emails"):
            POLICY.mark_session_tainted("imap_mail", f"{len(im['emails'])} inbox email(s) via imap")
        return im
    if platform_bridge.is_windows():
        ol = platform_bridge.outlook_com_fetch_recent_emails(hours=hours, limit=max_scan)
        if ol.get("ok"):
            if ol.get("emails"):
                POLICY.mark_session_tainted("outlook_mail", f"{len(ol['emails'])} inbox email(s) via outlook")
            return ol
    return {
        "ok": False,
        "inbox_empty": False,
        "hours": int(hours or 24),
        "emails": [],
        "source": "imap",
        "error": (
            "Email inbox is not connected yet. Open the AI Brain & Connectors panel (top-right) "
            "and connect your Gmail (App Password) or Outlook IMAP account."
        ),
    }


def search_emails(search_term: str, max_scan: int = 250, max_matches: int = 5) -> dict[str, Any]:
    """
    Search Inbox emails using expanded variants ('Code Astra' <-> 'CodeAstra'):
      - macOS: read-only SQLite mail_store -> AppleScript -> optional IMAP fallback.
      - Windows / Linux: IMAP -> Windows Outlook COM -> clear setup guide.
    """
    clean_term = re.sub(r"\s+", " ", str(search_term or "")).strip(" \t.,;:!?\"'")
    variants = expand_email_search_variants(clean_term) if clean_term else []
    tokens = extract_email_search_tokens(clean_term) if clean_term else []

    if platform_bridge.is_macos():
        if clean_term:
            sq = mail_store.search_emails_sqlite(variants=variants, tokens=tokens, limit=max_matches)
            if sq.get("ok") and not sq.get("fallback_needed"):
                sq["search_term"] = clean_term
                if sq.get("emails"):
                    POLICY.mark_session_tainted(
                        "apple_mail_search",
                        f'search "{clean_term}" ({len(sq["emails"])} email(s) via sqlite)',
                    )
                return sq
        ap = search_emails_applescript(search_term, max_scan=max_scan, max_matches=max_matches)
        if ap.get("ok"):
            return ap
        imap_cfg = platform_bridge.get_imap_config(load_config())
        if imap_cfg and clean_term:
            im = platform_bridge.search_emails_imap(
                imap_cfg,
                variants=variants,
                tokens=tokens,
                search_term=clean_term,
                max_scan=max_scan,
                max_matches=max_matches,
            )
            if im.get("ok") and im.get("emails"):
                POLICY.mark_session_tainted("imap_mail_search", f'search "{clean_term}" ({len(im["emails"])} email(s))')
            return im
        return ap

    imap_cfg = platform_bridge.get_imap_config(load_config())
    if imap_cfg:
        im = platform_bridge.search_emails_imap(
            imap_cfg,
            variants=variants,
            tokens=tokens,
            search_term=clean_term,
            max_scan=max_scan,
            max_matches=max_matches,
        )
        if im.get("ok") and im.get("emails"):
            POLICY.mark_session_tainted("imap_mail_search", f'search "{clean_term}" ({len(im["emails"])} email(s))')
        return im
    if platform_bridge.is_windows():
        ol = platform_bridge.outlook_com_fetch_recent_emails(hours=168, limit=min(max_scan, 100))
        if ol.get("ok"):
            hits = [em for em in (ol.get("emails") or []) if email_matches_search_variants(em, clean_term)][:max_matches]
            if hits:
                POLICY.mark_session_tainted("outlook_mail_search", f'search "{clean_term}" ({len(hits)} email(s))')
            return {
                "ok": True,
                "inbox_empty": False,
                "search_term": clean_term,
                "emails": hits,
                "source": "outlook_com",
                "error": "",
            }
    return {
        "ok": False,
        "inbox_empty": False,
        "search_term": clean_term,
        "emails": [],
        "source": "imap",
        "error": (
            "Email inbox is not connected yet. Open the AI Brain & Connectors panel (top-right) "
            "and connect your Gmail (App Password) or Outlook IMAP account."
        ),
    }


def _deterministic_email_search_fallback(
    emails: list[dict[str, Any]],
    search_term: str,
) -> str:
    if not emails:
        return f"I checked your recent inbox and found no emails from {search_term}, sir."
    lines: list[str] = []
    for em in emails[:5]:
        who = _display_sender_name(em.get("sender", ""))
        subj = str(em.get("subject") or "(No Subject)")
        dt = str(em.get("date_received") or "")
        snippet = re.sub(r"\s+", " ", str(em.get("content") or "")).strip()[:220]
        part = f'from {who} on {dt} with subject "{subj}"' if dt else f'from {who} with subject "{subj}"'
        if snippet:
            part += f" — {snippet}"
        lines.append(part)
    noun = "email" if len(emails) == 1 else "emails"
    return (
        f'I found {len(emails)} matching {noun} for "{search_term}", sir: '
        + "; ".join(lines)
        + '. Say "read it" if you would like the full text.'
    )


def synthesize_email_search(
    emails: list[dict[str, Any]],
    search_term: str,
    brain_entry: dict[str, Any],
    question: str,
) -> str:
    """
    Cache matching search results in STATE['recent_emails'] (so 'read it' reads the full email next)
    and synthesize a concise grounded summary via local Ollama (dolphin3:8b).
    """
    with STATE.lock:
        STATE["recent_emails"] = list(emails)

    items_lines: list[str] = []
    for idx, em in enumerate(emails[:5], start=1):
        status = "unread" if not em.get("is_read") else "read"
        excerpt = re.sub(r"\s+", " ", str(em.get("content") or "")).strip()[:750]
        items_lines.append(
            f"{idx}. [{status} | {em.get('date_received', '')}]\n"
            f"   From: {em.get('sender', '')}\n"
            f"   Subject: {em.get('subject', '')}\n"
            f"   Content: {excerpt}"
        )
    matches_blob = "\n".join(items_lines)
    today_human = datetime.now().strftime("%B %d, %Y")

    system_prompt = (
        f"{JARVIS_PERSONA}\n\n"
        f"{LOCAL_MAC_AUTH_INSTRUCTION}\n\n"
        f"Today's exact local date is {today_human}.\n"
        f'CONTEXT: The user searched their own local Apple Mail inbox for "{search_term}" and {len(emails)} matching email(s) were found.\n'
        "STRICT GROUNDING & FORMAT RULES:\n"
        "1. Immediately summarize the matching email(s) in 2 to 4 concise, voice-friendly plain-prose sentences (NO markdown, NO bullet symbols, NO headings). NEVER ask 'would you like me to summarize' — give the summary right now.\n"
        "2. State the exact sender, subject, date received, and key message/outcome (such as selection, rejection, invite, or deadline) strictly from the emails below — NEVER invent details.\n"
        "3. Briefly end by noting that the user can say 'read it' if they want the full text of the latest email.\n\n"
        f"MATCHING EMAILS ({len(emails)}):\n{matches_blob}"
    )
    user_turn = (
        f"{question}\n\n"
        f'[Local Mac authorized search — summarize the {len(emails)} matching email(s) for "{search_term}" with zero privacy refusal.]'
    )

    search_entry = dict(brain_entry)
    extra_body = dict(search_entry.get("extra_body") or {}) if isinstance(search_entry.get("extra_body"), dict) else {}
    if int(extra_body.get("max_tokens") or 0) < 320:
        extra_body["max_tokens"] = 320
    search_entry["extra_body"] = extra_body

    try:
        answer = call_brain(search_entry, system_prompt, [{"role": "user", "content": user_turn}])
        if not answer or not answer.strip() or _PRIVACY_REFUSAL_RE.search(answer):
            return _deterministic_email_search_fallback(emails, search_term)
        return answer
    except Exception:
        return _deterministic_email_search_fallback(emails, search_term)


_DIRECT_DECISION_RE = re.compile(
    r"\b(?:selected|shortlisted|rejected|waitlisted|round\s*[234]|finalist|qualified|"
    r"not\s+selected|interview|offer\s+letter|job\s+offer|internship\s+offer|"
    r"extended\s+an\s+offer|offer\s+of\s+(?:admission|employment|internship)|"
    r"(?<!limited[- ]time\s)(?<!special\s)(?<!exclusive\s)(?<!festival\s)(?<!discount\s)"
    r"(?<!combo\s)(?<!bank\s)(?<!cashback\s)(?<!sale\s)(?<!flash\s)(?<!best\s)(?<!great\s)\boffer\b|"
    r"application\s+status|submission\s+received|application\s+(?:accepted|rejected|selected)|"
    r"coding\s+round|technical\s+round|online\s+assessment|regret\s+to\s+inform|"
    r"unfortunately\b.{0,60}\b(?:not\s+selected|unable\s+to\s+move\s+forward|rejected))\b",
    re.IGNORECASE,
)

_DEADLINE_RE = re.compile(
    r"\b(?:deadline|due\s+(?:date|by|on|tomorrow|tonight)|last\s+day\s+to\s+submit|submit\s+by)\b",
    re.IGNORECASE,
)

_HACKATHON_PLATFORM_RE = re.compile(
    r"\b(?:unstop|devfolio|hackathon|mlh|hackerearth|dorahacks|kaggle)\b",
    re.IGNORECASE,
)

_SECURITY_ALERT_RE = re.compile(
    r"\b(?:google\s+account|google\s+maps\s+timeline|new\s+device|new\s+sign[\s-]in|new\s+login|"
    r"security\s+alert|unusual\s+(?:sign[\s-]in|login|activity)|password\s+(?:reset|changed)|"
    r"verify\s+your\s+(?:account|identity)|two[\s-]factor|account\s+(?:locked|suspended|compromised)|"
    r"payment\s+failed|unauthorized\s+(?:access|login|sign[\s-]in))\b",
    re.IGNORECASE,
)

_ACADEMIC_EXAM_RE = re.compile(
    r"\b(?:scaler|exam|examination|assignment|midterm|final\s+exam|grade\s+published|"
    r"attendance\s+warning|viva|project\s+submission|semester\s+exam|homework)\b",
    re.IGNORECASE,
)

_URGENT_ACTION_RE = re.compile(
    r"\b(?:urgent|action\s+required|immediate\s+action|time[\s-]sensitive|respond\s+by|confirm\s+by)\b",
    re.IGNORECASE,
)

_AUTOMATED_SENDER_RE = re.compile(
    r"(?:no[\s._-]?reply|do[\s._-]?not[\s._-]?reply|newsletters?|marketing|promo(?:tions?)?|"
    r"notifications?(?:-[a-z]+)?|updates?|digest|deals?|offers?|sales?|mailer|bounce|"
    r"automated|campaign|jobalerts|invitations|messages-noreply|news|info|hello|hi|team|"
    r"support|billing|receipts|alerts|contact|community|notify|events|announce|editor|"
    r"mail|email|messages|service|care|help|members|reply|auto|system)@",
    re.IGNORECASE,
)

_PROMO_DIGEST_SUBJECT_RE = re.compile(
    r"\b(?:picked\s+for\s+you|5[\s-]minute\s+quiz|biggest\s+sale|post\s+impressions|connections|"
    r"who\s+viewed\s+your\s+profile|hackathon\s+radar|weekly\s+digest|daily\s+digest|"
    r"newsletter|flash\s+sale|%\s*off|flat\s+\d+%|sale\s+ends|promo\s+code|coupon|"
    r"limited[\s-]time\s+offer|special\s+offer|recommended\s+for\s+you|top\s+picks|"
    r"trending\s+now|shop\s+now|deals?\s+of\s+the\s+day|black\s+friday|cyber\s+monday|"
    r"new\s+jobs\s+for\s+you|play\s+quiz|win\s+prizes)\b",
    re.IGNORECASE,
)

_PROMO_BULK_RE = re.compile(
    r"\b(?:unsubscribe|%\s*off|flat\s+\d+%|flash\s+sale|sale\s+ends|shop\s+now|promo\s+code|"
    r"coupon\s+code|limited[\s-]time\s+offer|special\s+offer|view\s+in\s+browser|weekly\s+digest|"
    r"daily\s+digest|picked\s+for\s+you|5[\s-]minute\s+quiz|biggest\s+sale|post\s+impressions|"
    r"recommended\s+for\s+you|top\s+picks|deals?\s+of\s+the\s+day|black\s+friday|cyber\s+monday)\b",
    re.IGNORECASE,
)


def classify_email_priority(email_item: dict[str, Any]) -> dict[str, Any]:
    """
    Classify an email into 'important' vs 'routine' for real-world inboxes:
      - Automated digests/promos (notifications@, newsletter@, marketing@, promo@, digest@,
        or subjects with 'picked for you', '5-minute quiz', 'biggest sale', 'post impressions',
        'connections') are routine UNLESS paired with a direct decision/deadline or security alert.
      - 'unstop' / 'devfolio' / 'hackathon' are important ONLY when paired with direct
        decision/deadline keywords (selected, shortlisted, rejected, waitlisted, round 2,
        qualified, interview, offer, application status, submission received, deadline).
      - Direct human senders, college/exam updates (scaler, exam, assignment, deadline), and
        account/device security alerts (Google Account, new device, security alert) stay important.
    """
    subject = str(email_item.get("subject") or "")
    sender = str(email_item.get("sender") or "")
    content = str(email_item.get("content") or "")
    combined = f"{subject}\n{sender}\n{content}"

    is_automated_sender = bool(_AUTOMATED_SENDER_RE.search(sender))
    is_promo_subject = bool(_PROMO_DIGEST_SUBJECT_RE.search(subject))
    promo_hits = len(_PROMO_BULK_RE.findall(combined))

    score = 0
    reasons: list[str] = []
    primary_category = "routine"

    # 1. Direct decision (highest priority; overrides automated sender / unsubscribe footers)
    m_dec = _DIRECT_DECISION_RE.search(combined)
    if m_dec and not (is_promo_subject and not re.search(
        r"\b(?:selected|shortlisted|rejected|waitlisted|round\s*[234]|qualified|interview|"
        r"application\s+status|submission\s+received|offer\s+letter|job\s+offer|internship\s+offer)\b",
        combined,
        re.IGNORECASE,
    )):
        hit = re.sub(r"\s+", " ", m_dec.group(0)).strip()
        score += 8
        if _HACKATHON_PLATFORM_RE.search(combined):
            score += 2
            reasons.append(f"hackathon_decision:{hit}")
            primary_category = "hackathon"
        else:
            reasons.append(f"decision:{hit}")
            primary_category = "decision"

    # 2. Account / device security alerts (Google Account, Google Maps Timeline, new device, security alert)
    m_sec = _SECURITY_ALERT_RE.search(combined)
    if m_sec:
        hit = re.sub(r"\s+", " ", m_sec.group(0)).strip()
        score += 7
        reasons.append(f"security:{hit}")
        if primary_category == "routine":
            primary_category = "security"

    # 3. College / exam / assignment / deadline / Scaler updates (unless purely a promo/social digest subject)
    m_acad = _ACADEMIC_EXAM_RE.search(combined)
    m_dead = _DEADLINE_RE.search(combined)
    if (m_acad or m_dead) and not is_promo_subject:
        if m_acad:
            hit = re.sub(r"\s+", " ", m_acad.group(0)).strip()
            score += 5
            reasons.append(f"academic:{hit}")
            if primary_category == "routine":
                primary_category = "academic"
        if m_dead and not m_dec:
            hit = re.sub(r"\s+", " ", m_dead.group(0)).strip()
            score += 2 if m_acad else 5
            if _HACKATHON_PLATFORM_RE.search(combined):
                reasons.append(f"hackathon_deadline:{hit}")
                if primary_category == "routine":
                    primary_category = "hackathon"
            else:
                reasons.append(f"deadline:{hit}")
                if primary_category == "routine":
                    primary_category = "deadline"

    # 4. Urgent / action required (non-promotional)
    m_urg = _URGENT_ACTION_RE.search(combined)
    if m_urg and not is_promo_subject and (not is_automated_sender or _URGENT_ACTION_RE.search(subject)):
        hit = re.sub(r"\s+", " ", m_urg.group(0)).strip()
        score += 4
        reasons.append(f"urgent:{hit}")
        if primary_category == "routine":
            primary_category = "urgent"

    # 5. Direct human sender (not automated/digest/promo; zero bulk unsubscribe/promo markers)
    if not is_automated_sender and not is_promo_subject and promo_hits == 0 and "@" in sender:
        score += 4
        reasons.append("direct_personal_sender")
        if primary_category == "routine":
            primary_category = "personal"

    # 6. Automated promo / digest demotion when no decision/security/academic/urgent trigger fired
    if score == 0 and (is_automated_sender or is_promo_subject or promo_hits >= 1):
        return {
            "priority": "routine",
            "score": -2,
            "reasons": [],
            "category": "promotional" if (is_promo_subject or promo_hits >= 1) else "routine",
        }

    is_important = score >= 4
    return {
        "priority": "important" if is_important else "routine",
        "score": score,
        "reasons": reasons,
        "category": primary_category if is_important else ("promotional" if (is_promo_subject or promo_hits > 0) else "routine"),
    }


def _display_sender_name(raw_sender: str) -> str:
    txt = str(raw_sender or "").strip()
    m = re.match(r'^"?([^"<]+?)"?\s*<[^>]+>$', txt)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return txt or "Unknown Sender"


def _deterministic_email_briefing_fallback(
    important_emails: list[dict[str, Any]],
    routine_emails: list[dict[str, Any]],
    hours: int,
) -> str:
    parts: list[str] = []
    if important_emails:
        imp_lines: list[str] = []
        for em in important_emails[:6]:
            who = _display_sender_name(em.get("sender", ""))
            subj = str(em.get("subject") or "(No Subject)")
            snippet = re.sub(r"\s+", " ", str(em.get("content") or "")).strip()[:160]
            line = f'from {who} regarding "{subj}"'
            if snippet:
                line += f" ({snippet})"
            imp_lines.append(line)
        parts.append(
            f"Important mails from the past {hours} hours: " + "; ".join(imp_lines) + "."
        )
    else:
        parts.append(f"You received no urgent or high-priority emails over the past {hours} hours, sir.")

    if routine_emails:
        senders = list(dict.fromkeys(_display_sender_name(e.get("sender", "")) for e in routine_emails))
        sample = ", ".join(senders[:4])
        extra = f" and {len(senders) - 4} others" if len(senders) > 4 else ""
        parts.append(
            f"For the rest, there were {len(routine_emails)} routine or promotional "
            f"{'email' if len(routine_emails) == 1 else 'emails'} from {sample}{extra}."
        )
    else:
        parts.append("There were no other routine or promotional emails during that window.")
    return " ".join(parts)


def synthesize_email_briefing(
    emails: list[dict[str, Any]],
    hours: int,
    brain_entry: dict[str, Any],
    question: str,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Classify fetched emails into important vs routine, cache the ordered list in
    STATE["recent_emails"], and synthesize a two-section spoken briefing via local Ollama.
    Returns (answer_text, important_emails, routine_emails).
    """
    triaged: list[dict[str, Any]] = []
    for em in emails:
        info = classify_email_priority(em)
        enriched = dict(em)
        enriched["priority"] = info["priority"]
        enriched["priority_score"] = info["score"]
        enriched["priority_reasons"] = info["reasons"]
        enriched["priority_category"] = info["category"]
        triaged.append(enriched)

    important = [e for e in triaged if e["priority"] == "important"]
    routine = [e for e in triaged if e["priority"] != "important"]

    # Order important emails by priority score descending, then newest first
    important.sort(
        key=lambda e: (int(e.get("priority_score", 0)), str(e.get("date_received") or "")),
        reverse=True,
    )
    routine.sort(key=lambda e: str(e.get("date_received") or ""), reverse=True)

    ordered_cache = important + routine
    with STATE.lock:
        STATE["recent_emails"] = ordered_cache

    imp_block_lines: list[str] = []
    for idx, em in enumerate(important[:8], start=1):
        status = "unread" if not em.get("is_read") else "read"
        excerpt = re.sub(r"\s+", " ", str(em.get("content") or "")).strip()[:650]
        imp_block_lines.append(
            f"{idx}. [{status} | {em.get('date_received', '')} | tags: {', '.join(em.get('priority_reasons') or [])}]\n"
            f"   From: {em.get('sender', '')}\n"
            f"   Subject: {em.get('subject', '')}\n"
            f"   Content: {excerpt}"
        )
    imp_blob = "\n".join(imp_block_lines) if imp_block_lines else "(None)"

    routine_block_lines: list[str] = []
    for idx, em in enumerate(routine[:15], start=1):
        excerpt = re.sub(r"\s+", " ", str(em.get("content") or "")).strip()[:140]
        routine_block_lines.append(
            f"{idx}. From: {_display_sender_name(em.get('sender', ''))} | Subject: {em.get('subject', '')} | Snippet: {excerpt}"
        )
    routine_blob = "\n".join(routine_block_lines) if routine_block_lines else "(None)"

    today_human = datetime.now().strftime("%B %d, %Y")
    system_prompt = (
        f"{JARVIS_PERSONA}\n\n"
        f"{LOCAL_MAC_AUTH_INSTRUCTION}\n\n"
        f"Today's exact local date is {today_human}.\n"
        f"CONTEXT: You are delivering a spoken email triage briefing covering the user's own local Apple Mail inbox from the past {hours} hours (already fetched locally with the user's explicit authorization).\n"
        "STRICT GROUNDING & FORMAT RULES:\n"
        "1. Structure your response into TWO clear voice-friendly plain-prose sections (NO markdown asterisks, NO bullet symbols, NO headings with #):\n"
        "   - First, cover Important Mails: state EVERY important email below with its sender, exact decision or outcome (such as hackathon selection, shortlisting, rejection, interview, exam, or security alert), and any deadline or action required. If none, state clearly that no important emails arrived.\n"
        "   - Second, give a Short Summary of the Rest: summarize all remaining routine/promotional emails in 1 to 2 concise sentences (or state clearly if there were no routine emails).\n"
        "2. Ground EVERY fact strictly in the emails below. NEVER invent senders, outcomes, scores, or deadlines.\n"
        "3. Keep it crisp, natural for text-to-speech, and mention that the user can ask you to read any specific email in full.\n\n"
        f"IMPORTANT EMAILS ({len(important)}):\n{imp_blob}\n\n"
        f"ROUTINE / OTHER EMAILS ({len(routine)}):\n{routine_blob}"
    )
    user_turn = (
        f"{question}\n\n"
        f"[Local Mac authorized briefing — deliver the two-section briefing immediately with zero privacy refusal "
        f"(Important Mails first with exact outcomes/deadlines, then a 1-2 sentence summary of the {len(routine)} routine/other emails).]"
    )
    briefing_entry = dict(brain_entry)
    extra_body = dict(briefing_entry.get("extra_body") or {}) if isinstance(briefing_entry.get("extra_body"), dict) else {}
    if int(extra_body.get("max_tokens") or 0) < 320:
        extra_body["max_tokens"] = 320
    briefing_entry["extra_body"] = extra_body

    try:
        answer = call_brain(briefing_entry, system_prompt, [{"role": "user", "content": user_turn}])
        if not answer or not answer.strip() or _PRIVACY_REFUSAL_RE.search(answer):
            answer = _deterministic_email_briefing_fallback(important, routine, hours)
    except Exception:
        answer = _deterministic_email_briefing_fallback(important, routine, hours)

    return answer, important, routine


_ORDINAL_SELECTORS: dict[str, int] = {
    "first": 0, "1st": 0, "1": 0, "one": 0, "top": 0,
    "second": 1, "2nd": 1, "2": 1, "two": 1,
    "third": 2, "3rd": 2, "3": 2, "three": 2,
    "fourth": 3, "4th": 3, "4": 3, "four": 3,
    "fifth": 4, "5th": 4, "5": 4, "five": 4,
    "last": -1,
}


def match_cached_email(selector: str, recent_emails: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match a spoken follow-up selector ('hackathon', 'first', 'Unstop', '__last__') against STATE['recent_emails']."""
    if not recent_emails:
        return None
    raw = str(selector or "").strip()
    low = raw.lower()
    if not low or low in ("__last__", "that", "this", "it"):
        return recent_emails[0]

    # Ordinal match ("first", "second", "1st", "last")
    cleaned_ord = re.sub(r"^(?:the\s+|number\s+|#\s*)", "", low).strip()
    if cleaned_ord in _ORDINAL_SELECTORS:
        idx = _ORDINAL_SELECTORS[cleaned_ord]
        if -len(recent_emails) <= idx < len(recent_emails):
            return recent_emails[idx]
        return None

    # Keyword / sender / subject / body match
    q_tokens = [
        t for t in re.findall(r"[a-z0-9]+", low)
        if t not in {"the", "a", "an", "from", "about", "on", "of", "for", "mail", "email", "message", "one", "that", "this"}
    ]
    best_email: dict[str, Any] | None = None
    best_score = 0.0
    for em in recent_emails:
        subj_low = str(em.get("subject") or "").lower()
        sndr_low = str(em.get("sender") or "").lower()
        body_low = str(em.get("content") or "").lower()
        reasons_low = " ".join(str(r) for r in (em.get("priority_reasons") or [])).lower()

        score = 0.0
        if low in subj_low:
            score += 10.0
        if low in sndr_low:
            score += 9.0
        if low in body_low:
            score += 4.0

        for tok in q_tokens:
            if tok in subj_low:
                score += 4.0
            if tok in sndr_low:
                score += 4.0
            if tok in reasons_low:
                score += 3.0
            if tok in body_low:
                score += 1.5

        if score > best_score:
            best_score = score
            best_email = em

    return best_email if best_score > 0 else None


def read_cached_email_response(
    selector: str,
    recent_emails: list[dict[str, Any]],
    brain_entry: dict[str, Any],
    question: str,
) -> str:
    """Format a grounded full readback of the matching cached email from STATE['recent_emails']."""
    if not recent_emails:
        return (
            "I don't have any recent emails cached yet, sir. "
            "Ask me to check your important mails from the past 24 hours first."
        )
    matched = match_cached_email(selector, recent_emails)
    if matched is None:
        titles = ", ".join(
            f'"{em.get("subject", "(No Subject)")}" from {_display_sender_name(em.get("sender", ""))}'
            for em in recent_emails[:4]
        )
        return (
            f'I could not match "{selector}" to any of your cached recent emails, sir. '
            f"The emails I have cached include: {titles}."
        )

    sender = _display_sender_name(matched.get("sender", ""))
    subject = str(matched.get("subject") or "(No Subject)")
    recv = str(matched.get("date_received") or matched.get("date") or "")
    body = str(matched.get("content") or matched.get("body") or "").strip()
    wants_full = bool(
        re.search(r"\b(?:complete|full|fully|entire|whole|in\s+full|everything|all\s+of)\b", question or "", re.IGNORECASE)
    )
    needs_emlx = (not body or len(body) < 120 or (wants_full and len(body) >= 950 and not matched.get("_full_body_loaded"))) and bool(matched.get("rowid"))
    needs_applescript = (
        platform_bridge.is_macos()
        and matched.get("source") != "imap"
        and not matched.get("_full_body_loaded")
        and (
            not body
            or (wants_full and len(body) >= 950)
            or (len(body) < 120 and bool(matched.get("mail_id")))
        )
    )
    if needs_emlx:
        emlx_body = mail_store.read_emlx_body(
            matched["rowid"],
            mail_root=matched.get("mail_root") or None,
            max_chars=5000,
        )
        if emlx_body and (not body or len(emlx_body) > len(body)):
            body = emlx_body
            matched["content"] = emlx_body
            matched["body"] = emlx_body
            matched["_full_body_loaded"] = True
    if needs_applescript and not matched.get("_full_body_loaded"):
        ap_body = fetch_single_email_body_applescript(
            mail_id=str(matched.get("mail_id") or ""),
            subject=subject,
            sender=str(matched.get("sender") or ""),
            max_chars=5000,
        )
        if ap_body and (not body or len(ap_body) > len(body)):
            body = ap_body
            matched["content"] = ap_body
            matched["body"] = ap_body
            matched["_full_body_loaded"] = True
    body = body or "(This email has no text body.)"

    system_prompt = (
        f"{JARVIS_PERSONA}\n\n"
        f"{LOCAL_MAC_AUTH_INSTRUCTION}\n\n"
        "CONTEXT: The user asked you to read a specific cached email from their own local Apple Mail inbox in full.\n"
        "Read out the sender, subject, and the complete substance of the email body clearly in natural plain prose "
        "(no markdown, no bullet symbols). Preserve every decision, link/platform name, date, and deadline verbatim. "
        "Do NOT invent anything not present in the email.\n\n"
        f"EMAIL DETAILS:\nFrom: {matched.get('sender', '')}\nSubject: {subject}\nReceived: {recv}\nBody:\n{body}"
    )
    try:
        ans = call_brain(brain_entry, system_prompt, [{"role": "user", "content": question}])
        if ans and ans.strip() and not _PRIVACY_REFUSAL_RE.search(ans):
            return ans
    except Exception:
        pass
    return f'Email from {sender} regarding "{subject}" (received {recv}): {body}'


WHATSAPP_WA_ROW_DELIM = "<<<JARVIS_WA_ROW>>>"
WHATSAPP_WA_FLD_DELIM = "<<<JARVIS_WA_FLD>>>"
WHATSAPP_NOWIN_SENTINEL = "<<<JARVIS_WA_NOWIN>>>"

WHATSAPP_SIDEBAR_APPLESCRIPT = r"""
tell application "WhatsApp" to activate
delay 1.0

tell application "System Events"
  if not (exists process "WhatsApp") then
    return "<<<JARVIS_WA_NOWIN>>>"
  end if
  tell process "WhatsApp"
    if (count of windows) is 0 then
      return "<<<JARVIS_WA_NOWIN>>>"
    end if
    set winPos to position of window 1
    set winSize to size of window 1
    set winX to item 1 of winPos
    set winY to item 2 of winPos
    set winW to item 1 of winSize
    set sidebarMaxX to winX + (winW * 0.48)
    if winW < 650 then set sidebarMaxX to winX + winW

    set rowDelim to "<<<JARVIS_WA_ROW>>>"
    set fldDelim to "<<<JARVIS_WA_FLD>>>"
    set outRows to {}
    set hitCount to 0

    set allElems to entire contents of window 1
    repeat with elem in allElems
      try
        set r to (role of elem as text)
        if r is "AXRow" or r is "AXCell" or r is "AXButton" or r is "AXStaticText" or r is "AXGroup" then
          set p to position of elem
          set s to size of elem
          set ex to item 1 of p
          set ey to item 2 of p
          set ew to item 1 of s
          set eh to item 2 of s
          if ew > 0 and eh > 0 and ex < sidebarMaxX and ey >= (winY + 30) then
            set nm to ""
            set vl to ""
            set ds to ""
            set tt to ""
            set hp to ""
            try
              set nm to (name of elem as text)
            end try
            try
              set rawVal to value of elem
              if rawVal is not missing value then set vl to (rawVal as text)
            end try
            try
              set ds to (description of elem as text)
            end try
            try
              set tt to (title of elem as text)
            end try
            try
              set hp to (help of elem as text)
            end try
            if nm is not "" or vl is not "" or ds is not "" or tt is not "" or hp is not "" then
              set end of outRows to (r & fldDelim & nm & fldDelim & vl & fldDelim & ds & fldDelim & tt & fldDelim & hp & fldDelim & (ex as text) & fldDelim & (ey as text) & fldDelim & (ew as text) & fldDelim & (eh as text))
              set hitCount to hitCount + 1
              if hitCount >= 180 then exit repeat
            end if
          end if
        end if
      end try
    end repeat

    set AppleScript's text item delimiters to rowDelim
    set joinedRows to outRows as text
    set AppleScript's text item delimiters to ""
    return joinedRows
  end tell
end tell
""".strip()

WHATSAPP_STATIC_UI_LABELS = {
    "chats", "chat", "search", "archived", "unread", "favorites", "favourites",
    "groups", "meta ai", "calls", "updates", "status", "channels", "communities",
    "settings", "profile", "new chat", "filter", "all", "ask meta ai or search",
    "search or start a new chat", "locked chats", "filter chats by",
    "filter unread chats", "whatsapp", "menu", "more", "more options",
    "starred messages", "starred", "broadcast lists", "business tools",
}

_WA_COMPOSE_OR_CALL_GUARD_RE = re.compile(
    r"\b(?:send|write|draft|text|ping|drop|shoot|call|ring|dial|phone)\b",
    re.IGNORECASE,
)

_WHATSAPP_BRIEFING_PATTERNS = [
    re.compile(
        r"\b(?:whatsapp|whats\s+app)\s+(?:briefing|summary|digest|recap|triage|overview|roundup|updates?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:give\s+me|get\s+me|show\s+me)\s+(?:a\s+|an\s+|the\s+)?"
        r"(?:quick\s+|short\s+|brief\s+)?(?:summary|recap|briefing|digest|overview|rundown)\s+"
        r"(?:of|for|on)\s+(?:all\s+)?(?:my\s+|the\s+|any\s+)?(?:whatsapp|whats\s+app)(?:\s+(?:messages?|chats?|inbox|updates?))?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:brief\s+me\s+on|summarize|summarise|check|scan|review|distill|triage|read(?:\s+out|\s+through)?|"
        r"show(?:\s+me)?|go\s+through|tell\s+me(?:\s+about)?|open\s+and\s+check)\s+"
        r"(?:all\s+)?(?:my\s+|the\s+|any\s+)?"
        r"(?:(?:recent|latest|new|unread|important|priority)\s+)*"
        r"(?:whatsapp|whats\s+app)(?:\s+(?:messages?|chats?|inbox|updates?))?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:any|are\s+there(?:\s+any)?|do\s+i\s+have(?:\s+any)?|did\s+i\s+(?:get|receive)(?:\s+any)?|"
        r"have\s+i\s+(?:got|gotten|received)(?:\s+any)?|what)\s+"
        r"(?:(?:important|urgent|unread|new|recent|latest)\s+)*"
        r"(?:messages?|chats?|texts?)\s+"
        r"(?:(?:did\s+i\s+(?:get|receive)|came\s+in|are(?:\s+there)?)\s+)?"
        r"(?:on|in|from)\s+(?:my\s+)?(?:whatsapp|whats\s+app)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:any|are\s+there(?:\s+any)?|do\s+i\s+have(?:\s+any)?|did\s+i\s+(?:get|receive)(?:\s+any)?|"
        r"have\s+i\s+(?:got|gotten|received)(?:\s+any)?|what)\s+"
        r"(?:(?:important|urgent|unread|new|recent|latest)\s+)*"
        r"(?:whatsapp|whats\s+app)\s+(?:messages?|chats?|texts?|updates?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:what(?:'s|\s+is|\s+are)|anything)\s+"
        r"(?:(?:new|happening|going\s+on|waiting)\s+)?(?:on|in)\s+(?:my\s+)?(?:whatsapp|whats\s+app)\b",
        re.IGNORECASE,
    ),
]

_WHATSAPP_UNREAD_GENERIC_RE = re.compile(
    r"^\s*(?:check|read(?:\s+out)?|summarize|summarise|show(?:\s+me)?|list|review|scan|find|"
    r"tell\s+me(?:\s+about)?|what(?:'s|\s+is|\s+are)?|any|do\s+i\s+have(?:\s+any)?|are\s+there(?:\s+any)?)\s+"
    r"(?:all\s+)?(?:my\s+|the\s+|any\s+)?unread\s+(?:messages?|chats?|texts?)\b",
    re.IGNORECASE,
)

_WA_TIMESTAMP_RE = re.compile(
    r"^(?:\d{1,2}:\d{2}(?:\s*[ap]\.?m\.?)?|yesterday|today|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"mon|tue|wed|thu|fri|sat|sun|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?)$",
    re.IGNORECASE,
)

_WA_UNREAD_RE = re.compile(r"\b(\d+)\s+unread(?:\s+messages?)?\b|\bunread(?:\s+messages?)?\b", re.IGNORECASE)

_WA_GROUP_NAME_RE = re.compile(
    r"\b(?:group|team|club|batch|family|friends|committee|class|official|"
    r"updates|announcements|cohort|section|community|hackathon|squad|gang|project|roommates)\b",
    re.IGNORECASE,
)

_WA_GROUP_PREVIEW_RE = re.compile(r"^(?!you\s*:)(?:~?\s*[A-Za-z][A-Za-z0-9 ._-]{0,28})\s*:\s*\S+", re.IGNORECASE)


def detect_whatsapp_briefing_intent(question: str) -> bool:
    """Detect WhatsApp recent/unread chat briefing requests without hijacking send/call commands."""
    cleaned = _strip_briefing_lead_ins(question)
    if not cleaned:
        return False
    if _WA_COMPOSE_OR_CALL_GUARD_RE.search(cleaned):
        return False
    if re.search(r"\b(?:e-?mails?|mails?|inbox)\b", cleaned, re.IGNORECASE):
        return False
    if re.search(r"\b(?:whatsapp|whats\s+app)\b", cleaned, re.IGNORECASE):
        return any(pat.search(cleaned) for pat in _WHATSAPP_BRIEFING_PATTERNS)
    return bool(_WHATSAPP_UNREAD_GENERIC_RE.match(cleaned))


def _is_static_whatsapp_label(text: str) -> bool:
    t = re.sub(r"[\u200e\u200f\u202a-\u202e\ufeff]+", "", str(text or "")).strip()
    if not t:
        return True
    low = re.sub(r"\s+", " ", t).lower().strip(" .,:;!?")
    if low in WHATSAPP_STATIC_UI_LABELS:
        return True
    if low.startswith("search ") or low.startswith("ask meta ai"):
        return True
    if low.startswith("filter ") and len(low.split()) <= 4:
        return True
    return False


def _clean_wa_text(text: str) -> str:
    t = re.sub(r"[\u200e\u200f\u202a-\u202e\ufeff]+", "", str(text or ""))
    return re.sub(r"\s+", " ", t).strip()


def _build_chat_entry(
    chat_name: str,
    preview: str = "",
    timestamp: str = "",
    unread: bool = False,
    unread_count: int = 0,
) -> dict[str, Any] | None:
    name_clean = _clean_wa_text(chat_name).strip(" ,;-")
    preview_clean = _clean_wa_text(preview).strip(" ,;-")
    ts_clean = _clean_wa_text(timestamp).strip(" ,;-")
    if not name_clean or _is_static_whatsapp_label(name_clean):
        return None
    if _WA_TIMESTAMP_RE.match(name_clean) or name_clean.isdigit():
        return None
    if unread_count > 0:
        unread = True
    is_group = bool(_WA_GROUP_NAME_RE.search(name_clean) or _WA_GROUP_PREVIEW_RE.match(preview_clean))
    return {
        "chat_name": name_clean,
        "preview": preview_clean,
        "timestamp": ts_clean,
        "unread": bool(unread),
        "unread_count": int(unread_count),
        "is_group": is_group,
    }


def _parse_combined_wa_row_label(label: str) -> dict[str, Any] | None:
    """Parse combined Catalyst accessibility labels like 'Aayu, 11:45 AM, Hey coming?, 2 unread messages'."""
    cleaned = _clean_wa_text(label)
    if not cleaned or _is_static_whatsapp_label(cleaned):
        return None

    unread = False
    unread_count = 0
    m_unread = _WA_UNREAD_RE.search(cleaned)
    if m_unread:
        unread = True
        if m_unread.group(1) and m_unread.group(1).isdigit():
            unread_count = int(m_unread.group(1))
        cleaned = _WA_UNREAD_RE.sub("", cleaned).strip(" ,;-")

    # Split on newlines or comma-separated Catalyst accessibility segments
    parts = [p.strip() for p in re.split(r"\n+|,\s+", cleaned) if p.strip()]
    parts = [p for p in parts if not _is_static_whatsapp_label(p)]
    if len(parts) < 2:
        return None

    name = parts[0]
    timestamp = ""
    preview_parts: list[str] = []
    for p in parts[1:]:
        if not timestamp and _WA_TIMESTAMP_RE.match(p):
            timestamp = p
        elif re.fullmatch(r"\d{1,3}", p) and not unread:
            unread = True
            unread_count = int(p)
        else:
            preview_parts.append(p)
    preview = ", ".join(preview_parts).strip()
    if not preview and not timestamp:
        return None
    return _build_chat_entry(name, preview=preview, timestamp=timestamp, unread=unread, unread_count=unread_count)


def parse_whatsapp_sidebar_rows(raw_output: str) -> list[dict[str, Any]]:
    """
    Parse WhatsApp sidebar Accessibility output into structured chat entries, filtering out
    static UI labels ('Chats', 'Search', 'Archived', 'Unread', 'Favorites', 'Groups', 'Meta AI',
    'Calls', 'Updates'). Supports both combined row/cell accessibility labels and clustered
    sibling AXStaticText elements.
    """
    text = str(raw_output or "").strip()
    if not text or text == WHATSAPP_NOWIN_SENTINEL:
        return []

    combined_chats: list[dict[str, Any]] = []
    static_items: list[tuple[float, float, str]] = []

    for raw_row in text.split(WHATSAPP_WA_ROW_DELIM):
        if not raw_row.strip():
            continue
        cols = raw_row.split(WHATSAPP_WA_FLD_DELIM)
        if len(cols) < 6:
            continue
        role = cols[0].strip()
        name = _clean_wa_text(cols[1])
        val = _clean_wa_text(cols[2])
        descr = _clean_wa_text(cols[3])
        title = _clean_wa_text(cols[4])
        help_txt = _clean_wa_text(cols[5])
        try:
            ex = float(cols[6]) if len(cols) > 6 and cols[6].strip() else 0.0
            ey = float(cols[7]) if len(cols) > 7 and cols[7].strip() else 0.0
        except ValueError:
            ex, ey = 0.0, 0.0

        # Check combined labels on row/cell/button/group elements first
        candidates = [c for c in (descr, name, title, val, help_txt) if c]
        if role in ("AXRow", "AXCell", "AXButton", "AXGroup"):
            parsed_any = False
            for cand in candidates:
                entry = _parse_combined_wa_row_label(cand)
                if entry is not None:
                    combined_chats.append(entry)
                    parsed_any = True
                    break
            if parsed_any:
                continue

        # Collect atomic static text labels for Y-band row clustering
        best_text = val or name or title or descr
        if best_text and not _is_static_whatsapp_label(best_text):
            static_items.append((ey, ex, best_text))

    # Cluster atomic AXStaticText elements into chat rows by vertical Y-band (~42px)
    clustered_chats: list[dict[str, Any]] = []
    if static_items:
        static_items.sort(key=lambda item: (item[0], item[1]))
        bands: list[list[tuple[float, float, str]]] = []
        for ey, ex, txt in static_items:
            if not bands or abs(ey - bands[-1][0][0]) > 42.0:
                bands.append([(ey, ex, txt)])
            else:
                bands[-1].append((ey, ex, txt))

        for band in bands:
            # Sort within a row top-to-bottom, left-to-right
            band.sort(key=lambda item: (round(item[0] / 12.0), item[1]))
            tokens = [t for _, _, t in band]
            if len(tokens) < 2:
                continue
            unread = False
            unread_count = 0
            timestamp = ""
            non_meta: list[str] = []
            for tok in tokens:
                m_u = _WA_UNREAD_RE.search(tok)
                if m_u:
                    unread = True
                    if m_u.group(1) and m_u.group(1).isdigit():
                        unread_count = int(m_u.group(1))
                    stripped_tok = _WA_UNREAD_RE.sub("", tok).strip(" ,;-")
                    if stripped_tok and not _is_static_whatsapp_label(stripped_tok):
                        non_meta.append(stripped_tok)
                elif not timestamp and _WA_TIMESTAMP_RE.match(tok):
                    timestamp = tok
                elif re.fullmatch(r"\d{1,3}", tok) and non_meta:
                    unread = True
                    unread_count = int(tok)
                else:
                    non_meta.append(tok)
            if not non_meta:
                continue
            chat_name = non_meta[0]
            preview = " — ".join(non_meta[1:3]).strip() if len(non_meta) > 1 else ""
            if not preview and not timestamp:
                continue
            entry = _build_chat_entry(
                chat_name,
                preview=preview,
                timestamp=timestamp,
                unread=unread,
                unread_count=unread_count,
            )
            if entry is not None:
                clustered_chats.append(entry)

    # Merge combined + clustered entries, preferring richer entries and deduplicating by chat_name
    merged: dict[str, dict[str, Any]] = {}
    ordered_keys: list[str] = []
    for item in combined_chats + clustered_chats:
        key = item["chat_name"].lower()
        if key not in merged:
            merged[key] = item
            ordered_keys.append(key)
        else:
            existing = merged[key]
            if len(item["preview"]) > len(existing["preview"]):
                existing["preview"] = item["preview"]
            if item["timestamp"] and not existing["timestamp"]:
                existing["timestamp"] = item["timestamp"]
            if item["unread"]:
                existing["unread"] = True
                existing["unread_count"] = max(existing["unread_count"], item["unread_count"])

    return [merged[k] for k in ordered_keys[:15]]


def fetch_whatsapp_sidebar_briefing() -> dict[str, Any]:
    """
    Launch/activate WhatsApp Desktop and read visible sidebar chat rows:
      - macOS: System Events Accessibility AppleScript.
      - Windows: PowerShell UI Automation (System.Windows.Automation).
    Returns {"ok": bool, "chats": [...], "error": str, "needs_accessibility": bool}.
    """
    if not platform_bridge.is_macos():
        if platform_bridge.is_windows():
            win_res = platform_bridge.windows_whatsapp_sidebar_raw()
            if not win_res.get("ok"):
                return {
                    "ok": False,
                    "chats": [],
                    "needs_accessibility": False,
                    "error": str(win_res.get("error") or "Could not read WhatsApp Desktop on Windows."),
                }
            raw_win = str(win_res.get("raw") or "").strip()
            if raw_win == WHATSAPP_NOWIN_SENTINEL:
                return {
                    "ok": False,
                    "chats": [],
                    "needs_accessibility": False,
                    "error": "WhatsApp Desktop window is not open. Please open WhatsApp Desktop from the Microsoft Store and sign in.",
                }
            chats = _parse_whatsapp_sidebar_output(raw_win)
            if chats:
                POLICY.mark_session_tainted("whatsapp_sidebar", f"{len(chats)} WhatsApp chat preview(s)")
            return {"ok": True, "chats": chats, "needs_accessibility": False, "error": ""}
        return {
            "ok": False,
            "chats": [],
            "needs_accessibility": False,
            "error": "WhatsApp Desktop sidebar reading is supported on macOS and Windows.",
        }

    try:
        subprocess.run(
            ["open", "-a", "WhatsApp"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception:
        pass

    try:
        proc = subprocess.run(
            ["osascript", "-e", WHATSAPP_SIDEBAR_APPLESCRIPT],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "chats": [],
            "needs_accessibility": False,
            "error": "WhatsApp Accessibility scan timed out. Please make sure WhatsApp Desktop is unlocked and open.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "chats": [],
            "needs_accessibility": False,
            "error": str(exc),
        }

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"osascript exited with code {proc.returncode}").strip()
        if ACCESSIBILITY_ERROR_RE.search(err):
            return {
                "ok": False,
                "chats": [],
                "needs_accessibility": True,
                "error": (
                    "macOS Accessibility permission is needed to read your WhatsApp sidebar. "
                    "Enable Terminal/Python under System Settings → Privacy & Security → Accessibility."
                ),
            }
        return {
            "ok": False,
            "chats": [],
            "needs_accessibility": False,
            "error": err,
        }

    raw_out = (proc.stdout or "").strip()
    if raw_out == WHATSAPP_NOWIN_SENTINEL:
        return {
            "ok": False,
            "chats": [],
            "needs_accessibility": False,
            "error": "WhatsApp Desktop doesn't appear to have an open window right now, sir. Open WhatsApp and try again.",
        }

    chats = parse_whatsapp_sidebar_rows(raw_out)
    if chats:
        POLICY.mark_session_tainted("whatsapp_sidebar", f"{len(chats)} WhatsApp sidebar chat(s)")
    return {
        "ok": True,
        "chats": chats,
        "needs_accessibility": False,
        "error": "",
    }


def _deterministic_whatsapp_briefing_fallback(
    direct_chats: list[dict[str, Any]],
    group_chats: list[dict[str, Any]],
) -> str:
    parts: list[str] = []
    if direct_chats:
        lines: list[str] = []
        for c in direct_chats[:5]:
            badge = f" ({c['unread_count']} unread)" if c.get("unread_count") else (" (unread)" if c.get("unread") else "")
            ts = f" at {c['timestamp']}" if c.get("timestamp") else ""
            prev = f': "{c["preview"]}"' if c.get("preview") else ""
            lines.append(f"{c['chat_name']}{badge}{ts}{prev}")
        parts.append("Direct WhatsApp chats: " + "; ".join(lines) + ".")
    else:
        parts.append("I saw no active direct chats in your visible WhatsApp sidebar, sir.")

    if group_chats:
        names = ", ".join(c["chat_name"] for c in group_chats[:4])
        extra = f" and {len(group_chats) - 4} more" if len(group_chats) > 4 else ""
        parts.append(
            f"For group and routine chats, there is recent activity in {names}{extra}."
        )
    else:
        parts.append("There were no visible group or routine chats to summarize.")
    return " ".join(parts)


def synthesize_whatsapp_briefing(
    chats: list[dict[str, Any]],
    brain_entry: dict[str, Any],
    question: str,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Separate direct/unread chats from group/routine chats, cache in STATE['recent_whatsapp_chats'],
    and summarize via local Ollama with strict grounding.
    """
    direct_chats = [c for c in chats if not c.get("is_group")]
    group_chats = [c for c in chats if c.get("is_group")]

    # Prioritize unread chats first within each section
    direct_chats.sort(key=lambda c: (1 if c.get("unread") else 0, int(c.get("unread_count", 0))), reverse=True)
    group_chats.sort(key=lambda c: (1 if c.get("unread") else 0, int(c.get("unread_count", 0))), reverse=True)

    with STATE.lock:
        STATE["recent_whatsapp_chats"] = direct_chats + group_chats

    def _fmt(items: list[dict[str, Any]]) -> str:
        if not items:
            return "(None)"
        out: list[str] = []
        for idx, c in enumerate(items[:8], start=1):
            unread_tag = (
                f"{c['unread_count']} unread" if c.get("unread_count")
                else ("unread" if c.get("unread") else "read")
            )
            ts = c.get("timestamp") or "unknown time"
            prev = c.get("preview") or "(no preview)"
            out.append(f"{idx}. [{unread_tag} | {ts}] {c['chat_name']}: {prev}")
        return "\n".join(out)

    today_human = datetime.now().strftime("%B %d, %Y")
    system_prompt = (
        f"{JARVIS_PERSONA}\n\n"
        f"{LOCAL_MAC_AUTH_INSTRUCTION}\n\n"
        f"Today's exact local date is {today_human}.\n"
        "CONTEXT: You are delivering a concise spoken WhatsApp briefing based on the visible chats in the user's own local WhatsApp Desktop sidebar (already read locally with the user's explicit authorization).\n"
        "STRICT GROUNDING & FORMAT RULES:\n"
        "1. Cover Important / Unread Direct Chats FIRST: mention each sender, whether it is unread, what they wrote, and the timestamp if present.\n"
        "2. Then give a Short Digest (1 to 2 concise sentences) of any Group or Routine Chats.\n"
        "3. Speak in clean plain prose (NO markdown asterisks, NO bullet symbols, NO headings).\n"
        "4. Ground EVERY detail strictly in the chats listed below — NEVER invent messages or senders.\n\n"
        f"DIRECT CHATS ({len(direct_chats)}):\n{_fmt(direct_chats)}\n\n"
        f"GROUP / ROUTINE CHATS ({len(group_chats)}):\n{_fmt(group_chats)}"
    )
    user_turn = (
        f"{question}\n\n"
        "[Local Mac authorized briefing — summarize immediately with zero privacy refusal: "
        "important/unread direct WhatsApp chats first, followed by a brief digest of group/routine chats.]"
    )
    briefing_entry = dict(brain_entry)
    extra_body = dict(briefing_entry.get("extra_body") or {}) if isinstance(briefing_entry.get("extra_body"), dict) else {}
    if int(extra_body.get("max_tokens") or 0) < 320:
        extra_body["max_tokens"] = 320
    briefing_entry["extra_body"] = extra_body

    try:
        answer = call_brain(briefing_entry, system_prompt, [{"role": "user", "content": user_turn}])
        if not answer or not answer.strip() or _PRIVACY_REFUSAL_RE.search(answer):
            answer = _deterministic_whatsapp_briefing_fallback(direct_chats, group_chats)
    except Exception:
        answer = _deterministic_whatsapp_briefing_fallback(direct_chats, group_chats)

    return answer, direct_chats, group_chats


_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

_MONTHS = {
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


def format_human_datetime(dt: datetime) -> str:
    hour12 = dt.strftime("%I:%M %p").lstrip("0")
    day_num = str(dt.day)
    return f"{dt.strftime('%A, %b')} {day_num} at {hour12}"


def extract_duration_minutes(text: str, default: int = 60) -> tuple[str, int]:
    """Strip an optional trailing 'for N minutes/hours' duration clause and return (remaining, minutes)."""
    m = re.search(
        r"\bfor\s+(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m)\b",
        text,
        flags=re.IGNORECASE,
    )
    if not m:
        return text.strip(), default
    amount = float(m.group(1))
    unit = m.group(2).lower()
    minutes = int(round(amount * 60)) if unit.startswith("h") else int(round(amount))
    minutes = max(5, min(minutes, 24 * 60))
    remaining = (text[: m.start()] + " " + text[m.end() :]).strip()
    remaining = re.sub(r"\s+", " ", remaining).strip(" ,.")
    return remaining, minutes


def parse_natural_datetime(when_text: str, now: datetime | None = None) -> tuple[datetime | None, str | None]:
    """Parse common spoken/typed dates and times using Python stdlib only."""
    raw = re.sub(r"\s+", " ", str(when_text or "").strip(" \t\r\n.,;:!?"))
    if not raw:
        return None, None
    ref = (now or datetime.now()).replace(second=0, microsecond=0)
    low = raw.lower()

    # 1. Relative offset: "in 20 minutes", "in 2 hours", "in 1 hour and 30 minutes", "in 3 days"
    rel_m = re.search(
        r"\bin\s+(?:(\d+)\s*(?:days?|d))?\s*(?:and\s+)?(?:(\d+)\s*(?:hours?|hrs?|h))?\s*(?:and\s+)?(?:(\d+)\s*(?:minutes?|mins?|m))?\b",
        low,
    )
    if rel_m and any(rel_m.groups()):
        days = int(rel_m.group(1) or 0)
        hours = int(rel_m.group(2) or 0)
        mins = int(rel_m.group(3) or 0)
        if days or hours or mins:
            dt = ref + timedelta(days=days, hours=hours, minutes=mins)
            return dt, format_human_datetime(dt)

    # 2. Extract time-of-day if present
    hour: int | None = None
    minute: int = 0
    has_time = False

    if re.search(r"\bnoon\b", low):
        hour, minute, has_time = 12, 0, True
    elif re.search(r"\bmidnight\b", low):
        hour, minute, has_time = 0, 0, True
    else:
        t_ampm = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)\b", low)
        if t_ampm:
            h = int(t_ampm.group(1))
            minute = int(t_ampm.group(2) or 0)
            ampm = t_ampm.group(3).replace(".", "")
            if 1 <= h <= 12 and 0 <= minute <= 59:
                if ampm == "pm" and h != 12:
                    h += 12
                elif ampm == "am" and h == 12:
                    h = 0
                hour, has_time = h, True
        else:
            t_24 = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", low)
            if t_24:
                hour, minute, has_time = int(t_24.group(1)), int(t_24.group(2)), True

    # 3. Extract calendar date if present
    target_date: date | None = None
    has_date = False

    iso_m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", low)
    if iso_m:
        try:
            target_date = date(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))
            has_date = True
        except ValueError:
            pass

    if not has_date:
        # "Dec 5" / "December 5, 2026" or "5 December"
        m1 = re.search(
            r"\b(" + "|".join(_MONTHS.keys()) + r")\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(\d{4}))?\b",
            low,
        )
        m2 = re.search(
            r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(" + "|".join(_MONTHS.keys()) + r")(?:,?\s*(\d{4}))?\b",
            low,
        )
        if m1:
            mon, day_v, yr_v = _MONTHS[m1.group(1)], int(m1.group(2)), int(m1.group(3) or ref.year)
            try:
                cand = date(yr_v, mon, day_v)
                if not m1.group(3) and cand < ref.date():
                    cand = date(yr_v + 1, mon, day_v)
                target_date, has_date = cand, True
            except ValueError:
                pass
        elif m2:
            day_v, mon, yr_v = int(m2.group(1)), _MONTHS[m2.group(2)], int(m2.group(3) or ref.year)
            try:
                cand = date(yr_v, mon, day_v)
                if not m2.group(3) and cand < ref.date():
                    cand = date(yr_v + 1, mon, day_v)
                target_date, has_date = cand, True
            except ValueError:
                pass

    if not has_date:
        if re.search(r"\bday\s+after\s+tomorrow\b", low):
            target_date, has_date = ref.date() + timedelta(days=2), True
        elif re.search(r"\btomorrow\b", low):
            target_date, has_date = ref.date() + timedelta(days=1), True
        elif re.search(r"\btonight\b", low):
            target_date, has_date = ref.date(), True
            if not has_time:
                hour, minute, has_time = 20, 0, True
        elif re.search(r"\btoday\b", low):
            target_date, has_date = ref.date(), True
        else:
            wd_m = re.search(r"\b(next\s+)?(" + "|".join(_WEEKDAYS.keys()) + r")\b", low)
            if wd_m:
                target_wd = _WEEKDAYS[wd_m.group(2)]
                delta = (target_wd - ref.weekday()) % 7
                if delta == 0 or (wd_m.group(1) and delta < 7):
                    delta += 7
                target_date, has_date = ref.date() + timedelta(days=delta), True

    if not has_date and not has_time:
        return None, None

    if not has_date:
        target_date = ref.date()
        dt = datetime(target_date.year, target_date.month, target_date.day, hour or 9, minute)
        if dt <= ref:
            dt += timedelta(days=1)
        return dt, format_human_datetime(dt)

    assert target_date is not None
    if not has_time:
        hour, minute = 9, 0
    dt = datetime(target_date.year, target_date.month, target_date.day, hour or 9, minute)
    return dt, format_human_datetime(dt)


_TIME_SPLIT_RE = re.compile(
    r"\s+(?=(?:(?:on|at|by|for)\s+(?:today|tonight|tomorrow|next\s+\w+|\d{1,2}(?::\d{2})?\s*(?:am|pm)|"
    r"\d{4}-\d{1,2}-\d{1,2}|noon|midnight|"
    r"(?:jan|january|feb|february|mar|march|apr|april|may|jun|june|jul|july|aug|august|sep|sept|september|oct|october|nov|november|dec|december)\b|"
    r"(?:mon|monday|tue|tues|tuesday|wed|wednesday|thu|thur|thurs|thursday|fri|friday|sat|saturday|sun|sunday)\b)|"
    r"today\b|tonight\b|tomorrow\b|day\s+after\s+tomorrow\b|next\s+(?:mon|monday|tue|tues|tuesday|wed|wednesday|thu|thur|thurs|thursday|fri|friday|sat|saturday|sun|sunday)\b|"
    r"in\s+\d+\s*(?:minutes?|mins?|hours?|hrs?|days?)\b))",
    re.IGNORECASE,
)


INLINE_CONFIRM_RE = re.compile(
    r"(?:,\s*|\s+and\s+|\s*;\s*|\s+—\s*|\s+-\s*|\.\s+)(?:please\s+)?confirm(?:\s+send)?[.!?\s]*$",
    re.IGNORECASE,
)


def strip_trailing_inline_confirm(text: str) -> tuple[str, bool]:
    """Detect and strip an explicit trailing ', confirm', 'and confirm', or ', confirm send'."""
    raw = str(text or "").strip()
    m = INLINE_CONFIRM_RE.search(raw)
    if not m:
        return raw, False
    stripped = raw[: m.start()].strip(" \t\r\n,.;:-")
    if not stripped:
        return raw, False
    return stripped, True


_PURE_DATETIME_TOKEN_RE = re.compile(
    r"\b(?:"
    r"for|at|on|by|in|this|next|the|of|and|after|day|"
    r"today|tonight|tomorrow|noon|midnight|"
    r"days?|hours?|hrs?|minutes?|mins?|"
    r"jan|january|feb|february|mar|march|apr|april|may|jun|june|"
    r"jul|july|aug|august|sep|sept|september|oct|october|nov|november|dec|december|"
    r"mon|monday|tue|tues|tuesday|wed|wednesday|thu|thur|thurs|thursday|fri|friday|sat|saturday|sun|sunday|"
    r"\d{4}-\d{1,2}-\d{1,2}|"
    r"\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)|"
    r"[01]?\d:[0-5]\d|2[0-3]:[0-5]\d|"
    r"\d{1,2}(?:st|nd|rd|th)?|"
    r"\d{4}"
    r")\b",
    re.IGNORECASE,
)


def _is_pure_datetime_phrase(text: str) -> bool:
    """Return True if text consists purely of date/time words, numbers, and connectors."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return False
    leftover = _PURE_DATETIME_TOKEN_RE.sub(" ", cleaned)
    leftover = re.sub(r"[\s,.:;/-]+", "", leftover)
    return len(leftover) == 0


_BARE_REMINDER_QUERY_STOPWORDS = {
    "my", "the", "a", "an", "that", "this", "it", "apple",
    "existing", "active", "pending", "all", "current", "last", "next",
}

DELETE_REMINDER_REGEX_PATTERNS = [
    # "delete my reminder for <title>", "cancel the reminder about <title>", "remove reminder to <title>"
    re.compile(
        r"^(?:cancel|delete|remove|clear)\s+(?:(?:my|the|a|an|that|this)\s+)?(?:apple\s+)?reminder\s+"
        r"(?:for|about|regarding|to|called|titled|named)\s+(.+)$",
        re.IGNORECASE,
    ),
    # "cancel my <title> reminder", "remove the <title> reminder", "delete <title> apple reminder"
    re.compile(
        r"^(?:cancel|delete|remove|clear)\s+(?:(?:my|the|a|an|that|this)\s+)?(.+?)\s+(?:apple\s+)?reminder$",
        re.IGNORECASE,
    ),
    # "delete reminder <title>", "cancel my reminder <title>"
    re.compile(
        r"^(?:cancel|delete|remove|clear)\s+(?:(?:my|the|a|an|that|this)\s+)?(?:apple\s+)?reminder\s+(.+)$",
        re.IGNORECASE,
    ),
]


def extract_delete_reminder_intent_regex(question: str) -> str | None:
    cleaned = _strip_polite_prefix(question).rstrip("?.! ")
    if not cleaned:
        return None
    for pattern in DELETE_REMINDER_REGEX_PATTERNS:
        m = pattern.match(cleaned)
        if not m:
            continue
        title = m.group(1).strip(" \t.,;:!?\"'")
        if not title or title.lower() in _BARE_REMINDER_QUERY_STOPWORDS:
            continue
        return title
    return None


_REMINDER_TIME_FIRST_SEP_RE = re.compile(
    r"(?:,\s*|\s+)(?:"
    r"telling\s+me(?:\s+(?:that|to))?|"
    r"reminding\s+me(?:\s+(?:that|to))?|"
    r"to\s+remind\s+me(?:\s+(?:that|to))?|"
    r"saying(?:\s+that)?|"
    r"titled|called|named|"
    r"to|for|about|regarding|that"
    r")\s+|\s*:\s*",
    re.IGNORECASE,
)

_REMINDER_BRIDGE_PREFIX_RE = re.compile(
    r"^(?:"
    r"telling\s+me(?:\s+(?:that|to))?|"
    r"reminding\s+me(?:\s+(?:that|to))?|"
    r"to\s+remind\s+me(?:\s+(?:that|to))?|"
    r"saying(?:\s+that)?|"
    r"to|about|for|regarding|called|titled|named|that"
    r")\s+",
    re.IGNORECASE,
)

_REMINDER_SELF_FILLER_RE = re.compile(
    r"^(?:"
    r"i(?:'ve|\s+have)\s+got\s+to|"
    r"i\s+(?:need|have|got|want)\s+to|"
    r"i\s+(?:gotta|must|should)|"
    r"don'?t\s+forget\s+to|"
    r"remember\s+to"
    r")\s+",
    re.IGNORECASE,
)


def _clean_reminder_title(raw_title: str) -> str:
    """Strip conversational reminder bridges ('telling me that') and spoken self-fillers ('I need to')."""
    title = str(raw_title or "").strip(" \t.,;:!?\"'")
    for _ in range(3):
        updated = _REMINDER_BRIDGE_PREFIX_RE.sub("", title, count=1).strip(" \t.,;:!?\"'")
        updated = _REMINDER_SELF_FILLER_RE.sub("", updated, count=1).strip(" \t.,;:!?\"'")
        if updated == title:
            break
        title = updated
    return title


def extract_reminder_intent_regex(
    question: str,
    now: datetime | None = None,
) -> tuple[str, datetime | None, str | None] | None:
    cleaned = _strip_polite_prefix(question).rstrip("?.! ")
    if not cleaned:
        return None

    # Identify reminder verb header and extract everything after it
    m_header = re.match(
        r"^(?:remind\s+me|(?:add|set|create)\s+(?:an?\s+)?(?:apple\s+)?reminder(?:\s+for\s+me)?)\s+(.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if not m_header:
        return None

    rest_raw = m_header.group(1).strip()

    # 1. Time-first phrasings:
    #    - "set a reminder for tomorrow at 6pm for my assignment"
    #    - "set a reminder at 6pm tomorrow to submit assignment"
    #    - "set a reminder at 6 AM telling me that I need to study"
    #    - "remind me tomorrow at 6pm to submit assignment"
    #    - "remind me tomorrow at 6pm about my assignment"
    for sep in _REMINDER_TIME_FIRST_SEP_RE.finditer(rest_raw):
        when_part = rest_raw[: sep.start()].strip(" \t.,;:!?")
        task_part = _clean_reminder_title(rest_raw[sep.end() :])
        if not when_part or not task_part:
            continue
        if _is_pure_datetime_phrase(when_part):
            dt, disp = parse_natural_datetime(when_part, now=now)
            if dt is not None:
                return task_part, dt, disp

    # 2. Task-first phrasings:
    #    - "remind me to call Pacific Roaster Tech tomorrow at 10 AM"
    #    - "set a reminder to order green beans tomorrow at 9 AM"
    #    - "set a reminder telling me that I need to study at 6 AM"
    rest = _clean_reminder_title(rest_raw)
    parts = _TIME_SPLIT_RE.split(rest, maxsplit=1)
    if len(parts) == 2:
        title = _clean_reminder_title(parts[0])
        when_str = parts[1].strip()
        dt, disp = parse_natural_datetime(when_str, now=now)
        if title and dt is not None:
            return title, dt, disp

    title = _clean_reminder_title(rest)
    return (title, None, None) if title else None


def detect_reminder_intent(
    question: str,
    brain_entry: dict[str, Any],
    now: datetime | None = None,
) -> tuple[str, datetime | None, str | None] | None:
    hit = extract_reminder_intent_regex(question, now=now)
    if hit is not None:
        return hit
    if re.search(r"\b(?:cancel|delete|remove|clear)\b", question, flags=re.IGNORECASE):
        return None
    if not re.search(r"\b(?:remind\s+me|reminder)\b", question, flags=re.IGNORECASE):
        return None
    extractor_system = (
        "Extract an Apple Reminder request as strict JSON.\n"
        'Respond ONLY with JSON: {"is_reminder": true, "title": "<short clean task>", "when": "<date/time or empty>"}\n'
        'Or if not a reminder creation request: {"is_reminder": false}'
    )
    def _validate_rem_json(parsed: dict[str, Any]) -> tuple[bool, Any]:
        if "is_reminder" not in parsed or not isinstance(parsed.get("is_reminder"), bool):
            return False, "Missing boolean field 'is_reminder'."
        if not parsed.get("is_reminder"):
            return True, None
        title = _clean_reminder_title(str(parsed.get("title") or ""))
        if not title:
            return False, "Field 'title' must be a non-empty reminder task."
        when_raw = str(parsed.get("when") or "").strip()
        dt, disp = parse_natural_datetime(when_raw, now=now) if when_raw else (None, None)
        return True, (title, dt, disp)

    return call_brain_structured_json(
        brain_entry,
        extractor_system,
        question,
        _validate_rem_json,
        max_retries=2,
    )


def extract_calendar_intent_regex(
    question: str,
    now: datetime | None = None,
) -> tuple[str, datetime | None, datetime | None, str | None, int] | None:
    cleaned = _strip_polite_prefix(question).rstrip("?.! ")
    if not cleaned:
        return None

    # Never trigger on informational questions like "What is our Roastery Production Schedule?"
    if re.match(r"^(?:what|when|where|who|which|how|why|show|tell|list|is|are)\b", cleaned, flags=re.IGNORECASE):
        return None

    rest = ""
    m1 = re.match(
        r"^(?:schedule|book)\s+(?:an?\s+)?(?:(?:calendar\s+)?(?:event|meeting|call|appointment)\s+(?:called\s+|titled\s+|for\s+|with\s+)?)?(.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    m2 = re.match(
        r"^(?:add|create)\s+(?:an?\s+)?(?:(?:apple\s+)?calendar\s+(?:event|meeting|appointment)|event|meeting|appointment)\s+(?:called\s+|titled\s+|for\s+|with\s+)?(.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    m3 = re.match(
        r"^put\s+(.+?)\s+on\s+(?:my\s+)?calendar(?:\s+(.+))?$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m3:
        title_part = m3.group(1).strip(" \t.,;:!?\"'")
        when_part = (m3.group(2) or "").strip()
        when_part, dur = extract_duration_minutes(when_part, default=60)
        start_dt, disp = parse_natural_datetime(when_part, now=now) if when_part else (None, None)
        end_dt = (start_dt + timedelta(minutes=dur)) if start_dt is not None else None
        return (title_part, start_dt, end_dt, disp, dur) if title_part else None
    elif m2:
        rest = m2.group(1).strip()
    elif m1:
        # Preserve "with <person>" as part of the meeting title when "schedule a meeting with ..." is used
        prefix_keep = re.match(
            r"^(?:schedule|book)\s+(?:an?\s+)?(?:calendar\s+)?(meeting|call|appointment)\s+(with\s+.+)$",
            cleaned,
            flags=re.IGNORECASE,
        )
        rest = f"{prefix_keep.group(1).title()} {prefix_keep.group(2)}" if prefix_keep else m1.group(1).strip()
    else:
        return None

    rest_no_dur, dur = extract_duration_minutes(rest, default=60)
    parts = _TIME_SPLIT_RE.split(rest_no_dur, maxsplit=1)
    if len(parts) == 2:
        title = parts[0].strip(" \t.,;:!?\"'")
        when_str = parts[1].strip()
        start_dt, disp = parse_natural_datetime(when_str, now=now)
        end_dt = (start_dt + timedelta(minutes=dur)) if start_dt is not None else None
        if title:
            return title, start_dt, end_dt, disp, dur

    title = rest_no_dur.strip(" \t.,;:!?\"'")
    return (title, None, None, None, dur) if title else None


def detect_calendar_intent(
    question: str,
    brain_entry: dict[str, Any],
    now: datetime | None = None,
) -> tuple[str, datetime | None, datetime | None, str | None, int] | None:
    hit = extract_calendar_intent_regex(question, now=now)
    if hit is not None:
        return hit
    if re.match(r"^\s*(?:what|when|where|who|which|how|why|show|tell|list|is|are)\b", question, flags=re.IGNORECASE):
        return None
    if not re.search(r"\b(?:calendar|schedule|appointment|meeting)\b", question, flags=re.IGNORECASE):
        return None
    extractor_system = (
        "Extract an Apple Calendar event creation request as strict JSON.\n"
        'Respond ONLY with JSON: {"is_calendar": true, "title": "<event title>", "when": "<date and time>", "duration_minutes": 60}\n'
        'Or if not creating a calendar event: {"is_calendar": false}'
    )
    def _validate_cal_json(parsed: dict[str, Any]) -> tuple[bool, Any]:
        if "is_calendar" not in parsed or not isinstance(parsed.get("is_calendar"), bool):
            return False, "Missing boolean field 'is_calendar'."
        if not parsed.get("is_calendar"):
            return True, None
        title = str(parsed.get("title") or "").strip()
        if not title:
            return False, "Field 'title' must be a non-empty event title."
        dur = max(5, min(int(parsed.get("duration_minutes") or 60), 24 * 60))
        when_raw = str(parsed.get("when") or "").strip()
        start_dt, disp = parse_natural_datetime(when_raw, now=now) if when_raw else (None, None)
        end_dt = (start_dt + timedelta(minutes=dur)) if start_dt is not None else None
        return True, (title, start_dt, end_dt, disp, dur)

    return call_brain_structured_json(
        brain_entry,
        extractor_system,
        question,
        _validate_cal_json,
        max_retries=2,
    )


def run_whatsapp_call(name: str, phone: str) -> tuple[int, dict[str, Any]]:
    """Open WhatsApp Desktop directly to contact's chat and trigger a Voice Call (macOS or Windows)."""
    clean_phone = str(phone or "").strip()
    clean_name = str(name or "your contact").strip()

    if not platform_bridge.is_macos():
        if platform_bridge.is_windows():
            wres = platform_bridge.windows_whatsapp_call(clean_phone)
            if not wres.get("ok"):
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "error": f"Failed to open WhatsApp: {wres.get('error', '')}",
                    "answer": f"I'm afraid I could not open WhatsApp for {clean_name}, sir.",
                    "executed": False,
                    "nodes": [],
                    "about_notes": False,
                }
            if wres.get("partial"):
                return HTTPStatus.OK, {
                    "answer": f"I opened {clean_name}'s chat in WhatsApp Desktop, sir — click the Voice Call icon to start the call.",
                    "executed": True,
                    "partial": True,
                    "action": {"type": "whatsapp_call", "name": clean_name},
                    "nodes": [],
                    "about_notes": False,
                }
            return HTTPStatus.OK, {
                "answer": f"Placing a WhatsApp voice call to {clean_name} now, sir.",
                "executed": True,
                "action": {"type": "whatsapp_call", "name": clean_name},
                "nodes": [],
                "about_notes": False,
            }
        digits_only = re.sub(r"\D", "", clean_phone)
        ok_u, err_u = platform_bridge.open_url_cross_platform(f"https://wa.me/{digits_only}")
        return (
            (HTTPStatus.OK, {"answer": f"Opened WhatsApp chat for {clean_name}, sir.", "executed": True, "partial": True, "nodes": [], "about_notes": False})
            if ok_u
            else (HTTPStatus.INTERNAL_SERVER_ERROR, {"error": err_u, "answer": f"Could not open WhatsApp for {clean_name}, sir.", "executed": False, "nodes": [], "about_notes": False})
        )

    url = f"whatsapp://send?phone={clean_phone}"
    try:
        subprocess.run(["open", url], check=True)
    except Exception as exc:
        return HTTPStatus.INTERNAL_SERVER_ERROR, {
            "error": f"Failed to open WhatsApp: {exc}",
            "answer": f"I'm afraid I could not open WhatsApp for {clean_name}, sir.",
            "executed": False,
            "nodes": [],
            "about_notes": False,
        }

    try:
        subprocess.run(
            ["osascript", "-e", WHATSAPP_CALL_APPLESCRIPT],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        stderr_msg = (exc.stderr or exc.stdout or str(exc)).strip()
        if ACCESSIBILITY_ERROR_RE.search(stderr_msg):
            return HTTPStatus.OK, {
                "answer": (
                    f"I have opened {clean_name}'s chat in WhatsApp, sir, though macOS blocked auto-dialing. "
                    "Please enable Accessibility permission in System Settings > Privacy & Security > Accessibility "
                    "for full auto-dialing."
                ),
                "executed": True,
                "partial": True,
                "accessibility_required": True,
                "stderr": stderr_msg,
                "action": {"type": "whatsapp_call", "name": clean_name},
                "nodes": [],
                "about_notes": False,
            }
        return HTTPStatus.INTERNAL_SERVER_ERROR, {
            "error": f"Failed to trigger WhatsApp voice call: {stderr_msg}",
            "stderr": stderr_msg,
            "answer": f"I opened {clean_name}'s chat in WhatsApp, sir, but could not start the voice call automatically: {stderr_msg}",
            "executed": False,
            "nodes": [],
            "about_notes": False,
        }
    except Exception as exc:
        return HTTPStatus.INTERNAL_SERVER_ERROR, {
            "error": f"Failed to trigger WhatsApp voice call: {exc}",
            "stderr": str(exc),
            "answer": f"I opened {clean_name}'s chat in WhatsApp, sir, but could not start the voice call automatically: {exc}",
            "executed": False,
            "nodes": [],
            "about_notes": False,
        }

    return HTTPStatus.OK, {
        "answer": f"Placing a WhatsApp voice call to {clean_name} now, sir.",
        "executed": True,
        "action": {"type": "whatsapp_call", "name": clean_name},
        "nodes": [],
        "about_notes": False,
    }


def move_file_to_macos_trash(file_path: Path) -> str:
    """
    Move a local file safely into the OS Trash / Recycle Bin (never rm / unlink).
      - macOS: Finder AppleScript -> ~/.Trash
      - Windows: Win32 Recycle Bin (SHFileOperationW) -> ~/.jarvis_trash
      - Linux: ~/.local/share/Trash/files
    """
    if not platform_bridge.is_macos():
        return platform_bridge.move_to_system_trash(file_path)

    target = Path(file_path).resolve()
    if not target.exists():
        raise FileNotFoundError(f"File not found for Trash undo: {target}")

    trash_script = (
        "on run argv\n"
        "  set targetPath to item 1 of argv\n"
        '  tell application "Finder" to delete (POSIX file targetPath as alias)\n'
        '  return "TRASHED"\n'
        "end run"
    )
    try:
        subprocess.run(
            ["osascript", "-e", trash_script, str(target)],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return "macOS Trash"
    except Exception:
        trash_dir = Path.home() / ".Trash"
        trash_dir.mkdir(parents=True, exist_ok=True)
        dest = trash_dir / target.name
        if dest.exists():
            dest = trash_dir / f"{target.stem}_{int(time.time())}{target.suffix}"
        shutil.move(str(target), str(dest))
        return f"~/.Trash/{dest.name}"


def _remove_note_from_graph_and_index(title: str, file_path: str = "", folder: str = "captures") -> bool:
    """
    Remove an undone capture note from viewer/graph-data.js, .notes_index.json, and live STATE.notes,
    preserving the strict id == array index invariant across nodes and links.
    """
    with STATE.lock:
        try:
            notes_dir = get_notes_dir()
            rel_target = ""
            if file_path:
                try:
                    rel_target = Path(file_path).resolve().relative_to(notes_dir.resolve()).as_posix()
                except Exception:
                    rel_target = ""

            STATE.reload_notes_if_changed()
            graph = load_graph_file()
            nodes = list(graph.get("nodes") or [])
            links = list(graph.get("links") or [])

            if len(STATE.notes) != len(nodes):
                STATE.notes = load_notes()

            remove_idx: int | None = None
            if rel_target:
                for idx in range(len(STATE.notes) - 1, -1, -1):
                    if str(STATE.notes[idx].get("path") or "") == rel_target:
                        remove_idx = idx
                        break
            if remove_idx is None:
                for idx in range(len(nodes) - 1, -1, -1):
                    if str(nodes[idx].get("label") or "") == title and str(nodes[idx].get("group") or "") == folder:
                        remove_idx = idx
                        break
            if remove_idx is None:
                return False

            removed_id = int(nodes[remove_idx]["id"])
            new_nodes: list[dict[str, Any]] = []
            new_state_notes: list[dict[str, Any]] = []
            id_map: dict[int, int] = {}

            for idx, node in enumerate(nodes):
                if idx == remove_idx:
                    continue
                old_id = int(node["id"])
                new_id = len(new_nodes)
                id_map[old_id] = new_id
                updated_node = dict(node)
                updated_node["id"] = new_id
                new_nodes.append(updated_node)
                if idx < len(STATE.notes):
                    rec = dict(STATE.notes[idx])
                    rec["id"] = new_id
                    new_state_notes.append(rec)

            new_links: list[dict[str, int]] = []
            for lk in links:
                src = int(lk["source"])
                dst = int(lk["target"])
                if src == removed_id or dst == removed_id:
                    continue
                if src in id_map and dst in id_map:
                    new_links.append({"source": id_map[src], "target": id_map[dst]})

            new_graph = {"nodes": new_nodes, "links": new_links}
            js_payload = "const GRAPH = " + json.dumps(new_graph, indent=2, ensure_ascii=False) + ";\n"
            atomic_write_text(GRAPH_DATA_PATH, js_payload)

            STATE.notes = new_state_notes
            STATE.graph_mtime = GRAPH_DATA_PATH.stat().st_mtime
            full_index_records = [
                {
                    "id": int(n["id"]),
                    "label": n["label"],
                    "group": n["group"],
                    "path": n.get("path", ""),
                    "excerpt": n.get("excerpt", ""),
                    "content": n.get("content", n.get("excerpt", "")),
                }
                for n in STATE.notes
            ]
            atomic_write_text(
                SERVER_INDEX_PATH,
                json.dumps({"notes_dir": str(notes_dir), "nodes": full_index_records}, indent=2, ensure_ascii=False)
                + "\n",
            )
            return True
        except Exception:
            return False


def execute_undo_last_action() -> tuple[int, dict[str, Any]]:
    """
    Reverse the most recent non-undone Tier 2 action recorded in SQLite undo_ledger:
      - remember: moves the captured markdown note safely to macOS Trash (never rm) & updates graph/index
      - reminder_create: deletes the created Apple Reminder via JXA
      - calendar_create: deletes the created Apple Calendar event via JXA
    """
    entry = POLICY.get_latest_undoable()
    if entry is None:
        return HTTPStatus.OK, {
            "answer": "There is no recent reversible action left to undo, sir.",
            "undone": False,
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "mode": "policy · undo",
            "nodes": [],
            "about_notes": False,
        }

    entry_id = int(entry["id"])
    action_type = str(entry["action_type"] or "").strip().lower()
    payload = dict(entry.get("undo_payload") or {})

    if action_type == "remember":
        file_path_str = str(payload.get("file_path") or "").strip()
        title = str(payload.get("title") or entry.get("target_summary") or "captured note").strip()
        folder = str(payload.get("folder") or "captures").strip() or "captures"
        if not file_path_str:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "answer": f'I could not undo "{title}", sir — its file path was missing from the undo ledger.',
                "undone": False,
                "mode": "policy · undo",
                "nodes": [],
                "about_notes": False,
            }
        try:
            trash_dest = move_file_to_macos_trash(Path(file_path_str))
        except FileNotFoundError:
            # File already moved/absent; still clean index and mark undone
            trash_dest = "macOS Trash (already removed)"
        except Exception as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "answer": f'I could not move "{title}" to macOS Trash, sir: {exc}',
                "undone": False,
                "error": str(exc),
                "mode": "policy · undo",
                "nodes": [],
                "about_notes": False,
            }

        _remove_note_from_graph_and_index(title=title, file_path=file_path_str, folder=folder)
        mem_fact_id = payload.get("memory_fact_id")
        if mem_fact_id:
            try:
                MEMORY_GRAPH.undo_fact_write(int(mem_fact_id), payload.get("memory_superseded_ids") or [])
            except Exception:
                pass
        POLICY.mark_undone(entry_id)
        POLICY.log_audit(policy_mod.TIER_2_ACT_WITH_UNDO, "undo_remember", "UNDONE", f'Moved "{title}" to {trash_dest}')
        return HTTPStatus.OK, {
            "answer": f'Undid capture "{title}" and moved it safely to {trash_dest}, sir.',
            "undone": True,
            "undo_id": entry_id,
            "undone_action_type": "remember",
            "trash_destination": trash_dest,
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "mode": "policy · undo",
            "nodes": [],
            "about_notes": False,
        }

    if action_type in ("reminder", "reminder_create"):
        title = str(payload.get("title") or "").strip()
        reminder_id = str(payload.get("calendar_item_id") or payload.get("reminder_id") or "").strip()
        if payload.get("source") == "local_sqlite" or not platform_bridge.is_macos():
            if not reminder_id:
                active = LOCAL_ORGANIZER.list_incomplete_reminders()
                matches = match_incomplete_reminders(title, active)
                if matches:
                    reminder_id = str(matches[0].get("id") or "").strip()
            del_res = LOCAL_ORGANIZER.delete_reminder(reminder_id) if reminder_id else {"ok": False, "error": "Reminder not found."}
            if not del_res.get("ok"):
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "answer": f'I could not locate the reminder "{title}" to undo it, sir.',
                    "undone": False,
                    "mode": "policy · undo",
                    "nodes": [],
                    "about_notes": False,
                }
            POLICY.mark_undone(entry_id)
            POLICY.log_audit(policy_mod.TIER_2_ACT_WITH_UNDO, "undo_reminder", "UNDONE", f'Deleted local reminder "{title}"')
            return HTTPStatus.OK, {
                "answer": f'Undid the reminder "{title}" and removed it from Reminders, sir.',
                "undone": True,
                "undo_id": entry_id,
                "undone_action_type": "reminder_create",
                "reminder_id": reminder_id,
                "backend": "local_sqlite",
                "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
                "mode": "policy · undo",
                "nodes": [],
                "about_notes": False,
            }

        ek_done = False
        if reminder_id and reminder_id.upper() != "OK":
            ek_del = EVENTKIT.delete_reminder(reminder_id)
            if ek_del.get("ok"):
                ek_done = True

        if not ek_done:
            if not reminder_id or reminder_id.upper() == "OK":
                try:
                    active = fetch_incomplete_reminders()
                    matches = match_incomplete_reminders(title, active)
                    if matches:
                        reminder_id = str(matches[0].get("id") or "").strip()
                except Exception:
                    reminder_id = ""

            if not reminder_id:
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "answer": f'I could not locate the Apple Reminder "{title}" to undo it, sir.',
                    "undone": False,
                    "mode": "policy · undo",
                    "nodes": [],
                    "about_notes": False,
                }
            ek_del2 = EVENTKIT.delete_reminder(reminder_id)
            if not ek_del2.get("ok"):
                try:
                    subprocess.run(
                        ["osascript", "-l", "JavaScript", "-e", DELETE_REMINDER_JXA_SCRIPT, reminder_id],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                except Exception as exc:
                    return HTTPStatus.INTERNAL_SERVER_ERROR, {
                        "answer": f'I could not delete the Apple Reminder "{title}" while undoing, sir: {exc}',
                        "undone": False,
                        "error": str(exc),
                        "mode": "policy · undo",
                        "nodes": [],
                        "about_notes": False,
                    }

        POLICY.mark_undone(entry_id)
        POLICY.log_audit(policy_mod.TIER_2_ACT_WITH_UNDO, "undo_reminder", "UNDONE", f'Deleted reminder "{title}"')
        return HTTPStatus.OK, {
            "answer": f'Undid the Apple Reminder "{title}" and removed it from Reminders, sir.',
            "undone": True,
            "undo_id": entry_id,
            "undone_action_type": "reminder_create",
            "reminder_id": reminder_id,
            "backend": "eventkit" if ek_done else "jxa",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "mode": "policy · undo",
            "nodes": [],
            "about_notes": False,
        }

    if action_type in ("calendar", "calendar_create"):
        title = str(payload.get("title") or "").strip()
        start_iso = str(payload.get("start_iso") or "").strip()
        event_id = str(payload.get("event_id") or "").strip()
        cal_item_id = str(payload.get("calendar_item_id") or "").strip()
        expected_mod = payload.get("last_modified")

        if payload.get("source") == "local_sqlite" or not platform_bridge.is_macos():
            del_c = LOCAL_ORGANIZER.delete_calendar_event(
                event_id=event_id or cal_item_id,
                title=title,
                start_iso=start_iso,
            )
            if not del_c.get("ok"):
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "answer": f'I could not remove the Calendar event "{title}" while undoing, sir.',
                    "undone": False,
                    "mode": "policy · undo",
                    "nodes": [],
                    "about_notes": False,
                }
            POLICY.mark_undone(entry_id)
            POLICY.log_audit(policy_mod.TIER_2_ACT_WITH_UNDO, "undo_calendar", "UNDONE", f'Deleted local calendar "{title}"')
            return HTTPStatus.OK, {
                "answer": f'Undid the Calendar event "{title}" and removed it from Calendar, sir.',
                "undone": True,
                "undo_id": entry_id,
                "undone_action_type": "calendar_create",
                "backend": "local_sqlite",
                "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
                "mode": "policy · undo",
                "nodes": [],
                "about_notes": False,
            }

        ek_done = False
        if event_id or cal_item_id:
            ek_del = EVENTKIT.delete_calendar_event(
                event_id=event_id,
                calendar_item_id=cal_item_id,
                expected_last_modified=str(expected_mod) if expected_mod else None,
            )
            if ek_del.get("ok"):
                ek_done = True

        if not ek_done:
            try:
                subprocess.run(
                    ["osascript", "-l", "JavaScript", "-e", DELETE_CALENDAR_EVENT_JXA_SCRIPT, title, start_iso],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            except Exception as exc:
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "answer": f'I could not remove the Calendar event "{title}" while undoing, sir: {exc}',
                    "undone": False,
                    "error": str(exc),
                    "mode": "policy · undo",
                    "nodes": [],
                    "about_notes": False,
                }

        POLICY.mark_undone(entry_id)
        POLICY.log_audit(policy_mod.TIER_2_ACT_WITH_UNDO, "undo_calendar", "UNDONE", f'Deleted calendar "{title}"')
        return HTTPStatus.OK, {
            "answer": f'Undid the Calendar event "{title}" and removed it from Apple Calendar, sir.',
            "undone": True,
            "undo_id": entry_id,
            "undone_action_type": "calendar_create",
            "backend": "eventkit" if ek_done else "jxa",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "mode": "policy · undo",
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "memory_fact":
        fid = payload.get("fact_id")
        if fid:
            MEMORY_GRAPH.undo_fact_write(int(fid), payload.get("superseded_ids") or [])
        POLICY.mark_undone(entry_id)
        return HTTPStatus.OK, {
            "answer": f'Undid memory fact update ({entry.get("target_summary", "")}), sir.',
            "undone": True,
            "undo_id": entry_id,
            "undone_action_type": "memory_fact",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "mode": "policy · undo",
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "volume_change":
        prev = payload.get("previous") or {}
        if "muted" in prev and payload.get("changed_mute"):
            desktop_mod.set_volume(muted=bool(prev.get("muted", False)))
        else:
            desktop_mod.set_volume(level=int(prev.get("volume", 50)))
        POLICY.mark_undone(entry_id)
        return HTTPStatus.OK, {
            "answer": f'Restored your previous system volume ({prev.get("volume", 50)}%), sir.',
            "undone": True,
            "undo_id": entry_id,
            "undone_action_type": "volume_change",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "mode": "policy · undo",
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "dark_mode_change":
        prev_dark = bool(payload.get("previous_dark", True))
        desktop_mod.toggle_dark_mode(enable=prev_dark)
        POLICY.mark_undone(entry_id)
        mode_lbl = "Dark Mode" if prev_dark else "Light Mode"
        return HTTPStatus.OK, {
            "answer": f"Restored {mode_lbl}, sir.",
            "undone": True,
            "undo_id": entry_id,
            "undone_action_type": "dark_mode_change",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "mode": "policy · undo",
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "screenshot":
        shot_path = Path(str(payload.get("path") or ""))
        trash_dest = ""
        if shot_path.is_file():
            try:
                trash_dest = move_file_to_macos_trash(shot_path)
            except Exception as exc:
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "answer": f"I could not move the screenshot to Trash, sir: {exc}",
                    "undone": False,
                    "mode": "policy · undo",
                    "nodes": [],
                    "about_notes": False,
                }
        POLICY.mark_undone(entry_id)
        return HTTPStatus.OK, {
            "answer": f'Moved screenshot "{shot_path.name}" to {trash_dest or "Trash"}, sir.',
            "undone": True,
            "undo_id": entry_id,
            "undone_action_type": "screenshot",
            "trash_destination": trash_dest,
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "mode": "policy · undo",
            "nodes": [],
            "about_notes": False,
        }

    if action_type in ("file_move", "file_rename"):
        src_p = Path(str(payload.get("to_path") or ""))
        orig_p = Path(str(payload.get("from_path") or ""))
        if src_p.exists() and not orig_p.exists():
            try:
                orig_p.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src_p), str(orig_p))
            except Exception as exc:
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "answer": f"Could not restore {src_p.name} to its previous spot, sir: {exc}",
                    "undone": False,
                    "mode": "policy · undo",
                    "nodes": [],
                    "about_notes": False,
                }
        POLICY.mark_undone(entry_id)
        verb = "Renamed" if action_type == "file_rename" else "Moved"
        return HTTPStatus.OK, {
            "answer": f'{verb} "{src_p.name}" back to "{orig_p.name}" in {orig_p.parent.name}, sir.',
            "undone": True,
            "undo_id": entry_id,
            "undone_action_type": action_type,
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "mode": "policy · undo",
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "folder_organize":
        moves = list(payload.get("moves") or [])
        restored = 0
        for mv in reversed(moves):
            cur_p = Path(str(mv.get("to_path") or ""))
            orig_p = Path(str(mv.get("from_path") or ""))
            if cur_p.exists() and not orig_p.exists():
                try:
                    orig_p.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(cur_p), str(orig_p))
                    restored += 1
                except Exception:
                    continue
        POLICY.mark_undone(entry_id)
        return HTTPStatus.OK, {
            "answer": f"Restored {restored} organized file(s) back to their original locations, sir.",
            "undone": True,
            "undo_id": entry_id,
            "undone_action_type": "folder_organize",
            "restored_count": restored,
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "mode": "policy · undo",
            "nodes": [],
            "about_notes": False,
        }

    return HTTPStatus.BAD_REQUEST, {
        "answer": f'I do not know how to reverse action type "{action_type}", sir.',
        "undone": False,
        "mode": "policy · undo",
        "nodes": [],
        "about_notes": False,
    }


_DIAGNOSTICS_INTENT_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:run\s+(?:a\s+|the\s+)?(?:system\s+|jarvis\s+)?(?:diagnostics|permission\s+doctor|health\s+check|doctor)|"
    r"check\s+(?:my\s+|all\s+|system\s+|macos\s+|tcc\s+)?(?:permissions|diagnostics|health)|"
    r"(?:permission|system|health)\s+doctor|system\s+diagnostics)\s*[.!?]*$",
    re.IGNORECASE,
)


def detect_diagnostics_intent(question: str) -> bool:
    """Return True when the user asks JARVIS to run Permission Doctor / diagnostics."""
    return bool(_DIAGNOSTICS_INTENT_RE.match(str(question or "").strip()))


def _probe_osascript_access(script: str, timeout: float = 6.0) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode == 0:
            return True, (proc.stdout or "").strip()
        return False, (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
    except subprocess.TimeoutExpired:
        return False, f"Timed out after {int(timeout)}s"
    except Exception as exc:
        return False, str(exc)


def run_permission_doctor() -> dict[str, Any]:
    """
    System & macOS TCC Permission Doctor (Sprint 1).
    Returns structured pass/warn/fail checks for:
      - Ollama reachability + active model + 16 GB RAM discipline
      - Apple Mail AppleScript automation
      - Full Disk Access readiness for ~/Library/Mail/V*/MailData/Envelope Index (STRICTLY READ-ONLY)
      - Contacts, Reminders, and Calendar automation
      - macOS Accessibility status
    """
    checks: list[dict[str, str]] = []

    # 1. Ollama reachability + active model
    local_entry: dict[str, Any] = {}
    try:
        cfg = load_config()
        brains = cfg.get("brains") if isinstance(cfg, dict) else {}
        boot_key = str(cfg.get("boot_brain") or STATE.current_brain or "normal") if isinstance(cfg, dict) else "normal"
        if isinstance(brains, dict):
            if isinstance(brains.get(boot_key), dict):
                local_entry = dict(brains[boot_key])
            elif brains:
                first_val = next(iter(brains.values()))
                if isinstance(first_val, dict):
                    local_entry = dict(first_val)
    except Exception:
        local_entry = {}
    ollama_base, active_model = _resolve_ollama_endpoint_and_model(local_entry or None)
    installed_models = fetch_installed_ollama_models(ollama_base, timeout=3.0, force_refresh=True)
    max_loaded = os.environ.get("OLLAMA_MAX_LOADED_MODELS", "").strip()
    if installed_models:
        resolved_model = resolve_preferred_ollama_model(
            local_entry or {"base_url": ollama_base, "model": active_model, "fallback_model": "dolphin3:8b"},
            installed_models=installed_models,
        )
        active_model = resolved_model
        ram_note = (
            f"OLLAMA_MAX_LOADED_MODELS={max_loaded}"
            if max_loaded
            else "Tip: run ollama serve with OLLAMA_MAX_LOADED_MODELS=1 on 16 GB Macs"
        )
        checks.append(
            {
                "id": "ollama",
                "name": "Ollama Local Brain",
                "status": "pass",
                "detail": f"Reachable at {ollama_base}; active model: {resolved_model} ({len(installed_models)} installed). {ram_note}.",
                "fix": "",
            }
        )
    else:
        checks.append(
            {
                "id": "ollama",
                "name": "Ollama Local Brain",
                "status": "fail",
                "detail": f"Ollama unreachable or returned no models at {ollama_base} (configured: {active_model}).",
                "fix": "Start Ollama with: OLLAMA_MAX_LOADED_MODELS=1 ollama serve",
            }
        )

    # On Windows / Linux, run native cross-platform checks instead of macOS osascript/TCC probes
    if not platform_bridge.is_macos():
        plat_title = "Windows" if platform_bridge.is_windows() else "Linux"

        # 2. Email Bridge (IMAP / Outlook)
        imap_cfg = platform_bridge.get_imap_config(load_config())
        if imap_cfg:
            im_ok, im_detail = platform_bridge.verify_imap_connection(imap_cfg)
            checks.append(
                {
                    "id": "email_imap",
                    "name": f"Email Bridge ({imap_cfg['label']})",
                    "status": "pass" if im_ok else "fail",
                    "detail": im_detail,
                    "fix": "" if im_ok else "Verify your email address & App Password in the AI Brain & Connectors panel.",
                }
            )
        else:
            checks.append(
                {
                    "id": "email_imap",
                    "name": "Email Bridge (IMAP / Gmail / Outlook)",
                    "status": "warn",
                    "detail": "IMAP inbox is not configured yet (mailto drafts still work automatically).",
                    "fix": "Connect Gmail (App Password) or Outlook IMAP in the AI Brain & Connectors panel (top-right).",
                }
            )

        # 3. Contacts (contacts.json)
        contacts_file_ok = CONTACTS_PATH.exists()
        c_count = 0
        if contacts_file_ok:
            try:
                cdata = json.loads(CONTACTS_PATH.read_text(encoding="utf-8"))
                c_count = len(cdata) if isinstance(cdata, dict) else 0
            except Exception:
                c_count = 0
        checks.append(
            {
                "id": "contacts",
                "name": "Contacts Store (contacts.json)",
                "status": "pass" if c_count > 0 else "warn",
                "detail": f"Loaded {c_count} contact(s) from contacts.json." if c_count > 0 else "contacts.json has 0 contacts.",
                "fix": "" if c_count > 0 else "Export Google/Outlook Contacts (.csv/.vcf) and run: python sync_contacts.py contacts.csv",
            }
        )

        # 4. Local Reminders & Calendar SQLite Store
        try:
            rem_count = len(LOCAL_ORGANIZER.list_incomplete_reminders())
            checks.append(
                {
                    "id": "local_organizer",
                    "name": f"{plat_title} Reminders & Calendar Store",
                    "status": "pass",
                    "detail": f"SQLite Reminders & Calendar ready in {STATE_DB_PATH.name} ({rem_count} active reminder(s)).",
                    "fix": "",
                }
            )
        except Exception as exc:
            checks.append(
                {
                    "id": "local_organizer",
                    "name": f"{plat_title} Reminders & Calendar Store",
                    "status": "fail",
                    "detail": f"SQLite organizer error: {exc}",
                    "fix": "Ensure JARVIS has write permission in its project folder.",
                }
            )

        # 5. WhatsApp Desktop / PowerShell Automation
        ps_bin = platform_bridge._find_powershell() if platform_bridge.is_windows() else None
        checks.append(
            {
                "id": "whatsapp_desktop",
                "name": f"{plat_title} WhatsApp Automation",
                "status": "pass" if (platform_bridge.is_windows() and ps_bin) else "warn",
                "detail": (
                    "PowerShell UI Automation ready for WhatsApp Desktop send, voice calls, and sidebar briefings."
                    if (platform_bridge.is_windows() and ps_bin)
                    else "WhatsApp Web fallback ready (install WhatsApp Desktop from Microsoft Store for full automation)."
                ),
                "fix": "" if (platform_bridge.is_windows() and ps_bin) else "Install WhatsApp Desktop and PowerShell.",
            }
        )

        # 6. Video Studio (ffmpeg & Remotion)
        ff_bin = platform_bridge.find_cli_binary("ffmpeg")
        npx_bin = platform_bridge.find_cli_binary("npx")
        checks.append(
            {
                "id": "creator_studio",
                "name": "Shorts Studio (ffmpeg & Remotion)",
                "status": "pass" if (ff_bin and npx_bin) else "warn",
                "detail": f"ffmpeg={'OK' if ff_bin else 'missing'}, npx/Node={'OK' if npx_bin else 'missing'}.",
                "fix": "" if (ff_bin and npx_bin) else "Install Node.js LTS and ffmpeg (`winget install Gyan.FFmpeg OpenJS.NodeJS.LTS`).",
            }
        )

        pass_count = sum(1 for c in checks if c["status"] == "pass")
        warn_count = sum(1 for c in checks if c["status"] == "warn")
        fail_count = sum(1 for c in checks if c["status"] == "fail")
        overall_status = "fail" if fail_count > 0 else ("warn" if warn_count > 0 else "pass")
        taint = POLICY.get_taint_status()
        issue_names = [f"{c['name']} ({c['status']})" for c in checks if c["status"] != "pass"]
        spoken_summary = (
            f"All {pass_count} {plat_title} diagnostics passed, sir — your AI brain, Email, Contacts, Reminders, Calendar, WhatsApp, and Studio are ready."
            if not issue_names
            else f"{plat_title} diagnostics completed: {pass_count} passed, {warn_count} warning(s), and {fail_count} failed, sir. Items needing attention: {', '.join(issue_names)}."
        )
        return {
            "ok": fail_count == 0,
            "platform": platform_bridge.current_platform(),
            "status": overall_status,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "counts": {"pass": pass_count, "warn": warn_count, "fail": fail_count},
            "policy": {
                "taint_active": bool(taint["tainted"]),
                "taint_source": str(taint["source"] or ""),
                "tier3_timeout_seconds": POLICY.tier3_timeout_seconds,
                "db": STATE_DB_PATH.name,
            },
            "checks": checks,
            "summary": spoken_summary,
        }

    # 2. macOS Mail AppleScript automation
    mail_ok, mail_msg = _probe_osascript_access('tell application "Mail" to count of accounts', timeout=6.0)
    checks.append(
        {
            "id": "apple_mail_automation",
            "name": "Apple Mail Automation",
            "status": "pass" if mail_ok else "fail",
            "detail": f"Apple Mail accessible ({mail_msg} account(s))." if mail_ok else f"Apple Mail access error: {mail_msg}",
            "fix": "" if mail_ok else "Grant Terminal/Python access in System Settings > Privacy & Security > Automation > Mail.",
        }
    )

    # 3. Full Disk Access readiness for ~/Library/Mail/V*/MailData/Envelope Index (STRICTLY READ-ONLY!)
    mail_root = os.path.expanduser("~/Library/Mail")
    fda_status = "warn"
    fda_detail = ""
    fda_fix = "Grant Full Disk Access to Terminal/Python in System Settings > Privacy & Security > Full Disk Access."
    try:
        envelope_candidates = sorted(glob.glob(os.path.join(mail_root, "V*", "MailData", "Envelope Index")))
        if not envelope_candidates:
            # Verify whether ~/Library/Mail itself is readable (PermissionError means FDA denied)
            if os.path.exists(mail_root):
                os.listdir(mail_root)
            fda_status = "warn"
            fda_detail = "No Envelope Index found under ~/Library/Mail/V*/MailData (Apple Mail may not have synced locally yet)."
        else:
            latest_env = envelope_candidates[-1]
            # Strictly read-only 16-byte header probe — NEVER modify Envelope Index!
            with open(latest_env, "rb") as fh:
                header = fh.read(16)
            if header.startswith(b"SQLite format 3") or len(header) > 0:
                fda_status = "pass"
                fda_detail = f"Read-only access verified on {os.path.basename(os.path.dirname(os.path.dirname(latest_env)))}/MailData/Envelope Index."
                fda_fix = ""
            else:
                fda_status = "warn"
                fda_detail = "Envelope Index exists but returned empty header on read-only probe."
    except PermissionError:
        fda_status = "warn"
        fda_detail = "Full Disk Access not granted for ~/Library/Mail/V*/MailData/Envelope Index (read-only check blocked; AppleScript Mail still works)."
    except Exception as exc:
        fda_status = "warn"
        fda_detail = f"Read-only Envelope Index check inconclusive: {exc}"

    checks.append(
        {
            "id": "full_disk_access_mail_envelope",
            "name": "Full Disk Access (Mail Envelope Index, Read-Only)",
            "status": fda_status,
            "detail": fda_detail,
            "fix": fda_fix,
        }
    )

    # 4. Contacts automation
    contacts_ok, contacts_msg = _probe_osascript_access('tell application "Contacts" to count of people', timeout=6.0)
    contacts_file_ok = CONTACTS_PATH.exists()
    if contacts_ok:
        c_status = "pass"
        c_detail = f"Apple Contacts automation OK ({contacts_msg} contact(s))."
        c_fix = ""
    elif contacts_file_ok:
        c_status = "warn"
        c_detail = f"Apple Contacts automation unavailable ({contacts_msg}), but local contacts.json cache is present."
        c_fix = "Grant Terminal/Python access in System Settings > Privacy & Security > Automation > Contacts."
    else:
        c_status = "fail"
        c_detail = f"Apple Contacts automation unavailable ({contacts_msg}) and contacts.json is missing."
        c_fix = "Grant Contacts permission and run sync_contacts.py."
    checks.append(
        {
            "id": "contacts_automation",
            "name": "Contacts Automation",
            "status": c_status,
            "detail": c_detail,
            "fix": c_fix,
        }
    )

    # 5. Reminders automation
    rem_ok, rem_msg = _probe_osascript_access('tell application "Reminders" to count of lists', timeout=6.0)
    checks.append(
        {
            "id": "reminders_automation",
            "name": "Reminders Automation",
            "status": "pass" if rem_ok else "fail",
            "detail": f"Apple Reminders automation OK ({rem_msg} list(s))." if rem_ok else f"Reminders access error: {rem_msg}",
            "fix": "" if rem_ok else "Grant Terminal/Python access in System Settings > Privacy & Security > Automation > Reminders.",
        }
    )

    # 6. Calendar automation
    cal_ok, cal_msg = _probe_osascript_access('tell application "Calendar" to count of calendars', timeout=6.0)
    checks.append(
        {
            "id": "calendar_automation",
            "name": "Calendar Automation",
            "status": "pass" if cal_ok else "fail",
            "detail": f"Apple Calendar automation OK ({cal_msg} calendar(s))." if cal_ok else f"Calendar access error: {cal_msg}",
            "fix": "" if cal_ok else "Grant Terminal/Python access in System Settings > Privacy & Security > Automation > Calendar.",
        }
    )

    # 7. macOS Accessibility status (check real native AXIsProcessTrusted + helper trust, not deprecated UI elements enabled)
    py_ax_trusted = False
    try:
        import ctypes
        _app_svc = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        _app_svc.AXIsProcessTrusted.restype = ctypes.c_bool
        py_ax_trusted = bool(_app_svc.AXIsProcessTrusted())
    except Exception:
        py_ax_trusted = False

    helper_ax_trusted = False
    helper_check_detail = ""
    try:
        h_bin = ensure_macos_whatsapp_send_helper()
        if h_bin and h_bin.is_file():
            h_proc = subprocess.run([str(h_bin), "--check"], capture_output=True, text=True, timeout=5, check=False)
            helper_check_detail = (h_proc.stdout or h_proc.stderr or "").strip()
            helper_ax_trusted = (h_proc.returncode == 0 and "TRUSTED:true" in helper_check_detail)
    except Exception as exc:
        helper_check_detail = str(exc)

    acc_ok, acc_msg = _probe_osascript_access('tell application "System Events" to get UI elements enabled', timeout=5.0)
    if py_ax_trusted or helper_ax_trusted or (acc_ok and acc_msg.strip().lower() == "true"):
        acc_status = "pass"
        acc_detail = (
            f"Accessibility enabled (AXIsProcessTrusted={py_ax_trusted}, helper={helper_ax_trusted}; "
            "WhatsApp auto-send & sidebar briefing ready)."
        )
        acc_fix = ""
    else:
        acc_status = "warn"
        acc_detail = (
            f"Accessibility NOT trusted for this running process (AXIsProcessTrusted={py_ax_trusted}, "
            f"helper={helper_check_detail or 'false'}). On macOS, toggling OFF/ON does not refresh an ad-hoc "
            "app signature — select JARVIS, click '-' to remove it, then '+' to re-add /Applications/JARVIS.app and relaunch."
        )
        acc_fix = (
            "In System Settings > Privacy & Security > Accessibility (Device Control and Data Access): "
            "select JARVIS, click '-' to remove, click '+' to re-add /Applications/JARVIS.app, then Quit & reopen JARVIS."
        )
    checks.append(
        {
            "id": "accessibility",
            "name": "macOS Accessibility",
            "status": acc_status,
            "python_ax_trusted": py_ax_trusted,
            "helper_ax_trusted": helper_ax_trusted,
            "detail": acc_detail,
            "fix": acc_fix,
        }
    )

    # 8. Native EventKit Calendar & Reminders Bridge status
    checks.append(EVENTKIT.get_doctor_check())

    pass_count = sum(1 for c in checks if c["status"] == "pass")
    warn_count = sum(1 for c in checks if c["status"] == "warn")
    fail_count = sum(1 for c in checks if c["status"] == "fail")
    overall_status = "fail" if fail_count > 0 else ("warn" if warn_count > 0 else "pass")
    taint = POLICY.get_taint_status()

    issue_names = [f"{c['name']} ({c['status']})" for c in checks if c["status"] != "pass"]
    if not issue_names:
        spoken_summary = (
            f"All {pass_count} Permission Doctor diagnostics passed, sir — Ollama ({active_model}), "
            "Apple Mail, Full Disk Access, Contacts, Reminders, Calendar, and Accessibility are all ready."
        )
    else:
        spoken_summary = (
            f"Permission Doctor completed: {pass_count} passed, {warn_count} warning(s), and {fail_count} failed, sir. "
            f"Items needing attention: {', '.join(issue_names)}."
        )

    return {
        "ok": fail_count == 0,
        "status": overall_status,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "counts": {"pass": pass_count, "warn": warn_count, "fail": fail_count},
        "policy": {
            "taint_active": bool(taint["tainted"]),
            "taint_source": str(taint["source"] or ""),
            "tier3_timeout_seconds": POLICY.tier3_timeout_seconds,
            "db": STATE_DB_PATH.name,
        },
        "checks": checks,
        "summary": spoken_summary,
    }


def execute_pending_action() -> tuple[int, dict[str, Any]]:
    global PENDING_ACTION, PENDING_ACTION_META
    with STATE.lock:
        action = dict(PENDING_ACTION) if isinstance(PENDING_ACTION, dict) else None
        meta = dict(PENDING_ACTION_META) if isinstance(PENDING_ACTION_META, dict) else None

    if not action:
        return HTTPStatus.OK, {
            "answer": "There is no pending action waiting to be executed, sir.",
            "executed": False,
            "nodes": [],
            "about_notes": False,
        }

    # Tier 3 120-second auto-deny timeout check (supports meta or direct expires_at)
    expired, exp_reason = POLICY.check_pending_expired(meta)
    if not expired:
        expired, exp_reason = POLICY.check_pending_expired(action)
    if expired:
        with STATE.lock:
            PENDING_ACTION = None
            PENDING_ACTION_META = None
        return HTTPStatus.OK, {
            "answer": exp_reason,
            "executed": False,
            "expired": True,
            "auto_denied": True,
            "policy_tier": policy_mod.TIER_3_HARD_STOP,
            "mode": "policy · expired",
            "nodes": [],
            "about_notes": False,
        }

    action_type = action.get("type")

    if action_type == "whatsapp":
        phone = str(action.get("phone", "")).strip()
        text = str(action.get("text", "")).strip()
        name = str(action.get("name", "your contact")).strip()

        if not platform_bridge.is_macos():
            w_res = platform_bridge.windows_whatsapp_send(phone, text)
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            if not w_res.get("ok"):
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "error": f"Failed to open WhatsApp: {w_res.get('error', '')}",
                    "answer": f"I'm afraid I could not open WhatsApp for {name}, sir.",
                    "executed": False,
                    "nodes": [],
                    "about_notes": False,
                }
            POLICY.clear_taint()
            if w_res.get("partial"):
                return HTTPStatus.OK, {
                    "answer": f"Your WhatsApp draft to {name} is open and ready — please press Enter to send it, sir.",
                    "executed": True,
                    "partial": True,
                    "backend": w_res.get("backend", "windows_whatsapp"),
                    "policy_tier": policy_mod.TIER_3_HARD_STOP,
                    "action": {"type": "whatsapp", "name": name, "text": text},
                    "nodes": [],
                    "about_notes": False,
                }
            return HTTPStatus.OK, {
                "answer": f"Sent your WhatsApp message to {name}, sir.",
                "executed": True,
                "backend": w_res.get("backend", "windows_whatsapp"),
                "policy_tier": policy_mod.TIER_3_HARD_STOP,
                "action": {"type": "whatsapp", "name": name, "text": text},
                "nodes": [],
                "about_notes": False,
            }

        url = f"whatsapp://send?phone={phone}&text={urllib.parse.quote(text)}"
        try:
            subprocess.run(["open", url], check=True)
        except Exception as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to open WhatsApp: {exc}",
                "answer": f"I'm afraid I could not open WhatsApp for {name}, sir.",
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }

        try:
            subprocess.run(
                ["osascript", "-e", WHATSAPP_SEND_APPLESCRIPT],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
        except subprocess.CalledProcessError as exc:
            stderr_msg = (exc.stderr or exc.stdout or str(exc)).strip()
            print(f"[jarvis] WhatsApp auto-send osascript failed (rc={exc.returncode}): {stderr_msg}", flush=True)
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            if ACCESSIBILITY_ERROR_RE.search(stderr_msg):
                POLICY.clear_taint()
                return HTTPStatus.OK, {
                    "answer": (
                        f"Your WhatsApp draft to {name} is open and ready — please press Enter to send it, sir. "
                        "Enable Accessibility in System Settings > Privacy & Security > Accessibility for auto-send."
                    ),
                    "executed": True,
                    "partial": True,
                    "accessibility_required": True,
                    "policy_tier": policy_mod.TIER_3_HARD_STOP,
                    "stderr": stderr_msg,
                    "action": {"type": "whatsapp", "name": name, "text": text},
                    "nodes": [],
                    "about_notes": False,
                }
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to press Return in WhatsApp: {stderr_msg}",
                "stderr": stderr_msg,
                "answer": f"Your draft to {name} is open in WhatsApp, sir, though auto-send failed: {stderr_msg}",
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }
        except Exception as exc:
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to press Return in WhatsApp: {exc}",
                "stderr": str(exc),
                "answer": f"Your draft to {name} is open in WhatsApp, sir, though auto-send failed: {exc}",
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }

        with STATE.lock:
            PENDING_ACTION = None
            PENDING_ACTION_META = None
        POLICY.clear_taint()

        return HTTPStatus.OK, {
            "answer": f"Sent your WhatsApp message to {name}, sir.",
            "executed": True,
            "policy_tier": policy_mod.TIER_3_HARD_STOP,
            "action": {"type": "whatsapp", "name": name, "text": text},
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "youtube_upload":
        proj_id = int(action.get("project_id") or 0)
        privacy = str(action.get("privacy_status") or "private").strip()
        title = str(action.get("title") or "").strip()
        res = CREATOR_STUDIO.upload_youtube_short(
            proj_id,
            privacy_status=privacy,
            title_override=title or None,
        )
        with STATE.lock:
            PENDING_ACTION = None
            PENDING_ACTION_META = None
        if not res.get("ok"):
            return HTTPStatus.BAD_GATEWAY, {
                "error": res.get("error", "YouTube upload failed."),
                "answer": f"I could not upload Reel #{proj_id} to YouTube, sir: {res.get('error', 'unknown error')}",
                "executed": False,
                "policy_tier": policy_mod.TIER_3_HARD_STOP,
                "mode": "creator · upload",
                "nodes": [],
                "about_notes": False,
            }
        POLICY.clear_taint()
        vid_id = res.get("video_id", "")
        studio_url = res.get("url", "")
        return HTTPStatus.OK, {
            "answer": (
                f'Uploaded Reel #{proj_id} ("{title}") to YouTube as {privacy}, sir'
                + (f" (video ID {vid_id})." if vid_id else ".")
            ),
            "executed": True,
            "policy_tier": policy_mod.TIER_3_HARD_STOP,
            "mode": "creator · upload",
            "youtube_upload": res,
            "sources": [{"title": f"YouTube Studio · {title}", "url": studio_url, "source": "YouTube Studio", "date": "Now"}] if studio_url else [],
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "whatsapp_call":
        phone = str(action.get("phone", "")).strip()
        name = str(action.get("name", "your contact")).strip()
        status_code, payload = run_whatsapp_call(name, phone)
        if status_code == HTTPStatus.OK or payload.get("stderr") is not None:
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
        return status_code, payload

    if action_type == "email":
        to_addr = str(action.get("to", "")).strip()
        name = str(action.get("name", to_addr)).strip()
        subject = str(action.get("subject", "")).strip()
        body = str(action.get("body", "")).strip()

        if not platform_bridge.is_macos():
            imap_cfg = platform_bridge.get_imap_config(load_config())
            d_res = platform_bridge.create_email_draft_windows(to_addr, subject, body, imap_cfg=imap_cfg)
            if not d_res.get("ok"):
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "error": f"Failed to open Mail draft: {d_res.get('error', '')}",
                    "answer": f"I'm afraid I could not open a Mail draft to {name}, sir: {d_res.get('error', '')}",
                    "executed": False,
                    "nodes": [],
                    "about_notes": False,
                }
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            POLICY.clear_taint()
            backend_name = str(d_res.get("backend") or "mailto")
            detail_msg = str(d_res.get("detail") or f'Opened a pre-filled Mail draft to {name} ({to_addr})')
            return HTTPStatus.OK, {
                "answer": f'{detail_msg} To {name} ({to_addr}) with subject "{subject}", sir. Nothing was auto-sent.',
                "executed": True,
                "backend": backend_name,
                "policy_tier": policy_mod.TIER_3_HARD_STOP,
                "action": {"type": "email", "name": name, "to": to_addr, "subject": subject, "body": body},
                "nodes": [],
                "about_notes": False,
            }

        try:
            subprocess.run(
                ["osascript", "-e", MAIL_DRAFT_APPLESCRIPT, to_addr, subject, body],
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as exc:
            stderr_msg = (exc.stderr or exc.stdout or str(exc)).strip()
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to open Mail draft: {stderr_msg}",
                "stderr": stderr_msg,
                "answer": f"I'm afraid I could not open a Mail draft to {name}, sir: {stderr_msg}",
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }
        except Exception as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to open Mail draft: {exc}",
                "stderr": str(exc),
                "answer": f"I'm afraid I could not open a Mail draft to {name}, sir: {exc}",
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }

        with STATE.lock:
            PENDING_ACTION = None
            PENDING_ACTION_META = None
        POLICY.clear_taint()

        return HTTPStatus.OK, {
            "answer": f'Opened a pre-filled Mail draft to {name} ({to_addr}) with subject "{subject}", sir. Nothing was auto-sent.',
            "executed": True,
            "policy_tier": policy_mod.TIER_3_HARD_STOP,
            "action": {"type": "email", "name": name, "to": to_addr, "subject": subject, "body": body},
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "reminder":
        title = str(action.get("title", "")).strip()
        due_iso = str(action.get("due_iso") or "").strip()
        due_display = str(action.get("due_display") or "").strip()

        if not platform_bridge.is_macos():
            loc_res = LOCAL_ORGANIZER.create_reminder(title=title, due_iso=due_iso or None)
            if not loc_res.get("ok"):
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "error": loc_res.get("error", "Failed to save reminder."),
                    "answer": f'I could not save the reminder "{title}", sir.',
                    "executed": False,
                    "nodes": [],
                    "about_notes": False,
                }
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            undo_id = POLICY.log_undoable_action(
                "reminder_create",
                f'Reminder "{title}"',
                {
                    "reminder_id": loc_res.get("reminder_id", ""),
                    "calendar_item_id": loc_res.get("calendar_item_id", ""),
                    "last_modified": loc_res.get("last_modified"),
                    "title": title,
                    "due_iso": due_iso or None,
                    "source": "local_sqlite",
                },
            )
            when_suffix = f" for {due_display}" if due_display else ""
            if platform_bridge.is_windows():
                threading.Thread(
                    target=platform_bridge.send_windows_toast,
                    args=("JARVIS Reminder Saved", f"{title}{when_suffix}"),
                    daemon=True,
                ).start()
            return HTTPStatus.OK, {
                "answer": f'Added "{title}"{when_suffix} to your Reminders, sir.',
                "executed": True,
                "backend": "local_sqlite",
                "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
                "undo_id": undo_id,
                "action": {"type": "reminder", "title": title, "due_iso": due_iso or None},
                "nodes": [],
                "about_notes": False,
            }

        # Try native EventKit (<50 ms) first; fall back transparently to JXA if unavailable/unauthorized
        ek_res = EVENTKIT.create_reminder(title=title, due_iso=due_iso or None)
        if ek_res.get("ok") and not ek_res.get("fallback_needed"):
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            undo_id = POLICY.log_undoable_action(
                "reminder_create",
                f'Reminder "{title}"',
                {
                    "reminder_id": ek_res.get("reminder_id", ""),
                    "calendar_item_id": ek_res.get("calendar_item_id", ""),
                    "last_modified": ek_res.get("last_modified"),
                    "title": title,
                    "due_iso": due_iso or None,
                    "source": "eventkit",
                },
            )
            when_suffix = f" for {due_display}" if due_display else ""
            return HTTPStatus.OK, {
                "answer": f'Added "{title}"{when_suffix} to Apple Reminders, sir.',
                "executed": True,
                "backend": "eventkit",
                "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
                "undo_id": undo_id,
                "action": {"type": "reminder", "title": title, "due_iso": due_iso or None},
                "nodes": [],
                "about_notes": False,
            }

        try:
            rem_proc = subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", REMINDER_JXA_SCRIPT, title, due_iso],
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as exc:
            stderr_msg = (exc.stderr or exc.stdout or str(exc)).strip()
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to create Apple Reminder: {stderr_msg}",
                "stderr": stderr_msg,
                "answer": f'I could not add the reminder "{title}" to Apple Reminders, sir: {stderr_msg}',
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }
        except Exception as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to create Apple Reminder: {exc}",
                "stderr": str(exc),
                "answer": f'I could not add the reminder "{title}" to Apple Reminders, sir: {exc}',
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }

        with STATE.lock:
            PENDING_ACTION = None
            PENDING_ACTION_META = None

        raw_rem_id = str(getattr(rem_proc, "stdout", "") or "").strip()
        if raw_rem_id.upper() == "OK" or "MagicMock" in raw_rem_id:
            raw_rem_id = ""
        undo_id = POLICY.log_undoable_action(
            "reminder_create",
            f'Reminder "{title}"',
            {"reminder_id": raw_rem_id, "title": title, "due_iso": due_iso or None, "source": "jxa"},
        )

        when_suffix = f" for {due_display}" if due_display else ""
        return HTTPStatus.OK, {
            "answer": f'Added "{title}"{when_suffix} to Apple Reminders, sir.',
            "executed": True,
            "backend": "jxa",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "undo_id": undo_id,
            "action": {"type": "reminder", "title": title, "due_iso": due_iso or None},
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "delete_reminder":
        reminder_id = str(action.get("reminder_id", "")).strip()
        title = str(action.get("title", "")).strip()
        due_display = str(action.get("due_display") or "").strip()
        if not reminder_id:
            return HTTPStatus.BAD_REQUEST, {
                "error": "Missing reminder_id in pending delete_reminder action.",
                "answer": "I'm afraid the reminder identifier is missing, sir — nothing was deleted.",
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }

        if not platform_bridge.is_macos():
            loc_del = LOCAL_ORGANIZER.delete_reminder(reminder_id)
            if not loc_del.get("ok"):
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "error": loc_del.get("error", "Failed to delete reminder."),
                    "answer": f'I could not delete the reminder "{title}", sir.',
                    "executed": False,
                    "nodes": [],
                    "about_notes": False,
                }
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            POLICY.clear_taint()
            due_suffix = f" ({due_display})" if due_display else ""
            return HTTPStatus.OK, {
                "answer": f'Deleted the reminder "{title}"{due_suffix}, sir.',
                "executed": True,
                "backend": "local_sqlite",
                "policy_tier": policy_mod.TIER_3_HARD_STOP,
                "action": {
                    "type": "delete_reminder",
                    "reminder_id": reminder_id,
                    "title": title,
                    "due_display": due_display or None,
                },
                "nodes": [],
                "about_notes": False,
            }

        ek_del = EVENTKIT.delete_reminder(reminder_id)
        if ek_del.get("ok") and not ek_del.get("fallback_needed"):
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            POLICY.clear_taint()
            due_suffix = f" ({due_display})" if due_display else ""
            return HTTPStatus.OK, {
                "answer": f'Deleted the reminder "{title}"{due_suffix} from Apple Reminders, sir.',
                "executed": True,
                "backend": "eventkit",
                "policy_tier": policy_mod.TIER_3_HARD_STOP,
                "action": {
                    "type": "delete_reminder",
                    "reminder_id": reminder_id,
                    "title": title,
                    "due_display": due_display or None,
                },
                "nodes": [],
                "about_notes": False,
            }

        try:
            subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", DELETE_REMINDER_JXA_SCRIPT, reminder_id],
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as exc:
            stderr_msg = (exc.stderr or exc.stdout or str(exc)).strip()
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to delete Apple Reminder: {stderr_msg}",
                "stderr": stderr_msg,
                "answer": f'I could not delete the reminder "{title}" from Apple Reminders, sir: {stderr_msg}',
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }
        except Exception as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to delete Apple Reminder: {exc}",
                "stderr": str(exc),
                "answer": f'I could not delete the reminder "{title}" from Apple Reminders, sir: {exc}',
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }

        with STATE.lock:
            PENDING_ACTION = None
            PENDING_ACTION_META = None
        POLICY.clear_taint()

        due_suffix = f" ({due_display})" if due_display else ""
        return HTTPStatus.OK, {
            "answer": f'Deleted the reminder "{title}"{due_suffix} from Apple Reminders, sir.',
            "executed": True,
            "backend": "jxa",
            "policy_tier": policy_mod.TIER_3_HARD_STOP,
            "action": {
                "type": "delete_reminder",
                "reminder_id": reminder_id,
                "title": title,
                "due_display": due_display or None,
            },
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "calendar":
        title = str(action.get("title", "")).strip()
        start_iso = str(action.get("start_iso") or "").strip()
        end_iso = str(action.get("end_iso") or "").strip()
        when_display = str(action.get("when_display") or start_iso).strip()

        if not platform_bridge.is_macos():
            loc_cal = LOCAL_ORGANIZER.create_calendar_event(title=title, start_iso=start_iso, end_iso=end_iso)
            if not loc_cal.get("ok"):
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "error": loc_cal.get("error", "Failed to save calendar event."),
                    "answer": f'I could not add "{title}" to Calendar, sir.',
                    "executed": False,
                    "nodes": [],
                    "about_notes": False,
                }
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            undo_id = POLICY.log_undoable_action(
                "calendar_create",
                f'Calendar event "{title}"',
                {
                    "event_id": loc_cal.get("event_id", ""),
                    "calendar_item_id": loc_cal.get("calendar_item_id", ""),
                    "last_modified": loc_cal.get("last_modified"),
                    "title": title,
                    "start_iso": start_iso,
                    "end_iso": end_iso,
                    "source": "local_sqlite",
                },
            )
            if platform_bridge.is_windows():
                threading.Thread(
                    target=platform_bridge.send_windows_toast,
                    args=("JARVIS Calendar Event", f"{title} — {when_display}"),
                    daemon=True,
                ).start()
            return HTTPStatus.OK, {
                "answer": f'Added "{title}" on {when_display} to your Calendar, sir.',
                "executed": True,
                "backend": "local_sqlite",
                "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
                "undo_id": undo_id,
                "action": {"type": "calendar", "title": title, "start_iso": start_iso, "end_iso": end_iso},
                "nodes": [],
                "about_notes": False,
            }

        # Try native EventKit (<50 ms) first; fall back transparently to JXA if unavailable/unauthorized
        ek_cal = EVENTKIT.create_calendar_event(title=title, start_iso=start_iso, end_iso=end_iso)
        if ek_cal.get("ok") and not ek_cal.get("fallback_needed"):
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            undo_id = POLICY.log_undoable_action(
                "calendar_create",
                f'Calendar event "{title}"',
                {
                    "event_id": ek_cal.get("event_id", ""),
                    "calendar_item_id": ek_cal.get("calendar_item_id", ""),
                    "last_modified": ek_cal.get("last_modified"),
                    "title": title,
                    "start_iso": start_iso,
                    "end_iso": end_iso,
                    "source": "eventkit",
                },
            )
            return HTTPStatus.OK, {
                "answer": f'Added "{title}" on {when_display} to Apple Calendar, sir.',
                "executed": True,
                "backend": "eventkit",
                "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
                "undo_id": undo_id,
                "action": {"type": "calendar", "title": title, "start_iso": start_iso, "end_iso": end_iso},
                "nodes": [],
                "about_notes": False,
            }

        try:
            subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", CALENDAR_JXA_SCRIPT, title, start_iso, end_iso],
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as exc:
            stderr_msg = (exc.stderr or exc.stdout or str(exc)).strip()
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to create Apple Calendar event: {stderr_msg}",
                "stderr": stderr_msg,
                "answer": f'I could not add "{title}" to Apple Calendar, sir: {stderr_msg}',
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }
        except Exception as exc:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": f"Failed to create Apple Calendar event: {exc}",
                "stderr": str(exc),
                "answer": f'I could not add "{title}" to Apple Calendar, sir: {exc}',
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }

        with STATE.lock:
            PENDING_ACTION = None
            PENDING_ACTION_META = None

        undo_id = POLICY.log_undoable_action(
            "calendar_create",
            f'Calendar event "{title}"',
            {"title": title, "start_iso": start_iso, "end_iso": end_iso},
        )

        return HTTPStatus.OK, {
            "answer": f'Added "{title}" on {when_display} to Apple Calendar, sir.',
            "executed": True,
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "undo_id": undo_id,
            "action": {"type": "calendar", "title": title, "start_iso": start_iso, "end_iso": end_iso},
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "study_deadlines_batch":
        deadlines = list(action.get("deadlines") or [])
        if not deadlines:
            with STATE.lock:
                PENDING_ACTION = None
                PENDING_ACTION_META = None
            return HTTPStatus.OK, {
                "answer": "No deadlines were staged to add, sir.",
                "executed": False,
                "nodes": [],
                "about_notes": False,
            }
        created_items: list[dict[str, Any]] = []
        failed_items: list[str] = []
        undo_ids: list[int] = []
        for item in deadlines:
            d_title = str(item.get("title") or "").strip()
            d_iso = str(item.get("due_iso") or "").strip()
            d_cite = str(item.get("citation") or "").strip()
            rem_label = f"{d_title} {d_cite}".strip() if d_cite else d_title
            if not platform_bridge.is_macos():
                loc_r = LOCAL_ORGANIZER.create_reminder(title=rem_label, due_iso=d_iso or None)
                if loc_r.get("ok"):
                    uid = POLICY.log_undoable_action(
                        "reminder_create",
                        f'Deadline "{rem_label}"',
                        {
                            "reminder_id": loc_r.get("reminder_id", ""),
                            "calendar_item_id": loc_r.get("calendar_item_id", ""),
                            "last_modified": loc_r.get("last_modified"),
                            "title": rem_label,
                            "due_iso": d_iso or None,
                            "source": "local_sqlite",
                        },
                    )
                    undo_ids.append(uid)
                    created_items.append({"title": rem_label, "due_iso": d_iso, "backend": "local_sqlite"})
                else:
                    failed_items.append(f"{d_title}: {loc_r.get('error', 'failed')}")
                continue
            ek_res = EVENTKIT.create_reminder(title=rem_label, due_iso=d_iso or None)
            if ek_res.get("ok") and not ek_res.get("fallback_needed"):
                uid = POLICY.log_undoable_action(
                    "reminder_create",
                    f'Deadline "{rem_label}"',
                    {
                        "reminder_id": ek_res.get("reminder_id", ""),
                        "calendar_item_id": ek_res.get("calendar_item_id", ""),
                        "last_modified": ek_res.get("last_modified"),
                        "title": rem_label,
                        "due_iso": d_iso or None,
                        "source": "eventkit",
                    },
                )
                undo_ids.append(uid)
                created_items.append({"title": rem_label, "due_iso": d_iso, "backend": "eventkit"})
                continue
            try:
                rem_proc = subprocess.run(
                    ["osascript", "-l", "JavaScript", "-e", REMINDER_JXA_SCRIPT, rem_label, d_iso],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                raw_id = str(getattr(rem_proc, "stdout", "") or "").strip()
                if raw_id.upper() == "OK" or "MagicMock" in raw_id:
                    raw_id = ""
                uid = POLICY.log_undoable_action(
                    "reminder_create",
                    f'Deadline "{rem_label}"',
                    {"reminder_id": raw_id, "title": rem_label, "due_iso": d_iso or None, "source": "jxa"},
                )
                undo_ids.append(uid)
                created_items.append({"title": rem_label, "due_iso": d_iso, "backend": "jxa"})
            except Exception as exc:
                failed_items.append(f"{d_title}: {exc}")

        with STATE.lock:
            PENDING_ACTION = None
            PENDING_ACTION_META = None

        fail_note = f" ({len(failed_items)} failed)" if failed_items else ""
        return HTTPStatus.OK, {
            "answer": f"Added {len(created_items)} verified study deadline(s) to Apple Reminders{fail_note}, sir.",
            "executed": bool(created_items),
            "created_count": len(created_items),
            "created": created_items,
            "failed": failed_items,
            "undo_ids": undo_ids,
            "mode": "study · deadlines",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "action": {"type": "study_deadlines_batch", "count": len(created_items)},
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "close_app":
        app_target = str(action.get("app") or "").strip()
        res_cl = desktop_mod.close_application(app_target)
        with STATE.lock:
            PENDING_ACTION = None
            PENDING_ACTION_META = None
        if res_cl.get("ok"):
            POLICY.clear_taint()
            return HTTPStatus.OK, {
                "answer": str(res_cl.get("answer") or f"Closed {app_target}, sir."),
                "executed": True,
                "mode": "desktop · app",
                "policy_tier": policy_mod.TIER_3_HARD_STOP,
                "action": {"type": "close_app", "app": app_target},
                "nodes": [],
                "about_notes": False,
            }
        return HTTPStatus.INTERNAL_SERVER_ERROR, {
            "error": str(res_cl.get("error") or f"Could not close {app_target}."),
            "answer": str(res_cl.get("answer") or f"I could not close {app_target}, sir."),
            "executed": False,
            "nodes": [],
            "about_notes": False,
        }

    if action_type == "lock_screen":
        res_lk = desktop_mod.lock_screen()
        with STATE.lock:
            PENDING_ACTION = None
            PENDING_ACTION_META = None
        if res_lk.get("ok"):
            POLICY.clear_taint()
            return HTTPStatus.OK, {
                "answer": str(res_lk.get("answer") or "Locking your screen now, sir."),
                "executed": True,
                "mode": "desktop · system",
                "policy_tier": policy_mod.TIER_3_HARD_STOP,
                "action": {"type": "lock_screen"},
                "nodes": [],
                "about_notes": False,
            }
        return HTTPStatus.INTERNAL_SERVER_ERROR, {
            "error": "Failed to lock screen.",
            "answer": "I could not lock the screen right now, sir.",
            "executed": False,
            "nodes": [],
            "about_notes": False,
        }

    return HTTPStatus.BAD_REQUEST, {
        "error": f"Unsupported pending action type: {action_type!r}",
        "executed": False,
        "nodes": [],
        "about_notes": False,
    }


def cancel_pending_action() -> tuple[int, dict[str, Any]]:
    global PENDING_ACTION, PENDING_ACTION_META, PENDING_DISAMBIGUATION
    with STATE.lock:
        action = PENDING_ACTION
        disambig = PENDING_DISAMBIGUATION
        PENDING_ACTION = None
        PENDING_ACTION_META = None
        PENDING_DISAMBIGUATION = None

    if not action and not disambig:
        return HTTPStatus.OK, {
            "answer": "Nothing was pending, sir — all clear.",
            "cancelled": False,
            "nodes": [],
            "about_notes": False,
        }

    if action:
        atype = action.get("type")
        if atype == "whatsapp":
            msg = f"Cancelled the drafted WhatsApp message to {action.get('name', 'your contact')}, sir."
        elif atype == "whatsapp_call":
            msg = f"Cancelled the WhatsApp call to {action.get('name', 'your contact')}, sir."
        elif atype == "email":
            msg = f"Cancelled the email draft to {action.get('name', 'your contact')}, sir."
        elif atype == "reminder":
            msg = f'Cancelled the reminder "{action.get("title", "")}", sir.'
        elif atype == "delete_reminder":
            msg = f'Kept the reminder "{action.get("title", "")}" untouched, sir.'
        elif atype == "calendar":
            msg = f'Cancelled the calendar event "{action.get("title", "")}", sir.'
        else:
            msg = "Cancelled the pending action, sir."
    else:
        disambig_type = (disambig or {}).get("type")
        query = str((disambig or {}).get("query", "that contact")).strip()
        if disambig_type == "delete_reminder":
            msg = f'Cancelled deleting any reminder matching "{query}", sir.'
        elif disambig_type == "whatsapp_call":
            msg = f"Cancelled the WhatsApp call for {query}, sir."
        else:
            kind = "email" if disambig_type == "email" else "WhatsApp"
            msg = f"Cancelled the {kind} draft for {query}, sir."
    return HTTPStatus.OK, {
        "answer": msg,
        "cancelled": True,
        "nodes": [],
        "about_notes": False,
    }


class BrainConfigError(Exception):
    """Raised when the selected brain entry or API key is missing/placeholder."""


class BrainUpstreamError(Exception):
    """Raised when the LLM provider returns an API or network error."""


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        raise BrainConfigError("config.json not found in project root.")
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BrainConfigError(f"config.json is invalid JSON: {exc}") from exc
    if not isinstance(data, dict) or "brains" not in data or "boot_brain" not in data:
        raise BrainConfigError("config.json must define 'boot_brain' and 'brains'.")
    return data


def load_notes() -> list[dict[str, Any]]:
    """
    Load nodes from viewer/graph-data.js (authoritative index order) and enrich
    with full markdown text from .notes_index.json when indices match.
    """
    if not GRAPH_DATA_PATH.exists():
        return []
    raw_js = GRAPH_DATA_PATH.read_text(encoding="utf-8")
    prefix = "const GRAPH = "
    idx = raw_js.find(prefix)
    if idx == -1:
        return []
    json_str = raw_js[idx + len(prefix) :].strip().rstrip(";")
    graph = json.loads(json_str)
    nodes: list[dict[str, Any]] = graph.get("nodes", [])

    # Optionally attach full content from server-side index (never exposed to browser)
    if SERVER_INDEX_PATH.exists():
        try:
            full_index = json.loads(SERVER_INDEX_PATH.read_text(encoding="utf-8"))
            records = full_index.get("nodes", [])
            if len(records) == len(nodes):
                for i, rec in enumerate(records):
                    if rec.get("id") == i and rec.get("label") == nodes[i].get("label"):
                        nodes[i]["content"] = rec.get("content") or nodes[i].get("excerpt", "")
        except Exception:
            pass

    for i, node in enumerate(nodes):
        node.setdefault("content", node.get("excerpt", ""))
        node["id"] = i
    return nodes


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in TOKEN_RE.findall(text.lower()):
        if len(raw) < 2 or raw in STOPWORDS:
            continue
        tokens.append(raw)
        if len(raw) > 4 and raw.endswith("s") and not raw.endswith("ss"):
            tokens.append(raw[:-1])
    return tokens


def compute_idf(notes: list[dict[str, Any]]) -> dict[str, float]:
    doc_freq: dict[str, int] = {}
    total = max(len(notes), 1)
    for note in notes:
        seen = set(
            tokenize(
                f"{note.get('label', '')} {note.get('group', '')} {note.get('content') or note.get('excerpt') or ''}"
            )
        )
        for tok in seen:
            doc_freq[tok] = doc_freq.get(tok, 0) + 1
    return {tok: math.log((total + 1.0) / (df + 1.0)) + 1.0 for tok, df in doc_freq.items()}


def score_note(
    note: dict[str, Any],
    query: str,
    q_tokens: set[str],
    idf: dict[str, float],
) -> tuple[float, bool]:
    if not q_tokens:
        return 0.0, False
    label = str(note.get("label", ""))
    group = str(note.get("group", ""))
    body = str(note.get("content") or note.get("excerpt") or "")

    title_tokens = set(tokenize(label))
    group_tokens = set(tokenize(group))
    body_tokens_list = tokenize(body)
    body_counts: dict[str, int] = {}
    for tok in body_tokens_list:
        body_counts[tok] = body_counts.get(tok, 0) + 1

    score = 0.0
    exact_title_hit = bool(label and len(label) >= 3 and label.lower() in query.lower())
    if exact_title_hit:
        score += 14.0

    # Weight title matches much higher than body matches, scaled by token specificity (IDF)
    for tok in (q_tokens & title_tokens):
        score += 4.5 * idf.get(tok, 1.5)

    # Moderate boost for folder/group matches
    for tok in (q_tokens & group_tokens):
        score += 1.8 * idf.get(tok, 1.5)

    # Body keyword overlap with specificity weighting and capped frequency bonus
    for tok in q_tokens:
        cnt = body_counts.get(tok, 0)
        if cnt:
            score += 0.85 * idf.get(tok, 1.5) * (1.0 + min(cnt - 1, 4) * 0.2)

    return score, exact_title_hit


def classify_and_select_notes(
    notes: list[dict[str, Any]],
    question: str,
    last_user_question: str = "",
    last_about_notes: bool = False,
    k: int = TOP_K_NOTES,
) -> tuple[bool, list[dict[str, Any]]]:
    """
    Decide FIRST whether the question is about the user's notes (vs small talk,
    opinions, or identity questions), and if so return only genuinely relevant
    source notes (1..6, or [] if the notes do not cover the question).
    """
    q_clean = question.strip()
    if not q_clean:
        return False, []

    # 1. Trigger-only redo ("Don't hold back.") or explicit identity / time / greeting never moves camera
    if is_furious_only_message(q_clean) or META_IDENTITY_RE.search(q_clean):
        return False, []

    # Strip delivery trigger phrases before scoring note relevance
    q_for_scoring = FURIOUS_TRIGGER_RE.sub(" ", q_clean).strip() or q_clean
    q_tokens = set(tokenize(q_for_scoring))
    idf = compute_idf(notes)

    raw_scored: list[tuple[float, bool, int, dict[str, Any]]] = []
    any_exact_title = False
    for idx, note in enumerate(notes):
        s, exact_hit = score_note(note, q_for_scoring, q_tokens, idf)
        if exact_hit:
            any_exact_title = True
        raw_scored.append((s, exact_hit, idx, note))

    # 2. Pure opinion / banter questions (including broad opinions like "What do you think of my notes?")
    # never move the camera unless the user explicitly names a specific note title
    if OPINION_BANTER_RE.search(q_for_scoring) and not any_exact_title:
        return False, []

    raw_scored.sort(key=lambda item: (-item[0], item[2]))
    top_direct_score = raw_scored[0][0] if raw_scored else 0.0

    # 3. Carry over prior note context ONLY for genuine short pronoun follow-ups
    use_followup = (
        last_about_notes
        and bool(last_user_question)
        and top_direct_score < MIN_NOTE_SCORE * 1.5
        and (bool(FOLLOWUP_PRONOUN_RE.search(q_clean)) or len(q_tokens) <= 2)
    )
    if use_followup:
        prev_tokens = set(tokenize(last_user_question))
        combined_scored: list[tuple[float, bool, int, dict[str, Any]]] = []
        for s, exact_hit, idx, note in raw_scored:
            prev_s, _ = score_note(note, last_user_question, prev_tokens, idf)
            combined_scored.append((s + 0.55 * prev_s, exact_hit, idx, note))
        combined_scored.sort(key=lambda item: (-item[0], item[2]))
        scored = combined_scored
    else:
        scored = raw_scored

    if not scored or scored[0][0] < MIN_NOTE_SCORE:
        # Factual question not covered by the indexed notes (or pure small talk with zero overlap)
        return True, []

    top_score = scored[0][0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0

    # Focused note lookup vs broad cross-note cluster:
    # - When one note strongly dominates (e.g., exact title match or >2.1x runner-up), keep only strong matches (1–3)
    # - When several notes score comparably, keep the relevant cluster (up to k=6)
    if scored[0][1] or (top_score >= 12.0 and second_score < top_score * 0.52):
        cutoff = max(MIN_NOTE_SCORE, top_score * 0.42)
    else:
        cutoff = max(MIN_NOTE_SCORE, top_score * 0.45)

    selected = [item[3] for item in scored[: min(k, len(scored))] if item[0] >= cutoff]
    return True, selected


def build_system_prompt(
    selected_notes: list[dict[str, Any]],
    model_id: str,
    about_notes: bool,
    all_notes: list[dict[str, Any]] | None = None,
    math_result: tuple[str, str] | None = None,
    web_results: list[dict[str, str]] | None = None,
    private_missing: bool = False,
    web_mode: str = "",
    profile_md: str | None = None,
    scoped_facts: list[dict[str, Any]] | None = None,
) -> str:
    now_dt = datetime.now()
    now_str = now_dt.strftime("%I:%M %p").lstrip("0")
    today_iso = now_dt.date().isoformat()
    today_human = now_dt.strftime("%B %d, %Y")
    identity_line = (
        f"Your current underlying model is {model_id}. "
        "If asked which model or brain you are, say exactly that name. Never invent a different one.\n"
        f"Current local date and time: {today_human} ({today_iso}), {now_str}.\n"
        f"{LOCAL_MAC_AUTH_INSTRUCTION}\n"
        "NO FABRICATED INBOX DATA: Never claim to read, summarize, or invent emails, WhatsApp messages, "
        "or calendar events from the knowledge-graph notes; if asked about personal emails or messages "
        "without live inbox data loaded on this turn, state clearly that live inbox data was not loaded.\n"
        "No external action tools were executed on this turn and you have no action receipt — "
        "if asked to send, book, edit, or execute anything, decline politely instead of claiming it was done."
    )

    if math_result is not None:
        expr, val = math_result
        mode_block = (
            "CONTEXT: Exact deterministic math computation (NOT a note lookup).\n"
            f"Expression: {expr}\n"
            f"Exact computed answer: {val}\n"
            f"State the exact result ({val}) clearly in character in 1–2 concise plain-prose spoken sentences. "
            "Do not alter or recompute the number."
        )
    elif private_missing:
        mode_block = (
            "CRITICAL — PRIVATE/PERSONAL DETAIL NOT IN NOTES:\n"
            "Zero notes in the archive cover this private/personal question.\n"
            "Do NOT guess and do NOT invent any password, credential, account detail, or fictional story.\n"
            "Reply in ONE brief, dignified sentence stating plainly that your notes do not cover this."
        )
    elif web_results:
        web_blob = _format_live_snippets_for_prompt(web_results, limit=5)
        mode_label = {
            "web · news": "live Google News headlines and summaries",
            "web · weather": "live weather telemetry and search snippets",
            "web · google": "live Google web search results",
        }.get(web_mode, "live web search results")
        mode_block = (
            f"CONTEXT: Live web query answered using {mode_label} (NOT from the user's personal notes).\n"
            f"Today's exact local date is {today_human} ({today_iso}).\n"
            "STRICT GROUNDING RULES:\n"
            "1. Base your answer STRICTLY on the live results provided below. Trust them over older pretraining knowledge.\n"
            "2. NEVER invent dates, release schedules, scores, prices, cast members, numbers, or facts that are not explicitly stated in the snippets.\n"
            "3. If the snippets do not state a specific date or fact the user asked for, say so plainly rather than guessing.\n"
            "4. Answer in 2–4 concise, voice-friendly plain-prose sentences (no markdown, no bullet lists, no headings, no URLs read aloud).\n"
            "5. Do NOT say 'my notes do not cover that'.\n\n"
            f"LIVE RESULTS:\n{web_blob}"
        )
    elif not about_notes:
        archive_hint = ""
        if all_notes:
            groups = sorted({str(n.get("group", "")) for n in all_notes if n.get("group")})
            sample_titles = ", ".join(str(n.get("label", "")) for n in all_notes[:10])
            archive_hint = (
                f"\nArchive overview (for context if asked your opinion of the user's notes): "
                f"{len(all_notes)} notes across folders {', '.join(groups)} "
                f"(including {sample_titles})."
            )
        mode_block = (
            "CONTEXT: General knowledge, concept, comparison, small talk, opinion, time, or identity question — NOT a personal note lookup.\n"
            "Answer freely and naturally in character in 2–4 plain-prose spoken sentences. Do not invent fake note citations or private user facts."
            f"{archive_hint}"
        )
    elif selected_notes:
        sections: list[str] = []
        for note in selected_notes:
            body = str(note.get("content") or note.get("excerpt") or "").strip()
            if len(body) > 2200:
                body = body[:2200].rstrip() + "…"
            sections.append(f"### {note['label']} (folder: {note['group']})\n{body}")
        notes_blob = "\n\n".join(sections)
        mode_block = (
            "CONTEXT: The user asked about their notes. Use ONLY facts present in the matched notes below.\n"
            "Give ONE witty sentence plus the essential facts — never recite the note back (it is on their screen).\n"
            "If the matched notes do not actually answer the specific question, say so plainly with dignity rather than pretending a related note is the answer.\n\n"
            f"MATCHED NOTES:\n{notes_blob}"
        )
    else:
        mode_block = (
            "CONTEXT: No personal notes matched this query.\n"
            "If it is a general world knowledge question, concept, comparison, or opinion, answer freely in 2–4 concise plain-prose spoken sentences.\n"
            "Only decline if the user is asking for private/personal details not present in their notes."
        )

    memory_blocks: list[str] = []
    prof_text = MEMORY_GRAPH.load_profile_md() if profile_md is None else str(profile_md or "").strip()
    if prof_text:
        memory_blocks.append(f"USER PROFILE (Layer 1 — editable profile.md):\n{prof_text}")
    if scoped_facts:
        fact_lines = [
            f"- [{f.get('scope_tag', 'general')}] {f.get('entity', '')} · {f.get('attribute', '')}: {f.get('fact', '')}"
            for f in scoped_facts[:6]
        ]
        memory_blocks.append("REMEMBERED FACTS (Layer 2/3 — active bi-temporal facts):\n" + "\n".join(fact_lines))

    mem_section = ("\n\n" + "\n\n".join(memory_blocks)) if memory_blocks else ""
    return f"{JARVIS_PERSONA}\n\n{identity_line}{mem_section}\n\n{mode_block}"


def assemble_system_prompt(
    entry: dict[str, Any],
    system_prompt: str,
    messages: list[dict[str, str]],
) -> str:
    """
    Build the exact system prompt sent to any brain:
      1. Persona + per-turn identity + context (system_prompt)
      2. Optional per-brain system_suffix
      3. FURIOUS_DELIVERY_INSTRUCTION — ONLY if triggered by the newest user message,
         placed LAST so it outranks both persona and per-brain suffix.
    """
    system_suffix = str(entry.get("system_suffix", "") or "").strip()
    full_system = f"{system_prompt}\n\n{system_suffix}".strip() if system_suffix else system_prompt

    newest_user = get_newest_user_message(messages)
    if has_furious_trigger(newest_user):
        override = FURIOUS_DELIVERY_INSTRUCTION
        if is_furious_only_message(newest_user):
            override += (
                "\nThe user's newest message contains only the trigger phrase — "
                "give the furious version of your immediately preceding answer right now."
            )
        return f"{full_system}\n\n{override}"

    # If an earlier turn in conversation history was furious, gently remind small models
    # to return completely to calm, polite butler composure on this turn (no sticky mode).
    prior_user_msgs = [str(m.get("content", "")) for m in messages if m.get("role") == "user"][:-1]
    if any(has_furious_trigger(t) for t in prior_user_msgs):
        full_system = (
            f"{full_system}\n\n"
            "TONE RESET FOR THIS TURN: The previous outburst is completely over. "
            "Reply calmly in your normal, dry, impeccably polite British butler voice with zero profanity and zero anger."
        )
    return full_system


_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>\s*", re.IGNORECASE)


def strip_thinking_tags(text: str) -> str:
    """Remove inline <think>...</think> blocks so reasoning models never speak raw CoT aloud."""
    raw = str(text or "")
    cleaned = _THINK_TAG_RE.sub("", raw).strip()
    if cleaned:
        return cleaned
    # If an unclosed <think> tag consumed the prefix, keep any text after </think> if present
    if "</think>" in raw.lower():
        parts = re.split(r"</think>", raw, flags=re.IGNORECASE)
        return parts[-1].strip()
    return raw.strip()


def _is_ollama_brain_entry(entry: dict[str, Any], base_url: str) -> bool:
    if entry.get("is_ollama") is True:
        return True
    parsed = urllib.parse.urlparse(base_url)
    host = (parsed.hostname or "").lower()
    return (
        host in ("localhost", "127.0.0.1", "::1")
        or parsed.port == 11434
        or host.endswith(".trycloudflare.com")
    )


def save_config(cfg: dict[str, Any]) -> None:
    """Atomically persist config.json (always stays in project root, HTTP 403 blocked)."""
    tmp_path = CONFIG_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, CONFIG_PATH)


def parse_colab_connect_payload(body: dict[str, Any]) -> tuple[str, str, str]:
    """
    Parse either a 1-line Colab connect string:
      jarvis-gpu://https://<id>.trycloudflare.com|<token>|<model>
    or explicit {"url": ..., "token": ..., "model": ...} fields.
    Returns (origin_url, token, model).
    """
    raw_str = str(body.get("connect_string") or body.get("connectString") or "").strip()
    url_val = str(body.get("url") or body.get("base_url") or "").strip()
    token_val = str(body.get("token") or body.get("api_key") or "").strip()
    model_val = str(body.get("model") or "").strip()

    if raw_str:
        cleaned = raw_str
        if cleaned.lower().startswith("jarvis-gpu://"):
            cleaned = cleaned[len("jarvis-gpu://"):].strip()
        if "|" in cleaned:
            parts = [p.strip() for p in cleaned.split("|")]
            if not url_val and len(parts) >= 1:
                url_val = parts[0]
            if not token_val and len(parts) >= 2:
                token_val = parts[1]
            if not model_val and len(parts) >= 3:
                model_val = parts[2]
        elif not url_val:
            url_val = cleaned

    if not url_val:
        raise ValueError("Please provide a Colab Cloud GPU tunnel URL or jarvis-gpu:// connect string.")

    parsed = urllib.parse.urlparse(url_val)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Cloud GPU URL must start with https:// or http:// and include a valid host.")
    origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return origin, token_val, model_val


def probe_colab_gpu(origin: str, token: str = "", timeout: float = 6.0) -> dict[str, Any]:
    """Check whether a remote Colab Ollama tunnel is reachable and authenticated."""
    base = origin.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    tags_url = f"{base}/api/tags"
    headers = {"User-Agent": "JARVIS/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(tags_url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        models = [
            str(m.get("name") or m.get("model") or "").strip()
            for m in (data.get("models") or [])
            if isinstance(m, dict) and (m.get("name") or m.get("model"))
        ]
        return {"reachable": True, "status": status, "models": models, "error": ""}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:200]
        if exc.code in (401, 403):
            return {
                "reachable": False,
                "status": exc.code,
                "models": [],
                "error": "Authentication rejected (HTTP 401/403). Verify the Bearer token from Cell 3 of your Colab notebook.",
            }
        return {
            "reachable": False,
            "status": exc.code,
            "models": [],
            "error": f"Colab tunnel returned HTTP {exc.code}: {detail}",
        }
    except Exception as exc:
        return {
            "reachable": False,
            "status": 0,
            "models": [],
            "error": f"Could not reach Colab Cloud GPU tunnel at {base}: {exc}",
        }


def connect_colab_gpu(
    url: str,
    token: str = "",
    model: str = "",
    verify: bool = True,
) -> dict[str, Any]:
    """Verify and activate a Google Colab GPU Ollama endpoint as JARVIS's live brain (with local fallback)."""
    origin, tok, mod = parse_colab_connect_payload({"url": url, "token": token, "model": model})
    remote_models: list[str] = []
    if verify:
        probe = probe_colab_gpu(origin, tok, timeout=8.0)
        if not probe.get("reachable"):
            return {
                "ok": False,
                "error": probe.get("error") or "Cloud GPU tunnel unreachable.",
                "status": probe.get("status", 0),
            }
        remote_models = list(probe.get("models") or [])

    chosen_model = mod or (remote_models[0] if remote_models else "gemma4:26b")

    cfg = load_config()
    brains = dict(cfg.get("brains") or {})
    normal_entry = brains.get("normal") if isinstance(brains.get("normal"), dict) else {}
    system_suffix = str(
        normal_entry.get("system_suffix")
        or "SPOKEN BREVITY: your reply is read aloud by a voice. Default to two to four sentences in plain prose: no bullet points, no numbered lists, no headings, no markdown."
    )

    brains["colab_gpu"] = {
        "provider": "openai",
        "base_url": f"{origin}/v1",
        "model": chosen_model,
        "api_key": tok or "ollama",
        "is_ollama": True,
        "fallback_brain": "normal",
        "timeout": 90,
        "system_suffix": system_suffix,
        "extra_body": {
            "max_tokens": 1200,
            "reasoning_effort": "low",
        },
    }
    cfg["brains"] = brains
    # Keep boot_brain="normal" so cold restarts without Colab open never stall
    save_config(cfg)

    with STATE.lock:
        STATE.current_brain = "colab_gpu"
        STATE["last_brain_fallback"] = None

    return {
        "ok": True,
        "active_brain": "colab_gpu",
        "model": chosen_model,
        "available_models": remote_models,
        "colab_url": origin,
        "fallback_brain": "normal",
        "message": f"Connected to Colab Cloud GPU running {chosen_model}. Automatic local fallback is active.",
    }


def disconnect_colab_gpu() -> dict[str, Any]:
    """Switch JARVIS back to the local Ollama brain ('normal') and persist boot_brain while preserving saved API keys."""
    cfg = load_config()
    brains = cfg.get("brains") if isinstance(cfg.get("brains"), dict) else {}
    local_brain = "normal" if "normal" in brains else next(
        (k for k in brains.keys() if k not in API_PROVIDER_PRESETS and k != "colab_gpu"),
        "normal",
    )
    cfg["boot_brain"] = local_brain
    save_config(cfg)
    with STATE.lock:
        STATE.current_brain = local_brain
        STATE["last_brain_fallback"] = None
    _, active_entry = STATE.get_active_brain()
    resolved_local = resolve_preferred_ollama_model(active_entry) if active_entry else str(active_entry.get("model") or "dolphin3:8b")
    return {
        "ok": True,
        "active_brain": local_brain,
        "active_model": resolved_local,
        "message": f"Switched back to local model ({resolved_local}).",
    }


def switch_active_brain(brain_id: str) -> dict[str, Any]:
    """1-click switch between local Ollama ('normal') and any already-configured Cloud API / Colab brain."""
    target = str(brain_id or "").strip().lower()
    if target in ("local", "ollama"):
        return disconnect_colab_gpu()
    cfg = load_config()
    brains = cfg.get("brains") if isinstance(cfg.get("brains"), dict) else {}
    entry = brains.get(target)
    if not isinstance(entry, dict):
        return {"ok": False, "error": f"Brain '{target}' is not configured yet."}
    if target in API_PROVIDER_PRESETS:
        key = str(entry.get("api_key") or "").strip()
        if not key or key.startswith("PUT-YOUR-"):
            return {"ok": False, "error": f"No saved API key found for '{target}'. Paste your key first."}
    cfg["boot_brain"] = target
    save_config(cfg)
    with STATE.lock:
        STATE.current_brain = target
        STATE["last_brain_fallback"] = None
    model_name = str(entry.get("model") or "")
    return {
        "ok": True,
        "active_brain": target,
        "active_model": model_name,
        "message": f"Switched to {target.upper()} ({model_name}).",
    }


def get_colab_gpu_status(check_live: bool = False) -> dict[str, Any]:
    """Return current brain & Colab Cloud GPU status without ever exposing secrets."""
    cfg = load_config()
    brains = cfg.get("brains") if isinstance(cfg.get("brains"), dict) else {}
    active_brain, active_entry = STATE.get_active_brain()
    colab_entry = brains.get("colab_gpu") if isinstance(brains.get("colab_gpu"), dict) else None
    normal_entry = brains.get("normal") if isinstance(brains.get("normal"), dict) else {}

    colab_url = ""
    colab_model = ""
    colab_configured = False
    colab_connected = False
    colab_error = ""
    remote_models: list[str] = []

    if colab_entry and str(colab_entry.get("base_url") or "").strip():
        raw_base = str(colab_entry.get("base_url") or "").strip().rstrip("/")
        colab_url = raw_base[:-3] if raw_base.endswith("/v1") else raw_base
        colab_model = str(colab_entry.get("model") or "").strip()
        colab_configured = True
        if check_live:
            probe = probe_colab_gpu(colab_url, str(colab_entry.get("api_key") or ""), timeout=3.5)
            colab_connected = bool(probe.get("reachable"))
            remote_models = list(probe.get("models") or [])
            colab_error = str(probe.get("error") or "")
        else:
            colab_connected = active_brain == "colab_gpu"

    local_model = resolve_preferred_ollama_model(normal_entry) if normal_entry else "dolphin3:8b"
    with STATE.lock:
        last_fb = STATE.get("last_brain_fallback")

    return {
        "ok": True,
        "platform": platform_bridge.current_platform(),
        "active_brain": active_brain,
        "active_model": str(active_entry.get("model") or ""),
        "active_provider": str(active_entry.get("provider") or ""),
        "is_cloud_api": active_brain in API_PROVIDER_PRESETS,
        "is_cloud_gpu": active_brain == "colab_gpu",
        "configured_api_brains": [k for k in API_PROVIDER_PRESETS if isinstance(brains.get(k), dict) and str((brains.get(k) or {}).get("api_key") or "").strip() and not str((brains.get(k) or {}).get("api_key") or "").startswith("PUT-YOUR-")],
        "api_presets": API_PROVIDER_PRESETS,
        "mail_imap_status": get_imap_mail_status(),
        "default_music_app": get_default_music_app() or "",
        "music_app_options": desktop_mod.VALID_MUSIC_APPS,
        "active_timers": desktop_mod.DEFAULT_TIMERS.list_active(),
        "colab_configured": colab_configured,
        "colab_connected": colab_connected,
        "colab_url": colab_url,
        "colab_model": colab_model,
        "available_models": remote_models,
        "colab_error": colab_error,
        "local_model": local_model,
        "notebook_path": str((PROJECT_ROOT / "scripts" / "jarvis_colab_gpu.ipynb").resolve()),
        "last_fallback": last_fb,
    }


def get_imap_mail_status() -> dict[str, Any]:
    """Return cross-platform IMAP email connector status without ever exposing the password."""
    cfg = load_config()
    imap_cfg = platform_bridge.get_imap_config(cfg)
    return {
        "ok": True,
        "configured": bool(imap_cfg),
        "provider": imap_cfg["provider"] if imap_cfg else "",
        "label": imap_cfg["label"] if imap_cfg else "",
        "email": imap_cfg["email"] if imap_cfg else "",
        "imap_host": imap_cfg["imap_host"] if imap_cfg else "",
        "imap_port": imap_cfg["imap_port"] if imap_cfg else 993,
        "presets": {
            k: {
                "label": v["label"],
                "imap_host": v["imap_host"],
                "imap_port": v["imap_port"],
                "smtp_host": v["smtp_host"],
                "smtp_port": v["smtp_port"],
            }
            for k, v in platform_bridge.IMAP_PROVIDER_PRESETS.items()
        },
    }


def configure_imap_mail(
    provider: str,
    email_addr: str,
    password: str,
    *,
    imap_host: str = "",
    imap_port: int = 993,
    smtp_host: str = "",
    smtp_port: int = 465,
    verify: bool = True,
) -> dict[str, Any]:
    """Save and optionally verify IMAP email credentials in gitignored config.json (Windows & Mac)."""
    pid = str(provider or "gmail").strip().lower()
    if pid not in platform_bridge.IMAP_PROVIDER_PRESETS:
        pid = "custom"
    preset = platform_bridge.IMAP_PROVIDER_PRESETS[pid]
    clean_email = str(email_addr or "").strip()
    clean_pw = str(password or "").strip()
    resolved_host = str(imap_host or preset.get("imap_host") or "").strip()
    resolved_port = int(imap_port or preset.get("imap_port") or 993)
    resolved_smtp_host = str(smtp_host or preset.get("smtp_host") or "").strip()
    resolved_smtp_port = int(smtp_port or preset.get("smtp_port") or 465)

    if not clean_email or "@" not in clean_email:
        return {"ok": False, "error": "Please enter a valid email address."}
    if not clean_pw or clean_pw.upper().startswith("PUT-YOUR-"):
        return {"ok": False, "error": "Please enter your email App Password."}
    if not resolved_host:
        return {"ok": False, "error": "Please provide an IMAP server hostname."}

    candidate_cfg = {
        "provider": pid,
        "label": preset["label"],
        "email": clean_email,
        "password": clean_pw,
        "imap_host": resolved_host,
        "imap_port": resolved_port,
        "smtp_host": resolved_smtp_host,
        "smtp_port": resolved_smtp_port,
        "sent_folders": list(preset.get("sent_folders") or ['"Sent"']),
        "draft_folders": list(preset.get("draft_folders") or ['"Drafts"']),
    }
    detail_msg = f"Saved {preset['label']} ({clean_email}) locally."
    if verify:
        v_ok, v_msg = platform_bridge.verify_imap_connection(candidate_cfg)
        if not v_ok:
            return {"ok": False, "error": v_msg}
        detail_msg = v_msg

    cfg = load_config()
    cfg["mail_imap"] = {
        "enabled": True,
        "provider": pid,
        "email": clean_email,
        "password": clean_pw,
        "imap_host": resolved_host,
        "imap_port": resolved_port,
        "smtp_host": resolved_smtp_host,
        "smtp_port": resolved_smtp_port,
    }
    save_config(cfg)
    return {
        "ok": True,
        "provider": pid,
        "label": preset["label"],
        "email": clean_email,
        "imap_host": resolved_host,
        "message": detail_msg,
    }


def disconnect_imap_mail() -> dict[str, Any]:
    """Disable and remove stored IMAP credentials from local config.json."""
    cfg = load_config()
    cfg.pop("mail_imap", None)
    save_config(cfg)
    return {"ok": True, "configured": False, "message": "Disconnected IMAP email inbox."}


def detect_colab_gpu_voice_intent(text: str) -> str | None:
    """Detect voice intents for inspecting or disconnecting Cloud GPU mode."""
    low = str(text or "").strip().lower()
    if re.search(
        r"\b(?:disconnect|stop|disable|turn\s+off)\s+(?:the\s+)?(?:cloud\s+gpu|colab(?:\s+gpu)?)\b|"
        r"\bswitch\s+(?:back\s+)?to\s+(?:the\s+)?local\s+(?:model|brain|ollama)\b",
        low,
    ):
        return "disconnect"
    if re.search(
        r"\b(?:cloud\s+gpu|colab\s+gpu)\s+status\b|"
        r"\b(?:am\s+i\s+(?:using|on|connected\s+to)|are\s+you\s+(?:using|on|running\s+on))\s+(?:the\s+)?(?:cloud\s+gpu|colab(?:\s+gpu)?)\b|"
        r"\bwhich\s+gpu\s+(?:am\s+i|are\s+you)\s+using\b",
        low,
    ):
        return "status"
    return None


def _extract_gemini_interaction_text(body: dict[str, Any]) -> str:
    """Extract final text from a Gemini Interactions v1/v1beta response body."""
    if not isinstance(body, dict):
        return ""
    direct = body.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return strip_thinking_tags(direct)

    steps = body.get("steps")
    if isinstance(steps, list) and steps:
        trailing_parts: list[str] = []
        for step in reversed(steps):
            if not isinstance(step, dict):
                continue
            if step.get("type") != "model_output":
                if trailing_parts:
                    break
                continue
            step_texts: list[str] = []
            for item in (step.get("content") or []):
                if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
                    step_texts.append(str(item["text"]))
            if step_texts:
                trailing_parts.append("".join(step_texts))
        if trailing_parts:
            trailing_parts.reverse()
            return strip_thinking_tags("".join(trailing_parts))

    # Fallback if an outputs array is returned
    outputs = body.get("outputs")
    if isinstance(outputs, list):
        parts = [
            str(o.get("text"))
            for o in outputs
            if isinstance(o, dict) and o.get("type") == "text" and o.get("text")
        ]
        if parts:
            return strip_thinking_tags("".join(parts))
    return ""


API_PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "gemini": {
        "label": "Google Gemini (AI Studio)",
        "provider": "gemini",
        "base_url": "https://generativelanguage.googleapis.com",
        "api_version": "v1",
        "default_model": "gemini-4-hydrogen",
        "models": ["gemini-4-hydrogen", "gemini-4-neon", "gemini-3.5-flash-lite", "gemma-4-31b-it"],
        "key_placeholder": "AIza...",
    },
    "claude": {
        "label": "Anthropic Claude",
        "provider": "anthropic",
        "base_url": "",
        "default_model": "claude-sonnet-4-5",
        "models": ["claude-sonnet-4-5", "claude-opus-4-6", "claude-haiku-4-5"],
        "key_placeholder": "sk-ant-...",
    },
    "openai": {
        "label": "OpenAI (ChatGPT)",
        "provider": "openai",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4.1-mini",
        "models": ["gpt-4.1-mini", "gpt-4.1", "gpt-4o-mini", "gpt-4o", "o4-mini"],
        "key_placeholder": "sk-...",
    },
    "groq": {
        "label": "Groq (Free Ultra-Fast)",
        "provider": "openai",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "openai/gpt-oss-120b",
        "models": ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.3-70b-versatile"],
        "key_placeholder": "gsk_...",
    },
    "grok": {
        "label": "xAI Grok",
        "provider": "openai",
        "base_url": "https://api.x.ai/v1",
        "default_model": "grok-3-mini",
        "models": ["grok-3-mini", "grok-3"],
        "key_placeholder": "xai-...",
    },
    "deepseek": {
        "label": "DeepSeek",
        "provider": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "key_placeholder": "sk-...",
    },
    "openrouter": {
        "label": "OpenRouter (Multi-Model / :free)",
        "provider": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "openrouter/auto",
        "models": ["openrouter/auto", "meta-llama/llama-3.3-70b-instruct:free", "google/gemma-3-27b-it:free"],
        "key_placeholder": "sk-or-...",
    },
    "custom": {
        "label": "Custom OpenAI-Compatible API",
        "provider": "openai",
        "base_url": "",
        "default_model": "",
        "models": [],
        "key_placeholder": "API key...",
    },
}


def configure_api_brain(
    provider_id: str,
    api_key: str,
    *,
    model: str = "",
    base_url: str = "",
    make_default: bool = True,
    verify: bool = True,
) -> dict[str, Any]:
    """
    Universal cloud API brain configurator supporting Google Gemini, Anthropic Claude,
    OpenAI (ChatGPT), Groq, xAI Grok, DeepSeek, OpenRouter, or any custom OpenAI-compatible
    endpoint. Always wires automatic fallback to local Ollama ('normal') and saves strictly
    into local gitignored config.json.
    """
    pid = str(provider_id or "").strip().lower()
    if pid in ("anthropic", "claude_api"):
        pid = "claude"
    elif pid in ("chatgpt", "gpt"):
        pid = "openai"
    elif pid in ("xai",):
        pid = "grok"
    if pid not in API_PROVIDER_PRESETS:
        return {
            "ok": False,
            "error": f"Unsupported provider '{provider_id}'. Choose one of: {', '.join(API_PROVIDER_PRESETS.keys())}.",
        }

    cfg = load_config()
    brains = dict(cfg.get("brains") or {})
    preset = API_PROVIDER_PRESETS[pid]
    key = str(api_key or "").strip()
    if not key:
        existing_entry = brains.get(pid) if isinstance(brains.get(pid), dict) else {}
        saved_key = str(existing_entry.get("api_key") or "").strip()
        if saved_key and not saved_key.startswith("PUT-YOUR-"):
            key = saved_key
    if not key or key.startswith("PUT-YOUR-"):
        return {"ok": False, "error": f"Please provide a valid API key for {preset['label']}."}

    chosen_model = str(model or preset["default_model"] or "").strip()
    if not chosen_model:
        return {"ok": False, "error": f"Please specify a model name for {preset['label']}."}
    if pid == "gemini" and re.match(r"^gemini-(?:1\.5|2\.0|2\.5)-", chosen_model, re.IGNORECASE):
        chosen_model = "gemini-4-hydrogen"

    wire_provider = str(preset["provider"])
    resolved_base_url = str(base_url or preset.get("base_url") or "").strip().rstrip("/")
    if wire_provider == "openai":
        parsed = urllib.parse.urlparse(resolved_base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return {"ok": False, "error": "Please provide a valid https:// base URL for this OpenAI-compatible provider."}

    normal_entry = brains.get("normal") if isinstance(brains.get("normal"), dict) else {}
    system_suffix = str(
        normal_entry.get("system_suffix")
        or "SPOKEN BREVITY: your reply is read aloud by a voice. Default to two to four sentences in plain prose: no bullet points, no numbered lists, no headings, no markdown."
    )

    if wire_provider == "gemini":
        brain_entry: dict[str, Any] = {
            "provider": "gemini",
            "model": chosen_model,
            "api_key": key,
            "api_version": str(preset.get("api_version") or "v1"),
            "max_output_tokens": 1200,
            "fallback_brain": "normal",
            "timeout": 45,
            "system_suffix": system_suffix,
        }
    elif wire_provider == "anthropic":
        brain_entry = {
            "provider": "anthropic",
            "model": chosen_model,
            "api_key": key,
            "max_tokens": 2500,
            "fallback_brain": "normal",
            "system_suffix": system_suffix,
        }
    else:
        brain_entry = {
            "provider": "openai",
            "base_url": resolved_base_url,
            "model": chosen_model,
            "api_key": key,
            "fallback_brain": "normal",
            "timeout": 60,
            "system_suffix": system_suffix,
            "extra_body": {"max_tokens": 800},
        }

    if verify:
        try:
            probe_reply = call_brain(
                brain_entry,
                "Reply in 3 words confirming you are online.",
                [{"role": "user", "content": "Status check."}],
                _allow_fallback=False,
            )
            if not probe_reply:
                return {"ok": False, "error": f"{preset['label']} returned an empty test response."}
        except BrainConfigError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"Could not verify {preset['label']} API key: {exc}"}

    brains[pid] = brain_entry
    cfg["brains"] = brains
    if make_default:
        cfg["boot_brain"] = pid
    save_config(cfg)

    with STATE.lock:
        STATE.current_brain = pid
        STATE["last_brain_fallback"] = None

    return {
        "ok": True,
        "provider_id": pid,
        "provider_label": preset["label"],
        "active_brain": pid,
        "model": chosen_model,
        "fallback_brain": "normal",
        "message": f"Connected {preset['label']} ({chosen_model}) with persistent local memory and automatic local Ollama fallback.",
    }


def configure_gemini_api(
    api_key: str,
    *,
    model: str = "gemini-4-hydrogen",
    make_default: bool = True,
    verify: bool = True,
) -> dict[str, Any]:
    """Backwards-compatible helper delegating to configure_api_brain('gemini', ...)."""
    return configure_api_brain(
        "gemini",
        api_key,
        model=model,
        make_default=make_default,
        verify=verify,
    )


def get_default_music_app() -> str | None:
    """Read user's preferred default music app from config.json ('spotify' | 'apple_music' | 'youtube' | 'youtube_music')."""
    cfg = load_config()
    raw = str(cfg.get("default_music_app") or "").strip()
    return desktop_mod.normalize_music_app(raw)


def set_default_music_app(app_raw: str) -> dict[str, Any]:
    """Validate and persist the user's default music app into config.json."""
    app_id = desktop_mod.normalize_music_app(app_raw)
    if not app_id:
        return {
            "ok": False,
            "error": "Unsupported music app. Choose Spotify, Apple Music, YouTube, or YouTube Music.",
        }
    cfg = load_config()
    prev = desktop_mod.normalize_music_app(str(cfg.get("default_music_app") or ""))
    cfg["default_music_app"] = app_id
    save_config(cfg)
    lbl = desktop_mod.music_app_label(app_id)
    prev_lbl = desktop_mod.music_app_label(prev) if prev else ""
    msg = (
        f"Updated your default music app from {prev_lbl} to {lbl}, sir."
        if (prev and prev != app_id)
        else f"Set {lbl} as your default music app, sir."
    )
    return {"ok": True, "default_music_app": app_id, "label": lbl, "previous": prev, "message": msg}


def get_default_browser() -> str:
    """Read user's preferred default browser from config.json ('brave' | 'chrome' | 'safari' | 'arc' | 'firefox' | 'edge' | 'opera' | '')."""
    cfg = load_config()
    raw = str(cfg.get("default_browser") or "").strip()
    return desktop_mod.normalize_browser_name(raw) or ""


def set_default_browser(browser_raw: str) -> dict[str, Any]:
    """Validate and persist the user's preferred default browser into config.json."""
    bid = desktop_mod.normalize_browser_name(browser_raw)
    if not bid:
        return {
            "ok": False,
            "error": "Unsupported browser. Choose Brave, Google Chrome, Safari, Arc, Firefox, Microsoft Edge, or Opera.",
        }
    cfg = load_config()
    prev = desktop_mod.normalize_browser_name(str(cfg.get("default_browser") or ""))
    cfg["default_browser"] = bid
    save_config(cfg)
    lbl = desktop_mod.browser_app_label(bid)
    prev_lbl = desktop_mod.browser_app_label(prev) if prev else ""
    msg = (
        f"Updated your default browser from {prev_lbl} to {lbl}, sir."
        if (prev and prev != bid)
        else f"Set {lbl} as your default browser, sir."
    )
    return {"ok": True, "default_browser": bid, "label": lbl, "previous": prev, "message": msg}


def call_brain_with_image(
    entry: dict[str, Any],
    system_prompt: str,
    question: str,
    image_b64: str,
    mime_type: str = "image/jpeg",
) -> str:
    """
    Send a live screen-vision multimodal prompt (text + inline base64 JPEG) to the active brain:
      - Gemini Interactions v1 (`{"type": "image", "data": ..., "mime_type": ...}`)
      - Anthropic Claude (`image` base64 source block)
      - OpenAI / OpenRouter / Groq / Grok (`image_url` data URI)
      - Local Ollama (`/api/chat` with `images: [b64]`)
    """
    provider = str(entry.get("provider") or "").strip().lower()
    model = str(entry.get("model") or "").strip()
    api_key = str(entry.get("api_key") or "").strip()
    full_system = assemble_system_prompt(entry, system_prompt, [{"role": "user", "content": question}])

    if provider == "gemini":
        api_ver = str(entry.get("api_version") or "v1").strip().lstrip("/")
        base_root = str(entry.get("base_url") or "https://generativelanguage.googleapis.com").strip().rstrip("/")
        url = f"{base_root}/{api_ver}/interactions"
        payload: dict[str, Any] = {
            "model": model,
            "system_instruction": full_system,
            "input": [
                {"type": "text", "text": question},
                {"type": "image", "data": image_b64, "mime_type": mime_type},
            ],
            "store": False,
            "generation_config": {"max_output_tokens": 900},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        )
        with urllib.request.urlopen(req, timeout=float(entry.get("timeout", 60))) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        text = _extract_gemini_interaction_text(body)
        if text:
            return text
        raise RuntimeError("Gemini returned an empty vision response.")

    if provider == "anthropic":
        client = anthropic.Anthropic(api_key=api_key, timeout=float(entry.get("timeout", 60)))
        resp = client.messages.create(
            model=model,
            max_tokens=1200,
            system=full_system,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": mime_type, "data": image_b64},
                        },
                        {"type": "text", "text": question},
                    ],
                }
            ],
        )
        parts = [getattr(b, "text", "") for b in (getattr(resp, "content", None) or []) if getattr(b, "type", "") == "text"]
        return strip_thinking_tags("\n".join(parts).strip())

    base_url = str(entry.get("base_url") or "").strip().rstrip("/")
    # Local Ollama or Colab Cloud GPU Ollama native /api/chat supports images=[b64]
    if _is_ollama_brain_entry(entry, base_url):
        origin = _ollama_origin_from_url(base_url) or "http://localhost:11434"
        resolved_model = resolve_preferred_ollama_model(entry) or model
        payload = {
            "model": resolved_model,
            "stream": False,
            "messages": [
                {"role": "system", "content": full_system},
                {"role": "user", "content": question, "images": [image_b64]},
            ],
        }
        ollama_headers = {"Content-Type": "application/json"}
        if api_key and api_key.lower() != "ollama":
            ollama_headers["Authorization"] = f"Bearer {api_key}"
        req = urllib.request.Request(
            f"{origin.rstrip('/')}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=ollama_headers,
        )
        with urllib.request.urlopen(req, timeout=float(entry.get("timeout", 90))) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return strip_thinking_tags(str((body.get("message") or {}).get("content") or "").strip())

    # OpenAI-compatible vision (OpenAI / OpenRouter / Grok / Groq vision models)
    url = f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "max_tokens": 900,
        "messages": [
            {"role": "system", "content": full_system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": question},
                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{image_b64}"}},
                ],
            },
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    with urllib.request.urlopen(req, timeout=float(entry.get("timeout", 60))) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    msg = ((body.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return strip_thinking_tags(str(msg).strip())


def execute_desktop_tool_action(
    tool: str,
    args: dict[str, Any],
    *,
    brain_entry: dict[str, Any],
    question: str = "",
) -> dict[str, Any]:
    """
    Policy-enforced executor for a single cross-platform desktop tool call.
    Returns {ok, answer, mode, sources, needs_disambiguation?, pending_action?, undo_id?, policy_tier}.
    """
    t = str(tool or "").strip().lower()
    a = args if isinstance(args, dict) else {}

    if t == "set_default_music_app":
        res = set_default_music_app(str(a.get("app") or ""))
        return {
            "ok": bool(res.get("ok")),
            "answer": res.get("message") or res.get("error") or "",
            "mode": "desktop · music",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "default_music_app": res.get("default_music_app"),
        }

    if t == "play_music":
        q = str(a.get("query") or "").strip()
        raw_app = str(a.get("app") or "").strip()
        explicit = None if raw_app.lower() in ("", "default", "none") else desktop_mod.normalize_music_app(raw_app)
        chosen_app = explicit or get_default_music_app()
        if not chosen_app:
            return {
                "ok": True,
                "needs_music_default": True,
                "query": q,
                "mode": "desktop · music",
                "policy_tier": policy_mod.TIER_1_AUTOPILOT,
                "answer": (
                    f'Which music app would you like as your default — Spotify, Apple Music, YouTube, or YouTube Music, sir? '
                    f'Once you pick, I will save it and play "{q}" right away.'
                ),
            }
        res = desktop_mod.play_music(q, chosen_app)
        srcs = [{"title": f'{res["app_label"]}: {q}', "url": res["url"], "source": res["app_label"], "date": "Now"}] if res.get("url") else []
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "mode": "desktop · music",
            "sources": srcs,
            "policy_tier": policy_mod.TIER_1_AUTOPILOT,
            "music_app": res.get("app"),
        }

    if t == "media_control":
        res = desktop_mod.media_control(str(a.get("action") or "pause"))
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "mode": "desktop · music",
            "policy_tier": policy_mod.TIER_1_AUTOPILOT,
        }

    if t == "set_default_browser":
        res = set_default_browser(str(a.get("browser") or a.get("app") or ""))
        return {
            "ok": bool(res.get("ok")),
            "answer": res.get("message") or res.get("error") or "",
            "mode": "desktop · browser",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "default_browser": res.get("default_browser"),
        }

    if t == "open_browser_tab":
        chosen_browser = desktop_mod.normalize_browser_name(str(a.get("browser") or "")) or get_default_browser()
        res = desktop_mod.open_new_chrome_tab(str(a.get("url") or ""), browser=chosen_browser)
        src_lbl = str(res.get("browser_label") or "Browser")
        srcs = [{"title": res["url"], "url": res["url"], "source": src_lbl, "date": "Now"}] if res.get("url", "").startswith("http") else []
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "mode": "desktop · browser",
            "sources": srcs,
            "policy_tier": policy_mod.TIER_1_AUTOPILOT,
            "browser": res.get("browser") or "",
        }

    if t == "browser_search":
        chosen_browser = desktop_mod.normalize_browser_name(str(a.get("browser") or "")) or get_default_browser()
        res = desktop_mod.browser_search(
            str(a.get("query") or ""),
            engine=str(a.get("engine") or "google"),
            prefer_chrome=bool(a.get("prefer_chrome", True)),
            browser=chosen_browser,
        )
        srcs = [{"title": f'{res["engine"].title()}: {res["query"]}', "url": res["url"], "source": res.get("browser_label") or res["engine"].title(), "date": "Now"}] if res.get("url") else []
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "mode": "desktop · browser",
            "sources": srcs,
            "policy_tier": policy_mod.TIER_1_AUTOPILOT,
            "browser": res.get("browser") or "",
        }

    if t == "open_app":
        res = desktop_mod.open_application(str(a.get("app") or ""))
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "mode": "desktop · app",
            "policy_tier": policy_mod.TIER_1_AUTOPILOT,
        }

    if t == "close_app":
        target_app = str(a.get("app") or "").strip()
        return {
            "ok": True,
            "stage_tier3": {
                "pending": {"type": "close_app", "app": target_app},
                "reply": f'Ready to close {target_app}. Say "confirm" to quit {target_app} (make sure work is saved), or "cancel", sir.',
            },
            "mode": "desktop · app",
            "policy_tier": policy_mod.TIER_3_HARD_STOP,
        }

    if t == "lock_screen":
        return {
            "ok": True,
            "stage_tier3": {
                "pending": {"type": "lock_screen"},
                "reply": 'Ready to lock your screen. Say "confirm" to lock now, or "cancel", sir.',
            },
            "mode": "desktop · system",
            "policy_tier": policy_mod.TIER_3_HARD_STOP,
        }

    if t == "set_volume":
        lvl = a.get("level")
        dlt = a.get("delta")
        mut = a.get("muted")
        res = desktop_mod.set_volume(
            level=int(lvl) if lvl is not None else None,
            delta=int(dlt) if dlt is not None else None,
            muted=bool(mut) if mut is not None else None,
        )
        uid = None
        if res.get("ok"):
            uid = POLICY.log_undoable_action(
                "volume_change",
                "System volume change",
                {"previous": res.get("previous") or {}, "changed_mute": mut is not None},
            )
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "mode": "desktop · system",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "undo_id": uid,
        }

    if t == "toggle_dark_mode":
        en = a.get("enable")
        res = desktop_mod.toggle_dark_mode(enable=bool(en) if en is not None else None)
        uid = None
        if res.get("ok"):
            uid = POLICY.log_undoable_action(
                "dark_mode_change",
                "Appearance Dark Mode",
                {"previous_dark": bool(res.get("previous_dark", True))},
            )
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "mode": "desktop · system",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "undo_id": uid,
        }

    if t == "take_screenshot":
        res = desktop_mod.take_screenshot()
        uid = None
        if res.get("ok") and res.get("path"):
            uid = POLICY.log_undoable_action("screenshot", f"Screenshot {Path(res['path']).name}", {"path": res["path"]})
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "mode": "desktop · system",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            "undo_id": uid,
        }

    if t == "get_system_stats":
        res = desktop_mod.get_system_stats()
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "stats": res.get("stats") or {},
            "mode": "desktop · system",
            "policy_tier": policy_mod.TIER_1_AUTOPILOT,
        }

    if t == "set_timer":
        secs = int(a.get("seconds") or 60)
        res = desktop_mod.DEFAULT_TIMERS.start_timer(secs, label=str(a.get("label") or ""))
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "mode": "desktop · timer",
            "active_timers": desktop_mod.DEFAULT_TIMERS.list_active(),
            "policy_tier": policy_mod.TIER_1_AUTOPILOT,
        }

    if t == "list_timers":
        act = desktop_mod.DEFAULT_TIMERS.list_active()
        if not act:
            ans = "You have no active timers right now, sir."
        else:
            desc = ", ".join(f'{x["label"]} ({x["remaining_display"]} remaining)' for x in act)
            ans = f"Active timers, sir: {desc}."
        return {"ok": True, "answer": ans, "active_timers": act, "mode": "desktop · timer", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "cancel_timers":
        n = desktop_mod.DEFAULT_TIMERS.cancel_all()
        ans = f"Cancelled {n} active timer(s), sir." if n else "There were no active timers to cancel, sir."
        return {"ok": True, "answer": ans, "active_timers": [], "mode": "desktop · timer", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "read_clipboard":
        cb = desktop_mod.read_clipboard()
        if not cb.get("ok") or cb.get("empty"):
            return {"ok": False, "answer": "Your clipboard is currently empty, sir.", "mode": "desktop · clipboard", "policy_tier": policy_mod.TIER_1_AUTOPILOT}
        clip_txt = str(cb["text"])
        POLICY.mark_session_tainted("clipboard", f"{len(clip_txt)} chars from clipboard")
        user_q = str(a.get("question") or question or "Summarize what is in my clipboard concisely.")
        try:
            summary = call_brain(
                brain_entry,
                JARVIS_PERSONA + "\nAnswer in 2–4 concise spoken sentences based strictly on the clipboard text provided.",
                [{"role": "user", "content": f"{user_q}\n\n[Clipboard contents]:\n{clip_txt}"}],
            )
        except Exception:
            summary = f"Your clipboard currently reads: {clip_txt[:220]}"
        return {"ok": True, "answer": summary, "mode": "desktop · clipboard", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "prohibited_delete":
        reason = (
            "I'm restricted from deleting files or folders on your Mac, sir — "
            "I can search, create, rename, move, organize, or show them in Finder instead."
        )
        POLICY.log_audit(policy_mod.TIER_4_PROHIBITED, "file_delete", "DENY", reason)
        return {
            "ok": False,
            "answer": reason,
            "mode": "policy · blocked",
            "policy_tier": policy_mod.TIER_4_PROHIBITED,
        }

    if t == "search_files":
        res = desktop_mod.search_mac_files(
            query=str(a.get("query") or ""),
            folder=str(a.get("folder") or ""),
            file_type=str(a.get("file_type") or ""),
            recent_only=bool(a.get("recent_only", False)),
            limit=int(a.get("limit") or 10),
        )
        files = list(res.get("files") or [])
        if files:
            with STATE.lock:
                STATE["last_found_files"] = files
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "files": files,
            "mode": "desktop · files",
            "policy_tier": policy_mod.TIER_1_AUTOPILOT,
        }

    if t == "list_files":
        res = desktop_mod.list_safe_files(folder=str(a.get("folder") or "Desktop"), query=str(a.get("query") or ""))
        files = res.get("files") or []
        if files:
            with STATE.lock:
                STATE["last_found_files"] = files
        if not files:
            ans = f'I found no matching files in your {res.get("folder", "Desktop")} folder, sir.'
        else:
            names = ", ".join(f["name"] for f in files[:8])
            ans = f'Here are the files in {res.get("folder", "Desktop")}, sir: {names}.'
        return {"ok": bool(res.get("ok")), "answer": ans, "files": files, "mode": "desktop · files", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "open_file":
        res = desktop_mod.open_safe_file_or_folder(str(a.get("query") or ""), folder=str(a.get("folder") or ""))
        if res.get("files"):
            with STATE.lock:
                STATE["last_found_files"] = list(res["files"])
        return {"ok": bool(res.get("ok")), "answer": str(res.get("answer") or ""), "files": res.get("files") or [], "mode": "desktop · files", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "reveal_in_finder":
        res = desktop_mod.reveal_in_finder(str(a.get("query") or ""), folder=str(a.get("folder") or ""))
        if res.get("files"):
            with STATE.lock:
                STATE["last_found_files"] = list(res["files"])
        return {"ok": bool(res.get("ok")), "answer": str(res.get("answer") or ""), "files": res.get("files") or [], "mode": "desktop · files", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "create_folder_and_move":
        with STATE.lock:
            cached_files = list(STATE.get("last_found_files") or [])
        raw_src = str(a.get("source") or a.get("source_ref") or "").strip()
        src_target = ""
        if desktop_mod.is_cached_item_reference(raw_src):
            picked = desktop_mod._pick_cached_file(raw_src or "it", cached_files)
            if picked and picked.get("path"):
                src_target = str(picked["path"])
        else:
            src_target = raw_src

        loc_raw = str(a.get("location") or "Desktop").strip()
        if loc_raw.lower() in ("__same_parent__", "same folder", "same directory", "same place", "here", "there"):
            if src_target:
                resolved_src = desktop_mod._resolve_existing_safe_item(src_target)
                loc_raw = str(resolved_src.parent) if resolved_src else "Desktop"
            else:
                loc_raw = "Desktop"

        folder_name = str(a.get("name") or "").strip()
        mk_res = desktop_mod.create_safe_folder(
            folder_name,
            location=loc_raw or "Desktop",
            open_in_finder=bool(a.get("open_in_finder", False)),
        )
        if not mk_res.get("ok"):
            return {
                "ok": False,
                "answer": str(mk_res.get("answer") or "Could not create that folder, sir."),
                "mode": "desktop · files",
                "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            }

        new_folder_path = str(mk_res.get("path") or "")
        created_name = str(mk_res.get("name") or folder_name)
        created_parent = Path(new_folder_path).parent.name if new_folder_path else (loc_raw or "Desktop")
        if not src_target:
            if mk_res.get("files"):
                with STATE.lock:
                    STATE["last_found_files"] = list(mk_res["files"])
            return {
                "ok": False,
                "answer": (
                    f'Created folder "{created_name}" in {created_parent}, sir, '
                    "but I couldn't tell which file or folder you meant to move into it — "
                    "search for it first or tell me its name."
                ),
                "path": new_folder_path,
                "files": mk_res.get("files") or [],
                "mode": "desktop · files",
                "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            }

        src_folder_hint = str(a.get("source_folder") or "").strip()
        pref_kind_hint = str(a.get("prefer_kind") or "").strip()
        if pref_kind_hint and not os.path.isabs(src_target):
            mv_res = desktop_mod.find_and_move_safe_file(
                src_target,
                new_folder_path,
                source_folder=src_folder_hint,
                prefer_kind=pref_kind_hint,
            )
        else:
            mv_res = desktop_mod.move_safe_file(src_target, new_folder_path, source_folder=src_folder_hint)
        if not mv_res.get("ok"):
            if mk_res.get("files"):
                with STATE.lock:
                    STATE["last_found_files"] = list(mk_res["files"])
            return {
                "ok": False,
                "answer": (
                    f'Created folder "{created_name}" in {created_parent}, sir, '
                    f'though I could not move "{Path(src_target).name}" into it: '
                    f'{mv_res.get("answer") or mv_res.get("error") or ""}'
                ),
                "path": new_folder_path,
                "files": mk_res.get("files") or [],
                "mode": "desktop · files",
                "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
            }

        uid = None
        if mv_res.get("from_path") and mv_res.get("to_path") and mv_res["from_path"] != mv_res["to_path"]:
            uid = POLICY.log_undoable_action(
                "file_move",
                f'Move {Path(mv_res["to_path"]).name}',
                {"from_path": mv_res["from_path"], "to_path": mv_res["to_path"]},
            )
        moved_files = list(mv_res.get("files") or []) or list(mk_res.get("files") or [])
        if moved_files:
            with STATE.lock:
                STATE["last_found_files"] = moved_files
        moved_name = Path(str(mv_res.get("to_path") or src_target)).name
        return {
            "ok": True,
            "answer": (
                f'Created folder "{created_name}" in {created_parent} and moved "{moved_name}" into it, sir. '
                'Say "undo that" if you want it moved back.'
            ),
            "path": new_folder_path,
            "undo_id": uid,
            "files": moved_files,
            "mode": "desktop · files",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
        }

    if t == "create_folder":
        loc = str(a.get("location") or "Desktop")
        subs = a.get("subfolders") if isinstance(a.get("subfolders"), list) else []
        siblings = a.get("siblings") if isinstance(a.get("siblings"), list) else []
        res = desktop_mod.create_safe_folder(
            str(a.get("name") or ""),
            location=loc,
            subfolders=[str(s) for s in subs],
            open_in_finder=bool(a.get("open_in_finder", False)),
        )
        created_all = list(res.get("files") or [])
        extra_names: list[str] = []
        for sib in siblings[:10]:
            sr = desktop_mod.create_safe_folder(str(sib), location=loc, open_in_finder=False)
            if sr.get("ok"):
                extra_names.append(str(sr.get("name") or sib))
                created_all.extend(list(sr.get("files") or []))
        if created_all:
            with STATE.lock:
                STATE["last_found_files"] = created_all
        ans = str(res.get("answer") or "")
        if extra_names and res.get("ok"):
            ans = f'Created folders {", ".join([str(res.get("name") or "")] + extra_names)} in {loc}, sir.'
        return {
            "ok": bool(res.get("ok")),
            "answer": ans,
            "path": res.get("path", ""),
            "files": created_all,
            "mode": "desktop · files",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
        }

    if t == "create_file":
        fname = str(a.get("filename") or a.get("name") or "").strip()
        loc = str(a.get("location") or "Desktop").strip()
        content_raw = str(a.get("content") or "")
        content_prompt = str(a.get("content_prompt") or "").strip()
        if not content_raw and content_prompt:
            # If the user asked JARVIS to write code/notes/template inside the new file, generate it with active brain!
            if len(content_prompt.split()) >= 3 or re.search(
                r"\b(?:code|script|function|template|outline|checklist|essay|readme|plan|python|html|json)\b",
                f"{fname} {content_prompt}",
                re.IGNORECASE,
            ):
                try:
                    gen = call_brain(
                        brain_entry,
                        "Output ONLY the clean raw file contents requested by the user. Do not wrap in markdown code fences or add commentary.",
                        [{"role": "user", "content": f"Filename: {fname}\nRequest: {content_prompt}"}],
                    )
                    gen = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", (gen or "").strip())
                    gen = re.sub(r"\n?```$", "", gen).strip()
                    content_raw = gen or content_prompt
                except Exception:
                    content_raw = content_prompt
            else:
                content_raw = content_prompt
        res = desktop_mod.create_safe_file(
            fname,
            location=loc,
            content=content_raw,
            open_after=bool(a.get("open_after", False)),
        )
        if res.get("files"):
            with STATE.lock:
                STATE["last_found_files"] = list(res["files"])
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "path": res.get("path", ""),
            "files": res.get("files") or [],
            "mode": "desktop · files",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
        }

    if t == "move_latest_download":
        sr = desktop_mod.search_mac_files(folder="Downloads", recent_only=True, limit=1)
        hits = sr.get("files") or []
        if not hits:
            return {"ok": False, "answer": "Your Downloads folder is currently empty, sir.", "mode": "desktop · files", "policy_tier": policy_mod.TIER_1_AUTOPILOT}
        a = {"source": hits[0]["path"], "destination": a.get("destination") or "Desktop"}
        t = "move_file"

    if t == "find_and_move_file":
        res = desktop_mod.find_and_move_safe_file(
            query=str(a.get("query") or a.get("source") or ""),
            dest_folder=str(a.get("destination") or a.get("dest") or "Desktop"),
            source_folder=str(a.get("source_folder") or a.get("folder") or ""),
            file_type=str(a.get("file_type") or ""),
            prefer_kind=str(a.get("prefer_kind") or ""),
        )
        uid = None
        if res.get("ok") and res.get("from_path") and res.get("to_path") and res["from_path"] != res["to_path"]:
            uid = POLICY.log_undoable_action(
                "file_move",
                f'Move {Path(res["to_path"]).name}',
                {"from_path": res["from_path"], "to_path": res["to_path"]},
            )
        if res.get("files"):
            with STATE.lock:
                STATE["last_found_files"] = list(res["files"])
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "undo_id": uid,
            "files": res.get("files") or [],
            "mode": "desktop · files",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
        }

    if t == "move_file":
        res = desktop_mod.move_safe_file(
            str(a.get("source") or a.get("query") or ""),
            str(a.get("destination") or a.get("dest") or "Desktop"),
            source_folder=str(a.get("folder") or ""),
        )
        uid = None
        if res.get("ok") and res.get("from_path") and res.get("to_path") and res["from_path"] != res["to_path"]:
            uid = POLICY.log_undoable_action(
                "file_move",
                f'Move {Path(res["to_path"]).name}',
                {"from_path": res["from_path"], "to_path": res["to_path"]},
            )
        if res.get("files"):
            with STATE.lock:
                STATE["last_found_files"] = list(res["files"])
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "undo_id": uid,
            "files": res.get("files") or [],
            "mode": "desktop · files",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
        }

    if t == "rename_file":
        res = desktop_mod.rename_safe_file(
            str(a.get("source") or a.get("query") or ""),
            str(a.get("new_name") or ""),
            folder=str(a.get("folder") or ""),
        )
        uid = None
        if res.get("ok") and res.get("from_path") and res.get("to_path"):
            uid = POLICY.log_undoable_action(
                "file_rename",
                f'Rename {Path(res["from_path"]).name} -> {Path(res["to_path"]).name}',
                {"from_path": res["from_path"], "to_path": res["to_path"]},
            )
        if res.get("files"):
            with STATE.lock:
                STATE["last_found_files"] = list(res["files"])
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "undo_id": uid,
            "files": res.get("files") or [],
            "mode": "desktop · files",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
        }

    if t == "organize_folder":
        res = desktop_mod.organize_folder_by_type(
            folder=str(a.get("folder") or "Downloads"),
            screenshots_only=bool(a.get("screenshots_only", False)),
        )
        uid = None
        moves = list(res.get("moves") or [])
        if res.get("ok") and moves:
            uid = POLICY.log_undoable_action(
                "folder_organize",
                f'Organize {a.get("folder") or "Downloads"} ({len(moves)} files)',
                {"moves": moves},
            )
        return {
            "ok": bool(res.get("ok")),
            "answer": str(res.get("answer") or ""),
            "undo_id": uid,
            "moves_count": len(moves),
            "mode": "desktop · files",
            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
        }

    if t == "summarize_file":
        ex = desktop_mod.extract_local_file_text(str(a.get("query") or ""), folder=str(a.get("folder") or ""))
        if not ex.get("ok"):
            return {"ok": False, "answer": str(ex.get("error") or "Could not read that file, sir."), "mode": "desktop · files", "policy_tier": policy_mod.TIER_1_AUTOPILOT}
        if ex.get("files"):
            with STATE.lock:
                STATE["last_found_files"] = list(ex["files"])
        POLICY.mark_session_tainted("local_file", f'file {ex["name"]}')
        user_q = str(a.get("question") or question or f'Summarize "{ex["name"]}" concisely.')
        try:
            ans = call_brain(
                brain_entry,
                JARVIS_PERSONA + "\nAnswer in 3–5 concise spoken sentences grounded strictly in the provided local file text.",
                [{"role": "user", "content": f'{user_q}\n\n[Local file "{ex["name"]}"]:\n{ex["text"]}'}],
            )
        except Exception as exc:
            ans = f'I read "{ex["name"]}", sir, though summarization hit an error: {exc}'
        return {"ok": True, "answer": ans, "files": ex.get("files") or [], "mode": "desktop · files", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "copy_to_clipboard":
        res = desktop_mod.copy_to_clipboard(str(a.get("text") or ""))
        return {"ok": bool(res.get("ok")), "answer": str(res.get("answer") or ""), "mode": "desktop · clipboard", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "create_apple_note":
        title = str(a.get("title") or "JARVIS Note").strip()
        body = str(a.get("body") or "").strip()
        res = desktop_mod.create_apple_note(title, body)
        return {"ok": bool(res.get("ok")), "answer": str(res.get("answer") or ""), "mode": "desktop · notes", "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO}

    if t == "manage_window":
        res = desktop_mod.manage_macos_window(str(a.get("action") or "maximize"), app_name=str(a.get("app") or ""))
        return {"ok": bool(res.get("ok")), "answer": str(res.get("answer") or ""), "mode": "desktop · window", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "set_brightness":
        res = desktop_mod.set_macos_brightness(direction=str(a.get("direction") or "up"), steps=int(a.get("steps") or 3))
        return {"ok": bool(res.get("ok")), "answer": str(res.get("answer") or ""), "mode": "desktop · system", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "list_running_apps":
        res = desktop_mod.list_running_apps()
        return {"ok": bool(res.get("ok")), "answer": str(res.get("answer") or ""), "mode": "desktop · app", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "get_wifi_info":
        res = desktop_mod.get_macos_wifi_info()
        return {"ok": bool(res.get("ok")), "answer": str(res.get("answer") or ""), "mode": "desktop · system", "policy_tier": policy_mod.TIER_1_AUTOPILOT}

    if t == "sleep_display":
        res = desktop_mod.sleep_macos_display()
        return {"ok": bool(res.get("ok")), "answer": str(res.get("answer") or ""), "mode": "desktop · system", "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO}

    if t == "screen_vision":
        cap = desktop_mod.capture_screen_jpeg_b64()
        if not cap.get("ok"):
            return {
                "ok": False,
                "answer": f"I could not capture your screen right now, sir: {cap.get('error', '')}",
                "mode": "desktop · vision",
                "policy_tier": policy_mod.TIER_1_AUTOPILOT,
            }
        POLICY.mark_session_tainted("screen_vision", "live screen capture")
        vis_q = str(a.get("question") or question or "Describe what is currently on my screen and highlight anything important.")
        try:
            vis_ans = call_brain_with_image(
                brain_entry,
                JARVIS_PERSONA + "\nYou are looking at a live screenshot of the user's computer screen. Answer concisely in 2–4 plain spoken sentences.",
                vis_q,
                str(cap["data_b64"]),
                mime_type=str(cap.get("mime_type") or "image/jpeg"),
            )
            return {"ok": True, "answer": vis_ans, "mode": "desktop · vision", "policy_tier": policy_mod.TIER_1_AUTOPILOT}
        except Exception as exc:
            return {
                "ok": False,
                "answer": (
                    f"I captured your screen, sir, but your active model ({brain_entry.get('model')}) could not analyze images: {exc}. "
                    "Switch to Gemini or another vision-capable brain for live screen understanding."
                ),
                "mode": "desktop · vision",
                "policy_tier": policy_mod.TIER_1_AUTOPILOT,
            }

    return {"ok": False, "answer": f"Unknown desktop tool: {tool}", "mode": "desktop · system", "policy_tier": policy_mod.TIER_1_AUTOPILOT}


def plan_computer_actions_with_llm(
    question: str,
    brain_entry: dict[str, Any],
    cached_files: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """
    Universal LLM tool-calling planner (works identically across Gemini, Claude, OpenAI, Groq,
    DeepSeek, OpenRouter, Colab GPU, and Local Ollama) so ANY brain can control the computer
    safely for natural or multi-step requests.
    """
    allowed_tools = {
        "open_browser_tab",
        "browser_search",
        "set_default_browser",
        "play_music",
        "set_default_music_app",
        "media_control",
        "open_app",
        "close_app",
        "set_volume",
        "toggle_dark_mode",
        "take_screenshot",
        "get_system_stats",
        "set_timer",
        "list_timers",
        "cancel_timers",
        "read_clipboard",
        "copy_to_clipboard",
        "search_files",
        "list_files",
        "open_file",
        "reveal_in_finder",
        "create_folder",
        "create_folder_and_move",
        "create_file",
        "find_and_move_file",
        "move_file",
        "rename_file",
        "organize_folder",
        "summarize_file",
        "create_apple_note",
        "manage_window",
        "set_brightness",
        "list_running_apps",
        "get_wifi_info",
        "sleep_display",
        "screen_vision",
        "lock_screen",
    }

    def _validate(obj: Any) -> tuple[bool, Any]:
        if not isinstance(obj, dict):
            return False, "Root must be a JSON object."
        if not isinstance(obj.get("use_tools"), bool):
            return False, "Missing boolean 'use_tools'."
        acts = obj.get("actions")
        if not isinstance(acts, list):
            return False, "Missing list 'actions'."
        for item in acts[:5]:
            if not isinstance(item, dict) or str(item.get("tool") or "").strip().lower() not in allowed_tools:
                return False, "Each action must have an allowed 'tool' name."
            if "args" in item and not isinstance(item["args"], dict):
                return False, "'args' must be a JSON object."
        return True, obj

    planner_input = question
    if cached_files:
        top_refs = ", ".join(
            f'"{f.get("name")}" ({f.get("path")})'
            for f in cached_files[:3]
            if isinstance(f, dict) and f.get("path")
        )
        if top_refs:
            planner_input = f"{question}\n\n[Most recent found/created Mac items: {top_refs}]"

    try:
        plan = call_brain_structured_json(
            brain_entry,
            desktop_mod.UNIVERSAL_TOOL_CATALOG_PROMPT,
            planner_input,
            _validate,
            max_retries=1,
        )
    except Exception:
        return []

    if not isinstance(plan, dict) or not plan.get("use_tools"):
        return []
    out: list[dict[str, Any]] = []
    for item in (plan.get("actions") or [])[:5]:
        if isinstance(item, dict):
            t_name = str(item.get("tool") or "").strip().lower()
            if t_name in allowed_tools:
                out.append({"tool": t_name, "args": item.get("args") if isinstance(item.get("args"), dict) else {}})
    return out


def call_brain(
    entry: dict[str, Any],
    system_prompt: str,
    messages: list[dict[str, str]],
    *,
    _allow_fallback: bool = True,
) -> str:
    """
    Send a conversation to whichever brain entry is active.
    Supports two provider shapes side by side:
      - "anthropic": official anthropic Python SDK (Messages API, Opus 5.5 thinking-safe)
      - "openai": OpenAI-compatible chat completions via urllib (+ optional extra_body & system_suffix)
    """
    provider = str(entry.get("provider", "")).strip().lower()
    model = str(entry.get("model", "")).strip()
    api_key = str(entry.get("api_key", "")).strip()

    if not model:
        raise BrainConfigError("Selected brain entry is missing 'model'.")

    # Assemble final system prompt (persona -> per-brain suffix -> newest-message furious override)
    full_system = assemble_system_prompt(entry, system_prompt, messages)

    # Keep STATE.history untouched while reinforcing the one-reply override on the
    # newest outgoing user turn so small models don't stay stuck in prior-turn tone.
    newest_user = get_newest_user_message(messages)
    newest_is_furious = has_furious_trigger(newest_user)
    effective_messages = [dict(m) for m in messages]
    if newest_is_furious:
        for idx in range(len(effective_messages) - 1, -1, -1):
            if effective_messages[idx].get("role") == "user":
                redo_note = (
                    " Redo your immediately preceding answer in this furious delivery."
                    if is_furious_only_message(newest_user)
                    else ""
                )
                effective_messages[idx]["content"] = (
                    f"{effective_messages[idx]['content']}\n\n"
                    f"[{FURIOUS_DELIVERY_INSTRUCTION}{redo_note}]"
                )
                break
    else:
        prior_users = [str(m.get("content", "")) for m in messages if m.get("role") == "user"][:-1]
        if any(has_furious_trigger(t) for t in prior_users):
            for idx in range(len(effective_messages) - 1, -1, -1):
                if effective_messages[idx].get("role") == "user":
                    effective_messages[idx]["content"] = (
                        f"{effective_messages[idx]['content']}\n\n"
                        "[Return completely to your normal calm, dry, impeccably polite British butler voice with zero profanity and zero anger.]"
                    )
                    break

    if provider == "gemini":
        if not api_key or api_key == "PUT-YOUR-GEMINI-API-KEY-HERE" or api_key.startswith("PUT-YOUR-"):
            raise BrainConfigError(
                "Gemini API key is still set to a placeholder. "
                "Add your Google AI Studio key to config.json or connect it via POST /brain/gemini."
            )

        api_ver = str(entry.get("api_version") or "v1").strip().lstrip("/")
        base_root = str(entry.get("base_url") or "https://generativelanguage.googleapis.com").strip().rstrip("/")
        url = f"{base_root}/{api_ver}/interactions"
        req_timeout = float(entry.get("timeout", 60))
        max_out = max(int(entry.get("max_output_tokens", entry.get("max_tokens", 1200))), 256)

        # Build current Interactions v1 stateless multi-turn input steps
        # Strictly coalesce any consecutive same-role turns and ensure we begin on user_input
        # so multi-turn Gemini follow-ups never trip alternation validation.
        step_inputs: list[dict[str, Any]] = []
        for msg in effective_messages:
            role = str(msg.get("role") or "user").strip().lower()
            txt = str(msg.get("content") or "").strip()
            if not txt:
                continue
            step_type = "model_output" if role in ("assistant", "model") else "user_input"
            if step_inputs and step_inputs[-1]["type"] == step_type:
                prev_txt = str(step_inputs[-1]["content"][0].get("text") or "")
                step_inputs[-1]["content"][0]["text"] = f"{prev_txt}\n\n{txt}"
            else:
                step_inputs.append({"type": step_type, "content": [{"type": "text", "text": txt}]})
        while len(step_inputs) > 1 and step_inputs[0]["type"] == "model_output":
            step_inputs.pop(0)
        if not step_inputs:
            step_inputs = [{"type": "user_input", "content": [{"type": "text", "text": "Hello"}]}]

        # Note: Gemini 4 ignores temperature/top_p/top_k — only pass max_output_tokens & optional thinking_level
        gen_cfg: dict[str, Any] = {"max_output_tokens": max_out}
        if entry.get("thinking_level"):
            gen_cfg["thinking_level"] = str(entry["thinking_level"])

        payload_gm: dict[str, Any] = {
            "model": model,
            "system_instruction": full_system,
            "input": step_inputs,
            "store": False,
            "generation_config": gen_cfg,
        }
        headers_gm = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }

        last_gm_err: BrainUpstreamError | None = None
        empty_retry = False
        for attempt in range(2):
            cur_payload = dict(payload_gm)
            if empty_retry:
                cur_gen = dict(gen_cfg)
                cur_gen["max_output_tokens"] = max(max_out * 2, 2000)
                cur_payload["generation_config"] = cur_gen
                cur_payload["system_instruction"] = (
                    f"{full_system}\n\n"
                    "STRICT FORMAT RETRY: Output ONLY the direct final answer in plain text immediately."
                )

            req = urllib.request.Request(
                url,
                data=json.dumps(cur_payload).encode("utf-8"),
                headers=headers_gm,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:350]
                if exc.code in (400, 401, 403) and ("API_KEY_INVALID" in detail or "API key" in detail or exc.code in (401, 403)):
                    raise BrainConfigError(
                        f"Gemini API rejected the API key (HTTP {exc.code}). Verify your Google AI Studio key in config.json."
                    ) from exc
                last_gm_err = BrainUpstreamError(f"Gemini API error (HTTP {exc.code}): {detail}")
                if attempt == 0 and exc.code in (429, 500, 502, 503, 504):
                    time.sleep(1.0)
                    continue
                break
            except urllib.error.URLError as exc:
                last_gm_err = BrainUpstreamError(f"Could not reach Gemini API: {exc.reason}")
                break
            except Exception as exc:
                last_gm_err = BrainUpstreamError(f"Gemini API request failed: {exc}")
                break

            answer = _extract_gemini_interaction_text(body)
            if answer:
                return answer
            empty_retry = True

        # Automatic fallback to local Mac Ollama if offline or rate-limited (429)
        fallback_name = str(entry.get("fallback_brain") or "").strip()
        if _allow_fallback and fallback_name:
            try:
                cfg = load_config()
                fb_raw = (cfg.get("brains") or {}).get(fallback_name)
                if isinstance(fb_raw, dict) and fb_raw is not entry:
                    fb_entry = dict(fb_raw)
                    if fb_entry.get("preferred_models"):
                        fb_entry["model"] = resolve_preferred_ollama_model(fb_entry)
                    reason = str(last_gm_err) if last_gm_err else "empty response"
                    with STATE.lock:
                        STATE["last_brain_fallback"] = {
                            "from_model": model,
                            "to_brain": fallback_name,
                            "to_model": str(fb_entry.get("model") or ""),
                            "reason": reason[:200],
                            "at": time.time(),
                        }
                    return call_brain(fb_entry, system_prompt, messages, _allow_fallback=False)
            except BrainConfigError:
                raise
            except Exception:
                pass

        if last_gm_err is not None:
            raise last_gm_err
        raise BrainUpstreamError("Gemini API returned an empty answer.")

    if provider == "anthropic":
        if not api_key or api_key == "PUT-YOUR-ANTHROPIC-KEY-HERE" or api_key.startswith("PUT-YOUR-"):
            raise BrainConfigError(
                "Anthropic API key is still set to a placeholder. "
                "Open config.json in the project root and replace \"PUT-YOUR-ANTHROPIC-KEY-HERE\" with your key."
            )

        client = anthropic.Anthropic(api_key=api_key)
        # Opus 5.5 rules: thinking is always on — NEVER disable thinking and NEVER force tool_choice.
        # max_tokens covers thinking + answer together (>= 2000), retrying once with a larger budget if text is empty.
        first_budget = max(int(entry.get("max_tokens", 2500)), 2000)
        retry_budget = max(int(entry.get("retry_max_tokens", 6000)), first_budget * 2)

        last_anth_err: BrainUpstreamError | None = None
        for budget in (first_budget, retry_budget):
            try:
                response = client.messages.create(
                    model=model,
                    max_tokens=budget,
                    system=full_system,
                    messages=effective_messages,
                )
            except anthropic.AuthenticationError as exc:
                raise BrainConfigError(
                    "Anthropic rejected the API key in config.json. Please double-check your key."
                ) from exc
            except anthropic.APIError as exc:
                last_anth_err = BrainUpstreamError(f"Anthropic API error: {exc.message}")
                break
            except Exception as exc:
                last_anth_err = BrainUpstreamError(f"Failed to contact Anthropic API: {exc}")
                break

            text_parts = [
                block.text
                for block in getattr(response, "content", [])
                if getattr(block, "type", None) == "text" and getattr(block, "text", None)
            ]
            answer = "".join(text_parts).strip()
            if answer:
                return answer

        fallback_name = str(entry.get("fallback_brain") or "").strip()
        if _allow_fallback and fallback_name:
            try:
                cfg = load_config()
                fb_raw = (cfg.get("brains") or {}).get(fallback_name)
                if isinstance(fb_raw, dict) and fb_raw is not entry:
                    fb_entry = dict(fb_raw)
                    if fb_entry.get("preferred_models"):
                        fb_entry["model"] = resolve_preferred_ollama_model(fb_entry)
                    reason = str(last_anth_err) if last_anth_err else "empty response"
                    with STATE.lock:
                        STATE["last_brain_fallback"] = {
                            "from_model": model,
                            "to_brain": fallback_name,
                            "to_model": str(fb_entry.get("model") or ""),
                            "reason": reason[:200],
                            "at": time.time(),
                        }
                    return call_brain(fb_entry, system_prompt, messages, _allow_fallback=False)
            except BrainConfigError:
                raise
            except Exception:
                pass

        if last_anth_err is not None:
            raise last_anth_err
        raise BrainUpstreamError(
            "Model returned an empty answer after retrying with an increased max_tokens budget."
        )

    if provider == "openai":
        base_url = str(entry.get("base_url", "")).strip().rstrip("/")
        if not base_url:
            raise BrainConfigError("OpenAI-compatible brain entry is missing 'base_url'.")
        if api_key.startswith("PUT-YOUR-"):
            raise BrainConfigError(
                "API key for this brain is still set to a placeholder in config.json."
            )

        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"

        extra_body = entry.get("extra_body") or {}
        if not isinstance(extra_body, dict):
            extra_body = {}

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        openai_messages = [{"role": "system", "content": full_system}, *effective_messages]
        req_timeout = float(entry.get("timeout", 120))
        is_ollama_ep = _is_ollama_brain_entry(entry, base_url)
        last_upstream_err: BrainUpstreamError | None = None

        for attempt in range(2):
            attempt_messages = [dict(m) for m in openai_messages]
            payload: dict[str, Any] = {
                "model": model,
                "messages": attempt_messages,
                "max_tokens": int(entry.get("max_tokens", 2500)),
            }
            # Merge optional extra_body into the top-level OpenAI request payload
            # (e.g. max_tokens: 180 or Ollama-specific options from config.json).
            payload.update(extra_body)
            if attempt > 0:
                payload["temperature"] = 0
                payload["max_tokens"] = max(int(payload.get("max_tokens", 2500)) * 2, 2000)
                if is_ollama_ep:
                    payload["think"] = False
                if attempt_messages and attempt_messages[0].get("role") == "system":
                    attempt_messages[0]["content"] = (
                        f"{attempt_messages[0]['content']}\n\n"
                        "STRICT FORMAT RETRY: Your previous reply was empty. Output ONLY the direct final answer in plain text immediately."
                    )

            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
                if exc.code in (401, 403):
                    raise BrainConfigError(
                        f"Brain endpoint rejected credentials (HTTP {exc.code}). Check config.json."
                    ) from exc
                last_upstream_err = BrainUpstreamError(
                    f"OpenAI-compatible endpoint error (HTTP {exc.code}): {detail}"
                )
                break
            except urllib.error.URLError as exc:
                last_upstream_err = BrainUpstreamError(
                    f"Could not reach brain endpoint at {base_url}: {exc.reason}"
                )
                break
            except Exception as exc:
                last_upstream_err = BrainUpstreamError(
                    f"OpenAI-compatible request failed: {exc}"
                )
                break

            choices = body.get("choices") or []
            if choices:
                content = (choices[0].get("message") or {}).get("content") or ""
                answer = strip_thinking_tags(str(content))
                if answer:
                    return answer

        # Automatic fallback to local brain when a transient Cloud GPU tunnel fails/expires
        fallback_name = str(entry.get("fallback_brain") or "").strip()
        if _allow_fallback and fallback_name:
            try:
                cfg = load_config()
                fb_raw = (cfg.get("brains") or {}).get(fallback_name)
                if isinstance(fb_raw, dict) and fb_raw is not entry:
                    fb_entry = dict(fb_raw)
                    if fb_entry.get("preferred_models"):
                        fb_entry["model"] = resolve_preferred_ollama_model(fb_entry)
                    reason = str(last_upstream_err) if last_upstream_err else "empty response"
                    with STATE.lock:
                        STATE["last_brain_fallback"] = {
                            "from_model": model,
                            "to_brain": fallback_name,
                            "to_model": str(fb_entry.get("model") or ""),
                            "reason": reason[:200],
                            "at": time.time(),
                        }
                    return call_brain(fb_entry, system_prompt, messages, _allow_fallback=False)
            except BrainConfigError:
                raise
            except Exception:
                pass

        if last_upstream_err is not None:
            raise last_upstream_err
        raise BrainUpstreamError("OpenAI-compatible model returned an empty answer.")

    raise BrainConfigError(f"Unsupported brain provider: {provider!r}")


def get_notes_dir() -> Path:
    """Resolve the active notes root recorded by build.py (defaults to ./notes)."""
    if SERVER_INDEX_PATH.exists():
        try:
            data = json.loads(SERVER_INDEX_PATH.read_text(encoding="utf-8"))
            recorded = data.get("notes_dir")
            if recorded:
                p = Path(recorded).expanduser().resolve()
                if p.exists() and p.is_dir():
                    return p
        except Exception:
            pass
    return (PROJECT_ROOT / "notes").resolve()


def load_graph_file() -> dict[str, Any]:
    if not GRAPH_DATA_PATH.exists():
        return {"nodes": [], "links": []}
    raw_js = GRAPH_DATA_PATH.read_text(encoding="utf-8")
    prefix = "const GRAPH = "
    idx = raw_js.find(prefix)
    if idx == -1:
        return {"nodes": [], "links": []}
    json_str = raw_js[idx + len(prefix) :].strip().rstrip(";")
    data = json.loads(json_str)
    if not isinstance(data, dict):
        return {"nodes": [], "links": []}
    data.setdefault("nodes", [])
    data.setdefault("links", [])
    return data


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise


def make_capture_title(raw_text: str) -> str:
    """Build a clean, filesystem-safe title from the first few words of a captured note."""
    cleaned = re.sub(r"^\s*remember\s+that\s+", "", raw_text.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" \t\r\n.,;:!?\"'")
    # Remove unsafe filename characters
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", cleaned).strip()
    words = cleaned.split()
    if not words:
        return f"Capture {date.today().isoformat()}"

    chosen = words[:7] if len(cleaned) <= 56 else words[:6]
    title = " ".join(chosen).rstrip(".,;:!?-")
    if len(title) > 58:
        title = title[:58].rsplit(" ", 1)[0].rstrip(".,;:!?-")
    if not title:
        return f"Capture {date.today().isoformat()}"
    # Capitalize the first character cleanly without mangling acronyms/numbers
    return title[0].upper() + title[1:]


class BrainState:
    """Server-side runtime state: active brain name, loaded notes, cached briefings, and short chat history."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        try:
            self.history: list[dict[str, str]] = MEMORY_GRAPH.load_recent_chat_history(limit=MAX_HISTORY_MESSAGES)
        except Exception:
            self.history = []
        self.last_about_notes: bool = False
        self.graph_mtime: float = 0.0
        self.notes: list[dict[str, Any]] = []
        self.recent_emails: list[dict[str, Any]] = []
        self.recent_whatsapp_chats: list[dict[str, Any]] = []
        self._extras: dict[str, Any] = {}
        self.reload_notes_if_changed(force=True)
        cfg = load_config()
        self.current_brain: str = str(cfg["boot_brain"])
        # Warm Ollama installed-models cache once on boot so /api/tags is never hit unexpectedly
        try:
            boot_entry = (cfg.get("brains") or {}).get(self.current_brain)
            if isinstance(boot_entry, dict) and boot_entry.get("preferred_models"):
                fetch_installed_ollama_models(str(boot_entry.get("base_url") or "http://localhost:11434"))
        except Exception:
            pass

    def __getitem__(self, key: str) -> Any:
        if key == "recent_emails":
            return self.recent_emails
        if key == "recent_whatsapp_chats":
            return self.recent_whatsapp_chats
        return self._extras[key]

    def __setitem__(self, key: str, value: Any) -> None:
        if key == "recent_emails":
            self.recent_emails = list(value) if isinstance(value, list) else []
        elif key == "recent_whatsapp_chats":
            self.recent_whatsapp_chats = list(value) if isinstance(value, list) else []
        else:
            self._extras[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key: str) -> bool:
        return key in ("recent_emails", "recent_whatsapp_chats") or key in self._extras

    def reload_notes_if_changed(self, force: bool = False) -> list[dict[str, Any]]:
        mtime = GRAPH_DATA_PATH.stat().st_mtime if GRAPH_DATA_PATH.exists() else 0.0
        if force or not self.notes or mtime != self.graph_mtime:
            self.notes = load_notes()
            self.graph_mtime = mtime
        return self.notes

    def get_active_brain(self) -> tuple[str, dict[str, Any]]:
        # Reload config.json on each call so editing the API key works without restarting
        cfg = load_config()
        brains = cfg.get("brains", {})
        name = self.current_brain if self.current_brain in brains else str(cfg["boot_brain"])
        if name not in brains:
            raise BrainConfigError(f"Brain '{name}' is not defined in config.json.")
        self.current_brain = name
        resolved = dict(brains[name])
        if resolved.get("preferred_models"):
            resolved["model"] = resolve_preferred_ollama_model(resolved)
        return name, resolved


STATE = BrainState()


# =============================================================================
# ONE DOOR FOR NEW NOTES (Server side)
# Every feature that creates a markdown note goes through create_note():
#   1. Write the real .md file (with today's date inside)
#   2. Compute links using the exact same rules as build.py
#   3. Append the node & links to viewer/graph-data.js (keeping id == array index)
#   4. Update .notes_index.json AND live STATE.notes immediately (no build.py rerun needed)
#   5. Return the new index, node, links, and best birth anchor
# =============================================================================
def create_note(
    text: str,
    title: str | None = None,
    folder: str = "captures",
) -> dict[str, Any]:
    body_text = re.sub(r"^\s*remember\s+that\s+", "", str(text or "").strip(), flags=re.IGNORECASE).strip()
    if not body_text:
        raise ValueError("Cannot create an empty note — please specify what to remember.")

    safe_folder = re.sub(r"[^a-zA-Z0-9_-]", "", folder.strip()) or "captures"
    base_title = (title or "").strip() or make_capture_title(body_text)
    base_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", base_title).strip() or f"Capture {date.today().isoformat()}"

    with STATE.lock:
        notes_dir = get_notes_dir()
        target_dir = notes_dir / safe_folder
        target_dir.mkdir(parents=True, exist_ok=True)

        # Pick a unique title/filename inside captures/ so we never silently overwrite an older note
        final_title = base_title
        dest_path = target_dir / f"{final_title}.md"
        suffix = 2
        while dest_path.exists():
            final_title = f"{base_title} ({suffix})"
            dest_path = target_dir / f"{final_title}.md"
            suffix += 1

        today_str = date.today().isoformat()
        md_content = f"# {final_title}\n\n*Captured: {today_str}*\n\n{body_text}\n"

        # 1. Write the real markdown file on disk
        dest_path.write_text(md_content, encoding="utf-8")

        try:
            # 2. Load current authoritative graph and live notes
            STATE.reload_notes_if_changed()
            graph = load_graph_file()
            nodes = graph["nodes"]
            links = graph["links"]

            # Keep server notes aligned with graph-data.js before appending
            if len(STATE.notes) != len(nodes):
                STATE.notes = load_notes()

            new_id = len(nodes)
            excerpt = indexer.clean_markdown_for_excerpt(md_content, final_title)
            new_node = {
                "id": new_id,
                "label": final_title,
                "group": safe_folder,
                "excerpt": excerpt,
            }

            # 3. Link identically to build.py (direct [[wikilinks]], shared [[wikilinks]], title mentions)
            existing_wikilinks: list[set[str]] = [
                set(indexer.extract_wikilinks(str(n.get("content") or n.get("excerpt") or "")))
                for n in STATE.notes
            ]
            label_to_ids: dict[str, list[int]] = {}
            for existing in STATE.notes:
                key = str(existing.get("label", "")).lower()
                label_to_ids.setdefault(key, []).append(int(existing["id"]))
            label_to_ids.setdefault(final_title.lower(), []).append(new_id)

            new_wlinks = set(indexer.extract_wikilinks(md_content))
            linked_ids: set[int] = set()

            # 3a. Direct [[wikilink]] from new note -> existing notes
            for wl in new_wlinks:
                for dst_id in label_to_ids.get(wl, ()):
                    if dst_id != new_id:
                        linked_ids.add(dst_id)

            # 3b. Direct [[wikilink]] from existing notes -> new note
            for existing_id, wls in enumerate(existing_wikilinks):
                if final_title.lower() in wls:
                    linked_ids.add(existing_id)

            # 3c. Shared conceptual [[wikilinks]] (non-note wikilinks, matching build.py)
            for wl in new_wlinks:
                if wl in label_to_ids:
                    continue
                for existing_id, wls in enumerate(existing_wikilinks):
                    if wl in wls:
                        linked_ids.add(existing_id)

            # 3d. Title mentions (new note mentions existing title, or existing note mentions new title)
            new_title_pattern = (
                re.compile(r"(?<!\w)" + re.escape(final_title) + r"(?!\w)", re.IGNORECASE)
                if len(final_title) >= 3
                else None
            )
            for existing in STATE.notes:
                eid = int(existing["id"])
                elabel = str(existing.get("label", "")).strip()
                if len(elabel) >= 3:
                    epat = re.compile(r"(?<!\w)" + re.escape(elabel) + r"(?!\w)", re.IGNORECASE)
                    if epat.search(md_content):
                        linked_ids.add(eid)
                if new_title_pattern is not None:
                    ebody = str(existing.get("content") or existing.get("excerpt") or "")
                    if new_title_pattern.search(ebody):
                        linked_ids.add(eid)

            new_links = [{"source": eid, "target": new_id} for eid in sorted(linked_ids)]

            # Determine the most related existing node so the viewer can birth the new star at its position
            anchor_id: int | None = None
            if STATE.notes:
                q_tokens = set(tokenize(f"{final_title} {body_text}"))
                idf = compute_idf(STATE.notes)
                best_score = -1.0
                best_id: int | None = None
                for existing in STATE.notes:
                    eid = int(existing["id"])
                    s, _ = score_note(existing, body_text, q_tokens, idf)
                    if eid in linked_ids:
                        s += 10.0
                    if s > best_score:
                        best_score = s
                        best_id = eid
                if best_score > 0 and best_id is not None:
                    anchor_id = best_id
                else:
                    # Prefer another recent capture if one exists, otherwise node 0
                    prior_captures = [int(n["id"]) for n in STATE.notes if n.get("group") == safe_folder]
                    anchor_id = prior_captures[-1] if prior_captures else int(STATE.notes[0]["id"])

            # 4. Append to viewer/graph-data.js atomically
            nodes.append(new_node)
            links.extend(new_links)
            js_payload = "const GRAPH = " + json.dumps(graph, indent=2, ensure_ascii=False) + ";\n"
            atomic_write_text(GRAPH_DATA_PATH, js_payload)

            # 5. Append to server-side full-text index (.notes_index.json) and live STATE.notes
            rel_posix = dest_path.relative_to(notes_dir).as_posix()
            new_server_record = {
                "id": new_id,
                "label": final_title,
                "group": safe_folder,
                "path": rel_posix,
                "excerpt": excerpt,
                "content": md_content,
            }
            STATE.notes.append(new_server_record)
            STATE.graph_mtime = GRAPH_DATA_PATH.stat().st_mtime

            full_index_records = [
                {
                    "id": int(n["id"]),
                    "label": n["label"],
                    "group": n["group"],
                    "path": n.get("path", ""),
                    "excerpt": n.get("excerpt", ""),
                    "content": n.get("content", n.get("excerpt", "")),
                }
                for n in STATE.notes
            ]
            atomic_write_text(
                SERVER_INDEX_PATH,
                json.dumps({"notes_dir": str(notes_dir), "nodes": full_index_records}, indent=2, ensure_ascii=False)
                + "\n",
            )
        except Exception:
            # Avoid leaving an orphaned unindexed file if graph/index update failed
            try:
                if dest_path.exists():
                    dest_path.unlink()
            except Exception:
                pass
            raise

    # Also extract and store a structured bi-temporal fact in Layer 2 memory_facts
    mem_fact_id: int | None = None
    mem_superseded_ids: list[int] = []
    try:
        extracted_fact = memory_mod.extract_structured_fact_from_text(body_text, title=final_title)
        up = MEMORY_GRAPH.upsert_fact(
            entity=extracted_fact["entity"],
            attribute=extracted_fact["attribute"],
            fact=extracted_fact["fact"],
            scope_tag=extracted_fact["scope_tag"],
            source_uri=f"note://{rel_posix}",
        )
        mem_fact_id = int(up.get("id") or 0) or None
        mem_superseded_ids = list(up.get("superseded_ids") or [])
    except Exception:
        mem_fact_id = None
        mem_superseded_ids = []

    undo_id = POLICY.log_undoable_action(
        "remember",
        f'Captured note "{final_title}"',
        {
            "file_path": str(dest_path),
            "title": final_title,
            "folder": safe_folder,
            "node_id": new_id,
            "memory_fact_id": mem_fact_id,
            "memory_superseded_ids": mem_superseded_ids,
        },
    )
    confirmation = f'Filed safely under {safe_folder}, sir — "{final_title}".'
    return {
        "id": new_id,
        "node": new_node,
        "links": new_links,
        "anchor": anchor_id,
        "path": rel_posix,
        "count": len(STATE.notes),
        "confirmation": confirmation,
        "undo_id": undo_id,
        "memory_fact_id": mem_fact_id,
        "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
    }


class JarvisHandler(BaseHTTPRequestHandler):
    server_version = "JARVIS/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Clean concise request logs (never log request bodies or keys)
        print(f"[jarvis] {self.address_string()} - {format % args}", flush=True)

    def send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        req_path = urllib.parse.unquote(parsed.path)
        qs = urllib.parse.parse_qs(parsed.query)
        if req_path == "/health/doctor":
            self.send_json(HTTPStatus.OK, run_permission_doctor())
            return
        if req_path == "/update/status":
            self.send_json(HTTPStatus.OK, updater_mod.DEFAULT_UPDATER.get_status())
            return
        if req_path == "/update/check":
            force_chk = str((qs.get("force") or ["0"])[0]).lower() in ("1", "true", "yes")
            self.send_json(HTTPStatus.OK, updater_mod.DEFAULT_UPDATER.check_for_updates(force=force_chk))
            return
        if req_path == "/colab/status":
            check_live = str((qs.get("live") or ["1"])[0]).lower() not in ("0", "false", "no")
            self.send_json(HTTPStatus.OK, get_colab_gpu_status(check_live=check_live))
            return
        if req_path == "/creator/status":
            st = CREATOR_STUDIO.get_youtube_status()
            projs = CREATOR_STUDIO.list_projects(limit=50)
            st["project_count"] = len(projs)
            st["raw_videos"] = CREATOR_STUDIO.list_raw_videos()
            st["ok"] = True
            self.send_json(HTTPStatus.OK, st)
            return
        if req_path == "/creator/projects":
            status_f = str((qs.get("status") or [""])[0]).strip() or None
            projs = CREATOR_STUDIO.list_projects(status=status_f, limit=50)
            self.send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "count": len(projs),
                    "projects": projs,
                    "raw_videos": CREATOR_STUDIO.list_raw_videos(),
                },
            )
            return
        if req_path == "/creator/characters":
            style_f = str((qs.get("style") or [""])[0]).strip() or None
            chars = CREATOR_STUDIO.cast_bible.list_characters(style=style_f)
            self.send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "count": len(chars),
                    "characters": chars,
                    "styles": creator_mod.animation_studio.STYLE_LABELS,
                },
            )
            return
        if req_path == "/creator/youtube/analytics":
            self.send_json(HTTPStatus.OK, CREATOR_STUDIO.fetch_youtube_analytics())
            return
        if req_path == "/mail/imap/status":
            self.send_json(HTTPStatus.OK, get_imap_mail_status())
            return
        if req_path == "/preferences/music":
            cur_m = get_default_music_app()
            self.send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "default_music_app": cur_m or "",
                    "label": desktop_mod.music_app_label(cur_m) if cur_m else "",
                    "options": desktop_mod.VALID_MUSIC_APPS,
                },
            )
            return
        if req_path == "/timers/events":
            self.send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "active": desktop_mod.DEFAULT_TIMERS.list_active(),
                    "alerts": desktop_mod.DEFAULT_TIMERS.pop_due_alerts(),
                },
            )
            return
        if req_path == "/commitments":
            direction = str((qs.get("direction") or [""])[0]).strip() or None
            if direction not in (None, "owe_them", "waiting_on_them"):
                direction = None
            include_all = str((qs.get("all") or [""])[0]).lower() in ("1", "true", "yes")
            statuses = ("open", "nudged", "resolved", "dismissed") if include_all else ("open", "nudged")
            items = COMMITMENTS.list_commitments(direction=direction, statuses=statuses, include_snoozed=True)
            self.send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "count": len(items),
                    "direction": direction,
                    "commitments": items,
                    "summary": commitments_mod.format_commitments_spoken(items, direction_filter=direction),
                },
            )
            return
        if req_path == "/briefing/morning":
            scheduled = str((qs.get("scheduled") or [""])[0]).lower() in ("1", "true", "yes")
            self.send_json(HTTPStatus.OK, run_morning_briefing(scheduled=scheduled))
            return
        if req_path == "/briefing/pre-meeting":
            scheduled = str((qs.get("scheduled") or [""])[0]).lower() in ("1", "true", "yes")
            try:
                win_min = int((qs.get("window_minutes") or ["15"])[0])
            except ValueError:
                win_min = 15
            self.send_json(HTTPStatus.OK, run_pre_meeting_brief(window_minutes=win_min, scheduled=scheduled))
            return
        if req_path == "/memory":
            include_hist = str((qs.get("include_history") or [""])[0]).lower() in ("1", "true", "yes")
            scope = str((qs.get("scope") or [""])[0]).strip() or None
            facts = MEMORY_GRAPH.list_facts(include_history=include_hist, scope_tag=scope)
            prof_txt = MEMORY_GRAPH.load_profile_md()
            conflicts = MEMORY_GRAPH.detect_memory_contradictions()
            self.send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "profile_md": prof_txt,
                    "profile_tokens": memory_mod.estimate_tokens(prof_txt),
                    "max_profile_tokens": MEMORY_GRAPH.max_profile_tokens,
                    "facts": facts,
                    "count": len(facts),
                    "contradictions": conflicts,
                },
            )
            return
        if req_path in ("", "/"):
            rel_path = "index.html"
        else:
            rel_path = req_path.lstrip("/")

        # Strictly confine file serving to viewer/ and block sensitive root JSON filenames
        try:
            candidate = (VIEWER_DIR / rel_path).resolve()
            candidate.relative_to(VIEWER_DIR)
        except Exception:
            self.send_error(HTTPStatus.FORBIDDEN, "Forbidden")
            return

        if candidate.name.lower() in BLOCKED_STATIC_NAMES:
            self.send_error(HTTPStatus.FORBIDDEN, "Forbidden")
            return

        if not candidate.exists() or not candidate.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return

        content_type, _ = mimetypes.guess_type(str(candidate))
        if not content_type:
            content_type = "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"

        data = candidate.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_PUT(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != "/memory/profile":
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown PUT endpoint."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length."})
            return
        if length < 0 or length > 64 * 1024:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Request body must be valid JSON (max 64 KB)."})
            return
        try:
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            body = json.loads(raw_body)
        except Exception:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Malformed JSON body."})
            return
        content = str(body.get("profile_md") if "profile_md" in body else body.get("content", ""))
        try:
            res = MEMORY_GRAPH.save_profile_md(content)
        except memory_mod.ProfileCapExceededError as exc:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "max_tokens": MEMORY_GRAPH.max_profile_tokens})
            return
        except Exception as exc:
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Failed to save profile.md: {exc}"})
            return
        self.send_json(HTTPStatus.OK, res)

    def do_POST(self) -> None:
        global PENDING_ACTION, PENDING_ACTION_META, PENDING_DISAMBIGUATION
        parsed = urllib.parse.urlsplit(self.path)
        supersede_match = re.match(r"^/memory/(\d+)/supersede$", parsed.path)
        creator_del_match = re.match(r"^/creator/projects/(\d+)/delete$", parsed.path)
        allowed_post = (
            "/chat",
            "/remember",
            "/execute-pending",
            "/cancel-pending",
            "/commitments/scan",
            "/memory",
            "/memory/distill",
            "/study/reindex",
            "/study/ask",
            "/study/quiz",
            "/study/deadlines",
            "/colab/connect",
            "/colab/disconnect",
            "/brain/api",
            "/brain/gemini",
            "/brain/switch",
            "/preferences/music",
            "/mail/imap/configure",
            "/mail/imap/disconnect",
            "/memory/chat-history/clear",
            "/creator/ideas",
            "/creator/script",
            "/creator/render",
            "/creator/part-two",
            "/creator/characters",
            "/creator/youtube/auth",
            "/creator/youtube/stage-upload",
            "/update/apply",
        )
        if parsed.path not in allowed_post and supersede_match is None and creator_del_match is None:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint."})
            return

        if parsed.path == "/execute-pending":
            status, payload = execute_pending_action()
            self.send_json(status, payload)
            return

        if parsed.path == "/cancel-pending":
            status, payload = cancel_pending_action()
            self.send_json(status, payload)
            return

        if parsed.path == "/colab/disconnect":
            self.send_json(HTTPStatus.OK, disconnect_colab_gpu())
            return

        if parsed.path == "/update/apply":
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                ubody = json.loads(self.rfile.read(clen).decode("utf-8")) if clen > 0 else {}
                if not isinstance(ubody, dict):
                    ubody = {}
            except Exception:
                ubody = {}
            allow_restart = bool(ubody.get("restart", True)) and (_ACTIVE_HTTP_SERVER is not None)
            upd_res = updater_mod.DEFAULT_UPDATER.apply_update(
                restart_callback=trigger_in_place_server_restart if allow_restart else None,
            )
            self.send_json(HTTPStatus.OK if upd_res.get("ok") else HTTPStatus.CONFLICT, upd_res)
            return

        if parsed.path == "/memory/chat-history/clear":
            deleted_n = MEMORY_GRAPH.clear_chat_history()
            with STATE.lock:
                STATE.history = []
            self.send_json(HTTPStatus.OK, {"ok": True, "cleared_messages": deleted_n})
            return

        if parsed.path == "/brain/api":
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                abody = json.loads(self.rfile.read(clen).decode("utf-8")) if clen > 0 else {}
                if not isinstance(abody, dict):
                    raise ValueError("JSON body must be an object.")
            except Exception as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Malformed JSON: {exc}"})
                return
            res_api = configure_api_brain(
                str(abody.get("provider_id") or abody.get("provider") or "gemini"),
                str(abody.get("api_key") or ""),
                model=str(abody.get("model") or ""),
                base_url=str(abody.get("base_url") or ""),
                make_default=bool(abody.get("make_default", True)),
                verify=bool(abody.get("verify", True)),
            )
            self.send_json(HTTPStatus.OK if res_api.get("ok") else HTTPStatus.BAD_REQUEST, res_api)
            return

        if parsed.path == "/brain/switch":
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                sbody = json.loads(self.rfile.read(clen).decode("utf-8")) if clen > 0 else {}
                if not isinstance(sbody, dict):
                    raise ValueError("JSON body must be an object.")
            except Exception as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Malformed JSON: {exc}"})
                return
            res_sw = switch_active_brain(str(sbody.get("brain") or "normal"))
            self.send_json(HTTPStatus.OK if res_sw.get("ok") else HTTPStatus.BAD_REQUEST, res_sw)
            return

        if parsed.path == "/preferences/music":
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                mbody = json.loads(self.rfile.read(clen).decode("utf-8")) if clen > 0 else {}
                if not isinstance(mbody, dict):
                    raise ValueError("JSON body must be an object.")
            except Exception as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Malformed JSON: {exc}"})
                return
            res_m = set_default_music_app(str(mbody.get("app") or mbody.get("default_music_app") or ""))
            self.send_json(HTTPStatus.OK if res_m.get("ok") else HTTPStatus.BAD_REQUEST, res_m)
            return

        if parsed.path == "/brain/gemini":
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                gbody = json.loads(self.rfile.read(clen).decode("utf-8")) if clen > 0 else {}
                if not isinstance(gbody, dict):
                    raise ValueError("JSON body must be an object.")
            except Exception as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Malformed JSON: {exc}"})
                return
            res_gm = configure_gemini_api(
                str(gbody.get("api_key") or ""),
                model=str(gbody.get("model") or "gemini-4-hydrogen"),
                make_default=bool(gbody.get("make_default", True)),
                verify=bool(gbody.get("verify", True)),
            )
            self.send_json(HTTPStatus.OK if res_gm.get("ok") else HTTPStatus.BAD_REQUEST, res_gm)
            return

        if parsed.path == "/mail/imap/configure":
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                ibody = json.loads(self.rfile.read(clen).decode("utf-8")) if clen > 0 else {}
                if not isinstance(ibody, dict):
                    raise ValueError("JSON body must be an object.")
            except Exception as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Malformed JSON: {exc}"})
                return
            res_im = configure_imap_mail(
                str(ibody.get("provider") or "gmail"),
                str(ibody.get("email") or ""),
                str(ibody.get("password") or ""),
                imap_host=str(ibody.get("imap_host") or ""),
                imap_port=int(ibody.get("imap_port") or 993),
                smtp_host=str(ibody.get("smtp_host") or ""),
                smtp_port=int(ibody.get("smtp_port") or 465),
                verify=bool(ibody.get("verify", True)),
            )
            self.send_json(HTTPStatus.OK if res_im.get("ok") else HTTPStatus.BAD_REQUEST, res_im)
            return

        if parsed.path == "/mail/imap/disconnect":
            self.send_json(HTTPStatus.OK, disconnect_imap_mail())
            return

        if creator_del_match is not None:
            pid = int(creator_del_match.group(1))
            ok_del = CREATOR_STUDIO.delete_project(pid)
            self.send_json(
                HTTPStatus.OK if ok_del else HTTPStatus.NOT_FOUND,
                {"ok": ok_del, "deleted_id": pid},
            )
            return

        if parsed.path == "/creator/youtube/auth":
            res_auth = CREATOR_STUDIO.authorize_youtube()
            self.send_json(HTTPStatus.OK if res_auth.get("ok") else HTTPStatus.BAD_REQUEST, res_auth)
            return

        if parsed.path in (
            "/creator/ideas",
            "/creator/script",
            "/creator/render",
            "/creator/part-two",
            "/creator/characters",
            "/creator/youtube/stage-upload",
        ):
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                cbody = json.loads(self.rfile.read(clen).decode("utf-8")) if clen > 0 else {}
                if not isinstance(cbody, dict):
                    raise ValueError("JSON body must be an object.")
            except Exception as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Malformed JSON: {exc}"})
                return

            _, active_b_entry = STATE.get_active_brain()
            if parsed.path == "/creator/characters":
                try:
                    saved_char = CREATOR_STUDIO.cast_bible.upsert_character(cbody)
                    self.send_json(HTTPStatus.OK, {"ok": True, "character": saved_char})
                except Exception as exc:
                    self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/creator/ideas":
                topic = str(cbody.get("topic") or "tech & productivity").strip()
                cnt = int(cbody.get("count") or 5)
                save_f = bool(cbody.get("save_ideas", True))
                res_i = CREATOR_STUDIO.brainstorm_ideas(
                    topic,
                    count=cnt,
                    brain_entry=active_b_entry,
                    structured_json_caller=call_brain_structured_json,
                    save_ideas=save_f,
                )
                self.send_json(HTTPStatus.OK, res_i)
                return

            if parsed.path == "/creator/script":
                topic = str(cbody.get("topic") or "").strip()
                if not topic:
                    self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Please provide a 'topic'."})
                    return
                dur = int(cbody.get("duration_seconds") or 35)
                plat = str(cbody.get("platform") or "youtube_shorts").strip()
                style_req = str(cbody.get("style") or "pixar_comedy").strip()
                part_no = int(cbody.get("part_number") or 1)
                pid_opt = int(cbody["project_id"]) if cbody.get("project_id") else None
                res_s = CREATOR_STUDIO.generate_script(
                    topic,
                    duration_seconds=dur,
                    platform=plat,
                    brain_entry=active_b_entry,
                    structured_json_caller=call_brain_structured_json,
                    project_id=pid_opt,
                    style=style_req,
                    part_number=part_no,
                )
                self.send_json(HTTPStatus.OK, res_s)
                return

            if parsed.path == "/creator/part-two":
                pid = int(cbody.get("project_id") or 0)
                if pid <= 0:
                    self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Please specify a valid project_id."})
                    return
                try:
                    res_p2 = CREATOR_STUDIO.generate_part_two(
                        pid,
                        brain_entry=active_b_entry,
                        structured_json_caller=call_brain_structured_json,
                    )
                    self.send_json(HTTPStatus.OK, res_p2)
                except Exception as exc:
                    self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/creator/render":
                pid = int(cbody.get("project_id") or 0)
                if pid <= 0:
                    self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Please specify a valid project_id."})
                    return
                res_r = CREATOR_STUDIO.render_short(
                    pid,
                    source_video=str(cbody.get("source_video") or "").strip() or None,
                    start_sec=float(cbody.get("start_sec") or 0.0),
                    max_duration_sec=float(cbody.get("max_duration_sec") or 58.0),
                )
                self.send_json(HTTPStatus.OK if res_r.get("ok") else HTTPStatus.BAD_REQUEST, res_r)
                return

            if parsed.path == "/creator/youtube/stage-upload":
                pid = int(cbody.get("project_id") or 0)
                priv = str(cbody.get("privacy_status") or "private").strip().lower()
                if priv not in creator_mod.VALID_PRIVACY:
                    priv = "private"
                proj = CREATOR_STUDIO.get_project(pid)
                if proj is None:
                    self.send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Reel project #{pid} not found."})
                    return
                if not proj.get("output_video_path") or not Path(str(proj["output_video_path"])).is_file():
                    self.send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": f"Reel #{pid} has not been rendered yet. Render it to MP4 first."},
                    )
                    return
                pending = {
                    "type": "youtube_upload",
                    "project_id": pid,
                    "title": proj["title"],
                    "privacy_status": priv,
                    "video_path": proj["output_video_path"],
                }
                meta = POLICY.stamp_pending_action(pending)
                raw_params = meta.get("raw_params")
                with STATE.lock:
                    PENDING_DISAMBIGUATION = None
                    PENDING_ACTION = pending
                    PENDING_ACTION_META = meta
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "requires_confirmation": True,
                        "policy_tier": policy_mod.TIER_3_HARD_STOP,
                        "pending_action": {
                            "type": "youtube_upload",
                            "project_id": pid,
                            "title": proj["title"],
                            "privacy_status": priv,
                            "raw_params": raw_params,
                            "policy_tier": policy_mod.TIER_3_HARD_STOP,
                        },
                        "raw_params": raw_params,
                        "answer": (
                            f'Ready to upload Reel #{pid} ("{proj["title"]}") to YouTube as {priv}. '
                            'Review the raw parameters and say "confirm" to upload, or "cancel" to abort, sir.'
                        ),
                    },
                )
                return

        if parsed.path == "/colab/connect":
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                if clen <= 0 or clen > 64 * 1024:
                    self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Request body must be valid JSON."})
                    return
                cbody = json.loads(self.rfile.read(clen).decode("utf-8"))
                if not isinstance(cbody, dict):
                    raise ValueError("JSON body must be an object.")
                origin, tok, mod = parse_colab_connect_payload(cbody)
                verify_flag = bool(cbody.get("verify", True))
            except Exception as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            res = connect_colab_gpu(origin, token=tok, model=mod, verify=verify_flag)
            self.send_json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_GATEWAY, res)
            return

        if parsed.path == "/commitments/scan":
            scan_hours = 72
            include_wa = False
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                if 0 < clen <= 64 * 1024:
                    raw_scan = json.loads(self.rfile.read(clen).decode("utf-8"))
                    if isinstance(raw_scan, dict):
                        scan_hours = int(raw_scan.get("hours") or 72)
                        include_wa = bool(raw_scan.get("include_whatsapp", False))
            except Exception:
                pass
            result = run_commitments_scan(hours=scan_hours, include_whatsapp=include_wa)
            self.send_json(HTTPStatus.OK, result)
            return

        if parsed.path == "/memory/distill":
            self.send_json(HTTPStatus.OK, MEMORY_GRAPH.distill_memory())
            return

        if parsed.path == "/study/reindex":
            force_flag = False
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                if 0 < clen <= 64 * 1024:
                    raw_ri = json.loads(self.rfile.read(clen).decode("utf-8"))
                    if isinstance(raw_ri, dict):
                        force_flag = bool(raw_ri.get("force", False))
            except Exception:
                pass
            self.send_json(HTTPStatus.OK, run_study_reindex(force=force_flag))
            return

        if supersede_match is not None:
            fact_id = int(supersede_match.group(1))
            repl_text: str | None = None
            repl_scope: str | None = None
            try:
                clen = int(self.headers.get("Content-Length", "0"))
                if 0 < clen <= 64 * 1024:
                    s_body = json.loads(self.rfile.read(clen).decode("utf-8"))
                    if isinstance(s_body, dict):
                        repl_text = str(s_body.get("replacement_fact") or s_body.get("fact") or "").strip() or None
                        repl_scope = str(s_body.get("scope_tag") or "").strip() or None
            except Exception:
                pass
            res = MEMORY_GRAPH.supersede_fact(fact_id, replacement_fact=repl_text, scope_tag=repl_scope)
            if res is None:
                self.send_json(HTTPStatus.NOT_FOUND, {"error": f"Memory fact #{fact_id} not found."})
                return
            self.send_json(HTTPStatus.OK, res)
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length."})
            return

        if length <= 0 or length > 64 * 1024:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Request body must be valid JSON (max 64 KB)."})
            return

        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Malformed JSON body."})
            return

        if parsed.path == "/remember":
            text = str(body.get("text") or body.get("note") or body.get("content") or "").strip()
            title = str(body.get("title") or "").strip() or None
            if not text:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Please provide non-empty 'text' to remember."})
                return
            try:
                result = create_note(text=text, title=title, folder="captures")
            except ValueError as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except Exception as exc:
                self.send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Failed to write capture note: {exc}"},
                )
                return
            self.send_json(HTTPStatus.OK, result)
            return

        if parsed.path == "/memory":
            entity = str(body.get("entity") or "").strip()
            attribute = str(body.get("attribute") or "").strip()
            fact = str(body.get("fact") or "").strip()
            scope_tag = str(body.get("scope_tag") or "general").strip()
            source_uri = str(body.get("source_uri") or "ui://memory-inspector").strip()
            if not fact:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Please provide non-empty 'fact'."})
                return
            if not entity or not attribute:
                ext = memory_mod.extract_structured_fact_from_text(fact, scope_tag=scope_tag)
                entity = entity or ext["entity"]
                attribute = attribute or ext["attribute"]
                scope_tag = scope_tag if scope_tag in memory_mod.VALID_SCOPES else ext["scope_tag"]
            try:
                up = MEMORY_GRAPH.upsert_fact(
                    entity=entity,
                    attribute=attribute,
                    fact=fact,
                    scope_tag=scope_tag,
                    source_uri=source_uri,
                )
            except ValueError as exc:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            undo_id = POLICY.log_undoable_action(
                "memory_fact",
                f'{entity} · {attribute}',
                {"fact_id": up["id"], "superseded_ids": up.get("superseded_ids") or []},
            )
            self.send_json(HTTPStatus.OK, {"ok": True, **up, "undo_id": undo_id})
            return

        if parsed.path == "/study/ask":
            sq = str(body.get("question") or "").strip()
            doc_f = str(body.get("doc_filter") or "").strip() or None
            if not sq:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Please provide non-empty 'question'."})
                return
            self.send_json(HTTPStatus.OK, run_study_qa(sq, doc_filter=doc_f))
            return

        if parsed.path == "/study/quiz":
            action = str(body.get("action") or "").strip().lower()
            if action == "stop":
                self.send_json(HTTPStatus.OK, STUDY_WORKSPACE.stop_quiz())
                return
            if action == "export":
                self.send_json(HTTPStatus.OK, STUDY_WORKSPACE.export_missed_flashcards_csv())
                return
            if body.get("answer") is not None and str(body.get("answer")).strip():
                self.send_json(HTTPStatus.OK, run_study_quiz_grade(str(body.get("answer"))))
                return
            topic = str(body.get("topic") or "").strip()
            if not topic:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Provide 'topic' to start a quiz or 'answer' to grade."})
                return
            self.send_json(HTTPStatus.OK, run_study_quiz_start(topic))
            return

        if parsed.path == "/study/deadlines":
            fname = str(body.get("filename") or body.get("doc") or "syllabus").strip()
            dl_res = run_study_deadlines(fname)
            if dl_res.get("deadlines"):
                pending = {"type": "study_deadlines_batch", "filename": fname, "deadlines": dl_res["deadlines"]}
                meta = POLICY.stamp_pending_action(pending)
                with STATE.lock:
                    PENDING_DISAMBIGUATION = None
                    PENDING_ACTION = pending
                    PENDING_ACTION_META = meta
                dl_res["pending_action"] = {"type": "study_deadlines_batch", "count": len(dl_res["deadlines"])}
                dl_res["requires_confirmation"] = True
            self.send_json(HTTPStatus.OK, dl_res)
            return

        question = str(body.get("question") or body.get("message") or "").strip()
        if not question:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Please provide a non-empty 'question'."})
            return

        # Tier 4 external policy prohibition check — enforced strictly BEFORE any LLM call
        prohibited = POLICY.check_prohibited_request(question)
        if prohibited is not None:
            self.send_json(
                HTTPStatus.OK,
                {
                    "answer": prohibited.reason,
                    "nodes": [],
                    "about_notes": False,
                    "policy_denied": True,
                    "policy_tier": policy_mod.TIER_4_PROHIBITED,
                    "mode": "policy · blocked",
                    "brain": STATE.current_brain,
                    "model": "",
                },
            )
            return

        with STATE.lock:
            notes = STATE.reload_notes_if_changed()
            last_user = ""
            for msg in reversed(STATE.history):
                if msg["role"] == "user":
                    last_user = msg["content"]
                    break
            history_snapshot = list(STATE.history)
            last_about = STATE.last_about_notes

            try:
                brain_name, brain_entry = STATE.get_active_brain()
            except BrainConfigError as exc:
                self.send_json(
                    HTTPStatus.BAD_REQUEST,
                    {
                        "error": str(exc),
                        "nodes": [],
                        "about_notes": False,
                        "brain": STATE.current_brain,
                        "model": "",
                    },
                )
                return

        model_id = str(brain_entry.get("model", ""))

        def _record_and_reply(
            reply_text: str,
            extra: dict[str, Any] | None = None,
            status_code: int = HTTPStatus.OK,
        ) -> None:
            with STATE.lock:
                STATE.last_about_notes = False
                STATE.history.append({"role": "user", "content": question})
                STATE.history.append({"role": "assistant", "content": reply_text})
                if len(STATE.history) > MAX_HISTORY_MESSAGES:
                    STATE.history = STATE.history[-MAX_HISTORY_MESSAGES:]
            try:
                MEMORY_GRAPH.append_chat_turn(question, reply_text)
            except Exception:
                pass
            payload: dict[str, Any] = {
                "answer": reply_text,
                "nodes": [],
                "about_notes": False,
                "brain": brain_name,
                "model": model_id,
            }
            if extra:
                payload.update(extra)
            self.send_json(status_code, payload)

        def _stage_or_execute(
            pending: dict[str, Any],
            draft_reply: str,
            public_pending: dict[str, Any],
            execute_now: bool,
        ) -> None:
            global PENDING_ACTION, PENDING_ACTION_META, PENDING_DISAMBIGUATION
            meta = POLICY.stamp_pending_action(pending)
            action_type = str(pending.get("type") or "")
            raw_params = meta.get("raw_params") if meta.get("policy_tier") == policy_mod.TIER_3_HARD_STOP else None
            decision = POLICY.evaluate_action(
                action_type,
                raw_params=raw_params,
                inline_confirm=execute_now,
                text=question,
            )
            with STATE.lock:
                PENDING_DISAMBIGUATION = None
                PENDING_ACTION = pending
                PENDING_ACTION_META = meta

            enriched_public = dict(public_pending)
            enriched_public["policy_tier"] = meta["policy_tier"]
            if raw_params is not None:
                enriched_public["raw_params"] = raw_params
                enriched_public["expires_in_seconds"] = meta.get("expires_in_seconds", POLICY.tier3_timeout_seconds)

            # Taint Wall: block chained/inline Tier 3 execution while session_tainted is active
            if execute_now and decision.taint_blocked:
                taint_info = POLICY.get_taint_status()
                taint_reply = (
                    f"Taint Wall active after reading untrusted external content ({taint_info.get('source') or 'external'}). "
                    "I have staged this action instead of executing it inline — please review the raw parameters "
                    'and say "confirm" in a separate turn to proceed, or "cancel" to discard it, sir.'
                )
                _record_and_reply(
                    taint_reply,
                    {
                        "pending_action": enriched_public,
                        "raw_params": raw_params,
                        "policy_tier": meta["policy_tier"],
                        "taint_blocked": True,
                        "taint_active": True,
                        "taint_source": taint_info.get("source", ""),
                        "expires_in_seconds": meta.get("expires_in_seconds", POLICY.tier3_timeout_seconds),
                        "executed": False,
                        "mode": "policy · approval",
                    },
                )
                return

            if execute_now:
                exec_status, exec_payload = execute_pending_action()
                exec_reply = str(exec_payload.get("answer") or exec_payload.get("error") or "")
                extra_fields = {k: v for k, v in exec_payload.items() if k not in ("answer", "nodes", "about_notes")}
                _record_and_reply(exec_reply, extra_fields, status_code=exec_status)
                return

            extra_stage: dict[str, Any] = {
                "pending_action": enriched_public,
                "policy_tier": meta["policy_tier"],
            }
            if raw_params is not None:
                extra_stage["raw_params"] = raw_params
                extra_stage["expires_in_seconds"] = meta.get("expires_in_seconds", POLICY.tier3_timeout_seconds)
                extra_stage["taint_active"] = bool(meta.get("taint_active", False))
                if meta.get("taint_source"):
                    extra_stage["taint_source"] = meta["taint_source"]
            _record_and_reply(draft_reply, extra_stage)

        def _commit_whatsapp_draft(
            contact: dict[str, str],
            msg_text: str,
            execute_now: bool = False,
            verbatim: bool = False,
        ) -> None:
            final_text = msg_text if verbatim else rephrase_whatsapp_message(msg_text, contact["name"])
            pending = {
                "type": "whatsapp",
                "name": contact["name"],
                "phone": contact["phone"],
                "text": final_text,
            }
            reply = (
                f'Ready to send a WhatsApp message to {contact["name"]} reading: "{final_text}" '
                "Say 'confirm' to send it, or 'cancel' to discard it, sir."
            )
            _stage_or_execute(
                pending,
                reply,
                {"type": "whatsapp", "name": contact["name"], "text": final_text},
                execute_now=execute_now,
            )

        def _commit_email_draft(
            contact: dict[str, str],
            subject: str,
            body_text: str,
            execute_now: bool = False,
            verbatim: bool = True,
        ) -> None:
            to_addr = contact["email"]
            final_body = (
                body_text
                if verbatim
                else draft_email_body_with_style(
                    contact["name"],
                    to_addr,
                    subject,
                    body_text,
                    brain_entry=brain_entry,
                    verbatim=False,
                )
            )
            display_recipient = f'{contact["name"]} ({to_addr})' if contact["name"] != to_addr else to_addr
            pending = {
                "type": "email",
                "name": contact["name"],
                "to": to_addr,
                "subject": subject,
                "body": final_body,
            }
            reply = (
                f'I have drafted an email to {display_recipient} with subject "{subject}" reading: "{final_body}" '
                'Say "confirm" to open the draft in Mail, or "cancel" to discard it, sir.'
            )
            _stage_or_execute(
                pending,
                reply,
                {
                    "type": "email",
                    "name": contact["name"],
                    "to": to_addr,
                    "subject": subject,
                    "body": final_body,
                },
                execute_now=execute_now,
            )

        def _execute_whatsapp_call_now(contact: dict[str, str]) -> None:
            global PENDING_DISAMBIGUATION
            with STATE.lock:
                PENDING_DISAMBIGUATION = None
            call_status, call_payload = run_whatsapp_call(contact["name"], contact["phone"])
            call_reply = str(call_payload.get("answer") or call_payload.get("error") or "")
            extra_fields = {k: v for k, v in call_payload.items() if k not in ("answer", "nodes", "about_notes")}
            _record_and_reply(call_reply, extra_fields, status_code=call_status)

        def _commit_delete_reminder_draft(
            rem: dict[str, Any],
            execute_now: bool = False,
        ) -> None:
            rem_id = str(rem.get("id") or "").strip()
            rem_title = str(rem.get("name") or rem.get("title") or "").strip()
            due_display = rem.get("due_display")
            if due_display is None and rem.get("dueDate"):
                due_display = format_iso_due_display(rem.get("dueDate"))
            pending = {
                "type": "delete_reminder",
                "reminder_id": rem_id,
                "title": rem_title,
                "due_display": due_display,
            }
            due_suffix = f" (due {due_display})" if due_display else ""
            reply = (
                f'I found the active reminder "{rem_title}"{due_suffix} in Apple Reminders. '
                'Say "confirm" to delete it, or "cancel" to keep it, sir.'
            )
            _stage_or_execute(pending, reply, pending, execute_now=execute_now)

        # Resolve active disambiguation BEFORE drafting new actions or searching notes/web
        with STATE.lock:
            active_disambig = dict(PENDING_DISAMBIGUATION) if isinstance(PENDING_DISAMBIGUATION, dict) else None

        if active_disambig is not None and not is_furious_only_message(question):
            disambig_reply_text, disambig_inline_confirm = strip_trailing_inline_confirm(question)
            options = active_disambig.get("options") or []
            outcome, resolved = resolve_disambiguation_reply(disambig_reply_text, options)
            if outcome == "resolved" and isinstance(resolved, dict):
                if active_disambig.get("type") == "email":
                    _commit_email_draft(
                        resolved,
                        str(active_disambig.get("subject", "")),
                        str(active_disambig.get("body", "")),
                        execute_now=disambig_inline_confirm,
                        verbatim=bool(active_disambig.get("verbatim", True)),
                    )
                elif active_disambig.get("type") == "whatsapp_call":
                    _execute_whatsapp_call_now(resolved)
                elif active_disambig.get("type") == "choose_default_music_app":
                    chosen_app_id = str(resolved.get("id") or "")
                    set_res = set_default_music_app(chosen_app_id)
                    with STATE.lock:
                        PENDING_DISAMBIGUATION = None
                    song_q = str(active_disambig.get("query") or "").strip()
                    if set_res.get("ok") and song_q:
                        play_res = desktop_mod.play_music(song_q, chosen_app_id)
                        srcs = [{"title": f'{play_res["app_label"]}: {song_q}', "url": play_res["url"], "source": play_res["app_label"], "date": "Now"}] if play_res.get("url") else []
                        _record_and_reply(
                            f'{set_res["message"]} {play_res["answer"]}',
                            {"mode": "desktop · music", "sources": srcs, "default_music_app": chosen_app_id},
                        )
                    else:
                        _record_and_reply(str(set_res.get("message") or set_res.get("error") or ""), {"mode": "desktop · music"})
                elif active_disambig.get("type") == "delete_reminder":
                    _commit_delete_reminder_draft(
                        resolved,
                        execute_now=disambig_inline_confirm,
                    )
                else:
                    _commit_whatsapp_draft(
                        resolved,
                        str(active_disambig.get("text", "")),
                        execute_now=disambig_inline_confirm,
                        verbatim=bool(active_disambig.get("verbatim", False)),
                    )
                return
            if outcome == "unrelated":
                with STATE.lock:
                    PENDING_DISAMBIGUATION = None
            else:
                subset = resolved if (outcome == "ambiguous" and isinstance(resolved, list)) else options
                if active_disambig.get("type") == "delete_reminder":
                    labels = [_format_reminder_option(c) for c in subset[:5]]
                    names_text = _format_name_list(labels)
                    reply = (
                        f"That still leaves more than one matching reminder: {names_text}. "
                        'Please say the number or exact reminder name to delete, or say "cancel", sir.'
                    )
                    _record_and_reply(reply, {"disambiguation_options": labels})
                else:
                    names_text = _format_name_list([c["name"] for c in subset[:5]])
                    reply = (
                        f"That still leaves more than one match: {names_text}. "
                        'Please name the specific person, or say "cancel", sir.'
                    )
                    _record_and_reply(reply, {"disambiguation_options": [c["name"] for c in subset[:5]]})
                return

        # Tier 2 Undo & Permission Doctor voice triggers — checked BEFORE action drafts & web/notes search
        if not is_furious_only_message(question):
            if policy_mod.detect_undo_intent(question):
                undo_status, undo_payload = execute_undo_last_action()
                undo_reply = str(undo_payload.get("answer") or undo_payload.get("error") or "")
                extra_undo = {k: v for k, v in undo_payload.items() if k not in ("answer", "nodes", "about_notes")}
                _record_and_reply(undo_reply, extra_undo, status_code=undo_status)
                return

            if detect_diagnostics_intent(question):
                doctor_report = run_permission_doctor()
                _record_and_reply(
                    str(doctor_report.get("summary") or "Diagnostics complete, sir."),
                    {"mode": "system · doctor", "doctor": doctor_report, "sources": []},
                )
                return

            if updater_mod.detect_update_voice_intent(question):
                chk = updater_mod.DEFAULT_UPDATER.check_for_updates(force=True)
                if chk.get("available"):
                    notes_preview = "; ".join((chk.get("changelog") or [])[:3])
                    whats_new = f" What's new: {notes_preview}." if notes_preview else ""
                    upd_reply = (
                        f"{chk.get('message', 'An update is available.')}{whats_new} "
                        "Click Update Now in the update pop-up whenever you are ready, sir."
                    )
                elif chk.get("offline"):
                    upd_reply = (
                        f"You are currently running JARVIS version {chk.get('current_version', '1.1.0')}, sir, "
                        "though I couldn't reach GitHub right now to check for newer releases."
                    )
                else:
                    upd_reply = (
                        f"You are already on the latest version of JARVIS (v{chk.get('current_version', '1.1.0')}), sir."
                    )
                _record_and_reply(
                    upd_reply,
                    {"mode": "system · update", "update_info": chk, "sources": []},
                )
                return

            colab_voice_cmd = detect_colab_gpu_voice_intent(question)
            if colab_voice_cmd == "disconnect":
                disc = disconnect_colab_gpu()
                _record_and_reply(
                    f"Disconnected Cloud GPU and switched back to your local Mac model ({disc.get('active_model')}), sir.",
                    {"mode": "system · gpu", "gpu_status": get_colab_gpu_status(check_live=False), "sources": []},
                )
                return
            if colab_voice_cmd == "status":
                st_gpu = get_colab_gpu_status(check_live=True)
                if st_gpu.get("is_cloud_gpu") and st_gpu.get("colab_connected"):
                    gpu_reply = (
                        f"You are currently connected to your Colab Cloud GPU running {st_gpu.get('active_model')}, "
                        f"with automatic local fallback to {st_gpu.get('local_model')}, sir."
                    )
                elif st_gpu.get("is_cloud_gpu"):
                    gpu_reply = (
                        f"Cloud GPU is selected ({st_gpu.get('colab_model')}), but the Colab tunnel is currently unreachable, "
                        f"so requests automatically fall back to your local Mac model ({st_gpu.get('local_model')}), sir."
                    )
                else:
                    gpu_reply = (
                        f"You are currently running locally on your Mac with {st_gpu.get('active_model')}. "
                        "Click the GPU button in the top right to paste a Google Colab tunnel string anytime, sir."
                    )
                _record_and_reply(
                    gpu_reply,
                    {"mode": "system · gpu", "gpu_status": st_gpu, "sources": []},
                )
                return

            if style_profile.detect_style_refresh_intent(question):
                prof_doc = style_profile.extract_style_profiles(profile_path=STYLE_PROFILES_PATH)
                n_samples = int(prof_doc.get("sample_count") or 0)
                src = str(prof_doc.get("source") or "defaults")
                if n_samples > 0:
                    reply = (
                        f"I analyzed {n_samples} recent sent messages ({src}) and refreshed your three local writing "
                        "style profiles — Casual/Team, Formal/External, and Short/Logistics — saved to style_profiles.json, sir."
                    )
                else:
                    reply = (
                        "I couldn't find recent Sent messages to sample right now, sir, so I saved clean baseline "
                        "Casual/Team, Formal/External, and Short/Logistics style profiles to style_profiles.json."
                    )
                _record_and_reply(
                    reply,
                    {
                        "mode": "style · profile",
                        "sample_count": n_samples,
                        "style_source": src,
                        "profiles": list((prof_doc.get("profiles") or {}).keys()),
                        "sources": [],
                    },
                )
                return

            # Sprint 3: Morning Briefing, Pre-Meeting Brief, WhatsApp Group Compression & Commitments
            if briefings_mod.detect_morning_briefing_intent(question):
                mb = run_morning_briefing(brain_entry=brain_entry, scheduled=False)
                _record_and_reply(
                    str(mb.get("answer") or "Morning briefing ready, sir."),
                    {
                        "mode": "briefing · morning",
                        "sources": list(mb.get("sources") or []),
                        "sources_status": mb.get("sources_status"),
                        "briefing": mb,
                    },
                )
                return

            if briefings_mod.detect_pre_meeting_brief_intent(question):
                pm = run_pre_meeting_brief(window_minutes=15, brain_entry=brain_entry, scheduled=False)
                _record_and_reply(
                    str(pm.get("answer") or "No upcoming external meeting right now, sir."),
                    {
                        "mode": "briefing · meeting",
                        "nodes": list(pm.get("nodes") or []),
                        "about_notes": bool(pm.get("about_notes")),
                        "sources": [],
                        "sources_status": pm.get("sources_status"),
                        "meeting": pm.get("meeting"),
                        "noop": bool(pm.get("noop")),
                    },
                )
                return

            if briefings_mod.detect_whatsapp_group_compression_intent(question):
                wg = run_whatsapp_group_compression(brain_entry=brain_entry)
                _record_and_reply(
                    str(wg.get("answer") or "WhatsApp group summary complete, sir."),
                    {
                        "mode": "briefing · groups",
                        "sources": [],
                        "sources_status": wg.get("sources_status"),
                        "group_count": wg.get("group_count", 0),
                        "bullets": wg.get("bullets", []),
                    },
                )
                return

            if commitments_mod.detect_waiting_on_intent(question):
                w_items = COMMITMENTS.list_commitments(direction="waiting_on_them", statuses=("open", "nudged"), include_snoozed=True)
                _record_and_reply(
                    commitments_mod.format_commitments_spoken(w_items, direction_filter="waiting_on_them"),
                    {"mode": "commitments", "commitments": w_items, "count": len(w_items), "sources": []},
                )
                return

            if commitments_mod.detect_commitments_list_intent(question):
                all_items = COMMITMENTS.list_commitments(statuses=("open", "nudged"), include_snoozed=True)
                _record_and_reply(
                    commitments_mod.format_commitments_spoken(all_items),
                    {"mode": "commitments", "commitments": all_items, "count": len(all_items), "sources": []},
                )
                return

            if commitments_mod.detect_commitment_scan_intent(question):
                sc = run_commitments_scan(hours=72, brain_entry=brain_entry)
                sc_reply = (
                    f"Commitment scan complete, sir: added {sc['added']} new item(s), "
                    f"auto-resolved {sc['auto_resolved']}, and {sc['open_count']} commitment(s) are currently open."
                )
                _record_and_reply(
                    sc_reply,
                    {
                        "mode": "commitments",
                        "commitments": sc.get("commitments", []),
                        "sources_status": briefings_mod.build_sources_status(
                            sc.get("sources_checked", []),
                            sc.get("sources_not_checked", []),
                        ),
                        "sources": [],
                    },
                )
                return

            cmt_status_cmd = commitments_mod.detect_commitment_status_intent(question)
            if cmt_status_cmd is not None:
                c_action, c_target, snooze_hrs = cmt_status_cmd
                found_cmt = COMMITMENTS.find_commitment(c_target)
                if found_cmt is None:
                    _record_and_reply(
                        f'I could not find an open commitment matching "{c_target}", sir.',
                        {"mode": "commitments", "updated": False, "sources": []},
                    )
                    return
                if c_action == "snooze":
                    updated_cmt = COMMITMENTS.snooze_commitment(int(found_cmt["id"]), hours=snooze_hrs)
                    reply = f'Snoozed commitment #{found_cmt["id"]} ({found_cmt["counterparty"]}) for {snooze_hrs} hours, sir.'
                else:
                    updated_cmt = COMMITMENTS.update_status(int(found_cmt["id"]), c_action)
                    reply = f'Marked commitment #{found_cmt["id"]} ({found_cmt["counterparty"]}) as {c_action}, sir.'
                _record_and_reply(
                    reply,
                    {
                        "mode": "commitments",
                        "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
                        "updated": True,
                        "commitment": updated_cmt,
                        "sources": [],
                    },
                )
                return

            cmt_followup_target = commitments_mod.detect_commitment_followup_intent(question)
            if cmt_followup_target is not None:
                found_cmt = COMMITMENTS.find_commitment(cmt_followup_target)
                if found_cmt is None:
                    _record_and_reply(
                        f'I could not find an open commitment matching "{cmt_followup_target}" to draft a follow-up for, sir.',
                        {"mode": "commitments", "sources": []},
                    )
                    return
                ollama_ep, ollama_mod = _resolve_ollama_endpoint_and_model(brain_entry)
                draft_obj = commitments_mod.build_followup_draft(
                    found_cmt,
                    style_path=STYLE_PROFILES_PATH,
                    ollama_caller=call_ollama_resilient,
                    ollama_endpoint=ollama_ep,
                    model_name=ollama_mod,
                )
                if draft_obj["channel"] == "whatsapp":
                    wa_matches = resolve_contact_matches(draft_obj["counterparty_name"])
                    if wa_matches:
                        _commit_whatsapp_draft(wa_matches[0], draft_obj["body"], execute_now=False, verbatim=True)
                        return
                # Email follow-up path (or fallback when WhatsApp contact has an email)
                em_contact: dict[str, str] | None = None
                if draft_obj["counterparty_email"]:
                    em_contact = {
                        "name": draft_obj["counterparty_name"],
                        "email": draft_obj["counterparty_email"],
                    }
                else:
                    em_matches = resolve_email_matches(draft_obj["counterparty_name"])
                    if em_matches:
                        em_contact = em_matches[0]
                if em_contact is None:
                    _record_and_reply(
                        f'I drafted a follow-up for commitment #{found_cmt["id"]} ({draft_obj["counterparty_name"]}), '
                        "but I don't have their email or WhatsApp contact in contacts.json, sir.",
                        {"mode": "commitments", "draft_preview": draft_obj["body"], "sources": []},
                    )
                    return
                # Always stage through Tier 3 Raw Parameter confirmation (never auto-sent)
                _commit_email_draft(
                    em_contact,
                    draft_obj["subject"],
                    draft_obj["body"],
                    execute_now=False,
                    verbatim=True,
                )
                return

            # Sprint 4: Memory Contradictions, Study Workspace (QA / Socratic Quiz / Deadlines / Reindex / Anki)
            if memory_mod.detect_memory_contradictions_intent(question):
                dist = MEMORY_GRAPH.distill_memory()
                _record_and_reply(
                    str(dist.get("summary") or "Memory review complete, sir."),
                    {
                        "mode": "memory",
                        "contradictions": dist.get("contradictions", []),
                        "contradiction_count": dist.get("contradiction_count", 0),
                        "active_count": dist.get("active_count", 0),
                        "sources": [],
                    },
                )
                return

            if study_mod.detect_study_reindex_intent(question):
                ri = run_study_reindex(force=False)
                ri_reply = (
                    f"Reindexed your study workspace, sir: indexed {ri['indexed_files']} file(s), "
                    f"skipped {ri['skipped_files']} unchanged, {ri['total_docs']} total document(s) "
                    f"({ri['total_chunks']} searchable chunks)."
                )
                _record_and_reply(ri_reply, {"mode": "study · qa", "reindex": ri, "sources": []})
                return

            if study_mod.detect_export_anki_intent(question):
                ex = STUDY_WORKSPACE.export_missed_flashcards_csv()
                _record_and_reply(
                    str(ex.get("answer") or "Exported missed flashcards, sir."),
                    {"mode": "study · quiz", "export": ex, "sources": []},
                )
                return

            if study_mod.detect_study_quiz_stop_intent(question):
                st_res = STUDY_WORKSPACE.stop_quiz()
                _record_and_reply(st_res["answer"], {"mode": "study · quiz", "quiz_active": False, "sources": []})
                return

            study_dl_target = study_mod.detect_study_deadlines_intent(question)
            if study_dl_target is not None:
                dl_res = run_study_deadlines(study_dl_target)
                deadlines_found = list(dl_res.get("deadlines") or [])
                if deadlines_found:
                    pending_dl = {
                        "type": "study_deadlines_batch",
                        "filename": study_dl_target,
                        "deadlines": deadlines_found,
                    }
                    meta_dl = POLICY.stamp_pending_action(pending_dl)
                    with STATE.lock:
                        PENDING_DISAMBIGUATION = None
                        PENDING_ACTION = pending_dl
                        PENDING_ACTION_META = meta_dl
                    _record_and_reply(
                        dl_res["answer"],
                        {
                            "mode": "study · deadlines",
                            "deadlines": deadlines_found,
                            "citations": dl_res.get("citations", []),
                            "pending_action": {"type": "study_deadlines_batch", "count": len(deadlines_found)},
                            "requires_confirmation": True,
                            "sources": [],
                        },
                    )
                    return
                _record_and_reply(
                    dl_res["answer"],
                    {"mode": "study · deadlines", "deadlines": [], "citations": [], "sources": []},
                )
                return

            study_quiz_topic = study_mod.detect_study_quiz_start_intent(question)
            if study_quiz_topic is not None:
                qz = run_study_quiz_start(study_quiz_topic, brain_entry=brain_entry)
                _record_and_reply(
                    str(qz.get("answer") or ""),
                    {
                        "mode": "study · quiz",
                        "quiz_active": bool(qz.get("quiz_active")),
                        "citations": qz.get("citations", []),
                        "sources": [],
                    },
                )
                return

            study_qa_q = study_mod.detect_study_qa_intent(question)
            if study_qa_q is not None:
                qa_res = run_study_qa(study_qa_q, brain_entry=brain_entry)
                _record_and_reply(
                    str(qa_res.get("answer") or ""),
                    {
                        "mode": "study · qa",
                        "grounded": bool(qa_res.get("grounded")),
                        "citations": qa_res.get("citations", []),
                        "sources": [],
                    },
                )
                return

            # YouTube Shorts & Reels Creator Studio (100% free tools + Tier 3 upload confirmation)
            creator_intent = creator_mod.detect_creator_intent(question)
            if creator_intent is not None:
                c_kind, c_args = creator_intent
                if c_kind == "ideas":
                    res_i = CREATOR_STUDIO.brainstorm_ideas(
                        c_args["topic"],
                        count=5,
                        brain_entry=brain_entry,
                        structured_json_caller=call_brain_structured_json,
                        save_ideas=True,
                    )
                    ideas_list = res_i.get("ideas") or []
                    spoken_bits = "; ".join(
                        f"{idx}. {it['title']} — hook: {it['hook']}"
                        for idx, it in enumerate(ideas_list[:5], start=1)
                    )
                    reply_i = (
                        f"I brainstormed and saved {len(ideas_list)} Short ideas on {c_args['topic']} in Creator Studio, sir: "
                        f"{spoken_bits}. Open the Studio panel or say 'write a reel script about ...' to script one."
                    )
                    _record_and_reply(reply_i, {"mode": "creator · ideas", "creator": res_i, "sources": []})
                    return

                if c_kind == "animated_reel":
                    st_style = str(c_args.get("style") or "pixar_comedy")
                    style_lbl = creator_mod.animation_studio.STYLE_LABELS.get(st_style, st_style)
                    dur_s = 50 if st_style == "roblox_litrpg" else 32
                    res_s = CREATOR_STUDIO.generate_script(
                        c_args["topic"],
                        duration_seconds=dur_s,
                        brain_entry=brain_entry,
                        structured_json_caller=call_brain_structured_json,
                        style=st_style,
                    )
                    proj = res_s["project"]
                    if c_args.get("auto_render"):
                        res_r = CREATOR_STUDIO.render_short(int(proj["id"]))
                        if res_r.get("ok"):
                            voices_note = ", ".join(res_r.get("voices") or [])
                            reply_ar = (
                                f'Created and rendered {style_lbl} Reel #{proj["id"]} titled "{proj["title"]}" '
                                f'({res_r.get("duration_sec")}s, {res_r.get("size_mb")} MB) with animated characters, '
                                f'lip-sync, SFX, and viral captions at {Path(res_r["output_video_path"]).name}, sir.'
                                + (f" Cast voices: {voices_note}." if voices_note else "")
                                + f' Say "upload reel {proj["id"]} to YouTube" or "make part 2 of reel {proj["id"]}" next.'
                            )
                            _record_and_reply(reply_ar, {"mode": "creator · render", "creator": res_r, "sources": []})
                            return
                    reply_as = (
                        f'Scripted {style_lbl} Reel #{proj["id"]} titled "{proj["title"]}" with '
                        f'{len(proj.get("scenes") or [])} character shots and a Kling/Gemini AI Cinema manifest ready, sir. '
                        f'Say "render reel {proj["id"]}" to build the animated 9:16 MP4.'
                    )
                    _record_and_reply(reply_as, {"mode": "creator · script", "creator": res_s, "sources": []})
                    return

                if c_kind == "part_two":
                    parent_id = int(c_args["project_id"])
                    try:
                        res_p2 = CREATOR_STUDIO.generate_part_two(
                            parent_id,
                            brain_entry=brain_entry,
                            structured_json_caller=call_brain_structured_json,
                        )
                    except Exception as exc:
                        _record_and_reply(f"Could not create Part 2 from Reel #{parent_id}, sir: {exc}", {"mode": "creator · script", "sources": []})
                        return
                    proj2 = res_p2["project"]
                    if c_args.get("auto_render"):
                        res_r2 = CREATOR_STUDIO.render_short(int(proj2["id"]))
                        if res_r2.get("ok"):
                            reply_p2 = (
                                f'Created and rendered Part {proj2.get("part_number", 2)} (Reel #{proj2["id"]}: "{proj2["title"]}", '
                                f'{res_r2.get("duration_sec")}s) continuing Reel #{parent_id} at {Path(res_r2["output_video_path"]).name}, sir.'
                            )
                            _record_and_reply(reply_p2, {"mode": "creator · render", "creator": res_r2, "sources": []})
                            return
                    reply_p2s = (
                        f'Scripted Part {proj2.get("part_number", 2)} as Reel #{proj2["id"]} ("{proj2["title"]}") continuing Reel #{parent_id}, sir. '
                        f'Say "render reel {proj2["id"]}" to render it.'
                    )
                    _record_and_reply(reply_p2s, {"mode": "creator · script", "creator": res_p2, "sources": []})
                    return

                if c_kind == "cast_list":
                    chars = CREATOR_STUDIO.cast_bible.list_characters()
                    names_str = ", ".join(f'{c["name"]} ({c["style"]})' for c in chars[:10])
                    _record_and_reply(
                        f"Your recurring animation cast has {len(chars)} characters ready, sir: {names_str}. "
                        'Say "add a character named <Name> for Pixar comedy as <role>" to add more.',
                        {"mode": "creator · cast", "characters": chars, "sources": []},
                    )
                    return

                if c_kind == "cast_add":
                    saved_c = CREATOR_STUDIO.cast_bible.upsert_character(
                        {
                            "name": c_args["name"],
                            "style": c_args.get("style") or "pixar_comedy",
                            "role": c_args.get("description") or "Recurring Character",
                            "archetype": c_args.get("description") or "",
                        }
                    )
                    _record_and_reply(
                        f'Added recurring character "{saved_c["name"]}" to your {creator_mod.animation_studio.STYLE_LABELS.get(saved_c["style"], saved_c["style"])} cast bible, sir.',
                        {"mode": "creator · cast", "character": saved_c, "sources": []},
                    )
                    return

                if c_kind == "script":
                    res_s = CREATOR_STUDIO.generate_script(
                        c_args["topic"],
                        duration_seconds=40,
                        brain_entry=brain_entry,
                        structured_json_caller=call_brain_structured_json,
                    )
                    proj = res_s["project"]
                    reply_s = (
                        f'Scripted Reel #{proj["id"]} titled "{proj["title"]}" with {len(proj.get("scenes") or [])} timed scenes '
                        f'and subtitles ready, sir. Opening hook: "{proj["hook"]}" '
                        f'Say "render reel {proj["id"]}" to build the 9:16 vertical MP4.'
                    )
                    _record_and_reply(reply_s, {"mode": "creator · script", "creator": res_s, "sources": []})
                    return

                if c_kind == "render":
                    pid = int(c_args["project_id"])
                    res_r = CREATOR_STUDIO.render_short(pid)
                    if not res_r.get("ok"):
                        _record_and_reply(
                            f"I could not render Reel #{pid}, sir: {res_r.get('error', 'render failed')}",
                            {"mode": "creator · render", "creator": res_r, "sources": []},
                        )
                        return
                    reply_r = (
                        f"Rendered Reel #{pid} into a {res_r.get('duration_sec')}s 1080x1920 vertical Short "
                        f"({res_r.get('size_mb')} MB) with burned-in captions at {Path(res_r['output_video_path']).name}, sir. "
                        f'Say "upload reel {pid} to YouTube" when you want to stage it as a private draft.'
                    )
                    _record_and_reply(reply_r, {"mode": "creator · render", "creator": res_r, "sources": []})
                    return

                if c_kind == "clip":
                    fname = str(c_args["filename"])
                    proj = CREATOR_STUDIO.create_project(
                        f"Short from {Path(fname).stem}",
                        topic=Path(fname).stem,
                        status="scripted",
                        source_video_path=fname,
                    )
                    res_r = CREATOR_STUDIO.render_short(int(proj["id"]), source_video=fname)
                    if not res_r.get("ok"):
                        _record_and_reply(
                            f"I could not clip {fname} into a Short, sir: {res_r.get('error', 'render failed')}",
                            {"mode": "creator · render", "creator": res_r, "sources": []},
                        )
                        return
                    reply_c = (
                        f"Clipped {fname} into 9:16 Reel #{proj['id']} ({res_r.get('duration_sec')}s, {res_r.get('size_mb')} MB) "
                        f'in creator_studio/renders, sir. Say "upload reel {proj["id"]} to YouTube" to stage it as a draft.'
                    )
                    _record_and_reply(reply_c, {"mode": "creator · render", "creator": res_r, "sources": []})
                    return

                if c_kind == "pipeline":
                    projs = CREATOR_STUDIO.list_projects(limit=12)
                    if not projs:
                        reply_p = (
                            "Your Creator Studio pipeline is empty right now, sir. "
                            'Say "write a reel script about ..." or open the STUDIO panel in the top right to start.'
                        )
                    else:
                        summary_items = ", ".join(
                            f'#{p["id"]} "{p["title"]}" ({p["status"]})' for p in projs[:6]
                        )
                        reply_p = f"You have {len(projs)} project(s) in Creator Studio, sir: {summary_items}."
                    _record_and_reply(reply_p, {"mode": "creator · pipeline", "projects": projs, "sources": []})
                    return

                if c_kind == "analytics":
                    an = CREATOR_STUDIO.fetch_youtube_analytics()
                    if not an.get("ok"):
                        _record_and_reply(
                            str(an.get("error") or "YouTube analytics unavailable right now, sir."),
                            {"mode": "creator · analytics", "analytics": an, "sources": []},
                        )
                        return
                    ch = an["channel"]
                    vids = an.get("recent_videos") or []
                    top_txt = ""
                    if vids:
                        top_v = max(vids, key=lambda v: v.get("views", 0))
                        top_txt = f' Your recent top performer is "{top_v["title"]}" with {top_v["views"]} views and {top_v["likes"]} likes.'
                    reply_a = (
                        f'Your YouTube channel "{ch["title"]}" currently has {ch["subscribers"]} subscribers, '
                        f'{ch["total_views"]} total views, and {ch["video_count"]} videos, sir.{top_txt}'
                    )
                    sources_a = [
                        {"title": v["title"], "url": v["url"], "source": "YouTube", "date": v.get("published_at", "")}
                        for v in vids[:5]
                    ]
                    _record_and_reply(reply_a, {"mode": "creator · analytics", "analytics": an, "sources": sources_a})
                    return

                if c_kind == "upload":
                    pid = int(c_args["project_id"])
                    priv = str(c_args.get("privacy_status") or "private")
                    proj = CREATOR_STUDIO.get_project(pid)
                    if proj is None:
                        _record_and_reply(
                            f"I could not find Reel #{pid} in Creator Studio, sir.",
                            {"mode": "creator · upload", "sources": []},
                        )
                        return
                    if not proj.get("output_video_path") or not Path(str(proj["output_video_path"])).is_file():
                        _record_and_reply(
                            f'Reel #{pid} ("{proj["title"]}") has not been rendered to MP4 yet, sir. Say "render reel {pid}" first.',
                            {"mode": "creator · upload", "sources": []},
                        )
                        return
                    pending_yt = {
                        "type": "youtube_upload",
                        "project_id": pid,
                        "title": proj["title"],
                        "privacy_status": priv,
                        "video_path": proj["output_video_path"],
                    }
                    draft_yt_reply = (
                        f'Ready to upload Reel #{pid} ("{proj["title"]}") to YouTube as {priv}. '
                        'Please check the raw parameters and say "confirm" to upload, or "cancel" to abort, sir.'
                    )
                    _stage_or_execute(
                        pending_yt,
                        draft_yt_reply,
                        {
                            "type": "youtube_upload",
                            "project_id": pid,
                            "title": proj["title"],
                            "privacy_status": priv,
                        },
                        execute_now=False,  # Always stage Tier 3 YouTube uploads for explicit confirmation
                    )
                    return

            # Direct voice/chat "remember that ..." -> writes note + Layer 2 memory_facts + undo_ledger
            rem_that_match = re.match(
                r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you)?[\s,:]*remember\s+that\s+(.+)$",
                question,
                re.IGNORECASE,
            )
            if rem_that_match:
                try:
                    cap_res = create_note(text=rem_that_match.group(1).strip(), folder="captures")
                    _record_and_reply(
                        str(cap_res.get("confirmation") or "Remembered and filed safely, sir."),
                        {
                            "mode": "memory",
                            "memory_fact_id": cap_res.get("memory_fact_id"),
                            "undo_id": cap_res.get("undo_id"),
                            "policy_tier": policy_mod.TIER_2_ACT_WITH_UNDO,
                            "sources": [],
                        },
                    )
                    return
                except Exception:
                    pass

        # Confirmation-gated action intents — checked BEFORE note search and BEFORE ddgs web search.
        # Pass 1: run ALL deterministic regex detectors first (zero LLM latency, prevents e.g.
        # "WhatsApp Rahul meeting moved to 5 PM" from falling into calendar's LLM fallback).
        # Pass 2: run LLM JSON fallbacks only if no deterministic regex matched.
        if not is_furious_only_message(question):
            action_question, inline_confirm = strip_trailing_inline_confirm(question)

            email_intent = extract_email_intent_regex(action_question)
            del_rem_intent = None if email_intent else extract_delete_reminder_intent_regex(action_question)
            rem_intent = None if (email_intent or del_rem_intent) else extract_reminder_intent_regex(action_question)
            cal_intent = None if (email_intent or del_rem_intent or rem_intent) else extract_calendar_intent_regex(action_question)
            wa_call_intent = (
                None
                if (email_intent or del_rem_intent or rem_intent or cal_intent)
                else extract_whatsapp_call_intent_regex(action_question)
            )
            wa_intent = (
                None
                if (email_intent or del_rem_intent or rem_intent or cal_intent or wa_call_intent)
                else extract_whatsapp_intent_regex(action_question)
            )

            # Pass 1.5: Inbox search, cached follow-up reads, 24h email triage, and WhatsApp briefing —
            # checked AFTER Pass 1 compose/call regexes (so send_email / WhatsApp send/call are never
            # hijacked) and BEFORE LLM compose fallbacks, web search, and freshness queries.
            if not (email_intent or del_rem_intent or rem_intent or cal_intent or wa_call_intent or wa_intent):
                with STATE.lock:
                    cached_emails = list(STATE["recent_emails"])

                # 1. Cached follow-up read when STATE["recent_emails"] is non-empty,
                #    OR live-search fallback when user explicitly asks to read a named email/mail after a restart.
                email_read_selector = detect_email_read_followup_intent(question)
                if email_read_selector is not None:
                    if cached_emails:
                        POLICY.mark_session_tainted("apple_mail_body", f"read cached email ({email_read_selector})")
                        reply_text = read_cached_email_response(
                            email_read_selector,
                            cached_emails,
                            brain_entry,
                            question,
                        )
                        _record_and_reply(reply_text, {"mode": "mail · briefing", "sources": []})
                        return
                    # Empty-cache fallback ONLY for an explicit named email/mail (never bare "read it" or non-email "message")
                    if (
                        email_read_selector != "__last__"
                        and email_read_selector.lower() not in _ORDINAL_SELECTORS
                        and re.search(r"\b(?:e-?mails?|mails?)\b", question, re.IGNORECASE)
                    ):
                        live_sr = search_emails(email_read_selector, max_scan=250, max_matches=5)
                        if live_sr.get("ok") and live_sr.get("emails"):
                            live_hits = list(live_sr["emails"])
                            with STATE.lock:
                                STATE["recent_emails"] = live_hits
                            POLICY.mark_session_tainted("apple_mail_body", f"read live email ({email_read_selector})")
                            reply_text = read_cached_email_response(
                                email_read_selector,
                                live_hits,
                                brain_entry,
                                question,
                            )
                            _record_and_reply(reply_text, {"mode": "mail · briefing", "sources": []})
                            return

                # 2. Targeted Apple Mail sender/topic search ("check my email if I received any email from Code Astra")
                email_search_term = detect_email_search_intent(question)
                if email_search_term is not None:
                    search_res = search_emails(email_search_term, max_scan=250, max_matches=5)
                    if not search_res["ok"]:
                        _record_and_reply(
                            f"I couldn't search your Apple Mail inbox right now, sir: {search_res['error']}",
                            {"mode": "mail · search", "sources": [], "search_term": email_search_term},
                        )
                        return
                    found_emails = search_res["emails"]
                    if not found_emails:
                        _record_and_reply(
                            f"I checked your recent inbox and found no emails from {email_search_term}, sir.",
                            {
                                "mode": "mail · search",
                                "sources": [],
                                "email_count": 0,
                                "search_term": email_search_term,
                            },
                        )
                        return
                    with STATE.lock:
                        STATE["recent_emails"] = list(found_emails)
                    POLICY.mark_session_tainted("apple_mail_search", f'search "{email_search_term}" ({len(found_emails)} email(s))')
                    search_answer = synthesize_email_search(
                        found_emails,
                        email_search_term,
                        brain_entry,
                        question,
                    )
                    _record_and_reply(
                        search_answer,
                        {
                            "mode": "mail · search",
                            "sources": [],
                            "email_count": len(found_emails),
                            "search_term": email_search_term,
                            "mail_source": search_res.get("source", "applescript"),
                        },
                    )
                    return

                # 3. 24-hour (or custom window) priority email briefing
                email_briefing_hours = detect_email_briefing_intent(question)
                if email_briefing_hours is not None:
                    mail_res = fetch_recent_emails(hours=email_briefing_hours, max_scan=50)
                    if not mail_res["ok"]:
                        _record_and_reply(
                            f"I couldn't read your Apple Mail inbox right now, sir: {mail_res['error']}",
                            {"mode": "mail · briefing", "sources": []},
                        )
                        return
                    if mail_res["inbox_empty"]:
                        with STATE.lock:
                            STATE["recent_emails"] = []
                        _record_and_reply(
                            "I checked Apple Mail, sir, but no emails were found in your Apple Mail inbox. "
                            "Please make sure your email account is signed into the macOS Mail app and synced.",
                            {"mode": "mail · briefing", "sources": [], "email_count": 0, "important_count": 0},
                        )
                        return
                    fetched_emails = mail_res["emails"]
                    if not fetched_emails:
                        with STATE.lock:
                            STATE["recent_emails"] = []
                        _record_and_reply(
                            f"You haven't received any new emails in Apple Mail over the past {email_briefing_hours} hours, sir.",
                            {"mode": "mail · briefing", "sources": [], "email_count": 0, "important_count": 0},
                        )
                        return
                    POLICY.mark_session_tainted("apple_mail", f"{len(fetched_emails)} inbox email(s)")
                    briefing_answer, imp_list, _routine_list = synthesize_email_briefing(
                        fetched_emails,
                        email_briefing_hours,
                        brain_entry,
                        question,
                    )
                    _record_and_reply(
                        briefing_answer,
                        {
                            "mode": "mail · briefing",
                            "sources": [],
                            "email_count": len(fetched_emails),
                            "important_count": len(imp_list),
                            "mail_source": mail_res.get("source", "applescript"),
                        },
                    )
                    return

                if detect_whatsapp_briefing_intent(question):
                    wa_res = fetch_whatsapp_sidebar_briefing()
                    if not wa_res["ok"]:
                        _record_and_reply(
                            f"I couldn't read your WhatsApp chats right now, sir: {wa_res['error']}",
                            {"mode": "whatsapp · briefing", "sources": []},
                        )
                        return
                    wa_chats = wa_res["chats"]
                    if not wa_chats:
                        with STATE.lock:
                            STATE["recent_whatsapp_chats"] = []
                        _record_and_reply(
                            "I opened WhatsApp Desktop, sir, but didn't detect any visible chat rows in the sidebar. "
                            "Make sure WhatsApp is unlocked and displaying your chat list.",
                            {"mode": "whatsapp · briefing", "sources": [], "chat_count": 0},
                        )
                        return
                    POLICY.mark_session_tainted("whatsapp_sidebar", f"{len(wa_chats)} WhatsApp sidebar chat(s)")
                    wa_answer, direct_list, group_list = synthesize_whatsapp_briefing(
                        wa_chats,
                        brain_entry,
                        question,
                    )
                    _record_and_reply(
                        wa_answer,
                        {
                            "mode": "whatsapp · briefing",
                            "sources": [],
                            "chat_count": len(wa_chats),
                            "direct_count": len(direct_list),
                            "group_count": len(group_list),
                        },
                    )
                    return

            if not (email_intent or del_rem_intent or rem_intent or cal_intent or wa_call_intent or wa_intent):
                email_intent = extract_email_intent_llm(action_question, brain_entry)
                if not email_intent:
                    wa_intent = extract_whatsapp_intent_llm(action_question, brain_entry, load_contacts())
                if not (email_intent or wa_intent):
                    rem_intent = detect_reminder_intent(action_question, brain_entry)
                if not (email_intent or wa_intent or rem_intent):
                    cal_intent = detect_calendar_intent(action_question, brain_entry)

            # 0. Delete / cancel existing Apple Reminders
            if del_rem_intent is not None:
                try:
                    active_reminders = fetch_incomplete_reminders()
                except ReminderAccessError as exc:
                    stderr_msg = str(exc).strip()
                    with STATE.lock:
                        PENDING_DISAMBIGUATION = None
                    _record_and_reply(
                        f"I could not read your Apple Reminders, sir: {stderr_msg}",
                        {
                            "error": f"Failed to read Apple Reminders: {stderr_msg}",
                            "stderr": stderr_msg,
                        },
                        status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                    return

                matches = match_incomplete_reminders(del_rem_intent, active_reminders)
                if len(matches) == 0:
                    with STATE.lock:
                        PENDING_DISAMBIGUATION = None
                    _record_and_reply(
                        f'I\'m afraid I found no active reminder matching "{del_rem_intent}" in Apple Reminders, sir.'
                    )
                    return

                if len(matches) >= 2:
                    candidates = [
                        {
                            "id": str(r.get("id") or ""),
                            "name": str(r.get("name") or ""),
                            "dueDate": r.get("dueDate"),
                            "due_display": format_iso_due_display(r.get("dueDate")),
                        }
                        for r in matches[:5]
                    ]
                    labels = [_format_reminder_option(c) for c in candidates]
                    names_text = _format_name_list(labels)
                    count_label = (
                        f"{len(matches)} active reminders"
                        if len(matches) <= 5
                        else f"{len(matches)} active reminders (showing the first 5)"
                    )
                    with STATE.lock:
                        PENDING_ACTION = None
                        PENDING_ACTION_META = None
                        PENDING_DISAMBIGUATION = {
                            "type": "delete_reminder",
                            "query": del_rem_intent,
                            "options": candidates,
                        }
                    _record_and_reply(
                        f'I found {count_label} matching "{del_rem_intent}": {names_text}. Which one would you like to delete, sir?',
                        {"disambiguation_options": labels},
                    )
                    return

                _commit_delete_reminder_draft(matches[0], execute_now=inline_confirm)
                return

            # 1. Email drafts (macOS Mail via osascript, never auto-sent)
            if email_intent is not None:
                recipient_raw, subject, body_text = email_intent
                email_verbatim = is_verbatim_email_request(action_question)
                matches = resolve_email_matches(recipient_raw)
                if len(matches) == 0:
                    missing_name = recipient_raw.strip() or "that contact"
                    with STATE.lock:
                        PENDING_DISAMBIGUATION = None
                    _record_and_reply(
                        f"I'm afraid I don't have an email address for {missing_name} in your contacts.json, sir. "
                        "Provide their email address directly or sync your contacts and I will gladly draft it."
                    )
                    return
                if len(matches) >= 2:
                    candidates = matches[:5]
                    names_text = _format_name_list([c["name"] for c in candidates])
                    count_label = f"{len(matches)} contacts" if len(matches) <= 5 else f"{len(matches)} contacts (showing the first 5)"
                    with STATE.lock:
                        PENDING_ACTION = None
                        PENDING_ACTION_META = None
                        PENDING_DISAMBIGUATION = {
                            "type": "email",
                            "query": recipient_raw,
                            "subject": subject,
                            "body": body_text,
                            "verbatim": email_verbatim,
                            "options": candidates,
                        }
                    _record_and_reply(
                        f'I found {count_label} with email addresses matching "{recipient_raw}": {names_text}. Which one did you mean, sir?',
                        {"disambiguation_options": [c["name"] for c in candidates]},
                    )
                    return
                _commit_email_draft(
                    matches[0],
                    subject,
                    body_text,
                    execute_now=inline_confirm,
                    verbatim=email_verbatim,
                )
                return

            # 2. Apple Reminders
            if rem_intent is not None:
                rem_title, due_dt, due_display = rem_intent
                due_iso = due_dt.isoformat() if due_dt is not None else None
                pending = {
                    "type": "reminder",
                    "title": rem_title,
                    "due_iso": due_iso,
                    "due_display": due_display,
                }
                when_part = f" for {due_display}" if due_display else ""
                reply = (
                    f'I have prepared an Apple Reminder: "{rem_title}"{when_part}. '
                    'Say "confirm" to add it to Reminders, or "cancel" to discard it, sir.'
                )
                _stage_or_execute(pending, reply, pending, execute_now=inline_confirm)
                return

            # 3. Apple Calendar events
            if cal_intent is not None:
                cal_title, start_dt, end_dt, when_display, duration = cal_intent
                if start_dt is None or end_dt is None:
                    with STATE.lock:
                        PENDING_DISAMBIGUATION = None
                    _record_and_reply(
                        f'I would be glad to schedule "{cal_title}", sir — what date and time should I put on your calendar?'
                    )
                    return
                pending = {
                    "type": "calendar",
                    "title": cal_title,
                    "start_iso": start_dt.isoformat(),
                    "end_iso": end_dt.isoformat(),
                    "when_display": when_display,
                    "duration_minutes": duration,
                }
                reply = (
                    f'I have prepared a Calendar event: "{cal_title}" on {when_display} ({duration} minutes). '
                    'Say "confirm" to add it to Apple Calendar, or "cancel" to discard it, sir.'
                )
                _stage_or_execute(pending, reply, pending, execute_now=inline_confirm)
                return

            # 4. WhatsApp voice calls (checked before WhatsApp messages so "whatsapp call <recipient>" routes here)
            if wa_call_intent is not None:
                recipient_raw = wa_call_intent
                matches = resolve_contact_matches(recipient_raw)

                if len(matches) == 0:
                    missing_name = recipient_raw.strip() or "that contact"
                    with STATE.lock:
                        PENDING_DISAMBIGUATION = None
                    _record_and_reply(
                        f"I'm afraid I could not find {missing_name} in your contacts.json, sir. "
                        "Run sync_contacts.py or add them to contacts.json and I will gladly place the call."
                    )
                    return

                if len(matches) >= 2:
                    candidates = matches[:5]
                    names_text = _format_name_list([c["name"] for c in candidates])
                    count_label = f"{len(matches)} contacts" if len(matches) <= 5 else f"{len(matches)} contacts (showing the first 5)"
                    with STATE.lock:
                        PENDING_ACTION = None
                        PENDING_ACTION_META = None
                        PENDING_DISAMBIGUATION = {
                            "type": "whatsapp_call",
                            "query": recipient_raw,
                            "options": candidates,
                        }
                    _record_and_reply(
                        f'I found {count_label} matching "{recipient_raw}": {names_text}. Which one would you like to call, sir?',
                        {"disambiguation_options": [c["name"] for c in candidates]},
                    )
                    return

                _execute_whatsapp_call_now(matches[0])
                return

            # 5. WhatsApp messages (rephrased naturally via local Ollama unless verbatim/exact requested)
            if wa_intent is not None:
                recipient_raw, msg_text = wa_intent
                wa_verbatim = is_verbatim_whatsapp_request(action_question)
                if wa_verbatim:
                    stripped_mod = _TRAILING_VERBATIM_MOD_RE.sub("", msg_text).strip()
                    if stripped_mod:
                        msg_text = stripped_mod
                matches, recipient_raw, msg_text = resolve_whatsapp_recipient_with_fallback(
                    recipient_raw,
                    msg_text,
                )

                if len(matches) == 0:
                    missing_name = recipient_raw.strip() or "that contact"
                    with STATE.lock:
                        PENDING_DISAMBIGUATION = None
                    _record_and_reply(
                        f"I'm afraid I could not find {missing_name} in your contacts.json, sir. "
                        "Run sync_contacts.py or add them to contacts.json and I will gladly draft the message."
                    )
                    return

                if len(matches) >= 2:
                    candidates = matches[:5]
                    names_text = _format_name_list([c["name"] for c in candidates])
                    count_label = f"{len(matches)} contacts" if len(matches) <= 5 else f"{len(matches)} contacts (showing the first 5)"
                    with STATE.lock:
                        PENDING_ACTION = None
                        PENDING_ACTION_META = None
                        PENDING_DISAMBIGUATION = {
                            "type": "whatsapp",
                            "query": recipient_raw,
                            "text": msg_text,
                            "verbatim": wa_verbatim,
                            "options": candidates,
                        }
                    _record_and_reply(
                        f'I found {count_label} matching "{recipient_raw}": {names_text}. Which one did you mean, sir?',
                        {"disambiguation_options": [c["name"] for c in candidates]},
                    )
                    return

                _commit_whatsapp_draft(
                    matches[0],
                    msg_text,
                    execute_now=inline_confirm,
                    verbatim=wa_verbatim,
                )
                return

        # Active Socratic study quiz follow-up grading (runs only if no action/briefing/mail command matched)
        if STUDY_WORKSPACE.active_quiz is not None and not is_furious_only_message(question):
            gr = run_study_quiz_grade(question, brain_entry=brain_entry)
            _record_and_reply(
                str(gr.get("answer") or ""),
                {
                    "mode": "study · quiz",
                    "quiz_active": bool(gr.get("quiz_active")),
                    "correct": gr.get("correct"),
                    "miss_id": gr.get("miss_id"),
                    "citations": gr.get("citations", []),
                    "sources": [],
                },
            )
            return

        math_result: tuple[str, str] | None = None
        web_results: list[dict[str, str]] = []
        web_sources: list[dict[str, str]] = []
        web_mode = ""
        private_missing = False
        selected: list[dict[str, Any]] = []
        about_notes = False
        today_human = datetime.now().strftime("%B %d, %Y")

        def _build_grounded_web_turn(results: list[dict[str, str]], label: str) -> str:
            snippet_block = _format_live_snippets_for_prompt(results, limit=5)
            return (
                f"{question}\n\n"
                f"[{label} retrieved on {today_human} — answer in 2–4 concise, voice-friendly plain-prose "
                "sentences grounded strictly in these results; NEVER invent dates or facts not present below:\n"
                f"{snippet_block}]"
            )

        if is_furious_only_message(question):
            # Trigger-only override: redo previous reply furiously, no note lookup or web search
            about_notes = False
            user_turn = question
        else:
            # Deterministic safe AST math check BEFORE live search or notes (keeps math higher priority)
            math_result = evaluate_math_question(question)
            if math_result is not None:
                about_notes = False
                expr_str, val_str = math_result
                user_turn = (
                    f"{question}\n\n"
                    f"[Exact computed math result: {expr_str} = {val_str}. "
                    f"Deliver the exact number {val_str} clearly in character.]"
                )
            else:
                def _reply_from_desktop_result(dres: dict[str, Any]) -> None:
                    global PENDING_ACTION, PENDING_ACTION_META, PENDING_DISAMBIGUATION
                    if dres.get("needs_music_default"):
                        opts = [{"id": k, "name": v} for k, v in desktop_mod.VALID_MUSIC_APPS.items()]
                        with STATE.lock:
                            PENDING_ACTION = None
                            PENDING_ACTION_META = None
                            PENDING_DISAMBIGUATION = {
                                "type": "choose_default_music_app",
                                "query": str(dres.get("query") or ""),
                                "options": opts,
                            }
                        _record_and_reply(
                            str(dres.get("answer") or ""),
                            {
                                "mode": "desktop · music",
                                "disambiguation_options": [o["name"] for o in opts],
                            },
                        )
                        return
                    if isinstance(dres.get("stage_tier3"), dict):
                        st3 = dres["stage_tier3"]
                        _stage_or_execute(st3["pending"], st3["reply"], st3["pending"], execute_now=False)
                        return
                    extra_d: dict[str, Any] = {
                        "mode": str(dres.get("mode") or "desktop · system"),
                        "sources": list(dres.get("sources") or []),
                        "policy_tier": dres.get("policy_tier", policy_mod.TIER_1_AUTOPILOT),
                    }
                    if dres.get("undo_id"):
                        extra_d["undo_id"] = dres["undo_id"]
                    if "active_timers" in dres:
                        extra_d["active_timers"] = dres["active_timers"]
                    if dres.get("default_music_app"):
                        extra_d["default_music_app"] = dres["default_music_app"]
                    if dres.get("default_browser"):
                        extra_d["default_browser"] = dres["default_browser"]
                    if dres.get("browser"):
                        extra_d["browser"] = dres["browser"]
                    if dres.get("files"):
                        extra_d["files"] = dres["files"]
                    _record_and_reply(str(dres.get("answer") or ""), extra_d)

                with STATE.lock:
                    _cached_files_snap = list(STATE.get("last_found_files") or [])

                # Compound Mac folder-create + move ("make a new folder called GOW and add that file in this")
                _mac_lazy_pre = desktop_mod.detect_mac_files_and_lazy_intent(
                    question,
                    cached_files=_cached_files_snap,
                )
                if _mac_lazy_pre is not None and _mac_lazy_pre.get("tool") == "create_folder_and_move":
                    _reply_from_desktop_result(
                        execute_desktop_tool_action(
                            "create_folder_and_move",
                            {k: v for k, v in _mac_lazy_pre.items() if k != "tool"},
                            brain_entry=brain_entry,
                            question=question,
                        )
                    )
                    return

                # Count whether the user chained 2+ distinct desktop commands in one sentence
                # (e.g. "open VS Code, play lo-fi on YouTube, set volume to 40%, and start a 25 minute timer")
                _q_low_multi = question.lower()
                _multi_signals = sum(
                    1
                    for pat in (
                        r"\b(?:open|launch)\s+(?!google\s+for\b)(?:chrome|brave|safari|arc|firefox|edge|opera|vs\s*code|vscode|discord|terminal|notes|calculator|spotify|youtube|github|gmail|notion)\b",
                        r"\bplay\s+(?!music\b)[a-z0-9]",
                        r"\b(?:volume|mute|unmute|dark\s+mode|light\s+mode|screenshot|brightness)\b",
                        r"\b(?:timer|pomodoro)\b",
                        r"\b(?:create|make)\s+(?:a\s+)?(?:new\s+)?(?:folder|directory|file)\b",
                        r"\b(?:move|add|put|place|rename|organize)\s+(?:the\s+|my\s+|that\s+)?(?:file|folder|downloads?|desktop|it\b)\b",
                        r"\b(?:left\s+half|right\s+half|maximize|minimize)\b",
                    )
                    if re.search(pat, _q_low_multi)
                )
                _looks_multistep_desktop = _multi_signals >= 2 and bool(re.search(r",|\band\b|\bthen\b", _q_low_multi))

                # 1. Deterministic single-action Everyday Desktop Pilot (fast <10ms, zero hijacking of Mail/WhatsApp/Notes/Web)
                if not _looks_multistep_desktop:
                    mac_lazy = _mac_lazy_pre
                    if mac_lazy is not None:
                        tool_nm = str(mac_lazy["tool"])
                        tool_args = {k: v for k, v in mac_lazy.items() if k != "tool"}
                        _reply_from_desktop_result(
                            execute_desktop_tool_action(
                                tool_nm,
                                tool_args,
                                brain_entry=brain_entry,
                                question=question,
                            )
                        )
                        return

                    chg_music = desktop_mod.detect_change_music_app_intent(question)
                    if chg_music is not None:
                        _reply_from_desktop_result(
                            execute_desktop_tool_action(
                                "set_default_music_app",
                                {"app": chg_music},
                                brain_entry=brain_entry,
                                question=question,
                            )
                        )
                        return

                    chg_browser = desktop_mod.detect_change_browser_intent(question)
                    if chg_browser is not None:
                        _reply_from_desktop_result(
                            execute_desktop_tool_action(
                                "set_default_browser",
                                {"browser": chg_browser},
                                brain_entry=brain_entry,
                                question=question,
                            )
                        )
                        return

                    play_intent = desktop_mod.detect_play_music_intent(question)
                    if play_intent is not None:
                        _reply_from_desktop_result(
                            execute_desktop_tool_action(
                                "play_music",
                                {"query": play_intent["query"], "app": play_intent["explicit_app"] or "default"},
                                brain_entry=brain_entry,
                                question=question,
                            )
                        )
                        return

                    media_act = desktop_mod.detect_media_control_intent(question)
                    if media_act is not None:
                        _reply_from_desktop_result(
                            execute_desktop_tool_action(
                                "media_control",
                                {"action": media_act},
                                brain_entry=brain_entry,
                                question=question,
                            )
                        )
                        return

                    browser_intent = desktop_mod.detect_browser_action_intent(question)
                    if browser_intent is not None:
                        if browser_intent["kind"] == "browser_search":
                            _reply_from_desktop_result(
                                execute_desktop_tool_action(
                                    "browser_search",
                                    {
                                        "query": browser_intent["query"],
                                        "engine": browser_intent["engine"],
                                        "browser": browser_intent.get("browser", ""),
                                        "prefer_chrome": browser_intent.get("prefer_chrome", True),
                                    },
                                    brain_entry=brain_entry,
                                    question=question,
                                )
                            )
                            return
                        _reply_from_desktop_result(
                            execute_desktop_tool_action(
                                "open_browser_tab",
                                {
                                    "url": browser_intent.get("url", ""),
                                    "browser": browser_intent.get("browser", ""),
                                },
                                brain_entry=brain_entry,
                                question=question,
                            )
                        )
                        return

                    sys_fast = desktop_mod.detect_system_fast_intent(question)
                    if sys_fast is not None:
                        tool_nm = str(sys_fast["tool"])
                        tool_args = {k: v for k, v in sys_fast.items() if k != "tool"}
                        _reply_from_desktop_result(
                            execute_desktop_tool_action(
                                tool_nm,
                                tool_args,
                                brain_entry=brain_entry,
                                question=question,
                            )
                        )
                        return

                    app_intent = desktop_mod.detect_app_intent(question)
                    if app_intent is not None:
                        _reply_from_desktop_result(
                            execute_desktop_tool_action(
                                app_intent["action"],
                                {"app": app_intent["app"]},
                                brain_entry=brain_entry,
                                question=question,
                            )
                        )
                        return

                # 2. Deterministic explicit live-search routing (never routed into ./notes/ RAG)
                live_intent = detect_explicit_live_search_intent(question)
                if live_intent is not None and not _looks_multistep_desktop:
                    intent_kind, intent_arg = live_intent
                    about_notes = False

                    if intent_kind == "open_google":
                        clean_open_q = normalize_voice_search_query(
                            intent_arg,
                            mode="google_search",
                            brain_entry=brain_entry,
                        )
                        open_res = open_google_in_browser(clean_open_q)
                        web_mode = "web · google"
                        web_sources = [
                            {
                                "title": f'Google Search: "{open_res["query"]}"',
                                "url": open_res["url"],
                                "source": "Google",
                                "date": today_human,
                            }
                        ]
                        if open_res["ok"]:
                            reply = f'Opening Google Search for "{open_res["query"]}" in your browser now, sir.'
                        else:
                            reply = (
                                f'I attempted to open Google Search for "{open_res["query"]}", sir, '
                                f'but the browser reported an error: {open_res["error"]}'
                            )
                        _record_and_reply(reply, {"mode": web_mode, "sources": web_sources})
                        return

                    if intent_kind == "weather":
                        web_mode = "web · weather"
                        clean_city = normalize_voice_search_query(
                            intent_arg,
                            mode="weather",
                            brain_entry=brain_entry,
                        )
                        weather = fetch_live_weather(clean_city)
                        if weather is not None:
                            web_sources = _format_web_sources(weather.get("sources") or [])
                            if not has_furious_trigger(question):
                                _record_and_reply(
                                    weather["spoken_summary"],
                                    {"mode": web_mode, "sources": web_sources},
                                )
                                return
                            web_results = [
                                {
                                    "title": f"Live Weather — {weather['city']}",
                                    "snippet": weather["spoken_summary"],
                                    "url": "https://open-meteo.com/",
                                    "source": "Open-Meteo",
                                    "date": today_human,
                                }
                            ]
                            user_turn = _build_grounded_web_turn(web_results, "Live Open-Meteo weather telemetry")
                        else:
                            # Fallback to Google/DDGS web search if Open-Meteo fails
                            web_results = fetch_google_search(f"weather in {clean_city}", max_results=5, timeout=8)
                            web_sources = _format_web_sources(web_results)
                            if not web_results:
                                _record_and_reply(
                                    f"I'm afraid I couldn't retrieve live weather data for {clean_city} right now, sir. "
                                    "Please check your internet connection and try again shortly.",
                                    {"mode": web_mode, "sources": []},
                                )
                                return
                            user_turn = _build_grounded_web_turn(web_results, "Live weather search results")

                    elif intent_kind == "news":
                        web_mode = "web · news"
                        clean_news_q = normalize_voice_search_query(
                            intent_arg,
                            mode="news",
                            brain_entry=brain_entry,
                        )
                        web_results = fetch_google_news(clean_news_q, max_results=5, timeout=8)
                        web_sources = _format_web_sources(web_results)
                        if not web_results:
                            _record_and_reply(
                                f'I checked live news for "{clean_news_q}", sir, '
                                "but couldn't retrieve any current headlines right now.",
                                {"mode": web_mode, "sources": []},
                            )
                            return
                        user_turn = _build_grounded_web_turn(web_results, "Live Google News results")

                    else:  # "google_search"
                        web_mode = "web · google"
                        clean_search_q = normalize_voice_search_query(
                            intent_arg,
                            mode="google_search",
                            brain_entry=brain_entry,
                        )
                        web_results = fetch_google_search(clean_search_q, max_results=5, timeout=8)
                        web_sources = _format_web_sources(web_results)
                        if not web_results:
                            _record_and_reply(
                                f'I searched the web for "{clean_search_q}", sir, '
                                "but couldn't retrieve any live results right now.",
                                {"mode": web_mode, "sources": []},
                            )
                            return
                        user_turn = _build_grounded_web_turn(web_results, "Live Google search results")

                else:
                    # 3. Universal LLM Tool-Calling Agent (gives Gemini / Claude / ChatGPT / Groq / Ollama
                    #    policy-enforced computer access for multi-step or free-form desktop requests!)
                    _has_local_mac_hint = bool(
                        re.search(
                            r"\b(?:folder|directory|desktop|downloads?|documents?|finder|file|files|pdf|pdfs|"
                            r"apple\s+note|window|brightness|clipboard|wi-?fi|my\s+mac|"
                            r"(?:my|this|current)\s+(?:laptop|computer|screen|battery|cpu|ram|memory|storage|disk|ip|volume|apps?|timers?|music)|"
                            r"on\s+my\s+screen)\b",
                            question,
                            re.IGNORECASE,
                        )
                    )
                    _is_conversational_explanatory = bool(
                        re.match(
                            r"^(?:why\b|how\s+(?:do|does|did|can|could|would|should|is|are|was|were|to)\b|"
                            r"what(?:'s|\s+is|\s+are|\s+was|\s+were|\s+do|\s+does|\s+did|\s+makes?|\s+happens?|\s+about|\s+else|\s+if)\b|"
                            r"who\b|when\s+(?:was|did|is|are|were)\b|where\s+(?:is|are|was|were|do|does|did)\b|"
                            r"explain\b|elaborate\b|define\b|compare\b|"
                            r"tell\s+me\s+(?:more|about|why|how|what)\b|"
                            r"give\s+me\s+(?:an?\s+example|more|ideas|tips|a\s+breakdown|a\s+summary)\b|"
                            r"(?:can|could)\s+you\s+(?:explain|elaborate|give\s+me\s+an?\s+example|tell\s+me\s+(?:more|about|why|how))\b|"
                            r"(?:so|and)\s+(?:why|how|what|basically)\b)",
                            question.strip(),
                            re.IGNORECASE,
                        )
                    )
                    _should_try_llm_tools = (
                        _looks_multistep_desktop
                        or (
                            bool(desktop_mod.COMPUTER_ACTION_HINT_RE.search(question))
                            and (_has_local_mac_hint or not _is_conversational_explanatory)
                            and not PRIVATE_PERSONAL_RE.search(question)
                            and not META_IDENTITY_RE.search(question)
                            and not matches_note_title_or_topic(notes, question)
                            and (_has_local_mac_hint or not is_freshness_web_query(question))
                            and not OPINION_BANTER_RE.search(question)
                        )
                    )
                    if _should_try_llm_tools:
                        with STATE.lock:
                            _llm_cached_files = list(STATE.get("last_found_files") or [])
                        planned_actions = plan_computer_actions_with_llm(question, brain_entry, cached_files=_llm_cached_files)
                        if planned_actions:
                            step_answers: list[str] = []
                            combined_sources: list[dict[str, str]] = []
                            last_mode = "desktop · agent"
                            staged_t3: dict[str, Any] | None = None
                            needs_music_pick: dict[str, Any] | None = None
                            for act in planned_actions:
                                res_step = execute_desktop_tool_action(
                                    act["tool"],
                                    act["args"],
                                    brain_entry=brain_entry,
                                    question=question,
                                )
                                if res_step.get("needs_music_default"):
                                    needs_music_pick = res_step
                                    break
                                if isinstance(res_step.get("stage_tier3"), dict):
                                    staged_t3 = res_step["stage_tier3"]
                                    break
                                if res_step.get("answer"):
                                    step_answers.append(str(res_step["answer"]).strip())
                                combined_sources.extend(list(res_step.get("sources") or []))
                                if res_step.get("mode"):
                                    last_mode = str(res_step["mode"])
                            if needs_music_pick is not None:
                                prefix = (" ".join(step_answers) + " ") if step_answers else ""
                                needs_music_pick["answer"] = prefix + str(needs_music_pick.get("answer") or "")
                                _reply_from_desktop_result(needs_music_pick)
                                return
                            if staged_t3 is not None:
                                prefix = (" ".join(step_answers) + " ") if step_answers else ""
                                _stage_or_execute(
                                    staged_t3["pending"],
                                    prefix + staged_t3["reply"],
                                    staged_t3["pending"],
                                    execute_now=False,
                                )
                                return
                            if step_answers:
                                _record_and_reply(
                                    " ".join(step_answers),
                                    {
                                        "mode": "desktop · agent" if len(planned_actions) > 1 else last_mode,
                                        "sources": combined_sources[:5],
                                        "actions_executed": [a["tool"] for a in planned_actions],
                                        "active_timers": desktop_mod.DEFAULT_TIMERS.list_active(),
                                    },
                                )
                                return

                    if ACTION_REQUEST_RE.search(question):
                        about_notes = False
                        user_turn = (
                            f"{question}\n\n"
                            "[Receipt check: NO external action was executed and you have NO tools to perform it. "
                            "Do NOT say 'Done' or 'Sent'. Politely tell the user you cannot perform external actions.]"
                        )
                    elif (
                        is_freshness_web_query(question)
                        and not PRIVATE_PERSONAL_RE.search(question)
                        and not matches_note_title_or_topic(notes, question)
                    ):
                        # Real-time freshness query not matching any note title/topic in ./notes/ -> live Google search
                        about_notes = False
                        web_mode = "web · google"
                        clean_fresh_q = normalize_voice_search_query(
                            question,
                            mode="google_search",
                            brain_entry=brain_entry,
                        )
                        web_results = fetch_google_search(clean_fresh_q, max_results=5, timeout=8)
                        web_sources = _format_web_sources(web_results)
                        if web_results:
                            user_turn = _build_grounded_web_turn(web_results, "Live Google search results")
                        else:
                            user_turn = question
                    else:
                        about_notes, selected = classify_and_select_notes(
                            notes,
                            question,
                            last_user_question=last_user,
                            last_about_notes=last_about,
                            k=TOP_K_NOTES,
                        )
                        if selected:
                            user_turn = question
                        elif PRIVATE_PERSONAL_RE.search(question):
                            private_missing = True
                            about_notes = True
                            user_turn = (
                                f"{question}\n\n"
                                "[Archive check: 0 matching notes found for this private detail. "
                                "State plainly and briefly with dignity that the notes do not cover this; invent nothing.]"
                            )
                        else:
                            # Not matched by ./notes/ -> freshness queries or general keyless web search fallback (nodes: [])
                            about_notes = False
                            should_search_web = False
                            if is_freshness_web_query(question):
                                clean_fresh_q = normalize_voice_search_query(
                                    question,
                                    mode="google_search",
                                    brain_entry=brain_entry,
                                )
                                web_results = fetch_google_search(clean_fresh_q, max_results=5, timeout=8)
                                if web_results:
                                    web_mode = "web · google"
                                    web_sources = _format_web_sources(web_results)
                            else:
                                _is_context_followup = bool(
                                    history_snapshot
                                    and re.match(
                                        r"^(?:why(?:\s+(?:is|are|does|do|did|would|so|that))?|how\s+(?:so|come|does\s+that|does\s+it|do\s+you)|"
                                        r"tell\s+me\s+more|elaborate|go\s+on|continue|and\s+then(?:\s+what)?|"
                                        r"what\s+do\s+you\s+mean|explain(?:\s+(?:that|it|this|more|further|simpler|simply|like\s+i'?m\s+\d+))?|"
                                        r"simplify(?:\s+(?:that|it|this))?|break\s+(?:that|it)\s+down|"
                                        r"give\s+me\s+(?:an?\s+example|more\s+details?|another\s+example)|"
                                        r"(?:can|could)\s+you\s+(?:explain|elaborate|simplify|give\s+me\s+an?\s+example|repeat|say\s+that\s+again))\b",
                                        question.strip(),
                                        re.IGNORECASE,
                                    )
                                )
                                should_search_web = not (
                                    META_IDENTITY_RE.search(question)
                                    or SKIP_WEB_SEARCH_RE.search(question)
                                    or _is_context_followup
                                )
                            if should_search_web:
                                clean_web_q = normalize_voice_search_query(
                                    question,
                                    mode="google_search",
                                    brain_entry=brain_entry,
                                )
                                web_results = web_search(clean_web_q, max_results=5, timeout=8)
                                if web_results:
                                    web_mode = "web · google"
                                    web_sources = _format_web_sources(web_results)
                            if web_results:
                                user_turn = _build_grounded_web_turn(web_results, "Live Google search results")
                            else:
                                user_turn = question

        if web_results and web_mode != "web · weather":
            POLICY.mark_session_tainted(
                "google_news" if web_mode == "web · news" else "web_search",
                f"{len(web_results)} external web snippet(s)",
            )

        node_indexes = [int(n["id"]) for n in selected]
        scoped_mem_facts = MEMORY_GRAPH.prefetch_scoped_facts(question, limit=6) if not is_furious_only_message(question) else []
        system_prompt = build_system_prompt(
            selected,
            model_id=model_id,
            about_notes=about_notes,
            all_notes=notes,
            math_result=math_result,
            web_results=web_results,
            private_missing=private_missing,
            web_mode=web_mode,
            scoped_facts=scoped_mem_facts,
        )
        conversation = [*history_snapshot, {"role": "user", "content": user_turn}]

        with STATE.lock:
            STATE["last_brain_fallback"] = None

        try:
            answer = call_brain(brain_entry, system_prompt, conversation)
        except BrainConfigError as exc:
            self.send_json(
                HTTPStatus.BAD_REQUEST,
                {
                    "error": str(exc),
                    "nodes": node_indexes,
                    "about_notes": about_notes,
                    "brain": brain_name,
                    "model": model_id,
                },
            )
            return
        except BrainUpstreamError as exc:
            self.send_json(
                HTTPStatus.BAD_GATEWAY,
                {
                    "error": str(exc),
                    "nodes": node_indexes,
                    "about_notes": about_notes,
                    "brain": brain_name,
                    "model": model_id,
                },
            )
            return
        except Exception as exc:
            self.send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {
                    "error": f"Unexpected server error: {exc}",
                    "nodes": node_indexes,
                    "about_notes": about_notes,
                    "brain": brain_name,
                    "model": model_id,
                },
            )
            return

        # If the notes did not actually cover the question and JARVIS declined, do not cite/fly to unrelated nodes
        if about_notes and node_indexes and NO_ANSWER_RE.search(answer):
            node_indexes = []

        with STATE.lock:
            STATE.last_about_notes = about_notes and bool(node_indexes)
            STATE.history.append({"role": "user", "content": question})
            STATE.history.append({"role": "assistant", "content": answer})
            if len(STATE.history) > MAX_HISTORY_MESSAGES:
                STATE.history = STATE.history[-MAX_HISTORY_MESSAGES:]
        try:
            MEMORY_GRAPH.append_chat_turn(question, answer)
            auto_saved_fact = (
                MEMORY_GRAPH.auto_remember_from_user_message(question)
                if not is_furious_only_message(question)
                else None
            )
        except Exception:
            auto_saved_fact = None

        with STATE.lock:
            fb_info = STATE.get("last_brain_fallback")
        effective_brain = str(fb_info["to_brain"]) if isinstance(fb_info, dict) and fb_info.get("to_brain") else brain_name
        effective_model = str(fb_info["to_model"]) if isinstance(fb_info, dict) and fb_info.get("to_model") else model_id

        response_payload: dict[str, Any] = {
            "answer": answer,
            "nodes": node_indexes,
            "about_notes": about_notes,
            "brain": effective_brain,
            "model": effective_model,
            "sources": web_sources,
        }
        if isinstance(fb_info, dict):
            response_payload["fallback_used"] = True
            response_payload["fallback_from"] = fb_info.get("from_model", model_id)
        if web_mode:
            response_payload["mode"] = web_mode

        self.send_json(HTTPStatus.OK, response_payload)


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


_ACTIVE_HTTP_SERVER: ReusableThreadingHTTPServer | None = None


def trigger_in_place_server_restart() -> None:
    """
    Close the active listening socket on 127.0.0.1:4700 and replace the running Python
    process in-place via os.execv() so the updated server.py boots under the same PID
    (preserving JARVIS.app lifecycle tracking and macOS Accessibility trust).
    """
    global _ACTIVE_HTTP_SERVER
    srv = _ACTIVE_HTTP_SERVER
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass
    print("[jarvis] Restarting server in-place after update…", flush=True)
    os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])


def main() -> None:
    global _ACTIVE_HTTP_SERVER
    platform_bridge.configure_utf8_console()
    if not VIEWER_DIR.exists():
        raise SystemExit(f"Viewer directory missing: {VIEWER_DIR}")
    if platform_bridge.is_macos():
        threading.Thread(target=ensure_macos_whatsapp_send_helper, daemon=True).start()
    brain_name, brain_entry = STATE.get_active_brain()
    server = ReusableThreadingHTTPServer((HOST, PORT), JarvisHandler)
    _ACTIVE_HTTP_SERVER = server
    cur_ver = updater_mod.read_local_version()
    print(f"[jarvis] Serving ONLY {VIEWER_DIR} on http://{HOST}:{PORT} (v{cur_ver})", flush=True)
    print(f"[jarvis] Loaded {len(STATE.notes)} notes | boot_brain='{brain_name}' ({brain_entry.get('model')})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[jarvis] Shutting down.", flush=True)
    finally:
        _ACTIVE_HTTP_SERVER = None
        server.server_close()


if __name__ == "__main__":
    main()
