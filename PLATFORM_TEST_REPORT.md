# Platform Test Report — Computer Engine (Phase 2)

**Project:** Vision Computer (`C:\Users\weiyi\Temp\VisionComputer`)
**Date:** 2026-12-05
**Scope:** Windows, macOS, Linux/X11, Wayland, multi-monitor, DPI, rotation.
**Legend:** **PASS** = executed against production code in a real environment ·
**FAIL** = executed and failed · **NOT VERIFIED** = no usable environment, test
skipped with a reason · **NOT IMPLEMENTED** = no code exists.

> No result in this report is fabricated. Tests that could not exercise the
> real OS path are marked NOT VERIFIED and the exact blocking error is quoted.

---

## 1. Test environment

| Item | Value |
|---|---|
| OS | Windows 11 Pro `10.0.26300` (win32) |
| Python | 3.12.10 |
| Session | Non-interactive/restricted desktop; pointer parked at `(0,0)` |
| `mss` | 10.2.0 |
| `pyautogui` | 0.9.54 (`FAILSAFE=True`) |
| `pyperclip` | 1.11.0 |
| Pillow | 12.3.0 |
| `pyautogui.size()` | `1024 x 768` |
| `pyautogui.position()` | `(0, 0)` |
| mss primary monitor | `{left: 0, top: 0, width: 1024, height: 768, is_primary: True}` |
| mss capture | **fails**: `ScreenShotError: Windows graphics function failed (no error provided): BitBlt` |
| Pillow `ImageGrab` | **fails**: `OSError: screen grab failed` |
| Clipboard | working (`pyperclip.copy/paste` round-trip) |

These limitations come from the execution session, not from the Computer
Engine; the engine reports them as a structured `ComputerError` with both
backend errors.

---

## 2. Coverage matrix

| Platform / feature | Backend code | Unit tests | Real integration | Status |
|---|---|---|---|---|
| Windows 11 desktop | `WindowsComputer` + `DesktopComputer` | **PASS** (35/35) | 13 PASS, 2 NOT VERIFIED | **PARTIALLY VERIFIED** |
| Windows screenshot | mss + ImageGrab fallback | PASS (error path) | Blocked by BitBlt/ImageGrab | **NOT VERIFIED** |
| Windows pointer injection | pyautogui | PASS (mapping/validation) | Pointer at fail-safe corner | **NOT VERIFIED** (coordinates PASS at boundary) |
| Windows keyboard/clipboard | pyautogui + pyperclip | PASS | Real clipboard PASS; injection NOT VERIFIED | **PARTIALLY VERIFIED** |
| macOS | `MacOSComputer` + `MacBackend` | Capability test PASS (factory disabled) | No macOS hardware | **NOT VERIFIED** |
| Linux X11 | `LinuxComputer` + `LinuxBackend` | Capability test PASS (factory disabled) | No Linux/X11 environment | **NOT VERIFIED** |
| Wayland | none | Capability asserts `supported=False` | No environment | **NOT IMPLEMENTED** |
| Android | none | — | No environment | **NOT IMPLEMENTED** |
| Multi-monitor mapping | `CoordinateMapper(origin=...)` | **PASS** (negative origin) | No second physical monitor | **PARTIALLY VERIFIED** (math PASS; hardware NOT VERIFIED) |
| DPI scaling | mapper + Windows DPI awareness | **PASS** (scale/ratio math) | No scaled display available | **PARTIALLY VERIFIED** (math PASS; hardware NOT VERIFIED) |
| Rotation 0/90/180/270 | `CoordinateMapper` | **PASS** (round-trips) | OS rotation auto-detect absent | **PARTIALLY VERIFIED** (math PASS; auto-detect NOT IMPLEMENTED) |

---

## 3. Windows 11 (primary target)

### 3.1 Unit tests — PASS

```
python -m unittest tests.test_computer -v
Ran 35 tests in 0.701s
OK
```

Covered: screenshot↔screen conversion (identity, model scale, negative origin,
DPI ratio, integer clamping, 90/180/270 rotations, round-trips, bounds),
`Device`/`Screen`/`Screenshot`/`Action`/`ActionResult`/`Capability`
validation, capability inspection on `WindowsComputer`/`MacOSComputer`/
`LinuxComputer`, dry-run dispatch and argument validation, timeout (short
timeout), cancellation before/during execution, cancellation-token semantics,
structured logging/stack traces, metrics and screenshot-version metadata.

