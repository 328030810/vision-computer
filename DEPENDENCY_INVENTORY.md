# Dependency Inventory — Vision Computer

**Audit date:** 2026-12-05
**Method:** static import extraction (`ast.Import` / `ast.ImportFrom`), requirements-file reading, and call-site tracing. No dependency was installed or executed.
**Baseline:** SHA-256 fingerprints in `PHASE_0_REPORT.md` §10.

---

## 1. Summary

| Category | Count | Notes |
|---|---:|---|
| Declared runtime packages (`requirements.txt`) | 7 | `anthropic`, `mss`, `pyautogui`, `pyperclip`, `Pillow`, `numpy`, `opencv-python` |
| Declared agent/server packages (`requirements-agent.txt`) | 6 | Same minus `anthropic`; example packages only in comments |
| Version specifiers | **0** | Every requirement is an unpinned bare name |
| Python version | 3.9+ claimed | README line 8; not tested in this audit |
| Optional Python packages | 6+ | `pyobjc-framework-Quartz`, `mcp`, `openai`, `google-genai`, `httpx2`, (NumPy/OpenCV are technically optional at runtime) |
| System binaries | 5 | `wmctrl`, `xdotool`, `osascript`, `xclip`/`xsel`, plus a display server |
| Test/lint/CI dependencies | **0** | No test framework, linter, formatter, or CI config |
| Local Python modules | 10 production + 4 examples | See §7 |
| Import cycles | 0 | Verified by adjacency analysis |

**Headline:** the dependency set is small and conventional, but it is **completely unpinned**, split inconsistently between two requirements files, and the "agent" requirements file is insufficient for two of the four local entry points because of hidden transitive imports.

---

## 2. Third-party Python packages

### 2.1 `requirements.txt` (full install)

```
anthropic
mss
pyautogui
pyperclip
Pillow
numpy
opencv-python
```

| Package | Version constraint | Imported by (file:line) | Purpose | Required? |
|---|---|---|---|---|
| `anthropic` | **none** | `vision_agent.py:37`; `rule_runner.py:35`; `examples/anthropic_agent.py:45` (lazy) | Anthropic Messages API client; computer-use tool protocol | Yes for `vision_agent.py` and `rule_runner.py` (even without assist); no for the server |
| `mss` | **none** | `computer_core.py:34` | Cross-platform screen capture | Yes for capture; imported at module load |
| `pyautogui` | **none** | `computer_core.py:35`; `macro_runner.py:31`; `rule_runner.py:36`; `vision_match.py:165` (lazy CLI) | Mouse/keyboard automation, fail-safe | Yes for every acting path |
| `pyperclip` | **none** | `computer_core.py:36` | Clipboard for non-ASCII typing | Yes, imported at module load |
| `Pillow` (`PIL`) | **none** | `computer_core.py:37`; `computer_tools.py:587,590` (lazy); `vision_match.py:24`; `macro_runner.py:32`; `vision_agent.py:97` (lazy PNG metadata) | Image resize/crop/encode, template I/O, anchor diffs | Yes |
| `numpy` | **none** | `vision_match.py:27` (optional) | Pure-NumPy FFT template matching fallback | Optional; matcher errors if neither NumPy nor OpenCV exists |
| `opencv-python` (`cv2`) | **none** | `vision_match.py:31` (optional) | Fast `matchTemplate` backend | Optional; preferred when present |

### 2.2 `requirements-agent.txt` (server-only install)

```
# 通用 agent 服务(computer_server.py)只需要这些;不需要 anthropic
mss
pyautogui
pyperclip
Pillow
numpy
opencv-python
# 窗口功能:Windows 不需要额外的包;macOS 需要 pyobjc-framework-Quartz;Linux 需要系统包 wmctrl
# 仅示例/自测用:
# mcp
# openai
# google-genai
# anthropic
```

