# Migration Plan — Vision Computer

**Audit date:** 2026-12-05
**Status:** Proposal for Phase 1+. **Phase 1 has not started.**
**Constraint:** preserve all existing functionality, file formats, tool names, HTTP/MCP contracts, and CLI flags. No big-bang rewrite.

---

## 1. Objective

Move from the current concrete, Windows-first, Anthropic-coupled implementation to the target architecture:

```
Computer and Locator are separate ports.
Core depends on neither platform implementations, nor AI SDKs, nor the MCP SDK.
Platforms: Windows, macOS, Linux X11, Linux Wayland, Android.
```

The migration is **strangler-fig**: introduce seams, move behavior behind them one concern at a time, and keep compatibility shims so every existing entry point and import path keeps working until the final cleanup.

---

## 2. Non-negotiable compatibility contract

These must remain byte-for-byte or behaviorally identical throughout the migration:

| Contract | Current artifact | Verification |
|---|---|---|
| 18 tool names, descriptions, JSON Schemas | `ComputerTools.specs()` / `to_provider_tools` | Golden JSON snapshots for all 5 formats |
| `ToolResult` wire shape | `{"ok","text","images","data"}` | Golden tests |
| MCP methods and result shape | `McpCore` / `result_to_mcp` | Recorded request/response fixtures |
| HTTP routes, auth, status codes | `/health`, `/tools`, `/call`, `/call/<tool>`, `/openapi.json`, `/screenshot.jpg`, `/resume`, `/mcp` | Route contract tests |
| CLI flags and defaults | all five entry points | `--help` snapshots + behavioral tests |
| Macro JSON schema (`version: 1`) | `vision_agent.Recorder` | Round-trip fixtures |
| Rule JSON schema | `local_engine.build_rules` | Fixture rules from `demo/` |
| Coordinate semantics (pixel / norm1000) | `Screen`, `ComputerTools._px/_out` | Table-driven geometry tests |
| 17 action names/semantics | `Executor.NAMES` | Fake-executor action logs |
| Read-only / allow-list / rate-limit / halt / audit behavior | `ComputerTools` | Policy tests |
| Window selection/tracking/lock behavior | `_select_window`, `_track` | Fake window backend tests |
| Stdlib client API | `ComputerClient` | Mock HTTP server tests |

**Rule:** no step may change a public contract. If a contract must change, stop and get explicit approval.

---

## 3. Target module layout (end state)

```
vision_computer/
  domain/
    types.py            # Point, Rect, Screenshot, MatchResult, ActionResult, ToolSpec, ToolResult
    ports.py            # ScreenPort, InputPort, ComputerPort, LocatorPort, WindowPort, ToolService
    actions.py          # canonical action names + ActionRegistry
    geometry.py         # pure coordinate/clamping/anchor math
    errors.py           # domain errors (ToolError, WindowError, MatchError, RuleError)
  application/
    tool_service.py     # orchestration of tools; depends only on ports
    tool_specs.py       # 16/18 tool definitions (frozen)
    validation.py       # JSON-Schema subset
    safety.py           # read-only, allow-list, rate limit, halt, audit
    templates.py        # template store
    image_tools.py      # find/wait/click image tools
    rule_tools.py       # run_rules bridge
    rule_engine.py      # Rule, build_rules, run_rule_loop
    recorder.py         # macro recorder
    agents.py           # AgentPort + neutral loop
  adapters/
    desktop_pyautogui.py   # mss/pyautogui/pyperclip implementation
    clipboard.py           # non-ASCII paste
    windows/win32.py
    windows/macos.py
    windows/x11.py
    windows/wayland.py     # later
    windows/android.py     # later
    locator_template.py    # wraps vision_match
    providers/mcp.py
    providers/openai.py
    providers/anthropic.py
    providers/gemini.py
    transports/mcp_stdio.py
    transports/mcp_http.py
    transports/http_rest.py
    agents/anthropic.py
    agents/openai.py       # optional
    agents/gemini.py       # optional
  bootstrap.py             # composition root: config -> adapters -> services
  cli/
    server.py
    vision_agent.py
    macro_runner.py
    rule_runner.py
    vision_match.py

# Root compatibility shims (kept for existing imports/scripts):
computer_core.py       -> re-export from adapters.desktop_pyautogui + domain.geometry
computer_tools.py      -> re-export from application.tool_service + tool_specs + providers
computer_server.py     -> CLI launcher (unchanged invocation)
computer_windows.py    -> re-export from adapters.windows
local_engine.py        -> re-export from application.rule_engine
vision_match.py        -> library re-export + CLI
vision_agent.py        -> CLI launcher + re-exports (anchor_box, Recorder)
macro_runner.py        -> CLI launcher
rule_runner.py         -> CLI launcher
computer_client.py     -> unchanged (stdlib client)
```

