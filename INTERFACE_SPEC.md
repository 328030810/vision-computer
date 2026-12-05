# Interface Specification — Vision Computer

**Status:** Phase 1 complete (2026-12-05)
**Scope:** every port, data model, registry, and error contract introduced in Phase 1.
**Source of truth:** `interfaces/`, `core/`, and `runtime/`. If this document and the code disagree, the code wins; report the discrepancy.

---

## 0. Conventions

### 0.1 Coordinate spaces

| Space | Meaning |
|---|---|
| **Screenshot pixel** (`screenshot_pixel`) | Pixels in the latest scaled screenshot. Origin top-left, x right, y down. This is the default for the 18 tools and for `ComputerInterface` action methods. |
| **Screen pixel** (`screen_pixel`) | Physical/logical desktop coordinates used by the platform backend. |
| **Normalized 1000** (`norm1000`) | Coordinates in `[0, 1000]` on both axes. Only the tool layer converts to/from this space; ports never see it. |

`Screenshot.version` increases on each capture. `LocateResult.screenshot_version`
echoes the version supplied to the Locator, so callers can detect stale matches.

### 0.2 Lifecycle-aware errors

All new errors derive from `core.errors.VisionComputerError` and expose
`code`, `message`, `details`, `to_dict()`. Legacy names (`ToolError`,
`WindowError`, `MatchError`) are the same classes re-exported at their old
paths, so existing `except` clauses keep working.

### 0.3 Images and templates are opaque

Ports do not import Pillow or NumPy. An image is `Any`; the default desktop
adapter uses PIL images internally. A template may be:

- a path (`str`/`os.PathLike`) to a PNG,
- a bare template name resolved against the Locator's template directory,
- an image object,
- a `(image, recorded_size)` pair as returned by `load_template`.

---

## 1. `ComputerInterface`

**Module:** `interfaces/computer.py`
**Purpose:** the *act* port — capture pixels and perform input.

```python
class ComputerInterface(ABC):
    ...
```

### 1.1 Properties

| Member | Type | Description | Errors |
|---|---|---|---|
| `name` | `str` | Human-readable backend name, e.g. `"windows desktop"`. | — |
| `platform` | `str` | `"windows"`, `"macos"`, `"linux"`, ... | — |
| `device` | `Device` | Device description (screens, capabilities, metadata). | — |
| `connected` | `bool` | `True` only in `LifecycleState.READY`. | — |

### 1.2 Lifecycle methods

#### `connect() -> None`

Establish the backend (DPI awareness, permissions, session). Must be idempotent;
calling it while already READY is a no-op.

| Raises | When |
|---|---|
| `LifecycleError` | Called while `CONNECTING` or `DISCONNECTING`. |
| `ComputerConnectionError` | Backend setup fails; the lifecycle becomes `FAILED`. |

#### `disconnect() -> None`

Release backend resources. Idempotent; a no-op from `CREATED`/`STOPPED`.

| Raises | When |
|---|---|
| `LifecycleError` | Called while `CONNECTING`. |
| `ComputerConnectionError` | Backend teardown fails; lifecycle becomes `FAILED`. |

#### `__enter__() -> ComputerInterface` / `__exit__(...) -> None`

Context-manager sugar for `connect()` / `disconnect()`.

### 1.3 Capture

#### `get_screenshot(*, region=None, save_path=None) -> Screenshot`

Capture the current view.

| Parameter | Type | Default | Meaning |
|---|---|---|---|
| `region` | `tuple[float, float, float, float] \| None` | `None` | `(x0, y0, x1, y1)` in screen coordinates; `None` keeps the backend's current view. |
| `save_path` | `str \| None` | `None` | Optional path to persist the frame. |

**Returns:** `core.models.Screenshot` with `image`, `width`, `height`,
`version`, `captured_at`, `coordinate_space`, `region`, `device_id`, `metadata`.
Backends auto-connect first if needed.

