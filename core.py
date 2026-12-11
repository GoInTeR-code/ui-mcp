"""Ядро кроссплатформенного MCP-сервера управления GUI.

Один и тот же набор инструментов работает поверх трёх бэкендов:
AT-SPI2 (Linux), UI Automation (Windows), Accessibility API (macOS).
Скриншоты не используются: дерево элементов читается через Accessibility API,
действия выполняются нативными action/value/focus/клавиатурой.

Необязательный stream mode (`stream/stream.py`) отдельно пишет JPEG-кадры и
`stream.json`; MCP-сервер только читает его состояние через `stream_status()`.

Зависимости: pip install mcp (+ зависимости выбранного бэкенда).
Запуск: python run.py
"""

from __future__ import annotations

import json
import os
import queue
import re
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from mcp.server.mcpserver import MCPServer

from backends import get_backend
from models import Element, WindowInfo

SERVER_NAME = "screen"
SERVER_VERSION = "2.1.1"

DEFAULT_DEPTH = 12
DEFAULT_MAX_NODES = 2000
BUILD_TIMEOUT_SEC = 25.0
MAX_NAME_LEN = 300
MAX_VALUE_LEN = 500
ACTION_SETTLE_SEC = 0.6
FOCUS_SETTLE_SEC = 0.4

ELEMENT_ACTIONS = (
    "click",
    "press",
    "toggle",
    "double_click",
    "right_click",
    "focus",
    "set_text",
    "select",
)

KEY_ALIASES = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "insert": "Insert",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "home": "Home",
    "end": "End",
    "pageup": "Page_Up",
    "pagedown": "Page_Down",
    "menu": "Menu",
}

STATE_DIR = Path(__file__).resolve().parent / ".state"
# Optional stream mode: a separate capture service writes frames + stream.json.
# The MCP server only reads that state; it never captures screenshots itself.
STREAM_DIR = Path(
    os.environ.get("UI_STREAM_DIR", os.path.join(tempfile.gettempdir(), "ui-mcp-stream"))
)

_BACKEND = None
_BACKEND_LOCK = threading.RLock()


class _Timeout(Exception):
    pass


class _FocusWithoutTree(Exception):
    """Композитор сообщил фокус, но у приложения нет AT-SPI-окна."""

    def __init__(self, focus: dict[str, Any]) -> None:
        super().__init__(focus)
        self.focus = focus


# --------------------------------------------------------------------------- #
# Общие помощники
# --------------------------------------------------------------------------- #
def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _clean_text(text: Any, limit: int) -> str:
    if text is None:
        return ""
    try:
        text = str(text)
    except Exception:
        return ""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def backend():
    global _BACKEND
    with _BACKEND_LOCK:
        if _BACKEND is None:
            _BACKEND = get_backend()
        return _BACKEND


def _with_timeout(fn: Callable[[], Any], seconds: float) -> Any:
    """Accessibility API может зависнуть на чужом приложении — не блокируем сервер."""
    result: "queue.Queue[tuple[bool, Any]]" = queue.Queue(maxsize=1)

    def runner() -> None:
        try:
            result.put((True, fn()))
        except BaseException as exc:  # noqa: BLE001 - пробрасываем в вызывающий поток
            result.put((False, exc))

    thread = threading.Thread(target=runner, name="ui-tree", daemon=True)
    thread.start()
    try:
        ok, payload = result.get(timeout=seconds)
    except queue.Empty:
        raise _Timeout(f"Accessibility API не ответил за {seconds:.0f} с")
    if not ok:
        raise payload
    return payload


def _error(message: str, *, hint: Optional[str] = None, extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "source": backend().name,
        "timestamp": _now_iso(),
        "error": message,
    }
    if hint:
        payload["hint"] = hint
    if extra:
        payload.update(extra)
    return payload


# --------------------------------------------------------------------------- #
# Снимки: ровно один актуальный JSON-файл, id элементов живут только в нём
# --------------------------------------------------------------------------- #
_SNAPSHOT_LOCK = threading.RLock()
_SNAPSHOT: Optional[dict[str, Any]] = None
_SNAPSHOT_SEQ = 0


