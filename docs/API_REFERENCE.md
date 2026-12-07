# Vision Computer — API Reference

**Version:** 0.1.0
**Python:** 3.9+

This reference documents the public, stable API. Imports are flat and keep the
names used by the original scripts:

```python
from computer import get_computer
from computer.base import BaseComputer
from locator.image_locator import ImageLocator
from automation import MacroEngine, RuleEngine
from plugins.base import BasePlugin, PluginTool
from runtime.plugin_registry import PluginRegistry
from core.models import Screenshot, LocateResult, ActionResult
from core.errors import VisionComputerError
```

Version constants:

| Constant | Value | Meaning |
|---|---|---|
| `core.version.__version__` | `"0.1.0"` | Distribution version |
| `interfaces.plugin.PLUGIN_API_VERSION` | `"1.0"` | Plugin API major/minor |
| `plugins.manifest.CORE_VERSION` | `"1.0.0"` | Plugin core protocol version |
| `computer_server.SERVER_VERSION` | `"1.0.0"` | MCP/HTTP server version |

---

## 1. `core`

`core/` is standard-library only. It contains models, errors, configuration,
events, logging, lifecycle and version.

### 1.1 Models (`core.models`)

All models are dataclasses with `to_dict()` JSON serialization where noted.

#### `Screenshot`

```python
Screenshot(
    image=None, width=0, height=0, version=0,
    captured_at=<now>, coordinate_space=CoordinateSpace.SCREENSHOT_PIXEL,
    region=None, device_id=None, mime="image/jpeg", metadata={}, screen_id=None,
)
```

| Attribute | Type | Meaning |
|---|---|---|
| `image` | PIL image / any | Captured pixels |
| `width`, `height` | int | Pixel dimensions |
| `version` | int | Monotonic capture version |
| `size` | `(width, height)` | Property |
| `timestamp` | float | Alias of `captured_at` |
| `coordinate_space` | `CoordinateSpace` | `screenshot_pixel`, `screen_pixel`, `normalized_1000` |
| `region` | `BBox \| None` | Captured region in screen space |
| `metadata` | dict | Backend details (`capture_backend`, `dpi_scale`, `monitor`, ...) |
| `screen_id` | str \| None | `"primary"` or `"monitor-N"` |

#### `BBox`

`BBox(x, y, width, height)` with `to_dict()`, `as_int_xyxy()`, `center`,
`x0/y0/x1/y1` helpers.

#### `LocateResult`

```python
LocateResult(
    found: bool,
    bbox: BBox,
    confidence: float,
    method: str,
    screenshot_version: int | None = None,
    template_size: tuple[int, int] = (0, 0),
    scale: tuple[float, float] = (1.0, 1.0),
    details: dict = {},
)
```

Properties: `center -> (cx, cy)`.

`locator.base.LocatorResult` extends it with `target`, `timestamp`, `error`,
`success` (alias of `found`), `error_message`, `failure(...)` and
`from_result(...)`.

#### `ActionResult`

```python
ActionResult(
    action: Action,
    ok: bool = True,
    output=None,
    error: str | None = None,
    duration_ms: float = 0.0,
    screenshot: Screenshot | None = None,
    metadata: dict = {},
    cancelled: bool = False,
    timed_out: bool = False,
)
```

#### `Action`

`Action(name, arguments={}, timestamp=<now>, timeout=None, cancel_token=None)`.

#### `ToolResult` / `ToolSpec` / `Capability`

```python
ToolResult(text="", images=[], is_error=False, data=None)
ToolSpec(name, description, parameters, read_only=False)
Capability(name, supported=True, details={}, version="1.0")
```

`ToolResult.images` is a list of `(base64_bytes, mime)` tuples.

#### Other models

`Device`, `Screen`, `CoordinateTransform`, `CoordinateSpace`, `WaitResult`,
`VerifyResult`, `Action`, `ActionResult`, `CapabilityName`.

`WaitResult(matched, result, attempts, elapsed, present, stopped)`.
`VerifyResult(ok, result, expected_present, threshold, message)`.

### 1.2 Errors (`core.errors`)

All framework errors derive from `VisionComputerError`, which carries
`message`, `code` and optional `details`.