| Raises | When |
|---|---|
| `ComputerConnectionError` | The backend cannot be initialized. |
| `ComputerError` | Capture fails (permissions, display unavailable, ...). |

The desktop adapter emits `Events.SCREENSHOT_CAPTURED`.

### 1.4 Pointer methods

All coordinates are **screenshot pixels** of the latest screenshot. All return
`ActionResult`; `BaseComputer` converts backend exceptions into
`ActionResult(ok=False, error="Type: message")` instead of raising.

#### `click(x, y, *, button="left", count=1, hold_keys=None) -> ActionResult`

| Parameter | Type | Default | Meaning |
|---|---|---|---|
| `x`, `y` | `float` | — | Target point. |
| `button` | `str` | `"left"` | `left`, `right`, or `middle`. |
| `count` | `int` | `1` | 1, 2, or 3. Right/middle support only `count=1`. |
| `hold_keys` | `str \| None` | `None` | Optional modifiers, e.g. `"ctrl+shift"`. |

#### `double_click(x, y, *, button="left", hold_keys=None) -> ActionResult`

Move and double-click. The desktop adapter supports the left button only.

#### `move(x, y) -> ActionResult`

Move the pointer without clicking (hover).

#### `drag(start, end, *, button="left", hold_keys=None) -> ActionResult`

`start`/`end` are `(x, y)` pairs. Press `button` at `start`, drag to `end`,
release.

### 1.5 Keyboard methods

#### `type_text(text: str) -> ActionResult`

Type at the current keyboard focus. Non-ASCII text is pasted via the clipboard
by the desktop adapter.

#### `press_key(keys: str, *, repeat: int = 1) -> ActionResult`

Press a key or combination (`"enter"`, `"ctrl+c"`). The desktop adapter repeats
1–100 times.

### 1.6 Wheel

#### `scroll(direction, amount=3, *, x=None, y=None, hold_keys=None) -> ActionResult`

| Parameter | Type | Default | Meaning |
|---|---|---|---|
| `direction` | `str` | — | `up`, `down`, `left`, `right`. Unknown directions produce a failed result. |
| `amount` | `int` | `3` | Wheel clicks; clamped to `>= 1` by the desktop adapter. |
| `x`, `y` | `float \| None` | `None` | Optional point to scroll at. |
| `hold_keys` | `str \| None` | `None` | Optional modifiers. |

### 1.7 Capabilities / convenience

#### `get_capabilities() -> list[Capability]`

Return advertised capabilities. Desktop backends advertise
`screenshot`, `pointer`, `keyboard`, `clipboard`, and (platform classes)
`window`.

#### `supports(capability: str) -> bool`

`True` if a matching capability is present with `supported=True`.

#### `execute(action: Action) -> ActionResult`

Dispatch a high-level action by name to `click`/`double_click`/`move`/`drag`/
`type_text`/`press_key`/`scroll`. Unknown names return a failed result.

---

## 2. `LocatorInterface`

**Module:** `interfaces/locator.py`
**Purpose:** the *where* port — locate a visual target in a screenshot.

```python
class LocatorInterface(ABC):
    ...
```

### 2.1 Properties

| Member | Type | Description |
|---|---|---|
| `name` | `str` | Locator name, e.g. `"image"`. |
| `method` | `str` | Algorithm identifier reported in results, e.g. `"template_match"`. |
| `lifecycle` | `Lifecycle \| None` | Optional lifecycle. `BaseLocator` supplies one initialized to READY; stateless implementations may return `None`. |

### 2.2 `locate(...) -> LocateResult`

```python
locate(image, template, *, threshold=0.85, region=None, scale=None,
       screenshot_version=None) -> LocateResult
```

