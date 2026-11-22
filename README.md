# ui-mcp — lightweight GUI control for terminal AI agents

A small MCP server that gives terminal-based AI coding agents direct access to the
desktop through the native **Accessibility API** of the operating system. It is a
lightweight alternative to Agent-Desktop: no screenshot pipeline, no OCR, no vision
model — just a structured, flat UI element tree plus a handful of actions.

The same nine tools and the same JSON response shape are exposed on Linux
(AT-SPI2), Windows (UI Automation) and macOS (AXUIElement). Roles and states are
normalized to AT-SPI-like lowercase names (`push button`, `text`, `check box`,
`enabled`, `focused`, `checked`, `showing`), so an agent can use one workflow on
every platform. Works with OpenCode, Claude Code, Cursor, or any MCP client that
supports local stdio servers.

> [!IMPORTANT]
> The **Windows** and **macOS** backends have currently only been verified
> statically and with mocks — they have **not been tested on real hardware**.
> Linux (`at-spi2`) is the only backend exercised in a live desktop session.
> If you run this server on Windows or macOS, call `diagnostics()` **first** to
> verify dependencies, permissions and API availability before relying on any
> UI action.

## Changelog

### v2.0.1 (2026-11-22)

- **Fixed a Linux server crash on the first UI tool call.** `libatspi` initializes
  lazily and is not thread-safe: parallel `_with_timeout()` workers could call
  `atspi_init()` at the same time, and one of them aborted the whole process with
  `dbind-ERROR: AT-SPI: Couldn't connect to accessibility bus` (exit 133).
  AT-SPI is now initialized exactly once under a lock and warmed up on the main
  thread before the stdio loop starts. Added
  `tests/test_atspi_init.py` as a regression test.
- **Hardened `run-linux.sh` bus discovery.** The launcher now always re-resolves
  the live AT-SPI address from D-Bus instead of trusting an inherited (possibly
  stale) one, validates the socket, and falls back to the newest live `bus_*`
  socket after a desktop-session restart.

## Key features

- **Auto-cleaning JSON UI snapshots.** Every tree read writes
  `.state/tree-<timestamp>-<sequence>.json` and automatically removes the
  previous snapshot. Element `id`s (for example `0/2/1`) are valid only for the
  latest snapshot, so an agent can never act on a stale element by accident.
- **Clipboard-based text input.** Instead of slow character-by-character typing,
  text is pasted through the system clipboard where the platform supports it
  (Windows `set_text`/`type_text` use `CF_UNICODETEXT` + Ctrl+V). macOS uses
  direct Unicode `CGEvent` insertion and Linux prefers AT-SPI `insert_text`,
  falling back to synthesized keystrokes — all exposed through the same
  `type_text` / `act_on_element(action="set_text")` tools.
- **Background execution.** The server is a long-lived stdio process managed by
  your MCP client. Once configured, it starts and stops with the agent session;
  no separate window, daemon or polling loop is required.
- **Cross-platform and agent-agnostic.** One protocol on Linux, Windows and
  macOS; no vendor-specific client code. Any standard MCP client can connect.

## System requirements and OS dependencies

Python **3.10+** is required on all platforms.

### Linux

System packages (choose your package manager):

```sh
# Debian / Ubuntu
sudo apt install python3-pyatspi python3-gi x11-utils wmctrl libglib2.0-bin dbus

# Arch
sudo pacman -S at-spi2-core python-pyatspi python-gobject xorg-xprop wmctrl glib2 dbus

# Fedora
sudo dnf install pyatspi at-spi2-core python3-gobject xprop wmctrl glib2 dbus
```

What these provide:

| Import / binary | Purpose |
|---|---|
| `pyatspi` (`python3-pyatspi`) | accessibility tree, actions, `insert_text`, synthetic input |
| `gi` / `Gdk` (`python3-gi`) | keysym lookup for `press_key` |
| `at-spi2-core` + a running AT-SPI bus | the accessibility bus itself (`/run/user/<uid>/at-spi/bus_*`) |
| `xprop` (`x11-utils`) | active window on X11 |
| `wmctrl` | window activation fallback |
| `gsettings` (`libglib2.0-bin`) | optional toolkit-accessibility check in `diagnostics()` |
| `dbus-send` (`dbus`) | used by `run-linux.sh` to discover the live AT-SPI bus address |

