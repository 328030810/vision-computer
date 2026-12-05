# Architecture Decisions — Vision Computer

**Audit date:** 2026-12-05
**Scope:** decisions required to reach the target architecture (Computer/Locator separation; Core independent of platform implementations, AI SDKs, and MCP SDK; Windows/macOS/X11/Wayland/Android).
**Status of all ADRs:** **PROPOSED** — recorded during Phase 0, not yet implemented. Phase 1 has not started.

---

## ADR-001 — Use Ports and Adapters, with Computer and Locator as separate ports

**Status:** Proposed
**Supersedes:** the implicit architecture in `computer_core.py` / `computer_tools.py`
**Related:** ADR-002, ADR-006

### Context

The current system has no interfaces. `ComputerTools` directly imports `Executor`/`Screen` (`computer_tools.py:28`), `vision_match` (`:27`), and the platform window backend (`:29`). `local_engine` imports `Executor`/`Screen` and `vision_match` (`local_engine.py:19-20`). `computer_core` hardwires `mss`, `pyautogui`, and `pyperclip` (`computer_core.py:33-39`). As a result:

- Adding Wayland or Android requires editing the center of the system.
- Replacing template matching requires editing tools and the rule engine.
- Unit testing requires a desktop, a display, and third-party packages.
- The "core" cannot be imported on a headless machine.

The target explicitly requires Computer and Locator to be completely separated and Core to be independent of platform implementations.

### Decision

Adopt a ports-and-adapters (hexagonal) architecture:

- **Domain ports** (stdlib only):
  - `ScreenPort` — capture, zoom, encode, coordinate mapping.
  - `InputPort` — execute named actions.
  - `ComputerPort` — facade combining screen + input.
  - `LocatorPort` — find/wait for a visual target.
  - `WindowPort` — list/find/focus/get windows.
  - `ToolService` — specs/call/resume/cancel for transports.
- **Application services** depend only on ports: tool service, rule engine, recorder, agent loop.
- **Adapters** implement ports: PyAutoGUI desktop, Windows/macOS/X11/Wayland/Android, template locator, provider formats, MCP/HTTP transports, AI SDK agents.
- **Composition root** (`bootstrap.py`) selects adapters from configuration and injects them.

Domain and application modules must not import `mss`, `pyautogui`, `pyperclip`, `Quartz`, `anthropic`, `openai`, `google-genai`, `mcp`, `cv2`, or platform binaries.

### Alternatives considered

1. **Keep concrete classes, add conditionals per platform.** Lowest short-term effort, but scales poorly to Wayland/Android and keeps the core untestable.
2. **Class inheritance hierarchy (`BaseComputer` → `WindowsComputer` …).** Still couples consumers to a base class and tends to produce deep hierarchies; protocols allow structural typing and easier fakes.
3. **Full rewrite into a new package.** Cleanest theoretically, but violates the "do not rewrite" constraint and is unsafe with zero tests.

### Consequences

**Positive:**
- New platforms and locators are additive, not invasive.
- Tests use fakes with no display or third-party packages.
- The dependency rule is mechanically checkable (import-lint test).

**Negative / costs:**
- More files and indirection; small features may touch a port + adapter + tests.
- Requires discipline to keep domain imports clean.
- Initial migration carries risk because there are no tests; mitigated by ADR-005 and ADR-008.

### Compliance check

An import-lint test asserts:
```
domain/*        -> stdlib only
application/*   -> domain only
adapters/*      -> domain + third-party
transports/*    -> application + domain
```

---

## ADR-002 — Locator is a first-class port; template matching is one adapter

**Status:** Proposed
**Related:** ADR-001

### Context

"Locator" currently means `vision_match.py` plus direct calls from `computer_tools` (`:27, 601-649`) and `local_engine` (`:19, 83-87`). The matcher is single-scale normalized cross-correlation, with OpenCV and NumPy backends (`vision_match.py:55-113`). There is no interface, so:

- A future OCR/accessibility/ML locator cannot be substituted.
- Tests must use real images and the real matcher.
- The rule engine and tool layer are tied to one implementation.

The target requires Computer and Locator to be completely separated.

### Decision

Define a `LocatorPort`:

