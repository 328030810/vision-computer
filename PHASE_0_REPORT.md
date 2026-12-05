# Phase 0 Audit Report — Vision Computer

**Project:** Vision Computer (`C:\Users\weiyi\Temp\VisionComputer`)
**Audit date:** 2026-12-05
**Auditor:** Senior software architect (Claude Code)
**Audit type:** Static source audit (Phase 0 only)
**Status:** COMPLETE — Phase 1 not started. Awaiting approval.

---

## 0. Verification basis (read this first)

This audit was performed by **reading source code only**. No business source file was executed, no GUI was driven, no network call was made, and no test suite was run (none exists).

Throughout this report and the companion reports:

- **IMPLEMENTED** means *a complete, reachable code path exists and was verified by reading the code*. It does **not** mean the feature was executed successfully.
- **PARTIAL** means code exists but covers only some platforms, formats, or edge cases, or a known gap prevents full behavior.
- **EXAMPLE_ONLY** means the capability is demonstrated only in `examples/` or `demo/`, not exercised by a production entry point.
- **NOT VERIFIED** means the documentation claims the behavior, but the claim cannot be confirmed by reading the repository (for example, it depends on an external SDK/API contract or on tests that are not present).
- **NOT IMPLEMENTED** is used for target-architecture or target-platform capabilities for which **no code exists at all**. This extra status is used instead of mislabeling a missing feature as "NOT VERIFIED".

The project documentation (`README.md`, `AGENT_TOOL.md`) makes extensive runtime-testing claims (sandbox, headless Chrome, MCP SDK 2.3.0, 1x/2x screens). Those claims are recorded as claims, not as audit evidence, because **no test files, fixtures, CI configuration, or test logs exist in the repository** (see §3.5 and §6).

The requested `PROJECT_MASTER_SPEC.md` **does not exist** in the project root (the full file listing contains 21 files and no spec). The audit therefore uses the target architecture stated in the audit brief:

> Computer and Locator must be completely separated; Core must not depend on platform implementations, AI SDKs, or MCP SDK.
> Target platforms: Windows, macOS, Linux X11, Linux Wayland, Android.

This limitation is repeated in §3.4.

---

## 1. Executive summary

Vision Computer is a **pure-vision computer-control framework**: it screenshots the primary display, lets a model (or a local rule engine) decide what to do, and replays actions through real mouse/keyboard input. It ships with three distinct product surfaces:

1. **`vision_agent.py`** — a Claude-specific agent loop using the Anthropic SDK and Anthropic's computer-use tool type.
2. **`macro_runner.py` / `rule_runner.py` / `vision_match.py`** — local, API-free recording, replay, template matching, and a reactive rule engine.
3. **`computer_server.py`** — a model-agnostic MCP (stdio + HTTP) and REST/OpenAPI server exposing 16–18 tools, plus `computer_client.py`, a stdlib-only client.

**Overall assessment: a capable prototype with good operational thinking and a high refactoring risk.**

Strengths worth preserving:

- The capture/coordinate-mapping core (`computer_core.py`) is small, explicit, and handles DPI/Retina scaling, region capture, zoom, and clipboard-based non-ASCII input.
- The server security model is unusually thoughtful for a prototype: loopback-only default, bearer token with constant-time comparison, Host/Origin checks, read-only mode, allow-list, rate limit, audit log, and an emergency stop with explicit resume.
- The tool contract is genuinely model-neutral at the wire level: `ToolSpec` → MCP/OpenAI/OpenAI Responses/Anthropic/Gemini schemas, and `ToolResult` → each provider's tool-result message.
- The local template-matching path has an OpenCV backend and a pure-NumPy fallback, with resolution-aware template scaling.
- There is **no MCP SDK dependency in the core**; MCP is implemented directly. This already satisfies one part of the target architecture, albeit at the cost of protocol code volume and no protocol tests.

Principal gaps:

- **No tests at all**, no fixtures, no CI. The architecture is hard to test because platform libraries and global state are imported at module load.
- **`computer_tools.py` is an 836-line god module** mixing tool schemas, validation, safety policy, window/platform access, template storage, locator calls, rule-engine orchestration, and provider serialization. It is 24% of production code and the main refactoring hazard.
- **There is no Computer port and no Locator port.** `Screen` + `Executor` directly import `mss`, `pyautogui`, and `pyperclip`; `computer_tools` directly imports the platform window backend and `vision_match`.
- **The local-only workflows are transitively coupled to the Anthropic SDK.** `macro_runner.py` imports `vision_agent.anchor_box`, and `vision_agent` imports `anthropic` at module load and exits if it is missing; `rule_runner.py` imports `anthropic` unconditionally even when `--ask-claude` is off. This contradicts the "local, no API, no model SDK" positioning and breaks `requirements-agent.txt` users.
- **Cross-platform coverage is Windows-first.** Windows has a detailed ctypes window backend; macOS and Linux/X11 are explicitly "best effort, not tested on real hardware"; **Wayland and Android have no implementation at all**; only the primary monitor is supported.
- **Runtime claims are unverifiable.** The Anthropic tool type `computer_toolset_20260801`, `toolset_name`, MCP protocol version `2026-07-28`, `mcp.Client`, and `httpx2` all depend on external contracts that cannot be checked statically.

**Refactor readiness:** LOW to MEDIUM. The domain logic is compact enough to migrate incrementally, but the absence of characterization tests means Phase 1 must start with a test harness and golden contracts, not with a code move.

**No business source code was modified.** A SHA-256 baseline was taken before writing reports and rechecked afterward (see §10).

