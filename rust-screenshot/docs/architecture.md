# Architecture — Phase 1 (`screenshot-core`)

Status: **Phase 1 complete.** This document describes the platform-independent
core of the screenshot engine. Windows capture backends (WGC, DXGI, GDI) are
**not** implemented yet; they are Phase 2 work. Nothing in
`crates/screenshot-core` depends on Windows or on any third-party crate.

Related documents:

- `spec.md` — full project specification.
- `PHASE_0_REPORT.md` — backend and environment validation.
- `PHASE_1_REPORT.md` — Phase 1 verification record.

---

## 1. Workspace layout

```text
rust-screenshot/
  Cargo.toml                  virtual workspace
  crates/
    screenshot-core/          platform-independent data model + backend contract
    screenshot-windows/       Phase 2: WGC, DXGI, GDI backends
    screenshot-feedback/      Phase 5: action-completion feedback and mailbox
    screenshot-cli/           Phase 6: diagnostic CLI
    screenshot-benchmark/     Phase 4: performance harness
  docs/
    architecture.md           this document
```

All five crates are workspace members and build today. Only
`screenshot-core` contains an implementation. The other four are deliberately
compile-only scaffolds with crate-level documentation and no capture API: Phase
1 must not contain placeholder or mock capture logic.

The Phase 0 probe under `probe/` is excluded from the workspace. It stays an
independent diagnostic package so it can still be built and run exactly as
recorded in `PHASE_0_REPORT.md`.

### Dependency rule

```text
screenshot-cli / screenshot-benchmark
              |
              v
screenshot-windows   screenshot-feedback
              \         /
               v       v
             screenshot-core
```

Arrows point from consumer to dependency. `screenshot-core` has an empty
`[dependencies]` section: no `windows`, no `winapi`, no image, math, or
serialization crate. Platform crates depend on core in later phases, never the
other way around.

---

## 2. Module map

| Module | Public types | Responsibility |
|---|---|---|
| `frame` | `Frame`, `FrameBuffer`, `FrameParams`, `CaptureSource` | Owned pixel buffer, validated layout, frame metadata, provenance |
| `geometry` | `Rect`, `CoordinateSpace` | Physical-pixel rectangles with an explicit coordinate space |
| `monitor` | `MonitorId`, `MonitorInfo` | Monitor identity, physical bounds, DPI metadata |
| `window` | `WindowId`, `WindowHandle`, `WindowInfo`, `WindowCaptureMode`, `WindowCaptureOptions` | Window identity, enumeration metadata, capture options |
| `pixel_format` | `PixelFormat` | Supported pixel layouts and their byte/channel properties |
| `error` | `Error` | Unified, backend-agnostic failure type |
| `backend` | `CaptureBackend`, `BackendCapabilities` | Backend lifecycle and capture interface, capability declaration |

Everything public is re-exported from the crate root, so callers can use
`screenshot_core::Frame` rather than deep module paths.

---

## 3. Frame and FrameBuffer

### 3.1 Ownership and copying

`FrameBuffer` owns a `Vec<u8>` and exposes it only through immutable views
(`as_slice`, `AsRef<[u8]>`). It intentionally does **not** implement `Clone`:

- Moving a `FrameBuffer` into a `Frame` does not copy pixel data.
- `Frame::into_data` / `FrameBuffer::into_vec` return the allocation without
  copying.
- Duplicating a frame is an explicit choice: `FrameBuffer::copy_from_slice`
  copies, and later phases may share `Arc<Frame>` for cheap multi-consumer
  access.
- Borrowed row slices returned by `Frame::row` are tied to the frame's
  lifetime; they cannot outlive it.

This satisfies the requirement to make ownership and buffer lifetime explicit
and to avoid accidental multi-megabyte clones. A typical 4K BGRA8 frame is
about 33 MB; cloning it silently would be a serious performance bug.

`Frame` and `FrameBuffer` are automatically `Send + Sync` because they contain
only owned bytes and plain data. They implement `Debug` without dumping pixel
content—only metadata and buffer length are printed.

### 3.2 Frame metadata

