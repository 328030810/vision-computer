# Architecture — Vision Computer

**Status:** Phase 1 complete (2026-12-05)
**Scope:** core architecture for Computer/Locator separation, registries, lifecycles, plugin management, and the compatibility layer.
**Companion documents:** `INTERFACE_SPEC.md`, `MIGRATION_REPORT.md`, `PHASE_1_REPORT.md`, and the Phase 0 reports.

---

## 1. Goals

Phase 1 establishes the structural seams needed to evolve Vision Computer without a rewrite:

1. **Computer and Locator are independent ports.**
   - A *Computer* captures pixels and performs pointer/keyboard actions.
   - A *Locator* answers where a visual target is on a screenshot.
   - Neither imports the other, and neither owns the other's lifecycle.
2. **Core does not depend on platform implementations, AI SDKs, or the MCP SDK.**
   `core/` is standard-library-only and mechanically verified.
3. **Platform backends are additive.**
   Windows, macOS, and Linux/X11 are adapters behind `ComputerInterface`; new
   platforms (Wayland, Android) can be added without editing core or tool code.
4. **Existing behaviour is preserved.**
   The 18 tools, HTTP/MCP contracts, CLI flags, JSON formats, action names, and
   every public symbol listed in `API_INVENTORY.md` continue to work through
   compatibility shims.
5. **Extension is explicit.**
   Computer backends, Locator implementations, and plugins register through
   independent registries; plugin dependencies and version conflicts are checked.

**Non-goals for Phase 1:** rewriting the tool layer, changing the Anthropic
agent loop, replacing the hand-rolled MCP implementation, adding Wayland/Android
adapters, or changing any public contract. Those remain later phases.

---

## 2. Layering and dependency rules

```
                    ┌─────────────────────────────────────────────┐
                    │ Entry points / compatibility shims          │
                    │ computer_server  vision_agent  macro_runner │
                    │ rule_runner  vision_match  computer_core    │
                    │ computer_windows  computer_tools  compat.py  │
                    └───────────────┬─────────────────────────────┘
                                    │
              ┌─────────────────────┼──────────────────────┐
              ▼                     ▼                      ▼
     ┌────────────────┐   ┌──────────────────┐   ┌──────────────────┐
     │ computer_tools │   │ computer/        │   │ locator/         │
     │ (tool façade)  │   │ adapters         │   │ adapters         │
     └───────┬────────┘   └────────┬─────────┘   └────────┬─────────┘
             │                     │                      │
             └──────────┬──────────┴──────────┬───────────┘
                        ▼                     ▼
                ┌───────────────┐     ┌────────────────┐
                │ runtime/      │     │ interfaces/    │
                │ registries,   │     │ ports (ABCs)   │
                │ resolver,     │     └───────┬────────┘
                │ storage       │             │
                └───────┬───────┘             │
                        └──────────┬──────────┘
                                   ▼
                           ┌───────────────┐
                           │ core/         │
                           │ stdlib only   │
                           └───────────────┘
```

### Dependency rules (enforced by `verify_phase1.py`)

| Layer | May import | Must not import |
|---|---|---|
| `core/` | Python standard library only | any third-party package, platform API, AI SDK, MCP SDK, adapter |
| `interfaces/` | `core`, standard library | adapters, third-party packages |
| `runtime/` | `core`, `interfaces`, `runtime`, standard library at module load | adapters/third-party at module load; adapters may be imported **inside functions** (composition hooks) |
| `computer/`, `locator/` | `core`, `interfaces`, third-party packages they adapt | each other's concrete implementations (Computer does not import Locator and vice versa) |
| `computer_tools.py` | `runtime`, `computer.window`, `local_engine`, `core` | direct `computer_core` / `vision_match` / `computer_windows` imports (lazy aliases only) |
| Entry points / shims | anything needed to preserve the old contract | — |

The core rule is simple: **arrows point inward**. `core/` knows nothing about
screens, templates, registries, plugins, or vendors.

---

## 3. Directory structure

