# Stream mode (optional)

`ui-mcp` is Accessibility-first: the MCP server never takes screenshots. Some
agents, however, want a visual check after an action. Stream mode adds that as
a **separate, opt-in** service, so the default path stays fast.

The service captures the screen through the XDG desktop portal and writes:

| File | Contents |
|---|---|
| `$UI_STREAM_DIR/frame.jpg` | latest frame, JPEG, max width 960 px |
| `$UI_STREAM_DIR/prev.jpg` | previous frame |
| `$UI_STREAM_DIR/stream.json` | `seq`, `capture_ms`, `fps_avg`, `width`, `height`, `changed_ratio`, `changed_bbox`, `last_change`, `recent_changes`, `cursor` |

`UI_STREAM_DIR` defaults to the platform temp directory plus `ui-mcp-stream`
(on Linux that is `/tmp/ui-mcp-stream`). The MCP tool
`stream_status()` reads only `stream.json` plus the frame path; it does not
capture anything.

## Requirements

- `xdg-desktop-portal` and a portal backend for your desktop
  (`xdg-desktop-portal-kde`, `xdg-desktop-portal-gnome`, ...);
- PyGObject from the OS and Pillow from pip:

```sh
sudo apt install python3-gi python3-pil          # Debian/Ubuntu
.venv/bin/pip install -r requirements-stream.txt
```

## Run

```sh
# foreground, one frame per 0.2 s
python stream/stream.py

# single frame (useful to test the portal)
python stream/stream.py --once
```

```sh
# or as a user service
mkdir -p ~/.config/systemd/user
cp stream/ui-stream.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user start ui-stream.service
systemctl --user is-active ui-stream.service
```

Then, from an MCP client:

```text
stream_status() -> {"ok": true, "seq": 12, "fps_avg": 4.1, "changed_ratio": 0.03, ...}
```

Read `frame.jpg` with a normal file-reading tool when you actually need to look
at the screen. Stop the service when you are done:

```sh
systemctl --user stop ui-stream.service
```

## Privacy

The portal returns an image of the whole screen. Treat it as sensitive: enable
stream mode only for the duration of a task, and prefer the Accessibility tree
(`get_active_window_tree`) for everything that does not need pixels.
