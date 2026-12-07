"""Screenshot capture via dxcam (DXGI + Windows Graphics Capture).

dxcam provides two backends:
- "dxgi": Desktop Duplication API (default, fast, most compatible)
- "winrt": Windows Graphics Capture (WGC, Win10 1803+, sees DWM surface,
  works where DXGI is blocked, renders cursor)

This module tries winrt first if dxgi fails, or vice versa, so VC works on
as many PCs as possible. dxcam is an optional dependency; if it is not
installed, this module raises ImportError and the caller falls back to
mss/PIL.

Install: pip install "dxcam[cv2,winrt]"
"""

from PIL import Image


def capture_with_dxcam(region=None, backend="dxgi"):
    """Capture screen via dxcam.

    Args:
        region: Optional (x0, y0, x1, y1). None = full screen.
        backend: "dxgi" or "winrt".

    Returns:
        PIL Image (RGB).

    Raises:
        ImportError: dxcam not installed.
        RuntimeError: Capture failed.
    """
    import dxcam
    import numpy as np

    camera = dxcam.create(backend=backend, output_idx=0)
    try:
        if region is not None:
            x0, y0, x1, y1 = [int(v) for v in region]
            frame = camera.grab(region=(x0, y0, x1, y1))
        else:
            frame = camera.grab()
        if frame is None:
            raise RuntimeError(f"dxcam {backend} returned no frame")
        # dxcam returns BGR by default in some configs; ensure RGB
        # frame shape is (h, w, 3) or (h, w, 4)
        if frame.shape[2] == 4:
            frame = frame[:, :, :3]
        # dxcam returns RGB already in recent versions; if BGR, swap
        # We detect by checking if the library documents BGR; dxcam docs
        # say output_color defaults to RGB. Keep as-is.
        img = Image.fromarray(frame.astype(np.uint8), mode="RGB")
        return img
    finally:
        try:
            camera.stop()
        except Exception:
            pass


def capture_with_dxcam_auto(region=None):
    """Try dxcam backends in order: dxgi, then winrt.

    Returns:
        (PIL Image, backend_name)

    Raises:
        ImportError: dxcam not installed.
        RuntimeError: All dxcam backends failed.
    """
    errors = []
    for backend in ("dxgi", "winrt"):
        try:
            img = capture_with_dxcam(region=region, backend=backend)
            return img, backend
        except Exception as exc:
            errors.append(f"{backend}: {type(exc).__name__}: {exc}")
    raise RuntimeError("dxcam all backends failed: " + " | ".join(errors))
