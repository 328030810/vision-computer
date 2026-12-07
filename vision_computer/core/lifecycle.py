#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core.lifecycle —— explicit lifecycle state machine (standard library only).

Computers, locators and plugins all have a lifecycle.  Instead of ad-hoc
booleans each component owns a :class:`Lifecycle` instance with validated
transitions, listeners and a bounded history.  This is what makes independent
connect/disconnect and plugin enable/disable behaviour observable and
testable.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from enum import Enum
from typing import Any, Callable, Iterable

from vision_computer.core.errors import LifecycleError


class LifecycleState(str, Enum):
    CREATED = "created"
    CONNECTING = "connecting"
    READY = "ready"
    DISCONNECTING = "disconnecting"
    STOPPED = "stopped"
    FAILED = "failed"


#: Allowed transitions.  Anything else raises :class:`core.errors.LifecycleError`.
ALLOWED_TRANSITIONS: dict[LifecycleState, frozenset[LifecycleState]] = {
    LifecycleState.CREATED: frozenset({LifecycleState.CONNECTING, LifecycleState.STOPPED, LifecycleState.FAILED}),
    LifecycleState.CONNECTING: frozenset({LifecycleState.READY, LifecycleState.FAILED, LifecycleState.STOPPED}),
    LifecycleState.READY: frozenset({LifecycleState.DISCONNECTING, LifecycleState.FAILED}),
    LifecycleState.DISCONNECTING: frozenset({LifecycleState.STOPPED, LifecycleState.FAILED}),
    LifecycleState.STOPPED: frozenset({LifecycleState.CONNECTING}),
    LifecycleState.FAILED: frozenset({LifecycleState.CONNECTING, LifecycleState.STOPPED}),
}


class Lifecycle:
    """Thread-safe, observable lifecycle for a named component."""

    def __init__(self, name: str = "", *, state: LifecycleState = LifecycleState.CREATED,
                 history_size: int = 64):
        self.name = str(name or "")
        self._state = LifecycleState(state)
        self._error: BaseException | None = None
        self._reason: str | None = None
        self._history: deque[dict[str, Any]] = deque(maxlen=max(1, int(history_size)))
        self._listeners: list[Callable[["Lifecycle", LifecycleState, LifecycleState], None]] = []
        self._lock = threading.RLock()
        self._record(None, self._state, reason="created")

    # ---- introspection -------------------------------------------------
    @property
    def state(self) -> LifecycleState:
        with self._lock:
            return self._state

    @property
    def error(self) -> BaseException | None:
        with self._lock:
            return self._error

    @property
    def reason(self) -> str | None:
        with self._lock:
            return self._reason

    @property
    def history(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history)

    def is_state(self, *states: LifecycleState | str) -> bool:
        current = self.state
        return any(current == LifecycleState(s) if not isinstance(s, LifecycleState) else current == s for s in states)

    def can_transition_to(self, new_state: LifecycleState | str) -> bool:
        new = LifecycleState(new_state)
        with self._lock:
            return new in ALLOWED_TRANSITIONS[self._state]

    def require(self, *states: LifecycleState | str) -> None:
        if not self.is_state(*states):
            expected = ", ".join(s.value if isinstance(s, LifecycleState) else str(s) for s in states)
            raise LifecycleError(
                f"{self.name or 'component'} is in state {self.state.value!r}, expected {expected}"
            )

    # ---- listeners -----------------------------------------------------
    def on_change(self, callback: Callable[["Lifecycle", LifecycleState, LifecycleState], None]) -> Callable[[], None]:
        """Register ``callback(lifecycle, old_state, new_state)``; returns unsubscribe."""
        with self._lock:
            self._listeners.append(callback)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._listeners.remove(callback)
                except ValueError:
                    pass

        return unsubscribe

    # ---- transitions ---------------------------------------------------
    def transition_to(self, new_state: LifecycleState | str, *, reason: str | None = None,
                      error: BaseException | None = None) -> LifecycleState:
        new = LifecycleState(new_state)
        with self._lock:
            old = self._state
            if new == old:
                return new
            if new not in ALLOWED_TRANSITIONS[old]:
                raise LifecycleError(
                    f"{self.name or 'component'}: illegal transition {old.value} -> {new.value}"
                )
            self._state = new
            self._error = error
            self._reason = reason
            self._record(old, new, reason=reason, error=error)
            listeners = list(self._listeners)
        # Notify outside the lock so callbacks can inspect the lifecycle safely.
        for callback in listeners:
            try:
                callback(self, old, new)
            except Exception:  # noqa: BLE001 - listeners must not break transitions
                from vision_computer.core.logging import get_logger
                get_logger("core.lifecycle").exception("lifecycle listener failed")
        return new

    def reset(self) -> None:
        """Force back to CREATED (used by tests and reconnecting adapters)."""
        with self._lock:
            old = self._state
            self._state = LifecycleState.CREATED
            self._error = None
            self._reason = "reset"
            self._record(old, LifecycleState.CREATED, reason="reset")

    # ---- history -------------------------------------------------------
    def _record(self, old: LifecycleState | None, new: LifecycleState, *, reason: str | None = None,
                error: BaseException | None = None) -> None:
        entry: dict[str, Any] = {
            "ts": time.time(),
            "from": old.value if old is not None else None,
            "to": new.value,
        }
        if reason:
            entry["reason"] = reason
        if error is not None:
            entry["error"] = f"{type(error).__name__}: {error}"
        self._history.append(entry)

    def __repr__(self) -> str:
        return f"Lifecycle(name={self.name!r}, state={self.state.value!r})"


def run_transitions(lifecycle: Lifecycle, states: Iterable[LifecycleState | str]) -> None:
    """Small helper: advance through a legal sequence of states."""
    for state in states:
        lifecycle.transition_to(state)


__all__ = ["LifecycleState", "ALLOWED_TRANSITIONS", "Lifecycle", "run_transitions"]
