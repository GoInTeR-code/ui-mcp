"""Выбор бэкенда Accessibility API по операционной системе."""

from __future__ import annotations

import importlib
import sys
from typing import Any

_BACKEND_CACHE: dict[str, Any] = {}

_PLATFORMS = {
    "win32": ("backends.windows_uia", "WindowsBackend", "pip install mcp uiautomation"),
    "darwin": (
        "backends.macos_ax",
        "MacBackend",
        "pip install mcp pyobjc-framework-ApplicationServices pyobjc-framework-AppKit pyobjc-framework-Quartz",
    ),
}

for _prefix in ("linux", "freebsd", "openbsd"):
    _PLATFORMS[_prefix] = (
        "backends.linux_atspi",
        "LinuxATSPIBackend",
        "sudo apt install python3-pyatspi python3-gi x11-utils wmctrl",
    )


def _platform_key() -> str:
    key = sys.platform
    for prefix in ("linux", "freebsd", "openbsd"):
        if key.startswith(prefix):
            return prefix
    return key


def get_backend() -> Any:
    """Создать (и закэшировать) бэкенд для текущей ОС."""
    key = _platform_key()
    if key in _BACKEND_CACHE:
        return _BACKEND_CACHE[key]

    if key not in _PLATFORMS:
        raise RuntimeError(
            f"Неподдерживаемая ОС: {sys.platform!r}. Доступны Linux, Windows и macOS."
        )
    module_name, class_name, install_hint = _PLATFORMS[key]
    try:
        module = importlib.import_module(module_name)
        backend = getattr(module, class_name)()
    except Exception as exc:
        raise RuntimeError(
            f"Не удалось загрузить бэкенд {module_name}: {exc}. Установите зависимости: {install_hint}"
        ) from exc

    _BACKEND_CACHE[key] = backend
    return backend
