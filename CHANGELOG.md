# Changelog

All notable changes to Vision Computer are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

The distribution version is independent from the plugin API version (`1.0`)
and the plugin core protocol version (`1.0.0`).

---

## [Unreleased]

### Changed — BREAKING: namespaced package layout

- All framework packages now install under the `vision_computer` namespace:
  `vision_computer.core`, `vision_computer.interfaces`,
  `vision_computer.computer`, `vision_computer.locator`,
  `vision_computer.automation`, `vision_computer.runtime` and
  `vision_computer.plugins`. The generic top-level packages (`core`,
  `computer`, `runtime`, `locator`, `plugins`, `interfaces`, `automation`) are
  no longer installed, so they cannot collide with other projects.
- Import paths changed accordingly, for example `from computer import
  get_computer` is now `from vision_computer.computer import get_computer`,
  and `from core.models import Screenshot` is now
  `from vision_computer.core.models import Screenshot`.
- `pyproject.toml` package list, package data (`vision_computer.locator`),
  dynamic version source (`vision_computer.core.version`) and `MANIFEST.in`
  paths updated for the new layout.
- Root command-line modules (`computer_server`, `vision_agent`,
  `macro_runner`, `rule_runner`, `compat`, ...) remain top-level modules, so
  `python computer_server.py` and the `vision-computer` console script keep
  working unchanged.
- Tests, examples and `verify_phase1.py` updated to the new import paths.

### Fixed

- Importing `vision_computer.computer.desktop` (and the `macro_runner`,
  `rule_runner`, `vision_agent` modules) with a missing dependency no longer
  calls `sys.exit()` at import time, which used to terminate the host process
  and abort pytest collection. These modules now raise `ImportError` with an
  actionable installation message; `sys.exit()` remains only inside CLI
  `main()` functions.

---

## [0.1.0] — 2026-12-06

First packaged alpha release. It consolidates the Phase 1–5 architecture and
adds distribution, documentation and release tooling (Phase 6).

### Added — packaging and release (Phase 6)

- `pyproject.toml` with PEP 621 metadata, PEP 517 setuptools build, dependency
  and optional-dependency declarations, and the `vision-computer` console
  script.
- `setup.py` compatibility shim for legacy pip/setuptools.
- `MANIFEST.in` including README, LICENSE, docs, examples, demo and tests in the
  source distribution.
- MIT `LICENSE`.
- `core/version.py` with `__version__ = "0.1.0"`; exported from `core`.
- Unified `vision-computer` CLI (`serve`, `agent`, `macro`, `rule`, `tools`,
  `doctor`, `version`) that forwards all arguments to the existing scripts.
- Documentation: `docs/USER_GUIDE.md`, `docs/API_REFERENCE.md`,
  `docs/PLUGIN_GUIDE.md`, `docs/DEPLOYMENT.md`, plus the preserved
  `docs/README_ZH.md`.
- Examples: `examples/basic_screenshot.py`, `examples/find_and_click.py`,
  `examples/macro_example.json`, `examples/rule_example.json`,
  `examples/plugin_example/`.
- `RELEASE_CHECKLIST.md` and this changelog.

### Added — core architecture (Phase 1)

- `core/` — standard-library-only models, errors, configuration, events,
  logging, lifecycle and version.
- `interfaces/` — `ComputerInterface`, `LocatorInterface`, `PluginInterface`,
  `Storage` ports.
- `runtime/` — computer/locator/plugin registries, dependency resolver,
  filesystem storage, bootstrap.
- `computer/` — `BaseComputer`, shared mss/pyautogui/pyperclip engine, Windows
  / macOS / Linux backends, window layer.
- `locator/` — `BaseLocator`, `ImageLocator`, `RegionLocator`.
- Compatibility layer (`compat.py`) and root shims preserving every legacy
  import, CLI, tool schema and JSON format.
- `verify_phase1.py`: 22 real-execution architecture/compatibility checks.

### Added — Computer Engine (Phase 2)

- Unified device/screen/coordinate models with validation.
- Injective coordinate mapping across screenshot scale, DPI, monitor origin
  and 0/90/180/270 rotation.
- Per-action wall-clock timeout, cooperative cancellation tokens, overlap
  protection and structured results.
- Structured JSON action logging, events and metrics.
- Real capture via mss with a Pillow `ImageGrab` fallback and real
  pyautogui/pyperclip input paths.

### Added — Locator Engine (Phase 3)

- OpenCV `TM_CCOEFF_NORMED` template matching with a pure-NumPy FFT fallback.
- Multi-scale search (`0.5, 0.75, 1.0, 1.25, 1.5`) and `locate_all` with
  non-maximum suppression.
- `RegionLocator` with absolute and relative regions.
- `OCRLocator` with Windows.Media.Ocr and Tesseract backends, honest
  NOT VERIFIED mode when unavailable.
