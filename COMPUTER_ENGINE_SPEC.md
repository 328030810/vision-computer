# Computer Engine Specification

**Project:** Vision Computer (`C:\Users\weiyi\Temp\VisionComputer`)
**Phase:** 2 — Computer Engine
**Date:** 2026-12-05
**Status:** Implemented; Phase 2 verification complete. Phase 3 not started.
**Source of truth:** `interfaces/computer.py`, `core/models.py`, `computer/base.py`,
`computer/desktop.py`, `computer/windows.py`, `computer/macos.py`,
`computer/linux.py`. If this document and the code disagree, the code wins.

---

## 1. Purpose and scope

The Computer Engine turns the Phase 1 `ComputerInterface` port into a working,
cross-platform device-control layer:

- capture the primary display with **mss** (with a Pillow `ImageGrab` fallback),
- move/click/drag/scroll with **pyautogui**,
- type ASCII with **pyautogui.write** and non-ASCII through the **pyperclip**
  clipboard plus the platform paste hotkey,
- map screenshot coordinates to the input space with model down-scaling, DPI
  scaling, multi-monitor origins and display rotation,
- enforce per-action timeouts and cooperative cancellation,
- log every action as a structured JSON record,
- advertise only the capabilities each backend really supports.

The existing 18 tools, HTTP endpoints and CLI commands are **not** modified.
The tool layer keeps its Phase 1 `PyAutoGUIScreen` / `PyAutoGUIExecutor` pair;
the new engine is exposed through `computer.get_computer()` and the platform
classes. This preserves the frozen tool contract while providing the unified
device-control API for later tool-layer adoption.

---

## 2. Architecture

```
                     interfaces.computer.ComputerInterface
                                     ▲
                                     │ implements
                          computer.base.BaseComputer
             lifecycle · coordinate mapper · timeout · cancellation
                  · ActionResult construction · JSON logging · events
                                     ▲
                                     │ implements
                     computer.desktop.DesktopComputer
       mss capture + PIL fallback · pyautogui input · pyperclip paste
                                     ▲
             ┌───────────────────────┼───────────────────────┐
             │                       │                       │
    computer.windows          computer.macos           computer.linux
    WindowsComputer           MacOSComputer            LinuxComputer
    + WinBackend (win32)      + MacBackend (Quartz)    + LinuxBackend (wmctrl)
    DPI awareness             command paste modifier   Ctrl paste modifier
```

| Module | Responsibility |
|---|---|
| `interfaces/computer.py` | Abstract port: identity, lifecycle, capture, pointer, keyboard, wheel, capabilities. |
| `computer/base.py` | `BaseComputer`, `CoordinateMapper`, `CancellationToken`, action dispatch, timeout, cancellation, logging, metrics, events. |
| `computer/desktop.py` | Shared real engine: mss capture, ImageGrab fallback, pyautogui input, pyperclip paste, `DesktopComputer`, legacy `PyAutoGUIScreen` / `PyAutoGUIExecutor`. |
| `computer/windows.py` | `WindowsComputer`, per-monitor DPI awareness, Win32 window backend. |
| `computer/macos.py` | `MacOSComputer`, Quartz window backend, `command` paste, NOT VERIFIED on hardware. |
| `computer/linux.py` | `LinuxComputer`, X11/wmctrl window backend, Wayland capability = false, NOT VERIFIED on hardware. |
| `computer/window.py` | Platform-neutral window records/manager (unchanged). |

No AI SDK, MCP SDK, NumPy/OpenCV dependency was added to the Computer Engine.
`core/` remains standard-library-only.

---

## 3. Data models (`core/models.py`)