```python
class LocatorPort(Protocol):
    def find(self, image, template, *, threshold: float, region=None) -> MatchResult: ...
    def wait(self, screen, template, *, timeout: float, threshold: float,
             region=None, present: bool = True, poll: float = 0.1
             ) -> tuple[bool, MatchResult]: ...
```

- `TemplateLocator` wraps `vision_match` and is the default.
- Template storage (save/list/load, PNG `screen` metadata, scaling) belongs to the locator/template service, not the tool layer.
- Future locators (OCR, accessibility tree, ML detector, Android UIAutomator) implement the same port.
- `ComputerTools` and `run_rule_loop` accept an injected locator; the default preserves current behavior.

### Alternatives considered

1. **Keep module-level functions.** Simple now, but no substitution/testing seam and violates the separation goal.
2. **Put matching inside `Computer`.** Conflates "where" with "act"; prevents using a different locator per task and makes the Computer adapter heavier.
3. **Async locator API.** The current system is synchronous/threaded; introducing async would be a larger behavioral change. Keep sync in this cycle; revisit if the HTTP server moves to async.

### Consequences

**Positive:**
- A fake locator makes rule/tool tests deterministic and fast.
- New locators are additive.
- The "where" and "act" concerns are separated in code, not just in prose.

**Negative / costs:**
- One more indirection in the hot 10 Hz loop; must ensure the adapter does not add overhead.
- `vision_match` remains a public module for CLI/backward compatibility, so there are two access paths during the transition.

### Success criteria

- `rg "vision_match" computer_tools.py local_engine.py` returns only compatibility re-exports (ideally nothing).
- Rule and image-tool tests pass with a fake locator that returns scripted scores.
- `vision_match` CLI behavior is unchanged.

---

## ADR-003 — AI SDKs live only in agent adapters; the tool contract is neutral

**Status:** Proposed
**Related:** ADR-001, ADR-004

### Context

- `vision_agent.py` hardcodes Anthropic: `anthropic.Anthropic`, `client.messages.create`, `computer_toolset_20260801`, `cache_control`, `toolset_name`, `stop_reason` (`vision_agent.py:37-54, 150-237`).
- `rule_runner.py` imports `anthropic` at module load (`:34-38`) and reuses `vision_agent.agent_loop`.
- `macro_runner.py` imports `vision_agent.anchor_box` (`:28`), which drags in Anthropic.
- `computer_tools.py` already has a neutral `ToolSpec`/`ToolResult` and provider converters (`:44-69, 714-836`), but the converters live in the tool layer.

The target requires Core to be independent of AI SDKs, and the project markets local/no-API operation.

### Decision

1. Keep `ToolSpec`/`ToolResult` as the neutral contract in `domain/`.
2. Move provider serialization to `adapters/providers/*` (MCP, OpenAI, Anthropic, Gemini).
3. Define an `AgentPort` and put provider loops in `adapters/agents/*`.
4. `vision_agent.py` becomes a CLI launcher plus compatibility re-exports; it no longer owns the loop.
5. Local modules (`macro_runner`, `rule_runner`) must not import any AI SDK at module load. `--ask-claude` lazy-loads the Anthropic adapter inside `assist()`.
6. `anchor_box` and `Recorder` move to domain/application modules so local replay has no AI dependency.
7. Missing optional SDKs raise a clear, catchable error at use time; only CLI `main()` converts it to a process exit.

### Alternatives considered

1. **Keep Anthropic in `vision_agent` and accept the coupling.** Rejected: it breaks `requirements-agent.txt` local workflows and blocks other providers.
2. **Use a generic HTTP abstraction for all providers.** Too low-level; each provider's tool-result semantics differ (images as separate messages, inline data, etc.).
3. **Adopt a third-party agent framework (LangChain/LiteLLM/etc.).** Adds a large dependency and hides provider-specific computer-use contracts; not justified for four small loops.

### Consequences

**Positive:**
- Local workflows work with no AI SDK installed.
- Provider changes are isolated; adding OpenAI/Gemini agents is additive.
- The tool service can be tested with a fake agent.

**Negative / costs:**
- Moving `agent_loop` is a high-risk refactor; preserve its exact message/caching/halt semantics with contract tests.
- The Anthropic computer-use contract is currently NOT VERIFIED; the adapter must be validated against a real SDK before claiming support.

### Success criteria