**Dependency rule:** `domain/` imports only the standard library. `application/` imports `domain/` and ports. `adapters/` imports `domain/`, third-party packages, and (for agent adapters) provider SDKs. `transports/` imports `application/` and `domain/`. No arrow points from `domain/` outward.

---

## 4. Phase overview

| Phase | Name | Main risk | Exit criterion | Depends on |
|---|---|---|---|---|
| 0 | Audit (this) | — | 7 reports accepted | — |
| 1 | Safety net: tests + contract freeze | Low | Golden/contract/unit tests pass; no production behavior change | 0 |
| 2 | Domain types + ports | Low | Ports defined; existing classes satisfy them; tests pass | 1 |
| 3 | Locator extraction | Medium | Tools/rule engine use `LocatorPort`; fake locator tests pass | 2 |
| 4 | Desktop computer adapter | High | `computer_core` becomes a shim; fake computer tests pass | 2, 3 |
| 5 | Window adapter split | Medium | `computer_windows` becomes a shim; fake backend tests pass | 2, 4 |
| 6 | Tool layer decomposition | High | `computer_tools` becomes a facade; golden specs unchanged | 3, 4, 5 |
| 7 | Rule engine decoupling | Medium | Engine depends on ports/action registry, not concrete classes | 3, 4, 6 |
| 8 | Agent/provider decoupling | High | Local runners import/run without Anthropic installed | 2, 6 |
| 9 | Server split + ToolService port | Medium | MCP/HTTP/CLI modules; protocol fixtures pass | 6 |
| 10 | Wayland + Android + multi-monitor | High | New adapters pass recorded-screenshot integration tests | 3, 4, 5, 9 |
| 11 | Packaging, CI, docs, cleanup | Medium | Reproducible install; CI matrix; docs truth-up | all |

Phases 3, 4, and 5 can overlap only if the team has strong test coverage; otherwise run them sequentially. Phase 8 can start after Phase 6 and does not need Phase 9.

---

## 5. Detailed steps

### Phase 1 — Safety net and contract freeze (no behavior change)

**Goal:** make the current behavior observable and testable before moving code.

1. **Add a test tree** (dev-only dependency; runtime unchanged):
   ```
   tests/
     conftest.py
     fixtures/
       tool_specs/*.json
       mcp/*.json
       http/*.json
       rules/*.json
       macros/*.json
       images/*.png
     test_geometry.py
     test_validation.py
     test_provider_formats.py
     test_tool_specs_golden.py
     test_local_engine.py
     test_rule_runner_imports.py
     test_mcp_core.py
     test_http_routes.py
     test_agent_loop_fake.py
     test_client.py
   ```
