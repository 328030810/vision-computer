#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for human-like Bezier motion and the ``path`` tool.

No real pointer input: the pyautogui boundary is mocked, and the screen is a
small deterministic stand-in with the same ``to_logical`` contract as
``PyAutoGUIScreen``.
"""
from __future__ import annotations

import random
import tempfile
import unittest
from unittest import mock

from vision_computer.computer import desktop, motion
from vision_computer.computer.desktop import PyAutoGUIExecutor


class FakeScreen:
    """Screenshot -> logical-screen coordinate mapping (1.5x here)."""

    def __init__(self, width: int = 1280, height: int = 720):
        self.geo = (1920, 1080, 1920, 1080, width, height)
        self.region = None
        self.fresh = True

    def to_logical(self, coord):
        x, y = float(coord[0]), float(coord[1])
        ow, oh = self.geo[4], self.geo[5]
        if not (0 <= x <= ow and 0 <= y <= oh):
            raise ValueError(
                f"coordinate ({x:g},{y:g}) out of screenshot range {ow}x{oh}")
        return round(x * self.geo[2] / ow), round(y * self.geo[3] / oh)


class BezierSamplingTests(unittest.TestCase):
    def test_curve_starts_and_ends_at_the_exact_points(self):
        cases = [
            ((0, 0), (0, 0)),
            ((10, 10), (10.5, 10.4)),          # shorter than 2 px: direct
            ((0, 0), (1279, 719)),
            ((1279, 0), (0, 719)),
            ((100, 500), (180, 500)),
        ]
        for start, end in cases:
            with self.subTest(start=start, end=end):
                points = motion.bezier_path(start, end, rng=random.Random(7))
                self.assertGreaterEqual(len(points), 2)
                self.assertEqual(points[0], (float(start[0]), float(start[1])))
                self.assertEqual(points[-1], (float(end[0]), float(end[1])))

    def test_sampling_is_reproducible_with_a_seeded_rng(self):
        first = motion.bezier_path((10, 20), (500, 300), rng=random.Random(42))
        second = motion.bezier_path((10, 20), (500, 300), rng=random.Random(42))
        self.assertEqual(first, second)
        other = motion.bezier_path((10, 20), (500, 300), rng=random.Random(43))
        self.assertNotEqual(first, other)

    def test_curve_bends_away_from_the_straight_line(self):
        start, end = (100.0, 100.0), (500.0, 100.0)
        points = motion.bezier_path(start, end, rng=random.Random(5))
        deviation = max(abs(y - start[1]) for _, y in points)
        self.assertGreater(deviation, 1.0)
        self.assertLessEqual(len(points) - 1, 48)
        self.assertGreaterEqual(len(points) - 1, 8)

    def test_control_point_rule_scales_with_distance(self):
        control1, control2 = motion.bezier_control_points(
            (0, 0), (1000, 0), rng=random.Random(1))
        # bend = clamp(length * 0.16, 8, 180) perpendicular to the segment
        self.assertAlmostEqual(abs(control1[1]), 160.0, places=6)
        self.assertAlmostEqual(control1[0], 320.0, places=6)
        # the second bend is opposite and 30%..65% as large
        self.assertGreaterEqual(abs(control2[1]), 48.0)
        self.assertLessEqual(abs(control2[1]), 104.0)
        self.assertLess(control1[1] * control2[1], 0.0)

    def test_control_point_rule_is_short_for_short_moves(self):
        control1, control2 = motion.bezier_control_points(
            (0, 0), (10, 0), rng=random.Random(1))
        self.assertAlmostEqual(abs(control1[1]), 8.0, places=6)
        self.assertAlmostEqual(control2[0], 7.0, places=6)

    def test_samples_stay_within_the_given_bounds(self):
        bounds = (0.0, 0.0, 1279.0, 719.0)
        cases = [
            ((0, 0), (0, 719)),
            ((1279, 0), (0, 719)),
            ((1279, 719), (0, 0)),
            ((0, 719), (1279, 0)),
            ((5, 5), (1274, 714)),
        ]
        for start, end in cases:
            for seed in range(20):
                with self.subTest(start=start, end=end, seed=seed):
                    points = motion.bezier_path(
                        start, end, rng=random.Random(seed), bounds=bounds)
                    for x, y in points:
                        self.assertGreaterEqual(x, bounds[0])
                        self.assertGreaterEqual(y, bounds[1])
                        self.assertLessEqual(x, bounds[2])
                        self.assertLessEqual(y, bounds[3])

    def test_ease_in_out_cubic_endpoints_and_midpoint(self):
        self.assertEqual(motion.ease_in_out_cubic(0.0), 0.0)
        self.assertAlmostEqual(motion.ease_in_out_cubic(0.5), 0.5)
        self.assertEqual(motion.ease_in_out_cubic(1.0), 1.0)


class WindowsMouseMoveTests(unittest.TestCase):
    @unittest.skipUnless(desktop.IS_WIN, "Windows mouse_event backend")
    def test_send_mouse_move_uses_absolute_normalized_coordinates(self):
        with mock.patch.object(desktop.ctypes.windll.user32, "mouse_event") as event:
            desktop.send_mouse_move(1920, 1080, 3840, 2160)
        args = event.call_args.args
        self.assertEqual(args[0], 0x0001 | 0x8000)  # MOVE | ABSOLUTE
        self.assertEqual(args[1].value, 65536 * 1920 // 3840 + 1)
        self.assertEqual(args[2].value, 65536 * 1080 // 2160 + 1)
        self.assertEqual(args[3], 0)
        self.assertEqual(args[4], 0)

    @unittest.skipUnless(desktop.IS_WIN, "Windows mouse_event backend")
    def test_send_mouse_move_never_divides_by_zero(self):
        with mock.patch.object(desktop.ctypes.windll.user32, "mouse_event") as event:
            desktop.send_mouse_move(10, 20, 0, 0)
        event.assert_called_once()


class PathTimingTests(unittest.TestCase):
    def test_default_is_100ms_per_segment(self):
        total_ms, dues = motion.even_timing(4)
        self.assertEqual(total_ms, 300)
        expected = [0.1, 0.2, 0.3]
        for actual, wanted in zip(dues, expected):
            self.assertAlmostEqual(actual, wanted, places=9)

    def test_custom_duration_is_spread_evenly(self):
        total_ms, dues = motion.even_timing(3, 250)
        self.assertEqual(total_ms, 250)
        self.assertEqual(len(dues), 2)
        self.assertAlmostEqual(dues[0], 0.125, places=9)
        self.assertAlmostEqual(dues[1], 0.25, places=9)

    def test_zero_duration_is_allowed(self):
        total_ms, dues = motion.even_timing(3, 0)
        self.assertEqual(total_ms, 0)
        self.assertEqual(dues, [0.0, 0.0])

    def test_fewer_than_two_points_is_rejected(self):
        with self.assertRaises(ValueError):
            motion.even_timing(1)
        with self.assertRaises(ValueError):
            motion.even_timing(0)

    def test_negative_duration_is_rejected(self):
        with self.assertRaises(ValueError):
            motion.even_timing(2, -1)


class _EventLog:
    """Records the pyautogui boundary calls and keeps a fake pointer."""

    def __init__(self):
        self.events = []
        self.x = 0.0
        self.y = 0.0
        self.now = 0.0

    def position(self):
        return (self.x, self.y)

    def move_to(self, x, y, *args, **kwargs):
        self.x, self.y = float(x), float(y)
        self.events.append(("move", float(x), float(y)))

    def mouse_down(self, **kwargs):
        self.events.append(("down", kwargs.get("button")))

    def mouse_up(self, **kwargs):
        self.events.append(("up", kwargs.get("button")))

    def sleep(self, seconds):
        seconds = float(seconds)
        self.now += seconds
        if seconds > 0:  # ignore the executor's post-action delay=0 sleep
            self.events.append(("sleep", seconds))

    def clock(self):
        return self.now


class ExecutorPathTests(unittest.TestCase):
    def setUp(self):
        self.screen = FakeScreen()

    def _execute(self, log, name, payload):
        with mock.patch.object(desktop.pyautogui, "position", side_effect=log.position), \
                mock.patch.object(desktop.pyautogui, "size", return_value=(1920, 1080)), \
                mock.patch.object(desktop.PyAutoGUIExecutor, "_move_absolute",
                                  side_effect=log.move_to), \
                mock.patch.object(desktop.pyautogui, "mouseDown", side_effect=log.mouse_down), \
                mock.patch.object(desktop.pyautogui, "mouseUp", side_effect=log.mouse_up), \
                mock.patch.object(desktop.pyautogui, "click"), \
                mock.patch.object(desktop.time, "perf_counter", side_effect=log.clock), \
                mock.patch.object(desktop.time, "sleep", side_effect=log.sleep):
            executor = PyAutoGUIExecutor(self.screen, delay=0.0)
            return executor.run(name, payload)

    def test_path_presses_walks_and_releases_in_order(self):
        log = _EventLog()
        result = self._execute(log, "path", {
            "points": [[10, 10], [20, 20], [30, 30], [40, 40]],
            "duration_ms": 300,
        })
        self.assertEqual(result, "OK")

        kinds = [event[0] for event in log.events]
        self.assertEqual(kinds, [
            "move", "sleep", "down",
            "sleep", "move",
            "sleep", "move",
            "sleep", "move",
            "up",
        ])
        moves = [event for event in log.events if event[0] == "move"]
        self.assertEqual(moves, [
            ("move", 15.0, 15.0),
            ("move", 30.0, 30.0),
            ("move", 45.0, 45.0),
            ("move", 60.0, 60.0),
        ])
        self.assertEqual(log.events[2], ("down", "left"))
        self.assertEqual(log.events[-1], ("up", "left"))
        # 15 ms settle before the press, then three even 100 ms segments
        sleeps = [event[1] for event in log.events if event[0] == "sleep"]
        self.assertAlmostEqual(sleeps[0], 0.015, places=9)
        for seconds in sleeps[1:]:
            self.assertAlmostEqual(seconds, 0.1, places=6)

    def test_path_default_duration_and_zero_duration(self):
        log = _EventLog()
        self._execute(log, "path", {"points": [[10, 10], [20, 20], [30, 30]]})
        sleeps = [event[1] for event in log.events if event[0] == "sleep"]
        self.assertAlmostEqual(sleeps[0], 0.015, places=9)
        for seconds in sleeps[1:]:
            self.assertAlmostEqual(seconds, 0.1, places=6)

        instant = _EventLog()
        self._execute(instant, "path", {
            "points": [[10, 10], [20, 20], [30, 30]], "duration_ms": 0})
        instant_sleeps = [event[1] for event in instant.events if event[0] == "sleep"]
        self.assertEqual(instant_sleeps, [0.015])
        self.assertEqual(len([e for e in instant.events if e[0] == "move"]), 3)

    def test_path_rejects_fewer_than_two_points(self):
        executor = PyAutoGUIExecutor(self.screen, delay=0.0)
        for points in ([], [[10, 10]]):
            with self.subTest(points=points):
                with self.assertRaises(ValueError):
                    executor.do_path({"points": points})

    def test_path_rejects_out_of_range_points_before_pressing(self):
        executor = PyAutoGUIExecutor(self.screen, delay=0.0)
        with mock.patch.object(desktop.pyautogui, "mouseDown") as down, \
                mock.patch.object(desktop.PyAutoGUIExecutor, "_move_absolute") as move:
            with self.assertRaises(ValueError):
                executor.do_path({"points": [[10, 10], [5000, 10]]})
        down.assert_not_called()
        move.assert_not_called()

    def test_click_lands_on_target_after_the_curve(self):
        log = _EventLog()
        self._execute(log, "left_click", {"coordinate": [640, 360]})
        moves = [event for event in log.events if event[0] == "move"]
        self.assertGreater(len(moves), 2, "click should travel through curve samples")
        self.assertEqual(moves[-1], ("move", 960.0, 540.0))
        for _, x, y in moves:
            self.assertGreaterEqual(x, 0.0)
            self.assertLessEqual(x, 1919.0)
            self.assertGreaterEqual(y, 0.0)
            self.assertLessEqual(y, 1079.0)
        # at least one sample is visibly off the straight line
        start = moves[0]
        deviation = max(
            abs((moves[-1][1] - start[1]) * (y - start[2])
                - (moves[-1][2] - start[2]) * (x - start[1]))
            / max(1.0, ((moves[-1][1] - start[1]) ** 2
                        + (moves[-1][2] - start[2]) ** 2) ** 0.5)
            for _, x, y in moves[1:-1])
        self.assertGreater(deviation, 1.0)

    def test_drag_holds_the_button_along_the_curve(self):
        log = _EventLog()
        self._execute(log, "left_click_drag", {
            "start_coordinate": [100, 100], "coordinate": [640, 360]})
        events = log.events
        down_index = events.index(("down", "left"))
        moves_before_down = [e for e in events[:down_index] if e[0] == "move"]
        self.assertGreater(len(moves_before_down), 1)
        self.assertEqual(moves_before_down[-1], ("move", 150.0, 150.0))
        up_index = events.index(("up", "left"))
        self.assertLess(down_index, up_index)
        self.assertEqual(events[-1], ("up", "left"))
        drag_moves = [e for e in events[down_index:up_index] if e[0] == "move"]
        self.assertGreater(len(drag_moves), 2)
        self.assertEqual(drag_moves[-1], ("move", 960.0, 540.0))


class PathToolTests(unittest.TestCase):
    """The public tool layer: schema validation and the t_path -> executor chain."""

    @classmethod
    def setUpClass(cls):
        import computer_tools as ct

        cls.ct = ct
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.tools = ct.ComputerTools(
            screen=FakeScreen(), window_manager=None,
            template_dir=cls.temp_dir.name, delay=0.0)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def test_path_is_registered(self):
        specs = self.tools.specs()
        names = [spec.name for spec in specs]
        self.assertIn("path", names)
        # 16 frozen base tools + path + run_command + click_text (no window manager)
        self.assertEqual(len(specs), 19)
        path = next(spec for spec in specs if spec.name == "path")
        self.assertFalse(path.read_only)
        self.assertEqual(path.parameters["required"], ["points"])
        self.assertEqual(path.parameters["properties"]["points"]["minItems"], 2)

    def test_path_rejects_fewer_than_two_points(self):
        result = self.tools.call("path", {"points": [{"x": 10, "y": 10}]})
        self.assertTrue(result.is_error)
        self.assertIn("至少要有 2 项", result.text)

    def test_path_rejects_missing_coordinates(self):
        result = self.tools.call(
            "path", {"points": [{"x": 10, "y": 10}, {"x": 20}]})
        self.assertTrue(result.is_error)
        self.assertIn("y", result.text)

    def test_path_rejects_out_of_range_points(self):
        with mock.patch.object(desktop.PyAutoGUIExecutor, "_move_absolute") as move, \
                mock.patch.object(desktop.pyautogui, "mouseDown") as down, \
                mock.patch.object(desktop.pyautogui, "mouseUp") as up:
            result = self.tools.call("path", {
                "points": [{"x": 10, "y": 10}, {"x": 5000, "y": 10}]})
        self.assertTrue(result.is_error)
        self.assertIn("out of screenshot range", result.text)
        move.assert_not_called()
        down.assert_not_called()
        up.assert_not_called()

    def test_path_walks_all_points(self):
        with mock.patch.object(desktop.PyAutoGUIExecutor, "_move_absolute") as move, \
                mock.patch.object(desktop.pyautogui, "mouseDown") as down, \
                mock.patch.object(desktop.pyautogui, "mouseUp") as up, \
                mock.patch.object(desktop.time, "sleep"):
            result = self.tools.call("path", {
                "points": [{"x": 10, "y": 10}, {"x": 20, "y": 20},
                           {"x": 30, "y": 30}],
                "duration_ms": 0,
            })
        self.assertFalse(result.is_error, result.text)
        self.assertIn("3 points", result.text)
        self.assertEqual(
            move.call_args_list,
            [mock.call(15, 15), mock.call(30, 30), mock.call(45, 45)])
        down.assert_called_once_with(button="left")
        up.assert_called_once_with(button="left")


if __name__ == "__main__":
    unittest.main()
