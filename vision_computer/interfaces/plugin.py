#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""interfaces.plugin —— the Plugin port and manifest model.

Plugins extend the framework through the same registries used by built-in
backends.  The plugin contract is deliberately small: a manifest plus four
lifecycle operations.  The registry (``runtime.plugin_registry``) owns state
tracking, dependency resolution and enable/disable orchestration.
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from vision_computer.core.errors import PluginError

PLUGIN_API_VERSION = "1.0"
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)(?:[-+][0-9A-Za-z.\-]+)?$")


@dataclass
class PluginManifest:
    """Static plugin metadata.

    ``dependencies`` maps dependency name -> version specifier (for example
    ``{"vision-computer-core": ">=1.0,<2.0"}``).  ``capabilities`` is a list of
    capability names the plugin provides.
    """

    name: str
    version: str = "0.1.0"
    api_version: str = PLUGIN_API_VERSION
    description: str = ""
    author: str = ""
    dependencies: dict[str, str] = field(default_factory=dict)
    capabilities: list[str] = field(default_factory=list)
    entry_point: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.name = str(self.name or "").strip()
        if not _NAME_RE.match(self.name):
            raise PluginError(f"invalid plugin name: {self.name!r}")
        self.version = str(self.version or "").strip()
        if not _VERSION_RE.match(self.version):
            raise PluginError(f"invalid plugin version: {self.version!r}")
        self.api_version = str(self.api_version or PLUGIN_API_VERSION)
        self.dependencies = {str(k): str(v) for k, v in dict(self.dependencies or {}).items()}
        self.capabilities = [str(c) for c in (self.capabilities or [])]
        self.metadata = dict(self.metadata or {})

    @property
    def version_tuple(self) -> tuple[int, ...]:
        match = _VERSION_RE.match(self.version)
        assert match is not None
        return tuple(int(p) for p in match.group(1).split("."))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "version": self.version,
            "api_version": self.api_version,
            "description": self.description,
            "author": self.author,
            "dependencies": dict(self.dependencies),
            "capabilities": list(self.capabilities),
        }
        if self.entry_point:
            out["entry_point"] = self.entry_point
        if self.metadata:
            out["metadata"] = dict(self.metadata)
        return out


@dataclass
class PluginContext:
    """Services handed to a plugin during ``install()``.

    Every field is optional so plugin authors can depend on only what they use.
    """

    config: Any = None
    computer_registry: Any = None
    locator_registry: Any = None
    plugin_registry: Any = None
    event_bus: Any = None
    logger: Any = None
    storage: Any = None
    extra: dict[str, Any] = field(default_factory=dict)


class PluginInterface(ABC):
    """Abstract base class for every plugin."""

    @abstractmethod
    def get_manifest(self) -> PluginManifest:
        """Return the plugin manifest (must be stable for the plugin's life)."""

    @abstractmethod
    def install(self, context: PluginContext | None = None) -> None:
        """Install the plugin: register backends/tools, allocate resources.

        Must be idempotent-safe: the registry refuses double installs, but a
        plugin should still tolerate a retry after a failure.
        """

    @abstractmethod
    def enable(self) -> None:
        """Enable the plugin's behaviour (make it active)."""

    @abstractmethod
    def disable(self) -> None:
        """Disable the plugin's behaviour without uninstalling it."""

    @abstractmethod
    def uninstall(self) -> None:
        """Remove everything the plugin installed and release resources."""

    # ---- convenience ---------------------------------------------------
    @property
    def name(self) -> str:
        return self.get_manifest().name

    @property
    def version(self) -> str:
        return self.get_manifest().version

    def validate(self) -> list[str]:
        """Return manifest compatibility issues (empty means valid)."""
        issues: list[str] = []
        manifest = self.get_manifest()
        if not isinstance(manifest, PluginManifest):
            issues.append("get_manifest() must return a PluginManifest")
            return issues
        major = manifest.api_version.split(".", 1)[0]
        if major != PLUGIN_API_VERSION.split(".", 1)[0]:
            issues.append(
                f"plugin API {manifest.api_version!r} is incompatible with {PLUGIN_API_VERSION!r}"
            )
        return issues

    def __repr__(self) -> str:
        try:
            m = self.get_manifest()
            return f"<{type(self).__name__} {m.name}@{m.version}>"
        except Exception:  # noqa: BLE001 - repr must never raise
            return f"<{type(self).__name__}>"


__all__ = ["PLUGIN_API_VERSION", "PluginManifest", "PluginContext", "PluginInterface"]