| Parameter | Type | Default | Meaning |
|---|---|---|---|
| `image` | `Any` | — | An image or a `Screenshot`. If a `Screenshot`, its `version` is used when `screenshot_version` is `None`. |
| `template` | `Any` | — | Path, bare name, image, or `(image, recorded_size)` pair. |
| `threshold` | `float` | `0.85` | Minimum confidence for `found=True`. |
| `region` | `tuple[float,float,float,float] \| None` | `None` | Search region `(x0, y0, x1, y1)` in image pixels. |
| `scale` | `tuple[float,float] \| float \| None` | `None` | Template scale. `None` means derive from the template's recorded size when available; otherwise `1.0`. |
| `screenshot_version` | `int \| None` | `None` | Version echoed in the result. |

**Returns:** `LocateResult`; never `None`. `found` is false below the threshold,
but `confidence` and `bbox` still describe the best match. A template larger
than the search area yields `confidence=-1`, `found=False`.

| Raises | When |
|---|---|
| `LocatorError` / `MatchError` | Missing/invalid template, no matching backend, invalid/too-small region, flat template. |

### 2.3 `locate_all(...) -> list[LocateResult]`

```python
locate_all(image, template, *, threshold=0.85, region=None, scale=None,
           max_results=10, screenshot_version=None) -> list[LocateResult]
```

Returns up to `max_results` matches, best first, with overlapping duplicates
suppressed. Returns `[]` when nothing crosses the threshold. Parameters are as
in `locate`.

### 2.4 `wait_until(...) -> WaitResult`

```python
wait_until(capture, template, *, timeout=10.0, threshold=0.85, region=None,
           scale=None, present=True, poll=0.1, screenshot_version=None,
           should_stop=None) -> WaitResult
```

| Parameter | Type | Default | Meaning |
|---|---|---|---|
| `capture` | `Callable[[], Any]` | — | Returns an image or `Screenshot`. Invoked at least once. |
| `present` | `bool` | `True` | Wait for appearance (`True`) or disappearance (`False`). |
| `timeout` | `float` | `10.0` | Maximum wall-clock seconds. |
| `poll` | `float` | `0.1` | Seconds between captures. |
| `should_stop` | `Callable[[], bool] \| None` | `None` | Cancellation predicate, checked after each match (matching the legacy `_wait_img` order). |

**Returns:** `WaitResult(matched, result, attempts, elapsed, present, stopped)`.
`result` is always the most recent `LocateResult`. `stopped=True` means
cancellation rather than timeout.

### 2.5 `verify(...) -> VerifyResult`

```python
verify(image, template, *, threshold=0.85, region=None, scale=None,
       screenshot_version=None, expected_present=True) -> VerifyResult
```

Returns `VerifyResult(ok, result, expected_present, threshold, message)`.
`ok` is `result.found == expected_present`. A boolean mismatch does not raise;
invalid input/backend errors do.

### 2.6 Optional helpers

#### `load_template(path, default_recorded_size=None) -> (image, recorded_size)`

Load a template and its recorded screenshot size. `ImageLocator` implements
this and preserves PNG `screen` metadata. Implementations without template
storage raise `NotImplementedError`.

#### `get_capabilities() -> list[Capability]`

Defaults to a `template_location` capability carrying the method name.

### 2.7 `BaseLocator` additions

`locator.base.BaseLocator` adds:

| Member | Description |
|---|---|
| `lifecycle` | Independent `Lifecycle`, initialized READY. |
| `available` | `True` when the lifecycle is READY. |
| `activate()` | STOPPED → CONNECTING → READY. |
| `deactivate()` | READY → DISCONNECTING → STOPPED. |

### 2.8 `ImageLocator` specifics

- `method` = `"template_match"`.
- `locate` returns `bbox = (cx - w/2, cy - h/2, w, h)`, with `template_size`
  and the effective `scale`.
- `locate_all` masks each accepted match (expanded by 2 px) with the template's
  mean grey and repeats.
- `template_path(name)` accepts `"ok"` or `"ok.png"`, rejects path separators.
- `save_template(name, image, recorded_size=None, *, overwrite=False)` writes a
  PNG with `screen` metadata and returns the path.

