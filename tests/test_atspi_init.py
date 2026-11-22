#!/usr/bin/env python3
"""Regression test: parallel AT-SPI access must never abort the process.

Before v2.0.1 the first pyatspi call from several worker threads raced inside
libatspi (atspi_init -> atspi_get_a11y_bus) and killed the whole MCP server with
`dbind-ERROR: AT-SPI: Couldn't connect to accessibility bus` (exit 133).

Run in a Linux graphical session with the project's Python environment:

    python tests/test_atspi_init.py
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backends.linux_atspi import LinuxATSPIBackend  # noqa: E402


def main() -> int:
    backend = LinuxATSPIBackend()
    backend.ensure()  # one-time, thread-safe initialization on this thread

    barrier = threading.Barrier(8)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait()
            backend.windows()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, name=f"ui-tree-{i}") for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    if errors:
        print(f"FAIL: {len(errors)} worker(s) raised: {errors[0]!r}")
        return 1
    print("ok: 8 parallel AT-SPI tree reads survived (no fatal dbind-ERROR)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
