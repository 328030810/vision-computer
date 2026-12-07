#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""computer.base —— BaseComputer, shared logic for all Computer backends.

Phase 2 adds the cross-platform engine pieces required by every backend:

* **Coordinate conversion** — :class:`CoordinateMapper` maps screenshot pixels
  (what a vision model sees) to screen/input pixels (what pyautogui expects)
  and back, including model down-scaling, DPI scaling, multi-monitor origins
  and 0/90/180/270 display rotation.
* **Timeout & cancellation** — every action accepts ``timeout`` seconds and a
  ``cancel_token`` (:class:`CancellationToken`).  Blocking backend work runs in
  a daemon worker so a timeout is reported on time; cooperative backends call
  :meth:`BaseComputer._check_cancelled` between primitive steps.
* **Logging** — every action is logged as one JSON object with timestamp,
  action type, parameters, result, duration and status.  Backend exceptions are
  logged with a stack trace.

Subclasses implement ``_connect_impl`` / ``_disconnect_impl``,
``get_screenshot`` and ``_perform``.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from abc import abstractmethod
from datetime import datetime, timezone
from typing import Any, Iterable

from vision_computer.core.errors import (
    ActionCancelledError,
    ActionTimeoutError,
    ComputerConnectionError,
    CoordinateError,
    LifecycleError,
)
from vision_computer.core.events import EventBus, Events, get_event_bus
from vision_computer.core.lifecycle import Lifecycle, LifecycleState
from vision_computer.core.logging import get_logger
from vision_computer.core.models import (
    Action,
    ActionResult,
    BBox,
    Capability,
    CoordinateSpace,
    CoordinateTransform,
    Device,
    Screenshot,
)
from vision_computer.interfaces.computer import ComputerInterface, PointLike


# ---------------------------------------------------------------------------
# Cancellation
# ---------------------------------------------------------------------------

def _token_cancelled(token: Any) -> bool:
    """Accept CancellationToken, threading.Event, or any ``is_cancelled`` object."""
    if token is None:
        return False
    if isinstance(token, CancellationToken):
        return token.is_cancelled()
    is_cancelled = getattr(token, "is_cancelled", None)
    if callable(is_cancelled):
        return bool(is_cancelled())
    is_set = getattr(token, "is_set", None)
    if callable(is_set):
        return bool(is_set())
    cancelled = getattr(token, "cancelled", None)
    if isinstance(cancelled, bool):
        return cancelled
    if callable(cancelled):
        return bool(cancelled())
    return False


class CancellationToken:
    """A small thread-safe cancellation token with optional parent chaining."""

    def __init__(self, parent: Any = None):
        self._event = threading.Event()
        self._parent = parent
        self._lock = threading.Lock()
        self._reason = ""

    def cancel(self, reason: str = "") -> None:
        with self._lock:
            if not self._event.is_set():
                self._reason = str(reason or "cancelled")
                self._event.set()

    @property
    def cancelled(self) -> bool:
        return self.is_cancelled()

    @property
    def reason(self) -> str:
        with self._lock:
            if self._reason:
                return self._reason
        # Children inherit the cancellation reason of an ancestor token so the
        # log/result message explains *why* the action was stopped.
        parent_reason = getattr(self._parent, "reason", "")
        return str(parent_reason or "")

    def is_cancelled(self) -> bool:
        if self._event.is_set():
            return True
        return _token_cancelled(self._parent)

    def raise_if_cancelled(self, action: str = "") -> None:
        if self.is_cancelled():
            message = f"action {action!r} cancelled" if action else "action cancelled"
            raise ActionCancelledError(message, details={"reason": self.reason or "cancelled"})

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def reset(self) -> None:
        with self._lock:
            self._event.clear()
            self._reason = ""

    def __bool__(self) -> bool:
        return not self.is_cancelled()


# ---------------------------------------------------------------------------
# Coordinate conversion
# ---------------------------------------------------------------------------

