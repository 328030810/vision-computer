#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wechat_plugin —— example plugin: desktop WeChat contact lookup/messaging.

Tools
-----
``find_contact``  locate a contact name on screen with an OCR locator.
``send_message``  click the contact, optionally click the message box and type
                  a message, then press Enter.

The plugin only talks to the injected ``ComputerInterface`` and
``LocatorInterface`` ports; all WeChat-specific behaviour lives here instead of
``core/``.

Verification status: **NOT VERIFIED** — WeChat was not running in this
environment, so the handlers were not exercised against the real client.  The
manifest and tool schema are unit-tested.
"""
from __future__ import annotations

import time
from pathlib import Path

from vision_computer.core.errors import PluginError
from vision_computer.plugins.base import BasePlugin, PluginTool
from vision_computer.plugins.manifest import Manifest

_SCHEMA_FIND_CONTACT = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1},
        "template": {"type": "string"},
        "threshold": {"type": "number", "minimum": 0, "maximum": 1},
        "timeout": {"type": "number", "minimum": 0, "maximum": 120},
        "region": {
            "type": "array",
            "items": {"type": "number"},
        },
    },
    "required": ["name"],
}
_SCHEMA_SEND_MESSAGE = {
    "type": "object",
    "properties": {
        "contact": {"type": "string", "minLength": 1},
        "message": {"type": "string", "minLength": 1},
        "template": {"type": "string"},
        "input_box": {
            "type": "array",
            "items": {"type": "number"},
        },
        "timeout": {"type": "number", "minimum": 0, "maximum": 120},
    },
    "required": ["contact", "message"],
}


class WeChatPlugin(BasePlugin):
    verification_status = (
        "NOT VERIFIED: WeChat desktop was not available; handlers use the "
        "injected Computer/Locator ports"
    )

    def __init__(self, manifest=None):
        super().__init__(
            manifest or Manifest.from_file(Path(__file__).with_name("manifest.json"))
        )
        self.add_tool(PluginTool(
            "find_contact",
            "Find a WeChat contact name on screen using OCR or a template image.",
            _SCHEMA_FIND_CONTACT, self.find_contact,
        ))
        self.add_tool(PluginTool(
            "send_message",
            "Open a contact and send a text message through the desktop client.",
            _SCHEMA_SEND_MESSAGE, self.send_message,
        ))

    # ---- helpers -------------------------------------------------------
    def _locate(self, target: str, *, template: str | None = None,
                threshold: float = 0.8, timeout: float = 5.0,
                region=None):
        computer = self.require_computer()
        locator = self.require_locator()
        if template is None and str(getattr(locator, "method", "")).lower() != "ocr":
            raise PluginError(
                "WeChat text lookup needs an OCR locator; pass template='...' "
                "for image template matching"
            )
        deadline = time.time() + max(0.0, float(timeout))
        last_confidence = -1.0
        while True:
            screenshot = computer.get_screenshot()
            result = locator.locate(
                screenshot, template if template is not None else target,
                threshold=float(threshold), region=region,
            )
            last_confidence = float(getattr(result, "confidence", -1.0))
            if getattr(result, "found", False):
                return result
            if time.time() >= deadline:
                raise PluginError(
                    f"{target!r} was not found within {timeout:g}s "
                    f"(best confidence {last_confidence:.2f})"
                )
            time.sleep(0.1)

    # ---- tools ---------------------------------------------------------
    def find_contact(self, name: str, template: str | None = None,
                     threshold: float = 0.8, timeout: float = 5.0,
                     region=None) -> dict:
        result = self._locate(str(name), template=template, threshold=threshold,
                              timeout=timeout, region=region)
        x, y = result.center
        return {
            "name": str(name),
            "center": [round(x, 2), round(y, 2)],
            "bbox": result.bbox.to_dict(),
            "confidence": round(float(result.confidence), 4),
            "method": result.method,
        }

    def send_message(self, contact: str, message: str,
                     template: str | None = None,
                     input_box=None, timeout: float = 5.0) -> dict:
        computer = self.require_computer()
        found = self.find_contact(contact, template=template, timeout=timeout)
        x, y = found["center"]
        computer.click(x, y)
        time.sleep(0.3)
        if input_box is not None:
            if not isinstance(input_box, (list, tuple)) or len(input_box) != 2:
                raise PluginError("input_box must be [x, y] in screenshot coordinates")
            computer.click(float(input_box[0]), float(input_box[1]))
            time.sleep(0.1)
        computer.type_text(str(message))
        computer.press_key("enter")
        return {
            "contact": str(contact),
            "message": str(message),
            "sent": True,
            "clicked": found["center"],
        }


PLUGIN = WeChatPlugin

__all__ = ["WeChatPlugin", "PLUGIN"]
