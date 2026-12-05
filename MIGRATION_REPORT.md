# Migration Report — Vision Computer Phase 1

**Date:** 2026-12-05
**Scope:** structural migration from monolithic `computer_core` / `computer_windows` /
`vision_match` to `core` + `interfaces` + `runtime` + `computer` + `locator`,
with compatibility shims.
**Result:** **zero public API removals and zero public API behaviour changes.**
All 6 required legacy modules import successfully; the 18 tool schemas are
byte-identical; all 5 CLI help screens are identical.

---

## 1. Summary

| Metric | Before | After |
|---|---|---|
| Python files in project root | 10 | 10 (4 are shims) |
| New packages | 0 | 5 (`core`, `interfaces`, `runtime`, `computer`, `locator`) |
| New Python modules | 0 | 31 |
| New verification files | 0 | 1 (`verify_phase1.py`) |
| Public symbols in `API_INVENTORY.md` missing | 0 | **0** |
| Tool definitions changed | — | **0** (SHA-256 verified) |
| Provider formats changed | — | **0** (all 7 variants verified) |
| CLI flags changed | — | **0** (help output identical) |
| Runtime requirements changed | — | **0** (`requirements*.txt` untouched) |
| `vision_agent.py` Anthropic coupling changed | — | **0** (file untouched) |
| Breaking changes | — | **0** |

---

## 2. Files moved

### 2.1 Source of truth moves

| Old location | New location | What moved | Old path today |
|---|---|---|---|
| `computer_core.py` (implementation) | `computer/desktop.py` | `Screen` → `PyAutoGUIScreen`, `Executor` → `PyAutoGUIExecutor`, `normalize_combo`, `READ_ONLY`, `SCROLL_UNIT`, `SUPER`, `KEY_ALIASES`, `IS_MAC`, `IS_WIN`, DPI setup, clipboard paste | 57-line shim re-exporting every name |
| `computer_core.py` | `computer/base.py` (new adapter) | New `DesktopComputer(ComputerInterface)` wrapping the moved screen/executor | — |
| `computer_windows.py` | `computer/window.py` | `WindowInfo`, `WindowManager`, `get_backend` | 46-line shim |
| `computer_windows.py` | `core/errors.py` | `WindowError` (same name, same messages; now a `ComputerError` subclass) | re-exported by shim |
| `computer_windows.py` | `computer/windows.py` | `WinBackend` (verbatim ctypes implementation) | lazy re-export by shim |
| `computer_windows.py` | `computer/macos.py` | `MacBackend` (verbatim Quartz/osascript implementation) | lazy re-export by shim |
| `computer_windows.py` | `computer/linux.py` | `LinuxBackend` (verbatim wmctrl/xdotool implementation) | lazy re-export by shim |
| `vision_match.py` (algorithms) | `locator/image_locator.py` | `backend_name`, `_scores_cv2`, `_scores_numpy`, `match_template`, `parse_screen_info`, `load_template`, `wait_for_image`, `MatchError` | 144-line shim + unchanged `pick`/`find` CLI |
| `computer_tools.py` | `core/models.py` | `ToolResult`, `ToolSpec` (field order and `to_dict()` unchanged) | re-exported |
| `computer_tools.py` | `core/errors.py` | `ToolError` (same name, same messages; now a `VisionComputerError` subclass) | re-exported |
| `computer_tools.py` (matching calls) | `locator/image_locator.py` via `LocatorRegistry` | `_match_now` / `_wait_img` now call `locate` / `wait_until` | internal only |

### 2.2 New modules (no direct predecessor)

