#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""locator.image_locator —— template-matching Locator (moved from vision_match).

The low-level matching algorithms (OpenCV fast path + pure NumPy FFT fallback)
are unchanged.  ``vision_match.py`` remains as a compatibility module that
re-exports every public name and keeps the ``pick``/``find`` CLI.

This module adapts the algorithm to :class:`interfaces.locator.LocatorInterface`
and returns structured :class:`locator.base.LocatorResult` objects with bbox,
center, confidence, method, screenshot_version, timestamp, success and error.
"""
from __future__ import annotations

import math
import os
import time
from pathlib import Path
from typing import Any, Iterable

from PIL import Image, ImageDraw, ImageStat

from vision_computer.core.errors import LocatorError, MatchError
from vision_computer.core.models import BBox
from vision_computer.locator.base import BaseLocator, LocatorResult, ensure_valid_locator_result, image_size

try:
    import numpy as np
except ImportError:  # pragma: no cover - optional
    np = None
try:
    import cv2
except ImportError:  # pragma: no cover - optional
    cv2 = None


# ---------------------------------------------------------------------------
# Backend selection
# ---------------------------------------------------------------------------

def backend_name() -> str:
    forced = os.environ.get("VISION_MATCH_BACKEND", "").lower()
    if forced == "numpy" and np is not None:
        return "numpy"
    if cv2 is not None:
        return "opencv"
    if np is not None:
        return "numpy"
    return "none"


# ---------------------------------------------------------------------------
# Core: normalized cross-correlation (TM_CCOEFF_NORMED equivalent), score -1..1
# ---------------------------------------------------------------------------

def _scores_cv2(hay: "np.ndarray", tpl: "np.ndarray") -> "np.ndarray":
    res = cv2.matchTemplate(hay, tpl, cv2.TM_CCOEFF_NORMED)
    return np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)


def _scores_numpy(hay: "np.ndarray", tpl: "np.ndarray") -> "np.ndarray":
    hay = hay.astype(np.float64)
    t = tpl.astype(np.float64)
    H, W = hay.shape
    h, w = t.shape
    t = t - t.mean()
    t_norm = float(np.sqrt((t * t).sum()))
    # Numerator: FFT cross-correlation (only positions where the template fits
    # entirely inside the image, so circular-convolution edges do not matter).
    f = np.fft.rfft2(hay) * np.conj(np.fft.rfft2(t, s=(H, W)))
    corr = np.fft.irfft2(f, s=(H, W))[: H - h + 1, : W - w + 1]

    def box_sum(a):
        c = np.pad(a, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        return c[h:, w:] - c[:-h, w:] - c[h:, :-w] + c[:-h, :-w]

    n = h * w
    s1 = box_sum(hay)
    s2 = box_sum(hay * hay)
    var = np.maximum(s2 - s1 * s1 / n, 0.0)
    denom = np.sqrt(var) * t_norm
    return np.clip(np.where(denom > 1e-3, corr / np.where(denom > 1e-3, denom, 1.0), 0.0), -1.0, 1.0)


def match_template(hay: "Image.Image", tpl: "Image.Image", scale=(1.0, 1.0), region=None):
    """Find ``tpl`` inside ``hay``.

    scale:  template scale (sx, sy); needed when the recording resolution differs.
    region: only search inside ``[x0, y0, x1, y1]`` (screenshot coordinates).
    Returns ``(score, cx, cy, w, h)``: best similarity, match centre (full-image
    coordinates), template width/height.
    """
    if backend_name() == "none":
        raise MatchError("需要 numpy 或 OpenCV 才能做图像匹配:pip install opencv-python")
    ox = oy = 0
    if region:
        x0, y0, x1, y1 = [int(round(v)) for v in region]
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(hay.width, x1), min(hay.height, y1)
        if x1 - x0 < 4 or y1 - y0 < 4:
            raise MatchError(f"搜索区域太小或在屏幕之外: {region}")
        hay = hay.crop((x0, y0, x1, y1))
        ox, oy = x0, y0
    sx, sy = scale if isinstance(scale, (tuple, list)) else (scale, scale)
    if abs(sx - 1) > 0.01 or abs(sy - 1) > 0.01:
        tpl = tpl.resize((max(2, round(tpl.width * sx)), max(2, round(tpl.height * sy))), Image.LANCZOS)
    h_arr = np.asarray(hay.convert("L"))
    t_arr = np.asarray(tpl.convert("L"))
    th, tw = t_arr.shape
    if th > h_arr.shape[0] or tw > h_arr.shape[1]:
        return -1.0, 0.0, 0.0, tw, th  # template larger than the search area
    if float(t_arr.std()) < 2.0:
        raise MatchError("模板几乎是纯色,没法匹配。请换一张有明显图案/文字/边缘的区域。")
    res = _scores_numpy(h_arr, t_arr) if backend_name() == "numpy" else _scores_cv2(h_arr, t_arr)
    y, x = np.unravel_index(int(np.argmax(res)), res.shape)
    return float(res[y, x]), ox + x + tw / 2.0, oy + y + th / 2.0, tw, th


#: Scales tried by multi-scale template matching.  A template recorded at one
#: DPI often appears at another on a resized screenshot/window.
DEFAULT_MULTI_SCALES: tuple[float, ...] = (0.5, 0.75, 1.0, 1.25, 1.5)


def _as_scale_pair(scale: Any) -> tuple[float, float]:
    if isinstance(scale, (int, float)):
        return float(scale), float(scale)
    if isinstance(scale, (tuple, list)) and len(scale) == 2:
        return float(scale[0]), float(scale[1])
    raise MatchError(f"invalid template scale: {scale!r}")


def match_template_multiscale(hay: "Image.Image", tpl: "Image.Image",
                              scales: Iterable[Any] = DEFAULT_MULTI_SCALES,
                              region=None) -> dict[str, Any]:
    """Try ``tpl`` at several scales and return the best match.

    Returns a dict with ``score``, ``cx``, ``cy``, ``w``, ``h``, ``scale`` and
    ``tried`` (a list of ``(scale_pair, score)``).  Anisotropic scales are
    supported by passing ``(sx, sy)`` pairs.  Invalid/non-positive scales are
    skipped.  A scale whose template is larger than the search area scores -1
    and remains a candidate only when every scale is unusable.
    """
    pairs: list[tuple[float, float]] = []
    for candidate in scales:
        try:
            pair = _as_scale_pair(candidate)
        except MatchError:
            continue
        if pair[0] <= 0 or pair[1] <= 0:
            continue
        if not all(math.isfinite(v) for v in pair):
            continue
        rounded = (round(pair[0], 6), round(pair[1], 6))
        if rounded not in pairs:
            pairs.append(rounded)
    if not pairs:
        raise MatchError("no valid template scale was provided")

    best: dict[str, Any] | None = None
    tried: list[tuple[tuple[float, float], float]] = []
    for pair in pairs:
        score, cx, cy, tw, th = match_template(hay, tpl, pair, region)
        tried.append((pair, score))
        candidate = {"score": float(score), "cx": float(cx), "cy": float(cy),
                     "w": int(tw), "h": int(th), "scale": pair}
        if best is None:
            best = candidate
            continue
        # Prefer a higher score.  On a tie, prefer the scale closest to 1.0 so
        # exact-size matches stay stable and centred.
        if score > best["score"] + 1e-9:
            best = candidate
        elif abs(score - best["score"]) <= 1e-9:
            current_delta = abs(pair[0] - 1.0) + abs(pair[1] - 1.0)
            best_delta = abs(best["scale"][0] - 1.0) + abs(best["scale"][1] - 1.0)
            if current_delta < best_delta:
                best = candidate
    assert best is not None
    best["tried"] = tried
    return best


# ---------------------------------------------------------------------------
# Template I/O (legacy functions, re-exported by vision_match)
# ---------------------------------------------------------------------------

def parse_screen_info(img: "Image.Image"):
    """Read the ``screen`` text metadata ("1280x800") recorded in a template PNG."""
    s = (img.info or {}).get("screen")
    try:
        w, h = str(s).lower().split("x")
        return [int(w), int(h)]
    except Exception:  # noqa: BLE001
        return None


def load_template(path: Path, default_rec=None):
    """Load a template image and its recorded screenshot size."""
    path = Path(path)
    if not path.exists():
        raise MatchError(f"找不到模板图: {path}")
    img = Image.open(path)
    img.load()
    return img, (parse_screen_info(img) or default_rec)


def wait_for_image(screen, tpl, *, timeout: float, threshold: float, scale=(1.0, 1.0), region=None,
                   present: bool = True, poll: float = 0.1):
    """Legacy polling helper: wait for a template to appear/disappear.

    ``screen`` only needs a ``grab_resized()`` method.  Returns
    ``(ok, (score, cx, cy))``.  Kept for ``macro_runner``/``local_engine``
    compatibility; new code should use :meth:`ImageLocator.wait_until`.
    """
    deadline = time.time() + timeout
    while True:
        img = screen.grab_resized()
        score, cx, cy, _, _ = match_template(img, tpl, scale, region)
        if (score >= threshold) == present:
            return True, (score, cx, cy)
        if time.time() >= deadline:
            return False, (score, cx, cy)
        time.sleep(poll)


# ---------------------------------------------------------------------------
# Locator adapter
# ---------------------------------------------------------------------------

class ImageLocator(BaseLocator):
    """Template-matching Locator implementation."""

    def __init__(self, template_dir: str | os.PathLike[str] = "templates", *,
                 storage: Any = None):
        super().__init__("image", "template_match")
        self.template_dir = Path(template_dir)
        self.storage = storage  # reserved for StorageInterface-backed templates

    # ---- template helpers ---------------------------------------------
    def template_path(self, name: str) -> Path:
        text = str(name)
        if text.lower().endswith(".png"):
            text = text[:-4]
        if not text or Path(text).name != text:
            raise MatchError(f"invalid template name: {name!r}")
        return self.template_dir / f"{text}.png"

    def load_template(self, path: Any, default_recorded_size: Any = None) -> tuple[Any, Any]:
        return load_template(Path(path), default_recorded_size)

    def list_templates(self) -> list[str]:
        if not self.template_dir.exists():
            return []
        return sorted(f.stem for f in self.template_dir.glob("*.png"))

    def save_template(self, name: str, image: "Image.Image", recorded_size: Any = None,
                      *, overwrite: bool = False) -> Path:
        """Persist a crop as a template PNG with ``screen`` metadata."""
        path = self.template_path(name)
        if path.exists() and not overwrite:
            raise MatchError(f"模板 {name!r} 已存在;换个名字,或加 overwrite=true。")
        from PIL.PngImagePlugin import PngInfo

        info = PngInfo()
        size = recorded_size or getattr(image, "size", None)
        if size:
            info.add_text("screen", f"{int(size[0])}x{int(size[1])}")
        self.template_dir.mkdir(parents=True, exist_ok=True)
        image.save(path, pnginfo=info)
        return path

    def _template_pair(self, template: Any) -> tuple[Any, Any]:
        if isinstance(template, tuple) and len(template) == 2:
            return template[0], template[1]
        if isinstance(template, (str, os.PathLike)):
            path = Path(template)
            # A bare template name ("ok" / "ok.png") resolves against template_dir;
            # an existing path is used as-is.
            if not path.exists():
                candidate = self.template_path(str(template))
                if candidate.exists():
                    path = candidate
            return load_template(path)
        return template, None

    def _resolve_scale(self, scale: Any, image: Any, recorded: Any) -> tuple[float, float]:
        explicit = self.normalize_scale(scale)
        if explicit is not None:
            return explicit
        derived = self._derived_scale(image, recorded)
        return (1.0, 1.0) if derived is None else derived

    @staticmethod
    def _derived_scale(image: Any, recorded: Any) -> tuple[float, float] | None:
        if recorded and len(recorded) >= 2:
            width = getattr(image, "width", 0)
            height = getattr(image, "height", 0)
            if width and height and recorded[0] and recorded[1]:
                return float(width) / float(recorded[0]), float(height) / float(recorded[1])
        return None

    def _scale_candidates(self, scale: Any, image: Any, recorded: Any,
                          multi_scale: bool | None,
                          scales: Iterable[Any] | None) -> list[tuple[float, float]]:
        """Build the ordered list of scale pairs to try."""
        explicit = self.normalize_scale(scale)
        if explicit is not None and (explicit[0] <= 0 or explicit[1] <= 0):
            raise MatchError(f"template scale must be > 0, got {explicit!r}")
        auto_multi = (explicit is None) if multi_scale is None else bool(multi_scale)

        candidates: list[tuple[float, float]] = []
        if explicit is not None:
            candidates.append(explicit)
        else:
            derived = self._derived_scale(image, recorded)
            if derived is not None:
                candidates.append(derived)
        if auto_multi:
            for candidate in (DEFAULT_MULTI_SCALES if scales is None else scales):
                pair = _as_scale_pair(candidate)
                if pair[0] > 0 and pair[1] > 0 and all(math.isfinite(v) for v in pair):
                    candidates.append((round(pair[0], 6), round(pair[1], 6)))
        if not candidates:
            candidates.append((1.0, 1.0))

        unique: list[tuple[float, float]] = []
        for pair in candidates:
            if pair not in unique:
                unique.append(pair)
        return unique

    @staticmethod
    def _template_label(template: Any, tpl: Any) -> str:
        if isinstance(template, tuple) and len(template) == 2:
            template = template[0]
        if isinstance(template, (str, os.PathLike)):
            return str(template)
        width = getattr(tpl, "width", 0)
        height = getattr(tpl, "height", 0)
        return f"template:{width}x{height}"

    @staticmethod
    def _require_pil_image(raw: Any) -> None:
        """Normalize invalid image input to a structured LocatorError.

        The interface accepts a PIL image or a ``Screenshot``; a path/string
        or arbitrary object must fail here, not deep inside the matcher with
        an ``AttributeError``.
        """
        if not all(hasattr(raw, attr) for attr in ("convert", "crop", "width", "height")):
            raise LocatorError(
                f"image must be a PIL Image or core.models.Screenshot, got "
                f"{type(raw).__name__}"
            )

    # ---- LocatorInterface ---------------------------------------------
    def locate(self, image: Any, template: Any, *, threshold: float = 0.85,
               region: tuple[float, float, float, float] | None = None,
               scale: tuple[float, float] | float | None = None,
               screenshot_version: int | None = None,
               multi_scale: bool | None = None,
               scales: Iterable[Any] | None = None) -> LocatorResult:
        """Locate ``template`` in ``image``.

        When ``scale`` is omitted, multi-scale matching tries 0.5x, 0.75x,
        1.0x, 1.25x and 1.5x (plus a scale derived from PNG ``screen``
        metadata, when present).  Passing an explicit ``scale`` keeps the
        historical single-scale behaviour; set ``multi_scale=True`` to also try
        the other scales.  The best match is always returned, even below
        ``threshold`` (``found=False`` + an explanatory ``error``).
        """
        threshold = float(threshold)
        if not math.isfinite(threshold):
            raise LocatorError("threshold must be a finite number")
        raw, version = self.split_image(image, screenshot_version)
        self._require_pil_image(raw)
        tpl, recorded = self._template_pair(template)
        candidates = self._scale_candidates(scale, raw, recorded, multi_scale, scales)

        if len(candidates) == 1:
            score, cx, cy, tw, th = match_template(raw, tpl, candidates[0], region)
            best = {"score": float(score), "cx": float(cx), "cy": float(cy),
                    "w": int(tw), "h": int(th), "scale": candidates[0],
                    "tried": [(candidates[0], float(score))]}
        else:
            best = match_template_multiscale(raw, tpl, candidates, region)

        score = float(best["score"])
        if not math.isfinite(score):
            raise MatchError(f"template matching produced a non-finite score: {score!r}")
        tw, th = int(best["w"]), int(best["h"])
        too_large = score <= -0.999999 and best["cx"] == 0.0 and best["cy"] == 0.0
        bbox = (BBox(0.0, 0.0, 0.0, 0.0) if too_large
                else BBox(best["cx"] - tw / 2.0, best["cy"] - th / 2.0, tw, th))
        found = score >= threshold
        if found:
            error = None
        elif too_large:
            error = "template is larger than the search region at every scale"
        else:
            error = f"best confidence {score:.4f} is below threshold {threshold:.4f}"

        details = {
            "backend": backend_name(),
            "threshold": threshold,
            "multi_scale": len(candidates) > 1,
            "scales_tried": [[pair[0], pair[1], round(score_i, 6)]
                             for pair, score_i in best["tried"]],
            "region": None if region is None else [float(v) for v in region],
        }
        result = LocatorResult(
            found=found,
            bbox=bbox,
            confidence=score,
            method=self.method,
            screenshot_version=version,
            template_size=(tw, th),
            scale=best["scale"],
            details=details,
            target=self._template_label(template, tpl),
            error=error,
        )
        return ensure_valid_locator_result(result, image_size=image_size(raw))

    def locate_all(self, image: Any, template: Any, *, threshold: float = 0.85,
                   region: tuple[float, float, float, float] | None = None,
                   scale: tuple[float, float] | float | None = None,
                   max_results: int = 10,
                   screenshot_version: int | None = None,
                   multi_scale: bool | None = None,
                   scales: Iterable[Any] | None = None) -> list[LocatorResult]:
        raw, version = self.split_image(image, screenshot_version)
        self._require_pil_image(raw)
        tpl, _recorded = self._template_pair(template)
        max_results = max(1, int(max_results))
        work = raw.convert("RGB").copy()
        mean = int(round(ImageStat.Stat(tpl.convert("L")).mean[0]))
        draw = ImageDraw.Draw(work)
        results: list[LocatorResult] = []
        for _ in range(max_results):
            result = self.locate(work, (tpl, _recorded), threshold=threshold, region=region,
                                 scale=scale, screenshot_version=version,
                                 multi_scale=multi_scale, scales=scales)
            if not result.found or result.bbox.width <= 0 or result.bbox.height <= 0:
                break
            results.append(result)
            x0, y0, x1, y1 = result.bbox.as_int_xyxy()
            draw.rectangle([max(0, x0 - 2), max(0, y0 - 2),
                            min(work.width, x1 + 2), min(work.height, y1 + 2)],
                           fill=(mean, mean, mean))
        return results

    def _prepare_template(self, template: Any) -> Any:
        tpl, recorded = self._template_pair(template)
        return tpl, recorded


__all__ = [
    "MatchError",
    "DEFAULT_MULTI_SCALES",
    "backend_name",
    "match_template",
    "match_template_multiscale",
    "parse_screen_info",
    "load_template",
    "wait_for_image",
    "ImageLocator",
    "LocatorResult",
    "_scores_cv2",
    "_scores_numpy",
    "Image",
    "np",
    "cv2",
]
