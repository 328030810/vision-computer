# Dependency and License Inventory

Version 0.1.0. Generated from the workspace `Cargo.lock` and the license
metadata of the crates in the local Cargo registry cache. This is an
inventory, not legal advice.

## Direct dependencies

| Crate | Version | License | Used by | Purpose |
|---|---|---|---|---|
| `windows` | 0.62.2 | MIT OR Apache-2.0 | `screenshot-windows`, `screenshot-benchmark` | Win32/WinRT/DXGI/WGC bindings |

## Transitive dependencies

All of the following are Microsoft `windows-rs` support crates and are pulled
in by `windows` 0.62.2:

| Crate | Version | License |
|---|---|---|
| `windows-collections` | 0.3.2 | MIT OR Apache-2.0 |
| `windows-core` | 0.62.2 | MIT OR Apache-2.0 |
| `windows-future` | 0.3.2 | MIT OR Apache-2.0 |
| `windows-implement` | 0.60.2 | MIT OR Apache-2.0 |
| `windows-interface` | 0.59.3 | MIT OR Apache-2.0 |
| `windows-link` | 0.2.1 | MIT OR Apache-2.0 |
| `windows-numerics` | 0.3.1 | MIT OR Apache-2.0 |
| `windows-result` | 0.4.1 | MIT OR Apache-2.0 |
| `windows-strings` | 0.5.1 | MIT OR Apache-2.0 |
| `windows-threading` | 0.2.1 | MIT OR Apache-2.0 |

Build-time procedural-macro dependencies of `windows-implement` and
`windows-interface`:

| Crate | Version | License |
|---|---|---|
| `proc-macro2` | 1.0.107 | MIT OR Apache-2.0 |
| `quote` | 1.0.47 | MIT OR Apache-2.0 |
| `syn` | 2.0.119 | MIT OR Apache-2.0 |
| `unicode-ident` | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 |

## Workspace crates (project code)

| Crate | Version | License |
|---|---|---|
| `screenshot-core` | 0.1.0 | Not declared (private project) |
| `screenshot-windows` | 0.1.0 | Not declared (private project) |
| `screenshot-feedback` | 0.1.0 | Not declared (private project) |
| `screenshot-cli` | 0.1.0 | Not declared (private project) |
| `screenshot-benchmark` | 0.1.0 | Not declared (private project) |

No license file has been chosen for the project itself. Add one before any
public redistribution if required by the owning organization.

## Notes

- `screenshot-core` has **no external dependencies** (verified by its
  `Cargo.toml`).
- `screenshot-feedback` depends only on `screenshot-core`.
- The CLI's BMP and PNG encoders are implemented in-project and use no codec
  crates. PNG output uses uncompressed deflate stored blocks.
- No OpenCV, CUDA, NVIDIA SDK, image codec, JSON, or async runtime dependency
  is present.
- The Phase 0 `probe/` package is excluded from the workspace and is not part
  of the release.
- License metadata was read from each cached crate's `Cargo.toml`; the
  `unicode-ident` entry has an additional Unicode-3.0 notice requirement.
- `cargo metadata --offline` can be used to re-verify the resolved graph.
