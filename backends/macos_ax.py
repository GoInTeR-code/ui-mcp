"""Бэкенд macOS Accessibility (AXUIElement) для кроссплатформенного ui-mcp.

Зависимости (устанавливаются только на macOS)::

    pip install mcp pyobjc-framework-ApplicationServices pyobjc-framework-AppKit pyobjc-framework-Quartz

Бэкенд использует исключительно Accessibility API (AXUIElement) и CGEvent —
никаких скриншотов и OCR. Приложение, запустившее Python (Terminal, iTerm, IDE
или сам MCP-сервер), должно иметь разрешение Accessibility:

    System Settings → Privacy & Security → Accessibility
    (Системные настройки → Конфиденциальность и безопасность → Доступность)

Без этого разрешения AX-вызовы возвращают ``kAXErrorAPIDisabled`` (-25211).
Импорт PyObjC отложен: на других ОС модуль импортируется без ошибок, а понятные
сообщения выдаются из ``ensure()`` / ``diagnostics()``.
"""

from __future__ import annotations

import importlib.util
import math
import platform
import re
import sys
from types import SimpleNamespace
from typing import Any, Optional

try:  # проект добавляет свой каталог в sys.path (как в backends/base.py)
    from backends.base import Backend
    from models import Element, WindowInfo
except ImportError:  # импорт как часть пакета
    from .base import Backend  # type: ignore[no-redef]
    from ..models import Element, WindowInfo  # type: ignore[no-redef]


# --- Стабильные коды ошибок Accessibility API (значения kAXError*) ------------
_AX_OK = 0
_AX_ERR_INVALID_UI_ELEMENT = -25202
_AX_ERR_CANNOT_COMPLETE = -25204
_AX_ERR_ATTRIBUTE_UNSUPPORTED = -25205
_AX_ERR_ACTION_UNSUPPORTED = -25206
_AX_ERR_API_DISABLED = -25211  # kAXErrorAPIDisabled: нет разрешения Accessibility
_AX_ERR_NO_VALUE = -25212
_AX_ERR_UNKNOWN = -99999

_AX_HINT = (
    "System Settings → Privacy & Security → Accessibility "
    "(Системные настройки → Конфиденциальность и безопасность → Доступность): "
    "включите приложение, запустившее Python/сервер (Terminal, iTerm, IDE), "
    "и перезапустите его."
)
_PYOBJC_HINT = (
    "Установите PyObjC: pip install pyobjc-framework-ApplicationServices "
    "pyobjc-framework-AppKit pyobjc-framework-Quartz"
)

# Виртуальные клавиши macOS в раскладке ANSI (Quartz virtual keycodes).
_VK: dict[str, int] = {
    "return": 36, "enter": 36, "tab": 48, "escape": 53, "esc": 53,
    "space": 49, "backspace": 51, "delete": 51, "forwarddelete": 117,
    "home": 115, "end": 119, "pageup": 116, "page_up": 116,
    "pagedown": 121, "page_down": 121, "help": 114,
    "up": 126, "down": 125, "left": 123, "right": 124,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "cmd": 55, "command": 55, "shift": 56, "alt": 58, "option": 58,
    "ctrl": 59, "control": 59, "capslock": 57, "fn": 63,
}
# Буквы, цифры и знаки в ANSI-раскладке — для send_key с одиночным символом.
# Порядок кодов букв не совпадает с алфавитным, поэтому таблица явная.
for _char, _vk in {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
    "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
    "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22,
    "5": 23, "9": 25, "7": 26, "8": 28, "0": 29, "o": 31, "u": 32,
    "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
    ",": 43, ".": 47, "/": 44, ";": 41, "'": 39, "[": 33, "]": 30,
    "\\": 42, "-": 27, "=": 24, "`": 10,
}.items():
    _VK[_char] = _vk

_MOD_FLAGS: dict[str, str] = {
    "cmd": "kCGEventFlagMaskCommand",
    "command": "kCGEventFlagMaskCommand",
    "shift": "kCGEventFlagMaskShift",
    "alt": "kCGEventFlagMaskAlternate",
    "option": "kCGEventFlagMaskAlternate",
    "ctrl": "kCGEventFlagMaskControl",
    "control": "kCGEventFlagMaskControl",
}
_MOD_FLAG_FALLBACK: dict[str, int] = {
    "kCGEventFlagMaskCommand": 1 << 20,
    "kCGEventFlagMaskShift": 1 << 17,
    "kCGEventFlagMaskAlternate": 1 << 19,
    "kCGEventFlagMaskControl": 1 << 18,
}

# AX-роль → AT-SPI-подобная роль нижнего регистра.
_ROLE_MAP: dict[str, str] = {
    "button": "push button",
    "checkbox": "check box",
    "switch": "check box",
    "radiobutton": "radio button",
    "textfield": "text",
    "textarea": "text",
    "securetextfield": "text",
    "searchfield": "text",
    "datefield": "text",
    "statictext": "label",
    "window": "frame",
    "sheet": "dialog",
    "drawer": "dialog",
    "row": "list item",
    "outlinerow": "list item",
    "cell": "table cell",
    "table": "table",
    "outline": "tree",
    "scrollarea": "scroll pane",
    "scrollview": "scroll pane",
    "scrollbar": "scroll bar",
    "popupbutton": "combo box",
    "combobox": "combo box",
    "menubutton": "push button",
    "disclosuretriangle": "push button",
    "menuitem": "menu item",
    "menu": "menu",
    "menubar": "menu bar",
    "menubaritem": "menu item",
    "tabgroup": "page tab list",
    "tabbutton": "page tab",
    "toolbar": "tool bar",
    "group": "group",
    "splitgroup": "split pane",
    "splitter": "separator",
    "image": "image",
    "progressindicator": "progress bar",
    "slider": "slider",
    "stepper": "spin button",
    "webarea": "document text",
    "application": "application",
    "unknown": "unknown",
}
_TEXT_ROLES = {"text", "combo box", "document text", "spin button"}

