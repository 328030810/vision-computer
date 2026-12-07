#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""automation.conditions —— declarative conditions for macros and rules.

A condition answers a single question ("is this image present?", "is variable
``count`` greater than 3?") against a live screenshot/computer.  Conditions
are pure data (JSON friendly) except for :class:`CallableCondition`, which
lets embedding code inject a detector (used by tests and custom rules).

Only the standard library, :mod:`core`, :mod:`interfaces` and sibling
automation modules are imported.  No locator implementation, computer backend
or AI SDK is imported.
"""
from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from vision_computer.core.models import BBox, Screenshot
from vision_computer.interfaces.computer import ComputerInterface
from vision_computer.interfaces.locator import LocatorInterface

from vision_computer.automation.actions import lookup_variable, scale_region
from vision_computer.automation.errors import ConditionError

#: Locator results may be any LocateResult-like object; keep the dependency
#: structural so custom locators work without importing a concrete class.
_MISSING = object()


def _image_of(value: Any) -> Any:
    """Return the raw image from a Screenshot, or the value unchanged."""
    if isinstance(value, Screenshot):
        return value.image
    return value


def _size_of(value: Any) -> tuple[int, int] | None:
    if isinstance(value, Screenshot):
        if value.width > 0 and value.height > 0:
            return int(value.width), int(value.height)
    size = getattr(value, "size", None)
    if isinstance(size, (tuple, list)) and len(size) == 2:
        try:
            return int(size[0]), int(size[1])
        except (TypeError, ValueError):
            return None
    width = getattr(value, "width", None)
    height = getattr(value, "height", None)
    if isinstance(width, (int, float)) and isinstance(height, (int, float)):
        if width > 0 and height > 0:
            return int(width), int(height)
    return None


# ---------------------------------------------------------------------------
# Context / result
# ---------------------------------------------------------------------------

@dataclass
class ConditionContext:
    """Everything a condition may need while being evaluated."""

    computer: ComputerInterface | None = None
    locator: LocatorInterface | None = None
    variables: dict[str, Any] = field(default_factory=dict)
    base_dir: Path | None = None
    screenshot: Any = None
    dry_run: bool = False
    recorded_size: tuple[int, int] | None = None
    current_size: tuple[int, int] | None = None
    template_cache: dict[str, Any] = field(default_factory=dict)

    def capture(self) -> Any:
        """Return the current screenshot, capturing at most once."""
        if self.screenshot is not None:
            return self.screenshot
        if self.computer is None:
            raise ConditionError("no screenshot is available and no Computer is connected")
        self.screenshot = self.computer.get_screenshot()
        size = _size_of(self.screenshot)
        if size is not None:
            self.current_size = size
        return self.screenshot

    def resolve_template(self, image: Any) -> tuple[Any, tuple[int, int] | None]:
        """Load a template through the Locator port, cached by path.

        Locators that do not manage template files get the raw value back.
        """
        if not isinstance(image, (str, Path)):
            return image, None
        key = str(image)
        if key in self.template_cache:
            return self.template_cache[key]
        path = Path(image)
        if not path.is_absolute() and self.base_dir is not None:
            path = self.base_dir / path
        template: Any = path
        recorded: tuple[int, int] | None = None
        if self.locator is not None:
            loader = getattr(self.locator, "load_template", None)
            if callable(loader):
                try:
                    loaded = loader(path, self.recorded_size)
                except NotImplementedError:
                    template, recorded = path, None
                except Exception as exc:  # noqa: BLE001 - normalize loader errors
                    raise ConditionError(f"cannot load template {path}: {exc}") from exc
                else:
                    if isinstance(loaded, tuple) and len(loaded) == 2:
                        template, recorded = loaded[0], loaded[1]
                    else:
                        template = loaded
        if recorded is None and self.recorded_size:
            recorded = tuple(self.recorded_size)  # type: ignore[assignment]
        self.template_cache[key] = (template, recorded)
        return template, recorded


@dataclass
class ConditionResult:
    """Outcome of one condition evaluation."""

    matched: bool
    condition: str = "condition"
    details: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    skipped: bool = False
    bbox: BBox | None = None
    scale: tuple[float, float] = (1.0, 1.0)
    screenshot_version: int | None = None

    def __post_init__(self) -> None:
        self.matched = bool(self.matched)
        self.skipped = bool(self.skipped)
        self.details = dict(self.details or {})
        self.scale = (float(self.scale[0]), float(self.scale[1]))

    @property
    def effective(self) -> bool:
        """A skipped condition (dry-run) is neutral/true for control flow."""
        return True if self.skipped else self.matched

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "matched": self.matched,
            "condition": self.condition,
            "skipped": self.skipped,
            "details": dict(self.details),
            "error": self.error,
            "scale": [round(self.scale[0], 6), round(self.scale[1], 6)],
            "screenshot_version": self.screenshot_version,
        }
        if self.bbox is not None:
            out["bbox"] = self.bbox.to_dict()
            out["center"] = list(self.bbox.center)
        return out


# ---------------------------------------------------------------------------
# Conditions
# ---------------------------------------------------------------------------

class Condition(ABC):
    """Base class for every condition."""

    type = "condition"

    @abstractmethod
    def evaluate(self, context: ConditionContext) -> ConditionResult:
        """Evaluate the condition. May raise :class:`ConditionError`."""

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type}

    @property
    def label(self) -> str:
        return self.type

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.to_dict()!r}>"


@dataclass
class ConstantCondition(Condition):
    value: bool = True
    type = "constant"

    def evaluate(self, context: ConditionContext) -> ConditionResult:
        return ConditionResult(bool(self.value), self.type,
                               {"value": bool(self.value)})

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "value": bool(self.value)}


@dataclass
class ImageCondition(Condition):
    """Wait/locate a template and test presence (or absence)."""

    image: Any
    present: bool = True
    threshold: float = 0.85
    region: Any = None
    scale: Any = None
    type = "image"

    def __post_init__(self) -> None:
        if not isinstance(self.image, (str, Path)) and self.image is None:
            raise ConditionError("image condition requires an 'image' template")
        self.threshold = float(self.threshold)
        if not math.isfinite(self.threshold):
            raise ConditionError("image condition threshold must be finite")
        self.present = bool(self.present)

    @property
    def label(self) -> str:
        return f"image:{self.image}"

    def evaluate(self, context: ConditionContext) -> ConditionResult:
        if self.image is None:
            raise ConditionError("image condition requires an 'image' template")
        if context.locator is None:
            raise ConditionError("image condition requires a Locator")
        if context.dry_run and context.screenshot is None:
            return ConditionResult(True, self.type,
                                   {"image": str(self.image), "skipped": "dry-run"},
                                   skipped=True)
        screenshot = context.capture()
        raw = _image_of(screenshot)
        size = _size_of(screenshot) or context.current_size
        template, recorded = context.resolve_template(self.image)

        region = self.region
        if region is not None and size is not None:
            region = scale_region(region, context.recorded_size, size)
            if region is not None:
                region = tuple(float(v) for v in region)

        scale = self.scale
        if scale is None and recorded and size:
            if recorded[0] and recorded[1]:
                # Explicit scale keeps the legacy single-scale behaviour and
                # avoids a 5x multi-scale search when the sizes are known.
                scale = (size[0] / recorded[0], size[1] / recorded[1])

        try:
            result = context.locator.locate(
                raw, template, threshold=self.threshold, region=region,
                scale=scale,
                screenshot_version=getattr(screenshot, "version", None),
            )
        except Exception as exc:  # noqa: BLE001 - surface structured condition errors
            raise ConditionError(
                f"image condition failed for {self.image!r}: {exc}"
            ) from exc

        found = bool(getattr(result, "found", False))
        matched = found if self.present else not found
        bbox = getattr(result, "bbox", None)
        confidence = float(getattr(result, "confidence", -1.0))
        details: dict[str, Any] = {
            "image": str(self.image),
            "present": self.present,
            "found": found,
            "confidence": round(confidence, 6),
            "threshold": self.threshold,
            "method": getattr(result, "method", None),
        }
        if bbox is not None:
            details["bbox"] = bbox.to_dict() if hasattr(bbox, "to_dict") else list(bbox)
        if not found and getattr(result, "error", None):
            details["locator_error"] = str(getattr(result, "error"))
        result_scale = getattr(result, "scale", (1.0, 1.0))
        return ConditionResult(
            matched, self.type, details,
            bbox=bbox if isinstance(bbox, BBox) else None,
            scale=(float(result_scale[0]), float(result_scale[1])),
            screenshot_version=getattr(result, "screenshot_version", None),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.type,
            "image": str(self.image),
            "present": self.present,
            "threshold": self.threshold,
        }
        if self.region is not None:
            out["region"] = list(self.region) if isinstance(self.region, (list, tuple)) else self.region
        if self.scale is not None:
            out["scale"] = list(self.scale) if isinstance(self.scale, (list, tuple)) else self.scale
        return out


def _compare(current: Any, expected: Any) -> int:
    """Compare two values, numerically when both look numeric."""
    if isinstance(current, bool) or isinstance(expected, bool):
        a, b = int(bool(current)), int(bool(expected))
        return (a > b) - (a < b)
    for caster in (int, float):
        try:
            a, b = caster(current), caster(expected)
        except (TypeError, ValueError):
            continue
        return (a > b) - (a < b)
    a, b = str(current), str(expected)
    return (a > b) - (a < b)


@dataclass
class VariableCondition(Condition):
    """Compare a runtime variable (``==``, ``truthy``, ``contains``, ...)."""

    name: str
    operator: str = "truthy"
    value: Any = None
    type = "variable"

    _ALIASES = {
        "=": "==", "eq": "==", "ne": "!=", "gt": ">", "gte": ">=",
        "lt": "<", "lte": "<=", "not": "falsy", "exists": "exists",
        "present": "exists", "absent": "not_exists", "in": "in",
        "not_in": "not_in", "contains": "contains", "matches": "matches",
    }

    def __post_init__(self) -> None:
        self.name = str(self.name or "").strip()
        if not self.name:
            raise ConditionError("variable condition requires a name")
        self.operator = self._ALIASES.get(str(self.operator).lower(),
                                          str(self.operator).lower())

    @property
    def label(self) -> str:
        return f"variable:{self.name} {self.operator}"

    def evaluate(self, context: ConditionContext) -> ConditionResult:
        found, current = lookup_variable(self.name, context.variables)
        op = self.operator
        details: dict[str, Any] = {
            "name": self.name, "operator": op, "exists": found,
        }
        if found:
            details["value"] = current

        if op == "exists":
            matched = found
        elif op == "not_exists":
            matched = not found
        elif op in ("truthy", "true"):
            matched = found and bool(current)
        elif op in ("falsy", "false"):
            matched = not found or not bool(current)
        elif not found:
            matched = False
            details["reason"] = "variable is not defined"
        elif op == "==":
            matched = _compare(current, self.value) == 0
        elif op == "!=":
            matched = _compare(current, self.value) != 0
        elif op == ">":
            matched = _compare(current, self.value) > 0
        elif op == ">=":
            matched = _compare(current, self.value) >= 0
        elif op == "<":
            matched = _compare(current, self.value) < 0
        elif op == "<=":
            matched = _compare(current, self.value) <= 0
        elif op == "contains":
            try:
                matched = self.value in current
            except TypeError:
                matched = str(self.value) in str(current)
        elif op == "not_contains":
            try:
                matched = self.value not in current
            except TypeError:
                matched = str(self.value) not in str(current)
        elif op == "in":
            try:
                matched = current in self.value
            except TypeError as exc:
                raise ConditionError(
                    f"variable {self.name!r} with op 'in' requires a container value"
                ) from exc
        elif op == "not_in":
            try:
                matched = current not in self.value
            except TypeError as exc:
                raise ConditionError(
                    f"variable {self.name!r} with op 'not_in' requires a container value"
                ) from exc
        elif op == "matches":
            import re
            try:
                matched = re.search(str(self.value), str(current)) is not None
            except re.error as exc:
                raise ConditionError(f"invalid regex in variable condition: {exc}") from exc
        else:
            raise ConditionError(f"unknown variable operator: {op!r}")
        return ConditionResult(matched, self.type, details)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "name": self.name,
                "op": self.operator, "value": self.value}


@dataclass
class AllCondition(Condition):
    conditions: list[Condition] = field(default_factory=list)
    type = "all"

    def __post_init__(self) -> None:
        self.conditions = list(self.conditions or [])

    def evaluate(self, context: ConditionContext) -> ConditionResult:
        results = [c.evaluate(context) for c in self.conditions]
        matched = all(r.effective for r in results)
        return ConditionResult(matched, self.type,
                               {"children": [r.to_dict() for r in results]})

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "conditions": [c.to_dict() for c in self.conditions]}


@dataclass
class AnyCondition(Condition):
    conditions: list[Condition] = field(default_factory=list)
    type = "any"

    def __post_init__(self) -> None:
        self.conditions = list(self.conditions or [])

    def evaluate(self, context: ConditionContext) -> ConditionResult:
        results = [c.evaluate(context) for c in self.conditions]
        matched = any(r.effective for r in results)
        return ConditionResult(matched, self.type,
                               {"children": [r.to_dict() for r in results]})

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "conditions": [c.to_dict() for c in self.conditions]}


@dataclass
class NotCondition(Condition):
    condition: Condition | None = None
    type = "not"

    def evaluate(self, context: ConditionContext) -> ConditionResult:
        if self.condition is None:
            raise ConditionError("not condition requires a nested condition")
        result = self.condition.evaluate(context)
        return ConditionResult(not result.effective, self.type,
                               {"child": result.to_dict()})

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type,
                "condition": self.condition.to_dict() if self.condition else None}


class CallableCondition(Condition):
    """Adapter for embedding a Python detector (not serializable)."""

    type = "callable"

    def __init__(self, fn: Callable[[ConditionContext], Any], *, name: str = "callable"):
        if not callable(fn):
            raise ConditionError("CallableCondition requires a callable")
        self.fn = fn
        self.name = str(name)

    @property
    def label(self) -> str:
        return f"callable:{self.name}"

    def evaluate(self, context: ConditionContext) -> ConditionResult:
        value = self.fn(context)
        if isinstance(value, ConditionResult):
            return value
        if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], bool):
            return ConditionResult(value[0], self.type, dict(value[1] or {}))
        return ConditionResult(bool(value), self.type, {"value": bool(value)})

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "name": self.name}


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def build_condition(spec: Any, *, name: str | None = None) -> Condition:
    """Build a :class:`Condition` from JSON-friendly data.

    Accepted forms::

        True / False                      constant
        "variable_name"                   truthiness of that variable
        {"image": "ok.png", ...}          image condition (type inferred)
        {"type": "image", "image": ...}
        {"type": "variable", "name": "count", "op": ">=", "value": 3}
        {"type": "all", "conditions": [...]} / any / not
        callable                          CallableCondition
    """
    if isinstance(spec, Condition):
        return spec
    if spec is None:
        raise ConditionError("condition must not be None")
    if isinstance(spec, bool):
        return ConstantCondition(spec)
    if callable(spec):
        return CallableCondition(spec, name=name or "callable")
    if isinstance(spec, str):
        return VariableCondition(spec, "truthy")
    if not isinstance(spec, Mapping):
        raise ConditionError(f"unsupported condition type: {type(spec).__name__}")

    data = dict(spec)
    kind = str(data.get("type") or "").strip().lower()
    if not kind:
        if "conditions" in data:
            kind = "all"
        elif "condition" in data or "not" in data:
            kind = "not" if "not" in data else "all"
        elif "image" in data or "template" in data:
            kind = "image"
        elif "name" in data:
            kind = "variable"
        else:
            raise ConditionError(f"cannot infer condition type from keys: {sorted(data)}")

    if kind in ("all", "and"):
        raw = data.get("conditions") or data.get("all") or []
        if not isinstance(raw, (list, tuple)):
            raise ConditionError("'all' condition requires a list")
        return AllCondition([build_condition(item) for item in raw])
    if kind in ("any", "or"):
        raw = data.get("conditions") or data.get("any") or []
        if not isinstance(raw, (list, tuple)):
            raise ConditionError("'any' condition requires a list")
        return AnyCondition([build_condition(item) for item in raw])
    if kind == "not":
        nested = data.get("condition", data.get("not"))
        return NotCondition(build_condition(nested))
    if kind == "image":
        image = data.get("image", data.get("template"))
        if image is None:
            raise ConditionError("image condition requires 'image'")
        present = data.get("present", data.get("exists", True))
        scale = data.get("scale")
        return ImageCondition(
            image=image,
            present=bool(present),
            threshold=float(data.get("threshold", 0.85)),
            region=data.get("region"),
            scale=tuple(scale) if isinstance(scale, (list, tuple)) else scale,
        )
    if kind in ("variable", "var"):
        if not data.get("name"):
            raise ConditionError("variable condition requires 'name'")
        return VariableCondition(
            name=str(data["name"]),
            operator=str(data.get("op", data.get("operator", "truthy"))),
            value=data.get("value"),
        )
    if kind == "callable":
        fn = data.get("fn")
        if not callable(fn):
            raise ConditionError("callable condition requires a callable 'fn'")
        return CallableCondition(fn, name=str(data.get("name", "callable")))
    if kind in ("constant", "bool"):
        return ConstantCondition(bool(data.get("value", True)))
    raise ConditionError(f"unknown condition type: {kind!r}")


def condition_label(condition: Condition) -> str:
    return condition.label


__all__ = [
    "ConditionContext",
    "ConditionResult",
    "Condition",
    "ConstantCondition",
    "ImageCondition",
    "VariableCondition",
    "AllCondition",
    "AnyCondition",
    "NotCondition",
    "CallableCondition",
    "build_condition",
    "condition_label",
]