class CoordinateMapper:
    """Bidirectional screenshot <-> screen coordinate mapping.

    ``screenshot_size``
        Pixel size of the frame returned by ``get_screenshot`` (after any
        down-scaling for the model).
    ``screen_size``
        Size of the captured desktop region in *input* coordinates (the space
        pyautogui uses, typically physical pixels when the process is DPI
        aware).
    ``origin``
        Input-coordinate position of the screenshot's top-left pixel
        (multi-monitor offset or a sub-region).
    ``rotation``
        Clockwise rotation, in degrees, applied to the screen to produce the
        screenshot (0/90/180/270).
    ``dpi_scale``
        OS-reported physical/logical pixel ratio, kept for diagnostics.
    """

    def __init__(self, *, screenshot_size: tuple[float, float],
                 screen_size: tuple[float, float],
                 origin: tuple[float, float] = (0.0, 0.0),
                 rotation: int = 0,
                 dpi_scale: float = 1.0):
        sw, sh = (float(v) for v in screenshot_size)
        ww, wh = (float(v) for v in screen_size)
        if sw <= 0 or sh <= 0:
            raise CoordinateError(f"invalid screenshot size: {screenshot_size!r}")
        if ww <= 0 or wh <= 0:
            raise CoordinateError(f"invalid screen size: {screen_size!r}")
        rotation = int(rotation)
        if rotation not in (0, 90, 180, 270):
            raise CoordinateError(f"rotation must be 0/90/180/270, got {rotation}")
        self.screenshot_size = (sw, sh)
        self.screen_size = (ww, wh)
        self.origin = (float(origin[0]), float(origin[1]))
        self.rotation = rotation
        self.dpi_scale = float(dpi_scale)
        if self.dpi_scale <= 0:
            raise CoordinateError("dpi_scale must be > 0")
        self.scale = (ww / sw, wh / sh)
        self.transform = CoordinateTransform(
            origin=self.origin,
            scale=self.scale,
            rotation=self.rotation,
            screenshot_size=(int(round(sw)), int(round(sh))),
            screen_size=self.screen_size,
            dpi_scale=self.dpi_scale,
        )

    # ---- rotation helpers (normalized coordinates in [0, 1]) -----------
    def _unrotate(self, x: float, y: float) -> tuple[float, float]:
        """Screenshot-normalized -> screen-normalized (undo capture rotation)."""
        if self.rotation == 90:
            return y, 1.0 - x
        if self.rotation == 180:
            return 1.0 - x, 1.0 - y
        if self.rotation == 270:
            return 1.0 - y, x
        return x, y

    def _rotate(self, x: float, y: float) -> tuple[float, float]:
        """Screen-normalized -> screenshot-normalized (apply capture rotation)."""
        if self.rotation == 90:
            return 1.0 - y, x
        if self.rotation == 180:
            return 1.0 - x, 1.0 - y
        if self.rotation == 270:
            return y, 1.0 - x
        return x, y

    # ---- conversion ----------------------------------------------------
    def screenshot_to_screen(self, x: float, y: float, *, validate: bool = True) -> tuple[float, float]:
        x, y = float(x), float(y)
        sw, sh = self.screenshot_size
        if validate and not (0.0 <= x <= sw and 0.0 <= y <= sh):
            raise CoordinateError(
                f"screenshot coordinate ({x:g}, {y:g}) outside {sw:g}x{sh:g} screenshot"
            )
        nx, ny = self._unrotate(x / sw, y / sh)
        ww, wh = self.screen_size
        return self.origin[0] + nx * ww, self.origin[1] + ny * wh

    def screen_to_screenshot(self, x: float, y: float, *, validate: bool = True) -> tuple[float, float]:
        x, y = float(x), float(y)
        ww, wh = self.screen_size
        ox, oy = self.origin
        if validate and not (ox <= x <= ox + ww and oy <= y <= oy + wh):
            raise CoordinateError(
                f"screen coordinate ({x:g}, {y:g}) outside "
                f"[{ox:g},{ox + ww:g}]x[{oy:g},{oy + wh:g}]"
            )
        nx = (x - ox) / ww
        ny = (y - oy) / wh
        sx, sy = self._rotate(nx, ny)
        sw, sh = self.screenshot_size
        return sx * sw, sy * sh

    def screenshot_to_screen_int(self, x: float, y: float, *, validate: bool = True) -> tuple[int, int]:
        sx, sy = self.screenshot_to_screen(x, y, validate=validate)
        ww, wh = self.screen_size
        ox, oy = self.origin
        # pyautogui accepts the right/bottom edge, but clamping to the last
        # addressable pixel keeps click targets on-screen.
        cx = min(ox + ww - 1.0, max(ox, round(sx)))
        cy = min(oy + wh - 1.0, max(oy, round(sy)))
        return int(cx), int(cy)

    def screen_to_screenshot_int(self, x: float, y: float, *, validate: bool = True) -> tuple[int, int]:
        sx, sy = self.screen_to_screenshot(x, y, validate=validate)
        sw, sh = self.screenshot_size
        cx = min(sw - 1.0, max(0.0, round(sx)))
        cy = min(sh - 1.0, max(0.0, round(sy)))
        return int(cx), int(cy)

    def to_dict(self) -> dict[str, Any]:
        return self.transform.to_dict()

    def __repr__(self) -> str:
        return (f"CoordinateMapper(screenshot={self.screenshot_size}, screen={self.screen_size}, "
                f"origin={self.origin}, rotation={self.rotation})")