| Model | Fields (essential) | Validation |
|---|---|---|
| `Device` | `id`, `name`, `platform`, `kind`, `screens`, `capabilities`, `metadata` | non-empty id; unique screen ids; at most one primary screen; screen/capability type checks; `primary_screen`, `get_screen()`, `has_capability()`. |
| `Screen` | `id`, `width`, `height`, `scale`, `bounds`, `primary`, `coordinate_space`, `metadata`, `dpi`, `rotation` | non-empty id; non-negative size; `scale > 0` (0 no longer silently becomes 1.0); DPI defaults to `96 * scale`; rotation ∈ {0, 90, 180, 270}. |
| `CoordinateSpace` | `SCREENSHOT_PIXEL`, `SCREEN_PIXEL`, `NORMALIZED_1000` | `from_value()` accepts aliases (`pixel`, `screen`, `norm1000`, ...) and rejects unknown names. |
| `CoordinateTransform` | `origin`, `scale`, `rotation`, `screenshot_size`, `screen_size`, `dpi_scale` | positive scale/DPI; non-negative sizes; rotation ∈ {0, 90, 180, 270}; JSON via `to_dict()`. |
| `Screenshot` | `image`, `width`, `height`, `version`, `captured_at`/`timestamp`, `coordinate_space`, `region`, `device_id`, `screen_id`, `mime`, `metadata` | non-negative sizes/version; size auto-filled from `image.size`; image excluded from `repr` and `to_dict()`. |
| `Action` | `name`/`type`, `arguments`/`parameters`, `timestamp`, `timeout`, `cancel_token` | non-empty name; `timeout` is `None` or a non-negative number; token excluded from serialization. |
| `ActionResult` | `action`, `ok`/`success`, `output`, `error`, `duration_ms`/`duration`, `screenshot`/`screenshot_version`, `metadata`, `cancelled`, `timed_out` | non-negative duration; `cancelled`/`timed_out` force `ok=False`; `to_dict()` is JSON-safe. |
| `Capability` | `name`, `supported`, `version`, `details` | non-empty name; coerces enum names; JSON via `to_dict()`. |

> **Naming note.** The Phase 2 brief lists `CoordinateSpace(origin, scale,
> rotation)`. In the Phase 1 model, `CoordinateSpace` is the *enum identifying
> which space* a value belongs to, while `CoordinateTransform` is the model
> that carries `origin`, `scale`, `rotation`, sizes and DPI. The engine keeps
> both because `CoordinateSpace` was already public API; `CoordinateTransform`
> is the numeric mapping used by `CoordinateMapper`.

---

## 4. Coordinate system

### 4.1 Spaces

| Space | Meaning | Who uses it |
|---|---|---|
| `screenshot_pixel` | Pixels of the latest scaled model-facing screenshot (origin top-left). | `ComputerInterface` methods, screenshot outputs. |
| `screen_pixel` | Input coordinates expected by pyautogui (physical pixels when the process is DPI aware, logical points on macOS Retina). | Backend/OS calls. |
| `norm1000` | 0..1000 normalized coordinates. | Legacy tool layer only; converted before the port. |

### 4.2 The mapping

`CoordinateMapper` is constructed with:

- `screenshot_size`: model-facing frame size `(sw, sh)`;
- `screen_size`: captured desktop region in input coordinates `(ww, wh)`;
- `origin`: input-coordinate position of the screenshot's top-left pixel;
- `rotation`: clockwise rotation of the screen used to produce the screenshot;
- `dpi_scale`: diagnostics (physical / logical ratio).

The scale is `(ww / sw, wh / sh)`. This single ratio absorbs **both** model
down-scaling and DPI scaling: a 3840×2160 physical screen rendered as a
1920×1080 logical input space and then resized to a 1280×720 model screenshot
maps with `screen_size=(1920,1080)`, `screenshot_size=(1280,720)`.

**screenshot → screen** (normalized `u = x/sw`, `v = y/sh`):

| rotation | normalized screen point |
|---:|---|
| 0 | `(u, v)` |
| 90 | `(v, 1 - u)` |
| 180 | `(1 - u, 1 - v)` |
| 270 | `(1 - v, u)` |

then `screen_x = origin_x + u' * ww`, `screen_y = origin_y + v' * wh`.

**screen → screenshot** uses the inverse rotation:

| rotation | normalized screenshot point |
|---:|---|
| 0 | `(u, v)` |
| 90 | `(1 - v, u)` |
| 180 | `(1 - u, 1 - v)` |
| 270 | `(v, 1 - u)` |

Integer variants round and clamp:

- screenshot → screen: clamp to `[origin, origin + screen_size - 1]`;
- screen → screenshot: clamp to `[0, screenshot_size - 1]`.

Out-of-bounds input raises `CoordinateError` unless `validate=False` is passed
(diagnostic use only). Invalid sizes, rotation or DPI raise `CoordinateError`
at construction.

### 4.3 When the mapping is installed