| Field | Type | Meaning |
|---|---|---|
| `frame_id` | `u64` | Backend-assigned monotonically increasing id; never reused |
| `width`, `height` | `u32` | Image dimensions in physical pixels |
| `stride` | `u32` | Bytes per row, including row padding |
| `pixel_format` | `PixelFormat` | Pixel layout |
| `timestamp_ns` | `u64` | Monotonic-clock timestamp in nanoseconds |
| `monitor_id` | `MonitorId` | Monitor associated with the frame |
| `origin_x`, `origin_y` | `i32` | Top-left of the frame in virtual-desktop physical pixels; may be negative |
| `capture_source` | `CaptureSource` | What was actually captured (provenance, not a promise) |
| `data` | `FrameBuffer` | Owned pixel bytes |

`FrameParams` carries everything except the buffer. `Frame::new(params, data)`
validates the pair before constructing a frame:

1. `width > 0` and `height > 0`.
2. `stride >= width * PixelFormat::bytes_per_pixel()`.
3. `stride * height` fits in `usize`.
4. `data.len() >= stride * height`.

Arithmetic uses checked `u32` multiplication and `u64`/`usize` conversion; no
layout can panic by overflow. Extra trailing bytes beyond `stride * height`
are accepted and preserved. All error cases return `Error::InvalidArgument`
with a descriptive message.

### 3.3 Row access

`Frame::row(y)` returns exactly `width * bytes_per_pixel` bytes for row `y`,
excluding padding, or `None` when `y >= height`. `Frame::stride()` returns the
padded row pitch. `Frame::bytes()` returns the whole buffer, including padding
and trailing bytes.

---

## 4. Coordinate conventions

### 4.1 Units and axes

**All capture geometry uses physical pixels.** Logical pixels, DIPs, and
DPI-scaled coordinates are never accepted by `Rect`, `FrameParams`, or the
backend contract.

- Origin: **top-left**.
- `+x` points **right**.
- `+y` points **down**.
- A rectangle's `(x, y)` is its top-left pixel; `width`/`height` extend right
  and down.
- `right()` and `bottom()` are exclusive edges.
- `Rect::contains` is inclusive on the left/top edge and exclusive on the
  right/bottom edge.

### 4.2 Explicit coordinate spaces

`Rect` carries a `CoordinateSpace`; a rectangle cannot be passed to a backend
without saying what its numbers mean. `Rect::intersection` returns `None` for
rectangles in different spaces, preventing silent mixing.

| Space | Origin | Coordinates | Typical use |
|---|---|---|---|
| `CoordinateSpace::VirtualDesktop` | Top-left of the whole virtual desktop | Global physical pixels; can be negative | Desktop regions, monitor bounds, window bounds |
| `CoordinateSpace::Monitor(MonitorId)` | Top-left of that monitor | Monitor-local physical pixels | Monitor-relative region capture |
| `CoordinateSpace::WindowClient(WindowId)` | Top-left of that window's client area | Client-local physical pixels, excluding title bar and borders | Region capture inside a window |

The virtual desktop's top-left is not necessarily the primary monitor's
top-left: a secondary monitor placed above or to the left creates negative
virtual-desktop coordinates. `MonitorInfo::origin_x` / `origin_y` report the
monitor origin in this global space.

Concrete relationships:

```text
virtual desktop point = monitor origin + monitor-local point
virtual desktop point = client origin  + client-local point
```

`WindowInfo::bounds` and `WindowInfo::client_bounds` are **global**
virtual-desktop rectangles. In contrast, a `Rect` with
`CoordinateSpace::WindowClient` is **local** to the client area. To convert a
client-local point `(cx, cy)` to the virtual desktop:

```text
global_x = window.client_bounds.x + cx
global_y = window.client_bounds.y + cy
```

This distinction is a deliberate guard against the classic bug of treating a
window-relative rectangle as a screen-relative one.

### 4.3 DPI and logical coordinates

`MonitorInfo` reports `dpi_x` and `dpi_y` in dots per inch. 96 DPI is 100%
scaling. The scale factor is:

```text
scale = dpi / 96
```

Examples from the Phase 0 machine (300% scaling):

