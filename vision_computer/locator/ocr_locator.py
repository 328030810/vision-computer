#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""locator.ocr_locator —— text location through OCR.

Backend selection (first available wins; override with ``VISION_OCR_BACKEND``):

1. ``windows`` — Windows.Media.Ocr through the PowerShell WinRT bridge
   (``locator/_windows_ocr.ps1``).  Works on Windows 10/11 without extra Python
   packages and was verified against real generated screenshots.
2. ``tesseract`` — the Tesseract CLI (``tesseract image stdout … tsv``), used
   when the executable is installed.
3. none — :class:`OCRLocator` deactivates and reports ``NOT VERIFIED`` with the
   reason in :attr:`OCRLocator.unavailable_reason`.

The reported ``confidence`` is a **text-match** score (1.0 exact, 0.95
case-insensitive, 0.9 punctuation/whitespace-normalized, 0.8 partial), not a
fabricated OCR engine confidence.  Engine confidence values, when the backend
provides them, are kept in ``details["ocr_confidence"]``.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from PIL import Image

from vision_computer.core.errors import LocatorError
from vision_computer.core.models import BBox, Capability, LocateResult
from vision_computer.locator.base import (BaseLocator, LocatorResult, ensure_valid_locator_result,
                          image_size, parse_region)


# ---------------------------------------------------------------------------
# OCR data model
# ---------------------------------------------------------------------------

@dataclass
class OcrWord:
    """One recognized word in image pixel coordinates."""

    text: str
    bbox: BBox
    line: int = 0
    confidence: float | None = None


@dataclass
class OcrText:
    """Recognized words plus engine metadata."""

    text: str
    words: list[OcrWord] = field(default_factory=list)
    engine: str = "unknown"
    language: str | None = None

    def lines(self) -> dict[int, list[OcrWord]]:
        grouped: dict[int, list[OcrWord]] = {}
        for word in self.words:
            grouped.setdefault(int(word.line), []).append(word)
        for words in grouped.values():
            words.sort(key=lambda w: (w.bbox.x0, w.bbox.y0))
        return grouped


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

def _powershell() -> str | None:
    return shutil.which("powershell") or shutil.which("powershell.exe")


