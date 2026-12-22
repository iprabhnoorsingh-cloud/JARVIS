#!/usr/bin/env python3
"""
Sync contacts into contacts.json (standard library only).

Usage:
  python3 sync_contacts.py path/to/contacts.vcf   # Import from a vCard (.vcf) export
  python3 sync_contacts.py                        # Read directly from macOS Contacts via JXA

Normalization rules:
  - Strip +, spaces, dashes, parentheses, and any non-digit characters
  - Strip a leading 0 on 11-digit Indian numbers (0XXXXXXXXXX -> XXXXXXXXXX)
  - Prepend 91 if the number is 10 digits (XXXXXXXXXX -> 91XXXXXXXXXX)
  - Skip any number with fewer than 10 digits

Outputs contacts.json keyed by lowercase full name, plus any matching mappings
from aliases.json.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import quopri
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import platform_bridge

PROJECT_ROOT = Path(__file__).resolve().parent
CONTACTS_OUTPUT = PROJECT_ROOT / "contacts.json"
ALIASES_PATH = PROJECT_ROOT / "aliases.json"
WHATSAPP_SHARED_DIR = Path.home() / "Library" / "Group Containers" / "group.net.whatsapp.WhatsApp.shared"

JXA_SCRIPT = """
const Contacts = Application("Contacts");
const people = Contacts.people;
const names = people.name();
const phones = people.phones.value();
const emails = people.emails.value();
JSON.stringify({ names: names, phones: phones, emails: emails });
""".strip()

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_phone(raw: str) -> str | None:
    """Normalize a raw phone string to international digits only (min 10 digits)."""
    text = str(raw or "").strip()
    if text.lower().startswith("tel:"):
        text = text[4:]
    digits = re.sub(r"\D", "", text)
    # Strip a leading 0 on 11-digit Indian local numbers (e.g. 09876543210 -> 9876543210)
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    # Prepend 91 to 10-digit Indian mobile numbers
    if len(digits) == 10:
        digits = "91" + digits
    if len(digits) < 10:
        return None
    return digits


def normalize_email(raw: str) -> str | None:
    """Validate and normalize a primary email address."""
    text = str(raw or "").strip()
    if text.lower().startswith("mailto:"):
        text = text[7:].strip()
    text = text.strip("<>\"' ")
    if not text or not EMAIL_RE.match(text):
        return None
    return text


def _unescape_vcard(value: str) -> str:
    return (
        value.replace("\\n", " ")
        .replace("\\N", " ")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def _decode_vcard_value(params: str, value: str) -> str:
    if "QUOTED-PRINTABLE" in params.upper():
        try:
            value = quopri.decodestring(value.encode("utf-8", errors="replace")).decode("utf-8", errors="replace")
        except Exception:
            pass
    return _unescape_vcard(value)


def parse_vcf_text(vcf_text: str) -> list[tuple[str, list[str], list[str]]]:
    """Parse vCard (.vcf) content into [(full_name, [raw_phone, ...], [raw_email, ...]), ...]."""
    # Unfold RFC 6350/2426 continuation lines (CRLF or LF followed by space/tab)
    unfolded = re.sub(r"\r?\n[ \t]", "", vcf_text)
    entries: list[tuple[str, list[str], list[str]]] = []

    in_card = False
    fn_name = ""
    n_name = ""
    mobile_phones: list[str] = []
    other_phones: list[str] = []
    pref_emails: list[str] = []
    other_emails: list[str] = []

    for raw_line in unfolded.splitlines():
        line = raw_line.strip("\r")
        upper = line.upper()
        if upper == "BEGIN:VCARD":
            in_card = True
            fn_name = ""
            n_name = ""
            mobile_phones = []
            other_phones = []
            pref_emails = []
            other_emails = []
            continue
        if upper == "END:VCARD":
            if in_card:
                name = (fn_name or n_name).strip()
                phones = mobile_phones + other_phones
                emails = pref_emails + other_emails
                if name and (phones or emails):
                    entries.append((name, phones, emails))
            in_card = False
            continue
        if not in_card or ":" not in line:
            continue

        header, value = line.split(":", 1)
        # Strip optional Apple item prefix like "item1.TEL;TYPE=CELL"
        if "." in header.split(";", 1)[0]:
            header = header.split(".", 1)[1]
        parts = header.split(";")
        prop = parts[0].strip().upper()
        params = ";".join(parts[1:])

        if prop == "FN":
            decoded = _decode_vcard_value(params, value)
            if decoded:
                fn_name = decoded
        elif prop == "N" and not n_name:
            # N:Family;Given;Additional;Prefix;Suffix
            fields = [_decode_vcard_value(params, part) for part in value.split(";")]
            given = fields[1] if len(fields) > 1 else ""
            additional = fields[2] if len(fields) > 2 else ""
            family = fields[0] if len(fields) > 0 else ""
            joined = " ".join(p for p in (given, additional, family) if p).strip()
            if joined:
                n_name = joined
        elif prop == "TEL":
            phone_val = _decode_vcard_value(params, value)
            if not phone_val:
                continue
            p_upper = params.upper()
            if "CELL" in p_upper or "MOBILE" in p_upper or "IPHONE" in p_upper:
                mobile_phones.append(phone_val)
            else:
                other_phones.append(phone_val)
        elif prop == "EMAIL":
            email_val = _decode_vcard_value(params, value)
            if not email_val:
                continue
            p_upper = params.upper()
            if "PREF" in p_upper:
                pref_emails.append(email_val)
            else:
                other_emails.append(email_val)

    return entries


def read_contacts_from_vcf(vcf_path: Path) -> list[tuple[str, list[str], list[str]]]:
    if not vcf_path.exists() or not vcf_path.is_file():
        raise FileNotFoundError(f"vCard file not found: {vcf_path}")
    text = vcf_path.read_text(encoding="utf-8", errors="replace")
    return parse_vcf_text(text)


def parse_csv_text(csv_text: str) -> list[tuple[str, list[str], list[str]]]:
    """
    Parse Google Contacts, Outlook, or generic CSV exports into
    [(full_name, [raw_phone, ...], [raw_email, ...]), ...].
    """
    cleaned = str(csv_text or "").lstrip("\ufeff")
    if not cleaned.strip():
        return []
    reader = csv.DictReader(io.StringIO(cleaned))
    entries: list[tuple[str, list[str], list[str]]] = []
    for row in reader:
        if not isinstance(row, dict):
            continue
        low_map = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items() if k}

        name = (
            low_map.get("name")
            or low_map.get("full name")
            or low_map.get("display name")
            or ""
        ).strip()
        if not name:
            first = low_map.get("first name") or low_map.get("given name") or ""
            middle = low_map.get("middle name") or low_map.get("additional name") or ""
            last = low_map.get("last name") or low_map.get("family name") or ""
            name = " ".join(p for p in (first, middle, last) if p).strip()
        if not name:
            continue

        phones: list[str] = []
        emails: list[str] = []
        for col_low, val in low_map.items():
            if not val:
                continue
            if "phone" in col_low or "mobile" in col_low or "tel" in col_low:
                for piece in re.split(r"\s*:::\s*|;|,", val):
                    piece = piece.strip()
                    if piece:
                        phones.append(piece)
            elif "e-mail" in col_low or "email" in col_low:
                for piece in re.split(r"\s*:::\s*|;|,", val):
                    piece = piece.strip()
                    if piece:
                        emails.append(piece)
        if phones or emails:
            entries.append((name, phones, emails))
    return entries


def read_contacts_from_csv(csv_path: Path) -> list[tuple[str, list[str], list[str]]]:
    if not csv_path.exists() or not csv_path.is_file():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")
    text = csv_path.read_text(encoding="utf-8", errors="replace")
    return parse_csv_text(text)


def read_contacts_from_windows_outlook() -> list[tuple[str, list[str], list[str]]]:
    """Best-effort read of Classic Outlook Contacts on Windows via PowerShell COM."""
    if not platform_bridge.is_windows():
        return []
    ps = (
        "$ErrorActionPreference='Stop'\n"
        "$ol = New-Object -ComObject Outlook.Application\n"
        "$ns = $ol.GetNamespace('MAPI')\n"
        "$folder = $ns.GetDefaultFolder(10)\n"
        "$out = @()\n"
        "foreach ($c in $folder.Items) {\n"
        "  $nm = ([string]$c.FullName).Trim()\n"
        "  if (-not $nm) { $nm = (([string]$c.FirstName) + ' ' + ([string]$c.LastName)).Trim() }\n"
        "  if (-not $nm) { continue }\n"
        "  $ph = @($c.MobileTelephoneNumber, $c.BusinessTelephoneNumber, $c.HomeTelephoneNumber, $c.PrimaryTelephoneNumber) | Where-Object { $_ }\n"
        "  $em = @($c.Email1Address, $c.Email2Address) | Where-Object { $_ }\n"
        "  if ($ph.Count -gt 0 -or $em.Count -gt 0) {\n"
        "    $out += [pscustomobject]@{ name=$nm; phones=@($ph); emails=@($em) }\n"
        "  }\n"
        "}\n"
        "$out | ConvertTo-Json -Depth 4 -Compress\n"
    )
    ok, stdout, stderr = platform_bridge._run_powershell(ps, timeout=15.0)
    if not ok:
        raise RuntimeError(f"Windows Outlook Contacts unavailable: {stderr}")
    if not stdout:
        return []
    raw = json.loads(stdout)
    if isinstance(raw, dict):
        raw = [raw]
    entries: list[tuple[str, list[str], list[str]]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        phones = [str(p) for p in (item.get("phones") or []) if p]
        emails = [str(e) for e in (item.get("emails") or []) if e]
        if name and (phones or emails):
            entries.append((name, phones, emails))
    return entries


def find_windows_whatsapp_dirs() -> list[Path]:
    """Locate Windows WhatsApp Desktop Store/UWP LocalState folders (read-only)."""
    local_app = os.environ.get("LOCALAPPDATA", "")
    if not local_app:
        return []
    pkgs = Path(local_app) / "Packages"
    if not pkgs.is_dir():
        return []
    hits: list[Path] = []
    for p in pkgs.iterdir():
        if p.is_dir() and "whatsapp" in p.name.lower():
            ls = p / "LocalState"
            if ls.is_dir():
                hits.append(ls)
    return hits


def read_contacts_from_macos() -> list[tuple[str, list[str], list[str]]]:
    """Batch-read all names, phones, and emails from macOS Contacts via JXA in a single call."""
    proc = subprocess.run(
        ["osascript", "-l", "JavaScript", "-e", JXA_SCRIPT],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            f"Failed to read macOS Contacts via osascript (exit {proc.returncode}): {err}"
        )

    payload = json.loads(proc.stdout.strip() or "{}")
    names = payload.get("names") or []
    phones_lists = payload.get("phones") or []
    emails_lists = payload.get("emails") or []

    entries: list[tuple[str, list[str], list[str]]] = []
    for idx, raw_name in enumerate(names):
        name = str(raw_name or "").strip()
        if not name or name.lower() == "missing value":
            continue
        raw_phones = phones_lists[idx] if idx < len(phones_lists) else []
        if isinstance(raw_phones, str):
            phone_list = [raw_phones]
        elif isinstance(raw_phones, list):
            phone_list = [str(p) for p in raw_phones if p]
        else:
            phone_list = []

        raw_emails = emails_lists[idx] if idx < len(emails_lists) else []
        if isinstance(raw_emails, str):
            email_list = [raw_emails]
        elif isinstance(raw_emails, list):
            email_list = [str(e) for e in raw_emails if e]
        else:
            email_list = []

        if phone_list or email_list:
            entries.append((name, phone_list, email_list))
    return entries


def _jid_to_phone(jid: str) -> str | None:
    """Extract normalized phone digits from a 1:1 WhatsApp JID like '919876543210@s.whatsapp.net'."""
    text = str(jid or "").strip().lower()
    if not text:
        return None
    if "@g.us" in text or "broadcast" in text or "@newsletter" in text or "@lid" in text:
        return None
    local_part = text.split("@", 1)[0]
    return normalize_phone(local_part)


def _is_meaningful_contact_name(name: str) -> bool:
    cleaned = re.sub(r"\s+", " ", str(name or "")).strip()
    if not cleaned or len(cleaned) < 2:
        return False
    # Ignore names that are just raw phone numbers like "+91 98765 43210"
    if not re.search(r"[A-Za-z]", cleaned):
        return False
    return True


def read_contacts_from_whatsapp_sqlite(
    shared_dir: Path = WHATSAPP_SHARED_DIR,
) -> list[tuple[str, list[str], list[str]]]:
    """
    Strictly read-only reader for macOS WhatsApp Desktop SQLite databases
    (ContactsV2.sqlite and ChatStorage.sqlite).
    Requires macOS Full Disk Access for the calling terminal/app.
    """
    shared_dir = Path(shared_dir).expanduser()
    try:
        entries_in_dir = list(shared_dir.iterdir())
    except PermissionError as exc:
        raise PermissionError(
            f"macOS blocked read access to {shared_dir}. "
            "Grant Full Disk Access in System Settings -> Privacy & Security -> Full Disk Access "
            "to Terminal, then re-run: .venv/bin/python sync_contacts.py --all"
        ) from exc
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"WhatsApp Desktop container not found at {shared_dir}") from exc

    db_map = {p.name.lower(): p for p in entries_in_dir if p.is_file()}
    results: list[tuple[str, list[str], list[str]]] = []

    def _open_ro(path: Path) -> sqlite3.Connection:
        uri = path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        conn.execute("PRAGMA query_only = ON;")
        return conn

    # 1. ContactsV2.sqlite (saved WhatsApp address book contacts)
    contacts_db = db_map.get("contactsv2.sqlite")
    if contacts_db is not None:
        conn = _open_ro(contacts_db)
        try:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "ZWAADDRESSBOOKCONTACT" in tables:
                cols = {
                    r[1]
                    for r in conn.execute("PRAGMA table_info(ZWAADDRESSBOOKCONTACT)").fetchall()
                }
                sel_cols = [c for c in ("ZFULLNAME", "ZGIVENNAME", "ZLASTNAME", "ZPHONENUMBER", "ZWHATSAPPID", "ZJID") if c in cols]
                if sel_cols:
                    rows = conn.execute(f"SELECT {', '.join(sel_cols)} FROM ZWAADDRESSBOOKCONTACT").fetchall()
                    for row in rows:
                        rec = dict(zip(sel_cols, row))
                        full = str(rec.get("ZFULLNAME") or "").strip()
                        if not full:
                            full = " ".join(
                                p for p in (str(rec.get("ZGIVENNAME") or "").strip(), str(rec.get("ZLASTNAME") or "").strip()) if p
                            ).strip()
                        if not _is_meaningful_contact_name(full):
                            continue
                        phones: list[str] = []
                        if rec.get("ZPHONENUMBER"):
                            p = normalize_phone(str(rec["ZPHONENUMBER"]))
                            if p:
                                phones.append(p)
                        for jid_col in ("ZWHATSAPPID", "ZJID"):
                            if rec.get(jid_col):
                                jp = _jid_to_phone(str(rec[jid_col]))
                                if jp and jp not in phones:
                                    phones.append(jp)
                        if phones:
                            results.append((full, phones, []))
        finally:
            conn.close()

    # 2. ChatStorage.sqlite (1:1 direct WhatsApp chats with saved partner names)
    chat_db = db_map.get("chatstorage.sqlite")
    if chat_db is not None:
        conn = _open_ro(chat_db)
        try:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "ZWACHATSESSION" in tables:
                cols = {
                    r[1]
                    for r in conn.execute("PRAGMA table_info(ZWACHATSESSION)").fetchall()
                }
                if "ZPARTNERNAME" in cols and "ZCONTACTJID" in cols:
                    rows = conn.execute(
                        "SELECT ZPARTNERNAME, ZCONTACTJID FROM ZWACHATSESSION "
                        "WHERE ZCONTACTJID LIKE '%@s.whatsapp.net'"
                    ).fetchall()
                    for partner_name, jid in rows:
                        name = str(partner_name or "").strip()
                        phone = _jid_to_phone(str(jid or ""))
                        if phone and _is_meaningful_contact_name(name):
                            results.append((name, [phone], []))
        finally:
            conn.close()

    return results


def load_aliases(aliases_path: Path = ALIASES_PATH) -> dict[str, str]:
    if not aliases_path.exists():
        return {}
    try:
        data = json.loads(aliases_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return {
            str(k).strip().lower(): str(v).strip()
            for k, v in data.items()
            if str(k).strip() and str(v).strip()
        }
    except Exception:
        return {}


def build_contacts_dict(
    raw_entries: list[tuple[Any, ...]],
    aliases: dict[str, str] | None = None,
) -> dict[str, dict[str, str]]:
    """
    Normalize phone numbers and primary emails, deduplicate by lowercase full name,
    and inject matching aliases (preserving both phone and optional email).
    Accepts both (name, phones) and (name, phones, emails) tuples.
    """
    contacts: dict[str, dict[str, str]] = {}

    for entry in raw_entries:
        raw_name = entry[0]
        raw_phones = entry[1] if len(entry) > 1 else []
        raw_emails = entry[2] if len(entry) > 2 else []

        name = re.sub(r"\s+", " ", str(raw_name or "")).strip()
        if not name:
            continue

        normalized_phone: str | None = None
        for raw_phone in raw_phones:
            candidate = normalize_phone(raw_phone)
            if candidate is not None:
                normalized_phone = candidate
                break

        normalized_email: str | None = None
        for raw_email in raw_emails:
            candidate_email = normalize_email(raw_email)
            if candidate_email is not None:
                normalized_email = candidate_email
                break

        if normalized_phone is None and normalized_email is None:
            continue

        key = name.lower()
        if key not in contacts:
            record: dict[str, str] = {"name": name}
            if normalized_phone is not None:
                record["phone"] = normalized_phone
            if normalized_email is not None:
                record["email"] = normalized_email
            contacts[key] = record
        else:
            # Merge missing phone/email if a duplicate card supplies it
            if normalized_phone is not None and "phone" not in contacts[key]:
                contacts[key]["phone"] = normalized_phone
            if normalized_email is not None and "email" not in contacts[key]:
                contacts[key]["email"] = normalized_email

    # Inject matching nickname mappings from aliases.json (copying both phone and optional email)
    if aliases:
        for alias_key, target_name in aliases.items():
            alias_norm = alias_key.strip().lower()
            target_norm = target_name.strip().lower()
            if not alias_norm or not target_norm:
                continue
            matched = contacts.get(target_norm)
            if matched is None:
                word_pat = re.compile(r"\b" + re.escape(target_norm) + r"\b", re.IGNORECASE)
                word_hits = [c for c in contacts.values() if word_pat.search(c["name"])]
                if len(word_hits) == 1:
                    matched = word_hits[0]
                else:
                    sub_hits = [c for c in contacts.values() if target_norm in c["name"].lower()]
                    if len(sub_hits) == 1:
                        matched = sub_hits[0]
            if matched is not None:
                contacts[alias_norm] = dict(matched)

    return dict(sorted(contacts.items(), key=lambda kv: kv[0]))


def sync_contacts(
    vcf_path: Path | None = None,
    output_path: Path = CONTACTS_OUTPUT,
    aliases_path: Path = ALIASES_PATH,
    allow_empty: bool = False,
    include_whatsapp: bool = False,
    whatsapp_dir: Path = WHATSAPP_SHARED_DIR,
    merge_existing: bool = False,
) -> dict[str, dict[str, str]]:
    raw_entries: list[tuple[Any, ...]] = []
    if merge_existing and output_path.exists():
        try:
            existing_map = json.loads(output_path.read_text(encoding="utf-8"))
            if isinstance(existing_map, dict):
                for rec in existing_map.values():
                    if isinstance(rec, dict) and rec.get("name"):
                        phones = [rec["phone"]] if rec.get("phone") else []
                        emails = [rec["email"]] if rec.get("email") else []
                        raw_entries.append((rec["name"], phones, emails))
        except Exception:
            pass

    if vcf_path is not None:
        if vcf_path.suffix.lower() == ".csv":
            raw_entries.extend(read_contacts_from_csv(vcf_path))
        else:
            raw_entries.extend(read_contacts_from_vcf(vcf_path))
    elif platform_bridge.is_macos():
        if not include_whatsapp:
            raw_entries.extend(read_contacts_from_macos())
        else:
            try:
                raw_entries.extend(read_contacts_from_macos())
            except Exception:
                pass
    elif platform_bridge.is_windows():
        try:
            raw_entries.extend(read_contacts_from_windows_outlook())
        except Exception:
            if not include_whatsapp:
                raise

    if include_whatsapp:
        if platform_bridge.is_windows() and whatsapp_dir == WHATSAPP_SHARED_DIR:
            for win_dir in find_windows_whatsapp_dirs():
                try:
                    raw_entries.extend(read_contacts_from_whatsapp_sqlite(shared_dir=win_dir))
                except Exception:
                    pass
        else:
            raw_entries.extend(read_contacts_from_whatsapp_sqlite(shared_dir=whatsapp_dir))

    aliases = load_aliases(aliases_path)
    contacts = build_contacts_dict(raw_entries, aliases=aliases)
    if not contacts and output_path.exists() and not allow_empty:
        existing = output_path.read_text(encoding="utf-8").strip()
        if existing and existing != "{}":
            return contacts
    output_path.write_text(
        json.dumps(contacts, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return contacts


def main(argv: list[str] | None = None) -> int:
    platform_bridge.configure_utf8_console()
    parser = argparse.ArgumentParser(
        description="Sync contacts from a .vcf/.csv file, macOS Contacts / Windows Outlook, and/or WhatsApp Desktop into contacts.json."
    )
    parser.add_argument(
        "vcf_file",
        nargs="?",
        default=None,
        help="Optional path to a .vcf or Google/Outlook .csv export. Omit to read from macOS Contacts or Windows Outlook.",
    )
    parser.add_argument(
        "--whatsapp",
        "--all",
        dest="include_whatsapp",
        action="store_true",
        help="Also read saved contacts & 1:1 chat numbers (read-only) from WhatsApp Desktop SQLite and merge into contacts.json.",
    )
    parser.add_argument(
        "--merge",
        action="store_true",
        help="Preserve existing entries in contacts.json and merge newly discovered contacts on top.",
    )
    args = parser.parse_args(argv)

    vcf_path = Path(args.vcf_file).expanduser().resolve() if args.vcf_file else None
    contacts = sync_contacts(
        vcf_path=vcf_path,
        include_whatsapp=bool(args.include_whatsapp),
        merge_existing=bool(args.merge or args.include_whatsapp),
    )
    sources: list[str] = []
    if vcf_path:
        sources.append(str(vcf_path))
    else:
        sources.append("macOS Contacts (JXA)")
    if args.include_whatsapp:
        sources.append("WhatsApp Desktop SQLite (read-only)")
    source_desc = " + ".join(sources)
    if not contacts:
        print(f"Found 0 contacts with valid phone numbers from {source_desc}; existing {CONTACTS_OUTPUT} preserved.")
    else:
        print(f"Synced {len(contacts)} contact entries from {source_desc} -> {CONTACTS_OUTPUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