| Quantity | Logical | Physical |
|---|---|---|
| Desktop size | 1280 x 720 | 3840 x 2160 |
| Scale | 1.0 | 3.0 |
| DPI | 96 | 288 |

The core does **not** convert logical coordinates to physical coordinates.
That conversion depends on process DPI-awareness, monitor context, and
Windows API behavior; Phase 3 validates it. The core's rule is simpler and
safer: callers must supply physical pixels, and backends must return physical
pixels. `MonitorInfo::scale_x()` / `scale_y()` expose the factor as metadata
only. A dpi-aware process is expected to use PerMonitorV2 awareness (Phase 0
recommendation), so the physical dimensions in `MonitorInfo` and `Frame` match
the captured buffer.

### 4.4 Frame origin

`FrameParams::origin_x` / `origin_y` describe the top-left of the captured
area in **virtual-desktop physical pixels**:

- full-monitor frame: the monitor's origin;
- desktop region: the region's origin;
- full-window frame: the window frame's origin;
- client-area frame: the client area's origin.

`Frame::origin_rect()` combines this origin with `width`/`height` into a
`CoordinateSpace::VirtualDesktop` rectangle.

### 4.5 Capture provenance

`CaptureSource` distinguishes what produced the pixels:

| Value | Meaning |
|---|---|
| `MonitorOutput` | Direct capture of a monitor/display output |
| `DesktopRegion` | Crop of a desktop-sized frame; **not** an independent window capture |
| `WindowSurface` | Direct capture of a window surface |

The backend contract forbids mislabeling. In particular, if
`WindowCaptureOptions::allow_desktop_fallback` is `false` (the default), a
backend that cannot capture the window natively must fail rather than crop the
desktop. If fallback is allowed and used, the returned frame must report
`DesktopRegion`. The feedback layer (Phase 5) combines this value with
`CaptureBackend::name()` to produce an honest source label such as
`WGC_Window` or `DXGI_Desktop`.

---

## 5. Stride and buffer layout

A row's byte length is determined by the pixel format:

```text
min_stride = width * PixelFormat::bytes_per_pixel()
```

The actual `stride` may be larger. Graphics APIs align row pitch (for example
to 4, 64, or 256 bytes), and the padding bytes are not pixels. The invariant is:

```text
stride >= min_stride
data.len() >= stride * height
```

Example: a 3-pixel-wide BGRA8 image has 12 pixel bytes per row. If the
producer reports `stride = 16`, each row has 4 padding bytes:

```text
row 0 pixels: bytes [0  .. 12)
row 0 padding: bytes [12 .. 16)
row 1 pixels: bytes [16 .. 28)
row 1 padding: bytes [28 .. 32)
required buffer: 16 * height
```

`Frame::row(y)` hides the padding. Code must never compute a row offset as
`y * width * 4`; that assumption is wrong for any padded buffer and for
formats with 3 or 8 bytes per pixel. Use `stride` and `row_bytes`.

Buffers are **top-down**: the first row in memory is the top row of the image.
Backends must normalize any bottom-up source (for example a GDI DIB created
without a top-down height) before constructing a frame.

Pixel formats:

| Format | Bytes/pixel | Channels | Alpha | HDR | Notes |
|---|---:|---:|---|---|---|
| `Bgra8` | 4 | 4 | yes | no | Default; WGC/DXGI/GDI native format |
| `Rgba8` | 4 | 4 | yes | no | Channel-swapped source |
| `Bgr8` | 3 | 3 | no | no | Packed, 3-byte rows |
| `Rgb8` | 3 | 3 | no | no | Packed, 3-byte rows |
| `R16G16B16A16Float` | 8 | 4 | yes | yes | DXGI HDR/advanced-color frames |

Phase 0 observed that DXGI's first frame can be black
`R16G16B16A16_FLOAT` with `RowPitch = 30720` at 3840 pixels wide. The core can
represent this frame faithfully. Discarding or converting it is a Phase 2
backend responsibility; the core does not silently rewrite pixel data.

---

## 6. Timestamps and identifiers

- `timestamp_ns` uses a **monotonic** clock. It must not be derived from wall
  clock time. Only differences between timestamps from the same clock are
  meaningful; the epoch is backend-defined. Phase 0 and the specification
  require this for latency and feedback measurements.
