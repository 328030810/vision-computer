# Current Features — Vision Computer

**Audit date:** 2026-12-05
**Method:** static code reading; no feature was executed.
**Baseline:** SHA-256 fingerprints in `PHASE_0_REPORT.md` §10.

---

## Status legend and global caveat

| Status | Meaning |
|---|---|
| **IMPLEMENTED** | A complete, reachable code path exists in a production module and was verified by reading the code. **Not executed.** |
| **PARTIAL** | Code exists but covers only some platforms/cases, has a known limitation, or has a gap that prevents full behavior. |
| **EXAMPLE_ONLY** | Demonstrated only in `examples/` or `demo/`; external API/SDK integration was not verified. |
| **NOT VERIFIED** | Claimed by documentation or dependent on an external contract that cannot be confirmed from the repository. |
| **NOT IMPLEMENTED** | No code exists. Used for target-architecture or target-platform requirements, instead of mislabeling a gap as "NOT VERIFIED". |

> **No runtime verification was performed.** "IMPLEMENTED" in this document means *code-verified by reading*, not "tested and working". There are no tests, fixtures, or CI in the repository. Documentation claims of sandbox/Chrome/MCP testing are marked **NOT VERIFIED** because no artifacts exist.

---

## A. Screen capture and coordinates

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| SCR-01 | Capture primary display with `mss` | IMPLEMENTED | `computer_core.py:133-137` | `sct.monitors[1]`; primary monitor only |
| SCR-02 | Convert raw BGRA to PIL RGB | IMPLEMENTED | `computer_core.py:137` | `Image.frombytes(..., "BGRX")` |
| SCR-03 | Resize screenshot to `max_edge`, preserve aspect | IMPLEMENTED | `computer_core.py:139-166` | LANCZOS; default 1280 |
| SCR-04 | JPEG encode + base64 + MIME | IMPLEMENTED | `computer_core.py:148-156` | Quality configurable; model-neutral |
| SCR-05 | Full-screen screenshot tool with metadata | IMPLEMENTED | `computer_tools.py:489-508` | Returns size, coordinate mode, cursor position |
| SCR-06 | Zoom into a region | IMPLEMENTED | `computer_core.py:183-196`; `computer_tools.py:521-524` | Preserves aspect; warns not to use zoom coordinates |
| SCR-07 | Region-limited capture (window view) | IMPLEMENTED | `computer_core.py:114-131` | Region in pyautogui coordinates; cropped from physical image |
| SCR-08 | Screenshot → logical screen coordinate mapping | IMPLEMENTED | `computer_core.py:198-207` | Handles region offset and clamping |
| SCR-09 | Logical → screenshot cursor mapping | IMPLEMENTED | `computer_core.py:209-215` | Used by screenshot/cursor tools |
| SCR-10 | Pixel coordinate mode | IMPLEMENTED | `computer_tools.py:317-331` | Default |
| SCR-11 | Normalized 0–1000 coordinate mode | IMPLEMENTED | `computer_tools.py:317-331` | Selected by `--coords norm1000` |
| SCR-12 | Screenshot numbering/save to disk | IMPLEMENTED | `computer_core.py:168-175` | `--save-shots` creates a timestamped dir |
| SCR-13 | DPI awareness on Windows | IMPLEMENTED | `computer_core.py:22-31` | `SetProcessDpiAwareness(2)`, fallback `SetProcessDPIAware` |
| SCR-14 | Retina physical/logical geometry | IMPLEMENTED | `computer_core.py:139-146` | Ratio derived from image size vs `pyautogui.size()` |
| SCR-15 | Multi-monitor capture/coordinates | NOT IMPLEMENTED | `computer_core.py:136` | Primary monitor only; README line 214 confirms |
| SCR-16 | Headless/fake screen backend | NOT IMPLEMENTED | `computer_core.py:33-39` | Importing requires `mss`/`pyautogui`; no injection point |
| SCR-17 | Screenshot permission preflight (macOS) | NOT IMPLEMENTED | — | Black screenshots possible; only documented |

---