---

## 2. Project overview

### 2.1 What the project does

The pipeline is:

```
capture screen (mss) → resize to ≤ max_edge (Pillow) → encode JPEG/base64
        → model sees pixels (or local template matcher sees pixels)
        → action decision (click/type/key/scroll/...)
        → coordinate mapped back to real screen (pyautogui)
        → real input executed (pyautogui / clipboard)
        → new screenshot to verify
```

Three execution modes share the same capture/execute primitives:

| Mode | Entry point | Decision maker | API required? |
|---|---|---|---|
| Agentic | `vision_agent.py` | Anthropic Claude (computer-use tool) | Yes (Anthropic) |
| Generic agent | `computer_server.py` | Any MCP/REST client (OpenAI, Gemini, custom) | No (server itself) |
| Local | `macro_runner.py`, `rule_runner.py` | Recorded steps / template rules | No (except optional `--ask-claude`) |

### 2.2 File and line-of-code inventory

All Python files in the project (line counts from `wc -l`; "code~" excludes blank lines and full-line `#` comments but includes docstrings):

| # | File | Lines | Blank | Comment | Code~ | Classes | Defs | Role |
|---|---|---:|---:|---:|---:|---:|---:|---|
| 1 | `computer_tools.py` | 836 | 84 | 30 | 722 | 4 | 54 | Tool catalog, validation, safety, window/template/locator/rule orchestration, provider serialization |
| 2 | `computer_server.py` | 669 | 84 | 27 | 558 | 3 | 38 | MCP core, stdio/HTTP transports, REST/OpenAPI, CLI |
| 3 | `computer_core.py` | 392 | 57 | 12 | 323 | 2 | 41 | Screen capture/coordinates + 17-action Executor |
| 4 | `vision_agent.py` | 322 | 48 | 11 | 263 | 1 | 11 | Anthropic agent loop, recorder, system prompt, CLI |
| 5 | `computer_windows.py` | 300 | 46 | 18 | 236 | 6 | 24 | Window backends: Windows ctypes, macOS Quartz, Linux X11 wmctrl; WindowManager |
| 6 | `vision_match.py` | 250 | 41 | 9 | 200 | 1 | 12 | Template matching (OpenCV/NumPy), template I/O, pick/find CLI |
| 7 | `macro_runner.py` | 207 | 26 | 3 | 178 | 1 | 3 | Local JSON macro replay, image steps, anchor verification |
| 8 | `local_engine.py` | 200 | 27 | 3 | 170 | 2 | 8 | Rule model, scaling, rule loop, unknown-screen handoff |
| 9 | `rule_runner.py` | 172 | 20 | 2 | 150 | 0 | 3 | Rule-mode CLI, optional Claude assist |
| 10 | `computer_client.py` | 73 | 14 | 2 | 57 | 2 | 8 | Stdlib-only HTTP client |
| 11 | `examples/openai_agent.py` | 51 | 8 | 1 | 42 | 0 | 1 | OpenAI Chat Completions loop over HTTP |
| 12 | `examples/gemini_agent.py` | 51 | 8 | 1 | 42 | 0 | 1 | Gemini function-calling loop over HTTP |
| 13 | `examples/mcp_client.py` | 46 | 8 | 3 | 35 | 0 | 1 | Official MCP SDK client example |
| 14 | `examples/anthropic_agent.py` | 46 | 9 | 1 | 36 | 0 | 1 | Anthropic Messages loop over HTTP |
| | **TOTAL** | **3,615** | **480** | **123** | **3,012** | **22** | **206** | |
| | Production (1–10) | 3,421 | | | | | | |
| | Examples (11–14) | 194 | | | | | | |

Notes:

- `computer_tools.py` alone is **24.4%** of production lines; the three largest production files are **55.4%** of production lines.
- "Defs" counts function/method definitions found by AST walking, including nested and private methods.
- No `pyproject.toml`, `setup.py`, `setup.cfg`, `tox.ini`, `pytest.ini`, `conftest.py`, or CI workflow exists.
- No `.git` directory exists (`Is a git repository: false`), so no git-based change verification is possible.

### 2.3 Module profiles

