#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backwards-compatible setup.py shim.

All metadata lives in ``pyproject.toml``.  This file exists so that very old
pip/setuptools versions (which do not implement PEP 517 builds) can still run
``python setup.py sdist bdist_wheel``.  New tooling should use
``python -m build``.
"""
from setuptools import setup

setup()
