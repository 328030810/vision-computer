#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""automation —— Macro Engine and Rule Engine (abstract ports only).

Both engines depend exclusively on
:class:`interfaces.computer.ComputerInterface` and
:class:`interfaces.locator.LocatorInterface` plus :mod:`core`.  They never
import a concrete backend, a locator implementation or an AI SDK; application
automation (WeChat, browsers, Excel, ...) belongs in ``plugins/``.
"""
from __future__ import annotations

from vision_computer.automation.actions import (
    ActionDispatcher,
    anchor_box,
    describe,
    render_arguments,
    scale_input,
    scale_region,
)
from vision_computer.automation.conditions import (
    AllCondition,
    AnyCondition,
    CallableCondition,
    Condition,
    ConditionContext,
    ConditionResult,
    ConstantCondition,
    ImageCondition,
    NotCondition,
    VariableCondition,
    build_condition,
)
from vision_computer.automation.errors import (
    ActionExecutionError,
    AutomationError,
    ConditionError,
    UnsupportedActionError,
)
from vision_computer.automation.macro_engine import (
    MacroEngine,
    MacroError,
    MacroResult,
    MacroStep,
    MacroTimeoutError,
    StepRecord,
)
from vision_computer.automation.rule_engine import (
    PauseContext,
    PauseEvent,
    PauseRecord,
    Rule,
    RuleEngine,
    RuleEngineError,
    RuleEngineResult,
    RuleExecution,
    RuleSet,
    build_rule,
    build_rules,
)

__all__ = [
    "ActionDispatcher",
    "anchor_box",
    "describe",
    "render_arguments",
    "scale_input",
    "scale_region",
    "Condition",
    "ConditionContext",
    "ConditionResult",
    "ConstantCondition",
    "ImageCondition",
    "VariableCondition",
    "AllCondition",
    "AnyCondition",
    "NotCondition",
    "CallableCondition",
    "build_condition",
    "AutomationError",
    "ActionExecutionError",
    "UnsupportedActionError",
    "ConditionError",
    "MacroEngine",
    "MacroError",
    "MacroTimeoutError",
    "MacroStep",
    "StepRecord",
    "MacroResult",
    "RuleEngine",
    "RuleEngineError",
    "RuleSet",
    "Rule",
    "RuleExecution",
    "RuleEngineResult",
    "PauseContext",
    "PauseEvent",
    "PauseRecord",
    "build_rule",
    "build_rules",
]
