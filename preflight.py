#!/usr/bin/env python3
"""
JARVIS Preflight — small, real, end-to-end live check suite.

Runs against the live server on http://127.0.0.1:4700 and prints a tick (✓) or
cross (✗) for each chain, ending with: "N pass, N fail".
"""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from datetime import date
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
VIEWER_DIR = PROJECT_ROOT / "viewer"
CONFIG_PATH = PROJECT_ROOT / "config.json"
SERVER_INDEX_PATH = PROJECT_ROOT / ".notes_index.json"
BUILD_SCRIPT = PROJECT_ROOT / "build.py"

HOST = "127.0.0.1"
PORT = 4700
BASE_URL = f"http://{HOST}:{PORT}"


def resolve_notes_dir() -> Path:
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


def http_get_raw(raw_path: str, timeout: float = 10.0) -> tuple[int, bytes]:
    """Send an un-normalized HTTP GET path so traversal checks stay authentic."""
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        conn.request("GET", raw_path)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def http_post_json(path: str, payload: dict[str, Any], timeout: float = 60.0) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE_URL}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"error": raw}


def check_server_up() -> tuple[bool, str]:
    status, body = http_get_raw("/")
    if status != 200:
        return False, f"GET / returned HTTP {status}"
    text = body.decode("utf-8", errors="replace")
    if "J.A.R.V.I.S" not in text:
        return False, "GET / did not return JARVIS viewer HTML"
    return True, "HTTP 200 on 127.0.0.1:4700"


def check_graph_has_nodes() -> tuple[bool, str]:
    status, body = http_get_raw("/graph-data.js")
    if status != 200:
        return False, f"GET /graph-data.js returned HTTP {status}"
    raw_js = body.decode("utf-8", errors="replace")
    prefix = "const GRAPH = "
    idx = raw_js.find(prefix)
    if idx == -1:
        return False, "graph-data.js missing 'const GRAPH = '"
    graph = json.loads(raw_js[idx + len(prefix) :].strip().rstrip(";"))
    nodes = graph.get("nodes", [])
    links = graph.get("links", [])
    if not nodes:
        return False, "GRAPH.nodes is empty"
    if not all(isinstance(n.get("id"), int) and n["id"] == i for i, n in enumerate(nodes)):
        return False, "node id !== array index invariant violated"
    return True, f"{len(nodes)} nodes, {len(links)} links"


def check_chat_live() -> tuple[bool, str]:
    status, data = http_post_json("/chat", {"question": "What is Bayside Hotel Group's weekly order?"})
    if status != 200:
        return False, f"POST /chat returned HTTP {status}: {data.get('error', data)}"
    answer = str(data.get("answer", "")).strip()
    nodes = data.get("nodes")
    brain = str(data.get("brain", "")).strip()
    model = str(data.get("model", "")).strip()
    if not answer:
        return False, "empty answer"
    if not isinstance(nodes, list) or len(nodes) == 0 or not all(isinstance(i, int) for i in nodes):
        return False, f"invalid nodes array: {nodes!r}"
    if not brain or not model:
        return False, f"missing brain/model metadata (brain={brain!r}, model={model!r})"
    return True, f"brain={brain}, model={model}, nodes={nodes}"