## B. Input actions

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| INP-01 | Mouse move | IMPLEMENTED | `computer_core.py:267-271, 325-327` | Animated duration 0.12s |
| INP-02 | Left/right/middle click | IMPLEMENTED | `computer_core.py:303-314` | Optional held modifiers |
| INP-03 | Double-click / triple-click | IMPLEMENTED | `computer_core.py:312-316` | Tool `count` 2/3 |
| INP-04 | Left-button drag | IMPLEMENTED | `computer_core.py:318-323` | `dragTo`, 0.5s duration |
| INP-05 | Mouse button down/up | IMPLEMENTED | `computer_core.py:329-335` | Executor-level only; not exposed as tools |
| INP-06 | Scroll up/down/left/right | IMPLEMENTED | `computer_core.py:341-356` | macOS unit ×5; optional coordinate |
| INP-07 | ASCII typing | IMPLEMENTED | `computer_core.py:358-364` | `pyautogui.write` |
| INP-08 | Non-ASCII typing via clipboard | IMPLEMENTED | `computer_core.py:279-294` | Restores previous clipboard on the success path; **not exception-safe** |
| INP-09 | Key/combo press with repeat | IMPLEMENTED | `computer_core.py:366-375` | Repeat 1–100 |
| INP-10 | Hold key for duration | IMPLEMENTED | `computer_core.py:377-387` | 0–300s; Executor-level only |
| INP-11 | Wait action | IMPLEMENTED | `computer_core.py:389-391`; `computer_tools.py:563-567` | Tool wait is cancellable |
| INP-12 | Modifier keys during click/drag/scroll | IMPLEMENTED | `computer_core.py:251-265` | `_mods` + `_held` context manager |
| INP-13 | Key alias normalization | IMPLEMENTED | `computer_core.py:46-83` | X11/Emacs names → pyautogui names |
| INP-14 | Emergency stop via mouse corner | IMPLEMENTED | `pyautogui.FAILSAFE` set in `computer_tools.py:173`, `vision_agent.py:268`, `macro_runner.py:127`, `rule_runner.py:93` | Raises `FailSafeException`; tools also set persistent `halted` |
| INP-15 | Persistent halt + explicit resume | IMPLEMENTED | `computer_tools.py:219-221, 238-246, 192-194` | `/resume` or CLI/API; not exposed as a model tool |
| INP-16 | Dry-run (no real input) | IMPLEMENTED | `computer_core.py:241-242`; entry-point flags | Returns "OK (dry run)" |
| INP-17 | Per-action confirmation | IMPLEMENTED | `vision_agent.py:183-190` | `--confirm`; agent CLI only |
| INP-18 | Batch halt after first failure | IMPLEMENTED | `vision_agent.py:163-213` | Remaining tool_use blocks get an error result |
| INP-19 | Input for Android | NOT IMPLEMENTED | — | No ADB/accessibility code |

---

## C. Window management

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| WIN-01 | List windows on Windows | IMPLEMENTED | `computer_windows.py:114-138` | ctypes EnumWindows; visible/non-cloaked/non-tool |
| WIN-02 | Focus window on Windows | IMPLEMENTED | `computer_windows.py:146-156` | Restore + Alt-key trick + SetForegroundWindow |
| WIN-03 | Visible-border rectangle on Windows | IMPLEMENTED | `computer_windows.py:102-107` | `DwmGetWindowAttribute(DWMWA_EXTENDED_FRAME_BOUNDS)` |
| WIN-04 | Cloaked-window filtering on Windows | IMPLEMENTED | `computer_windows.py:109-112` | `DWMWA_CLOAKED` |
| WIN-05 | App/process name resolution on Windows | IMPLEMENTED | `computer_windows.py:86-100` | `QueryFullProcessImageNameW` |
| WIN-06 | List/focus windows on macOS | PARTIAL | `computer_windows.py:163-194` | Quartz list + `osascript`; docstring says untested; focuses app, not a specific window |
| WIN-07 | List/focus windows on Linux X11 | PARTIAL | `computer_windows.py:201-232` | `wmctrl` required; `xdotool` optional; docstring says untested |
| WIN-08 | Window lookup by id/title/app, ambiguity handling | IMPLEMENTED | `computer_windows.py:259-280` | Exact → substring; topmost within one app; error across apps |
| WIN-09 | Bring-to-front settling | IMPLEMENTED | `computer_windows.py:282-300` | Polls foreground/rect stability up to 1.5s |
| WIN-10 | Screenshot/focus/click a single window | IMPLEMENTED | `computer_tools.py:254-268, 489-508` | Sets screen region; coordinates relative to window |
| WIN-11 | Window tracking before actions | IMPLEMENTED | `computer_tools.py:275-309` | Refocus, follow movement, reject resize for strict tools, error if closed |
| WIN-12 | Window lock mode (`--window`) | IMPLEMENTED | `computer_tools.py:140-171, 489-492`; `computer_server.py:561-563` | Hides `list_windows`/`focus_window`; screenshot has no window param |
| WIN-13 | Read-only window selection | IMPLEMENTED | `computer_tools.py:254-261` | Does not focus/restore in read-only mode |
| WIN-14 | Off-screen window clipping | IMPLEMENTED | `computer_core.py:105-112`; `computer_tools.py:262-265` | Clips to primary display; errors if <16×16 |
| WIN-15 | Multi-monitor window support | PARTIAL | `computer_core.py:105-112` | Windows on other monitors are clipped or rejected |
| WIN-16 | Keyboard isolation in lock mode | NOT IMPLEMENTED | `AGENT_TOOL.md:106` | Documented limitation; shortcuts can affect other windows |
| WIN-17 | Wayland window backend | NOT IMPLEMENTED | — | No portal/compositor integration |
| WIN-18 | Android window backend | NOT IMPLEMENTED | — | No implementation |

