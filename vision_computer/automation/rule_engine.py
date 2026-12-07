#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""automation.rule_engine —— reactive rule engine on abstract ports.

A rule binds a *condition* (normally "is this image on screen?") to a list of
actions.  The engine polls the screen, evaluates rules in order, fires the
first matching rule and records everything it did.

Only :class:`interfaces.computer.ComputerInterface`,
:class:`interfaces.locator.LocatorInterface`, :mod:`core` and sibling
automation modules are imported — never a backend, locator implementation or
AI SDK.

New in Phase 4
--------------
* declarative conditions (image / variable / all / any / not / callable);
* pause on captcha or verification: a rule may set ``pause_on`` and/or the
  engine may receive a ``pause_detector`` callable.  The loop enters a PAUSED
  state, invokes ``on_pause`` and blocks until :meth:`RuleEngine.resume` is
  called (or ``pause_timeout`` expires);
* structured execution recording (one record per fired rule plus one record
  per pause);
* ``dry_run`` mode that evaluates conditions but never injects input.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from vision_computer.core.errors import RuleError
from vision_computer.interfaces.computer import ComputerInterface
from vision_computer.interfaces.locator import LocatorInterface

from vision_computer.automation.actions import (
    RULE_FORBIDDEN_ACTIONS,
    ActionDispatcher,
    describe,
    render_arguments,
    scale_input,
)
from vision_computer.automation.conditions import (
    Condition,
    ConditionContext,
    ConditionResult,
    ImageCondition,
    build_condition,
)


class RuleEngineError(RuleError):
    """A rule set is malformed or the engine cannot continue."""

    code = "vision_computer.rule_engine_error"


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Rule:
    """One condition -> actions binding."""

    name: str
    condition: Condition
    actions: list[dict[str, Any]] = field(default_factory=list)
    threshold: float = 0.85
    region: Any = None
    scale: Any = None
    cooldown: float = 1.0
    max_times: int = 0
    after: float = 0.3
    pause_on: str | None = None
    pause_timeout: float | None = None
    on_pause_timeout: str = "stop"
    image: str | None = None
    is_stop: bool = False
    index: int = 0
    times: int = 0
    last: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.name = str(self.name or "").strip()
        if not self.name:
            raise RuleEngineError("rule name must not be empty")
        self.actions = [dict(action or {}) for action in (self.actions or [])]
        self.cooldown = max(0.0, float(self.cooldown))
        self.max_times = max(0, int(self.max_times))
        self.after = max(0.0, float(self.after))
        if self.pause_on is not None:
            self.pause_on = str(self.pause_on)
        if self.pause_timeout is not None:
            self.pause_timeout = max(0.0, float(self.pause_timeout))
        if self.on_pause_timeout not in ("stop", "continue"):
            raise RuleEngineError(
                f"rule {self.name!r}: on_pause_timeout must be stop/continue"
            )
        if isinstance(self.condition, ImageCondition) and self.image is None:
            self.image = str(self.condition.image)

    def can_fire(self, now: float) -> bool:
        if self.max_times and self.times >= self.max_times:
            return False
        if self.last and now - self.last < self.cooldown:
            return False
        return True

    def evaluate(self, context: ConditionContext) -> ConditionResult:
        return self.condition.evaluate(context)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "condition": self.condition.to_dict(),
            "actions": [dict(a) for a in self.actions],
            "cooldown": self.cooldown,
            "max_times": self.max_times,
            "after": self.after,
            "times": self.times,
        }
        if self.image is not None:
            out["image"] = self.image
        if self.pause_on:
            out["pause_on"] = self.pause_on
        if self.pause_timeout is not None:
            out["pause_timeout"] = self.pause_timeout
        if self.on_pause_timeout != "stop":
            out["on_pause_timeout"] = self.on_pause_timeout
        return out


@dataclass
class RuleSet:
    """Parsed rules file."""

    rules: list[Rule] = field(default_factory=list)
    stop: Rule | None = None
    idle: list[Rule] = field(default_factory=list)
    recorded_size: tuple[int, int] | None = None
    goal: str = ""
    unknown_after: float | None = None
    base_dir: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "recorded_size": list(self.recorded_size) if self.recorded_size else None,
            "unknown_after": self.unknown_after,
            "rules": [rule.to_dict() for rule in self.rules],
            "stop": self.stop.to_dict() if self.stop else None,
            "idle": [rule.to_dict() for rule in self.idle],
        }


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------

