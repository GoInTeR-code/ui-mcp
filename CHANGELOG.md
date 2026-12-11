# Changelog

## v2.2.0 — 2026-12-11

Cross-platform stream mode.

### Added

- **Stream mode works on Linux, Windows and macOS.** Capture is split into
  platform adapters (`stream/capture.py`), the diff/JPEG/`stream.json` pipeline
  stays shared (`stream/stream.py`):
  - Linux Wayland — XDG desktop portal (`org.freedesktop.portal.Screenshot`),
    the only backend that can see native Wayland surfaces.
  - Linux X11 — `mss` (fast, no portal).
  - Windows — `mss` over GDI (ctypes, no admin rights, no extra services).
  - macOS — the built-in `screencapture` CLI, with `mss`/CoreGraphics fallback.
- `python stream/stream.py --probe` reports the selected backend, session type,
  monitor and which capture dependencies are available.
- `UI_STREAM_MONITOR` and `UI_STREAM_MAX_WIDTH` environment variables.
- `tests/test_stream_platforms.py`: synthetic frame-diff pipeline, error-state
  handling, downscaling, and adapter selection for Windows/macOS (runs on
  Linux/Windows/macOS without a display).

### Changed

- Linux stream no longer hard-requires a portal on X11 sessions: it falls back
  to `mss` automatically. On Wayland it still prefers the portal and falls back
  to `mss` only when the portal path fails.
- `requirements-stream.txt` now includes `mss>=9` (pure ctypes wheel) and
  documents per-OS requirements.
- `stream_status()` source fallback is now generic (`ui-stream`) instead of
  portal-specific.
- Version bumped to `2.2.0`.

### Verification

- Linux (real Wayland session, driftwm): portal capture `ok`, 960x600 JPEG,
  204 ms; X11/mss fallback `ok`, 55 ms.
- Windows (real Windows Python 3.13.1 under Wine, `mss` + Pillow wheels):
  capture `ok`, 1920x1200 -> 960x750 JPEG, non-black frame (extrema 0..255),
  `source=mss (Windows GDI)`. The full stream test suite passes on the same
  Windows Python (`8 tests OK`).
- macOS adapter: exercised by a stubbed `screencapture` command (the real macOS
  CLI contract) and by the mss fallback path; the shared pipeline tests pass on
  Linux and Windows Python. No macOS VM/image was available on this machine, so
  this is not a real macOS desktop boot test.

## v2.1.1 — 2026-12-11

- **Portable stream directory default.** `stream_status()` and
  `stream/stream.py` now use the platform temp directory
  (`tempfile.gettempdir()`) instead of a hard-coded `/tmp/ui-mcp-stream`.
  On Linux that is still `/tmp/ui-mcp-stream`; on Windows and macOS the tool
  no longer points at a non-existent `/tmp`. `UI_STREAM_DIR` overrides it.

## v2.1.0 — 2026-12-11

Performance and focus-correctness release. Adds an optional stream mode.

### Added

- **Optional stream mode.** `stream/stream.py` captures frames through the XDG
  desktop portal and writes `frame.jpg`, `prev.jpg` and `stream.json`
  (`seq`, `fps_avg`, `changed_ratio`, `changed_bbox`, `recent_changes`, ...).
  The new `stream_status()` MCP tool reads that state; the server itself still
  never captures a screenshot. Ships with `stream/ui-stream.service`,
  `requirements-stream.txt` and documentation.
- **Native-Wayland focus detection.** `active_window()` now asks the compositor
  directly when `_NET_ACTIVE_WINDOW` is unavailable: driftwm IPC (UNIX socket),
  Hyprland (`hyprctl -j activewindow`) and Sway/i3 (`swaymsg -t get_tree`).
  X11 remains the fallback.
- `diagnostics()` reports the detected compositor focus and whether the fast
  tree mode is active.
- `tests/test_compositor_focus.py` — regression test for the driftwm IPC parser.
- `UI_MCP_FULL_TREE=1` environment variable restores the previous behavior
  (fetch every attribute for every node).

### Changed

- **Faster AT-SPI trees.** `element_info()` now requests each attribute only
  where it is useful:
  - `value` — text/editable roles and check/radio/combo/slider controls;
  - `bbox` — window/document roles and interactive roles;
  - `description` and `actions` — interactive/text roles only;
  - `states` are still read for every node because `include_hidden=false`
    relies on them.
  Large browser trees build measurably faster while the public element shape
  stays the same. Roles without a bbox return `null` instead of a meaningless
  rectangle.
- Version bumped to `2.1.0`.

### Fixed

- On driftwm-like Wayland compositors without `_NET_ACTIVE_WINDOW`, the
  "active" window used to be the first AT-SPI frame — often a dock or panel.
  Every polling cycle then walked that panel's accessibility tree. With the
  compositor query the focused application is selected instead; in the
  reference setup this removed ~30 % of one CPU core of AT-SPI work from
  `nwg-dock` and its GTK bridge.

## v2.0.1 — 2026-11-22

- Fixed a Linux crash on the first UI tool call: `libatspi` initializes lazily
  and is not thread-safe, so parallel `_with_timeout()` workers could race in
  `atspi_init()` and abort the process. AT-SPI is now initialized exactly once
  under a lock and warmed up on the main thread. Added
  `tests/test_atspi_init.py`.
- Hardened `run-linux.sh` bus discovery: always re-resolve the live AT-SPI
  address from D-Bus, validate the socket, and fall back to the newest live
  `bus_*` socket after a session restart.

## v2.0.0 — 2026-11-21

- Initial public release: one MCP tool set over AT-SPI2 (Linux), UI Automation
  (Windows) and AXUIElement (macOS); auto-cleaning JSON snapshots; actions,
  keyboard and text input primitives.