---

## D. Locator and template matching

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| LOC-01 | OpenCV template matching | IMPLEMENTED | `vision_match.py:55-58, 111` | `TM_CCOEFF_NORMED` |
| LOC-02 | Pure-NumPy FFT fallback | IMPLEMENTED | `vision_match.py:60-80, 111` | Normalized cross-correlation |
| LOC-03 | Backend selection and env override | IMPLEMENTED | `vision_match.py:40-48` | `VISION_MATCH_BACKEND=numpy` |
| LOC-04 | Grayscale conversion | IMPLEMENTED | `vision_match.py:104-105` | Both haystack and template |
| LOC-05 | Resolution-aware template scaling | IMPLEMENTED | `vision_match.py:101-103`; `computer_tools.py:353-355`; `local_engine.py:47-53` | Based on screenshot-size ratio, not DPI/UI scale |
| LOC-06 | Region-limited search | IMPLEMENTED | `vision_match.py:90-100` | Crops and offsets results |
| LOC-07 | Flat-template rejection | IMPLEMENTED | `vision_match.py:109-110`; `computer_tools.py:587-589` | Standard deviation threshold |
| LOC-08 | Template persisted with screen-size metadata | IMPLEMENTED | `computer_tools.py:590-594`; `vision_match.py:116-133` | PNG `screen` text chunk |
| LOC-09 | Save template from last screenshot | IMPLEMENTED | `computer_tools.py:574-595` | Requires prior `screenshot`; min 8×8; overwrite flag |
| LOC-10 | List templates | IMPLEMENTED | `computer_tools.py:597-599` | `templates/*.png` |
| LOC-11 | Find image once | IMPLEMENTED | `computer_tools.py:601-613` | Returns found/score/x/y |
| LOC-12 | Wait for image appear/disappear | IMPLEMENTED | `computer_tools.py:615-637` | 0.1s poll; timeout; cancellation |
| LOC-13 | Click matched image | IMPLEMENTED | `computer_tools.py:639-649` | Timeout, button/count, offset, region |
| LOC-14 | Template name sanitization | IMPLEMENTED | `computer_tools.py:32, 341-344` | Rejects path traversal |
| LOC-15 | Locator interface/port | NOT IMPLEMENTED | — | Functions are called directly by tools/engine |
| LOC-16 | Multi-scale/rotation/OCR/ML matching | NOT IMPLEMENTED | — | Single-scale NCC only |
| LOC-17 | Template version/migration | NOT IMPLEMENTED | — | No schema version on template files |

---

## E. Rule engine

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| RUL-01 | Rule model: template, threshold, region, actions | IMPLEMENTED | `local_engine.py:56-87` | Action names validated against `Executor.NAMES` |
| RUL-02 | Per-rule cooldown | IMPLEMENTED | `local_engine.py:71, 157` | Default 1.0s |
| RUL-03 | Per-rule max firings | IMPLEMENTED | `local_engine.py:72, 157` | 0 = unlimited |
| RUL-04 | Stop-when template | IMPLEMENTED | `local_engine.py:95, 148-153` | Ends with status `"stopped"` |
| RUL-05 | Idle/waiting screens | IMPLEMENTED | `local_engine.py:97-99, 178-183` | Prevents false unknown-screen alerts |
| RUL-06 | Unknown-screen detection | IMPLEMENTED | `local_engine.py:178-194` | `unknown_after` seconds |
| RUL-07 | Handoff with screenshot on unknown/timeout | IMPLEMENTED | `computer_tools.py:700-705` | Tool returns image for the model |
| RUL-08 | Claude assist with max assists/steps | PARTIAL | `rule_runner.py:41-60, 131-141` | Implemented for Anthropic only; SDK contract unverified; costs money |
| RUL-09 | Rule action compilation (`click`, `key:`, `type:`) | IMPLEMENTED | `computer_tools.py:652-669` | Tool-level rules; file rules use action dicts |
| RUL-10 | Rule engine action execution | IMPLEMENTED | `local_engine.py:102-113` | `"at":"match"` clicks match point |
| RUL-11 | Cancellation | PARTIAL | `local_engine.py:137-139`; `computer_tools.py:196-198` | HTTP/stdio can cancel; `rule_runner` relies on Ctrl+C |
| RUL-12 | Rule engine independent of concrete Computer/Locator | NOT IMPLEMENTED | `local_engine.py:19-20, 80, 102-113` | Imports concrete `computer_core`/`vision_match` |
| RUL-13 | Rule file schema/version migration | NOT IMPLEMENTED | `demo/rules_demo.json` has `version` | Version is not validated or migrated |

