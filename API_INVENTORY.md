# API Inventory — Vision Computer

**Audit date:** 2026-12-05
**Scope:** every public class, function, method, HTTP endpoint, MCP method, CLI command, and agent tool in the repository.
**Verification:** signatures and line numbers were extracted from the source with Python's `ast` module and cross-checked by reading. No code was executed.
**Definition of public:** module-level names without a leading underscore, class names, and class methods without a leading underscore. Private helpers are listed only where they explain a public behavior.

> Line numbers refer to the audited revision (SHA-256 baseline in `PHASE_0_REPORT.md` §10). They are stable as long as no source file is edited.

---

## 1. `computer_core.py` — capture, coordinates, and input execution

**Purpose:** platform-facing core primitives. Captures the primary display with `mss`, resizes with Pillow, maps screenshot coordinates to real screen coordinates, and executes 17 actions with `pyautogui`/`pyperclip`.

**Public constants**

| Name | Line | Value / meaning |
|---|---|---|
| `IS_MAC` | 19 | `sys.platform == "darwin"` |
| `IS_WIN` | 20 | `sys.platform.startswith("win")` |
| `READ_ONLY` | 42 | `{"screenshot", "zoom", "wait", "mouse_move", "cursor_position"}` — actions that do not change screen state |
| `SCROLL_UNIT` | 43 | `5` on macOS, `1` elsewhere |
| `SUPER` | 45 | `"command"` on macOS, `"win"` elsewhere |
| `KEY_ALIASES` | 46-58 | mapping from X11/Emacs-style key names to pyautogui names |

### 1.1 Functions

| Signature | Line | Purpose |
|---|---:|---|
| `normalize_combo(text: str) -> list[str]` | 61 | Parse `"ctrl+s"`, `"Return"`, `"alt+Tab"`, `"+"`, `"ctrl++"` into pyautogui key names; raises `ValueError` for unknown keys or an empty combo. |

### 1.2 `class Screen`

**Purpose:** screenshot capture, resizing, region selection, zoom, base64 encoding, and bidirectional coordinate mapping.

| Method | Signature | Line | Purpose |
|---|---|---:|---|
| `__init__` | `(max_edge: int = 1280, jpeg_quality: int = 85, save_dir: Path \| None = None)` | 93 | Configure max long edge, JPEG quality, optional screenshot dump directory; initializes geometry, last image, freshness, region. |
| `clip` | `(rect) -> tuple[int,int,int,int]` (staticmethod) | 105 | Clamp a `(x0,y0,x1,y1)` rectangle to the primary display; raises if smaller than 16×16 after clipping. |
| `set_region` | `(rect) -> None` | 114 | Set a capture/coordinate region (pyautogui coordinates); invalidates geometry. |
| `clear_region` | `() -> None` | 119 | Return to full-screen capture. |
| `encode_b64` | `(img: Image.Image) -> tuple[str, str]` | 148 | Encode a PIL image as JPEG base64 and return `(data, mime)`. Model-neutral. |
| `grab_resized` | `() -> Image.Image` | 158 | Capture the current view, compute geometry, resize to ≤ `max_edge`, store as `last_img`; updates `geo`. |
| `capture_image` | `() -> Image.Image` | 168 | `grab_resized` + mark screen fresh + optionally save `shot_NNN.png`. |
| `capture` | `() -> dict` | 177 | Capture and return an Anthropic-style image block (`{"type":"image","source":{...}}`). |
| `zoom` | `(region) -> dict` | 180 | Capture and return an Anthropic-style image block of an enlarged region. |
| `zoom_image` | `(region) -> Image.Image` | 183 | Crop a region in screenshot coordinates, scale up to fit the normal screenshot size, preserve aspect ratio. |
| `to_logical` | `(coord) -> tuple[int,int]` | 198 | Map screenshot pixel coordinates to real screen coordinates, including region offset and clamping. |
| `cursor_in_shot_space` | `() -> tuple[int,int]` | 209 | Return the current mouse position in screenshot coordinates. |

**Private but behaviorally important:** `_view` (123) captures and crops the region; `_grab` (134) uses `mss.monitors[1]` (primary monitor only); `_geometry` (139) computes physical/logical/screenshot sizes; `_encode` (154) wraps an image for Anthropic.

### 1.3 `class Executor`

**Purpose:** execute the 17 computer-use actions against the real desktop. Validates action names, handles dry-run, key modifiers, clipboard paste, and post-action delay.