- `get_screenshot()` publishes a screenshot and installs the mapping
  automatically from the capture geometry.
- `set_coordinate_mapping(...)` installs a mapping manually (used by tests,
  embeddings and callers that already know the geometry).
- If an action needs a coordinate and no mapping exists, the engine takes one
  screenshot on demand (preserving legacy executor behaviour) and then maps.
  If capture is impossible, the action returns a failed `ActionResult` with a
  `CoordinateError`/`ComputerError` message.

### 4.4 DPI, multi-monitor, rotation

- **DPI:** Windows calls `SetProcessDpiAwarenessContext(-4)` /
  `SetProcessDpiAwareness(2)` / `SetProcessDPIAware()` (best effort, idempotent)
  so pyautogui and mss agree on physical pixels. The capture records
  `dpi_scale = physical_capture / pyautogui_size`, which is 1.0 for a
  DPI-aware Windows process and 2.0 for a Retina Mac.
- **Multi-monitor:** `CoordinateMapper.origin` supports arbitrary virtual-screen
  offsets (including negative coordinates for a monitor left of the primary).
  The Phase 2 backend **captures the primary monitor only**; the capability
  `multi_monitor` is therefore advertised as unsupported, with
  `coordinate_offsets: true` in its details.
- **Rotation:** the mapper implements 0/90/180/270 in both directions. The Phase
  2 backends do not auto-detect OS display rotation, so captured frames use
  `rotation=0`; the capability advertises `auto_detect: false`.

---

## 5. Screenshot format and capture pipeline

`screenshot = Screenshot(image=<PIL.Image RGB>, width, height, version,
captured_at, coordinate_space=SCREENSHOT_PIXEL, region, device_id,
screen_id="primary", mime="image/jpeg", metadata={...})`

- The image payload is a **Pillow RGB image in memory**. It is opaque to
  `core/`, excluded from `repr`, and not serialized by `to_dict()`.
- `version` increments once per `get_screenshot()` call on that device.
- `timestamp` is an alias for `captured_at` (wall-clock seconds).
- `region` is a `BBox` in screen/input coordinates for region captures, else
  `None`.
- Stored metadata keys: `capture_backend` (`mss` or `PIL.ImageGrab`),
  `raw_size`, `screen_size`, `monitor`, `monitor_count`, `dpi_scale`,
  `rotation`, `max_edge`.
- The frame is downscaled with LANCZOS so its longest edge is at most
  `max_edge` (default 1280). `save_path` persists the image with Pillow.

Capture pipeline:

1. `_capture_with_mss(region)` opens an `mss.MSS()` session, uses
   `sct.monitors[1]` (primary), converts BGRA to PIL RGB. For a region, the
   region is clamped in input coordinates and scaled to physical pixels using
   the mss/pyautogui ratio.
2. If mss raises (for example BitBlt rejection in a non-interactive session),
   `_capture_with_imagegrab(region)` is tried.
3. If both fail, `ComputerError` is raised with
   `details={"errors": ["mss: ...", "PIL.ImageGrab: ..."], "platform": ...,
   "region": ...}`.

The legacy `PyAutoGUIScreen` capture path is unchanged for the 18 tools. The
engine keeps that object's `geo`, `last_img`, `fresh`, and `region` fields in
sync after a port capture so mixed legacy/port code sees one geometry.

---

## 6. Actions, timeout, cancellation

### 6.1 Action arguments

| Action | Arguments | Validation |
|---|---|---|
| `click` | `x`, `y`, `button="left"`, `count=1`, `hold_keys=None` | button ∈ {left,right,middle}; count ∈ {1,2,3}; right/middle only count 1. |
| `double_click` | `x`, `y`, `button="left"`, `hold_keys=None` | left button only; implemented as a 2-click. |
| `move` | `x`, `y` | mapping required (or auto-capture). |
| `drag` | `start=[x,y]`, `end=[x,y]`, `button="left"`, `hold_keys=None` | each point length 2; button validated; mouse-up guaranteed in `finally`. |
| `type_text` | `text` | ASCII → pyautogui.write (newline → Enter, tab → Tab); non-ASCII → clipboard paste. |
| `press_key` | `keys`, `repeat=1` | key names normalized; repeat clamped 1..100; single key → `press`, combo → `hotkey`. |
| `scroll` | `direction`, `amount=3`, `x?`, `y?`, `hold_keys=None` | direction ∈ {up,down,left,right}; amount ≥ 1; unit from the platform executor. |

