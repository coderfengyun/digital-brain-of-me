#!/usr/bin/env python3
"""Unit tests for sync_weibo_vip_chat.py."""

from __future__ import annotations

from pathlib import Path
import pytest

from sync_weibo_vip_chat import apply_messages, get_breakpoint

SAMPLE_MD = """# 卢麒元微博VIP群发言

> 按日期倒序记录，新内容追加在顶部。

---

## 2026-12-05

谢谢整理资料的朋友们，我们一会见。

## 2026-11-28

> **来源**：测试来源说明。

第一条发言。

第二条发言。
"""


def test_get_breakpoint(tmp_path: Path) -> None:
    md = tmp_path / "chat.md"
    md.write_text(SAMPLE_MD, encoding="utf-8")
    bp = get_breakpoint(md)
    assert bp["latest_date"] == "2026-12-05"
    assert bp["first_message"] == "谢谢整理资料的朋友们，我们一会见。"
    assert bp["last_message"] == "谢谢整理资料的朋友们，我们一会见。"


def test_apply_new_date_and_same_day_append_and_dedup(tmp_path: Path) -> None:
    md = tmp_path / "chat.md"
    md.write_text(SAMPLE_MD, encoding="utf-8")

    res = apply_messages(
        md,
        [
            {"date": "2026-12-05", "text": "谢谢整理资料的朋友们，我们一会见。"},  # duplicate
            {"date": "2026-12-05", "text": "当晚补充一句。"},  # same-day append
            {"date": "2026-12-12", "text": "新的一周第一句。"},
            {"date": "2026-12-12", "text": "新的一周第二句。"},
        ],
    )
    assert res["changed"] is True
    assert res["added_count"] == 3
    assert res["skipped_duplicates_count"] == 1
    assert res["added_dates"] == ["2026-12-12", "2026-12-05"]

    content = md.read_text(encoding="utf-8")
    expected = """# 卢麒元微博VIP群发言

> 按日期倒序记录，新内容追加在顶部。

---

## 2026-12-12

新的一周第一句。

新的一周第二句。

## 2026-12-05

谢谢整理资料的朋友们，我们一会见。

当晚补充一句。

## 2026-11-28

> **来源**：测试来源说明。

第一条发言。

第二条发言。
"""
    assert content == expected


def test_apply_dry_run_does_not_write(tmp_path: Path) -> None:
    md = tmp_path / "chat.md"
    md.write_text(SAMPLE_MD, encoding="utf-8")

    res = apply_messages(md, [{"date": "2026-12-13", "text": "测试。"}], dry_run=True)
    assert res["changed"] is True
    assert res["added_count"] == 1
    assert md.read_text(encoding="utf-8") == SAMPLE_MD


def test_apply_invalid_date_raises(tmp_path: Path) -> None:
    md = tmp_path / "chat.md"
    md.write_text(SAMPLE_MD, encoding="utf-8")

    with pytest.raises(ValueError):
        apply_messages(md, [{"date": "2026-13-40", "text": "无效日期"}])
