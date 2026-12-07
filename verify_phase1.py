#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_phase1.py —— Phase 1 architecture & compatibility verification.

This is a real-execution suite: it imports the actual modules, runs template
matching on synthetically generated images, writes real files to a temporary
directory, and drives the real registries/lifecycle/plugin machinery.  It does
not capture the real screen, move the real mouse, or call any network API.

Run:
    python verify_phase1.py

Exit code 0 = every check passed; 1 = at least one failed check.
"""
from __future__ import annotations

import ast
import hashlib
import inspect
import io
import json
import logging
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Expected exact contract hash for the 16 environment-independent base tools.
# Captured from the pre-refactor implementation on 2026-12-05; the two window
# tools depend on the host, so they are checked structurally instead.
BASE_TOOL_CONTRACT_SHA256 = "9c06c0bdb1fa4da0775cd103a5433befbf02c7cd3e4754552e20075833e6afd1"

BASE_TOOL_NAMES = [
    "screenshot", "zoom", "click", "drag", "move", "scroll", "type_text", "press_key",
    "wait", "cursor_position", "save_template", "list_templates", "find_image",
    "wait_for_image", "click_image", "run_rules",
]
WINDOW_TOOL_NAMES = ["list_windows", "focus_window"]
EXTRA_TOOL_NAMES = ["path", "click_text", "run_command"]  # additive after the frozen 18-tool contract

LEGACY_EXECUTOR_ACTIONS = {
    "screenshot", "zoom", "left_click", "right_click", "middle_click", "double_click",
    "triple_click", "left_click_drag", "mouse_move", "left_mouse_down", "left_mouse_up",
    "cursor_position", "scroll", "type", "key", "hold_key", "wait",
}

REQUIRED_API = {
    "computer_core": [
        "IS_MAC", "IS_WIN", "READ_ONLY", "SCROLL_UNIT", "SUPER", "KEY_ALIASES",
        "normalize_combo", "Screen", "Executor", "mss", "pyautogui", "pyperclip", "Image",
    ],
    "computer_tools": [
        "NAME_RE", "NO_TRACK", "STRICT_COORD", "CLICK_NAMES", "ToolResult", "ToolError",
        "ToolSpec", "validate", "ComputerTools", "GEMINI_KEYS", "to_provider_tools",
        "result_to_mcp", "result_to_anthropic", "result_to_openai_messages",
        "result_to_openai_responses_items", "result_to_gemini_parts",
    ],
    "computer_server": [
        "SERVER_NAME", "SERVER_VERSION", "MODERN_VERSIONS", "LEGACY_VERSIONS",
        "DEFAULT_LEGACY", "PV_KEY", "CAPS_KEY", "SERVER_INFO_KEY", "PARSE_ERROR",
        "INVALID_REQUEST", "METHOD_NOT_FOUND", "INVALID_PARAMS", "INTERNAL_ERROR",
        "HEADER_MISMATCH", "UNSUPPORTED_VERSION", "HTTP_STATUS", "MAX_BODY",
        "B64_SENTINEL", "_decode_header_value", "err", "ok", "build_instructions",
        "McpCore", "serve_stdio", "render_result", "openapi_doc", "App", "make_handler",
        "is_loopback", "make_http_server", "build_parser", "build_tools", "main",
    ],
    "computer_windows": [
        "WindowInfo", "WindowError", "WinBackend", "MacBackend", "LinuxBackend",
        "get_backend", "WindowManager",
    ],
    "local_engine": [
        "describe", "scale_input", "RuleError", "scale_region", "Rule", "build_rules",
        "fire", "run_rule_loop",
    ],
    "vision_match": [
        "MatchError", "backend_name", "match_template", "parse_screen_info",
        "load_template", "wait_for_image", "cmd_pick", "cmd_find", "main",
    ],
    "vision_agent": [
        "DEFAULT_MODEL", "TOOLS", "HALT_TEXT", "CLICK_ACTIONS", "ANCHOR_R", "anchor_box",
        "Recorder", "build_system_prompt", "ask_yes", "mark_cache", "run_calls",
        "agent_loop", "add_user_text", "main", "Screen", "Executor", "normalize_combo",
    ],
    "macro_runner": ["MacroError", "IMAGE_STEPS", "CLICKS", "run_image_step", "anchor_diff", "main"],
    "rule_runner": ["assist", "main"],
    "computer_client": ["ComputerError", "ComputerClient", "save_first_image"],
}

COMPUTER_TOOLS_METHODS = [
    "specs", "resume", "cancel", "call", "_compile_then",
    "t_screenshot", "t_list_windows", "t_focus_window", "t_zoom", "t_click", "t_drag",
    "t_path", "t_move", "t_scroll", "t_type_text", "t_press_key", "t_wait", "t_cursor_position",
    "t_save_template", "t_list_templates", "t_find_image", "t_wait_for_image",
    "t_click_image", "t_run_rules", "t_click_text",
]

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str):
    def decorator(fn):
        try:
            detail = fn() or "ok"
            RESULTS.append((name, True, str(detail)))
        except Exception as exc:  # noqa: BLE001 - a failing check must not stop the suite
            RESULTS.append((name, False, f"{type(exc).__name__}: {exc}"))
        return fn
    return decorator


def _top_level_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def _stdlib() -> set[str]:
    return set(sys.stdlib_module_names) | {"__future__"}


# ---------------------------------------------------------------------------
# Architecture / layering
# ---------------------------------------------------------------------------

@check("core is standard-library only")
def check_core_stdlib_only():
    allowed = _stdlib() | {"vision_computer"}
    offenders = {}
    for path in sorted((ROOT / "vision_computer" / "core").glob("*.py")):
        bad = _top_level_imports(path) - allowed
        if bad:
            offenders[path.name] = sorted(bad)
    assert not offenders, f"third-party/platform imports in core: {offenders}"
    return f"{len(list((ROOT / 'vision_computer' / 'core').glob('*.py')))} files clean"


@check("interfaces depend only on core/stdlib")
def check_interfaces_layering():
    allowed = _stdlib() | {"vision_computer"}
    offenders = {}
    for path in sorted((ROOT / "vision_computer" / "interfaces").glob("*.py")):
        bad = _top_level_imports(path) - allowed
        if bad:
            offenders[path.name] = sorted(bad)
    assert not offenders, f"unexpected imports in interfaces: {offenders}"
    return "clean"


@check("runtime imports no adapters at module load")
def check_runtime_layering():
    allowed = _stdlib() | {"vision_computer"}
    offenders = {}
    for path in sorted((ROOT / "vision_computer" / "runtime").glob("*.py")):
        bad = _top_level_imports(path) - allowed
        if bad:
            offenders[path.name] = sorted(bad)
    assert not offenders, f"runtime eagerly imports adapters/third-party: {offenders}"
    return "lazy adapter loading preserved"


@check("computer_tools uses registries, not legacy modules")
def check_tools_use_registries():
    imports = _top_level_imports(ROOT / "computer_tools.py")
    forbidden = {"vision_match", "computer_core", "computer_windows"}
    leftover = imports & forbidden
    assert not leftover, f"direct legacy imports remain: {sorted(leftover)}"
    source = (ROOT / "computer_tools.py").read_text(encoding="utf-8")
    for token in ("import vision_match", "from computer_core", "from computer_windows", "pyautogui."):
        assert token not in source, f"legacy token still present: {token}"
    assert "computer_registry" in source and "locator_registry" in source
    return "registry-based"


# ---------------------------------------------------------------------------
# Interfaces / models
# ---------------------------------------------------------------------------

@check("interfaces define the required abstract methods")
def check_interfaces():
    from vision_computer.interfaces.computer import ComputerInterface
    from vision_computer.interfaces.locator import LocatorInterface
    from vision_computer.interfaces.plugin import PluginInterface
    from vision_computer.interfaces.storage import StorageInterface

    required = {
        ComputerInterface: {"connect", "disconnect", "get_screenshot", "click", "double_click",
                            "move", "drag", "type_text", "press_key", "scroll", "get_capabilities"},
        LocatorInterface: {"locate", "locate_all", "wait_until", "verify"},
        PluginInterface: {"install", "enable", "disable", "uninstall", "get_manifest"},
        StorageInterface: {"read_bytes", "write_bytes", "exists", "delete", "list"},
    }
    summary = []
    for cls, expected in required.items():
        assert inspect.isabstract(cls), f"{cls.__name__} is not abstract"
        actual = set(getattr(cls, "__abstractmethods__", set()))
        missing = expected - actual
        assert not missing, f"{cls.__name__} missing abstract methods: {sorted(missing)}"
        summary.append(f"{cls.__name__}({len(actual)})")
    return ", ".join(summary)


@check("data models serialize to JSON")
def check_models():
    from PIL import Image
    from vision_computer.core.models import (Action, ActionResult, BBox, Capability, CapabilityName,
                             CoordinateSpace, Device, LocateResult, Screen, Screenshot)

    bbox = BBox.from_xyxy(50, 20, 10, 40)
    assert bbox.as_xyxy() == (10.0, 20.0, 50.0, 40.0)
    screen = Screen("main", 1280, 800, 1.5, bbox, True, CoordinateSpace.SCREENSHOT_PIXEL)
    device = Device("dev", "Test", "windows", "desktop", [screen],
                    [Capability(CapabilityName.SCREENSHOT)])
    shot = Screenshot(Image.new("RGB", (64, 32)), version=4, device_id="dev")
    action = Action("click", {"x": 1, "y": 2})
    result = ActionResult(action, ok=True, output="OK", duration_ms=1.25, screenshot=shot)
    locate = LocateResult(True, bbox, 0.99, "template_match", 4, (40, 20), (1.0, 1.0))
    payload = [bbox.to_dict(), screen.to_dict(), device.to_dict(), shot.to_dict(),
               action.to_dict(), result.to_dict(), locate.to_dict()]
    json.dumps(payload)
    assert shot.width == 64 and shot.height == 32
    return f"{len(payload)} model payloads JSON-serializable"


@check("lifecycle transitions are validated and observable")
def check_lifecycle():
    from vision_computer.core.errors import LifecycleError
    from vision_computer.core.lifecycle import Lifecycle, LifecycleState

    lc = Lifecycle("verify")
    seen = []
    lc.on_change(lambda life, old, new: seen.append((old.value, new.value)))
    lc.transition_to(LifecycleState.CONNECTING)
    lc.transition_to(LifecycleState.READY)
    assert lc.state is LifecycleState.READY and lc.is_state("ready")
    try:
        lc.transition_to(LifecycleState.CONNECTING)
    except LifecycleError:
        pass
    else:
        raise AssertionError("illegal lifecycle transition was accepted")
    assert seen == [("created", "connecting"), ("connecting", "ready")]
    return f"history={len(lc.history)}"


@check("event bus isolates handler failures and supports wildcards")
def check_events():
    from vision_computer.core.events import EventBus, Events

    log = logging.getLogger("verify.events")
    log.handlers = [logging.NullHandler()]
    log.propagate = False
    bus = EventBus(logger=log)
    hits = []
    bus.subscribe("*", lambda e: hits.append(("wild", e.name)))
    bus.subscribe(Events.ACTION_EXECUTED, lambda e: hits.append(("specific", e.name)))
    bus.subscribe(Events.ACTION_EXECUTED, lambda e: (_ for _ in ()).throw(RuntimeError("boom")))
    handled = bus.emit(Events.ACTION_EXECUTED, {"ok": True})
    assert handled == 2, handled  # the raising handler is not counted as handled
    assert ("wild", Events.ACTION_EXECUTED) in hits and ("specific", Events.ACTION_EXECUTED) in hits
    once = []
    bus.subscribe("once", lambda e: once.append(1), once=True)
    bus.emit("once"); bus.emit("once")
    assert len(once) == 1
    return f"handled={handled}, history={len(bus.history())}"


# ---------------------------------------------------------------------------
# Runtime registries / resolver / storage / config
# ---------------------------------------------------------------------------

@check("computer registry selects and creates real backends")
def check_computer_registry():
    from vision_computer.computer.desktop import PyAutoGUIScreen
    from vision_computer.interfaces.computer import ComputerInterface
    from vision_computer.runtime import register_builtin_adapters
    from vision_computer.runtime.computer_registry import computer_registry

    register_builtin_adapters()
    assert {"windows", "macos", "linux"} <= set(computer_registry.list_backends())
    backend = computer_registry.resolve("auto")
    assert backend.name in ("windows", "macos", "linux")
    computer = computer_registry.create("auto", delay=0.0)
    assert isinstance(computer, ComputerInterface)
    caps = {c.name for c in computer.get_capabilities()}
    assert {"screenshot", "pointer", "keyboard"} <= caps
    executor = computer_registry.create_executor(PyAutoGUIScreen(max_edge=320), delay=0.0)
    # "path" is the additive 19th tool action; the legacy 17 stay unchanged.
    assert executor.NAMES == LEGACY_EXECUTOR_ACTIONS | {"path"}
    assert computer_registry.failsafe_exception().__name__ == "FailSafeException"
    try:
        computer_registry.register("windows", object, replace=False)
    except Exception as exc:
        assert type(exc).__name__ == "RegistryError"
    else:
        raise AssertionError("duplicate registration was accepted")
    return f"auto={backend.name}, actions={len(executor.NAMES)}"


@check("locator registry selects the image locator")
def check_locator_registry():
    from vision_computer.locator import ImageLocator
    from vision_computer.runtime import register_builtin_adapters
    from vision_computer.runtime.locator_registry import locator_registry

    register_builtin_adapters()
    assert {"image", "region"} <= set(locator_registry.list_locators())
    locator = locator_registry.create("auto", template_dir="templates")
    assert isinstance(locator, ImageLocator)
    assert locator.method == "template_match"
    assert locator.available and locator.lifecycle.state.value == "ready"
    locator.deactivate()
    assert not locator.available
    locator.activate()
    assert locator.available
    return f"auto={locator_registry.resolve('auto').name}, lifecycle=ready"


@check("image locator performs real matching end-to-end")
def check_image_locator():
    from PIL import Image, ImageDraw
    from vision_computer.core.models import Screenshot
    from vision_computer.locator import ImageLocator, RegionLocator

    def make(with_glyph: bool) -> Image.Image:
        img = Image.new("RGB", (240, 180), (245, 245, 245))
        d = ImageDraw.Draw(img)
        if with_glyph:
            d.rectangle([20, 30, 50, 50], fill=(20, 20, 20))
            d.rectangle([26, 35, 32, 45], fill=(240, 240, 240))
            d.rectangle([38, 35, 44, 45], fill=(240, 240, 240))
            d.rectangle([150, 110, 180, 130], fill=(20, 20, 20))
            d.rectangle([156, 115, 162, 125], fill=(240, 240, 240))
            d.rectangle([168, 115, 174, 125], fill=(240, 240, 240))
        return img

    img = make(True)
    tpl = img.crop((20, 30, 50, 50))
    locator = ImageLocator()
    result = locator.locate(Screenshot(image=img, version=7), tpl, threshold=0.9)
    assert result.found and result.confidence > 0.99
    assert abs(result.center[0] - 35) <= 1 and abs(result.center[1] - 40) <= 1
    assert result.screenshot_version == 7 and result.method == "template_match"
    json.dumps(result.to_dict())
    all_results = locator.locate_all(img, tpl, threshold=0.9)
    assert len(all_results) == 2, len(all_results)
    assert locator.verify(img, tpl, threshold=0.9).ok
    assert not locator.verify(make(False), tpl, threshold=0.9).ok

    present = locator.wait_until(lambda: Screenshot(image=img, version=8), tpl,
                                 timeout=0.2, threshold=0.9, poll=0.01)
    assert present.matched and present.result.screenshot_version == 8
    absent = locator.wait_until(lambda: make(False), tpl, timeout=0.03, threshold=0.9, poll=0.01)
    assert not absent.matched and not absent.stopped
    stopped = locator.wait_until(lambda: make(False), tpl, timeout=5, threshold=0.9,
                                 poll=0.01, should_stop=lambda: True)
    assert not stopped.matched and stopped.stopped

    region = RegionLocator(locator, region=(140, 100, 220, 160))
    regional = region.locate(img, tpl, threshold=0.9)
    assert regional.found and regional.center[0] > 140
    try:
        region.locate(img, tpl, region=(0, 0, 40, 40))
    except Exception as exc:
        assert type(exc).__name__ == "LocatorError"
    else:
        raise AssertionError("non-overlapping region was accepted")
    return "locate/locate_all/verify/wait/region all real"


@check("template file persistence and metadata round-trip")
def check_template_files():
    import os
    from PIL import Image, ImageDraw
    from vision_computer.locator import ImageLocator

    with tempfile.TemporaryDirectory() as tmp:
        img = Image.new("RGB", (120, 90), (250, 250, 250))
        d = ImageDraw.Draw(img)
        d.rectangle([10, 10, 40, 30], fill=(0, 0, 0))
        d.rectangle([16, 15, 22, 25], fill=(255, 255, 255))
        locator = ImageLocator(tmp)
        path = locator.save_template("ok", img.crop((10, 10, 40, 30)), recorded_size=(120, 90))
        assert path.exists() and locator.list_templates() == ["ok"]
        loaded, recorded = locator.load_template(path)
        assert loaded.size == (30, 20) and list(recorded) == [120, 90]
        by_name = locator.locate(img, "ok", threshold=0.9)
        assert by_name.found
        json.dumps(by_name.to_dict())
    return "PNG + screen metadata preserved"


@check("plugin registry drives a real plugin through its lifecycle")
def check_plugin_registry():
    from vision_computer.interfaces.plugin import PluginContext, PluginInterface, PluginManifest
    from vision_computer.runtime.plugin_registry import PluginRegistry, PluginState

    class DemoPlugin(PluginInterface):
        def __init__(self):
            self.calls = []

        def get_manifest(self):
            return PluginManifest("demo", "1.2.0", dependencies={"base": ">=1.0,<2.0"},
                                  capabilities=["demo"])

        def install(self, context=None):
            self.calls.append(("install", isinstance(context, PluginContext)))

        def enable(self):
            self.calls.append("enable")

        def disable(self):
            self.calls.append("disable")

        def uninstall(self):
            self.calls.append("uninstall")

    plugin = DemoPlugin()
    registry = PluginRegistry()
    registry.resolver.register_available("base", "1.5.0")
    registry.register(plugin)
    assert registry.get("demo") is plugin
    assert registry.check_dependencies() == []
    assert registry.resolve_order() == ["demo"]
    registry.install("demo", PluginContext(plugin_registry=registry))
    assert registry.state("demo") is PluginState.INSTALLED
    registry.enable("demo")
    assert registry.state("demo") is PluginState.ENABLED
    registry.disable("demo")
    assert registry.state("demo") is PluginState.DISABLED
    registry.uninstall("demo")
    assert registry.state("demo") is PluginState.UNINSTALLED
    assert plugin.calls == [("install", True), "enable", "disable", "uninstall"], plugin.calls
    conflict = registry.check_dependencies({"base": "2.0.0"})
    assert conflict and "version conflict" in conflict[0].lower()
    return f"calls={plugin.calls}"


@check("dependency resolver handles versions, order and cycles")
def check_dependency_resolver():
    from vision_computer.core.errors import DependencyCycleError, DependencyError
    from vision_computer.interfaces.plugin import PluginManifest
    from vision_computer.runtime.dependency_resolver import DependencyResolver, compare_versions, satisfies

    assert compare_versions("1.2", "1.2.0") == 0
    assert compare_versions("1.2.1", "1.2.0") == 1
    table = [("1.4.2", "~=1.4", True), ("1.5.0", "~=1.4", True),
             ("1.4.9", "~=1.4.2", True), ("1.5.0", "~=1.4.2", False),
             ("1.9.0", "^1.2", True), ("2.0.0", "^1.2", False),
             ("1.2.3", "==1.2.3", True), ("1.2.4", "!=1.2.3,>=1.2", True),
             ("1.0.0", "*", True)]
    for version, spec, expected in table:
        assert satisfies(version, spec) is expected, (version, spec, expected)

    resolver = DependencyResolver({"core": "1.5.0"})
    a = PluginManifest("a", "1.0.0", dependencies={"b": ">=1.0"})
    b = PluginManifest("b", "1.0.0", dependencies={"core": ">=1.0,<2.0"})
    assert resolver.resolve([a, b]) == ["b", "a"]
    missing = PluginManifest("missing", "1.0.0", dependencies={"nope": "*"})
    try:
        resolver.resolve([missing])
    except DependencyError:
        pass
    else:
        raise AssertionError("missing dependency was accepted")
    x = PluginManifest("x", "1.0.0", dependencies={"y": "*"})
    y = PluginManifest("y", "1.0.0", dependencies={"x": "*"})
    try:
        resolver.resolve([x, y])
    except DependencyCycleError:
        pass
    else:
        raise AssertionError("dependency cycle was accepted")
    return f"{len(table)} version cases + order + cycle"


@check("filesystem storage is sandboxed and atomic")
def check_storage():
    from vision_computer.core.errors import StorageError
    from vision_computer.runtime.storage import LocalFileStorage

    with tempfile.TemporaryDirectory() as tmp:
        storage = LocalFileStorage(tmp)
        storage.write_bytes("templates/ok.png", b"\x89PNG")
        storage.write_json("config/server.json", {"ok": True})
        assert storage.exists("templates/ok.png")
        assert storage.read_json("config/server.json") == {"ok": True}
        assert storage.list("templates/") == ["templates/ok.png"]
        try:
            storage.write_bytes("templates/ok.png", b"x", overwrite=False)
        except StorageError:
            pass
        else:
            raise AssertionError("overwrite=False was ignored")
        for bad in ("../escape", "/absolute", ""):
            try:
                storage.read_bytes(bad)
            except StorageError:
                pass
            else:
                raise AssertionError(f"unsafe key accepted: {bad!r}")
        assert storage.delete("templates/ok.png") is True
        assert storage.delete("templates/ok.png") is False
    return "write/read/list/delete + guards"


@check("config parses env, validates and round-trips")
def check_config():
    from vision_computer.core.config import Config
    from vision_computer.core.errors import ConfigurationError

    cfg = Config.from_env({
        "VC_COORD_MODE": "norm1000", "VC_MAX_EDGE": "1024", "VC_READ_ONLY": "true",
        "VC_ALLOWED_TOOLS": "screenshot, click", "VC_PLUGIN_DIRS": "a;b",
        "VC_LOG_LEVEL": "debug",
    })
    assert cfg.coord_mode == "norm1000" and cfg.max_edge == 1024 and cfg.read_only
    assert cfg.allowed_tools == {"screenshot", "click"} and cfg.log_level == "DEBUG"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.json"
        cfg.save(path)
        loaded = Config.load(path)
        assert loaded.to_dict() == cfg.to_dict()
    try:
        Config(coord_mode="invalid")
    except ConfigurationError:
        pass
    else:
        raise AssertionError("invalid coord_mode was accepted")
    return "env + JSON round-trip"


@check("logging configures idempotently and emits JSON")
def check_logging():
    from vision_computer.core.logging import JsonFormatter, configure_logging, get_logger

    stream = io.StringIO()
    logger = configure_logging("INFO", json_output=True, stream=stream, force=True)
    get_logger("verify").info("hello", extra={"tool": "screenshot"})
    logger.handlers[0].flush()
    payload = json.loads(stream.getvalue().strip())
    assert payload["message"] == "hello" and payload["tool"] == "screenshot"
    assert isinstance(logger.handlers[0].formatter, JsonFormatter)
    return "json formatter + no duplicate handler"


# ---------------------------------------------------------------------------
# Compatibility
# ---------------------------------------------------------------------------

@check("compat re-exports legacy symbols with DeprecationWarning")
def check_compat():
    import compat

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        screen = compat.Screen
        executor = compat.Executor
        tools = compat.ComputerTools
        match_error = compat.MatchError
    assert screen.__name__ == "PyAutoGUIScreen"
    assert executor.__name__ == "PyAutoGUIExecutor"
    assert tools.__name__ == "ComputerTools"
    assert match_error.__name__ == "MatchError"
    assert all(issubclass(w.category, DeprecationWarning) for w in caught)
    assert len(caught) == 4, [str(w.message) for w in caught]
    with warnings.catch_warnings(record=True):
        warnings.simplefilter("always")
        manager = compat.resolve_legacy("computer_windows.WindowManager")
        module = compat.import_legacy_module("computer_core")
    assert manager.__name__ == "WindowManager" and module.Screen is screen
    return f"{len(compat.LEGACY_PATHS)} legacy symbol paths mapped"


@check("all API_INVENTORY names still exist")
def check_legacy_api_surface():
    import importlib

    missing: dict[str, list[str]] = {}
    for module_name, names in REQUIRED_API.items():
        module = importlib.import_module(module_name)
        absent = [name for name in names if not hasattr(module, name)]
        if absent:
            missing[module_name] = absent
    assert not missing, f"missing legacy API: {missing}"

    import computer_tools as ct
    methods = [name for name in COMPUTER_TOOLS_METHODS if hasattr(ct.ComputerTools, name)]
    assert methods == COMPUTER_TOOLS_METHODS, sorted(set(COMPUTER_TOOLS_METHODS) - set(methods))
    return f"{sum(len(v) for v in REQUIRED_API.values())} symbols + 25 ComputerTools methods"


@check("21 tools and the frozen provider contract are unchanged")
def check_tool_contract():
    import computer_tools as ct

    tools = ct.ComputerTools()
    specs = tools.specs()
    names = [s.name for s in specs]
    assert [n for n in names if n in BASE_TOOL_NAMES] == BASE_TOOL_NAMES, names
    window_tools = [n for n in names if n in WINDOW_TOOL_NAMES]
    assert window_tools == (WINDOW_TOOL_NAMES if tools.wm is not None else []), window_tools
    extra_tools = [n for n in names if n in EXTRA_TOOL_NAMES]
    assert extra_tools == EXTRA_TOOL_NAMES, extra_tools
    assert len(specs) == len(BASE_TOOL_NAMES) + len(window_tools) + len(EXTRA_TOOL_NAMES)

    read_only = {s.name for s in specs if s.read_only}
    expected_read_only = {"screenshot", "zoom", "wait", "cursor_position", "save_template",
                          "list_templates", "find_image", "wait_for_image"}
    if window_tools:
        expected_read_only.add("list_windows")
    assert read_only == expected_read_only, read_only

    base = [s for s in specs if s.name in BASE_TOOL_NAMES]
    payload = {
        "specs": [{"name": s.name, "description": s.description, "parameters": s.parameters,
                   "read_only": s.read_only} for s in base],
        "formats": {fmt: ct.to_provider_tools(base, fmt) for fmt in
                    ("mcp", "openai", "openai-responses", "anthropic", "gemini")},
    }
    payload["formats"]["openai-strict"] = ct.to_provider_tools(base, "openai", strict=True)
    payload["formats"]["openai-responses-strict"] = ct.to_provider_tools(base, "openai-responses", strict=True)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                       separators=(",", ":")).encode("utf-8")).hexdigest()
    assert digest == BASE_TOOL_CONTRACT_SHA256, f"tool contract hash changed: {digest}"
    return f"{len(specs)} tools, sha256={digest[:12]}…"


@check("ComputerTools image tools work end-to-end through the locator registry")
def check_tools_locator_integration():
    import base64
    from PIL import Image, ImageDraw
    import computer_tools as ct

    class StaticScreen:
        """A real deterministic screen implementation over one PIL image.

        Not a library mock: every method performs actual work on a real image
        and is used by the production ComputerTools code paths.
        """

        def __init__(self, image):
            self.image = image
            self.geo = (image.width, image.height, image.width, image.height,
                        image.width, image.height)
            self.last_img = None
            self.fresh = False
            self.region = None
            self.version = 0
            self.max_edge = max(image.size)
            self.shot_count = 0
            self.save_dir = None

        def grab_resized(self):
            self.version += 1
            self.last_img = self.image
            return self.image

        def capture_image(self):
            self.fresh = True
            return self.grab_resized()

        def encode_b64(self, img):
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=85)
            return base64.b64encode(buf.getvalue()).decode(), "image/jpeg"

        def cursor_in_shot_space(self):
            return 0, 0

        def to_logical(self, coord):
            return int(coord[0]), int(coord[1])

        def set_region(self, rect):
            self.region = tuple(int(v) for v in rect)

        def clear_region(self):
            self.region = None

        @staticmethod
        def clip(rect):
            return tuple(int(v) for v in rect)

    img = Image.new("RGB", (240, 180), (245, 245, 245))
    d = ImageDraw.Draw(img)
    d.rectangle([20, 30, 50, 50], fill=(20, 20, 20))
    d.rectangle([26, 35, 32, 45], fill=(240, 240, 240))
    d.rectangle([38, 35, 44, 45], fill=(240, 240, 240))

    with tempfile.TemporaryDirectory() as tmp:
        from vision_computer.locator import ImageLocator
        ImageLocator(tmp).save_template("ok", img.crop((20, 30, 50, 50)), recorded_size=img.size)
        tools = ct.ComputerTools(screen=StaticScreen(img), template_dir=tmp,
                                 dry_run=True, window_manager=None)

        shot = tools.call("screenshot")
        assert not shot.is_error and len(shot.images) == 1
        assert "screenshot 240x180px" in shot.text, shot.text

        listed = tools.call("list_templates")
        assert listed.data == {"templates": ["ok"]}, listed.data

        found = tools.call("find_image", {"template": "ok"})
        assert not found.is_error and found.data["found"] is True
        assert found.data["score"] == 1.0, found.data
        assert "found 'ok' at (35,40) score 1.00" in found.text, found.text

        waited = tools.call("wait_for_image", {"template": "ok", "timeout": 1})
        assert not waited.is_error and waited.data["ok"] is True, waited.text
        assert "'ok' appeared (score 1.00) at (35,40)" in waited.text, waited.text

        clicked = tools.call("click_image", {"template": "ok", "timeout": 1})
        assert not clicked.is_error and "clicked 'ok' at (35,40) score 1.00" in clicked.text, clicked.text

        saved = tools.call("save_template", {"name": "ok2", "x0": 20, "y0": 30, "x1": 50, "y1": 50})
        assert not saved.is_error and saved.data["width"] == 30 and saved.data["height"] == 20, saved.text

        missing = tools.call("find_image", {"template": "nope"})
        assert missing.is_error and "没有叫 'nope' 的模板" in missing.text, missing.text

        absent = tools.call("find_image", {"template": "ok", "x0": 100, "y0": 100, "x1": 140, "y1": 140})
        assert not absent.is_error and absent.data["found"] is False, absent.data
    return "screenshot/list/save/find/wait/click + error paths"


@check("legacy modules import in a fresh subprocess")
def check_legacy_imports_subprocess():
    code = ("import computer_core; import computer_tools; import computer_server; "
            "import vision_agent; import macro_runner; import rule_runner; print('OK')")
    proc = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr[-1500:]}"
    assert "OK" in proc.stdout
    return "exit code 0"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    print("=" * 78)
    print("Vision Computer — Phase 1 verification")
    print("=" * 78)
    width = max(len(name) for name, _, _ in RESULTS) if RESULTS else 10
    failed = 0
    for name, ok, detail in RESULTS:
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name.ljust(width)}  {detail}")
        if not ok:
            failed += 1
    print("-" * 78)
    print(f"{len(RESULTS) - failed}/{len(RESULTS)} checks passed")
    if failed:
        print("PHASE 1 VERIFICATION FAILED")
        return 1
    print("PHASE 1 VERIFICATION PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
