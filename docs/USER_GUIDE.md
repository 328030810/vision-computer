# Vision Computer — User Guide

**Version:** 0.1.0
**Applies to:** `vision-computer` 0.1.x
**Audience:** Python developers and automation engineers running Vision
Computer on a real desktop.

This guide covers installation, configuration, basic and advanced usage, and
troubleshooting. For signatures see [`API_REFERENCE.md`](API_REFERENCE.md);
for production hardening see [`DEPLOYMENT.md`](DEPLOYMENT.md).

---

## 1. What Vision Computer does

Vision Computer is a pixel-level desktop automation framework. A complete loop
looks like this:

1. **Capture** the screen (`ComputerInterface.get_screenshot`).
2. **Locate** a target (`LocatorInterface.locate` or `wait_until`).
3. **Act** — click, drag, type, press keys, scroll (`ComputerInterface`).
4. **Verify** by capturing again and re-checking the target.

The same core powers four application surfaces:

| Surface | Entry point | Use it for |
|---|---|---|
| Python API | `computer`, `locator`, `automation` | Embedding automation in your own program |
| MCP / HTTP / REST server | `vision-computer serve` | Letting any agent (Claude, OpenAI, Gemini, custom) drive the desktop through 18 tools |
| Macro replay | `vision-computer macro` | Deterministic, offline replay of recorded action sequences |
| Reactive rules | `vision-computer rule` | Fast local screen-watching: "when this appears, do that" |
| Claude agent | `vision-computer agent` | Natural-language tasks explored by Claude, optionally recorded into macros |

Everything is local except when you explicitly use a model-backed agent or the
optional model locator. Screenshots are sent to the model provider in those
cases.

---

## 2. Requirements and platform status

- Python **3.9+** (developed and tested on CPython 3.12 on Windows 11).
- A real interactive desktop session. Headless/session-0 environments cannot
  capture pixels or inject input.
- Platform support is deliberately conservative:

| Platform | Status | Notes |
|---|---|---|
| Windows 11 | **PARTIALLY VERIFIED** | DPI, monitor detection, coordinate math, dispatch and clipboard verified. Real capture + physical input NOT VERIFIED on the test host (session 0). |
| macOS | **NOT VERIFIED** | Code complete; no macOS hardware was available. |
| Linux X11 | **NOT VERIFIED** | Code complete; no X11 environment was available. |
| Wayland | **NOT IMPLEMENTED** | Use X11/XWayland with `DISPLAY` set. |
| Android | **NOT IMPLEMENTED** | Placeholder raises a clear error. |

See `PLATFORM_SUPPORT.md` for per-platform requirements and re-verification
instructions.

---

## 3. Installation

### 3.1 From PyPI

```bash
python -m pip install --upgrade pip
pip install vision-computer
```

Optional extras:

| Extra | Installs | Why |
|---|---|---|
| `opencv` | `opencv-python-headless` | Much faster template matching |
| `anthropic` | `anthropic` | Claude vision agent and Anthropic model locator |
| `openai` | `openai` | OpenAI agent example and model locator |
| `gemini` | `google-genai` | Gemini agent example |
| `all` | OpenCV + all three SDKs | Full feature set |
| `dev` | pytest, black, flake8, build, twine | Development and release |

```bash
pip install "vision-computer[all]"
```

### 3.2 From source