def _decode_process_output(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "utf-16", "mbcs"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


class WindowsPowerShellOcrBackend:
    """Use the OCR engine built into Windows via Windows.Media.Ocr."""

    name = "windows_media_ocr"

    def __init__(self, *, timeout: float = 30.0):
        self.timeout = float(timeout)
        self.script = Path(__file__).with_name("_windows_ocr.ps1")
        self.powershell = _powershell()
        self.reason: str | None = None
        if os.name != "nt":
            self.reason = "Windows.Media.Ocr is only available on Windows"
        elif not self.script.exists():
            self.reason = f"OCR bridge script is missing: {self.script}"
        elif not self.powershell:
            self.reason = "PowerShell was not found on PATH"

    @property
    def available(self) -> bool:
        return self.reason is None

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "available": self.available, "reason": self.reason,
                "powershell": self.powershell}

    def recognize(self, image: "Image.Image") -> OcrText:
        if not self.available:
            raise LocatorError(self.reason or "Windows OCR is unavailable")
        with tempfile.TemporaryDirectory(prefix="vc_ocr_") as tmp:
            path = Path(tmp) / "input.png"
            image.convert("RGB").save(path, format="PNG")
            command = [self.powershell, "-NoProfile", "-NonInteractive",
                       "-ExecutionPolicy", "Bypass", "-File", str(self.script),
                       "-Path", str(path)]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                completed = subprocess.run(
                    command, capture_output=True, timeout=self.timeout,
                    creationflags=creationflags, check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise LocatorError(
                    f"Windows OCR timed out after {self.timeout:g}s",
                    details={"backend": self.name},
                ) from exc
        stdout = _decode_process_output(completed.stdout).lstrip("﻿").strip()
        stderr = _decode_process_output(completed.stderr).strip()
        if completed.returncode != 0:
            raise LocatorError(
                f"Windows OCR failed (exit {completed.returncode}): {stderr[-500:]}",
                details={"backend": self.name, "stderr": stderr[-2000:],
                         "returncode": completed.returncode},
            )
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise LocatorError(
                "Windows OCR returned non-JSON output",
                details={"backend": self.name, "stdout": stdout[:1000], "stderr": stderr[-1000:]},
            ) from exc

        words: list[OcrWord] = []
        for item in payload.get("words") or []:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            bbox = BBox(float(item.get("x", 0.0)), float(item.get("y", 0.0)),
                        max(0.0, float(item.get("width", 0.0))),
                        max(0.0, float(item.get("height", 0.0))))
            if bbox.width <= 0 or bbox.height <= 0:
                continue
            words.append(OcrWord(text=text, bbox=bbox,
                                 line=int(item.get("line_index", 0)), confidence=None))
        return OcrText(text=str(payload.get("text") or ""), words=words,
                       engine=self.name, language=payload.get("language"))


class TesseractOcrBackend:
    """Use the Tesseract command-line executable (TSV output)."""

    name = "tesseract"

    def __init__(self, *, language: str = "eng", timeout: float = 30.0):
        self.language = str(language or "eng")
        self.timeout = float(timeout)
        self.executable = shutil.which("tesseract")
        self.reason: str | None = None
        if not self.executable:
            self.reason = "tesseract executable was not found on PATH"

    @property
    def available(self) -> bool:
        return self.reason is None

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "available": self.available, "reason": self.reason,
                "executable": self.executable, "language": self.language}

    def recognize(self, image: "Image.Image") -> OcrText:
        if not self.available:
            raise LocatorError(self.reason or "Tesseract is unavailable")
        with tempfile.TemporaryDirectory(prefix="vc_ocr_") as tmp:
            path = Path(tmp) / "input.png"
            image.convert("RGB").save(path, format="PNG")
            command = [self.executable, str(path), "stdout", "-l", self.language,
                       "--psm", "6", "tsv"]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                completed = subprocess.run(
                    command, capture_output=True, timeout=self.timeout,
                    creationflags=creationflags, check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise LocatorError(
                    f"Tesseract timed out after {self.timeout:g}s",
                    details={"backend": self.name},
                ) from exc
        stderr = _decode_process_output(completed.stderr).strip()
        if completed.returncode != 0:
            raise LocatorError(
                f"Tesseract failed (exit {completed.returncode}): {stderr[-500:]}",
                details={"backend": self.name, "stderr": stderr[-2000:]},
            )
        text = _decode_process_output(completed.stdout)
        words = _parse_tesseract_tsv(text)
        return OcrText(text=" ".join(w.text for w in words), words=words,
                       engine=self.name, language=self.language)


def _parse_tesseract_tsv(payload: str) -> list[OcrWord]:
    """Parse Tesseract TSV rows into words (level 5 rows only)."""
    words: list[OcrWord] = []
    line_ids: dict[tuple[str, str, str], int] = {}
    reader = csv.DictReader(io.StringIO(payload), delimiter="\t")
    for row in reader:
        if str(row.get("level", "")).strip() != "5":
            continue
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        try:
            confidence = float(row.get("conf", "-1"))
        except (TypeError, ValueError):
            confidence = -1.0
        if confidence < 0:
            continue
        key = (str(row.get("block_num", "0")), str(row.get("par_num", "0")),
               str(row.get("line_num", "0")))
        line_index = line_ids.setdefault(key, len(line_ids))
        try:
            bbox = BBox(float(row.get("left", 0)), float(row.get("top", 0)),
                        float(row.get("width", 0)), float(row.get("height", 0)))
        except (TypeError, ValueError):
            continue
        if bbox.width <= 0 or bbox.height <= 0:
            continue
        words.append(OcrWord(text=text, bbox=bbox, line=line_index,
                             confidence=max(0.0, min(1.0, confidence / 100.0))))
    return words


def backend_report() -> dict[str, Any]:
    """Describe every OCR backend without performing recognition."""
    windows = WindowsPowerShellOcrBackend()
    tesseract = TesseractOcrBackend()
    return {"windows": windows.describe(), "tesseract": tesseract.describe(),
            "selected": detect_backend().name if detect_backend() else None}


def detect_backend(preferred: str | None = None):
    """Select an OCR backend, honouring ``VISION_OCR_BACKEND``."""
    choice = (preferred or os.environ.get("VISION_OCR_BACKEND", "")).strip().lower()
    windows = WindowsPowerShellOcrBackend()
    tesseract = TesseractOcrBackend()
    if choice in ("none", "off", "disabled", "0"):
        return None
    if choice in ("windows", "windows_ocr", "windows_media_ocr", "winrt"):
        return windows if windows.available else None
    if choice in ("tesseract", "tess"):
        return tesseract if tesseract.available else None
    if windows.available:
        return windows
    if tesseract.available:
        return tesseract
    return None


# ---------------------------------------------------------------------------
# Text matching
# ---------------------------------------------------------------------------

def _normalized(text: str) -> str:
    folded = unicodedata.normalize("NFKC", str(text)).casefold()
    return re.sub(r"[^\w]+", " ", folded, flags=re.UNICODE).strip()


def _text_match_confidence(span_text: str, target: str) -> tuple[float, str | None]:
    """Return ``(confidence, kind)`` for a candidate span of OCR words."""
    if not span_text or not target:
        return 0.0, None
    if span_text == target:
        return 1.0, "exact"
    if span_text.casefold() == target.casefold():
        return 0.95, "case_insensitive"
    normalized_span, normalized_target = _normalized(span_text), _normalized(target)
    if normalized_span and normalized_span == normalized_target:
        return 0.9, "normalized"
    if normalized_target and (normalized_target in normalized_span
                              or normalized_span in normalized_target):
        return 0.8, "partial"
    return 0.0, None


def _union_bbox(boxes: Iterable[BBox]) -> BBox:
    boxes = list(boxes)
    x0 = min(b.x0 for b in boxes)
    y0 = min(b.y0 for b in boxes)
    x1 = max(b.x1 for b in boxes)
    y1 = max(b.y1 for b in boxes)
    return BBox.from_xyxy(x0, y0, x1, y1)


def _iou(first: BBox, second: BBox) -> float:
    overlap = first.intersect(second)
    if overlap is None or overlap.area <= 0:
        return 0.0
    union = first.area + second.area - overlap.area
    return float(overlap.area / union) if union > 0 else 0.0


def _suppress_overlaps(matches: list[dict[str, Any]], threshold: float = 0.5
                       ) -> list[dict[str, Any]]:
    ordered = sorted(matches, key=lambda m: (-m["confidence"], -m["bbox"].area))
    kept: list[dict[str, Any]] = []
    for match in ordered:
        if any(_iou(match["bbox"], other["bbox"]) > threshold for other in kept):
            continue
        kept.append(match)
    return kept


def _shift_clip(bbox: BBox, ox: float, oy: float,
                width: int, height: int) -> BBox | None:
    x0 = max(0.0, min(float(width), bbox.x0 + ox))
    y0 = max(0.0, min(float(height), bbox.y0 + oy))
    x1 = max(0.0, min(float(width), bbox.x1 + ox))
    y1 = max(0.0, min(float(height), bbox.y1 + oy))
    if x1 - x0 < 1.0 or y1 - y0 < 1.0:
        return None
    return BBox.from_xyxy(x0, y0, x1, y1)


def find_text_matches(ocr: OcrText, target: str, *, offset: tuple[float, float] = (0.0, 0.0),
                      clip_size: tuple[int, int] | None = None) -> list[dict[str, Any]]:
    """Find ``target`` in recognized words; returns matches best first.

    Each match dict has ``bbox`` (full image coordinates), ``confidence``,
    ``kind``, ``text`` and ``ocr_confidence`` (average engine confidence when
    available).  Overlapping duplicates are suppressed.
    """
    target = str(target)
    target_tokens = _normalized(target).split()
    if not target_tokens:
        raise LocatorError("OCR target text is empty after normalization")
    ox, oy = float(offset[0]), float(offset[1])
    matches: list[dict[str, Any]] = []

    for _line_index, words in ocr.lines().items():
        for start in range(len(words)):
            max_length = min(len(words) - start, max(1, len(target_tokens) + 1))
            for length in range(1, max_length + 1):
                span = words[start:start + length]
                span_text = " ".join(w.text for w in span)
                confidence, kind = _text_match_confidence(span_text, target)
                if confidence <= 0:
                    continue
                shifted = [_shift_clip(w.bbox, ox, oy, *clip_size)
                           if clip_size else w.bbox for w in span]
                boxes = [box for box in shifted if box is not None]
                if not boxes:
                    continue
                engine_conf = [w.confidence for w in span if w.confidence is not None]
                matches.append({
                    "bbox": _union_bbox(boxes),
                    "confidence": confidence,
                    "kind": kind,
                    "text": span_text,
                    "ocr_confidence": (sum(engine_conf) / len(engine_conf)
                                       if engine_conf else None),
                })
        # Whole-line fallback catches OCR that splits/merges words.
        line_text = " ".join(w.text for w in words)
        confidence, kind = _text_match_confidence(line_text, target)
        if confidence == 0.8:  # only the containment case; exact spans handled above
            boxes = [box for w in words
                     if (box := (_shift_clip(w.bbox, ox, oy, *clip_size)
                                 if clip_size else w.bbox)) is not None]
            if boxes:
                engine_conf = [w.confidence for w in words if w.confidence is not None]
                matches.append({
                    "bbox": _union_bbox(boxes),
                    "confidence": 0.8,
                    "kind": "line_partial",
                    "text": line_text,
                    "ocr_confidence": (sum(engine_conf) / len(engine_conf)
                                       if engine_conf else None),
                })
    return _suppress_overlaps(matches)


# ---------------------------------------------------------------------------
# Locator
# ---------------------------------------------------------------------------

class OCRLocator(BaseLocator):
    """Locate on-screen text with Windows.Media.Ocr or Tesseract."""

    def __init__(self, backend: str | None = None, *, language: str = "eng",
                 timeout: float = 30.0):
        super().__init__("ocr", "ocr")
        self.language = str(language or "eng")
        self._preferred = backend
        self._backend = detect_backend(backend)
        self._backend_error: str | None = None
        if self._backend is None:
            choice = (backend or os.environ.get("VISION_OCR_BACKEND", "")).strip().lower()
            if choice in ("none", "off", "disabled", "0"):
                self._backend_error = "OCR was explicitly disabled (VISION_OCR_BACKEND=none)"
            elif choice:
                self._backend_error = f"requested OCR backend {choice!r} is not available"
            else:
                self._backend_error = (
                    "No OCR backend available: Windows.Media.Ocr bridge could not be used "
                    "and tesseract is not installed"
                )
            self.deactivate()

    # ---- capability / status ------------------------------------------
    @property
    def backend(self):
        return self._backend

    @property
    def backend_name(self) -> str | None:
        return getattr(self._backend, "name", None)

    @property
    def available(self) -> bool:
        return super().available and self._backend is not None

    @property
    def unavailable_reason(self) -> str | None:
        if self._backend is not None:
            return None
        return f"NOT VERIFIED: {self._backend_error}"

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "method": self.method,
            "available": self.available,
            "backend": self.backend_name,
            "reason": self.unavailable_reason,
            "backends": {"windows": WindowsPowerShellOcrBackend().describe(),
                         "tesseract": TesseractOcrBackend().describe()},
        }

    def get_capabilities(self) -> list[Capability]:
        return [Capability("ocr_location", self.available, {
            "method": self.method,
            "backend": self.backend_name,
            "reason": self.unavailable_reason,
        })]

    # ---- target / backend plumbing -------------------------------------
    @staticmethod
    def target_text(template: Any) -> str:
        if isinstance(template, str):
            text = template
        elif isinstance(template, Mapping):
            text = template.get("text", template.get("target", ""))
        elif isinstance(template, (tuple, list)):
            text = " ".join(str(v) for v in template)
        else:
            text = str(template) if template is not None else ""
        text = str(text).strip()
        if not text:
            raise LocatorError("OCR template must be a non-empty string (or {'text': ...})")
        return text

    def _require_backend(self):
        if self._backend is None:
            raise LocatorError(
                self.unavailable_reason or "OCR backend is unavailable",
                details={"not_verified": True, "reason": self._backend_error},
            )
        return self._backend

    def _crop(self, image: Any, region: Any):
        size = image_size(image)
        if size is None:
            raise LocatorError("OCR requires an image with a known size")
        region_px = parse_region(region, size)
        if region_px is None:
            return image, (0.0, 0.0), size
        if not hasattr(image, "crop"):
            raise LocatorError("OCR requires a PIL image")
        x0 = max(0, int(math.floor(region_px[0])))
        y0 = max(0, int(math.floor(region_px[1])))
        x1 = min(size[0], int(math.ceil(region_px[2])))
        y1 = min(size[1], int(math.ceil(region_px[3])))
        if x1 - x0 < 1 or y1 - y0 < 1:
            raise LocatorError(f"OCR region is empty after clipping: {region_px!r}")
        return image.crop((x0, y0, x1, y1)), (float(x0), float(y0)), size

    def _recognize(self, image: Any, template: Any, region: Any,
                   screenshot_version: int | None, threshold: float,
                   scale: Any = None) -> tuple[str, list[dict[str, Any]], OcrText,
                                                tuple[int, int], int | None]:
        backend = self._require_backend()
        target = self.target_text(template)
        threshold = float(threshold)
        if not math.isfinite(threshold):
            raise LocatorError("threshold must be a finite number")
        raw, version = self.split_image(image, screenshot_version)
        if not hasattr(raw, "convert"):
            raise LocatorError("OCR requires a PIL image")
        cropped, offset, size = self._crop(raw, region)
        recognized = backend.recognize(cropped)
        matches = find_text_matches(recognized, target, offset=offset, clip_size=size)
        return target, matches, recognized, size, version

    def _details(self, recognized: OcrText, target: str, threshold: float,
                 region: Any, scale: Any) -> dict[str, Any]:
        return {
            "backend": self.backend_name,
            "engine": recognized.engine,
            "language": recognized.language,
            "threshold": float(threshold),
            "confidence_kind": "text_match",
            "region": None if region is None else list(region) if isinstance(region, (tuple, list))
            else dict(region),
            "ocr_text": (recognized.text or "")[:300],
            "scale_ignored": scale is not None,
        }

    # ---- LocatorInterface ---------------------------------------------
    def locate(self, image: Any, template: Any, *, threshold: float = 0.85,
               region: tuple[float, float, float, float] | None = None,
               scale: tuple[float, float] | float | None = None,
               screenshot_version: int | None = None) -> LocatorResult:
        """Find the requested text; ``template`` is a string or ``{"text": ...}``."""
        target, matches, recognized, size, version = self._recognize(
            image, template, region, screenshot_version, threshold, scale)
        details = self._details(recognized, target, threshold, region, scale)
        if not matches:
            result = LocatorResult.failure(
                target, self.method, confidence=0.0, screenshot_version=version,
                error=f"text {target!r} was not found by OCR "
                      f"({recognized.engine})",
                details=details,
            )
            return ensure_valid_locator_result(result, image_size=size)

        best = matches[0]
        found = float(best["confidence"]) >= float(threshold)
        error = None if found else (
            f"best text-match confidence {best['confidence']:.2f} is below "
            f"threshold {float(threshold):.2f}"
        )
        details.update({
            "match_kind": best["kind"],
            "matched_text": best["text"],
            "ocr_confidence": best["ocr_confidence"],
            "match_count": len(matches),
        })
        result = LocatorResult(
            found=found,
            bbox=best["bbox"],
            confidence=float(best["confidence"]),
            method=self.method,
            screenshot_version=version,
            details=details,
            target=target,
            error=error,
        )
        return ensure_valid_locator_result(result, image_size=size)

    def locate_all(self, image: Any, template: Any, *, threshold: float = 0.85,
                   region: tuple[float, float, float, float] | None = None,
                   scale: tuple[float, float] | float | None = None,
                   max_results: int = 10,
                   screenshot_version: int | None = None) -> list[LocatorResult]:
        target, matches, recognized, size, version = self._recognize(
            image, template, region, screenshot_version, threshold, scale)
        results: list[LocatorResult] = []
        for match in matches:
            if float(match["confidence"]) < float(threshold):
                continue
            details = self._details(recognized, target, threshold, region, scale)
            details.update({
                "match_kind": match["kind"],
                "matched_text": match["text"],
                "ocr_confidence": match["ocr_confidence"],
            })
            result = LocatorResult(
                found=True,
                bbox=match["bbox"],
                confidence=float(match["confidence"]),
                method=self.method,
                screenshot_version=version,
                details=details,
                target=target,
                error=None,
            )
            results.append(ensure_valid_locator_result(result, image_size=size))
            if len(results) >= max(1, int(max_results)):
                break
        return results


__all__ = [
    "OcrWord",
    "OcrText",
    "WindowsPowerShellOcrBackend",
    "TesseractOcrBackend",
    "OCRLocator",
    "detect_backend",
    "backend_report",
    "find_text_matches",
    "_parse_tesseract_tsv",
]
