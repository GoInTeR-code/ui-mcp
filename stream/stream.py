#!/usr/bin/env python3
"""ui-stream: optional frame capture for agents that want visual verification.

Captures the screen through the XDG desktop portal (Screenshot) and writes:

    $UI_STREAM_DIR/frame.jpg    latest frame (JPEG, max width 960 px)
    $UI_STREAM_DIR/prev.jpg     previous frame
    $UI_STREAM_DIR/stream.json  state: seq, fps, changed_ratio, changed_bbox, ...

The MCP server never captures anything itself; `stream_status()` only reads
`stream.json`. This keeps the default Accessibility-only mode fast and makes
the visual channel strictly opt-in.

Usage:
    python stream/stream.py            # run forever (interval 0.2 s)
    python stream/stream.py --once     # capture one frame and exit

Environment:
    UI_STREAM_DIR          output directory (default: <platform temp>/ui-mcp-stream)
    UI_STREAM_INTERVAL     seconds between frames (default: 0.2)
    UI_STREAM_CURSOR_FILE  optional cursor position file "X Y" (default:
                           <platform temp>/ui-mcp-cursor.pos)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import urllib.parse

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
from PIL import Image, ImageChops

OUT_DIR = os.environ.get(
    "UI_STREAM_DIR", os.path.join(tempfile.gettempdir(), "ui-mcp-stream")
)
FRAME = os.path.join(OUT_DIR, "frame.jpg")
PREV = os.path.join(OUT_DIR, "prev.jpg")
STATE = os.path.join(OUT_DIR, "stream.json")
CURSOR_FILE = os.environ.get(
    "UI_STREAM_CURSOR_FILE", os.path.join(tempfile.gettempdir(), "ui-mcp-cursor.pos")
)

TARGET_WIDTH = 960
DIFF_SIZE = (96, 60)      # small grid for a cheap perceptual diff
DIFF_THRESHOLD = 12       # mean brightness delta that marks a cell as changed
CHANGED_RATIO_MIN = 0.002

_state = {"ok": False, "seq": 0, "frames": 0, "started": time.time(), "fps_avg": 0.0}
_recent: list[dict] = []  # last noticeable changes: {ts, ratio, bbox}


def _portal_screenshot(timeout: float = 5.0) -> str:
    """Ask xdg-desktop-portal for a screenshot, return the local PNG path."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    token = f"uistream{os.getpid()}_{int(time.time() * 1000) % 1000000}"
    loop = GLib.MainLoop()
    result: dict = {}

    def on_response(_conn, _sender, path, _iface, _name, params, *_user_data):
        if token not in path:
            return
        code, data = params.unpack()
        result["code"] = code
        result["uri"] = data.get("uri")
        loop.quit()

    sub = bus.signal_subscribe(
        "org.freedesktop.portal.Desktop",
        "org.freedesktop.portal.Request",
        "Response",
        None,
        None,
        Gio.DBusSignalFlags.NONE,
        on_response,
    )
    try:
        bus.call_sync(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Screenshot",
            "Screenshot",
            GLib.Variant(
                "(sa{sv})",
                (
                    "",
                    {
                        "interactive": GLib.Variant("b", False),
                        "handle_token": GLib.Variant("s", token),
                    },
                ),
            ),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
        )
        GLib.timeout_add(int(timeout * 1000), lambda: (loop.quit(), False)[1])
        loop.run()
    finally:
        bus.signal_unsubscribe(sub)

    if result.get("code") != 0 or not result.get("uri"):
        raise RuntimeError(f"portal screenshot failed: {result}")
    return urllib.parse.unquote(result["uri"].replace("file://", "", 1))


