# Phase 4 Report — Automation Engine and Plugin System

**Project:** Vision Computer (`C:\Users\weiyi\Temp\VisionComputer`)
**Phase:** 4 — Macro Engine, Rule Engine, Plugin System
**Date:** 2026-12-05
**Status:** COMPLETE — stopped for approval; Phase 5 not started
**Companion documents:** `MACRO_ENGINE_SPEC.md`, `RULE_ENGINE_SPEC.md`,
`PLUGIN_DEVELOPMENT_GUIDE.md`

---

## 1. Executive summary

Phase 4 adds two independent application-level layers on top of the Phase 1–3
architecture:

1. **Automation Engine** (`automation/`)
   * `MacroEngine` executes recorded JSON macros sequentially with conditional
     steps, per-step timeout, cancellation, retry, failure policy and complete
     execution recording.
   * `RuleEngine` polls the screen, evaluates declarative conditions, executes
     actions, and supports **pause on captcha/verification** with manual
     resume, plus execution recording.
   * Both engines import **only** `core/`, `interfaces/` and automation-internal
     helpers. They never import `computer/` backends, `locator/`
     implementations, PyAutoGUI/mss/Pillow, or an AI SDK. An AST test enforces
     this.
   * `macro_runner.py` and `rule_runner.py` were refactored onto the engines
     while keeping every CLI flag and the legacy helper signatures.
   * `rule_runner.py` no longer imports `anthropic` at module load. Local rule
     mode now works without the Anthropic SDK; the SDK is imported lazily only
     inside `assist()` when `--ask-claude` is used.

2. **Plugin System** (`plugins/`, `runtime/`)
   * `plugins/manifest.py` — full manifest validation: name, version,
     description, entrypoint, dependencies, `min_core_version`, API version.
   * `plugins/base.py` — `BasePlugin` (implements `PluginInterface`),
     `PluginTool`, and a shared `PluginToolRegistry` with JSON-schema-subset
     argument validation.
   * `runtime/plugin_registry.py` — real filesystem manager:
     `install_plugin`, `enable_plugin`, `disable_plugin`, `uninstall_plugin`,
     `list_plugins`, `get_plugin_info`; copies directories, imports entrypoints,
     registers/unregisters tools, rolls back failed installs.
   * `runtime/dependency_resolver.py` — `check_plugin_dependencies`,
     `check_version_conflict`, `resolve_dependencies` (optional auto-install
     through an installer port), in addition to the Phase 1 resolver.
   * Three example plugins: `browser_plugin` (3 tools), `wechat_plugin`
     (2 tools), `excel_plugin` (2 tools). All application-specific logic lives
     in `plugins/`, never in `core/`.

**Test result headline:** 62 new Phase 4 tests, **58 pass, 0 fail, 4 NOT
VERIFIED** (live desktop, live browser, live WeChat, live Excel UI). The full
suite is **166 tests, 159 pass, 0 fail, 7 NOT VERIFIED** (the 3 pre-existing
locator/computer environment skips included). Phase 1 verification remains
**22/22**, all legacy imports succeed, and the 18 tools are unchanged.

---

## 2. Task mapping

| # | Task | Status | Evidence |
|---|---|---|---|
| 1 | `automation/` with Macro/Rule engines | **Complete** | `automation/macro_engine.py`, `automation/rule_engine.py`, `actions.py`, `conditions.py`, `errors.py` |
| 2 | Refactor `macro_runner.py` to MacroEngine; CLI unchanged | **Complete** | `macro_runner.py`; same 12 flags; legacy `run_image_step`/`anchor_diff` kept |
| 3 | Refactor `rule_runner.py` to RuleEngine; CLI unchanged | **Complete** | `rule_runner.py`; same 12 flags; `assist` signature kept; Anthropic import is lazy |
| 4 | `plugins/` with `base.py`, `manifest.py` | **Complete** | `BasePlugin`, `PluginTool`, `PluginToolRegistry`, `Manifest`, `load_manifest`, `validate_manifest` |
| 5 | Plugin manager install/enable/disable/uninstall/list/info | **Complete** | `runtime/plugin_registry.py::PluginRegistry` new methods |
| 6 | Dependency resolver functions | **Complete** | `runtime/dependency_resolver.py` new dataclasses/functions/methods |
| 7 | Three example plugins | **Complete / partially NOT VERIFIED** | `plugins/examples/{browser,wechat,excel}_plugin/`; live app behavior explicitly NOT VERIFIED |
| 8 | `tests/test_automation.py` | **Complete — 25 tests, 24 pass, 1 NOT VERIFIED** | Sequential, conditional, timeout, retry, rule condition, captcha pause/resume, recording |
| 9 | `tests/test_plugin.py` | **Complete — 37 tests, 34 pass, 3 NOT VERIFIED** | Manifest, install, enable/disable, dependencies, uninstall, examples, real Excel read |
| 10 | Run all tests and record results | **Complete** | §7 |