---

## F. Macro recording and replay

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| MAC-01 | Record successful actions from the agent | IMPLEMENTED | `vision_agent.py:72-125, 197-198` | Skips screenshot/zoom/cursor_position |
| MAC-02 | Record anchor crops before clicks | IMPLEMENTED | `vision_agent.py:87-104` | Only when the pre-action frame is fresh |
| MAC-03 | Save macro JSON with screen size/task/timestamp | IMPLEMENTED | `vision_agent.py:106-124` | Version 1 |
| MAC-04 | Replay basic actions | IMPLEMENTED | `macro_runner.py:154-197` | Uses `Executor.run` |
| MAC-05 | `wait_for` / `wait_gone` / `click_image` steps | IMPLEMENTED | `macro_runner.py:46-82` | Template-relative, not fixed coordinates |
| MAC-06 | Anchor verification (`--verify`) | IMPLEMENTED | `macro_runner.py:85-94, 159-177` | Mean grayscale diff vs recorded crop |
| MAC-07 | Speed/fast/loop/start-at controls | IMPLEMENTED | `macro_runner.py:100-113, 150-196` | `--fast` removes move/type animation |
| MAC-08 | Dry-run replay | IMPLEMENTED | `macro_runner.py:110, 130, 182-194` | Prints steps only |
| MAC-09 | Local replay without Anthropic | NOT IMPLEMENTED | `macro_runner.py:28` → `vision_agent.py:37-40` | Import-time hard dependency |
| MAC-10 | Macro file validation | PARTIAL | `macro_runner.py:115-121, 154-155` | Missing keys become generic errors; no schema |
| MAC-11 | Macro version migration | NOT IMPLEMENTED | `vision_agent.py:113-119` | Writes `version: 1`; no reader logic |

---

## G. Anthropic agent integration

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| AGT-01 | Anthropic Messages agent loop | IMPLEMENTED | `vision_agent.py:216-237` | Code path complete; API contract not exercised |
| AGT-02 | Computer-use tool declaration `computer_toolset_20260801` | NOT VERIFIED | `vision_agent.py:54` | No beta header; no tests; SDK support unknown |
| AGT-03 | Tool-use response handling (`toolset_name`, `tool_use`) | NOT VERIFIED | `vision_agent.py:168-175, 227` | SDK-specific attributes |
| AGT-04 | Prompt caching breakpoints | NOT VERIFIED | `vision_agent.py:54, 150-160` | Uses `cache_control: ephemeral`; API behavior unverified |
| AGT-05 | Stop-reason handling (`max_tokens`, `refusal`) | NOT VERIFIED | `vision_agent.py:228-233` | `refusal` stop reason may be future-specific |
| AGT-06 | System prompt and safety instructions | IMPLEMENTED | `vision_agent.py:127-140` | Includes prompt-injection warning |
| AGT-07 | Model selection (`--model` / env) | IMPLEMENTED | `vision_agent.py:53, 250` | Default `claude-sonnet-5-5` |
| AGT-08 | Follow-up user turns | IMPLEMENTED | `vision_agent.py:240-244, 297-305` | Interactive only when stdin is a TTY |
| AGT-09 | Record mode integration | IMPLEMENTED | `vision_agent.py:278-282` | Incompatible with `--dry-run` |
| AGT-10 | Screenshot saving | IMPLEMENTED | `vision_agent.py:271-276`; `computer_core.py:168-175` | |
| AGT-11 | Provider/agent abstraction | NOT IMPLEMENTED | — | Anthropic is hardcoded in `vision_agent.py` |
| AGT-12 | OpenAI/Gemini agent loops in production | NOT IMPLEMENTED | `examples/*` only | Only examples exist |
| AGT-13 | Real API integration test | NOT IMPLEMENTED | — | No tests; example docstrings admit untested |

---

