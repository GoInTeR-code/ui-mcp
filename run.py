#!/usr/bin/env python3
"""Точка входа кроссплатформенного MCP-сервера `screen`.

Запуск: python run.py [--self-test] [--list-windows] [--diagnostics]
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import _main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