| Member | Signature | Line | Purpose |
|---|---|---:|---|
| `NAMES` | class attribute | 223 | Set of 17 supported action names: `screenshot`, `zoom`, `left_click`, `right_click`, `middle_click`, `double_click`, `triple_click`, `left_click_drag`, `mouse_move`, `left_mouse_down`, `left_mouse_up`, `cursor_position`, `scroll`, `type`, `key`, `hold_key`, `wait`. |
| `__init__` | `(screen: Screen, delay: float = 0.5, dry_run: bool = False)` | 229 | Store screen, delay, dry-run; initialize recorder and timing knobs (`move_duration`, `drag_duration`, `type_interval`). |
| `run` | `(name: str, inp: dict)` | 238 | Dispatch to `do_<name>`; reject unknown actions; dry-run short-circuit; mark screen stale; sleep after non-read-only actions. |
| `do_screenshot` | `(inp)` | 297 | Return `[screen.capture()]` (Anthropic image block). |
| `do_zoom` | `(inp)` | 300 | Return `[screen.zoom(inp["region"])]`. |
| `do_left_click` | `(inp)` | 303 | Move to `coordinate` and left-click once, holding optional modifiers. |
| `do_right_click` | `(inp)` | 306 | Move and right-click once. |
| `do_middle_click` | `(inp)` | 309 | Move and middle-click once. |
| `do_double_click` | `(inp)` | 312 | Move and double left-click. |
| `do_triple_click` | `(inp)` | 315 | Move and triple left-click. |
| `do_left_click_drag` | `(inp)` | 318 | Move to `start_coordinate`, drag to `coordinate` with the left button, holding optional modifiers. |
| `do_mouse_move` | `(inp)` | 325 | Move the pointer to `coordinate`. |
| `do_left_mouse_down` | `(inp)` | 329 | Press and hold the left button. |
| `do_left_mouse_up` | `(inp)` | 333 | Release the left button. |
| `do_cursor_position` | `(inp)` | 337 | Return `"X=..., Y=..."` in screenshot coordinates. |
| `do_scroll` | `(inp)` | 341 | Scroll up/down/left/right at an optional coordinate; amount multiplied by `SCROLL_UNIT`. |
| `do_type` | `(inp)` | 358 | Type ASCII text via pyautogui; non-ASCII text via clipboard paste. |
| `do_key` | `(inp)` | 366 | Press a key/combo, optionally repeated 1–100 times. |
| `do_hold_key` | `(inp)` | 377 | Hold keys for 0–300 seconds, then release. |
| `do_wait` | `(inp)` | 389 | Sleep 0–300 seconds. |

**Private helpers:** `_mods` (252), `_held` (258, context manager), `_move` (267), `_click` (273), `_paste` (280, clipboard-based non-ASCII typing).

---

## 2. `computer_tools.py` — model-neutral tool layer

**Purpose:** define the tool catalog and JSON Schemas, validate arguments, enforce safety policy, manage templates, wrap local image matching and the rule engine, and convert tool definitions/results to provider formats.

**Module constants**

| Name | Line | Meaning |
|---|---|---|
| `NAME_RE` | 32 | `^[A-Za-z0-9_\-]{1,64}$` — template-name allow-list |
| `NO_TRACK` | 34 | Tools that do not require target-window tracking |
| `STRICT_COORD` | 35 | Tools that reject stale coordinates after a window resize |
| `CLICK_NAMES` | 36 | Map rule-action aliases to Executor action names |
| `GEMINI_KEYS` | 714 | JSON-Schema keywords accepted by Gemini |

### 2.1 Data types and validation

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `class ToolResult` | dataclass: `text`, `images`, `is_error`, `data` | 45 | Uniform tool result: text, `(base64, mime)` images, error flag, optional structured data. |
| `ToolResult.to_dict` | `() -> dict` | 51 | Serialize to `{"ok","text","images":[{"mime","data"}],"data"}`. |
| `class ToolError(Exception)` | — | 59 | Recoverable, model-correctable error (bad args, unmet precondition). |
| `class ToolSpec` | dataclass: `name`, `description`, `parameters`, `read_only` | 64 | One tool definition: name, description, JSON Schema, read-only flag. |
| `validate(schema: dict, value, path: str = "arguments")` | function | 91 | Validate/fill defaults for the supported JSON-Schema subset: `type`, `enum`, `minimum`, `maximum`, `maxLength`, `minItems`, `maxItems`, `items`, `object.properties`, `required`, `default`, `additionalProperties`. Raises `ToolError`. Does **not** evaluate `anyOf` (returns value unchanged). |

### 2.2 `class ComputerTools`

**Purpose:** the single façade the server and CLI use. Holds the screen/executor, fast executor, template directory, safety state, optional window manager, and tool specs.

| Method | Signature | Line | Purpose |
|---|---|---:|---|
| `__init__` | `(screen: Screen \| None = None, *, coord_mode: str = "pixel", template_dir: str \| Path = "templates", max_edge: int = 1280, read_only: bool = False, allowed: set[str] \| None = None, delay: float = 0.4, dry_run: bool = False, max_actions_per_min: int = 300, audit=None, log_text: bool = False, window_manager="auto", lock_window: str \| None = None)` | 140 | Build executors, template dir, safety state, window backend (`get_backend()` when `"auto"`), tool specs; validate allow-list; set global pyautogui fail-safe/pause. |
| `specs` | `() -> list[ToolSpec]` | 181 | Return tools allowed by read-only mode and allow-list, in fixed order. |
| `resume` | `() -> None` | 192 | Clear the emergency-stop flag. Human-only; not exposed as an agent tool. |
| `cancel` | `() -> None` | 196 | Set the process-wide cancellation event used by `wait`, `wait_for_image`, and `run_rules`. |
| `call` | `(name: str, arguments: dict \| None = None) -> ToolResult` | 200 | Execute a tool; serializes on an `RLock`; validates args; enforces halt and rate limit; tracks windows; converts all exceptions to `ToolResult(is_error=True)`; writes audit record. Never raises. |

**Private orchestration:** `_guard` (238, halt + 60-second sliding-window rate limit), `_need_wm` (249), `_select_window` (254), `_clear_window` (270), `_track` (275, re-check target window, re-focus, follow moves, reject resize for strict tools), `_frame_size` (312), `_px` (317, model coordinates → screenshot pixels; supports `norm1000`), `_out` (326, inverse), `_region_px` (333), `_tpath` (341), `_load_tpl` (346), `_scale_for` (353), `_act` (358), `_shot_result` (361), `_coord_desc` (369).

#### Tool handlers (`t_*`, invoked by `call`)