| Module | Purpose | Key public surface | Key dependencies |
|---|---|---|---|
| `computer_core.py` | Pure capture + input execution. Screenshot, resize, region crop, zoom, coordinate mapping, 17 actions, key normalization, clipboard paste. | `Screen`, `Executor`, `normalize_combo` | `mss`, `pyautogui`, `pyperclip`, `Pillow`; Windows `ctypes` DPI setup at import |
| `computer_tools.py` | Model-neutral tool layer. Defines 16 base tools (+2 window tools), JSON-Schema validation, read-only/allow-list/rate-limit/halt/audit, template store, image-finding tools, `run_rules` bridge, provider schema/result adapters. | `ComputerTools`, `ToolSpec`, `ToolResult`, `validate`, `to_provider_tools`, five `result_to_*` functions | `computer_core`, `vision_match`, `computer_windows`, `local_engine`, Pillow (deferred) |
| `computer_server.py` | MCP implementation (modern stateless + legacy handshake), stdio transport, HTTP transport, REST endpoints, OpenAPI generation, CLI. | `McpCore`, `App`, `make_http_server`, `serve_stdio`, `main` | `computer_tools` only (plus stdlib) |
| `computer_windows.py` | Platform window discovery/focus/rect. Despite the name, contains Windows, macOS, and Linux X11 backends. | `WindowManager`, `WindowInfo`, `get_backend`, `WinBackend`, `MacBackend`, `LinuxBackend` | Windows: `ctypes`; macOS: `Quartz`, `osascript`; Linux: `wmctrl`, `xdotool` |
| `local_engine.py` | Rule model and reactive loop. Rules are template → actions; supports cooldown, max_times, idle screens, stop screen, unknown-screen handoff. | `Rule`, `build_rules`, `run_rule_loop`, `fire`, `scale_input`, `scale_region` | `vision_match`, `computer_core` |
| `vision_match.py` | Local template matching and template I/O; CLI for picking and probing templates. | `match_template`, `wait_for_image`, `load_template`, `backend_name` | Pillow; optional NumPy/OpenCV; deferred `computer_core` for CLI |
| `macro_runner.py` | Replay recorded JSON steps at local speed, with `wait_for`/`wait_gone`/`click_image` image steps and anchor verification. | `main`, `run_image_step`, `anchor_diff` | `computer_core`, `vision_match`, `local_engine`, `vision_agent` (for `anchor_box`), `pyautogui`, Pillow |
| `rule_runner.py` | CLI for rule mode; optional Claude assist when the screen is unknown. | `main`, `assist` | `local_engine`, `vision_match`, `vision_agent` (`agent_loop`, `Executor`, `Recorder`), `anthropic`, `pyautogui` |
| `vision_agent.py` | Anthropic computer-use agent loop, prompt, batch execution/halt semantics, recorder. | `agent_loop`, `run_calls`, `Recorder`, `anchor_box`, `main` | `anthropic`, `computer_core`, `local_engine` |
| `computer_client.py` | Stdlib-only HTTP client for the REST server. | `ComputerClient`, `ComputerError`, `save_first_image` | stdlib only |
| `examples/*.py` | Four ~50-line integration examples. | `run`, `main` | `computer_client`; OpenAI/Gemini/Anthropic/MCP SDKs imported lazily |

### 2.4 Current vs target architecture (one-line verdict)

| Target requirement | Current state | Verdict |
|---|---|---|
| Computer and Locator completely separated | `ComputerTools` holds both; `run_rule_loop` alternates matcher and executor; no interfaces | **Not met** |
| Core must not depend on platform implementations | `computer_core` imports `mss`/`pyautogui`/`pyperclip` directly and contains `IS_MAC`/`IS_WIN`, DPI, scroll-unit, and clipboard-key conditionals | **Not met** |
| Core must not depend on AI SDKs | `computer_core` itself is clean; the agent/assist layer hardcodes Anthropic, and local runners import it transitively | **Partially met** |
| Core must not depend on MCP SDK | No MCP SDK anywhere; MCP is hand-implemented | **Met (trivially)** |
| Windows / macOS / X11 / Wayland / Android | Windows code present; macOS/X11 best-effort; Wayland/Android absent | **3 of 5 platforms have code paths; 2 absent** |

---

## 3. Audit methodology

### 3.1 Scope

- 10 production Python modules, 4 example Python modules.
- `requirements.txt`, `requirements-agent.txt`.
- `README.md`, `AGENT_TOOL.md`.
- `demo/rules_demo.json`, `demo/macro_demo.json`, `demo/test_page.html`.
- `PROJECT_MASTER_SPEC.md`: **not present**.

### 3.2 Techniques

1. **Full read** of every Python file and both requirements files, plus both docs and all demo JSON.
2. **AST extraction** (Python 3.12 `ast`, run with `-I`) to enumerate classes, functions, signatures, constants, and line numbers.
3. **Import extraction** (`ast.Import` / `ast.ImportFrom`) distinguishing top-level from deferred imports.
4. **Line-of-code counting** via `wc -l` and blank/comment analysis.
5. **Manual call-graph tracing** from each entry point (`main`, `serve_stdio`, HTTP routes, MCP methods) to confirm reachability.
6. **SHA-256 fingerprinting** of all source, requirements, docs, and demo files before writing reports.
7. **Cross-check of documentation claims against code**; unverifiable claims recorded as NOT VERIFIED.

### 3.3 What was not done

- No source execution, no `import` of project modules except AST parsing (which does not execute them).
- No GUI automation, screenshot capture, window enumeration, or input injection.
- No API calls to Anthropic/OpenAI/Gemini/MCP.
- No dependency installation or version resolution.
- No test execution (no tests exist).
- No performance measurement.

### 3.4 Specification limitation

`PROJECT_MASTER_SPEC.md` is absent. The audit treats the audit brief as the authoritative target:

- Computer/Locator separation.
- Core independence from platform implementations, AI SDKs, and MCP SDK.
- Five target platforms.

Where the brief is silent (for example, exact package layout or interface signatures), this report proposes options rather than asserting a spec requirement.

### 3.5 Evidence standard

- Every "IMPLEMENTED" claim cites a file and line region.
- Documentation-only claims are marked NOT VERIFIED.
- No test result is reported because no tests were run.
- Runtime behavior of `pyautogui`, `mss`, `Quartz`, `wmctrl`, `osascript`, and model APIs was not observed.

---

## 4. Key findings

Findings are ordered by refactoring impact. Severity is the auditor's judgment for a pre-refactor codebase.

### F-1 — There are zero tests, and the architecture actively resists testing (CRITICAL)

**Evidence:** repository listing contains no `test_*.py`, `*_test.py`, `tests/`, `conftest.py`, `pytest.ini`, `tox.ini`, `pyproject.toml`, or CI files. `demo/test_page.html` is a manual browser demo, not an automated test. `requirements*.txt` contain no test dependency. `computer_core.py:33-39` imports `mss`, `pyautogui`, `pyperclip`, and Pillow at module import and calls `sys.exit` on failure; `computer_core.py:22-31` mutates process-wide DPI state at import; `computer_tools.py:173-174` mutates global `pyautogui.FAILSAFE`/`PAUSE` in the constructor.