A graphical session is required: `DISPLAY` (X11) or `WAYLAND_DISPLAY`. On Wayland,
the backend relies on Xwayland for the active-window query. Clipboard helpers such
as `xclip`, `xsel` (X11) or `wl-clipboard` (Wayland) may be needed by the MCP client
or agent for clipboard workflows; the Linux backend itself prefers AT-SPI text
insertion. The included `run-linux.sh` launcher resolves `AT_SPI_BUS_ADDRESS`
dynamically, so the per-session `bus_0` / `bus_1` numbering is handled for you.

Create the venv with system site packages so `pyatspi` and `gi` remain visible:

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements-linux.txt
```

### Windows

- Python 3.10+ from <https://www.python.org/downloads/>, added to `PATH`.
- `pip install -r requirements-windows.txt` — installs `mcp` and `uiautomation`
  (which brings `comtypes`). Focus, clicks and key presses use `ctypes` against
  `user32.dll` / `kernel32.dll`; no pywin32 and no administrator rights needed.
- An interactive desktop session is required; UI Automation is unavailable in a
  headless service or session 0.
- The convenience script `install-windows.bat` creates `.venv`, installs the
  requirements and prints the config snippet.

### macOS

- Python 3.10+ and `pip install -r requirements-macos.txt` — `mcp` plus
  `pyobjc-framework-ApplicationServices`, `pyobjc-framework-AppKit` and
  `pyobjc-framework-Quartz` (imports: `ApplicationServices`, `AppKit`, `Quartz`).
- **Accessibility** must be granted to the application that launches the agent
  (Terminal, iTerm, VS Code, the OpenCode/Claude Code host, etc.) in
  System Settings → Privacy & Security → Accessibility. Without it,
  `AXIsProcessTrusted()` returns false and the tools report `ok: false`.
- **Screen Recording** permission must also be granted to that terminal/client
  app. The server itself reads Accessibility attributes rather than capturing
  pixels, but modern macOS clients and agent stacks commonly require this
  permission before UI automation is allowed.
- Input Monitoring may be required for synthesized `CGEvent` keyboard input.
- The convenience script `sh install-macos.sh` creates `.venv`, installs the
  requirements and prints the config snippet plus the permission reminder.

## Installation

1. Clone the repository:

   ```sh
   git clone https://github.com/GoinTeR-code/ui-mcp.git
   cd ui-mcp
   ```

   Or copy this directory to a permanent path, for example
   `/ABS/PATH/TO/ui-mcp` (use an absolute path in the MCP config).
2. Install dependencies for your OS (see above). In short:

   ```sh
   # Linux
   python3 -m venv --system-site-packages .venv
   .venv/bin/pip install -r requirements-linux.txt

   # macOS
   sh install-macos.sh

   # Windows (cmd.exe)
   install-windows.bat
   ```

3. Verify the environment before configuring a client:

   ```sh
   .venv/bin/python run.py --diagnostics     # Linux / macOS
   .venv\Scripts\python.exe run.py --diagnostics   # Windows
   ```

   On Linux you can also call `./run-linux.sh --diagnostics`,
   `./run-linux.sh --self-test` and `./run-linux.sh --list-windows`.

4. Add the server to your MCP client (below) using **absolute** paths and
   restart the client. For OpenCode, `opencode mcp list` should show
   `✓ screen  connected`.

### OpenCode configuration

Add this to `~/.config/opencode/opencode.jsonc` (Linux example using the
included launcher):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "screen": {
        "type": "local",
        "command": ["/ABS/PATH/TO/ui-mcp/run-linux.sh"],
        "timeout": { "startup": 30000, "catalog": 30000, "execution": 60000 }
      }
    }
  }
}
```

On macOS and Windows, point `command` at the venv interpreter and pass `run.py`
as the first argument instead:

```jsonc
// macOS
"command": ["/ABS/PATH/TO/ui-mcp/.venv/bin/python", "/ABS/PATH/TO/ui-mcp/run.py"]

// Windows — escape backslashes in JSON
"command": ["C:\\ABS\\PATH\\TO\\ui-mcp\\.venv\\Scripts\\python.exe", "C:\\ABS\\PATH\\TO\\ui-mcp\\run.py"]
```

### Claude Code configuration

