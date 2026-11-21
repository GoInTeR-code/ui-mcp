"""Общие типы для кроссплатформенного UI MCP-сервера."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Element:
    """Один узел дерева доступности. `ref` — непрозрачный нативный объект."""

    ref: Any
    role: str = "unknown"
    name: str = ""
    value: Any = None
    bbox: dict[str, int] | None = None
    states: list[str] = field(default_factory=list)
    description: str = ""
    actions: list[str] = field(default_factory=list)

    def to_dict(self, *, element_id: str, parent_id: str | None, depth: int) -> dict[str, Any]:
        return {
            "id": element_id,
            "parent_id": parent_id,
            "depth": depth,
            "role": self.role,
            "name": self.name,
            "value": self.value,
            "bbox": self.bbox,
            "states": self.states,
            "description": self.description,
        }


@dataclass
class WindowInfo:
    """Окно верхнего уровня."""

    app: str
    pid: int | None
    title: str
    bbox: dict[str, int] | None
    ref: Any
    active: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "app": self.app,
            "pid": self.pid,
            "title": self.title,
            "role": "frame",
            "bbox": self.bbox,
            "active": self.active,
        }

    def meta(self) -> dict[str, Any]:
        return {
            "app": self.app,
            "pid": self.pid,
            "title": self.title,
            "bbox": self.bbox,
            "matched_by": "active",
        }
