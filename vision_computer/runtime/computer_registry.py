#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runtime.computer_registry —— registry of Computer backends.

A backend entry bundles the Computer factory with the executor factory, global
input configuration and fail-safe exception type it uses.  This lets the tool
layer select a backend without importing a platform module directly, and lets
third-party plugins register new backends at runtime.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any, Callable

from vision_computer.core.errors import RegistryError
from vision_computer.core.events import EventBus
from vision_computer.runtime.registry import Registry


@dataclass(frozen=True)
class ComputerBackend:
    """A registered Computer backend and its supporting factories."""

    name: str
    factory: Callable[..., Any]
    platforms: tuple[str, ...] = ()
    priority: int = 0
    executor_factory: Callable[..., Any] | None = None
    configure_input: Callable[..., Any] | None = None
    failsafe_exception: type[BaseException] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def matches_platform(self, platform: str | None) -> bool:
        if not self.platforms:
            return True
        return platform is not None and platform in self.platforms


class _NeverRaised(Exception):
    """Sentinel exception type used when a backend has no fail-safe."""


def platform_family(platform: str | None = None) -> str:
    """Map ``sys.platform`` (or an override) to ``windows``/``macos``/``linux``."""
    text = (platform or sys.platform).lower()
    if text.startswith("win"):
        return "windows"
    if text == "darwin" or text.startswith("mac"):
        return "macos"
    return "linux"


class ComputerRegistry(Registry[ComputerBackend]):
    """Registry plus creation/selection policy for Computer backends."""

    def __init__(self, *, event_bus: EventBus | None = None):
        super().__init__("computer", event_bus=event_bus)

    # ---- registration --------------------------------------------------
    def register(self, name: Any = None, factory: Callable[..., Any] | None = None, *,
                 backend: ComputerBackend | None = None,
                 platforms: tuple[str, ...] = (), priority: int = 0,
                 executor_factory: Callable[..., Any] | None = None,
                 configure_input: Callable[..., Any] | None = None,
                 failsafe_exception: type[BaseException] | None = None,
                 metadata: dict[str, Any] | None = None,
                 replace: bool = False) -> ComputerBackend:
        if isinstance(name, ComputerBackend):
            if backend is not None:
                raise RegistryError("register() got two backend objects")
            backend = name
        elif backend is None:
            if factory is None:
                raise RegistryError(f"computer: backend {name!r} needs a factory")
            backend = ComputerBackend(
                name=str(name), factory=factory, platforms=tuple(platforms),
                priority=int(priority), executor_factory=executor_factory,
                configure_input=configure_input, failsafe_exception=failsafe_exception,
                metadata=dict(metadata or {}),
            )
        meta = {"platforms": list(backend.platforms), "priority": backend.priority, **backend.metadata}
        super().register(backend.name, backend, replace=replace, metadata=meta)
        return backend

    def register_backend(self, backend: ComputerBackend, *, replace: bool = False) -> ComputerBackend:
        return self.register(backend, replace=replace)

    # ---- resolution ----------------------------------------------------
    def resolve(self, name: str | None = None, *, platform: str | None = None) -> ComputerBackend:
        """Resolve a backend by name, or by platform when ``name`` is None/auto."""
        if isinstance(name, ComputerBackend):
            return name
        target = (name or "auto").strip()
        if target and target != "auto":
            backend = self.try_get(target)
            if backend is None:
                raise RegistryError(
                    f"computer: backend {target!r} is not registered; available: {sorted(self.keys())}"
                )
            return backend
        family = platform_family(platform)
        candidates = [b for b in self.values() if b.matches_platform(family)]
        if not candidates:
            candidates = [b for b in self.values() if not b.platforms]
        if not candidates:
            raise RegistryError(
                f"computer: no backend for platform {family!r}; available: {sorted(self.keys())}"
            )
        candidates.sort(key=lambda b: b.priority, reverse=True)
        return candidates[0]

    # ---- creation ------------------------------------------------------
    def create(self, name: str | None = None, *, platform: str | None = None, **kwargs: Any) -> Any:
        backend = self.resolve(name, platform=platform)
        return backend.factory(**kwargs)

    def create_executor(self, screen: Any = None, *, backend: str | None = None,
                        delay: float = 0.0, dry_run: bool = False, **kwargs: Any) -> Any:
        entry = self.resolve(backend)
        if entry.executor_factory is None:
            raise RegistryError(f"computer: backend {entry.name!r} does not provide an executor factory")
        return entry.executor_factory(screen, delay=delay, dry_run=dry_run, **kwargs)

    def configure_input(self, *, backend: str | None = None, **kwargs: Any) -> Any:
        entry = self.resolve(backend)
        if entry.configure_input is None:
            return None
        return entry.configure_input(**kwargs)

    def failsafe_exception(self, *, backend: str | None = None) -> type[BaseException]:
        entry = self.resolve(backend)
        return entry.failsafe_exception or _NeverRaised

    def list_backends(self) -> list[str]:
        return self.keys()


#: Process-wide default computer registry.
computer_registry = ComputerRegistry()


__all__ = [
    "ComputerBackend",
    "ComputerRegistry",
    "computer_registry",
    "platform_family",
]
