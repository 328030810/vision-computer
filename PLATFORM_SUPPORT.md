# Platform Support — Vision Computer

**Project:** Vision Computer (`C:\Users\weiyi\Temp\VisionComputer`)
**Phase:** 5 — Cross-platform Backends and Integration
**Date:** 2026-12-06
**Status of this document:** authoritative platform support statement for Phases 1–5.

> **No platform is claimed as fully SUPPORTED.** Windows is **PARTIALLY
> VERIFIED** because this host runs in Windows session 0 (no interactive
> desktop), so real screen capture and physical input delivery could not be
> exercised. macOS and Linux/X11 are **NOT VERIFIED** because no hardware or
> environment was available. Wayland and Android are **NOT IMPLEMENTED**.

---

## 1. Status definitions

| Status | Meaning |
|---|---|
| **SUPPORTED** | Backend implemented and verified end-to-end on real hardware in a normal interactive session, including real capture and real input delivery. |
| **PARTIALLY VERIFIED** | Backend implemented; a meaningful subset was executed and verified on real hardware, but at least one required runtime path remains unverified. Not claimed as supported. |
| **NOT VERIFIED** | Backend implemented (all interface methods) but never executed on real platform hardware. No claim of correctness. |
| **NOT IMPLEMENTED** | No working backend; limitations and requirements are documented and failures are explicit. |

---

## 2. Summary matrix

| Platform | Backend file | 9 interface methods | Screenshot | Input | DPI | Multi-monitor | Window backend | Overall status |
|---|---|---|---|---|---|---|---|---|
| **Windows 11** | `computer/windows.py` | Yes (explicit) | Implemented (mss + ImageGrab); **delivery NOT VERIFIED** | pyautogui/pyperclip implemented; **delivery NOT VERIFIED** | **VERIFIED** (real Win32 APIs + round-trip) | Detection/plumbing verified on 1 monitor; **2+ displays NOT VERIFIED** | Win32 (implemented, not exercised in Phase 5) | **PARTIALLY VERIFIED** |
| **macOS** | `computer/macos.py` | Yes (explicit) | Implemented (mss/CoreGraphics); **NOT VERIFIED** | Implemented (Quartz events); **NOT VERIFIED** | Retina helper implemented; **NOT VERIFIED** | Not implemented as a public API; **NOT VERIFIED** | Quartz (implemented); **NOT VERIFIED** | **NOT VERIFIED** |
| **Linux X11** | `computer/linux.py` | Yes (explicit) | Implemented (mss/X11); **NOT VERIFIED** | Implemented (pyautogui/XTEST); **NOT VERIFIED** | Mixed-DPI mapping exists; **NOT VERIFIED** | Not implemented as a public API; **NOT VERIFIED** | wmctrl/xdotool (implemented); **NOT VERIFIED** | **NOT VERIFIED** |
| **Wayland** | `computer/linux.py` | No | **NOT IMPLEMENTED** (no global screenshot API) | **NOT IMPLEMENTED** (compositor permission required) | — | — | **NOT IMPLEMENTED** | **NOT IMPLEMENTED** |
| **Android** | `computer/android.py` | Placeholder (raises) | **NOT IMPLEMENTED** | **NOT IMPLEMENTED** | — | — | **NOT IMPLEMENTED** | **NOT IMPLEMENTED** |

Source of truth in code:

* `WindowsComputer.verification_status = "PARTIALLY_VERIFIED"` and
  `verification_reason` in `computer/windows.py`.
* `MacOSComputer.verification_status = "NOT_VERIFIED"` with reason
  `"No macOS hardware available for testing"`.
* `LinuxComputer.verification_status = "NOT_VERIFIED"` with reason
  `"No Linux X11 environment available for testing"`.
* `AndroidComputer.verification_status = "NOT_IMPLEMENTED"` with reason
  `"No Android device available, implementation deferred"`.
* `LinuxComputer.wayland_status()` returns `implemented: False`, status
  `NOT IMPLEMENTED`, and the protocol limitations.