### 2.9 `RegionLocator` specifics

- `method` = `"region(<inner method>)"`.
- A default region and a call region are intersected.
- Non-overlapping regions raise `LocatorError`.
- `load_template` delegates to the inner locator.

---

## 3. `PluginInterface`

**Module:** `interfaces/plugin.py`

```python
class PluginInterface(ABC):
    ...
```

| Method | Signature | Returns | Errors |
|---|---|---|---|
| `get_manifest` | `() -> PluginManifest` | Static metadata. | `PluginError` if invalid. |
| `install` | `(context: PluginContext \| None = None) -> None` | Registers backends/tools, allocates resources. | Any exception is wrapped in `PluginError` by the registry; state → FAILED. |
| `enable` | `() -> None` | Activates plugin behaviour. | `PluginError` on failure; state → FAILED. |
| `disable` | `() -> None` | Deactivates without uninstalling. | `PluginError` on failure; state → FAILED. |
| `uninstall` | `() -> None` | Removes registrations/resources. | `PluginError` on failure; state → FAILED. |

Convenience: `name`, `version`, `validate() -> list[str]`.

### 3.1 `PluginManifest`

| Field | Type | Default | Notes |
|---|---|---|---|
| `name` | `str` | — | `[A-Za-z0-9][A-Za-z0-9_.-]{0,127}` |
| `version` | `str` | `"0.1.0"` | Numeric dotted version, optional `v`/suffix. |
| `api_version` | `str` | `"1.0"` | Major must match `PLUGIN_API_VERSION`. |
| `description`, `author` | `str` | `""` | Informational. |
| `dependencies` | `dict[str, str]` | `{}` | name → specifier (see §6.4). |
| `capabilities` | `list[str]` | `[]` | Capability names provided. |
| `entry_point` | `str \| None` | `None` | Optional import path. |
| `metadata` | `dict` | `{}` | Free-form. |

### 3.2 `PluginContext`

`config`, `computer_registry`, `locator_registry`, `plugin_registry`,
`event_bus`, `logger`, `storage`, `extra` — all optional.

---

## 4. `StorageInterface`

**Module:** `interfaces/storage.py`
**Purpose:** template/config persistence. Keys are relative, slash-separated
logical paths.

| Method | Signature | Returns | Errors |
|---|---|---|---|
| `backend_name` | property → `str` | Backend identifier. | — |
| `read_bytes` | `(key: str) -> bytes` | Raw data. | `StorageError` if missing/unreadable. |
| `write_bytes` | `(key: str, data: bytes, *, overwrite: bool = True) -> None` | — | `StorageError` on failure or existing key with `overwrite=False`. |
| `exists` | `(key: str) -> bool` | Existence. | — |
| `delete` | `(key: str) -> bool` | `True` if it existed. | `StorageError` on I/O failure. |
| `list` | `(prefix: str = "") -> list[str]` | Sorted keys. | — |
| `read_text` | `(key, *, encoding="utf-8") -> str` | Decoded text. | `StorageError`. |
| `write_text` | `(key, text, *, overwrite=True, encoding="utf-8") -> None` | — | `StorageError`. |
| `read_json` | `(key, default=None) -> Any` | Parsed JSON or default. | `StorageError` on invalid JSON. |
| `write_json` | `(key, value, *, overwrite=True, indent=2) -> None` | — | `StorageError`. |

`runtime.storage.LocalFileStorage` implements this with:
- keys sandboxed under a root (absolute paths and `..` rejected),
- atomic writes (`tempfile` + `os.replace`),
- `backend_name = "local"`.

---

## 5. Data models

**Module:** `core/models.py`

### 5.1 `BBox`

Immutable rectangle `(x, y, width, height)`; coerces numpy scalars to `float`.