## H. MCP server

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| MCP-01 | MCP over stdio (newline JSON-RPC) | IMPLEMENTED | `computer_server.py:234-271` | Reader thread; cancellation; exits on EOF |
| MCP-02 | MCP over HTTP `POST /mcp` | IMPLEMENTED | `computer_server.py:469-476` | Same `McpCore` as stdio |
| MCP-03 | Modern stateless protocol `2026-07-28` | NOT VERIFIED | `computer_server.py:45, 165-205` | Hand-implemented; no fixtures/conformance evidence |
| MCP-04 | Legacy handshake `2024-11-05`–`2025-11-25` | NOT VERIFIED | `computer_server.py:46, 208-227` | Hand-implemented; no fixtures |
| MCP-05 | `server/discover` | NOT VERIFIED | `computer_server.py:196-199` | Code present; spec conformance unverified |
| MCP-06 | `tools/list` | IMPLEMENTED | `computer_server.py:200-202, 223-224` | Returns MCP schema |
| MCP-07 | `tools/call` | IMPLEMENTED | `computer_server.py:128-138, 203-204, 225-226` | Returns text/image/structured content |
| MCP-08 | Envelope/header consistency checks | IMPLEMENTED | `computer_server.py:177-194` | `_meta`, `mcp-protocol-version`, `mcp-method`, `mcp-name` |
| MCP-09 | Base64 header decoding | IMPLEMENTED | `computer_server.py:63-75` | Round-trip validated |
| MCP-10 | Cancellation notification | IMPLEMENTED | `computer_server.py:147-149, 256-258` | Calls `tools.cancel()` |
| MCP-11 | MCP SDK dependency in production | NOT IMPLEMENTED (by design) | — | Hand-rolled; satisfies "no MCP SDK in core" |
| MCP-12 | MCP protocol abstraction / transport seam | NOT IMPLEMENTED | `computer_server.py:108-138` | `McpCore` typed against concrete `ComputerTools` |
| MCP-13 | MCP conformance tests | NOT IMPLEMENTED | — | None in repository |
| MCP-14 | Official MCP client example | EXAMPLE_ONLY | `examples/mcp_client.py` | `mcp.Client`/`httpx2` need verification |

---

## I. HTTP REST and client

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| HTTP-01 | HTTP server (threaded) | IMPLEMENTED | `computer_server.py:531-536` | `ThreadingHTTPServer` |
| HTTP-02 | Bearer token / `X-API-Key` auth | IMPLEMENTED | `computer_server.py:342-350` | Constant-time compare |
| HTTP-03 | Host allow-list (DNS-rebinding defense) | IMPLEMENTED | `computer_server.py:334-341` | Includes loopback + bound host + extras |
| HTTP-04 | Origin allow-list | IMPLEMENTED | `computer_server.py:339-341` | Browsers rejected by default |
| HTTP-05 | `GET /health` (token-exempt) | IMPLEMENTED | `computer_server.py:433-438` | Still Host-checked |
| HTTP-06 | `GET /tools` with 5 formats | IMPLEMENTED | `computer_server.py:444-450` | `openai`, `openai-responses`, `anthropic`, `gemini`, `mcp` |
| HTTP-07 | OpenAI strict/prefixed tools | IMPLEMENTED | `computer_server.py:447`; `computer_tools.py:741-794` | Strict transform code-verified |
| HTTP-08 | `POST /call` | IMPLEMENTED | `computer_server.py:487-510` | Name/arguments/id/format |
| HTTP-09 | `POST /call/<tool>` | IMPLEMENTED | `computer_server.py:491-510` | Body is arguments |
| HTTP-10 | JSON-string arguments (OpenAI compatibility) | IMPLEMENTED | `computer_server.py:493-497` | Parses `arguments` string |
| HTTP-11 | Provider-formatted results (`?format=`) | IMPLEMENTED | `computer_server.py:278-292, 504-509` | Adds `formatted` |
| HTTP-12 | `GET /screenshot.jpg` | IMPLEMENTED | `computer_server.py:454-458` | Also `/screenshot` |
| HTTP-13 | `GET /openapi.json` (OpenAPI 3.1) | IMPLEMENTED | `computer_server.py:295-310, 451-453` | One path per tool |
| HTTP-14 | `POST /resume` | IMPLEMENTED | `computer_server.py:477-479` | Clears halt |
| HTTP-15 | `?images=0` metadata-only response | IMPLEMENTED | `computer_server.py:502-503` | Replaces base64 with byte counts |
| HTTP-16 | Request body limit and keep-alive drain | IMPLEMENTED | `computer_server.py:59, 365-424` | 1 MB; 413 + close |
| HTTP-17 | Remote bind guard + `--no-auth` loopback restriction | IMPLEMENTED | `computer_server.py:635-640` | Requires `--allow-remote` |
| HTTP-18 | Stdlib client (`ComputerClient`) | IMPLEMENTED | `computer_client.py:25-73` | No third-party imports |
| HTTP-19 | TLS/HTTPS | NOT IMPLEMENTED | — | Reverse proxy recommended |
| HTTP-20 | Per-client sessions/authorization | NOT IMPLEMENTED | — | One token, one global state |
| HTTP-21 | HTTP transport tests | NOT IMPLEMENTED | — | No tests |
| HTTP-22 | OpenAPI security accuracy with `--no-auth` | PARTIAL | `computer_server.py:306` | Always advertises bearer |

