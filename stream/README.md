# Stream mode (optional)

`ui-mcp` is Accessibility-first: the MCP server never takes screenshots. Some
agents, however, want a visual check after an action. Stream mode adds that as
a **separate, opt-in** service, so the default path stays fast.

The service captures the screen, computes a cheap perceptual diff and writes:

| File | Contents |
|---|---|
| `$UI_STREAM_DIR/frame.jpg` | latest frame, JPEG, max width 960 px |
| `$UI_STREAM_DIR/prev.jpg` | previous frame |
| `$UI_STREAM_DIR/stream.json` | `seq`, `capture_ms`, `fps_avg`, `width`, `height`, `changed_ratio`, `changed_bbox`, `last_change`, `recent_changes`, `cursor`, `source`, `platform` |

`UI_STREAM_DIR` defaults to the platform temp directory plus `ui-mcp-stream`
(`/tmp/ui-mcp-stream` on Linux). The MCP tool `stream_status()` reads only
`stream.json` plus the frame path; it does not capture anything.

## Platform support

| OS | Capture backend | Notes |
|---|---|---|
| Linux, Wayland | `xdg-desktop-portal` (PyGObject) | Only backend that can see native Wayland surfaces. Falls back to `mss`/X11 when the portal is missing. |
| Linux, X11 | `mss` | Fast (tens of ms), no portal needed. |
| Windows 7+ | `mss` (GDI BitBlt) | No extra services, no admin rights. `ctypes` only. |
| macOS 10.15+ | `screencapture` CLI, then `mss` | Requires **Screen Recording** permission for the terminal/agent. |

The shared pipeline (resize, diff, JPEG, `stream.json`) is the same everywhere:
adapters live in [`capture.py`](capture.py), the loop in [`stream.py`](stream.py).

## Requirements

Common: Pillow and `mss` from pip.

```sh
.venv/bin/pip install -r requirements-stream.txt
```

Linux/Wayland additionally needs a portal and PyGObject from the OS:

```sh
sudo apt install python3-gi python3-pil xdg-desktop-portal xdg-desktop-portal-gnome
# Arch:  python-gobject python-pillow xdg-desktop-portal
# Fedora: python3-gobject python3-pillow xdg-desktop-portal
```

macOS: grant Screen Recording to the app that runs the service
(System Settings → Privacy & Security → Screen Recording). The first capture
may also show a system prompt.

Windows: nothing beyond `pip install -r requirements-stream.txt`. UI Automation
is not involved; the capture uses GDI through `mss`.

## Run

```sh
# foreground, one frame per 0.2 s
python stream/stream.py

# single frame (useful to test the backend)
python stream/stream.py --once

# which backend would be used?
python stream/stream.py --probe

# force a specific backend (auto|portal|mss|screencapture)
python stream/stream.py --once --backend mss
```

`--probe` prints the platform, session type, selected monitor and whether
`mss` / PyGObject / the portal are available — the first command to run when
capture fails.

```sh
# or as a user service (Linux)
mkdir -p ~/.config/systemd/user
cp stream/ui-stream.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user start ui-stream.service
systemctl --user is-active ui-stream.service
```

`ui-stream.service` is a Linux systemd unit. On Windows and macOS run
`stream.py` in the foreground, from a scheduled task, or under the agent's own
process supervisor. You can also copy the systemd file and adapt it (for
example as a launchd plist on macOS).

Then, from an MCP client:

```text
stream_status() -> {"ok": true, "seq": 12, "fps_avg": 4.1, "changed_ratio": 0.03, ...}
```

Read `frame.jpg` with a normal file-reading tool when you actually need to look
at the screen. Stop the service when you are done:

```sh
systemctl --user stop ui-stream.service
```

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `UI_STREAM_DIR` | `<temp>/ui-mcp-stream` | output directory |
| `UI_STREAM_INTERVAL` | `0.2` | seconds between frames |
| `UI_STREAM_MONITOR` | `0` | `mss` monitor index; `0` = all monitors combined |
| `UI_STREAM_MAX_WIDTH` | `960` | downscale width |
| `UI_STREAM_CURSOR_FILE` | `<temp>/ui-mcp-cursor.pos` | optional `"X Y"` cursor file; Windows reads the pointer natively |

## Privacy

The capture contains the whole screen. Treat it as sensitive: enable stream
mode only for the duration of a task, and prefer the Accessibility tree
(`get_active_window_tree`) for everything that does not need pixels.