| Package | Version | Notes |
|---|---|---|
| `mss`, `pyautogui`, `pyperclip`, `Pillow`, `numpy`, `opencv-python` | **none** | Identical to `requirements.txt` minus Anthropic |
| `pyobjc-framework-Quartz` | **none** | Only mentioned in a comment; required for macOS window enumeration (`computer_windows.py:167`) |
| `wmctrl` | **none** | System package, not pip; required for Linux X11 windows (`computer_windows.py:205-206`) |
| `mcp` | **none** | Example only (`examples/mcp_client.py:18-19`); commented out |
| `openai` | **none** | Example only; lazy import |
| `google-genai` | **none** | Example only; lazy import |
| `anthropic` | **none** | Example only; lazy import |

**Important gap:** `requirements-agent.txt` is documented as sufficient for `computer_server.py`, and that is true. It is **not** sufficient for `macro_runner.py` or `rule_runner.py`:
- `macro_runner.py:28` → `vision_agent.py:37` → `import anthropic` → `sys.exit` if missing.
- `rule_runner.py:35` → `import anthropic` directly.

Both exit at import time with a dependency message, even though neither needs the Anthropic API for pure local operation.

---

## 3. Conditional, optional, and example-only dependencies

| Dependency | Needed when | Import site | Behavior if missing |
|---|---|---|---|
| `numpy` | Template matching fallback | `vision_match.py:26-29` | `np = None`; matcher raises `MatchError` if no backend |
| `opencv-python` (`cv2`) | Fast template matching | `vision_match.py:30-33` | `cv2 = None`; falls back to NumPy |
| `pyobjc-framework-Quartz` (`Quartz`) | macOS window enumeration | `computer_windows.py:167` | `get_backend()` returns `(None, reason)`; window tools omitted; startup warning |
| `wmctrl` (system binary) | Linux X11 window enumeration/focus | `computer_windows.py:205-206` | `RuntimeError` caught by `get_backend()`; window tools omitted |
| `xdotool` (system binary) | Linux X11 active-window detection | `computer_windows.py:211-213` | Optional; foreground flag remains false |
| `osascript` (built-in macOS) | macOS window/app activation | `computer_windows.py:192` | `WindowError` at focus time |
| `xclip` / `xsel` | Linux clipboard (`pyperclip`) | External to code | Non-ASCII typing fails at runtime; README line 213 says install `xclip` |
| `mcp` | Official MCP client example | `examples/mcp_client.py:18-19` (top level) | `ImportError` (no guard) |
| `httpx2` | MCP streamable HTTP example | `examples/mcp_client.py:26` (lazy) | `ImportError`; note: the conventional package is `httpx`, so this import is suspect |
| `openai` | OpenAI example | `examples/openai_agent.py:50` (lazy) | `ImportError` in `__main__` |
| `google-genai` | Gemini example | `examples/gemini_agent.py:49-50` (lazy) | `ImportError` in `__main__` |
| `anthropic` | Anthropic HTTP example | `examples/anthropic_agent.py:45` (lazy) | `ImportError` in `__main__` |
| `ctypes`, `wintypes` | Windows window/DPI backend | `computer_core.py:24`; `computer_windows.py:55-56` | Stdlib; Windows-only code path |
| `tkinter` | pyautogui on some Linux setups | External | README line 213 tells users to install `python3-tk` |

---

## 4. System-level prerequisites

| Platform | Requirement | Source | Enforced by code? |
|---|---|---|---|
| All | A graphical desktop session with a display | `pyautogui` / `mss` | No; import/action failure |
| All | Python 3.9+ (claimed) | README line 8 | No runtime check |
| Windows | No extra package; admin process to control admin windows | `AGENT_TOOL.md:25`, README line 212 | No |
| Windows | DPI awareness | `computer_core.py:22-31` | Automatically attempted |
| macOS | Screen Recording permission | README line 211 | No; screenshots may be black |
| macOS | Accessibility permission | README line 211 | No; input may fail |
| macOS | `pyobjc-framework-Quartz` for window listing | `computer_windows.py:167` | Graceful fallback (no window tools) |
| Linux X11 | X11 session (not Wayland) | README line 213 | No explicit check |
| Linux X11 | `wmctrl` (windows), `xdotool` (active window), `xclip`/`xsel` (clipboard) | README line 213; backend code | `wmctrl` failure disables windows; clipboard failure at runtime |
| Android | None defined | — | No implementation |