def check_remember_and_immediate_retrieval() -> tuple[bool, str]:
    notes_dir = resolve_notes_dir()
    canary = f"zephyr{uuid.uuid4().hex[:6]}"
    capture_text = f"the preflight canary code {canary} is stored in vault forty seven"
    created_file: Path | None = None
    captures_dir = notes_dir / "captures"
    captures_existed = captures_dir.exists()

    try:
        status, rem = http_post_json("/remember", {"text": capture_text})
        if status not in (200, 201):
            return False, f"POST /remember returned HTTP {status}: {rem.get('error', rem)}"

        new_id = rem.get("id")
        rel_path = rem.get("path")
        if not isinstance(new_id, int) or not rel_path:
            return False, f"POST /remember missing id/path: {rem}"

        created_file = (notes_dir / rel_path).resolve()
        if not created_file.exists():
            return False, f"captured file does not exist on disk: {created_file}"

        file_text = created_file.read_text(encoding="utf-8")
        if date.today().isoformat() not in file_text or canary not in file_text:
            return False, "captured markdown file missing today's date or captured text"

        # Immediately ask /chat WITHOUT re-running build.py or restarting server.py
        c_status, chat = http_post_json(
            "/chat",
            {"question": f"Where is preflight canary code {canary} stored?"},
        )
        if c_status != 200:
            return False, f"follow-up POST /chat returned HTTP {c_status}: {chat.get('error', chat)}"

        returned_nodes = chat.get("nodes") or []
        answer = str(chat.get("answer", ""))
        if new_id not in returned_nodes:
            return False, f"new node #{new_id} not retrieved by /chat (got nodes={returned_nodes})"
        if not re.search(r"forty[\s-]?seven|\b47\b|vault", answer, re.IGNORECASE):
            return False, f"/chat retrieved node #{new_id} but answer missed stored fact: {answer!r}"

        return True, f"wrote {rel_path} (#{new_id}), retrieved immediately by /chat, cleaned up"
    finally:
        # Remove the test note and restore graph-data.js + server index cleanly
        if created_file is not None and created_file.exists():
            try:
                created_file.unlink()
            except Exception:
                pass
        if not captures_existed and captures_dir.exists():
            try:
                if not any(captures_dir.iterdir()):
                    captures_dir.rmdir()
            except Exception:
                pass
        subprocess.run(
            [sys.executable, str(BUILD_SCRIPT), str(notes_dir)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def check_config_unreachable() -> tuple[bool, str]:
    probe_paths = ["/config.json", "/../config.json", "/%2e%2e/config.json"]
    for path in probe_paths:
        status, body = http_get_raw(path)
        text = body.decode("utf-8", errors="replace")
        if status not in (403, 404):
            return False, f"GET {path} returned HTTP {status} (expected 403/404)"
        if '"api_key"' in text or '"boot_brain"' in text:
            return False, f"GET {path} leaked config.json contents"
    return True, "all 3 probe paths blocked (403/404)"


def check_no_keys_under_viewer() -> tuple[bool, str]:
    secrets: list[str] = ["PUT-YOUR-ANTHROPIC-KEY-HERE"]
    if CONFIG_PATH.exists():
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for entry in (cfg.get("brains") or {}).values():
                if isinstance(entry, dict):
                    key = str(entry.get("api_key") or "").strip()
                    if len(key) >= 6 and key.lower() != "ollama":
                        secrets.append(key)
        except Exception:
            pass

    key_pattern = re.compile(r"\bsk-(?:ant|proj)-[A-Za-z0-9_-]{12,}\b")

    for file_path in sorted(VIEWER_DIR.rglob("*")):
        if not file_path.is_file():
            continue
        content = file_path.read_text(encoding="utf-8", errors="replace")
        for secret in secrets:
            if secret in content:
                return False, f"secret key material found in {file_path.relative_to(PROJECT_ROOT)}"
        if key_pattern.search(content):
            return False, f"API key pattern found in {file_path.relative_to(PROJECT_ROOT)}"

    return True, "viewer/ clean"


def main() -> int:
    for _stream in (sys.stdout, sys.stderr):
        if _stream is not None and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    checks = [
        ("Server is up", check_server_up),
        ("Graph has > 0 nodes", check_graph_has_nodes),
        ("/chat answers with nodes, brain, and model", check_chat_live),
        ("/remember writes file & /chat retrieves immediately", check_remember_and_immediate_retrieval),
        ("config.json is NOT reachable from browser", check_config_unreachable),
        ("No API key appears anywhere under viewer/", check_no_keys_under_viewer),
    ]

    passed = 0
    failed = 0

    for label, fn in checks:
        try:
            ok, detail = fn()
        except Exception as exc:
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        if ok:
            passed += 1
            print(f"✓ {label} ({detail})")
        else:
            failed += 1
            print(f"✗ {label} ({detail})")

    print(f"{passed} pass, {failed} fail")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
