#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""plugins.base —— BasePlugin, plugin tools and the in-process tool registry.

A plugin is a :class:`interfaces.plugin.PluginInterface` implementation that
bundles one or more *tools* (name + JSON schema + handler).  The lifecycle is:

``install``
    Store the :class:`interfaces.plugin.PluginContext`, allocate resources.
    Tools are **not** registered yet.
``enable``
    Register the plugin's tools in the shared :class:`PluginToolRegistry`,
    then call :meth:`BasePlugin.on_enable`.
``disable``
    Unregister the tools, then call :meth:`BasePlugin.on_disable`.
``uninstall``
    Disable if needed, unregister everything and call
    :meth:`BasePlugin.on_uninstall`.

This matches the manager contract: enabling loads/unregisters tools, disabling
removes them while keeping the plugin installed.
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

from vision_computer.core.errors import PluginError
from vision_computer.core.models import ToolResult, ToolSpec
from vision_computer.interfaces.plugin import (
    PluginContext,
    PluginInterface,
    PluginManifest,
)

from vision_computer.plugins.manifest import Manifest

_TOOL_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-\.]{0,127}$")

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "boolean": (bool,),
    "integer": (int,),
    "number": (int, float),
    "array": (list, tuple),
    "object": (dict,),
    "null": (type(None),),
}


# ---------------------------------------------------------------------------
# Tool model
# ---------------------------------------------------------------------------

def _wrap_tool_result(value: Any) -> ToolResult:
    if isinstance(value, ToolResult):
        return value
    if value is None:
        return ToolResult(text="")
    if isinstance(value, dict):
        return ToolResult(text=json.dumps(value, ensure_ascii=False), data=value)
    if isinstance(value, (list, tuple)):
        return ToolResult(text=json.dumps(list(value), ensure_ascii=False, default=str),
                          data={"items": list(value)})
    return ToolResult(text=str(value))


def validate_arguments(schema: Mapping[str, Any] | None,
                       arguments: Mapping[str, Any] | None) -> list[str]:
    """Validate arguments against the JSON-schema subset plugins use.

    Supported keywords: ``type``, ``properties``, ``required``, ``items``,
    ``enum``, ``minimum``, ``maximum``, ``minLength``, ``maxLength`` and
    ``additionalProperties`` (when explicitly ``false``).  Unknown keywords are
    ignored.  Returns a list of human-readable problems.
    """
    problems: list[str] = []
    if not schema:
        return problems
    if not isinstance(arguments, Mapping):
        return ["arguments must be an object"]
    schema_type = schema.get("type")
    if schema_type == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        required = schema.get("required") or []
        for key in required:
            if key not in arguments:
                problems.append(f"missing required argument: {key}")
        if schema.get("additionalProperties") is False:
            for key in arguments:
                if key not in props:
                    problems.append(f"unexpected argument: {key}")
        for key, value in arguments.items():
            prop_schema = props.get(key) if isinstance(props, Mapping) else None
            if isinstance(prop_schema, Mapping):
                problems.extend(_validate_value(key, value, prop_schema))
    return problems


