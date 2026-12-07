#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""interfaces.storage —— the Storage port for templates and configuration.

Keys are logical, relative, slash-separated identifiers (``"templates/ok.png"``,
``"config/server.json"``).  Implementations may back them with a directory, a
database, a sandboxed app-storage API or an in-memory store.
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

from vision_computer.core.errors import StorageError


class StorageInterface(ABC):
    """Abstract persistence contract used by templates, config and plugins."""

    @property
    def backend_name(self) -> str:
        """Short identifier for the storage backend."""
        return type(self).__name__

    # ---- binary --------------------------------------------------------
    @abstractmethod
    def read_bytes(self, key: str) -> bytes:
        """Read the raw bytes stored under ``key``.

        Raises :class:`StorageError` if the key does not exist or cannot be read.
        """

    @abstractmethod
    def write_bytes(self, key: str, data: bytes, *, overwrite: bool = True) -> None:
        """Write ``data`` under ``key``.

        Raises :class:`StorageError` on failure or when the key exists and
        ``overwrite`` is false.
        """

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Whether ``key`` exists."""

    @abstractmethod
    def delete(self, key: str) -> bool:
        """Delete ``key``; return ``True`` if it existed."""

    @abstractmethod
    def list(self, prefix: str = "") -> list[str]:
        """List keys under ``prefix`` (sorted, slash-separated)."""

    # ---- text / JSON convenience --------------------------------------
    def read_text(self, key: str, *, encoding: str = "utf-8") -> str:
        try:
            return self.read_bytes(key).decode(encoding)
        except UnicodeDecodeError as exc:
            raise StorageError(f"{self.backend_name}: {key!r} is not valid {encoding}") from exc

    def write_text(self, key: str, text: str, *, overwrite: bool = True,
                   encoding: str = "utf-8") -> None:
        self.write_bytes(key, text.encode(encoding), overwrite=overwrite)

    def read_json(self, key: str, default: Any = None) -> Any:
        if not self.exists(key):
            return default
        try:
            return json.loads(self.read_text(key))
        except ValueError as exc:
            raise StorageError(f"{self.backend_name}: {key!r} is not valid JSON: {exc}") from exc

    def write_json(self, key: str, value: Any, *, overwrite: bool = True,
                   indent: int | None = 2) -> None:
        self.write_text(key, json.dumps(value, ensure_ascii=False, indent=indent), overwrite=overwrite)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} backend={self.backend_name!r}>"


__all__ = ["StorageInterface", "StorageError"]