2. **Headless import strategy:** in `conftest.py`, install stub `mss`/`pyautogui`/`pyperclip`/`anthropic` modules into `sys.modules` *before* importing production modules (test-side only). On Linux CI, alternatively run under `xvfb-run`. This avoids changing production import behavior in Phase 1.
3. **Golden snapshots:** capture `to_provider_tools(specs, fmt)` for all five formats, `openapi_doc`, and representative `result_to_*` outputs. Compare exactly in tests.
4. **Pure-function tests:** `normalize_combo`, `validate`, `_gemini_schema`, `_strict_schema`, `scale_input`, `scale_region`, `anchor_box`, geometry round-trips (region, Retina ratio, norm1000, clamping).
5. **Fake ports (test-local):** `FakeScreen.grab_resized()`, `FakeExecutor.run()` recording actions, `FakeLocator`, `FakeWindowBackend`, `FakeToolService`.
6. **Behavioral tests without a display:**
   - `run_rule_loop` with fake screen/executor/locator: stopped/timeout/max_actions/unknown_screen/assist_limit/cancelled.
   - `ComputerTools` with injected fake screen (and, if needed, a test-only executor factory): tool dispatch, validation, read-only, allow-list, halt, audit redaction.
   - `McpCore.handle` with a duck-typed fake tool service: modern/legacy paths, headers, errors.
   - HTTP handler against an ephemeral port with a fake tool service: auth, Host/Origin, body limit, routes.
   - `agent_loop`/`run_calls` with a scripted fake Anthropic client.
7. **Record the baseline:** commit test fixtures and hashes. **No production file changes in this phase.**

**Exit criteria:** the suite runs headless on Windows/macOS/Linux, covers every public contract, and passes against the unmodified code. Any intentional behavior discovered to be untestable becomes a documented seam for Phase 2.

**Rollback:** delete the test tree; production untouched.

---

### Phase 2 — Domain types and ports

**Goal:** define the vocabulary without moving implementations.

1. Create `vision_computer/domain/types.py`:
   - `Point`, `Rect`, `Screenshot` (image + geometry), `MatchResult(score, cx, cy, w, h)`.
   - `ToolSpec`, `ToolResult`, `Action`, `ActionResult`.
2. Create `vision_computer/domain/ports.py` (use `typing.Protocol`, `@runtime_checkable` only where useful):
   ```python
   class ScreenPort(Protocol):
       geo: tuple[int,int,int,int,int,int] | None
       region: tuple[int,int,int,int] | None
       last_img: object | None
       def grab_resized(self) -> Image.Image: ...
       def capture_image(self) -> Image.Image: ...
       def zoom_image(self, region) -> Image.Image: ...
       def capture(self) -> dict: ...
       def zoom(self, region) -> dict: ...
       def to_logical(self, coord) -> tuple[int,int]: ...
       def cursor_in_shot_space(self) -> tuple[int,int]: ...
       def encode_b64(self, img) -> tuple[str,str]: ...

   class InputPort(Protocol):
       NAMES: set[str]
       def run(self, name: str, inp: dict): ...

   class ComputerPort(Protocol):
       screen: ScreenPort
       input: InputPort

   class LocatorPort(Protocol):
       def find(self, image, template, *, threshold: float, region=None) -> MatchResult: ...
       def wait(self, screen, template, *, timeout, threshold, region=None,
                present=True, poll=0.1) -> tuple[bool, MatchResult]: ...

   class WindowPort(Protocol):
       def listing(self): ...
       def find(self, query: str): ...
       def bring_to_front(self, window): ...
       def get(self, window_id): ...

   class ToolService(Protocol):
       def specs(self) -> list[ToolSpec]: ...
       def call(self, name: str, arguments: dict | None = None) -> ToolResult: ...
       def resume(self) -> None: ...
       def cancel(self) -> None: ...
   ```
3. Create `vision_computer/domain/geometry.py`: pure functions extracted from `Screen` (`clip`, geometry, coordinate mapping, zoom crop math, `anchor_box`). The existing `Screen` still owns the state; the functions are used by both the adapter and tests.
4. Create `vision_computer/domain/actions.py`: canonical `ACTION_NAMES` and `ActionRegistry` (initially a copy of `Executor.NAMES`).
5. Create `vision_computer/bootstrap.py` skeleton that constructs the current concrete objects and returns a `ToolService`. Do **not** wire it into entry points yet.
6. Add a test that `Screen`/`Executor` structurally satisfy the ports (or explicit adapter classes that wrap them).

**Compatibility:** root modules unchanged; types are additive.

**Exit criteria:** ports documented; no production behavior change; tests prove the current classes fit the ports.

