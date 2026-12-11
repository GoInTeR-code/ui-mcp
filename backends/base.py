"""Абстрактный бэкенд Accessibility API."""

from __future__ import annotations

from typing import Any, Optional

from models import Element, WindowInfo


class Backend:
    name = "base"

    def ensure(self) -> None:
        raise NotImplementedError

    def diagnostics(self) -> dict[str, Any]:
        return {"ok": False, "source": self.name, "checks": {}, "error": "not implemented"}

    def windows(self) -> list[WindowInfo]:
        raise NotImplementedError

    def active_window(self) -> Optional[WindowInfo]:
        return None

    def focus_info(self) -> Optional[dict[str, Any]]:
        """Focus reported by a Wayland compositor, if one is available."""
        return None

    def focus_window(self, window: WindowInfo) -> str:
        raise NotImplementedError

    def element_info(self, ref: Any) -> Element:
        raise NotImplementedError

    def children(self, ref: Any) -> list[Element]:
        return []

    def invoke(self, ref: Any, preferred: tuple[str, ...]) -> Optional[str]:
        return None

    def mouse_click(self, bbox: dict[str, int], button: str = "left", double: bool = False) -> str:
        raise RuntimeError("mouse click не поддерживается этим бэкендом")

    def focus_element(self, ref: Any) -> str:
        raise RuntimeError("focus не поддерживается этим бэкендом")

    def set_text(self, ref: Any, text: str) -> str:
        raise RuntimeError("set_text не поддерживается этим бэкендом")

    def select(self, ref: Any, text: Optional[str], children: list[Element]) -> str:
        raise RuntimeError("select не поддерживается этим бэкендом")

    def send_key(self, key: str) -> str:
        raise RuntimeError("send_key не поддерживается этим бэкендом")

    def type_text(self, text: str) -> str:
        raise RuntimeError("type_text не поддерживается этим бэкендом")

    def app_name(self, ref: Any) -> str:
        return ""