Public methods accept optional `timeout=` and `cancel_token=` in addition to
the interface parameters (`BaseComputer` and platform backends). The abstract
`ComputerInterface` signatures remain the Phase 1 contract; the extra keywords
are additive.

### 6.2 Execution path

```
PlatformComputer.click(...)
    → Action("click", {...})
    → BaseComputer._execute
        → connect if needed / pre-cancel check
        → _perform (DesktopComputer dispatch)
            → validate → resolve screenshot point → pyautogui primitives
        → ActionResult + metrics + JSON log + event
```

`ComputerInterface.execute(Action)` is overridden by `BaseComputer` so it uses
the same timeout/cancellation path. Unknown action names return a failed
`ActionResult` (`unsupported action: ...`).

### 6.3 Timeout

- Effective timeout = per-call/action `timeout`, else `default_timeout` passed
  to `BaseComputer`, else unlimited.
- With a timeout, `_perform` runs in a daemon worker and the caller polls the
  deadline. On expiry the caller immediately returns
  `ActionResult(ok=False, timed_out=True, error="ActionTimeoutError: ...")`
  with `metadata={"timeout": <seconds>, "status": "timeout"}`.
- A blocked OS call cannot be killed safely. After a timeout/cancellation the
  worker is recorded in `_inflight`; subsequent actions are refused with
  `ComputerError: previous action is still running; refusing to overlap input
  operations` until it exits. This prevents overlapping pointer/keyboard input.
- Invalid timeout values (`"abc"`, negative) return failed results with a
  `ValueError: timeout ...` message.

### 6.4 Cancellation

- `CancellationToken` supports `cancel(reason)`, `is_cancelled()`, `reason`,
  `wait(timeout)`, `reset()`, `raise_if_cancelled()` and parent chaining.
- `_token_cancelled` also accepts `threading.Event` and any object exposing
  `is_cancelled()`, `is_set()`, or a boolean/callable `cancelled`.
- Pre-cancelled actions are not executed: `ActionResult(cancelled=True,
  error="ActionCancelledError: action cancelled before execution")`.
- During execution, backends call `_check_cancelled()` before/after primitive
  steps (per character for typing, per repeat for keys, before mouse-down and
  after mouse-up for drags) so keys are not left held.
- `BaseComputer.cancel_active_action(reason)` cancels the token of the running
  action (best effort; blocking OS calls finish first).
- Child tokens inherit the parent's cancellation reason for logs/results.

### 6.5 Dry run and safety

- `dry_run=True` validates arguments and returns
  `"OK (dry run: ...)"` without touching the OS.
- pyautogui fail-safe stays enabled (`FAILSAFE=True`) on connect unless the
  embedding process already disabled it.
- Modifier keys are always released in `finally`; drags always finish with
  `mouseUp` in `finally`.

---

## 7. Logging, metrics and events

Every action emits one JSON record with:

`timestamp` (UTC ISO-8601), `action`, `parameters`, `ok`, `status`
(`ok`/`failed`/`timeout`/`cancelled`), `duration_ms`, `error`, `cancelled`,
`timed_out`, `device`, `platform`.

- Failures and connection errors are logged with `exc_info=True` (stack trace).
- Timeouts/cancellations are logged at WARNING; failures at ERROR.
- `BaseComputer.metrics` counts `actions`, `ok`, `failed`, `timeout`,
  `cancelled`.
- Events: `computer.connected`, `computer.disconnected`,
  `computer.screenshot`, `computer.action`, `computer.action_failed`,
  `computer.action_timeout`, `computer.action_cancelled`.
- `ActionResult.metadata` carries the `screenshot_version` of the mapping used
  for the action (when a screenshot exists), so callers can detect stale
  results. `ActionResult.screenshot_version` reads it.

---

## 8. Error handling