```bash
git clone <your-repository-url> VisionComputer
cd VisionComputer
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

### 3.3 Platform prerequisites

**Windows**

- No extra packages.
- If you automate an app running as administrator, run Vision Computer as
  administrator too (Windows UIPI blocks lower-integrity input).
- DPI awareness is enabled automatically (per-monitor v2 when available).

**macOS**

- Grant **Screen Recording** and **Accessibility** permissions to the
  terminal, IDE, or Python binary that runs Vision Computer
  (System Settings → Privacy & Security).
- Optional for window enumeration: `pip install pyobjc-framework-Quartz`.
- Retina scaling is handled by the coordinate mapper; verify with
  `computer.macos.display_scale()`.

**Linux (X11 only)**

```bash
sudo apt install python3-tk python3-dev xclip wmctrl
# Optional window focus tool:
sudo apt install xdotool
```

- Confirm `echo $XDG_SESSION_TYPE` prints `x11` (or XWayland with `DISPLAY`
  set).
- Native Wayland has no global capture/input API; Vision Computer refuses to
  pretend it works.

### 3.4 Verify the installation

```bash
vision-computer --version          # vision-computer 0.1.0
vision-computer doctor             # dependency + window backend diagnostics
vision-computer tools mcp | head   # 18 tool definitions
python -c "import computer_core, computer_tools, computer_server, vision_agent, macro_runner, rule_runner"
```

If `vision-computer doctor` reports `cv2.installed: false`, install the
`opencv` extra or accept the slower NumPy matcher.

---

## 4. Configuration

### 4.1 The `Config` object

`core.config.Config` is the shared, validated configuration object:

```python
from core.config import Config

cfg = Config(
    template_dir="templates",
    max_edge=1280,          # screenshots are downscaled to this longest edge
    delay=0.4,              # seconds after each action
    dry_run=True,           # never inject input
    read_only=False,
    max_actions_per_min=300,
    coord_mode="pixel",     # "pixel" or "norm1000"
    computer_backend="auto",
    locator_backend="auto",
)
```

Persist and reload:

```python
cfg.save("vision-computer.json")
cfg2 = Config.load("vision-computer.json")
```

Convert to keyword arguments for the tool layer:

```python
from computer_tools import ComputerTools

tools = ComputerTools(**cfg.to_tools_kwargs())
```

### 4.2 Environment variables

`Config.from_env()` reads `VC_*` variables:

| Variable | Type | Default | Meaning |
|---|---|---|---|
| `VC_COORD_MODE` | `pixel` / `norm1000` | `pixel` | Tool coordinate convention |
| `VC_TEMPLATE_DIR` | path | `templates` | Template image directory |
| `VC_MAX_EDGE` | int | `1280` | Screenshot longest-edge cap |
| `VC_JPEG_QUALITY` | 1–100 | `85` | Screenshot JPEG quality |
| `VC_DELAY` | float | `0.4` | Post-action delay (seconds) |
| `VC_READ_ONLY` | bool | `false` | Observation-only mode |
| `VC_ALLOWED_TOOLS` | CSV | all | Tool allowlist |
| `VC_DRY_RUN` | bool | `false` | No input injection |
| `VC_MAX_ACTIONS_PER_MIN` | int | `300` | Safety rate limit |
| `VC_LOG_TEXT` | bool | `false` | Log typed text verbatim (may leak secrets) |
| `VC_WINDOW_MANAGER` | `auto`/`none`/`disabled` | `auto` | Window backend |
| `VC_LOCK_WINDOW` | string | — | Restrict capture/input to one window |
| `VC_COMPUTER_BACKEND` | string | `auto` | Backend selection |
| `VC_LOCATOR_BACKEND` | string | `auto` | Locator selection |
| `VC_STORAGE_ROOT` | path | `.vision_computer` | Runtime storage root |
| `VC_PLUGIN_DIRS` | path list (`os.pathsep`) | — | Plugin search directories |
| `VC_LOG_LEVEL` | string | `INFO` | Standard logging level |
| `VC_LOG_JSON` | bool | `false` | JSON log output |

Booleans accept `1/true/yes/y/on` and `0/false/no/n/off`.

### 4.3 Model-provider variables

| Variable | Used by | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | `vision_agent`, `rule --ask-claude`, Anthropic model locator | Claude API key |
| `ANTHROPIC_BASE_URL` | Anthropic SDK | Gateway / compatible endpoint |
| `OPENAI_API_KEY` | OpenAI examples, model locator | OpenAI key |
| `VISION_MODEL_API_KEY` | Model locator | Provider-neutral key |
| `VISION_LOCATOR_MODEL` | Model locator | Model id |
| `VISION_LOCATOR_PROVIDER` | Model locator | `anthropic` or `openai` |
| `VISION_AGENT_MODEL` | `vision_agent`, `rule` | Default agent model |
| `VISION_MATCH_BACKEND` | Image locator | `opencv` or `numpy` |
| `VISION_OCR_BACKEND` | OCR locator | `windows`, `tesseract` or `none` |
| `COMPUTER_TOKEN` | HTTP server | Bearer token |

Proxy variables (`HTTPS_PROXY`, `HTTP_PROXY`) are honored by the SDKs.

### 4.4 Tool-server flags

`computer_server.py` / `vision-computer serve`:

| Flag | Meaning |
|---|---|
| `--stdio` | MCP over stdio (default) |
| `--http [HOST:]PORT` | Start MCP + REST server, e.g. `--http 8765` |
| `--list-tools FORMAT` | Print tool schemas (`mcp`, `openai`, `openai-responses`, `anthropic`, `gemini`) |
| `--call TOOL --args JSON` | Execute one tool and exit |
| `--out FILE` | Save the first returned image |
| `--coords pixel\|norm1000` | Coordinate convention exposed to the model |
| `--read-only` | Only the five observation tools |
| `--tools a,b,c` | Tool allowlist |
| `--templates DIR` | Template directory |
| `--max-edge N` | Screenshot cap |
| `--delay SECONDS` | Post-action delay |
| `--rate N` | Actions per minute |
| `--window TITLE` | Lock to a window |
| `--no-windows` | Disable window features |
| `--dry-run` | Never inject input |
| `--log FILE` | JSONL audit log |
| `--log-text` | Include typed text in the audit log |
| `--token TOKEN` | HTTP bearer token (or `COMPUTER_TOKEN`) |
| `--no-auth` | Disable auth; loopback only |
| `--allow-remote` | Allow binding non-loopback addresses (token required) |
| `--allowed-host HOST` | Extra allowed `Host` header (repeatable) |
| `--allowed-origin ORIGIN` | Extra allowed `Origin` (repeatable) |

---

## 5. Basic usage

### 5.1 Capture a screenshot

```python
from computer import get_computer

