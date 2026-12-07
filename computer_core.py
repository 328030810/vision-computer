#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""computer_core.py —— 兼容层 / compatibility shim(Phase 1)

原实现已迁移到:
    computer/desktop.py   PyAutoGUIScreen / PyAutoGUIExecutor / normalize_combo
    computer/windows.py   WindowsComputer(平台 ComputerInterface 实现)
    computer/macos.py     MacOSComputer
    computer/linux.py     LinuxComputer

旧名字全部保留,现有脚本 `from computer_core import Screen, Executor, ...` 不需要改。
新代码请用:
    from vision_computer.computer import get_computer
    computer = get_computer()          # 返回实现 ComputerInterface 的后端
    computer.connect(); computer.get_screenshot(); computer.click(...)

The legacy module path remains supported for the whole Phase 1 cycle; see
``compat.py`` for a warning-emitting accessor.
"""
from __future__ import annotations

# Standard-library names that the legacy module exposed as import side effects.
import base64  # noqa: F401
import io  # noqa: F401
import sys  # noqa: F401
import time  # noqa: F401
from contextlib import contextmanager  # noqa: F401
from pathlib import Path  # noqa: F401

# Re-export the legacy primitives exactly (same objects as the old module).
from vision_computer.computer.desktop import (  # noqa: F401
    IS_MAC,
    IS_WIN,
    KEY_ALIASES,
    READ_ONLY,
    SCROLL_UNIT,
    SUPER,
    DesktopComputer,
    Executor,
    Image,
    PyAutoGUIExecutor,
    PyAutoGUIScreen,
    Screen,
    configure_pyautogui,
    mss,
    normalize_combo,
    pyautogui,
    pyperclip,
)

# New architecture entry points (additive).
from vision_computer.computer import get_computer as create_computer  # noqa: F401
from vision_computer.core.models import Action, ActionResult, Capability, CoordinateSpace, Device, Screenshot  # noqa: F401
from vision_computer.interfaces.computer import ComputerInterface  # noqa: F401

default_computer = create_computer

__all__ = [
    "IS_MAC", "IS_WIN", "READ_ONLY", "SCROLL_UNIT", "SUPER", "KEY_ALIASES",
    "normalize_combo", "configure_pyautogui",
    "mss", "pyautogui", "pyperclip", "Image",
    "Screen", "Executor", "PyAutoGUIScreen", "PyAutoGUIExecutor", "DesktopComputer",
    "ComputerInterface", "create_computer", "default_computer",
    "Action", "ActionResult", "Capability", "CoordinateSpace", "Device", "Screenshot",
]
