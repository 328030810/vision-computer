#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core.config —— configuration management (standard library only).

Configuration is a plain dataclass with strict validation, JSON persistence and
``VC_*`` environment-variable overrides.  It intentionally does not import any
adapter: the composition root reads this object and decides which backends to
instantiate.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Mapping

from vision_computer.core.errors import ConfigurationError

_ENV_PREFIX = "VC_"
_TRUE = {"1", "true", "yes", "y", "on"}
_FALSE = {"0", "false", "no", "n", "off"}


def _parse_bool(name: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise ConfigurationError(f"{name} must be a boolean, got {value!r}")


def _parse_int(name: str, value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"{name} must be an integer, got {value!r}") from exc


def _parse_float(name: str, value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"{name} must be a number, got {value!r}") from exc


@dataclass
class Config:
    """Runtime configuration shared by entry points and the composition root."""

    coord_mode: str = "pixel"
    template_dir: str = "templates"
    max_edge: int = 1280
    jpeg_quality: int = 85
    delay: float = 0.4
    read_only: bool = False
    allowed_tools: set[str] | None = None
    dry_run: bool = False
    max_actions_per_min: int = 300
    log_text: bool = False
    window_manager: str = "auto"
    lock_window: str | None = None
    computer_backend: str = "auto"
    locator_backend: str = "auto"
    storage_root: str = ".vision_computer"
    plugin_dirs: list[str] = field(default_factory=list)
    log_level: str = "INFO"
    log_json: bool = False

    def __post_init__(self) -> None:
        if self.coord_mode not in ("pixel", "norm1000"):
            raise ConfigurationError("coord_mode must be 'pixel' or 'norm1000'")
        self.max_edge = _parse_int("max_edge", self.max_edge)
        if self.max_edge <= 0:
            raise ConfigurationError("max_edge must be > 0")
        self.jpeg_quality = _parse_int("jpeg_quality", self.jpeg_quality)
        if not 1 <= self.jpeg_quality <= 100:
            raise ConfigurationError("jpeg_quality must be between 1 and 100")
        self.delay = _parse_float("delay", self.delay)
        if self.delay < 0:
            raise ConfigurationError("delay must be >= 0")
        self.max_actions_per_min = _parse_int("max_actions_per_min", self.max_actions_per_min)
        if self.max_actions_per_min <= 0:
            raise ConfigurationError("max_actions_per_min must be > 0")
        self.read_only = _parse_bool("read_only", self.read_only)
        self.dry_run = _parse_bool("dry_run", self.dry_run)
        self.log_text = _parse_bool("log_text", self.log_text)
        self.log_json = _parse_bool("log_json", self.log_json)
        if isinstance(self.allowed_tools, str):
            self.allowed_tools = {t.strip() for t in self.allowed_tools.split(",") if t.strip()}
        elif self.allowed_tools is not None:
            self.allowed_tools = {str(t).strip() for t in self.allowed_tools if str(t).strip()}
        if isinstance(self.plugin_dirs, str):
            self.plugin_dirs = [self.plugin_dirs]
        else:
            self.plugin_dirs = [str(p) for p in (self.plugin_dirs or [])]
        self.template_dir = str(self.template_dir)
        self.storage_root = str(self.storage_root)
        self.window_manager = str(self.window_manager)
        self.computer_backend = str(self.computer_backend)
        self.locator_backend = str(self.locator_backend)
        self.log_level = str(self.log_level or "INFO").upper()
        if self.log_level not in ("CRITICAL", "ERROR", "WARNING", "WARN", "INFO", "DEBUG", "NOTSET"):
            raise ConfigurationError(f"unknown log_level: {self.log_level!r}")
        if self.window_manager not in ("auto", "none", "disabled"):
            raise ConfigurationError("window_manager must be 'auto', 'none' or 'disabled'")

    # ---- serialization -------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        out = {f.name: getattr(self, f.name) for f in fields(self)}
        if out.get("allowed_tools") is not None:
            out["allowed_tools"] = sorted(out["allowed_tools"])
        out["plugin_dirs"] = list(out.get("plugin_dirs") or [])
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None, *, strict: bool = True) -> "Config":
        data = dict(data or {})
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown and strict:
            raise ConfigurationError(f"unknown configuration keys: {sorted(unknown)}")
        clean = {k: v for k, v in data.items() if k in known}
        try:
            return cls(**clean)
        except ConfigurationError:
            raise
        except (TypeError, ValueError) as exc:
            raise ConfigurationError(f"invalid configuration: {exc}") from exc

    def merge(self, **overrides: Any) -> "Config":
        """Return a copy with non-None overrides applied."""
        clean = {k: v for k, v in overrides.items() if v is not None}
        unknown = set(clean) - {f.name for f in fields(self)}
        if unknown:
            raise ConfigurationError(f"unknown configuration keys: {sorted(unknown)}")
        return replace(self, **clean)

    def replace(self, **overrides: Any) -> "Config":
        return self.merge(**overrides)

    # ---- environment ---------------------------------------------------
    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, *, prefix: str = _ENV_PREFIX,
                 base: "Config | None" = None) -> "Config":
        env = os.environ if environ is None else environ
        cfg = base or cls()
        spec: dict[str, tuple[str, Any]] = {
            "coord_mode": ("COORD_MODE", str),
            "template_dir": ("TEMPLATE_DIR", str),
            "max_edge": ("MAX_EDGE", int),
            "jpeg_quality": ("JPEG_QUALITY", int),
            "delay": ("DELAY", float),
            "read_only": ("READ_ONLY", bool),
            "allowed_tools": ("ALLOWED_TOOLS", "csv"),
            "dry_run": ("DRY_RUN", bool),
            "max_actions_per_min": ("MAX_ACTIONS_PER_MIN", int),
            "log_text": ("LOG_TEXT", bool),
            "window_manager": ("WINDOW_MANAGER", str),
            "lock_window": ("LOCK_WINDOW", str),
            "computer_backend": ("COMPUTER_BACKEND", str),
            "locator_backend": ("LOCATOR_BACKEND", str),
            "storage_root": ("STORAGE_ROOT", str),
            "plugin_dirs": ("PLUGIN_DIRS", "pathlist"),
            "log_level": ("LOG_LEVEL", str),
            "log_json": ("LOG_JSON", bool),
        }
        values: dict[str, Any] = {}
        for attr, (env_name, kind) in spec.items():
            raw = env.get(prefix + env_name)
            if raw is None or raw == "":
                continue
            if kind is bool:
                values[attr] = _parse_bool(prefix + env_name, raw)
            elif kind is int:
                values[attr] = _parse_int(prefix + env_name, raw)
            elif kind is float:
                values[attr] = _parse_float(prefix + env_name, raw)
            elif kind == "csv":
                values[attr] = {t.strip() for t in raw.split(",") if t.strip()}
            elif kind == "pathlist":
                values[attr] = [p for p in raw.split(os.pathsep) if p]
            else:
                values[attr] = raw
        return cfg.merge(**values)

    # ---- files ---------------------------------------------------------
    @classmethod
    def load(cls, path: str | os.PathLike[str], *, missing_ok: bool = False,
             strict: bool = True) -> "Config":
        p = Path(path)
        if not p.exists():
            if missing_ok:
                return cls()
            raise ConfigurationError(f"configuration file not found: {p}")
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigurationError(f"cannot read configuration {p}: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigurationError(f"configuration {p} must contain a JSON object")
        return cls.from_dict(data, strict=strict)

    def save(self, path: str | os.PathLike[str]) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
        from vision_computer.core.events import Events, get_event_bus
        get_event_bus().emit(Events.CONFIG_SAVED, {"path": str(p)})
        return p

    # ---- adapter-friendly views ---------------------------------------
    def to_tools_kwargs(self) -> dict[str, Any]:
        """Keyword arguments accepted by ``computer_tools.ComputerTools``."""
        window_manager: Any = None if self.window_manager in ("none", "disabled") else self.window_manager
        return {
            "coord_mode": self.coord_mode,
            "template_dir": self.template_dir,
            "max_edge": self.max_edge,
            "read_only": self.read_only,
            "allowed": self.allowed_tools,
            "delay": self.delay,
            "dry_run": self.dry_run,
            "max_actions_per_min": self.max_actions_per_min,
            "log_text": self.log_text,
            "window_manager": window_manager,
            "lock_window": self.lock_window,
        }

    def to_computer_kwargs(self) -> dict[str, Any]:
        """Keyword arguments accepted by the desktop Computer adapters."""
        return {
            "max_edge": self.max_edge,
            "jpeg_quality": self.jpeg_quality,
            "delay": self.delay,
            "dry_run": self.dry_run,
        }


def default_config() -> Config:
    return Config()


__all__ = ["Config", "default_config"]