| File | Purpose |
|---|---|
| `core/__init__.py` | Public re-exports |
| `core/config.py` | `Config`, env overrides, JSON persistence |
| `core/errors.py` | Error hierarchy; legacy names |
| `core/events.py` | `Event`, `EventBus`, `Events` |
| `core/lifecycle.py` | `LifecycleState`, `Lifecycle` |
| `core/logging.py` | Namespaced logging, JSON formatter |
| `core/models.py` | Device/screenshot/action/locator/tool models |
| `interfaces/__init__.py` | Port re-exports |
| `interfaces/computer.py` | `ComputerInterface` |
| `interfaces/locator.py` | `LocatorInterface` |
| `interfaces/plugin.py` | `PluginInterface`, `PluginManifest`, `PluginContext` |
| `interfaces/storage.py` | `StorageInterface` |
| `runtime/__init__.py` | `register_builtin_adapters()`, `bootstrap()` |
| `runtime/registry.py` | Generic thread-safe `Registry` |
| `runtime/computer_registry.py` | `ComputerBackend`, `ComputerRegistry` |
| `runtime/locator_registry.py` | `LocatorBackend`, `LocatorRegistry` |
| `runtime/plugin_registry.py` | `PluginRecord`, `PluginState`, `PluginRegistry` |
| `runtime/dependency_resolver.py` | Version specs, ordering, conflicts |
| `runtime/storage.py` | `LocalFileStorage` |
| `computer/__init__.py` | `get_computer()`, `register_backends()` |
| `computer/base.py` | `BaseComputer` lifecycle/action plumbing |
| `computer/desktop.py` | Moved desktop primitives + `DesktopComputer` |
| `computer/window.py` | Neutral window model/manager |
| `computer/windows.py` | `WinBackend`, `WindowsComputer` |
| `computer/macos.py` | `MacBackend`, `MacOSComputer` |
| `computer/linux.py` | `LinuxBackend`, `LinuxComputer` |
| `locator/__init__.py` | `register_backends()` |
| `locator/base.py` | `BaseLocator` (+ independent lifecycle) |
| `locator/image_locator.py` | Moved matching + `ImageLocator` |
| `locator/region_locator.py` | `RegionLocator` |
| `compat.py` | Warning-emitting legacy path resolver |
| `verify_phase1.py` | Real-execution verification suite |

### 2.3 Root files changed

| File | Change | Old SHA-256 (prefix) | New SHA-256 (prefix) |
|---|---|---|---|
| `computer_core.py` | Implementation moved; shim | `280cbfe3a2ba` | `959f6b1ad9a4` |
| `computer_windows.py` | Implementation moved; shim | `65a8b062c100` | `5f1ed9aedfdf` |
| `vision_match.py` | Matching moved; shim + CLI | `272c8ffbf82d` | `c0e946270375` |
| `computer_tools.py` | Registry/locator wiring; models moved | `ba3942915e92` | `64e52b0b0e9d` |

### 2.4 Root files intentionally untouched

Verified byte-identical to the Phase 0 baseline:

| File | SHA-256 (prefix) |
|---|---|
| `computer_server.py` | `12184c33…` (unchanged) |
| `vision_agent.py` | `eefbd523…` (unchanged) |
| `local_engine.py` | `825379ce…` (unchanged) |
| `macro_runner.py` | `490e6aef…` (unchanged) |
| `rule_runner.py` | `79be5a99…` (unchanged) |
| `computer_client.py` | `8062c701…` (unchanged) |

`requirements.txt` and `requirements-agent.txt` were not modified.

---

## 3. Public API preserved

Every symbol below was checked by `verify_phase1.py` against the running
modules (114 module-level symbols + 23 `ComputerTools` methods).

### 3.1 `computer_core`

`IS_MAC`, `IS_WIN`, `READ_ONLY`, `SCROLL_UNIT`, `SUPER`, `KEY_ALIASES`,
`normalize_combo`, `Screen`, `Executor`, `mss`, `pyautogui`, `pyperclip`,
`Image` — all present. `Screen` and `Executor` are the moved classes; method
names, signatures (with additive keyword-only executor options), constants,
and error messages are unchanged.

Additive: `PyAutoGUIScreen`, `PyAutoGUIExecutor`, `DesktopComputer`,
`ComputerInterface`, `create_computer`, `default_computer`, `Action`,
`ActionResult`, `Capability`, `CoordinateSpace`, `Device`, `Screenshot`,
`configure_pyautogui`.

### 3.2 `computer_tools`

Constants: `NAME_RE`, `NO_TRACK`, `STRICT_COORD`, `CLICK_NAMES`, `GEMINI_KEYS`.

Models/validation: `ToolResult`, `ToolSpec`, `ToolError`, `validate`,
`_type_ok`, `_gemini_schema`, `_strict_schema`.

Provider serialization: `to_provider_tools`, `result_to_mcp`,
`result_to_anthropic`, `result_to_openai_messages`,
`result_to_openai_responses_items`, `result_to_gemini_parts`.

`ComputerTools` methods: `specs`, `resume`, `cancel`, `call`, `_guard`,
`_need_wm`, `_select_window`, `_clear_window`, `_track`, `_frame_size`, `_px`,
`_out`, `_region_px`, `_tpath`, `_load_tpl`, `_scale_for`, `_act`,
`_shot_result`, `_coord_desc`, `_build_specs`, `_match_now`, `_wait_img`,
`_compile_then`, and all 18 handlers:
`t_screenshot`, `t_list_windows`, `t_focus_window`, `t_zoom`, `t_click`,
`t_drag`, `t_move`, `t_scroll`, `t_type_text`, `t_press_key`, `t_wait`,
`t_cursor_position`, `t_save_template`, `t_list_templates`, `t_find_image`,
`t_wait_for_image`, `t_click_image`, `t_run_rules`.