def _validate_value(name: str, value: Any, schema: Mapping[str, Any]) -> list[str]:
    problems: list[str] = []
    expected = schema.get("type")
    if expected:
        types = expected if isinstance(expected, list) else [expected]
        allowed = tuple(t for item in types for t in _JSON_TYPES.get(item, ()))
        if allowed and not isinstance(value, allowed):
            problems.append(
                f"argument {name!r} must be {expected}, got {type(value).__name__}"
            )
            return problems
        if "integer" in types and isinstance(value, bool):
            problems.append(f"argument {name!r} must be integer, got boolean")
            return problems
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"argument {name!r} must be one of {schema['enum']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            problems.append(f"argument {name!r} must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            problems.append(f"argument {name!r} must be <= {schema['maximum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            problems.append(f"argument {name!r} must have length >= {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            problems.append(f"argument {name!r} must have length <= {schema['maxLength']}")
    if isinstance(value, (list, tuple)) and isinstance(schema.get("items"), Mapping):
        for index, item in enumerate(value):
            problems.extend(_validate_value(f"{name}[{index}]", item, schema["items"]))
    return problems


@dataclass
class PluginTool:
    """One tool exposed by a plugin."""

    name: str
    description: str = ""
    parameters: dict[str, Any] = field(default_factory=dict)
    handler: Callable[..., Any] | None = None
    read_only: bool = False

    def __post_init__(self) -> None:
        self.name = str(self.name or "").strip()
        if not _TOOL_NAME_RE.match(self.name):
            raise PluginError(f"invalid tool name: {self.name!r}")
        self.description = str(self.description or "")
        self.parameters = dict(self.parameters or {})
        if self.parameters and "type" not in self.parameters:
            self.parameters["type"] = "object"
        if self.handler is not None and not callable(self.handler):
            raise PluginError(f"tool {self.name!r}: handler must be callable")
        self.read_only = bool(self.read_only)

    def to_spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description,
                        parameters=dict(self.parameters),
                        read_only=self.read_only)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": dict(self.parameters),
            "read_only": self.read_only,
        }

    def invoke(self, arguments: Mapping[str, Any] | None = None, *,
               raise_errors: bool = False) -> ToolResult:
        """Validate arguments, call the handler and normalize the result."""
        args = dict(arguments or {})
        problems = validate_arguments(self.parameters, args)
        if problems:
            message = "; ".join(problems)
            if raise_errors:
                raise PluginError(f"invalid arguments for tool {self.name!r}: {message}")
            return ToolResult(text=f"invalid arguments for tool {self.name!r}: {message}",
                              is_error=True)
        if self.handler is None:
            message = f"tool {self.name!r} has no handler"
            if raise_errors:
                raise PluginError(message)
            return ToolResult(text=message, is_error=True)
        try:
            return _wrap_tool_result(self.handler(**args))
        except Exception as exc:  # noqa: BLE001 - tool errors become structured results
            if raise_errors:
                raise
            return ToolResult(text=f"{type(exc).__name__}: {exc}", is_error=True)


class PluginToolRegistry:
    """Name -> tool registry shared by all enabled plugins."""

    def __init__(self):
        self._tools: dict[str, PluginTool] = {}
        self._owners: dict[str, str] = {}
        self._lock = threading.RLock()

    # ---- registration --------------------------------------------------
    def register(self, tool: PluginTool, *, plugin_name: str | None = None,
                 replace: bool = False) -> PluginTool:
        if not isinstance(tool, PluginTool):
            raise PluginError("tool registry accepts PluginTool instances")
        with self._lock:
            if tool.name in self._tools and not replace:
                owner = self._owners.get(tool.name)
                raise PluginError(
                    f"tool {tool.name!r} is already registered"
                    + (f" by plugin {owner!r}" if owner else "")
                )
            self._tools[tool.name] = tool
            self._owners[tool.name] = str(plugin_name or "")
        return tool

    def register_many(self, tools: Iterable[PluginTool], *, plugin_name: str | None = None,
                      replace: bool = False) -> list[PluginTool]:
        registered: list[PluginTool] = []
        try:
            for tool in tools:
                registered.append(self.register(tool, plugin_name=plugin_name,
                                                replace=replace))
        except Exception:
            for tool in registered:
                self.unregister(tool.name)
            raise
        return registered

    def unregister(self, name: str) -> PluginTool | None:
        with self._lock:
            tool = self._tools.pop(str(name), None)
            self._owners.pop(str(name), None)
            return tool

    def unregister_plugin(self, plugin_name: str) -> list[str]:
        name = str(plugin_name)
        with self._lock:
            names = [key for key, owner in self._owners.items() if owner == name]
            for key in names:
                self._tools.pop(key, None)
                self._owners.pop(key, None)
        return names

    # ---- lookup --------------------------------------------------------
    def get(self, name: str) -> PluginTool | None:
        with self._lock:
            return self._tools.get(str(name))

    def require(self, name: str) -> PluginTool:
        tool = self.get(name)
        if tool is None:
            raise PluginError(f"plugin tool not found: {name!r}")
        return tool

    def contains(self, name: str) -> bool:
        with self._lock:
            return str(name) in self._tools

    def names(self, *, plugin_name: str | None = None) -> list[str]:
        with self._lock:
            if plugin_name is None:
                return sorted(self._tools)
            owner = str(plugin_name)
            return sorted(key for key, value in self._owners.items() if value == owner)

    def tools(self, *, plugin_name: str | None = None) -> list[PluginTool]:
        with self._lock:
            if plugin_name is None:
                return [self._tools[key] for key in sorted(self._tools)]
            owner = str(plugin_name)
            return [self._tools[key] for key in sorted(self._tools)
                    if self._owners.get(key) == owner]

    def specs(self, *, plugin_name: str | None = None) -> list[ToolSpec]:
        return [tool.to_spec() for tool in self.tools(plugin_name=plugin_name)]

    def call(self, name: str, arguments: Mapping[str, Any] | None = None,
             *, raise_errors: bool = False) -> ToolResult:
        return self.require(name).invoke(arguments, raise_errors=raise_errors)

    def __len__(self) -> int:
        with self._lock:
            return len(self._tools)

    def __repr__(self) -> str:
        return f"<PluginToolRegistry tools={len(self)}>"


