#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core.logging —— logging setup for Vision Computer (standard library only).

All framework loggers live under the ``vision_computer`` namespace and do not
propagate into the root logger by default.  Configuration is idempotent so
importing modules never installs duplicate handlers.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from typing import Any, TextIO

LOGGER_NAME = "vision_computer"
_HANDLER_MARK = "_vision_computer_handler"

_LEVELS = {
    "CRITICAL": logging.CRITICAL,
    "ERROR": logging.ERROR,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "INFO": logging.INFO,
    "DEBUG": logging.DEBUG,
    "NOTSET": logging.NOTSET,
}


class JsonFormatter(logging.Formatter):
    """One JSON object per log record (for machine-readable logs / audit)."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": round(record.created, 6),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        for key in ("event", "tool", "plugin", "computer", "locator", "duration_ms"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__(fmt="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")


def parse_level(level: str | int | None) -> int:
    if level is None:
        return logging.INFO
    if isinstance(level, int):
        return level
    text = str(level).strip().upper()
    if text in _LEVELS:
        return _LEVELS[text]
    raise ValueError(f"unknown log level: {level!r}")


def configure_logging(level: str | int | None = None, *, json_output: bool = False,
                      stream: TextIO | None = None, force: bool = False) -> logging.Logger:
    """Configure the framework logger and return it.

    ``level`` defaults to ``VC_LOG_LEVEL`` (INFO).  ``json_output`` defaults to
    ``VC_LOG_JSON`` when not passed explicitly?  Callers pass it; CLI/config
    wiring can read the environment through :class:`core.config.Config`.
    """
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(parse_level(level))
    logger.propagate = False
    stream = stream if stream is not None else sys.stderr
    existing = [h for h in logger.handlers if getattr(h, _HANDLER_MARK, False)]
    if existing and not force:
        # Reuse the existing handler, but update level/format if requested.
        for handler in existing:
            handler.setLevel(logger.level)
            handler.setStream(stream) if hasattr(handler, "setStream") else None
            handler.setFormatter(JsonFormatter() if json_output else TextFormatter())
        return logger
    for handler in existing:
        logger.removeHandler(handler)
    handler = logging.StreamHandler(stream)
    setattr(handler, _HANDLER_MARK, True)
    handler.setLevel(logger.level)
    handler.setFormatter(JsonFormatter() if json_output else TextFormatter())
    logger.addHandler(handler)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a namespaced logger (``vision_computer.<name>``)."""
    if not name:
        return logging.getLogger(LOGGER_NAME)
    name = str(name)
    if name == LOGGER_NAME or name.startswith(LOGGER_NAME + "."):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


def ensure_configured() -> logging.Logger:
    """Configure logging from the environment once, if nothing is configured."""
    logger = logging.getLogger(LOGGER_NAME)
    if not any(getattr(h, _HANDLER_MARK, False) for h in logger.handlers):
        level = os.environ.get("VC_LOG_LEVEL", "INFO")
        json_output = os.environ.get("VC_LOG_JSON", "").strip().lower() in ("1", "true", "yes", "on")
        return configure_logging(level, json_output=json_output)
    return logger


def log_duration(logger: logging.Logger, message: str, started_at: float, **extra: Any) -> None:
    """Convenience: log a message with a ``duration_ms`` field."""
    logger.info(message, extra={"duration_ms": round((time.perf_counter() - started_at) * 1000, 3), **extra})


__all__ = [
    "LOGGER_NAME",
    "JsonFormatter",
    "TextFormatter",
    "parse_level",
    "configure_logging",
    "get_logger",
    "ensure_configured",
    "log_duration",
]
