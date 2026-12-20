#!/usr/bin/env python3
"""Visual (built-in WeChat Ctrl+Cmd+A) automated capture for Medi & 莎姐.

Works even when macOS WeChat 4.1.x hides its Qt Accessibility tree (entire=0/5)
AND sets NSWindowSharingNone (blocking system screencapture / iShot).

Uses WeChat's own Ctrl+Cmd+A screenshot overlay (drag Chat History rect -> Return
to clipboard -> NSPasteboard lossless PNG), strictly read-only with frontmost
focus guard and clipboard restoration.

Usage:
  python3 .agents/skills/investment/scripts/sync_wechat_visual.py --scope satoshi_sha --pages 4
  python3 .agents/skills/investment/scripts/sync_wechat_visual.py --scope satoshi_sha,jinyan_sha --pages 3
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_STATE_FILE = REPO_ROOT / "investment" / "Medi_and_莎姐" / ".wechat_sync_state.json"

JXA_VISUAL = r'''
ObjC.import("CoreGraphics");
ObjC.import("AppKit");
ObjC.import("Foundation");

function assertWeChatFrontmost(p, ctx) {
  if (!p.frontmost()) {
    throw new Error("USER_FOCUS_CHANGED: WeChat lost focus during " + ctx + "; aborted safely");
  }
}

function safeClick(p, x, y, ctx) {
  assertWeChatFrontmost(p, ctx || "click");
  var pt = $.CGPointMake(x, y);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventMouseMoved, pt, $.kCGMouseButtonLeft));
  delay(0.04);
  assertWeChatFrontmost(p, (ctx || "click") + "-down");
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventLeftMouseDown, pt, $.kCGMouseButtonLeft));
  delay(0.04);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventLeftMouseUp, pt, $.kCGMouseButtonLeft));
}

function safeScroll(p, x, y, dy) {
  assertWeChatFrontmost(p, "scroll");
  var pt = $.CGPointMake(x, y);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventMouseMoved, pt, $.kCGMouseButtonLeft));
  delay(0.03);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateScrollWheelEvent(null, $.kCGScrollEventUnitPixel, 1, dy));
}

function safeDrag(p, x1, y1, x2, y2, ctx) {
  assertWeChatFrontmost(p, ctx || "drag");
  var p1 = $.CGPointMake(x1, y1);
  var p2 = $.CGPointMake(x2, y2);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventMouseMoved, p1, $.kCGMouseButtonLeft));
  delay(0.06);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventLeftMouseDown, p1, $.kCGMouseButtonLeft));
  delay(0.06);
  for (var i = 1; i <= 5; i++) {
    var pt = $.CGPointMake(x1 + (x2 - x1) * i / 5, y1 + (y2 - y1) * i / 5);
    $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventLeftMouseDragged, pt, $.kCGMouseButtonLeft));
    delay(0.035);
  }
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventLeftMouseUp, p2, $.kCGMouseButtonLeft));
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

function saveClipboardPng(outPath) {
  var pb = $.NSPasteboard.generalPasteboard;
  var pngData = pb.dataForType($.NSPasteboardTypePNG);
  if (pngData && !pngData.isNil()) return !!pngData.writeToFileAtomically(outPath, true);
  var tiffData = pb.dataForType($.NSPasteboardTypeTIFF);
  if (tiffData && !tiffData.isNil()) {
    var rep = $.NSBitmapImageRep.imageRepWithData(tiffData);
    if (rep && !rep.isNil()) {
      var conv = rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $({}));
      if (conv && !conv.isNil()) return !!conv.writeToFileAtomically(outPath, true);
    }
  }
  return false;
}

function captureRectWithWeChat(se, p, x1, y1, x2, y2, outPath) {
  assertWeChatFrontmost(p, "capture-start");
  var pb = $.NSPasteboard.generalPasteboard;
  pb.clearContents;
  safeKeystroke(se, p, "a", { using: ["control down", "command down"] }, "trigger-screenshot");
  delay(0.65);
  safeDrag(p, x1, y1, x2, y2, "drag-screenshot");
  delay(0.35);
  safeKeyCode(se, p, 36, "confirm-screenshot"); // Return
  delay(0.55);
  var ok = saveClipboardPng(outPath);
  if (!ok) {
    safeKeyCode(se, p, 53, "cancel-screenshot"); // Esc fallback
    delay(0.2);
  }
  return ok;
}

function closeExtraWindows(se, p) {
  for (var guard = 0; guard < 5; guard++) {
    var wins = p.windows();
    if (wins.length <= 1) break;
    var closed = false;
    for (var k = 0; k < wins.length; k++) {
      var t = "";
      try { t = wins[k].title() || ""; } catch (e) {}
      if (t !== "Weixin") {
        if (t.indexOf("Chat history") !== -1) {
          try { wins[k].actions.byName("AXRaise").perform(); } catch (e) {}
          delay(0.15);
          safeKeystroke(se, p, "w", { using: "command down" }, "close-chat-history");
        } else {
          safeKeyCode(se, p, 53, "close-popup");
        }
        delay(0.35);
        closed = true;
        break;
      }
    }
    if (!closed) break;
  }
}

function openChatAndHistory(app, se, p, expectedChatName) {
  // Ensure Chats view is active
  try { p.menuBars[0].menuBarItems.byName("Window").menus[0].menuItems.byName("Chats").click(); } catch (e) {}
  delay(0.45);

  // Use Cmd+F to focus Search, paste exact chat name, press Return
  safeKeystroke(se, p, "f", { using: "command down" }, "focus-search");
  delay(0.4);
  safeKeystroke(se, p, "a", { using: "command down" }, "select-search");
  delay(0.1);
  app.setTheClipboardTo(expectedChatName);
  delay(0.1);
  safeKeystroke(se, p, "v", { using: "command down" }, "paste-chat-name");
  delay(0.9);
  safeKeyCode(se, p, 36, "open-chat-return");
  delay(0.75);

  // Locate main Weixin window geometry and click Chat History icon (top-right: W - 127, Y + 26)
  var mainWin = p.windows.byName("Weixin");
  var wp = mainWin.position(), ws = mainWin.size();
  // Account for non-fullscreen titlebar offset if window Y > 0
  var iconY = wp[1] === 0 ? 26 : (wp[1] + 31);
  safeClick(p, wp[0] + ws[0] - 127, iconY, "click-chat-history");
  delay(1.4);

  // Find Chat history window and verify its title matches expectedChatName
  var chWin = null;
  var wins = p.windows();
  for (var k = 0; k < wins.length; k++) {
    var t = "";
    try { t = wins[k].title() || ""; } catch (e) {}
    if (t.indexOf("Chat history") !== -1) {
      chWin = wins[k];
      break;
    }
  }
  if (!chWin) {
    return { ok: false, error: "Chat history window did not open" };
  }
  var chTitle = chWin.title() || "";
  if (chTitle.indexOf(expectedChatName) === -1) {
    closeExtraWindows(se, p);
    return { ok: false, error: "Chat title mismatch: expected=" + expectedChatName + " got=" + chTitle };
  }
  return { ok: true, chWin: chWin, chTitle: chTitle };
}

function captureMemberPages(app, se, p, chWin, memberName, outDir, prefix, pages, scrollPx, skipPages) {
  var cp = chWin.position(), cs = chWin.size();
  var x = cp[0], y = cp[1], w = cs[0], h = cs[1];

  // Expand filter toolbar ('>' at x + w - 30, y + 118)
  safeClick(p, x + w - 30, y + 118, "expand-toolbar");
  delay(0.45);

  // Click 'Group Members' (shifted into x + w - 95, y + 118)
  safeClick(p, x + w - 95, y + 118, "click-group-members");
  delay(0.7);

  // Member search box in popover (x + w - 130, y + 160)
  safeClick(p, x + w - 130, y + 160, "click-member-search");
  delay(0.25);
  safeKeystroke(se, p, "a", { using: "command down" }, "select-member-search");
  delay(0.1);
  app.setTheClipboardTo(memberName);
  delay(0.1);
  safeKeystroke(se, p, "v", { using: "command down" }, "paste-member-name");
  delay(0.7);

  // Click first filtered member row (x + w - 130, y + 215)
  safeClick(p, x + w - 130, y + 215, "select-member-row");
  delay(0.85);

  var skip = skipPages || 0;
  for (var sp = 0; sp < skip; sp++) {
    safeScroll(p, x + 120, y + h - 100, -Math.abs(scrollPx || 380));
    delay(0.18);
  }
  if (skip > 0) delay(0.6);

  var savedFiles = [];
  for (var pg = 1; pg <= pages; pg++) {
    var pgNum = skip + pg;
    var fname = outDir + "/" + prefix + "_p" + (pgNum < 10 ? "0" + pgNum : "" + pgNum) + ".png";
    // Capture message list region (below filter bar: y + 140 to y + h - 4)
    var ok = captureRectWithWeChat(se, p, x + 2, y + 140, x + w - 2, y + h - 4, fname);
    if (ok) {
      savedFiles.push(fname);
    }
    if (pg < pages) {
      // Wait for WeChat "Added to clipboard" toast to disappear and scroll near left edge
      delay(1.8);
      safeScroll(p, x + 120, y + h - 100, -Math.abs(scrollPx || 380));
      delay(0.5);
    }
  }
  return { ok: true, files: savedFiles };
}

function run(argv) {
  var cfgPath = argv[0];
  var outPath = argv[1];
  var job = JSON.parse(ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(cfgPath, $.NSUTF8StringEncoding, null)));

  var app = Application.currentApplication();
  app.includeStandardAdditions = true;
  var origClipboard = null;
  try { origClipboard = app.theClipboard(); } catch (e) {}

  var se = Application("System Events");
  Application("WeChat").activate();
  delay(1.2);
  var p = se.processes.byName("WeChat");
  p.frontmost = true;
  delay(0.5);

  var output = {};
  try {
    closeExtraWindows(se, p);
    for (var i = 0; i < job.chats.length; i++) {
      var chat = job.chats[i];
      var opened = openChatAndHistory(app, se, p, chat.chat_name);
      if (!opened.ok) {
        for (var j = 0; j < chat.scopes.length; j++) {
          output[chat.scopes[j].key] = { ok: false, error: opened.error };
        }
        continue;
      }
      for (var m = 0; m < chat.scopes.length; m++) {
        var sc = chat.scopes[m];
        var res = captureMemberPages(app, se, p, opened.chWin, sc.member, job.out_dir, sc.key, job.pages || 3, job.scroll_px || 380, job.skip_pages || 0);
        res.chat_title = opened.chTitle;
        output[sc.key] = res;
      }
      closeExtraWindows(se, p);
      delay(0.3);
    }
  } catch (err) {
    var msg = String(err && err.message ? err.message : err);
    for (var i2 = 0; i2 < job.chats.length; i2++) {
      var scs = job.chats[i2].scopes;
      for (var j2 = 0; j2 < scs.length; j2++) {
        if (!output[scs[j2].key]) output[scs[j2].key] = { ok: false, error: msg };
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


def dedup_identical_tail(files: list[str]) -> list[str]:
    """Drop trailing pages that are byte-identical to the previous page (hit bottom)."""
    kept: list[str] = []
    prev_hash = None
    for f in files:
        p = Path(f)
        if not p.exists():
            continue
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        if h == prev_hash:
            p.unlink(missing_ok=True)
            continue
        kept.append(f)
        prev_hash = h
    return kept


def main() -> int:
    parser = argparse.ArgumentParser(description="Visual WeChat Ctrl+Cmd+A automated capture")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_FILE, help="Breakpoint state JSON")
    parser.add_argument(
        "--scope",
        default="satoshi_sha",
        help="Comma-separated group scopes (satoshi_sha,satoshi_medi,jinyan_sha,jinyan_medi)",
    )
    parser.add_argument("--pages", type=int, default=3, help="Number of scrolled pages to capture per member")
    parser.add_argument("--skip-pages", type=int, default=0, help="Number of pages to scroll past before capturing")
    parser.add_argument("--scroll", type=int, default=380, help="Scroll step in pixels per page (default 380 for overlap)")
    parser.add_argument("--out-dir", type=Path, default=None, help="Directory to save captured PNGs")
    args = parser.parse_args()

    state = json.loads(args.state.read_text(encoding="utf-8"))
    scopes_map: dict[str, Any] = state["scopes"]
    selected = [k.strip() for k in args.scope.split(",") if k.strip()]

    chats_ordered: list[dict[str, Any]] = []
    chat_idx: dict[str, dict[str, Any]] = {}
    for k in selected:
        if k not in scopes_map:
            print(f"ERROR: Unknown scope '{k}'", file=sys.stderr)
            return 1
        sc = scopes_map[k]
        if sc["type"] != "group":
            print(f"SKIP: DM scope '{k}' not handled by group Chat History capture", file=sys.stderr)
            continue
        cname = sc["chat_name"]
        if cname not in chat_idx:
            entry = {"chat_name": cname, "scopes": []}
            chat_idx[cname] = entry
            chats_ordered.append(entry)
        chat_idx[cname]["scopes"].append({"key": k, "member": sc["member"]})

    out_dir = args.out_dir or (
        REPO_ROOT / "investment" / "Medi_and_莎姐" / f".visual_sync_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}"
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    job = {"chats": chats_ordered, "pages": args.pages, "skip_pages": args.skip_pages, "scroll_px": args.scroll, "out_dir": str(out_dir)}

    with tempfile.TemporaryDirectory() as td:
        jxa_path = Path(td) / "wechat_visual.js"
        cfg_path = Path(td) / "job.json"
        res_path = Path(td) / "res.json"
        jxa_path.write_text(JXA_VISUAL, encoding="utf-8")
        cfg_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")

        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", str(jxa_path), str(cfg_path), str(res_path)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            print(f"ERROR: JXA failed ({proc.returncode}):\n{proc.stderr}", file=sys.stderr)
            return 2
        results = json.loads(res_path.read_text(encoding="utf-8"))

    print(f"Visual capture finished. Output dir: {out_dir}")
    for k, res in results.items():
        if not res.get("ok"):
            print(f"- {k}: FAILED — {res.get('error')}")
            continue
        files = dedup_identical_tail(res.get("files", []))
        print(f"- {k} ({res.get('chat_title', '')}): captured {len(files)} page(s)")
        for f in files:
            print(f"  * {f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