# Дружелюбные имена действий из preferred → нативные AX-действия.
_ACTION_ALIASES: dict[str, str] = {
    "press": "AXPress", "invoke": "AXPress", "click": "AXPress",
    "activate": "AXPress", "default": "AXPress", "return": "AXConfirm",
    "confirm": "AXConfirm", "ok": "AXConfirm", "enter": "AXConfirm",
    "showmenu": "AXShowMenu", "menu": "AXShowMenu",
    "contextmenu": "AXShowMenu", "popup": "AXShowMenu",
    "raise": "AXRaise", "increment": "AXIncrement",
    "decrement": "AXDecrement", "cancel": "AXCancel",
}


# ---------------------------------------------------------------------------
# Ленивая загрузка PyObjC
# ---------------------------------------------------------------------------
class _Runtime:
    """Кэш загруженных фреймворков и констант AX."""

    __slots__ = ("as_", "appkit", "quartz", "c")

    def __init__(self, as_: Any, appkit: Any, quartz: Any) -> None:
        self.as_ = as_
        self.appkit = appkit
        self.quartz = quartz
        # kAX* — строковые константы; getattr с дефолтом защищает от различий
        # между версиями PyObjC (значения при этом идентичны дефолтам).
        self.c = SimpleNamespace(
            role=_k(as_, "kAXRoleAttribute", "AXRole"),
            subrole=_k(as_, "kAXSubroleAttribute", "AXSubrole"),
            role_description=_k(as_, "kAXRoleDescriptionAttribute", "AXRoleDescription"),
            title=_k(as_, "kAXTitleAttribute", "AXTitle"),
            name=_k(as_, "kAXNameAttribute", "AXName"),
            description=_k(as_, "kAXDescriptionAttribute", "AXDescription"),
            help=_k(as_, "kAXHelpAttribute", "AXHelp"),
            value=_k(as_, "kAXValueAttribute", "AXValue"),
            position=_k(as_, "kAXPositionAttribute", "AXPosition"),
            size=_k(as_, "kAXSizeAttribute", "AXSize"),
            enabled=_k(as_, "kAXEnabledAttribute", "AXEnabled"),
            focused=_k(as_, "kAXFocusedAttribute", "AXFocused"),
            selected=_k(as_, "kAXSelectedAttribute", "AXSelected"),
            hidden=_k(as_, "kAXHiddenAttribute", "AXHidden"),
            children=_k(as_, "kAXChildrenAttribute", "AXChildren"),
            windows=_k(as_, "kAXWindowsAttribute", "AXWindows"),
            main_window=_k(as_, "kAXMainWindowAttribute", "AXMainWindow"),
            focused_element=_k(as_, "kAXFocusedUIElementAttribute", "AXFocusedUIElement"),
            point_type=getattr(as_, "kAXValueCGPointType", 1),
            size_type=getattr(as_, "kAXValueCGSizeType", 2),
            press=_k(as_, "kAXPressAction", "AXPress"),
            confirm=_k(as_, "kAXConfirmAction", "AXConfirm"),
            show_menu=_k(as_, "kAXShowMenuAction", "AXShowMenu"),
            raise_action=_k(as_, "kAXRaiseAction", "AXRaise"),
        )


def _k(module: Any, name: str, fallback: str) -> str:
    """Прочитать kAX*-константу, подменив её литералом при отсутствии."""
    try:
        value = getattr(module, name)
        return str(value) if value is not None else fallback
    except Exception:
        return fallback


_RUNTIME: Optional[_Runtime] = None


def _runtime() -> _Runtime:
    """Загрузить PyObjC один раз; отсутствие зависимостей → RuntimeError."""
    global _RUNTIME
    if _RUNTIME is not None:
        return _RUNTIME
    try:
        import ApplicationServices  # type: ignore[import-not-found]
        import AppKit  # type: ignore[import-not-found]
        import Quartz  # type: ignore[import-not-found]
    except Exception as exc:
        raise RuntimeError(
            f"macOS AX-бэкенд недоступен: {exc}. {_PYOBJC_HINT}"
        ) from exc
    _RUNTIME = _Runtime(ApplicationServices, AppKit, Quartz)
    return _RUNTIME


def _runtime_or_none() -> Optional[_Runtime]:
    """Вариант для диагностики/метаданных: никогда не бросает исключений."""
    try:
        return _runtime()
    except Exception:
        return None


def _errno(error: Any) -> int:
    """Привести AXError к int, не доверяя конкретному биндингу PyObjC."""
    try:
        return int(error)
    except Exception:
        return _AX_ERR_UNKNOWN