**Rollback:** remove the new package; no imports changed.

---

### Phase 3 — Locator extraction

**Goal:** make template matching an injected port; remove direct `vision_match` calls from the tool layer and rule engine.

1. Create `vision_computer/adapters/locator_template.py`:
   - `TemplateLocator` wraps `vision_match.match_template`/`wait_for_image`/`load_template`.
   - Holds the template directory and scaling policy.
   - Returns `MatchResult`.
2. Add optional `locator` parameter to `ComputerTools.__init__` (default `TemplateLocator(template_dir)`).
3. Replace `_match_now`, `_wait_img`, and template loading with `self.locator` calls. The tool handlers keep the same results and messages.
4. Add optional `locator` parameter to `run_rule_loop` and `Rule.match` (default `TemplateLocator`); `build_rules` passes it through. Keep existing call signatures working.
5. Keep `vision_match.py` as the low-level library and CLI; it remains the default adapter implementation.
6. Tests: `FakeLocator` returning scripted scores; verify `find_image`, `wait_for_image`, `click_image`, and rule firing; verify `vision_match` behavior unchanged.

**Compatibility:** tool names/schemas unchanged; `vision_match` public API unchanged.

**Exit criteria:** `rg "import vision_match" computer_tools.py` returns nothing (or only a compatibility re-export); locator is injected in tests; all golden tests pass.

**Rollback:** restore direct calls; the locator wrapper can remain unused.

---

### Phase 4 — Desktop computer adapter

**Goal:** split the portable geometry/state from the pyautogui/mss implementation.

1. Create `vision_computer/adapters/desktop_pyautogui.py`:
   - `PyAutoGUIScreen` (current `Screen` implementation).
   - `PyAutoGUIExecutor` (current `Executor` implementation).
   - Platform constants (`IS_MAC`, `SCROLL_UNIT`, `SUPER`, `KEY_ALIASES`, `normalize_combo`, clipboard paste) live here.
   - Windows DPI setup moves into an explicit `configure_platform()` called by the adapter, not at import of domain code.
2. Reduce `computer_core.py` to a **compatibility shim**:
   ```python
   from vision_computer.adapters.desktop_pyautogui import (
       Screen, Executor, normalize_combo, READ_ONLY, KEY_ALIASES, SUPER,
       SCROLL_UNIT, IS_MAC, IS_WIN, mss, pyautogui, pyperclip, Image,
   )
   ```
   Keep all names that external scripts/examples import.
3. Add optional `executor`/`fast_executor` parameters to `ComputerTools.__init__` (defaults create `PyAutoGUIExecutor`). This lets tests inject fakes without a display.
4. Move `anchor_box` to `vision_computer/domain/geometry.py` and re-export it from `vision_agent.py` for compatibility (this prepares Phase 8).
5. Tests: fake computer; verify click/key/scroll/type inputs, coordinate mapping, clipboard fallback, fail-safe/halt handling.

**Compatibility:** `from computer_core import Screen, Executor, ...` still works; `vision_agent` re-exports unchanged names; no CLI change.

**Exit criteria:** `computer_core.py` contains no implementation (only re-exports); all entry points run from the shim; tests pass with fake computer/executor.

**Rollback:** restore `computer_core.py` from the baseline; the adapter can remain.

**Risk note:** this is the highest-risk move because every entry point imports `computer_core`. Do it only after Phase 1–3 tests are green, and keep the shim in place for at least one release cycle.

---

### Phase 5 — Window adapter split

**Goal:** split the three platform backends and remove `computer_tools`' access to backend internals.

1. Create `vision_computer/adapters/windows/{win32,macos,x11,none}.py`; move `WinBackend`, `MacBackend`, `LinuxBackend`, and `WindowInfo`/`WindowManager`.
2. Define `WindowBackend` protocol (`list_windows`, `get`, `focus`) in `domain/ports.py`.
3. `get_backend()` becomes a registry/feature-detect function returning `(backend | None, reason)`.
4. Add `WindowManager.get(window_id)` and use it from `_track` instead of `wm.b.get`; remove the `wm.b` leak.
5. Keep `computer_windows.py` as a compatibility re-export shim.
6. Tests: `FakeWindowBackend` with scripted windows; verify find/ambiguity, focus, move-follow, resize rejection, close, off-screen clipping, read-only, lock mode.
7. Add explicit capability reporting: `WindowCapabilities(available, backend_name, supports_focus, supports_titles, reason)`.

