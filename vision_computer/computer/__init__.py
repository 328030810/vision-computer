#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""computer —— ComputerInterface implementations and the platform selector.

Importing this package is cheap: platform adapters are imported lazily by
:func:`get_computer` / :func:`register_backends`, so ``import computer`` does not
require mss/pyautogui (only :mod:`computer.window` is eagerly imported).
"""
from __future__ import annotations

import os
import sys
from typing import Any

from vision_computer.core.errors import ComputerConnectionError
from vision_computer.interfaces.computer import ComputerInterface

from vision_computer.computer.base import BaseComputer
from vision_computer.computer.window import WindowBackend, WindowError, WindowInfo, WindowManager, get_backend


def _family(platform_name: str | None = None) -> str:
    text = (platform_name or sys.platform).lower()
    if text.startswith("win"):
        return "windows"
    if text in ("darwin", "macos", "mac", "osx") or text.startswith("mac"):
        return "macos"
    if text.startswith("android"):
        return "android"
    return "linux"


def get_computer(platform_name: str | None = None, **kwargs: Any) -> ComputerInterface:
    """Create the Computer backend for the current (or requested) platform.

    Parameters are forwarded to the platform class:
    ``max_edge``, ``jpeg_quality``, ``save_dir``, ``delay``, ``dry_run``, ...

    ``platform_name="auto"`` (or ``None``) selects the current platform.
    """
    requested = str(platform_name or "auto").strip().lower()
    family = _family(None) if requested in ("", "auto") else _family(platform_name)
    if family == "windows":
        from vision_computer.computer.windows import WindowsComputer
        return WindowsComputer(**kwargs)
    if family == "macos":
        from vision_computer.computer.macos import MacOSComputer
        return MacOSComputer(**kwargs)
    if family == "android":
        # Phase 5 evaluation: the object reports NOT IMPLEMENTED explicitly;
        # connect()/actions raise ComputerConnectionError with the reason.
        from vision_computer.computer.android import AndroidComputer
        return AndroidComputer(**kwargs)
    # Native Wayland has no input/capture backend in Phase 2.  Detect it before
    # importing the X11 adapter (pyautogui otherwise fails at import time with
    # an opaque DISPLAY error).  XWayland sessions keep DISPLAY set and proceed.
    if (os.environ.get("XDG_SESSION_TYPE", "").strip().lower() == "wayland"
            or os.environ.get("WAYLAND_DISPLAY")) and not os.environ.get("DISPLAY"):
        raise ComputerConnectionError(
            "native Wayland is NOT IMPLEMENTED by the Computer Engine; "
            "use an X11/XWayland session (DISPLAY is unset)"
        )
    from vision_computer.computer.linux import LinuxComputer
    return LinuxComputer(**kwargs)


def register_backends(registry=None):
    """Register Windows/macOS/Linux Computer backends (idempotent).

    The executor factory, global input configuration and fail-safe exception
    all come from ``computer.desktop`` so the tool layer never needs to import
    pyautogui directly.
    """
    from vision_computer.runtime.computer_registry import ComputerBackend, computer_registry

    registry = registry if registry is not None else computer_registry
    from vision_computer.computer.desktop import PyAutoGUIExecutor, configure_pyautogui, pyautogui
    from vision_computer.computer.linux import LinuxComputer
    from vision_computer.computer.macos import MacOSComputer
    from vision_computer.computer.windows import WindowsComputer

    entries = [
        ComputerBackend(
            name="windows", factory=WindowsComputer, platforms=("windows",), priority=30,
            executor_factory=PyAutoGUIExecutor, configure_input=configure_pyautogui,
            failsafe_exception=pyautogui.FailSafeException,
            metadata={"display": "rust-in-process", "input": "pyautogui", "window": "win32"},
        ),
        ComputerBackend(
            name="macos", factory=MacOSComputer, platforms=("macos",), priority=20,
            executor_factory=PyAutoGUIExecutor, configure_input=configure_pyautogui,
            failsafe_exception=pyautogui.FailSafeException,
            metadata={"display": "mss", "input": "pyautogui", "window": "quartz"},
        ),
        ComputerBackend(
            name="linux", factory=LinuxComputer, platforms=("linux",), priority=10,
            executor_factory=PyAutoGUIExecutor, configure_input=configure_pyautogui,
            failsafe_exception=pyautogui.FailSafeException,
            metadata={"display": "mss-x11", "input": "pyautogui", "window": "wmctrl"},
        ),
    ]
    for entry in entries:
        if not registry.contains(entry.name):
            registry.register(entry)
    return registry


__all__ = [
    "ComputerInterface",
    "BaseComputer",
    "WindowBackend",
    "WindowInfo",
    "WindowError",
    "WindowManager",
    "get_backend",
    "get_computer",
    "register_backends",
]