# ---------------------------------------------------------------------------
# Безопасные обёртки над AXUIElement*
# ---------------------------------------------------------------------------
def _ax_attr_ex(rt: _Runtime, element: Any, attribute: str) -> tuple[int, Any]:
    """(AXError, значение) атрибута; любая ошибка → (-99999, None)."""
    if element is None:
        return _AX_ERR_INVALID_UI_ELEMENT, None
    try:
        result = rt.as_.AXUIElementCopyAttributeValue(element, attribute, None)
        if isinstance(result, tuple) and len(result) >= 2:
            return _errno(result[0]), result[1]
        # На всякий случай поддерживаем нестандартный биндинг без out-параметра.
        return _AX_OK, result
    except Exception:
        return _AX_ERR_UNKNOWN, None


def _ax_attr(rt: _Runtime, element: Any, attribute: str, default: Any = None) -> Any:
    """Значение атрибута или default — никогда не бросает."""
    error, value = _ax_attr_ex(rt, element, attribute)
    return value if error == _AX_OK and value is not None else default


def _ax_set(rt: _Runtime, element: Any, attribute: str, value: Any) -> int:
    """AXUIElementSetAttributeValue → код ошибки (0 = успех)."""
    if element is None:
        return _AX_ERR_INVALID_UI_ELEMENT
    try:
        return _errno(rt.as_.AXUIElementSetAttributeValue(element, attribute, value))
    except Exception:
        return _AX_ERR_UNKNOWN


def _ax_settable(rt: _Runtime, element: Any, attribute: str) -> Optional[bool]:
    """Доступен ли атрибут для записи; None, если API/атрибут неизвестны."""
    if element is None:
        return None
    fn = getattr(rt.as_, "AXUIElementIsAttributeSettable", None)
    if fn is None:
        return None
    try:
        error, settable = fn(element, attribute, None)
        return bool(settable) if _errno(error) == _AX_OK else None
    except Exception:
        return None


def _ax_actions(rt: _Runtime, element: Any) -> list[str]:
    """Нативные имена действий элемента (AXPress, AXShowMenu, ...)."""
    if element is None:
        return []
    try:
        error, names = rt.as_.AXUIElementCopyActionNames(element, None)
        if _errno(error) != _AX_OK or not names:
            return []
        return [str(name) for name in names if name]
    except Exception:
        return []


def _ax_perform(rt: _Runtime, element: Any, action: str) -> int:
    """AXUIElementPerformAction → код ошибки (0 = успех)."""
    if element is None:
        return _AX_ERR_INVALID_UI_ELEMENT
    try:
        return _errno(rt.as_.AXUIElementPerformAction(element, action))
    except Exception:
        return _AX_ERR_UNKNOWN


def _ax_pid(rt: _Runtime, element: Any) -> Optional[int]:
    """PID элемента через AXUIElementGetPid."""
    if element is None:
        return None
    fn = getattr(rt.as_, "AXUIElementGetPid", None)
    if fn is None:
        return None
    try:
        error, pid = fn(element, None)
        pid = int(pid) if _errno(error) == _AX_OK else 0
        return pid if pid > 0 else None
    except Exception:
        return None


def _app_element(rt: _Runtime, pid: Optional[int]) -> Any:
    """AXUIElementCreateApplication с коротким таймаутом обмена с приложением."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        element = rt.as_.AXUIElementCreateApplication(pid)
    except Exception:
        return None
    if element is None:
        return None
    setter = getattr(rt.as_, "AXUIElementSetMessagingTimeout", None)
    if setter is not None:
        try:
            setter(element, 1.5)
        except Exception:
            pass
    return element


# ---------------------------------------------------------------------------
# Преобразования AX → python
# ---------------------------------------------------------------------------
def _to_python(value: Any, depth: int = 0) -> Any:
    """Привести CF/NS-тип к обычному python-значению (с ограничением глубины)."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if depth > 4:
        return str(value)[:200]
    if isinstance(value, (bytes, bytearray)):
        try:
            return bytes(value).decode("utf-8", "replace")
        except Exception:
            return ""
    if isinstance(value, dict):
        try:
            return {str(k): _to_python(v, depth + 1) for k, v in list(value.items())[:50]}
        except Exception:
            return {}
    if isinstance(value, (list, tuple)):
        try:
            return [_to_python(v, depth + 1) for v in list(value)[:50]]
        except Exception:
            return []
    # NSNumber, если биндинг не превратил его в int/float.
    for name in ("doubleValue", "floatValue", "integerValue"):
        fn = getattr(value, name, None)
        if callable(fn):
            try:
                number = float(fn())
                return int(number) if number.is_integer() else number
            except Exception:
                break
    try:
        return str(value)[:200]
    except Exception:
        return ""


def _number(value: Any) -> Optional[float]:
    """Конечное число или None."""
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except Exception:
        return None


def _xy(struct: Any, x_key: str, y_key: str) -> Optional[tuple[float, float]]:
    """Достать пару чисел из CGPoint/CGSize (или tuple/dict на старых PyObjC)."""
    x = _number(getattr(struct, x_key, None))
    y = _number(getattr(struct, y_key, None))
    if x is not None and y is not None:
        return x, y
    if isinstance(struct, dict):
        x, y = _number(struct.get(x_key)), _number(struct.get(y_key))
        return (x, y) if x is not None and y is not None else None
    if isinstance(struct, (list, tuple)) and len(struct) >= 2:
        x, y = _number(struct[0]), _number(struct[1])
        return (x, y) if x is not None and y is not None else None
    return None