---

## J. Safety and security

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| SAF-01 | Read-only mode | IMPLEMENTED | `computer_tools.py:142, 181-190` | 8 base read-only tools + `list_windows` |
| SAF-02 | Tool allow-list | IMPLEMENTED | `computer_tools.py:153-155, 176-178, 181-190` | Unknown names rejected at startup |
| SAF-03 | Rate limiting | PARTIAL | `computer_tools.py:238-246` | Counts calls, not actions; `run_rules` up to 2,000 actions counts once |
| SAF-04 | Audit log (JSONL) | IMPLEMENTED | `computer_tools.py:226-234`; `computer_server.py:575-589` | Timestamp/tool/args/ok/ms/result prefix |
| SAF-05 | Typed-text redaction in audit log | IMPLEMENTED | `computer_tools.py:227-230` | Length only unless `--log-text` |
| SAF-06 | Emergency halt + resume | IMPLEMENTED | `computer_tools.py:157, 219-221, 238-246` | `resume` not model-exposed |
| SAF-07 | Template path sanitization | IMPLEMENTED | `computer_tools.py:32, 341-344` | Letters/digits/_/- only |
| SAF-08 | Constant-time token compare | IMPLEMENTED | `computer_server.py:349` | `hmac.compare_digest` |
| SAF-09 | DNS-rebinding / Origin defense | IMPLEMENTED | `computer_server.py:334-341` | Host + Origin allow-lists |
| SAF-10 | Prompt-injection warning and system policy | PARTIAL | `vision_agent.py:136-140`; `computer_server.py:89-101` | Instructions only; no technical isolation |
| SAF-11 | Sensitive-action human confirmation | PARTIAL | `vision_agent.py:183-190` | `--confirm` on the Claude CLI; server has no per-action confirmation |
| SAF-12 | Clipboard cleanup after paste | PARTIAL | `computer_core.py:279-294` | Restores on success; exceptions can leave typed text |
| SAF-13 | Token secrecy | PARTIAL | `computer_server.py:647-649` | Random per start; printed to stdout; env supported |
| SAF-14 | Audit log tamper resistance | NOT IMPLEMENTED | — | Plain append-only file; no signing/rotation |
| SAF-15 | Per-user/per-client authorization | NOT IMPLEMENTED | — | Single shared token |
| SAF-16 | Tool input length/range limits | IMPLEMENTED | `computer_tools.py:378-483` | Text 4,000; keys 60; repeat 50; wait 60s; timeout 600s |
| SAF-17 | Destructive action policy | NOT IMPLEMENTED | — | No deny-list/approval queue in server mode |
| SAF-18 | Secret scanning / dependency audit | NOT IMPLEMENTED | — | No CI/security tooling |

---

## K. Tool contract and provider formats

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| TOOL-01 | Neutral `ToolSpec`/`ToolResult` contract | IMPLEMENTED | `computer_tools.py:44-69` | Good foundation |
| TOOL-02 | 16 base tools | IMPLEMENTED | `computer_tools.py:410-484` | See `API_INVENTORY.md` §12 |
| TOOL-03 | 2 window tools when available | IMPLEMENTED | `computer_tools.py:391-398` | `list_windows`, `focus_window` |
| TOOL-04 | JSON-Schema subset validation | IMPLEMENTED | `computer_tools.py:75-132` | Type/enum/range/length/items/required/default |
| TOOL-05 | `anyOf` validation | NOT IMPLEMENTED | `computer_tools.py:91-132` | Schema keyword ignored; `then` validated downstream |
| TOOL-06 | MCP tool schema | IMPLEMENTED | `computer_tools.py:776-778` | `inputSchema` + annotations |
| TOOL-07 | OpenAI Chat Completions schema | IMPLEMENTED | `computer_tools.py:779-783` | Optional strict mode |
| TOOL-08 | OpenAI Responses schema | IMPLEMENTED | `computer_tools.py:784-787` | |
| TOOL-09 | Anthropic tool schema | IMPLEMENTED | `computer_tools.py:788-789` | `input_schema` |
| TOOL-10 | Gemini schema pruning | IMPLEMENTED | `computer_tools.py:714-738` | Unsupported keywords removed; anyOf → string array |
| TOOL-11 | OpenAI strict transform | IMPLEMENTED | `computer_tools.py:741-767` | All fields required, nullable optionals |
| TOOL-12 | Provider result conversion | IMPLEMENTED | `computer_tools.py:797-836` | Five formats |
| TOOL-13 | Tool name prefixing | IMPLEMENTED | `computer_tools.py:770-775`; HTTP `prefix=` | |
| TOOL-14 | Structured data forwarding | IMPLEMENTED | `computer_tools.py:49-56, 799-802` | `data`/`structuredContent` |
| TOOL-15 | Provider adapter abstraction | NOT IMPLEMENTED | — | All formats in `computer_tools.py` |
| TOOL-16 | Provider schema conformance tests | NOT IMPLEMENTED | — | No tests against real APIs |