| Member | Description |
|---|---|
| `BBox.from_xyxy(x0, y0, x1, y1)` | Normalizes ordering. |
| `BBox.from_size(x, y, w, h)` | Direct constructor. |
| `x0/y0/x1/y1`, `center`, `area` | Derived values. |
| `as_xyxy()`, `as_int_xyxy()`, `contains(x, y)`, `intersect(other)`, `to_dict()` | Utilities. |

`width < 0` or `height < 0` raises `ValueError`.

### 5.2 `CoordinateSpace`

`SCREENSHOT_PIXEL`, `SCREEN_PIXEL`, `NORMALIZED_1000`.
`CoordinateSpace.from_value(...)` accepts aliases (`pixel`, `screen`,
`norm1000`, ...).

### 5.3 `Capability` / `CapabilityName`

`Capability(name, supported=True, details={})`. Names include `screenshot`,
`pointer`, `keyboard`, `clipboard`, `window`, `multi_monitor`,
`template_location`, `plugins`, `storage`.

### 5.4 `Screen` (model) / `Device`

`Screen(id, width=0, height=0, scale=1.0, bounds=None, primary=True,
coordinate_space=SCREENSHOT_PIXEL, metadata={})`.

`Device(id, name="", platform="", kind="desktop", screens=[], capabilities=[],
metadata={})`; `primary_screen` returns the first primary screen.

### 5.5 `Screenshot`

`Screenshot(image=None, width=0, height=0, version=0, captured_at=now,
coordinate_space=SCREENSHOT_PIXEL, region=None, device_id=None,
mime="image/jpeg", metadata={})`.

- `width`/`height` are auto-filled from `image.size` when omitted.
- `image` is excluded from `repr` and is not in `to_dict()`.
- `version` is the capture counter used by Locator results.

### 5.6 `Action` / `ActionResult`

`Action(name, arguments={}, timestamp=now)`; `name` must be non-empty.
`Action.from_legacy(name, inputs)` wraps the 17 legacy actions.