**Impact:** every refactor step is unguarded. The docs' extensive test claims cannot be reproduced. Moving code before building characterization tests would be reckless.

**Recommendation:** Phase 1 starts with tests against pure functions and fakes, not with module moves.

### F-2 — `computer_tools.py` is a god module with at least seven responsibilities (HIGH)

**Evidence:** one 836-line file contains:
1. Tool schema definitions (`_build_specs`, lines 374-484).
2. A hand-written JSON-Schema validator (`_type_ok`, `validate`, lines 75-132).
3. Safety policy (read-only, allow-list, rate limit, halt, audit; lines 139-246).
4. Window/platform orchestration (`_select_window`, `_track`, lines 248-309; imports `computer_windows` at line 29).
5. Template storage (`_tpath`, `_load_tpl`, `t_save_template`, `t_list_templates`, lines 340-355 and 574-599).
6. Locator calls (`_match_now`, `_wait_img`, `t_find_image`, `t_wait_for_image`, `t_click_image`, lines 601-649).
7. Rule-engine compilation and execution (`_compile_then`, `t_run_rules`, lines 652-707).
8. Provider serialization (`to_provider_tools`, `_gemini_schema`, `_strict_schema`, five `result_to_*`, lines 714-836).

**Impact:** any change to one concern risks the other seven; review and merge conflicts scale poorly; unit testing requires constructing the whole object graph.

### F-3 — No Computer abstraction and no Locator abstraction (CRITICAL for target architecture)

**Evidence:**
- `computer_core.py:33-39`: `Screen._grab` uses `mss` directly (`mss.mss()`, `sct.grab(sct.monitors[1])`, line 134-137); `Executor` calls `pyautogui` directly throughout (lines 258-391); `pyperclip` is used for non-ASCII input (line 280-294).
- `computer_core.py:19-20, 42-58`: platform semantics (`IS_MAC`, `IS_WIN`, `SCROLL_UNIT`, `SUPER`, key aliases, clipboard hotkey) are embedded in the core.
- `computer_tools.py:28`: the tool layer imports the concrete `Executor`/`Screen`.
- `computer_tools.py:601-649`: the tool layer calls `vision_match.match_template` directly.
- `local_engine.py:102-113`: the rule loop calls the matcher and the executor directly.
- No `Protocol`/ABC/interface for capture, input, windows, or matching exists anywhere.

**Impact:** adding Wayland or Android means editing core and tool layers; replacing template matching or mocking the screen requires monkey-patching.

### F-4 — Core depends on platform implementations (HIGH)

**Evidence:**
- `computer_core.py:22-31`: Windows-only `ctypes.windll.shcore` / `user32` DPI calls at import.
- `computer_core.py:19-20, 42-45`: macOS/Windows branches for scroll unit and modifier key.
- `computer_core.py:133-137`: primary-monitor-only capture via `mss`.
- `computer_windows.py:51-156`: Windows `ctypes`/DWM implementation, including an Alt-key foreground hack.
- `computer_tools.py:164-168`: constructs the platform backend via `get_backend()` inside the tool object.

**Impact:** the module called "core" is a desktop adapter, not a portable domain core. The target "core must not depend on platform implementations" is unmet.

### F-5 — Local, API-free workflows transitively require the Anthropic SDK (HIGH)

**Evidence:**
- `macro_runner.py:28`: `from vision_agent import anchor_box`.
- `vision_agent.py:37-40`: `import anthropic` at module level; on `ImportError`, `sys.exit("缺少依赖:anthropic ...")`.
- `rule_runner.py:34-38`: imports `anthropic` and `pyautogui` at module level; exits if either is missing, **even when `--ask-claude` is not used**.
- `requirements-agent.txt` intentionally excludes `anthropic`.

**Impact:** `requirements-agent.txt` users cannot run `macro_runner.py` or `rule_runner.py`, despite both being marketed as local/no-API tools. A missing optional dependency turns into a process exit at import time.

### F-6 — Anthropic is hardcoded in the agent layer (HIGH)

**Evidence:**
- `vision_agent.py:53-54`: default model `claude-sonnet-5-5`; tool declaration `{"type": "computer_toolset_20260801", ...}`.
- `vision_agent.py:216-237`: `client.messages.create(...)`, `resp.content`, `b.type`, `b.tool_use`, `resp.stop_reason`.
- `vision_agent.py:150-160`: Anthropic-specific `cache_control` breakpoints.
- `vision_agent.py:171-175`: Anthropic-specific `toolset_name` handling.
- `rule_runner.py:41-60`: Claude-only assist path using `agent_loop`.

**Impact:** the "model-agnostic" claim is true for the server, but false for the flagship CLI. There is no agent/provider interface, no model registry, and no way to use another model in `vision_agent.py` without editing code.

### F-7 — Provider-format knowledge lives inside the tool layer (MEDIUM)

**Evidence:** `computer_tools.py:714-836` contains Gemini schema pruning, OpenAI strict-mode transformation, and five result converters (`result_to_mcp`, `result_to_anthropic`, `result_to_openai_messages`, `result_to_openai_responses_items`, `result_to_gemini_parts`).

**Impact:** adding a provider edits the god module and risks breaking tool execution; provider quirks are untestable in isolation; the "core" tool contract and the wire formats are not separated.

### F-8 — MCP, HTTP, and CLI are one 669-line module (MEDIUM)