---

## L. CLI, packaging, and quality infrastructure

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| CLI-01 | `computer_server.py` CLI modes | IMPLEMENTED | `computer_server.py:543-669` | `--stdio`, `--http`, `--list-tools`, `--call` |
| CLI-02 | `--stdio` flag branching | PARTIAL | `computer_server.py:546` | Flag is accepted but never read; default falls through to stdio |
| CLI-03 | Direct `--call` tool execution | IMPLEMENTED | `computer_server.py:613-625` | Saves first image with `--out` |
| CLI-04 | `--list-tools` provider output | IMPLEMENTED | `computer_server.py:606-611` | |
| CLI-05 | `vision_agent.py` CLI | IMPLEMENTED | `vision_agent.py:247-318` | Task, model, steps, confirm, record |
| CLI-06 | `macro_runner.py` CLI | IMPLEMENTED | `macro_runner.py:97-204` | Speed/loop/verify/dry-run |
| CLI-07 | `rule_runner.py` CLI | IMPLEMENTED | `rule_runner.py:63-168` | Poll/timeout/assist |
| CLI-08 | `vision_match.py pick/find` CLI | IMPLEMENTED | `vision_match.py:164-247` | Template capture/probing |
| CLI-09 | Packaging (`pyproject.toml`/`setup.py`) | NOT IMPLEMENTED | — | Scripts run from repo root; examples inject `sys.path` |
| CLI-10 | Version pinning/lockfile | NOT IMPLEMENTED | `requirements*.txt` | Bare names |
| CLI-11 | Automated tests | NOT IMPLEMENTED | — | Zero test files |
| CLI-12 | CI pipeline | NOT IMPLEMENTED | — | No workflow config |
| CLI-13 | Linter/formatter/type-check config | NOT IMPLEMENTED | — | No ruff/mypy/black config |
| CLI-14 | License file | NOT IMPLEMENTED | — | No `LICENSE` found |
| CLI-15 | Demo template assets | NOT IMPLEMENTED | `demo/` | `target.png`, `done.png`, `idle.png` absent |
| CLI-16 | `.gitignore` | NOT IMPLEMENTED | — | Not a git repo; templates/shots could be committed |
| CLI-17 | Structured logging (non-audit) | NOT IMPLEMENTED | — | `print`/stderr only |

---

## M. Platform support

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| PLT-01 | Windows desktop control | PARTIAL | `computer_core.py:22-31`; `computer_windows.py:51-156` | Most complete code; not executed on real hardware |
| PLT-02 | macOS desktop control | PARTIAL | `computer_core.py:19,43,45,288`; `computer_windows.py:163-194` | Best-effort code; permissions required; untested |
| PLT-03 | Linux X11 desktop control | PARTIAL | `computer_windows.py:201-232`; README line 213 | Requires `wmctrl`/`xdotool`; untested |
| PLT-04 | Linux Wayland | NOT IMPLEMENTED | — | No portal/libei/ydotool/grim code |
| PLT-05 | Android | NOT IMPLEMENTED | — | No ADB/accessibility/MediaProjection code |
| PLT-06 | Multi-monitor | NOT IMPLEMENTED | `computer_core.py:136` | Primary only |
| PLT-07 | Headless operation | NOT IMPLEMENTED | `computer_core.py:33-39` | Desktop imports at module load |
| PLT-08 | High-DPI/Retina | PARTIAL | `computer_core.py:22-31, 139-146` | Math present; real behavior untested |
| PLT-09 | Permission/backend preflight | NOT IMPLEMENTED | — | No startup check for macOS permissions or Wayland |

---

## N. Examples, docs, and demo

| ID | Feature | Status | Evidence | Notes |
|---|---|---|---|---|
| EX-01 | OpenAI Chat Completions example | EXAMPLE_ONLY | `examples/openai_agent.py` | Docstring says real API untested |
| EX-02 | Anthropic Messages example | EXAMPLE_ONLY | `examples/anthropic_agent.py` | Docstring says real API untested |
| EX-03 | Gemini function-calling example | EXAMPLE_ONLY | `examples/gemini_agent.py` | Docstring says real API untested |
| EX-04 | Official MCP SDK client example | EXAMPLE_ONLY | `examples/mcp_client.py` | `mcp.Client`, `httpx2` need SDK verification |
| EX-05 | Demo test page | IMPLEMENTED | `demo/test_page.html` | Pick mode, popup mode, hit/miss/reaction stats |
| EX-06 | Demo rule JSON | EXAMPLE_ONLY | `demo/rules_demo.json` | References missing PNGs |
| EX-07 | Demo macro JSON | EXAMPLE_ONLY | `demo/macro_demo.json` | References missing PNGs |
| EX-08 | README | IMPLEMENTED (documentation) | `README.md` | Claims include unverified runtime tests |
| EX-09 | AGENT_TOOL guide | IMPLEMENTED (documentation) | `AGENT_TOOL.md` | Claims include unverified protocol/window tests |
| EX-10 | Documented runtime test results | NOT VERIFIED | `AGENT_TOOL.md:124-138`; `README.md:190-194` | No test artifacts/logs in repo |
| EX-11 | API reference generated from code | NOT IMPLEMENTED | — | This audit's `API_INVENTORY.md` is the first inventory |