def _publish_snapshot(
    payload: dict[str, Any],
    *,
    refs: dict[str, Any],
    depth: int,
    max_nodes: int,
    include_hidden: bool,
) -> dict[str, Any]:
    global _SNAPSHOT, _SNAPSHOT_SEQ
    if not payload.get("ok"):
        return payload

    with _SNAPSHOT_LOCK:
        _SNAPSHOT_SEQ += 1
        snap_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{_SNAPSHOT_SEQ:03d}"
        path = STATE_DIR / f"tree-{snap_id}.json"
        previous_path = _SNAPSHOT.get("path") if _SNAPSHOT else None

        data = dict(payload)
        data["snapshot_id"] = snap_id
        data["depth"] = depth
        data["max_nodes"] = max_nodes
        data["include_hidden"] = include_hidden
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            size: Optional[int] = path.stat().st_size
        except OSError:
            size = None

        deleted: Optional[str] = None
        if previous_path and previous_path != str(path):
            try:
                Path(previous_path).unlink()
                deleted = previous_path
            except OSError:
                deleted = None
        try:
            for old in STATE_DIR.glob("tree-*.json"):
                if old != path:
                    try:
                        old.unlink()
                    except OSError:
                        pass
        except OSError:
            pass

        _SNAPSHOT = {
            "id": snap_id,
            "path": str(path),
            "window": payload.get("window"),
            "elements": payload.get("elements", []),
            "refs": refs,
            "depth": depth,
            "max_nodes": max_nodes,
            "include_hidden": include_hidden,
            "created": time.time(),
        }
        payload["snapshot"] = {
            "id": snap_id,
            "path": str(path),
            "bytes": size,
            "previous_deleted": deleted,
        }
    return payload


def _last_snapshot() -> Optional[dict[str, Any]]:
    with _SNAPSHOT_LOCK:
        return _SNAPSHOT


# --------------------------------------------------------------------------- #
# Дерево и окна
# --------------------------------------------------------------------------- #
def _visible(states: list[str]) -> bool:
    if not states:
        return True
    return "showing" in states or "visible" in states