with get_computer() as pc:
    shot = pc.get_screenshot(save_path="screen.png")
    print(shot.size, shot.version)
    print(shot.metadata["capture_backend"])   # "mss" or "ImageGrab"
```

`get_screenshot()` returns a `Screenshot` whose image is downscaled to
`max_edge`. Coordinates you pass to `click`/`move`/`drag` are interpreted in
that screenshot space; the backend maps them to physical screen coordinates
(including DPI and monitor origin).

To capture a region:

```python
shot = pc.get_screenshot(region=(100, 100, 500, 400))
```

On Windows you can enumerate and capture monitors:

```python
monitors = pc.list_monitors()
shot = pc.capture_monitor(1)
```

### 5.2 Locate a template

```python
from locator.image_locator import ImageLocator

locator = ImageLocator("templates")
result = locator.locate(shot, "login_button.png", threshold=0.85)

print(result.found, result.confidence, result.center)
print(result.bbox.to_dict())
```

A bare name resolves against the template directory. You can also pass an
absolute path, a PIL image, or `(image, recorded_size)`.

Create a template from a crop:

```python
crop = shot.image.crop((x0, y0, x1, y1))
locator.save_template("login_button", crop, recorded_size=shot.size)
```

### 5.3 Click the match

```python
if result.found:
    pc.click(*result.center)
```

To click an offset from the center:

```python
cx, cy = result.center
pc.click(cx + 10, cy - 5)
```

### 5.4 Wait for an image

```python
wait = locator.wait_until(
    pc.get_screenshot,
    "save_dialog.png",
    timeout=10.0,
    threshold=0.85,
    present=True,
    poll=0.1,
)
if not wait.matched:
    raise RuntimeError(f"dialog never appeared: {wait.result.error}")