| Handler | Signature | Line | Tool name | Read-only |
|---|---|---|---:|---|
| `t_screenshot` | `(window=None)` | 489 | `screenshot` | Yes |
| `t_list_windows` | `()` | 510 | `list_windows` | Yes |
| `t_focus_window` | `(window)` | 516 | `focus_window` | No |
| `t_zoom` | `(x0, y0, x1, y1)` | 521 | `zoom` | Yes |
| `t_click` | `(x, y, button="left", count=1, hold_keys="")` | 526 | `click` | No |
| `t_drag` | `(x1, y1, x2, y2, hold_keys="")` | 537 | `drag` | No |
| `t_move` | `(x, y)` | 544 | `move` | No |
| `t_scroll` | `(direction, amount=3, x=None, y=None)` | 548 | `scroll` | No |
| `t_type_text` | `(text)` | 555 | `type_text` | No |
| `t_press_key` | `(keys, repeat=1)` | 559 | `press_key` | No |
| `t_wait` | `(seconds=1)` | 563 | `wait` | Yes |
| `t_cursor_position` | `()` | 569 | `cursor_position` | Yes |
| `t_save_template` | `(name, x0, y0, x1, y1, overwrite=False)` | 574 | `save_template` | Yes |
| `t_list_templates` | `()` | 597 | `list_templates` | Yes |
| `t_find_image` | `(template, threshold=0.85, **region)` | 607 | `find_image` | Yes |
| `t_wait_for_image` | `(template, timeout=10, gone=False, threshold=0.85, **region)` | 629 | `wait_for_image` | Yes |
| `t_click_image` | `(template, timeout=10, button="left", count=1, offset_x=0, offset_y=0, threshold=0.85, **region)` | 639 | `click_image` | No |
| `t_run_rules` | `(rules, stop_when=None, idle=None, timeout=60, unknown_after=None)` | 671 | `run_rules` | No |

**Rule compilation helper:** `_compile_then(then, offset) -> list[dict]` (staticmethod, 653) converts `"click"`, `"double_click"`, `"key:esc"`, `"type:hello"`, or a list thereof into Executor action dicts.

### 2.3 Provider serialization

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `to_provider_tools(specs: list[ToolSpec], fmt: str, *, strict: bool = False, prefix: str = "") -> list \| dict` | function | 770 | Convert specs to `mcp`, `openai`, `openai-responses`, `anthropic`, or `gemini` tool definitions. Gemini returns `{"function_declarations": [...]}`. |
| `result_to_mcp(res: ToolResult) -> dict` | function | 797 | MCP `content` + `isError` + optional `structuredContent`. |
| `result_to_anthropic(res: ToolResult, tool_use_id: str) -> dict` | function | 805 | Anthropic `tool_result` block with text/image content and `is_error`. |
| `result_to_openai_messages(res: ToolResult, tool_call_id: str) -> list[dict]` | function | 814 | OpenAI Chat Completions `tool` message plus a follow-up `user` message carrying images. |
| `result_to_openai_responses_items(res: ToolResult, call_id: str) -> list[dict]` | function | 823 | OpenAI Responses `function_call_output` plus a follow-up user item with `input_image`. |
| `result_to_gemini_parts(res: ToolResult, name: str) -> list[dict]` | function | 832 | Gemini `functionResponse` plus `inlineData` image parts. |

**Private:** `_gemini_schema` (717) prunes unsupported keywords and collapses `anyOf` to an array of strings; `_strict_schema` (741) makes all fields required and nullable for OpenAI strict mode.

---

## 3. `computer_server.py` — MCP, HTTP, REST, CLI

**Purpose:** expose `ComputerTools` through MCP (modern stateless protocol and legacy handshake), HTTP REST/OpenAPI, and a direct CLI.

**Public constants:** `SERVER_NAME` (43), `SERVER_VERSION` (44), `MODERN_VERSIONS` (45), `LEGACY_VERSIONS` (46), `DEFAULT_LEGACY` (47, defined but unused), MCP envelope keys (49-51), JSON-RPC error codes (54), `MAX_BODY` (59).

### 3.1 Protocol and helpers

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `_decode_header_value(v)` | function (private) | 63 | Decode MCP `=?base64?...?=` header encoding with round-trip validation. |
| `err(id_, code: int, message: str, data=None) -> dict` | function | 78 | Build a JSON-RPC error object. |
| `ok(id_, result: dict) -> dict` | function | 85 | Build a JSON-RPC success object. |
| `build_instructions(tools: ct.ComputerTools) -> str` | function | 89 | Generate MCP server instructions based on coordinate mode, read-only, window availability/lock. |
| `class McpCore` | `__init__(tools, *, is_http)` | 108 | Transport-agnostic MCP dispatcher. |
| `McpCore.handle(msg, headers: dict \| None = None)` | method | 141 | Validate JSON-RPC, route `initialize`, `server/discover`, `tools/list`, `tools/call`, `ping`; enforce modern envelope/header rules; handle cancellation notifications. Returns `(HTTP status, response \| None)`. |
| `McpCore._initialize` | private | 208 | Legacy handshake; rejects modern versions; records `legacy_session`. |
| `McpCore._legacy` | private | 220 | Legacy `ping`, `tools/list`, `tools/call`. |
| `McpCore._tool_list` | private | 125 | MCP-format tool list. |
| `McpCore._call_tool` | private | 128 | Validate tool name/arguments, call `ComputerTools.call`, wrap MCP result (adds `resultType`/`_meta` for modern). |

