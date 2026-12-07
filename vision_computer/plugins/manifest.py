#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""plugins.manifest —— plugin manifest loading and validation.

A plugin directory contains ``manifest.json``::

    {
      "name": "browser_plugin",
      "version": "1.0.0",
      "description": "Open URLs and fill forms in a desktop browser.",
      "entrypoint": "plugin.py:BrowserPlugin",
      "dependencies": {"other_plugin": ">=1.0,<2.0"},
      "min_core_version": "1.0.0",
      "author": "Example Author",
      "api_version": "1.0",
      "capabilities": ["browser"],
      "metadata": {}
    }

``entrypoint`` is ``relative/module.py:ClassName``.  When the class name is
omitted the loader looks for ``PLUGIN``, ``plugin`` or ``create_plugin`` in the
module.

Only the standard library, :mod:`core`, :mod:`interfaces.plugin` and
:mod:`runtime.dependency_resolver` are imported.  This module is shared by the
filesystem plugin manager; it does not import any plugin.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from vision_computer.core.errors import DependencyError, PluginError
from vision_computer.interfaces.plugin import PLUGIN_API_VERSION, PluginManifest
from vision_computer.runtime.dependency_resolver import (
    compare_versions,
    parse_version,
    validate_spec,
)

#: Version of the Vision Computer core/plugin API this build implements.
#: ``min_core_version`` in a manifest is checked against this value.
CORE_VERSION = "1.0.0"

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
_ENTRYPOINT_FILE_RE = re.compile(r"^[A-Za-z0-9_./\\\-]+\.py$")


def split_entrypoint(entrypoint: str) -> tuple[str, str | None]:
    """Split ``"plugin.py:ClassName"`` into ``("plugin.py", "ClassName")``."""
    text = str(entrypoint or "").strip()
    if not text:
        raise PluginError("manifest entrypoint must not be empty")
    if ":" in text:
        module_path, _, class_name = text.rpartition(":")
        class_name = class_name.strip() or None
    else:
        module_path, class_name = text, None
    module_path = module_path.strip()
    if not module_path:
        raise PluginError(f"invalid entrypoint: {entrypoint!r}")
    if not _ENTRYPOINT_FILE_RE.match(module_path):
        raise PluginError(
            f"invalid entrypoint module {module_path!r}: expected a relative .py path"
        )
    return module_path, class_name


def _validate_entrypoint(entrypoint: Any, source_dir: Path | None) -> list[str]:
    problems: list[str] = []
    try:
        module_path, _class_name = split_entrypoint(str(entrypoint or ""))
    except PluginError as exc:
        return [str(exc)]
    path = Path(module_path.replace("\\", "/"))
    if path.is_absolute() or path.drive or ".." in path.parts:
        problems.append(f"entrypoint must stay inside the plugin directory: {module_path!r}")
    elif source_dir is not None and not (Path(source_dir) / path).is_file():
        problems.append(
            f"entrypoint file not found: {Path(source_dir) / path}"
        )
    return problems