```

`present=False` waits for the image to disappear.

### 5.5 Verify an expected location

```python
check = locator.verify_at(
    pc.get_screenshot(),
    "login_button.png",
    expected=result,
    threshold=0.85,
    tolerance_px=8,
)
print(check.ok, check.message, check.result.center)
```

### 5.6 Type, press keys, scroll, drag

```python
pc.type_text("hello@example.com")      # non-ASCII uses the clipboard
pc.press_key("tab")
pc.press_key("ctrl+a")
pc.press_key("enter", repeat=2)
pc.scroll("down", 3, x=640, y=360)
pc.drag((100, 100), (300, 300))
```

Always click the target field first: typing goes to the current keyboard
focus.

### 5.7 Dry-run

```python
pc = get_computer(dry_run=True)
pc.connect()
pc.click(10, 20)   # returns ok with output "OK (dry run: left click x1)"
```

In dry-run the tool layer still validates arguments and performs rate limiting,
but never injects input. Note that `get_screenshot()` still captures the real
screen unless a higher layer (e.g. `MacroEngine`) skips capture in dry-run.

### 5.8 Handle errors

```python
from core.errors import (
    ComputerConnectionError,
    ComputerError,
    LocatorError,
    MatchError,
)

try:
    shot = pc.get_screenshot()
    result = locator.locate(shot, "button.png")
except ComputerConnectionError as exc:
    print("backend unavailable:", exc)
except MatchError as exc:          # subclass of LocatorError
    print("template missing/invalid:", exc)
except LocatorError as exc:
    print("locator failed:", exc)
except ComputerError as exc:
    print("capture/action failed:", exc)
```

`ComputerTools.call()` and `PluginTool.invoke()` never raise: they return a
structured result with `is_error=True`. The low-level interfaces raise typed
errors.

---

## 6. Command-line usage

### 6.1 Unified CLI

```bash
vision-computer --help
vision-computer version
vision-computer doctor
vision-computer tools openai --read-only
vision-computer serve --http 127.0.0.1:8765
vision-computer agent "open the calculator and compute 123*456"
vision-computer macro examples/macro_example.json --dry-run --countdown 0
vision-computer rule examples/rule_example.json --dry-run --countdown 0
```

Each command forwards the rest of the line to the classic script, so all
historical flags work.

### 6.2 Classic scripts

```bash
python computer_server.py --list-tools mcp
python computer_server.py --call screenshot --out screen.jpg
python vision_agent.py "open Notepad and type a greeting" --confirm
python macro_runner.py demo/macro_demo.json --fast
python rule_runner.py demo/rules_demo.json --poll 0.05
```

### 6.3 MCP and HTTP server

Start a local server with authentication:

```bash
vision-computer serve --http 127.0.0.1:8765
```

The server prints a bearer token. Endpoints:

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/mcp` | MCP Streamable HTTP |
| `GET` | `/tools?format=openai\|anthropic\|gemini\|mcp` | Tool schemas |
| `POST` | `/call/<tool>` | Execute a tool with a JSON body |
| `POST` | `/call` | Execute `{"name": ..., "arguments": {...}}` |
| `GET` | `/openapi.json` | OpenAPI document |
| `GET` | `/health` | Health/liveness |
| `GET` | `/screenshot.jpg` | Current screenshot |
| `POST` | `/resume` | Clear the emergency-stop state |

Use `Authorization: Bearer <token>`. `--no-auth` is accepted only for
loopback binds. See [`DEPLOYMENT.md`](DEPLOYMENT.md) before exposing the
server.

Example:

```bash
curl -s http://127.0.0.1:8765/health
curl -s -H "Authorization: Bearer $COMPUTER_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"x":100,"y":200}' \
     http://127.0.0.1:8765/call/click
```

### 6.4 Macros

A macro is a JSON object with `steps`. Each step has `name`, optional `input`,
`after`, `condition`/`if`, `timeout`, `retries`, `retry_delay`, `on_error`, and
`set`.