**Compatibility:** window tool presence and behavior unchanged; `--window`, `--no-windows`, `--read-only` unchanged.

**Exit criteria:** `computer_tools` imports only `WindowPort`/`WindowManager` abstraction, not a platform module; fake-backend tests pass.

---

### Phase 6 — Tool layer decomposition

**Goal:** break `computer_tools.py` into cohesive modules without changing the public façade.

1. Move in this order (each move is a pure cut-and-paste plus re-export):
   - `domain/types.py`: `ToolSpec`, `ToolResult`, `ToolError` (already in Phase 2).
   - `application/validation.py`: `_type_ok`, `validate`.
   - `application/safety.py`: `_guard`, halt state, allow-list, audit wrapper.
   - `application/templates.py`: `_tpath`, `_load_tpl`, `_scale_for`, `t_save_template`, `t_list_templates`.
   - `application/image_tools.py`: `_match_now`, `_wait_img`, `t_find_image`, `t_wait_for_image`, `t_click_image`.
   - `application/rule_tools.py`: `_compile_then`, `t_run_rules`.
   - `application/tool_specs.py`: `_build_specs` and all schema text.
   - `adapters/providers/{mcp,openai,anthropic,gemini}.py`: `to_provider_tools`, `_gemini_schema`, `_strict_schema`, `result_to_*`.
   - `application/tool_service.py`: `ComputerTools` as a thin façade delegating to the modules; keep all public method names (`specs`, `resume`, `cancel`, `call`, `t_*`).
2. Keep `computer_tools.py` as a re-export façade:
   ```python
   from vision_computer.application.tool_service import ComputerTools
   from vision_computer.application.tool_specs import ...
   from vision_computer.adapters.providers import ...
   ```
3. Freeze behavior with the Phase 1 golden tests; add per-module unit tests.
4. Do not change the tool catalog, descriptions, defaults, or error messages. Any wording change is a contract change.

**Exit criteria:** `computer_tools.py` < 200 lines and contains only re-exports; all golden specs/results identical; all tool behavior tests pass.

**Rollback:** the façade makes each move reversible by restoring the previous file from the baseline.

---

### Phase 7 — Rule engine decoupling

**Goal:** the engine depends on ports and an action registry, not on `Executor.NAMES`/`Screen`.

1. Move `Rule`, `build_rules`, `fire`, `run_rule_loop`, `scale_input`, `scale_region` to `application/rule_engine.py`.
2. Replace `Executor.NAMES` checks with `ActionRegistry.is_supported(name)`; the default registry is built from the current action set.
3. Type `run_rule_loop` against `ScreenPort`/`InputPort`/`LocatorPort` (or a `ComputerPort` façade).
4. Keep `local_engine.py` as a re-export shim; `rule_runner.py` and `computer_tools.t_run_rules` continue to import the same names.
5. Tests: fake computer/locator; all statuses; action-registry extensibility (add a fake action without touching core).

**Exit criteria:** `application/rule_engine.py` imports only domain/ports; no platform/AI/MCP imports; existing rule JSON works unchanged.

---

### Phase 8 — Agent and provider decoupling

**Goal:** local tools work without any AI SDK; Anthropic becomes one adapter among several.