---

## 3. Files created / modified

### 3.1 Created

| File | Lines | Purpose |
|---|---:|---|
| `automation/__init__.py` | 101 | Public exports |
| `automation/errors.py` | 47 | Automation error hierarchy (core-only) |
| `automation/actions.py` | 416 | Legacy action-name → ComputerInterface adapter, interpolation, scaling helpers |
| `automation/conditions.py` | 598 | Image/variable/all/any/not/callable conditions |
| `automation/macro_engine.py` | 851 | `MacroEngine`, steps, records, retry/timeout/cancel/dry-run |
| `automation/rule_engine.py` | 1101 | `RuleEngine`, rules, pause/resume, records |
| `plugins/__init__.py` | 30 | Plugin exports |
| `plugins/base.py` | 571 | `BasePlugin`, `PluginTool`, `PluginToolRegistry`, schema validation |
| `plugins/manifest.py` | 341 | Manifest load/validation (`min_core_version` included) |
| `plugins/examples/browser_plugin/manifest.json` | 15 | Browser plugin metadata |
| `plugins/examples/browser_plugin/plugin.py` | 172 | `open_url`, `click_link`, `fill_form` |
| `plugins/examples/wechat_plugin/manifest.json` | 15 | WeChat plugin metadata |
| `plugins/examples/wechat_plugin/plugin.py` | 148 | `find_contact`, `send_message` |
| `plugins/examples/excel_plugin/manifest.json` | 16 | Excel plugin metadata |
| `plugins/examples/excel_plugin/plugin.py` | 184 | `open_workbook`, `read_cell` |
| `tests/test_automation.py` | 637 | 25 automation tests |
| `tests/test_plugin.py` | 579 | 37 plugin tests |
| `PHASE_4_REPORT.md` | — | This report |
| `MACRO_ENGINE_SPEC.md` | — | Macro Engine specification |
| `RULE_ENGINE_SPEC.md` | — | Rule Engine specification |
| `PLUGIN_DEVELOPMENT_GUIDE.md` | — | Third-party plugin guide |

### 3.2 Modified

| File | Change |
|---|---|
| `macro_runner.py` | CLI shell now builds a `ComputerInterface` + `ImageLocator` and runs `MacroEngine`; countdown, `--verify` anchor guard and legacy helper names preserved; no `vision_agent` import |
| `rule_runner.py` | CLI now uses `RuleEngine`; lazy Anthropic import inside `assist()`; same flags/outputs; local mode no longer needs an AI SDK |
| `runtime/plugin_registry.py` | Added `PluginInfo`, record fields, filesystem manager methods, entrypoint loader, rollback, tool integration |
| `runtime/dependency_resolver.py` | Added `validate_spec`, `DependencyCheck`, `DependencyResolution`, `check_plugin_dependencies`, `check_version_conflict`, `resolve_dependencies`, resolver methods |
| `runtime/__init__.py` | Exports the new resolver/plugin APIs |

### 3.3 Not modified

* `core/` — untouched; still standard-library only.
* `interfaces/` — untouched; `PluginInterface` and the two ports are unchanged.
* `computer/`, `locator/` implementations.
* `computer_tools.py`, `computer_server.py`, `vision_agent.py`, `computer_core.py`.
* The 18 tool definitions and the frozen provider contract.

---

## 4. Automation Engine design (summary)

Full details: `MACRO_ENGINE_SPEC.md`, `RULE_ENGINE_SPEC.md`.

### 4.1 Dependency direction

```
macro_runner.py / rule_runner.py        (composition roots: build real adapters)
            │
            ▼
automation.macro_engine / automation.rule_engine
            │  (only these)
            ├── automation.actions       (name mapping, scaling, interpolation)
            ├── automation.conditions    (image / variable / boolean conditions)
            ├── automation.errors
            ├── core.models / core.errors
            └── interfaces.computer / interfaces.locator
```