```
VisionComputer/
├── core/                        # domain core — standard library only
│   ├── __init__.py              # public re-exports
│   ├── config.py                # Config dataclass, env loading, JSON persistence
│   ├── errors.py                # VisionComputerError hierarchy (legacy aliases)
│   ├── events.py                # Event, EventBus, Events, global bus
│   ├── lifecycle.py             # LifecycleState, Lifecycle state machine
│   ├── logging.py               # namespaced logging, JSON formatter
│   └── models.py                # Device, Screen, CoordinateSpace, Screenshot,
│                                # Action, ActionResult, Capability, BBox,
│                                # LocateResult, WaitResult, VerifyResult,
│                                # ToolSpec, ToolResult
├── interfaces/                  # abstract ports — core + stdlib only
│   ├── computer.py              # ComputerInterface
│   ├── locator.py               # LocatorInterface
│   ├── plugin.py                # PluginInterface, PluginManifest, PluginContext
│   └── storage.py               # StorageInterface
├── runtime/                     # registries and runtime services — stdlib only
│   ├── registry.py              # generic thread-safe Registry
│   ├── computer_registry.py     # ComputerBackend + ComputerRegistry
│   ├── locator_registry.py      # LocatorBackend + LocatorRegistry
│   ├── plugin_registry.py       # PluginRecord/PluginState + PluginRegistry
│   ├── dependency_resolver.py   # version specs, dependency order, conflicts
│   ├── storage.py               # LocalFileStorage (sandboxed filesystem)
│   └── __init__.py              # register_builtin_adapters(), bootstrap()
├── computer/                    # Computer adapters
│   ├── base.py                  # BaseComputer (lifecycle + action plumbing)
│   ├── desktop.py               # PyAutoGUIScreen / PyAutoGUIExecutor /
│   │                            # DesktopComputer (moved from computer_core)
│   ├── window.py                # WindowInfo / WindowManager / get_backend
│   ├── windows.py               # WinBackend + WindowsComputer
│   ├── macos.py                 # MacBackend + MacOSComputer
│   ├── linux.py                 # LinuxBackend + LinuxComputer
│   └── __init__.py              # get_computer(), register_backends()
├── locator/                     # Locator adapters
│   ├── base.py                  # BaseLocator (+ independent Lifecycle)
│   ├── image_locator.py         # template matching (moved from vision_match)
│   ├── region_locator.py        # region-constrained locator
│   └── __init__.py              # register_backends()
├── compat.py                    # deprecation-aware legacy symbol resolver
├── verify_phase1.py             # real-execution verification suite
│
├── computer_core.py             # compatibility shim -> computer.desktop
├── computer_windows.py          # compatibility shim -> computer.window/platforms
├── vision_match.py              # compatibility shim + pick/find CLI
├── computer_tools.py            # 18-tool façade, now registry-driven
├── computer_server.py           # unchanged MCP/HTTP/REST/CLI
├── local_engine.py              # unchanged rule engine
├── vision_agent.py              # unchanged Anthropic agent loop (Phase 4 scope)
├── macro_runner.py              # unchanged
├── rule_runner.py               # unchanged
└── computer_client.py           # unchanged
```

---

## 4. How Computer/Locator separation is achieved

### 4.1 Separate interfaces

`interfaces/computer.py` defines `ComputerInterface`:

- identity: `name`, `platform`, `device`, `connected`
- lifecycle: `connect`, `disconnect`, context manager
- capture: `get_screenshot`
- pointer: `click`, `double_click`, `move`, `drag`
- keyboard: `type_text`, `press_key`
- wheel: `scroll`
- capabilities: `get_capabilities`, `supports`

`interfaces/locator.py` defines `LocatorInterface`:

- `locate` → one structured `LocateResult`
- `locate_all` → multiple non-overlapping results
- `wait_until` → `WaitResult`
- `verify` → `VerifyResult`
- optional `lifecycle`, `load_template`, `get_capabilities`

The two interfaces share only `core.models` value objects (`BBox`,
`Screenshot`, `LocateResult`). There is no import edge between `computer/`
and `locator/`.

### 4.2 Separate registries

- `runtime.computer_registry.ComputerRegistry` stores `ComputerBackend`
  descriptors: factory, platform tuple, priority, executor factory, global
  input configurator, fail-safe exception type, metadata.
- `runtime.locator_registry.LocatorRegistry` stores `LocatorBackend`
  descriptors: factory, platform tuple, priority, metadata.
- Both subclass the generic thread-safe `runtime.registry.Registry`
  (`register`/`unregister`/`get`/`list`) and emit registry events.
