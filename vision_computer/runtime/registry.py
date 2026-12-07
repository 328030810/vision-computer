#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runtime.registry —— generic, thread-safe registry (standard library only).

Concrete registries (computers, locators, plugins) subclass this and add
resolution/creation policies.  Registrations emit events and can carry
metadata for diagnostics.
"""
from __future__ import annotations

import threading
from typing import Any, Generic, Iterator, TypeVar

from vision_computer.core.errors import RegistryError
from vision_computer.core.events import EventBus, Events, get_event_bus
from vision_computer.core.logging import get_logger

T = TypeVar("T")


class Registry(Generic[T]):
    """Name -> object registry with duplicate protection and change events."""

    def __init__(self, name: str, *, event_bus: EventBus | None = None):
        self.name = str(name or "registry")
        self._items: dict[str, T] = {}
        self._metadata: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._events = event_bus
        self._logger = get_logger(f"runtime.{self.name}")

    # ---- mutation ------------------------------------------------------
    def register(self, key: str, item: T, *, replace: bool = False,
                 metadata: dict[str, Any] | None = None) -> T:
        key = self._key(key)
        with self._lock:
            if key in self._items and not replace:
                raise RegistryError(f"{self.name}: {key!r} is already registered")
            self._items[key] = item
            self._metadata[key] = dict(metadata or {})
        self._emit(Events.REGISTRY_REGISTERED, {"registry": self.name, "key": key,
                                                "replaced": replace})
        self._logger.debug("registered %s in %s", key, self.name)
        return item

    def unregister(self, key: str) -> T:
        key = self._key(key)
        with self._lock:
            if key not in self._items:
                raise RegistryError(f"{self.name}: {key!r} is not registered")
            item = self._items.pop(key)
            self._metadata.pop(key, None)
        self._emit(Events.REGISTRY_UNREGISTERED, {"registry": self.name, "key": key})
        self._logger.debug("unregistered %s from %s", key, self.name)
        return item

    def clear(self) -> None:
        with self._lock:
            keys = list(self._items)
            self._items.clear()
            self._metadata.clear()
        for key in keys:
            self._emit(Events.REGISTRY_UNREGISTERED, {"registry": self.name, "key": key})

    # ---- lookup --------------------------------------------------------
    def get(self, key: str, default: Any = None, *, required: bool = True) -> T:
        key = self._key(key)
        with self._lock:
            if key in self._items:
                return self._items[key]
        if default is not None or not required:
            return default
        raise RegistryError(
            f"{self.name}: {key!r} is not registered; available: {sorted(self._items)}"
        )

    def try_get(self, key: str, default: Any = None) -> T | Any:
        return self.get(key, default, required=False)

    def require(self, key: str) -> T:
        return self.get(key)

    def metadata(self, key: str) -> dict[str, Any]:
        key = self._key(key)
        with self._lock:
            if key not in self._metadata:
                raise RegistryError(f"{self.name}: {key!r} is not registered")
            return dict(self._metadata[key])

    # ---- introspection -------------------------------------------------
    def keys(self) -> list[str]:
        with self._lock:
            return list(self._items)

    def values(self) -> list[T]:
        with self._lock:
            return list(self._items.values())

    def items(self) -> list[tuple[str, T]]:
        with self._lock:
            return list(self._items.items())

    def contains(self, key: str) -> bool:
        with self._lock:
            return str(key) in self._items

    def __contains__(self, key: object) -> bool:
        return self.contains(str(key))

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def __iter__(self) -> Iterator[str]:
        return iter(self.keys())

    # ---- helpers -------------------------------------------------------
    def _key(self, key: Any) -> str:
        text = str(key or "").strip()
        if not text:
            raise RegistryError(f"{self.name}: registry key must not be empty")
        return text

    def _emit(self, name: str, payload: dict[str, Any]) -> None:
        bus = self._events if self._events is not None else get_event_bus()
        try:
            bus.emit(name, payload, source=f"registry:{self.name}")
        except Exception:  # noqa: BLE001 - events must never break registration
            self._logger.exception("failed to emit %s", name)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} name={self.name!r} size={len(self)}>"


__all__ = ["Registry"]
