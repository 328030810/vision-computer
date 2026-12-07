# Phase 1 Report — Core Architecture (`screenshot-core`)

- Date: 2026-12-06 (local, UTC+8)
- Project: `C:\Users\weiyi\Temp\rust-screenshot\`
- Scope: **Phase 1 only.** No Windows capture backend, no WGC/DXGI/GDI code,
  no Phase 2 work was started.
- Verdict: **PASS** — all Phase 1 done-when criteria are met.
- Toolchain: rustc 1.100.1 (`stable-x86_64-pc-windows-msvc`), cargo 1.100.1,
  Windows build 10.0.26300.

---

## 1. Summary

Phase 1 established the five-crate Cargo workspace and implemented
`screenshot-core`, the platform-independent data model and backend contract.
The crate has **zero external dependencies** (no `windows`, no `winapi`) and
compiles with `#![forbid(unsafe_code)]` and `#![deny(missing_docs)]`.

Delivered:

- `Frame`, `FrameBuffer`, `FrameParams`, `CaptureSource`
- `MonitorInfo`, `MonitorId`
- `Rect`, `CoordinateSpace`
- `WindowInfo`, `WindowId`, `WindowHandle`, `WindowCaptureMode`,
  `WindowCaptureOptions`
- `PixelFormat` (BGRA8 default; RGBA8, BGR8, RGB8, R16G16B16A16_FLOAT)
- `Error` with backend-agnostic failure classes
- `CaptureBackend` trait and `BackendCapabilities`
- 43 unit tests + 1 doctest, all passing
- `docs/architecture.md` documenting the core and coordinate conventions

The Windows, feedback, CLI, and benchmark crates are compile-only scaffolds.
They contain no capture logic and no mocks; Phase 1 explicitly must not
implement them.

---

## 2. Environment

| Item | Value |
|---|---|
| OS | Windows 11 Pro, build 10.0.26300 (26H2) |
| Rust | rustc 1.100.1 (2026-11-25), cargo 1.100.1 |
| Target | `stable-x86_64-pc-windows-msvc` |
| Workspace root | `C:\Users\weiyi\Temp\rust-screenshot` |
| Workspace edition | 2021, resolver 2 |
| Core dependencies | none |

Environment note: the agent shell did not have `%USERPROFILE%\.cargo\bin` on
`PATH`; each verification shell prepended it. This is a shell environment
detail, not a project change. No proxy workaround was needed because the
workspace has no dependencies to fetch.

---

## 3. Files created

| Path | Lines | Purpose |
|---|---:|---|
| `Cargo.toml` | 15 | Virtual workspace, five members, `probe` excluded |
| `Cargo.lock` | 24 | Generated lockfile; contains only the five workspace packages |
| `README.md` | 39 | Project overview, status, build commands |
| `docs/architecture.md` | 372 | Core architecture, coordinates, stride, backend contract |
| `crates/screenshot-core/Cargo.toml` | 7 | Core manifest; empty `[dependencies]` |
| `crates/screenshot-core/src/lib.rs` | 56 | Crate docs, module wiring, re-exports, doctest |
| `crates/screenshot-core/src/frame.rs` | 544 | Frame, FrameBuffer, FrameParams, CaptureSource |
| `crates/screenshot-core/src/geometry.rs` | 266 | Rect, CoordinateSpace |
| `crates/screenshot-core/src/monitor.rs` | 125 | MonitorId, MonitorInfo |
| `crates/screenshot-core/src/window.rs` | 195 | WindowId, WindowHandle, WindowInfo, options |
| `crates/screenshot-core/src/pixel_format.rs` | 107 | PixelFormat and byte/channel metadata |
| `crates/screenshot-core/src/error.rs` | 256 | Unified Error and constructors |
| `crates/screenshot-core/src/backend.rs` | 227 | CaptureBackend, BackendCapabilities |
| `crates/screenshot-windows/Cargo.toml` | 7 | Phase 2 crate scaffold |
| `crates/screenshot-windows/src/lib.rs` | 7 | Doc-only; no Windows code |
| `crates/screenshot-feedback/Cargo.toml` | 7 | Phase 5 crate scaffold |
| `crates/screenshot-feedback/src/lib.rs` | 6 | Doc-only; no feedback logic |
| `crates/screenshot-cli/Cargo.toml` | 7 | Phase 6 crate scaffold |
| `crates/screenshot-cli/src/main.rs` | 12 | Prints not-implemented status, exits 2 |
| `crates/screenshot-benchmark/Cargo.toml` | 7 | Phase 4 crate scaffold |
| `crates/screenshot-benchmark/src/main.rs` | 12 | Prints not-implemented status, exits 2 |
| `PHASE_1_REPORT.md` | — | This report |

