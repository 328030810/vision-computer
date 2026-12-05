#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core.events —— synchronous, thread-safe event bus (standard library only).

The bus is intentionally small: components emit facts, interested components
subscribe.  Handler failures are logged and isolated so one bad listener can
never break a screenshot or a plugin install.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable


class Events:
    """Canonical event names used by the framework."""

    LIFECYCLE_CHANGED = "lifecycle.changed"
    REGISTRY_REGISTERED = "registry.registered"
    REGISTRY_UNREGISTERED = "registry.unregistered"
    COMPUTER_CONNECTED = "computer.connected"
    COMPUTER_DISCONNECTED = "computer.disconnected"
    SCREENSHOT_CAPTURED = "computer.screenshot"
    ACTION_EXECUTED = "computer.action"
    ACTION_FAILED = "computer.action_failed"
    ACTION_TIMEOUT = "computer.action_timeout"
    ACTION_CANCELLED = "computer.action_cancelled"
    LOCATOR_MATCHED = "locator.matched"
    PLUGIN_REGISTERED = "plugin.registered"
    PLUGIN_INSTALLED = "plugin.installed"
    PLUGIN_ENABLED = "plugin.enabled"
    PLUGIN_DISABLED = "plugin.disabled"
    PLUGIN_UNINSTALLED = "plugin.uninstalled"
    CONFIG_LOADED = "config.loaded"
    CONFIG_SAVED = "config.saved"


@dataclass(frozen=True)
class Event:
    name: str
    payload: Any = None
    source: str | None = None
    timestamp: float = field(default_factory=time.time)
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "payload": self.payload,
            "source": self.source,
            "timestamp": self.timestamp,
            "event_id": self.event_id,
        }


@dataclass
class Subscription:
    name: str
    handler: Callable[[Event], Any]
    token: str
    once: bool = False

    def unsubscribe(self, bus: "EventBus") -> bool:
        return bus.unsubscribe(self)


class EventBus:
    """Synchronous publish/subscribe with wildcard support and bounded history."""

    WILDCARD = "*"

    def __init__(self, *, history_size: int = 256, logger: logging.Logger | None = None):
        self._handlers: dict[str, list[Subscription]] = {}
        self._lock = threading.RLock()
        self._history: deque[Event] = deque(maxlen=max(0, int(history_size)))
        self._logger = logger or logging.getLogger("vision_computer.events")

    # ---- subscriptions -------------------------------------------------
    def subscribe(self, name: str, handler: Callable[[Event], Any], *,
                  once: bool = False) -> Subscription:
        if not callable(handler):
            raise TypeError("handler must be callable")
        name = str(name or "").strip()
        if not name:
            raise ValueError("event name must not be empty")
        subscription = Subscription(name=name, handler=handler, token=uuid.uuid4().hex, once=once)
        with self._lock:
            self._handlers.setdefault(name, []).append(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription | str) -> bool:
        with self._lock:
            if isinstance(subscription, Subscription):
                token = subscription.token
            else:
                token = str(subscription)
            for name, handlers in list(self._handlers.items()):
                for i, sub in enumerate(handlers):
                    if sub.token == token:
                        handlers.pop(i)
                        if not handlers:
                            self._handlers.pop(name, None)
                        return True
        return False

    def clear_subscriptions(self) -> None:
        with self._lock:
            self._handlers.clear()

    # ---- publishing ----------------------------------------------------
    def emit(self, event: Event | str, payload: Any = None, *, source: str | None = None) -> int:
        if isinstance(event, Event):
            ev = event
        else:
            ev = Event(name=str(event), payload=payload, source=source)
        with self._lock:
            specific = list(self._handlers.get(ev.name, ()))
            wildcard = list(self._handlers.get(self.WILDCARD, ()))
            # Remove one-shot handlers before invoking them.
            for sub in specific + wildcard:
                if sub.once:
                    self._remove_locked(sub)
            if self._history.maxlen and self._history.maxlen > 0:
                self._history.append(ev)
        handled = 0
        for sub in specific + wildcard:
            try:
                sub.handler(ev)
                handled += 1
            except Exception:  # noqa: BLE001 - keep publishing
                self._logger.exception("event handler failed for %s", ev.name)
        return handled

    def publish(self, name: str, payload: Any = None, *, source: str | None = None) -> int:
        """Alias for :meth:`emit`."""
        return self.emit(name, payload, source=source)

    # ---- introspection / test helpers ----------------------------------
    def history(self, limit: int | None = None) -> list[Event]:
        with self._lock:
            items = list(self._history)
        return items[-limit:] if limit else items

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()

    def reset(self) -> None:
        self.clear_subscriptions()
        self.clear_history()

    def _remove_locked(self, subscription: Subscription) -> None:
        handlers = self._handlers.get(subscription.name)
        if not handlers:
            return
        try:
            handlers.remove(subscription)
        except ValueError:
            pass
        if not handlers:
            self._handlers.pop(subscription.name, None)

    def __len__(self) -> int:
        with self._lock:
            return sum(len(v) for v in self._handlers.values())


# Process-wide default bus.  ``set_event_bus`` exists for embedding and tests.
_event_bus = EventBus()


def get_event_bus() -> EventBus:
    return _event_bus


def set_event_bus(bus: EventBus) -> EventBus:
    global _event_bus
    if not isinstance(bus, EventBus):
        raise TypeError("bus must be an EventBus")
    _event_bus = bus
    return _event_bus


__all__ = [
    "Events",
    "Event",
    "Subscription",
    "EventBus",
    "get_event_bus",
    "set_event_bus",
]