**Evidence:** `computer_server.py` contains protocol constants (lines 43-60), MCP dispatch (`McpCore`, lines 108-227), stdio transport (lines 234-271), HTTP handler construction (lines 354-519), server factory (lines 531-536), argument parser (lines 543-572), and `main` (lines 592-669).

**Impact:** protocol changes, HTTP security changes, and CLI changes share one file and one review surface. `McpCore` is a reasonable seam (it takes `(msg, headers)` and returns `(status, response)`), but it is typed against the concrete `ComputerTools`, so it cannot be tested with a fake tool service without constructing the real one.

### F-9 — The rule engine and tool layer are coupled to the concrete action set (MEDIUM)

**Evidence:** `local_engine.py:80` rejects actions not in `Executor.NAMES`; `local_engine.py:102-113` calls `ex.run(name, inp)`; `computer_tools.py:652-669` re-implements rule-action compilation against `CLICK_NAMES` and string prefixes (`key:`, `type:`).

**Impact:** adding an action requires touching core, rule validation, tool compilation, and possibly provider schemas. The rule engine cannot run against a different Computer implementation.

### F-10 — Platform coverage is uneven; Wayland and Android are absent (HIGH for the target)

**Evidence:**
- Windows: `computer_windows.py:51-156` (ctypes user32/dwmapi/kernel32); DPI handling in `computer_core.py:22-31`.
- macOS: `computer_windows.py:163-194` (Quartz + osascript), explicitly "best effort, not tested on real hardware" in the module docstring (lines 10-12).
- Linux X11: `computer_windows.py:201-232` (wmctrl + xdotool), same "best effort" caveat; README line 213 says X11 only, Wayland unsupported.
- Wayland: no code, no portal, no ydotool, no detection.
- Android: no code, no ADB, no accessibility service, no MediaProjection.
- Multi-monitor: `mss.monitors[1]` (primary only) at `computer_core.py:136`; README line 214 confirms.

**Impact:** 2 of 5 target platforms (Wayland, Android) cannot be supported without new adapters; macOS/X11 code is unverified. The current core's primary-monitor assumption is baked into capture and coordinate mapping.

### F-11 — Documentation claims are not backed by repository artifacts (MEDIUM)

**Evidence:** `AGENT_TOOL.md:124-138` claims protocol, HTTP, tool, window, and Chrome end-to-end tests. `README.md:190-194` claims Chrome 5/5 hits and reaction times. There are no test files, fixtures, logs, or CI. `examples/openai_agent.py:7`, `examples/anthropic_agent.py:10`, `examples/gemini_agent.py:7` explicitly say the real API integration was not tested.

**Impact:** a refactor cannot use the docs as a regression oracle; claims should be re-established with executable tests.

### F-12 — Demo assets are missing (LOW)

**Evidence:** `demo/macro_demo.json` and `demo/rules_demo.json` reference `target.png`, `done.png`, and `idle.png`; `demo/` contains only the two JSON files and `test_page.html`. The README instructs the user to generate the PNGs with `vision_match.py pick`.

**Impact:** demos are not runnable out of the box; a fresh checkout cannot reproduce the documented demo without manual template capture.

### F-13 — No packaging, no version pins, no CI (MEDIUM)

**Evidence:** no packaging files; `requirements.txt` and `requirements-agent.txt` contain bare package names with no version specifiers; no lockfile; no CI config. README claims Python 3.9+, but the code uses PEP 604 annotations (`str | None`) with `from __future__ import annotations`; this parses on 3.9 but was not tested there.

**Impact:** non-reproducible environments and drift risk, especially for `anthropic` (the computer-use tool contract is version-sensitive) and `mcp` (examples).

### F-14 — Global mutable state and a single execution lock constrain concurrency (MEDIUM)

**Evidence:** `pyautogui.FAILSAFE`/`PAUSE` are process-global (`computer_core.py` users, `computer_tools.py:173-174`, `vision_agent.py:268-269`, `macro_runner.py:127-128`, `rule_runner.py:93-94`). `ComputerTools.call` holds `self._lock` for the entire tool call, including `run_rules` up to 600 seconds (`computer_tools.py:206`, `t_run_rules` line 689). Cancellation is a single process-wide `threading.Event` (`computer_tools.py:159, 196-198`).

**Impact:** one long `run_rules` blocks every other tool call in the HTTP server; two clients cannot operate independently; tests cannot run in parallel; a stale cancel event can affect the next call (it is cleared at the start of each `call`, line 207).

---

## 5. Architecture problems

### AP-1 — Missing ports: Computer and Locator are concrete, not interfaces

**Current:** `Screen`/`Executor` are concrete classes bound to `mss`/`pyautogui`/`pyperclip`; `vision_match` is a module of functions over PIL images; `ComputerTools` and `local_engine` call both directly.

**Target:** `Computer` port (capture, pointer, keyboard, clipboard, window operations) and `Locator` port (find/wait with a screenshot + template + region), with platform/implementation adapters behind them.

**Consequence:** no dependency inversion; every new platform or matcher edits the center of the system. This is the single most important structural gap.

### AP-2 — The tool layer depends on the platform layer

**Current:** `computer_tools.py:29` imports `WindowError`, `WindowManager`, `get_backend` from `computer_windows`; `__init__` calls `get_backend()` (lines 164-168); `_select_window`/`_track` use backend internals (`wm.b.get`, `w.minimized`, `w.foreground`, `w.rect()`; lines 254-309).

**Target:** tool service depends on a `WindowService`/`Computer` port; platform selection happens in a composition root.