### 3.2 Transports and app

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `serve_stdio(tools: ct.ComputerTools) -> None` | function | 234 | Newline-delimited JSON-RPC over stdin/stdout; reader thread; immediate cancellation handling; exits when stdin closes. |
| `render_result(res, fmt, call_id, name)` | function | 278 | Convert a `ToolResult` to `plain`/`openai`/`openai-responses`/`anthropic`/`gemini`/`mcp` for the REST `?format=` parameter. |
| `openapi_doc(tools, base_url: str) -> dict` | function | 295 | Generate OpenAPI 3.1 with one `POST /call/<tool>` path per enabled tool. |
| `class App` | `__init__(tools, *, token, allowed_hosts=(), allowed_origins=(), bound_host="127.0.0.1")` | 313 | HTTP configuration and request validation. |
| `App.check_request(headers: dict, path: str)` | method | 334 | Enforce Host allow-list (DNS-rebinding defense), Origin allow-list, and bearer token / `X-API-Key` via constant-time compare; `/health` is token-exempt. Returns `None` or `(status, message)`. |
| `make_handler(app: App)` | function | 354 | Build the `BaseHTTPRequestHandler` subclass implementing all routes, body limits, keep-alive handling, and response helpers. |
| `is_loopback(host: str) -> bool` | function | 522 | Recognize `localhost`, IPv4 loopback, IPv6 loopback. |
| `make_http_server(tools, host, port, *, token, allowed_hosts=(), allowed_origins=())` | function | 531 | Construct `ThreadingHTTPServer` with the handler; attach `app`. |
| `build_parser() -> argparse.ArgumentParser` | function | 543 | Define the CLI. |
| `build_tools(args) -> ct.ComputerTools` | function | 575 | Construct tools from CLI args; open the audit log if requested. |
| `main(argv=None) -> None` | function | 592 | Parse args; run `--list-tools`, `--call`, HTTP server, or stdio server. |

### 3.3 HTTP endpoints

All endpoints except `GET /health` require the bearer token when a token is configured (`--no-auth` disables). All endpoints are Host-checked; browser requests with an `Origin` are rejected unless allow-listed.

| Method | Path | Query / body | Response | Implementation |
|---|---|---|---|---|
| GET | `/health` | — | `{"ok":true,"server","version","halted","read_only","coords","tools"}` | `do_GET`, 433-438 |
| GET | `/tools` | `format=openai\|openai-responses\|anthropic\|gemini\|mcp` (default `openai`), `strict=1`, `prefix=` | Provider tool-definition array (or Gemini object) | 444-450 |
| GET | `/openapi.json` | `server=` (base URL override) | OpenAPI 3.1 document | 451-453 |
| GET | `/screenshot.jpg` (alias `/screenshot`) | — | JPEG bytes of the current screenshot | 454-458 |
| GET | `/mcp` | — | `405` with `Allow: POST` (no SSE stream) | 442-443 |
| POST | `/mcp` | JSON-RPC body; MCP headers (`mcp-protocol-version`, `mcp-method`, `mcp-name`) | JSON-RPC response or `202` for notifications | 469-476 |
| POST | `/resume` | `{}` | `{"ok":true,"text":"已解除紧急停止状态"}` | 477-479 |
| POST | `/call` | `{"name","arguments","id"/"call_id","format"}` | `{"ok","text","images","data","formatted"?}` | 480-510 |
| POST | `/call/<tool>` | Body is the arguments object; `?format=`, `?call_id=`, `?images=0` | Same as `/call` | 480-510 |
| PUT/PATCH/DELETE | any | — | `405` (after auth) | 513-517 |
| any | unknown | — | `404` JSON | 459, 511 |

**Body limit:** `MAX_BODY = 1,000,000` bytes; oversized requests get `413` and the connection is closed (`do_POST`, 418-422).

### 3.4 MCP methods

| Method | Protocol mode | Params | Result |
|---|---|---|---|
| `initialize` | Legacy | `protocolVersion` | `protocolVersion`, `capabilities.tools`, `serverInfo`, `instructions`; rejects modern version |
| `notifications/initialized` | Legacy | — | Notification: `202`, no body |
| `ping` | Legacy | — | `{}` |
| `tools/list` | Legacy | — | `{"tools":[...]}` |
| `tools/call` | Legacy | `name`, `arguments` | MCP content result |
| `server/discover` | Modern | `_meta` envelope | `supportedVersions`, `capabilities.tools`, `instructions`, `ttlMs`, `cacheScope` |
| `tools/list` | Modern | `_meta` envelope | `resultType`, `tools`, `ttlMs`, `cacheScope`, `_meta` |
| `tools/call` | Modern | `_meta` envelope, `name`, `arguments` | `resultType:"complete"`, content, `isError`/`structuredContent`, `_meta` |
| `notifications/cancelled` | Both | — | Calls `tools.cancel()`; no response |

**Modern transport checks (`McpCore.handle`, 177-194):** `_meta` must contain `io.modelcontextprotocol/protocolVersion` and `io.modelcontextprotocol/clientCapabilities`; HTTP headers `mcp-protocol-version`, `mcp-method`, and (for `tools/call`) `mcp-name` must match the body; version must be in `MODERN_VERSIONS`.

### 3.5 CLI — `computer_server.py`

```
python computer_server.py [--stdio]
python computer_server.py --http [HOST:]PORT [options]
python computer_server.py --list-tools [FORMAT] [--strict]
python computer_server.py --call TOOL [--args JSON] [--out FILE]
```

