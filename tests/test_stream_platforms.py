"""Stream mode fixtures: shared pipeline + per-platform adapter selection.

These tests need neither a display nor a network: the capture step is faked,
and the macOS adapter is exercised with a stub `screencapture` executable on
PATH. They run on Linux, Windows and macOS with the same interpreter.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

_REAL_RUN = subprocess.run

ROOT = Path(__file__).resolve().parent.parent
STREAM_DIR = ROOT / "stream"
sys.path.insert(0, str(STREAM_DIR))


def load_stream(out_dir: str):
    os.environ["UI_STREAM_DIR"] = out_dir
    spec = importlib.util.spec_from_file_location("ui_stream_under_test", STREAM_DIR / "stream.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _frame(rect: tuple[int, int, int, int]) -> Image.Image:
    img = Image.new("RGB", (320, 200), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle(rect, fill="black")
    return img


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ui-stream-test-")
        self.stream = load_stream(self.tmp)

    def test_two_frames_produce_diff_and_state(self):
        frames = [_frame((10, 10, 120, 90)), _frame((150, 60, 260, 140))]
        with mock.patch.object(
            self.stream.capture, "grab", side_effect=lambda: (frames.pop(0), "fake")
        ), mock.patch.object(
            self.stream.capture, "cursor_position", return_value={"x": 7, "y": 9}
        ):
            first = self.stream.capture_once()
            second = self.stream.capture_once()

        self.assertTrue(first["ok"])
        self.assertEqual(first["seq"], 1)
        self.assertEqual(first["changed_ratio"], 0.0)
        self.assertIsNone(first["changed_bbox"])
        self.assertEqual(first["width"], 320)
        self.assertEqual(first["source"], "fake")
        self.assertEqual(first["platform"], self.stream.capture.PLATFORM)

        self.assertEqual(second["seq"], 2)
        self.assertGreater(second["changed_ratio"], 0.002)
        self.assertIsNotNone(second["changed_bbox"])
        self.assertEqual(len(second["changed_bbox"]), 4)
        self.assertEqual(second["cursor"], {"x": 7, "y": 9})
        self.assertIsNotNone(second["prev"])
        self.assertTrue(second["recent_changes"])

        state = json.loads((Path(self.tmp) / "stream.json").read_text(encoding="utf-8"))
        self.assertEqual(state["seq"], 2)
        self.assertTrue((Path(self.tmp) / "frame.jpg").is_file())
        self.assertTrue((Path(self.tmp) / "prev.jpg").is_file())
        self.assertLess(
            (Path(self.tmp) / "frame.jpg").stat().st_size, 200_000, "frame must stay small"
        )

    def test_capture_failure_writes_error_state(self):
        with mock.patch.object(
            self.stream.capture, "grab", side_effect=RuntimeError("no backend")
        ), mock.patch.object(sys, "argv", ["stream.py", "--once"]):
            with contextlib.redirect_stderr(io.StringIO()):
                code = self.stream.main()
        self.assertEqual(code, 1)
        state = json.loads((Path(self.tmp) / "stream.json").read_text(encoding="utf-8"))
        self.assertFalse(state["ok"])
        self.assertIn("no backend", state["error"])

    def test_downscales_wide_frames(self):
        wide = Image.new("RGB", (1920, 1080), "white")
        with mock.patch.object(self.stream.capture, "grab", return_value=(wide, "fake")):
            state = self.stream.capture_once()
        self.assertEqual(state["width"], 960)
        self.assertEqual(state["height"], 540)
        self.assertEqual(state["screen"], [1920, 1080])


class AdapterSelectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ui-stream-adapter-")
        self.stream = load_stream(self.tmp)
        self.capture = self.stream.capture
        self.image = _frame((0, 0, 10, 10))

    def test_windows_uses_mss(self):
        with mock.patch.object(self.capture, "PLATFORM", "windows"), mock.patch.object(
            self.capture, "_grab_mss", return_value=self.image
        ):
            image, source = self.capture.grab()
        self.assertIs(image, self.image)
        self.assertEqual(source, "mss (Windows GDI)")

    def test_macos_uses_screencapture_cli(self):
        bin_dir = Path(self.tmp) / "bin"
        bin_dir.mkdir()
        writer = (
            "import sys\n"
            "w, h = 8, 6\n"
            "with open(sys.argv[-1], 'wb') as fh:\n"
            "    fh.write(b'P6\\n%d %d\\n255\\n' % (w, h))\n"
            "    fh.write(bytes((255, 0, 0)) * (w * h))\n"
        )
        if os.name == "nt":
            # CreateProcess cannot run shebang scripts, so emulate the OS tool:
            # the fake run() receives the real argv and produces the frame file.
            helper = bin_dir / "make_frame.py"
            helper.write_text(writer, encoding="utf-8")
            real_run = _REAL_RUN

            def fake_run(cmd, **kwargs):
                return real_run([sys.executable, str(helper), cmd[-1]], **kwargs)

            with mock.patch("subprocess.run", side_effect=fake_run), mock.patch.object(
                self.capture, "PLATFORM", "macos"
            ):
                image, source = self.capture.grab()
        else:
            shim = bin_dir / "screencapture"
            shim.write_text("#!/usr/bin/env python3\n" + writer, encoding="utf-8")
            shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
            with mock.patch.dict(
                os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
            ), mock.patch.object(self.capture, "PLATFORM", "macos"):
                image, source = self.capture.grab()
        self.assertEqual(source, "screencapture (macOS)")
        self.assertEqual(image.size, (8, 6))
        self.assertEqual(image.convert("RGB").getpixel((0, 0)), (255, 0, 0))

    def test_macos_falls_back_to_mss(self):
        with mock.patch.object(self.capture, "PLATFORM", "macos"), mock.patch.object(
            self.capture, "_grab_macos_cli", side_effect=RuntimeError("no cli")
        ), mock.patch.object(self.capture, "_grab_mss", return_value=self.image):
            image, source = self.capture.grab()
        self.assertIs(image, self.image)
        self.assertEqual(source, "mss (macOS CoreGraphics)")

    def test_grab_never_imports_gi_at_module_level(self):
        source = (STREAM_DIR / "capture.py").read_text(encoding="utf-8")
        offenders = [line for line in source.splitlines() if line.startswith("import gi")]
        self.assertEqual(offenders, [], "PyGObject must be imported lazily (Linux only)")

    def test_describe_is_platform_aware(self):
        with mock.patch.object(self.capture, "PLATFORM", "windows"), mock.patch.dict(
            os.environ, {"WAYLAND_DISPLAY": "wayland-1"}
        ):
            info = self.capture.describe()
        self.assertEqual(info["platform"], "windows")
        self.assertFalse(info["wayland"])
        self.assertFalse(info["tools"]["portal"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