def _diff_bbox(a: Image.Image, b: Image.Image) -> tuple[float, list[int] | None]:
    ga = a.convert("L").resize(DIFF_SIZE)
    gb = b.convert("L").resize(DIFF_SIZE)
    delta = ImageChops.difference(ga, gb)
    pixels = list(delta.getdata())
    w, h = DIFF_SIZE
    changed = 0
    x0, y0, x1, y1 = w, h, -1, -1
    for i, value in enumerate(pixels):
        if value >= DIFF_THRESHOLD:
            changed += 1
            x, y = i % w, i // w
            x0, y0 = min(x0, x), min(y0, y)
            x1, y1 = max(x1, x), max(y1, y)
    ratio = changed / float(w * h)
    if x1 < 0 or ratio < CHANGED_RATIO_MIN:
        return ratio, None
    sx = a.width / w
    sy = a.height / h
    return ratio, [int(x0 * sx), int(y0 * sy), int((x1 + 1) * sx), int((y1 + 1) * sy)]


def _read_cursor() -> dict | None:
    try:
        with open(CURSOR_FILE, encoding="utf-8") as handle:
            x, y = handle.read().split()[:2]
        return {"x": int(x), "y": int(y)}
    except Exception:
        return None


def capture_once() -> dict:
    started = time.time()
    png = _portal_screenshot()
    img = Image.open(png).convert("RGB")
    try:
        os.unlink(png)
    except OSError:
        pass

    if img.width > TARGET_WIDTH:
        height = round(img.height * TARGET_WIDTH / img.width)
        small = img.resize((TARGET_WIDTH, height), Image.BILINEAR)
    else:
        small = img

    prev_img = None
    if os.path.exists(FRAME):
        try:
            prev_img = Image.open(FRAME).convert("RGB")
        except Exception:
            prev_img = None

    ratio, bbox = (0.0, None)
    if prev_img is not None and prev_img.size == small.size:
        ratio, bbox = _diff_bbox(prev_img, small)
        if bbox is not None:
            _recent.append(
                {"ts": round(time.time(), 3), "ratio": round(ratio, 4), "bbox": bbox}
            )
            del _recent[:-8]
            _state["last_change"] = round(time.time(), 3)

    tmp = FRAME + ".tmp"
    small.save(tmp, "JPEG", quality=70, optimize=False)
    if prev_img is not None and os.path.exists(FRAME):
        os.replace(FRAME, PREV)
    os.replace(tmp, FRAME)

    now = time.time()
    _state["seq"] += 1
    _state["frames"] += 1
    elapsed = now - _state["started"]
    _state["fps_avg"] = round(_state["frames"] / elapsed, 2) if elapsed > 0 else 0.0

    state = {
        "ok": True,
        "seq": _state["seq"],
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "ts_unix": round(now, 3),
        "capture_ms": int((now - started) * 1000),
        "fps_avg": _state["fps_avg"],
        "width": small.width,
        "height": small.height,
        "screen": [img.width, img.height],
        "changed_ratio": round(ratio, 4),
        "changed_bbox": bbox,
        "frame": FRAME,
        "prev": PREV if prev_img is not None else None,
        "cursor": _read_cursor(),
        "last_change": _state.get("last_change"),
        "recent_changes": _recent[-5:],
        "source": "xdg-desktop-portal Screenshot",
    }
    with open(STATE + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False)
    os.replace(STATE + ".tmp", STATE)
    return state


def main() -> int:
    os.makedirs(OUT_DIR, exist_ok=True)
    interval = float(os.environ.get("UI_STREAM_INTERVAL", "0.2"))
    once = "--once" in sys.argv
    while True:
        try:
            state = capture_once()
            print(
                f"seq={state['seq']} {state['capture_ms']}ms fps={state['fps_avg']} "
                f"changed={state['changed_ratio']} bbox={state['changed_bbox']}",
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[ui-stream] error: {exc}", file=sys.stderr, flush=True)
            _state["ok"] = False
            try:
                with open(STATE, "w", encoding="utf-8") as handle:
                    json.dump(
                        {"ok": False, "error": str(exc), "ts_unix": time.time()}, handle
                    )
            except OSError:
                pass
        if once:
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