| Condition | Outcome |
|---|---|
| Connect/disconnect fails | `ComputerConnectionError`; lifecycle becomes `FAILED`. |
| Invalid lifecycle transition | `LifecycleError`. |
| Capture fails (mss + ImageGrab) | `ComputerError` with both backend errors in `details`. |
| No/out-of-bounds coordinate mapping | `CoordinateError`. |
| Invalid button/count/direction/key/repeat | `ValueError` → failed `ActionResult` (`"ValueError: ..."`). |
| Action raises any other exception | failed `ActionResult` with `"TypeName: message"`, stack trace logged. |
| Timeout | `ActionResult(timed_out=True, ok=False)`. |
| Cancellation | `ActionResult(cancelled=True, ok=False)`. |
| Window backend unavailable | `WindowError` (legacy-compatible). |

Actions never raise to the caller for backend failures; they return structured
results. `get_screenshot()` is the exception: per the port contract it raises
`ComputerError`/`ComputerConnectionError`.

---

## 9. Capability matrix

| Capability | Desktop base | Windows | macOS | Linux X11 |
|---|---|---|---|---|
| `screenshot` | true (mss + ImageGrab fallback) | true | true | true |
| `pointer` | true (pyautogui) | true | true | true |
| `keyboard` | true (pyautogui) | true | true | true |
| `clipboard` | true (pyperclip) | true | true | true |
| `window` | — | true (win32) | true iff Quartz installed | true iff `wmctrl` installed |
| `multi_monitor` | false (primary capture; offsets supported) | false | false | false |
| `dpi_scaling` | true (coordinate transform) | true | true | true |
| `rotation` | true (mapper; auto-detect false) | true | true | true |
| `timeout` / `cancellation` | true | true | true | true |
| `wayland` | — | — | — | false — NOT IMPLEMENTED |

`ComputerInterface.supports(name)` returns true only for a capability present
with `supported=True`. `Device.has_capability(name)` is the device-level check.

---

## 10. Platform notes

- **Windows:** primary target. Per-monitor DPI awareness is requested at import
  and again in `connect()`. The desktop session used for Phase 2 rejects BitBlt
  and ImageGrab, so real capture/input are NOT VERIFIED (see
  `PLATFORM_TEST_REPORT.md`); all non-display code paths pass.
- **macOS:** uses the same engine with `command` paste and scroll unit 5;
  Quartz only for window enumeration. Implemented but NOT VERIFIED (no macOS
  hardware).
- **Linux X11:** uses the same engine with `ctrl` paste and scroll unit 1;
  wmctrl/xdotool for windows. Implemented but NOT VERIFIED (no Linux desktop).
- **Wayland:** NOT IMPLEMENTED. `LinuxComputer` advertises
  `wayland.supported=False` and logs a warning on connect; `computer.get_computer()`
  raises `ComputerConnectionError` before importing the X11 adapter when the
  session is Wayland and `DISPLAY` is unset. XWayland sessions with `DISPLAY`
  set are attempted through X11.
- **Android:** NOT IMPLEMENTED (out of scope for Phase 2).

---

## 11. Testing and compatibility

- Unit tests (`tests/test_computer.py`): 35 tests covering coordinate
  conversion, model validation, capabilities, dispatch/validation, timeout,
  cancellation, logging, metrics and screenshot-version metadata.
- Integration tests (`tests/test_computer_integration.py`): 15 tests. Real
  pyautogui/mss/clipboard probes, real clipboard encoding for non-ASCII text,
  and coordinate/argument assertions at the pyautogui boundary. Real screenshot
  capture and physical input injection are marked NOT VERIFIED because this
  session rejects BitBlt/ImageGrab and the pointer is parked at the fail-safe
  corner (0,0).
- Phase 1 compatibility: `python verify_phase1.py` → 22/22; all legacy modules
  import; `python -m computer_server --list-tools mcp` → 18 tools; HTTP
  `/health`, `/tools`, `/openapi.json`, `/call/<tool>` and `/mcp` respond
  correctly.
- The 18 tool definitions and the frozen provider contract hash are unchanged.

---

## 12. Invariants

1. `core/` imports only the standard library.
2. `interfaces/` imports only `core` and the standard library.
3. The Computer Engine never imports AI/MCP SDKs.
4. Coordinates accepted by `ComputerInterface` methods are always pixels of the
   latest screenshot; conversion happens inside the engine.
5. Every action returns an `ActionResult`; only lifecycle/capture methods raise.
6. Timeout/cancellation never allows overlapping input operations.
7. Capabilities reflect what was actually exercised or implemented; unverified
   platforms are labelled NOT VERIFIED, unimplemented ones NOT IMPLEMENTED.
