#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Single source of truth for the Vision Computer distribution version.

The distribution version (``0.1.0``) is independent from:

* the framework plugin API version (:data:`interfaces.plugin.PLUGIN_API_VERSION`,
  ``1.0``), and
* the plugin core protocol version (:data:`plugins.manifest.CORE_VERSION`,
  ``1.0.0``).

``pyproject.toml`` reads this attribute dynamically, so bump the version here
and nowhere else.
"""
from __future__ import annotations

__version__ = "0.1.0"
VERSION = __version__

__all__ = ["__version__", "VERSION"]
