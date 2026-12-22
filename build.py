#!/usr/bin/env python3
"""
JARVIS Knowledge Galaxy Indexer (standard library only).

Scans all Markdown (.md) files in a notes directory and writes:
  - viewer/graph-data.js  (const GRAPH = {nodes: [...], links: [...]};)
  - .notes_index.json     (project-root server index with full note bodies, never served to browser)

CRITICAL INVARIANT:
Every node's numeric `id` equals its exact index in `GRAPH.nodes` (0 .. N-1).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_NOTES_DIR = PROJECT_ROOT / "notes"
GRAPH_OUTPUT = PROJECT_ROOT / "viewer" / "graph-data.js"
SERVER_INDEX_OUTPUT = PROJECT_ROOT / ".notes_index.json"

WIKILINK_RE = re.compile(r"\[\[([^\[\]]+)\]\]")
EXCERPT_TARGET_CHARS = 700


def extract_wikilinks(text: str) -> list[str]:
    """Extract normalized [[wikilink]] targets (handling [[Target|Alias]] and [[Target#Heading]])."""
    targets: list[str] = []
    for raw in WIKILINK_RE.findall(text):
        target = raw.split("|", 1)[0].split("#", 1)[0].strip()
        if not target:
            continue
        # If wikilink includes a folder prefix like folder/Note, keep the stem for matching
        leaf = target.rsplit("/", 1)[-1].strip()
        if leaf.lower().endswith(".md"):
            leaf = leaf[:-3].strip()
        if leaf:
            targets.append(leaf.lower())
    return targets


def clean_markdown_for_excerpt(text: str, title: str) -> str:
    """Produce a clean, readable excerpt (~700 chars) from Markdown text."""
    # Strip YAML frontmatter if present
    cleaned = re.sub(r"\A---\s*\n.*?\n---\s*\n", "", text, flags=re.DOTALL)
    # Remove redundant top-level H1 matching the note title
    lines = cleaned.splitlines()
    if lines and lines[0].lstrip().startswith("# "):
        first_heading = lines[0].lstrip()[2:].strip()
        if first_heading.lower() == title.lower():
            lines = lines[1:]
    cleaned = "\n".join(lines).strip()

    # Unwrap [[Target|Alias]] -> Alias, [[Target]] -> Target
    def _unwrap_wiki(match: re.Match) -> str:
        inner = match.group(1)
        if "|" in inner:
            return inner.split("|", 1)[1].strip()
        return inner.split("#", 1)[0].strip()

    cleaned = WIKILINK_RE.sub(_unwrap_wiki, cleaned)
    # Unwrap markdown links [label](url) -> label
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    # Strip bold/italic/code markers lightly while preserving readability
    cleaned = re.sub(r"(\*\*|__)(.*?)\1", r"\2", cleaned)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    # Normalize headings to plain section headers
    cleaned = re.sub(r"(?m)^#{1,6}\s+", "", cleaned)
    # Collapse excessive blank lines
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    if len(cleaned) <= EXCERPT_TARGET_CHARS:
        return cleaned

    # Cut cleanly near EXCERPT_TARGET_CHARS without splitting mid-word
    window = cleaned[:EXCERPT_TARGET_CHARS]
    # Prefer ending on a sentence boundary within the last 140 chars if available
    sentence_cut = max(window.rfind(". "), window.rfind(".\n"), window.rfind("? "), window.rfind("! "))
    if sentence_cut >= EXCERPT_TARGET_CHARS - 160:
        return window[: sentence_cut + 1].rstrip()

    word_cut = window.rfind(" ")
    if word_cut > EXCERPT_TARGET_CHARS - 80:
        return window[:word_cut].rstrip(" ,;:-") + "…"
    return window.rstrip() + "…"


def build_graph(notes_dir: Path) -> tuple[dict, list[dict]]:
    if not notes_dir.exists() or not notes_dir.is_dir():
        raise FileNotFoundError(f"Notes directory not found: {notes_dir}")

    md_files = sorted(
        (p for p in notes_dir.rglob("*.md") if p.is_file() and not any(part.startswith(".") for part in p.relative_to(notes_dir).parts)),
        key=lambda p: str(p.relative_to(notes_dir)).lower(),
    )

    if not md_files:
        raise RuntimeError(f"No .md files found in {notes_dir}")

    nodes: list[dict] = []
    server_records: list[dict] = []
    raw_texts: list[str] = []
    note_wikilinks: list[set[str]] = []
    label_to_ids: dict[str, list[int]] = defaultdict(list)

    for idx, md_path in enumerate(md_files):
        rel = md_path.relative_to(notes_dir)
        label = md_path.stem
        parent_name = rel.parent.name if rel.parent != Path(".") else (notes_dir.name or "notes")
        raw_text = md_path.read_text(encoding="utf-8", errors="replace")
        excerpt = clean_markdown_for_excerpt(raw_text, label)

        # CRITICAL: numeric id MUST equal array index in nodes
        node = {
            "id": idx,
            "label": label,
            "group": parent_name,
            "excerpt": excerpt,
        }
        nodes.append(node)
        server_records.append(
            {
                "id": idx,
                "label": label,
                "group": parent_name,
                "path": str(rel.as_posix()),
                "excerpt": excerpt,
                "content": raw_text,
            }
        )
        raw_texts.append(raw_text)
        note_wikilinks.append(set(extract_wikilinks(raw_text)))
        label_to_ids[label.lower()].append(idx)

    # Verify index == id invariant
    for i, node in enumerate(nodes):
        assert node["id"] == i, f"Node id mismatch at index {i}: {node['id']}"

    # Build deduplicated undirected links
    link_reasons: dict[tuple[int, int], set[str]] = defaultdict(set)

    def add_link(a: int, b: int, reason: str) -> None:
        if a == b:
            return
        pair = (a, b) if a < b else (b, a)
        link_reasons[pair].add(reason)

    # 1. Direct [[wikilink]] -> matching note title
    for src_id, wlinks in enumerate(note_wikilinks):
        for target_key in wlinks:
            for dst_id in label_to_ids.get(target_key, ()):
                add_link(src_id, dst_id, "wikilink")

    # 2. Shared [[wikilinks]] between two notes (for conceptual/tag links that aren't already a note hub)
    wikilink_to_nodes: dict[str, list[int]] = defaultdict(list)
    for node_id, wlinks in enumerate(note_wikilinks):
        for wl in wlinks:
            if wl not in label_to_ids:
                wikilink_to_nodes[wl].append(node_id)

    for wl, node_ids in wikilink_to_nodes.items():
        if len(node_ids) < 2:
            continue
        for i in range(len(node_ids)):
            for j in range(i + 1, len(node_ids)):
                add_link(node_ids[i], node_ids[j], f"shared:[[{wl}]]")

    # 3. Title mentions in note body (case-insensitive whole-phrase match)
    title_patterns: list[tuple[int, re.Pattern]] = []
    for node in nodes:
        label = node["label"].strip()
        if len(label) < 3:
            continue
        pattern = re.compile(r"(?<!\w)" + re.escape(label) + r"(?!\w)", re.IGNORECASE)
        title_patterns.append((node["id"], pattern))

    for src_id, raw_text in enumerate(raw_texts):
        for dst_id, pattern in title_patterns:
            if src_id == dst_id:
                continue
            if pattern.search(raw_text):
                add_link(src_id, dst_id, "mention")

    links = [
        {"source": pair[0], "target": pair[1]}
        for pair in sorted(link_reasons.keys())
    ]

    graph = {"nodes": nodes, "links": links}
    return graph, server_records


def main() -> int:
    for _stream in (sys.stdout, sys.stderr):
        if _stream is not None and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = argparse.ArgumentParser(description="Build 3D Knowledge Galaxy data from Markdown notes.")
    parser.add_argument(
        "notes_dir",
        nargs="?",
        default=str(DEFAULT_NOTES_DIR),
        help="Path to the folder containing .md notes (default: ./notes)",
    )
    args = parser.parse_args()

    notes_dir = Path(args.notes_dir).expanduser().resolve()
    graph, server_records = build_graph(notes_dir)

    GRAPH_OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    js_payload = "const GRAPH = " + json.dumps(graph, indent=2, ensure_ascii=False) + ";\n"
    GRAPH_OUTPUT.write_text(js_payload, encoding="utf-8")

    # Save full-text index in project root (outside viewer/) for server-side RAG scoring
    SERVER_INDEX_OUTPUT.write_text(
        json.dumps({"notes_dir": str(notes_dir), "nodes": server_records}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    groups = sorted({n["group"] for n in graph["nodes"]})
    print(f"Indexed {len(graph['nodes'])} notes across {len(groups)} groups ({', '.join(groups)}).")
    print(f"Generated {len(graph['links'])} links -> {GRAPH_OUTPUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
