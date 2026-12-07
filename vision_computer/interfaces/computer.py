#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""interfaces.computer —— the Computer port.

A Computer is the *act* side of the framework: capture pixels, move the
pointer, type, press keys and scroll.  It knows nothing about locating
templates, plugins, MCP, or any model SDK.

Coordinates
-----------
All coordinates accepted by this interface are pixels in the coordinate space
of the most recent :class:`core.models.Screenshot` returned by
:meth:`ComputerInterface.get_screenshot` (origin top-left).  Implementations
map them to physical device coordinates internally.  Callers that use
``norm1000`` must convert before calling the interface.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from vision_computer.core.models import Action, ActionResult, Capability, Device, Screenshot

PointLike = tuple[float, float]


class ComputerInterface(ABC):
    """Abstract base class for every Computer backend (Windows/macOS/Linux/...)."""

    # ---- identity ------------------------------------------------------
    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable backend name, e.g. ``"windows-pyautogui"``."""

    @property
    @abstractmethod
    def platform(self) -> str:
        """Platform identifier: ``windows``, ``macos``, ``linux``, ..."""

    @property
    @abstractmethod
    def device(self) -> Device:
        """The device description (screens, capabilities, metadata)."""

    @property
    @abstractmethod
    def connected(self) -> bool:
        """Whether :meth:`connect` has completed and actions are allowed."""

    # ---- lifecycle -----------------------------------------------------
    @abstractmethod
    def connect(self) -> None:
        """Establish the backend (DPI setup, permissions, session).

        Must be idempotent.  Raises :class:`core.errors.ComputerConnectionError`
        when the backend cannot be initialised.
        """

    @abstractmethod
    def disconnect(self) -> None:
        """Release backend resources. Must be idempotent."""

    def __enter__(self) -> "ComputerInterface":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.disconnect()

    # ---- capture -------------------------------------------------------
    @abstractmethod
    def get_screenshot(self, *, region: tuple[float, float, float, float] | None = None,
                       save_path: str | None = None) -> Screenshot:
        """Capture the current view and return a versioned :class:`Screenshot`.

        Parameters
        ----------
        region:
            Optional ``(x0, y0, x1, y1)`` in screen coordinates.  ``None`` keeps
            the backend's current view (normally the full primary display).
        save_path:
            Optional path; when given the implementation may persist the frame.

        Raises
        ------
        ComputerConnectionError
            If the backend is not usable.
        ComputerError
            If capture fails (permissions, display unavailable, ...).
        """

    # ---- pointer -------------------------------------------------------
    @abstractmethod
    def click(self, x: float, y: float, *, button: str = "left", count: int = 1,
              hold_keys: str | None = None) -> ActionResult:
        """Move to ``(x, y)`` and click ``count`` times with ``button``.

        ``hold_keys`` is an optional pyautogui-style combo (``"ctrl+shift"``)
        held for the duration of the click.  Invalid buttons/counts raise
        :class:`core.errors.ComputerError` (or are returned as a failed
        :class:`ActionResult` by :class:`computer.base.BaseComputer`).
        """

    @abstractmethod
    def double_click(self, x: float, y: float, *, button: str = "left",
                     hold_keys: str | None = None) -> ActionResult:
        """Move to ``(x, y)`` and double-click."""

    @abstractmethod
    def move(self, x: float, y: float) -> ActionResult:
        """Move the pointer to ``(x, y)`` without clicking."""

    @abstractmethod
    def drag(self, start: PointLike, end: PointLike, *, button: str = "left",
             hold_keys: str | None = None) -> ActionResult:
        """Press ``button`` at ``start``, drag to ``end`` and release."""

    # ---- keyboard ------------------------------------------------------
    @abstractmethod
    def type_text(self, text: str) -> ActionResult:
        """Type ``text`` at the current keyboard focus.

        Implementations may use the clipboard for non-ASCII text.
        """

    @abstractmethod
    def press_key(self, keys: str, *, repeat: int = 1) -> ActionResult:
        """Press a key or key combination (``"enter"``, ``"ctrl+c"``)."""

    # ---- wheel ---------------------------------------------------------
    @abstractmethod
    def scroll(self, direction: str, amount: int = 3, *, x: float | None = None,
               y: float | None = None, hold_keys: str | None = None) -> ActionResult:
        """Scroll ``direction`` (``up``/``down``/``left``/``right``)."""

    # ---- capabilities --------------------------------------------------
    @abstractmethod
    def get_capabilities(self) -> list[Capability]:
        """Return the capabilities this backend actually supports."""

    # ---- convenience ---------------------------------------------------
    def supports(self, capability: str) -> bool:
        """Whether ``capability`` is advertised as supported."""
        wanted = str(capability)
        return any(c.name == wanted and c.supported for c in self.get_capabilities())

    def execute(self, action: Action) -> ActionResult:
        """Execute a low-level :class:`Action` (advanced use).

        The default implementation dispatches to the named interface method.
        Backends may override it.
        """
        args = dict(action.arguments or {})
        dispatch = {
            "click": self.click,
            "double_click": self.double_click,
            "move": self.move,
            "drag": self.drag,
            "type_text": self.type_text,
            "press_key": self.press_key,
            "scroll": self.scroll,
        }
        method = dispatch.get(action.name)
        if method is None:
            return ActionResult(action=action, ok=False, error=f"unsupported action: {action.name}")
        try:
            return method(**args)
        except TypeError as exc:
            return ActionResult(action=action, ok=False, error=f"invalid arguments: {exc}")

    def __repr__(self) -> str:
        state = "connected" if self.connected else "disconnected"
        return f"<{type(self).__name__} name={self.name!r} platform={self.platform!r} {state}>"


__all__ = ["PointLike", "ComputerInterface"]
