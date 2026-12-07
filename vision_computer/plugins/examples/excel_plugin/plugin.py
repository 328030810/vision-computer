#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""excel_plugin —— example plugin: Excel workbook access.

Tools
-----
``open_workbook``  open a workbook in Excel through COM (Windows) or the OS
                   default application.
``read_cell``      read a cell value with openpyxl (no Excel UI required).

Excel-specific logic lives here, never in ``core/``.

Verification status
-------------------
* ``read_cell`` — **VERIFIED** against a real ``.xlsx`` file created with
  openpyxl in the unit tests (openpyxl is an optional runtime dependency).
* ``open_workbook`` — **NOT VERIFIED**: no live Excel UI automation was run.
"""
from __future__ import annotations

import datetime as _dt
import os
from decimal import Decimal
from pathlib import Path

from vision_computer.core.errors import PluginError
from vision_computer.plugins.base import BasePlugin, PluginTool
from vision_computer.plugins.manifest import Manifest

_SCHEMA_OPEN_WORKBOOK = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1},
        "visible": {"type": "boolean"},
    },
    "required": ["path"],
}
_SCHEMA_READ_CELL = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1},
        "sheet": {"type": "string"},
        "cell": {"type": "string", "minLength": 1},
    },
    "required": ["path", "cell"],
}


def _json_value(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return str(value)


class ExcelPlugin(BasePlugin):
    verification_status = (
        "PARTIALLY VERIFIED: read_cell uses openpyxl against real .xlsx files; "
        "open_workbook/Excel UI is NOT VERIFIED"
    )

    def __init__(self, manifest=None):
        super().__init__(
            manifest or Manifest.from_file(Path(__file__).with_name("manifest.json"))
        )
        self._excel_app = None
        self._excel_workbook = None
        self.add_tool(PluginTool(
            "open_workbook",
            "Open an Excel workbook in Excel (Windows COM) or the OS default app.",
            _SCHEMA_OPEN_WORKBOOK, self.open_workbook,
        ))
        self.add_tool(PluginTool(
            "read_cell",
            "Read one cell value from an .xlsx workbook with openpyxl.",
            _SCHEMA_READ_CELL, self.read_cell, read_only=True,
        ))

    # ---- tools ---------------------------------------------------------
    def open_workbook(self, path: str, visible: bool = True) -> dict:
        workbook_path = Path(path).expanduser()
        if not workbook_path.is_file():
            raise PluginError(f"workbook not found: {workbook_path}")
        try:
            import win32com.client  # type: ignore[import-not-found]
        except ImportError:
            if os.name == "nt":
                os.startfile(str(workbook_path))  # type: ignore[attr-defined]
                return {
                    "path": str(workbook_path),
                    "backend": "os.default_app",
                    "visible": bool(visible),
                    "status": "opened_with_default_app",
                    "verification": "NOT VERIFIED (Excel UI not exercised)",
                }
            raise PluginError(
                "opening an Excel workbook requires Windows + pywin32 "
                "(win32com) or a desktop default application"
            )
        app = win32com.client.DispatchEx("Excel.Application")
        app.Visible = bool(visible)
        app.DisplayAlerts = False
        workbook = app.Workbooks.Open(str(workbook_path.resolve()))
        self._excel_app = app
        self._excel_workbook = workbook
        sheets = [sheet.Name for sheet in workbook.Worksheets]
        return {
            "path": str(workbook_path),
            "backend": "excel_com",
            "visible": bool(visible),
            "sheets": sheets,
            "status": "opened",
            "verification": "NOT VERIFIED (Excel UI not exercised)",
        }

    def read_cell(self, path: str, cell: str = "A1", sheet: str | None = None) -> dict:
        workbook_path = Path(path).expanduser()
        if not workbook_path.is_file():
            raise PluginError(f"workbook not found: {workbook_path}")
        try:
            import openpyxl  # type: ignore[import-not-found]
        except ImportError as exc:
            raise PluginError(
                "read_cell needs openpyxl: pip install openpyxl"
            ) from exc
        try:
            workbook = openpyxl.load_workbook(
                str(workbook_path), read_only=True, data_only=True
            )
        except Exception as exc:  # noqa: BLE001 - normalize workbook errors
            raise PluginError(
                f"cannot open workbook {workbook_path}: {type(exc).__name__}: {exc}"
            ) from exc
        try:
            if sheet is None:
                worksheet = workbook.active
            else:
                if sheet not in workbook.sheetnames:
                    raise PluginError(
                        f"sheet {sheet!r} not found; available: {workbook.sheetnames}"
                    )
                worksheet = workbook[sheet]
            try:
                value = worksheet[str(cell)].value
            except Exception as exc:  # noqa: BLE001 - invalid cell reference
                raise PluginError(f"invalid cell reference {cell!r}: {exc}") from exc
            return {
                "path": str(workbook_path),
                "sheet": worksheet.title,
                "cell": str(cell),
                "value": _json_value(value),
            }
        finally:
            workbook.close()

    # ---- lifecycle -----------------------------------------------------
    def on_disable(self) -> None:
        self._close_excel()

    def on_uninstall(self) -> None:
        self._close_excel()

    def _close_excel(self) -> None:
        workbook, app = self._excel_workbook, self._excel_app
        self._excel_workbook = None
        self._excel_app = None
        if workbook is not None:
            try:
                workbook.Close(SaveChanges=False)
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass
        if app is not None:
            try:
                app.Quit()
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass


PLUGIN = ExcelPlugin

__all__ = ["ExcelPlugin", "PLUGIN"]
