#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runtime.storage —— filesystem-backed StorageInterface implementation.

Keys are sandboxed under a root directory; absolute keys and ``..`` traversal
are rejected.  Writes are atomic (temp file + ``os.replace``) so a crash cannot
leave a half-written template or config file.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from vision_computer.core.errors import StorageError
from vision_computer.interfaces.storage import StorageInterface


class LocalFileStorage(StorageInterface):
    """Store keys as files under ``root``."""

    def __init__(self, root: str | os.PathLike[str], *, create: bool = True):
        self.root = Path(root)
        if create:
            try:
                self.root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise StorageError(f"cannot create storage root {self.root}: {exc}") from exc

    @property
    def backend_name(self) -> str:
        return "local"

    # ---- key mapping ---------------------------------------------------
    def _path(self, key: str) -> Path:
        text = str(key or "").replace("\\", "/").strip("/")
        if not text:
            raise StorageError("storage key must not be empty")
        raw = Path(text)
        if raw.is_absolute() or raw.drive or ".." in raw.parts:
            raise StorageError(f"invalid storage key: {key!r}")
        path = (self.root / raw).resolve()
        root = self.root.resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise StorageError(f"storage key escapes the root: {key!r}") from exc
        return path

    # ---- binary --------------------------------------------------------
    def read_bytes(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return path.read_bytes()
        except FileNotFoundError as exc:
            raise StorageError(f"storage key not found: {key!r}") from exc
        except OSError as exc:
            raise StorageError(f"cannot read {key!r}: {exc}") from exc

    def write_bytes(self, key: str, data: bytes, *, overwrite: bool = True) -> None:
        path = self._path(key)
        if path.exists() and not overwrite:
            raise StorageError(f"storage key already exists: {key!r}")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                os.replace(tmp_name, path)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
        except OSError as exc:
            raise StorageError(f"cannot write {key!r}: {exc}") from exc

    def exists(self, key: str) -> bool:
        try:
            return self._path(key).is_file()
        except StorageError:
            return False

    def delete(self, key: str) -> bool:
        path = self._path(key)
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise StorageError(f"cannot delete {key!r}: {exc}") from exc

    def list(self, prefix: str = "") -> list[str]:
        if not self.root.exists():
            return []
        root = self.root.resolve()
        results: list[str] = []
        for path in self.root.rglob("*"):
            if not path.is_file():
                continue
            rel = path.resolve().relative_to(root).as_posix()
            if prefix and not rel.startswith(prefix.rstrip("/")):
                continue
            results.append(rel)
        return sorted(results)


__all__ = ["LocalFileStorage"]
