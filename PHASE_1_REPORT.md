# Phase 1 Report — Core Architecture

**Project:** Vision Computer (`C:\Users\weiyi\Temp\VisionComputer`)
**Phase:** 1 — Core / Interfaces / Runtime / Computer / Locator architecture
**Date:** 2026-12-05
**Status:** **COMPLETE — awaiting approval. Phase 2 has not started.**
**Companion documents:** `ARCHITECTURE.md`, `INTERFACE_SPEC.md`, `MIGRATION_REPORT.md`, `verify_phase1.py`.

---

## 1. Executive summary

Phase 1 establishes the core architecture requested by the brief:

- A standard-library-only `core/` with configuration, logging, events, errors,
  models, and lifecycle.
- Four abstract ports in `interfaces/`: Computer, Locator, Plugin, Storage.
- Independent `runtime/` registries for Computers, Locators, and plugins, plus a
  dependency/version resolver and filesystem storage.
- Three platform Computer backends (`WindowsComputer`, `MacOSComputer`,
  `LinuxComputer`) implementing `ComputerInterface`, built on the desktop
  primitives moved out of `computer_core.py`.
- Two Locator implementations (`ImageLocator`, `RegionLocator`) implementing
  `LocatorInterface`, with the template matcher moved out of `vision_match.py`.
- A compatibility layer (`compat.py`) plus root shims that keep every existing
  import, CLI, tool schema, and JSON format working.
- A 22-check, real-execution verification suite.

**Every required check passes. No public API was removed. No tool definition
changed. All 6 required legacy modules import successfully.**

---

## 2. What was built (task mapping)

| Task | Deliverable | Status |
|---|---|---|
| 1. `core/` | `config.py`, `logging.py`, `events.py`, `errors.py`, `models.py`, `lifecycle.py` | Complete |
| 2. `interfaces/` | `computer.py`, `locator.py`, `plugin.py`, `storage.py` | Complete |
| 3. `runtime/` | `computer_registry.py`, `locator_registry.py`, `plugin_registry.py`, `dependency_resolver.py` (+ generic registry, storage) | Complete |
| 4. `computer/` | `__init__.py` exports `ComputerInterface`; `base.py` `BaseComputer`; `windows.py`/`macos.py`/`linux.py` backends implementing `ComputerInterface` | Complete |
| 5. `locator/` | `__init__.py`, `base.py` `BaseLocator`, `image_locator.py`, `region_locator.py` | Complete |
| 6. Compatibility layer | `compat.py` with warning-emitting legacy symbol resolution; old modules still work | Complete |
| 7. `computer_core.py` | Imports/delegates to `computer.desktop`/`ComputerInterface`; old API preserved | Complete |
| 8. `computer_tools.py` | Registry-based Computer/Locator selection; 18 tool definitions unchanged | Complete |
| 9. `ARCHITECTURE.md` | Structure, responsibilities, separation mechanism | Complete |
| 10. `INTERFACE_SPEC.md` | Every interface method, model, registry and error condition | Complete |
| Extras | `PHASE_1_REPORT.md`, `MIGRATION_REPORT.md`, `verify_phase1.py` | Complete |

---

## 3. Files created / modified

### 3.1 New packages (31 Python modules, ~6,059 lines)

| Package | Files | Lines | Contents |
|---|---|---:|---|
| `core/` | 7 | 1,560 | config, logging, events, errors, models, lifecycle |
| `interfaces/` | 5 | 611 | Computer, Locator, Plugin, Storage ports |
| `runtime/` | 7 | 1,067 | generic registry, 3 registries, resolver, storage, bootstrap |
| `computer/` | 7 | 1,315 | base, desktop primitives, window layer, 3 platform backends |
| `locator/` | 4 | 548 | base, image matcher/locator, region locator |
| root extras | 2 | 958 | `compat.py`, `verify_phase1.py` |

Exact file list:

```
core/__init__.py            core/config.py           core/errors.py
core/events.py              core/lifecycle.py        core/logging.py
core/models.py
interfaces/__init__.py      interfaces/computer.py   interfaces/locator.py
interfaces/plugin.py        interfaces/storage.py
runtime/__init__.py         runtime/registry.py      runtime/computer_registry.py
runtime/locator_registry.py runtime/plugin_registry.py
runtime/dependency_resolver.py runtime/storage.py
computer/__init__.py        computer/base.py         computer/desktop.py
computer/window.py          computer/windows.py      computer/macos.py
computer/linux.py
locator/__init__.py         locator/base.py          locator/image_locator.py
locator/region_locator.py
compat.py                   verify_phase1.py
```

### 3.2 Modified root files

