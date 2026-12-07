#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""automation.macro_engine —— sequential macro execution on abstract ports.

The engine executes recorded JSON macros (the same format produced by
``vision_agent --record``) using only:

* :class:`interfaces.computer.ComputerInterface` — all input/capture;
* :class:`interfaces.locator.LocatorInterface` — all image lookups;
* :mod:`core` models/errors and the sibling :mod:`automation` helpers.

It never imports ``computer/``, ``locator/`` implementations or an AI SDK.

Features
--------
* sequential step execution with the legacy 17-action vocabulary;
* conditional steps (``if`` / ``condition``) using image or variable conditions;
* per-step timeout (wall clock) with cooperative cancellation;
* retry with configurable attempts/delay;
* failure policy ``stop`` / ``continue``;
* execution recording (per-step status, attempts, duration, error, output);
* caller cancellation via an event/token or ``should_stop`` predicate;
* dry-run mode that records planned actions without touching the desktop.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from vision_computer.core.models import ActionResult, Screenshot
from vision_computer.interfaces.computer import ComputerInterface
from vision_computer.interfaces.locator import LocatorInterface

from vision_computer.automation.actions import (
    IMAGE_STEPS,
    ActionDispatcher,
    anchor_box,
    describe,
    render_arguments,
    scale_input,
)
from vision_computer.automation.conditions import (
    Condition,
    ConditionContext,
    ConditionResult,
    build_condition,
)
from vision_computer.automation.errors import (
    ActionExecutionError,
    AutomationError,
    ConditionError,
    UnsupportedActionError,
)


class MacroError(AutomationError):
    """A macro is malformed or cannot be executed."""

    code = "vision_computer.macro_error"


class MacroTimeoutError(MacroError):
    """A macro step exceeded its wall-clock timeout."""

    code = "vision_computer.macro_timeout"


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class MacroStep:
    """One parsed macro step."""

    index: int
    name: str
    input: dict[str, Any] = field(default_factory=dict)
    condition: Condition | None = None
    timeout: float | None = None
    retries: int = 0
    retry_delay: float = 0.0
    on_error: str = "stop"
    after: float | None = None
    set_variables: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.index = int(self.index)
        self.name = str(self.name or "").strip()
        if not self.name:
            raise MacroError("macro step is missing 'name'")
        self.input = dict(self.input or {})
        if self.timeout is not None:
            self.timeout = float(self.timeout)
            if self.timeout < 0:
                raise MacroError(f"step {self.index}: timeout must be >= 0")
        self.retries = max(0, int(self.retries))
        self.retry_delay = max(0.0, float(self.retry_delay))
        if self.on_error not in ("stop", "continue", "skip"):
            raise MacroError(
                f"step {self.index}: on_error must be stop/continue, got {self.on_error!r}"
            )
        if self.after is not None:
            self.after = max(0.0, float(self.after))
        self.set_variables = dict(self.set_variables or {})

    @property
    def is_image_step(self) -> bool:
        return self.name in IMAGE_STEPS

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"index": self.index, "name": self.name,
                               "input": dict(self.input)}
        if self.condition is not None:
            out["condition"] = self.condition.to_dict()
        if self.timeout is not None:
            out["timeout"] = self.timeout
        if self.retries:
            out["retries"] = self.retries
            out["retry_delay"] = self.retry_delay
        out["on_error"] = self.on_error
        if self.after is not None:
            out["after"] = self.after
        if self.set_variables:
            out["set"] = dict(self.set_variables)
        return out


