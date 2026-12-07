#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vision Computer — pixel-level desktop automation framework.

All framework packages live under this namespace:

* :mod:`vision_computer.core` — models, errors, config, events, logging.
* :mod:`vision_computer.interfaces` — abstract ports.
* :mod:`vision_computer.computer` — Computer Engine backends.
* :mod:`vision_computer.locator` — Locator Engine.
* :mod:`vision_computer.automation` — macro and rule engines.
* :mod:`vision_computer.runtime` — registries, dependency resolver, storage.
* :mod:`vision_computer.plugins` — plugin system.

The distribution version is re-exported here for convenience.
"""
from __future__ import annotations

from vision_computer.core.version import VERSION, __version__

__all__ = ["__version__", "VERSION"]
