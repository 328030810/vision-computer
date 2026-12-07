#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""computer_windows.py —— 兼容层 / compatibility shim(Phase 1)

原实现已迁移:
    computer/windows.py   WinBackend + WindowsComputer
    computer/macos.py     MacBackend   + MacOSComputer
    computer/linux.py     LinuxBackend + LinuxComputer
    computer/window.py    WindowInfo / WindowError / WindowManager / get_backend

旧名字全部保留,现有脚本 `from computer_windows import ...` 不需要改。
新代码请用 ``computer.get_computer()`` 或 ``computer.window``。
"""
from __future__ import annotations

from vision_computer.core.errors import WindowError
from vision_computer.computer.window import WindowBackend, WindowInfo, WindowManager, get_backend

__all__ = [
    "WindowInfo",
    "WindowError",
    "WindowBackend",
    "WindowManager",
    "get_backend",
    "WinBackend",
    "MacBackend",
    "LinuxBackend",
]


def __getattr__(name):
    """Lazily import platform window backends (keeps ``import computer_windows`` light)."""
    if name == "WinBackend":
        from vision_computer.computer.windows import WinBackend
        return WinBackend
    if name == "MacBackend":
        from vision_computer.computer.macos import MacBackend
        return MacBackend
    if name == "LinuxBackend":
        from vision_computer.computer.linux import LinuxBackend
        return LinuxBackend
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(__all__)