- `frame_id` is strictly increasing within a backend session and is never
  reused. Feedback uses `frame_id` (not timestamps) to prove that a returned
  frame is newer than the action baseline.
- `MonitorId` and `WindowId` are opaque backend-assigned `u64` identifiers,
  stable within one backend session but not across process restarts.
- `WindowHandle` is the opaque native handle. On Windows its raw value is the
  `HWND` bit pattern widened to `u64`. Handles can become invalid at any time;
  `WindowId` is the API-level reference.
- `WindowInfo` reports current title, owning process id, full bounds, client
  bounds, visibility, minimized state, and the associated monitor when known.
  Window geometry can change between enumeration and capture; Phase 2 must
  refresh it and return errors for closed or invalid windows.

The core defines the timestamp semantics but not a clock implementation. The
Windows backends will feed timestamps from one shared monotonic clock in
Phase 2.

---

## 7. Backend contract

### 7.1 Trait operations and capabilities

`CaptureBackend` is object-safe (`Box<dyn CaptureBackend>` is usable). All
capture methods take `&mut self`; a backend instance is not internally
synchronized.

| Method | Required capability | Notes |
|---|---|---|
| `name` | — | Short stable name, e.g. `"wgc"` |
| `capabilities` | — | Must be truthful for the backend's lifetime |
| `initialize` | — | Required before other operations; idempotent |
| `enumerate_monitors` | `monitor_enumeration` | Physical bounds and DPI |
| `capture_screen` | `screen_capture` | Frame source `MonitorOutput` |
| `capture_region` | `region_capture_virtual_desktop` / `_monitor` / `_window_client` per `Rect.space` | Empty region is invalid |
| `enumerate_windows` | `window_enumeration` | Top-level windows |
| `capture_window` | `window_capture_full` or `window_capture_client` per mode | Source `WindowSurface` unless explicit fallback |
| `capture_window_by_hwnd` | `window_capture_by_handle` plus the mode capability | Handle-based variant |
| `shutdown` | — | Releases resources; idempotent; re-initialize before capture |

`BackendCapabilities::none()` is an explicit all-false set. Helpers
`supports_region_space` and `supports_window_mode` map a requested operation
to the right flag.

Capabilities are not a suggestion: invoking an unsupported operation must
return `Error::NotSupported`. A backend must not claim support and then fake
it. The one sanctioned emulation is the desktop-crop fallback described in
§4.5, and it is opt-in.

### 7.2 Lifecycle

- `initialize` must be called first and must be idempotent (`Ok(())` when
  already initialized).
- `shutdown` must be safe at any time, must be idempotent, and must release
  devices, duplication sessions, and frame pools.
- After `shutdown`, capture/enumeration calls return
  `Error::BackendUnavailable` until `initialize` succeeds again.
- Device loss (`DXGI_ERROR_ACCESS_LOST`, removed adapter) must surface as
  `Error::DeviceLost`; recovery and re-initialization belong to the backend or
  manager, not to the core.

### 7.3 Freshness

Capture methods return the newest frame available at call time. A backend must
not present a cached pre-action frame as a new capture; the monotonically
increasing `frame_id` makes stale frames detectable. Phase 5 will wait for
`frame_id > baseline` and enforce a timeout rather than fabricate success.

### 7.4 Threading

The trait has no `Send`/`Sync` supertraits because backend thread affinity is
implementation-defined (COM apartment rules and capture API requirements may
differ). `Frame` and `FrameBuffer` are `Send + Sync`. Concurrent use of one
backend object requires external synchronization; Phase 4 will isolate the
capture loop and publish latest frames through a bounded mailbox, likely as
`Arc<Frame>`, without cloning pixel buffers.

---

## 8. Window capture semantics

Three image kinds must never be conflated:

| Kind | API path | Meaning |
|---|---|---|
| Full window | `capture_window(id, { mode: FullWindow, .. })` | Complete window frame including title bar/borders when supported |
| Client area | `capture_window(id, { mode: ClientArea, .. })` | Client area only, no title bar/borders |
| Desktop region | `capture_region(Rect { space: VirtualDesktop, .. })` or a window-client region cropped from the desktop | A rectangular crop of a desktop frame, **not** a window capture |