# ---------------------------------------------------------------------------
# BasePlugin
# ---------------------------------------------------------------------------

def _coerce_manifest(manifest: Any, kwargs: Mapping[str, Any]) -> Manifest:
    if manifest is None:
        return Manifest(**dict(kwargs))
    if isinstance(manifest, Manifest):
        return manifest
    if isinstance(manifest, PluginManifest):
        return Manifest(
            name=manifest.name,
            version=manifest.version,
            description=manifest.description,
            entrypoint=manifest.entry_point or manifest.metadata.get("entrypoint", "plugin.py"),
            dependencies=dict(manifest.dependencies),
            min_core_version=manifest.metadata.get("min_core_version", "1.0.0"),
            api_version=manifest.api_version,
            author=manifest.author,
            capabilities=list(manifest.capabilities),
            metadata=dict(manifest.metadata),
        )
    if isinstance(manifest, Mapping):
        return Manifest.from_dict(manifest)
    if isinstance(manifest, (str, bytes)):
        return Manifest.from_dict(json.loads(manifest))
    raise PluginError(f"unsupported manifest type: {type(manifest).__name__}")


class BasePlugin(PluginInterface):
    """Convenience base class implementing the plugin lifecycle and tools."""

    #: Subclasses may override to report real-world verification honestly.
    verification_status = "NOT VERIFIED"

    def __init__(self, manifest: Any = None, *, tools: Iterable[PluginTool] | None = None,
                 name: str | None = None, version: str | None = None,
                 description: str | None = None, entrypoint: str | None = None,
                 dependencies: Mapping[str, str] | None = None,
                 min_core_version: str | None = None, api_version: str | None = None,
                 author: str | None = None, capabilities: Iterable[str] | None = None,
                 metadata: Mapping[str, Any] | None = None):
        kwargs: dict[str, Any] = {}
        if name is not None:
            kwargs["name"] = name
        if version is not None:
            kwargs["version"] = version
        if description is not None:
            kwargs["description"] = description
        if entrypoint is not None:
            kwargs["entrypoint"] = entrypoint
        if dependencies is not None:
            kwargs["dependencies"] = dict(dependencies)
        if min_core_version is not None:
            kwargs["min_core_version"] = min_core_version
        if api_version is not None:
            kwargs["api_version"] = api_version
        if author is not None:
            kwargs["author"] = author
        if capabilities is not None:
            kwargs["capabilities"] = list(capabilities)
        if metadata is not None:
            kwargs["metadata"] = dict(metadata)
        self.manifest = _coerce_manifest(manifest, kwargs)
        self.context: PluginContext | None = None
        self._tools: dict[str, PluginTool] = {}
        self._own_registry = PluginToolRegistry()
        self._installed = False
        self._enabled = False
        self._state = "created"
        for tool in tools or []:
            self.add_tool(tool)

    # ---- manifest ------------------------------------------------------
    def get_manifest(self) -> PluginManifest:
        return self.manifest.to_plugin_manifest()

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def version(self) -> str:
        return self.manifest.version

    def get_version(self) -> str:
        """Explicit accessor kept for PluginInterface-style callers."""
        return self.version

    def get_name(self) -> str:
        return self.name

    @property
    def installed(self) -> bool:
        return self._installed

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def state(self) -> str:
        return self._state

    # ---- tools ---------------------------------------------------------
    def add_tool(self, tool: PluginTool | str | None = None, *,
                 name: str | None = None, description: str = "",
                 parameters: Mapping[str, Any] | None = None,
                 handler: Callable[..., Any] | None = None,
                 read_only: bool = False) -> PluginTool:
        """Register a tool definition on this plugin (no external side effect)."""
        if isinstance(tool, PluginTool):
            entry = tool
        else:
            tool_name = name or (tool if isinstance(tool, str) else None)
            if not tool_name:
                raise PluginError("add_tool requires a PluginTool or a tool name")
            entry = PluginTool(name=str(tool_name), description=description,
                               parameters=dict(parameters or {}),
                               handler=handler, read_only=read_only)
        if entry.name in self._tools:
            raise PluginError(f"plugin {self.name!r}: duplicate tool {entry.name!r}")
        self._tools[entry.name] = entry
        return entry

    def tool(self, name: str, description: str = "",
             parameters: Mapping[str, Any] | None = None, *, read_only: bool = False):
        """Decorator helper: ``@plugin.tool("x", "...", schema)``."""

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.add_tool(name=name, description=description,
                          parameters=parameters, handler=fn, read_only=read_only)
            return fn

        return decorator

    def list_tools(self) -> list[PluginTool]:
        return list(self._tools.values())

    def tool_names(self) -> list[str]:
        return sorted(self._tools)

    def get_tool(self, name: str) -> PluginTool | None:
        return self._tools.get(str(name))

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None, *,
                  raise_errors: bool = False) -> ToolResult:
        tool = self.get_tool(name)
        if tool is None:
            raise PluginError(f"plugin {self.name!r} has no tool {name!r}")
        return tool.invoke(arguments, raise_errors=raise_errors)

    # ---- tool registry -------------------------------------------------
    def _registry(self) -> PluginToolRegistry:
        if self.context is not None:
            extra = getattr(self.context, "extra", {}) or {}
            registry = extra.get("tool_registry")
            if registry is not None and hasattr(registry, "register"):
                return registry
            registry = getattr(self.context, "tool_registry", None)
            if registry is not None and hasattr(registry, "register"):
                return registry
        return self._own_registry

    def _register_tools(self) -> None:
        registry = self._registry()
        if not self._tools:
            return
        registry.register_many(self._tools.values(), plugin_name=self.name)

    def _unregister_tools(self) -> list[str]:
        registry = self._registry()
        names = registry.names(plugin_name=self.name)
        if names:
            registry.unregister_plugin(self.name)
        return names

    # ---- services ------------------------------------------------------
    @property
    def computer(self):
        """Optional ComputerInterface supplied by the composition root."""
        if self.context is None:
            return None
        extra = getattr(self.context, "extra", {}) or {}
        return extra.get("computer")

    @property
    def locator(self):
        """Optional LocatorInterface supplied by the composition root."""
        if self.context is None:
            return None
        extra = getattr(self.context, "extra", {}) or {}
        return extra.get("locator")

    def require_computer(self):
        if self.computer is None:
            raise PluginError(
                f"plugin {self.name!r} needs a Computer; pass one via "
                "PluginContext.extra['computer']"
            )
        return self.computer

    def require_locator(self):
        if self.locator is None:
            raise PluginError(
                f"plugin {self.name!r} needs a Locator; pass one via "
                "PluginContext.extra['locator']"
            )
        return self.locator

    # ---- PluginInterface lifecycle -------------------------------------
    def install(self, context: PluginContext | None = None) -> None:
        self.context = context
        self.on_install(context)
        self._installed = True
        self._state = "installed"

    def enable(self) -> None:
        if self._enabled:
            return
        registered: list[str] = []
        try:
            registry = self._registry()
            before = set(registry.names())
            self._register_tools()
            registered = sorted(set(registry.names()) - before)
            self.on_enable()
        except Exception as exc:  # noqa: BLE001 - keep registry consistent
            for name in registered:
                registry.unregister(name)
            raise PluginError(
                f"plugin {self.name!r} enable failed: {type(exc).__name__}: {exc}"
            ) from exc
        self._enabled = True
        self._state = "enabled"

    def disable(self) -> None:
        if not self._enabled:
            return
        try:
            self._unregister_tools()
            self.on_disable()
        finally:
            self._enabled = False
            self._state = "disabled"

    def uninstall(self) -> None:
        try:
            if self._enabled:
                self.disable()
            self._unregister_tools()
            self.on_uninstall()
        finally:
            self._enabled = False
            self._installed = False
            self._state = "uninstalled"

    # ---- subclass hooks ------------------------------------------------
    def on_install(self, context: PluginContext | None) -> None:
        """Allocate resources.  Tools are not registered here."""

    def on_enable(self) -> None:
        """Start behaviour; tools have already been registered."""

    def on_disable(self) -> None:
        """Stop behaviour; tools have already been unregistered."""

    def on_uninstall(self) -> None:
        """Release resources; tools are unregistered before this call."""

    def __repr__(self) -> str:
        return (f"<{type(self).__name__} {self.name!r}@{self.version} "
                f"state={self._state!r} tools={len(self._tools)}>")


__all__ = [
    "PluginTool",
    "PluginToolRegistry",
    "BasePlugin",
    "validate_arguments",
]