---

## 5. Version and reproducibility findings

1. **No version pins anywhere.** Both requirements files are bare names. `anthropic` is especially sensitive because `vision_agent.py` depends on a computer-use tool type and response attributes (`toolset_name`, `stop_reason == "refusal"`) that may vary by SDK release.
2. **No lockfile or constraints file.** No `pip freeze`, `uv.lock`, `poetry.lock`, or `requirements.lock`.
3. **No hashes.** No supply-chain integrity pinning.
4. **No separation of runtime vs optional extras.** `requirements.txt` forces `anthropic` even for users who only want the MCP server; `requirements-agent.txt` omits dependencies needed by two local entry points.
5. **Examples' SDKs are not installable from either requirements file** (only comments). A user following the README must install `mcp`/`openai`/`google-genai` manually.
6. **Python 3.9 claim is untested.** The code uses PEP 604 union annotations (`str | None`) with `from __future__ import annotations`; this is expected to parse on 3.9 but was not verified. The audit environment is Python 3.12.10.
7. **No dependency vulnerability scanning, license inventory, or SBOM.** No `LICENSE` file was found.

---

## 6. Import-time behavior and failure modes

| Module | Imports at module load | Failure behavior |
|---|---|---|
| `computer_core.py` | `mss`, `pyautogui`, `pyperclip`, `PIL.Image`; Windows `ctypes` | `sys.exit("缺少依赖:...")` if any is missing (33-39) |
| `computer_tools.py` | `vision_match`, `computer_core`, `computer_windows`, `local_engine`; Pillow lazily inside `t_save_template` | Propagates `computer_core`'s exit; no own guard |
| `computer_server.py` | `computer_tools` only (stdlib otherwise) | Propagates `computer_tools` import failure |
| `computer_windows.py` | stdlib only at top level; `ctypes` inside `WinBackend`; `Quartz` inside `MacBackend` | Backend construction error caught by `get_backend()` (243-244) |
| `local_engine.py` | `vision_match`, `computer_core` | Propagates core exit |
| `vision_match.py` | `PIL.Image`; NumPy/OpenCV optional | `ImportError` if Pillow missing (unguarded); matcher error if no NumPy/OpenCV |
| `vision_agent.py` | `anthropic`; `computer_core`; `local_engine` | `sys.exit` if `anthropic` missing (37-40) |
| `macro_runner.py` | `vision_match`, `computer_core`, `local_engine`, `vision_agent`, `pyautogui`, Pillow | Exits if pyautogui/Pillow missing; **also exits if anthropic missing via `vision_agent`** |
| `rule_runner.py` | `vision_match`, `local_engine`, `vision_agent`, `anthropic`, `pyautogui` | Exits if anthropic or pyautogui missing, even without `--ask-claude` |
| `computer_client.py` | stdlib only | No third-party failure |
| `examples/*.py` | `computer_client`; `mcp` top-level in `mcp_client`; other SDKs lazy in `__main__` | `mcp_client` fails at import without `mcp`; others fail only when run |

**Consequence:** the server's transitive import graph is clean of AI SDKs, but the "local" CLIs are not. This is a structural issue, not just a packaging issue (see `PHASE_0_REPORT.md` F-5).

---

## 7. Inter-module dependency matrix

Legend: **T** = top-level import at module load; **D** = deferred import inside a function; **—** = no import.

| Importer ↓ / Imported → | core | tools | server | windows | engine | match | agent | macro | rule | client | examples |
|---|:--:|:--:|:--:|:--:|:--:|:--:|:--:|:--:|:--:|:--:|:--:|
| `computer_core` | — | — | — | — | — | — | — | — | — | — | — |
| `computer_tools` | **T** | — | — | **T** | **T** | **T** | — | — | — | — | — |
| `computer_server` | — | **T** | — | — | — | — | — | — | — | — | — |
| `computer_windows` | — | — | — | — | — | — | — | — | — | — | — |
| `local_engine` | **T** | — | — | — | — | **T** | — | — | — | — | — |
| `vision_match` | **D** | — | — | — | — | — | — | — | — | — | — |
| `vision_agent` | **T** | — | — | — | **T** | — | — | — | — | — | — |
| `macro_runner` | **T** | — | — | — | **T** | **T** | **T** | — | — | — | — |
| `rule_runner` | — | — | — | — | **T** | **T** | **T** | — | — | — | — |
| `computer_client` | — | — | — | — | — | — | — | — | — | — | — |
| `examples/*` | — | — | — | — | — | — | — | — | — | **T** | — |

