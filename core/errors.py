#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core.errors —— Vision Computer error hierarchy (standard library only).

This module defines the *new* error vocabulary used by the architecture.
Legacy error classes keep working because the root compatibility modules
re-export these names (``computer_tools.ToolError``,
``computer_windows.WindowError``, ``vision_match.MatchError``, ...).

Design rules
------------
* Every error carries a stable ``code`` and optional structured ``details``.
* ``str(error)`` is the human readable message, identical to the message the
  legacy code raised, so tool result text and CLI output do not change.
* ``to_dict()`` is JSON-friendly for logging, MCP/REST responses and events.
"""
from __future__ import annotations

from typing import Any


class VisionComputerError(Exception):
    """Base class for every error raised by the new architecture."""

    code = "vision_computer.error"

    def __init__(self, message: str = "", *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = "" if message is None else str(message)
        self.details: dict[str, Any] = dict(details or {})

    def __str__(self) -> str:
        return self.message

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": type(self).__name__, "code": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out


# ---------------------------------------------------------------------------
# Configuration / composition
# ---------------------------------------------------------------------------

class ConfigurationError(VisionComputerError):
    code = "vision_computer.configuration_error"


# ---------------------------------------------------------------------------
# Runtime registries
# ---------------------------------------------------------------------------

class RegistryError(VisionComputerError):
    code = "vision_computer.registry_error"


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

class LifecycleError(VisionComputerError):
    code = "vision_computer.lifecycle_error"


# ---------------------------------------------------------------------------
# Computer port
# ---------------------------------------------------------------------------

class ComputerError(VisionComputerError):
    code = "vision_computer.computer_error"


class ComputerConnectionError(ComputerError):
    code = "vision_computer.computer_connection_error"


class ActionTimeoutError(ComputerError):
    """An action exceeded its ``timeout`` budget."""

    code = "vision_computer.action_timeout"


class ActionCancelledError(ComputerError):
    """An action was stopped through a cancellation token."""

    code = "vision_computer.action_cancelled"


class CoordinateError(ComputerError):
    """A coordinate could not be mapped (out of bounds, no mapping, ...)."""

    code = "vision_computer.coordinate_error"


class UnsupportedCapabilityError(ComputerError):
    code = "vision_computer.unsupported_capability"


class WindowError(ComputerError):
    """Window lookup/focus failure (legacy ``computer_windows.WindowError``)."""

    code = "vision_computer.window_error"


# ---------------------------------------------------------------------------
# Locator port
# ---------------------------------------------------------------------------

class LocatorError(VisionComputerError):
    code = "vision_computer.locator_error"


class MatchError(LocatorError):
    """Template matching failure (legacy ``vision_match.MatchError``)."""

    code = "vision_computer.match_error"


class TemplateNotFoundError(LocatorError):
    code = "vision_computer.template_not_found"


# ---------------------------------------------------------------------------
# Tool layer
# ---------------------------------------------------------------------------

class ToolError(VisionComputerError):
    """Recoverable, model-correctable tool error (legacy ``ToolError``)."""

    code = "vision_computer.tool_error"


# ---------------------------------------------------------------------------
# Rule engine (reserved; local_engine keeps its legacy class in Phase 1)
# ---------------------------------------------------------------------------

class RuleError(VisionComputerError):
    code = "vision_computer.rule_error"


# ---------------------------------------------------------------------------
# Plugins
# ---------------------------------------------------------------------------

class PluginError(VisionComputerError):
    code = "vision_computer.plugin_error"


class DependencyError(PluginError):
    code = "vision_computer.dependency_error"


class DependencyCycleError(DependencyError):
    code = "vision_computer.dependency_cycle"


class VersionConflictError(DependencyError):
    code = "vision_computer.version_conflict"


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

class StorageError(VisionComputerError):
    code = "vision_computer.storage_error"


# ---------------------------------------------------------------------------
# Compatibility
# ---------------------------------------------------------------------------

class CompatibilityError(VisionComputerError):
    code = "vision_computer.compatibility_error"


__all__ = [
    "VisionComputerError",
    "ConfigurationError",
    "RegistryError",
    "LifecycleError",
    "ComputerError",
    "ComputerConnectionError",
    "ActionTimeoutError",
    "ActionCancelledError",
    "CoordinateError",
    "UnsupportedCapabilityError",
    "WindowError",
    "LocatorError",
    "MatchError",
    "TemplateNotFoundError",
    "ToolError",
    "RuleError",
    "PluginError",
    "DependencyError",
    "DependencyCycleError",
    "VersionConflictError",
    "StorageError",
    "CompatibilityError",
]