* No `computer.*`, `locator.*`, `pyautogui`, `mss`, `PIL`, `numpy`, `cv2`,
  `anthropic`, `openai`, `google`, `mcp` import exists in `automation/`.
* `tests.test_automation.AutomationArchitectureTests` enforces this with an AST
  scan.
* Backend selection happens only in the CLI composition roots.

### 4.2 Macro Engine

* Sequential steps; optional `if`/`condition`; variables and `${name}`
  interpolation.
* Legacy 17-action vocabulary translated to the 7 ComputerInterface verbs.
* Per-step `timeout` runs the action in a daemon worker; on expiry the engine
  records `timed_out`, asks the Computer to cancel, and never waits for the
  blocked call.
* `retries` + `retry_delay`; `on_error: stop|continue`.
* Cancellation through `engine.cancel()`, an external event/token, or a
  `should_stop` predicate.
* `dry_run=True` performs no capture and no input.
* Every step produces a `StepRecord` (status, attempts, duration, output,
  error, condition result, screenshot version); the whole run produces a
  JSON-serializable `MacroResult`.

### 4.3 Rule Engine

* Polls `computer.get_screenshot()` and evaluates rules in order; first match
  fires.
* Image conditions use the Locator port; variable/boolean conditions use the
  runtime variable table.
* Stop rule, idle rules, cooldown, `max_times`, `unknown_after`, `on_unknown`,
  `max_actions`, `timeout`, `dry_run`.
* **Pause on captcha/verification:**
  * `rule.pause_on: "captcha" | "verification" | ...` forces a pause;
  * or a `pause_detector(PauseContext)` callable returns a truthy value;
  * the engine enters `paused`, calls `on_pause(PauseEvent)`, and blocks until
    `engine.resume()` / `event.resume()` or `pause_timeout`;
  * `pause_timeout` + `on_pause_timeout: stop|continue` control timeout
    behaviour; every pause is recorded (`PauseRecord`).
* Every fired rule produces a `RuleExecution`; the run produces a
  JSON-serializable `RuleEngineResult`.

---

## 5. Plugin system design

Full details: `PLUGIN_DEVELOPMENT_GUIDE.md`.

### 5.1 Layers

| Layer | File | Responsibility |
|---|---|---|
| Contract | `interfaces/plugin.py` (unchanged) | `PluginInterface`, `PluginManifest`, `PluginContext` |
| Authoring | `plugins/base.py` | `BasePlugin`, tools, tool registry, argument validation |
| Metadata | `plugins/manifest.py` | `manifest.json` load/validation, core-version check, entrypoint parsing |
| Management | `runtime/plugin_registry.py` | filesystem install, importlib loading, state machine, enable/disable/uninstall, tool wiring |
| Dependencies | `runtime/dependency_resolver.py` | installed-version checks, conflict detection, optional auto-install |
| Examples | `plugins/examples/*` | browser / WeChat / Excel automation |

### 5.2 Lifecycle

| Operation | Registry behaviour | Plugin behaviour |
|---|---|---|
| `install_plugin(source)` | validate manifest → check dependencies → copy to `<plugins_dir>/<name>` → import entrypoint → register | `install(context)` stores services |
| `enable_plugin(name)` | install if needed → `enable()` → collect registered tool names | `enable()` registers tools then `on_enable()` |
| `disable_plugin(name)` | `disable()` → remove tools → keep files | `disable()` unregisters tools then `on_disable()` |
| `uninstall_plugin(name)` | disable if needed → uninstall → remove tools/module/record → delete managed directory | `uninstall()` releases resources |
| `list_plugins()` / `get_plugin_info()` | `PluginInfo` with manifest, state, directory, tools, verification status | — |

### 5.3 Manifest validation

`Manifest.validate()` reports (does not crash on) problems:

* required non-empty `name` + character set;
* required valid `version`;
* non-empty `description`;
* `entrypoint` is a relative `.py` path (optional `:ClassName`), exists when a
  source directory is supplied, and cannot escape the plugin directory;
* `dependencies` is an object whose version specs parse;
* no self-dependency;
* `min_core_version` parses and is ≤ `CORE_VERSION` (`1.0.0`);
* `api_version` major matches the framework;
* `capabilities` is a list and `metadata` is an object.

### 5.4 Dependency management

* `check_plugin_dependencies(manifest, installed, available=...)` returns
  `DependencyCheck(ok, missing, incompatible, requirements, issues)`.
