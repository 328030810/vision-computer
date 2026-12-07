#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""compat.py —— deprecation-aware compatibility layer for the old module paths.

Existing imports keep working unchanged::

    from computer_core import Screen, Executor
    from computer_tools import ComputerTools, ToolResult
    from computer_windows import WindowManager

``compat.py`` is for callers that want a *warning* when they touch legacy
symbols, and for tooling that needs to map an old path to its new home::

    from compat import Screen              # emits DeprecationWarning
    compat.resolve_legacy("computer_core.Screen")   # same, with a warning
    compat.import_legacy_module("computer_tools")   # warning + module

Why don't the old modules warn on import?  Because every entry point in this
repository imports them; warning on import would spam normal CLI output and
break ``python -W error`` users.  The old modules are stable shims for the
whole Phase 1 cycle and deliberately stay warning-free.
"""
from __future__ import annotations

import importlib
import warnings
from typing import Any

#: Old module names still shipped as compatibility shims.
LEGACY_MODULES = (
    "computer_core",
    "computer_tools",
    "computer_windows",
    "computer_server",
    "vision_match",
    "local_engine",
    "vision_agent",
    "macro_runner",
    "rule_runner",
    "computer_client",
)

#: old symbol path -> (new module, new attribute)
LEGACY_PATHS: dict[str, tuple[str, str]] = {
    "computer_core.Screen": ("vision_computer.computer.desktop", "PyAutoGUIScreen"),
    "computer_core.Executor": ("vision_computer.computer.desktop", "PyAutoGUIExecutor"),
    "computer_core.normalize_combo": ("vision_computer.computer.desktop", "normalize_combo"),
    "computer_tools.ComputerTools": ("computer_tools", "ComputerTools"),
    "computer_tools.ToolResult": ("vision_computer.core.models", "ToolResult"),
    "computer_tools.ToolSpec": ("vision_computer.core.models", "ToolSpec"),
    "computer_tools.ToolError": ("vision_computer.core.errors", "ToolError"),
    "computer_windows.WindowInfo": ("vision_computer.computer.window", "WindowInfo"),
    "computer_windows.WindowError": ("vision_computer.core.errors", "WindowError"),
    "computer_windows.WindowManager": ("vision_computer.computer.window", "WindowManager"),
    "computer_windows.get_backend": ("vision_computer.computer.window", "get_backend"),
    "computer_windows.WinBackend": ("vision_computer.computer.windows", "WinBackend"),
    "computer_windows.MacBackend": ("vision_computer.computer.macos", "MacBackend"),
    "computer_windows.LinuxBackend": ("vision_computer.computer.linux", "LinuxBackend"),
    "vision_match.MatchError": ("vision_computer.core.errors", "MatchError"),
    "vision_match.match_template": ("vision_computer.locator.image_locator", "match_template"),
    "vision_match.load_template": ("vision_computer.locator.image_locator", "load_template"),
    "vision_match.wait_for_image": ("vision_computer.locator.image_locator", "wait_for_image"),
    "vision_match.backend_name": ("vision_computer.locator.image_locator", "backend_name"),
    "local_engine.Rule": ("local_engine", "Rule"),
    "local_engine.RuleError": ("local_engine", "RuleError"),
    "local_engine.scale_input": ("local_engine", "scale_input"),
    "local_engine.scale_region": ("local_engine", "scale_region"),
    "local_engine.build_rules": ("local_engine", "build_rules"),
    "local_engine.run_rule_loop": ("local_engine", "run_rule_loop"),
    "computer_server.McpCore": ("computer_server", "McpCore"),
    "computer_server.App": ("computer_server", "App"),
    "computer_client.ComputerClient": ("computer_client", "ComputerClient"),
}

# Top-level attributes exposed by this module (lazy, warning on access).
_ATTRS: dict[str, str] = {
    "Screen": "computer_core.Screen",
    "Executor": "computer_core.Executor",
    "normalize_combo": "computer_core.normalize_combo",
    "ComputerTools": "computer_tools.ComputerTools",
    "ToolResult": "computer_tools.ToolResult",
    "ToolSpec": "computer_tools.ToolSpec",
    "ToolError": "computer_tools.ToolError",
    "WindowInfo": "computer_windows.WindowInfo",
    "WindowError": "computer_windows.WindowError",
    "WindowManager": "computer_windows.WindowManager",
    "WinBackend": "computer_windows.WinBackend",
    "MacBackend": "computer_windows.MacBackend",
    "LinuxBackend": "computer_windows.LinuxBackend",
    "MatchError": "vision_match.MatchError",
    "match_template": "vision_match.match_template",
    "ComputerInterface": "computer_core.ComputerInterface",
    "LocatorInterface": "vision_computer.interfaces.locator.LocatorInterface",
    "PluginInterface": "vision_computer.interfaces.plugin.PluginInterface",
    "StorageInterface": "vision_computer.interfaces.storage.StorageInterface",
    "ImageLocator": "vision_computer.locator.image_locator.ImageLocator",
    "RegionLocator": "vision_computer.locator.region_locator.RegionLocator",
}

_EXTRA_PATHS: dict[str, tuple[str, str]] = {
    "computer_core.ComputerInterface": ("vision_computer.interfaces.computer", "ComputerInterface"),
    # Pre-namespace (0.1.0 top-level) paths are still resolvable.
    "interfaces.locator.LocatorInterface": ("vision_computer.interfaces.locator", "LocatorInterface"),
    "interfaces.plugin.PluginInterface": ("vision_computer.interfaces.plugin", "PluginInterface"),
    "interfaces.storage.StorageInterface": ("vision_computer.interfaces.storage", "StorageInterface"),
    "locator.image_locator.ImageLocator": ("vision_computer.locator.image_locator", "ImageLocator"),
    "locator.region_locator.RegionLocator": ("vision_computer.locator.region_locator", "RegionLocator"),
    # Current namespaced paths.
    "vision_computer.interfaces.locator.LocatorInterface": ("vision_computer.interfaces.locator", "LocatorInterface"),
    "vision_computer.interfaces.plugin.PluginInterface": ("vision_computer.interfaces.plugin", "PluginInterface"),
    "vision_computer.interfaces.storage.StorageInterface": ("vision_computer.interfaces.storage", "StorageInterface"),
    "vision_computer.locator.image_locator.ImageLocator": ("vision_computer.locator.image_locator", "ImageLocator"),
    "vision_computer.locator.region_locator.RegionLocator": ("vision_computer.locator.region_locator", "RegionLocator"),
}


def warn_deprecated(old: str, new: str, *, stacklevel: int = 2) -> None:
    """Emit the standard compatibility deprecation warning."""
    warnings.warn(
        f"{old} is provided by the Phase 1 compatibility layer and is deprecated; "
        f"use {new} instead. The old module path remains supported.",
        DeprecationWarning,
        stacklevel=stacklevel,
    )


def resolve_legacy(path: str, *, stacklevel: int = 2) -> Any:
    """Resolve ``"module.symbol"`` from :data:`LEGACY_PATHS` with a warning."""
    key = str(path).strip()
    mapping = LEGACY_PATHS.get(key) or _EXTRA_PATHS.get(key)
    if mapping is None:
        raise AttributeError(f"unknown legacy path: {key!r}")
    module_name, attr = mapping
    warn_deprecated(key, f"{module_name}.{attr}", stacklevel=stacklevel + 1)
    module = importlib.import_module(module_name)
    return getattr(module, attr)


def import_legacy_module(module_name: str) -> Any:
    """Import an old module with a deprecation warning."""
    name = str(module_name).strip()
    if name not in LEGACY_MODULES:
        raise ImportError(f"{name!r} is not a known legacy Vision Computer module")
    warn_deprecated(name, "the new core/interfaces/runtime/computer/locator modules", stacklevel=3)
    return importlib.import_module(name)


def status() -> dict[str, Any]:
    """Return a machine-readable compatibility map (useful for diagnostics)."""
    return {
        "legacy_modules": list(LEGACY_MODULES),
        "legacy_symbols": dict(LEGACY_PATHS),
        "warning": "DeprecationWarning",
    }


def __getattr__(name: str) -> Any:
    path = _ATTRS.get(name)
    if path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return resolve_legacy(path, stacklevel=3)


def __dir__() -> list[str]:
    return sorted(set(__all__))


__all__ = [
    "LEGACY_MODULES",
    "LEGACY_PATHS",
    "warn_deprecated",
    "resolve_legacy",
    "import_legacy_module",
    "status",
    # lazy legacy symbols
    "Screen",
    "Executor",
    "normalize_combo",
    "ComputerTools",
    "ToolResult",
    "ToolSpec",
    "ToolError",
    "WindowInfo",
    "WindowError",
    "WindowManager",
    "WinBackend",
    "MacBackend",
    "LinuxBackend",
    "MatchError",
    "match_template",
    "ComputerInterface",
    "LocatorInterface",
    "PluginInterface",
    "StorageInterface",
    "ImageLocator",
    "RegionLocator",
]