@dataclass
class PauseRecord:
    reason: str
    rule: str | None = None
    requested_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    duration_ms: float = 0.0
    resumed: bool = False
    timed_out: bool = False
    cancelled: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "rule": self.rule,
            "requested_at": self.requested_at,
            "finished_at": self.finished_at,
            "duration_ms": round(self.duration_ms, 3),
            "resumed": self.resumed,
            "timed_out": self.timed_out,
            "cancelled": self.cancelled,
            "error": self.error,
        }


@dataclass
class PauseEvent:
    """Passed to ``on_pause``; call :meth:`resume` to continue the loop."""

    engine: Any
    reason: str
    rule: Rule | None = None
    screenshot: Any = None
    match: ConditionResult | None = None
    timeout: float | None = None
    requested_at: float = field(default_factory=time.time)

    def resume(self) -> None:
        """Convenience alias for ``engine.resume()``."""
        self.engine.resume()

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "rule": self.rule.name if self.rule else None,
            "timeout": self.timeout,
            "requested_at": self.requested_at,
            "match": self.match.to_dict() if self.match else None,
        }


@dataclass
class RuleExecution:
    """Record of one fired (or attempted) rule."""

    rule: str
    index: int
    status: str = "ok"  # ok | failed | skipped | pause_timeout | cancelled | error
    matched: bool = True
    confidence: float | None = None
    bbox: dict[str, Any] | None = None
    actions: list[dict[str, Any]] = field(default_factory=list)
    pause: PauseRecord | None = None
    started_at: float = field(default_factory=time.time)
    duration_ms: float = 0.0
    error: str | None = None
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule": self.rule,
            "index": self.index,
            "status": self.status,
            "matched": self.matched,
            "confidence": self.confidence,
            "bbox": dict(self.bbox) if self.bbox else None,
            "actions": [dict(a) for a in self.actions],
            "duration_ms": round(self.duration_ms, 3),
            "dry_run": self.dry_run,
        }
        if self.pause is not None:
            out["pause"] = self.pause.to_dict()
        if self.error:
            out["error"] = self.error
        return out


@dataclass
class RuleEngineResult:
    """Structured result of :meth:`RuleEngine.run`."""

    status: str  # stopped | timeout | max_actions | unknown_screen | assist_limit
    #                             | pause_timeout | cancelled | error
    fired: int = 0
    elapsed: float = 0.0
    cycles: int = 0
    slowest_ms: int = 0
    unknowns: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    executions: list[RuleExecution] = field(default_factory=list)
    pauses: list[PauseRecord] = field(default_factory=list)
    errors: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in ("stopped", "max_actions")

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, key)
        except AttributeError as exc:
            raise KeyError(key) from exc

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "ok": self.ok,
            "fired": self.fired,
            "elapsed": round(self.elapsed, 4),
            "cycles": self.cycles,
            "slowest_ms": self.slowest_ms,
            "unknowns": self.unknowns,
            "counts": dict(self.counts),
            "errors": self.errors,
            "error": self.error,
            "executions": [record.to_dict() for record in self.executions],
            "pauses": [pause.to_dict() for pause in self.pauses],
        }


# ---------------------------------------------------------------------------
# Rule building
# ---------------------------------------------------------------------------

def _resolve_image(image: Any, base_dir: Path | None) -> Any:
    if not isinstance(image, (str, Path)):
        return image
    path = Path(image)
    if path.is_absolute():
        return str(path)
    if base_dir is None:
        return str(path)
    # Absolute so ConditionContext.resolve_template does not prepend base_dir
    # a second time.
    return str((Path(base_dir) / path).resolve())


def _validate_actions(actions: Any, rule_name: str) -> list[dict[str, Any]]:
    if not isinstance(actions, (list, tuple)):
        raise RuleEngineError(f"rule {rule_name!r}: actions must be a list")
    result: list[dict[str, Any]] = []
    for action in actions:
        if not isinstance(action, Mapping) or not action.get("name"):
            raise RuleEngineError(f"rule {rule_name!r}: every action needs a 'name'")
        name = str(action["name"])
        if name in RULE_FORBIDDEN_ACTIONS or not ActionDispatcher.supports_name(name):
            raise RuleEngineError(
                f"rule {rule_name!r}: unsupported action {name!r}"
            )
        result.append(dict(action))
    if not result:
        raise RuleEngineError(f"rule {rule_name!r}: no actions")
    return result


