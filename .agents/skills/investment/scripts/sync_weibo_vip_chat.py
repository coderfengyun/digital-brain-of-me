#!/usr/bin/env python3
"""Deterministic breakpoint reader and Markdown writer for Lu Qiyuan's Weibo VIP group chat.

Used by the `investment` skill and scheduled automation after the built-in browser
extracts new pure-text messages from group owner `正心以中and修身以和`.

Usage:
  uv run .agents/skills/investment/scripts/sync_weibo_vip_chat.py breakpoint
  uv run .agents/skills/investment/scripts/sync_weibo_vip_chat.py apply --input /path/to/new_msgs.json
  echo '[{"date":"2026-12-13","text":"示例发言。"}]' | uv run .agents/skills/investment/scripts/sync_weibo_vip_chat.py apply --dry-run
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_TARGET_FILE = REPO_ROOT / "investment" / "卢麒元" / "微博VIP群发言.md"

DATE_HEADER_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\s*$")


def _normalize_text(text: str) -> str:
    """Normalize line endings and outer whitespace while preserving inner wording/punctuation."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _normalize_for_dedup(text: str) -> str:
    """Normalize whitespace for duplicate comparison."""
    return re.sub(r"\s+", " ", _normalize_text(text))


def parse_chat_markdown(content: str) -> tuple[str, list[tuple[str, list[str]]]]:
    """Parse `微博VIP群发言.md` into (header_including_hr, [(date, paragraphs), ...]).

    Preserves the top header up to and including the `---` separator line, and parses
    each `## YYYY-MM-DD` section into a list of non-empty blocks (paragraphs or blockquotes).
    """
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    first_section_idx = None
    for idx, line in enumerate(lines):
        if DATE_HEADER_RE.match(line):
            first_section_idx = idx
            break

    if first_section_idx is None:
        header = content.rstrip("\n") + "\n"
        return header, []

    header = "\n".join(lines[:first_section_idx]).rstrip("\n") + "\n"

    sections: list[tuple[str, list[str]]] = []
    current_date: str | None = None
    current_lines: list[str] = []

    def flush() -> None:
        if current_date is None:
            return
        raw_body = "\n".join(current_lines).strip()
        blocks = [b.strip() for b in re.split(r"\n{2,}", raw_body) if b.strip()] if raw_body else []
        sections.append((current_date, blocks))

    for line in lines[first_section_idx:]:
        m = DATE_HEADER_RE.match(line)
        if m:
            flush()
            current_date = m.group(1)
            current_lines = []
        else:
            current_lines.append(line)
    flush()

    return header, sections


def render_chat_markdown(header: str, sections: list[tuple[str, list[str]]]) -> str:
    """Render header and date sections (sorted reverse-chronologically) back to Markdown."""
    sorted_sections = sorted(sections, key=lambda item: item[0], reverse=True)
    out = [header.rstrip("\n")]
    for date_str, blocks in sorted_sections:
        out.append("")
        out.append(f"## {date_str}")
        for block in blocks:
            out.append("")
            out.append(block.strip())
    return "\n".join(out) + "\n"


def get_breakpoint(path: Path) -> dict[str, Any]:
    """Return latest recorded date and first/last non-blockquote message for that date."""
    if not path.exists():
        return {"exists": False, "latest_date": None, "first_message": None, "last_message": None}

    _, sections = parse_chat_markdown(path.read_text(encoding="utf-8"))
    if not sections:
        return {"exists": True, "latest_date": None, "first_message": None, "last_message": None}

    sections_sorted = sorted(sections, key=lambda item: item[0], reverse=True)
    latest_date, blocks = sections_sorted[0]
    messages = [b for b in blocks if not b.lstrip().startswith(">")]
    return {
        "exists": True,
        "file": str(path),
        "latest_date": latest_date,
        "message_count_on_latest_date": len(messages),
        "first_message": messages[0] if messages else None,
        "last_message": messages[-1] if messages else None,
    }


def _validate_date(date_str: str) -> str:
    dt.date.fromisoformat(date_str)
    return date_str


def apply_messages(
    path: Path,
    incoming: list[dict[str, Any]],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Merge incoming messages `[{"date": "YYYY-MM-DD", "text": "..."}]` into `微博VIP群发言.md`.

    Rules:
    - Exact duplicate paragraphs (by normalized text) already present in the file are skipped.
    - Same-day new messages are appended to the end of that date's section in input order.
    - New dates are inserted in reverse-chronological order (`YYYY-MM-DD` descending).
    """
    if not path.exists():
        raise FileNotFoundError(f"Target file not found: {path}")

    original = path.read_text(encoding="utf-8")
    header, sections = parse_chat_markdown(original)

    section_map: dict[str, list[str]] = {}
    existing_norm: set[str] = set()
    for date_str, blocks in sections:
        section_map.setdefault(date_str, []).extend(blocks)
        for b in blocks:
            if not b.lstrip().startswith(">"):
                existing_norm.add(_normalize_for_dedup(b))

    added_by_date: dict[str, list[str]] = defaultdict(list)
    skipped_duplicates: list[dict[str, str]] = []
    skipped_empty = 0

    for idx, item in enumerate(incoming):
        if not isinstance(item, dict):
            raise ValueError(f"Item #{idx} must be a JSON object with 'date' and 'text'")
        date_str = _validate_date(str(item.get("date", "")).strip())
        text = _normalize_text(str(item.get("text", "")))
        if not text:
            skipped_empty += 1
            continue
        norm = _normalize_for_dedup(text)
        if norm in existing_norm:
            skipped_duplicates.append({"date": date_str, "text": text})
            continue
        existing_norm.add(norm)
        section_map.setdefault(date_str, []).append(text)
        added_by_date[date_str].append(text)

    updated = render_chat_markdown(header, list(section_map.items()))
    changed = updated != original and bool(added_by_date)

    if changed and not dry_run:
        path.write_text(updated, encoding="utf-8")

    return {
        "file": str(path),
        "dry_run": dry_run,
        "changed": changed,
        "added_count": sum(len(v) for v in added_by_date.values()),
        "added_dates": sorted(added_by_date.keys(), reverse=True),
        "added_by_date": {d: added_by_date[d] for d in sorted(added_by_date.keys(), reverse=True)},
        "skipped_duplicates_count": len(skipped_duplicates),
        "skipped_empty_count": skipped_empty,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync helper for Lu Qiyuan Weibo VIP group chat.")
    parser.add_argument(
        "--file",
        type=Path,
        default=DEFAULT_TARGET_FILE,
        help=f"Target Markdown file (default: {DEFAULT_TARGET_FILE})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("breakpoint", help="Show the latest recorded date and breakpoint message")

    p_apply = sub.add_parser("apply", help="Merge new messages JSON into the Markdown file")
    p_apply.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Path to JSON file containing a list of {date, text} objects (reads stdin if omitted)",
    )
    p_apply.add_argument("--dry-run", action="store_true", help="Compute changes without writing")

    args = parser.parse_args(argv)

    if args.command == "breakpoint":
        print(json.dumps(get_breakpoint(args.file), ensure_ascii=False, indent=2))
        return 0

    if args.command == "apply":
        raw = args.input.read_text(encoding="utf-8") if args.input else sys.stdin.read()
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("Input JSON must be a list of {date, text} objects")
        result = apply_messages(args.file, data, dry_run=args.dry_run)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