```json
{
  "version": 1,
  "task": "Sign in with the saved demo account",
  "screen": [1920, 1080],
  "steps": [
    {"name": "wait_for", "input": {"image": "email_field.png", "timeout": 10}},
    {"name": "click_image", "input": {"image": "email_field.png"}},
    {"name": "type", "input": {"text": "user@example.com"}, "after": 0.2},
    {"name": "click_image", "input": {"image": "submit_button.png"}},
    {"name": "wait_for", "input": {"image": "welcome_banner.png", "timeout": 15}}
  ]
}
```

Supported action names: `left_click`, `right_click`, `middle_click`,
`double_click`, `triple_click`, `left_click_drag`, `mouse_move`,
`left_mouse_down`, `left_mouse_up`, `cursor_position`, `scroll`, `type`,
`key`, `hold_key`, `wait`, `screenshot`, `zoom`, plus image steps `wait_for`,
`wait_gone`, `click_image`.

Replay:

```bash
vision-computer macro examples/macro_example.json --dry-run --countdown 0
vision-computer macro examples/macro_example.json --fast --speed 2
vision-computer macro examples/macro_example.json --loop 10 --interval 1
```

Useful flags: `--speed`, `--fast`, `--loop`, `--interval`, `--start-at`,
`--verify`, `--tolerance`, `--verify-timeout`, `--on-mismatch`,
`--countdown`, `--dry-run`.

### 6.5 Reactive rules

```json
{
  "goal": "Dismiss cookie banners and popups, then stop when the dashboard appears.",
  "rules": [
    {
      "name": "accept cookies",
      "image": "cookie_accept.png",
      "threshold": 0.9,
      "cooldown": 1.0,
      "max_times": 1,
      "actions": [{"name": "left_click", "at": "match"}]
    },
    {
      "name": "close popup",
      "image": "popup_close.png",
      "threshold": 0.9,
      "cooldown": 1.0,
      "actions": [{"name": "left_click", "at": "match"}]
    },
    {
      "name": "press escape on verification",
      "image": "verification_banner.png",
      "threshold": 0.9,
      "pause_on": "verification",
      "actions": [{"name": "key", "input": {"text": "Escape"}}]
    }
  ],
  "idle": [{"name": "spinner", "image": "loading_spinner.png", "threshold": 0.9}],
  "stop_when": {"image": "dashboard.png", "threshold": 0.9},
  "unknown_after": 10
}
```

Run:

```bash
vision-computer rule examples/rule_example.json --dry-run --countdown 0
vision-computer rule examples/rule_example.json --poll 0.05 --timeout 300
vision-computer rule examples/rule_example.json --ask-claude  # needs a key
```

Rule fields: `name`, `image`/`template`, `condition`/`when`, `threshold`,
`region`, `scale`, `actions`, `cooldown`, `max_times`, `once`, `after`,
`pause_on`, `pause_timeout`, `on_pause_timeout`. Action entries accept
`name`, `input`, `at: "match"`, `offset`, and `after`.

`run_rules` (the 18-tool surface) accepts an inline rules object with
`rules`, `stop_when`, `idle`, `timeout`, `unknown_after`; it is the same engine.

### 6.6 Claude agent

```bash
export ANTHROPIC_API_KEY=sk-ant-...
vision-computer agent "open the calculator and compute 123*456" --confirm
```

Agent flags: `--model`, `--max-steps`, `--max-edge`, `--delay`, `--countdown`,
`--confirm`, `--dry-run`, `--save-shots DIR`, `--record FILE.json`.

`--record` writes a macro from successful actions. Replay it later with
`vision-computer macro` — no API calls, no cost.

---

## 7. Advanced usage

### 7.1 Choose a backend explicitly

```python
from computer import get_computer

pc = get_computer("windows", max_edge=1600, jpeg_quality=90, delay=0.2)
pc = get_computer("macos")
pc = get_computer("linux")
```

`get_computer("auto")` (default) selects by `sys.platform`. On native Wayland
without `DISPLAY`, it raises `ComputerConnectionError` rather than failing
deep inside pyautogui.

### 7.2 Use a region locator

```python
from locator.region_locator import RegionLocator

locator = RegionLocator(region=(0, 0, 0.5, 1.0), relative=True,
                        template_dir="templates")
result = locator.locate(shot, "nav_item.png")
```