---

## 3. Windows 11

### 3.1 Status: PARTIALLY VERIFIED

All nine `ComputerInterface` methods are implemented explicitly in
`computer/windows.py` and delegate to the shared real engine in
`computer/desktop.py`:

| Method | Real implementation |
|---|---|
| `get_screenshot` | mss (BitBlt) primary, Pillow `ImageGrab` fallback; per-monitor capture via `monitor=N` |
| `click` | pyautogui `moveTo` + `click` with coordinate mapping |
| `double_click` | pyautogui `click(clicks=2, interval=...)` |
| `move` | pyautogui `moveTo` |
| `drag` | pyautogui `moveTo`/`mouseDown`/`moveTo`/`mouseUp` |
| `type_text` | pyautogui `write` for ASCII; pyperclip + Ctrl+V for non-ASCII |
| `press_key` | pyautogui `hotkey`/`press` |
| `scroll` | pyautogui `scroll`/`hscroll` with unit scaling |
| `get_capabilities` | capability model |

### 3.2 Verified on this host (real code, real Win32 APIs)

| Item | Evidence |
|---|---|
| Process DPI awareness | `SetProcessDpiAwarenessContext`/`shcore` path; actual mode re-queried as `per-monitor` |
| System DPI | `GetDpiForSystem` + `GetDeviceCaps` = 96 DPI (100% scaling) |
| Logical ↔ physical conversion | Round-trip `logical→physical→logical` for 5 real points at real DPI, exact to 1e-9; synthetic 120/144/192/240 DPI round-trips |
| Monitor enumeration | Real `EnumDisplayMonitors` + `GetMonitorInfoW`: 1 primary monitor 1024×768, device `WinDisc`, 96 DPI |
| Monitor-to-mss mapping | Native monitor matched to `mss_index=1`; geometry and input size consistent |
| Per-monitor capture API | Index validation and 0-based → mss-index translation; actual capture attempt fails with structured error in this session |
| Action engine | Full production dispatch with coordinate mapping verified at the pyautogui boundary: click (640,360) on 1280×720 → `moveTo(960,540)` on 1920×1080 |
| Double-click / drag / move / scroll / key | Exact pyautogui call arguments verified through production engine |
| Non-ASCII typing | Real OS clipboard contains `"你好，世界 — Vision Computer"` at the moment Ctrl+V is issued; previous clipboard restored |
| Structured failures | mss + ImageGrab failures reported together in `ComputerError.details["errors"]` |
| Capabilities | screenshot/pointer/keyboard/clipboard/monitor_capture/dpi_scaling/timeout/cancellation; `wayland=False` |

### 3.3 NOT VERIFIED (with reason)

| Item | Reason |
|---|---|
| Real screenshot capture | This Python process runs in **Windows session 0** (verified: `ProcessIdToSessionId == 0`, `GetForegroundWindow() == 0`). The OS rejects both mss `BitBlt` and `PIL.ImageGrab` (`screen grab failed`). |
| Physical click/double-click/move/drag/type delivery | Session 0 has no interactive input desktop; the pointer is pinned at (0,0). Engine calls and pyautogui arguments are verified, observable delivery is not. |
| Per-monitor capture on a real second display | Only one monitor is attached to this host. The API and index mapping are verified; 2+ monitor capture is not. |
| Scaled-DPI (125%/150%) mapping on real hardware | Arithmetic is verified; this host runs at 96 DPI / 100%. |
| Rotated-display handling | Mapper math is verified; OS rotation is not auto-detected and no rotated display is present. |
| Win32 window enumeration/focus | Implemented; not exercised by the Phase 5 suite (no visible windows in session 0). |

### 3.4 Requirements (Windows)

* Windows 10/11, Python 3.10+ (tested on 3.12.10).
* `mss`, `pyautogui`, `pyperclip`, `Pillow`, `numpy`, `opencv-python`.
* No administrator rights required. An interactive desktop session is required
  for real capture/input.