### 7.1 Edge list with reasons

| Edge | Type | Imported names | Why | Risk |
|---|---|---|---|---|
| `computer_tools` → `computer_core` | T | `Executor`, `Screen`, `pyautogui` | Execute actions, capture, fail-safe exception | Tight coupling to concrete core |
| `computer_tools` → `computer_windows` | T | `WindowError`, `WindowManager`, `get_backend` | Window tools and window tracking | Tool layer depends on platform layer |
| `computer_tools` → `local_engine` | T | `RuleError`, `Rule`, `run_rule_loop` | Implement `run_rules` | Tool layer depends on engine |
| `computer_tools` → `vision_match` | T | module `vm` | Template matching for find/wait/click_image | Tool layer is also the locator caller |
| `computer_server` → `computer_tools` | T | module `ct` | Everything the server exposes | Server tied to concrete tools façade |
| `local_engine` → `computer_core` | T | `Executor`, `Screen` | Action-name validation and type hints; executor passed in | Engine tied to concrete action set |
| `local_engine` → `vision_match` | T | module `vm` | Rule template matching | Engine tied to one locator implementation |
| `vision_match` → `computer_core` | D | `Screen` (inside `cmd_pick`, `cmd_find`) | CLI needs capture | Acceptable: library path stays independent |
| `vision_agent` → `computer_core` | T | many re-exports (`Executor`, `Screen`, `pyautogui`, ...) | Agent loop uses core | Re-export hides the real dependency |
| `vision_agent` → `local_engine` | T | `describe` | Action logging | Minor |
| `macro_runner` → `computer_core` | T | `Executor`, `Screen` | Replay | Expected |
| `macro_runner` → `local_engine` | T | `describe`, `scale_input` | Logging/coordinate scaling | Expected |
| `macro_runner` → `vision_match` | T | module `vm` | Image steps and anchors | Expected |
| `macro_runner` → `vision_agent` | T | `anchor_box` | Anchor crop formula | **Hidden Anthropic dependency; avoidable** |
| `rule_runner` → `local_engine` | T | rule model/loop/fire | Rule mode | Expected |
| `rule_runner` → `vision_match` | T | `vm.MatchError`, `backend_name` | Error handling/status | Expected |
| `rule_runner` → `vision_agent` | T | `DEFAULT_MODEL`, `Executor`, `Recorder`, `Screen`, `agent_loop`, `describe` | Reuse agent loop and recorder for assist | **Anthropic coupling; some names are re-exports from core** |
| `examples/*` → `computer_client` | T | `ComputerClient` | HTTP integration | Clean |

### 7.2 Transitive dependency chains (critical paths)

```
computer_server.py
  → computer_tools.py
      → computer_core.py → mss, pyautogui, pyperclip, PIL
      → computer_windows.py → ctypes / Quartz / wmctrl / osascript
      → local_engine.py → vision_match.py → PIL, numpy/cv2
      → vision_match.py
```

```
vision_agent.py
  → anthropic
  → computer_core.py → mss, pyautogui, pyperclip, PIL
  → local_engine.py → vision_match.py
```

```
macro_runner.py
  → vision_agent.py → anthropic        <-- hidden hard dependency for local replay
  → computer_core.py
  → local_engine.py
  → vision_match.py
  → pyautogui, PIL
```

```
rule_runner.py
  → anthropic                          <-- direct hard dependency
  → vision_agent.py → anthropic
  → local_engine.py
  → vision_match.py
  → pyautogui
```

```
computer_client.py → stdlib only
examples/* → computer_client.py
```

**Key observation:** `computer_server.py` has **no path to `anthropic`** (good). `macro_runner.py` and `rule_runner.py` both do, despite being positioned as local/no-API tools (bad).

