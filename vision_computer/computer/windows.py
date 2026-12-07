#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""computer.windows —— Windows Computer + window backend.

``WinBackend`` is moved verbatim from ``computer_windows.py`` (ctypes
user32/dwmapi/kernel32).  ``WindowsComputer`` adapts the shared desktop
primitives to :class:`interfaces.computer.ComputerInterface`.
"""
from __future__ import annotations

import sys
from typing import Any

from vision_computer.core.errors import ComputerError, WindowError
from vision_computer.core.models import Capability, CapabilityName
from vision_computer.computer.desktop import DesktopComputer
from vision_computer.computer.window import WindowInfo, WindowManager

#: Result of the most recent :func:`enable_windows_dpi_awareness` call.
_DPI_AWARENESS: dict[str, str] | None = None


def query_process_dpi_awareness() -> str:
    """Return the process DPI awareness mode using real Win32 APIs.

    One of ``"unaware"``, ``"system"``, ``"per-monitor"``,
    ``"system-or-better"`` (fallback query) or ``"unknown"`` when the APIs are
    unavailable (non-Windows / restricted process).
    """
    try:
        import ctypes
        from ctypes import wintypes

        value = ctypes.c_int(-1)
        shcore = ctypes.windll.shcore
        shcore.GetProcessDpiAwareness.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(ctypes.c_int)]
        shcore.GetProcessDpiAwareness.restype = ctypes.c_long
        hr = shcore.GetProcessDpiAwareness(None, ctypes.byref(value))
        if hr == 0:
            return {0: "unaware", 1: "system", 2: "per-monitor"}.get(
                value.value, f"unknown({value.value})")
    except Exception:  # noqa: BLE001 - older Windows / non-Windows
        pass
    try:
        import ctypes

        return ("system-or-better" if ctypes.windll.user32.GetProcessDPIAware()
                else "unaware")
    except Exception:  # noqa: BLE001
        return "unknown"


def get_system_dpi() -> dict[str, Any]:
    """Query the real system DPI (physical pixels per logical inch).

    ``GetDpiForSystem`` is preferred (Windows 10 1607+); ``GetDeviceCaps``
    supplies per-axis values as a fallback/cross-check.  A value of 96 means
    100% scaling (``scale == 1.0``); 144 means 150%.
    """
    dpi_x = dpi_y = 96
    sources: list[str] = []
    try:
        import ctypes

        user32 = ctypes.windll.user32
        user32.GetDpiForSystem.restype = ctypes.c_uint
        value = int(user32.GetDpiForSystem())
        if value > 0:
            dpi_x = dpi_y = value
            sources.append("GetDpiForSystem")
    except Exception:  # noqa: BLE001 - pre-1607 Windows / non-Windows
        pass
    try:
        import ctypes

        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        hdc = user32.GetDC(0)
        try:
            gx = int(gdi32.GetDeviceCaps(hdc, 88))  # LOGPIXELSX
            gy = int(gdi32.GetDeviceCaps(hdc, 90))  # LOGPIXELSY
        finally:
            user32.ReleaseDC(0, hdc)
        if gx > 0:
            dpi_x = gx
        if gy > 0:
            dpi_y = gy
        sources.append("GetDeviceCaps")
    except Exception:  # noqa: BLE001
        pass
    return {
        "dpi_x": int(dpi_x),
        "dpi_y": int(dpi_y),
        "scale_x": float(dpi_x) / 96.0,
        "scale_y": float(dpi_y) / 96.0,
        "scale": float(dpi_x) / 96.0,
        "source": "+".join(sources) or "default-96",
        "awareness": query_process_dpi_awareness(),
    }


def logical_to_physical(x: float, y: float, *, dpi: float | None = None) -> tuple[float, float]:
    """Convert logical (DIP) coordinates to physical pixels.

    ``dpi`` defaults to the real system DPI.  The conversion is a pure ratio
    (``physical = logical * dpi / 96``) so it is invertible.
    """
    value = float(get_system_dpi()["dpi_x"] if dpi is None else dpi)
    if value <= 0:
        raise ValueError(f"dpi must be > 0, got {value!r}")
    scale = value / 96.0
    return float(x) * scale, float(y) * scale


def physical_to_logical(x: float, y: float, *, dpi: float | None = None) -> tuple[float, float]:
    """Convert physical pixels to logical (DIP) coordinates (inverse of above)."""
    value = float(get_system_dpi()["dpi_x"] if dpi is None else dpi)
    if value <= 0:
        raise ValueError(f"dpi must be > 0, got {value!r}")
    scale = value / 96.0
    return float(x) / scale, float(y) / scale


def enable_windows_dpi_awareness() -> dict[str, str]:
    """Make this process per-monitor DPI aware (idempotent, best effort).

    Without this, Windows virtualises coordinates: ``pyautogui.size()``
    returns logical pixels while mss captures physical pixels (or vice versa),
    and clicks land at the wrong place on scaled displays.  The desktop module
    already attempts this at import; doing it again in ``connect()`` covers
    embedders that changed awareness earlier.

    Returns ``{"mechanism": ..., "awareness": ...}`` where ``mechanism`` is the
    first API that reported success and ``awareness`` is the *actual* process
    mode re-queried afterwards (an earlier caller may already have set it).
    """
    global _DPI_AWARENESS
    if _DPI_AWARENESS is not None:
        return dict(_DPI_AWARENESS)
    mechanism = ""
    try:
        import ctypes

        try:
            # PROCESS_PER_MONITOR_DPI_AWARE_V2 (Windows 10 1703+)
            if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                mechanism = "per-monitor-v2"
        except Exception:  # noqa: BLE001 - fall through to older APIs
            pass
        if not mechanism:
            try:
                if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
                    mechanism = "per-monitor"
            except Exception:  # noqa: BLE001
                pass
        if not mechanism:
            try:
                if ctypes.windll.user32.SetProcessDPIAware():
                    # Confirmed below by re-querying the actual awareness;
                    # only claim "system" when that is really the mode.
                    mechanism = ("system" if query_process_dpi_awareness()
                                 in ("system", "system-or-better") else "")
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001 - non-Windows / restricted process
        pass
    _DPI_AWARENESS = {
        "mechanism": mechanism or "already-set-or-unavailable",
        "awareness": query_process_dpi_awareness(),
    }
    return dict(_DPI_AWARENESS)


def enumerate_display_monitors() -> list[dict[str, Any]]:
    """Enumerate physical monitors with the real ``EnumDisplayMonitors`` API.

    Returns one dictionary per monitor: 0-based ``index`` (sorted by position),
    ``left/top/width/height`` (physical pixels), ``work_area``, ``device``,
    ``is_primary`` and per-monitor ``dpi_x/dpi_y/dpi_scale`` from
    ``GetDpiForMonitor`` when available.
    """
    import ctypes
    from ctypes import wintypes

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    user32 = ctypes.windll.user32
    records: list[dict[str, Any]] = []

    monitor_proc = ctypes.WINFUNCTYPE(
        ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM,
    )

    def _callback(hmonitor, _hdc, _rect, _lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            return 1
        records.append({
            "handle": int(hmonitor or 0),
            "left": int(info.rcMonitor.left),
            "top": int(info.rcMonitor.top),
            "width": int(info.rcMonitor.right - info.rcMonitor.left),
            "height": int(info.rcMonitor.bottom - info.rcMonitor.top),
            "work_area": [int(info.rcWork.left), int(info.rcWork.top),
                          int(info.rcWork.right), int(info.rcWork.bottom)],
            "is_primary": bool(info.dwFlags & 1),  # MONITORINFOF_PRIMARY
            "device": str(info.szDevice),
        })
        return 1

    if not user32.EnumDisplayMonitors(None, None, monitor_proc(_callback), 0):
        raise RuntimeError("EnumDisplayMonitors failed")
    if not records:
        raise RuntimeError("EnumDisplayMonitors returned no monitors")

    # Per-monitor DPI (shcore, Windows 8.1+); ignored when unavailable.
    try:
        shcore = ctypes.windll.shcore
        shcore.GetDpiForMonitor.argtypes = [
            wintypes.HMONITOR, ctypes.c_int,
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
        ]
        shcore.GetDpiForMonitor.restype = ctypes.c_long
        for record in records:
            dpi_x, dpi_y = ctypes.c_uint(96), ctypes.c_uint(96)
            hr = shcore.GetDpiForMonitor(
                wintypes.HMONITOR(record["handle"]), 0,  # MDT_EFFECTIVE_DPI
                ctypes.byref(dpi_x), ctypes.byref(dpi_y))
            if hr == 0 and dpi_x.value > 0:
                record["dpi_x"], record["dpi_y"] = int(dpi_x.value), int(dpi_y.value)
            else:
                record["dpi_x"] = record["dpi_y"] = None
    except Exception:  # noqa: BLE001
        for record in records:
            record["dpi_x"] = record["dpi_y"] = None

    records.sort(key=lambda item: (item["left"], item["top"]))
    for index, record in enumerate(records):
        record["index"] = index
        dpi_value = record.get("dpi_x") or 96
        record["dpi_scale"] = float(dpi_value) / 96.0
    return records


# ----------------------------------------------------------------------------
# Windows window backend (moved from computer_windows.WinBackend)
# ----------------------------------------------------------------------------

class WinBackend:
    name = "windows"

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self.ct, self.wt = ctypes, wintypes
        self.user32 = ctypes.windll.user32
        self.dwm = ctypes.windll.dwmapi
        self.k32 = ctypes.windll.kernel32
        # On 64-bit Windows, undeclared argtypes truncate handles to 32-bit ints.
        u, k, d, W = self.user32, self.k32, self.dwm, wintypes
        u.GetForegroundWindow.restype = W.HWND
        u.GetForegroundWindow.argtypes = []
        u.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
        for fn in (u.IsWindowVisible, u.IsIconic, u.IsWindow, u.BringWindowToTop, u.SetForegroundWindow):
            fn.argtypes = [W.HWND]
        u.GetWindowLongW.argtypes = [W.HWND, ctypes.c_int]
        u.ShowWindow.argtypes = [W.HWND, ctypes.c_int]
        u.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
        u.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
        u.keybd_event.argtypes = [W.BYTE, W.BYTE, W.DWORD, ctypes.c_size_t]
        u.EnumWindows.argtypes = [ctypes.c_void_p, W.LPARAM]
        d.DwmGetWindowAttribute.argtypes = [W.HWND, W.DWORD, ctypes.c_void_p, W.DWORD]
        k.OpenProcess.restype = W.HANDLE
        k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
        k.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]
        k.CloseHandle.argtypes = [W.HANDLE]

    def _title(self, hwnd) -> str:
        buf = self.ct.create_unicode_buffer(512)
        self.user32.GetWindowTextW(hwnd, buf, 512)
        return buf.value

    def _app(self, hwnd) -> str:
        pid = self.wt.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, self.ct.byref(pid))
        h = self.k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = self.ct.create_unicode_buffer(1024)
            n = self.wt.DWORD(1024)
            if self.k32.QueryFullProcessImageNameW(h, 0, buf, self.ct.byref(n)):
                name = buf.value.replace("/", "\\").rsplit("\\", 1)[-1]
                return name[:-4] if name.lower().endswith(".exe") else name
        finally:
            self.k32.CloseHandle(h)
        return ""

    def _rect(self, hwnd):
        r = self.wt.RECT()
        # Prefer the visible frame (without Win10/11 shadow); fall back to GetWindowRect.
        if self.dwm.DwmGetWindowAttribute(hwnd, 9, self.ct.byref(r), self.ct.sizeof(r)) != 0:
            self.user32.GetWindowRect(hwnd, self.ct.byref(r))
        return r.left, r.top, r.right, r.bottom

    def _cloaked(self, hwnd) -> bool:
        v = self.ct.c_int(0)
        self.dwm.DwmGetWindowAttribute(hwnd, 14, self.ct.byref(v), self.ct.sizeof(v))  # DWMWA_CLOAKED
        return bool(v.value)

    def list_windows(self) -> list[WindowInfo]:
        out: list[WindowInfo] = []
        fg = self.user32.GetForegroundWindow()
        fg = fg if isinstance(fg, int) or fg is None else getattr(fg, "value", fg)

        @self.ct.WINFUNCTYPE(self.wt.BOOL, self.wt.HWND, self.wt.LPARAM)
        def cb(hwnd, _):
            if not self.user32.IsWindowVisible(hwnd) or self._cloaked(hwnd):
                return True
            title = self._title(hwnd)
            if not title or title == "Program Manager":
                return True
            ex = self.user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
            if (ex & 0x80) and not (ex & 0x40000):  # WS_EX_TOOLWINDOW and not APPWINDOW
                return True
            iconic = bool(self.user32.IsIconic(hwnd))
            l, t, r, b = self._rect(hwnd)
            if not iconic and (r - l < 16 or b - t < 16):
                return True
            hv = hwnd if isinstance(hwnd, int) else getattr(hwnd, "value", hwnd)
            out.append(WindowInfo(hv, title, self._app(hwnd), l, t, r - l, b - t, iconic, hv == fg))
            return True

        self.user32.EnumWindows(cb, 0)
        return out  # EnumWindows order is Z-order (topmost first)

    def get(self, wid) -> WindowInfo | None:
        for w in self.list_windows():
            if w.id == wid:
                return w
        return None

    def focus(self, w: WindowInfo) -> None:
        hwnd = w.id
        if not self.user32.IsWindow(hwnd):
            raise WindowError("窗口已经不存在")
        if self.user32.IsIconic(hwnd):
            self.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        # Windows restricts foreground stealing; a synthetic Alt tap is the
        # common workaround.
        self.user32.keybd_event(0x12, 0, 0, 0)
        self.user32.keybd_event(0x12, 0, 2, 0)
        self.user32.BringWindowToTop(hwnd)
        self.user32.SetForegroundWindow(hwnd)


# ----------------------------------------------------------------------------
# Windows Computer
# ----------------------------------------------------------------------------

class WindowsComputer(DesktopComputer):
    """Windows Computer: mss capture + pyautogui input, DPI-aware.

    Real capture/input is implemented by :class:`computer.desktop.
    DesktopComputer` (mss, pyautogui, pyperclip) and exposed here through
    explicit ComputerInterface methods.  This host's non-interactive desktop
    session rejects BitBlt, so screenshot/input injection are marked
    NOT VERIFIED in ``PLATFORM_TEST_REPORT.md``; coordinate mapping, dispatch,
    timeout, cancellation and clipboard paths are tested.
    """

    platform_name = "windows"
    verification_status = "PARTIALLY_VERIFIED"
    verification_reason = (
        "In-process Rust screenshot capture (PyO3 vc_screenshot .pyd) is VERIFIED "
        "in the interactive console session (WGC, DXGI and GDI all returned real "
        "3840x2160 frames; region capture verified). Physical input injection is "
        "NOT VERIFIED on this host. DPI conversion, monitor enumeration, "
        "coordinate mapping and the exact pyautogui call arguments are VERIFIED."
    )
    capture_backend = "rust-screenshot (in-process PyO3 vc_screenshot .pyd); per-monitor capture"
    input_backend = "pyautogui (Win32 SendInput)"
    default_scroll_unit = 1
    default_paste_hotkey = "ctrl"

    def __init__(self, *, window_backend_factory=WinBackend, **kwargs):
        self._window_backend_factory = window_backend_factory
        super().__init__(**kwargs)

    # ---- lifecycle -----------------------------------------------------
    def _connect_impl(self) -> None:
        dpi = enable_windows_dpi_awareness()
        self._logger.info("windows dpi mechanism=%s awareness=%s",
                          dpi.get("mechanism"), dpi.get("awareness"))
        if not sys.platform.startswith("win"):
            self._logger.warning(
                "WindowsComputer is running on %s; Windows-specific behavior is "
                "NOT VERIFIED on this host", sys.platform)
        super()._connect_impl()

    def _build_capabilities(self) -> list[Capability]:
        caps = super()._build_capabilities()
        caps.append(Capability(
            CapabilityName.WINDOW,
            self._window_backend_factory is not None,
            {"backend": "win32", "requires": "ctypes user32"},
        ))
        caps.append(Capability(
            "dpi_query", True,
            {"backend": "GetDpiForSystem/GetDeviceCaps/GetDpiForMonitor",
             "conversion": "logical<->physical", "verified": True},
        ))
        return caps

    # ---- ComputerInterface (explicit Windows implementations) ----------
    #
    # Real OS calls shared by every desktop backend:
    #   capture -> computer.desktop.DesktopComputer._capture_with_rust
    #              (in-process Rust engine via the PyO3 vc_screenshot .pyd;
    #              Python capture backends are disabled)
    #   input   -> _click_impl / _double_click_impl / _move_impl / _drag_impl
    #              / _type_text_impl / _press_key_impl / _scroll_impl
    #              (pyautogui + pyperclip)
    # The methods below are the Windows ComputerInterface surface; none of them
    # is a stub, and all delegate into those real implementations.
    def get_screenshot(self, *, region: tuple[float, float, float, float] | None = None,
                       save_path: str | None = None, monitor: int | None = None):
        """Capture the primary monitor (or ``monitor=N``) with the Rust engine.

        Capture runs in-process through the PyO3 ``vc_screenshot`` extension;
        there is no Python capture fallback.  ``monitor`` is an additive
        Phase 5 optional keyword; the
        :class:`interfaces.computer.ComputerInterface` contract is unchanged
        for existing callers.  Use :meth:`list_monitors` /
        :meth:`capture_monitor` for the Windows-native 0-based monitor API.
        """
        return self._take_screenshot(region=region, save_path=save_path,
                                     monitor=monitor)

    # ---- DPI -----------------------------------------------------------
    def get_dpi_info(self) -> dict[str, Any]:
        """Return real system DPI + process awareness + input geometry."""
        info = get_system_dpi()
        try:
            input_w, input_h = self._input_size()
        except Exception:  # noqa: BLE001 - diagnostics only
            input_w, input_h = 0, 0
        info["input_size"] = [int(input_w), int(input_h)]
        info["logical_size"] = [round(input_w / info["scale_x"], 2) if info["scale_x"] else 0,
                                round(input_h / info["scale_y"], 2) if info["scale_y"] else 0]
        info["verification"] = "VERIFIED (real Win32 DPI APIs)"
        return info

    def logical_to_physical(self, x: float, y: float, *,
                            dpi: float | None = None) -> tuple[float, float]:
        """Logical (DIP) -> physical pixels using the real system DPI by default."""
        return logical_to_physical(x, y, dpi=dpi)

    def physical_to_logical(self, x: float, y: float, *,
                            dpi: float | None = None) -> tuple[float, float]:
        """Physical pixels -> logical (DIP) using the real system DPI by default."""
        return physical_to_logical(x, y, dpi=dpi)

    # ---- monitors ------------------------------------------------------
    def list_monitors(self) -> list[dict[str, Any]]:
        """Enumerate monitors natively and match them to Rust capture indices.

        The returned 0-based ``index`` is stable (sorted by position) and is
        accepted by :meth:`capture_monitor`.  ``mss_index`` (kept for
        compatibility) and ``capture_index`` are the 1-based index accepted by
        ``get_screenshot(monitor=...)``; capture is served by the Rust engine.
        """
        try:
            native = enumerate_display_monitors()
        except Exception:  # noqa: BLE001 - fall back to the capture backend
            return super().list_monitors()
        try:
            mss_monitors = super().list_monitors()
        except Exception:  # noqa: BLE001 - native geometry is still useful
            mss_monitors = []
        for monitor in native:
            match = next(
                (item for item in mss_monitors
                 if (item["left"], item["top"], item["width"], item["height"])
                 == (monitor["left"], monitor["top"],
                     monitor["width"], monitor["height"])),
                None,
            )
            monitor["mss_index"] = match["index"] if match else None
            monitor["capture_index"] = monitor["mss_index"]
            if match is not None:
                monitor["input_left"] = match["input_left"]
                monitor["input_top"] = match["input_top"]
                monitor["input_width"] = match["input_width"]
                monitor["input_height"] = match["input_height"]
                monitor["input_scale"] = list(match["scale"])
            else:
                monitor["input_left"] = monitor["left"]
                monitor["input_top"] = monitor["top"]
                monitor["input_width"] = monitor["width"]
                monitor["input_height"] = monitor["height"]
                monitor["input_scale"] = [1.0, 1.0]
        return native

    def capture_monitor(self, index: int = 0, *,
                        save_path: str | None = None):
        """Capture one monitor by the Windows-native 0-based index."""
        monitors = self.list_monitors()
        try:
            position = int(index)
        except (TypeError, ValueError) as exc:
            raise ComputerError(
                f"monitor index must be an integer, got {index!r}") from exc
        if position < 0 or position >= len(monitors):
            raise ComputerError(
                f"monitor index {position} out of range "
                f"(detected {len(monitors)} monitor(s))"
            )
        monitor = monitors[position]
        mss_index = monitor.get("mss_index")
        if not mss_index:
            raise ComputerError(
                f"monitor {position} ({monitor.get('device')!r}) could not be "
                "matched to an mss capture index"
            )
        return self.get_screenshot(monitor=int(mss_index), save_path=save_path)

    def click(self, x: float, y: float, *, button: str = "left", count: int = 1,
              hold_keys: str | None = None, timeout: float | None = None,
              cancel_token=None):
        return self._action("click", x=x, y=y, button=button, count=count,
                            hold_keys=hold_keys, timeout=timeout,
                            cancel_token=cancel_token)

    def double_click(self, x: float, y: float, *, button: str = "left",
                     hold_keys: str | None = None, timeout: float | None = None,
                     cancel_token=None):
        return self._action("double_click", x=x, y=y, button=button,
                            hold_keys=hold_keys, timeout=timeout,
                            cancel_token=cancel_token)

    def move(self, x: float, y: float, *, timeout: float | None = None,
             cancel_token=None):
        return self._action("move", x=x, y=y, timeout=timeout,
                            cancel_token=cancel_token)

    def drag(self, start, end, *, button: str = "left",
             hold_keys: str | None = None, timeout: float | None = None,
             cancel_token=None):
        return self._action("drag", start=list(start), end=list(end),
                            button=button, hold_keys=hold_keys,
                            timeout=timeout, cancel_token=cancel_token)

    def type_text(self, text: str, *, timeout: float | None = None,
                  cancel_token=None):
        """ASCII via pyautogui.write; non-ASCII via pyperclip + Ctrl+V."""
        return self._action("type_text", text=text, timeout=timeout,
                            cancel_token=cancel_token)

    def press_key(self, keys: str, *, repeat: int = 1,
                  timeout: float | None = None, cancel_token=None):
        return self._action("press_key", keys=keys, repeat=repeat,
                            timeout=timeout, cancel_token=cancel_token)

    def scroll(self, direction: str, amount: int = 3, *, x: float | None = None,
               y: float | None = None, hold_keys: str | None = None,
               timeout: float | None = None, cancel_token=None):
        return self._action("scroll", direction=direction, amount=amount,
                            x=x, y=y, hold_keys=hold_keys, timeout=timeout,
                            cancel_token=cancel_token)

    def get_capabilities(self) -> list[Capability]:
        return list(self._capabilities)

    def get_window_backend(self):
        """Return ``(backend, None)`` or ``(None, reason)``."""
        if self._window_backend_factory is None:
            return None, "window backend disabled"
        try:
            return self._window_backend_factory(), None
        except Exception as e:  # noqa: BLE001
            return None, f"{type(e).__name__}: {e}"

    def get_window_manager(self):
        backend, why = self.get_window_backend()
        return (WindowManager(backend), None) if backend is not None else (None, why)

    def list_windows(self) -> list[WindowInfo]:
        backend, why = self.get_window_backend()
        if backend is None:
            raise WindowError(why or "window backend unavailable")
        return backend.list_windows()


__all__ = [
    "WinBackend", "WindowsComputer", "WindowInfo", "WindowError",
    "enable_windows_dpi_awareness", "query_process_dpi_awareness",
    "get_system_dpi", "logical_to_physical", "physical_to_logical",
    "enumerate_display_monitors",
]