| Option | Type / default | Purpose |
|---|---|---|
| `--stdio` | flag (default mode) | MCP over stdio; accepted but not explicitly branched (fall-through). |
| `--http` | `[HOST:]PORT` | Start HTTP server (MCP + REST). |
| `--list-tools` | optional `FORMAT` (`openai` default) | Print tool definitions and exit. |
| `--call` | `TOOL` | Execute one tool and exit. |
| `--args` | JSON, `{}` | Arguments for `--call`. |
| `--out` | path | Save the first image returned by `--call`. |
| `--strict` | flag | OpenAI strict schemas for `--list-tools`. |
| `--coords` | `pixel` / `norm1000`, default `pixel` | Coordinate convention. |
| `--read-only` | flag | Only expose read-only tools. |
| `--tools` | CSV | Tool allow-list. |
| `--templates` | dir, default `templates` | Template image directory. |
| `--max-edge` | int, default `1280` | Screenshot long-edge limit. |
| `--delay` | float, default `0.4` | Post-action delay. |
| `--rate` | int, default `300` | Max non-read-only tool calls per minute. |
| `--window` | title substring | Lock the view/actions to one window. |
| `--no-windows` | flag | Disable window features. |
| `--dry-run` | flag | Execute no real input. |
| `--log` | path | JSONL audit log. |
| `--log-text` | flag | Include typed text in the audit log. |
| `--token` | string / `COMPUTER_TOKEN` | HTTP bearer token; random if omitted. |
| `--no-auth` | flag | Disable token (loopback only). |
| `--allow-remote` | flag | Permit binding a non-loopback address (token required). |
| `--allowed-host` | repeatable | Extra allowed Host headers. |
| `--allowed-origin` | repeatable | Extra allowed Origins. |

---

## 4. `computer_windows.py` — platform window backends

**Purpose:** enumerate, find, focus, and measure application windows. Despite the filename, contains Windows, macOS, and Linux/X11 implementations.

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `class WindowInfo` | dataclass: `id, title, app, x, y, w, h, minimized, foreground` | 24 | Platform-neutral window record. |
| `WindowInfo.rect()` | `() -> (x0,y0,x1,y1)` | 35 | Rectangle in pyautogui coordinates. |
| `WindowInfo.to_dict()` | `() -> dict` | 38 | Serialize with `width`, `height`, `active`. |
| `class WindowError(Exception)` | — | 43 | Window lookup/focus failure. |
| `class WinBackend` | `name = "windows"` | 51 | ctypes user32/dwmapi/kernel32 backend. |
| `WinBackend.list_windows()` | `-> list[WindowInfo]` | 114 | Enumerate visible, non-cloaked, non-tool windows in Z-order; exclude tiny/minimized-invalid rects. |
| `WinBackend.get(wid)` | `-> WindowInfo \| None` | 140 | Re-enumerate and find by id. |
| `WinBackend.focus(w)` | `-> None` | 146 | Restore if minimized; Alt-key trick; `BringWindowToTop` + `SetForegroundWindow`. |
| `class MacBackend` | `name = "macos"` | 163 | Quartz window list + `osascript` activation. |
| `MacBackend.list_windows()` | `-> list[WindowInfo]` | 171 | On-screen layer-0 windows ≥16×16; first entry assumed foreground. |
| `MacBackend.get(wid)` | `-> WindowInfo \| None` | 188 | Find by id. |
| `MacBackend.focus(w)` | `-> None` | 191 | `osascript -e 'tell application "..." to activate'` (activates the app, not a specific window). |
| `class LinuxBackend` | `name = "linux-x11"` | 201 | `wmctrl -lGp` + optional `xdotool getactivewindow`. |
| `LinuxBackend.list_windows()` | `-> list[WindowInfo]` | 208 | Parse `wmctrl` output; skip desktop/panel and tiny windows. |
| `LinuxBackend.get(wid)` | `-> WindowInfo \| None` | 226 | Find by id. |
| `LinuxBackend.focus(w)` | `-> None` | 229 | `wmctrl -ia <hex id>`. |
| `get_backend()` | `-> (backend \| None, reason \| None)` | 235 | Select backend by `sys.platform`; catch initialization errors and return a reason. |
| `class WindowManager` | `__init__(backend, settle_timeout=1.5)` | 251 | High-level find/focus with settling. |
| `WindowManager.listing()` | `-> list[WindowInfo]` | 256 | Backend list. |
| `WindowManager.find(query)` | `-> WindowInfo` | 259 | Match by exact id, exact title/app, then substring; choose topmost within one app; error on ambiguity. |
| `WindowManager.bring_to_front(w)` | `-> WindowInfo` | 282 | Focus, then poll until foreground, non-minimized, and rect-stable, or timeout. |

**Platform caveats:** macOS/Linux implementations are labeled "best effort, not tested on real hardware" in the module docstring (lines 10-12). Windows functions declare ctypes argtypes/restypes for 64-bit handle correctness (62-79).

---

## 5. `local_engine.py` — rule engine