@dataclass
class StepRecord:
    """Execution record for one macro step."""

    index: int
    name: str
    input: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"  # ok | skipped | failed | timed_out | cancelled
    attempts: int = 0
    started_at: float = 0.0
    duration_ms: float = 0.0
    output: Any = None
    error: str | None = None
    condition: dict[str, Any] | None = None
    timed_out: bool = False
    skipped_reason: str | None = None
    screenshot_version: int | None = None

    @property
    def ok(self) -> bool:
        return self.status in ("ok", "skipped")

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "index": self.index,
            "name": self.name,
            "input": dict(self.input),
            "status": self.status,
            "attempts": self.attempts,
            "duration_ms": round(self.duration_ms, 3),
            "timed_out": self.timed_out,
        }
        if self.output is not None:
            out["output"] = (self.output if isinstance(
                self.output, (str, int, float, bool, list, dict, type(None)))
                else repr(self.output))
        if self.error is not None:
            out["error"] = self.error
        if self.condition is not None:
            out["condition"] = dict(self.condition)
        if self.skipped_reason:
            out["skipped_reason"] = self.skipped_reason
        if self.screenshot_version is not None:
            out["screenshot_version"] = self.screenshot_version
        return out


@dataclass
class MacroResult:
    """Result of one :meth:`MacroEngine.execute` call."""

    status: str  # completed | failed | timeout | cancelled
    steps: list[StepRecord] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0
    elapsed: float = 0.0
    error: str | None = None
    variables: dict[str, Any] = field(default_factory=dict)
    loop: int = 1
    total_steps: int = 0

    @property
    def ok(self) -> bool:
        return self.status == "completed"

    @property
    def counts(self) -> dict[str, int]:
        counts = {"ok": 0, "skipped": 0, "failed": 0,
                  "timed_out": 0, "cancelled": 0}
        for record in self.steps:
            counts[record.status] = counts.get(record.status, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "ok": self.ok,
            "elapsed": round(self.elapsed, 4),
            "loop": self.loop,
            "total_steps": self.total_steps,
            "counts": self.counts,
            "error": self.error,
            "variables": dict(self.variables),
            "steps": [record.to_dict() for record in self.steps],
        }


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

def _event_cancelled(token: Any) -> bool:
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