def build_rule(data: Mapping[str, Any], *, index: int, base_dir: Path | None,
               is_stop: bool = False) -> Rule:
    """Build one :class:`Rule` from JSON data."""
    if not isinstance(data, Mapping):
        raise RuleEngineError(f"rule {index} must be an object")
    name = str(data.get("name") or ("stop_when" if is_stop else f"rule{index}"))
    threshold = float(data.get("threshold", 0.85))
    region = data.get("region")
    scale = data.get("scale")
    if isinstance(scale, (list, tuple)):
        scale = tuple(scale)

    condition_spec = data.get("condition", data.get("when"))
    if condition_spec is not None:
        condition = build_condition(condition_spec)
    elif data.get("image", data.get("template")) is not None:
        image = _resolve_image(data.get("image", data.get("template")), base_dir)
        condition = ImageCondition(
            image=image,
            present=bool(data.get("present", True)),
            threshold=threshold,
            region=region,
            scale=scale,
        )
    else:
        raise RuleEngineError(f"rule {name!r}: missing image/condition")

    actions = [] if is_stop else _validate_actions(data.get("actions"), name)
    max_times = int(data.get("max_times", 1 if data.get("once") else 0))
    pause_on = data.get("pause_on")
    if pause_on is None and data.get("pause_for_verification"):
        pause_on = "verification"

    return Rule(
        name=name,
        condition=condition,
        actions=actions,
        threshold=threshold,
        region=region,
        scale=scale,
        cooldown=float(data.get("cooldown", 1.0)),
        max_times=max_times,
        after=float(data.get("after", 0.3)),
        pause_on=None if pause_on is None else str(pause_on),
        pause_timeout=data.get("pause_timeout"),
        on_pause_timeout=str(data.get("on_pause_timeout", "stop")),
        image=(str(data.get("image")) if data.get("image") is not None else None),
        is_stop=is_stop,
        index=index,
        raw=dict(data),
    )


def build_rules(data: Mapping[str, Any], *, base_dir: str | Path | None = None) -> RuleSet:
    """Parse a legacy or Phase 4 rules object into a :class:`RuleSet`."""
    if not isinstance(data, Mapping):
        raise RuleEngineError("rules JSON must be an object")
    base = Path(base_dir) if base_dir is not None else None
    recorded = data.get("screen")
    recorded_size = None
    if isinstance(recorded, (list, tuple)) and len(recorded) == 2:
        try:
            recorded_size = (int(recorded[0]), int(recorded[1]))
        except (TypeError, ValueError) as exc:
            raise RuleEngineError(f"invalid recorded screen size: {recorded!r}") from exc
    raw_rules = data.get("rules") or []
    if not isinstance(raw_rules, (list, tuple)):
        raise RuleEngineError("'rules' must be a list")
    rules = [build_rule(item, index=i + 1, base_dir=base)
             for i, item in enumerate(raw_rules)]
    stop = (build_rule(data["stop_when"], index=0, base_dir=base, is_stop=True)
            if data.get("stop_when") else None)
    idle = [build_rule({"name": f"idle{i + 1}", **dict(item)}, index=0,
                       base_dir=base, is_stop=True)
            for i, item in enumerate(data.get("idle") or [])]
    unknown_after = data.get("unknown_after")
    return RuleSet(
        rules=rules,
        stop=stop,
        idle=idle,
        recorded_size=recorded_size,
        goal=str(data.get("goal") or data.get("task") or ""),
        unknown_after=(None if unknown_after is None else float(unknown_after)),
        base_dir=base,
    )


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

_UNSET = object()