def _build_tree(
    root: WindowInfo,
    *,
    depth: int,
    max_nodes: int,
    include_hidden: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    elements: list[dict[str, Any]] = []
    refs: dict[str, Any] = {}

    def walk(ref: Any, path: str, depth_left: int, parent_id: Optional[str]) -> bool:
        if len(elements) >= max_nodes:
            return False
        try:
            el = backend().element_info(ref)
        except Exception:
            return True
        if path != "0" and not include_hidden and not _visible(el.states):
            return True
        elements.append(el.to_dict(element_id=path, parent_id=parent_id, depth=path.count("/")))
        refs[path] = el.ref
        if depth_left <= 0:
            return True
        try:
            children = backend().children(el.ref)
        except Exception:
            return True
        for index, child in enumerate(children):
            if not walk(child.ref, f"{path}/{index}", depth_left - 1, path):
                return False
        return True

    complete = walk(root.ref, "0", max(0, depth), None)
    if not complete:
        refs = {key: value for key, value in refs.items() if key in {item["id"] for item in elements}}
    return elements, refs


def _payload_from_window(
    window: WindowInfo,
    *,
    depth: int,
    max_nodes: int,
    include_hidden: bool,
    extra_meta: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    started = time.monotonic()
    elements, refs = _build_tree(
        window, depth=depth, max_nodes=max_nodes, include_hidden=include_hidden
    )
    elapsed_ms = int((time.monotonic() - started) * 1000)
    meta = window.meta()
    if extra_meta:
        meta.update(extra_meta)
    payload = {
        "ok": True,
        "source": backend().name,
        "timestamp": _now_iso(),
        "window": meta,
        "count": len(elements),
        "truncated": len(elements) >= max_nodes,
        "build_ms": elapsed_ms,
        "elements": elements,
    }
    return _publish_snapshot(
        payload,
        refs=refs,
        depth=depth,
        max_nodes=max_nodes,
        include_hidden=include_hidden,
    )


def _same_title(a: str, b: str) -> bool:
    return _clean_text(a, MAX_NAME_LEN).casefold() == _clean_text(b, MAX_NAME_LEN).casefold()


def _resolve_target(
    *,
    pid: Optional[int] = None,
    title: Optional[str] = None,
    app: Optional[str] = None,
) -> tuple[WindowInfo, str]:
    windows = _with_timeout(backend().windows, BUILD_TIMEOUT_SEC)
    if not windows:
        raise LookupError("Accessibility API не вернул ни одного окна")

    if pid is None and not app and not title:
        # Wayland: композитор знает фокус лучше, чем эвристика по AT-SPI.
        try:
            focus = backend().focus_info()
        except Exception:
            focus = None
        if focus and focus.get("pid"):
            focused = [item for item in windows if item.pid == focus["pid"]]
            if focused:
                chosen = focused[0]
                chosen.active = True
                chosen.meta()["matched_by"] = "compositor"
                return chosen, "compositor"
            raise _FocusWithoutTree(focus)

    matched_by = "active"
    candidates: list[WindowInfo] = []
    if pid is not None:
        candidates = [item for item in windows if item.pid == pid]
        matched_by = "pid"
        if not candidates and title:
            candidates = [item for item in windows if _same_title(item.title, title)]
            matched_by = "title"
        if not candidates:
            raise LookupError(f"Для pid={pid} нет доступного окна")
    elif app:
        needle = _clean_text(app, MAX_NAME_LEN).casefold()
        candidates = [item for item in windows if needle in _clean_text(item.app, MAX_NAME_LEN).casefold()]
        matched_by = "app"
        if not candidates:
            raise LookupError(f"Приложение {app!r} не найдено среди доступных окон")
    else:
        candidates = list(windows)

    chosen: Optional[WindowInfo] = None
    if title:
        for item in candidates:
            if _same_title(item.title, title):
                chosen = item
                break
        if chosen is None:
            needle = _clean_text(title, MAX_NAME_LEN).casefold()
            for item in candidates:
                name = _clean_text(item.title, MAX_NAME_LEN).casefold()
                if name and (needle in name or name in needle):
                    chosen = item
                    break
        if chosen is None:
            raise LookupError(f"Окно с заголовком {title!r} не найдено")
        if matched_by != "pid":
            matched_by = "title"
    else:
        # Служебные окна (композит, панели без заголовка) не помогают пользователю:
        # сначала берём активное окно с непустым заголовком.
        titled = [item for item in candidates if _clean_text(item.title, MAX_NAME_LEN)]
        chosen = (
            next((item for item in titled if item.active), None)
            or next((item for item in candidates if item.active), None)
            or (titled[0] if titled else None)
            or candidates[0]
        )
        if pid is not None and chosen.pid != pid:
            matched_by = "active"

    chosen.meta()["matched_by"] = matched_by
    return chosen, matched_by


def _targeted_capture(
    pid: Optional[int],
    title: Optional[str],
    *,
    depth: int,
    max_nodes: int,
    include_hidden: bool,
) -> dict[str, Any]:
    payload = tool_active_tree(depth=depth, max_nodes=max_nodes, include_hidden=include_hidden)
    if payload.get("ok"):
        payload["captured"] = "active_window"
        return payload
    if pid is not None or title:
        fallback = tool_window_tree(
            pid=pid,
            title=title,
            depth=depth,
            max_nodes=max_nodes,
            include_hidden=include_hidden,
        )
        if fallback.get("ok"):
            fallback["captured"] = "acted_window"
            fallback["note"] = "Активное окно недоступно, показано окно, над которым выполнено действие"
            return fallback
    return payload


# --------------------------------------------------------------------------- #
# Реализация инструментов
# --------------------------------------------------------------------------- #
def tool_active_tree(
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
    include_hidden: bool = False,
) -> dict[str, Any]:
    try:
        backend().ensure()
    except Exception as exc:
        return _error(str(exc))

    try:
        window, matched_by = _resolve_target()
    except _FocusWithoutTree as exc:
        focus = exc.focus or {}
        app = _clean_text(focus.get("app") or "", MAX_NAME_LEN)
        title = _clean_text(focus.get("title") or "", MAX_NAME_LEN)
        label = app or title or "приложение"
        return _error(
            f"Сфокусированное приложение {label!r} (pid={focus.get('pid')}) "
            "не отдаёт AT-SPI-дерево",
            hint=(
                "Это нормально для терминалов, игр и части Electron-приложений. "
                "Дерево другого окна можно получить через get_window_tree(pid=...). "
                "Для визуальной проверки включите stream mode (stream_status)."
            ),
            extra={"focus": focus},
        )
    except (_Timeout, LookupError) as exc:
        available: list[dict[str, Any]] = []
        try:
            for item in backend().windows()[:30]:
                available.append(item.to_dict())
        except Exception:
            pass
        return _error(
            f"Активное окно недоступно: {exc}",
            hint="Приложение может не отдавать дерево доступности. Проверьте diagnostics() и права Accessibility.",
            extra={"accessible_windows": available},
        )

    return _payload_from_window(
        window,
        depth=depth,
        max_nodes=max_nodes,
        include_hidden=include_hidden,
        extra_meta={"matched_by": matched_by},
    )


def tool_window_tree(
    pid: Optional[int] = None,
    title: Optional[str] = None,
    app: Optional[str] = None,
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
    include_hidden: bool = False,
) -> dict[str, Any]:
    if pid is None and not title and not app:
        return _error("Укажите хотя бы один из параметров: pid, title или app")
    try:
        backend().ensure()
    except Exception as exc:
        return _error(str(exc))
    try:
        window, matched_by = _with_timeout(
            lambda: _resolve_target(pid=pid, title=title, app=app), BUILD_TIMEOUT_SEC
        )
    except (_Timeout, LookupError) as exc:
        return _error(str(exc))

    extra: dict[str, Any] = {"matched_by": matched_by}
    if pid is not None:
        extra["pid"] = pid
    return _payload_from_window(
        window,
        depth=depth,
        max_nodes=max_nodes,
        include_hidden=include_hidden,
        extra_meta=extra,
    )


def tool_list_windows() -> dict[str, Any]:
    try:
        backend().ensure()
    except Exception as exc:
        return _error(str(exc))
    try:
        windows = _with_timeout(backend().windows, BUILD_TIMEOUT_SEC)
    except (_Timeout, LookupError) as exc:
        return _error(str(exc))

    active = None
    try:
        active = backend().active_window()
    except Exception:
        pass
    active_pid = active.pid if active else None
    active_title = _clean_text(active.title, MAX_NAME_LEN) if active else ""
    items = []
    for item in windows:
        data = item.to_dict()
        if active_pid is not None or active_title:
            same_pid = active_pid is None or item.pid == active_pid
            same_title = not active_title or _same_title(item.title, active_title)
            data["active"] = bool(same_pid and same_title)
        items.append(data)

    return {
        "ok": True,
        "source": backend().name,
        "timestamp": _now_iso(),
        "active_window": active.to_dict() if active else None,
        "count": len(items),
        "windows": items,
    }


def tool_find_elements(
    role: Optional[str] = None,
    name: Optional[str] = None,
    name_contains: Optional[str] = None,
    value_contains: Optional[str] = None,
    max_results: int = 50,
    depth: int = DEFAULT_DEPTH,
) -> dict[str, Any]:
    payload = tool_active_tree(depth=depth, include_hidden=True)
    if not payload.get("ok"):
        return payload
    role_filter = _clean_text(role, 64).casefold() if role else None
    name_filter = _clean_text(name, MAX_NAME_LEN).casefold() if name else None
    name_part = _clean_text(name_contains, MAX_NAME_LEN).casefold() if name_contains else None
    value_part = _clean_text(value_contains, MAX_VALUE_LEN).casefold() if value_contains else None

    matches: list[dict[str, Any]] = []
    for element in payload["elements"]:
        if role_filter and element["role"].casefold() != role_filter:
            continue
        if name_filter and element["name"].casefold() != name_filter:
            continue
        if name_part and name_part not in element["name"].casefold():
            continue
        if value_part and value_part not in str(element.get("value") or "").casefold():
            continue
        matches.append(element)
        if len(matches) >= max(1, max_results):
            break
    return {
        "ok": True,
        "source": backend().name,
        "timestamp": _now_iso(),
        "window": payload.get("window"),
        "filters": {
            "role": role,
            "name": name,
            "name_contains": name_contains,
            "value_contains": value_contains,
        },
        "count": len(matches),
        "elements": matches,
    }


def _find_element(elements: list[dict[str, Any]], element_id: str) -> Optional[dict[str, Any]]:
    return next((item for item in elements if item.get("id") == element_id), None)


def _perform_action(
    ref: Any,
    current: dict[str, Any],
    children: list[Element],
    action: str,
    text: Optional[str],
) -> str:
    b = backend()
    if action in ("click", "press", "toggle"):
        preferred = ("click", "press", "invoke", "activate", "toggle", "open")
        if action == "toggle":
            preferred = ("toggle", "click", "press", "invoke")
        how = b.invoke(ref, preferred)
        return how or b.mouse_click(current.get("bbox") or {})
    if action == "double_click":
        how = b.invoke(ref, ("double click", "activate", "open", "click", "invoke"))
        return how or b.mouse_click(current.get("bbox") or {}, double=True)
    if action == "right_click":
        return b.mouse_click(current.get("bbox") or {}, button="right")
    if action == "focus":
        return b.focus_element(ref)
    if action == "set_text":
        if text is None:
            raise ValueError("Для action='set_text' нужен параметр text")
        return b.set_text(ref, str(text))
    if action == "select":
        return b.select(ref, text, children)
    raise ValueError(f"Неизвестное действие {action!r}")


def tool_act_on_element(
    element_id: str,
    action: str = "click",
    text: Optional[str] = None,
    wait_ms: int = int(ACTION_SETTLE_SEC * 1000),
    *,
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
) -> dict[str, Any]:
    try:
        backend().ensure()
    except Exception as exc:
        return _error(str(exc))

    action = (action or "click").strip().lower()
    if action not in ELEMENT_ACTIONS:
        return _error(f"Неизвестное действие {action!r}; допустимы: {', '.join(ELEMENT_ACTIONS)}")

    snapshot = _last_snapshot()
    if snapshot is None:
        return _error(
            "Нет актуального снимка экрана",
            hint="Сначала вызовите get_active_window_tree (или focus_window), затем действуйте по id из ответа",
        )
    expected = _find_element(snapshot["elements"], element_id)
    if expected is None:
        return _error(
            f"Элемент {element_id!r} отсутствует в последнем снимке",
            hint="id берётся только из последнего ответа инструмента; прочитайте окно заново",
        )
    ref = snapshot.get("refs", {}).get(element_id)
    if ref is None:
        return _error(f"Для элемента {element_id!r} нет нативной ссылки; прочитайте окно заново")

    window_data = snapshot.get("window") or {}
    try:
        window, matched_by = _with_timeout(
            lambda: _resolve_target(pid=window_data.get("pid"), title=window_data.get("title")),
            BUILD_TIMEOUT_SEC,
        )
    except (_Timeout, LookupError) as exc:
        return _error(f"Окно из снимка больше недоступно: {exc}")

    # Сверяем, что id всё ещё указывает на тот же элемент.
    fresh, fresh_refs = _build_tree(
        window,
        depth=snapshot.get("depth", depth),
        max_nodes=snapshot.get("max_nodes", max_nodes),
        include_hidden=True,
    )
    current = _find_element(fresh, element_id)
    if current is None or current.get("role") != expected.get("role") or current.get("name") != expected.get("name"):
        return _error(
            "Дерево изменилось: id больше не указывает на ожидаемый элемент",
            hint="Снимок устарел, прочитайте окно заново и возьмите новый id",
        )

    fresh_ref = fresh_refs.get(element_id, ref)
    try:
        children = [
            Element(
                ref=child_ref,
                role=str(item.get("role", "")),
                name=str(item.get("name", "")),
            )
            for item, child_ref in (
                (item, fresh_refs.get(item["id"]))
                for item in fresh
                if item.get("parent_id") == element_id and fresh_refs.get(item["id"]) is not None
            )
        ]
        how = _perform_action(fresh_ref, current, children, action, text)
        action_ok, action_error = True, None
    except Exception as exc:
        how, action_ok = None, False
        action_error = f"{type(exc).__name__}: {exc}"

    time.sleep(max(0, min(wait_ms, 10000)) / 1000.0)
    payload = _targeted_capture(
        window_data.get("pid"),
        window_data.get("title"),
        depth=snapshot.get("depth", depth),
        max_nodes=snapshot.get("max_nodes", max_nodes),
        include_hidden=snapshot.get("include_hidden", False),
    )
    payload["action"] = {
        "ok": action_ok,
        "action": action,
        "element_id": element_id,
        "role": current.get("role"),
        "name": current.get("name"),
        "how": how,
        "text": text,
        "error": action_error,
    }
    if not action_ok:
        payload["ok"] = False
        payload["error"] = f"Действие не выполнено: {action_error}"
        payload.pop("snapshot", None)
    return payload


def tool_focus_window(
    pid: Optional[int] = None,
    title: Optional[str] = None,
    app: Optional[str] = None,
    *,
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
    include_hidden: bool = False,
) -> dict[str, Any]:
    try:
        backend().ensure()
    except Exception as exc:
        return _error(str(exc))
    try:
        window, matched_by = _with_timeout(
            lambda: _resolve_target(pid=pid, title=title, app=app), BUILD_TIMEOUT_SEC
        )
    except (_Timeout, LookupError) as exc:
        return _error(str(exc))

    try:
        method = backend().focus_window(window)
    except Exception as exc:
        return _error(f"Не удалось активировать окно: {exc}")
    time.sleep(FOCUS_SETTLE_SEC)

    payload = tool_active_tree(depth=depth, max_nodes=max_nodes, include_hidden=include_hidden)
    if payload.get("ok"):
        payload["window"]["focus_method"] = method
        payload["window"]["matched_by"] = matched_by
    else:
        payload = tool_window_tree(
            pid=window.pid,
            title=window.title,
            depth=depth,
            max_nodes=max_nodes,
            include_hidden=include_hidden,
        )
        if payload.get("ok"):
            payload["window"]["focus_method"] = method
    return payload


def tool_press_key(
    key: str,
    wait_ms: int = int(ACTION_SETTLE_SEC * 1000),
    *,
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
    include_hidden: bool = False,
) -> dict[str, Any]:
    try:
        backend().ensure()
    except Exception as exc:
        return _error(str(exc))
    raw = _clean_text(key, 32)
    if not raw:
        return _error("Пустой key")
    keysym = KEY_ALIASES.get(raw.casefold(), raw)
    try:
        how = backend().send_key(keysym)
    except Exception as exc:
        return _error(f"Не удалось отправить клавишу {raw!r}: {exc}")

    time.sleep(max(0, min(wait_ms, 10000)) / 1000.0)
    snapshot = _last_snapshot() or {}
    window = snapshot.get("window") or {}
    payload = _targeted_capture(
        window.get("pid"),
        window.get("title"),
        depth=depth,
        max_nodes=max_nodes,
        include_hidden=include_hidden,
    )
    payload["action"] = {"ok": True, "action": "press_key", "key": keysym, "how": how}
    return payload


def tool_type_text(
    text: str,
    wait_ms: int = int(ACTION_SETTLE_SEC * 1000),
    *,
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
    include_hidden: bool = False,
) -> dict[str, Any]:
    try:
        backend().ensure()
    except Exception as exc:
        return _error(str(exc))
    if not text:
        return _error("Пустой text")
    try:
        how = backend().type_text(text)
    except Exception as exc:
        return _error(f"Не удалось ввести текст: {exc}")

    time.sleep(max(0, min(wait_ms, 10000)) / 1000.0)
    snapshot = _last_snapshot() or {}
    window = snapshot.get("window") or {}
    payload = _targeted_capture(
        window.get("pid"),
        window.get("title"),
        depth=depth,
        max_nodes=max_nodes,
        include_hidden=include_hidden,
    )
    payload["action"] = {"ok": True, "action": "type_text", "text": text, "how": how}
    return payload


def tool_diagnostics() -> dict[str, Any]:
    try:
        return backend().diagnostics()
    except Exception as exc:
        return {
            "ok": False,
            "source": backend().name,
            "timestamp": _now_iso(),
            "checks": {},
            "error": f"{type(exc).__name__}: {exc}",
        }


def tool_stream_status() -> dict[str, Any]:
    """Состояние необязательного сервиса кадров (stream mode)."""
    state_path = STREAM_DIR / "stream.json"
    frame_path = STREAM_DIR / "frame.jpg"
    try:
        with state_path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return _error(
            "ui-stream не запущен",
            hint=(
                "Запустите stream/stream.py (или systemd-юнит ui-stream.service) "
                f"с UI_STREAM_DIR={STREAM_DIR}"
            ),
            extra={"stream_dir": str(STREAM_DIR)},
        )
    except Exception as exc:
        return _error(f"Не удалось прочитать stream.json: {exc}")
    if not isinstance(data, dict):
        return _error("stream.json имеет неожидаемый формат")
    payload = dict(data)
    payload["source"] = payload.get("source") or "xdg-desktop-portal Screenshot"
    payload.setdefault("ok", True)
    payload["stream_dir"] = str(STREAM_DIR)
    payload["frame_path"] = str(frame_path)
    payload["frame_exists"] = frame_path.is_file()
    return payload


# --------------------------------------------------------------------------- #
# MCP-инструменты
# --------------------------------------------------------------------------- #
mcp = MCPServer(
    SERVER_NAME,
    version=SERVER_VERSION,
    instructions=(
        "Кроссплатформенное чтение дерева элементов активного окна через Accessibility API "
        "(Linux AT-SPI2, Windows UI Automation, macOS Accessibility). Скриншоты не используются. "
        "Вызывайте get_active_window_tree, чтобы увидеть role/name/value/bbox элементов. "
        "Опциональный stream_status() показывает состояние отдельного сервиса кадров."
    ),
)


@mcp.tool()
def get_active_window_tree(
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
    include_hidden: bool = False,
) -> dict[str, Any]:
    """Дерево элементов активного окна ОС через Accessibility API, без скриншотов.

    Возвращает ok, window {app, pid, title, bbox}, count, truncated и плоский список
    elements: id, parent_id, depth, role, name, value, bbox, states, description.
    Работает одинаково на Linux, Windows и macOS.

    Args:
        depth: максимальная глубина обхода (по умолчанию 12).
        max_nodes: максимум элементов в ответе (по умолчанию 2000).
        include_hidden: включать скрытые элементы.
    """
    return tool_active_tree(depth=depth, max_nodes=max_nodes, include_hidden=include_hidden)


@mcp.tool()
def get_window_tree(
    pid: Optional[int] = None,
    title: Optional[str] = None,
    app: Optional[str] = None,
    depth: int = DEFAULT_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
    include_hidden: bool = False,
) -> dict[str, Any]:
    """Дерево конкретного окна по pid, заголовку или имени приложения.

    Args:
        pid: PID процесса (см. list_windows).
        title: заголовок окна (точное совпадение приоритетно, затем подстрока).
        app: имя приложения/процесса.
        depth: максимальная глубина обхода.
        max_nodes: максимум элементов в ответе.
        include_hidden: включать скрытые элементы.
    """
    return tool_window_tree(
        pid=pid, title=title, app=app, depth=depth,
        max_nodes=max_nodes, include_hidden=include_hidden,
    )


@mcp.tool()
def list_windows() -> dict[str, Any]:
    """Список всех доступных окон верхнего уровня с app, pid, title, bbox, active."""
    return tool_list_windows()


@mcp.tool()
def find_elements(
    role: Optional[str] = None,
    name: Optional[str] = None,
    name_contains: Optional[str] = None,
    value_contains: Optional[str] = None,
    max_results: int = 50,
    depth: int = DEFAULT_DEPTH,
) -> dict[str, Any]:
    """Поиск элементов в активном окне по роли, имени или значению.

    Примеры: find_elements(role="push button"), find_elements(name_contains="Save").
    Роли и состояния нормализованы к AT-SPI-подобным именам на всех ОС.
    """
    return tool_find_elements(
        role=role, name=name, name_contains=name_contains,
        value_contains=value_contains, max_results=max_results, depth=depth,
    )


@mcp.tool()
def act_on_element(
    element_id: str,
    action: str = "click",
    text: Optional[str] = None,
    wait_ms: int = int(ACTION_SETTLE_SEC * 1000),
) -> dict[str, Any]:
    """Выполнить действие над элементом активного окна и сразу перечитать его.

    Цикл: get_active_window_tree → id → act_on_element → НОВОЕ дерево.
    Старый JSON-снимок удаляется автоматически.

    Args:
        element_id: id из последнего снимка, например "0/0/1/0".
        action: click | press | toggle | double_click | right_click | focus | set_text | select.
        text: текст для set_text или имя пункта для select.
        wait_ms: пауза перед новым чтением (мс).
    """
    return tool_act_on_element(element_id, action, text, wait_ms)


@mcp.tool()
def focus_window(
    pid: Optional[int] = None,
    title: Optional[str] = None,
    app: Optional[str] = None,
) -> dict[str, Any]:
    """Поднять и сфокусировать окно (по pid, title или app), затем вернуть его дерево."""
    return tool_focus_window(pid=pid, title=title, app=app)


@mcp.tool()
def press_key(
    key: str,
    wait_ms: int = int(ACTION_SETTLE_SEC * 1000),
) -> dict[str, Any]:
    """Нажать клавишу в активном окне (Return, Tab, Escape, F5, Up, ...) + новое дерево."""
    return tool_press_key(key, wait_ms)


@mcp.tool()
def type_text(
    text: str,
    wait_ms: int = int(ACTION_SETTLE_SEC * 1000),
) -> dict[str, Any]:
    """Ввести текст в сфокусированный элемент + новое дерево.

    Для полей ввода надёжнее act_on_element(action="set_text").
    """
    return tool_type_text(text, wait_ms)


@mcp.tool()
def diagnostics() -> dict[str, Any]:
    """Проверка окружения: бэкенд, зависимости, права доступа и список приложений."""
    return tool_diagnostics()


@mcp.tool()
def stream_status() -> dict[str, Any]:
    """Состояние стрима кадров: seq, fps, changed_ratio, changed_bbox, путь к frame.jpg.

    Необязательный режим. Сервис `stream/stream.py` пишет JPEG-кадры и
    `stream.json` через xdg-desktop-portal; MCP-сервер только читает состояние.
    Если сервис не запущен, возвращает `ok:false` с подсказкой.
    """
    return tool_stream_status()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _main(argv: list[str]) -> int:
    if "--self-test" in argv:
        payload = tool_active_tree()
        if "--json" in argv:
            _print_json(payload)
        else:
            window = payload.get("window") or {}
            print(f"ok={payload.get('ok')} source={payload.get('source')} "
                  f"app={window.get('app')!r} title={window.get('title')!r} "
                  f"count={payload.get('count')}")
            if not payload.get("ok"):
                print(f"error: {payload.get('error')}")
                print(f"hint: {payload.get('hint')}")
            for element in (payload.get("elements") or [])[:15]:
                print(f"  {element['id']:>8} {element['role']:<18} {element['name']!r:<40} "
                      f"value={element['value']!r} bbox={element['bbox']}")
        return 0 if payload.get("ok") else 1
    if "--list-windows" in argv:
        payload = tool_list_windows()
        _print_json(payload)
        return 0 if payload.get("ok") else 1
    if "--diagnostics" in argv:
        payload = tool_diagnostics()
        _print_json(payload)
        return 0 if payload.get("ok") else 1
    if "--stream-status" in argv:
        payload = tool_stream_status()
        _print_json(payload)
        return 0 if payload.get("ok") else 1

    # Нативная Accessibility API (особенно libatspi) инициализируется лениво и
    # не потокобезопасна. Инструменты выполняют чтения в рабочих потоках через
    # _with_timeout(), поэтому первый вызов делаем заранее в главном потоке —
    # иначе параллельные atspi_init() роняют весь MCP-процесс.
    try:
        backend().ensure()
    except Exception as exc:
        print(f"[{SERVER_NAME}] backend warmup failed: {exc}", file=sys.stderr)

    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