- `runtime.register_builtin_adapters()` is the composition hook: it lazily
  imports the adapter packages and registers their built-ins. Importing
  `runtime` itself never imports `mss`, `pyautogui`, or Pillow.

`computer_tools.py` now obtains its default `Computer` and `Locator` through
these registries. Caller-supplied screens still receive the legacy executor
semantics through the registered executor factory.

### 4.3 Separate lifecycles

- **Computer:** every `BaseComputer` owns a `core.lifecycle.Lifecycle`
  (`CREATED → CONNECTING → READY → DISCONNECTING → STOPPED`, with `FAILED`).
  `connect()`/`disconnect()` are idempotent; illegal transitions raise
  `LifecycleError`. Actions auto-connect on first use and are returned as
  structured `ActionResult` values (never uncaught backend exceptions).
- **Locator:** every `BaseLocator` owns its own `Lifecycle`, initialized to
  `READY`, with `deactivate()`/`activate()` for stateful locators. Locators do
  not share or observe the Computer lifecycle.
- **Plugin:** `PluginRegistry` tracks `PluginState`
  (`REGISTERED → INSTALLED → ENABLED/DISABLED → UNINSTALLED`, with `FAILED`)
  and drives `install`/`enable`/`disable`/`uninstall` on the plugin.

### 4.4 Separate implementations

| Concern | Default implementation | File |
|---|---|---|
| Capture/input (desktop) | `PyAutoGUIScreen`, `PyAutoGUIExecutor`, `DesktopComputer` | `computer/desktop.py` |
| Windows Computer | `WindowsComputer` (+ `WinBackend`) | `computer/windows.py` |
| macOS Computer | `MacOSComputer` (+ `MacBackend`) | `computer/macos.py` |
| Linux X11 Computer | `LinuxComputer` (+ `LinuxBackend`) | `computer/linux.py` |
| Template location | `ImageLocator` | `locator/image_locator.py` |
| Region-constrained location | `RegionLocator` | `locator/region_locator.py` |

`DesktopComputer` is the adapter that maps interface verbs to the legacy
17-action executor. `ImageLocator` is the adapter that maps the locator
interface to the moved OpenCV/NumPy matcher. Neither knows about the other.

### 4.5 Plugin management

Plugins are third-party extensions that receive a `PluginContext` containing:

- `config`, `event_bus`, `logger`, `storage`
- `computer_registry`, `locator_registry`, `plugin_registry`

A plugin can therefore register a new Computer backend or Locator without
editing core, interfaces, or the tool layer. The registry checks plugin API
compatibility, resolves dependencies (including cycles and incompatible
version requirements), and installs plugins dependency-first.

### 4.6 What the tool layer does

The 18 tools are unchanged. Internally:

- Default Computer/executor creation goes through `ComputerRegistry`.
- Default Locator creation goes through `LocatorRegistry`.
- Template matching calls `LocatorInterface.locate` / `wait_until`.
- Window discovery still uses the neutral `computer.window` layer.
- The legacy `Screen`/`Executor` objects are retained because the 18 tools and
  the rule engine depend on their exact coordinate and timing semantics. They
  are now *created by the registered backend* rather than by a direct import.
  Moving the tool layer fully onto `ComputerInterface` is a later phase.

---

## 5. Module responsibilities

### `core/`

| Module | Responsibility |
|---|---|
| `models.py` | Value objects. No behaviour that touches a device. `Screenshot.image` is opaque; `BBox` coerces numpy scalars to floats so results are JSON-safe. |
| `errors.py` | One error hierarchy. Legacy names (`ToolError`, `WindowError`, `MatchError`) live here and are re-exported at their old paths. |
| `events.py` | Synchronous event bus with wildcard subscriptions, one-shot handlers, bounded history, and handler-failure isolation. |
| `lifecycle.py` | Validated state machine + listeners. Used by Computers, Locators, and plugin-adjacent components. |
| `logging.py` | `vision_computer` namespace, idempotent handler setup, JSON formatter. |
| `config.py` | `Config` dataclass, `VC_*` environment overrides, JSON load/save, strict validation, adapter-friendly kwargs views. |

### `interfaces/`

Abstract ports only. No implementations, no platform imports, no SDKs.

### `runtime/`

Registries, creation policies, plugin lifecycle, dependency resolution, and a
filesystem `StorageInterface` implementation. Adapter imports happen only
inside `register_builtin_adapters()`.