### 3.2 Integration tests — 13 PASS, 2 NOT VERIFIED

```
python -m unittest tests.test_computer_integration -v
Ran 15 tests in 0.265s
OK (skipped=2)
```

**PASS (real environment or real code path with terminal input intercepted):**

- `pyautogui.size()` / `pyautogui.position()` read from the live session.
- mss monitor enumeration returns the primary 1024×768 display.
- Real clipboard copy/paste round-trip.
- Non-ASCII `type_text` path: the exact text reached the real clipboard at the
  moment the paste hotkey was invoked; the previous clipboard content was
  restored.
- ASCII `type_text` arguments (`"Hello 123"`), newline/tab handling.
- `press_key` and `scroll` argument mapping.
- Click/double/right-click/move/drag coordinate mapping:
  - `click(640, 360)` on a 1280×720 screenshot over a 1920×1080 screen →
    `pyautogui.moveTo(960, 540, duration=0.12)`.
  - `drag((100,100),(200,200))` → `(150,150) → (300,300)` with
    `mouseDown`/`mouseUp` both `button="left"`.
- Structured screenshot failure: both mss and ImageGrab errors are preserved in
  `ComputerError.details["errors"]`.

**NOT VERIFIED (skipped, with reason):**

1. `test_real_screenshot_capture` — real capture is impossible in this session:
   ```
   ComputerError: screen capture failed on this desktop session:
     mss: ScreenShotError: Windows graphics function failed (no error provided): BitBlt
     | PIL.ImageGrab: OSError: screen grab failed
   ```
   The engine's real mss and ImageGrab calls were executed; the OS refused the
   capture. This is an environment limitation, not a stub.
2. `test_real_pointer_move_not_verified` — the pointer is parked at `(0,0)`,
   which is pyautogui's fail-safe corner; any synthetic move raises
   `FailSafeException`. Physical input injection is therefore NOT VERIFIED.
   Coordinate mapping and the exact pyautogui arguments are verified with the
   terminal input calls intercepted (no real click is performed).

### 3.3 Real click / keyboard policy

No real click or keystroke was injected into the user's desktop. The
integration tests patch `pyautogui.moveTo/click/mouseDown/mouseUp/write/
hotkey/press/scroll/hscroll` with spies and assert the engine's exact
coordinates/arguments. All engine logic (mapping, validation, dispatch,
cancellation, result construction) runs for real. This follows the brief:
"verify pyautogui receives correct coordinates, do not actually click without
user approval."

### 3.4 Windows DPI awareness

`computer/desktop.py` requests per-monitor DPI awareness at import;
`WindowsComputer._connect_impl()` retries
`SetProcessDpiAwarenessContext(-4)` → `SetProcessDpiAwareness(2)` →
`SetProcessDPIAware()`. The capture metadata records `dpi_scale`. **The
awareness calls executed successfully, but no scaled display was available to
verify pixel alignment on hardware — NOT VERIFIED for a real HiDPI monitor.**

---

## 4. macOS — NOT VERIFIED

- Implementation: `MacOSComputer` uses the shared mss/pyautogui engine,
  `command` as the clipboard paste modifier, scroll unit 5, and Quartz
  (`pyobjc-framework-Quartz`) for window enumeration.
- Unit test: `test_macos_capabilities_without_quartz` passes on Windows (window
  capability correctly reports `supported=False` when Quartz is absent).
- **No macOS hardware was available.** Screenshot, pointer, keyboard, window,
  Retina DPI ratio and permissions (Accessibility / Screen Recording) are all
  **NOT VERIFIED**.
- Code is implemented, not stubbed: the platform class defines all
  `ComputerInterface` methods and delegates to real mss/pyautogui calls.

---

## 5. Linux X11 — NOT VERIFIED

- Implementation: `LinuxComputer` uses the shared mss/pyautogui engine,
  `ctrl` paste, scroll unit 1, and wmctrl/xdotool for windows.
- Unit test: `test_linux_capabilities_and_wayland` passes on Windows
  (`wayland.supported=False`, window capability false when the factory is
  disabled).
- **No Linux/X11 desktop was available.** Real capture, input, wmctrl window
  enumeration and XWayland behaviour are **NOT VERIFIED**.
- Window capability is only advertised when `wmctrl` is installed.
- Code is implemented, not stubbed.