# ---------------------------------------------------------------------------
# BaseComputer
# ---------------------------------------------------------------------------

class BaseComputer(ComputerInterface):
    """Common lifecycle, coordinate, timeout/cancel and logging plumbing."""

    def __init__(self, device: Device, capabilities: Iterable[Capability] | None = None, *,
                 event_bus: EventBus | None = None,
                 logger: logging.Logger | None = None,
                 default_timeout: float | None = None):
        self._device = device
        self._capabilities = list(capabilities or [])
        self._lifecycle = Lifecycle(device.id)
        self._events = event_bus if event_bus is not None else get_event_bus()
        self._logger = logger if logger is not None else get_logger(f"computer.{device.platform}")
        self._default_timeout = None if default_timeout is None else float(default_timeout)
        if self._default_timeout is not None and self._default_timeout < 0:
            raise ValueError("default_timeout must be >= 0")
        self._lock = threading.RLock()
        self._execution_lock = threading.RLock()
        self._token_lock = threading.Lock()
        self._active_token: Any = None
        self._inflight: threading.Thread | None = None
        self._inflight_lock = threading.Lock()
        self._coord_mapper: CoordinateMapper | None = None
        self._last_screenshot: Screenshot | None = None
        self._shot_version = 0
        self._metrics: dict[str, int] = {
            "actions": 0, "ok": 0, "failed": 0, "timeout": 0, "cancelled": 0,
        }

    #: Interface methods every concrete backend must implement explicitly.
    INTERFACE_METHODS = (
        "get_screenshot", "click", "double_click", "move", "drag",
        "type_text", "press_key", "scroll", "get_capabilities",
    )

    @classmethod
    def verification_info(cls) -> dict[str, Any]:
        """Machine-readable platform verification status (additive Phase 5 API).

        ``methods`` records where each interface method is defined; a value of
        ``"explicit"`` means the concrete backend overrides it directly
        (``"inherited"`` still satisfies the ABC but is reported honestly).
        """
        methods = {}
        for method_name in cls.INTERFACE_METHODS:
            if method_name in cls.__dict__:
                methods[method_name] = "explicit"
            elif callable(getattr(cls, method_name, None)):
                methods[method_name] = "inherited"
            else:
                methods[method_name] = "missing"
        return {
            "platform": str(getattr(cls, "platform_name", "unknown")),
            "status": str(getattr(cls, "verification_status", "NOT_VERIFIED")),
            "reason": str(getattr(cls, "verification_reason", "") or ""),
            "capture_backend": str(getattr(cls, "capture_backend", "mss")),
            "input_backend": str(getattr(cls, "input_backend", "pyautogui")),
            "abstract": bool(getattr(cls, "__abstractmethods__", frozenset())),
            "methods": methods,
        }

    # ---- identity ------------------------------------------------------
    @property
    def name(self) -> str:
        return self._device.name or type(self).__name__

    @property
    def platform(self) -> str:
        return self._device.platform

    @property
    def device(self) -> Device:
        return self._device

    @property
    def connected(self) -> bool:
        return self._lifecycle.state is LifecycleState.READY

    @property
    def lifecycle(self) -> Lifecycle:
        return self._lifecycle

    @property
    def event_bus(self) -> EventBus:
        return self._events

    @property
    def logger(self) -> logging.Logger:
        return self._logger

    @property
    def metrics(self) -> dict[str, int]:
        return dict(self._metrics)

    @property
    def last_screenshot(self) -> Screenshot | None:
        return self._last_screenshot

    @property
    def coordinate_mapper(self) -> CoordinateMapper | None:
        return self._coord_mapper

    # ---- lifecycle -----------------------------------------------------
    def connect(self) -> None:
        with self._lock:
            state = self._lifecycle.state
            if state is LifecycleState.READY:
                return
            if state in (LifecycleState.CONNECTING, LifecycleState.DISCONNECTING):
                raise LifecycleError(f"{self.name}: cannot connect while {state.value}")
            self._lifecycle.transition_to(LifecycleState.CONNECTING, reason="connect")
            try:
                self._connect_impl()
            except Exception as exc:  # noqa: BLE001 - normalize backend errors
                self._lifecycle.transition_to(LifecycleState.FAILED, reason="connect", error=exc)
                self._logger.exception("connect failed device=%s platform=%s", self._device.id, self.platform)
                raise ComputerConnectionError(f"{self.name}: connect failed: {exc}") from exc
            self._lifecycle.transition_to(LifecycleState.READY, reason="connect")
        self._logger.info("connected device=%s platform=%s backend=%s",
                          self._device.id, self.platform, type(self).__name__)
        self._events.emit(Events.COMPUTER_CONNECTED,
                          {"name": self.name, "platform": self.platform, "device": self._device.id},
                          source=f"computer:{self._device.id}")

    def disconnect(self) -> None:
        with self._lock:
            state = self._lifecycle.state
            if state in (LifecycleState.CREATED, LifecycleState.STOPPED):
                return
            if state is LifecycleState.FAILED:
                self._lifecycle.transition_to(LifecycleState.STOPPED, reason="disconnect")
                return
            if state is LifecycleState.CONNECTING:
                raise LifecycleError(f"{self.name}: cannot disconnect while connecting")
            self._lifecycle.transition_to(LifecycleState.DISCONNECTING, reason="disconnect")
            try:
                self._disconnect_impl()
            except Exception as exc:  # noqa: BLE001
                self._lifecycle.transition_to(LifecycleState.FAILED, reason="disconnect", error=exc)
                self._logger.exception("disconnect failed device=%s", self._device.id)
                raise ComputerConnectionError(f"{self.name}: disconnect failed: {exc}") from exc
            self._lifecycle.transition_to(LifecycleState.STOPPED, reason="disconnect")
        self._logger.info("disconnected device=%s platform=%s", self._device.id, self.platform)
        self._events.emit(Events.COMPUTER_DISCONNECTED,
                          {"name": self.name, "platform": self.platform, "device": self._device.id},
                          source=f"computer:{self._device.id}")

    def _ensure_connected(self) -> None:
        state = self._lifecycle.state
        if state is LifecycleState.READY:
            return
        if state in (LifecycleState.CONNECTING, LifecycleState.DISCONNECTING):
            raise LifecycleError(f"{self.name}: backend is {state.value}")
        self.connect()

    # ---- backend hooks -------------------------------------------------
    def _connect_impl(self) -> None:
        """Backend-specific connect. Default: no-op."""

    def _disconnect_impl(self) -> None:
        """Backend-specific disconnect. Default: no-op."""

    @abstractmethod
    def get_screenshot(self, *, region: tuple[float, float, float, float] | None = None,
                       save_path: str | None = None) -> Screenshot:
        """Capture a frame; implemented by concrete backends."""

    @abstractmethod
    def _perform(self, action: Action) -> Any:
        """Execute one action and return backend output (string, list, ...)."""

    # ---- coordinate conversion ----------------------------------------
    def set_coordinate_mapping(self, *, screenshot_size: tuple[float, float],
                               screen_size: tuple[float, float],
                               origin: tuple[float, float] = (0.0, 0.0),
                               rotation: int = 0,
                               dpi_scale: float = 1.0) -> CoordinateMapper:
        """Install a mapping between the latest screenshot and screen pixels."""
        mapper = CoordinateMapper(
            screenshot_size=screenshot_size,
            screen_size=screen_size,
            origin=origin,
            rotation=rotation,
            dpi_scale=dpi_scale,
        )
        self._coord_mapper = mapper
        self._logger.debug("coordinate mapping installed screenshot=%s screen=%s origin=%s rotation=%s",
                           screenshot_size, screen_size, origin, rotation)
        return mapper

    def _ensure_coordinate_mapping(self) -> CoordinateMapper:
        if self._coord_mapper is None:
            raise CoordinateError(
                "no coordinate mapping is installed; call get_screenshot() or "
                "set_coordinate_mapping() before using screenshot coordinates"
            )
        return self._coord_mapper

    def screenshot_to_screen(self, x: float, y: float, *, rounded: bool = True) -> tuple[float, float] | tuple[int, int]:
        """Map a screenshot pixel to a screen/input pixel."""
        mapper = self._ensure_coordinate_mapping()
        if rounded:
            return mapper.screenshot_to_screen_int(x, y)
        return mapper.screenshot_to_screen(x, y)

    def screen_to_screenshot(self, x: float, y: float, *, rounded: bool = True) -> tuple[float, float] | tuple[int, int]:
        """Map a screen/input pixel back to screenshot pixels."""
        mapper = self._ensure_coordinate_mapping()
        if rounded:
            return mapper.screen_to_screenshot_int(x, y)
        return mapper.screen_to_screenshot(x, y)

    # Common aliases used by callers that prefer longer names.
    to_screen_coordinates = screenshot_to_screen
    to_screenshot_coordinates = screen_to_screenshot

    # ---- action API ----------------------------------------------------
    def click(self, x: float, y: float, *, button: str = "left", count: int = 1,
              hold_keys: str | None = None, timeout: float | None = None,
              cancel_token: Any = None) -> ActionResult:
        return self._execute(Action("click", {"x": x, "y": y, "button": button,
                                              "count": count, "hold_keys": hold_keys},
                                    timeout=timeout, cancel_token=cancel_token))

    def double_click(self, x: float, y: float, *, button: str = "left",
                     hold_keys: str | None = None, timeout: float | None = None,
                     cancel_token: Any = None) -> ActionResult:
        return self._execute(Action("double_click", {"x": x, "y": y, "button": button,
                                                     "hold_keys": hold_keys},
                                    timeout=timeout, cancel_token=cancel_token))

    def move(self, x: float, y: float, *, timeout: float | None = None,
             cancel_token: Any = None) -> ActionResult:
        return self._execute(Action("move", {"x": x, "y": y},
                                    timeout=timeout, cancel_token=cancel_token))

    def drag(self, start: PointLike, end: PointLike, *, button: str = "left",
             hold_keys: str | None = None, timeout: float | None = None,
             cancel_token: Any = None) -> ActionResult:
        return self._execute(Action("drag", {"start": list(start), "end": list(end),
                                             "button": button, "hold_keys": hold_keys},
                                    timeout=timeout, cancel_token=cancel_token))

    def type_text(self, text: str, *, timeout: float | None = None,
                  cancel_token: Any = None) -> ActionResult:
        return self._execute(Action("type_text", {"text": text},
                                    timeout=timeout, cancel_token=cancel_token))

    def press_key(self, keys: str, *, repeat: int = 1, timeout: float | None = None,
                  cancel_token: Any = None) -> ActionResult:
        return self._execute(Action("press_key", {"keys": keys, "repeat": repeat},
                                    timeout=timeout, cancel_token=cancel_token))

    def scroll(self, direction: str, amount: int = 3, *, x: float | None = None,
               y: float | None = None, hold_keys: str | None = None,
               timeout: float | None = None, cancel_token: Any = None) -> ActionResult:
        return self._execute(Action("scroll", {"direction": direction, "amount": amount,
                                               "x": x, "y": y, "hold_keys": hold_keys},
                                    timeout=timeout, cancel_token=cancel_token))

    def get_capabilities(self) -> list[Capability]:
        return list(self._capabilities)

    # ---- convenience / cancellation ------------------------------------
    def new_cancellation_token(self) -> CancellationToken:
        return CancellationToken()

    def cancel_active_action(self, reason: str = "cancelled by caller") -> bool:
        """Cancel the action currently running (best effort).

        Returns ``True`` when a token was active.  Backends observe the token
        cooperatively between primitive steps; a blocking OS call can only be
        interrupted once it returns.
        """
        token = self._get_active_token()
        if token is None:
            return False
        cancel = getattr(token, "cancel", None)
        if callable(cancel):
            cancel(reason)
            return True
        setter = getattr(token, "set", None)
        if callable(setter):
            setter()
            return True
        return False

    def _check_cancelled(self, action: str = "") -> None:
        """Raise :class:`ActionCancelledError` if the current action was cancelled.

        Backends call this between primitive steps so cancellation is
        cooperative and never leaves a modifier key held down.
        """
        token = self._get_active_token()
        if _token_cancelled(token):
            reason = getattr(token, "reason", "")
            message = f"action {action!r} cancelled" if action else "action cancelled"
            raise ActionCancelledError(message, details={"reason": reason or "cancelled"})

    def _get_active_token(self) -> Any:
        with self._token_lock:
            return self._active_token

    def _set_active_token(self, token: Any) -> None:
        with self._token_lock:
            self._active_token = token

    def execute(self, action: Action, *, cancel_token: Any = None,
                timeout: float | None = None) -> ActionResult:
        """Execute an :class:`Action` with timeout/cancellation support."""
        if not isinstance(action, Action):
            raise TypeError("execute() expects a core.models.Action")
        token = action.cancel_token if cancel_token is None else cancel_token
        effective_timeout = action.timeout if timeout is None else timeout
        return self._execute(action, cancel_token=token, timeout=effective_timeout)

    # ---- execution -----------------------------------------------------
    def _execute(self, action: Action, *, cancel_token: Any = None,
                 timeout: float | None = None) -> ActionResult:
        started_perf = time.perf_counter()
        started_wall = time.time()
        token = cancel_token if cancel_token is not None else action.cancel_token
        if timeout is None:
            timeout = self._default_timeout
        if timeout is not None:
            try:
                timeout = float(timeout)
            except (TypeError, ValueError):
                return self._complete(
                    action, started_perf=started_perf, started_wall=started_wall,
                    error=f"ValueError: timeout must be a number, got {timeout!r}",
                    status="failed",
                )
            if timeout < 0:
                return self._complete(
                    action, started_perf=started_perf, started_wall=started_wall,
                    error=f"ValueError: timeout must be >= 0, got {timeout}",
                    status="failed",
                )

        with self._execution_lock:
            with self._inflight_lock:
                inflight = self._inflight
            if inflight is not None and inflight.is_alive():
                return self._complete(
                    action, started_perf=started_perf, started_wall=started_wall,
                    error="ComputerError: previous action is still running; "
                          "refusing to overlap input operations",
                    status="failed",
                )
            if _token_cancelled(token):
                self._set_active_token(None)
                return self._complete(
                    action, started_perf=started_perf, started_wall=started_wall,
                    error="ActionCancelledError: action cancelled before execution",
                    status="cancelled", cancelled=True,
                )

            try:
                self._ensure_connected()
            except Exception as exc:  # noqa: BLE001
                return self._complete(
                    action, started_perf=started_perf, started_wall=started_wall,
                    error=f"{type(exc).__name__}: {exc}", status="failed", exc_info=True,
                )

            try:
                if timeout is None:
                    self._set_active_token(token)
                    try:
                        output = self._perform(action)
                    finally:
                        self._set_active_token(None)
                else:
                    output = self._perform_with_timeout(action, token, timeout)
                return self._complete(
                    action, started_perf=started_perf, started_wall=started_wall,
                    output=output, status="ok",
                )
            except ActionCancelledError as exc:
                return self._complete(
                    action, started_perf=started_perf, started_wall=started_wall,
                    error=f"ActionCancelledError: {exc}", status="cancelled",
                    cancelled=True, metadata=dict(exc.details or {}),
                )
            except ActionTimeoutError as exc:
                return self._complete(
                    action, started_perf=started_perf, started_wall=started_wall,
                    error=f"ActionTimeoutError: {exc}", status="timeout",
                    timed_out=True, metadata=dict(exc.details or {}),
                )
            except Exception as exc:  # noqa: BLE001 - structured failure, never crash callers
                return self._complete(
                    action, started_perf=started_perf, started_wall=started_wall,
                    error=f"{type(exc).__name__}: {exc}", status="failed", exc_info=True,
                )

    def _perform_with_timeout(self, action: Action, token: Any, timeout: float) -> Any:
        """Run ``_perform`` in a daemon worker and enforce a wall-clock budget."""
        bridge = CancellationToken(parent=token)
        done = threading.Event()
        box: dict[str, Any] = {}

        def runner() -> None:
            self._set_active_token(bridge)
            try:
                box["output"] = self._perform(action)
            except BaseException as exc:  # noqa: BLE001 - re-raised in caller
                box["error"] = exc
            finally:
                self._set_active_token(None)
                with self._inflight_lock:
                    if self._inflight is thread:
                        self._inflight = None
                done.set()

        thread = threading.Thread(
            target=runner,
            name=f"computer-action-{action.name}",
            daemon=True,
        )
        thread.start()
        deadline = time.monotonic() + float(timeout)
        while not done.is_set():
            if _token_cancelled(token):
                bridge.cancel("cancelled by caller")
                with self._inflight_lock:
                    self._inflight = thread
                raise ActionCancelledError(
                    f"action {action.name!r} cancelled while running",
                    details={"status": "cancelled"},
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # The worker cannot be killed safely; signal cooperative
                # cancellation and report the timeout immediately.
                bridge.cancel("timeout")
                with self._inflight_lock:
                    self._inflight = thread
                raise ActionTimeoutError(
                    f"action {action.name!r} exceeded timeout of {timeout:g}s",
                    details={"timeout": float(timeout), "status": "timeout"},
                )
            done.wait(min(0.01, max(0.0001, remaining)))
        thread.join(0)
        if "error" in box:
            raise box["error"]
        return box.get("output")

    # ---- screenshots ---------------------------------------------------
    def _publish_screenshot(self, image: Any, *, screen_size: tuple[float, float],
                            screen_origin: tuple[float, float] = (0.0, 0.0),
                            screen_id: str | None = None,
                            rotation: int = 0,
                            dpi_scale: float = 1.0,
                            save_path: str | None = None,
                            metadata: dict[str, Any] | None = None,
                            region: BBox | None = None) -> Screenshot:
        """Persist mapping/version/events for a captured PIL image."""
        if save_path:
            image.save(save_path)
        width = int(getattr(image, "width", 0))
        height = int(getattr(image, "height", 0))
        if not width or not height:
            size = getattr(image, "size", (0, 0))
            width, height = int(size[0]), int(size[1])
        self._shot_version += 1
        shot = Screenshot(
            image=image,
            width=width,
            height=height,
            version=self._shot_version,
            captured_at=time.time(),
            coordinate_space=CoordinateSpace.SCREENSHOT_PIXEL,
            region=region,
            device_id=self._device.id,
            screen_id=screen_id,
            metadata=dict(metadata or {}),
        )
        self._last_screenshot = shot
        self.set_coordinate_mapping(
            screenshot_size=(width, height),
            screen_size=screen_size,
            origin=screen_origin,
            rotation=rotation,
            dpi_scale=dpi_scale,
        )
        self._logger.info(
            "screenshot device=%s version=%s size=%sx%s screen=%s origin=%s rotation=%s",
            self._device.id, shot.version, width, height, screen_size, screen_origin, rotation,
        )
        self._events.emit(Events.SCREENSHOT_CAPTURED, shot.to_dict(),
                          source=f"computer:{self._device.id}")
        return shot

    # ---- result/log helpers -------------------------------------------
    def _complete(self, action: Action, *, started_perf: float, started_wall: float,
                  output: Any = None, error: str | None = None,
                  status: str = "ok", cancelled: bool = False, timed_out: bool = False,
                  metadata: dict[str, Any] | None = None,
                  exc_info: bool = False) -> ActionResult:
        duration_ms = (time.perf_counter() - started_perf) * 1000.0
        result_metadata = dict(metadata or {})
        # Actions are expressed in the coordinate space of the latest
        # screenshot; expose that version so callers can detect stale actions.
        if self._last_screenshot is not None:
            result_metadata.setdefault("screenshot_version", self._last_screenshot.version)
        result = ActionResult(
            action=action,
            ok=(status == "ok"),
            output=output,
            error=error,
            duration_ms=duration_ms,
            cancelled=cancelled,
            timed_out=timed_out,
            metadata=result_metadata,
        )
        self._metrics["actions"] += 1
        if status == "ok":
            self._metrics["ok"] += 1
        elif status == "timeout":
            self._metrics["timeout"] += 1
        elif status == "cancelled":
            self._metrics["cancelled"] += 1
        else:
            self._metrics["failed"] += 1
        self._log_result(action, result, status=status, started_wall=started_wall,
                         exc_info=exc_info)
        event = {
            "ok": Events.ACTION_EXECUTED,
            "cancelled": Events.ACTION_CANCELLED,
            "timeout": Events.ACTION_TIMEOUT,
        }.get(status, Events.ACTION_FAILED)
        payload = result.to_dict()
        payload["status"] = status
        payload["device_id"] = self._device.id
        self._events.emit(event, payload, source=f"computer:{self._device.id}")
        return result

    def _log_result(self, action: Action, result: ActionResult, *, status: str,
                    started_wall: float, exc_info: bool = False) -> None:
        timestamp = datetime.fromtimestamp(started_wall, tz=timezone.utc).isoformat()
        payload = {
            "timestamp": timestamp,
            "action": action.name,
            "parameters": action.arguments,
            "ok": result.ok,
            "status": status,
            "duration_ms": round(result.duration_ms, 3),
            "error": result.error,
            "cancelled": result.cancelled,
            "timed_out": result.timed_out,
            "device": self._device.id,
            "platform": self.platform,
        }
        # ASCII-only JSON keeps console logging safe on legacy code pages.
        message = json.dumps(payload, ensure_ascii=True, default=str, separators=(",", ":"))
        extra = {
            "computer": self._device.id,
            "duration_ms": round(result.duration_ms, 3),
            "event": f"computer.action.{status}",
            "action": action.name,
            "action_ts": timestamp,
            "parameters": action.arguments,
            "ok": result.ok,
            "cancelled": result.cancelled,
            "timed_out": result.timed_out,
        }
        if status == "ok":
            self._logger.info(message, extra=extra)
        elif status in ("timeout", "cancelled"):
            self._logger.warning(message, extra=extra)
        else:
            self._logger.error(message, extra=extra, exc_info=exc_info)


__all__ = ["CancellationToken", "CoordinateMapper", "BaseComputer"]