- `python -c "import macro_runner, rule_runner"` succeeds with only `requirements-agent.txt`.
- A fake Anthropic client test covers `agent_loop`/`run_calls` behavior.
- `vision_agent.py` CLI flags and output remain compatible.

---

## ADR-004 — Keep MCP in a transport adapter; retain the hand-rolled implementation initially

**Status:** Proposed
**Related:** ADR-001, ADR-003

### Context

`computer_server.py` implements MCP by hand (modern stateless protocol and legacy handshake) and also contains HTTP, REST, OpenAPI, and CLI code. There is no MCP SDK dependency, which already satisfies "Core must not depend on the MCP SDK." However:

- `McpCore` is typed against `ct.ComputerTools` (`computer_server.py:108-138`), so it cannot be tested with a fake tool service.
- Protocol behavior is unverified (no fixtures).
- Protocol, transport, and CLI changes share one 669-line file.

### Decision

1. Extract `McpCore` into `adapters/transports/mcp_core.py`, depending on a `ToolService` protocol and a small `ToolServiceInfo` value object (`coord_mode`, `read_only`, `lock_window`, window availability).
2. Keep the current hand-rolled protocol implementation for the first cycle; do not add the MCP SDK to runtime dependencies.
3. Add protocol fixtures (modern/legacy request/response pairs, header mismatches, error codes, cancellation) and make them the conformance gate.
4. Optionally add an MCP SDK-backed adapter later behind the same transport boundary; the SDK remains an optional extra.
5. Split HTTP (`http_rest.py`), stdio (`mcp_stdio.py`), and CLI (`cli/server.py`) into separate modules; `computer_server.py` stays a launcher.

### Alternatives considered

1. **Replace the hand-rolled MCP with the official SDK now.** Attractive for correctness, but changes behavior/dependencies and cannot be validated without the SDK; too risky before tests.
2. **Keep everything in `computer_server.py`.** Rejected: prevents fake-service tests and isolates no concerns.
3. **Move MCP into the core.** Explicitly forbidden by the target.

### Consequences

**Positive:**
- Protocol tests can run without platform libraries.
- MCP remains dependency-free in core; SDK adoption is optional.
- Transport changes no longer touch the tool service.

**Negative / costs:**
- Hand-rolled protocol remains a correctness risk until fixtures/real-client tests exist.
- Two potential MCP paths later (hand-rolled and SDK) require a clear default.

### Success criteria

- `McpCore` tests use a fake `ToolService` with no `ComputerTools` instance.
- All existing MCP methods and HTTP status codes are unchanged.
- Protocol fixtures cover modern and legacy paths.

---

## ADR-005 — Use a strangler-fig migration with root compatibility shims; no rewrite

**Status:** Proposed
**Related:** all ADRs

### Context

The project has no tests, no CI, and a broad implicit contract (18 tools, 5 formats, HTTP/MCP routes, macro/rule JSON, CLI flags). A rewrite would be unsafe and violates the explicit constraint "Do not rewrite the project." The existing code is compact enough to move incrementally.

### Decision

1. Every refactor step is a **pure move** (cut-and-paste + re-export), not a redesign.
2. Root modules (`computer_core.py`, `computer_tools.py`, `computer_windows.py`, `local_engine.py`, `computer_server.py`, `vision_agent.py`) remain as compatibility shims/launchers re-exporting the new implementation.
3. New seams are **additive with defaults that preserve current behavior**:
   - `ComputerTools(..., locator=None)` defaults to `TemplateLocator`.
   - `ComputerTools(..., executor=None, fast_executor=None)` defaults to the PyAutoGUI executors.
   - `run_rule_loop(..., locator=None)` defaults to the template locator.
4. One concern per change; each step must keep all golden/contract tests green.
5. Public contracts are frozen (see `MIGRATION_PLAN.md` §2). Wording, defaults, schemas, and error text do not change.
6. Root shims stay for at least one minor release after Phase 11.

### Alternatives considered

1. **Big-bang rewrite.** Rejected: high risk, no tests, violates constraints, loses undocumented behavior.
2. **In-place edits without shims.** Simpler file tree, but breaks existing imports/scripts mid-migration and makes rollback harder.
3. **Fork/parallel implementation.** Duplicates behavior and risks divergence.

### Consequences

**Positive:**
- Every step is reversible; the system stays runnable throughout.
- Existing users/scripts see no change.
- Tests accumulate as the safety net grows.

