#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Session-only template lifetime tests.

Templates saved without an explicit ``template_dir`` must live in a fresh
per-instance temporary directory and disappear when ``ComputerTools.close()``
runs.  ``close()`` is also registered with ``atexit``, so a normal process exit
cleans up without an explicit call.  An explicitly supplied ``template_dir``
is never deleted.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SAVE_ARGS = {"name": "marker", "x0": 100, "y0": 100, "x1": 180, "y1": 180}


class FakeScreen:
    """Minimal Screen stand-in returning one fixed PIL frame."""

    def __init__(self, image: Image.Image):
        self.image = image
        self.geo = (image.width, image.height, image.width, image.height,
                    image.width, image.height)
        self.version = 0

    def grab_resized(self):
        return self.image.copy()

    def to_logical(self, coord):
        return round(float(coord[0])), round(float(coord[1]))


def patterned_frame() -> Image.Image:
    """A frame with a high-contrast marker at (100,100)-(180,180)."""
    img = Image.new("RGB", (640, 480), "white")
    draw = ImageDraw.Draw(img)
    for x in range(100, 180, 10):
        draw.rectangle([x, 100, x + 4, 180], fill="black")
    draw.rectangle([400, 300, 450, 340], fill="red")
    return img


def make_tools(template_dir=None):
    import computer_tools as ct

    frame = patterned_frame()
    tools = ct.ComputerTools(screen=FakeScreen(frame), window_manager=None,
                             template_dir=template_dir, delay=0.0)
    tools._seen = frame
    return ct, tools


class SessionTemplateTests(unittest.TestCase):
    def _make_saved(self):
        ct, tools = make_tools()
        self.addCleanup(tools.close)
        result = tools.call("save_template", dict(SAVE_ARGS))
        self.assertFalse(result.is_error, result.text)
        return ct, tools

    # ---- default location ---------------------------------------------
    def test_default_template_dir_is_a_session_temp_dir(self):
        _, tools = self._make_saved()
        path = tools.template_dir
        self.assertTrue(path.is_dir())
        self.assertTrue(path.name.startswith("vc_templates_"), path)
        self.assertEqual(path.parent.resolve(), Path(tempfile.gettempdir()).resolve())
        self.assertTrue((path / "marker.png").is_file())

    # ---- saved templates keep working ----------------------------------
    def test_saved_template_is_found_and_clicked(self):
        _, tools = self._make_saved()

        found = tools.call("find_image", {"template": "marker"})
        self.assertFalse(found.is_error, found.text)
        self.assertTrue(found.data["found"])
        self.assertLessEqual(abs(found.data["x"] - 140), 2)
        self.assertLessEqual(abs(found.data["y"] - 140), 2)

        clicks = []
        tools._act = lambda name, inp: clicks.append((name, list(inp["coordinate"])))
        clicked = tools.call("click_image", {"template": "marker", "timeout": 1})
        self.assertFalse(clicked.is_error, clicked.text)
        self.assertEqual(clicks[0][0], "left_click")
        self.assertLessEqual(abs(clicks[0][1][0] - 140), 2)
        self.assertLessEqual(abs(clicks[0][1][1] - 140), 2)

    def test_wait_for_image_uses_the_session_template(self):
        _, tools = self._make_saved()
        waited = tools.call("wait_for_image", {"template": "marker", "timeout": 1})
        self.assertFalse(waited.is_error, waited.text)
        self.assertTrue(waited.data["ok"])

    # ---- cleanup on close ----------------------------------------------
    def test_close_deletes_the_session_directory(self):
        _, tools = self._make_saved()
        path = tools.template_dir
        self.assertTrue((path / "marker.png").is_file())
        tools.close()
        self.assertFalse(path.exists())
        tools.close()  # idempotent and silent

    def test_second_instance_starts_with_no_templates(self):
        _, first = self._make_saved()
        first_path = first.template_dir
        first.close()

        _, second = make_tools()
        self.addCleanup(second.close)
        self.assertNotEqual(second.template_dir, first_path)
        listed = second.call("list_templates", {})
        self.assertFalse(listed.is_error, listed.text)
        self.assertEqual(listed.data["templates"], [])

    def test_explicit_template_dir_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, tools = make_tools(template_dir=tmp)
            self.addCleanup(tools.close)
            saved = tools.call("save_template", dict(SAVE_ARGS))
            self.assertFalse(saved.is_error, saved.text)
            template = Path(tmp) / "marker.png"
            self.assertTrue(template.is_file())

            tools.close()

            self.assertTrue(Path(tmp).is_dir())
            self.assertTrue(template.is_file())

    # ---- atexit hook ----------------------------------------------------
    def test_atexit_deletes_the_session_directory_on_process_exit(self):
        code = (
            "import computer_tools as ct\n"
            "class S:\n"
            "    geo = (10, 10, 10, 10, 10, 10)\n"
            "    version = 0\n"
            "    def grab_resized(self):\n"
            "        raise AssertionError('not used')\n"
            "    def to_logical(self, c):\n"
            "        return c\n"
            "t = ct.ComputerTools(screen=S(), window_manager=None, delay=0.0)\n"
            "print(t.template_dir)\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, proc.stdout)
        session_dir = Path(lines[-1])
        self.assertTrue(session_dir.name.startswith("vc_templates_"), session_dir)
        self.assertFalse(session_dir.exists(),
                         f"atexit did not remove the session dir: {session_dir}")


if __name__ == "__main__":
    unittest.main()
