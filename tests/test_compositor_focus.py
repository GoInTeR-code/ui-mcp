#!/usr/bin/env python3
"""Regression test for native-Wayland focus detection (no real compositor needed).

A tiny UNIX socket imitates driftwm's IPC: it expects `"State"\\n` and replies
with the same JSON shape. The test checks that `_compositor_focus()` returns the
focused window and ignores unfocused ones.

Run in any environment (a graphical session is not required):

    python tests/test_compositor_focus.py
"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backends import linux_atspi  # noqa: E402

REPLY = {
    "Ok": {
        "State": {
            "windows": [
                {"pid": 111, "app_id": "nwg-dock", "title": "", "is_focused": False},
                {"pid": 222, "app_id": "firefox", "title": "Example", "is_focused": True},
            ]
        }
    }
}


def _serve(sock_path: str, payload: dict, seen: list[bytes]) -> None:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(sock_path)
    server.listen(1)
    try:
        conn, _ = server.accept()
        with conn:
            seen.append(conn.recv(64))
            conn.sendall(json.dumps(payload).encode() + b"\n")
    finally:
        server.close()


def main() -> int:
    with tempfile.TemporaryDirectory() as runtime:
        display = "wayland-test"
        directory = Path(runtime) / "driftwm"
        directory.mkdir()
        sock_path = str(directory / f"ipc-{display}.sock")
        seen: list[bytes] = []
        thread = threading.Thread(target=_serve, args=(sock_path, REPLY, seen), daemon=True)
        thread.start()
        while not os.path.exists(sock_path):
            pass

        old_runtime = os.environ.get("XDG_RUNTIME_DIR")
        old_display = os.environ.get("WAYLAND_DISPLAY")
        old_sway = os.environ.pop("SWAYSOCK", None)
        old_hypr = os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
        os.environ["XDG_RUNTIME_DIR"] = runtime
        os.environ["WAYLAND_DISPLAY"] = display
        try:
            focus = linux_atspi._compositor_focus()
        finally:
            thread.join(timeout=2)
            if old_runtime is None:
                os.environ.pop("XDG_RUNTIME_DIR", None)
            else:
                os.environ["XDG_RUNTIME_DIR"] = old_runtime
            if old_display is None:
                os.environ.pop("WAYLAND_DISPLAY", None)
            else:
                os.environ["WAYLAND_DISPLAY"] = old_display
            if old_sway is not None:
                os.environ["SWAYSOCK"] = old_sway
            if old_hypr is not None:
                os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = old_hypr

    if seen and seen[0] != b'"State"\n':
        print(f"FAIL: unexpected request {seen[0]!r}")
        return 1
    expected = {"pid": 222, "title": "Example", "app": "firefox", "backend": "driftwm"}
    if focus != expected:
        print(f"FAIL: focus={focus!r}, expected {expected!r}")
        return 1
    print("ok: driftwm IPC focus parsed correctly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