| File | Before | After | Nature |
|---|---:|---:|---|
| `computer_core.py` | 392 | 65 | Implementation moved; shim re-exports all legacy names + new entry points |
| `computer_windows.py` | 300 | 46 | Backends moved; shim with lazy backend accessors |
| `vision_match.py` | 250 | 144 | Matcher moved; shim + unchanged `pick`/`find` CLI |
| `computer_tools.py` | 836 | 855 | Registry/locator wiring; models moved; 18 definitions untouched |

### 3.3 Intentionally untouched

`computer_server.py`, `vision_agent.py`, `local_engine.py`, `macro_runner.py`,
`rule_runner.py`, `computer_client.py`, all `examples/*`, `demo/*`,
`requirements.txt`, `requirements-agent.txt`, and the Phase 0 reports are
byte-identical to the baseline (six production files verified by SHA-256).

---

## 4. Architecture decisions

### AD-1 — Root-level packages, not a nested package

The requested directories (`core/`, `interfaces/`, `runtime/`, `computer/`,
`locator/`) live at the repository root, matching the task specification and
the existing flat import style. This avoids a `vision_computer.*` import-path
migration in Phase 1. Packaging can add a namespace later without moving code.

### AD-2 — ABCs instead of `typing.Protocol`

The ports are `abc.ABC` subclasses with explicit `@abstractmethod`s. This gives:

- immediate instantiation errors for incomplete backends,
- a mechanically checkable abstract-method list,
- a single inheritance path for `BaseComputer`/`BaseLocator`.

`Protocol` structural typing can be added later if third-party adapters need
duck-typed conformance without inheriting.

### AD-3 — Structured locator results, legacy errors preserved

`LocatorInterface` returns `LocateResult(found, bbox, confidence, method,
screenshot_version, ...)` instead of the old 5-tuple. The moved matcher still
raises `MatchError` (now a `LocatorError` subclass), so existing
`except MatchError` and tool error text remain identical.

### AD-4 — Registry descriptors with lazy adapter registration

`ComputerBackend` bundles more than a factory: platform tuple, priority,
executor factory, global input configurator, and fail-safe exception type. This
lets `computer_tools` avoid importing pyautogui directly while preserving the
exact legacy executor behavior. `register_builtin_adapters()` is the only
place that couples runtime to adapters, and it imports them lazily so
`import runtime` stays dependency-free.

### AD-5 — Independent Locator lifecycle

`BaseLocator` owns its own `Lifecycle`, separate from any Computer. It starts
READY (most locators are stateless) and supports `deactivate()`/`activate()`
for backends that can disappear. This satisfies the "Computer and Locator have
independent lifecycles" requirement without adding lifecycle methods to the
required Locator contract.

### AD-6 — Compatibility without import-time warnings

Root shims preserve old module paths silently. `compat.py` is an opt-in
warning layer: `compat.Screen`, `compat.resolve_legacy("computer_core.Screen")`,
and `compat.import_legacy_module("computer_tools")` emit `DeprecationWarning`.
This keeps normal CLI output clean and supports `python -W error`.

### AD-7 — Move implementations verbatim; parameterize only where required

`PyAutoGUIScreen` and `PyAutoGUIExecutor` are the old classes with only these
changes:

- a `version` counter on the screen (additive),
- keyword-only `scroll_unit`/`paste_hotkey` on the executor (additive; defaults
  reproduce the old platform behavior),
- `_paste` becomes an instance method to use the configured hotkey.

`WinBackend`, `MacBackend`, `LinuxBackend`, `WindowInfo`, `WindowManager`, and
the matching algorithms were moved without behavioral edits.

### AD-8 — Tool layer keeps legacy internals in Phase 1

`ComputerTools` still holds the legacy `Screen`/`Executor` pair because its 18
handlers and the rule engine depend on exact coordinate, timing, and error
semantics. What changed is *how they are obtained*: the default pair is created
by the registered Computer backend, and all matching goes through the injected
Locator. Full `ComputerInterface` adoption belongs to a later phase.

---

## 5. Compatibility verification

### 5.1 Required import command

```
python -c "import computer_core; import computer_tools; import computer_server; import vision_agent; import macro_runner; import rule_runner"
```

**Exit code 0.** Also verified in a fresh subprocess from the verifier.

### 5.2 Verification suite

```
python verify_phase1.py
```

**22/22 checks passed.** Checks:

1. core is standard-library only (static AST audit)
2. interfaces depend only on core/stdlib
3. runtime imports no adapters at module load
4. `computer_tools` uses registries, not legacy modules
5. interfaces define the required abstract methods
6. data models serialize to JSON
7. lifecycle transitions validated/observable
8. event bus isolates handler failures
9. computer registry selects/creates real backends
10. locator registry selects the image locator (incl. lifecycle)
11. image locator real matching end-to-end
12. template file persistence + metadata round-trip
13. plugin registry real lifecycle
14. dependency resolver versions/order/cycles
15. filesystem storage sandboxed/atomic
16. config env/JSON round-trip
17. logging JSON/idempotent
18. compat deprecation warnings
19. all 114 API-inventory symbols + 23 `ComputerTools` methods present
20. 18 tools and exact provider contract hash unchanged
21. `ComputerTools` image tools end-to-end through the locator registry
22. legacy modules import in a fresh subprocess