**Negative / costs:**
- Temporary duplication (old shim + new implementation).
- The file tree is larger during the transition.
- Requires discipline to remove shims only after a deprecation period.

### Success criteria

- Each phase ends with a runnable system and a green test suite.
- Root imports/flags still work at every commit.
- No phase changes a public contract without explicit approval.

---

## ADR-006 — Keep PyAutoGUI/mss as the initial desktop adapter; add platforms incrementally

**Status:** Proposed
**Related:** ADR-001

### Context

`pyautogui` + `mss` + `pyperclip` already provide Windows, macOS, and X11 behavior, with DPI/Retina handling and clipboard fallback (`computer_core.py`). Replacing them immediately would be a large behavioral risk. At the same time, Wayland and Android cannot be supported by this stack, and the window layer is Windows-first.

### Decision

1. Extract the current implementation into `adapters/desktop_pyautogui.py` and keep it as the **default** desktop adapter for Windows, macOS, and X11.
2. Define adapters for window backends per platform; keep `auto` selection with graceful degradation.
3. Add **Wayland** as a separate adapter (portal ScreenCast + RemoteDesktop/libei, or ydotool fallback), not as conditionals in the desktop adapter.
4. Add **Android** as a separate adapter (ADB/accessibility), with its own coordinate and lifecycle model.
5. Add **multi-monitor** support as a display service, defaulting to the current primary-monitor behavior.
6. Do not claim a platform is supported until it passes the shared contract tests and a documented manual/integration check.

### Alternatives considered

1. **Replace PyAutoGUI with a custom cross-platform layer now.** High risk, no tests, and unlikely to improve Windows/macOS/X11 quickly.
2. **Use a single "best-effort" conditional core for all platforms.** Repeats the current coupling and cannot handle Wayland/Android cleanly.
3. **Drop desktop support and focus on Android.** Not acceptable; existing users and docs depend on desktop.

### Consequences

**Positive:**
- Existing desktop behavior is preserved.
- New platforms are additive and independently testable.
- Platform failures degrade to a clear "unsupported" message rather than crashing core.

**Negative / costs:**
- PyAutoGUI remains a dependency for the default adapter.
- Wayland/Android require new dependencies and manual test infrastructure.
- The multi-monitor model is a cross-cutting change; schedule it after the ports are stable.

### Success criteria

- `PyAutoGUIComputer` passes the shared `ScreenPort`/`InputPort` contract tests.
- Wayland/Android adapters pass the same contracts with recorded frames/fakes.
- Primary-monitor defaults are unchanged for existing users.

---

## ADR-007 — Serialize physical input at the process level; make cancellation explicit

**Status:** Proposed
**Related:** ADR-001, ADR-006

### Context

A process controls exactly one physical mouse/keyboard. The current implementation serializes every tool call with one `RLock` (`computer_tools.py:158, 206`) and uses one process-wide cancellation event (`:159, 196-198`). `run_rules` can hold the lock for up to 600 seconds. This is simple but has consequences:

- One long-running job blocks all HTTP/MCP clients.
- A cancellation affects "the current long task", not a specific request.
- Health/read-only operations that call tools can block.
- Tests cannot run input paths in parallel.

### Decision

1. Keep **one input arbiter per process** (physical input is singular), but make the semantics explicit:
   - `InputArbiter` owns the lock and a queue of action jobs.
   - Short tool calls acquire it directly; `run_rules` runs as a cancellable job with a job id.
   - Cancellation is per-job; `notifications/cancelled` cancels the active job, not an arbitrary future call.
2. `ComputerTools.call` remains serialized for compatibility; long-running rule execution is moved behind the arbiter so it does not hold the façade lock for its full duration (Phase 9).
3. Health and metadata endpoints do not acquire the input lock.
4. Document that one process = one pointer; multi-client concurrency is cooperative, not parallel.
5. Tests use a fake arbiter to verify ordering/cancellation without real input.

### Alternatives considered

1. **Allow parallel input.** Impossible for one physical pointer; would interleave clicks unpredictably.
2. **One process per client/session.** A valid future architecture, but a much larger change; out of scope for this cycle.
3. **Keep the single `RLock` and document it.** Simplest, but leaves the head-of-line blocking and ambiguous cancellation.

### Consequences