Relative regions use `0.0–1.0`; absolute regions use pixels. Results always
use full-screenshot coordinates.

### 7.3 OCR

```python
from locator.ocr_locator import OCRLocator

ocr = OCRLocator()          # Windows OCR → Tesseract → explicit unavailable
result = ocr.locate(shot, "Sign in", threshold=0.9)
print(ocr.available, ocr.backend_name, ocr.unavailable_reason)
```

If no OCR backend exists, `locate()` raises `LocatorError` with
`details["not_verified"] = True`; it never fabricates a result.

### 7.4 Model locator

```python
from locator.model_locator import ModelVisionLocator

locator = ModelVisionLocator(provider="anthropic")   # needs ANTHROPIC_API_KEY
result = locator.locate(shot, "the blue Submit button")
```

Without a key it reports `NOT VERIFIED: No model API key configured` and makes
no network call.

### 7.5 Custom Computer backend

```python
from computer.base import BaseComputer

class MyComputer(BaseComputer):
    ...
```

Register it:

```python
from runtime.computer_registry import ComputerBackend, computer_registry

computer_registry.register(ComputerBackend(
    name="my-backend",
    factory=MyComputer,
    platforms=("windows", "macos", "linux"),
    priority=100,
))
pc = computer_registry.create("my-backend")
```

### 7.6 Events and lifecycle

```python
from core.events import get_event_bus
from core.lifecycle import Lifecycle

bus = get_event_bus()
subscription = bus.subscribe("computer.action", lambda event: print(event.payload))

# ... run actions ...

bus.unsubscribe(subscription)

from core.lifecycle import LifecycleState

lc = Lifecycle("my-service")
lc.transition_to(LifecycleState.CONNECTING)
lc.transition_to(LifecycleState.READY)
print(lc.state)                     # LifecycleState.READY
lc.transition_to(LifecycleState.DISCONNECTING)
lc.transition_to(LifecycleState.STOPPED)
```

Handler failures are isolated: one bad subscriber does not break the emitter.

### 7.7 Logging

```python
from core.logging import configure_logging, get_logger

configure_logging("INFO", json_output=True)
log = get_logger("my.automation")
log.info("started", extra={"task": "login"})
```

Every `BaseComputer` action emits a structured JSON record. Use
`configure_logging(..., force=True)` to reconfigure an existing logger tree.

### 7.8 Timeouts and cancellation

```python
from core.errors import ActionTimeoutError

result = pc.click(100, 200, timeout=2.0)
print(result.ok, result.timed_out)

token = pc.new_cancellation_token()
pc.cancel_active_action("user requested stop")
```

`BaseComputer` accepts `timeout` and `cancel_token` on every action. The
`MacroEngine` and `RuleEngine` additionally expose `cancel()`.

### 7.9 Plugins

```python
from runtime.plugin_registry import PluginRegistry
from interfaces.plugin import PluginContext

registry = PluginRegistry(plugins_dir=".vision_computer/plugins")
registry.install_plugin("examples/plugin_example", enable=True)
info = registry.get_plugin_info("example_plugin")
print(info.name, info.version, info.state, info.tools)
```

See [`PLUGIN_GUIDE.md`](PLUGIN_GUIDE.md).

### 7.10 Coordinate spaces

- **Screenshot space** — pixels in the latest `Screenshot` (origin top-left).
  Used by `ComputerInterface.click/move/drag` and by all locator results.
- **Screen space** — physical/input coordinates after DPI and monitor mapping.
  Used internally by pyautogui.
- **norm1000** — 0–1000 normalized coordinates, used only by the tool layer
  when `--coords norm1000` is set. Convert before calling the interface.

Helpers on `BaseComputer`:

```python
pc.set_coordinate_mapping(screenshot_size=shot.size, screen_size=(1920, 1080))
pc.to_screen_coordinates(640, 360)
pc.to_screenshot_coordinates(960, 540)
```

---