* Optional: a second monitor and a scaled/rotated display to verify those
  paths.

### 3.5 How to close the gap

Run on an interactive desktop, with explicit approval for input injection:

```
python -m unittest tests.test_windows_backend -v
python -m unittest tests.test_performance -v
```

The capture/input probe tests then execute real paths instead of skipping; the
screenshot latency benchmark records successful capture latency instead of
NOT VERIFIED.

---

## 4. macOS

### 4.1 Status: NOT VERIFIED

**Reason: "No macOS hardware available for testing".**

All nine interface methods are implemented explicitly in `computer/macos.py`
and use the shared real engine:

* screenshot: mss → CoreGraphics `CGDisplayCreateImage` (Pillow `ImageGrab`
  fallback);
* click / double-click / move / drag: pyautogui's macOS backend emits Quartz
  `CGEvent` mouse events;
* type_text: pyautogui Quartz keyboard events for ASCII, pyperclip + **Cmd+V**
  for non-ASCII;
* press_key / scroll: pyautogui Quartz key/scroll events;
* capabilities and the window backend (`MacBackend`: Quartz window list +
  `osascript` activation).

Additional honest helpers:

* `MacOSComputer.permissions_status()` reports real
  `CGPreflightScreenCaptureAccess` / `AXIsProcessTrusted` values **on macOS**;
  off macOS it returns an explicit "not running on macOS; permissions cannot
  be queried" record.
* `MacOSComputer.display_scale()` reports the Retina backing scale from
  Quartz on macOS; off macOS it reports NOT VERIFIED.

### 4.2 Requirements (macOS)

* macOS with Python 3, `mss`, `pyautogui`, `pyperclip`, `Pillow`.
* `pyobjc-framework-Quartz` for window enumeration (backend raises only when
  instantiated if missing).
* **System Settings → Privacy & Security → Screen Recording** for capture.
* **System Settings → Privacy & Security → Accessibility** for synthetic
  Quartz input.
* A signed/notarized or otherwise trusted Python/terminal binary; permission
  prompts appear on first use.

### 4.3 What is NOT VERIFIED

Everything runtime: CoreGraphics capture, Quartz event injection, Retina
coordinate scaling, `command` paste, permission prompts, Quartz window
enumeration, and multi-display behaviour. Only importability and the
contract/dry-run paths are verified on Windows.

### 4.4 How to verify on macOS

```
python -m unittest tests.test_windows_backend -v   # platform-agnostic engine probes run too
python -m unittest tests.test_cross_platform -v
python -c "from computer.macos import MacOSComputer; print(MacOSComputer.permissions_status()); print(MacOSComputer.display_scale())"
python -m unittest tests.test_performance -v
```

---

## 5. Linux X11

### 5.1 Status: NOT VERIFIED

**Reason: "No Linux X11 environment available for testing".**

All nine interface methods are implemented explicitly in `computer/linux.py`:

* screenshot: mss X11 (`XGetImage`/`XShm`), Pillow `ImageGrab` fallback;
* click / double-click / move / drag: pyautogui → python-xlib/XTEST;
* type_text: pyautogui ASCII; pyperclip + Ctrl+V for non-ASCII;
* press_key / scroll: pyautogui;
* window backend: `wmctrl` (required) and `xdotool` (optional active-window
  detection).

`LinuxComputer.x11_status()` reports real `DISPLAY`, `wmctrl` and `xdotool`
availability; on this host it correctly reports no X11 session.

### 5.2 Requirements (Linux X11)

* An X11 session with `DISPLAY` set. XWayland is accepted only when `DISPLAY`
  is set.
* Python 3, `mss`, `pyautogui`, `pyperclip`, `Pillow`, `python-xlib`.
* `wmctrl` package for window management; `xdotool` optional.
* The XTEST extension must be enabled (default on standard X servers).

### 5.3 What is NOT VERIFIED

All runtime paths: X11 capture, XTEST input delivery, wmctrl/xdotool window
enumeration, mixed-DPI multi-monitor mapping, and clipboard behaviour under
different desktop environments.