`probe/` (Phase 0 diagnostic) is excluded from the workspace and was not
modified.

---

## 4. Implementation

### 4.1 Workspace

`cargo metadata --no-deps` reports exactly five packages:

```text
screenshot-benchmark 0.1.0 2021
screenshot-cli       0.1.0 2021
screenshot-core      0.1.0 2021
screenshot-feedback  0.1.0 2021
screenshot-windows   0.1.0 2021
```

The dependency direction is enforced by an empty core manifest: platform
crates will depend on core in later phases, never the reverse.

### 4.2 Data model and invariants

**`Frame`** holds `frame_id`, width, height, stride, pixel format, monotonic
timestamp, monitor id, virtual-desktop origin, capture source, and an owned
`FrameBuffer`. Construction goes through `Frame::new(FrameParams, data)` and
validates:

- non-zero width and height;
- `stride >= width * bytes_per_pixel`;
- `stride * height` fits in `usize`;
- `data.len() >= stride * height`.

All arithmetic is checked; no layout can panic by overflow. Rows are top-down.
`Frame::row(y)` returns exactly `width * bytes_per_pixel` bytes and excludes
stride padding. `Frame::stride()` exposes the padded pitch.

**`FrameBuffer`** owns a `Vec<u8>` and exposes only immutable views. It
deliberately does not implement `Clone`. Moving it into a frame and taking it
back (`into_data` / `into_vec`) does not copy. Duplication is explicit
(`copy_from_slice`) or, in later phases, shared via `Arc<Frame>`. `Debug`
prints only the length, never pixel bytes.

**`PixelFormat`** reports bytes per pixel (4/4/3/3/8), channel count, alpha,
and HDR status. BGRA8 is the `Default`. The FP16 variant carries DXGI
HDR/advanced-color frames without requiring the core to convert them.

**`MonitorInfo`** carries the required id, name, physical width/height,
virtual-desktop origin, DPI x/y, and primary flag, plus `bounds()`,
`scale_x()`, and `scale_y()` (scale = DPI / 96).

**`WindowInfo`** carries id, HWND-style handle, process id, title, full-window
bounds, client bounds, visibility, minimized state, and monitor id. Both
bounds are global virtual-desktop physical rectangles; this is documented so
they are not confused with client-local capture rectangles.

**`WindowCaptureMode`** distinguishes `FullWindow` (default) and `ClientArea`.
**`WindowCaptureOptions`** also carries `allow_desktop_fallback`, default
`false`.

### 4.3 Coordinate conventions

All geometry is physical pixels with a top-left origin, `+x` right and `+y`
down. Logical/DPI-scaled coordinates are never accepted. `Rect` carries a
`CoordinateSpace`:

- `VirtualDesktop` — global physical pixels; negative coordinates are legal
  when a monitor is left of/above the primary.
- `Monitor(MonitorId)` — monitor-local physical pixels.
- `WindowClient(WindowId)` — client-area-local physical pixels, excluding
  title bar and borders.

`Rect::intersection` refuses to combine rectangles from different spaces.
`WindowInfo::client_bounds` is global while `CoordinateSpace::WindowClient`
rectangles are local; the documentation and architecture guide spell out the
translation. DPI is metadata only (`dpi_x`, `dpi_y`, `scale_x`, `scale_y`);
no logical-coordinate conversion is hidden in the core.

`CaptureSource` (`MonitorOutput`, `DesktopRegion`, `WindowSurface`) records
provenance. A desktop crop cannot be honestly labeled as an independent window
capture, and the trait contract requires the fallback flag to be explicit and
the source to be reported.

### 4.4 Stride handling

The core never assumes `stride == width * 4`:

- stride is a separate validated field;
- row offsets use `stride`, not `width * bpp`;
- `row()` strips padding;
- RGB8/BGR8 (3 bytes/pixel) and FP16 (8 bytes/pixel) are first-class;
- buffers with trailing bytes are accepted;
- the architecture guide includes a worked padded-row example and the Phase 0
  DXGI FP16 observation.

### 4.5 Backend contract and capabilities

`CaptureBackend` defines `name`, `capabilities`, `initialize`,
`enumerate_monitors`, `capture_screen`, `capture_region`, `enumerate_windows`,
`capture_window`, `capture_window_by_hwnd`, and `shutdown`. It is object-safe;
a compile-time test verifies `dyn CaptureBackend` usability.

`BackendCapabilities` has per-operation flags:

- monitor enumeration;
- screen capture;
- region capture per coordinate space (virtual desktop / monitor / window
  client);
- window enumeration;
- full-window and client-area capture;
- handle-based window capture;
- HDR pixel format support.

Helpers map a `Rect.space` or `WindowCaptureMode` to the right flag. The
documented contract requires:

- `initialize`/`shutdown` are idempotent; shutdown releases resources;
- capabilities are truthful;
- unsupported operations return `Error::NotSupported`, never a fake result;
- only the explicitly opted-in desktop-crop fallback is allowed, and it must
  report `CaptureSource::DesktopRegion`;
- frame ids strictly increase and are never reused;
- capture methods return the newest available frame, not a stale one.

### 4.6 Error model

`Error` covers the six required classes—`BackendUnavailable`,
`PermissionDenied`, `DeviceLost`, `InvalidArgument`, `Timeout`,
`NotSupported`—plus `WindowNotFound` and `OperationFailed` for Phase 2's
window-lifecycle requirements. It implements `Display`, `Debug`, `Clone`,
`PartialEq`, `Eq`, and `std::error::Error`, and is `#[non_exhaustive]`.

---

## 5. Verification against done-when criteria

### Criterion 1 — `cargo test -p screenshot-core` passes

Command:

```powershell
cargo test -p screenshot-core
```

Result:

```text
running 43 tests
...
test result: ok. 43 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out

running 1 test
test crates\screenshot-core\src\lib.rs - (line 17) ... ok
test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out
```

**PASS.**

### Criterion 2 — `cargo build --workspace` succeeds with 0 warnings

The workspace was cleaned and rebuilt from scratch:

```text
cargo clean
Removed 250 files, 21.9MiB total

cargo build --workspace
Compiling screenshot-feedback v0.1.0 (...)
Compiling screenshot-benchmark v0.1.0 (...)
Compiling screenshot-core v0.1.0 (...)
Compiling screenshot-cli v0.1.0 (...)
Compiling screenshot-windows v0.1.0 (...)
Finished `dev` profile [unoptimized + debuginfo] target(s) in 0.79s
BUILD_EXIT=0
```

No warning lines were emitted for any crate. As an additional documentation
check, `RUSTDOCFLAGS="-D warnings" cargo doc -p screenshot-core --no-deps`
completed successfully. **PASS.**

### Criterion 3 — core compiles without the Windows crate

`crates/screenshot-core/Cargo.toml`:

```toml
[package]
name = "screenshot-core"
version.workspace = true
edition.workspace = true
description = "Platform-independent screenshot engine data model and backend interface"
publish = false

[dependencies]
```

`cargo tree -p screenshot-core` prints only the core package:

```text
screenshot-core v0.1.0 (C:\Users\weiyi\Temp\rust-screenshot\crates\screenshot-core)
```

A manifest scan found no `windows` or `winapi` reference. `Cargo.lock`
contains only the five workspace packages, confirming there are no external
dependencies. The core source contains no Windows API calls and forbids unsafe
code. **PASS.**

### Criterion 4 — Phase 1 report

This file. **PASS.**

---

## 6. Test coverage

43 unit tests by module:

