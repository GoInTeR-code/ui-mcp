"""Бэкенд Windows UI Automation (UIA) для кроссплатформенного ``ui-mcp``.

Установка зависимостей::

    pip install mcp uiautomation

Основной API — пакет ``uiautomation`` (на базе ``comtypes``). Работа с
foreground-окном, мышью, клавиатурой, буфером обмена и именами процессов
выполняется напрямую через ``ctypes`` (user32/kernel32): ``pywin32`` не нужен,
а ``psutil`` не обязателен и не используется. Специальных разрешений
(administrator / debug privilege) не требуется — достаточно обычного
пользовательского доступа к Windows UI Automation.

Модуль можно импортировать и на других ОС: ``uiautomation`` и нативные
библиотеки подгружаются лениво, а :meth:`WindowsBackend.ensure` вернёт
понятную ошибку, если бэкенд запущен не на Windows.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Any, Optional

from models import Element, WindowInfo

from .base import Backend

__all__ = ["WindowsBackend"]

_UNSET = object()

# --- Константы Win32 -------------------------------------------------------

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_QUERY_INFORMATION = 0x0400
GMEM_MOVEABLE = 0x0002
CF_UNICODETEXT = 13

SW_RESTORE = 9

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010

KEYEVENTF_KEYUP = 0x0002

STATE_SYSTEM_SELECTED = 0x00000002
STATE_SYSTEM_FOCUSED = 0x00000004
STATE_SYSTEM_UNAVAILABLE = 0x00000001
STATE_SYSTEM_CHECKED = 0x00000010
STATE_SYSTEM_READONLY = 0x00000040
STATE_SYSTEM_INVISIBLE = 0x00008000
STATE_SYSTEM_OFFSCREEN = 0x00010000
STATE_SYSTEM_FOCUSABLE = 0x00100000

# Виртуальные коды клавиш: имена, которые приходят из ядра/навыка.
_VK_MAP: dict[str, int] = {
    "return": 0x0D,
    "enter": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "backspace": 0x08,
    "bksp": 0x08,
    "space": 0x20,
    "spacebar": 0x20,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "prior": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "next": 0x22,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "meta": 0x5B,
    "capslock": 0x14,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "pause": 0x13,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "apps": 0x5D,
    "menu": 0x5D,
    ".": 0xBE,
    ",": 0xBC,
    ";": 0xBA,
    "/": 0xBF,
    "\\": 0xDC,
    "`": 0xC0,
    "[": 0xDB,
    "]": 0xDD,
    "'": 0xDE,
    "-": 0xBD,
    "=": 0xBB,
}
for _i in range(1, 25):
    _VK_MAP[f"f{_i}"] = 0x6F + _i
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    _VK_MAP[_ch.casefold()] = ord(_ch)
for _digit in range(10):
    _VK_MAP[str(_digit)] = 0x30 + _digit

_MODIFIER_KEYS = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "meta": 0x5B,
    "cmd": 0x5B,
}

# Имена ARIA/UIA -> AT-SPI-подобные роли в нижнем регистре.
_ROLE_MAP: dict[str, str] = {
    "WindowControl": "frame",
    "ButtonControl": "push button",
    "SplitButtonControl": "push button",
    "DropDownButtonControl": "push button",
    "EditControl": "text",
    "TextControl": "label",
    "CheckBoxControl": "check box",
    "RadioButtonControl": "radio button",
    "ComboBoxControl": "combo box",
    "ListControl": "list",
    "ListItemControl": "list item",
    "MenuControl": "menu",
    "MenuItemControl": "menu item",
    "MenuBarControl": "menu bar",
    "ToolBarControl": "tool bar",
    "StatusBarControl": "status bar",
    "TreeControl": "tree",
    "TreeItemControl": "tree item",
    "TabControl": "page tab list",
    "TabItemControl": "page tab",
    "TableControl": "table",
    "DataGridControl": "table",
    "DataItemControl": "table cell",
    "HeaderControl": "table header",
    "HeaderItemControl": "table header item",
    "GroupControl": "panel",
    "PaneControl": "panel",
    "CustomControl": "panel",
    "DocumentControl": "document",
    "HyperlinkControl": "link",
    "ImageControl": "image",
    "ProgressBarControl": "progress bar",
    "SliderControl": "slider",
    "SpinnerControl": "spin button",
    "ScrollBarControl": "scroll bar",
    "SeparatorControl": "separator",
    "ThumbControl": "thumb",
    "CalendarControl": "calendar",
    "TooltipControl": "tool tip",
    "ToolTipControl": "tool tip",
}
_ROLE_MAP.update({key.casefold(): value for key, value in list(_ROLE_MAP.items())})

# Псевдонимы нативных действий (из preferred-списка ядра).
_ACTION_ALIASES: dict[str, str] = {
    "invoke": "invoke",
    "invoking": "invoke",
    "press": "invoke",
    "click": "invoke",
    "push": "invoke",
    "activate": "invoke",
    "action": "invoke",
    "select": "select",
    "selection": "select",
    "selectionitem": "select",
    "selection item": "select",
    "choose": "select",
    "toggle": "toggle",
    "check": "toggle",
    "uncheck": "toggle",
    "switch": "toggle",
    "default": "legacy",
    "default action": "legacy",
    "do default action": "legacy",
    "doaction": "legacy",
    "legacy": "legacy",
    "legacy accessible": "legacy",
}
_ACTION_ORDER = ("invoke", "select", "toggle", "legacy")

_AUTO: Any = None
_AUTO_TRIED = False
_WIN_API: dict[str, Any] = {}


def _get_auto() -> Any:
    """Лениво импортировать ``uiautomation``; вернуть None, если нет пакета."""
    global _AUTO, _AUTO_TRIED
    if _AUTO is not None:
        return _AUTO
    if _AUTO_TRIED:
        return None
    _AUTO_TRIED = True
    try:
        import uiautomation  # type: ignore[import-not-found]

        _AUTO = uiautomation
    except Exception:
        _AUTO = None
    return _AUTO


def _win_module(name: str) -> Any:
    """Лениво получить user32/kernel32 с настроенными прототипами функций."""
    if name in _WIN_API:
        return _WIN_API[name]
    if sys.platform != "win32":
        _WIN_API[name] = None
        return None
    try:
        import ctypes
        from ctypes import wintypes

        mod = getattr(ctypes.windll, name)
        if name == "user32":
            mod.GetForegroundWindow.restype = wintypes.HWND
            mod.SetForegroundWindow.argtypes = [wintypes.HWND]
            mod.SetForegroundWindow.restype = wintypes.BOOL
            mod.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            mod.ShowWindow.restype = wintypes.BOOL
            mod.BringWindowToTop.argtypes = [wintypes.HWND]
            mod.BringWindowToTop.restype = wintypes.BOOL
            mod.IsWindowVisible.argtypes = [wintypes.HWND]
            mod.IsWindowVisible.restype = wintypes.BOOL
            mod.SetFocus.argtypes = [wintypes.HWND]
            mod.SetFocus.restype = wintypes.HWND
            mod.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
            mod.SetCursorPos.restype = wintypes.BOOL
            mod.mouse_event.argtypes = [
                wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                wintypes.DWORD, ctypes.c_size_t,
            ]
            mod.keybd_event.argtypes = [
                wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t,
            ]
            mod.GetWindowThreadProcessId.argtypes = [
                wintypes.HWND, ctypes.POINTER(wintypes.DWORD),
            ]
            mod.GetWindowThreadProcessId.restype = wintypes.DWORD
            mod.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
            mod.AttachThreadInput.restype = wintypes.BOOL
            mod.OpenClipboard.argtypes = [wintypes.HWND]
            mod.OpenClipboard.restype = wintypes.BOOL
            mod.CloseClipboard.restype = wintypes.BOOL
            mod.EmptyClipboard.restype = wintypes.BOOL
            mod.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
            mod.SetClipboardData.restype = wintypes.HANDLE
        elif name == "kernel32":
            mod.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            mod.OpenProcess.restype = wintypes.HANDLE
            mod.CloseHandle.argtypes = [wintypes.HANDLE]
            mod.CloseHandle.restype = wintypes.BOOL
            mod.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ]
            mod.QueryFullProcessImageNameW.restype = wintypes.BOOL
            mod.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
            mod.GlobalAlloc.restype = wintypes.HANDLE
            mod.GlobalLock.argtypes = [wintypes.HANDLE]
            mod.GlobalLock.restype = ctypes.c_void_p
            mod.GlobalUnlock.argtypes = [wintypes.HANDLE]
            mod.GlobalUnlock.restype = wintypes.BOOL
            mod.GlobalFree.argtypes = [wintypes.HANDLE]
            mod.GlobalFree.restype = wintypes.HANDLE
            mod.GetCurrentThreadId.restype = wintypes.DWORD
        _WIN_API[name] = mod
        return mod
    except Exception:
        _WIN_API[name] = None
        return None


def _user32() -> Any:
    return _win_module("user32")


def _kernel32() -> Any:
    return _win_module("kernel32")


def _safe_int(value: Any, default: int = 0) -> int:
    """Безопасное приведение COM-чисел к int."""
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_str(value: Any) -> str:
    """Безопасное приведение BSTR/COM-значения к строке."""
    if value is None:
        return ""
    try:
        if isinstance(value, bytes):
            return value.decode("utf-8", "replace")
        return str(value)
    except Exception:
        return ""


def _foreground_hwnd() -> int:
    """HWND активного окна или 0, если определить его нельзя."""
    user32 = _user32()
    if user32 is None:
        return 0
    try:
        return _safe_int(user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _window_thread(hwnd: int) -> int:
    """Поток, создавший окно — нужен для AttachThreadInput."""
    user32 = _user32()
    if user32 is None or not hwnd:
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        pid = wintypes.DWORD(0)
        return _safe_int(user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)))
    except Exception:
        return 0


def _force_foreground(hwnd: int) -> bool:
    """Поднять окно и сделать его foreground, обходя ограничение Windows."""
    user32 = _user32()
    if user32 is None or not hwnd:
        return False
    try:
        if _foreground_hwnd() == hwnd:
            return True
    except Exception:
        pass
    try:
        user32.ShowWindow(hwnd, SW_RESTORE)
    except Exception:
        pass
    try:
        user32.BringWindowToTop(hwnd)
    except Exception:
        pass
    try:
        user32.SetForegroundWindow(hwnd)
        if _foreground_hwnd() == hwnd:
            return True
    except Exception:
        pass
    #Foreground lock: временно подключаем очередь ввода к потоку активного окна.
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = _kernel32()
        current = _safe_int(kernel32.GetCurrentThreadId()) if kernel32 is not None else 0
        foreground_thread = _window_thread(_foreground_hwnd())
        own_thread = _window_thread(hwnd)
        if current and foreground_thread and foreground_thread != current:
            user32.AttachThreadInput(current, foreground_thread, True)
            try:
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
            finally:
                user32.AttachThreadInput(current, foreground_thread, False)
        if current and own_thread and own_thread != current:
            user32.AttachThreadInput(current, own_thread, True)
            try:
                user32.SetFocus(hwnd)
            finally:
                user32.AttachThreadInput(current, own_thread, False)
    except Exception:
        pass
    try:
        return _foreground_hwnd() == hwnd
    except Exception:
        return False


def _process_name(pid: int) -> str:
    """Имя процесса по PID через kernel32/psapi (без psutil и pywin32)."""
    if not pid:
        return ""
    kernel32 = _kernel32()
    if kernel32 is None:
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        handle = None
        try:
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
            if not handle:
                return ""
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
            # Запасной путь для старых систем.
            try:
                psapi = ctypes.windll.psapi
                psapi.GetModuleBaseNameW.argtypes = [
                    wintypes.HANDLE, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD,
                ]
                psapi.GetModuleBaseNameW.restype = wintypes.DWORD
                short = ctypes.create_unicode_buffer(260)
                if psapi.GetModuleBaseNameW(handle, None, short, len(short)):
                    return short.value
            except Exception:
                pass
        finally:
            if handle:
                try:
                    kernel32.CloseHandle(handle)
                except Exception:
                    pass
    except Exception:
        pass
    return ""


def _vk_code(name: str) -> Optional[int]:
    """Преобразовать имя клавиши Return/Up/F5/... в Virtual-Key код."""
    text = _safe_str(name).strip()
    key = text.casefold().replace("_", " ").replace(" ", "")
    if key in _VK_MAP:
        return _VK_MAP[key]
    if key.startswith("f") and key[1:].isdigit():
        number = int(key[1:])
        if 1 <= number <= 24:
            return 0x6F + number
    if len(text) == 1:
        return ord(text.upper()) if text.isascii() else None
    return None


def _key_event(vk: int, up: bool = False) -> bool:
    """Одно событие keybd_event; модификаторы проверять не нужно."""
    user32 = _user32()
    if user32 is None:
        return False
    try:
        user32.keybd_event(vk & 0xFF, 0, KEYEVENTF_KEYUP if up else 0, 0)
        return True
    except Exception:
        return False


def _send_key_combo(spec: str) -> str:
    """Отправить комбинацию вида Ctrl+V / Alt+F4 / Shift+Tab."""
    user32 = _user32()
    if user32 is None:
        raise RuntimeError("Отправка клавиш доступна только на Windows (user32 недоступен)")
    parts = [part.strip() for part in _safe_str(spec).split("+") if part.strip()]
    if not parts:
        raise ValueError("Пустая комбинация клавиш")
    modifiers: list[int] = []
    main: Optional[str] = None
    for part in parts:
        modifier = _MODIFIER_KEYS.get(part.casefold())
        if modifier is not None and main is None and len(parts) > 1:
            modifiers.append(modifier)
        else:
            main = part
    if main is None:
        main = parts[-1]
    vk = _vk_code(main)
    if vk is None:
        raise ValueError(f"Неизвестная клавиша: {main!r}")
    for modifier in modifiers:
        _key_event(modifier, False)
    try:
        _key_event(vk, False)
    finally:
        _key_event(vk, True)
        for modifier in reversed(modifiers):
            _key_event(modifier, True)
    label = "+".join(parts)
    return f"keybd_event({label}, VK=0x{vk:02X})"


def _set_clipboard_text(text: str) -> bool:
    """Положить UTF-16 текст в буфер обмена в формате CF_UNICODETEXT."""
    user32 = _user32()
    kernel32 = _kernel32()
    if user32 is None or kernel32 is None:
        return False
    try:
        import ctypes

        data = text.encode("utf-16-le") + b"\x00\x00"
        for _ in range(5):
            try:
                if user32.OpenClipboard(None):
                    break
            except Exception:
                pass
            time.sleep(0.02)
        else:
            return False
        handle = None
        pointer = None
        try:
            if not user32.EmptyClipboard():
                return False
            handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not handle:
                return False
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                return False
            ctypes.memmove(pointer, data, len(data))
            kernel32.GlobalUnlock(handle)
            pointer = None
            if not user32.SetClipboardData(CF_UNICODETEXT, handle):
                return False
            handle = None  # владельцем буфера стала система
            return True
        finally:
            if pointer is not None:
                try:
                    kernel32.GlobalUnlock(handle)
                except Exception:
                    pass
            if handle:
                try:
                    kernel32.GlobalFree(handle)
                except Exception:
                    pass
            try:
                user32.CloseClipboard()
            except Exception:
                pass
    except Exception:
        return False


def _paste_via_clipboard(text: str) -> bool:
    """Вставка через буфер обмена + Ctrl+V — не зависит от раскладки."""
    if not _set_clipboard_text(text):
        return False
    try:
        time.sleep(0.03)
        _send_key_combo("Ctrl+V")
        time.sleep(0.05)
        return True
    except Exception:
        return False

# --- Работа с UIA-элементами ------------------------------------------------


def _prop(obj: Any, name: str, default: Any = None, cache: Optional[dict] = None) -> Any:
    """Прочитать свойство COM-объекта, подавив любые COM-исключения."""
    key = "prop:" + name
    if cache is not None and key in cache:
        return cache[key]
    value = default
    try:
        candidate = getattr(obj, name)
        if not callable(candidate):
            value = candidate
    except Exception:
        value = default
    if cache is not None:
        cache[key] = value
    return value


def _pattern(control: Any, getter: str, cache: Optional[dict] = None) -> Any:
    """Получить UIA-паттерн; absent/недоступный паттерн = None."""
    key = "pattern:" + getter
    if cache is not None and key in cache:
        return cache[key]
    result = None
    try:
        method = getattr(control, getter, None)
        if callable(method):
            result = method()
    except Exception:
        result = None
    if cache is not None:
        cache[key] = result
    return result


def _pattern_prop(pattern: Any, name: str, default: Any = None) -> Any:
    """Свойство паттерна: сначала Current.<name>, затем <name> напрямую."""
    if pattern is None:
        return default
    sources: list[Any] = []
    try:
        sources.append(pattern.Current)
    except Exception:
        pass
    sources.append(pattern)
    for source in sources:
        if source is None:
            continue
        try:
            value = getattr(source, name)
            if value is not None and not callable(value):
                return value
        except Exception:
            continue
    return default


def _call(obj: Any, method: str, *args: Any) -> bool:
    """Вызвать метод COM-объекта; True только при успешном вызове."""
    try:
        function = getattr(obj, method, None)
        if not callable(function):
            return False
        function(*args)
        return True
    except Exception:
        return False


def _coerce_control(ref: Any) -> Any:
    """Привести непрозрачный ref к UIA Control (или вернуть как есть)."""
    if ref is None:
        return None
    if any(hasattr(ref, attr) for attr in ("GetChildren", "ControlType", "ControlTypeName")):
        return ref
    if isinstance(ref, int) and ref:
        auto = _get_auto()
        if auto is not None:
            try:
                return auto.ControlFromHandle(ref)
            except Exception:
                return None
    return ref


def _top_level(control: Any) -> Any:
    """Верхний предок элемента (окно), с безопасным обходом вручную."""
    if control is None:
        return None
    try:
        top = getattr(control, "GetTopLevelControl", None)
    except Exception:
        top = None
    if callable(top):
        try:
            result = top()
            if result is not None:
                return result
        except Exception:
            pass
    auto = _get_auto()
    root = None
    if auto is not None:
        try:
            root = auto.GetRootControl()
        except Exception:
            root = None
    current = control
    for _ in range(32):
        try:
            parent_fn = getattr(current, "GetParent", None)
        except Exception:
            parent_fn = None
        if not callable(parent_fn):
            break
        parent = None
        try:
            parent = parent_fn()
        except Exception:
            break
        if parent is None or parent is root:
            break
        if root is not None and _safe_int(_prop(parent, "NativeWindowHandle", -1)) == 0 \
                and _safe_str(_prop(parent, "Name", "")) == _safe_str(_prop(root, "Name", "")):
            break
        current = parent
    return current


def _role(control: Any, cache: Optional[dict] = None) -> str:
    """UIA ControlTypeName -> AT-SPI-подобная роль нижнего регистра."""
    name = _safe_str(_prop(control, "ControlTypeName", "", cache)).strip()
    if not name:
        method = _prop(control, "GetControlTypeName", None, cache)
        if callable(method):
            try:
                name = _safe_str(method())
            except Exception:
                name = ""
    if not name:
        auto = _get_auto()
        control_type = _prop(control, "ControlType", None, cache)
        if auto is not None and control_type is not None:
            try:
                for attr in dir(getattr(auto, "ControlType", object())):
                    if attr.startswith("_"):
                        continue
                    if getattr(auto.ControlType, attr) == control_type:
                        name = attr
                        break
            except Exception:
                pass
    if not name:
        return "unknown"
    if name in _ROLE_MAP:
        return _ROLE_MAP[name]
    if name.endswith("Control"):
        stripped = name[:-len("Control")]
        return _ROLE_MAP.get(stripped, _ROLE_MAP.get(stripped.casefold(), "unknown"))
    return _ROLE_MAP.get(name + "Control", _ROLE_MAP.get(name.casefold(), "unknown"))


def _toggle_is_on(state: Any) -> bool:
    """Проверить ToggleState_On без жёсткой привязки к типу enum."""
    if state is None:
        return False
    auto = _get_auto()
    if auto is not None:
        try:
            on_value = getattr(auto, "ToggleState_On", 1)
            if state == on_value:
                return True
        except Exception:
            pass
    text = _safe_str(state).casefold()
    return "on" in text and "indeterminate" not in text


def _legacy_state(pattern: Any) -> int:
    """Биты состояния LegacyIAccessible (STATE_SYSTEM_*)."""
    value = _pattern_prop(pattern, "State", 0)
    return _safe_int(value)


def _states(control: Any, cache: Optional[dict] = None) -> list[str]:
    """Свойства UIA -> список AT-SPI-подобных состояний."""
    states: list[str] = []
    enabled = _prop(control, "IsEnabled", True, cache)
    if enabled is None or bool(enabled):
        states.append("enabled")
    if bool(_prop(control, "HasKeyboardFocus", False, cache)):
        states.append("focused")
    if bool(_prop(control, "IsKeyboardFocusable", False, cache)):
        states.append("focusable")
    if not bool(_prop(control, "IsOffscreen", False, cache)):
        states.extend(("showing", "visible"))

    legacy = _pattern(control, "GetLegacyIAccessiblePattern", cache)
    legacy_bits = _legacy_state(legacy) if legacy is not None else 0

    value_pattern = _pattern(control, "GetValuePattern", cache)
    readonly = _pattern_prop(value_pattern, "IsReadOnly", None)
    if readonly is None:
        readonly = _prop(control, "IsReadOnly", None, cache)
    if readonly is None and legacy_bits:
        readonly = bool(legacy_bits & STATE_SYSTEM_READONLY)
    if bool(readonly):
        states.append("readonly")

    selection = _pattern(control, "GetSelectionItemPattern", cache)
    selected = _pattern_prop(selection, "IsSelected", None)
    if selected is None:
        selected = _prop(control, "IsSelected", None, cache)
    if selected is None and legacy_bits:
        selected = bool(legacy_bits & STATE_SYSTEM_SELECTED)
    if bool(selected):
        states.append("selected")

    toggle = _pattern(control, "GetTogglePattern", cache)
    toggle_state = _pattern_prop(toggle, "ToggleState", None)
    checked = _toggle_is_on(toggle_state) if toggle_state is not None else bool(
        legacy_bits & STATE_SYSTEM_CHECKED
    )
    if not checked and "selected" in states and _role(control, cache) == "radio button":
        checked = True
    if checked:
        states.append("checked")
    return states


def _get_value(control: Any, cache: Optional[dict] = None) -> Any:
    """Текстовое значение элемента: ValuePattern, Legacy, TextPattern."""
    value_pattern = _pattern(control, "GetValuePattern", cache)
    if value_pattern is not None:
        value = _pattern_prop(value_pattern, "Value")
        if value is not None:
            return _safe_str(value)
    direct = _prop(control, "Value", None, cache)
    if direct is not None:
        return _safe_str(direct)
    legacy = _pattern(control, "GetLegacyIAccessiblePattern", cache)
    if legacy is not None:
        value = _pattern_prop(legacy, "Value")
        if value:
            return _safe_str(value)
    text_pattern = _pattern(control, "GetTextPattern", cache)
    if text_pattern is not None:
        try:
            document = text_pattern.DocumentRange
            if document is not None:
                value = document.GetText(-1)
                if value:
                    return _safe_str(value)
        except Exception:
            pass
    return None


def _bbox(control: Any, cache: Optional[dict] = None) -> Optional[dict[str, int]]:
    """BoundingRectangle -> {"x", "y", "width", "height"} в координатах экрана."""
    key = "bbox"
    if cache is not None and key in cache:
        return cache[key]
    result: Optional[dict[str, int]] = None
    rect = _prop(control, "BoundingRectangle", None, cache)
    if rect is not None:
        values: list[Any] = []
        if isinstance(rect, (tuple, list)) and len(rect) >= 4:
            values = list(rect[:4])
        else:
            for lower, upper in (
                ("left", "Left"), ("top", "Top"),
                ("right", "Right"), ("bottom", "Bottom"),
            ):
                value = _prop(rect, lower, _UNSET)
                if value is _UNSET:
                    value = _prop(rect, upper, None)
                values.append(value)
        if len(values) == 4 and all(value is not None for value in values):
            left, top, right, bottom = (_safe_int(value) for value in values)
            result = {
                "x": left,
                "y": top,
                "width": max(0, right - left),
                "height": max(0, bottom - top),
            }
    if cache is not None:
        cache[key] = result
    return result


def _description(control: Any, cache: Optional[dict] = None) -> str:
    """Описание элемента из LegacyIAccessible/HelpText."""
    legacy = _pattern(control, "GetLegacyIAccessiblePattern", cache)
    description = _pattern_prop(legacy, "Description", "") if legacy is not None else ""
    if not description:
        description = _prop(control, "HelpText", "", cache)
    if not description:
        description = _prop(control, "FullDescription", "", cache)
    return _safe_str(description)


def _available_actions(control: Any, cache: Optional[dict] = None) -> list[str]:
    """Имена доступных паттернов — для отладки селекторов."""
    names: list[str] = []
    for getter, label in (
        ("GetInvokePattern", "Invoke"),
        ("GetSelectionItemPattern", "Select"),
        ("GetTogglePattern", "Toggle"),
        ("GetLegacyIAccessiblePattern", "DoDefaultAction"),
        ("GetValuePattern", "SetValue"),
        ("GetExpandCollapsePattern", "Expand"),
    ):
        if _pattern(control, getter, cache) is not None:
            names.append(label)
    return names


def _preferred_actions(preferred: Any) -> list[str]:
    """Упорядочить нативные действия с учётом preferred-имён ядра."""
    keys: list[str] = []
    for item in preferred or ():
        text = _safe_str(item).strip().casefold().replace("_", " ")
        key = _ACTION_ALIASES.get(text)
        if key is None:
            for alias, candidate in _ACTION_ALIASES.items():
                if alias in text:
                    key = candidate
                    break
        if key is not None and key not in keys:
            keys.append(key)
    for key in _ACTION_ORDER:
        if key not in keys:
            keys.append(key)
    return keys


def _do_action(control: Any, key: str) -> Optional[str]:
    """Выполнить одно нативное действие; None, если паттерн недоступен."""
    if key == "invoke":
        pattern = _pattern(control, "GetInvokePattern")
        if pattern is not None and _call(pattern, "Invoke"):
            return "InvokePattern.Invoke()"
    elif key == "select":
        pattern = _pattern(control, "GetSelectionItemPattern")
        if pattern is not None and _call(pattern, "Select"):
            return "SelectionItemPattern.Select()"
    elif key == "toggle":
        pattern = _pattern(control, "GetTogglePattern")
        if pattern is not None and _call(pattern, "Toggle"):
            return "TogglePattern.Toggle()"
    elif key == "legacy":
        pattern = _pattern(control, "GetLegacyIAccessiblePattern")
        if pattern is not None and _call(pattern, "DoDefaultAction"):
            return "LegacyIAccessiblePattern.DoDefaultAction()"
    return None

class WindowsBackend(Backend):
    """Бэкенд доступности Windows через UI Automation + ctypes."""

    name = "uia"

    def ensure(self) -> None:
        """Проверить ОС, зависимости и доступность desktop root."""
        if sys.platform != "win32":
            raise RuntimeError(
                f"Бэкенд 'uia' работает только на Windows (текущая ОС: {sys.platform})."
            )
        if _get_auto() is None:
            raise RuntimeError(
                "Не установлен пакет uiautomation. Выполните: pip install mcp uiautomation"
            )
        if _user32() is None:
            raise RuntimeError("Не удалось загрузить user32.dll через ctypes")
        try:
            root = _get_auto().GetRootControl()
        except Exception as exc:
            raise RuntimeError(
                f"Не удалось получить корень UI Automation: {exc}. "
                "Проверьте, что UI Automation доступен в этой сессии."
            ) from exc
        if root is None:
            raise RuntimeError("Корень UI Automation (desktop) недоступен")

    def diagnostics(self) -> dict[str, Any]:
        """Диагностика без исключений: версии, UIA, hwnd, список приложений."""
        checks: dict[str, Any] = {}
        result: dict[str, Any] = {
            "ok": False,
            "source": self.name,
            "checks": checks,
            "apps": [],
        }
        try:
            checks["python"] = sys.version.split()[0]
        except Exception:
            checks["python"] = ""
        try:
            checks["platform"] = sys.platform
            checks["ctypes_user32"] = _user32() is not None
            checks["ctypes_kernel32"] = _kernel32() is not None
        except Exception:
            checks["platform"] = "unknown"
        try:
            auto = _get_auto()
        except Exception:
            auto = None
        checks["uiautomation"] = auto is not None

        root_ok = False
        if auto is not None:
            try:
                root = auto.GetRootControl()
                root_ok = root is not None
                checks["desktop_root"] = root_ok
                checks["root_name"] = _safe_str(_prop(root, "Name", ""))[:120]
            except Exception as exc:
                checks["desktop_root"] = False
                checks["root_error"] = _safe_str(exc)[:200]
        else:
            checks["desktop_root"] = False
        try:
            checks["foreground_hwnd"] = _foreground_hwnd()
        except Exception:
            checks["foreground_hwnd"] = 0
        try:
            windows = self.windows()[:8]
            result["apps"] = [
                {"app": window.app, "pid": window.pid, "title": window.title}
                for window in windows
            ]
        except Exception as exc:
            result["apps"] = []
            result["apps_error"] = _safe_str(exc)[:200]
        result["ok"] = bool(checks.get("uiautomation")) and root_ok
        if not result["ok"] and sys.platform != "win32":
            result["error"] = "бэкенд UIA доступен только на Windows"
        return result

    def windows(self) -> list[WindowInfo]:
        """Окна верхнего уровня, для которых доступно дерево UIA."""
        auto = _get_auto()
        if auto is None:
            return []
        try:
            root = auto.GetRootControl()
            if root is None:
                return []
            top_controls = root.GetChildren() or []
        except Exception:
            return []
        try:
            foreground = _foreground_hwnd()
        except Exception:
            foreground = 0
        result: list[WindowInfo] = []
        for control in top_controls:
            try:
                hwnd = _safe_int(_prop(control, "NativeWindowHandle", 0))
                control_type = _safe_str(_prop(control, "ControlTypeName", ""))
                if not hwnd and not control_type.endswith("WindowControl"):
                    continue
                pid = _safe_int(_prop(control, "ProcessId", 0)) or None
                app = _process_name(pid) if pid else ""
                class_name = _safe_str(_prop(control, "ClassName", ""))
                if not app:
                    app = class_name or "unknown"
                result.append(
                    WindowInfo(
                        app=app,
                        pid=pid,
                        title=_safe_str(_prop(control, "Name", "")),
                        bbox=_bbox(control),
                        ref=control,
                        active=bool(hwnd and hwnd == foreground),
                        extra={
                            "hwnd": hwnd,
                            "class_name": class_name,
                            "control_type": control_type,
                        },
                    )
                )
            except Exception:
                continue
        # Если foreground-окно не попало в список, пробуем дерево фокуса.
        if not any(window.active for window in result):
            try:
                active = self.active_window()
                active_hwnd = _safe_int(active.extra.get("hwnd")) if active else 0
                if active_hwnd:
                    for window in result:
                        if _safe_int(window.extra.get("hwnd")) == active_hwnd:
                            window.active = True
                            break
            except Exception:
                pass
        return result

    def active_window(self) -> Optional[WindowInfo]:
        """Foreground-окно; при неудаче — верхний предок сфокусированного."""
        auto = _get_auto()
        if auto is None:
            return None
        try:
            foreground = _foreground_hwnd()
        except Exception:
            foreground = 0
        control = None
        source = ""
        if foreground:
            try:
                control = auto.ControlFromHandle(foreground)
            except Exception:
                control = None
            if control is not None:
                source = "foreground"
        if control is None:
            try:
                focused = auto.GetFocusedControl()
                if focused is not None:
                    control = _top_level(focused)
                    source = "focused-ancestor"
            except Exception:
                control = None
        if control is None:
            return None
        hwnd = _safe_int(_prop(control, "NativeWindowHandle", 0))
        if not hwnd and source == "foreground":
            hwnd = foreground
        title = _safe_str(_prop(control, "Name", ""))
        if not hwnd and not title:
            return None
        pid = _safe_int(_prop(control, "ProcessId", 0)) or None
        app = _process_name(pid) if pid else ""
        class_name = _safe_str(_prop(control, "ClassName", ""))
        if not app:
            app = class_name or "unknown"
        return WindowInfo(
            app=app,
            pid=pid,
            title=title,
            bbox=_bbox(control),
            ref=control,
            active=True,
            extra={
                "hwnd": hwnd,
                "source": source,
                "class_name": class_name,
                "control_type": _safe_str(_prop(control, "ControlTypeName", "")),
            },
        )

    def focus_window(self, window: WindowInfo) -> str:
        """Поднять и сфокусировать окно через SetForegroundWindow/SetFocus."""
        control = _coerce_control(window.ref)
        hwnd = _safe_int(window.extra.get("hwnd")) if isinstance(window.extra, dict) else 0
        if not hwnd and control is not None:
            hwnd = _safe_int(_prop(control, "NativeWindowHandle", 0))
        if hwnd and _force_foreground(hwnd):
            return f"SetForegroundWindow(hwnd={hwnd})"
        if control is not None and _call(control, "SetFocus"):
            return f"SetFocus: {_safe_str(_prop(control, 'Name', '')) or 'окно'}"
        raise RuntimeError(
            "Не удалось сфокусировать окно " + (f"(hwnd={hwnd})" if hwnd else "(нет hwnd)")
        )

    def element_info(self, ref: Any) -> Element:
        """Быстро и безопасно собрать Element по нативному ref."""
        control = _coerce_control(ref)
        if control is None:
            return Element(ref=ref)
        cache: dict[str, Any] = {}
        try:
            states = _states(control, cache)
            value = _get_value(control, cache)
            if value is None and "checked" in states:
                value = True
            return Element(
                ref=control,
                role=_role(control, cache),
                name=_safe_str(_prop(control, "Name", "", cache)),
                value=value,
                bbox=_bbox(control, cache),
                states=states,
                description=_description(control, cache),
                actions=_available_actions(control, cache),
            )
        except Exception:
            try:
                return Element(ref=control, role=_role(control, cache))
            except Exception:
                return Element(ref=control)

    def children(self, ref: Any) -> list[Element]:
        """Прямые дети элемента; пустой список, если дерево недоступно."""
        control = _coerce_control(ref)
        if control is None:
            return []
        try:
            children = control.GetChildren() or []
        except Exception:
            return []
        result: list[Element] = []
        for child in children:
            try:
                result.append(self.element_info(child))
            except Exception:
                continue
        return result

    def invoke(self, ref: Any, preferred: tuple[str, ...]) -> Optional[str]:
        """Нативное действие элемента с учётом preferred-имён ядра."""
        control = _coerce_control(ref)
        if control is None:
            return None
        # Двойной клик не имеет нативного UIA-паттерна: ядро должно вызвать
        # mouse_click(..., double=True), поэтому возвращаем None.
        if any("double" in _safe_str(item).casefold() for item in preferred or ()):
            return None
        for key in _preferred_actions(preferred):
            description = _do_action(control, key)
            if description is not None:
                return description
        return None

    def mouse_click(self, bbox: dict[str, int], button: str = "left", double: bool = False) -> str:
        """Клик ЛКМ/ПКМ (при double — двойной) по центру bbox."""
        if not isinstance(bbox, dict):
            raise RuntimeError("Некорректный bbox: ожидается dict с x/y/width/height")
        try:
            x = _safe_int(bbox["x"])
            y = _safe_int(bbox["y"])
            width = _safe_int(bbox["width"])
            height = _safe_int(bbox["height"])
        except (KeyError, TypeError) as exc:
            raise RuntimeError("Некорректный bbox: нужны ключи x/y/width/height") from exc
        if width <= 0 or height <= 0:
            raise RuntimeError(f"Некорректный bbox: width={width}, height={height}")
        side = _safe_str(button).strip().casefold()
        if side not in ("left", "right"):
            raise RuntimeError(f"Неизвестная кнопка мыши: {button!r} (ожидается left/right)")
        user32 = _user32()
        if user32 is None:
            raise RuntimeError("Клик мышью доступен только на Windows (user32 недоступен)")
        cx = x + width // 2
        cy = y + height // 2
        try:
            user32.SetCursorPos(cx, cy)
        except Exception:
            pass
        down = MOUSEEVENTF_LEFTDOWN if side == "left" else MOUSEEVENTF_RIGHTDOWN
        up = MOUSEEVENTF_LEFTUP if side == "left" else MOUSEEVENTF_RIGHTUP

        def click_once() -> None:
            user32.mouse_event(down, 0, 0, 0, 0)
            user32.mouse_event(up, 0, 0, 0, 0)

        try:
            click_once()
            if double:
                time.sleep(0.05)
                click_once()
        except Exception as exc:
            raise RuntimeError(f"Не удалось выполнить клик мышью: {exc}") from exc
        return f"{'двойной ' if double else ''}клик {'ЛКМ' if side == 'left' else 'ПКМ'} в ({cx}, {cy})"

    def focus_element(self, ref: Any) -> str:
        """Установить фокус ввода на элемент."""
        control = _coerce_control(ref)
        if control is None:
            raise RuntimeError("Не удалось установить фокус: пустой ref")
        label = _safe_str(_prop(control, "Name", "")) or _role(control)
        if _call(control, "SetFocus"):
            return f"SetFocus: {label}"
        top = _top_level(control)
        hwnd = _safe_int(_prop(top, "NativeWindowHandle", 0)) if top is not None else 0
        if hwnd and _force_foreground(hwnd):
            return f"SetForegroundWindow(hwnd={hwnd})"
        bbox = _bbox(control)
        if bbox:
            try:
                return f"фокус через клик по элементу: {self.mouse_click(bbox)}"
            except Exception:
                pass
        raise RuntimeError(f"Не удалось установить фокус на элемент {label!r}")

    def set_text(self, ref: Any, text: str) -> str:
        """Заменить текст элемента через ValuePattern или вставку из буфера."""
        control = _coerce_control(ref)
        if control is None:
            raise RuntimeError("Не удалось установить текст: пустой ref")
        content = "" if text is None else _safe_str(text)
        value_pattern = _pattern(control, "GetValuePattern")
        if value_pattern is not None and _call(value_pattern, "SetValue", content):
            return f"ValuePattern.SetValue ({len(content)} симв.)"
        try:
            self.focus_element(control)
        except Exception:
            pass
        if _paste_via_clipboard(content):
            return f"вставка через буфер обмена ({len(content)} симв.)"
        raise RuntimeError(
            "Не удалось установить текст: ValuePattern недоступен и вставка из буфера не удалась"
        )

    def select(self, ref: Any, text: Optional[str], children: list[Element]) -> str:
        """Выбрать пункт по имени или следующий за текущим."""
        control = _coerce_control(ref)
        if control is None:
            raise RuntimeError("Не удалось выполнить select: пустой ref")
        wanted = _safe_str(text).strip() if text is not None else ""
        items = children or []
        target: Optional[Element] = None
        if wanted:
            for child in items:
                if _safe_str(child.name).strip() == wanted:
                    target = child
                    break
            if target is None:
                for child in items:
                    if _safe_str(child.name).strip().casefold() == wanted.casefold():
                        target = child
                        break
        elif items:
            selected = next(
                (index for index, child in enumerate(items) if "selected" in (child.states or [])),
                -1,
            )
            target = items[(selected + 1) % len(items)]

        if target is not None:
            # Для комбобокса пункты могут быть скрыты до раскрытия списка.
            try:
                expand = _pattern(control, "GetExpandCollapsePattern")
                if expand is not None:
                    _call(expand, "Expand")
            except Exception:
                pass
            description = self._activate_item(target.ref)
            if description is not None:
                return description
        if text is not None:
            try:
                return self.set_text(control, text)
            except Exception:
                pass
        info = self.element_info(control)
        if not wanted or _safe_str(info.name).strip() == wanted:
            description = self._activate_item(control)
            if description is not None:
                return description
        raise RuntimeError(f"Не удалось выбрать элемент {wanted or 'следующий'!r}")

    def _activate_item(self, ref: Any) -> Optional[str]:
        """Выбрать/активировать item, при неудаче — клик по его центру."""
        control = _coerce_control(ref)
        if control is None:
            return None
        description = self.invoke(control, ("select", "invoke", "default"))
        if description is not None:
            label = _safe_str(_prop(control, "Name", "")) or _role(control)
            return f"{description} → {label}"
        bbox = _bbox(control)
        if bbox:
            try:
                return f"выбор через клик: {self.mouse_click(bbox)}"
            except Exception:
                pass
        return None

    def send_key(self, key: str) -> str:
        """Отправить одну клавишу или комбинацию через keybd_event."""
        return _send_key_combo(key)

    def type_text(self, text: str) -> str:
        """Ввести текст в сфокусированный элемент, независимо от раскладки."""
        content = "" if text is None else _safe_str(text)
        auto = _get_auto()
        if auto is not None:
            try:
                focused = auto.GetFocusedControl()
                if focused is not None:
                    value_pattern = _pattern(focused, "GetValuePattern")
                    if value_pattern is not None and _call(value_pattern, "SetValue", content):
                        return (
                            "ValuePattern.SetValue в сфокусированном элементе "
                            f"({len(content)} симв.)"
                        )
            except Exception:
                pass
        if _paste_via_clipboard(content):
            return f"вставка через буфер обмена ({len(content)} симв.)"
        raise RuntimeError("Не удалось ввести текст: ValuePattern и буфер обмена недоступны")

    def app_name(self, ref: Any) -> str:
        """Имя приложения элемента верхнего уровня (по PID процесса)."""
        control = _coerce_control(ref)
        if control is None:
            return ""
        pid = _safe_int(_prop(control, "ProcessId", 0))
        name = _process_name(pid) if pid else ""
        if name:
            return name
        top = _top_level(control)
        if top is not None:
            top_pid = _safe_int(_prop(top, "ProcessId", 0))
            name = _process_name(top_pid) if top_pid else ""
            if name:
                return name
            class_name = _safe_str(_prop(top, "ClassName", ""))
            if class_name:
                return class_name
        return _safe_str(_prop(control, "ClassName", ""))