def _bbox(rt: _Runtime, element: Any) -> Optional[dict[str, int]]:
    """Глобальные экранные координаты из AXPosition/AXSize."""
    if element is None:
        return None
    try:
        ax_value_get = getattr(rt.as_, "AXValueGetValue", None) or getattr(
            rt.quartz, "AXValueGetValue", None
        )
        if ax_value_get is None:
            return None
        pos_error, pos_ref = _ax_attr_ex(rt, element, rt.c.position)
        size_error, size_ref = _ax_attr_ex(rt, element, rt.c.size)
        if pos_error != _AX_OK or size_error != _AX_OK or pos_ref is None or size_ref is None:
            return None
        ok_pos, point = ax_value_get(pos_ref, rt.c.point_type, None)
        ok_size, size = ax_value_get(size_ref, rt.c.size_type, None)
        if not ok_pos or not ok_size:
            return None
        xy = _xy(point, "x", "y")
        wh = _xy(size, "width", "height")
        if xy is None or wh is None:
            return None
        return {
            "x": int(round(xy[0])),
            "y": int(round(xy[1])),
            "width": max(0, int(round(wh[0]))),
            "height": max(0, int(round(wh[1]))),
        }
    except Exception:
        return None


def _first_text(*values: Any) -> str:
    """Первая непустая строка из аргументов."""
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _role_words(value: str) -> str:
    """AXStaticText → 'static text', 'AXButton' → 'button'."""
    text = str(value or "").strip()
    if text.startswith("AX"):
        text = text[2:]
    text = re.sub(r"(?<!^)(?=[A-Z])", " ", text)
    return re.sub(r"\s+", " ", text).strip().casefold()


def _map_role(role: Any, subrole: Any = None, description: Any = None) -> str:
    """AX-роль → AT-SPI-подобная роль нижнего регистра."""
    key = _role_words(role).replace(" ", "")
    result = _ROLE_MAP.get(key, "")
    if not result and description:
        result = _ROLE_MAP.get(_role_words(description).replace(" ", ""), "")
    if not result:
        result = _role_words(role) or _role_words(description) or "unknown"
    sub = _role_words(subrole).replace(" ", "")
    if sub in {"dialog", "systemdialog"} and result in {"frame", "unknown"}:
        result = "dialog"
    elif sub == "standardwindow":
        result = "frame"
    return result or "unknown"


def _states(
    rt: _Runtime,
    element: Any,
    role: str,
    bbox: Optional[dict[str, int]],
    value: Any,
) -> list[str]:
    """Состояния элемента в терминах AT-SPI."""
    states: list[str] = []

    error, enabled = _ax_attr_ex(rt, element, rt.c.enabled)
    if error == _AX_OK and enabled is not None:
        if bool(enabled):
            states.append("enabled")
    elif error in (_AX_ERR_ATTRIBUTE_UNSUPPORTED, _AX_ERR_NO_VALUE):
        states.append("enabled")  # атрибута нет — считаем элемент доступным

    if _ax_attr(rt, element, rt.c.focused, False):
        states.append("focused")

    selected = bool(_ax_attr(rt, element, rt.c.selected, False))
    if selected:
        states.append("selected")
    # AXValue у checkbox/radio — признак «отмечен»; для остальных ролей
    # AXSelected означает только выделение, а не состояние checked.
    if role in {"check box", "radio button", "menu item"}:
        if selected or value in (True, 1, 1.0):
            states.append("checked")

    hidden = bool(_ax_attr(rt, element, rt.c.hidden, False))
    if not hidden and bbox and bbox["width"] > 0 and bbox["height"] > 0:
        states.extend(["showing", "visible"])

    if role in _TEXT_ROLES and _ax_settable(rt, element, rt.c.value) is False:
        states.append("readonly")

    return states


def _element(rt: _Runtime, ref: Any, *, with_actions: bool = True) -> Element:
    """Построить Element из AXUIElement; безопасна для «мёртвых» ref."""
    if ref is None:
        return Element(ref=ref, role="unknown")

    role_raw = _ax_attr(rt, ref, rt.c.role, "")
    subrole = _ax_attr(rt, ref, rt.c.subrole, "")
    role_description = _ax_attr(rt, ref, rt.c.role_description, "")
    role = _map_role(role_raw, subrole, role_description)

    value = _to_python(_ax_attr(rt, ref, rt.c.value, None))
    title = _ax_attr(rt, ref, rt.c.title, "")
    description_attr = _ax_attr(rt, ref, rt.c.description, "")
    help_attr = _ax_attr(rt, ref, rt.c.help, "")
    name = _first_text(title, description_attr, value if isinstance(value, str) else "", role_description)
    if not name:
        name = _first_text(_ax_attr(rt, ref, rt.c.name, ""))

    bbox = _bbox(rt, ref)
    actions = _ax_actions(rt, ref) if with_actions and role not in {"label", "unknown"} else []
    return Element(
        ref=ref,
        role=role,
        name=name,
        value=value,
        bbox=bbox,
        states=_states(rt, ref, role, bbox, value),
        description=_first_text(help_attr, role_description, description_attr),
        actions=actions,
    )


# ---------------------------------------------------------------------------
# Работа с приложениями NSWorkspace
# ---------------------------------------------------------------------------
def _running_apps(rt: _Runtime) -> list[Any]:
    """Все запущенные приложения через NSWorkspace."""
    try:
        workspace = rt.appkit.NSWorkspace.sharedWorkspace()
        return list(workspace.runningApplications() or [])
    except Exception:
        return []


