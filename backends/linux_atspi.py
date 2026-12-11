"""Linux: дерево доступности через AT-SPI2 (pyatspi) + X11 для активного окна.

Зависимости: python3-pyatspi, python3-gi, x11-utils (xprop), wmctrl (опционально),
mcp. На Wayland работает через Xwayland, если DISPLAY задан.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from typing import Any, Optional

from models import Element, WindowInfo

from .base import Backend

try:
    import pyatspi  # type: ignore
except Exception as _exc:  # pragma: no cover
    pyatspi = None  # type: ignore
    _IMPORT_ERROR = f"{type(_exc).__name__}: {_exc}"
else:
    _IMPORT_ERROR = None

WINDOW_ROLES = {"frame", "window", "dialog", "alert", "file chooser"}
STATE_PREFIX = "ATSPI_STATE_"

# Роли, которые пользователь/агент реально нажимает. Только для них имеет смысл
# запрашивать actions/description и сообщать bbox: у контейнеров, меню и
# разделителей эти вызовы стоят дорого, а пользы не приносят.
INTERACTIVE_ROLES = frozenset({
    "button",
    "push button",
    "toggle button",
    "link",
    "entry",
    "text",
    "check box",
    "radio button",
    "combo box",
    "menu item",
    "check menu item",
    "radio menu item",
    "page tab",
    "slider",
    "spin button",
    "list item",
    "tree item",
    "table cell",
})
# Роли, у которых значение (value) содержит полезный текст или состояние.
VALUE_ROLES = frozenset({
    "text",
    "label",
    "entry",
    "paragraph",
    "heading",
    "table cell",
    "static",
    "list item",
    "document text",
    "link",
    "check box",
    "radio button",
    "combo box",
    "slider",
    "spin button",
})
# Окно/документ + всё интерактивное. Остальным bbox не нужен.
BBOX_ROLES = frozenset(WINDOW_ROLES | INTERACTIVE_ROLES | {
    "document web",
    "document frame",
    "document text",
    "canvas",
    "section",
    "panel",
    "table",
    "list",
    "page tab list",
})

# libatspi инициализируется лениво при первом обращении к Registry и НЕ является
# потокобезопасной. Параллельные первые вызовы (например, из потоков
# core._with_timeout) гонятся внутри atspi_init() → atspi_get_a11y_bus(),
# один из них получает g_log(G_LOG_LEVEL_ERROR) и весь MCP-процесс падает с
# «AT-SPI: Couldn't connect to accessibility bus». Инициализируем ровно один раз.
_ATSPI_INIT_LOCK = threading.Lock()
_ATSPI_READY = False


def _init_atspi() -> None:
    """Выполнить единственную инициализацию libatspi под блокировкой."""
    global _ATSPI_READY
    if pyatspi is None or _ATSPI_READY:
        return
    with _ATSPI_INIT_LOCK:
        if _ATSPI_READY:
            return
        pyatspi.Registry.getDesktop(0)  # первый вызов — atspi_init() внутри
        _ATSPI_READY = True


def _clean(text: Any, limit: int = 300) -> str:
    if text is None:
        return ""
    try:
        text = str(text)
    except Exception:
        return ""
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _role(acc: Any) -> str:
    try:
        return (acc.getRoleName() or "unknown").strip().lower()
    except Exception:
        return "unknown"


def _states(acc: Any) -> list[str]:
    try:
        raw = acc.getState().getStates()
    except Exception:
        return []
    out = []
    for state in raw:
        name = getattr(state, "value_name", "") or ""
        if name.startswith(STATE_PREFIX):
            name = name[len(STATE_PREFIX):]
        if name:
            out.append(name.lower())
    return sorted(set(out))


def _bbox(acc: Any) -> Optional[dict[str, int]]:
    try:
        ext = acc.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
        return {
            "x": int(ext.x),
            "y": int(ext.y),
            "width": int(ext.width),
            "height": int(ext.height),
        }
    except Exception:
        return None


def _text(acc: Any) -> Optional[str]:
    try:
        value = acc.queryText().getText(0, -1)
    except Exception:
        return None
    return _clean(value, 500) or None


def _value(acc: Any, states: list[str]) -> Any:
    if "checked" in states:
        return True
    if "checked_indeterminate" in states or "indeterminate" in states:
        return "mixed"
    text = _text(acc)
    if text:
        return text
    try:
        current = acc.queryValue().currentValue
        if isinstance(current, float) and current.is_integer():
            return int(current)
        return current
    except Exception:
        pass
    try:
        sel = acc.querySelection()
        if sel is not None and sel.nSelectedChildren > 0:
            return _clean(sel.getSelectedChild(0).name, 500) or None
    except Exception:
        pass
    return None


def _children(acc: Any) -> list[Any]:
    try:
        count = acc.childCount
    except Exception:
        return []
    result = []
    for index in range(count):
        try:
            result.append(acc.getChildAtIndex(index))
        except Exception:
            continue
    return result


def _xprop(*args: str) -> str:
    binary = shutil.which("xprop")
    if not binary:
        return ""
    try:
        proc = subprocess.run(
            [binary, *args], capture_output=True, text=True, timeout=3,
            env=os.environ.copy(),
        )
        return proc.stdout or ""
    except Exception:
        return ""


def _active_x11() -> Optional[dict[str, Any]]:
    out = _xprop("-root", "_NET_ACTIVE_WINDOW")
    match = re.search(r"(0x[0-9a-fA-F]+)", out)
    if not match:
        return None
    wid = match.group(1)
    props = _xprop(
        "-id", wid, "_NET_WM_NAME", "WM_NAME", "_NET_WM_PID", "WM_CLASS"
    )
    title, pid, wm_class = "", None, ""
    for line in props.splitlines():
        line = line.strip()
        quoted = re.search(r'"(.*)"', line)
        if line.startswith("_NET_WM_NAME") or (line.startswith("WM_NAME") and not title):
            title = quoted.group(1) if quoted else title
        elif line.startswith("_NET_WM_PID"):
            found = re.search(r"=\s*(\d+)", line)
            if found:
                pid = int(found.group(1))
        elif line.startswith("WM_CLASS"):
            wm_class = " ".join(re.findall(r'"([^"]*)"', line))
    if not title and not wm_class:
        return None
    return {"x11_id": wid, "title": title, "pid": pid, "wm_class": wm_class}


def _driftwm_focus() -> Optional[dict[str, Any]]:
    """Активное окно из IPC-сокета driftwm (нативный Wayland, без X11-свойств)."""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or ""
    if not runtime:
        return None
    directory = os.path.join(runtime, "driftwm")
    display = os.environ.get("WAYLAND_DISPLAY") or ""
    path = os.path.join(directory, f"ipc-{display}.sock") if display else ""
    if not path or not os.path.exists(path):
        try:
            sockets = [
                os.path.join(directory, name)
                for name in os.listdir(directory)
                if name.startswith("ipc-") and name.endswith(".sock")
            ]
        except OSError:
            return None
        if len(sockets) != 1:
            return None
        path = sockets[0]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            sock.connect(path)
            sock.sendall(b'"State"\n')
            chunks: list[bytes] = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
        payload = json.loads(b"".join(chunks).decode("utf-8", "replace").strip())
    except Exception:
        return None
    state = ((payload.get("Ok") or {}).get("State") or {})
    for window in state.get("windows") or []:
        if window.get("is_focused"):
            return {
                "pid": window.get("pid"),
                "title": window.get("title") or "",
                "app": window.get("app_id") or "",
                "backend": "driftwm",
            }
    return None


def _hyprland_focus() -> Optional[dict[str, Any]]:
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return None
    binary = shutil.which("hyprctl")
    if not binary:
        return None
    try:
        proc = subprocess.run(
            [binary, "-j", "activewindow"], capture_output=True, text=True, timeout=2
        )
        data = json.loads(proc.stdout or "{}")
    except Exception:
        return None
    if not data or data.get("address") in (None, "0x0"):
        return None
    return {
        "pid": data.get("pid"),
        "title": data.get("title") or "",
        "app": data.get("class") or "",
        "backend": "hyprland",
    }


def _sway_focus() -> Optional[dict[str, Any]]:
    if not os.environ.get("SWAYSOCK"):
        return None
    binary = shutil.which("swaymsg")
    if not binary:
        return None
    try:
        proc = subprocess.run(
            [binary, "-t", "get_tree", "-r"], capture_output=True, text=True, timeout=2
        )
        tree = json.loads(proc.stdout or "{}")
    except Exception:
        return None
    stack = [tree]
    while stack:
        node = stack.pop()
        if node.get("focused") and node.get("pid"):
            return {
                "pid": node.get("pid"),
                "title": node.get("name") or "",
                "app": node.get("app_id") or node.get("shell") or "",
                "backend": "sway",
            }
        stack.extend(node.get("nodes") or [])
        stack.extend(node.get("floating_nodes") or [])
    return None


def _compositor_focus() -> Optional[dict[str, Any]]:
    """Фокус нативного Wayland-композитора.

    В Wayland нет `_NET_ACTIVE_WINDOW`: без этого запроса код брал первое
    попавшееся окно (часто панель/док) и обходил его AT-SPI-дерево на каждом
    кадре. Поддерживаются driftwm, Hyprland и Sway/i3; на остальных
    композиторах возвращается None, и остаётся прежний X11-путь.
    """
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("SWAYSOCK")):
        return None
    for probe in (_driftwm_focus, _hyprland_focus, _sway_focus):
        found = probe()
        if found is not None:
            return found
    return None


def _windows_from_wmctrl() -> Optional[int]:
    binary = shutil.which("wmctrl")
    if not binary:
        return None
    try:
        proc = subprocess.run([binary, "-lxp"], capture_output=True, text=True, timeout=3)
    except Exception:
        return None
    for line in (proc.stdout or "").splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5:
            try:
                return int(parts[0], 16)
            except ValueError:
                continue
    return None


def _focused_accessible(root: Any) -> Optional[Any]:
    if "focused" in _states(root):
        return root
    for child in _children(root):
        found = _focused_accessible(child)
        if found is not None:
            return found
    return None


class LinuxATSPIBackend(Backend):
    name = "at-spi2"

    def ensure(self) -> None:
        if pyatspi is None:
            raise RuntimeError(
                "pyatspi не загружен. Установите python3-pyatspi и python3-gi "
                f"({_IMPORT_ERROR})"
            )
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise RuntimeError("DISPLAY/WAYLAND_DISPLAY не задан — нужна графическая сессия")
        _init_atspi()

    def diagnostics(self) -> dict[str, Any]:
        _init_atspi()
        checks: dict[str, Any] = {
            "python": os.sys.version.split()[0],
            "DISPLAY": os.environ.get("DISPLAY"),
            "WAYLAND_DISPLAY": os.environ.get("WAYLAND_DISPLAY"),
            "XDG_SESSION_TYPE": os.environ.get("XDG_SESSION_TYPE"),
            "DBUS_SESSION_BUS_ADDRESS": os.environ.get("DBUS_SESSION_BUS_ADDRESS"),
            "AT_SPI_BUS_ADDRESS": os.environ.get("AT_SPI_BUS_ADDRESS"),
            "pyatspi": _IMPORT_ERROR or "ok",
            "xprop": shutil.which("xprop") or "не найден",
            "wmctrl": shutil.which("wmctrl") or "не найден",
            "fast_tree": not (
                os.environ.get("UI_MCP_FULL_TREE", "").lower() in ("1", "true", "yes")
            ),
            "compositor": None,
        }
        apps = []
        try:
            for app in self._apps():
                apps.append({"app": _clean(getattr(app, "name", "")), "windows": len(self._frames(app))})
        except Exception as exc:
            checks["desktop_error"] = str(exc)
        checks["toolkit_accessibility"] = self._gsettings(
            "org.gnome.desktop.interface", "toolkit-accessibility"
        ) or self._gsettings("org.cinnamon.desktop.interface", "toolkit-accessibility")
        ok = pyatspi is not None and bool(
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
        )
        focus = _compositor_focus()
        checks["compositor"] = focus
        return {
            "ok": ok,
            "source": self.name,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "checks": checks,
            "x11_active_window": _active_x11(),
            "apps": apps,
        }

    @staticmethod
    def _gsettings(schema: str, key: str) -> Optional[str]:
        binary = shutil.which("gsettings")
        if not binary:
            return None
        try:
            proc = subprocess.run(
                [binary, "get", schema, key], capture_output=True, text=True, timeout=3
            )
            return (proc.stdout or "").strip() or None
        except Exception:
            return None

    @staticmethod
    def _apps() -> list[Any]:
        if pyatspi is None:
            return []
        _init_atspi()
        desktop = pyatspi.Registry.getDesktop(0)
        return [desktop.getChildAtIndex(i) for i in range(desktop.childCount)]

    @staticmethod
    def _frames(app: Any) -> list[Any]:
        return [child for child in _children(app) if _role(child) in WINDOW_ROLES]

    @staticmethod
    def _pid(app: Any) -> Optional[int]:
        try:
            value = app.get_process_id()
            return int(value) if value else None
        except Exception:
            return None

    def windows(self) -> list[WindowInfo]:
        result: list[WindowInfo] = []
        for app in self._apps():
            app_name = _clean(getattr(app, "name", ""))
            pid = self._pid(app)
            for frame in self._frames(app):
                result.append(
                    WindowInfo(
                        app=app_name,
                        pid=pid,
                        title=_clean(getattr(frame, "name", "")),
                        bbox=_bbox(frame),
                        ref=frame,
                        active="active" in _states(frame),
                        extra={"app_ref": app},
                    )
                )
        return result

    def active_window(self) -> Optional[WindowInfo]:
        # На Wayland сначала спрашиваем сам композитор: у него фокус точный.
        focus = _compositor_focus()
        if focus is None:
            focus = _active_x11()
        windows = self.windows()
        if focus:
            pid = focus.get("pid")
            title = _clean(focus.get("title") or "").casefold()
            for item in windows:
                if (pid is not None and item.pid == pid) or (
                    title and _clean(item.title).casefold() == title
                ):
                    item.active = True
                    return item
            # Фокус известен, но у приложения нет AT-SPI-окна (терминал, игра).
            # Не подменяем его первым попавшимся деревом (док/панель).
            return None
        titled = [item for item in windows if _clean(item.title)]
        return (
            next((item for item in titled if item.active), None)
            or next((item for item in windows if item.active), None)
            or (titled[0] if titled else None)
        )

    def focus_info(self) -> Optional[dict[str, Any]]:
        """Фокус композитора (Wayland) или None, если композитор не опрошен."""
        return _compositor_focus()

    def focus_window(self, window: WindowInfo) -> str:
        wid = _windows_from_wmctrl()
        if wid is not None and shutil.which("wmctrl"):
            try:
                subprocess.run(
                    ["wmctrl", "-i", "-a", hex(wid)],
                    capture_output=True, text=True, timeout=3,
                )
                window.active = True
                return f"wmctrl -i -a {hex(wid)}"
            except Exception:
                pass
        window.ref.grab_focus()
        window.active = True
        return "at-spi grab_focus"

    def element_info(self, ref: Any) -> Element:
        full = os.environ.get("UI_MCP_FULL_TREE", "").lower() in ("1", "true", "yes")
        role = _role(ref)
        states = _states(ref)
        interactive = role in INTERACTIVE_ROLES
        want_value = full or role in VALUE_ROLES
        want_bbox = full or interactive or role in BBOX_ROLES
        description = ""
        if full or interactive or role in VALUE_ROLES:
            try:
                description = _clean(ref.description)
            except Exception:
                pass
        actions = []
        if full or interactive:
            try:
                actions = [ref.get_action_name(i) for i in range(ref.get_n_actions())]
            except Exception:
                pass
        return Element(
            ref=ref,
            role=role,
            name=_clean(getattr(ref, "name", "")),
            value=_value(ref, states) if want_value else None,
            bbox=_bbox(ref) if want_bbox else None,
            states=states,
            description=description,
            actions=[str(item) for item in actions],
        )

    def children(self, ref: Any) -> list[Element]:
        return [self.element_info(child) for child in _children(ref)]

    def invoke(self, ref: Any, preferred: tuple[str, ...]) -> Optional[str]:
        try:
            count = ref.get_n_actions()
        except Exception:
            return None
        if not count:
            return None
        names = []
        for index in range(count):
            try:
                names.append((ref.get_action_name(index) or "").strip())
            except Exception:
                names.append("")
        chosen = 0
        for index, name in enumerate(names):
            if name.lower() in preferred:
                chosen = index
                break
        try:
            ref.do_action(chosen)
        except Exception:
            return None
        return f"at-spi action {names[chosen] or chosen!r}"

    def mouse_click(self, bbox: dict[str, int], button: str = "left", double: bool = False) -> str:
        _init_atspi()
        if not bbox or bbox.get("width", 0) <= 0 or bbox.get("height", 0) <= 0:
            raise RuntimeError("У элемента нет видимого bbox — клик мышью невозможен")
        x = bbox["x"] + bbox["width"] // 2
        y = bbox["y"] + bbox["height"] // 2
        native = "b3" if button == "right" else "b1"
        if double:
            pyatspi.Registry.generateMouseEvent(x, y, f"{native}d")
        else:
            pyatspi.Registry.generateMouseEvent(x, y, f"{native}p")
            time.sleep(0.05)
            pyatspi.Registry.generateMouseEvent(x, y, f"{native}r")
        return f"mouse {button}{' double' if double else ''} at ({x}, {y})"

    def focus_element(self, ref: Any) -> str:
        ref.grab_focus()
        return "at-spi grab_focus"

    def set_text(self, ref: Any, text: str) -> str:
        try:
            ref.set_text_contents(text)
            return "at-spi set_text_contents"
        except Exception:
            pass
        editable = ref.get_editable_text()
        editable.set_text_contents(text)
        return "at-spi editable.set_text_contents"

    def select(self, ref: Any, text: Optional[str], children: list[Element]) -> str:
        try:
            query = ref.querySelection()
        except Exception as exc:
            raise RuntimeError("Элемент не поддерживает выбор") from exc
        if text is not None:
            want = _clean(text).casefold()
            for index, child in enumerate(children):
                if _clean(child.name).casefold() == want:
                    query.selectChild(index)
                    return f"select_child({index})"
            raise LookupError(f"В элементе нет пункта {text!r}")
        try:
            current = query.getSelectedChild(0)
            refs = [child.ref for child in children]
            index = refs.index(current) if current in refs else -1
            if len(refs) > 1:
                query.selectChild((index + 1) % len(refs))
                return "select next child"
        except Exception:
            pass
        raise ValueError("Для action='select' нужен text (имя пункта)")

    def send_key(self, key: str) -> str:
        _init_atspi()
        keycode: Optional[int] = None
        try:
            import gi
            gi.require_version("Gdk", "3.0")
            from gi.repository import Gdk
            keyval = Gdk.keyval_from_name(key)
            if keyval:
                keymap = Gdk.Keymap.get_for_display(Gdk.Display.get_default())
                ok, entries = keymap.get_entries_for_keyval(keyval)
                if ok and entries:
                    keycode = entries[0].keycode
        except Exception:
            keycode = None
        if keycode:
            pyatspi.Registry.generateKeyboardEvent(keycode, None, pyatspi.KEY_PRESSRELEASE)
            return f"at-spi keycode {keycode} ({key})"
        pyatspi.Registry.generateKeyboardEvent(0, key, pyatspi.KEY_SYM)
        return f"at-spi keysym {key}"

    def type_text(self, text: str) -> str:
        _init_atspi()
        focused = None
        try:
            active = self.active_window()
            if active is not None:
                focused = _focused_accessible(active.ref)
        except Exception:
            focused = None
        if focused is not None:
            try:
                offset = focused.queryText().characterCount
                focused.insert_text(offset, text, len(text.encode("utf-8")))
                return "at-spi insert_text"
            except Exception:
                pass
        pyatspi.Registry.generateKeyboardEvent(0, text, pyatspi.KEY_STRING)
        return "at-spi KEY_STRING (зависит от раскладки)"

    def app_name(self, ref: Any) -> str:
        try:
            return _clean(getattr(ref, "name", ""))
        except Exception:
            return ""