* `check_version_conflict(manifests)` detects duplicate names with different
  versions, incompatible requirements against an available version, and
  contradictory requirements even when the dependency is not installed yet
  (candidate versions around the declared bounds are tested).
* `resolve_dependencies(manifest, installed, auto_install=..., installer=...)`
  installs missing/incompatible dependencies through the supplied installer
  port and re-checks; without an installer it reports exactly what is missing.
* The manager uses these functions; `dependency_sources` maps dependency names
  to local source directories for auto-install. There is no remote registry in
  Phase 4.

### 5.5 Tool registry

* Global tool-name uniqueness; enabling a plugin registers its tools, disabling
  removes them, and failed enables roll back partial registrations.
* `PluginTool` carries a JSON-schema subset (`type`, `properties`, `required`,
  `items`, `enum`, `minimum`, `maximum`, `minLength`, `maxLength`,
  `additionalProperties: false`).
* Handlers return `ToolResult | dict | list | str | None`; errors become
  `ToolResult(is_error=True)` by default.

---

## 6. Example plugins and verification status

| Plugin | Tools | Structural verification | Live verification |
|---|---|---|---|
| `browser_plugin` | `open_url`, `click_link`, `fill_form` | Manifest valid, installed, tools registered, schemas checked | **NOT VERIFIED** — no live browser run |
| `wechat_plugin` | `find_contact`, `send_message` | Manifest valid, installed, tools registered, schemas checked | **NOT VERIFIED** — WeChat not running |
| `excel_plugin` | `open_workbook`, `read_cell` | Manifest valid, installed, tools registered | `read_cell` **VERIFIED** against a real `.xlsx` via openpyxl (values `"Hello"` and `42`); `open_workbook`/Excel UI **NOT VERIFIED** |

No application-specific code was added to `core/`.

---

## 7. Test results

### 7.1 Exact commands and counts

```
python -m unittest tests.test_automation
Ran 25 tests in 5.6s
OK (skipped=1)

python -m unittest tests.test_plugin
Ran 37 tests in 0.6s
OK (skipped=3)

python -m unittest discover -s tests
Ran 166 tests in 18.6s
OK (skipped=7)
```

| Suite | Tests | Pass | Fail | NOT VERIFIED (skipped) |
|---|---:|---:|---:|---:|
| `tests.test_automation` | 25 | 24 | 0 | 1 |
| `tests.test_plugin` | 37 | 34 | 0 | 3 |
| **Phase 4 total** | **62** | **58** | **0** | **4** |
| `tests.test_computer` | 35 | 35 | 0 | 0 |
| `tests.test_computer_integration` | 15 | 13 | 0 | 2 |
| `tests.test_locator` | 51 | 50 | 0 | 1 |
| `tests.test_locator_benchmark` | 3 | 3 | 0 | 0 |
| **Full discovery** | **166** | **159** | **0** | **7** |

### 7.2 What the automation tests prove (real code paths)

| Requirement | Test | Evidence |
|---|---|---|
| Sequential 3 steps in order | `test_three_steps_execute_in_order` | records `left_click → type → key`; Computer receives `click → type_text → press_key` |
| Conditional true executes | `test_image_condition_true_executes_step` | real `ImageLocator` finds the red-circle fixture; click executed |
| Condition false skips | `test_image_condition_false_skips_step` | negative fixture; step `skipped`; no input |
| Variable condition | `test_variable_condition_controls_execution` | one step executes, one is skipped |
| Timeout | `test_step_timeout_cancels_and_reports` | 0.5 s action with 0.05 s timeout returns `timeout` in <0.45 s; cancel requested |
| Retry 3 times then fail | `test_failed_step_retried_three_times_then_fails` | 4 attempts (initial + 3 retries), 4 real calls, `failed` |
| Retry recovers | `test_retry_recovers_when_action_succeeds` | success on attempt 3 |
| Failure policy | `test_on_error_continue_runs_remaining_steps` | step 2 still runs; run status `failed` |
| Cancellation | `test_external_cancellation` | `wait` interrupted, `cancelled` |
| Dry-run | `test_dry_run_does_not_inject_input_or_capture` | zero Computer calls/captures |
| Rule condition → click | `test_button_detected_then_click_at_match` | real template match; click equals bbox centre (0.01 px) |
| Stop condition | `test_stop_condition_stops_before_firing` | `stopped`, 0 fired, no input |
| Rule dry-run | `test_rule_engine_dry_run_fires_without_input` | 1 fired, 0 input, dry-run records |
| Unknown screen | `test_unknown_screen_paths` | `assist_limit` and `unknown_screen` |
| Captcha pause + resume | `test_captcha_pause_and_manual_resume` | engine thread blocks in `paused`; main thread confirms state; `resume()` lets the click run |
| Rule `pause_on` | `test_rule_pause_on_verification` | pause reason `verification`, resumed |
| Pause timeout | `test_pause_timeout_stops_without_actions` | `pause_timeout`, 0 clicks, pause marked `timed_out` |
| Architecture | `test_engine_modules_do_not_import_backends_or_ai_sdks` | AST scan of every `automation/*.py` |