---

## At-a-glance summary

Counts are by row in the tables above.

| Status | Count |
|---|---:|
| IMPLEMENTED | 138 |
| PARTIAL | 17 |
| EXAMPLE_ONLY | 7 |
| NOT VERIFIED | 8 |
| NOT IMPLEMENTED | 45 |
| **Total** | **215** |

> The counts are a navigation aid, not a quality score. Many IMPLEMENTED items are runtime-unverified; see the global caveat. "NOT IMPLEMENTED" includes both target-architecture gaps (ports, tests, packaging) and target-platform gaps (Wayland, Android, multi-monitor).

---

## Stubs, dead code, and misleading surfaces

No `TODO`, `FIXME`, `NotImplementedError`, or placeholder stub functions were found. The following are small inconsistencies worth recording rather than "features":

| Item | Evidence | Impact |
|---|---|---|
| `DEFAULT_LEGACY` constant is defined but unused | `computer_server.py:47` | Dead code; legacy default behavior is implicit |
| `--stdio` flag is accepted but never read | `computer_server.py:546`; `main` never checks `args.stdio` | Harmless today (stdio is the fall-through), but confusing |
| `lines` log buffer in `t_run_rules` is collected but not returned | `computer_tools.py:688-699` | Rule-loop log lines are discarded |
| `save_first_image` is not used by any bundled example | `computer_client.py:68-73` | Utility only; untested |
| `_frame_size` may capture a frame the model never saw | `computer_tools.py:312-315` | Clicking without a prior screenshot is possible; tool docs warn against it |
| `Screen.capture()` returns an Anthropic-shaped block | `computer_core.py:177-178` | Core leaks one provider's shape, despite otherwise model-neutral encoding |
| `computer_windows.py` contains three platforms | `computer_windows.py:51,163,201` | Misleading module name; migration should split it |
| `--strict` only affects `--list-tools` | `computer_server.py:553, 608` | Not applied to `/call`; fine but undocumented |

---

## Features the target architecture requires but the code lacks

| Requirement | Current state | Status |
|---|---|---|
| `Computer` port/interface | No abstraction; direct `mss`/`pyautogui`/`pyperclip` | NOT IMPLEMENTED |
| `Locator` port/interface | Direct `vision_match` calls | NOT IMPLEMENTED |
| Platform adapter registry / composition root | Ad-hoc construction in each entry point | NOT IMPLEMENTED |
| Core free of platform libraries | `computer_core` imports desktop libs | NOT IMPLEMENTED |
| Agent/provider abstraction | Anthropic hardcoded | NOT IMPLEMENTED |
| Provider adapters at the edge | Formats inside `computer_tools` | NOT IMPLEMENTED |
| MCP transport abstraction | `McpCore` coupled to `ComputerTools` | NOT IMPLEMENTED |
| Wayland adapter | None | NOT IMPLEMENTED |
| Android adapter | None | NOT IMPLEMENTED |
| Multi-monitor model | Primary only | NOT IMPLEMENTED |
| Testable fake backends | None | NOT IMPLEMENTED |
| Automated regression suite | None | NOT IMPLEMENTED |

---

## Features that are implemented and should be preserved

These are the behaviors the migration must not break:

1. The 18 tool names, schemas, and result shapes (`ToolResult.to_dict`).
2. The five provider output formats and `?format=` behavior.
3. Pixel and `norm1000` coordinate semantics.
4. Screenshot/zoom/coordinate mapping, including region/window offsets.
5. All 17 Executor action semantics and key aliases.
6. Window selection/tracking/lock behavior.
7. Template save/list/find/wait/click and resolution scaling.
8. Rule JSON and macro JSON formats, including `at: "match"`, cooldown/max_times/idle/stop/unknown.
9. Emergency stop, resume, read-only, allow-list, rate limit, and audit behavior.
10. CLI flags and defaults for all five entry points.
11. MCP modern/legacy method surface and HTTP routes.
12. The stdlib-only `ComputerClient` contract.