class MacroEngine:
    """Execute macro steps sequentially through the Computer/Locator ports."""

    def __init__(self, computer: ComputerInterface,
                 locator: LocatorInterface | None = None, *,
                 base_dir: str | Path | None = None,
                 dry_run: bool = False,
                 default_timeout: float | None = None,
                 default_retries: int = 0,
                 retry_delay: float = 0.0,
                 on_error: str = "stop",
                 variables: Mapping[str, Any] | None = None,
                 speed: float = 1.0,
                 sleep: Callable[[float], None] = time.sleep,
                 logger: Any = None,
                 event_bus: Any = None):
        if computer is None:
            raise ValueError("MacroEngine requires a ComputerInterface")
        self.computer = computer
        self.locator = locator
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self.dry_run = bool(dry_run)
        self.default_timeout = None if default_timeout is None else float(default_timeout)
        self.default_retries = max(0, int(default_retries))
        self.retry_delay = max(0.0, float(retry_delay))
        if on_error not in ("stop", "continue", "skip"):
            raise ValueError("on_error must be stop/continue")
        self.on_error = on_error
        self.variables: dict[str, Any] = dict(variables or {})
        self.speed = float(speed)
        if self.speed <= 0:
            raise ValueError("speed must be > 0")
        self._sleep = sleep
        self.logger = logger
        self._events = event_bus

        self.steps: list[MacroStep] = []
        self.recorded_size: tuple[int, int] | None = None
        self.current_size: tuple[int, int] | None = None
        self.task: str = ""
        self.last_result: MacroResult | None = None

        self._dispatcher = ActionDispatcher(computer, dry_run=self.dry_run,
                                            sleep=self._run_sleep)
        self._cancel = threading.Event()
        self._cancel_reason = ""
        self._screenshot: Screenshot | Any = None
        self._template_cache: dict[str, Any] = {}

    # ---- loading -------------------------------------------------------
    def load_macro(self, source: str | Path | Mapping[str, Any], *,
                   base_dir: str | Path | None = None) -> list[MacroStep]:
        """Load macro JSON from a path or mapping and return parsed steps."""
        if isinstance(source, Mapping):
            data = dict(source)
            resolved_base = Path(base_dir) if base_dir is not None else self.base_dir
        else:
            path = Path(source)
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001 - normalize file errors
                raise MacroError(f"cannot read macro {path}: {exc}") from exc
            resolved_base = (Path(base_dir) if base_dir is not None
                             else (self.base_dir or path.parent))
        if not isinstance(data, dict):
            raise MacroError("macro JSON must be an object")
        raw_steps = data.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise MacroError("macro has no 'steps'")
        self.base_dir = resolved_base
        self.task = str(data.get("task") or "")
        screen = data.get("screen")
        if isinstance(screen, (list, tuple)) and len(screen) == 2:
            try:
                self.recorded_size = (int(screen[0]), int(screen[1]))
            except (TypeError, ValueError) as exc:
                raise MacroError(f"invalid recorded screen size: {screen!r}") from exc
        steps = [self._parse_step(item, index)
                 for index, item in enumerate(raw_steps, start=1)]
        self.steps = steps
        return steps

    def _parse_step(self, item: Any, index: int) -> MacroStep:
        if not isinstance(item, Mapping):
            raise MacroError(f"step {index} must be an object")
        name = item.get("name")
        if not name:
            raise MacroError(f"step {index} is missing 'name'")
        condition_spec = item.get("condition", item.get("if", item.get("when")))
        condition = build_condition(condition_spec) if condition_spec is not None else None

        retries = item.get("retries", self.default_retries)
        retry_delay = item.get("retry_delay", self.retry_delay)
        retry_spec = item.get("retry")
        if isinstance(retry_spec, Mapping):
            retries = retry_spec.get("times", retries)
            retry_delay = retry_spec.get("delay", retry_delay)
        elif isinstance(retry_spec, int):
            retries = retry_spec

        return MacroStep(
            index=index,
            name=str(name),
            input=dict(item.get("input") or {}),
            condition=condition,
            timeout=item.get("timeout", self.default_timeout),
            retries=retries,
            retry_delay=retry_delay,
            on_error=str(item.get("on_error", item.get("on_failure", self.on_error))),
            after=item.get("after"),
            set_variables=dict(item.get("set") or {}),
            raw=dict(item),
        )

    # ---- cancellation --------------------------------------------------
    def cancel(self, reason: str = "cancelled by caller") -> None:
        """Request cancellation of the active run (thread-safe)."""
        self._cancel_reason = str(reason or "cancelled")
        self._cancel.set()

    def reset_cancel(self) -> None:
        self._cancel_reason = ""
        self._cancel.clear()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # ---- capture -------------------------------------------------------
    def capture(self, *, force: bool = False) -> Any:
        """Return the current screenshot (cached until ``force=True``)."""
        if self._screenshot is not None and not force:
            return self._screenshot
        shot = self.computer.get_screenshot()
        self._screenshot = shot
        size = getattr(shot, "size", None)
        if isinstance(size, (tuple, list)) and len(size) == 2 and size[0] and size[1]:
            self.current_size = (int(size[0]), int(size[1]))
        return shot

    def _step_context(self, *, screenshot: Any = None, force_capture: bool = False) -> ConditionContext:
        if screenshot is None and not self.dry_run:
            try:
                screenshot = self.capture(force=force_capture)
            except Exception:  # noqa: BLE001 - conditions report a clearer error
                screenshot = None
        return ConditionContext(
            computer=self.computer,
            locator=self.locator,
            variables=self.variables,
            base_dir=self.base_dir,
            screenshot=screenshot,
            dry_run=self.dry_run,
            recorded_size=self.recorded_size,
            current_size=self.current_size,
            template_cache=self._template_cache,
        )

    def add_step(self, step: MacroStep | Mapping[str, Any]) -> MacroStep:
        """Append one parsed step (convenience for programmatic macros)."""
        if isinstance(step, MacroStep):
            parsed = step
        elif isinstance(step, Mapping):
            parsed = self._parse_step(step, len(self.steps) + 1)
        else:
            raise MacroError("add_step expects a MacroStep or a mapping")
        self.steps.append(parsed)
        return parsed

    # ---- execution -----------------------------------------------------
    def run(self, steps: list[MacroStep] | None = None, **kwargs: Any) -> MacroResult:
        """Alias of :meth:`execute`."""
        return self.execute(steps, **kwargs)

    def execute(self, steps: list[MacroStep] | None = None, *,
                loop: int = 1, interval: float = 0.0, speed: float | None = None,
                start_at: int = 1,
                timeout: float | None = None,
                cancel_event: Any = None,
                should_stop: Callable[[], bool] | None = None,
                on_loop_start: Callable[[int, int], None] | None = None,
                on_step_start: Callable[[MacroStep], None] | None = None,
                on_step_finish: Callable[[StepRecord], None] | None = None,
                on_retry: Callable[[MacroStep, int, str], None] | None = None,
                guard: Callable[[MacroStep, ConditionContext], None] | None = None,
                ) -> MacroResult:
        """Run the macro.  Returns a structured :class:`MacroResult`."""
        active = list(steps if steps is not None else self.steps)
        if not active:
            raise MacroError("no macro steps are loaded")
        loop = max(1, int(loop))
        interval = max(0.0, float(interval))
        effective_speed = self.speed if speed is None else float(speed)
        if effective_speed <= 0:
            raise ValueError("speed must be > 0")
        start_at = max(1, int(start_at))
        selected = [step for step in active if step.index >= start_at]
        if not selected:
            raise MacroError("no steps to execute after start_at")

        if not self.dry_run:
            try:
                self.capture(force=True)
            except Exception as exc:  # noqa: BLE001 - normalize capture failures
                raise MacroError(f"cannot capture the screen: {exc}") from exc

        self._dispatcher.dry_run = self.dry_run
        result = MacroResult(status="completed", started_at=time.time(),
                             loop=loop, total_steps=len(selected))
        overall_deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        aborted = False

        for repeat in range(1, loop + 1):
            if on_loop_start is not None:
                on_loop_start(repeat, loop)
            for step in selected:
                if self._should_cancel(cancel_event, should_stop):
                    result.status = "cancelled"
                    result.error = self._cancel_reason or "cancelled"
                    aborted = True
                    break
                if overall_deadline is not None and time.monotonic() >= overall_deadline:
                    result.status = "timeout"
                    result.error = "macro timeout"
                    aborted = True
                    break

                record = StepRecord(index=step.index, name=step.name,
                                    input=dict(step.input), started_at=time.time())
                if on_step_start is not None:
                    on_step_start(step)

                status = self._execute_step(
                    step, record, effective_speed, cancel_event, should_stop,
                    on_retry=on_retry, guard=guard,
                )
                record.duration_ms = max(0.0, (time.time() - record.started_at) * 1000.0)
                result.steps.append(record)
                if on_step_finish is not None:
                    on_step_finish(record)

                if status == "cancelled":
                    result.status = "cancelled"
                    result.error = self._cancel_reason or "cancelled"
                    aborted = True
                    break
                if status == "failed":
                    if record.timed_out:
                        result.status = "timeout"
                    else:
                        result.status = "failed"
                    result.error = record.error
                    if step.on_error == "stop":
                        aborted = True
                        break
                elif status == "timeout":
                    result.status = "timeout"
                    result.error = record.error
                    if step.on_error == "stop":
                        aborted = True
                        break
                if record.status in ("ok", "skipped"):
                    delay = self._after_delay(step)
                    if delay > 0 and not self.dry_run:
                        if not self._interruptible_sleep(delay / effective_speed,
                                                         cancel_event, should_stop):
                            result.status = "cancelled"
                            result.error = self._cancel_reason or "cancelled"
                            aborted = True
                            break
            if aborted:
                break
            if repeat < loop and interval > 0:
                if not self._interruptible_sleep(interval, cancel_event, should_stop):
                    result.status = "cancelled"
                    result.error = self._cancel_reason or "cancelled"
                    break

        result.finished_at = time.time()
        result.elapsed = max(0.0, result.finished_at - result.started_at)
        result.variables = dict(self.variables)
        if not aborted and result.status == "completed":
            failed = [record for record in result.steps if record.status == "failed"]
            if failed:
                result.status = "failed"
                result.error = result.error or failed[0].error
            elif any(record.timed_out for record in result.steps):
                result.status = "timeout"
        self.last_result = result
        self._emit("automation.macro.finished", result.to_dict())
        return result

    # ---- one step ------------------------------------------------------
    def _execute_step(self, step: MacroStep, record: StepRecord,
                      speed: float, cancel_event: Any,
                      should_stop: Callable[[], bool] | None, *,
                      on_retry: Callable[[MacroStep, int, str], None] | None,
                      guard: Callable[[MacroStep, ConditionContext], None] | None) -> str:
        # 1. condition
        if step.condition is not None:
            context = self._step_context()
            try:
                condition_result = step.condition.evaluate(context)
            except Exception as exc:  # noqa: BLE001 - record condition failures
                record.status = "failed"
                record.error = f"condition failed: {exc}"
                return "failed"
            record.condition = condition_result.to_dict()
            if condition_result.skipped:
                record.skipped_reason = "condition skipped (dry-run)"
            elif not condition_result.matched:
                record.status = "skipped"
                record.skipped_reason = "condition not matched"
                record.output = "skipped: condition not matched"
                return "ok"

        # 2. optional guard (anchor verification in macro_runner)
        if guard is not None:
            try:
                guard(step, self._step_context())
            except Exception as exc:  # noqa: BLE001
                record.status = "failed"
                record.error = f"{type(exc).__name__}: {exc}"
                return "failed"

        # 3. attempts
        attempts_allowed = 1 + max(0, step.retries)
        while True:
            record.attempts += 1
            record.timed_out = False
            try:
                prepared = self._prepare_input(step, speed)
                record.input = prepared
                if step.timeout is not None and step.timeout > 0:
                    outcome, timed_out, cancelled = self._run_with_timeout(
                        lambda: self._run_once(step, prepared, record),
                        step.timeout, cancel_event, should_stop,
                    )
                    if cancelled:
                        record.status = "cancelled"
                        record.error = self._cancel_reason or "cancelled"
                        return "cancelled"
                    if timed_out:
                        raise MacroTimeoutError(
                            f"step {step.index} ({step.name}) exceeded "
                            f"{step.timeout:g}s"
                        )
                else:
                    outcome = self._run_once(step, prepared, record)
                if isinstance(outcome, ActionResult) and not outcome.ok:
                    raise ActionExecutionError(
                        outcome.error or "action failed", outcome=outcome
                    )
                record.status = "ok"
                record.error = None
                record.timed_out = False
                record.output = outcome.output if isinstance(outcome, ActionResult) else outcome
                if isinstance(outcome, ActionResult):
                    record.screenshot_version = outcome.screenshot_version
                self._apply_variables(step.set_variables)
                return "ok"
            except MacroTimeoutError as exc:
                record.timed_out = True
                record.status = "timed_out"
                record.error = str(exc)
                if record.attempts < attempts_allowed and not self._should_cancel(cancel_event, should_stop):
                    if on_retry is not None:
                        on_retry(step, record.attempts, str(exc))
                    if not self._interruptible_sleep(step.retry_delay, cancel_event, should_stop):
                        record.status = "cancelled"
                        return "cancelled"
                    continue
                record.status = "timed_out"
                return "timeout"
            except Exception as exc:  # noqa: BLE001 - record and optionally retry
                message = f"{type(exc).__name__}: {exc}"
                record.error = message
                if self._should_cancel(cancel_event, should_stop):
                    record.status = "cancelled"
                    return "cancelled"
                if record.attempts < attempts_allowed:
                    if on_retry is not None:
                        on_retry(step, record.attempts, message)
                    if not self._interruptible_sleep(step.retry_delay, cancel_event, should_stop):
                        record.status = "cancelled"
                        return "cancelled"
                    continue
                record.status = "failed"
                return "failed"

    def _run_once(self, step: MacroStep, prepared: dict[str, Any],
                  record: StepRecord) -> Any:
        if step.name == "wait":
            duration = max(0.0, min(300.0, float(prepared.get("duration", 1))))
            ok = self._interruptible_sleep(duration, None, None)
            if not ok:
                # The generic failure branch below notices the cancelled state
                # and records "cancelled" (not a timeout).
                raise ActionExecutionError("wait cancelled")
            return ActionResult(action=_synthetic_action(step.name, prepared),
                                ok=True, output=f"waited {duration:g}s")
        if step.is_image_step:
            output = self._run_image_step(step, prepared, record)
            if output is None:
                return ActionResult(action=_synthetic_action(step.name, prepared),
                                    ok=True, output=record.output or "skipped")
            return ActionResult(action=_synthetic_action(step.name, prepared),
                                ok=True, output=output)
        if self.dry_run:
            # No capture/input at all in dry-run, including screenshot/zoom.
            return ActionResult(action=_synthetic_action(step.name, prepared),
                                ok=True, output=f"dry run: {step.name}",
                                metadata={"dry_run": True})
        return self._dispatcher.execute(step.name, prepared)

    # ---- image steps ---------------------------------------------------
    def _run_image_step(self, step: MacroStep, inp: dict[str, Any],
                        record: StepRecord) -> str | None:
        if self.dry_run:
            record.skipped_reason = "dry-run image step"
            return None
        if self.locator is None:
            raise MacroError(
                f"step {step.index}: image step {step.name!r} requires a Locator"
            )
        image = inp.get("image")
        if not image:
            raise MacroError(f"step {step.index}: image step requires 'image'")
        context = self._step_context()
        template, recorded = context.resolve_template(image)
        size = self.current_size
        scale = None
        if recorded and size and recorded[0] and recorded[1]:
            scale = (size[0] / recorded[0], size[1] / recorded[1])
        elif self.recorded_size and size and tuple(self.recorded_size) != tuple(size):
            scale = (size[0] / self.recorded_size[0], size[1] / self.recorded_size[1])

        threshold = float(inp.get("threshold", 0.85))
        wait_timeout = float(inp.get("timeout", 10))
        present = step.name != "wait_gone"
        region = inp.get("region")
        wait = self.locator.wait_until(
            self.computer.get_screenshot,
            template,
            timeout=wait_timeout,
            threshold=threshold,
            region=region,
            scale=scale,
            present=present,
            poll=0.1,
            should_stop=lambda: self._should_cancel(None, None),
        )
        result = wait.result
        record.screenshot_version = getattr(result, "screenshot_version", None)
        if not wait.matched:
            message = (
                f"step {step.index}: timed out after {wait_timeout:g}s waiting for "
                f"{'presence' if present else 'absence'} of {image!r} "
                f"(best confidence {float(getattr(result, 'confidence', -1.0)):.2f}, "
                f"threshold {threshold})"
            )
            if inp.get("on_timeout", "stop") == "skip":
                record.skipped_reason = message
                record.output = f"[warning] {message} (skipped)"
                return None
            raise MacroError(message)

        confidence = float(getattr(result, "confidence", -1.0))
        center = getattr(result, "center", None)
        if step.name == "click_image":
            action = str(inp.get("action", "left_click"))
            if action not in ("left_click", "right_click", "middle_click",
                              "double_click", "triple_click"):
                raise MacroError(
                    f"step {step.index}: click_image action must be a click action, got {action!r}"
                )
            if center is None:
                raise MacroError(f"step {step.index}: locate result has no center")
            dx, dy = inp.get("offset", [0, 0])
            match_scale = getattr(result, "scale", scale or (1.0, 1.0))
            coordinate = [center[0] + dx * match_scale[0],
                          center[1] + dy * match_scale[1]]
            args: dict[str, Any] = {"coordinate": coordinate}
            if inp.get("text"):
                args["text"] = inp["text"]
            outcome = self._dispatcher.execute(action, args)
            if not outcome.ok:
                raise ActionExecutionError(outcome.error or "click_image click failed",
                                           outcome=outcome)
            record.screenshot_version = outcome.screenshot_version or record.screenshot_version
            message = (f"found {image!r} (confidence {confidence:.2f}) -> {action} "
                       f"at ({coordinate[0]:.0f},{coordinate[1]:.0f})")
            record.output = message
            return message
        message = (f"{'appeared' if present else 'disappeared'} "
                   f"(confidence {confidence:.2f})")
        record.output = message
        return message

    # ---- helpers -------------------------------------------------------
    def _prepare_input(self, step: MacroStep, speed: float) -> dict[str, Any]:
        inp = render_arguments(dict(step.input), self.variables)
        inp = scale_input(inp, self.recorded_size, self.current_size)
        if step.name == "wait":
            try:
                duration = float(inp.get("duration", 1))
            except (TypeError, ValueError) as exc:
                raise MacroError(f"step {step.index}: invalid wait duration") from exc
            inp["duration"] = duration / speed
        return inp

    def _after_delay(self, step: MacroStep) -> float:
        if step.after is not None:
            return step.after
        if step.name in ("wait", "wait_for", "wait_gone"):
            return 0.0
        return 0.5

    def _apply_variables(self, values: Mapping[str, Any]) -> None:
        for key, value in dict(values or {}).items():
            self.variables[str(key)] = render_arguments(value, self.variables)

    def _should_cancel(self, cancel_event: Any,
                       should_stop: Callable[[], bool] | None) -> bool:
        if self._cancel.is_set() or _event_cancelled(cancel_event):
            if not self._cancel_reason:
                self._cancel_reason = "cancelled"
            return True
        if should_stop is not None:
            try:
                if should_stop():
                    self._cancel_reason = self._cancel_reason or "stopped"
                    return True
            except Exception:  # noqa: BLE001 - a broken predicate must not hang the run
                return False
        return False

    def _run_sleep(self, duration: float) -> None:
        """Sleep used by the dispatcher (interruptible by engine cancellation)."""
        self._interruptible_sleep(duration, None, None)

    def _interruptible_sleep(self, duration: float, cancel_event: Any,
                             should_stop: Callable[[], bool] | None) -> bool:
        deadline = time.monotonic() + max(0.0, float(duration))
        while True:
            if self._should_cancel(cancel_event, should_stop):
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            self._cancel.wait(min(0.05, remaining))

    def _run_with_timeout(self, fn: Callable[[], Any], timeout: float,
                          cancel_event: Any,
                          should_stop: Callable[[], bool] | None
                          ) -> tuple[Any, bool, bool]:
        """Run ``fn`` in a daemon thread; return ``(value, timed_out, cancelled)``."""
        box: dict[str, Any] = {}

        def worker() -> None:
            try:
                box["value"] = fn()
            except BaseException as exc:  # noqa: BLE001 - re-raised in caller
                box["error"] = exc

        thread = threading.Thread(target=worker, name="macro-step", daemon=True)
        thread.start()
        deadline = time.monotonic() + max(0.0, float(timeout))
        while thread.is_alive():
            if self._should_cancel(cancel_event, should_stop):
                self._dispatcher.cancel_active_action("macro cancelled")
                return None, False, True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._dispatcher.cancel_active_action("macro step timeout")
                return None, True, False
            thread.join(min(0.02, remaining))
        if "error" in box:
            raise box["error"]
        return box.get("value"), False, False

    def _emit(self, name: str, payload: Any) -> None:
        if self._events is None:
            return
        try:
            self._events.emit(name, payload, source="automation.macro_engine")
        except Exception:  # noqa: BLE001 - telemetry must never break execution
            pass


def _synthetic_action(name: str, arguments: Mapping[str, Any]):
    from vision_computer.core.models import Action
    return Action(name=name, arguments=dict(arguments))


__all__ = [
    "MacroError",
    "MacroTimeoutError",
    "MacroStep",
    "StepRecord",
    "MacroResult",
    "MacroEngine",
    "anchor_box",
    "describe",
    "scale_input",
]