@dataclass
class Manifest:
    """Validated plugin metadata (Phase 4 manifest format)."""

    name: str = ""
    version: str = ""
    description: str = ""
    entrypoint: str = "plugin.py"
    dependencies: dict[str, str] = field(default_factory=dict)
    min_core_version: str = CORE_VERSION
    api_version: str = PLUGIN_API_VERSION
    author: str = ""
    capabilities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    _pre_validation_problems: list[str] = field(default_factory=list, repr=False,
                                                compare=False)

    # ---- construction --------------------------------------------------
    def __post_init__(self) -> None:
        self.name = str(self.name or "").strip()
        self.version = str(self.version or "").strip()
        self.description = str(self.description or "")
        self.entrypoint = str(self.entrypoint or "plugin.py").strip()
        self.min_core_version = str(self.min_core_version or CORE_VERSION).strip()
        self.api_version = str(self.api_version or PLUGIN_API_VERSION).strip()
        self.author = str(self.author or "")
        problems = list(self._pre_validation_problems or [])

        raw_dependencies = self.dependencies
        if isinstance(raw_dependencies, Mapping):
            self.dependencies = {
                str(k).strip(): str(v).strip()
                for k, v in raw_dependencies.items()
            }
        else:
            self.dependencies = {}
            problems.append("dependencies must be an object (name -> version spec)")

        raw_capabilities = self.capabilities
        if isinstance(raw_capabilities, (list, tuple)):
            self.capabilities = [str(c) for c in raw_capabilities]
        else:
            self.capabilities = []
            problems.append("capabilities must be a list")

        raw_metadata = self.metadata
        if isinstance(raw_metadata, Mapping):
            self.metadata = dict(raw_metadata)
        else:
            self.metadata = {}
            problems.append("metadata must be an object")
        self._pre_validation_problems = problems

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, strict: bool = False) -> "Manifest":
        """Build a manifest from a mapping.

        With ``strict=False`` (the default) malformed fields are kept and
        reported by :meth:`validate`; with ``strict=True`` an invalid manifest
        raises :class:`PluginError` immediately.
        """
        if not isinstance(data, Mapping):
            raise PluginError("manifest must be a JSON object")
        known = {
            "name", "version", "description", "entrypoint", "dependencies",
            "min_core_version", "api_version", "author", "capabilities",
            "metadata",
        }
        manifest = cls(
            name=data.get("name", ""),
            version=data.get("version", ""),
            description=data.get("description", ""),
            entrypoint=data.get("entrypoint", "plugin.py"),
            dependencies=data.get("dependencies", {}) or {},
            min_core_version=data.get("min_core_version", CORE_VERSION),
            api_version=data.get("api_version", PLUGIN_API_VERSION),
            author=data.get("author", ""),
            capabilities=data.get("capabilities", []) or [],
            metadata=data.get("metadata", {}) or {},
        )
        extras = {k: v for k, v in data.items() if k not in known}
        if extras:
            manifest.metadata.setdefault("manifest_extras", extras)
        if strict:
            manifest.ensure_valid()
        return manifest

    @classmethod
    def from_file(cls, path: str | Path, *, strict: bool = False) -> "Manifest":
        manifest_path = Path(path)
        if manifest_path.is_dir():
            manifest_path = manifest_path / "manifest.json"
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise PluginError(f"manifest not found: {manifest_path}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise PluginError(f"cannot read manifest {manifest_path}: {exc}") from exc
        return cls.from_dict(raw, strict=strict)

    # ---- validation ----------------------------------------------------
    def validate(self, *, source_dir: str | Path | None = None) -> list[str]:
        """Return every manifest problem (empty means valid)."""
        problems: list[str] = list(self._pre_validation_problems)
        if not self.name:
            problems.append("missing required field: name")
        elif not _NAME_RE.match(self.name):
            problems.append(
                f"invalid plugin name {self.name!r}: use letters, digits, '_', '-' or '.'"
            )
        if not self.version:
            problems.append("missing required field: version")
        else:
            try:
                parse_version(self.version)
            except DependencyError as exc:
                problems.append(f"invalid plugin version {self.version!r}: {exc}")

        if not isinstance(self.description, str) or not self.description.strip():
            problems.append("description must be a non-empty string")
        if len(self.description) > 2000:
            problems.append("description must be at most 2000 characters")

        problems.extend(_validate_entrypoint(
            self.entrypoint, Path(source_dir) if source_dir is not None else None
        ))

        if not isinstance(self.dependencies, Mapping):
            problems.append("dependencies must be an object (name -> version spec)")
        else:
            for dep, spec in self.dependencies.items():
                if dep == self.name:
                    problems.append("plugin must not depend on itself")
                    continue
                if not _NAME_RE.match(str(dep)):
                    problems.append(f"invalid dependency name: {dep!r}")
                    continue
                try:
                    validate_spec(spec)
                except DependencyError as exc:
                    problems.append(f"invalid version spec for {dep!r}: {exc}")

        try:
            parse_version(self.min_core_version)
        except DependencyError as exc:
            problems.append(f"invalid min_core_version {self.min_core_version!r}: {exc}")
        else:
            try:
                if compare_versions(CORE_VERSION, self.min_core_version) < 0:
                    problems.append(
                        f"plugin requires core >= {self.min_core_version}, "
                        f"but this core is {CORE_VERSION}"
                    )
            except DependencyError as exc:
                problems.append(f"invalid min_core_version: {exc}")

        api_major = str(self.api_version).split(".", 1)[0]
        core_major = PLUGIN_API_VERSION.split(".", 1)[0]
        if api_major != core_major:
            problems.append(
                f"plugin API {self.api_version!r} is incompatible with "
                f"{PLUGIN_API_VERSION!r}"
            )
        if not isinstance(self.capabilities, list):
            problems.append("capabilities must be a list")
        if not isinstance(self.metadata, Mapping):
            problems.append("metadata must be an object")
        return problems

    @property
    def valid(self) -> bool:
        return not self.validate()

    def ensure_valid(self, *, source_dir: str | Path | None = None) -> "Manifest":
        problems = self.validate(source_dir=source_dir)
        if problems:
            raise PluginError(
                f"invalid manifest for {self.name or '<unnamed>'}: "
                + "; ".join(problems),
                details={"problems": problems},
            )
        return self

    # ---- conversion ----------------------------------------------------
    def to_plugin_manifest(self) -> PluginManifest:
        """Convert to the interface-level :class:`PluginManifest`."""
        metadata = dict(self.metadata)
        metadata.setdefault("entrypoint", self.entrypoint)
        metadata.setdefault("min_core_version", self.min_core_version)
        return PluginManifest(
            name=self.name,
            version=self.version,
            api_version=self.api_version,
            description=self.description,
            author=self.author,
            dependencies=dict(self.dependencies),
            capabilities=list(self.capabilities),
            entry_point=self.entrypoint,
            metadata=metadata,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "entrypoint": self.entrypoint,
            "dependencies": dict(self.dependencies),
            "min_core_version": self.min_core_version,
            "api_version": self.api_version,
            "author": self.author,
            "capabilities": list(self.capabilities),
            "metadata": dict(self.metadata),
        }

    def __repr__(self) -> str:
        return f"<Manifest {self.name!r} {self.version!r} entrypoint={self.entrypoint!r}>"


def load_manifest(plugin_dir: str | Path, *, strict: bool = True) -> Manifest:
    """Load and validate ``<plugin_dir>/manifest.json``."""
    directory = Path(plugin_dir)
    manifest = Manifest.from_file(directory)
    if strict:
        manifest.ensure_valid(source_dir=directory)
    return manifest


def validate_manifest(data_or_path: Mapping[str, Any] | str | Path, *,
                      source_dir: str | Path | None = None) -> list[str]:
    """Validate a manifest mapping or a ``manifest.json`` path.

    Returns the list of problems (empty means valid); it does not raise for
    ordinary validation failures.
    """
    if isinstance(data_or_path, Mapping):
        manifest = Manifest.from_dict(data_or_path)
    elif isinstance(data_or_path, (str, Path)):
        path = Path(data_or_path)
        if path.is_dir():
            source_dir = source_dir if source_dir is not None else path
        manifest = Manifest.from_file(path)
    else:
        raise PluginError("validate_manifest expects a mapping or a path")
    return manifest.validate(source_dir=source_dir)


__all__ = [
    "CORE_VERSION",
    "Manifest",
    "load_manifest",
    "split_entrypoint",
    "validate_manifest",
]
