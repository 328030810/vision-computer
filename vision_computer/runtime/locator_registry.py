#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runtime.locator_registry —— registry of Locator implementations.

Locators are independent from Computers: registering a new OCR/ML locator does
not touch any Computer backend, and vice versa.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from vision_computer.core.errors import RegistryError
from vision_computer.core.events import EventBus
from vision_computer.runtime.registry import Registry


@dataclass(frozen=True)
class LocatorBackend:
    """A registered Locator factory."""

    name: str
    factory: Callable[..., Any]
    platforms: tuple[str, ...] = ()
    priority: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


class LocatorRegistry(Registry[LocatorBackend]):
    """Registry plus creation/selection policy for Locators."""

    DEFAULT_NAME = "image"

    def __init__(self, *, event_bus: EventBus | None = None):
        super().__init__("locator", event_bus=event_bus)

    # ---- registration --------------------------------------------------
    def register(self, name: Any = None, factory: Callable[..., Any] | None = None, *,
                 backend: LocatorBackend | None = None,
                 platforms: tuple[str, ...] = (), priority: int = 0,
                 metadata: dict[str, Any] | None = None,
                 replace: bool = False) -> LocatorBackend:
        if isinstance(name, LocatorBackend):
            if backend is not None:
                raise RegistryError("register() got two locator backend objects")
            backend = name
        elif backend is None:
            if factory is None:
                raise RegistryError(f"locator: backend {name!r} needs a factory")
            backend = LocatorBackend(name=str(name), factory=factory, platforms=tuple(platforms),
                                     priority=int(priority), metadata=dict(metadata or {}))
        meta = {"platforms": list(backend.platforms), "priority": backend.priority, **backend.metadata}
        super().register(backend.name, backend, replace=replace, metadata=meta)
        return backend

    def register_backend(self, backend: LocatorBackend, *, replace: bool = False) -> LocatorBackend:
        return self.register(backend, replace=replace)

    # ---- resolution ----------------------------------------------------
    def resolve(self, name: str | None = None, *, platform: str | None = None) -> LocatorBackend:
        if isinstance(name, LocatorBackend):
            return name
        target = (name or "auto").strip()
        if target and target != "auto":
            backend = self.try_get(target)
            if backend is None:
                raise RegistryError(
                    f"locator: backend {target!r} is not registered; available: {sorted(self.keys())}"
                )
            return backend
        preferred = self.try_get(self.DEFAULT_NAME)
        if preferred is not None:
            return preferred
        candidates = self.values()
        if not candidates:
            raise RegistryError("locator: no locator backend is registered")
        candidates.sort(key=lambda b: b.priority, reverse=True)
        return candidates[0]

    # ---- creation ------------------------------------------------------
    def create(self, name: str | None = None, *, platform: str | None = None, **kwargs: Any) -> Any:
        backend = self.resolve(name, platform=platform)
        return backend.factory(**kwargs)

    def list_locators(self) -> list[str]:
        return self.keys()


#: Process-wide default locator registry.
locator_registry = LocatorRegistry()


__all__ = ["LocatorBackend", "LocatorRegistry", "locator_registry"]
