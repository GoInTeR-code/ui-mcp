#!/usr/bin/env python3
"""ui-stream: optional frame capture for agents that want visual verification.

Works on Linux (Wayland portal or X11), Windows and macOS. It writes:

    $UI_STREAM_DIR/frame.jpg    latest frame (JPEG, max width 960 px)
    $UI_STREAM_DIR/prev.jpg     previous frame
    $UI_STREAM_DIR/stream.json  state: seq, fps, changed_ratio, changed_bbox, ...

The MCP server never captures anything itself; `stream_status()` only reads
`stream.json`. This keeps the default Accessibility-only mode fast and makes
the visual channel strictly opt-in.

Usage:
    python stream/stream.py            # run forever (interval 0.2 s)
    python stream/stream.py --once     # capture one frame and exit
    python stream/stream.py --probe    # show the selected capture backend

Environment:
    UI_STREAM_DIR          output directory (default: <platform temp>/ui-mcp-stream)
    UI_STREAM_INTERVAL     seconds between frames (default: 0.2)
    UI_STREAM_MONITOR      monitor index for mss, 0 = all monitors (default: 0)
    UI_STREAM_MAX_WIDTH    downscale width (default: 960)
    UI_STREAM_CURSOR_FILE  optional cursor position file "X Y" (default:
                           <platform temp>/ui-mcp-cursor.pos)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

try:
    import capture
except ImportError:  # embedded Python / zipapp: no script dir on sys.path
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import capture

TARGET_WIDTH = int(os.environ.get("UI_STREAM_MAX_WIDTH", "960")) or 960
DIFF_SIZE = (96, 60)      # small grid for a cheap perceptual diff
DIFF_THRESHOLD = 12       # mean brightness delta that marks a cell as changed
CHANGED_RATIO_MIN = 0.002

OUT_DIR = os.environ.get(
    "UI_STREAM_DIR", os.path.join(tempfile.gettempdir(), "ui-mcp-stream")
)
FRAME = os.path.join(OUT_DIR, "frame.jpg")
PREV = os.path.join(OUT_DIR, "prev.jpg")
STATE = os.path.join(OUT_DIR, "stream.json")
CURSOR_FILE = os.environ.get(
    "UI_STREAM_CURSOR_FILE", os.path.join(tempfile.gettempdir(), "ui-mcp-cursor.pos")
)

_state = {"ok": False, "seq": 0, "frames": 0, "started": time.time(), "fps_avg": 0.0}
_recent: list[dict] = []  # last noticeable changes: {ts, ratio, bbox}


def _resample():
    from PIL import Image

    return getattr(Image, "Resampling", Image).BILINEAR


def _diff_bbox(a, b) -> tuple[float, list[int] | None]:
    from PIL import ImageChops

    ga = a.convert("L").resize(DIFF_SIZE)
    gb = b.convert("L").resize(DIFF_SIZE)
    delta = ImageChops.difference(ga, gb)
    pixels = delta.tobytes()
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
    native = capture.cursor_position()
    if native is not None:
        return native
    try:
        with open(CURSOR_FILE, encoding="utf-8") as handle:
            x, y = handle.read().split()[:2]
        return {"x": int(x), "y": int(y)}
    except Exception:
        return None


def capture_once() -> dict:
    from PIL import Image

    started = time.time()
    img, source = capture.grab()

    if TARGET_WIDTH and img.width > TARGET_WIDTH:
        height = round(img.height * TARGET_WIDTH / img.width)
        small = img.resize((TARGET_WIDTH, height), _resample())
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
        try:
            os.replace(FRAME, PREV)
        except OSError:
            pass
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
        "source": source,
        "platform": capture.PLATFORM,
    }
    with open(STATE + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False)
    os.replace(STATE + ".tmp", STATE)
    _state["ok"] = True
    return state


def _select_backend(name: str):
    name = (name or "auto").strip().lower()
    if name in ("auto", ""):
        return capture.grab
    if name == "mss":
        return lambda: (capture._grab_mss(), f"mss ({capture.PLATFORM})")
    if name == "portal":
        return lambda: (capture._grab_portal(), "xdg-desktop-portal Screenshot")
    if name in ("screencapture", "macos-cli"):
        return lambda: (capture._grab_macos_cli(), "screencapture (macOS)")
    raise SystemExit(f"unknown backend: {name} (use auto|portal|mss|screencapture)")


def main() -> int:
    backend_name = os.environ.get("UI_STREAM_BACKEND", "auto")
    args = sys.argv[1:]
    for i, arg in enumerate(args):
        if arg.startswith("--backend="):
            backend_name = arg.split("=", 1)[1]
        elif arg == "--backend" and i + 1 < len(args):
            backend_name = args[i + 1]
    capture.grab = _select_backend(backend_name) if backend_name != "auto" else capture.grab

    if "--probe" in sys.argv:
        info = capture.describe()
        info["selected_backend"] = backend_name
        print(json.dumps(info, indent=2))
        return 0
    os.makedirs(OUT_DIR, exist_ok=True)
    interval = float(os.environ.get("UI_STREAM_INTERVAL", "0.2"))
    once = "--once" in sys.argv
    exit_code = 0
    while True:
        try:
            state = capture_once()
            print(
                f"seq={state['seq']} {state['capture_ms']}ms fps={state['fps_avg']} "
                f"changed={state['changed_ratio']} bbox={state['changed_bbox']} "
                f"source={state['source']}",
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[ui-stream] error: {exc}", file=sys.stderr, flush=True)
            _state["ok"] = False
            exit_code = 1
            try:
                with open(STATE, "w", encoding="utf-8") as handle:
                    json.dump(
                        {
                            "ok": False,
                            "error": str(exc),
                            "platform": capture.PLATFORM,
                            "ts_unix": time.time(),
                        },
                        handle,
                    )
            except OSError:
                pass
        if once:
            return exit_code
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