`capture_region` with `CoordinateSpace::WindowClient(window_id)` expresses a
region inside that window's client area. The coordinates are client-local
physical pixels; the backend is responsible for converting them to whatever
native coordinate system the capture API requires. The capability
`region_capture_window_client` must be true for that space.

`WindowCaptureOptions`:

- `mode`: `FullWindow` (default) or `ClientArea`.
- `allow_desktop_fallback`: `false` by default. When true, the backend may
  crop the desktop if native window capture is unavailable; the frame's
  `capture_source` must then be `DesktopRegion`. A backend must never
  silently substitute a desktop crop otherwise.

Window enumeration must return real metadata, and later phases must return
clear errors for closed, minimized, invalid, protected, or permission-limited
windows rather than pretending success. WGC window capture behavior for
occluded windows is a Phase 2 measurement item; the core only defines the
honest reporting contract.

---

## 9. Error model

`Error` is a single enum shared by all backends. Backends may put native
HRESULT/Win32 details in the `detail` fields, but callers must branch on the
variant, not parse strings.

| Variant | Meaning | Typical native cause |
|---|---|---|
| `BackendUnavailable` | Backend absent, uninitialized, or shut down | Device creation failed; capture worker not started |
| `PermissionDenied` | OS denied a capture resource | `E_ACCESSDENIED` / Win32 5; Phase 0 network-logon token |
| `DeviceLost` | Device or duplication session invalid | `DXGI_ERROR_ACCESS_LOST`, removed adapter |
| `InvalidArgument` | Caller input or frame layout invalid | Empty region, short buffer, bad stride, zero dimension |
| `Timeout` | Deadline exceeded | Feedback wait or bounded capture wait |
| `NotSupported` | Operation not implemented by this backend | DXGI asked for window capture; unsupported region space |
| `WindowNotFound` | Window closed, destroyed, or no longer capturable | Stale `HWND` / `WindowId` |
| `OperationFailed` | Other backend failure | Unmapped HRESULT; capture callback failure |

`Error` implements `std::error::Error`, `Display`, `Clone`, `PartialEq`, and
`Eq`. It is `#[non_exhaustive]` so new failure classes can be added without a
breaking change.

Phase 0's permission root cause is relevant to backends but not to the core:
a process in Session 1 with a network logon token still gets access-denied
from WGC/DXGI/GDI. Backends must map that to `PermissionDenied` and future
startup code must fail fast with actionable context rather than silently
retrying.

---

## 10. Testing

`cargo test -p screenshot-core` runs 43 unit tests plus 1 doctest. There are no
mock backends: Phase 1 defines the trait but does not fake a Windows
implementation. Coverage includes:

- Frame construction, metadata accessors, row extraction with padded strides,
  RGB8 (3-byte pixel) rows, oversized buffers, short buffers, zero dimensions,
  stride below minimum, overflow-sized layouts, compact `Debug` output.
- FrameBuffer ownership operations, zero-fill, explicit copy, empty buffer,
  non-copying extraction.
- Rect edges, containment, area overflow, negative coordinates, intersections,
  empty/touching/disjoint cases, coordinate-space mismatch.
- Monitor bounds, identifier conversion, DPI scale factors.
- Window identifiers/handles, window metadata spaces, capture option defaults.
- Pixel format byte/channel/alpha/HDR metadata.
- All error constructors, display messages, `std::error::Error` conformance.
- Capability mapping per region space and window mode; trait object safety.

The core crate compiles with `#![forbid(unsafe_code)]` and
`#![deny(missing_docs)]`.

---

## 11. Explicit non-goals for Phase 1

- No WGC, DXGI, or GDI implementation (Phase 2).
- No monitor/DPI enumeration against Windows (Phases 2–3).
- No resident capture loop, frame mailbox, or buffer pooling (Phase 4).
- No action events, feedback synchronization, or stability detection
  (Phase 5).
- No OCR, image recognition, AI, automation, or business logic anywhere in
  core.
- No PNG/JPEG encoding in the capture path.
- No silent fallback of any kind.