### 5.4 How to verify on Linux/X11

```
sudo apt install wmctrl xdotool        # Debian/Ubuntu example
python -m unittest tests.test_windows_backend -v
python -m unittest tests.test_cross_platform -v
python -c "from computer.linux import LinuxComputer; print(LinuxComputer.x11_status())"
```

---

## 6. Wayland

### 6.1 Status: NOT IMPLEMENTED

Native Wayland has no backend. This is a deliberate evaluation, not an
oversight. Real protocol limitations (documented in
`computer/linux.py::WAYLAND_LIMITATIONS`):

1. **No global screenshot API.** There is no X11-root-window equivalent. The
   `xdg-desktop-portal` `org.freedesktop.portal.Screenshot` interface requires
   an interactive portal session and compositor/user permission. mss only sees
   X11/XWayland surfaces.
2. **No synthetic input without compositor permission.** The
   `org.freedesktop.portal.RemoteDesktop` portal (or compositor-specific
   virtual-keyboard protocols) must be granted by the user. pyautogui's XTest
   calls reach XWayland only, not native Wayland clients.
3. **No global window list.** wmctrl/xdotool are X11-only; Wayland compositors
   do not expose other clients' surfaces without a protocol.

### 6.2 Behaviour

* `LinuxComputer.wayland_status()` reports `implemented: False`,
  `status: "NOT IMPLEMENTED"`, session detection, and the limitations above.
* The `wayland` capability is advertised with `supported=False` and the same
  details.
* Connecting an X11 backend in a Wayland session logs an explicit warning:
  native Wayland input/capture is NOT IMPLEMENTED; only X11/XWayland is
  attempted.
* `computer.get_computer()` raises `ComputerConnectionError` when a native
  Wayland session is detected **and** `DISPLAY` is unset, before importing the
  X11 adapter.

### 6.3 Workaround

Run under X11, or use an XWayland session with `DISPLAY` set. This covers
XWayland clients only; native Wayland windows may still not be capturable or
clickable.

### 6.4 Future implementation path

A portal-based backend would need:
`org.freedesktop.portal.Screenshot` (capture) plus
`org.freedesktop.portal.RemoteDesktop` / `InputInjection` (input), with
permission prompts and compositor support (GNOME/KDE/wlroots vary). This
requires hardware/CI on each compositor and is not implemented in Phase 5.

---

## 7. Android

### 7.1 Status: NOT IMPLEMENTED

**Reason: "No Android device available, implementation deferred".**

`computer/android.py` contains no fake implementation. `AndroidComputer` is a
truthful placeholder:

* all nine interface methods exist but every operation raises
  `ComputerConnectionError` with status `NOT_IMPLEMENTED`, the reason, and the
  documented requirements;
* `connected` is always `False`; every capability is `supported=False`;
* it is **not** registered in the runtime computer registry by default, but
  `get_computer("android")` returns the explicit placeholder.

### 7.2 Documented real implementation options

| Approach | Capture | Input | Requirements |
|---|---|---|---|
| **ADB** | `adb exec-out screencap -p` | `adb shell input tap/swipe/keyevent/text` (ASCII); ADB Keyboard IME broadcast for non-ASCII | `adb` on PATH, USB/wireless debugging authorized, Android 4.0+ |
| **Accessibility Service** | AccessibilityService window/node tree + screenshot API | `dispatchGesture` / `ACTION_SET_TEXT` | companion APK installed and accessibility permission granted |
| **Root / input device** | `screencap` / SurfaceFlinger | `sendevent` on `/dev/input/event*` or `uinput` | rooted device or engineering build |

### 7.3 Why deferred

* No physical device or emulator was available, so nothing could be verified.
* The desktop coordinate/DPI/window model does not directly fit Android
  screen density and rotation semantics.
* ADB/IME/permission behavior varies by vendor and Android version; real
  hardware is mandatory before claiming support.

### 7.4 How to verify when hardware exists