The 16 base tools + 2 window tools have identical names, descriptions, JSON
Schemas, read-only flags, order, and all 7 provider-format renderings. This is
verified by an exact SHA-256 contract hash:
`9c06c0bdb1fa4da0775cd103a5433befbf02c7cd3e4754552e20075833e6afd1`.

### 3.3 `computer_server`

Byte-identical file. All constants, helpers, `McpCore`, `serve_stdio`,
`render_result`, `openapi_doc`, `App`, `make_handler`, `is_loopback`,
`make_http_server`, `build_parser`, `build_tools`, and `main` untouched. MCP
and HTTP behaviour cannot change because the file did not change.

### 3.4 `computer_windows`

`WindowInfo`, `WindowError`, `WinBackend`, `MacBackend`, `LinuxBackend`,
`get_backend`, `WindowManager` — all present. Backend implementations moved
verbatim. `WindowManager.find` / `bring_to_front` text and behaviour unchanged.

### 3.5 `local_engine`

Untouched file. `describe`, `scale_input`, `RuleError`, `scale_region`, `Rule`,
`build_rules`, `fire`, `run_rule_loop` unchanged.

### 3.6 `vision_match`

`MatchError`, `backend_name`, `match_template`, `parse_screen_info`,
`load_template`, `wait_for_image`, `cmd_pick`, `cmd_find`, `main`,
`_scores_cv2`, `_scores_numpy`, `Image`, `np`, `cv2` — all present. The
`pick`/`find` CLI still works with identical help output.

### 3.7 `vision_agent`

Untouched file. `DEFAULT_MODEL`, `TOOLS`, `HALT_TEXT`, `CLICK_ACTIONS`,
`ANCHOR_R`, `anchor_box`, `Recorder`, `build_system_prompt`, `ask_yes`,
`mark_cache`, `run_calls`, `agent_loop`, `add_user_text`, `main`, plus its
re-exports `Screen`, `Executor`, `normalize_combo`, etc.

### 3.8 `macro_runner` / `rule_runner` / `computer_client`

Untouched files. All public names preserved.

### 3.9 Examples and JSON formats

`examples/*.py` untouched. Macro JSON (`version: 1`) and rule JSON readers are
untouched; template PNG `screen` metadata is still written/read with the same
format.

---

## 4. Compatibility verification evidence

### 4.1 Required import command

```
python -c "import computer_core; import computer_tools; import computer_server; import vision_agent; import macro_runner; import rule_runner"
```

Result: **exit code 0** (also re-run in a fresh subprocess by the verifier).

### 4.2 Verification suite

```
python verify_phase1.py
```

Result: **22/22 checks passed**, including:

- core is standard-library only (static AST audit);
- interfaces depend only on core/stdlib;
- runtime imports no adapters at module load;
- `computer_tools` contains no direct legacy imports;
- all four ports are abstract with the required methods;
- 7 model payloads are JSON-serializable;
- lifecycle validation and event-bus isolation;
- real Computer registry selection/creation and executor action set;
- real Locator registry selection;
- real `locate`/`locate_all`/`verify`/`wait_until`/region matching on generated images;
- real template PNG + metadata round-trip;
- real plugin install/enable/disable/uninstall;
- dependency version table, ordering, missing dependency, cycle;
- sandboxed filesystem storage;
- config/env/JSON round-trip;
- compat `DeprecationWarning`s and legacy path resolution;
- all 114 API-inventory symbols + 23 `ComputerTools` methods present;
- 18 tools and exact provider contract hash unchanged;
- `ComputerTools` screenshot/list/save/find/wait/click/error paths through the locator registry;
- fresh-subprocess legacy imports.

### 4.3 Tool schema golden comparison

Pre-refactor snapshots were captured in
`C:\Users\weiyi\Temp\VisionComputer_phase0_backup\tool_specs_golden.json`.
Post-refactor comparison:

- tool names/order: identical;
- every tool description: identical;
- every JSON Schema: identical;
- every read-only flag: identical;
- `mcp`, `openai`, `openai-responses`, `anthropic`, `gemini`,
  `openai` strict, `openai-responses` strict: identical;
- window availability reason: identical (`None` on the test host).

### 4.4 CLI help comparison

`computer_server.py --help`, `vision_agent.py --help`,
`macro_runner.py --help`, `rule_runner.py --help` are byte-identical to the
pre-refactor output. `vision_match.py --help` output is identical except for
source line numbers inside the pre-existing argparse traceback (the command
already exited 1 before the refactor because the subparser is required).

### 4.5 API name diff