- `ModelVisionLocator` with Anthropic/OpenAI providers and lazy SDK imports.
- `wait_until`, `verify` and `verify_at` with timeout-aware polling.
- Benchmark: **29/31 = 93.5%** template accuracy; `locate()` average
  **116.48 ms** across 30 runs.

### Added — Automation and plugins (Phase 4)

- `MacroEngine`: conditional steps, per-step timeout, retries, failure policy,
  cancellation, dry-run and structured recording.
- `RuleEngine`: declarative image/variable/all/any/not conditions, cooldowns,
  max-times, stop/idle conditions, captcha/verification pause-resume, dry-run
  and execution recording.
- `macro_runner.py` and `rule_runner.py` rebuilt on the engines with every CLI
  flag preserved; the Anthropic SDK is now imported lazily.
- Plugin system: manifest validation, `BasePlugin`/`PluginTool`, JSON-schema
  argument validation, filesystem install/enable/disable/uninstall, dependency
  resolution and rollback.
- Example plugins: browser, WeChat, Excel.

### Added — cross-platform backends (Phase 5)

- Windows: explicit nine-method backend; real Win32 DPI APIs; monitor
  enumeration, native↔mss mapping and per-monitor capture; mss + ImageGrab
  fallback; pyautogui/pyperclip input.
- macOS: explicit nine-method backend; Quartz windows; permission and Retina
  diagnostics.
- Linux X11: explicit nine-method backend; wmctrl/xdotool windows.
- Wayland: documented limitations, unsupported capability, explicit warning
  and connection guard. **NOT IMPLEMENTED.**
- Android: documented ADB/Accessibility/root options and an explicit
  **NOT IMPLEMENTED** placeholder.
- Cross-platform contract/integration suite (17/17 pass) proving identical
  ports and engine behaviour.
- Performance benchmarks for `locate()` at 640×480, 1280×720 and 1920×1080,
  click call-path latency and Windows backend overhead.

### Changed

- The default distribution metadata and version are now `vision-computer`
  `0.1.0`; `__version__` is exposed from `core`/`core.version`.
- A single `vision-computer` console script is installed. All classic scripts
  remain available and unchanged.

### Compatibility

- 18 tool names/descriptions/schemas/read-only flags unchanged (frozen
  contract hash `9c06c0bdb1fa4da0775cd103a5433befbf02c7cd3e4754552e20075833e6afd1`).
- MCP/HTTP endpoints, CLI flags and legacy imports unchanged.
- `python verify_phase1.py` → 22/22.

### Known issues

1. **No platform is fully SUPPORTED.** Windows is PARTIALLY VERIFIED; macOS
   and Linux X11 are NOT VERIFIED; Wayland and Android are NOT IMPLEMENTED.
2. **Windows session 0 blocks capture and physical input.** The test host
   reports `BitBlt`/`ImageGrab` failures; four Windows backend tests and one
   screenshot-latency test are NOT VERIFIED with the exact OS error.
3. **No macOS or Linux X11 hardware was available.** Those backends are
   code-complete but have never executed on their target OS.
4. **Multi-monitor and mixed-DPI hardware are unverified.** Detection, mapping
   and per-monitor capture are implemented and tested on one display.
5. **Physical input delivery is not claimed** even when the pyautogui call
   returns successfully. Performance numbers measure call-path cost only.
6. **Wayland and Android are not implemented.**
7. **Window enumeration/focus is unverified on all platforms.**
8. **Rotated-display support is math-only** (0/90/180/270 round-trips).
9. **`computer_tools.py` remains a large facade**; splitting it would risk the
   frozen tool contract.
10. **No CI matrix yet.** All results come from one Windows host; platform
    claims require running the same suites on each OS.
11. **Plugin tools are not exposed by the 18-tool MCP/REST server.** The
    plugin manager/registry exists; wiring is application work.
12. **The HTTP server has a single bearer-token auth layer.** It is not
    multi-tenant and must stay behind a trusted proxy if exposed remotely.

### Platform support status (0.1.0)

| Platform | Status |
|---|---|
| Windows 11 | **PARTIALLY VERIFIED** |
| macOS | **NOT VERIFIED** (no hardware) |
| Linux X11 | **NOT VERIFIED** (no environment) |
| Wayland | **NOT IMPLEMENTED** |
| Android | **NOT IMPLEMENTED** |
| Multi-monitor | **PARTIALLY VERIFIED** (one display) |
| DPI scaling | **PARTIALLY VERIFIED** (96 DPI real; 120–240 synthetic) |

### Test baseline

- Full suite at the end of Phase 5: **212 tests — 200 pass, 0 fail, 12 NOT
  VERIFIED**.
- Phase 1 verification: **22/22**.
- 18/18 tools.
- Phase 6 packaging/build/install results are recorded in `PHASE_6_REPORT.md`.

---

## Unreleased

No changes yet.