**Consequence:** the model-facing tool layer is not portable or testable without a real OS backend (or monkey-patching).

### AP-3 — `computer_core` is a desktop adapter, not a core

**Current:** platform conditionals (`IS_MAC`/`IS_WIN`), DPI mutation, mss primary-monitor assumption, pyautogui key names, macOS scroll unit, and clipboard hotkey all live in `computer_core.py`.

**Target:** a platform-neutral domain model (coordinates, actions, results, errors) plus a `PyAutoGUIComputer` adapter (and future Wayland/Android adapters) that owns these details.

**Consequence:** the target's "Core must not depend on platform implementations" is violated at the most fundamental module.

### AP-4 — AI SDK and agent loop are fused into one CLI

**Current:** `vision_agent.py` combines system prompt, Anthropic client creation, message loop, tool-result handling, recorder, CLI, and screenshot saving. `rule_runner.py` reuses `agent_loop` through `vision_agent`, and `macro_runner.py` imports `anchor_box` from it.

**Target:** an `Agent` port / provider adapter (Anthropic, OpenAI, Gemini, custom) that consumes neutral `ToolSpec`/`ToolResult`; recorder and anchor logic in domain/utility modules.

**Consequence:** local tools inherit Anthropic as a hard dependency; a second agent provider means duplicating the loop.

### AP-5 — Provider wire formats are in the tool module, not at the edge

**Current:** `computer_tools.py:714-836` knows Gemini schema restrictions, OpenAI strict mode, MCP content shape, Anthropic tool_result shape, and OpenAI Responses items.

**Target:** a neutral `ToolSpec`/`ToolResult` contract in the core; provider serializers in `adapters/providers/*`; the server selects an adapter.

**Consequence:** every provider change touches the god module; provider behavior cannot be tested without importing the tool layer (and thus platform libraries).

### AP-6 — MCP protocol is hand-implemented and untested, with no protocol seam

**Current:** `McpCore` implements modern envelopes, legacy initialization, header consistency, version negotiation, and error codes by hand; it is typed against `ct.ComputerTools`.

**Target:** a transport-agnostic MCP adapter that depends on a `ToolService` protocol; protocol conformance tests against recorded fixtures; optionally the official SDK behind the same adapter.

**Consequence:** protocol correctness is a hypothesis; any refactor of `ComputerTools` breaks the protocol layer; no way to test MCP without platform libraries.

### AP-7 — Rule engine, locator, and executor form an implicit triad

**Current:** `local_engine.run_rule_loop` takes `screen` and `ex` with no formal protocol; `Rule.match` calls `vm.match_template`; `fire` calls `ex.run`; validation uses `Executor.NAMES`.

**Target:** `RuleEngine` depends on `Locator` + `Computer` + `ActionRegistry` ports; rules are data, not coupled to a concrete executor.

**Consequence:** the local engine cannot be reused with a non-pyautogui computer or a non-template locator; action extensibility requires edits in three modules.

### AP-8 — Process-global input state and serialized execution

**Current:** `pyautogui.FAILSAFE`/`PAUSE` are global; `ComputerTools` serializes every call with one `RLock`; `run_rules` can hold it for 600 seconds; cancellation is one event for the whole process.

**Target:** explicit `ComputerSession`/`InputArbiter` with documented single-pointer semantics, per-call cancellation tokens, and a server-level queue; health and read-only operations should not be blocked by a long action.

**Consequence:** one stuck agent blocks all clients; tests cannot isolate state; multi-session use (the likely future for MCP) is unsafe.

### AP-9 — No composition root

**Current:** each entry point (`vision_agent.main`, `computer_server.build_tools`, `macro_runner.main`, `rule_runner.main`) constructs its own `Screen`, `Executor`, `ComputerTools`, window backend, and recorder. There is no single place where platform/agent/provider choices are wired.

**Target:** `bootstrap.py` / composition root that selects adapters from config and injects them into the application core.

**Consequence:** duplicated wiring, inconsistent defaults (delays, max_edge, dry-run), and hard-coded platform selection scattered across entry points.

---

## 6. Platform compatibility assessment

| Platform | Screen capture | Mouse/keyboard | Clipboard | Window backend | Multi-monitor | Status | Evidence / notes |
|---|---|---|---|---|---|---|---|
| **Windows 10/11** | `mss` (primary) | `pyautogui` | `pyperclip` | `ctypes` user32/dwmapi/kernel32 | No (primary only) | **PARTIAL / best code coverage, untested on real hardware** | `computer_core.py:22-31` DPI; `computer_windows.py:51-156`; README says admin windows need admin process |
| **macOS** | `mss` (Retina physical pixels) | `pyautogui` | `pyperclip` | Quartz list + `osascript` focus | No | **PARTIAL / best-effort, code says untested** | `computer_core.py:19,43,45,288`; `computer_windows.py:10-12,163-194`; permissions (Screen Recording + Accessibility) are external prerequisites, not checked |
| **Linux X11** | `mss` (X11) | `pyautogui` (X11) | `pyperclip` (needs xclip/xsel) | `wmctrl` + optional `xdotool` | No | **PARTIAL / best-effort, code says untested** | `computer_windows.py:201-232`; README line 213; no display/backend check at startup |
| **Linux Wayland** | **None** (mss/pyautogui are X11-oriented; XWayland partial at best) | **None** | `pyperclip` may work via XWayland | **None** | No | **NOT IMPLEMENTED** | No portal, no `grim`/`slurp`, no `ydotool`, no `libei`; README explicitly says unsupported |
| **Android** | **None** | **None** | **None** | **None** | N/A | **NOT IMPLEMENTED** | No ADB, MediaProjection, or AccessibilityService code |
| **Headless/CI** | Not supported | Not supported | N/A | N/A | N/A | **NOT IMPLEMENTED** | `computer_core` imports `pyautogui`/`mss` at module load; no fake backend |
| **Multi-monitor** | Primary only | Primary coordinate space | N/A | Windows enumerated across monitors but rect clipped to primary | **NOT IMPLEMENTED** | `computer_core.py:136` uses `sct.monitors[1]`; `pyautogui.size()`; README line 214 |