def _cancelled_token(token: Any) -> bool:
    if token is None:
        return False
    for name in ("is_set", "is_cancelled"):
        fn = getattr(token, name, None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:  # noqa: BLE001
                return False
    cancelled = getattr(token, "cancelled", None)
    if isinstance(cancelled, bool):
        return cancelled
    if callable(cancelled):
        try:
            return bool(cancelled())
        except Exception:  # noqa: BLE001
            return False
    return False


class RuleEngine:
    """Poll the screen, evaluate rules and execute the first matching rule."""

    def __init__(self, computer: ComputerInterface,
                 locator: LocatorInterface | None = None, *,
                 base_dir: str | Path | None = None,
                 poll: float = 0.1,
                 timeout: float = 600.0,
                 max_actions: int = 10000,
                 unknown_after: float | None = None,
                 on_unknown: Callable[[int], bool] | None = None,
                 dry_run: bool = False,
                 pause_timeout: float | None = None,
                 pause_detector: Callable[[Any], Any] | None = None,
                 on_pause: Callable[[PauseEvent], Any] | None = None,
                 on_pause_timeout: str = "stop",
                 on_error: str = "stop",
                 variables: Mapping[str, Any] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 logger: Any = None,
                 event_bus: Any = None):
        if computer is None:
            raise ValueError("RuleEngine requires a ComputerInterface")
        self.computer = computer
        self.locator = locator
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self.poll = max(0.0, float(poll))
        self.timeout = max(0.0, float(timeout))
        self.max_actions = max(1, int(max_actions))
        self.unknown_after = None if unknown_after is None else max(0.0, float(unknown_after))
        self.on_unknown = on_unknown
        self.dry_run = bool(dry_run)
        self.pause_timeout = None if pause_timeout is None else max(0.0, float(pause_timeout))
        self.pause_detector = pause_detector
        self.on_pause = on_pause
        if on_pause_timeout not in ("stop", "continue"):
            raise ValueError("on_pause_timeout must be stop/continue")
        self.on_pause_timeout = on_pause_timeout
        if on_error not in ("stop", "continue"):
            raise ValueError("on_error must be stop/continue")
        self.on_error = on_error
        self.variables: dict[str, Any] = dict(variables or {})
        self._sleep = sleep
        self._clock = clock
        self.logger = logger
        self._events = event_bus

        self.ruleset: RuleSet | None = None
        self._template_cache: dict[str, Any] = {}
        self._dispatcher = ActionDispatcher(computer, dry_run=self.dry_run)

        self._lock = threading.RLock()
        self._pause_event = threading.Event()
        self._state = "idle"
        self._pause_reason = ""
        self._external_pause: tuple[str, float | None] | None = None
        self._cancel = threading.Event()
        self._cancel_reason = ""

    # ---- loading -------------------------------------------------------
    def load_rules(self, source: str | Path | Mapping[str, Any], *,
                   base_dir: str | Path | None = None) -> RuleSet:
        """Load a rules JSON file/mapping into ``self.ruleset``."""
        if isinstance(source, Mapping):
            data = dict(source)
            resolved = Path(base_dir) if base_dir is not None else self.base_dir
        else:
            path = Path(source)
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise RuleEngineError(f"cannot read rules {path}: {exc}") from exc
            resolved = Path(base_dir) if base_dir is not None else (self.base_dir or path.parent)
        self.base_dir = resolved
        ruleset = build_rules(data, base_dir=resolved)
        if not ruleset.rules and ruleset.stop is None:
            raise RuleEngineError("rules file has no rules")
        self.ruleset = ruleset
        if ruleset.unknown_after is not None:
            self.unknown_after = ruleset.unknown_after
        return ruleset

    # ---- single-rule helpers ------------------------------------------
    def add_rule(self, rule: Rule | Mapping[str, Any], *, index: int | None = None) -> Rule:
        """Append a rule to the current (or a new) rule set."""
        if isinstance(rule, Rule):
            parsed = rule
        elif isinstance(rule, Mapping):
            parsed = build_rule(rule, index=index or (
                len(self.ruleset.rules) + 1 if self.ruleset else 1),
                base_dir=self.base_dir)
        else:
            raise RuleEngineError("add_rule expects a Rule or a mapping")
        if self.ruleset is None:
            self.ruleset = RuleSet(base_dir=self.base_dir)
        self.ruleset.rules.append(parsed)
        return parsed

    def evaluate(self, rule: Rule, screenshot: Any = None, *,
                 dry_run: bool | None = None) -> ConditionResult:
        """Evaluate one rule's condition against a screenshot (public helper)."""
        if not isinstance(rule, Rule):
            raise RuleEngineError("evaluate expects a Rule")
        if screenshot is None:
            screenshot = self.computer.get_screenshot()
        size = getattr(screenshot, "size", None)
        current_size = ((int(size[0]), int(size[1]))
                        if isinstance(size, (tuple, list)) and len(size) == 2
                        and size[0] and size[1] else None)
        context = self._context(
            screenshot, current_size,
            self.dry_run if dry_run is None else bool(dry_run),
        )
        return rule.evaluate(context)

    def fire(self, rule: Rule, evaluation: ConditionResult | None = None,
             screenshot: Any = None, *, dry_run: bool | None = None,
             cancel_event: Any = None,
             should_stop: Callable[[], bool] | None = None) -> RuleExecution:
        """Fire one rule immediately (public helper; records the execution)."""
        if not isinstance(rule, Rule):
            raise RuleEngineError("fire expects a Rule")
        if screenshot is None:
            screenshot = self.computer.get_screenshot()
        if evaluation is None:
            evaluation = self.evaluate(rule, screenshot, dry_run=dry_run)
        size = getattr(screenshot, "size", None)
        current_size = ((int(size[0]), int(size[1]))
                        if isinstance(size, (tuple, list)) and len(size) == 2
                        and size[0] and size[1] else None)
        effective_dry = self.dry_run if dry_run is None else bool(dry_run)
        context = self._context(screenshot, current_size, effective_dry)
        execution = self._fire_rule(
            rule, evaluation, screenshot, context, current_size, effective_dry,
            cancel_event, should_stop, lambda _message: None,
        )
        if execution.status in ("ok", "failed"):
            rule.times += 1
            rule.last = self._clock()
        return execution

    # ---- pause / resume ------------------------------------------------
    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def is_paused(self) -> bool:
        return self.state == "paused"

    @property
    def pause_reason(self) -> str:
        with self._lock:
            return self._pause_reason

    def pause(self, reason: str = "manual", *, timeout: float | None = None) -> None:
        """Request a pause from another thread.

        The run loop notices the request at the next cycle and blocks until
        :meth:`resume` or ``timeout``.  Does not block the caller.
        """
        with self._lock:
            if self._state == "stopped":
                raise RuleEngineError("cannot pause a stopped engine")
            self._pause_reason = str(reason or "manual")
            self._external_pause = (self._pause_reason, timeout)
            self._pause_event.clear()
            self._state = "paused"
        self._emit("automation.rule.paused",
                   {"reason": self._pause_reason, "rule": None, "external": True})

    def resume(self) -> None:
        """Resume a paused engine (idempotent)."""
        with self._lock:
            if self._state == "stopped":
                return
            self._pause_event.set()
            if self._state == "paused":
                self._state = "running"
        self._emit("automation.rule.resumed",
                   {"reason": self._pause_reason, "rule": None})

    # ---- cancellation --------------------------------------------------
    def cancel(self, reason: str = "cancelled by caller") -> None:
        """Request cancellation from another thread (checked between cycles)."""
        self._cancel_reason = str(reason or "cancelled")
        self._cancel.set()

    def reset_cancel(self) -> None:
        self._cancel_reason = ""
        self._cancel.clear()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def _begin_rule_pause(self, reason: str, rule: Rule, screenshot: Any,
                          match: ConditionResult) -> PauseRecord:
        record = PauseRecord(reason=reason, rule=rule.name)
        timeout = rule.pause_timeout if rule.pause_timeout is not None else self.pause_timeout
        with self._lock:
            self._pause_reason = reason
            self._pause_event.clear()
            self._state = "paused"
        self._emit("automation.rule.paused",
                   {"reason": reason, "rule": rule.name, "timeout": timeout})
        if self.on_pause is not None:
            event = PauseEvent(engine=self, reason=reason, rule=rule,
                               screenshot=screenshot, match=match, timeout=timeout)
            try:
                self.on_pause(event)
            except Exception as exc:  # noqa: BLE001 - surface callback failures
                record.error = f"on_pause failed: {type(exc).__name__}: {exc}"
        return record

    def _wait_for_resume(self, record: PauseRecord, *, timeout: float | None,
                         cancel_event: Any,
                         should_stop: Callable[[], bool] | None) -> str:
        """Block until resumed/timeout/cancelled. Returns resumed|timeout|cancelled."""
        deadline = None if timeout is None else self._clock() + max(0.0, timeout)
        started = self._clock()
        outcome = "resumed"
        while not self._pause_event.is_set():
            if self._is_cancelled(cancel_event, should_stop):
                outcome = "cancelled"
                break
            if deadline is not None and self._clock() >= deadline:
                outcome = "timeout"
                break
            wait_for = 0.02 if deadline is None else max(
                0.0, min(0.05, deadline - self._clock()))
            self._pause_event.wait(wait_for)
        self._pause_event.clear()
        record.finished_at = time.time()
        record.duration_ms = max(0.0, (self._clock() - started) * 1000.0)
        record.resumed = outcome == "resumed"
        record.timed_out = outcome == "timeout"
        record.cancelled = outcome == "cancelled"
        with self._lock:
            if self._state == "paused":
                self._state = "running" if outcome == "resumed" else self._state
        if outcome == "resumed":
            self._emit("automation.rule.resumed",
                       {"reason": record.reason, "rule": record.rule,
                        "duration_ms": round(record.duration_ms, 3)})
        return outcome

    # ---- run -----------------------------------------------------------
    def run(self, rules: RuleSet | list[Rule] | None = None, *,
            poll: float | None = None,
            timeout: float | None = None,
            max_actions: int | None = None,
            unknown_after: Any = _UNSET,
            on_unknown: Any = _UNSET,
            dry_run: bool | None = None,
            cancel_event: Any = None,
            should_stop: Callable[[], bool] | None = None,
            on_fire: Callable[[RuleExecution], None] | None = None,
            log: Callable[[str], None] | None = None) -> RuleEngineResult:
        """Run the reactive loop until a stop condition/limit is reached."""
        if isinstance(rules, RuleSet):
            ruleset = rules
        elif isinstance(rules, list):
            ruleset = RuleSet(rules=list(rules), recorded_size=(
                self.ruleset.recorded_size if self.ruleset else None))
        else:
            ruleset = self.ruleset
        if ruleset is None or not (ruleset.rules or ruleset.stop):
            raise RuleEngineError("no rules are loaded")

        poll = self.poll if poll is None else max(0.0, float(poll))
        timeout = self.timeout if timeout is None else max(0.0, float(timeout))
        max_actions = self.max_actions if max_actions is None else max(1, int(max_actions))
        if unknown_after is _UNSET:
            unknown_after = self.unknown_after
        if unknown_after is not None:
            unknown_after = max(0.0, float(unknown_after))
        if on_unknown is _UNSET:
            on_unknown = self.on_unknown
        effective_dry = self.dry_run if dry_run is None else bool(dry_run)
        self._dispatcher.dry_run = effective_dry
        self._cancel_reason = ""
        with self._lock:
            self._state = "running"
        self._emit("automation.rule.started", {"dry_run": effective_dry})

        result = RuleEngineResult(status="timeout")
        started = self._clock()
        last_hit = started
        log = log or (lambda _message: None)

        try:
            while True:
                now = self._clock()
                if self._is_cancelled(cancel_event, should_stop):
                    result.status = "cancelled"
                    result.error = self._cancel_reason or "cancelled"
                    break
                if now - started > timeout:
                    result.status = "timeout"
                    break

                # A pause requested from another thread is honoured here.
                external = self._external_pause
                if external is not None:
                    self._external_pause = None
                    reason, pause_timeout = external
                    record = PauseRecord(reason=str(reason))
                    result.pauses.append(record)
                    outcome = self._wait_for_resume(
                        record,
                        timeout=pause_timeout if pause_timeout is not None else self.pause_timeout,
                        cancel_event=cancel_event, should_stop=should_stop)
                    if outcome == "cancelled":
                        result.status = "cancelled"
                        result.error = self._cancel_reason or "cancelled"
                        break
                    if outcome == "timeout":
                        result.status = "pause_timeout"
                        result.error = f"external pause ({reason}) timed out"
                        break

                cycle_start = self._clock()
                try:
                    screenshot = self.computer.get_screenshot()
                except Exception as exc:  # noqa: BLE001 - structured failure
                    result.status = "error"
                    result.error = f"screen capture failed: {type(exc).__name__}: {exc}"
                    break
                size = getattr(screenshot, "size", None)
                current_size = ((int(size[0]), int(size[1]))
                                if isinstance(size, (tuple, list)) and len(size) == 2
                                and size[0] and size[1] else None)
                result.cycles += 1
                context = self._context(screenshot, current_size, effective_dry)

                # 1. stop condition
                if ruleset.stop is not None:
                    try:
                        stop_result = ruleset.stop.evaluate(context)
                    except Exception as exc:  # noqa: BLE001
                        result.errors += 1
                        log(f"[stop rule error] {exc}")
                    else:
                        if stop_result.matched:
                            log(f"[stop] stop condition matched "
                                f"(confidence {self._confidence(stop_result):.2f})")
                            result.status = "stopped"
                            break

                # 2. rules
                hit: tuple[Rule, ConditionResult] | None = None
                for index, rule in enumerate(ruleset.rules, start=1):
                    if not rule.can_fire(now):
                        continue
                    try:
                        evaluation = rule.evaluate(context)
                    except Exception as exc:  # noqa: BLE001 - record and continue
                        result.errors += 1
                        record = RuleExecution(rule=rule.name, index=index,
                                               status="error",
                                               error=f"{type(exc).__name__}: {exc}",
                                               started_at=time.time())
                        result.executions.append(record)
                        log(f"[rule error] {rule.name}: {exc}")
                        continue
                    if evaluation.skipped or not evaluation.matched:
                        continue
                    hit = (rule, evaluation)
                    break
                result.slowest_ms = max(
                    result.slowest_ms,
                    int((self._clock() - cycle_start) * 1000),
                )

                if hit is not None:
                    rule, evaluation = hit
                    execution = self._fire_rule(
                        rule, evaluation, screenshot, context, current_size,
                        effective_dry, cancel_event, should_stop, log,
                    )
                    result.executions.append(execution)
                    if execution.pause is not None:
                        result.pauses.append(execution.pause)
                    if on_fire is not None:
                        try:
                            on_fire(execution)
                        except Exception:  # noqa: BLE001
                            pass
                    if execution.status == "cancelled":
                        result.status = "cancelled"
                        result.error = self._cancel_reason or "cancelled"
                        break
                    if execution.status == "pause_timeout":
                        if rule.on_pause_timeout == "continue":
                            rule.last = self._clock()
                            log(f"       pause timed out; continuing "
                                f"(on_pause_timeout=continue)")
                            continue
                        result.status = "pause_timeout"
                        result.error = f"pause on {execution.pause.reason if execution.pause else 'captcha'} timed out"
                        break
                    if execution.status == "failed" and self.on_error == "stop":
                        result.status = "error"
                        result.error = execution.error
                        break
                    if execution.status in ("ok", "failed"):
                        rule.times += 1
                        rule.last = self._clock()
                        result.fired += 1
                        last_hit = self._clock()
                        if result.fired >= max_actions:
                            result.status = "max_actions"
                            break
                    continue

                # 3. idle/unknown handling
                if unknown_after is not None:
                    idle_hit = False
                    for idle_rule in ruleset.idle:
                        try:
                            idle_result = idle_rule.evaluate(context)
                        except Exception as exc:  # noqa: BLE001
                            result.errors += 1
                            log(f"[idle rule error] {idle_rule.name}: {exc}")
                            continue
                        if idle_result.matched:
                            idle_hit = True
                            break
                    if idle_hit:
                        last_hit = self._clock()
                    elif self._clock() - last_hit >= unknown_after:
                        if on_unknown is None:
                            result.status = "unknown_screen"
                            break
                        result.unknowns += 1
                        try:
                            keep_going = bool(on_unknown(result.unknowns))
                        except Exception as exc:  # noqa: BLE001
                            result.status = "error"
                            result.error = f"on_unknown failed: {type(exc).__name__}: {exc}"
                            break
                        if not keep_going:
                            result.status = "assist_limit"
                            break
                        last_hit = self._clock()
                        continue

                if not self._interruptible_sleep(poll, cancel_event, should_stop):
                    result.status = "cancelled"
                    result.error = self._cancel_reason or "cancelled"
                    break
        finally:
            result.elapsed = max(0.0, self._clock() - started)
            result.counts = {rule.name: rule.times for rule in ruleset.rules}
            with self._lock:
                self._state = "stopped"
            self._emit("automation.rule.finished", result.to_dict())
        return result

    # ---- firing --------------------------------------------------------
    def _fire_rule(self, rule: Rule, evaluation: ConditionResult,
                   screenshot: Any, context: ConditionContext,
                   current_size: tuple[int, int] | None, dry_run: bool,
                   cancel_event: Any,
                   should_stop: Callable[[], bool] | None,
                   log: Callable[[str], None]) -> RuleExecution:
        started = time.time()
        execution = RuleExecution(
            rule=rule.name, index=rule.index,
            confidence=self._confidence(evaluation),
            bbox=evaluation.bbox.to_dict() if evaluation.bbox is not None else None,
            started_at=started, dry_run=dry_run,
        )
        log(f"  hit {rule.name!r} confidence {execution.confidence:.2f}")
        if evaluation.bbox is not None:
            log(f"       at {evaluation.bbox.center[0]:.0f},{evaluation.bbox.center[1]:.0f}")

        # ---- pause on captcha / verification --------------------------
        reason = rule.pause_on
        if self.pause_detector is not None:
            try:
                detected = self.pause_detector(PauseContext(
                    engine=self, rule=rule, screenshot=screenshot,
                    match=evaluation, variables=self.variables,
                ))
            except Exception as exc:  # noqa: BLE001 - detection must not crash the loop
                detected = None
                execution.error = f"pause_detector failed: {type(exc).__name__}: {exc}"
                self._emit("automation.rule.detector_failed",
                           {"rule": rule.name, "error": execution.error})
            if detected:
                reason = detected if isinstance(detected, str) else (reason or "captcha")
        if reason:
            pause_record = self._begin_rule_pause(str(reason), rule, screenshot, evaluation)
            execution.pause = pause_record
            timeout = (rule.pause_timeout if rule.pause_timeout is not None
                       else self.pause_timeout)
            log(f"       paused on {reason!r}"
                + (f" (timeout {timeout:g}s)" if timeout is not None else ""))
            outcome = self._wait_for_resume(
                pause_record, timeout=timeout, cancel_event=cancel_event,
                should_stop=should_stop)
            if outcome == "cancelled":
                execution.status = "cancelled"
                execution.error = "cancelled while paused"
                execution.duration_ms = (time.time() - started) * 1000.0
                return execution
            if outcome == "timeout":
                execution.status = "pause_timeout"
                execution.error = f"pause ({reason}) timed out after {timeout:g}s"
                execution.duration_ms = (time.time() - started) * 1000.0
                return execution
            log("       resumed")

        # ---- actions ---------------------------------------------------
        for action in rule.actions:
            name = str(action.get("name"))
            raw_input = dict(action.get("input") or {})
            prepared = render_arguments(raw_input, self.variables)
            prepared = scale_input(prepared, context.recorded_size, current_size)
            if action.get("at") == "match":
                if evaluation.bbox is None:
                    execution.status = "failed"
                    execution.error = f"action {name!r} uses at=match but no match bbox"
                    break
                dx, dy = action.get("offset", [0, 0])
                cx, cy = evaluation.bbox.center
                prepared["coordinate"] = [cx + dx * evaluation.scale[0],
                                          cy + dy * evaluation.scale[1]]
            if dry_run:
                execution.actions.append({
                    "name": name, "input": dict(prepared),
                    "ok": True, "dry_run": True,
                    "output": f"dry run: {describe(name, prepared)}",
                })
                continue
            outcome = self._dispatcher.execute(name, prepared)
            execution.actions.append({
                "name": name,
                "input": dict(prepared),
                "ok": bool(outcome.ok),
                "output": outcome.output,
                "error": outcome.error,
                "duration_ms": round(outcome.duration_ms, 3),
            })
            if not outcome.ok:
                execution.status = "failed"
                execution.error = f"action {name!r} failed: {outcome.error}"
                break
            try:
                delay = max(0.0, float(action.get("after", 0.05)))
            except (TypeError, ValueError):
                delay = 0.05
            if delay and not self._interruptible_sleep(delay, cancel_event, should_stop):
                execution.status = "cancelled"
                execution.error = "cancelled during action delay"
                break
        if execution.status == "ok" and not dry_run and rule.after > 0:
            if not self._interruptible_sleep(rule.after, cancel_event, should_stop):
                execution.status = "cancelled"
                execution.error = "cancelled after rule"
        execution.duration_ms = (time.time() - started) * 1000.0
        return execution

    # ---- helpers -------------------------------------------------------
    def capture(self, *, force: bool = False):
        return self.computer.get_screenshot()

    def _context(self, screenshot: Any, current_size: tuple[int, int] | None,
                 dry_run: bool) -> ConditionContext:
        return ConditionContext(
            computer=self.computer,
            locator=self.locator,
            variables=self.variables,
            base_dir=self.base_dir,
            screenshot=screenshot,
            dry_run=dry_run,
            recorded_size=(self.ruleset.recorded_size if self.ruleset else None),
            current_size=current_size,
            template_cache=self._template_cache,
        )

    @staticmethod
    def _confidence(result: ConditionResult) -> float:
        try:
            return float(result.details.get("confidence", -1.0))
        except (TypeError, ValueError):
            return -1.0

    def _is_cancelled(self, cancel_event: Any,
                      should_stop: Callable[[], bool] | None) -> bool:
        if self._cancel.is_set():
            self._cancel_reason = self._cancel_reason or "cancelled"
            return True
        if _cancelled_token(cancel_event):
            self._cancel_reason = self._cancel_reason or "cancelled"
            return True
        if should_stop is not None:
            try:
                if should_stop():
                    self._cancel_reason = self._cancel_reason or "stopped"
                    return True
            except Exception:  # noqa: BLE001
                return False
        return False

    def _interruptible_sleep(self, duration: float, cancel_event: Any,
                             should_stop: Callable[[], bool] | None) -> bool:
        deadline = self._clock() + max(0.0, float(duration))
        while True:
            if self._is_cancelled(cancel_event, should_stop):
                return False
            remaining = deadline - self._clock()
            if remaining <= 0:
                return True
            self._sleep(min(0.02, remaining))

    def _emit(self, name: str, payload: Any) -> None:
        if self._events is None:
            return
        try:
            self._events.emit(name, payload, source="automation.rule_engine")
        except Exception:  # noqa: BLE001
            pass


@dataclass
class PauseContext:
    """Input for a ``pause_detector`` callable."""

    engine: Any
    rule: Rule | None
    screenshot: Any
    match: ConditionResult | None
    variables: dict[str, Any] = field(default_factory=dict)


__all__ = [
    "RuleEngineError",
    "Rule",
    "RuleSet",
    "PauseRecord",
    "PauseEvent",
    "PauseContext",
    "RuleExecution",
    "RuleEngineResult",
    "build_rule",
    "build_rules",
    "RuleEngine",
]
