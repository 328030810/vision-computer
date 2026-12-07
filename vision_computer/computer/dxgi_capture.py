"""DXGI Desktop Duplication screenshot capture for Windows.

Uses Windows DXGI Desktop Duplication API via ctypes (no new dependencies).
This works on PCs where BitBlt is blocked (e.g. GetLastError=5 Access Denied),
which breaks both mss and PIL ImageGrab (both use BitBlt internally).

Proven on this PC: DesktopDriver Lite (C#) uses DXGI + BitBlt fallback and
screenshots successfully, while mss/PIL BitBlt fails with error 5.

Usage:
    from vision_computer.computer.dxgi_capture import capture_with_dxgi
    image = capture_with_dxgi()  # PIL Image, full primary monitor
    image = capture_with_dxgi(region=(x0, y0, x1, y1))  # cropped region
"""

import ctypes
from ctypes import wintypes

from PIL import Image

# D3D11 constants
D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20
D3D_DRIVER_TYPE_HARDWARE = 1
D3D_FEATURE_LEVEL_11_0 = 0xB000
D3D11_USAGE_STAGING = 3
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_BIND_FLAG = 0
D3D11_MAP_READ = 1
DXGI_ERROR_WAIT_TIMEOUT = 0x887A0027
DXGI_FORMAT_B8G8R8A8_UNORM = 87

# GUIDs as tuples
_IID_IDXGIDevice = (0x54EC77FA, 0x1377, 0x44E6, (0x8C, 0x32, 0x88, 0xFD, 0x5F, 0x44, 0xC8, 0x4C))
_IID_IDXGIOutput1 = (0x00CDDEA8, 0x939B, 0x4B83, (0xA3, 0x40, 0xA6, 0x85, 0x22, 0x66, 0x66, 0xCC))


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", wintypes.BYTE * 8),
    ]

    @classmethod
    def from_tuple(cls, t):
        data1, data2, data3, data4 = t
        guid = cls()
        guid.Data1 = data1
        guid.Data2 = data2
        guid.Data3 = data3
        guid.Data4 = (wintypes.BYTE * 8)(*data4)
        return guid


class _D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", wintypes.UINT),
        ("Height", wintypes.UINT),
        ("MipLevels", wintypes.UINT),
        ("ArraySize", wintypes.UINT),
        ("Format", ctypes.c_int),
        ("SampleDesc_Count", wintypes.UINT),
        ("SampleDesc_Quality", wintypes.UINT),
        ("Usage", ctypes.c_int),
        ("BindFlags", wintypes.UINT),
        ("CPUAccessFlags", wintypes.UINT),
        ("MiscFlags", wintypes.UINT),
    ]


class _D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [
        ("pData", ctypes.c_void_p),
        ("RowPitch", wintypes.UINT),
        ("DepthPitch", wintypes.UINT),
    ]


class _DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
    _fields_ = [
        ("LastPresentTime", ctypes.c_int64),
        ("LastMouseUpdateTime", ctypes.c_int64),
        ("AccumulatedFrames", wintypes.UINT),
        ("RectsCoalesced", wintypes.BOOL),
        ("ProtectedContentMaskedOut", wintypes.BOOL),
        ("PointerPosition", ctypes.c_ubyte * 32),
        ("TotalMetadataBufferSize", wintypes.UINT),
        ("PointerShapeBufferSize", wintypes.UINT),
    ]


def _check(hr, msg):
    if hr != 0:
        raise OSError(f"{msg} failed, HRESULT=0x{hr & 0xFFFFFFFF:08X}")