```text
VisionComputerError
├── ConfigurationError
├── RegistryError
├── LifecycleError
├── DependencyError
│   ├── DependencyCycleError
│   └── VersionConflictError
├── StorageError
├── CompatibilityError
├── ToolError
├── ComputerError
│   ├── ComputerConnectionError
│   ├── ActionTimeoutError
│   ├── ActionCancelledError
│   ├── CoordinateError
│   ├── UnsupportedCapabilityError
│   └── WindowError
├── LocatorError
│   ├── MatchError
│   └── TemplateNotFoundError
├── RuleError
└── PluginError
```

Automation-specific errors (`automation.errors`):

```text
AutomationError
├── ActionExecutionError
├── UnsupportedActionError
└── ConditionError
```

`MacroError`/`MacroTimeoutError` derive from `AutomationError`;
`RuleEngineError` derives from `RuleError`.

### 1.3 Configuration (`core.config`)

```python
Config(
    coord_mode="pixel", template_dir="templates", max_edge=1280,
    jpeg_quality=85, delay=0.4, read_only=False, allowed_tools=None,
    dry_run=False, max_actions_per_min=300, log_text=False,
    window_manager="auto", lock_window=None, computer_backend="auto",
    locator_backend="auto", storage_root=".vision_computer", plugin_dirs=[],
    log_level="INFO", log_json=False,
)
```

| Method | Description |
|---|---|
| `Config.from_env(environ=None, *, prefix="VC_", base=None)` | Build from `VC_*` variables |
| `Config.from_dict(data, *, strict=True)` | Build from a mapping |
| `Config.load(path, *, missing_ok=False, strict=True)` | Load JSON |
| `cfg.save(path) -> Path` | Save JSON |
| `cfg.merge(**overrides)` / `cfg.replace(**overrides)` | Copy with changes |
| `cfg.to_dict()` | JSON-safe mapping |
| `cfg.to_computer_kwargs()` | Keywords for `get_computer()` |
| `cfg.to_tools_kwargs()` | Keywords for `ComputerTools` |