---

## 6. Wayland — NOT IMPLEMENTED

- There is no native Wayland input/capture backend. mss/pyautogui only
  understand X11/XWayland.
- `LinuxComputer.get_capabilities()` returns:
  `Capability("wayland", supported=False, details={"reason": "native Wayland
  backend NOT IMPLEMENTED; X11/XWayland only", ...})`.
- `LinuxComputer._connect_impl()` logs a warning when
  `XDG_SESSION_TYPE=wayland` or `WAYLAND_DISPLAY` is set.
- `computer.get_computer()` raises `ComputerConnectionError` before importing
  the X11 adapter when the session is Wayland and `DISPLAY` is unset.
- Status: **NOT IMPLEMENTED** (by design; no code exists).

---

## 7. Android — NOT IMPLEMENTED

Out of scope for Phase 2. No backend, no capability, no test environment.

---

## 8. Multi-monitor, DPI and rotation evidence

| Feature | Evidence | Status |
|---|---|---|
| Negative monitor origin | `CoordinateMapper(screenshot=(960,540), screen=(1920,1080), origin=(-1920,0))` maps `(0,0)` → `(-1920,0)` and round-trips | **PASS** |
| Model down-scale | 1280×720 screenshot over 1920×1080 screen: `(640,360)` → `(960,540)` | **PASS** |
| DPI ratio | scale/`dpi_scale` carried in `CoordinateTransform`; tests cover 1.5× and 2× ratios | **PASS** (math) |
| Integer clamping | right/bottom edges clamp to the last addressable screen pixel | **PASS** |
| Rotation 90/180/270 | forward/inverse round-trips for corners and center | **PASS** (math) |
| Physical multi-monitor capture | backend captures `mss.monitors[1]` only | **NOT VERIFIED** / capability `multi_monitor=False` |
| OS rotation auto-detect | not implemented; capability declares `auto_detect: false` | **NOT IMPLEMENTED** |

---

## 9. Compatibility / contract evidence (all PASS)

| Check | Command | Result |
|---|---|---|
| Legacy imports | `python -c "import computer_core; import computer_tools; import computer_server; import vision_agent; import macro_runner; import rule_runner"` | exit 0 |
| Deprecation-clean imports | same with `-W error::DeprecationWarning` | exit 0 |
| Phase 1 verification | `python verify_phase1.py` | 22/22 checks passed |
| 18 tools | `python -m computer_server --list-tools mcp` | 18 tools |
| Dry-run CLI | `python -m computer_server --dry-run --call click --args '{"x":10,"y":20}'` | `left_click at (10,20) done.` exit 0 |
| HTTP health | `GET /health` | 200, `tools: 18` |
| HTTP tools | `GET /tools?format=mcp` | 200, 18 tool definitions |
| OpenAPI | `GET /openapi.json` | 200, 18 paths |
| REST call | `POST /call/list_templates` | 200, `ok=true`, `[]` |
| MCP over HTTP | `POST /mcp` initialize + `tools/call` | 200, `vision-computer 1.0.0`, `list_templates` result |

---

## 10. Test inventory

| Suite | Tests | Pass | Fail | NOT VERIFIED (skip) |
|---|---:|---:|---:|---:|
| `tests/test_computer.py` (unit) | 35 | 35 | 0 | 0 |
| `tests/test_computer_integration.py` (integration) | 15 | 13 | 0 | 2 |
| **Combined (`unittest discover`)** | **50** | **48** | **0** | **2** |
| `verify_phase1.py` (regression) | 22 checks | 22 | 0 | 0 |

The two NOT VERIFIED integration tests are:

1. real screenshot capture (BitBlt / ImageGrab rejected by this session);
2. real physical pointer movement (pointer parked at the `(0,0)` fail-safe
   corner in a non-interactive session).

---

## 11. Conclusion

- **Windows:** the engine is implemented with real mss/pyautogui/pyperclip
  calls; all non-display paths are verified. Display capture and physical input
  injection are **NOT VERIFIED** in this host session and must be re-run on an
  interactive Windows desktop.
- **macOS / Linux X11:** implemented but **NOT VERIFIED** due to missing
  hardware.
- **Wayland / Android:** **NOT IMPLEMENTED**; advertised as unsupported.
- No test result was fabricated; every skipped test carries its blocking
  reason.
