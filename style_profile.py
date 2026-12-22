#!/usr/bin/env python3
"""
Voice-Matched Style Profiles & Anti-"AI Slop" Guard (Sprint 2 / R6).

Learns the user's natural writing tone locally from up to 30-50 recent messages in
Apple Mail's Sent mailbox (via read-only mail_store.py first, with AppleScript Sent
mailbox fallback), synthesizes 3 compact local profiles saved to style_profiles.json:
  - casual_team ("Casual/Team")
  - formal_external ("Formal/External")
  - short_logistics ("Short/Logistics")

Also provides a deterministic strip_ai_slop() linter that strips cliché LLM filler
phrases and excessive exclamation/em-dash fluff from non-verbatim drafts.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import mail_store
import platform_bridge

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_PROFILE_PATH = PROJECT_ROOT / "style_profiles.json"

SENT_MAIL_ROW_DELIM = "<<<JARVIS_SENT_ROW>>>"
SENT_MAIL_FLD_DELIM = "<<<JARVIS_SENT_FLD>>>"

SENT_MAIL_APPLESCRIPT = f"""
on run argv
  set maxMsgs to 40
  if (count of argv) >= 1 then
    try
      set maxMsgs to (item 1 of argv) as integer
    end try
  end if
  set rowDelim to "{SENT_MAIL_ROW_DELIM}"
  set fldDelim to "{SENT_MAIL_FLD_DELIM}"
  set outList to {{}}
  tell application "Mail"
    set sentMbs to {{}}
    repeat with acc in accounts
      try
        repeat with mb in mailboxes of acc
          set mbName to name of mb
          ignoring case
            if mbName contains "Sent" then
              set end of sentMbs to mb
            end if
          end ignoring
        end repeat
      end try
    end repeat
    try
      set end of sentMbs to sent mailbox
    end try
    repeat with mb in sentMbs
      if (count of outList) >= maxMsgs then exit repeat
      set msgCount to 0
      try
        set msgCount to count of messages of mb
      end try
      if msgCount > 0 then
        set scanLim to msgCount
        if scanLim > maxMsgs then set scanLim to maxMsgs
        set msgSlice to messages 1 thru scanLim of mb
        repeat with m in msgSlice
          if (count of outList) >= maxMsgs then exit repeat
          try
            set mm to contents of m
            set subj to ""
            try
              set subj to subject of mm as string
            end try
            set bodyTxt to ""
            try
              set bodyTxt to content of mm as string
              if (length of bodyTxt) > 900 then
                set bodyTxt to text 1 thru 900 of bodyTxt
              end if
            end try
            set end of outList to (subj & fldDelim & bodyTxt)
          end try
        end repeat
      end if
    end repeat
  end tell
  if (count of outList) = 0 then return ""
  set AppleScript's text item delimiters to rowDelim
  set joinedOut to outList as string
  set AppleScript's text item delimiters to ""
  return joinedOut