---

## 8. External services and binaries

| External dependency | Used by | Network? | Contract verified? |
|---|---|---|---|
| Anthropic Messages API / computer-use tool | `vision_agent.py`, `rule_runner.py` assist, `examples/anthropic_agent.py` | Yes (unless `ANTHROPIC_BASE_URL` points elsewhere) | **NOT VERIFIED** — no API calls made; tool type/attrs look future-specific |
| OpenAI Chat Completions API | `examples/openai_agent.py` | Yes | **NOT VERIFIED** — example docstring says untested against real API |
| Google Gemini `generateContent` API | `examples/gemini_agent.py` | Yes | **NOT VERIFIED** — example docstring says untested against real API |
| MCP Python SDK / streamable HTTP | `examples/mcp_client.py` | Yes for HTTP mode | **NOT VERIFIED** — `mcp.Client` and `httpx2` need SDK confirmation |
| `wmctrl` | Linux X11 windows | No | Not executed |
| `xdotool` | Linux X11 active window | No | Not executed |
| `osascript` | macOS focus | No | Not executed |
| `xclip` / `xsel` | Linux clipboard | No | Not executed |

No telemetry, analytics, update check, or other outbound network calls were found in the production modules. `computer_server.py` binds a local socket only.

---

## 9. Dependency-related risks and recommendations

| ID | Risk | Recommendation |
|---|---|---|
| D-1 | Unpinned `anthropic` may break the computer-use contract | Pin a tested range; add a fake-client contract test; isolate in an adapter |
| D-2 | Unpinned `mcp` example may not match the API used | Pin/verify `mcp`; fix `httpx2`→`httpx` if confirmed; mark EXAMPLE_ONLY |
| D-3 | `requirements-agent.txt` cannot run macro/rule CLIs | Move `anchor_box`/`Recorder` out of `vision_agent`; lazy-import Anthropic in `rule_runner`; add an integration check using only agent requirements |
| D-4 | Optional matcher deps fail at runtime, not install time | Declare `numpy`/`opencv-python` as a `vision` extra; fail with a clear message at startup |
| D-5 | macOS window support needs an undeclared package | Add an `macos` extra with `pyobjc-framework-Quartz`; document permissions |
| D-6 | Linux window support needs system packages | Document `wmctrl`/`xdotool`/`xclip`; feature-detect with clear messages |
| D-7 | No lockfile / hashes / SBOM | Add `pyproject.toml` + constraints + CI lock; generate SBOM |
| D-8 | No dev/test dependencies because there are no tests | Add `pytest` (or stdlib `unittest`) as a dev extra; add coverage tooling |
| D-9 | Python 3.9 claim unverified | Add a 3.9 CI job or raise the minimum documented version |
| D-10 | Import-time `sys.exit` makes libraries unimportable in constrained environments | Raise `ImportError`/custom error from library modules; keep `sys.exit` only in CLI `main` |

---

## 10. Proposed dependency targets for the migration

These are proposals, not current state. They preserve current behavior while making dependency boundaries explicit.

| Layer | Allowed dependencies |
|---|---|
| Domain/core (`ports`, `types`, `geometry`, `actions`) | Python stdlib only |
| Locator core | Domain + Pillow; NumPy/OpenCV behind a `TemplateMatcher` adapter |
| Desktop adapter (initial) | Domain + `mss`, `pyautogui`, `pyperclip`, Pillow |
| Platform window adapters | Domain + `ctypes` / `Quartz` / `wmctrl` / `osascript` |
| Rule engine | Domain + `Locator` + `Computer` ports |
| Tool service | Domain + ports; no platform libraries, no AI SDKs |
| Provider adapters | Tool contract + provider SDK (optional extras) |
| MCP/HTTP/CLI | Tool service + stdlib; MCP SDK optional behind an adapter |
| Agent adapters | Tool contract + provider SDK |
| Examples | `computer_client` + provider SDK |

**Non-negotiable:** the domain/core must remain importable with **zero third-party packages**, so unit tests and future platforms (Wayland, Android) can depend on it without dragging in `mss`/`pyautogui`/`anthropic`.
