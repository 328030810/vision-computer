#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""automation.errors —— error types for the Automation Engine.

Only :mod:`core` and the standard library are imported here, keeping the
automation package independent from concrete Computer/Locator backends and
from any AI SDK.
"""
from __future__ import annotations

from vision_computer.core.errors import VisionComputerError


class AutomationError(VisionComputerError):
    """Base class for every automation failure."""

    code = "vision_computer.automation_error"


class ActionExecutionError(AutomationError):
    """An action could not be dispatched or returned a failed result."""

    code = "vision_computer.action_execution_error"

    def __init__(self, message: str = "", *, outcome=None, details=None):
        super().__init__(message, details=dict(details or {}))
        self.outcome = outcome


class UnsupportedActionError(AutomationError):
    """The ComputerInterface port cannot express the requested action."""

    code = "vision_computer.unsupported_action"


class ConditionError(AutomationError):
    """A condition could not be built or evaluated."""

    code = "vision_computer.condition_error"


__all__ = [
    "AutomationError",
    "ActionExecutionError",
    "UnsupportedActionError",
    "ConditionError",
]
