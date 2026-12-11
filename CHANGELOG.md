# Changelog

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
