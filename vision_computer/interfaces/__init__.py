#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""interfaces —— abstract ports shared by the framework.

This package depends only on ``core`` and the standard library.  It must not
import platform adapters, AI SDKs or the MCP SDK.
"""
from __future__ import annotations

from vision_computer.interfaces.computer import ComputerInterface, PointLike
from vision_computer.interfaces.locator import CaptureCallable, LocatorError, LocatorInterface
from vision_computer.interfaces.plugin import (
    PLUGIN_API_VERSION,
    PluginContext,
    PluginInterface,
    PluginManifest,
)
from vision_computer.interfaces.storage import StorageError, StorageInterface

__all__ = [
    "ComputerInterface",
    "PointLike",
    "LocatorInterface",
    "LocatorError",
    "CaptureCallable",
    "PluginInterface",
    "PluginManifest",
    "PluginContext",
    "PLUGIN_API_VERSION",
    "StorageInterface",
    "StorageError",
]