`ActionResult(action, ok=True, output=None, error=None, duration_ms=0.0,
screenshot=None, metadata={})`; `to_dict()` is JSON-safe (non-primitive output
is repr'd).

### 5.7 `LocateResult`

| Field | Type | Meaning |
|---|---|---|
| `found` | `bool` | Confidence crossed the threshold. |
| `bbox` | `BBox` | Match rectangle in image coordinates. |
| `confidence` | `float` | Best score (`-1` when the template is larger than the search area). |
| `method` | `str` | Algorithm identifier. |
| `screenshot_version` | `int \| None` | Version of the searched screenshot. |
| `template_size` | `tuple[int,int]` | Width/height of the (scaled) template. |
| `scale` | `tuple[float,float]` | Effective scale. |
| `details` | `dict` | Implementation extras (e.g. backend name). |

`center` is `bbox.center`; `LocateResult.empty(method)` creates a not-found
result.

### 5.8 `WaitResult` / `VerifyResult`

`WaitResult(matched, result, attempts=0, elapsed=0.0, present=True,
stopped=False)`.

`VerifyResult(ok, result, expected_present=True, threshold=0.85, message="")`.

### 5.9 Legacy tool models

`ToolSpec(name, description, parameters, read_only=False)` and
`ToolResult(text="", images=[], is_error=False, data=None)` are defined here and
re-exported by `computer_tools.py`; field order and `to_dict()` shape are
unchanged.

---

## 6. Runtime registries

### 6.1 Generic `Registry`

**Module:** `runtime/registry.py`

| Method | Signature | Description |
|---|---|---|
| `register` | `(key, item, *, replace=False, metadata=None) -> item` | Duplicate keys raise `RegistryError`. |
| `unregister` | `(key) -> item` | Missing key raises `RegistryError`. |
| `get` | `(key, default=None, *, required=True) -> item` | Missing + required raises `RegistryError`; `required=False` returns default. |
| `try_get`, `require`, `contains`, `keys`, `values`, `items`, `metadata`, `clear` | — | Lookup/introspection. |

Thread-safe (`RLock`). Emits `registry.registered` / `registry.unregistered`.

### 6.2 `ComputerRegistry`

**Module:** `runtime/computer_registry.py`

| Method | Signature | Description |
|---|---|---|
| `register` | `(name_or_backend, factory=None, *, backend=None, platforms=(), priority=0, executor_factory=None, configure_input=None, failsafe_exception=None, metadata=None, replace=False) -> ComputerBackend` | Accepts a `ComputerBackend` or individual fields. |
| `resolve` | `(name=None, *, platform=None) -> ComputerBackend` | `None`/`"auto"` selects by `platform_family` (highest priority). Unknown name raises `RegistryError`. |
| `create` | `(name=None, *, platform=None, **kwargs) -> ComputerInterface` | Calls the backend factory. |
| `create_executor` | `(screen=None, *, backend=None, delay=0.0, dry_run=False, **kwargs)` | Uses the backend's executor factory. |
| `configure_input` | `(*, backend=None, **kwargs)` | Applies global input settings (fail-safe, pause). |
| `failsafe_exception` | `(*, backend=None) -> type[BaseException]` | Fail-safe exception type, or a never-raised sentinel. |
| `list_backends` | `() -> list[str]` | Registered names. |

`ComputerBackend` fields: `name`, `factory`, `platforms`, `priority`,
`executor_factory`, `configure_input`, `failsafe_exception`, `metadata`.

Built-ins:

| Name | Platforms | Priority |
|---|---|---|
| `windows` | `windows` | 30 |
| `macos` | `macos` | 20 |
| `linux` | `linux` | 10 |

### 6.3 `LocatorRegistry`

**Module:** `runtime/locator_registry.py`

| Method | Signature | Description |
|---|---|---|
| `register` | `(name_or_backend, factory=None, *, backend=None, platforms=(), priority=0, metadata=None, replace=False) -> LocatorBackend` | Duplicate keys raise `RegistryError`. |
| `resolve` | `(name=None, *, platform=None) -> LocatorBackend` | `"auto"` prefers `"image"`, then highest priority. |
| `create` | `(name=None, *, platform=None, **kwargs) -> LocatorInterface` | Calls the factory. |
| `list_locators` | `() -> list[str]` | Registered names. |

Built-ins: `image` (priority 100), `region` (priority 50).

### 6.4 `PluginRegistry`

**Module:** `runtime/plugin_registry.py`

| Method | Signature | Description |
|---|---|---|
| `register` | `(name=None, plugin=None, *, replace=False, metadata=None) -> PluginInterface` | Reads/validates `get_manifest()`. |
| `unregister` | `(key) -> PluginInterface` | Removes the record (no lifecycle call). |
| `get` | `(key, default=None, *, required=True) -> PluginInterface` | Returns the plugin. |
| `get_record` / `get_manifest` / `state` | `(key) -> ...` | State/manifest access. |
| `install` | `(key, context=None) -> PluginManifest` | Calls `plugin.install`; state → INSTALLED. |
| `enable` / `disable` | `(key) -> PluginManifest` | State transitions; require INSTALLED/ENABLED as appropriate. |
| `uninstall` | `(key) -> PluginManifest` | Calls `plugin.uninstall`; state → UNINSTALLED. |
| `check_dependencies` | `(available=None) -> list[str]` | Human-readable issues. |
| `resolve_order` | `() -> list[str]` | Dependency-first order; raises `DependencyError`/`DependencyCycleError`. |
| `install_all` / `enable_all` / `disable_all` | — | Bulk lifecycle helpers. |

`PluginState`: `REGISTERED`, `INSTALLED`, `ENABLED`, `DISABLED`, `UNINSTALLED`,
`FAILED`.

### 6.5 `DependencyResolver`

**Module:** `runtime/dependency_resolver.py`

| Function / method | Signature | Description |
|---|---|---|
| `parse_version` | `(version) -> tuple[int, ...]` | Invalid → `DependencyError`. |
| `compare_versions` | `(left, right) -> int` | `-1/0/1`; `1.2 == 1.2.0`. |
| `satisfies` | `(version, spec) -> bool` | Supports `*`, `==`, `=`, `!=`, `>`, `>=`, `<`, `<=`, `~=`, `^`, comma-separated conjunctions. |
| `DependencyResolver(available={})` | — | `available` maps dependency name → version. |
| `register_available` | `(name, version) -> None` | Adds an externally provided version. |
| `check_manifest` | `(manifest, *, available=None, manifests=None) -> list[str]` | Missing/unsatisfied requirements. |
| `check_all` | `(manifests) -> list[str]` | Duplicate names, conflicts, all manifests. |
| `find_version_conflicts` | `(manifests) -> list[str]` | Requirements that cannot share one version. |
| `resolve` | `(manifests) -> list[str]` | Dependency-first names; cycles raise `DependencyCycleError`. |
| `install_order` | `(manifests) -> list[PluginManifest]` | Same, returning manifests. |

Version spec examples:

| Spec | Means |
|---|---|
| `"*"` / `""` | Any version. |
| `"==1.2.3"` | Exactly 1.2.3 (1.2 and 1.2.0 are equal). |
| `">=1.0,<2.0"` | Conjunction. |
| `"~=1.4.2"` | `>=1.4.2, <1.5.0` |
| `"~=1.4"` | `>=1.4, <2.0` |
| `"^1.2.3"` | `>=1.2.3, <2.0.0` (semver caret) |

---

## 7. Error conditions

| Error | Module | Raised when |
|---|---|---|
| `ConfigurationError` | `core.errors` | Invalid/missing config, unknown keys, bad env values. |
| `RegistryError` | `core.errors` | Duplicate/missing registry key, unresolved backend. |
| `LifecycleError` | `core.errors` | Illegal state transition, connecting while disconnecting. |
| `ComputerError` | `core.errors` | Generic Computer failure. |
| `ComputerConnectionError` | `core.errors` | Connect/disconnect failure. |
| `UnsupportedCapabilityError` | `core.errors` | Reserved for capability enforcement. |
| `WindowError` | `core.errors` | Window not found/focus refused (legacy name preserved). |
| `LocatorError` | `core.errors` | Generic locator failure. |
| `MatchError` | `core.errors` | Template matching failure (legacy name preserved). |
| `TemplateNotFoundError` | `core.errors` | Reserved for template stores. |
| `ToolError` | `core.errors` | Recoverable, model-correctable tool error (legacy name preserved). |
| `PluginError` | `core.errors` | Plugin manifest/lifecycle failure. |
| `DependencyError` | `core.errors` | Missing/unsatisfied plugin dependency. |
| `DependencyCycleError` | `core.errors` | Dependency cycle. |
| `VersionConflictError` | `core.errors` | Incompatible versions of the same dependency. |
| `StorageError` | `core.errors` | Missing key, invalid key, I/O failure. |
| `CompatibilityError` | `core.errors` | Reserved for compatibility-layer failures. |

Legacy compatibility: `computer_tools.ToolError`, `computer_windows.WindowError`,
and `vision_match.MatchError` are aliases of the classes above, so their type
names and messages are unchanged.

---

## 8. Threading and timing contract

- Registries and lifecycles are thread-safe (`RLock`).
- `EventBus` is synchronous and invokes handlers outside its lock; handler
  exceptions are logged and isolated.
- `ComputerTools.call` remains serialized by its existing `RLock` (unchanged).
- `wait_until` polls at `poll` seconds and checks `should_stop` after each
  match; it always performs at least one capture.
- Action methods return structured failures rather than raising backend
  exceptions; connection failures still raise from `connect()`.