The full environment-variable table is in
[`USER_GUIDE.md`](USER_GUIDE.md#42-environment-variables).

### 1.4 Lifecycle, events, logging

```python
from core.lifecycle import Lifecycle, LifecycleState

lc = Lifecycle("worker")
lc.transition_to(LifecycleState.CONNECTING)
lc.transition_to(LifecycleState.READY)
lc.state                  # LifecycleState.READY
lc.can_transition_to(LifecycleState.DISCONNECTING)
lc.history                # tuple of transitions
lc.on_change(callback)
```

States: `CREATED`, `CONNECTING`, `READY`, `DISCONNECTING`, `STOPPED`,
`FAILED`. Invalid transitions raise `LifecycleError`.

```python
from core.events import EventBus, Event, get_event_bus, set_event_bus

bus = EventBus()
sub = bus.subscribe("computer.action", handler)      # handler(Event)
bus.emit("computer.action", {"name": "click"}, source="demo")
bus.unsubscribe(sub)
bus.history(limit=20)
```

`Events` contains the canonical event-name constants. Handler exceptions are
caught and do not break other subscribers.

```python
from core.logging import configure_logging, get_logger

configure_logging(level="INFO", *, json_output=False, stream=None, force=False)
log = get_logger("vision.computer")
```

---

## 2. `interfaces` — the ports

### 2.1 `ComputerInterface` (`interfaces.computer`)

The act side: capture and input. All coordinates are pixels in the **most
recent screenshot** returned by `get_screenshot()`.

```python
class ComputerInterface(ABC):
    @property
    def name(self) -> str: ...
    @property
    def platform(self) -> str: ...
    @property
    def device(self) -> Device: ...
    @property
    def connected(self) -> bool: ...

    def connect(self) -> None: ...
    def disconnect(self) -> None: ...

    def get_screenshot(
        self, *,
        region: tuple[float, float, float, float] | None = None,
        save_path: str | None = None,
    ) -> Screenshot: ...

    def click(self, x, y, *, button="left", count=1,
              hold_keys=None) -> ActionResult: ...
    def double_click(self, x, y, *, button="left",
                     hold_keys=None) -> ActionResult: ...
    def move(self, x, y) -> ActionResult: ...
    def drag(self, start, end, *, button="left",
             hold_keys=None) -> ActionResult: ...

    def type_text(self, text: str) -> ActionResult: ...
    def press_key(self, keys: str, *, repeat=1) -> ActionResult: ...
    def scroll(self, direction: str, amount=3, *, x=None, y=None,
               hold_keys=None) -> ActionResult: ...

    def get_capabilities(self) -> list[Capability]: ...
```

Convenience methods:

| Method | Description |
|---|---|
| `supports(capability)` | Capability advertised and supported |
| `execute(action)` | Dispatch a low-level `Action` |
| `with get_computer() as pc:` | `connect()` / `disconnect()` |

Validation: buttons are `left`/`right`/`middle`; counts are 1/2/3 (right and
middle only 1); directions are `up`/`down`/`left`/`right`.

### 2.2 `LocatorInterface` (`interfaces.locator`)

The "where" side, independent from any Computer.

```python
class LocatorInterface(ABC):
    @property
    def name(self) -> str: ...
    @property
    def method(self) -> str: ...

    def locate(self, image, template, *, threshold=0.85,
               region=None, scale=None,
               screenshot_version=None) -> LocateResult: ...

    def locate_all(self, image, template, *, threshold=0.85,
                   region=None, scale=None, max_results=10,
                   screenshot_version=None) -> list[LocateResult]: ...

    def wait_until(self, capture, template, *, timeout=10.0,
                   threshold=0.85, region=None, scale=None,
                   present=True, poll=0.1,
                   screenshot_version=None,
                   should_stop=None) -> WaitResult: ...

    def verify(self, image, template, *, threshold=0.85, region=None,
               scale=None, screenshot_version=None,
               expected_present=True) -> VerifyResult: ...
```

Optional helpers: `lifecycle`, `load_template(path, default_recorded_size)`,
`get_capabilities()`.

`locate()` never returns `None`; when the score is below threshold it returns
`found=False` and the best confidence. Invalid input/backend errors raise
`LocatorError` (the image locator preserves `MatchError`).

### 2.3 `PluginInterface` (`interfaces.plugin`)

```python
class PluginInterface(ABC):
    def get_manifest(self) -> PluginManifest: ...
    def install(self, context: PluginContext | None = None) -> None: ...
    def enable(self) -> None: ...
    def disable(self) -> None: ...
    def uninstall(self) -> None: ...

    @property
    def name(self) -> str: ...
    @property
    def version(self) -> str: ...
    def validate(self) -> list[str]: ...
```

Supporting dataclasses:

```python
PluginManifest(
    name, version="0.1.0", api_version="1.0", description="",
    author="", dependencies={}, capabilities=[], entry_point=None,
    metadata={},
)

PluginContext(
    config=None, computer_registry=None, locator_registry=None,
    plugin_registry=None, event_bus=None, logger=None, storage=None,
    extra={},
)
```

`PluginContext.extra` is the convention for app services:
`extra={"computer": ..., "locator": ...}`.

---

## 3. `computer` — backends

### 3.1 Factory

```python
from computer import get_computer, register_backends

pc = get_computer(
    platform_name=None,      # "windows" | "macos" | "linux" | "android" | "auto"
    **backend_kwargs,        # max_edge, jpeg_quality, save_dir, delay, dry_run, ...
)
```

`get_computer()` selects by `sys.platform`; native Wayland without `DISPLAY`
raises `ComputerConnectionError`. `register_backends(registry=None)` registers
the built-in Windows/macOS/Linux descriptors.

Backend kwargs documented by the shared engine include `max_edge`,
`jpeg_quality`, `save_dir`, `delay`, `dry_run`, `scroll_unit`, `paste_hotkey`.

### 3.2 `BaseComputer` (`computer.base`)

Extends `ComputerInterface` with:

| Method | Description |
|---|---|
| `get_screenshot(region=..., save_path=...)` | Capture + publish coordinate mapping |
| `click(..., timeout=None, cancel_token=None)` | Timeout/cancellation-aware actions |
| `double_click`, `move`, `drag`, `type_text`, `press_key`, `scroll` | Same |
| `execute(action, *, cancel_token=None, timeout=None)` | Low-level dispatch |
| `new_cancellation_token()` | Create a cooperative token |
| `cancel_active_action(reason=...)` | Cancel the in-flight action |
| `set_coordinate_mapping(*, screenshot_size, screen_size, origin=(0,0), rotation=0, dpi_scale=1.0)` | Install a mapper |
| `to_screen_coordinates(x, y)`, `to_screenshot_coordinates(x, y)` | Explicit conversion |
| `screen_to_screenshot(x, y)`, `screenshot_to_screen(x, y)` | Aliases |
| `get_capabilities()`, `supports(name)` | Capability introspection |

### 3.3 Platform classes

| Class | Module | Additional public API |
|---|---|---|
| `WindowsComputer` | `computer.windows` | `list_monitors()`, `capture_monitor(index)`, `get_dpi_info()`, `logical_to_physical()`, `physical_to_logical()`, `verification_info()`, `verification_status`, `verification_reason` |
| `MacOSComputer` | `computer.macos` | `permissions_status()`, `display_scale()`, `verification_status`, `verification_reason` |
| `LinuxComputer` | `computer.linux` | `x11_status()`, `wayland_status()`, `verification_status`, `verification_reason` |
| `AndroidComputer` | `computer.android` | Explicit NOT IMPLEMENTED placeholder; every operation raises `ComputerConnectionError` |

### 3.4 Windows / macOS / Linux specifics

Windows helpers:

```python
from computer.windows import (
    enable_windows_dpi_awareness, get_system_dpi, query_process_dpi_awareness,
    logical_to_physical, physical_to_logical, enumerate_display_monitors,
)
```

macOS:

```python
from computer.macos import permissions_status, display_scale
```

Linux:

```python
from computer.linux import WAYLAND_LIMITATIONS, x11_status, wayland_status
```

Every platform class carries machine-readable verification:
`verification_status` and `verification_reason`. A backend is never marked
supported just because the class exists.

### 3.5 Windows and window helpers

```python
from computer.window import WindowManager, WindowInfo, get_backend

backend, reason = get_backend()
wm = WindowManager(backend)
windows = wm.list()                 # list[WindowInfo]
wm.focus("Notepad")
```

Window features require a supported platform backend: Win32 on Windows, Quartz
on macOS (with pyobjc), `wmctrl`/`xdotool` on Linux X11.

---

## 4. `locator` — locator implementations

### 4.1 `ImageLocator`

```python
from locator.image_locator import ImageLocator

ImageLocator(template_dir="templates", *, storage=None)
```

| Method | Signature |
|---|---|
| `locate` | `locate(image, template, *, threshold=0.85, region=None, scale=None, screenshot_version=None, multi_scale=None, scales=None) -> LocatorResult` |
| `locate_all` | Same keywords plus `max_results=10` |
| `wait_until` | `wait_until(capture, template, *, timeout=10.0, threshold=0.85, region=None, scale=None, present=True, poll=0.1, screenshot_version=None, should_stop=None)` |
| `verify` | `verify(image, template, *, threshold=0.85, region=None, scale=None, screenshot_version=None, expected_present=True)` |
| `verify_at` / `verify_result` | `(image, template, expected, *, threshold=0.85, tolerance_px=8.0, scale=None, screenshot_version=None)` |
| `save_template` | `save_template(name, image, recorded_size=None, *, overwrite=False) -> Path` |
| `load_template` | `load_template(path, default_recorded_size=None) -> (image, recorded_size)` |
| `list_templates` | `list_templates() -> list[str]` |
| `template_path` | `template_path(name) -> Path` |
| `activate` / `deactivate` | Lifecycle control |

Template forms accepted by `locate`: bare name (`"ok"` / `"ok.png"` resolves
against `template_dir`), existing path, PIL image, or
`(image, recorded_size)`.

Algorithm: OpenCV `TM_CCOEFF_NORMED` when available, pure-NumPy FFT NCC
otherwise. Default multi-scale search: `0.5, 0.75, 1.0, 1.25, 1.5`.
Set `VISION_MATCH_BACKEND=numpy` to force the fallback.

### 4.2 `RegionLocator`

```python
from locator.region_locator import RegionLocator

RegionLocator(
    locator: LocatorInterface | None = None,
    region=None,                 # (x0,y0,x1,y1) or mapping forms
    *, relative=None, template_dir="templates",
)
```

`relative=True` interprets the region as `0.0–1.0`; `False` uses pixels;
`None` auto-detects. `resolve_region(image_size)` is public. Results are in
full-screenshot coordinates.

### 4.3 `OCRLocator`

```python
from locator.ocr_locator import OCRLocator

OCRLocator(backend=None, *, language="eng", timeout=30.0)
```

Attributes: `available`, `backend`, `backend_name`, `unavailable_reason`,
`method`, `name`, `lifecycle`. `describe()` returns backend details.
`locate(image, target_text, ...)` performs text matching with scores:
exact 1.00, case-insensitive 0.95, normalized 0.90, partial 0.80.

Backends: Windows.Media.Ocr through PowerShell (Windows), Tesseract CLI
(`--psm 6 tsv`), or unavailable. Override with `VISION_OCR_BACKEND`.
Unavailable → `LocatorError` with `details["not_verified"] = True`.

### 4.4 `ModelVisionLocator`

```python
from locator.model_locator import ModelVisionLocator

ModelVisionLocator(
    model=None, api_key=<auto>, *, provider=None, timeout=60.0,
    max_tokens=4096, jpeg_quality=90, env=None,
)
```

Providers: `anthropic` (default model `claude-opus-5-5`) and `openai`
(default `gpt-4o`). Without a key it reports NOT VERIFIED and performs no
network call. `describe()` returns provider/model/status details.

---

## 5. `automation` — Macro and Rule engines

Both engines import only `core`, `interfaces` and automation-internal modules.

### 5.1 `MacroEngine`

```python
from automation import MacroEngine

engine = MacroEngine(
    computer: ComputerInterface,
    locator: LocatorInterface | None = None,
    *,
    base_dir=None,
    dry_run=False,
    default_timeout=None,
    default_retries=0,
    retry_delay=0.0,
    on_error="stop",              # "stop" | "continue" | "skip"
    variables=None,
    speed=1.0,
    sleep=time.sleep,
    logger=None,
    event_bus=None,
)
```

| Method | Description |
|---|---|
| `load_macro(source, *, base_dir=None) -> list[MacroStep]` | Load from path or mapping |
| `add_step(step) -> MacroStep` | Append a parsed/raw step |
| `execute(steps=None, *, loop=1, interval=0.0, speed=None, start_at=1, timeout=None, cancel_event=None, should_stop=None, on_loop_start=None, on_step_start=None, on_step_finish=None, on_retry=None, guard=None) -> MacroResult` | Run |
| `run(steps=None, **kwargs)` | Alias of `execute` |
| `capture(force=False)` | Current screenshot (cached) |
| `cancel(reason="cancelled by caller")` | Cooperative cancellation |
| `reset_cancel()` | Clear cancellation |
| `cancelled` | Property |

`MacroStep` fields: `index`, `name`, `input`, `condition`, `timeout`,
`retries`, `retry_delay`, `on_error`, `after`, `set_variables`, `raw`.

Per-step JSON keys: `name`, `input`, `condition`/`if`/`when`, `timeout`,
`retries`, `retry_delay`, `retry` (`{"times": n, "delay": s}` or int),
`on_error`/`on_failure`, `after`, `set`.

`MacroResult` fields: `status` (`completed`, `failed`, `timeout`,
`cancelled`), `steps` (`list[StepRecord]`), `started_at`, `finished_at`,
`elapsed`, `error`, `variables`, `loop`, `total_steps`; properties `ok`,
`counts`, `to_dict()`.

Image steps: `wait_for`, `wait_gone`, `click_image` with input `image`
(required), `timeout`, `threshold`, `region`, and for `click_image` also
`action`, `offset`, `text`. In dry-run they are skipped without capture.

### 5.2 `RuleEngine`

```python
from automation import RuleEngine

engine = RuleEngine(
    computer: ComputerInterface,
    locator: LocatorInterface | None = None,
    *,
    base_dir=None,
    poll=0.1,
    timeout=600.0,
    max_actions=10000,
    unknown_after=None,
    on_unknown=None,
    dry_run=False,
    pause_timeout=None,
    pause_detector=None,
    on_pause=None,
    on_pause_timeout="stop",
    on_error="stop",
    variables=None,
    sleep=time.sleep,
    clock=time.monotonic,
    logger=None,
    event_bus=None,
)
```

| Method | Description |
|---|---|
| `load_rules(source, *, base_dir=None) -> RuleSet` | Load path/mapping |
| `run(rules=None, *, poll=None, timeout=None, max_actions=None, unknown_after=<unset>, on_unknown=<unset>, dry_run=None, cancel_event=None, should_stop=None, on_fire=None, log=None) -> RuleEngineResult` | Main loop |
| `add_rule(rule, *, index=None) -> Rule` | Add a rule |
| `evaluate(rule, screenshot=None, *, dry_run=None) -> ConditionResult` | Evaluate one rule |
| `fire(rule, evaluation=None, screenshot=None, *, dry_run=None, cancel_event=None, should_stop=None) -> RuleExecution` | Fire one rule |
| `pause(reason="manual", *, timeout=None)` | Request pause |
| `resume()` | Resume from pause |
| `cancel(reason=...)` | Cancel loop |
| `reset_cancel()` | Clear cancellation |
| `state`, `is_paused`, `pause_reason` | Status properties |

Rule JSON keys: `name`, `image`/`template`, `condition`/`when`, `threshold`,
`region`, `scale`, `actions`, `cooldown`, `max_times`, `once`, `after`,
`pause_on`, `pause_timeout`, `on_pause_timeout`.

Top-level rule-file keys: `version`, `screen`, `goal`/`task`, `rules`,
`stop_when`, `idle`, `unknown_after`.

Action entries in rules: `name`, `input`, `at` (`"match"` clicks the match
center), `offset` (`[dx, dy]`), `after`.

`RuleEngineResult.status`: `stopped`, `timeout`, `max_actions`,
`unknown_screen`, `assist_limit`, `pause_timeout`, `cancelled`, `error`.

### 5.3 Conditions (`automation.conditions`)

`build_condition(spec)` accepts:

```python
True / False
"variable_name"                                 # truthiness
{"image": "ok.png", "threshold": 0.9, ...}      # image present
{"image": "tip.png", "present": False}          # image absent
{"type": "variable", "name": "count", "op": ">=", "value": 3}
{"type": "all", "conditions": [...]}            # all / and
{"type": "any", "conditions": [...]}            # any / or
{"type": "not", "condition": {...}}
{"type": "callable", "fn": callable}
callable                                        # CallableCondition
```

Classes: `Condition`, `ConditionContext`, `ConditionResult`,
`ConstantCondition`, `ImageCondition`, `VariableCondition`, `AllCondition`,
`AnyCondition`, `NotCondition`, `CallableCondition`.

### 5.4 Action dispatcher

`automation.actions.ActionDispatcher(computer, dry_run=False, sleep=time.sleep)`
maps the legacy 17-action vocabulary to `ComputerInterface`. Helpers:
`describe(name, input)`, `scale_input`, `scale_region`, `anchor_box`,
`render_arguments`, `lookup_variable`.

Supported names: `left_click`, `right_click`, `middle_click`, `double_click`,
`triple_click`, `left_click_drag`, `mouse_move`, `left_mouse_down`,
`left_mouse_up`, `cursor_position`, `scroll`, `type`, `key`, `hold_key`,
`wait`, `screenshot`, `zoom`, plus the three image steps.

---

## 6. `plugins` and `runtime`

### 6.1 Authoring (`plugins.base`, `plugins.manifest`)

```python
from plugins.base import BasePlugin, PluginTool
from plugins.manifest import Manifest, load_manifest

class MyPlugin(BasePlugin):
    def __init__(self, manifest=None):
        super().__init__(manifest or Manifest.from_file("manifest.json"))
        self.add_tool(PluginTool(
            name="greet",
            description="Return a greeting.",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
            handler=lambda name: f"Hello, {name}!",
            read_only=True,
        ))
```

`BasePlugin` methods: `add_tool`, `get_tool`, `list_tools`, `tool_names`,
`call_tool(name, arguments, *, raise_errors=False)`, `tool(...)` decorator,
`require_computer()`, `require_locator()`, lifecycle hooks `on_install`,
`on_enable`, `on_disable`, `on_uninstall`, and `installed`/`enabled`/`state`
properties.

`PluginTool(name, description="", parameters={}, handler=None,
read_only=False)` validates a JSON-schema subset: `type`, `properties`,
`required`, `additionalProperties`, `items`, `enum`, `minimum`, `maximum`,
`minLength`, `maxLength`. `invoke(arguments, *, raise_errors=False)` returns
`ToolResult`; exceptions become `is_error=True` unless `raise_errors=True`.

`Manifest` fields (from `manifest.json`): `name`, `version`, `description`,
`entrypoint`, `dependencies`, `min_core_version`, `api_version`, `author`,
`capabilities`, `metadata`. `load_manifest(directory)` raises `PluginError`
on invalid input; `validate_manifest(...)` returns problem strings.

### 6.2 `PluginRegistry` (`runtime.plugin_registry`)

```python
from runtime.plugin_registry import PluginRegistry

registry = PluginRegistry(
    *, event_bus=None, resolver=None, plugins_dir=None, tool_registry=None,
)
```

Filesystem manager:

| Method | Description |
|---|---|
| `install_plugin(source, *, context=None, enable=False, replace=False, auto_install_dependencies=False, dependency_sources=None) -> PluginInfo` | Validate, copy, load, register |
| `enable_plugin(name) -> PluginInfo` | Register the plugin's tools |
| `disable_plugin(name) -> PluginInfo` | Unregister tools, keep files |
| `uninstall_plugin(name, *, remove_files=True) -> PluginInfo` | Full removal |
| `list_plugins() -> list[PluginInfo]` | Installed plugins |
| `get_plugin_info(name) -> PluginInfo` | One plugin |
| `install_all(context=None)`, `enable_all()`, `disable_all()` | Batch operations |
| `check_dependencies(available=None) -> list[str]` | Dependency issues |

In-process registry methods: `register`, `get`, `require`, `try_get`,
`contains`, `unregister`, `clear`, `items`, `values`.
Lifecycle methods: `install(key, context)`, `enable(key)`, `disable(key)`,
`uninstall(key)`.

`PluginInfo` fields: `name`, `version`, `description`, `state`, `installed_at`,
`directory`, `source`, `entrypoint`, `dependencies`, `min_core_version`,
`api_version`, `capabilities`, `tools`, `error`, `verification_status`,
`metadata`.

### 6.3 Registries

```python
from runtime.computer_registry import ComputerRegistry, ComputerBackend
from runtime.locator_registry import LocatorRegistry, LocatorBackend
from runtime import computer_registry, locator_registry

registry = ComputerRegistry()
registry.register(ComputerBackend(
    name="windows", factory=WindowsComputer,
    platforms=("windows",), priority=30,
))
pc = registry.create("windows", max_edge=1280)
computer_registry.create("auto")
```

`ComputerBackend` fields: `name`, `factory`, `platforms`, `priority`,
`executor_factory`, `configure_input`, `failsafe_exception`, `metadata`.
`LocatorBackend` fields: `name`, `factory`, `platforms`, `priority`,
`metadata`.

`Registry` methods: `register`, `get`, `require`, `try_get`, `contains`,
`unregister`, `clear`, `items`, `keys`, `values`, `metadata`.
`ComputerRegistry` additionally exposes `list_backends()` and `create()`.

### 6.4 Storage

```python
from runtime.storage import LocalFileStorage

storage = LocalFileStorage(".vision_computer")
storage.write_json("state.json", {"ok": True})
storage.read_json("state.json")
storage.write_text / read_text / write_bytes / read_bytes
storage.exists / list / delete
```

Paths are sandboxed under the root; traversal outside it is rejected.

### 6.5 Dependency resolver

```python
from runtime import (
    check_plugin_dependencies, check_version_conflict, resolve_dependencies,
    compare_versions, parse_version, satisfies, validate_spec,
)
```

`DependencyCheck` and `DependencyResolution` results carry `ok`, `issues` and
`to_dict()`.

---

## 7. `computer_tools` and the server

### 7.1 `ComputerTools`

```python
from computer_tools import ComputerTools

tools = ComputerTools(
    screen=None, *, coord_mode="pixel", template_dir="templates",
    max_edge=1280, read_only=False, allowed=None, delay=0.4, dry_run=False,
    max_actions_per_min=300, audit=None, log_text=False,
    window_manager="auto", lock_window=None, locator=None,
)
```

| Method | Description |
|---|---|
| `specs() -> list[ToolSpec]` | Active tools after read-only/allowlist filtering |
| `call(name, arguments=None) -> ToolResult` | Execute a tool; never raises |
| `resume()` | Clear emergency stop |
| `cancel()` | Cancel long-running tools |

Provider serialization:

```python
from computer_tools import to_provider_tools, result_to_mcp, result_to_anthropic
to_provider_tools(specs, "mcp" | "openai" | "openai-responses" | "anthropic" | "gemini")
```

### 7.2 The 21 tools

| Tool | Read-only | Required arguments |
|---|---|---|
| `screenshot` | yes | — (optional `window`) |
| `zoom` | yes | `x0`, `y0`, `x1`, `y1` |
| `click` | no | `x`, `y` (optional `button`, `count`, `hold_keys`) |
| `drag` | no | `x1`, `y1`, `x2`, `y2` |
| `path` | no | `points` (optional `duration_ms`) |
| `move` | no | `x`, `y` |
| `scroll` | no | `direction` (optional `amount`, `x`, `y`) |
| `type_text` | no | `text` |
| `press_key` | no | `keys` (optional `repeat`) |
| `wait` | yes | — (optional `seconds`) |
| `cursor_position` | yes | — |
| `save_template` | yes | `name`, `x0`, `y0`, `x1`, `y1` |
| `list_templates` | yes | — |
| `find_image` | yes | `template` |
| `wait_for_image` | yes | `template` |
| `click_image` | no | `template` |
| `click_text` | no | `text` (optional `region`, `threshold`) |
| `run_rules` | no | `rules` |
| `run_command` | no | `command` (optional `timeout_ms`, `cwd`) |
| `list_windows` | yes | — |
| `focus_window` | no | `window` |

### 7.3 Server CLI and HTTP

```bash
python computer_server.py [--stdio | --http [HOST:]PORT]
                          [--list-tools FORMAT] [--call TOOL --args JSON]
```

HTTP endpoints: `POST /mcp`, `GET /tools`, `POST /call/<tool>`, `POST /call`,
`GET /openapi.json`, `GET /health`, `GET /screenshot.jpg`, `POST /resume`.

Auth: `Authorization: Bearer <token>`; token from `--token` or
`COMPUTER_TOKEN`. `--no-auth` only for loopback. `--allow-remote` is required
to bind a non-loopback interface. Browser requests are subject to Host/Origin
checks (`--allowed-host`, `--allowed-origin`).

`SERVER_VERSION = "1.0.0"`, `SERVER_NAME = "vision-computer"`.

---

## 8. Unified CLI (`vision_computer_cli`)

```python
from vision_computer_cli import main

main(["--version"])
main(["tools", "mcp"])
main(["serve", "--list-tools", "mcp"])
main(["macro", "examples/macro_example.json", "--dry-run"])
```

Commands: `serve`, `agent`, `macro`, `rule`, `tools`, `doctor`, `version`.
Delegated commands forward all remaining arguments unchanged to the classic
script's `main()`.

---

## 9. Compatibility guarantees for 0.1.x

- The 18 tool names, schemas and read-only flags are frozen (Phase 1 contract
  hash `9c06c0bd…`).
- Existing CLIs (`computer_server.py`, `vision_agent.py`, `macro_runner.py`,
  `rule_runner.py`) keep their flags and output.
- Existing imports (`computer_core`, `computer_tools`, `computer_server`,
  `vision_agent`, `macro_runner`, `rule_runner`) remain valid.
- Additive keywords/methods are allowed; removals are a breaking change and
  require a version bump.