1. Move `anchor_box` (already in `domain/geometry.py` from Phase 4) and `Recorder` to `application/recorder.py`.
2. Update `macro_runner.py` to import `anchor_box` from `domain/geometry` (or `application.recorder`), **removing the `vision_agent` import**. This alone fixes the hidden Anthropic dependency for local replay.
3. In `rule_runner.py`, remove the top-level `import anthropic`; import the Anthropic adapter lazily inside `assist()`. Keep `--ask-claude` behavior and error messages.
4. Create `application/agents.py` with `AgentPort` and a neutral agent loop that consumes `ToolService`, a system prompt, and a provider client adapter.
5. Create `adapters/agents/anthropic.py` implementing the Anthropic-specific request/response handling (`computer_toolset_20260801`, `cache_control`, `toolset_name`, stop reasons). Move the current loop there.
6. Keep `vision_agent.py` as a CLI launcher plus compatibility re-exports (`agent_loop`, `run_calls`, `Recorder`, `anchor_box`, `DEFAULT_MODEL`, etc.). Existing imports and CLI flags must work.
7. Add optional OpenAI/Gemini agent adapters (can be deferred; examples may continue to use their own loops).
8. Change import-time failure semantics carefully:
   - Library modules must not `sys.exit`; raise `ImportError` or a domain error.
   - The CLI checks for the Anthropic adapter and exits with the current message if unavailable.
9. Tests:
   - A CI job installs only `requirements-agent.txt` and verifies `python -c "import macro_runner, rule_runner"` succeeds.
   - Local replay and rule mode run with no `anthropic` installed (fake/recorded screen).
   - Fake Anthropic client tests the loop contract.

**Compatibility:** `vision_agent.py` CLI and all re-exported names unchanged; macro/rule file formats unchanged.

**Exit criteria:** `rg "import anthropic" macro_runner.py rule_runner.py` returns nothing at module level; `requirements-agent.txt` is sufficient for local runners; agent contract tests pass.

---

### Phase 9 — Server split and ToolService port

**Goal:** MCP, HTTP, stdio, and CLI become separate modules over a `ToolService` protocol.

1. Create `application/tool_service.py` protocol (Phase 2) and make `ComputerTools` satisfy it explicitly (duck typing is enough).
2. Move `McpCore` to `adapters/transports/mcp_core.py`; type it against `ToolService`, not `ct.ComputerTools`. Keep `build_instructions` dependent only on capability data (`coord_mode`, `read_only`, `lock_window`, `wm is not None`) supplied by a small `ToolServiceInfo` value object.
3. Move HTTP `App`/handler to `adapters/transports/http_rest.py`; keep routes, auth, body limits, and status codes identical.
4. Move stdio to `adapters/transports/mcp_stdio.py`.
5. Move CLI parsing to `cli/server.py`; `computer_server.py` becomes a launcher that calls `cli.server.main()` and re-exports names for compatibility.
6. Add protocol fixtures: modern/legacy requests, header mismatch, missing `_meta`, unknown method, notification cancellation, invalid JSON, oversized body, wrong token, bad Host/Origin.
7. Keep `DEFAULT_LEGACY` behavior exactly as observed; if it is truly intended to be used, fix it in a separate, approved change (currently unused).

**Exit criteria:** `computer_server.py` is a thin launcher; `McpCore` tests use a fake `ToolService`; HTTP tests use the fake service; all routes/methods unchanged; no MCP SDK added to core.

---

### Phase 10 — Platform expansion

**Goal:** add Wayland, Android, and multi-monitor behind the ports; no changes to domain/application.

#### 10.1 Wayland adapter

- Implement `WaylandScreen` using `xdg-desktop-portal` ScreenCast (PipeWire) or a compositor-specific API; input via `RemoteDesktop` portal/libei or `ydotool` as a fallback.
- Add feature detection: if neither portal nor `ydotool` is available, return a clear "Wayland not supported on this compositor" reason and degrade like the current no-window case.
- Do not use `pyautogui`/`mss` under Wayland except through XWayland if explicitly selected.
- Test with recorded PipeWire frames or a fake portal; real-compositor manual matrix (GNOME/KDE/wlroots).

#### 10.2 Android adapter

- Implement `AndroidScreen` via ADB (`adb exec-out screencap -p`) or an on-device service; input via `adb shell input` (tap/swipe/text/keyevent) or an accessibility service for richer actions.
- Coordinate model: device pixels; no window manager initially; screenshots are the device screen.
- Template matching works unchanged on screenshots.
- Test with an emulator and recorded frames; document latency and permissions.

