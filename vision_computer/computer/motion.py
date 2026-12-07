#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""motion —— human-like pointer motion shared by the desktop executor.

Two small pieces live here, both stdlib-only so they can be unit-tested
without a screen:

* :func:`bezier_path` samples a cubic Bezier curve whose control points use
  the same rule as DesktopDriver Lite's ``MotionPlan``: a perpendicular bend
  that scales with the distance (clamped to 8..180 px), a random side, and a
  smaller opposite bend for the second control point.  Sampling applies the
  same ease-in-out cubic, so the pointer starts and stops gently.
* :func:`even_timing` reproduces DD ``/path`` timing: all points are visited
  in order, evenly spaced over ``duration_ms`` (default 100 ms per segment).

The executor feeds the samples to pyautogui; this module never touches input
or the screen.
"""
from __future__ import annotations

import math
import random
import time
from typing import Sequence

DEFAULT_PATH_SEGMENT_MS = 100

Point = tuple[float, float]
Bounds = tuple[float, float, float, float]  # min_x, min_y, max_x, max_y


def ease_in_out_cubic(value: float) -> float:
    """DD's ``EaseInOutCubic``: slow start, fast middle, slow end."""
    value = min(1.0, max(0.0, float(value)))
    if value < 0.5:
        return 4.0 * value * value * value
    return 1.0 - ((-2.0 * value + 2.0) ** 3) / 2.0


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def bezier_control_points(start: Sequence[float], end: Sequence[float], *,
                          rng=None, bounds: Bounds | None = None) -> tuple[Point, Point]:
    """Return the two control points for a human-like cubic Bezier move.

    ``rng`` is anything with ``random()`` (defaults to the ``random`` module);
    pass ``random.Random(seed)`` for a reproducible curve.  ``bounds`` clamps
    the control points to the pointer's reachable area so the curve cannot
    leave the screen.
    """
    x0, y0 = float(start[0]), float(start[1])
    x1, y1 = float(end[0]), float(end[1])
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy)
    if length < 2.0:
        return (x0, y0), (x1, y1)

    normal_x, normal_y = -dy / length, dx / length
    r = rng if rng is not None else random
    side = -1.0 if r.random() < 0.5 else 1.0
    bend = min(180.0, max(8.0, length * 0.16)) * side
    second_bend = -bend * (0.30 + r.random() * 0.35)

    control1 = (x0 + dx * 0.32 + normal_x * bend,
                y0 + dy * 0.32 + normal_y * bend)
    control2 = (x0 + dx * 0.70 + normal_x * second_bend,
                y0 + dy * 0.70 + normal_y * second_bend)
    if bounds is not None:
        min_x, min_y, max_x, max_y = bounds
        control1 = (_clamp(control1[0], min_x, max_x),
                    _clamp(control1[1], min_y, max_y))
        control2 = (_clamp(control2[0], min_x, max_x),
                    _clamp(control2[1], min_y, max_y))
    return control1, control2


def bezier_point(start: Sequence[float], control1: Sequence[float],
                 control2: Sequence[float], end: Sequence[float], progress: float) -> Point:
    """Evaluate the cubic Bezier at ``progress`` in 0..1."""
    t = min(1.0, max(0.0, float(progress)))
    inverse = 1.0 - t
    b0 = inverse * inverse * inverse
    b1 = 3.0 * inverse * inverse * t
    b2 = 3.0 * inverse * t * t
    b3 = t * t * t
    return (b0 * float(start[0]) + b1 * float(control1[0])
            + b2 * float(control2[0]) + b3 * float(end[0]),
            b0 * float(start[1]) + b1 * float(control1[1])
            + b2 * float(control2[1]) + b3 * float(end[1]))


def bezier_path(start: Sequence[float], end: Sequence[float], *, steps: int | None = None,
                bounds: Bounds | None = None, rng=None) -> list[Point]:
    """Sample a cubic Bezier from ``start`` to ``end`` (endpoints included).

    The number of samples follows the distance (8..48), so short moves stay
    cheap and long moves stay smooth.  Every sample is clamped to ``bounds``
    when given; the exact start and end points are always preserved.
    """
    start_point = (float(start[0]), float(start[1]))
    end_point = (float(end[0]), float(end[1]))
    distance = math.hypot(end_point[0] - start_point[0], end_point[1] - start_point[1])
    if distance < 2.0:
        return [start_point, end_point]
    if steps is None:
        steps = max(8, min(48, int(round(distance / 12.0))))
    steps = max(4, int(steps))

    control1, control2 = bezier_control_points(
        start_point, end_point, rng=rng, bounds=bounds)
    points: list[Point] = []
    for index in range(steps + 1):
        t = ease_in_out_cubic(index / steps)
        x, y = bezier_point(start_point, control1, control2, end_point, t)
        if bounds is not None:
            x = _clamp(x, bounds[0], bounds[2])
            y = _clamp(y, bounds[1], bounds[3])
        points.append((x, y))
    points[0] = start_point
    points[-1] = end_point
    return points


def even_timing(point_count: int, duration_ms: int | None = None) -> tuple[int, list[float]]:
    """Return ``(effective_ms, due_offsets_seconds)`` for a path walk.

    ``due_offsets_seconds[i]`` is when point ``i + 1`` is due, measured from
    the start of the walk; the offsets are evenly spaced and the last one
    equals the total duration.  ``duration_ms=None`` means 100 ms per segment.
    """
    count = int(point_count)
    if count < 2:
        raise ValueError("path needs at least two points")
    if duration_ms is None:
        total_ms = DEFAULT_PATH_SEGMENT_MS * (count - 1)
    else:
        total_ms = int(duration_ms)
    if total_ms < 0:
        raise ValueError("duration_ms must be zero or greater")
    segments = count - 1
    dues = [total_ms * index / 1000.0 / segments for index in range(1, count)]
    return total_ms, dues


__all__ = [
    "DEFAULT_PATH_SEGMENT_MS",
    "bezier_control_points",
    "bezier_point",
    "bezier_path",
    "ease_in_out_cubic",
    "even_timing",
]