**Positive:**
- Predictable input ordering.
- Cancellation targets a job, not "whatever runs next".
- Long rule jobs no longer block metadata/health.

**Negative / costs:**
- More state (job ids, active job) and careful lock design.
- Existing callers that relied on the global event need a compatibility path.

### Success criteria

- A 600-second `run_rules` does not block `GET /health` or `GET /tools`.
- A cancellation stops the intended job and leaves subsequent calls unaffected.
- Fake-arbiter tests cover ordering and cancellation.

---

## ADR-008 — Characterization tests first; test tooling is dev-only

**Status:** Proposed
**Related:** ADR-005

### Context

There are no tests, fixtures, CI, or test dependencies. The documentation claims extensive testing, but nothing in the repository substantiates it. The architecture imports platform libraries at module load, mutating global state, which makes testing hard. Any refactor without a safety net is high risk.

### Decision

1. Phase 1 adds a test suite **before any production code move**.
2. Tests cover:
   - Pure functions and coordinate math.
   - Golden tool specs for all five provider formats.
   - Golden MCP/HTTP request/response fixtures.
   - Fake screen/input/locator/window/agent/tool-service implementations.
   - Rule-engine statuses and macro/rule format round-trips.
3. Tests must run **headless**:
   - Test-side stubs for `mss`/`pyautogui`/`pyperclip`, or `xvfb-run` on Linux.
   - No real screen capture, input, window manager, or API calls in unit/contract tests.
4. Test tooling (`pytest`, coverage, linter) is a **dev-only extra**, not a runtime dependency. The project must remain installable with only its runtime requirements.
5. Real-hardware/integration tests are separate, explicitly labeled, and never a prerequisite for unit CI.
6. CI runs at least:
   - Unit/contract tests on Windows, macOS, Ubuntu X11.
   - A "no Anthropic installed" job for local macro/rule paths.
   - Protocol fixture tests for MCP/HTTP.
7. Coverage is a guide, not a gate, until the contracts are fully pinned; then set a floor for domain/application modules.

### Alternatives considered

1. **Refactor first, add tests later.** Rejected: no way to detect regressions across 18 tools and 5 formats.
2. **Rely on the documented sandbox tests.** Rejected: no artifacts, not reproducible, cannot be run in this repository.
3. **Only end-to-end tests with a real desktop.** Too slow, flaky, and unavailable in CI; use them as a supplement.

### Consequences

**Positive:**
- Every migration step has an objective pass/fail signal.
- Fakes make domain/application tests fast and portable.
- The test suite becomes the executable specification that the docs lack.

**Negative / costs:**
- Up-front effort before visible refactoring.
- Test-side stubs can mask import-time issues; the "no Anthropic" and headless jobs mitigate this.
- Golden files must be updated deliberately when a contract changes.

### Success criteria

- The suite runs on a clean machine with no display, no API key, and no real desktop.
- Every public contract in `MIGRATION_PLAN.md` §2 has at least one test.
- A deliberately introduced behavior change is caught by the suite.

---

## Decision summary

| ADR | Decision | Primary rationale | Risk if ignored |
|---|---|---|---|
| 001 | Ports and Adapters; Computer/Locator as separate ports | Target architecture; platform/testability | Core remains untestable and platform-locked |
| 002 | Locator is a port; template matching is an adapter | Separation of "where" and "act"; substitutability | Tool/rule layers stay tied to one matcher |
| 003 | AI SDKs only in agent adapters; neutral tool contract | Local/no-API operation; provider independence | Local tools keep requiring Anthropic |
| 004 | MCP in a transport adapter; keep hand-rolled initially | No MCP SDK in core; testability | Protocol code stays monolithic and unverified |
| 005 | Strangler-fig with compatibility shims | Preserve behavior; no rewrite | Big-bang breakage with no safety net |
| 006 | PyAutoGUI/mss as default desktop adapter; platforms incremental | Preserve desktop behavior; add Wayland/Android cleanly | Platform conditionals spread through core |
| 007 | Process-level input arbitration; per-job cancellation | One physical pointer; predictable behavior | Head-of-line blocking and ambiguous cancellation |
| 008 | Characterization tests first; dev-only test tooling | No tests exist; refactor safety | Unverifiable regressions |

**All decisions are proposals. None has been implemented. Phase 1 requires approval.**