Add this to the project `.mcp.json` (or the equivalent `mcpServers` block in your
Claude Code settings):

```json
{
  "mcpServers": {
    "screen": {
      "command": "/ABS/PATH/TO/ui-mcp/.venv/bin/python",
      "args": ["/ABS/PATH/TO/ui-mcp/run.py"],
      "env": { "DISPLAY": ":0" }
    }
  }
}
```

On Windows use `.venv\\Scripts\\python.exe` as `command`; on Linux you may use
`/ABS/PATH/TO/ui-mcp/run-linux.sh` as `command` with an empty `args` array. The
equivalent CLI form is
`claude mcp add screen -- /ABS/PATH/TO/ui-mcp/.venv/bin/python /ABS/PATH/TO/ui-mcp/run.py`.

## Available MCP tools

All tools return a JSON object. Read-only tools and every action tool include
`ok`, `source` (`at-spi2`, `uia` or `ax`), `timestamp`, and — on success — a
`snapshot` block with `id`, `path`, `bytes` and `previous_deleted`.

| Tool | Parameters | Description |
|---|---|---|
| `diagnostics()` | none | Check backend, Python version, environment variables, required binaries/packages, permissions and discoverable applications. Run this first on Windows/macOS. |
| `list_windows()` | none | List top-level windows with `app`, `pid`, `title`, `bbox`, `active`, plus `active_window`. |
| `get_active_window_tree()` | `depth=12`, `max_nodes=2000`, `include_hidden=false` | Flat element tree of the active window: `id`, `parent_id`, `depth`, `role`, `name`, `value`, `bbox`, `states`, `description`; also `count`, `truncated`, `build_ms`, `window`. |
| `get_window_tree()` | `pid`, `title`, `app` (at least one required); `depth`, `max_nodes`, `include_hidden` | Same tree for a specific window, matched by PID, title (exact first, then substring) or application name. |
| `find_elements()` | `role`, `name`, `name_contains`, `value_contains`, `max_results=50`, `depth=12` | Filter elements of the active window by role/name/value; returns normalized `elements`. |
| `focus_window()` | `pid`, `title`, `app` (at least one required) | Raise and focus a window, then return the freshly captured tree with `focus_method`. |
| `act_on_element()` | `element_id` (required), `action="click"`, `text`, `wait_ms=600` | Perform one action on an element from the **latest** snapshot, then return a fresh tree in the same response and delete the old snapshot. Actions: `click`, `press`, `toggle`, `double_click`, `right_click`, `focus`, `set_text`, `select`. `text` supplies the value for `set_text` or the item name for `select`. |
| `press_key()` | `key` (required), `wait_ms=600` | Send one key (`Return`, `Tab`, `Escape`, `F5`, `Up`, ...; aliases such as `enter`, `esc`, `pageup` are accepted), then return a fresh tree. |
| `type_text()` | `text` (required), `wait_ms=600` | Paste/insert text into the focused element, then return a fresh tree. For form fields prefer `act_on_element(action="set_text")`. |

### Recommended agent loop

1. `get_active_window_tree()` — read `role` / `name` / `bbox` and the flat `id`s.
2. Pick one `id` and call `act_on_element(element_id, action, text?)`.
3. Use the **new** tree returned in that same response; never reuse old `id`s.

`find_elements()` is a shortcut for step 1 when you already know a label or
role. `diagnostics()` is the first call on an unfamiliar machine.

## Project layout

```
ui-mcp/
├── core.py                     # MCP tools, snapshot lifecycle, action dispatch
├── models.py                   # Element / WindowInfo dataclasses
├── run.py                      # cross-platform entry point
├── run-linux.sh                # Linux launcher (resolves the live AT-SPI bus)
├── install-macos.sh            # macOS venv + dependency installer
├── install-windows.bat         # Windows venv + dependency installer
├── requirements-linux.txt
├── requirements-macos.txt
├── requirements-windows.txt
├── LICENSE
└── backends/
    ├── base.py                 # backend contract
    ├── __init__.py             # platform -> backend selection
    ├── linux_atspi.py          # AT-SPI2 + X11
    ├── windows_uia.py          # UI Automation + user32
    └── macos_ax.py             # AXUIElement + Quartz
```

No screenshots and no OCR are used anywhere in the codebase.

## License

MIT — see [LICENSE](LICENSE).
