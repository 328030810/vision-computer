#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""automation.actions —— legacy action-name adapter for the Computer port.

Macros and rules are written with the historical 17-action vocabulary
(``left_click``, ``type``, ``key``, ``wait``, ...).  The new architecture
exposes the smaller :class:`interfaces.computer.ComputerInterface` vocabulary
(``click``, ``type_text``, ``press_key``, ...).  This module is the single
translation layer between the two.

It imports **only** the standard library, :mod:`core` and
:mod:`interfaces.computer`.  No backend, locator implementation or AI SDK is
imported, so the Macro/Rule engines stay portable.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from vision_computer.core.models import Action, ActionResult
from vision_computer.interfaces.computer import ComputerInterface

from vision_computer.automation.errors import (
    ActionExecutionError,
    AutomationError,
    UnsupportedActionError,
)

#: Radius (screenshot pixels) of the anchor crop used by ``--verify``.
ANCHOR_R = 32

CLICK_ACTIONS = {
    "left_click": ("left", 1),
    "right_click": ("right", 1),
    "middle_click": ("middle", 1),
    "double_click": ("left", 2),
    "triple_click": ("left", 3),
}

IMAGE_STEPS = {"wait_for", "wait_gone", "click_image"}

#: Actions whose effect is reading, not input injection.
READ_ONLY_ACTIONS = {"screenshot", "zoom", "cursor_position"}

#: Actions the rule engine intentionally forbids (legacy behaviour).
RULE_FORBIDDEN_ACTIONS = {"screenshot", "zoom", "cursor_position"}

#: All action names the dispatcher knows about.
SUPPORTED_ACTIONS = frozenset(
    set(CLICK_ACTIONS)
    | IMAGE_STEPS
    | {"left_click_drag", "mouse_move", "left_mouse_down", "left_mouse_up",
       "cursor_position", "scroll", "type", "key", "hold_key", "wait",
       "screenshot", "zoom"}
)


# ---------------------------------------------------------------------------
# Small shared helpers (also re-exported by macro_runner for compatibility)
# ---------------------------------------------------------------------------

def anchor_box(cx: float, cy: float, w: int, h: int,
               sx: float = 1.0, sy: float = 1.0) -> tuple[int, int, int, int]:
    """The small crop around a click point used for recording/verification.

    Identical formula to the legacy ``vision_agent.anchor_box`` (moved here so
    macro replay never imports the Anthropic SDK).
    """
    rx, ry = ANCHOR_R * sx, ANCHOR_R * sy
    return (int(max(0, cx - rx)), int(max(0, cy - ry)),
            int(min(w, cx + rx)), int(min(h, cy + ry)))


def describe(name: str, inp: Mapping[str, Any] | None) -> str:
    """One-line human description of an action, capped at 110 characters."""
    payload = dict(inp or {})
    text = f"{name} {json.dumps(payload, ensure_ascii=False)}" if payload else name
    return text if len(text) <= 110 else text[:107] + "..."


def scale_region(region: Any, rec: Any, now: Any) -> Any:
    """Scale a recorded ``[x0, y0, x1, y1]`` region to the current screenshot."""
    if not region:
        return None
    if not rec or not now or tuple(rec) == tuple(now):
        return list(region)
    sx, sy = now[0] / rec[0], now[1] / rec[1]
    return [region[0] * sx, region[1] * sy, region[2] * sx, region[3] * sy]


def scale_input(inp: Mapping[str, Any], rec: Any, now: Any) -> dict[str, Any]:
    """Scale recorded screenshot coordinates/regions to the current frame size."""
    out = dict(inp or {})
    if not rec or not now or tuple(rec) == tuple(now):
        return out
    sx, sy = now[0] / rec[0], now[1] / rec[1]
    for key in ("coordinate", "start_coordinate"):
        value = out.get(key)
        if isinstance(value, (list, tuple)) and len(value) == 2:
            out[key] = [value[0] * sx, value[1] * sy]
    region = out.get("region")
    if isinstance(region, (list, tuple)) and len(region) == 4:
        out["region"] = [region[0] * sx, region[1] * sy,
                         region[2] * sx, region[3] * sy]
    return out


_VARIABLE_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_.\-]*)\}")
_WHOLE_VARIABLE_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_.\-]*)\}$")


def lookup_variable(name: str, variables: Mapping[str, Any]) -> tuple[bool, Any]:
    """Resolve a dotted variable name (``"match.x"``) in a mapping."""
    if name in variables:
        return True, variables[name]
    current: Any = variables
    for part in str(name).split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        else:
            return False, None
    return True, current