A full AST-derived name comparison against the Phase 0 baseline found only
these removed attributes, all internal import aliases rather than public API:

| Module | No longer exposed | Classification |
|---|---|---|
| `computer_tools` | `dataclass`, `field` | Python import side effects |
| `computer_windows` | `dataclass`, `shutil`, `subprocess`, `sys`, `time` | Python import side effects |
| `vision_match` | `os` | Python import side effect |

No function, class, method, constant, or documented public symbol was removed.
`computer_tools.Screen`, `Executor`, `pyautogui`, and `vm` are still accessible
through a lazy `__getattr__` compatibility shim.

---

## 5. Breaking changes

**Public breaking changes: none.**

The following internal/non-public details changed and are documented for
completeness:

1. **Class `__module__` values changed** for moved classes (`Screen` →
   `computer.desktop.PyAutoGUIScreen`, `Executor` →
   `computer.desktop.PyAutoGUIExecutor`, `WindowError` → `core.errors`, etc.).
   Import paths and behaviour are unchanged; pickling by module path would be
   the only affected use case, and no code in the repository does that.
2. **`Executor.__init__` gained keyword-only `scroll_unit` and `paste_hotkey`.**
   Positional `(screen, delay, dry_run)` calls are unchanged.
3. **`Executor._paste` changed from a staticmethod to an instance method.**
   Private API; all in-repo calls are instance-bound.
4. **`ComputerTools.__init__` gained keyword-only `locator=None`** and the
   `screen` parameter lost its type annotation (runtime accepted types are
   unchanged). Existing positional/keyword calls are unaffected.
5. **`WindowError`, `ToolError`, and `MatchError` now derive from
   `VisionComputerError`.** They still derive from `Exception`, and their names
   and messages are unchanged.
6. **`computer_tools` no longer eagerly imports `vision_match`, `pyautogui`,
   `Screen`, or `Executor`.** A lazy `__getattr__` preserves attribute access.
7. **`computer_windows` no longer eagerly exposes stdlib import side effects**
   (`shutil`, `subprocess`, `sys`, `time`, `dataclass`); these were not public.
8. **New additive attributes:** `PyAutoGUIScreen.version` (capture counter),
   `BaseLocator.lifecycle/available/activate/deactivate`.

No data migration is required. Templates, macros, rules, config, and provider
payloads are unchanged.

---

## 6. Environment note

The local Python 3.12 environment initially lacked `mss`, `opencv-python`, and
`anthropic`, all of which are declared in the project's existing
`requirements.txt` / `requirements-agent.txt`. They were installed **into the
environment** so the required import verification could run. No requirements
file or project dependency declaration was changed, and no new dependency was
added to Core.

---

## 7. Rollback

- The pre-refactor sources are backed up outside the project at
  `C:\Users\weiyi\Temp\VisionComputer_phase0_backup\src\`.
- Phase 0 §10 records the original SHA-256 hashes.
- To roll back: restore the four modified root files from that backup and
  delete the new packages (`core/`, `interfaces/`, `runtime/`, `computer/`,
  `locator/`), `compat.py`, and `verify_phase1.py`. No other file changed.
- Because `computer_server.py`, `vision_agent.py`, `local_engine.py`,
  `macro_runner.py`, `rule_runner.py`, and `computer_client.py` are untouched,
  they can remain as-is in either direction.

---

## 8. Residual risks / follow-ups

| Risk | Notes | Next phase |
|---|---|---|
| Real screenshot/input not exercised in this environment | `mss` BitBlt fails on this host's desktop session; verification uses a deterministic in-memory screen and real image files. The pre-refactor code would fail identically. | Integration test on a real desktop |
| Window enumeration/focus untested | `WinBackend` initializes successfully; `list_windows`/`focus` were not driven. macOS/Linux backends remain best-effort. | Platform contract tests |
| `computer_tools.py` still ~838 lines | Tool decomposition was not in Phase 1 scope; dependencies are now registries. | Tool-layer split |
| Rule engine still uses `vision_match` shim | It now resolves to `locator.image_locator`, but does not consume `LocatorInterface`. | Rule engine port |
| Tool layer still uses legacy `Screen`/`Executor` | Exact timing/coordinate semantics preserved; default creation is registry-driven. | Full ComputerInterface adoption |
| `WindowManager.b` leak in `_track` | Preserved for compatibility. | Window port cleanup |
| `vision_agent` still imports Anthropic at module load | Explicitly out of scope for Phase 1. | Agent/provider phase |
| `core.config/logging/events` not wired into CLIs | Avoids output/default changes; used by new runtime components. | Composition root wiring |
| macOS/Linux untested on hardware | Phase 0 finding, unchanged. | Platform CI/manual matrix |