### `computer/`

- `base.py`: lifecycle, connection guard, action construction, event emission,
  structured failure handling.
- `desktop.py`: the moved legacy `Screen`/`Executor` implementation and the
  `DesktopComputer` adapter. Owns DPI setup, scroll units, modifier names, and
  the clipboard paste hotkey (platform-sensitive adapter concerns).
- `window.py`: platform-neutral window records/manager and lazy backend
  selection. `WindowManager.b` is preserved for the tool layer's window
  tracking (a known leak to remove in a later phase).
- `windows.py` / `macos.py` / `linux.py`: platform window backends moved
  verbatim, plus the platform `ComputerInterface` classes.

### `locator/`

- `base.py`: shared helpers and an independent lifecycle.
- `image_locator.py`: the moved matching algorithms (`_scores_cv2`,
  `_scores_numpy`, `match_template`, `parse_screen_info`, `load_template`,
  `wait_for_image`) plus the `ImageLocator` adapter. `locate_all` uses
  non-maximum suppression by masking each accepted match.
- `region_locator.py`: intersects a default region with per-call regions and
  delegates to an inner locator.

---

## 6. Lifecycles

### Computer

```
CREATED ──connect──► CONNECTING ──► READY ──disconnect──► DISCONNECTING ──► STOPPED
   │                      │            │                        │              │
   │                      ▼            ▼                        ▼              │
   └──────────────────► FAILED ◄───────┴────────────────────────┘              │
                          │                                                   │
                          └──────────────────connect──────────────────────────┘
```

- `connect()` and `disconnect()` are idempotent.
- `BaseComputer` auto-connects before the first capture/action.
- Backend errors become `ComputerConnectionError` (connection) or
  `ActionResult(ok=False)` (actions).
- Lifecycle changes emit `Events.COMPUTER_CONNECTED` / `COMPUTER_DISCONNECTED`.

### Locator

```
CONNECTING ──► READY ──deactivate──► DISCONNECTING ──► STOPPED
                 ▲                                      │
                 └──────────────activate────────────────┘
```

Locators are independent: deactivating a locator never touches a Computer and
vice versa.

### Plugin

```
REGISTERED ──install──► INSTALLED ──enable──► ENABLED ──disable──► DISABLED
     │                      │                    │                   │
     └──────────────────────┴────────uninstall───┴───────────────────┘
                            ▼
                       UNINSTALLED
```

Any failed operation records `FAILED` plus the error on the `PluginRecord` and
raises `PluginError` with the original exception chained.

---

## 7. Data flows

### Direct Computer use (new API)

```
get_computer() → connect() → get_screenshot() → Screenshot(version)
      → click()/type_text()/... → ActionResult(ok, output, error)
```

`Screenshot.version` increments on every capture. Locators echo the version in
`LocateResult.screenshot_version`, so callers can reject a match made against a
stale frame.

### Image tool flow (legacy 18-tool surface)

```
ComputerTools.t_find_image
  → _load_tpl (locator.load_template; PNG "screen" metadata preserved)
  → _capture_frame (legacy Screen.grab_resized + version wrapper)
  → locator.locate(...)
  → LocateResult(confidence, bbox, method, screenshot_version)
  → legacy text/data output (unchanged)
```

`wait_for_image` / `click_image` use `locator.wait_until`, which polls a capture
callable, honours cancellation, and returns the last match on timeout — the same
semantics as the old loop.

### Rule flow

`run_rules` and `local_engine` still operate on the legacy screen/executor pair
(the fast executor is created by the registered Computer backend). Template
matching in `local_engine` goes through the `vision_match` shim, whose
implementation is now `locator.image_locator`. Porting the rule engine to the
Locator port is a later phase.

---

## 8. Compatibility architecture

Three layers protect existing users:

1. **Root shims**
   - `computer_core.py` re-exports `Screen`, `Executor`, constants, dependency
     module handles, and adds `create_computer()`.
   - `computer_windows.py` re-exports `WindowInfo`, `WindowError`,
     `WindowManager`, `get_backend`, and lazily exposes the three backends.
   - `vision_match.py` re-exports every matching primitive and keeps the
     `pick` / `find` CLI.
   - `computer_tools.py` re-exports `ToolResult`, `ToolSpec`, `ToolError` from
     their new modules and lazily resolves `Screen`, `Executor`, `pyautogui`,
     and `vm` for code that reached those accidental aliases.
