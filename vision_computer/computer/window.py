#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""computer.window —— platform-neutral window records and window manager.

The concrete backends live in ``computer/windows.py``, ``computer/macos.py``
and ``computer/linux.py``.  ``computer_windows.py`` re-exports everything here
for backward compatibility.
"""
from __future__ import annotations

import shutil
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

from vision_computer.core.errors import WindowError


@dataclass
class WindowInfo:
    id: int | str
    title: str
    app: str
    x: int
    y: int
    w: int
    h: int
    minimized: bool = False
    foreground: bool = False

    def rect(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.x + self.w, self.y + self.h

    def to_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "app": self.app, "width": self.w, "height": self.h,
                "minimized": self.minimized, "active": self.foreground}


class WindowBackend(ABC):
    """Contract implemented by WinBackend/MacBackend/LinuxBackend."""

    name = "window"

    @abstractmethod
    def list_windows(self) -> list[WindowInfo]:
        ...

    @abstractmethod
    def get(self, wid) -> WindowInfo | None:
        ...

    @abstractmethod
    def focus(self, w: WindowInfo) -> None:
        ...


def get_backend():
    """Return ``(backend, None)`` for the current platform, or ``(None, reason)``."""
    try:
        if sys.platform.startswith("win"):
            from vision_computer.computer.windows import WinBackend
            return WinBackend(), None
        if sys.platform == "darwin":
            from vision_computer.computer.macos import MacBackend
            return MacBackend(), None
        from vision_computer.computer.linux import LinuxBackend
        return LinuxBackend(), None
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"


class WindowManager:
    def __init__(self, backend, settle_timeout: float = 1.5):
        self.b = backend
        self.settle_timeout = settle_timeout

    def listing(self) -> list[WindowInfo]:
        return self.b.list_windows()

    def find(self, query: str) -> WindowInfo:
        """Find by window ID (digits), exact title/app, then substring.

        Multiple matches within one app choose the topmost; matches across
        different apps raise with candidates.
        """
        q = str(query).strip()
        if not q:
            raise WindowError("窗口名不能为空")
        wins = self.listing()
        if q.isdigit():
            for w in wins:
                if str(w.id) == q:
                    return w
        ql = q.lower()
        exact = [w for w in wins if w.title.lower() == ql or w.app.lower() == ql]
        hits = exact or [w for w in wins if ql in w.title.lower() or ql in w.app.lower()]
        if not hits:
            raise WindowError(f"找不到窗口 {q!r}。当前窗口: {[w.title for w in wins][:15]}。先用 list_windows 看看。")
        if len(hits) > 1:
            apps = {w.app.lower() for w in hits}
            if len(apps) > 1:
                cands = [f"{w.title!r}(软件 {w.app},id {w.id})" for w in hits[:8]]
                raise WindowError(f"{q!r} 匹配到多个不同软件的窗口,请说得更具体或用 id: {'; '.join(cands)}")
        return hits[0]

    def bring_to_front(self, w: WindowInfo) -> WindowInfo:
        """Focus the window and wait until it is foreground and rect-stable."""
        self.b.focus(w)
        deadline = time.time() + self.settle_timeout
        last = None
        while True:
            cur = self.b.get(w.id)
            if cur is None:
                raise WindowError("窗口在切换过程中消失了")
            if cur.foreground and not cur.minimized and last is not None and cur.rect() == last:
                return cur
            last = cur.rect()
            if time.time() >= deadline:
                if not cur.foreground:
                    raise WindowError("系统拒绝把这个窗口切到前台(可能是权限:要操作管理员窗口,服务也要以管理员运行)。")
                if cur.minimized:
                    raise WindowError("窗口仍处于最小化状态")
                return cur
            time.sleep(0.08)


# ``shutil`` is kept as a module-level import for backends that re-export it
# historically (computer_windows.shutil existed).  Do not remove without a
# compatibility review.
__all__ = ["WindowInfo", "WindowError", "WindowBackend", "WindowManager", "get_backend", "shutil"]