| Module | Tests | Coverage |
|---|---:|---|
| `frame` | 14 | Valid metadata, padded rows, RGB8 rows, oversized/short buffers, zero dimensions, short stride, overflow layout, non-copying extraction, compact Debug, buffer constructors |
| `geometry` | 9 | Edges, containment, empty/area, negative coordinates, overlap, touching/disjoint, cross-space refusal, space display |
| `monitor` | 3 | ID conversions, virtual-desktop bounds, 100/150/200/mixed DPI scale |
| `window` | 5 | ID/handle conversions, global window rectangles, option defaults, mode default |
| `pixel_format` | 5 | Default, bytes/pixel, channels/alpha, HDR flag, display names |
| `backend` | 4 | Empty capabilities, per-space region mapping, per-mode window mapping, trait object safety |
| `error` | 3 | Variant constructors, display classes, `std::error::Error` |

Plus 1 doctest exercising `Frame` construction and row access.

No mock backend was written. Phase 1 defines the trait but does not fake a
Windows implementation.

---

## 7. Design decisions and deviations

1. **Added `window.rs`.** The required trait includes window enumeration and
   capture, so the core needs `WindowId`, `WindowHandle`, `WindowInfo`, and
   capture options. They are platform-neutral types; the Windows mapping is
   documented, not implemented.
2. **`FrameParams` constructor value.** `Frame` stores private fields with
   accessors and validates via `Frame::new(params, data)`. This keeps the
   invariant (stride/buffer consistency) unbreakable from outside the crate
   while preserving all required metadata.
3. **Added `CaptureSource`.** The specification requires honest reporting of
   window capture versus desktop cropping and forbids silent fallback. Carrying
   provenance on the frame enforces this at the core level.
4. **Added `WindowNotFound` and `OperationFailed`.** The six required error
   classes are present; these two extra variants support the specification's
   Phase 2 window-lifecycle requirements.
5. **Scaffold crates are doc-only.** `screenshot-windows` and
   `screenshot-feedback` contain no functions. The CLI and benchmark binaries
   print a Phase-1-scaffold message and exit with status 2. This avoids empty
   functions, mock capture behavior, and any Phase 2/4/5 implementation while
   keeping all five workspace members buildable.
6. **Phase 0 probe excluded.** `exclude = ["probe"]` keeps the diagnostic
   package independent and reproducible; it is not a workspace member.
7. **No git operations.** The project is not a git repository; no commits were
   made.

---

## 8. Not done / not verified (by design)

- **Phase 2 has not started.** There is no WGC, DXGI, or GDI implementation,
  no `windows` dependency, and no real capture path anywhere in the workspace.
- No real monitor or window enumeration; no DPI behavior was exercised.
- No capture latency, throughput, memory, or frame-rate claims are made.
- No action-feedback, mailbox, or stability logic (Phase 5).
- No CLI or benchmark functionality (Phases 4/6).
- All Windows-specific behavior remains as established in `PHASE_0_REPORT.md`;
  Phase 1 is a pure data/contract layer and cannot verify it.
- `rustfmt` and `clippy` are not installed in the Phase 0 minimal toolchain, so
  formatting and Clippy lints were not machine-checked. The workspace compiles
  warning-free under rustc; installing the optional components is left to the
  project owner.

---

## 9. Readiness for Phase 2

Phase 2 can implement `CaptureBackend` directly against this contract:

- Report real per-operation capabilities and return `NotSupported` otherwise.
- Map native failures to `PermissionDenied`, `DeviceLost`, `WindowNotFound`,
  and the other variants.
- Set `CaptureSource` honestly; only use desktop-crop fallback when the caller
  opts in.
- Return strictly increasing frame ids and monotonic timestamps from one
  shared clock.
- Refresh window geometry and reject stale handles.
- Preserve the Phase 0 operational requirement: the capture process must run
  under the console user's **interactive logon token**; network-logon tokens
  produce `E_ACCESSDENIED`.
- Handle the DXGI first-frame FP16/black anomaly and `DXGI_ERROR_ACCESS_LOST`
  as backend concerns, without changing core semantics.

---

## 10. Reproduction

```powershell
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
cd C:\Users\weiyi\Temp\rust-screenshot

cargo build --workspace
cargo test -p screenshot-core
cargo tree -p screenshot-core
cargo metadata --no-deps --format-version 1
```

Expected: clean workspace build, 43 unit tests + 1 doctest passing, and a
dependency tree containing only `screenshot-core`.