#### 10.3 Multi-monitor

- Add `DisplayService` to enumerate monitors and expose a virtual-desktop coordinate space.
- `ScreenPort` gains monitor selection/region semantics; keep the default primary-monitor behavior for backward compatibility.
- Window rectangles map to the correct monitor; no clipping to primary unless configured.
- Test with synthetic monitor layouts and a fake backend.

**Exit criteria:** each new adapter passes the shared contract tests (`ScreenPort`/`InputPort`/`LocatorPort`) and a recorded-screenshot integration test; no changes to `domain/` or `application/` are needed to add them.

---

### Phase 11 — Packaging, CI, docs, cleanup

1. Add `pyproject.toml` with extras:
   - core runtime: `mss`, `pyautogui`, `pyperclip`, `Pillow`
   - `vision`: `numpy`, `opencv-python`
   - `macos`: `pyobjc-framework-Quartz`
   - `agent-anthropic`: `anthropic`
   - `agent-openai`: `openai`
   - `agent-gemini`: `google-genai`
   - `mcp-client`: `mcp`
   - `dev`: `pytest`, coverage, linter
2. Add a constraints/lock file and Python version classifiers. Resolve the 3.9-vs-3.10 question with a CI job.
3. CI matrix:
   - Windows, macOS, Ubuntu X11 (xvfb) for unit/contract tests.
   - A "no Anthropic installed" job for macro/rule local paths.
   - Wayland and Android integration jobs (manual/self-hosted or emulator).
4. Truth-up docs: mark tested vs untested; replace claims with CI links/artifacts; keep the same user-facing workflows.
5. Remove dead code (`DEFAULT_LEGACY`, unused `lines`, `--stdio` ambiguity) only after tests pin behavior.
6. Keep root shims for at least one minor release; add deprecation notes.

---

## 6. Current → target file map

| Current | Target | Phase | Compatibility action |
|---|---|---|---|
| `computer_core.py` | `adapters/desktop_pyautogui.py` + `domain/geometry.py` | 4 | Root shim re-exports all names |
| `computer_windows.py` | `adapters/windows/{win32,macos,x11}.py` + `domain/ports.py` | 5 | Root shim re-exports |
| `vision_match.py` | `adapters/locator_template.py` (library stays) | 3 | Root module unchanged; adapter wraps it |
| `local_engine.py` | `application/rule_engine.py` | 7 | Root shim re-exports |
| `computer_tools.py` | `application/{tool_service,tool_specs,validation,safety,templates,image_tools,rule_tools}.py` + `adapters/providers/*` | 6 | Root shim re-exports |
| `computer_server.py` | `adapters/transports/*` + `cli/server.py` | 9 | Root launcher re-exports |
| `vision_agent.py` | `cli/vision_agent.py` + `adapters/agents/anthropic.py` + `application/recorder.py` | 8 | Root launcher + re-exports |
| `macro_runner.py` | `cli/macro_runner.py` | 8 | Root launcher |
| `rule_runner.py` | `cli/rule_runner.py` | 8 | Root launcher |
| `computer_client.py` | unchanged | — | — |
| `examples/*` | unchanged (can later use `vision_computer` package) | 11 | Keep working via `computer_client` |

---

## 7. Sequencing and dependency DAG

```
Phase 1 (tests)
   │
   ▼
Phase 2 (ports)
   ├──────────────► Phase 3 (locator) ──► Phase 4 (desktop) ──► Phase 5 (windows)
   │                                              │                  │
   │                                              ▼                  ▼
   └────────────────────────────────────────► Phase 6 (tool split)
                                                  │
                          ┌───────────────────────┼───────────────────────┐
                          ▼                       ▼                       ▼
                   Phase 7 (rule)          Phase 8 (agents)        Phase 9 (server)
                          └───────────────────────┼───────────────────────┘
                                                  ▼
                                         Phase 10 (Wayland/Android/multi-monitor)
                                                  ▼
                                         Phase 11 (packaging/CI/docs)
```