**Platform-specific code map:**

- `computer_core.py`: `IS_MAC`/`IS_WIN` (19-20), Windows DPI (22-31), `SCROLL_UNIT` (43), `SUPER` (45), macOS clipboard hotkey (288).
- `computer_windows.py`: `WinBackend` (51), `MacBackend` (163), `LinuxBackend` (201), `get_backend` (235).
- `vision_match.py`: none; relies on Pillow/NumPy/OpenCV (cross-platform).
- `computer_tools.py`: no direct OS API, but `pyautogui.FailSafeException` and `pyautogui.FAILSAFE/PAUSE` (173-174) and window backend construction (164-168).
- `computer_server.py`: OS-agnostic; `--window` availability depends on backend.
- `vision_agent.py` / `macro_runner.py` / `rule_runner.py`: OS-agnostic except through core.

**Key platform risks:**

1. Wayland cannot be supported by the current stack; a new capture/input adapter is required (portal ScreenCast + RemoteDesktop/libei, or compositor-specific APIs).
2. Android cannot be supported by pyautogui at all; it needs ADB/`scrcpy` or an on-device accessibility service, plus a different coordinate model.
3. macOS window titles require Screen Recording permission; without it, `MacBackend` falls back to the app name (`computer_windows.py:183`), which changes matching semantics.
4. Windows foreground stealing is mitigated by an Alt-key hack (`computer_windows.py:153-156`), which is fragile and may be blocked by policy.
5. Only the primary monitor is captured/mapped; windows partially off-screen are clipped and fully off-screen fail (`Screen.clip`, `computer_core.py:105-112`).

---

## 7. Risks

Likelihood/impact are qualitative. "Refactor risk" means risk to the upcoming migration, not product risk.

| ID | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| R-1 | Refactor breaks behavior with no tests to detect it | High | Critical | Characterization tests + golden contracts before any move (Phase 1) |
| R-2 | `computer_tools.py` split introduces import cycles or behavior drift | High | High | Strangler-fig extraction, one concern per step, re-export shims |
| R-3 | Anthropic computer-use contract (`computer_toolset_20260801`, `toolset_name`, `stop_reason="refusal"`) does not match the installed SDK | Medium | High | Contract test with a fake client; pin SDK; isolate in adapter; verify against real API before claiming support |
| R-4 | macOS/Linux window backends fail on real hardware | High | Medium | Platform CI/manual test matrix; feature-detect and degrade to full-screen; document unsupported cases |
| R-5 | Wayland/Android scope expands the refactor beyond desktop | High | High | Keep ports platform-neutral; deliver desktop adapters first; add mobile as a separate adapter phase |
| R-6 | Local-only tools remain unusable without `anthropic` | High | Medium | Move `anchor_box`/`Recorder` to neutral modules; lazy-import the agent adapter; test with `requirements-agent.txt` only |
| R-7 | Single global lock + 600s `run_rules` blocks HTTP clients | Medium | High | Separate long-running jobs from request/response; per-call cancellation; non-blocking health |
| R-8 | Rate limit is bypassed by `run_rules` (one call → up to 2,000 actions) | Medium | Medium | Count rule-fired actions against the rate budget or document the exception |
| R-9 | Clipboard restore is not exception-safe; typed secrets may remain in clipboard | Low | Medium | Wrap `_paste` in `try/finally`; clear on failure; document |
| R-10 | No TLS; remote mode relies on a reverse proxy | Medium | High | Keep loopback default; refuse non-loopback without TLS/proxy guidance; document threat model |
| R-11 | Prompt injection via screen content | High (inherent) | High | Keep human-confirmation guidance; add allow-lists/deny-lists and sensitive-action policies; do not claim solved |
| R-12 | Template matching is brittle to DPI/scale/theme changes | High | Medium | Keep `region`, thresholds, re-pick workflow; document; consider multi-scale matching later |
| R-13 | Protocol version strings (`2026-07-28`, legacy list) drift from the MCP spec | Medium | Medium | Protocol fixtures; isolate constants; conformance tests; consider official SDK adapter |
| R-14 | Missing demo assets make the demo unreproducible | High | Low | Ship generated PNGs or a script that creates them; add a smoke test |
| R-15 | Unpinned dependencies break reproducibility | High | Medium | Add a lockfile/constraints; pin `anthropic`, `mcp`; keep runtime and dev extras separate |
| R-16 | Python 3.9 claim may be false on some paths | Low | Low | Run a 3.9 CI job or raise the documented minimum to 3.10+ |
| R-17 | `httpx2` and `mcp.Client` in the MCP example may not exist | Medium | Low | Verify against the official SDK; fix the example; mark EXAMPLE_ONLY until then |

---

## 8. Recommendations

### P0 — Before any production code move