**Purpose:** data model and loop for "when template appears, run actions" with cooldowns, limits, idle screens, stop screens, and unknown-screen handoff.

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `describe(name: str, inp: dict) -> str` | function | 23 | Human-readable one-line action description, truncated to 110 chars. |
| `scale_input(inp: dict, rec: list \| None, now: tuple[int,int]) -> dict` | function | 28 | Scale `coordinate`, `start_coordinate`, and `region` from recording resolution to current resolution. |
| `class RuleError(Exception)` | — | 43 | Invalid rule file/action. |
| `scale_region(region, rec, now)` | function | 47 | Scale a search region, or return `None`. |
| `class Rule` | `__init__(d: dict, base: Path, rec, idx: int, is_stop: bool = False)` | 56 | Load template, parse threshold/region/actions/cooldown/max_times/after; validate action names against `Executor.NAMES` (80). |
| `Rule.match(img, now, rec)` | method | 83 | Scale template/region and run `vision_match.match_template`; return `(score, cx, cy, sx, sy)`. |
| `build_rules(data: dict, base: Path)` | function | 90 | Parse `rules`, `stop_when`, `idle`, `screen` from a rule JSON; return `(rules, stop, idle, rec)`. |
| `fire(rule, cx, cy, sx, sy, rec, now, ex: Executor, dry: bool, log=print)` | function | 102 | Execute a rule's action list; `"at":"match"` clicks the matched point plus offset; sleeps `after`. |
| `run_rule_loop(rules, stop, idle, rec, screen: Screen, ex: Executor, *, poll=0.1, timeout=600.0, max_actions=10000, unknown_after=None, on_unknown=None, dry=False, log=print, should_stop=None) -> dict` | function | 116 | Main loop. Returns `status` (`stopped`, `timeout`, `max_actions`, `unknown_screen`, `assist_limit`, `cancelled`), `fired`, `elapsed`, `cycles`, `slowest_ms`, `unknowns`, per-rule `counts`. |

---

## 6. `vision_match.py` — template matching and template CLI

**Purpose:** local normalized cross-correlation template matching with an OpenCV fast path and a NumPy FFT fallback; template loading with recorded screenshot metadata; CLI to capture and probe templates.

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `class MatchError(Exception)` | — | 36 | No backend, missing template, invalid region, or flat template. |
| `backend_name() -> str` | function | 40 | `"opencv"`, `"numpy"`, or `"none"`; `VISION_MATCH_BACKEND=numpy` forces NumPy. |
| `match_template(hay: Image.Image, tpl: Image.Image, scale=(1.0,1.0), region=None)` | function | 83 | Return `(score, cx, cy, w, h)`. Crops to region, rescales template, converts to grayscale, uses `TM_CCOEFF_NORMED` or NumPy FFT NCC, picks the max. Raises on flat template; returns `-1` if the template is larger than the search area. |
| `parse_screen_info(img) -> list[int] \| None` | function | 116 | Read the PNG `screen` metadata (`"1280x800"`). |
| `load_template(path: Path, default_rec=None) -> (Image, rec)` | function | 126 | Load a template and its recorded screenshot size. |
| `wait_for_image(screen, tpl, *, timeout, threshold, scale=(1.0,1.0), region=None, present=True, poll=0.1)` | function | 136 | Poll a screen-like object's `grab_resized()` until the template appears/disappears; return `(ok, (score,cx,cy))`. Implicit protocol: any object with `grab_resized()`. |
| `cmd_pick(args)` | CLI handler | 164 | Countdown + cursor corners → crop current screenshot → save PNG with `screen` metadata. |
| `cmd_find(args)` | CLI handler | 195 | Load template, capture screen, compute scale, print score/position, optionally watch. |
| `main()` | CLI entry | 224 | `pick` and `find` subcommands. |

**Private:** `_scores_cv2` (55), `_scores_numpy` (60), `_countdown` (157).

**CLI**

```
python vision_match.py pick OUT.png [--wait 4] [--max-edge 1280]
python vision_match.py find TEMPLATE.png [--threshold 0.85] [--region X0 Y0 X1 Y1]
                                      [--watch SECONDS] [--countdown 3] [--max-edge 1280]
```

---

## 7. `vision_agent.py` — Anthropic agent loop and recorder

**Purpose:** drive Claude through screenshots and computer-use actions, optionally confirm each action, save screenshots, and record successful actions into a replayable macro.

**Public constants:** `DEFAULT_MODEL = "claude-sonnet-5-5"` (53), `TOOLS = [{"type": "computer_toolset_20260801", "cache_control": {"type": "ephemeral"}}]` (54), `HALT_TEXT` (55), `CLICK_ACTIONS` (62), `ANCHOR_R = 32` (63).

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `anchor_box(cx, cy, w, h, sx=1.0, sy=1.0) -> (x0,y0,x1,y1)` | function | 66 | Compute the 32-pixel-radius anchor crop around a click, clamped to the screenshot. |
| `class Recorder` | `__init__(path: Path, task: str)` | 72 | Record executed actions to JSON and anchor crops to `<stem>_assets/`. |
| `Recorder.add(name, inp, anchor_img=None)` | method | 87 | Skip screenshot/zoom/cursor_position; append step with `after`; save anchor crop when the pre-action frame is fresh. |
| `Recorder.save(screen: Screen)` | method | 106 | Write `{version, task, recorded_at, screen, steps}` JSON; warn about plaintext text. |
| `build_system_prompt() -> str` | function | 127 | OS-aware pure-vision operating instructions, safety rules, prompt-injection warning. |
| `ask_yes(prompt: str) -> bool` | function | 143 | Interactive y/n/q confirmation; `q` raises `KeyboardInterrupt`. |
| `mark_cache(messages: list)` | function | 150 | Move the Anthropic ephemeral cache breakpoint to the latest `tool_result`. |
| `run_calls(calls: list, ex: Executor, confirm: bool) -> list[dict]` | function | 163 | Execute a batch in order; stop after first failure; emit a `tool_result` for every tool_use; append a fresh screenshot if the batch did not end with one. |
| `agent_loop(client, args, ex: Executor, messages: list) -> str` | function | 216 | Up to `args.max_steps` Anthropic `messages.create` turns; append assistant content; execute tool_use blocks; return `"done"` or `"max_steps"`. |
| `add_user_text(messages: list, text: str)` | function | 240 | Append follow-up user text, merging into an existing user content list. |
| `main()` | function | 247 | CLI: task, API key check, countdown, screen/executor/recorder setup, agent loop, follow-up prompts, error handling. |

