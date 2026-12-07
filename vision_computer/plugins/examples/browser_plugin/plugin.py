#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""browser_plugin —— example plugin: basic desktop-browser automation.

Tools
-----
``open_url``    focus the address bar (Ctrl/Cmd+L), type the URL and press Enter.
``click_link``  locate a link by OCR text (or a template image) and click it.
``fill_form``   click a list of (x, y) fields and type values, then optionally
                press Enter.

The plugin uses only the injected ``ComputerInterface`` / ``LocatorInterface``
ports.  It does not import a browser driver and does not hard-code any
application business logic in ``core/``.

Verification status: **NOT VERIFIED** — the handlers were not exercised against
a live browser in this environment.  The plugin's manifest and tool interface
are covered by unit tests.
"""
from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import urlparse

from vision_computer.core.errors import PluginError
from vision_computer.plugins.base import BasePlugin, PluginTool
from vision_computer.plugins.manifest import Manifest

_SCHEMA_OPEN_URL = {
    "type": "object",
    "properties": {
        "url": {"type": "string", "minLength": 1},
        "new_tab": {"type": "boolean"},
    },
    "required": ["url"],
}
_SCHEMA_CLICK_LINK = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "minLength": 1},
        "template": {"type": "string"},
        "timeout": {"type": "number", "minimum": 0, "maximum": 120},
        "threshold": {"type": "number", "minimum": 0, "maximum": 1},
        "button": {"type": "string", "enum": ["left", "right", "middle"]},
    },
    "required": ["text"],
}
_SCHEMA_FILL_FORM = {
    "type": "object",
    "properties": {
        "fields": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "text": {"type": "string"},
                },
                "required": ["x", "y", "text"],
            },
        },
        "submit": {"type": "boolean"},
    },
    "required": ["fields"],
}


class BrowserPlugin(BasePlugin):
    verification_status = (
        "NOT VERIFIED: no live browser automation was run; handlers use the "
        "injected Computer/Locator ports"
    )

    def __init__(self, manifest=None):
        super().__init__(
            manifest or Manifest.from_file(Path(__file__).with_name("manifest.json"))
        )
        self.add_tool(PluginTool(
            "open_url",
            "Focus the browser address bar, type a URL and press Enter.",
            _SCHEMA_OPEN_URL, self.open_url,
        ))
        self.add_tool(PluginTool(
            "click_link",
            "Find a link by visible text (OCR locator) or a template image and click it.",
            _SCHEMA_CLICK_LINK, self.click_link,
        ))
        self.add_tool(PluginTool(
            "fill_form",
            "Click screenshot-space fields and type their values; optionally submit.",
            _SCHEMA_FILL_FORM, self.fill_form,
        ))

    # ---- tools ---------------------------------------------------------
    def open_url(self, url: str, new_tab: bool = False) -> dict:
        parsed = urlparse(str(url))
        if parsed.scheme not in ("http", "https", "file") or not (
                parsed.netloc or parsed.path):
            raise PluginError(
                f"open_url expects an http/https/file URL, got {url!r}"
            )
        computer = self.require_computer()
        modifier = "command" if str(computer.platform).lower() in ("macos", "darwin") else "ctrl"
        if new_tab:
            computer.press_key(f"{modifier}+t")
            time.sleep(0.2)
        computer.press_key(f"{modifier}+l")
        time.sleep(0.1)
        computer.type_text(str(url))
        computer.press_key("enter")
        return {"url": str(url), "new_tab": bool(new_tab), "status": "submitted"}

    def click_link(self, text: str, template: str | None = None,
                   timeout: float = 5.0, threshold: float = 0.8,
                   button: str = "left") -> dict:
        computer = self.require_computer()
        locator = self.require_locator()
        if template is None and str(getattr(locator, "method", "")).lower() != "ocr":
            raise PluginError(
                "click_link(text=...) needs an OCR locator; pass template='...' "
                "to use image template matching instead"
            )
        target = template if template is not None else str(text)
        deadline = time.time() + max(0.0, float(timeout))
        last_confidence = -1.0
        while True:
            screenshot = computer.get_screenshot()
            result = locator.locate(screenshot, target, threshold=float(threshold))
            last_confidence = float(getattr(result, "confidence", -1.0))
            if getattr(result, "found", False):
                x, y = result.center
                computer.click(x, y, button=str(button))
                return {
                    "text": str(text), "template": template,
                    "clicked": [round(x, 2), round(y, 2)],
                    "confidence": round(last_confidence, 4),
                    "method": getattr(result, "method", None),
                }
            if time.time() >= deadline:
                raise PluginError(
                    f"link {text!r} was not found within {timeout:g}s "
                    f"(best confidence {last_confidence:.2f}, threshold {threshold:g})"
                )
            time.sleep(0.1)

    def fill_form(self, fields: list[dict], submit: bool = False) -> dict:
        computer = self.require_computer()
        if not isinstance(fields, list):
            raise PluginError("fill_form expects a list of {x, y, text} fields")
        filled: list[dict] = []
        for index, field in enumerate(fields):
            try:
                x = float(field["x"])
                y = float(field["y"])
                text = str(field["text"])
            except (KeyError, TypeError, ValueError) as exc:
                raise PluginError(
                    f"field {index} must contain numeric x/y and a text value"
                ) from exc
            computer.click(x, y)
            computer.type_text(text)
            filled.append({"x": x, "y": y, "text": text})
        if submit:
            computer.press_key("enter")
        return {"fields": filled, "submitted": bool(submit), "status": "filled"}


PLUGIN = BrowserPlugin

__all__ = ["BrowserPlugin", "PLUGIN"]
