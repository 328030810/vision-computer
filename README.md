# Vision Computer

**Pixel-level desktop automation for Python.** Vision Computer captures the
screen, finds UI elements by image, OCR, region or an optional vision model,
and drives the real mouse and keyboard. It ships a capture/input engine,
locator engine, macro engine, reactive rule engine, plugin system, and 21
model-independent tools exposed over MCP stdio, HTTP and REST.

Everything works from pixels: no DOM, no accessibility tree, no per-application
driver. The same framework can automate a browser, a desktop app, a terminal,
or a game launcher.

> **Status: 0.1.0 (alpha).** The API is usable and versioned, but no platform is
> currently claimed fully *supported*. See the
> [platform support matrix](#platform-support-matrix) and
> [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) before production use.

---

## Features

- **Computer Engine** — one `ComputerInterface` over real `mss` capture,
  `pyautogui` pointer/keyboard input and `pyperclip` clipboard typing.
  Includes DPI-aware coordinate mapping, per-action timeout, cooperative
  cancellation, structured results, and dry-run mode.
- **Locator Engine** — OpenCV template matching with a pure-NumPy fallback,
  multi-scale search, region search, Windows OCR / Tesseract OCR, and an
  optional Anthropic/OpenAI model locator. Measured template accuracy:
  **29/31 = 93.5%** on the Phase 3 benchmark (see
  `PHASE_3_REPORT.md`).
- **Automation Engine** — `MacroEngine` replays JSON macros with conditions,
  retries, timeouts and cancellation; `RuleEngine` watches the screen and
  reacts to rules, with pause/resume for captcha or verification screens.
- **Plugin System** — manifest validation, entrypoint loading, dependency and
  version resolution, install/enable/disable/uninstall lifecycle, and
  JSON-schema-validated plugin tools.
- **21 model-independent tools** — `screenshot`, `zoom`, `click`, `drag`,
  `path`, `move`, `scroll`, `type_text`, `press_key`, `wait`,
  `cursor_position`, `save_template`, `list_templates`, `find_image`,
  `wait_for_image`, `click_image`, `click_text`, `run_rules`, `run_command`,
  `list_windows`, `focus_window`.
- **Every agent, one server** — MCP over stdio, MCP over HTTP, REST
  (`/tools`, `/call/<tool>`, `/openapi.json`, `/health`), plus provider-ready
  schemas for OpenAI, Anthropic, Gemini and MCP.
- **Reference Claude agent** — `vision_agent.py` uses the Claude computer-use
  toolset and can record successful runs into locally replayable macros.
- **Safety controls** — read-only mode, tool allowlists, dry-run, action rate
  limiting, audit logs, window locking, and the pyautogui corner fail-safe.

---

## Installation

Python **3.9+** is required on macOS and Linux; **Windows requires Python
3.12 or newer** (the Rust screen-capture engine is built for Python 3.12+).
Run it on the machine whose screen you want to control.

```bash
pip install vision-computer
```

**Windows:** the screen-capture engine (`vc-screenshot`, source in
[`rust-screenshot/`](rust-screenshot/)) is installed together with
`vision-computer`. It is not on PyPI, so build it once from a source checkout
(needs Python 3.12+, the Rust toolchain and the MSVC build tools) and install
both wheels with one command:

```powershell
powershell -ExecutionPolicy Bypass -File build_windows.ps1
pip install vision-computer --find-links dist
```

On Windows with Python older than 3.12 the first capture raises
`Windows screen capture requires Python 3.12 or newer`. macOS and Linux do not
install or use `vc-screenshot`.

Optional extras:

```bash
pip install "vision-computer[opencv]"     # fast OpenCV template matching
pip install "vision-computer[anthropic]"  # Claude vision agent
pip install "vision-computer[openai]"     # OpenAI examples / model locator
pip install "vision-computer[gemini]"     # Gemini example
pip install "vision-computer[all]"        # all of the above
pip install "vision-computer[dev]"        # pytest, black, flake8, build, twine
```

The 21-tool server only needs the base install. `opencv-python-headless` is
optional; without it the locator falls back to NumPy (slower, same results).
NumPy is a base dependency because the fallback matcher needs it.

### Import namespace

**Changed in 0.1.0:** all framework packages live under the `vision_computer`
namespace. Top-level imports such as `import core`, `import computer` or
`import locator` are no longer installed and raise `ModuleNotFoundError`.

```python
import vision_computer
from vision_computer.computer import get_computer
from vision_computer.core.models import Screenshot
from vision_computer.locator.image_locator import ImageLocator
```

The command-line modules at the repository root (`computer_server.py`,
`vision_agent.py`, `macro_runner.py`, `rule_runner.py`, `compat.py`, ...) remain
top-level modules, so `python computer_server.py` and `python vision_agent.py`
keep working unchanged. See [`CHANGELOG.md`](CHANGELOG.md).

### Platform prerequisites

| Platform | What to install / enable |
|---|---|
| **Windows** | **Python 3.12+**; build and install the bundled screenshot engine as shown above. Run as administrator only if you automate elevated apps. |
| **macOS** | Grant **Screen Recording** and **Accessibility** to your terminal/IDE. Optional: `pip install pyobjc-framework-Quartz` for window enumeration. |
| **Linux X11** | `sudo apt install python3-tk python3-dev xclip wmctrl` (X11 session, not Wayland). |
| **Linux Wayland** | **Not implemented.** Use an X11/XWayland session with `DISPLAY` set. |
| **Android** | **Not implemented.** |

---

## Quick start

### Screenshot → locate → click

```python
from vision_computer.computer import get_computer
from vision_computer.locator.image_locator import ImageLocator

# Auto-selects the Windows / macOS / Linux-X11 backend.
with get_computer() as pc:
    shot = pc.get_screenshot(save_path="screen.png")

    # A bare name resolves to templates/login_button.png.
    result = ImageLocator("templates").locate(
        shot, "login_button.png", threshold=0.85
    )

    if result.found:
        x, y = result.center
        pc.click(x, y)
        print(f"clicked ({x:.0f}, {y:.0f}) confidence={result.confidence:.3f}")
    else:
        print(f"not found; best confidence={result.confidence:.3f}")
```

Create the template from a crop of the screenshot you just took:

```python
from vision_computer.locator.image_locator import ImageLocator

shot = pc.get_screenshot()
crop = shot.image.crop((100, 200, 220, 240))
ImageLocator("templates").save_template(
    "login_button", crop, recorded_size=shot.size
)
```

Or use the `save_template` tool from a running server, where the last
screenshot is retained in-process (see `AGENT_TOOL.md`).

### One CLI

```bash
vision-computer --version
vision-computer tools mcp                 # 21 tool definitions as JSON
vision-computer doctor                    # dependency / window diagnostics
vision-computer serve --list-tools mcp    # same as computer_server.py
vision-computer serve --http 8765         # MCP + REST server
vision-computer agent "open the calculator and compute 123*456"
vision-computer macro examples/macro_example.json --dry-run --countdown 0
vision-computer rule examples/rule_example.json --dry-run --countdown 0
```

The classic scripts remain first-class and accept every historical flag:

```bash
python computer_server.py --http 8765
python computer_server.py --list-tools openai --read-only
python vision_agent.py "打开计算器,算一下 123*456"
python macro_runner.py macros/daily.json --fast
python rule_runner.py rules.json --poll 0.05
```

### Pick a backend or locator explicitly

```python
from vision_computer.computer import get_computer
from vision_computer.locator.region_locator import RegionLocator

pc = get_computer("windows", max_edge=1600, dry_run=False)
locator = RegionLocator(region=(0, 0, 800, 600), relative=False)
```

---

## Architecture overview

```text
                    ┌──────────────────────────────────────────────┐
 Applications       │ vision_agent │ macros │ rules │ plugins      │
                    ├──────────────────────────────────────────────┤
 Automation         │ automation/  MacroEngine · RuleEngine       │
                    ├──────────────────────────────────────────────┤
 Ports              │ interfaces/  Computer · Locator · Plugin    │
                    ├──────────────────────────────────────────────┤
 Engines            │ computer/    Windows · macOS · Linux-X11    │
                    │ locator/     Image · Region · OCR · Model   │
                    ├──────────────────────────────────────────────┤
 Foundation         │ core/  models · errors · config · events ·  │
                    │        logging · lifecycle · version        │
                    │ runtime/  registries · plugin manager       │
                    └──────────────────────────────────────────────┘
```

All seven framework packages live under `vision_computer/`:

- `vision_computer/core/` is standard-library only and has no adapter or
  AI-SDK imports.
- `vision_computer/interfaces/` defines the four ports: Computer, Locator,
  Plugin, Storage.
- `vision_computer/automation/` depends only on the ports and `core/`; an AST
  test enforces it.
- `vision_computer/computer/` and `vision_computer/locator/` hold concrete
  platform/algorithm adapters.
- `vision_computer/runtime/` owns registries, dependency resolution and plugin
  installation.
- Root modules (`computer_tools.py`, `computer_server.py`, `vision_agent.py`,
  `macro_runner.py`, `rule_runner.py`) are the stable application surface and
  preserve the legacy APIs.

Full design documents: [`ARCHITECTURE.md`](ARCHITECTURE.md),
[`INTERFACE_SPEC.md`](INTERFACE_SPEC.md),
[`PLATFORM_SUPPORT.md`](PLATFORM_SUPPORT.md).

---

## Platform support matrix

Statuses are deliberately strict: code completion is not support. A platform
is only **SUPPORTED** after the full suite passes on real hardware.

| Platform | Implementation | Runtime verification | Overall |
|---|---|---|---|
| **Windows 11** | Complete: mss + Pillow fallback, pyautogui/pyperclip, Win32 DPI, monitor enumeration | DPI, monitor, dispatch, clipboard and coordinate math **PASS**; real capture and physical input **NOT VERIFIED** (test host runs in session 0) | **PARTIALLY VERIFIED** |
| **macOS** | Complete: mss/CoreGraphics, Quartz events, Cmd+V, permission diagnostics | None (no macOS hardware) | **NOT VERIFIED** |
| **Linux X11** | Complete: mss/X11, XTEST, wmctrl/xdotool | None (no X11 environment) | **NOT VERIFIED** |
| **Wayland** | Documented limitations only | — | **NOT IMPLEMENTED** |
| **Android** | Explicit failure placeholder | — | **NOT IMPLEMENTED** |
| **Multi-monitor** | Detection, mapping and per-monitor capture on Windows | One display only; 2+ displays **NOT VERIFIED** | **PARTIALLY VERIFIED** |
| **DPI scaling** | Win32 DPI APIs + injective coordinate mapper | 96 DPI real + 120–240 DPI synthetic **PASS**; scaled hardware **NOT VERIFIED** | **PARTIALLY VERIFIED** |

Re-verification instructions per platform: [`PLATFORM_SUPPORT.md`](PLATFORM_SUPPORT.md).

---

## Documentation

| Document | Contents |
|---|---|
| [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) | Installation, configuration, basic/advanced usage, troubleshooting |
| [`docs/API_REFERENCE.md`](docs/API_REFERENCE.md) | Every public API: Computer, Locator, MacroEngine, RuleEngine, Plugin, models |
| [`docs/PLUGIN_GUIDE.md`](docs/PLUGIN_GUIDE.md) | Manifest format, lifecycle, example plugin, packaging and testing |
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | Production deployment, security hardening, performance tuning |
| [`docs/README_ZH.md`](docs/README_ZH.md) | 原中文使用说明(历史版本) |
| [`AGENT_TOOL.md`](AGENT_TOOL.md) | The 21-tool contract and MCP/HTTP surface |
| [`CHANGELOG.md`](CHANGELOG.md) | Release history and known issues |
| [`RELEASE_CHECKLIST.md`](RELEASE_CHECKLIST.md) | Pre-release, release, post-release steps |

The documentation and examples ship in the source distribution (`sdist`) and
the project repository. Relative links above resolve there; the wheel contains
the runtime package. On the PyPI page, use the release's source distribution
for the full documentation tree.

---

## Testing and verification

```bash
python -m unittest discover -s tests     # full suite
python verify_phase1.py                  # 22 architecture/compatibility checks
python -m computer_server --list-tools mcp   # 21 tools
```

Phase 5 baseline: **212 tests — 200 pass, 0 fail, 12 NOT VERIFIED**. The 12
NOT VERIFIED tests are environment-gated (Windows session 0 capture/input,
missing macOS/Linux hardware, no model API key); they are never counted as
passes. See [`PHASE_5_REPORT.md`](PHASE_5_REPORT.md) and
`INTEGRATION_TEST_REPORT.md`.

Run the package smoke test:

```bash
python -m build
python -m venv .venv
# Windows:
.venv/Scripts/pip install dist/vision_computer-0.1.0-py3-none-any.whl
.venv/Scripts/vision-computer tools mcp
# macOS/Linux:
# .venv/bin/pip install dist/vision_computer-0.1.0-py3-none-any.whl
# .venv/bin/vision-computer tools mcp
```

---

## Safety

- **Emergency stop:** slam the mouse into the **top-left corner**; pyautogui's
  fail-safe aborts the action. `Ctrl+C` also stops local CLIs.
- **Dry-run first:** every input path supports dry-run. Use
  `--dry-run`/`dry_run=True` until the flow is understood.
- **Read-only / allowlists:** `--read-only` exposes only the five observation
  tools; `--tools` narrows the surface further.
- **Untrusted content:** web pages and documents can contain prompt-injection
  instructions. Do not run agents against logged-in sensitive accounts
  unattended.
- **Screenshots leave the machine** when you use a model-backed agent or
  locator. Do not display secrets.
- **No security boundary:** this framework controls a real desktop with your
  privileges. It is not a sandbox and is not safe for multi-tenant use.

Production guidance: [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

---

## License

MIT — see [`LICENSE`](LICENSE).

Version `0.1.0`. The plugin API version is `1.0` and the plugin core protocol
version is `1.0.0`; these are independent from the distribution version.