Phase 8 can proceed in parallel with Phase 9 once Phase 6 is stable. Phase 10 must wait for the ports and the tool split; otherwise new platforms would re-couple to the old core.

---

## 8. Test strategy by phase

| Phase | New tests | Existing tests |
|---|---|---|
| 1 | Golden specs/results, pure functions, fakes, route/protocol contracts, agent loop with fake client | Baseline suite |
| 2 | Structural port conformance; geometry | All Phase 1 |
| 3 | Fake locator; find/wait/click/rule matching | Golden specs |
| 4 | Fake computer/executor; action semantics; coordinate mapping | Tool behavior |
| 5 | Fake window backend; find/focus/track/lock | Window tool contracts |
| 6 | Per-module tests; façade identity | All golden + contracts |
| 7 | Engine statuses; action registry | Rule fixtures |
| 8 | No-Anthropic import/run; fake agent contract | Macro/rule formats |
| 9 | MCP fixtures; HTTP auth/routes/body limits | Server CLI |
| 10 | Adapter contract suite; recorded screenshot integration | All |
| 11 | CI matrix; packaging smoke tests | All |

**Test isolation rule:** unit/contract tests must never capture the real screen, move the real mouse, call a real API, or require a real window manager. Use fakes and recorded images. Real-hardware tests are a separate, explicitly labeled manual/integration suite.

---

## 9. Rollback and feature-flag strategy

1. **Compatibility shims** make every move reversible: the old module path remains, re-exporting either the old or new implementation.
2. **One concern per commit/PR.** If a phase fails, revert that PR; earlier phases remain.
3. **Additive seams first:** new parameters (`locator=`, `executor=`) default to current behavior, so callers not updated are unaffected.
4. **No data migration:** template PNGs, macro JSON, and rule JSON remain readable as-is. If a version field is added, readers must accept version 1.
5. **Feature flags** (only if needed):
   - `VC_LOCATOR=template` (future: other locators)
   - `VC_COMPUTER=pyautogui|wayland|android`
   - `VC_WINDOW_BACKEND=auto|win32|macos|x11|none`
   - Defaults preserve current behavior.
6. **Kill switch:** keep the current root modules runnable until Phase 11 sign-off.

---

## 10. Definition of done

The migration is complete when:

1. `domain/` imports only the standard library (verified by an import-lint test).
2. `application/` imports only `domain/` and ports (no `mss`, `pyautogui`, `anthropic`, `mcp`, `cv2`, `Quartz`).
3. `Computer` and `Locator` are separate ports, and every consumer depends on the ports.
4. `computer_server.py`, `vision_agent.py`, `macro_runner.py`, `rule_runner.py`, `vision_match.py` still work with their documented CLI/flags.
5. All 18 tools, 5 provider formats, HTTP routes, MCP methods, macro/rule formats, and coordinate semantics are unchanged (golden tests).
6. Local macro/rule workflows run with `requirements-agent.txt` only (no Anthropic installed).
7. Windows, macOS, and Linux X11 adapters pass contract tests; Wayland and Android adapters exist behind the same ports (with documented limitations).
8. CI is green on the supported matrix; docs distinguish tested from untested.
9. No source file is modified without a corresponding test.
10. The seven Phase 0 reports are updated to reflect the new state.

---

## 11. Explicit non-goals for the first migration cycle

- Do not rewrite `vision_match` algorithms.
- Do not change tool descriptions, schemas, defaults, or error text.
- Do not change the macro/rule JSON formats.
- Do not replace the hand-rolled MCP implementation before protocol fixtures exist.
- Do not add a mandatory runtime dependency.
- Do not add Wayland/Android before the ports and tool split are stable.
- Do not "fix" the unverified Anthropic tool contract by guessing; verify it against a real SDK/API in a dedicated task.

---

## 12. Approval gate

**Phase 0 stops here.** No production code has been modified. Phase 1 begins only after the audit reports are reviewed and approved, with the test harness as the first deliverable.