def render_arguments(value: Any, variables: Mapping[str, Any]) -> Any:
    """Substitute ``${name}`` placeholders in strings, recursively.

    A string that is exactly ``"${name}"`` keeps the variable's native type;
    embedded placeholders are rendered as text.  Unknown variables are left
    untouched so a literal ``${...}`` in user data is never silently lost.
    """
    if isinstance(value, str):
        whole = _WHOLE_VARIABLE_RE.match(value)
        if whole:
            found, resolved = lookup_variable(whole.group(1), variables)
            return resolved if found else value

        def replace(match: re.Match[str]) -> str:
            found, resolved = lookup_variable(match.group(1), variables)
            return str(resolved) if found else match.group(0)

        return _VARIABLE_RE.sub(replace, value)
    if isinstance(value, list):
        return [render_arguments(item, variables) for item in value]
    if isinstance(value, tuple):
        return tuple(render_arguments(item, variables) for item in value)
    if isinstance(value, Mapping):
        return {key: render_arguments(item, variables) for key, item in value.items()}
    return value


def _point(inp: Mapping[str, Any], key: str = "coordinate") -> tuple[float, float]:
    value = inp.get(key)
    if value is None and inp.get("x") is not None and inp.get("y") is not None:
        value = [inp["x"], inp["y"]]
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ActionExecutionError(
            f"action requires {key!r} as [x, y], got {value!r}"
        )
    try:
        return float(value[0]), float(value[1])
    except (TypeError, ValueError) as exc:
        raise ActionExecutionError(f"invalid {key!r} values: {value!r}") from exc


def _as_bool(value: Any) -> bool:
    return bool(value)


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