end run
""".strip()

_STYLE_REFRESH_INTENT_RE = re.compile(
    r"^\s*(?:hey\s+jarvis|jarvis|please|can\s+you|could\s+you)?[\s,:]*"
    r"(?:refresh|learn|update|rebuild|analyze|analyse|retrain|sync)\s+"
    r"(?:my\s+)?(?:writing\s+style|style\s+profiles?|tone\s+profiles?|email\s+style|writing\s+tone)"
    r"\s*[.!?]*$",
    re.IGNORECASE,
)

# Quoted-reply boundaries stripped when mining Sent messages
_QUOTED_REPLY_CUT_RE = re.compile(
    r"(?:\n\s*On\s+.{5,120}\s+wrote:\s*|\n\s*-{2,}\s*Original\s+Message\s*-{2,}|\n\s*From:\s+.+\n\s*Sent:\s+)",
    re.IGNORECASE,
)

_GREETING_RE = re.compile(
    r"^\s*(Hey|Hi|Hello|Dear|Good\s+(?:morning|afternoon|evening)|Yo|Hi\s+team|Hey\s+team)\b",
    re.IGNORECASE,
)
_SIGNOFF_RE = re.compile(
    r"(?:^|\n)\s*(Thanks|Thank\s+you|Best\s+regards|Warm\s+regards|Kind\s+regards|Regards|Best|Cheers|Talk\s+soon|See\s+you)\b[!,.\s]*$",
    re.IGNORECASE,
)
_CONTRACTION_RE = re.compile(
    r"\b(?:I'm|I'll|I've|don't|can't|won't|we're|we'll|you're|that's|it's|didn't|isn't|aren't|haven't|let's)\b",
    re.IGNORECASE,
)

_FORMAL_CUES_RE = re.compile(
    r"\b(?:professor|prof\.?|dr\.?|recruiter|careers|hr|hiring|interview|application|internship|"
    r"offer|proposal|invoice|contract|client|director|manager|dear|regards|submission|official|"
    r"faculty|dean|sir|ma'am|madam)\b",
    re.IGNORECASE,
)
_LOGISTICS_CUES_RE = re.compile(
    r"\b(?:on\s+my\s+way|omw|be\s+back|be\s+there|running\s+late|reached|arrived|outside|"
    r"waiting|coming|meet\s+at|pickup|drop|eta|minutes|mins|room|gate|lobby|home|traffic|"
    r"confirming|reschedule|moved\s+to|pushed\s+to)\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Deterministic Anti-"AI Slop" Linter Rules
# ---------------------------------------------------------------------------
_SLOP_OPENERS_RE = re.compile(
    r"(?:^|(?<=[.!?]\s))"
    r"(?:"
    r"(?:i\s+)?(?:really\s+)?(?:hope|trust)\s+(?:this\s+(?:email|message|note)\s+finds\s+you\s+well|you(?:'re|\s+are)\s+doing\s+well)\s*[,.!;:\-—]*\s*|"
    r"i\s+(?:am|'m)\s+writing\s+(?:this\s+(?:email|message)\s+)?to\s+(?:inform|let|update|notify)\s+you\s+(?:that\s+)?|"
    r"i\s+wanted\s+to\s+reach\s+out\s+(?:and\s+|to\s+)?(?:inform|let|tell)\s+you\s+(?:that\s+)?|"
    r"please\s+be\s+advised\s+(?:that\s+)?|"
    r"kindly\s+note\s+(?:that\s+)?|"
    r"please\s+note\s+that\s+"
    r")",
    re.IGNORECASE,
)

_SLOP_PHRASE_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    # "please do not hesitate to reach out / contact me / let me know" -> concise direct phrasing
    (
        re.compile(
            r"\b(?:please\s+)?(?:do\s+not|don't)\s+hesitate\s+to\s+(reach\s+out|contact\s+me|let\s+me\s+know|ask|reply|get\s+in\s+touch)\b",
            re.IGNORECASE,
        ),
        r"\1",
    ),
    (
        re.compile(r"\b(?:please\s+)?(?:do\s+not|don't)\s+hesitate\s+to\b\s*", re.IGNORECASE),
        "",
    ),
    (re.compile(r"\bdelve\s+into\b", re.IGNORECASE), "look into"),
    (re.compile(r"\bdelving\s+into\b", re.IGNORECASE), "looking into"),
    (re.compile(r"\bkindly\s+note\s+(?:that\s+)?", re.IGNORECASE), ""),
    (re.compile(r"\bplease\s+kindly\b", re.IGNORECASE), "please"),
    (re.compile(r"\bkindly\s+(find|confirm|review|share|send|let)\b", re.IGNORECASE), r"please \1"),
    (re.compile(r",?\s*\bat\s+your\s+earliest\s+convenience\b", re.IGNORECASE), " when you can"),
    (
        re.compile(r"\bi\s+(?:am|'m)\s+writing\s+to\s+inform\s+you\s+(?:that\s+)?", re.IGNORECASE),
        "",
    ),
    (
        re.compile(r"\bi\s+hope\s+this\s+(?:email|message|note)\s+finds\s+you\s+well[,.!;\s]*", re.IGNORECASE),
        "",
    ),
    (
        re.compile(r"\bthank\s+you\s+in\s+advance\s+for\s+your\s+(?:time\s+and\s+)?(?:cooperation|understanding|assistance)\b[.,!]*", re.IGNORECASE),
        "Thanks.",
    ),
]


def detect_style_refresh_intent(question: str) -> bool:
    """Return True when the user asks JARVIS to learn/refresh their writing style."""
    return bool(_STYLE_REFRESH_INTENT_RE.match(str(question or "").strip()))


def strip_ai_slop(text: str) -> str:
    """
    Deterministic anti-"AI slop" linter:
      - Removes cliché LLM filler phrases ("I hope this email finds you well",
        "please do not hesitate to", "I am writing to inform you", "delve into",
        "kindly note", "at your earliest convenience", etc.)
      - Trims excessive exclamation marks and em-dash fluff
      - Preserves clean capitalization, spacing, and punctuation
    """
    raw = str(text or "").strip()
    if not raw:
        return ""

    out = raw

    # 1. Strip opening/sentence-start boilerplate fillers
    for _ in range(3):
        updated = _SLOP_OPENERS_RE.sub("", out)
        if updated == out:
            break
        out = updated

    # 2. Inline cliché replacements / removals
    for pattern, repl in _SLOP_PHRASE_REPLACEMENTS:
        out = pattern.sub(repl, out)

    # 3. Remove excessive em-dash / multi-hyphen fluff (leave a single natural em-dash intact)
    out = re.sub(r"\s*(?:—{2,}|-{3,})\s*", ", ", out)
    if out.count("—") >= 2:
        out = re.sub(r"\s*—\s*", ", ", out)
    if out.count("--") >= 2:
        out = re.sub(r"\s*--\s*", ", ", out)
    # Collapse repeated punctuation or awkward ", ." / ", !"
    out = re.sub(r",\s*,+", ", ", out)
    out = re.sub(r",\s*([.!?])", r"\1", out)

    # 4. Collapse excessive exclamation marks ("!!!" -> "!", and tone down >1 exclamations in short messages)
    out = re.sub(r"!{2,}", "!", out)
    if out.count("!") >= 2:
        # Keep at most the final exclamation (or convert earlier ones to periods)
        parts = out.split("!")
        out = ".".join(parts[:-2]) + "." + parts[-2] + "!" + parts[-1] if len(parts) > 2 else out
        out = re.sub(r"\.\s*\.", ".", out)

    # 5. Clean whitespace and stray leading punctuation per line
    cleaned_lines: list[str] = []
    for line in out.splitlines():
        ln = re.sub(r"[ \t]+", " ", line).strip()
        ln = re.sub(r"^[,;:\-]+\s*", "", ln)
        if ln and ln[0].islower() and not re.match(r"^(?:http|www\.|[a-z0-9._%+-]+@)", ln):
            ln = ln[0].upper() + ln[1:]
        cleaned_lines.append(ln)

    out = "\n".join(cleaned_lines)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()

    # Capitalize the first letter after sentence-ending punctuation
    out = re.sub(r"([.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)
    out = re.sub(r"[ \t]+([.,!?])", r"\1", out)
    return out.strip()


def default_style_profiles() -> dict[str, Any]:
    """Compact baseline profiles used before Sent-mail extraction or when Sent is empty."""
    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "source": "defaults",
        "sample_count": 0,
        "profiles": {
            "casual_team": {
                "label": "Casual/Team",
                "greeting": "Hey",
                "signoff": "Thanks",
                "avg_words": 24,
                "uses_contractions": True,
                "tone_cues": [
                    "Direct, friendly, peer-to-peer tone",
                    "Use natural contractions (I'm, we'll, don't)",
                    "Keep sentences crisp and conversational without corporate filler",
                    "Skip robotic openers like 'I hope this email finds you well'",
                ],
            },
            "formal_external": {
                "label": "Formal/External",
                "greeting": "Hi",
                "signoff": "Best regards,",
                "avg_words": 55,
                "uses_contractions": False,
                "tone_cues": [
                    "Polite, clear, and concise external tone",
                    "Lead immediately with the main point or request",
                    "Avoid stiff boilerplate ('kindly note', 'at your earliest convenience')",
                    "End with a clean, short sign-off",
                ],
            },
            "short_logistics": {
                "label": "Short/Logistics",
                "greeting": "",
                "signoff": "",
                "avg_words": 10,
                "uses_contractions": True,
                "tone_cues": [
                    "Ultra-brief 1-sentence logistics update",
                    "State exact time, place, or ETA immediately",
                    "No greeting or sign-off padding unless needed",
                    "Sound like a real quick text, never an AI assistant",
                ],
            },
        },
    }


def _clean_sent_body(raw_body: str) -> str:
    txt = str(raw_body or "").replace("\r\n", "\n").replace("\r", "\n")
    txt = _QUOTED_REPLY_CUT_RE.split(txt, maxsplit=1)[0]
    lines = [ln for ln in txt.splitlines() if not ln.lstrip().startswith(">")]
    cleaned = "\n".join(lines).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned


def fetch_sent_emails_applescript(limit: int = 40) -> dict[str, Any]:
    """Fallback Sent-mailbox reader via AppleScript when SQLite FDA is unavailable."""
    safe_limit = max(1, min(int(limit or 40), 50))
    try:
        proc = subprocess.run(
            ["osascript", "-e", SENT_MAIL_APPLESCRIPT, str(safe_limit)],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception as exc:
        return {"ok": False, "emails": [], "source": "applescript", "error": str(exc)}

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"osascript exit {proc.returncode}").strip()
        return {"ok": False, "emails": [], "source": "applescript", "error": err}

    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        return {"ok": True, "emails": [], "source": "applescript", "error": ""}

    emails: list[dict[str, Any]] = []
    for row in raw_out.split(SENT_MAIL_ROW_DELIM):
        row = row.strip()
        if not row:
            continue
        parts = row.split(SENT_MAIL_FLD_DELIM)
        subj = parts[0].strip() if len(parts) > 0 else ""
        body = parts[1].strip() if len(parts) > 1 else ""
        if body or subj:
            emails.append({"subject": subj, "body": body, "source": "applescript"})
    return {"ok": True, "emails": emails[:safe_limit], "source": "applescript", "error": ""}


def _analyze_bucket(
    samples: list[str],
    default_profile: dict[str, Any],
    bucket_kind: str,
) -> dict[str, Any]:
    """Distill writing telemetry + 3-5 concise tone cues from a bucket of sent messages."""
    profile = dict(default_profile)
    profile["tone_cues"] = list(default_profile.get("tone_cues") or [])
    if not samples:
        profile["sample_count"] = 0
        return profile

    greetings: Counter[str] = Counter()
    signoffs: Counter[str] = Counter()
    word_counts: list[int] = []
    contraction_hits = 0
    exclamation_hits = 0

    for text in samples:
        words = re.findall(r"\b\w+(?:'\w+)?\b", text)
        word_counts.append(len(words))
        gm = _GREETING_RE.search(text)
        if gm:
            greetings[gm.group(1).strip().capitalize()] += 1
        sm = _SIGNOFF_RE.search(text)
        if sm:
            signoffs[sm.group(1).strip().capitalize()] += 1
        if _CONTRACTION_RE.search(text):
            contraction_hits += 1
        if "!" in text:
            exclamation_hits += 1

    avg_words = max(4, round(sum(word_counts) / max(1, len(word_counts))))
    uses_contractions = (contraction_hits / len(samples)) >= 0.30
    sparing_exclamations = (exclamation_hits / len(samples)) < 0.35

    top_greeting = greetings.most_common(1)[0][0] if greetings else str(default_profile.get("greeting") or "")
    top_signoff = signoffs.most_common(1)[0][0] if signoffs else str(default_profile.get("signoff") or "")

    cues: list[str] = []
    if bucket_kind == "short_logistics":
        cues.append(f"Keep messages tight (~{min(avg_words, 18)} words), action-first")
        cues.append("State exact time, place, or status without filler")
    elif bucket_kind == "formal_external":
        cues.append(f"Clear, polite external tone (~{avg_words} words average)")
        if top_greeting:
            cues.append(f'Open naturally with "{top_greeting}" and get straight to the point')
        if top_signoff:
            cues.append(f'Close cleanly with "{top_signoff}"')
    else:
        cues.append(f"Natural peer-to-peer tone (~{avg_words} words average)")
        if top_greeting:
            cues.append(f'Typical opener: "{top_greeting}"')
        if top_signoff:
            cues.append(f'Typical closer: "{top_signoff}"')

    cues.append("Use everyday contractions" if uses_contractions else "Prefer clean uncontracted phrasing")
    if sparing_exclamations:
        cues.append("Keep punctuation calm; avoid exclamation spam and AI filler")
    else:
        cues.append("Avoid corporate AI filler phrases and em-dash fluff")

    profile["greeting"] = top_greeting if bucket_kind != "short_logistics" else ""
    profile["signoff"] = top_signoff if bucket_kind != "short_logistics" else ""
    profile["avg_words"] = avg_words
    profile["uses_contractions"] = uses_contractions
    profile["sample_count"] = len(samples)
    profile["tone_cues"] = cues[:5]
    return profile


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".style_profiles_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def extract_style_profiles(
    sent_messages: list[dict[str, Any]] | None = None,
    profile_path: Path | str = DEFAULT_PROFILE_PATH,
    mail_root: Path | str | None = None,
    db_path: Path | str | None = None,
    limit: int = 40,
) -> dict[str, Any]:
    """
    Inspect up to 30-50 recent messages from the user's Sent mailbox (SQLite mail_store first,
    AppleScript Sent fallback second), synthesize 3 compact local profiles
    (Casual/Team, Formal/External, Short/Logistics), and save to style_profiles.json.
    """
    source_used = "provided"
    raw_messages: list[dict[str, Any]] = []

    if sent_messages is not None:
        raw_messages = list(sent_messages)[: max(1, min(int(limit), 50))]
    else:
        if platform_bridge.is_macos():
            sq = mail_store.fetch_sent_emails_sqlite(limit=limit, mail_root=mail_root, db_path=db_path)
            if sq.get("ok") and sq.get("emails"):
                raw_messages = list(sq["emails"])
                source_used = "sqlite_sent"
            else:
                ap = fetch_sent_emails_applescript(limit=limit)
                if ap.get("ok") and ap.get("emails"):
                    raw_messages = list(ap["emails"])
                    source_used = "applescript_sent"
        if not raw_messages:
            try:
                cfg_path = PROJECT_ROOT / "config.json"
                imap_cfg = (
                    platform_bridge.get_imap_config(json.loads(cfg_path.read_text(encoding="utf-8")))
                    if cfg_path.is_file()
                    else None
                )
            except Exception:
                imap_cfg = None
            if imap_cfg:
                im = platform_bridge.fetch_sent_emails_imap(imap_cfg, limit=limit)
                if im.get("ok") and im.get("emails"):
                    raw_messages = list(im["emails"])
                    source_used = "imap_sent"
        if not raw_messages:
            source_used = "defaults"

    buckets: dict[str, list[str]] = {
        "casual_team": [],
        "formal_external": [],
        "short_logistics": [],
    }

    for msg in raw_messages:
        subj = str(msg.get("subject") or "").strip()
        body = _clean_sent_body(str(msg.get("body") or ""))
        if not body or len(body) < 4:
            continue
        words = re.findall(r"\b\w+(?:'\w+)?\b", body)
        wc = len(words)
        combined = f"{subj} {body}"

        if wc <= 18 and not _FORMAL_CUES_RE.search(combined):
            buckets["short_logistics"].append(body)
        elif _FORMAL_CUES_RE.search(combined) or re.search(r"(?:^|\n)\s*(?:Dear|Best regards|Warm regards|Sincerely)\b", body, re.IGNORECASE):
            buckets["formal_external"].append(body)
        else:
            buckets["casual_team"].append(body)

    # If all samples landed in a single bucket, share clean slices so each profile stays informed
    all_bodies = buckets["casual_team"] + buckets["formal_external"] + buckets["short_logistics"]
    if all_bodies and not buckets["casual_team"]:
        buckets["casual_team"] = all_bodies[:10]

    defaults = default_style_profiles()
    synthesized = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "source": source_used,
        "sample_count": len(all_bodies),
        "profiles": {
            "casual_team": _analyze_bucket(buckets["casual_team"], defaults["profiles"]["casual_team"], "casual_team"),
            "formal_external": _analyze_bucket(buckets["formal_external"], defaults["profiles"]["formal_external"], "formal_external"),
            "short_logistics": _analyze_bucket(buckets["short_logistics"], defaults["profiles"]["short_logistics"], "short_logistics"),
        },
    }

    target_path = Path(profile_path)
    _atomic_write_json(target_path, synthesized)
    return synthesized


def load_style_profiles(profile_path: Path | str = DEFAULT_PROFILE_PATH) -> dict[str, Any]:
    """Load saved style_profiles.json, falling back gracefully to built-in defaults."""
    target = Path(profile_path)
    if target.is_file():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
                return data
        except Exception:
            pass
    return default_style_profiles()


def select_style_profile(
    channel: str = "whatsapp",
    recipient: str = "",
    message: str = "",
    subject: str = "",
    profiles_doc: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Choose the best-fitting profile (casual_team, formal_external, or short_logistics)."""
    doc = profiles_doc if isinstance(profiles_doc, dict) else load_style_profiles()
    profiles = doc.get("profiles") if isinstance(doc.get("profiles"), dict) else default_style_profiles()["profiles"]
    combined = f"{recipient} {subject} {message}".strip()
    words = re.findall(r"\b\w+(?:'\w+)?\b", message or "")
    wc = len(words)

    if str(channel).lower() == "whatsapp":
        if wc <= 14 or _LOGISTICS_CUES_RE.search(message or ""):
            key = "short_logistics"
        elif _FORMAL_CUES_RE.search(combined):
            key = "formal_external"
        else:
            key = "casual_team"
    else:
        if _FORMAL_CUES_RE.search(combined):
            key = "formal_external"
        elif wc <= 14 and _LOGISTICS_CUES_RE.search(combined):
            key = "short_logistics"
        else:
            key = "casual_team"

    chosen = profiles.get(key) or default_style_profiles()["profiles"][key]
    return key, chosen


def format_style_prompt_block(profile: dict[str, Any]) -> str:
    """Render a compact 3-5 cue prompt snippet for LLM rephrasing / drafting."""
    label = str(profile.get("label") or "Natural")
    cues = [str(c).strip() for c in (profile.get("tone_cues") or []) if str(c).strip()][:5]
    greeting = str(profile.get("greeting") or "").strip()
    signoff = str(profile.get("signoff") or "").strip()
    lines = [f"STYLE PROFILE ({label}):"]
    if greeting:
        lines.append(f'- Preferred opener: "{greeting}"')
    if signoff:
        lines.append(f'- Preferred closer: "{signoff}"')
    for cue in cues:
        lines.append(f"- {cue}")
    lines.append(
        "- NEVER use AI filler phrases ('I hope this email finds you well', 'please do not hesitate to', "
        "'I am writing to inform you', 'delve into', 'kindly note', 'at your earliest convenience')."
    )
    return "\n".join(lines)