def _vtable(obj, index):
    """Get COM vtable method address."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return vtbl[index]


def _call(obj, index, restype, argtypes, *args):
    func = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(_vtable(obj, index))
    return func(obj, *args)


def _release(obj):
    if obj and obj.value:
        func = ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(_vtable(obj, 2))
        func(obj)


def _query_interface(obj, iid_tuple):
    out = ctypes.c_void_p()
    guid = _GUID.from_tuple(iid_tuple)
    func = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(_vtable(obj, 0))
    hr = func(obj, ctypes.byref(guid), ctypes.byref(out))
    _check(hr, "QueryInterface")
    return out


def capture_with_dxgi(region=None):
    """Capture screen via DXGI Desktop Duplication.

    Args:
        region: Optional (x0, y0, x1, y1) in screen coordinates. None = full screen.

    Returns:
        PIL Image (RGB).
    """
    d3d11 = ctypes.windll.d3d11

    device = ctypes.c_void_p()
    context = ctypes.c_void_p()
    feature_level = ctypes.c_int()

    feature_levels = (ctypes.c_int * 1)(D3D_FEATURE_LEVEL_11_0)
    hr = d3d11.D3D11CreateDevice(
        None, D3D_DRIVER_TYPE_HARDWARE, None, D3D11_CREATE_DEVICE_BGRA_SUPPORT,
        feature_levels, 1, 7,
        ctypes.byref(device), ctypes.byref(feature_level), ctypes.byref(context),
    )
    _check(hr, "D3D11CreateDevice")

    try:
        dxgi_device = _query_interface(device, _IID_IDXGIDevice)
        try:
            # IDXGIDevice::GetAdapter (vtable 7)
            adapter = ctypes.c_void_p()
            hr = _call(dxgi_device, 7, ctypes.c_int, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(adapter))
            _check(hr, "IDXGIDevice::GetAdapter")
            try:
                # IDXGIAdapter::EnumOutputs (vtable 7)
                output = ctypes.c_void_p()
                hr = _call(adapter, 7, ctypes.c_int, [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], 0, ctypes.byref(output))
                _check(hr, "IDXGIAdapter::EnumOutputs")
                try:
                    output1 = _query_interface(output, _IID_IDXGIOutput1)
                    try:
                        # IDXGIOutput1::DuplicateOutput (vtable 7)
                        duplication = ctypes.c_void_p()
                        hr = _call(output1, 7, ctypes.c_int, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], device, ctypes.byref(duplication))
                        _check(hr, "IDXGIOutput1::DuplicateOutput")
                        try:
                            return _acquire_frame(device, context, duplication, region)
                        finally:
                            _release(duplication)
                    finally:
                        _release(output1)
                finally:
                    _release(output)
            finally:
                _release(adapter)
        finally:
            _release(dxgi_device)
    finally:
        _release(context)
        _release(device)


def _acquire_frame(device, context, duplication, region):
    """Acquire one frame and convert to PIL Image."""
    frame_info = _DXGI_OUTDUPL_FRAME_INFO()
    resource = ctypes.c_void_p()

    # IDXGIOutputDuplication::AcquireNextFrame (vtable 8)
    hr = _call(duplication, 8, ctypes.c_int,
               [ctypes.c_uint, ctypes.POINTER(_DXGI_OUTDUPL_FRAME_INFO), ctypes.POINTER(ctypes.c_void_p)],
               1000, ctypes.byref(frame_info), ctypes.byref(resource))
    if hr == DXGI_ERROR_WAIT_TIMEOUT:
        raise OSError("DXGI AcquireNextFrame timed out (no new frame)")
    _check(hr, "IDXGIOutputDuplication::AcquireNextFrame")

    try:
        # Get texture description (ID3D11Texture2D::GetDesc, vtable 10)
        desc = _D3D11_TEXTURE2D_DESC()
        func = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(_D3D11_TEXTURE2D_DESC))(_vtable(resource, 10))
        func(resource, ctypes.byref(desc))
        width, height = desc.Width, desc.Height

        # Create staging texture (CPU-readable)
        staging_desc = _D3D11_TEXTURE2D_DESC()
        staging_desc.Width = width
        staging_desc.Height = height
        staging_desc.MipLevels = 1
        staging_desc.ArraySize = 1
        staging_desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM
        staging_desc.SampleDesc_Count = 1
        staging_desc.SampleDesc_Quality = 0
        staging_desc.Usage = D3D11_USAGE_STAGING
        staging_desc.BindFlags = 0
        staging_desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ
        staging_desc.MiscFlags = 0

        staging = ctypes.c_void_p()
        # ID3D11Device::CreateTexture2D (vtable 5)
        hr = _call(device, 5, ctypes.c_int,
                   [ctypes.POINTER(_D3D11_TEXTURE2D_DESC), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                   ctypes.byref(staging_desc), None, ctypes.byref(staging))
        _check(hr, "ID3D11Device::CreateTexture2D (staging)")
        try:
            # ID3D11DeviceContext::CopyResource (vtable 47)
            _call(context, 47, None, [ctypes.c_void_p, ctypes.c_void_p], staging, resource)

            # ID3D11DeviceContext::Map (vtable 13)
            mapped = _D3D11_MAPPED_SUBRESOURCE()
            hr = _call(context, 13, ctypes.c_int,
                       [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(_D3D11_MAPPED_SUBRESOURCE)],
                       staging, 0, D3D11_MAP_READ, 0, ctypes.byref(mapped))
            _check(hr, "ID3D11DeviceContext::Map")
            try:
                # Copy pixels out (BGRA -> RGB)
                import numpy as np
                pitch = mapped.RowPitch
                buf = (ctypes.c_ubyte * (pitch * height)).from_address(mapped.pData)
                arr = np.frombuffer(buf, dtype=np.uint8).reshape((height, pitch))
                # Take only width*4 bytes per row, drop alpha, BGR->RGB
                bgra = arr[:, :width * 4].reshape((height, width, 4))
                rgb = bgra[:, :, [2, 1, 0]]
                img = Image.fromarray(rgb, mode="RGB")
                if region is not None:
                    x0, y0, x1, y1 = [int(v) for v in region]
                    img = img.crop((x0, y0, x1, y1))
                return img
            finally:
                # ID3D11DeviceContext::Unmap (vtable 14)
                _call(context, 14, None, [ctypes.c_void_p, ctypes.c_uint], staging, 0)
        finally:
            _release(staging)
    finally:
        # IDXGIOutputDuplication::ReleaseFrame (vtable 9)
        _call(duplication, 9, ctypes.c_int, [], )
        _release(resource)
