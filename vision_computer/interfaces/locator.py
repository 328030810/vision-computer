#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""interfaces.locator —— the Locator port.

A Locator answers *where* something is on a screenshot.  It is completely
independent from the Computer port that answers *how to act*.  The default
implementation is template matching, but OCR/accessibility/ML locators can
implement the same contract.

All results are structured (:class:`LocateResult`) and carry ``bbox``,
``confidence``, ``method`` and ``screenshot_version`` so callers can tell how
a match was produced and whether it refers to the screenshot they think it
does.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable

from vision_computer.core.errors import LocatorError
from vision_computer.core.models import LocateResult, VerifyResult, WaitResult

#: A capture callable returns an image or a :class:`core.models.Screenshot`.
CaptureCallable = Callable[[], Any]


class LocatorInterface(ABC):
    """Abstract base class for every Locator implementation."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable locator name, e.g. ``"image"``."""

    @property
    @abstractmethod
    def method(self) -> str:
        """Algorithm identifier reported in :attr:`LocateResult.method`."""

    # ---- one-shot location --------------------------------------------
    @abstractmethod
    def locate(self, image: Any, template: Any, *, threshold: float = 0.85,
               region: tuple[float, float, float, float] | None = None,
               scale: tuple[float, float] | float | None = None,
               screenshot_version: int | None = None) -> LocateResult:
        """Find the best match of ``template`` in ``image``.

        Parameters
        ----------
        image:
            A screenshot image, or a :class:`core.models.Screenshot`.  When a
            Screenshot is passed, its ``version`` is used unless
            ``screenshot_version`` is given.
        template:
            Implementation-specific template: a path, an image, or a
            ``(image, recorded_size)`` pair.
        threshold:
            Minimum confidence for ``found`` to be true.  The best match is
            returned even when it is below the threshold (``found=False``).
        region:
            Optional ``(x0, y0, x1, y1)`` search region in image coordinates.
        scale:
            Template scale ``(sx, sy)``; ``None`` lets the implementation derive
            it (for example from PNG ``screen`` metadata).
        screenshot_version:
            Version of the screenshot being searched; echoed in the result.

        Returns
        -------
        LocateResult
            Never ``None``.  ``found`` is false when nothing crossed the
            threshold; ``confidence`` still reports the best score.

        Raises
        ------
        LocatorError
            If the image/template is invalid, the backend is unavailable, or
            the region is unusable.  The image locator preserves the legacy
            :class:`MatchError` (a LocatorError subclass) for compatibility.
        """

    @abstractmethod
    def locate_all(self, image: Any, template: Any, *, threshold: float = 0.85,
                   region: tuple[float, float, float, float] | None = None,
                   scale: tuple[float, float] | float | None = None,
                   max_results: int = 10,
                   screenshot_version: int | None = None) -> list[LocateResult]:
        """Find up to ``max_results`` matches, best first.

        Returns an empty list when nothing crosses ``threshold``.  Implementations
        should suppress overlapping duplicates (non-maximum suppression).
        """

    # ---- waiting -------------------------------------------------------
    @abstractmethod
    def wait_until(self, capture: CaptureCallable, template: Any, *, timeout: float = 10.0,
                   threshold: float = 0.85,
                   region: tuple[float, float, float, float] | None = None,
                   scale: tuple[float, float] | float | None = None,
                   present: bool = True, poll: float = 0.1,
                   screenshot_version: int | None = None,
                   should_stop: Callable[[], bool] | None = None) -> WaitResult:
        """Poll ``capture()`` until the template appears/disappears.

        Parameters
        ----------
        capture:
            Callable returning an image or a Screenshot.  The callable is
            invoked once per attempt (at least once, even with ``timeout=0``).
        present:
            ``True`` waits for the template to appear, ``False`` waits for it to
            disappear.
        poll:
            Seconds between attempts.
        should_stop:
            Optional cancellation predicate.  When it returns true the loop
            ends with ``matched=False`` and ``stopped=True``.

        Returns
        -------
        WaitResult
            ``matched`` says whether the desired state was reached; ``result``
            is always the most recent :class:`LocateResult`.
        """

    # ---- verification --------------------------------------------------
    @abstractmethod
    def verify(self, image: Any, template: Any, *, threshold: float = 0.85,
               region: tuple[float, float, float, float] | None = None,
               scale: tuple[float, float] | float | None = None,
               screenshot_version: int | None = None,
               expected_present: bool = True) -> VerifyResult:
        """Assert that a template is present (or absent) in ``image``.

        Returns a structured :class:`VerifyResult`; it does not raise on a
        simple boolean mismatch, only on invalid input/backend errors.
        """

    # ---- optional template / capability helpers -----------------------
    @property
    def lifecycle(self):
        """Optional lifecycle object for stateful locators.

        Stateless implementations return ``None``; ``locator.base.BaseLocator``
        provides a ready :class:`core.lifecycle.Lifecycle` that can be
        deactivated when a backend becomes unavailable.
        """
        return None

    def load_template(self, path: Any, default_recorded_size: Any = None) -> tuple[Any, Any]:
        """Load a template and its recorded screenshot size.

        Optional convenience used by template-based tools and the rule engine.
        Implementations that do not manage template files raise
        :class:`NotImplementedError`.
        """
        raise NotImplementedError(f"{type(self).__name__} does not load template files")

    def get_capabilities(self) -> list:
        """Return locator capabilities (defaults to template location)."""
        from vision_computer.core.models import Capability, CapabilityName
        return [Capability(CapabilityName.TEMPLATE_LOCATION, True, {"method": self.method})]

    def __repr__(self) -> str:
        return f"<{type(self).__name__} name={self.name!r} method={self.method!r}>"


__all__ = ["CaptureCallable", "LocatorInterface", "LocatorError"]