**CLI**

```
python vision_agent.py [TASK ...]
  [--model MODEL] [--max-steps 50] [--max-edge 1280] [--delay 0.5]
  [--countdown 5] [--confirm] [--dry-run] [--save-shots DIR] [--record FILE.json]
```

**Hard dependency:** `anthropic` imported at module load (37-40); missing package exits the process. `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` required at runtime (261-262).

---

## 8. `macro_runner.py` — local macro replay

**Purpose:** replay a recorded JSON step list without any model/API, including image-based wait/click steps and optional anchor verification.

**Public constants:** `IMAGE_STEPS = {"wait_for","wait_gone","click_image"}` (42), `CLICKS` (43).

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `class MacroError(Exception)` | — | 37 | Step failure/timeout/mismatch. |
| `run_image_step(name, inp, rec, now, base: Path, screen: Screen, ex: Executor, idx: int)` | function | 46 | Implement `wait_for`, `wait_gone`, `click_image`: load template, scale, poll via `vision_match.wait_for_image`, optionally click with offset/modifiers. |
| `anchor_diff(screen, inp, anchor_file, rec, now) -> float` | function | 85 | Mean grayscale difference between the current anchor area and the recorded crop. |
| `main()` | function | 97 | CLI: load JSON, optional `--verify`, replay steps with speed/loop/start-at/dry-run, handle fail-safe/interrupt/errors. |

**CLI**

```
python macro_runner.py MACRO.json [--speed 1.0] [--fast] [--loop 1] [--interval 1.0]
  [--start-at 1] [--verify] [--tolerance 25] [--verify-timeout 3]
  [--on-mismatch stop|warn] [--countdown 3] [--dry-run]
```

**Hidden dependency:** imports `anchor_box` from `vision_agent` (line 28), which imports `anthropic` at module load. A local replay therefore requires the Anthropic package even though it makes no API calls.

---

## 9. `rule_runner.py` — rule-mode CLI

**Purpose:** run `local_engine.run_rule_loop` against a rule JSON; optionally hand unknown screens to Claude and record the assist.

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `assist(args, ex_assist: Executor, screen: Screen, goal: str, rules, unknown_after: float, n: int, rules_path: Path) -> None` | function | 41 | Build a Claude prompt, create an Anthropic client, run `agent_loop` with an `Executor` recording to `<rules>_assistN.json`, save the recording. |
| `main()` | function | 63 | CLI: load rules, build `Screen`/`Executor`, print rule summary, run loop with `on_unknown`, handle fail-safe/interrupt/match/API errors. |

**CLI**

```
python rule_runner.py RULES.json [--poll 0.1] [--timeout 600] [--max-actions 10000]
  [--countdown 3] [--dry-run] [--ask-claude] [--unknown-after SECONDS]
  [--max-assists 3] [--assist-steps 8] [--model MODEL] [--confirm]
```

**Hard dependency:** `anthropic` imported at module load (34-38), even without `--ask-claude`.

---

## 10. `computer_client.py` — stdlib HTTP client

**Purpose:** minimal client for the REST server, usable from any Python process with no third-party dependencies.

| API | Signature | Line | Purpose |
|---|---|---:|---|
| `class ComputerError(Exception)` | — | 21 | HTTP/connection error. |
| `class ComputerClient` | `__init__(base_url="http://127.0.0.1:8765", token=None, timeout=700.0)` | 25 | Base URL, token (defaults to `COMPUTER_TOKEN`), timeout (700s to cover `run_rules`). |
| `ComputerClient.health()` | `-> dict` | 47 | `GET /health`. |
| `ComputerClient.tools(fmt="openai", *, strict=False, prefix="")` | `-> list \| dict` | 50 | `GET /tools?format=...`. |
| `ComputerClient.call(name, arguments=None, *, fmt=None, call_id="call_0")` | `-> dict` | 54 | `POST /call`; accepts dict or JSON-string arguments; optional formatted result. |
| `ComputerClient.screenshot_jpeg()` | `-> bytes` | 61 | `GET /screenshot.jpg` raw bytes. |
| `ComputerClient.resume()` | `-> dict` | 64 | `POST /resume`. |
| `save_first_image(res: dict, path: str) -> bool` | function | 68 | Decode and write the first image of a result; return whether one existed. |

---

## 11. Examples

| File | Public API | Line | Purpose | Status |
|---|---|---:|---|---|
| `examples/openai_agent.py` | `run(oa, pc: ComputerClient, task, model, max_steps=30) -> str` | 22 | Chat Completions + function calls; appends tool message then image user message. | EXAMPLE_ONLY |
| `examples/anthropic_agent.py` | `run(client, pc: ComputerClient, task, model, max_steps=30) -> str` | 23 | Messages API + custom tools; converts tool_use → formatted tool_result. | EXAMPLE_ONLY |
| `examples/gemini_agent.py` | `run(genai_client, types, pc: ComputerClient, task, model, max_steps=30) -> str` | 21 | `google-genai` function declarations; functionResponse + inlineData. | EXAMPLE_ONLY |
| `examples/mcp_client.py` | `async main(a)` | 24 | Official MCP SDK client over stdio or streamable HTTP; lists tools and saves a screenshot. | EXAMPLE_ONLY / NOT VERIFIED (`mcp.Client`, `httpx2` need SDK confirmation) |