class ActionDispatcher:
    """Translate legacy action names into calls on a ComputerInterface.

    The dispatcher never imports a backend.  Actions the port cannot express
    (``hold_key``, ``left_mouse_down``, ...) are delegated to optional
    duck-typed methods on the computer object and otherwise raise
    :class:`UnsupportedActionError`.
    """

    CLICK_ACTIONS = CLICK_ACTIONS
    IMAGE_STEPS = IMAGE_STEPS
    SUPPORTED_ACTIONS = SUPPORTED_ACTIONS

    def __init__(self, computer: ComputerInterface, *, dry_run: bool = False,
                 sleep: Callable[[float], None] = time.sleep):
        if computer is None:
            raise ValueError("ActionDispatcher requires a ComputerInterface")
        self.computer = computer
        self.dry_run = bool(dry_run)
        self._sleep = sleep

    # ---- capability ----------------------------------------------------
    @classmethod
    def supports_name(cls, name: str) -> bool:
        return str(name) in cls.SUPPORTED_ACTIONS

    def supports(self, name: str) -> bool:
        """Whether this particular computer can execute ``name``."""
        name = str(name)
        if name not in self.SUPPORTED_ACTIONS:
            return False
        if name in CLICK_ACTIONS or name in {
            "left_click_drag", "mouse_move", "scroll", "type", "key", "wait",
            "screenshot", "zoom",
        }:
            return True
        optional = {
            "hold_key": "hold_key",
            "left_mouse_down": "mouse_down",
            "left_mouse_up": "mouse_up",
            "cursor_position": "cursor_position",
        }
        return callable(getattr(self.computer, optional[name], None))

    # ---- execution -----------------------------------------------------
    def execute(self, name: str, arguments: Mapping[str, Any] | None = None, *,
                action_timeout: float | None = None) -> ActionResult:
        """Execute one action and return an :class:`ActionResult`.

        Invalid input and failed backend results are returned as ``ok=False``
        results (so the engine can record/retry them).  Actions the port cannot
        express raise :class:`UnsupportedActionError` and should be rejected at
        build time via :meth:`supports`.
        """
        name = str(name or "").strip()
        args = dict(arguments or {})
        action = Action(name=name or "unknown", arguments=args,
                        timeout=action_timeout)
        started = time.perf_counter()

        if name in IMAGE_STEPS:
            raise UnsupportedActionError(
                f"{name!r} is an image step handled by the engine, not by the dispatcher"
            )
        if not self.supports(name):
            raise UnsupportedActionError(
                f"action {name!r} is not supported by {type(self.computer).__name__}"
            )

        try:
            if self.dry_run and name not in READ_ONLY_ACTIONS:
                return self._result(action, started, output=f"dry run: {name}",
                                    metadata={"dry_run": True})
            output = self._dispatch(name, args)
            return self._normalize(action, started, output)
        except (UnsupportedActionError, ActionExecutionError):
            raise
        except Exception as exc:  # noqa: BLE001 - failures are recorded by engines
            return ActionResult(
                action=action, ok=False,
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )

    # ---- internal ------------------------------------------------------
    @staticmethod
    def _result(action: Action, started: float, *, output: Any = None,
                error: str | None = None, metadata: Mapping[str, Any] | None = None,
                screenshot=None) -> ActionResult:
        return ActionResult(
            action=action,
            ok=error is None,
            output=output,
            error=error,
            duration_ms=(time.perf_counter() - started) * 1000.0,
            screenshot=screenshot,
            metadata=dict(metadata or {}),
        )

    def _normalize(self, action: Action, started: float, output: Any) -> ActionResult:
        if isinstance(output, ActionResult):
            # Preserve backend semantics but keep our action name/arguments.
            return output
        return self._result(action, started, output=output)

    def _dispatch(self, name: str, args: dict[str, Any]) -> Any:
        computer = self.computer
        modifiers = args.get("text")
        hold_keys = modifiers if isinstance(modifiers, str) and modifiers else None

        if name in CLICK_ACTIONS:
            button, count = CLICK_ACTIONS[name]
            x, y = _point(args)
            if name == "double_click":
                return computer.double_click(x, y, button=button,
                                             hold_keys=hold_keys)
            return computer.click(x, y, button=button, count=count,
                                  hold_keys=hold_keys)

        if name == "mouse_move":
            x, y = _point(args)
            return computer.move(x, y)

        if name == "left_click_drag":
            start = _point(args, "start_coordinate")
            end = _point(args, "coordinate")
            return computer.drag(start, end, button="left", hold_keys=hold_keys)

        if name == "scroll":
            direction = str(args.get("scroll_direction") or args.get("direction") or "").strip().lower()
            if direction not in ("up", "down", "left", "right"):
                raise ActionExecutionError(
                    f"scroll requires scroll_direction in up/down/left/right, got {direction!r}"
                )
            try:
                amount = int(args.get("scroll_amount", args.get("amount", 3)))
            except (TypeError, ValueError) as exc:
                raise ActionExecutionError(f"invalid scroll amount: {args.get('scroll_amount')!r}") from exc
            point = args.get("coordinate")
            x = y = None
            if point is not None:
                x, y = _point(args)
            return computer.scroll(direction, max(1, amount), x=x, y=y,
                                   hold_keys=hold_keys)

        if name == "type":
            text = args.get("text", "")
            return computer.type_text("" if text is None else str(text))

        if name == "key":
            text = args.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ActionExecutionError("key requires a non-empty 'text' combo")
            try:
                repeat = int(args.get("repeat", 1))
            except (TypeError, ValueError) as exc:
                raise ActionExecutionError(f"invalid key repeat: {args.get('repeat')!r}") from exc
            return computer.press_key(text, repeat=max(1, min(100, repeat)))

        if name == "hold_key":
            fn = getattr(computer, "hold_key", None)
            if not callable(fn):
                raise UnsupportedActionError(
                    "hold_key is not expressible through ComputerInterface; "
                    "the backend must provide a hold_key() extension"
                )
            text = args.get("text")
            duration = max(0.0, min(300.0, float(args.get("duration", 0.5))))
            return fn(str(text), duration)

        if name in ("left_mouse_down", "left_mouse_up"):
            method = "mouse_down" if name.endswith("down") else "mouse_up"
            fn = getattr(computer, method, None)
            if not callable(fn):
                raise UnsupportedActionError(
                    f"{name!r} is not expressible through ComputerInterface; "
                    f"the backend must provide a {method}() extension"
                )
            return fn()

        if name == "cursor_position":
            fn = getattr(computer, "cursor_position", None)
            if not callable(fn):
                raise UnsupportedActionError(
                    "cursor_position is not expressible through ComputerInterface; "
                    "the backend must provide a cursor_position() extension"
                )
            value = fn()
            if isinstance(value, (list, tuple)) and len(value) == 2:
                return f"X={value[0]}, Y={value[1]}"
            return value

        if name == "wait":
            duration = max(0.0, min(300.0, float(args.get("duration", 1))))
            self._sleep(duration)
            return f"waited {duration:g}s"

        if name == "screenshot":
            shot = computer.get_screenshot()
            return shot.to_dict() if hasattr(shot, "to_dict") else shot

        if name == "zoom":
            region = args.get("region")
            if not isinstance(region, (list, tuple)) or len(region) != 4:
                raise ActionExecutionError("zoom requires region [x0, y0, x1, y1]")
            shot = computer.get_screenshot(region=tuple(float(v) for v in region))
            return shot.to_dict() if hasattr(shot, "to_dict") else shot

        raise UnsupportedActionError(f"unknown action: {name!r}")

    # ---- timeout cancellation -----------------------------------------
    def cancel_active_action(self, reason: str = "automation timeout") -> bool:
        """Ask the computer to cancel its in-flight action (best effort)."""
        fn = getattr(self.computer, "cancel_active_action", None)
        if not callable(fn):
            return False
        try:
            return bool(fn(reason))
        except Exception:  # noqa: BLE001 - cancellation is best effort
            return False


__all__ = [
    "ANCHOR_R",
    "CLICK_ACTIONS",
    "IMAGE_STEPS",
    "READ_ONLY_ACTIONS",
    "RULE_FORBIDDEN_ACTIONS",
    "SUPPORTED_ACTIONS",
    "ActionDispatcher",
    "anchor_box",
    "describe",
    "lookup_variable",
    "render_arguments",
    "scale_input",
    "scale_region",
    "AutomationError",
    "ActionExecutionError",
    "UnsupportedActionError",
]
