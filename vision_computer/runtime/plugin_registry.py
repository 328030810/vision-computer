#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runtime.plugin_registry —— plugin registration and lifecycle management.

The registry owns plugin *state*; plugins implement the four operations from
:class:`interfaces.plugin.PluginInterface`.  Dependency checking is delegated
to :class:`runtime.dependency_resolver.DependencyResolver`.
"""
from __future__ import annotations

import importlib.util
import inspect
import os
import re
import shutil
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping

from vision_computer.core.errors import DependencyError, PluginError, RegistryError
from vision_computer.core.events import EventBus, Events, get_event_bus
from vision_computer.interfaces.plugin import PluginContext, PluginInterface, PluginManifest
from vision_computer.runtime.dependency_resolver import (
    DependencyResolver,
    check_plugin_dependencies,
    compare_versions,
    resolve_dependencies,
    satisfies,
)
from vision_computer.runtime.registry import Registry


class PluginState(str, Enum):
    REGISTERED = "registered"
    INSTALLED = "installed"
    ENABLED = "enabled"
    DISABLED = "disabled"
    UNINSTALLED = "uninstalled"
    FAILED = "failed"


@dataclass
class PluginRecord:
    name: str
    plugin: PluginInterface
    manifest: PluginManifest
    state: PluginState = PluginState.REGISTERED
    installed_at: float | None = None
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    directory: str | None = None
    source: str | None = None
    entrypoint: str | None = None
    module_name: str | None = None
    tools: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state.value,
            "installed_at": self.installed_at,
            "error": self.error,
            "manifest": self.manifest.to_dict(),
            "directory": self.directory,
            "source": self.source,
            "entrypoint": self.entrypoint,
            "tools": list(self.tools),
        }


@dataclass
class PluginInfo:
    """Serializable plugin description returned by the manager helpers."""

    name: str
    version: str
    description: str = ""
    state: str = PluginState.REGISTERED.value
    installed_at: float | None = None
    directory: str | None = None
    source: str | None = None
    entrypoint: str | None = None
    dependencies: dict[str, str] = field(default_factory=dict)
    min_core_version: str = ""
    api_version: str = ""
    capabilities: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    error: str | None = None
    verification_status: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "state": self.state,
            "installed_at": self.installed_at,
            "directory": self.directory,
            "source": self.source,
            "entrypoint": self.entrypoint,
            "dependencies": dict(self.dependencies),
            "min_core_version": self.min_core_version,
            "api_version": self.api_version,
            "capabilities": list(self.capabilities),
            "tools": list(self.tools),
            "error": self.error,
            "verification_status": self.verification_status,
            "metadata": dict(self.metadata),
        }

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, str(key), default)

    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, str(key))
        except AttributeError as exc:
            raise KeyError(key) from exc


class PluginRegistry(Registry[PluginRecord]):
    """Register/unregister plugins and drive install/enable/disable/uninstall."""

    def __init__(self, *, event_bus: EventBus | None = None,
                 resolver: DependencyResolver | None = None,
                 plugins_dir: str | os.PathLike[str] | None = None,
                 tool_registry: Any = None):
        super().__init__("plugin", event_bus=event_bus)
        self.resolver = resolver or DependencyResolver()
        self._events = event_bus if event_bus is not None else get_event_bus()
        default_dir = os.environ.get("VISION_PLUGIN_DIR") or (Path.cwd() / "plugins_installed")
        self.plugins_dir = Path(plugins_dir) if plugins_dir is not None else Path(default_dir)
        self.tool_registry = (tool_registry if tool_registry is not None
                              else _new_tool_registry())
        self._install_lock = threading.RLock()
        self._plugin_contexts: dict[str, PluginContext] = {}

    # ---- registration --------------------------------------------------
    def register(self, name: Any = None, plugin: PluginInterface | None = None, *,
                 replace: bool = False,
                 metadata: dict[str, Any] | None = None) -> PluginInterface:
        if plugin is None and hasattr(name, "get_manifest"):
            plugin = name
            name = None
        if plugin is None:
            raise PluginError("plugin registry requires a plugin instance")
        try:
            manifest = plugin.get_manifest()
        except Exception as exc:  # noqa: BLE001 - wrap plugin errors
            raise PluginError(f"plugin {name!r} failed to provide a manifest: {exc}") from exc
        if not isinstance(manifest, PluginManifest):
            raise PluginError(f"plugin {name!r} returned {type(manifest).__name__}, expected PluginManifest")
        issues = plugin.validate() if hasattr(plugin, "validate") else []
        if issues:
            raise PluginError(f"plugin {manifest.name!r} is incompatible: {'; '.join(issues)}")
        key = str(name or manifest.name)
        record = PluginRecord(name=key, plugin=plugin, manifest=manifest, metadata=dict(metadata or {}))
        super().register(key, record, replace=replace, metadata={"version": manifest.version})
        try:
            self._events.emit(Events.PLUGIN_REGISTERED, record.to_dict(), source="plugin_registry")
        except Exception:  # noqa: BLE001
            pass
        return plugin

    def unregister(self, key: str) -> PluginInterface:
        record = self.get_record(key)
        super().unregister(key)
        return record.plugin

    # ---- lookup --------------------------------------------------------
    def get(self, key: str, default: Any = None, *, required: bool = True) -> PluginInterface:
        record = self.get_record(key, default=None, required=required)
        return record.plugin if record is not None else default

    def get_record(self, key: str, default: Any = None, *, required: bool = True) -> PluginRecord | Any:
        try:
            return super().get(key, default=None, required=True)
        except RegistryError:
            if required:
                raise
            return default

    def get_manifest(self, key: str) -> PluginManifest:
        return self.get_record(key).manifest

    def state(self, key: str) -> PluginState:
        return self.get_record(key).state

    def manifests(self) -> dict[str, PluginManifest]:
        return {name: rec.manifest for name, rec in self.items()}

    def records(self) -> list[PluginRecord]:
        return self.values()

    # ---- lifecycle -----------------------------------------------------
    def install(self, key: str, context: PluginContext | None = None) -> PluginManifest:
        record = self.get_record(key)
        if record.state is PluginState.ENABLED:
            return record.manifest
        if record.state is PluginState.INSTALLED:
            return record.manifest
        try:
            record.plugin.install(context)
        except Exception as exc:  # noqa: BLE001
            record.state = PluginState.FAILED
            record.error = f"{type(exc).__name__}: {exc}"
            raise PluginError(f"plugin {key!r} install failed: {exc}") from exc
        record.state = PluginState.INSTALLED
        record.installed_at = time.time()
        record.error = None
        self._events.emit(Events.PLUGIN_INSTALLED, record.to_dict(), source="plugin_registry")
        return record.manifest

    def enable(self, key: str) -> PluginManifest:
        record = self.get_record(key)
        if record.state is PluginState.ENABLED:
            return record.manifest
        if record.state is PluginState.REGISTERED:
            raise PluginError(f"plugin {key!r} must be installed before it can be enabled")
        try:
            record.plugin.enable()
        except Exception as exc:  # noqa: BLE001
            record.state = PluginState.FAILED
            record.error = f"{type(exc).__name__}: {exc}"
            raise PluginError(f"plugin {key!r} enable failed: {exc}") from exc
        record.state = PluginState.ENABLED
        record.error = None
        self._events.emit(Events.PLUGIN_ENABLED, record.to_dict(), source="plugin_registry")
        return record.manifest

    def disable(self, key: str) -> PluginManifest:
        record = self.get_record(key)
        if record.state is PluginState.DISABLED:
            return record.manifest
        if record.state is not PluginState.ENABLED:
            raise PluginError(f"plugin {key!r} is not enabled (state={record.state.value})")
        try:
            record.plugin.disable()
        except Exception as exc:  # noqa: BLE001
            record.state = PluginState.FAILED
            record.error = f"{type(exc).__name__}: {exc}"
            raise PluginError(f"plugin {key!r} disable failed: {exc}") from exc
        record.state = PluginState.DISABLED
        record.error = None
        self._events.emit(Events.PLUGIN_DISABLED, record.to_dict(), source="plugin_registry")
        return record.manifest

    def uninstall(self, key: str) -> PluginManifest:
        record = self.get_record(key)
        if record.state is PluginState.UNINSTALLED:
            return record.manifest
        try:
            record.plugin.uninstall()
        except Exception as exc:  # noqa: BLE001
            record.state = PluginState.FAILED
            record.error = f"{type(exc).__name__}: {exc}"
            raise PluginError(f"plugin {key!r} uninstall failed: {exc}") from exc
        record.state = PluginState.UNINSTALLED
        record.error = None
        self._events.emit(Events.PLUGIN_UNINSTALLED, record.to_dict(), source="plugin_registry")
        return record.manifest

    # ---- filesystem plugin manager (Phase 4) --------------------------
    @property
    def plugins_dir_path(self) -> Path:
        return Path(self.plugins_dir)

    def installed_versions(self) -> dict[str, str]:
        """Versions of plugins that are actually installed (not uninstalled)."""
        versions: dict[str, str] = {}
        for record in self.values():
            if record.state in (PluginState.INSTALLED, PluginState.ENABLED,
                                PluginState.DISABLED):
                versions[record.manifest.name] = record.manifest.version
        return versions

    def list_plugins(self) -> list[PluginInfo]:
        """Describe every registered plugin."""
        return [self.get_plugin_info(name) for name in self.keys()]

    def get_plugin_info(self, name: str) -> PluginInfo:
        """Return a serializable description of one plugin."""
        record = self.get_record(name)
        manifest = record.manifest
        tools = sorted(set(record.tools) | set(self._tool_names_for(record)))
        metadata = dict(manifest.metadata or {})
        return PluginInfo(
            name=record.name,
            version=manifest.version,
            description=manifest.description,
            state=record.state.value,
            installed_at=record.installed_at,
            directory=record.directory,
            source=record.source,
            entrypoint=record.entrypoint or metadata.get("entrypoint"),
            dependencies=dict(manifest.dependencies),
            min_core_version=str(metadata.get("min_core_version", "")),
            api_version=manifest.api_version,
            capabilities=list(manifest.capabilities),
            tools=tools,
            error=record.error,
            verification_status=getattr(record.plugin, "verification_status", None),
            metadata=dict(record.metadata),
        )

    def install_plugin(self, source: str | os.PathLike[str], *,
                       context: PluginContext | None = None,
                       enable: bool = False,
                       replace: bool = False,
                       auto_install_dependencies: bool = False,
                       dependency_sources: Mapping[str, str | os.PathLike[str]] | None = None,
                       _stack: Iterable[str] | None = None) -> PluginInfo:
        """Install a plugin directory: validate, copy, load and register it.

        ``enable=True`` also registers the plugin's tools.  ``replace=True``
        reinstalls an existing plugin of the same name.  When
        ``auto_install_dependencies`` is true, dependencies listed in
        ``dependency_sources`` (name -> source directory) are installed first.
        """
        from vision_computer.plugins.manifest import load_manifest

        source_path = Path(source)
        if not source_path.exists() or not source_path.is_dir():
            raise PluginError(f"plugin source directory not found: {source_path}")
        with self._install_lock:
            manifest = load_manifest(source_path)
            name = manifest.name
            stack = list(_stack or [])
            if name in stack:
                raise DependencyError(
                    "dependency cycle: " + " -> ".join(stack + [name])
                )

            if self.contains(name):
                current = self.get_record(name)
                if not replace:
                    raise PluginError(
                        f"plugin {name!r} is already registered "
                        f"(state={current.state.value}); pass replace=True to reinstall"
                    )
                self.uninstall_plugin(name, remove_files=True)

            # ---- dependencies ----------------------------------------
            sources = {str(k): Path(v) for k, v in (dependency_sources or {}).items()}
            installed = self.installed_versions()
            if manifest.dependencies:
                if auto_install_dependencies:
                    def installer(dep_name: str, spec: str) -> str:
                        if dep_name in installed:
                            try:
                                if satisfies(installed[dep_name], spec):
                                    return installed[dep_name]
                            except DependencyError:
                                pass
                        dep_source = sources.get(dep_name)
                        if dep_source is None:
                            raise DependencyError(
                                f"no dependency source was provided for {dep_name!r}"
                            )
                        info = self.install_plugin(
                            dep_source, context=context, enable=True, replace=True,
                            auto_install_dependencies=True,
                            dependency_sources=dependency_sources,
                            _stack=stack + [name],
                        )
                        installed[dep_name] = info.version
                        return info.version

                    resolution = resolve_dependencies(
                        manifest, installed, auto_install=True, installer=installer
                    )
                    if not resolution.ok:
                        raise DependencyError(
                            f"cannot resolve dependencies for {name!r}: "
                            + "; ".join(resolution.issues),
                            details=resolution.to_dict(),
                        )
                else:
                    check = check_plugin_dependencies(manifest, installed)
                    if not check.ok:
                        raise DependencyError(
                            f"missing dependencies for {name!r}: "
                            + "; ".join(check.issues),
                            details=check.to_dict(),
                        )

            # ---- copy the directory ----------------------------------
            target = self.plugins_dir_path / name
            already_in_place = False
            try:
                already_in_place = source_path.resolve() == target.resolve()
            except OSError:
                pass
            copied = False
            module_name: str | None = None
            registered = False
            instance: PluginInterface | None = None
            try:
                if not already_in_place:
                    self.plugins_dir_path.mkdir(parents=True, exist_ok=True)
                    staging = self.plugins_dir_path / f".{name}.staging.{uuid.uuid4().hex}"
                    if staging.exists():
                        shutil.rmtree(staging, ignore_errors=True)
                    shutil.copytree(
                        source_path, staging,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"),
                    )
                    if target.exists():
                        if not replace:
                            shutil.rmtree(staging, ignore_errors=True)
                            raise PluginError(
                                f"plugin directory already exists: {target}"
                            )
                        shutil.rmtree(target)
                    staging.rename(target)
                    copied = True

                instance, module_name = self._load_plugin_instance(target, manifest)
                plugin_manifest = instance.get_manifest()
                if not isinstance(plugin_manifest, PluginManifest):
                    raise PluginError(
                        f"plugin {name!r} returned {type(plugin_manifest).__name__}, "
                        "expected PluginManifest"
                    )
                if plugin_manifest.name != name:
                    raise PluginError(
                        f"manifest name {name!r} does not match plugin name "
                        f"{plugin_manifest.name!r}"
                    )
                if compare_versions(plugin_manifest.version, manifest.version) != 0:
                    raise PluginError(
                        f"manifest version {manifest.version!r} does not match "
                        f"plugin version {plugin_manifest.version!r}"
                    )

                self.register(instance, metadata={
                    "version": manifest.version,
                    "entrypoint": manifest.entrypoint,
                    "directory": str(target),
                })
                registered = True
                record = self.get_record(name)
                record.directory = str(target)
                record.source = str(source_path)
                record.entrypoint = manifest.entrypoint
                record.module_name = module_name
                record.tools = []

                plugin_context = self._context_for(context)
                self._plugin_contexts[name] = plugin_context
                self.install(name, plugin_context)
                if enable:
                    self.enable(name)
                record.tools = self.tool_registry.names(plugin_name=name)
                return self.get_plugin_info(name)
            except Exception as exc:  # noqa: BLE001 - roll back partial installs
                self.tool_registry.unregister_plugin(name)
                if instance is not None:
                    try:
                        instance.uninstall()
                    except Exception:  # noqa: BLE001 - best effort cleanup
                        pass
                if registered:
                    try:
                        self.unregister(name)
                    except Exception:  # noqa: BLE001
                        pass
                self._plugin_contexts.pop(name, None)
                if module_name:
                    sys.modules.pop(module_name, None)
                if copied and target.exists():
                    shutil.rmtree(target, ignore_errors=True)
                if isinstance(exc, PluginError):
                    raise
                raise PluginError(
                    f"plugin {name!r} install failed: {type(exc).__name__}: {exc}",
                    details={"source": str(source_path)},
                ) from exc

    def enable_plugin(self, name: str) -> PluginInfo:
        """Install (if needed) and enable a plugin, registering its tools."""
        record = self.get_record(name)
        if record.state is PluginState.ENABLED:
            return self.get_plugin_info(name)
        if record.state is PluginState.UNINSTALLED:
            raise PluginError(f"plugin {name!r} has been uninstalled")
        if record.state is PluginState.REGISTERED:
            self.install(name, self._plugin_contexts.get(name) or self._context_for(None))
        self.enable(name)
        record.tools = self.tool_registry.names(plugin_name=name)
        return self.get_plugin_info(name)

    def disable_plugin(self, name: str) -> PluginInfo:
        """Disable a plugin and unregister its tools (files stay installed)."""
        record = self.get_record(name)
        if record.state is PluginState.ENABLED:
            self.disable(name)
        elif record.state in (PluginState.INSTALLED, PluginState.DISABLED):
            pass  # already not active
        else:
            raise PluginError(
                f"plugin {name!r} cannot be disabled from state {record.state.value}"
            )
        self.tool_registry.unregister_plugin(name)
        self.tool_registry.unregister_plugin(record.manifest.name)
        record.tools = []
        return self.get_plugin_info(name)

    def uninstall_plugin(self, name: str, *, remove_files: bool = True) -> PluginInfo:
        """Disable, unregister tools, remove the record and delete the files."""
        record = self.get_record(name)
        info = self.get_plugin_info(name)
        failure: str | None = None
        if record.state is PluginState.ENABLED:
            try:
                self.disable(name)
            except Exception as exc:  # noqa: BLE001 - continue cleanup
                failure = f"disable failed: {type(exc).__name__}: {exc}"
        try:
            self.uninstall(name)
        except Exception as exc:  # noqa: BLE001 - continue cleanup
            failure = failure or f"plugin uninstall failed: {type(exc).__name__}: {exc}"
        self.tool_registry.unregister_plugin(name)
        self.tool_registry.unregister_plugin(record.manifest.name)
        module_name = record.module_name
        if module_name:
            sys.modules.pop(module_name, None)
        directory = Path(record.directory) if record.directory else (
            self.plugins_dir_path / record.manifest.name)
        info.state = PluginState.UNINSTALLED.value
        info.tools = []
        info.error = failure
        try:
            self.unregister(name)
        except RegistryError:
            pass
        self._plugin_contexts.pop(name, None)
        if remove_files and directory.exists():
            root = self.plugins_dir_path.resolve()
            try:
                inside = directory.resolve().is_relative_to(root) if hasattr(
                    Path, "is_relative_to") else str(directory.resolve()).startswith(str(root))
            except OSError:
                inside = False
            managed = record.directory is not None or (directory / "manifest.json").is_file()
            if inside and managed:
                try:
                    shutil.rmtree(directory)
                except OSError as exc:
                    raise PluginError(
                        f"plugin {name!r} uninstalled but its directory could not "
                        f"be removed: {exc}",
                        details={"directory": str(directory)},
                    ) from exc
        if failure:
            raise PluginError(
                f"plugin {name!r} uninstall reported an error: {failure}",
                details={"info": info.to_dict()},
            )
        return info

    # ---- manager internals ---------------------------------------------
    def _tool_names_for(self, record: PluginRecord) -> list[str]:
        names: set[str] = set(record.tools)
        for owner in {record.name, record.manifest.name}:
            try:
                names.update(self.tool_registry.names(plugin_name=owner))
            except Exception:  # noqa: BLE001 - custom registries may not support it
                pass
        return sorted(names)

    def _context_for(self, context: PluginContext | None) -> PluginContext:
        ctx = context if context is not None else PluginContext()
        extra = dict(getattr(ctx, "extra", {}) or {})
        extra.setdefault("tool_registry", self.tool_registry)
        extra.setdefault("plugins_dir", str(self.plugins_dir_path))
        ctx.extra = extra
        if getattr(ctx, "plugin_registry", None) is None:
            ctx.plugin_registry = self
        if getattr(ctx, "event_bus", None) is None:
            ctx.event_bus = self._events
        return ctx

    def _load_plugin_instance(self, plugin_dir: Path,
                              manifest: Any) -> tuple[PluginInterface, str]:
        """Import ``entrypoint`` from an installed plugin directory."""
        from vision_computer.plugins.manifest import split_entrypoint

        module_path, class_name = split_entrypoint(manifest.entrypoint)
        root = plugin_dir.resolve()
        path = (root / module_path).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise PluginError(
                f"entrypoint escapes the plugin directory: {manifest.entrypoint!r}"
            ) from exc
        if not path.is_file():
            raise PluginError(f"entrypoint file not found: {path}")

        safe = re.sub(r"[^A-Za-z0-9_]", "_", manifest.name)
        module_name = f"vision_computer_plugin_{safe}_{uuid.uuid4().hex[:8]}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise PluginError(f"cannot load plugin module from {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            if class_name:
                target = getattr(module, class_name, None)
                if target is None:
                    raise PluginError(
                        f"entrypoint class not found: {manifest.entrypoint!r}"
                    )
            else:
                target = None
                for attribute in ("PLUGIN", "plugin", "create_plugin"):
                    target = getattr(module, attribute, None)
                    if target is not None:
                        break
                if target is None:
                    raise PluginError(
                        f"entrypoint {manifest.entrypoint!r} defines no PLUGIN/plugin/"
                        "create_plugin and no class was named"
                    )
            instance = self._instantiate_plugin(target, manifest)
            required = ("get_manifest", "install", "enable", "disable", "uninstall")
            missing = [name for name in required
                       if not callable(getattr(instance, name, None))]
            if missing:
                raise PluginError(
                    f"plugin object is missing methods: {', '.join(missing)}"
                )
            return instance, module_name
        except Exception:
            sys.modules.pop(module_name, None)
            raise

    @staticmethod
    def _instantiate_plugin(target: Any, manifest: Any) -> PluginInterface:
        if inspect.isclass(target):
            try:
                signature = inspect.signature(target)
            except (TypeError, ValueError):
                return target()
            parameters = list(signature.parameters.values())
            accepts_manifest = (
                "manifest" in signature.parameters
                or any(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                       for p in parameters)
            )
            if accepts_manifest:
                try:
                    return target(manifest)
                except TypeError:
                    return target()
            return target()

        # Module-level object: an instance is used as-is; a factory is called.
        required = ("get_manifest", "install", "enable", "disable", "uninstall")
        if all(callable(getattr(target, name, None)) for name in required):
            return target
        if callable(target):
            try:
                return target(manifest)
            except TypeError:
                return target()
        raise PluginError(f"entrypoint object {target!r} is not a plugin")

    # ---- dependency management ----------------------------------------
    def check_dependencies(self, available: dict[str, str] | None = None) -> list[str]:
        resolver = self.resolver
        if available:
            merged = dict(resolver.available)
            merged.update(available)
            resolver = DependencyResolver(merged)
        return resolver.check_all(self.manifests().values())

    def resolve_order(self) -> list[str]:
        return self.resolver.resolve(self.manifests().values())

    def install_all(self, context: PluginContext | None = None) -> list[str]:
        """Install every registered plugin in dependency order; return that order."""
        order = self.resolve_order()
        for name in order:
            self.install(name, context)
        return order

    def enable_all(self) -> list[str]:
        enabled: list[str] = []
        for name in self.resolve_order():
            record = self.get_record(name)
            if record.state is PluginState.INSTALLED:
                self.enable(name)
                enabled.append(name)
            elif record.state is PluginState.ENABLED:
                enabled.append(name)
        return enabled

    def disable_all(self) -> list[str]:
        disabled: list[str] = []
        for record in self.values():
            if record.state is PluginState.ENABLED:
                self.disable(record.name)
                disabled.append(record.name)
        return disabled


__all__ = ["PluginState", "PluginRecord", "PluginInfo", "PluginRegistry"]


def _new_tool_registry():
    """Create the default tool registry lazily (runtime stays adapter-free)."""
    from vision_computer.plugins.base import PluginToolRegistry

    return PluginToolRegistry()
