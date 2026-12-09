#!/usr/bin/env python3
"""One-command macOS WeChat (Weixin) Accessibility sync for Medi & 莎姐.

Reads new messages from:
  - Satoshi Coffeehouse (中本莎, Mercator Moderatus)
  - 禁言🤐 (中本莎, Mercator Moderatus)
  - Medi 私聊 (Mercator Moderatus)

Uses macOS Accessibility + CoreGraphics real click/scroll via JXA (`osascript`),
strictly read-only (never sends any WeChat message).

Usage:
  python3 .agents/skills/investment/scripts/sync_wechat_group.py
  python3 .agents/skills/investment/scripts/sync_wechat_group.py --scope satoshi_sha
  python3 .agents/skills/investment/scripts/sync_wechat_group.py --save-state --out /tmp/wechat_new.md
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_STATE_FILE = REPO_ROOT / "investment" / "Medi_and_莎姐" / ".wechat_sync_state.json"

JXA_SCRIPT = r'''
ObjC.import("CoreGraphics");
ObjC.import("AppKit");
ObjC.import("Foundation");

function assertWeChatFrontmost(p, ctx) {
  if (!p.frontmost()) {
    throw new Error("USER_FOCUS_CHANGED: WeChat lost focus during " + ctx + "; aborted safely without sending input");
  }
}

function safeClick(p, x, y, ctx) {
  assertWeChatFrontmost(p, ctx || "click");
  var pt = $.CGPointMake(x, y);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventMouseMoved, pt, $.kCGMouseButtonLeft));
  delay(0.03);
  assertWeChatFrontmost(p, ctx || "click-down");
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventLeftMouseDown, pt, $.kCGMouseButtonLeft));
  delay(0.03);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventLeftMouseUp, pt, $.kCGMouseButtonLeft));
}

function safeScroll(p, x, y, dy) {
  assertWeChatFrontmost(p, "scroll");
  var pt = $.CGPointMake(x, y);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventMouseMoved, pt, $.kCGMouseButtonLeft));
  delay(0.02);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateScrollWheelEvent(null, $.kCGScrollEventUnitPixel, 1, dy));
}

function safeKeystroke(se, p, key, opts, ctx) {
  assertWeChatFrontmost(p, ctx || "keystroke");
  if (opts) se.keystroke(key, opts);
  else se.keystroke(key);
}

function safeKeyCode(se, p, code, ctx) {
  assertWeChatFrontmost(p, ctx || "keyCode");
  se.keyCode(code);
}

function safePasteText(app, se, p, targetEl, text, ctx) {
  assertWeChatFrontmost(p, ctx || "paste");
  if (targetEl) {
    var focused = false;
    try { focused = !!targetEl.focused(); } catch (e) {}
    if (!focused) {
      throw new Error("TARGET_NOT_FOCUSED: aborted paste during " + (ctx || "paste"));
    }
  }
  safeKeystroke(se, p, "a", { using: "command down" }, ctx + "-selectAll");
  delay(0.08);
  app.setTheClipboardTo(text);
  delay(0.08);
  assertWeChatFrontmost(p, ctx + "-beforePaste");
  if (targetEl) {
    var stillFocused = false;
    try { stillFocused = !!targetEl.focused(); } catch (e) {}
    if (!stillFocused) {
      throw new Error("TARGET_LOST_FOCUS: aborted paste during " + (ctx || "paste"));
    }
  }
  se.keystroke("v", { using: "command down" });
}

function findEl(el, pred, d) {
  if (d > 10) return null;
  try {
    if (pred(el)) return el;
    var r = el.role();
    if (r === "AXList") {
      var t = el.title() || "";
      if (t === "Chat History" || t === "Messages" || t === "Chats") return null;
    }
    var ch = el.uiElements();
    for (var i = 0; i < ch.length; i++) {
      var res = findEl(ch[i], pred, d + 1);
      if (res) return res;
    }
  } catch (e) {}
  return null;
}

function closeExtraWindows(se, p) {
  for (var guard = 0; guard < 5; guard++) {
    var wins = p.windows();
    if (wins.length <= 1) break;
    var hasMainOnly = true;
    for (var k = 0; k < wins.length; k++) {
      var t = "";
      try { t = wins[k].title() || ""; } catch (e) {}
      if (t !== "Weixin") {
        hasMainOnly = false;
        if (t.indexOf("Chat history") !== -1) {
          try { wins[k].actions.byName("AXRaise").perform(); } catch (e) {}
          delay(0.15);
          safeKeystroke(se, p, "w", { using: "command down" }, "close-chat-history");
        } else {
          safeKeyCode(se, p, 53, "close-popup"); // Escape
        }
        delay(0.35);
        break;
      }
    }
    if (hasMainOnly) break;
  }
}

function openChat(app, se, p, searchQuery, expectedChatName) {
  var w = p.windows.byName("Weixin");
  // Check if already open
  var curInput = findEl(w, function (e) { return e.role() === "AXTextArea" && e.title() !== "Search"; }, 0);
  if (curInput && (curInput.title() || "").indexOf(expectedChatName) === 0) {
    return { ok: true, opened: curInput.title() };
  }

  var sb = findEl(w, function (e) { return e.role() === "AXTextArea" && e.title() === "Search"; }, 0);
  if (!sb) return { ok: false, error: "Search box not found" };
  var sp = sb.position(), ss = sb.size();
  safeClick(p, sp[0] + ss[0] / 2, sp[1] + ss[1] / 2, "click-search-1");
  delay(0.25);
  safeKeyCode(se, p, 53, "esc-search"); // clear any IME composition or old search popup
  delay(0.2);
  safeClick(p, sp[0] + ss[0] / 2, sp[1] + ss[1] / 2, "click-search-2");
  delay(0.3);

  safePasteText(app, se, p, sb, expectedChatName, "paste-chat-name");
  delay(1.0);

  // Safety check: ensure nothing leaked into chat input
  var ci = findEl(w, function (e) { return e.role() === "AXTextArea" && e.title() !== "Search"; }, 0);
  if (ci && (ci.value() || "") !== "") {
    try { ci.value = ""; } catch (e) {}
    return { ok: false, error: "Input leaked into chat_input_field; cleared safely" };
  }

  var sval = sb.value() || "";
  if (sval.indexOf(expectedChatName) === -1) {
    return { ok: false, error: "Search box did not receive query: " + sval };
  }
  safeKeyCode(se, p, 36, "open-chat-return"); // Return
  delay(0.9);

  ci = findEl(w, function (e) { return e.role() === "AXTextArea" && e.title() !== "Search"; }, 0);
  var opened = ci ? (ci.title() || "") : "";
  if (opened.indexOf(expectedChatName) !== 0) {
    return { ok: false, error: "Opened chat mismatch: expected=" + expectedChatName + " got=" + opened };
  }
  return { ok: true, opened: opened };
}

function saveClipboardImageToPng(outPath) {
  var pb = $.NSPasteboard.generalPasteboard;
  var pngData = pb.dataForType($.NSPasteboardTypePNG);
  if (pngData && !pngData.isNil()) {
    return !!pngData.writeToFileAtomically(outPath, true);
  }
  var tiffData = pb.dataForType($.NSPasteboardTypeTIFF);
  if (tiffData && !tiffData.isNil()) {
    var rep = $.NSBitmapImageRep.imageRepWithData(tiffData);
    if (rep && !rep.isNil()) {
      var conv = rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $({}));
      if (conv && !conv.isNil()) {
        return !!conv.writeToFileAtomically(outPath, true);
      }
    }
  }
  return false;
}

function captureImageFromRow(se, p, list, rowIdx, lp, ls, outPath) {
  var imgEl = list.uiElements[rowIdx];
  var ip = imgEl.position(), isz = imgEl.size();
  // Ensure click target is inside visible AXList bounds
  var clickY = ip[1] + isz[1] / 2;
  if (clickY < lp[1] + 15 || clickY > lp[1] + ls[1] - 15) {
    return false;
  }
  var winsBefore = p.windows().length;
  safeClick(p, ip[0] + 100, clickY, "open-image");
  delay(0.85);
  if (p.windows().length <= winsBefore) {
    // Try slightly offset x in case thumbnail is further left/right
    safeClick(p, ip[0] + 140, clickY, "open-image-retry");
    delay(0.85);
  }
  if (p.windows().length <= winsBefore) {
    return false;
  }
  var pb = $.NSPasteboard.generalPasteboard;
  pb.clearContents;
  safeKeystroke(se, p, "c", { using: "command down" }, "copy-image");
  delay(0.45);
  var ok = saveClipboardImageToPng(outPath);
  safeKeyCode(se, p, 53, "close-image-viewer");
  delay(0.35);
  return ok;
}

function fetchGroupMembers(app, se, p, chatName, membersCfg, maxSteps, fetchImages, imagesDir) {
  var w = p.windows.byName("Weixin");
  var chBtn = findEl(w, function (e) { return e.role() === "AXButton" && e.title() === "Chat History"; }, 0);
  if (!chBtn) return { ok: false, error: "Chat History button not found" };
  var cp = chBtn.position(), cs = chBtn.size();
  safeClick(p, cp[0] + cs[0] / 2, cp[1] + cs[1] / 2, "open-chat-history");
  delay(1.0);

  var chWin = null;
  var wins = p.windows();
  for (var k = 0; k < wins.length; k++) {
    if ((wins[k].title() || "").indexOf("Chat history") !== -1) {
      chWin = wins[k];
      break;
    }
  }
  if (!chWin) return { ok: false, error: "Chat history window did not open" };

  // Expand toolbar if Group Members is clipped
  var gm = findEl(chWin, function (e) { return e.role() === "AXRadioButton" && e.title() === "Group Members"; }, 0);
  if (!gm) return { ok: false, error: "Group Members button not found" };
  var wp = chWin.position(), ws = chWin.size();
  if (gm.position()[0] > wp[0] + ws[0] / 2 + 250) {
    var expBtn = findEl(chWin, function (e) {
      if (e.role() !== "AXButton" || (e.title() || "") !== "") return false;
      var sz = e.size();
      return sz[0] === 12 && sz[1] === 24;
    }, 0);
    if (expBtn) {
      var ep = expBtn.position(), es = expBtn.size();
      safeClick(p, ep[0] + es[0] / 2, ep[1] + es[1] / 2, "expand-toolbar");
      delay(0.5);
    }
  }

  var results = {};
  for (var mIdx = 0; mIdx < membersCfg.length; mIdx++) {
    var cfg = membersCfg[mIdx];
    var memberName = cfg.member;
    var stopTexts = cfg.stop_texts || [];
    var stopDates = cfg.stop_dates || [];

    var gPos = gm.position(), gSz = gm.size();
    safeClick(p, gPos[0] + gSz[0] / 2, gPos[1] + gSz[1] / 2, "click-group-members");
    delay(0.7);
    var popWin = p.windows()[0];
    var sb = findEl(popWin, function (e) {
      return e.role() === "AXTextArea" && e.title() === "Search" && e.size()[0] < 300;
    }, 0);
    if (!sb) {
      safeClick(p, gPos[0] + gSz[0] / 2, gPos[1] + gSz[1] / 2, "click-group-members-retry");
      delay(0.7);
      popWin = p.windows()[0];
      sb = findEl(popWin, function (e) {
        return e.role() === "AXTextArea" && e.title() === "Search" && e.size()[0] < 300;
      }, 0);
    }
    if (!sb) {
      results[cfg.key] = { ok: false, error: "Member search box not found" };
      continue;
    }

    var sp = sb.position(), ss = sb.size();
    safeClick(p, sp[0] + ss[0] / 2, sp[1] + ss[1] / 2, "click-member-search");
    delay(0.2);
    safePasteText(app, se, p, sb, memberName, "paste-member-name");
    delay(0.6);

    var mi = findEl(popWin, function (e) {
      return e.role() === "AXStaticText" && (e.title() || "").indexOf(memberName) !== -1;
    }, 0);
    if (!mi) {
      safeKeyCode(se, p, 53, "esc-member-not-found");
      delay(0.3);
      results[cfg.key] = { ok: false, error: "Member not found: " + memberName };
      continue;
    }
    var mp = mi.position(), ms = mi.size();
    safeClick(p, mp[0] + ms[0] / 2, mp[1] + ms[1] / 2, "select-member");
    delay(0.8);

    var list = findEl(chWin, function (e) { return e.role() === "AXList" && e.title() === "Chat History"; }, 0);
    if (!list) {
      results[cfg.key] = { ok: false, error: "Chat History list not found" };
      continue;
    }
    var lp = list.position(), ls = list.size();
    var cx = lp[0] + ls[0] / 2;
    var cy = lp[1] + ls[1] / 2;

    var seen = {};
    var collected = [];
    var imgCounter = 0;
    var hit = false;
    var stale = 0;
    var prevScreen = "";

    for (var step = 0; step < maxSteps; step++) {
      var titles = list.uiElements.title();
      var vis = [];
      for (var i = 0; i < titles.length; i++) {
        var t = titles[i];
        if (!t) continue;
        vis.push(t);
        if (!seen[t]) {
          seen[t] = true;
          var entry = { title: t, image_path: null };
          for (var si = 0; si < stopTexts.length; si++) {
            if (stopTexts[si] && t.indexOf(stopTexts[si]) !== -1) hit = true;
          }
          for (var di = 0; di < stopDates.length; di++) {
            if (stopDates[di] && t.indexOf(stopDates[di]) !== -1) hit = true;
          }
          if (!hit && fetchImages && imagesDir && t.indexOf("Image ") === 0) {
            imgCounter++;
            var imgPath = imagesDir + "/" + cfg.key + "_img_" + imgCounter + ".png";
            if (captureImageFromRow(se, p, list, i, lp, ls, imgPath)) {
              entry.image_path = imgPath;
            }
          }
          collected.push(entry);
        }
      }
      if (hit) break;
      var screenKey = vis.join("||");
      if (screenKey === prevScreen) {
        stale++;
        if (stale >= 6) break;
        safeScroll(p, cx, cy, -1200);
        delay(0.5);
      } else {
        stale = 0;
        prevScreen = screenKey;
        safeScroll(p, cx, cy, -650);
        delay(0.3);
      }
    }
    results[cfg.key] = { ok: true, hit_breakpoint: hit, steps: step, items: collected };
  }

  closeExtraWindows(se, p);
  return { ok: true, results: results };
}

function fetchDM(p) {
  var w = p.windows.byName("Weixin");
  var msgList = findEl(w, function (e) { return e.role() === "AXList" && e.title() === "Messages"; }, 0);
  if (!msgList) return { ok: false, error: "Messages list not found" };
  var titles = msgList.uiElements.title().filter(Boolean);
  return { ok: true, items: titles.slice(-25) };
}

function run(argv) {
  var cfgPath = argv[0];
  var outPath = argv[1];
  var cfgText = ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(cfgPath, $.NSUTF8StringEncoding, null));
  var job = JSON.parse(cfgText);

  var app = Application.currentApplication();
  app.includeStandardAdditions = true;
  var origClipboard = null;
  try { origClipboard = app.theClipboard(); } catch (e) {}
  var se = Application("System Events");
  // macOS localized/display name is WeChat, while the running process may be
  // exposed to JXA as Weixin. Prefer the actual process name and fall back to
  // the legacy name for older installations.
  var wx;
  try { wx = Application("Weixin"); wx.activate(); }
  catch (e1) { Application("WeChat").activate(); }
  delay(0.4);
  var p = se.processes.byName("Weixin");
  if (!p.exists()) p = se.processes.byName("WeChat");

  var output = {};
  try {
    closeExtraWindows(se, p);

    for (var gIdx = 0; gIdx < job.chats.length; gIdx++) {
      var chat = job.chats[gIdx];
      var openRes = openChat(app, se, p, chat.search_query, chat.chat_name);
      if (!openRes.ok) {
        for (var m = 0; m < chat.scopes.length; m++) {
          output[chat.scopes[m].key] = { ok: false, error: openRes.error };
        }
        continue;
      }
      if (chat.type === "dm") {
        var dmRes = fetchDM(p);
        output[chat.scopes[0].key] = dmRes;
      } else {
        var grpRes = fetchGroupMembers(app, se, p, chat.chat_name, chat.scopes, job.max_steps || 80, !!job.fetch_images, job.images_dir || "");
        if (!grpRes.ok) {
          for (var m2 = 0; m2 < chat.scopes.length; m2++) {
            output[chat.scopes[m2].key] = { ok: false, error: grpRes.error };
          }
        } else {
          for (var k in grpRes.results) {
            output[k] = grpRes.results[k];
          }
        }
      }
    }
  } catch (err) {
    var msg = String(err && err.message ? err.message : err);
    for (var g2 = 0; g2 < job.chats.length; g2++) {
      var scs = job.chats[g2].scopes;
      for (var s2 = 0; s2 < scs.length; s2++) {
        if (!output[scs[s2].key]) {
          output[scs[s2].key] = { ok: false, error: msg };
        }
      }
    }
  } finally {
    if (origClipboard !== null) {
      try { app.setTheClipboardTo(origClipboard); } catch (e) {}
    }
  }

  var nsStr = $.NSString.alloc.initWithUTF8String(JSON.stringify(output, null, 2));
  nsStr.writeToFileAtomicallyEncodingError(outPath, true, $.NSUTF8StringEncoding, null);
  return "DONE";
}
'''

WEEKDAYS = {
    "Monday": 0,
    "Tuesday": 1,
    "Wednesday": 2,
    "Thursday": 3,
    "Friday": 4,
    "Saturday": 5,
    "Sunday": 6,
}

MSG_RE = re.compile(
    r"^(.*?)\s+(?:(Yesterday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2})\s+)?(\d{2}:\d{2})$",
    re.S,
)


def resolve_date(label: str | None, today: dt.date) -> str:
    if label is None:
        return today.isoformat()
    if label == "Yesterday":
        return (today - dt.timedelta(days=1)).isoformat()
    if label in WEEKDAYS:
        target_wd = WEEKDAYS[label]
        delta = (today.weekday() - target_wd) % 7
        if delta == 0:
            delta = 7
        return (today - dt.timedelta(days=delta)).isoformat()
    if "/" in label:
        mo, da = label.split("/")
        year = today.year
        candidate = dt.date(year, int(mo), int(da))
        if candidate > today:
            candidate = dt.date(year - 1, int(mo), int(da))
        return candidate.isoformat()
    if "-" in label:
        y, mo, da = label.split("-")
        return f"{int(y):04d}-{int(mo):02d}-{int(da):02d}"
    return "UNKNOWN"


def parse_group_items(raw_items: list[Any], scope_cfg: dict[str, Any], today: dt.date) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    for item in raw_items:
        if isinstance(item, dict):
            title = item.get("title", "")
            img_path = item.get("image_path")
        else:
            title = str(item)
            img_path = None
        m = MSG_RE.match(title.strip())
        if m:
            body, day_lbl, tm = m.group(1).strip(), m.group(2), m.group(3)
            date_str = resolve_date(day_lbl, today)
            parsed.append({"date": date_str, "time": tm, "body": body, "image_path": img_path})
        else:
            parsed.append({"date": "UNKNOWN", "time": "00:00", "body": title.strip(), "image_path": img_path})

    last_date = scope_cfg.get("last_date", "")
    last_time = scope_cfg.get("last_time", "")
    last_text = scope_cfg.get("last_text", "")
    last_key = f"{last_date} {last_time}"

    cut_idx = len(parsed)
    for i, msg in enumerate(parsed):
        if msg["date"] == "UNKNOWN":
            continue
        cur_key = f"{msg['date']} {msg['time']}"
        if last_text and last_text in msg["body"] and msg["date"] == last_date:
            cut_idx = i
            break
        if cur_key < last_key:
            cut_idx = i
            break

    # Reverse into chronological order (oldest first)
    return list(reversed(parsed[:cut_idx]))


def build_stop_dates(last_date: str, today: dt.date) -> list[str]:
    """Generate WeChat date label substrings that indicate we passed last_date."""
    if not last_date:
        return []
    try:
        d = dt.date.fromisoformat(last_date)
    except ValueError:
        return []
    out = [f"{d.month}/{d.day} ", f"{d.month:02d}/{d.day:02d} ", f"{d.year}-{d.month}-{d.day} "]
    # Also include 1 day earlier as safety stop
    prev = d - dt.timedelta(days=1)
    out.extend([f"{prev.month}/{prev.day} ", f"{prev.month:02d}/{prev.day:02d} "])
    delta = (today - d).days
    if delta == 1:
        out.append("Yesterday ")
    elif 2 <= delta <= 6:
        wd_name = [k for k, v in WEEKDAYS.items() if v == d.weekday()][0]
        out.append(f"{wd_name} ")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="One-command macOS WeChat Accessibility sync for Medi & 莎姐")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_FILE, help="Breakpoint state JSON path")
    parser.add_argument(
        "--scope",
        default="all",
        help="Comma-separated scope keys or 'all' (satoshi_sha,satoshi_medi,jinyan_sha,jinyan_medi,medi_dm)",
    )
    parser.add_argument("--max-steps", type=int, default=80, help="Max scroll steps per group member")
    parser.add_argument("--out", type=Path, default=None, help="Output Markdown draft path")
    parser.add_argument("--fetch-images", action="store_true", help="Click Image rows and save lossless PNGs via clipboard")
    parser.add_argument("--images-dir", type=Path, default=None, help="Directory to save fetched images")
    parser.add_argument("--save-state", action="store_true", help="Advance breakpoint state JSON to latest fetched message")
    args = parser.parse_args()

    if not args.state.exists():
        print(f"ERROR: State file not found: {args.state}", file=sys.stderr)
        return 1

    state = json.loads(args.state.read_text(encoding="utf-8"))
    scopes_map: dict[str, Any] = state["scopes"]

    if args.scope == "all":
        selected_keys = list(scopes_map.keys())
    else:
        selected_keys = [k.strip() for k in args.scope.split(",") if k.strip()]
        for k in selected_keys:
            if k not in scopes_map:
                print(f"ERROR: Unknown scope '{k}'. Valid: {', '.join(scopes_map.keys())}", file=sys.stderr)
                return 1

    today = dt.date.today()

    # Group scopes by chat_name so we only open each chat once
    chats_ordered: list[dict[str, Any]] = []
    chat_index: dict[str, dict[str, Any]] = {}
    for k in selected_keys:
        sc = scopes_map[k]
        cname = sc["chat_name"]
        if cname not in chat_index:
            entry = {
                "chat_name": cname,
                "search_query": sc["search_query"],
                "type": sc["type"],
                "scopes": [],
            }
            chat_index[cname] = entry
            chats_ordered.append(entry)
        chats_ordered_entry = chat_index[cname]
        chats_ordered_entry["scopes"].append(
            {
                "key": k,
                "member": sc["member"],
                "stop_texts": [sc.get("last_text", "")] if sc.get("last_text") else [],
                "stop_dates": build_stop_dates(sc.get("last_date", ""), today),
            }
        )

    out_path = args.out or Path(tempfile.gettempdir()) / f"wechat_sync_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
    images_dir: Path | None = None
    if args.fetch_images:
        images_dir = args.images_dir or (out_path.parent / f"{out_path.stem}_images")
        images_dir.mkdir(parents=True, exist_ok=True)

    job = {
        "chats": chats_ordered,
        "max_steps": args.max_steps,
        "fetch_images": args.fetch_images,
        "images_dir": str(images_dir) if images_dir else "",
    }

    with tempfile.TemporaryDirectory() as td:
        jxa_path = Path(td) / "wechat_ax.js"
        cfg_path = Path(td) / "job.json"
        res_path = Path(td) / "result.json"
        jxa_path.write_text(JXA_SCRIPT, encoding="utf-8")
        cfg_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")

        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", str(jxa_path), str(cfg_path), str(res_path)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            print(f"ERROR: JXA failed (code {proc.returncode}):\n{proc.stderr}", file=sys.stderr)
            return 2
        raw_results = json.loads(res_path.read_text(encoding="utf-8"))

    md_lines = [
        f"# 微信同步抓取草稿（{dt.datetime.now().strftime('%Y-%m-%d %H:%M')}）",
        "",
        "## 核验摘要",
        "",
    ]

    total_new = 0
    for k in selected_keys:
        sc = scopes_map[k]
        res = raw_results.get(k, {})
        if not res.get("ok"):
            md_lines.append(f"- **{sc['chat_name']}／{sc['member']}**：抓取失败 — `{res.get('error', 'unknown')}`")
            continue

        if sc["type"] == "dm":
            items = res.get("items", [])
            last_text = sc.get("last_text", "")
            # Check if there are lines after last_text
            idx = -1
            for i, line in enumerate(items):
                if last_text and last_text in line:
                    idx = i
            after = items[idx + 1 :] if idx != -1 else items[-5:]
            md_lines.append(
                f"- **{sc['chat_name']}（私聊）**：最近可见 {len(items)} 条（断点文本后有 {len(after)} 条，需人工确认是否本人回复）"
            )
            if after:
                md_lines.append("")
                md_lines.append(f"## {sc['chat_name']}（私聊断点后可见条目）")
                md_lines.append("")
                for line in after:
                    md_lines.append(f"- {line}")
                md_lines.append("")
            continue

        new_msgs = parse_group_items(res.get("items", []), sc, today)
        total_new += len(new_msgs)
        if new_msgs:
            latest = new_msgs[-1]
            md_lines.append(
                f"- **{sc['chat_name']}／{sc['member']}**：新增 **{len(new_msgs)}** 条（最新 `{latest['date']} {latest['time']}`，命中断点={res.get('hit_breakpoint')}）"
            )
            if args.save_state:
                sc["last_date"] = latest["date"]
                sc["last_time"] = latest["time"]
                sc["last_text"] = latest["body"].splitlines()[0][:60]
        else:
            md_lines.append(
                f"- **{sc['chat_name']}／{sc['member']}**：无新增（断点仍为 `{sc['last_date']} {sc['last_time']}`）"
            )

    # Append detailed chronological sections for groups with new messages
    for k in selected_keys:
        sc = scopes_map[k]
        if sc["type"] == "dm":
            continue
        res = raw_results.get(k, {})
        if not res.get("ok"):
            continue
        new_msgs = parse_group_items(res.get("items", []), sc, today)
        if not new_msgs:
            continue
        cur_date = None
        for msg in new_msgs:
            if msg["date"] != cur_date:
                cur_date = msg["date"]
                md_lines.extend(["", f"## {cur_date}｜{sc['chat_name']}｜{sc['member']}", ""])
            body = msg["body"]
            img_path = msg.get("image_path")
            if img_path and Path(img_path).exists():
                # Rename image to clean date-time name
                ts_name = f"{msg['date'].replace('-', '')}-{msg['time'].replace(':', '')}-{Path(img_path).stem.split('_')[-1]}.png"
                final_img = Path(img_path).with_name(ts_name)
                if not final_img.exists():
                    Path(img_path).rename(final_img)
                md_lines.append(f"- **{msg['time']}** ![Image]({final_img})")
            elif "\n" in body:
                md_lines.append(f"- **{msg['time']}**")
                md_lines.append("  ```text")
                for b_line in body.splitlines():
                    md_lines.append(f"  {b_line}")
                md_lines.append("  ```")
            else:
                md_lines.append(f"- **{msg['time']}** {body}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    if args.save_state and total_new > 0:
        state["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        args.state.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"Sync finished. Total new group messages: {total_new}")
    print(f"Draft written to: {out_path}")
    for line in md_lines[3 : 3 + len(selected_keys)]:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