The only mocked piece is the captcha **detection** callable, exactly as the task
allows. Every engine, condition, locator match, dispatcher, thread, event and
recording path is production code.

### 7.3 What the plugin tests prove (real filesystem/imports)

| Requirement | Test | Evidence |
|---|---|---|
| Valid manifest | `test_valid_manifest_passes` | zero problems |
| Missing name | `test_missing_name_fails` | reported |
| Invalid version | `test_invalid_version_fails` | reported |
| Other validation | description, entrypoint traversal/existence, invalid dep spec, `min_core_version`, strict load | reported |
| Install copies files | `test_install_copies_files_and_validates_manifest` | real copy; source kept; state `installed` |
| Install + enable tools | `test_install_enable_registers_tools` | `echo` tool callable |
| Enable/disable tools | `test_enable_registers_and_disable_unregisters_tools` | registry 0 → 1 → 0 → 1; files stay |
| Missing dependency | `test_missing_dependency_detected` | `DependencyError`; no partial copy |
| Version conflict | `test_version_conflict_between_plugins` | conflict string |
| Incompatible dependency | `test_incompatible_dependency_detected` | rejected |
| Auto-install dependency | `test_auto_install_dependency_from_source` | dependency installed first, both enabled |
| Resolver API | `test_resolve_with_installer`, `test_resolve_without_installer_reports` | actions/installed/issues |
| Uninstall | `test_uninstall_removes_files_tools_and_record` | directory deleted, tool removed, module removed, record gone |
| Examples | `test_example_plugin_tool_contracts`, `test_excel_read_cell_against_real_workbook` | tool names/schemas; real xlsx values |

### 7.4 NOT VERIFIED items (explicit)

| Item | Reason / where marked |
|---|---|
| Live desktop macro/rule execution and physical input | Host session rejects mss BitBlt and Pillow ImageGrab (same as Phase 2); `LiveDesktopNotVerifiedTests` skip |
| Browser plugin against a real browser | No live desktop browser environment; `test_browser_live_environment_not_verified` skip |
| WeChat plugin against the real client | WeChat not running; `test_wechat_live_environment_not_verified` skip |
| Excel `open_workbook` / Excel UI | No live Excel UI test; `test_excel_ui_not_verified` skip. `read_cell` is verified via openpyxl |
| `--ask-claude` assist loop | Needs `anthropic` + API key + real desktop; import is lazy and untested live |
| Remote plugin registry / network install | Not implemented by design in Phase 4 |
| Model locator live calls | Inherited Phase 3 NOT VERIFIED (no API key) |
| Tesseract OCR | Inherited Phase 3 NOT VERIFIED (binary absent) |

The `rule_runner.py --dry-run` CLI was started with a real rules file. It
printed the parsed rules and then exited with:

```
[停止] screen capture failed: ComputerError: ... BitBlt | PIL.ImageGrab: OSError: screen grab failed
```

This is the expected structured failure for this host, not a crash. The engine
above the capture call is covered by the tests with real port adapters.

### 7.5 Compatibility / regression checks

| Check | Result |
|---|---|
| `python -c "import computer_core; import computer_tools; import computer_server; import vision_agent; import macro_runner; import rule_runner"` | exit 0 |
| `python -m computer_server --list-tools mcp` | **18 tools** |
| `python verify_phase1.py` | **22/22 checks passed** |
| `python -m unittest tests.test_computer` | **35 tests OK** |
| `python -m unittest tests.test_locator` | **51 tests OK (1 NOT VERIFIED skip)** |
| `python -m unittest tests.test_computer_integration` | 15 tests OK (2 environment skips) |
| `python -m unittest tests.test_locator_benchmark` | 3 tests OK |
| `python macro_runner.py demo/macro_demo.json --dry-run --countdown 0` | exit 0, all 11 steps listed, no input |
| Importing `rule_runner` / `macro_runner` loads no `anthropic` module | confirmed (`'anthropic' in sys.modules` is `False`) |
| Automation AST audit | no `computer/`, `locator/`, backend or AI-SDK imports |