1. Attach a device with USB debugging authorized; `adb devices` must list it.
2. Implement an `AndroidComputer` ADB backend and verify capture/input on the
   device.
3. Re-run the cross-platform contract tests with the Android class.

---

## 8. Feature-level support matrix

| Feature | Windows 11 | macOS | Linux X11 | Wayland | Android |
|---|---|---|---|---|---|
| Screen capture | Implemented, delivery **NOT VERIFIED** | Implemented, **NOT VERIFIED** | Implemented, **NOT VERIFIED** | **NOT IMPLEMENTED** | **NOT IMPLEMENTED** |
| Pointer click/move/drag | Implemented, delivery **NOT VERIFIED**; call path verified | Implemented, **NOT VERIFIED** | Implemented, **NOT VERIFIED** | **NOT IMPLEMENTED** | **NOT IMPLEMENTED** |
| Keyboard / hotkeys | Implemented, delivery **NOT VERIFIED**; call path verified | Implemented, **NOT VERIFIED** | Implemented, **NOT VERIFIED** | **NOT IMPLEMENTED** | **NOT IMPLEMENTED** |
| Non-ASCII typing | **VERIFIED** clipboard path; paste delivery NOT VERIFIED | Implemented (Cmd+V), **NOT VERIFIED** | Implemented (Ctrl+V), **NOT VERIFIED** | **NOT IMPLEMENTED** | **NOT IMPLEMENTED** |
| Clipboard | **VERIFIED** read/write | Implemented, **NOT VERIFIED** | Implemented, **NOT VERIFIED** | **NOT IMPLEMENTED** | **NOT IMPLEMENTED** |
| DPI / coordinate mapping | **VERIFIED** (real DPI APIs + math) | Implemented, **NOT VERIFIED** | Implemented, **NOT VERIFIED** | — | — |
| Multi-monitor | Detection + per-monitor plumbing verified on 1 monitor; 2+ **NOT VERIFIED** | Not exposed | Not exposed | — | — |
| Window management | Implemented, **NOT VERIFIED** | Implemented, **NOT VERIFIED** | Implemented, **NOT VERIFIED** | **NOT IMPLEMENTED** | **NOT IMPLEMENTED** |
| Timeout / cancellation | **VERIFIED** (shared engine) | **VERIFIED** (shared engine; dry-run/unit) | **VERIFIED** (shared engine; dry-run/unit) | — | — |
| Structured errors | **VERIFIED** | **VERIFIED** (contract/dry-run) | **VERIFIED** (contract/dry-run) | Explicit capability + warning | Explicit exception |

“Verified (shared engine)” means the platform-independent engine behavior is
verified; it does not imply OS behavior on that platform.

---

## 9. Verification commands used for this document

```
python -m unittest tests.test_windows_backend      # 23 tests: 19 pass, 4 NOT VERIFIED
python -m unittest tests.test_cross_platform       # 17 tests: 17 pass
python -m unittest tests.test_performance          # 6 tests: 5 pass, 1 NOT VERIFIED
python -m unittest discover -s tests               # 212 tests: 200 pass, 12 NOT VERIFIED, 0 fail
python verify_phase1.py                            # 22/22
python -c "import computer_core; import computer_tools; import computer_server; import vision_agent; import macro_runner; import rule_runner"
python -m computer_server --list-tools mcp         # 18 tools
```

---

## 10. Honest caveats

1. No platform is SUPPORTED. Windows is PARTIALLY VERIFIED, not supported.
2. Session 0 is the limiting factor for Windows capture/input; this is an
   environment property, not a code defect. Re-run on an interactive desktop.
3. Multi-monitor verification used a single attached display; the API is
   implemented but 2+ display behavior is unproven.
4. macOS and Linux/X11 are code-complete against the interface but have never
   executed on their target OS in this project.
5. Wayland and Android are intentionally unimplemented; their documentation is
   part of the Phase 5 deliverable.
6. Support status must be re-evaluated after any real-hardware validation;
   this document should then be updated rather than silently assuming success.