def _frontmost_app(rt: _Runtime) -> Any:
    """Переднее приложение или None."""
    try:
        return rt.appkit.NSWorkspace.sharedWorkspace().frontmostApplication()
    except Exception:
        return None


def _app_name_of(rt: _Runtime, app: Any) -> str:
    """Человекочитаемое имя NSRunningApplication."""
    if app is None:
        return ""
    for selector in ("localizedName", "bundleIdentifier"):
        fn = getattr(app, selector, None)
        if callable(fn):
            try:
                name = fn()
                if name:
                    return str(name)
            except Exception:
                continue
    return ""


def _app_for_pid(rt: _Runtime, pid: Optional[int]) -> Any:
    """NSRunningApplication по PID (быстрый путь + перебор на случай старого API)."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    cls = getattr(rt.appkit, "NSRunningApplication", None)
    fn = getattr(cls, "runningApplicationWithProcessIdentifier_", None)
    if fn is not None:
        try:
            app = fn(pid)
            if app is not None:
                return app
        except Exception:
            pass
    for app in _running_apps(rt):
        try:
            if int(app.pid()) == pid:
                return app
        except Exception:
            continue
    return None


def _ax_point(rt: _Runtime, x: float, y: float) -> Any:
    """CGPoint для CGEvent (в разных версиях PyObjC доступны разные конструкторы)."""
    quartz = rt.quartz
    try:
        return quartz.CGPointMake(x, y)
    except Exception:
        pass
    try:
        return quartz.CGPoint(x, y)
    except Exception:
        return (x, y)


def _post_event(rt: _Runtime, event: Any) -> bool:
    """Отправить CGEvent в HID-очередь."""
    if event is None:
        return False
    try:
        tap = getattr(rt.quartz, "kCGHIDEventTap", 0)
        rt.quartz.CGEventPost(tap, event)
        return True
    except Exception:
        return False


def _action_name(rt: _Runtime, preferred: Any) -> str:
    """Имя AX-действия из preferred (псевдоним или нативное имя)."""
    text = str(preferred or "").strip()
    key = _role_words(text).replace(" ", "")
    if key in _ACTION_ALIASES:
        return _ACTION_ALIASES[key]
    native = {
        _role_words(getattr(rt.c, attr, "")).replace(" ", ""): getattr(rt.c, attr)
        for attr in ("press", "confirm", "show_menu", "raise_action")
    }
    return native.get(key, text)


def _norm_action(name: Any) -> str:
    """Каноническое имя действия: 'AXShowMenu' == 'show menu'."""
    return _role_words(name).replace(" ", "")


class MacBackend(Backend):
    """Бэкенд Accessibility API macOS (AXUIElement + NSWorkspace + CGEvent)."""

    name = "ax"

    # --- защита окружения и диагностика -------------------------------------
    def ensure(self) -> None:
        """Проверить наличие PyObjC и разрешения Accessibility.

        Raises:
            RuntimeError: нет зависимостей, нет доступа к Accessibility или
                вызов AX вернул ``kAXErrorAPIDisabled``.
        """
        rt = _runtime()
        trusted = self._ax_trusted(rt)
        if trusted is False:
            raise RuntimeError(
                "Нет разрешения Accessibility (AX-вызовы вернут -25211). " + _AX_HINT
            )
        # Дешёвая проверка реального AX-вызова: конфигурация TCC иногда
        # расходится с ответом AXIsProcessTrusted().
        app = _frontmost_app(rt)
        try:
            pid = int(app.pid()) if app is not None else 0
        except Exception:
            pid = 0
        app_element = _app_element(rt, pid)
        if app_element is not None:
            _error, _ = _ax_attr_ex(rt, app_element, rt.c.windows)
            if _error == _AX_ERR_API_DISABLED:
                raise RuntimeError("Accessibility API отключён (-25211). " + _AX_HINT)

    def diagnostics(self) -> dict[str, Any]:
        """Снимок состояния бэкенда; никогда не бросает исключений."""
        checks: dict[str, Any] = {}
        checks["python"] = {"ok": True, "value": platform.python_version()}
        checks["platform"] = {
            "ok": sys.platform == "darwin",
            "value": sys.platform,
        }

        rt = _runtime_or_none()
        modules: dict[str, bool] = {}
        for module_name in ("ApplicationServices", "AppKit", "Quartz"):
            try:
                modules[module_name] = importlib.util.find_spec(module_name) is not None
            except Exception:
                modules[module_name] = False
        checks["pyobjc"] = {
            "ok": rt is not None,
            "modules": modules,
            "hint": "" if rt is not None else _PYOBJC_HINT,
        }

        frontmost = ""
        apps: list[str] = []
        trusted: Optional[bool] = None
        api_error: Optional[int] = None
        if rt is not None:
            try:
                trusted = self._ax_trusted(rt)
            except Exception:
                trusted = None
            checks["accessibility_trust"] = {
                "ok": trusted is True,
                "value": trusted,
                "hint": "" if trusted is True else _AX_HINT,
            }
            try:
                frontmost_app = _frontmost_app(rt)
                frontmost = _app_name_of(rt, frontmost_app)
                running = _running_apps(rt)
                apps = [name for name in (_app_name_of(rt, a) for a in running) if name]
                pid = int(frontmost_app.pid()) if frontmost_app is not None else 0
                element = _app_element(rt, pid)
                if element is not None:
                    api_error, _ = _ax_attr_ex(rt, element, rt.c.windows)
            except Exception:
                pass
            checks["frontmost_app"] = {"ok": bool(frontmost), "value": frontmost}
            checks["apps"] = {"ok": True, "value": apps}
            checks["ax_probe"] = {
                "ok": api_error in (None, _AX_OK),
                "error": api_error,
            }
        else:
            checks["accessibility_trust"] = {
                "ok": False,
                "value": None,
                "hint": _PYOBJC_HINT,
            }
            checks["frontmost_app"] = {"ok": False, "value": ""}
            checks["apps"] = {"ok": False, "value": []}
            checks["ax_probe"] = {"ok": False, "error": None}

        ok = (
            checks["platform"]["ok"]
            and checks["pyobjc"]["ok"]
            and trusted is not False
            and api_error in (None, _AX_OK)
        )
        hint = ""
        if not ok:
            hint = _PYOBJC_HINT if rt is None else _AX_HINT
        result: dict[str, Any] = {
            "ok": ok,
            "source": self.name,
            "checks": checks,
            "frontmost_app": frontmost,
            "apps": apps,
            "hint": hint,
        }
        if rt is None:
            result["error"] = "PyObjC недоступен"
        elif api_error is not None and api_error != _AX_OK:
            result["error"] = f"AX-вызов вернул ошибку {api_error}"
        return result

    @staticmethod
    def _ax_trusted(rt: _Runtime) -> Optional[bool]:
        """AXIsProcessTrusted без вывода системного диалога."""
        fn = getattr(rt.as_, "AXIsProcessTrusted", None)
        if fn is not None:
            try:
                return bool(fn())
            except Exception:
                pass
        fn = getattr(rt.as_, "AXIsProcessTrustedWithOptions", None)
        if fn is not None:
            try:
                return bool(fn(None))  # None = без prompt
            except Exception:
                pass
        return None

    # --- окна ---------------------------------------------------------------
    def _window_info(
        self,
        rt: _Runtime,
        app: Any,
        pid: Optional[int],
        ref: Any,
        *,
        active: bool = False,
    ) -> WindowInfo:
        """Собрать WindowInfo из AX-окна приложения."""
        title = _first_text(
            _ax_attr(rt, ref, rt.c.title, ""),
            _ax_attr(rt, ref, rt.c.description, ""),
        )
        subrole = _ax_attr(rt, ref, rt.c.subrole, "")
        return WindowInfo(
            app=_app_name_of(rt, app),
            pid=pid,
            title=title,
            bbox=_bbox(rt, ref),
            ref=ref,
            active=active,
            extra={
                "pid": pid,
                "ax_ref": ref,
                "ax_role": _ax_attr(rt, ref, rt.c.role, ""),
                "subrole": str(subrole or ""),
            },
        )

    def windows(self) -> list[WindowInfo]:
        """Все окна верхнего уровня приложений, доступные через AX."""
        rt = _runtime()
        frontmost = _frontmost_app(rt)
        try:
            frontmost_pid = int(frontmost.pid()) if frontmost is not None else 0
        except Exception:
            frontmost_pid = 0

        ordered = _running_apps(rt)
        ordered.sort(key=lambda a: 0 if _safe_pid(a) == frontmost_pid else 1)
        result: list[WindowInfo] = []
        seen: set[tuple[Any, ...]] = set()
        for app in ordered:
            try:
                pid = int(app.pid())
            except Exception:
                continue
            if pid <= 0:
                continue
            app_element = _app_element(rt, pid)
            if app_element is None:
                continue
            error, ax_windows = _ax_attr_ex(rt, app_element, rt.c.windows)
            if error != _AX_OK or not ax_windows:
                continue
            for window_ref in ax_windows:
                try:
                    info = self._window_info(rt, app, pid, window_ref)
                    key = (pid, info.title, tuple(sorted((info.bbox or {}).items())))
                    if key in seen:
                        continue
                    seen.add(key)
                    result.append(info)
                except Exception:
                    continue
        return result

    def active_window(self) -> Optional[WindowInfo]:
        """Активное окно переднего приложения (kAXMainWindow или первое)."""
        rt = _runtime()
        app = _frontmost_app(rt)
        if app is None:
            return None
        try:
            pid = int(app.pid())
        except Exception:
            return None
        if pid <= 0:
            return None
        app_element = _app_element(rt, pid)
        if app_element is None:
            return None
        window_ref = _ax_attr(rt, app_element, rt.c.main_window, None)
        if window_ref is None:
            ax_windows = _ax_attr(rt, app_element, rt.c.windows, None)
            if ax_windows:
                try:
                    window_ref = list(ax_windows)[0]
                except Exception:
                    window_ref = None
        if window_ref is None:
            return None
        return self._window_info(rt, app, pid, window_ref, active=True)

    def focus_window(self, window: WindowInfo) -> str:
        """Поднять и сфокусировать окно: AXRaise, AXFocused и активация приложения."""
        rt = _runtime()
        ref = getattr(window, "ref", None)
        methods: list[str] = []
        if ref is not None:
            if _ax_perform(rt, ref, rt.c.raise_action) == _AX_OK:
                methods.append("AXRaise")
            elif _ax_set(rt, ref, rt.c.focused, True) == _AX_OK:
                methods.append("AXFocused")

        pid = window.pid if isinstance(window.pid, int) else _ax_pid(rt, ref)
        app = _app_for_pid(rt, pid)
        if app is not None:
            flag = getattr(rt.appkit, "NSApplicationActivateIgnoringOtherApps", 2)
            try:
                app.activateWithOptions_(int(flag))
                methods.append("NSRunningApplication.activateWithOptions_")
            except Exception:
                pass
        if methods:
            return " + ".join(methods)
        return f"не удалось сфокусировать окно {window.title!r}"

    def app_name(self, ref: Any) -> str:
        """Имя приложения для элемента/окна верхнего уровня."""
        rt = _runtime_or_none()
        if rt is None:
            return ""
        pid = _ax_pid(rt, ref)
        app = _app_for_pid(rt, pid)
        return _app_name_of(rt, app)

    # --- дерево доступности -------------------------------------------------
    def element_info(self, ref: Any) -> Element:
        """Быстрая и безопасная информация об элементу по AXUIElement ref."""
        rt = _runtime_or_none()
        if rt is None:
            return Element(ref=ref, role="unknown")
        try:
            return _element(rt, ref)
        except Exception:
            return Element(ref=ref, role="unknown")

    def children(self, ref: Any) -> list[Element]:
        """Прямые дети AX-элемента; пустой список, если дерево недоступно."""
        rt = _runtime_or_none()
        if rt is None or ref is None:
            return []
        error, ax_children = _ax_attr_ex(rt, ref, rt.c.children)
        if error != _AX_OK or not ax_children:
            return []
        result: list[Element] = []
        try:
            iterator = list(ax_children)
        except Exception:
            return []
        for child in iterator:
            try:
                result.append(_element(rt, child))
            except Exception:
                continue
        return result

    # --- действия и ввод ----------------------------------------------------
    def invoke(self, ref: Any, preferred: tuple[str, ...]) -> Optional[str]:
        """Выполнить нативное AX-действие (Press/Confirm/ShowMenu)."""
        rt = _runtime_or_none()
        if rt is None or ref is None:
            return None
        available = _ax_actions(rt, ref)
        by_name = {_norm_action(name): name for name in available}
        candidates: list[str] = []
        for item in preferred or ():
            candidates.append(_action_name(rt, item))
            candidates.append(str(item))
        candidates.extend([rt.c.press, rt.c.confirm, rt.c.show_menu])
        candidates.extend(available)
        for candidate in candidates:
            native = by_name.get(_norm_action(candidate))
            if native is None:
                continue
            if _ax_perform(rt, ref, native) == _AX_OK:
                return f"AX action {native}"
        return None

    def focus_element(self, ref: Any) -> str:
        """Установить kAXFocusedAttribute у элемента."""
        rt = _runtime()
        error = _ax_set(rt, ref, rt.c.focused, True)
        if error == _AX_OK:
            return "AXFocused"
        if error == _AX_ERR_API_DISABLED:
            return f"focus недоступен (-25211). {_AX_HINT}"
        return f"не удалось установить фокус (AX error {error})"

    def set_text(self, ref: Any, text: str) -> str:
        """Заменить значение элемента через kAXValueAttribute."""
        rt = _runtime()
        error = _ax_set(rt, ref, rt.c.value, str(text))
        if error == _AX_OK:
            return "AXValue"
        if error == _AX_ERR_API_DISABLED:
            return f"set_text недоступен (-25211). {_AX_HINT}"
        return f"не удалось установить текст (AX error {error})"

    def select(self, ref: Any, text: Optional[str], children: list[Element]) -> str:
        """Выбрать пункт по имени (или следующий за выбранным) и нажать его."""
        rt = _runtime()
        items = list(children) if children else self.children(ref)
        if not items:
            return "нет доступных пунктов для выбора"

        target: Optional[Element] = None
        if text:
            needle = text.strip().casefold()
            for item in items:
                label = (item.name or "").strip().casefold()
                if needle and (label == needle or needle in label):
                    target = item
                    break
        else:
            selected = next(
                (i for i, item in enumerate(items) if "selected" in item.states or "focused" in item.states),
                -1,
            )
            if 0 <= selected < len(items) - 1:
                target = items[selected + 1]
            elif items:
                target = items[0]

        if target is None:
            return f"пункт {text!r} не найден"
        performed = self.invoke(target.ref, ("press", "confirm"))
        if performed:
            return f"select {target.name or ''!r}: {performed}"
        error = _ax_set(rt, target.ref, rt.c.selected, True)
        if error == _AX_OK:
            return f"select {target.name or ''!r}: AXSelected"
        return f"не удалось выбрать {target.name or text!r} (AX error {error})"

    def send_key(self, key: str) -> str:
        """Отправить одну клавишу (Return/Tab/Escape/Up/F5/...) через CGEvent."""
        rt = _runtime()
        raw = str(key or "").strip()
        if not raw:
            return "пустой код клавиши"

        parts = [part.strip().casefold() for part in raw.split("+") if part.strip()]
        modifiers, key_part = parts[:-1], parts[-1]
        keycode = _VK.get(key_part)
        if keycode is None and len(key_part) == 1:
            keycode = _VK.get(key_part.casefold())
        if keycode is None:
            # Неизвестный символ —layout-независимый Unicode-путь.
            return self.type_text(raw)

        flags = 0
        for modifier in modifiers:
            constant = _MOD_FLAGS.get(modifier)
            if constant is None:
                return f"неизвестный модификатор {modifier!r}"
            flags |= int(getattr(rt.quartz, constant, _MOD_FLAG_FALLBACK[constant]))

        posted = 0
        for down in (True, False):
            try:
                event = rt.quartz.CGEventCreateKeyboardEvent(None, keycode, down)
                if flags and event is not None:
                    rt.quartz.CGEventSetFlags(event, flags)
                if _post_event(rt, event):
                    posted += 1
            except Exception:
                continue
        if posted:
            return f"CGEvent key {raw} (vk={keycode})"
        return f"не удалось отправить клавишу {raw!r}"

    def type_text(self, text: str) -> str:
        """Layout-независимый ввод в сфокусированный элемент."""
        rt = _runtime()
        content = str(text)
        if not content:
            return "пустой текст"

        # 1) Предпочтительный путь: записать AXValue сфокусированного элемента.
        focused = None
        app = _frontmost_app(rt)
        try:
            pid = int(app.pid()) if app is not None else 0
        except Exception:
            pid = 0
        app_element = _app_element(rt, pid)
        if app_element is not None:
            focused = _ax_attr(rt, app_element, rt.c.focused_element, None)
        if focused is not None and _ax_settable(rt, focused, rt.c.value) is True:
            if _ax_set(rt, focused, rt.c.value, content) == _AX_OK:
                return "AXValue (focused element)"

        # 2) Fallback: Unicode CGEvent (работает и в приложениях без AXValue).
        posted = 0
        for chunk in _chunks(content, 20):
            try:
                down = rt.quartz.CGEventCreateKeyboardEvent(None, 0, True)
                if down is not None:
                    rt.quartz.CGEventKeyboardSetUnicodeString(down, len(chunk), chunk)
                    if _post_event(rt, down):
                        posted += 1
                up = rt.quartz.CGEventCreateKeyboardEvent(None, 0, False)
                if _post_event(rt, up):
                    posted += 1
            except Exception:
                continue
        if posted:
            return f"CGEvent Unicode text ({len(content)} chars)"
        return "не удалось ввести текст"

    def mouse_click(self, bbox: dict[str, int], button: str = "left", double: bool = False) -> str:
        """Клик мышью по центру bbox в глобальных координатах экрана."""
        # Сначала проверяем аргументы: невалидный bbox — ошибка вызова,
        # а не ошибка окружения (даже если PyObjC ещё не загружен).
        center = _bbox_center(bbox)
        if center is None:
            raise RuntimeError(
                f"невалидный bbox для mouse_click: {bbox!r} "
                "(ожидаются конечные x, y, width>0, height>0)"
            )
        side = str(button or "left").strip().casefold()
        if side not in ("left", "right"):
            raise RuntimeError(f"неподдерживаемая кнопка мыши: {button!r} (нужно left или right)")
        rt = _runtime()
        x, y = center
        try:
            rt.quartz.CGWarpMouseCursorPosition(_ax_point(rt, x, y))
        except Exception:
            pass

        if side == "left":
            down_type = int(getattr(rt.quartz, "kCGEventLeftMouseDown", 1))
            up_type = int(getattr(rt.quartz, "kCGEventLeftMouseUp", 2))
            mouse_button = int(getattr(rt.quartz, "kCGMouseButtonLeft", 0))
        else:
            down_type = int(getattr(rt.quartz, "kCGEventRightMouseDown", 3))
            up_type = int(getattr(rt.quartz, "kCGEventRightMouseUp", 4))
            mouse_button = int(getattr(rt.quartz, "kCGMouseButtonRight", 1))
        click_state = int(getattr(rt.quartz, "kCGMouseEventClickState", 1))
        point = _ax_point(rt, x, y)

        posted = 0
        clicks = 2 if double else 1
        try:
            for index in range(clicks):
                state = index + 1 if double else 1
                for event_type in (down_type, up_type):
                    event = rt.quartz.CGEventCreateMouseEvent(
                        None, event_type, point, mouse_button
                    )
                    if event is None:
                        continue
                    try:
                        rt.quartz.CGEventSetIntegerValueField(event, click_state, state)
                    except Exception:
                        pass
                    if _post_event(rt, event):
                        posted += 1
        except Exception:
            pass
        if not posted:
            return f"не удалось отправить клик мыши в ({x}, {y})"
        kind = "double" if double else "single"
        return f"CGEvent {kind} {side} click at ({x}, {y})"


def _safe_pid(app: Any) -> int:
    """PID без исключений — для сортировки приложений."""
    try:
        return int(app.pid())
    except Exception:
        return 0


def _bbox_center(bbox: Any) -> Optional[tuple[float, float]]:
    """Центр валидного bbox или None."""
    if not isinstance(bbox, dict):
        return None
    x = _number(bbox.get("x"))
    y = _number(bbox.get("y"))
    width = _number(bbox.get("width"))
    height = _number(bbox.get("height"))
    if None in (x, y, width, height) or width <= 0 or height <= 0:
        return None
    return x + width / 2.0, y + height / 2.0


def _chunks(text: str, size: int) -> list[str]:
    """Разбить строку на куски для CGEventKeyboardSetUnicodeString."""
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]