## 8. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `ModuleNotFoundError: mss/pyautogui/PIL` | Base dependencies missing | `pip install vision-computer` or `pip install -r requirements.txt` |
| `ScreenShotError: BitBlt` / `ImageGrab: screen grab failed` | Headless/session-0/RDP-disconnected desktop | Run in an interactive desktop session; reconnect RDP; do not run as a service in session 0 |
| `ComputerConnectionError: native Wayland is NOT IMPLEMENTED` | Wayland session without `DISPLAY` | Log into an X11/Xorg session or run under XWayland |
| Clicks land on the wrong spot | Stale screenshot, DPI scaling, remote-desktop scaling, multi-monitor offset | Take a fresh screenshot immediately before clicking; call `vision-computer doctor`; test at 100% display scaling |
| Template score low / not found | UI changed, scale/theme/font changed, template too small or flat | Re-capture the template; use a distinctive crop ≥ 30×30; set `--threshold 0.8`; restrict `region` |
| OCR unavailable | No Windows OCR language pack / no Tesseract | Install Tesseract or verify Windows OCR; check `OCRLocator().unavailable_reason` |
| Model locator says NOT VERIFIED | No API key | Set `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` |
| `PermissionError` / black screenshots on macOS | Missing Screen Recording/Accessibility permission | Grant both to the terminal/IDE/Python binary, then restart it |
| Input does nothing on Windows | Target app runs elevated | Run Vision Computer elevated |
| `紧急停止` / `FailSafeException` | Mouse entered the top-left corner | Move the mouse away; call `/resume` or `tools.resume()` |
| `操作太频繁` rate-limit error | More than `max_actions_per_min` actions | Raise `--rate` or pace the automation |
| `Template exists` when saving | Name collision | Pass `overwrite=True` or choose another name |
| `UnicodeEncodeError` in a terminal | Console encoding cannot print Chinese/emoji | Set `PYTHONIOENCODING=utf-8` or `chcp 65001` on Windows |
| HTTP `401` | Missing/incorrect bearer token | Use the token printed at startup or set `COMPUTER_TOKEN` |
| HTTP `403` for browser requests | Origin/Host check rejected the request | Add `--allowed-origin` / `--allowed-host` (only if you trust the origin) |
| `pip install` cannot find the package | 0.1.0 not published yet | Install from the wheel/sdist or the source tree |

Diagnostics to include in a bug report:

```bash
vision-computer doctor
python -c "import sys, platform; print(sys.version, platform.platform())"
vision-computer --version
python -m unittest discover -s tests
```

---

## 9. Verification status and limitations

- **No platform is fully SUPPORTED.** Windows is PARTIALLY VERIFIED; macOS and
  Linux X11 are NOT VERIFIED; Wayland and Android are NOT IMPLEMENTED.
- The test host is a Windows session-0 environment: real screenshot capture and
  physical input delivery could not be observed. All 12 environment-gated
  tests are marked NOT VERIFIED, never faked.
- Template matching is literal: it does not understand UI semantics. Themes,
  zoom, fonts and layouts can break templates.
- Macros replay coordinates in order. They do not react to unexpected UI
  unless you add `wait_for`/`click_image` steps or use the rule engine.
- The rule engine polls at a fixed interval; it is not an event-driven hook.
- Anti-cheat systems may flag synthetic input. Do not use this in games or
  other contexts where automation is prohibited.
- Model-backed features send screenshots to the configured provider.

---

## 10. Where to go next

- [`API_REFERENCE.md`](API_REFERENCE.md) — every public class and signature.
- [`PLUGIN_GUIDE.md`](PLUGIN_GUIDE.md) — build and package a plugin.
- [`DEPLOYMENT.md`](DEPLOYMENT.md) — production security and performance.
- [`../ARCHITECTURE.md`](../ARCHITECTURE.md) — design and dependency rules.
- [`../PLATFORM_SUPPORT.md`](../PLATFORM_SUPPORT.md) — per-platform evidence.
- [`README_ZH.md`](README_ZH.md) — 原中文使用说明.