### 5.3 Frozen contracts

- Tool contract SHA-256 (16 base tools × 7 provider renderings):
  `9c06c0bdb1fa4da0775cd103a5433befbf02c7cd3e4754552e20075833e6afd1`
  — identical before and after.
- CLI help for `computer_server`, `vision_agent`, `macro_runner`,
  `rule_runner`: byte-identical.
- `vision_match --help`: identical text; only source line numbers in the
  pre-existing argparse traceback differ.
- All 18 tool names/descriptions/schemas/read-only flags: identical.
- No public symbol removed; a full baseline name diff found only unused
  module-level import side effects (`dataclass`, `shutil`, `os`, ...), which
  were never public API.

### 5.4 Runtime smoke checks

- `python computer_server.py --list-tools mcp` → 18 tools, exit 0.
- `python computer_server.py --call list_templates` → `[]`, exit 0.
- `python computer_server.py --dry-run --call click --args '{"x":10,"y":20}'`
  → `left_click at (10,20) done.`, exit 0 (no real input).
- `python -W error::DeprecationWarning -c "import computer_core; ..."` →
  passes with no warnings.

---

## 6. Known issues and honest limitations

1. **Real screen capture/input was not exercised in this environment.**
   This host's desktop session returns `ScreenShotError: BitBlt` from `mss`
   (the same failure the pre-refactor code would hit). Verification therefore
   uses real image files and a deterministic in-memory screen implementation,
   exercising the production tool/locator code paths without claiming a
   successful real screenshot. A real-desktop integration test is still needed.
2. **Window enumeration/focus not driven.** `WinBackend` initialises (so the
   default ComputerTools window manager is constructed), but `list_windows`
   and `focus` were not called. macOS/Linux backends remain best-effort and
   untested on hardware.
3. **`computer_tools.py` is still a large façade** (855 lines). Phase 1 moved
   its dependencies behind interfaces but did not split the 18 tool handlers;
   that is deliberate to keep the tool contract frozen.
4. **The rule engine still imports the `vision_match` shim** rather than the
   Locator port. The shim now resolves to `locator.image_locator`, so there is
   one implementation, but the engine is not yet port-based.
5. **`WindowManager.b` remains exposed** and is used by `ComputerTools._track`.
   Removing it requires a window-port cleanup.
6. **`vision_agent.py` still imports `anthropic` at module load** and
   `macro_runner`/`rule_runner` still inherit that coupling. Explicitly out of
   scope for Phase 1; Phase 4 work.
7. **`core.config`, `core.logging`, and `core.events` are not wired into the
   existing CLIs.** Wiring them would change output/default behavior; the new
   runtime components use them, and a composition root can adopt them later.
8. **No packaging or CI** was added (Phase 11 scope). `verify_phase1.py` uses
   `sys.stdlib_module_names`, so the verifier itself requires Python 3.10+;
   the production code retains its existing Python-version characteristics.
9. **Environment dependencies were installed locally.** `mss`,
   `opencv-python`, and `anthropic` were missing but declared in the project's
   requirements; they were installed into the environment to run the required
   import checks. No project dependency file changed.

---

## 7. Next steps (not started)

Phase 2 and later remain unstarted, pending approval. Recommended sequence:

1. **Tool-layer decomposition** (`computer_tools` → specs/validation/safety/
   templates/image-tools/rule-tools/service), using the frozen contract hash
   as the gate.
2. **Rule engine on ports** — replace `vision_match`/`Executor` with
   Locator/Computer injection.
3. **Full ComputerInterface adoption in the tool layer** — remove the remaining
   legacy `Screen`/`Executor` dependency while preserving timing/coordinates.
4. **Window port cleanup** — remove `WindowManager.b` access; add a window
   registry/capability model.
5. **Server split + ToolService port** — keep MCP/HTTP contracts identical.
6. **Agent/provider decoupling** — remove Anthropic from module-level local
   workflows; `vision_agent` becomes an adapter/CLI.
7. **Wayland + Android + multi-monitor adapters** behind the existing ports.
8. **Packaging, pinned requirements, CI, real-desktop integration tests.**

---

## 8. Approval gate

**Phase 1 stops here.** No Phase 2 work has been started.

Deliverables for review:

- `ARCHITECTURE.md`
- `INTERFACE_SPEC.md`
- `MIGRATION_REPORT.md`
- `PHASE_1_REPORT.md`
- `verify_phase1.py` (22/22 passing)

Awaiting approval to proceed.