2. **No warnings on import**
   Normal entry points (`python computer_server.py`, `vision_agent.py`, ...)
   import the old modules silently. This preserves CLI output and
   `-W error::DeprecationWarning` users.
3. **`compat.py`**
   Callers who want a warning can use `compat.Screen`,
   `compat.resolve_legacy("computer_core.Screen")`, or
   `compat.import_legacy_module("computer_tools")`. Every access emits
   `DeprecationWarning` and maps to the new implementation.

The public contract is frozen by `verify_phase1.py`, including a SHA-256 hash of
the 16 environment-independent tool schemas across all provider formats.

---

## 9. Extension guide

### Add a Computer backend

```python
from computer.base import BaseComputer
from runtime.computer_registry import ComputerBackend, computer_registry

class MyComputer(BaseComputer):
    platform_name = "wayland"
    def _connect_impl(self): ...
    def _disconnect_impl(self): ...
    def get_screenshot(self, *, region=None, save_path=None): ...
    def _perform(self, action): ...

computer_registry.register(ComputerBackend(
    name="wayland", factory=MyComputer, platforms=("linux",), priority=5,
))
```

### Add a Locator

```python
from locator.base import BaseLocator
from runtime.locator_registry import LocatorBackend, locator_registry

class OcrLocator(BaseLocator):
    def __init__(self):
        super().__init__("ocr", "ocr")
    def locate(self, image, template, **kwargs): ...
    def locate_all(self, image, template, **kwargs): ...
    def wait_until(self, capture, template, **kwargs): ...
    def verify(self, image, template, **kwargs): ...

locator_registry.register(LocatorBackend("ocr", OcrLocator, priority=10))
```

### Add a plugin

```python
from interfaces.plugin import PluginInterface, PluginManifest

class MyPlugin(PluginInterface):
    def get_manifest(self):
        return PluginManifest("my-plugin", "1.0.0",
                              dependencies={"vision-computer-core": ">=1.0,<2.0"})
    def install(self, context=None):
        context.computer_registry.register(...)
    def enable(self): ...
    def disable(self): ...
    def uninstall(self): ...

plugin_registry.register(MyPlugin())
plugin_registry.resolver.register_available("vision-computer-core", "1.0.0")
plugin_registry.install_all(context)
```

---

## 10. Phase 1 boundaries

Still intentionally unchanged / deferred:

- `computer_tools.py` remains a large façade (~838 lines). Its dependencies are
  now registries, but the 18 tool definitions and handlers were not split.
- `computer_server.py`, `vision_agent.py`, `macro_runner.py`, `rule_runner.py`,
  `local_engine.py`, and `computer_client.py` are byte-for-byte unchanged.
- The Anthropic SDK remains a module-level dependency of `vision_agent.py`
  (Phase 4 scope).
- The rule engine still imports `vision_match` (now a shim) instead of the
  Locator port.
- The tool layer still uses `Screen`/`Executor` internally for exact legacy
  semantics; it does not yet drive every action through `ComputerInterface`.
- Wayland and Android adapters do not exist yet.
- `core.config`, `core.logging`, and `core.events` are wired into the new
  runtime components but not into the existing CLIs (to avoid changing output
  or defaults).
- No packaging or CI was added.

---

## 11. Verification

Run:

```
python verify_phase1.py
```

The suite performs 22 checks, including:

- static import audit of `core/`, `interfaces/`, and `runtime/`;
- abstract-method checks for all four ports;
- real image matching (`locate`, `locate_all`, `verify`, `wait_until`,
  region intersection) on generated images;
- real template PNG round-trip with `screen` metadata;
- real plugin install/enable/disable/uninstall;
- dependency ordering, cycles, and version conflicts;
- sandboxed filesystem storage;
- config/env/JSON round-trip;
- compat deprecation warnings;
- presence of all 114 API-inventory symbols and 23 `ComputerTools` methods;
- exact SHA-256 match of the 16 base tool contracts in all provider formats;
- fresh-subprocess import of all six required legacy modules;
- end-to-end `ComputerTools` image tools through the locator registry.

Result at Phase 1 completion: **22/22 passed**.