No public CLI flag, tool name/schema, HTTP endpoint or legacy import was
removed. `run_image_step` and `anchor_diff` keep their original signatures.

---

## 8. Known issues and limitations

1. **No live desktop verification on this host.** Capture is rejected by the
   session, so macro/rule execution is proven through real port adapters and
   fixture images, not a physical desktop. Re-run on an interactive desktop to
   convert this to PASS.
2. **A blocked backend call cannot be force-killed.** Step timeouts and
   cancellation are reported on time and `cancel_active_action()` is called,
   but a daemon worker may finish later. This mirrors the Phase 2 trade-off.
3. **Default pauses have no automatic timeout.** If a rule pauses and neither
   `pause_timeout` nor `resume()` is provided, the engine waits indefinitely.
   This is intentional for manual captcha solving but must be documented for
   headless use.
4. **Global plugin tool names.** Two plugins cannot expose the same tool name;
   this prevents ambiguous dispatch but may require namespacing in the future.
5. **Plugins are in-process, unsandboxed Python.** There is no signature
   verification, permission model or process isolation. Only install trusted
   plugins.
6. **No remote registry.** `auto_install_dependencies` needs a local
   `dependency_sources` mapping. Network discovery/download is Phase 5+ work.
7. **Uninstall file deletion is scoped.** Only directories under the configured
   `plugins_dir` are deleted; the registry refuses to remove arbitrary paths.
8. **Browser/WeChat/Excel UI automation is unverified.** Handlers use the
   Computer/Locator ports and are structurally tested, but no live application
   was driven.
9. **`--ask-claude` assist remains legacy.** It still uses the legacy
   `Screen`/`Executor` + Anthropic agent loop (lazily imported). It was not
   executed live.
10. **Rule action coverage depends on backend extensions.** `hold_key`,
    `left_mouse_down/up` and `cursor_position` are not part of
    `ComputerInterface`; they work only when the backend exposes optional
    methods (the desktop backend does not expose the down/up pair through the
    port), otherwise they fail with a clear `UnsupportedActionError`.
11. **Image-condition scale behaviour.** When template/recorded sizes are known
    the engine uses the legacy single-scale match (explicit scale); templates
    without metadata fall back to the locator's multi-scale search.

---

## 9. Next steps (proposals only — Phase 5 not started)

1. **Interactive-desktop validation** of macros/rules and the example plugins.
2. **Expose plugin tools through the tool layer** (`computer_tools` /
   MCP/HTTP) while keeping the 18-tool frozen contract intact, for example via
   a separate `/plugins/tools` surface.
3. **Plugin CLI** (`python -m plugins ...` or server endpoints) for
   install/enable/disable/list.
4. **Remote/local registry index** and dependency download with signature and
   checksum verification.
5. **Sandboxing/permissions** for third-party plugins (subprocess, capability
   declarations, audit).
6. **Rule pause UX**: desktop notification/HTTP webhook when paused, plus
   optional resume endpoint.
7. **Visual rule builder** and macro editor built on the engine schemas.
8. **Accessibility/UIA locator** so browser/WeChat/Excel plugins can avoid OCR.
9. **Packaging/CI** including the plugin manifest validator and a plugin
   template (`plugins/examples/_template`).

---

## 10. Phase gate

Phase 4 is complete. **Phase 5 has not been started.** Awaiting review/approval
of:

* `automation/` (Macro + Rule engines)
* `plugins/` (base, manifest, three examples)
* `runtime/plugin_registry.py`, `runtime/dependency_resolver.py`
* `macro_runner.py`, `rule_runner.py`
* `tests/test_automation.py`, `tests/test_plugin.py`
* `PHASE_4_REPORT.md`, `MACRO_ENGINE_SPEC.md`, `RULE_ENGINE_SPEC.md`,
  `PLUGIN_DEVELOPMENT_GUIDE.md`

Verification gates:

* Phase 4 tests: **62 tests, 58 pass, 0 fail, 4 NOT VERIFIED**
* Full discovery: **166 tests, 159 pass, 0 fail, 7 NOT VERIFIED**
* Phase 1: **22/22**
* Imports: **exit 0**
* Tools: **18/18**
