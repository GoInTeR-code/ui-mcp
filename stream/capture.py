"""Platform capture adapters for ui-stream.

Every adapter returns ``(PIL.Image, source_label)`` in RGB. The rest of the
pipeline (resize, perceptual diff, JPEG, stream.json) is shared and identical
on all platforms.

Linux
    Wayland  -> xdg-desktop-portal ``org.freedesktop.portal.Screenshot`` (PyGObject),
                because plain X11 grabs cannot see native Wayland surfaces.
    X11      -> ``mss`` (fast BitBlt/GDI-style grab).
Windows
    ``mss`` over GDI; works on Windows 7+ without extra system services.
macOS
    ``mss`` over CoreGraphics. The terminal/agent running the service needs
    Screen Recording permission (System Settings -> Privacy & Security).

``mss`` is a ctypes-only package, so the Windows and macOS paths have no
native build step. On macOS there is no cursor read; on Windows the cursor is
read with ``GetCursorPos``.
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
import urllib.parse

PLATFORM = (
    "windows"
    if sys.platform.startswith("win")
    else "macos"
    if sys.platform == "darwin"
    else "linux"
)

MONITOR = int(os.environ.get("UI_STREAM_MONITOR", "0"))
MAX_WIDTH = int(os.environ.get("UI_STREAM_MAX_WIDTH", "0")) or None


# ---------------------------------------------------------------- helpers ---
def _pil():
    from PIL import Image

    return Image


def _grab_mss() -> "object":
    import mss

    factory = getattr(mss, "MSS", None) or mss.mss
    with factory() as sct:
        monitor = sct.monitors[MONITOR]
        raw = sct.grab(monitor)
    Image = _pil()
    # mss returns BGRA; "BGRX" drops alpha without a second copy.
    return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")


def _portal_screenshot(timeout: float = 5.0) -> str:
    """Ask xdg-desktop-portal for a screenshot, return the local PNG path."""
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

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


def _grab_portal():
    path = _portal_screenshot()
    Image = _pil()
    try:
        img = Image.open(path).convert("RGB")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    return img


def _grab_macos_cli():
    """Use the built-in `screencapture` tool (present on every macOS)."""
    import subprocess
    import tempfile

    handle, path = tempfile.mkstemp(suffix=".jpg", prefix="ui-stream-")
    os.close(handle)
    cmd = ["screencapture", "-x", "-t", "jpg"]
    if MONITOR > 0:
        cmd += ["-D", str(MONITOR)]
    cmd.append(path)
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=20)
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(detail or f"screencapture exited {proc.returncode}")
        return _pil().open(path).convert("RGB")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ------------------------------------------------------------------ public ---
def grab() -> tuple["object", str]:
    """Return ``(RGB image, source label)`` for the current platform."""
    if PLATFORM == "linux":
        wayland = bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get(
            "XDG_SESSION_TYPE", ""
        ).lower() == "wayland"
        portal_error = None
        if wayland:
            try:
                return _grab_portal(), "xdg-desktop-portal Screenshot"
            except Exception as exc:  # noqa: BLE001 - fall back to X11 grab
                portal_error = exc
        try:
            return _grab_mss(), "mss (X11)"
        except Exception as exc:  # noqa: BLE001
            detail = f"; portal: {portal_error}" if portal_error else ""
            raise RuntimeError(
                f"no usable capture backend ({exc}){detail}. "
                "On Wayland install PyGObject and xdg-desktop-portal"
                + (" (python3-gi on Debian/Ubuntu)" if not portal_error else "")
            ) from None

    if PLATFORM == "windows":
        return _grab_mss(), "mss (Windows GDI)"

    # macOS: the built-in CLI is the most stable path across OS versions;
    # mss/CoreGraphics is the fallback when the CLI is unavailable (e.g. a
    # stripped-down environment).
    cli_error = None
    try:
        return _grab_macos_cli(), "screencapture (macOS)"
    except Exception as exc:  # noqa: BLE001
        cli_error = exc
    try:
        return _grab_mss(), "mss (macOS CoreGraphics)"
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"screen capture failed (screencapture: {cli_error}; mss: {exc}). "
            "Grant Screen Recording permission to the terminal or agent in "
            "System Settings -> Privacy & Security."
        ) from None


def cursor_position() -> dict | None:
    """Native pointer position where the OS exposes it cheaply."""
    if PLATFORM == "windows":
        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        point = POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
            return {"x": int(point.x), "y": int(point.y)}
    return None


def describe() -> dict:
    """Adapter info for ``--probe`` and troubleshooting."""
    tools = {"mss": False, "gi": False, "portal": False}
    try:
        import mss  # noqa: F401

        tools["mss"] = True
    except Exception:
        pass
    try:
        import gi  # noqa: F401

        tools["gi"] = True
    except Exception:
        pass
    tools["portal"] = PLATFORM == "linux" and os.path.exists(
        "/usr/share/dbus-1/services/org.freedesktop.portal.Desktop.service"
    )
    return {
        "platform": PLATFORM,
        "session": os.environ.get("XDG_SESSION_TYPE")
        or ("windows" if PLATFORM == "windows" else ""),
        "wayland": PLATFORM == "linux" and bool(os.environ.get("WAYLAND_DISPLAY")),
        "monitor": MONITOR,
        "max_width": MAX_WIDTH,
        "tools": tools,
    }
