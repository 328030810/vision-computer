#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""plugins —— third-party extension package.

Application automation (browsers, WeChat, Excel, ...) lives here, never in
``core/``.  The package exports the plugin contract helpers; the filesystem
manager itself lives in :mod:`runtime.plugin_registry`.
"""
from __future__ import annotations

from vision_computer.plugins.base import BasePlugin, PluginTool, PluginToolRegistry, validate_arguments
from vision_computer.plugins.manifest import (
    CORE_VERSION,
    Manifest,
    load_manifest,
    split_entrypoint,
    validate_manifest,
)

__all__ = [
    "BasePlugin",
    "PluginTool",
    "PluginToolRegistry",
    "validate_arguments",
    "Manifest",
    "CORE_VERSION",
    "load_manifest",
    "validate_manifest",
    "split_entrypoint",
]