1. **Create a characterization test harness** (Phase 1, first step):
   - Pure functions: `normalize_combo`, `validate`, `_gemini_schema`, `_strict_schema`, `to_provider_tools`, all `result_to_*`, `scale_input`, `scale_region`, `anchor_box`, coordinate math with synthetic geometries.
   - Golden files: tool spec JSON for all five formats; MCP tool list; OpenAPI document.
   - Fake `Screen`/`Executor`/`Locator`/`WindowBackend` to test `ComputerTools`, `run_rule_loop`, `McpCore`, and HTTP routing without a display.
   - Contract tests for the Anthropic loop with a scripted fake client.
2. **Freeze the public contracts** before refactoring: 18 tool names and schemas, `/tools`, `/call`, `/mcp`, tool-result shapes, CLI flags, JSON macro/rule formats.

### P1 — Structural decoupling (preserve behavior)

3. **Extract ports**: `Computer` (capture/pointer/keyboard/clipboard/window) and `Locator` (find/wait) protocols; make the current `Screen`/`Executor`/`vision_match` adapters implement them without changing call sites.
4. **Split `computer_tools.py`** into `tool_specs`, `validation`, `safety`, `templates`, `locator_tools`, `rule_tools`, `service`, and move provider serialization to `providers/`.
5. **Break the Anthropic transitive dependency**: move `anchor_box` and `Recorder` to neutral modules; lazy-import the agent adapter in `rule_runner`; make `--ask-claude` an optional provider.
6. **Split `computer_server.py`** into `mcp_protocol`, `http_transport`, `stdio_transport`, and `cli`, with `McpCore` depending on a `ToolService` protocol.

### P2 — Platform and product hardening

7. **Platform adapter extraction**: `PyAutoGUIComputer` (Windows/macOS/X11), `WinWindowBackend`, `MacWindowBackend`, `X11WindowBackend`, plus a registry/composition root.
8. **Add Wayland and Android adapters** behind the same ports; do not contaminate core with their APIs.
9. **Packaging and reproducibility**: `pyproject.toml`, optional extras (`agent-anthropic`, `agent-openai`, `agent-gemini`, `mcp`), pinned constraints, CI matrix (Windows/macOS/Ubuntu X11; Wayland/Android as manual/integration).
10. **Truth-up documentation**: mark runtime claims as tested only where CI evidence exists; label untested platforms explicitly.

### Explicit non-goals for Phase 1

- No rewrite of the agent loop or MCP protocol.
- No change to tool names, schemas, JSON formats, or CLI flags.
- No new mandatory runtime dependency.
- No platform implementation added before the ports exist.

---

## 9. Readiness verdict

| Dimension | Rating | Rationale |
|---|---|---|
| Functional breadth | Strong | 18 tools, 17 actions, 5 provider formats, local rules/macros, MCP/REST/CLI |
| Code organization | Weak | God module; mixed concerns; no composition root |
| Testability | Very weak | No tests; import-time side effects; global state; concrete platform deps |
| Portability | Weak | Windows-first; Wayland/Android absent; primary monitor only |
| Security posture | Good for a prototype | Token, Host/Origin, read-only, rate limit, audit, emergency stop; no TLS/prompt-injection solution |
| Documentation | Good breadth, unverifiable claims | Detailed README/AGENT_TOOL; no test artifacts |
| Refactor risk | High | No safety net; broad implicit contracts |

**Conclusion:** proceed to Phase 1 only after approval and only with a test-first, strangler-fig plan. The target architecture is achievable without a rewrite because the capture/execute primitives are compact and the tool contract is already serializable; the main work is introducing seams and moving code behind them.

---

## 10. No-source-modification verification

A SHA-256 baseline of every Python file, requirements file, doc, and demo asset was recorded **before** any report was written:

```
8062c701... computer_client.py        280cbfe3... computer_core.py
12184c33... computer_server.py        ba394291... computer_tools.py
65a8b062... computer_windows.py       825379ce... local_engine.py
490e6aef... macro_runner.py           79be5a99... rule_runner.py
eefbd523... vision_agent.py           272c8ffb... vision_match.py
32ea2cdc... examples/anthropic_agent.py
eb79e8a9... examples/gemini_agent.py
91bab227... examples/mcp_client.py
243c0dbc... examples/openai_agent.py
e0e6a990... requirements-agent.txt    e3e4781f... requirements.txt
3fef63da... README.md                 c67fae96... AGENT_TOOL.md
35d0c433... demo/macro_demo.json      02cbcc7c... demo/rules_demo.json
4ad0691b... demo/test_page.html
```

After the seven reports were written, the same files were re-hashed and compared with `sha256sum -c`. **All 21 baseline entries returned `OK`.** Only the seven new `.md` report files were added; **no `.py`, requirements, doc, demo, or asset file was modified**. (The seven report files are intentionally not part of the baseline.)

Git verification is unavailable because the directory is not a git repository.

---

## 11. Companion reports

| Report | Contents |
|---|---|
| `API_INVENTORY.md` | Every public class/function/method, HTTP endpoint, MCP method, CLI command, and tool |
| `DEPENDENCY_INVENTORY.md` | Third-party, system, optional, and inter-module dependencies |
| `MODULE_DEPENDENCY_GRAPH.md` | Mermaid and text import graph, layering analysis, cycles |
| `CURRENT_FEATURES.md` | Feature-by-feature status (IMPLEMENTED / PARTIAL / EXAMPLE_ONLY / NOT VERIFIED / NOT IMPLEMENTED) |
| `MIGRATION_PLAN.md` | Step-by-step, behavior-preserving migration plan |
| `ARCHITECTURE_DECISIONS.md` | Architecture decision records with rationale and alternatives |

**Phase 0 ends here. Phase 1 has not been started.**