All four add the repository root to `sys.path` and import `computer_client`; each imports its AI SDK lazily inside `__main__`, except `mcp_client.py`, which imports `mcp` at top level.

---

## 12. Agent tool catalog (18 maximum, 16 base)

Tools are returned by `ComputerTools.specs()`. `list_windows` and `focus_window` exist only when a window backend is available and the server is not locked to one window. In `--window` lock mode the `screenshot.window` parameter and the two window tools are omitted.

| # | Tool | Read-only | Parameters (JSON Schema, abbreviated) | Behavior |
|---|---|---:|---|---|
| 1 | `screenshot` | yes | `window?` (when windows available) | Capture full screen or selected window; returns image + size/coordinate mode/cursor position. |
| 2 | `zoom` | yes | `x0,y0,x1,y1` | Enlarged crop for reading small text. |
| 3 | `click` | no | `x,y`, `button?` (left/right/middle), `count?` (1/2/3), `hold_keys?` | Move + click, with optional modifiers. |
| 4 | `drag` | no | `x1,y1,x2,y2`, `hold_keys?` | Left-button drag. |
| 5 | `move` | no | `x,y` | Move pointer (hover). |
| 6 | `scroll` | no | `direction` (up/down/left/right), `amount?`, `x?,y?` | Wheel scroll at optional point. |
| 7 | `type_text` | no | `text` (≤4000 chars) | Type text; non-ASCII via clipboard. |
| 8 | `press_key` | no | `keys` (≤60 chars), `repeat?` (≤50) | Press key/combo. |
| 9 | `wait` | yes | `seconds?` (0–60) | Wait, cancellable. |
| 10 | `cursor_position` | yes | — | Pointer position in model coordinates. |
| 11 | `save_template` | yes | `name`, `x0,y0,x1,y1`, `overwrite?` | Crop the last screenshot into a named PNG template with `screen` metadata; rejects flat regions. |
| 12 | `list_templates` | yes | — | List template names. |
| 13 | `find_image` | yes | `template`, `threshold?`, optional `x0,y0,x1,y1` | One-shot local match; returns score/center. |
| 14 | `wait_for_image` | yes | `template`, `timeout?`, `gone?`, `threshold?`, optional region | Poll until template appears/disappears. |
| 15 | `click_image` | no | `template`, `timeout?`, `button?`, `count?`, `offset_x?`, `offset_y?`, `threshold?`, optional region | Wait for template, then click it. |
| 16 | `run_rules` | no | `rules` (1–20), `stop_when?`, `idle?`, `timeout?` (1–600), `unknown_after?` | Run the local rule engine; return status/counts, plus a screenshot on timeout/unknown. |
| 17 | `list_windows` | yes | — | List windows (id, title, app, size, active, minimized). |
| 18 | `focus_window` | no | `window` | Bring a window to front without changing screenshot region. |

**Executed actions not directly exposed as tools:** `left_mouse_down`, `left_mouse_up`, `hold_key`, and the raw `screenshot`/`zoom`/`cursor_position` Executor actions. They are available through the Anthropic computer tool, macro JSON, and rule actions (subject to `Executor.NAMES`).

---

## 13. CLI command summary

| Command | Purpose | Modes / subcommands |
|---|---|---|
| `python computer_server.py` | MCP/REST server and direct tool execution | `--stdio` (default), `--http`, `--list-tools`, `--call` |
| `python vision_agent.py` | Claude computer-use agent | task argument or interactive prompt; record/confirm/dry-run/save-shots |
| `python macro_runner.py` | Replay a recorded macro | speed/fast/loop/start-at/verify/dry-run |
| `python rule_runner.py` | Local rule mode | poll/timeout/max-actions/dry-run/ask-claude/assist limits |
| `python vision_match.py` | Template capture and probing | `pick`, `find` |
| `python examples/openai_agent.py` | OpenAI integration example | task/model/url/max-steps |
| `python examples/anthropic_agent.py` | Anthropic integration example | task/model/url/max-steps |
| `python examples/gemini_agent.py` | Gemini integration example | task/model/url/max-steps |
| `python examples/mcp_client.py` | MCP SDK client example | `--stdio` or `--url` |

---

## 14. API surface counts

| Category | Count | Notes |
|---|---:|---|
| Production Python modules | 10 | 3,421 lines |
| Example modules | 4 | 194 lines |
| Public classes | 21 | `Screen`, `Executor`, `ToolResult`, `ToolError`, `ToolSpec`, `ComputerTools`, `McpCore`, `App`, `WindowInfo`, `WindowError`, `WinBackend`, `MacBackend`, `LinuxBackend`, `WindowManager`, `RuleError`, `Rule`, `MatchError`, `Recorder`, `MacroError`, `ComputerError`, `ComputerClient` (22 AST class nodes including the nested HTTP `Handler`) |
| Public module-level functions | 49 production / 53 with examples | Excluding class methods |
| Public methods (non-underscore) | ~90 | Includes 18 `t_*` handlers |
| Agent tools | 16 base / 18 with windows | 8 read-only base + `list_windows` |
| Executor actions | 17 | |
| HTTP endpoints | 9 route families | 11 method/path combinations including aliases and 405s |
| MCP methods | 6 method names | `initialize`, `ping`, `tools/list`, `tools/call`, `server/discover`, `notifications/cancelled` |
| CLI entry points | 5 production + 4 examples | |
| Provider output formats | 5 | `mcp`, `openai`, `openai-responses`, `anthropic`, `gemini` |

> Counts are approximate where noted; the authoritative lists are the tables above. `computer_tools.t_*` methods are public by naming but are normally reached only through `ComputerTools.call`.
