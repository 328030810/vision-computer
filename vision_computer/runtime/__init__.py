#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runtime —— registries, lifecycle orchestration and storage (stdlib only).

Importing this package does **not** import any adapter.  Built-in backends are
registered lazily by :func:`register_builtin_adapters`, which is the composition
hook used by ``computer_tools`` and available to any custom entry point.
"""
from __future__ import annotations

from vision_computer.core.config import Config
from vision_computer.core.logging import configure_logging
from vision_computer.runtime.computer_registry import ComputerBackend, ComputerRegistry, computer_registry, platform_family
from vision_computer.runtime.dependency_resolver import (
    DependencyCheck,
    DependencyResolution,
    DependencyResolver,
    check_plugin_dependencies,
    check_version_conflict,
    compare_versions,
    parse_version,
    resolve_dependencies,
    satisfies,
    validate_spec,
)
from vision_computer.runtime.locator_registry import LocatorBackend, LocatorRegistry, locator_registry
from vision_computer.runtime.plugin_registry import PluginInfo, PluginRecord, PluginRegistry, PluginState
from vision_computer.runtime.registry import Registry
from vision_computer.runtime.storage import LocalFileStorage

_BUILTINS_REGISTERED = False

_BUILTIN_COMPUTERS = ("windows", "macos", "linux")
_BUILTIN_LOCATORS = ("image", "region", "ocr", "model")


def register_builtin_adapters(*, force: bool = False) -> dict[str, list[str]]:
    """Register the framework's built-in Computer/Locator backends.

    The imports happen inside the function so that ``import runtime`` never
    pulls in ``mss``/``pyautogui``/Pillow.  Registration is idempotent; pass
    ``force=True`` to replace previously registered built-ins.
    """
    global _BUILTINS_REGISTERED
    from vision_computer.computer import register_backends as register_computer_backends
    from vision_computer.locator import register_backends as register_locator_backends

    if force:
        for name in _BUILTIN_COMPUTERS:
            if computer_registry.contains(name):
                computer_registry.unregister(name)
        for name in _BUILTIN_LOCATORS:
            if locator_registry.contains(name):
                locator_registry.unregister(name)
    register_computer_backends(computer_registry)
    register_locator_backends(locator_registry)
    _BUILTINS_REGISTERED = True
    return {
        "computers": computer_registry.list_backends(),
        "locators": locator_registry.list_locators(),
    }


def builtins_registered() -> bool:
    return _BUILTINS_REGISTERED


def bootstrap(config: Config | None = None) -> Config:
    """Composition-root helper: load config, configure logging, register built-ins.

    It deliberately does not create a Computer (that may touch the real
    desktop); callers decide when to instantiate backends.
    """
    cfg = config or Config.from_env()
    configure_logging(cfg.log_level, json_output=cfg.log_json)
    register_builtin_adapters()
    return cfg


__all__ = [
    "Registry",
    "ComputerBackend",
    "ComputerRegistry",
    "computer_registry",
    "platform_family",
    "LocatorBackend",
    "LocatorRegistry",
    "locator_registry",
    "PluginState",
    "PluginRecord",
    "PluginInfo",
    "PluginRegistry",
    "DependencyResolver",
    "DependencyCheck",
    "DependencyResolution",
    "parse_version",
    "compare_versions",
    "satisfies",
    "validate_spec",
    "check_plugin_dependencies",
    "check_version_conflict",
    "resolve_dependencies",
    "LocalFileStorage",
    "register_builtin_adapters",
    "builtins_registered",
    "bootstrap",
]
