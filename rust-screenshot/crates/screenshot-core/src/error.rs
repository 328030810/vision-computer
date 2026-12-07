//! Unified error type shared by all capture backends.
//!
//! Backends translate platform-specific failures into these variants so that
//! callers can make decisions without depending on Windows error codes.

use std::fmt;
use std::time::Duration;

/// The error type returned by the screenshot core and every capture backend.
///
/// The variants cover the failure classes required by the engine contract:
/// backend availability, permissions, device loss, invalid arguments,
/// timeouts, and unsupported operations. Backends may attach platform error
/// codes or messages in the `detail` fields; callers must not parse those
/// strings for control flow.
#[derive(Debug, Clone, PartialEq, Eq)]
#[non_exhaustive]
pub enum Error {
    /// The backend is not present, could not be created, or is not initialized.
    BackendUnavailable {
        /// Short backend name, for example `"wgc"` or `"dxgi"`.
        backend: &'static str,
        /// Human-readable explanation.
        detail: String,
    },
    /// The operating system denied access to the requested capture resource.
    PermissionDenied {
        /// Operation that was denied, for example `"capture_screen"`.
        operation: &'static str,
        /// Human-readable explanation, including native error codes when available.
        detail: String,
    },
    /// The graphics device or duplication session was lost and must be recreated.
    DeviceLost {
        /// Short backend name.
        backend: &'static str,
        /// Human-readable explanation.
        detail: String,
    },
    /// A caller supplied an invalid argument, such as a short frame buffer.
    InvalidArgument {
        /// Human-readable explanation.
        detail: String,
    },
    /// An operation did not finish before its deadline.
    Timeout {
        /// Operation that timed out.
        operation: &'static str,
        /// The deadline that was exceeded.
        timeout: Duration,
    },
    /// The backend does not implement the requested operation.
    NotSupported {
        /// Short backend name.
        backend: &'static str,
        /// Capability or operation that is unavailable.
        capability: &'static str,
    },
    /// A requested window does not exist, was closed, or can no longer be captured.
    WindowNotFound {
        /// Human-readable explanation, including the window id or handle when known.
        detail: String,
    },
    /// The native handle no longer belongs to the window the caller targeted.
    ///
    /// The original window was destroyed and the operating system recycled
    /// its handle for a different window. The capture is refused: a recycled
    /// handle must never be presented as the original window. Re-enumerate
    /// windows and start a new capture target.
    WindowIdentityChanged {
        /// Human-readable explanation, including the expected and observed
        /// process, process creation time, and class name when known.
        detail: String,
    },
    /// The target window is minimized and has no capturable surface.
    ///
    /// This is a recoverable condition: restore the window and capture again.
    /// The persistent capture session retries it with backoff.
    WindowMinimized {
        /// Human-readable explanation, including the window id or handle.
        detail: String,
    },
    /// A requested monitor is not present in the current display topology.
    ///
    /// Monitors can be disconnected or disabled between enumeration and
    /// capture. Callers should re-enumerate monitors and retry with a current
    /// [`MonitorId`](crate::MonitorId).
    MonitorNotFound {
        /// Human-readable explanation, including the monitor id when known.
        detail: String,
    },
    /// The display topology changed while a capture was in progress.
    ///
    /// The returned frame was discarded because its metadata could no longer
    /// be proven correct. Re-enumerate monitors and capture again; the backend
    /// remains usable.
    DisplayTopologyChanged {
        /// Human-readable explanation of the observed change.
        detail: String,
    },
    /// The backend failed while performing an operation for another reason.
    OperationFailed {
        /// Short backend name.
        backend: &'static str,
        /// Operation that failed.
        operation: &'static str,
        /// Human-readable explanation, including native error codes when available.
        detail: String,
    },
}

impl Error {
    /// Creates an [`Error::BackendUnavailable`] error.
    pub fn backend_unavailable(backend: &'static str, detail: impl Into<String>) -> Self {
        Self::BackendUnavailable {
            backend,
            detail: detail.into(),
        }
    }

    /// Creates an [`Error::PermissionDenied`] error.
    pub fn permission_denied(operation: &'static str, detail: impl Into<String>) -> Self {
        Self::PermissionDenied {
            operation,
            detail: detail.into(),
        }
    }

    /// Creates an [`Error::DeviceLost`] error.
    pub fn device_lost(backend: &'static str, detail: impl Into<String>) -> Self {
        Self::DeviceLost {
            backend,
            detail: detail.into(),
        }
    }

    /// Creates an [`Error::InvalidArgument`] error.
    pub fn invalid_argument(detail: impl Into<String>) -> Self {
        Self::InvalidArgument {
            detail: detail.into(),
        }
    }

    /// Creates an [`Error::Timeout`] error.
    pub fn timeout(operation: &'static str, timeout: Duration) -> Self {
        Self::Timeout { operation, timeout }
    }

    /// Creates an [`Error::NotSupported`] error.
    pub fn not_supported(backend: &'static str, capability: &'static str) -> Self {
        Self::NotSupported {
            backend,
            capability,
        }
    }

    /// Creates an [`Error::WindowNotFound`] error.
    pub fn window_not_found(detail: impl Into<String>) -> Self {
        Self::WindowNotFound {
            detail: detail.into(),
        }
    }

    /// Creates an [`Error::WindowIdentityChanged`] error.
    pub fn window_identity_changed(detail: impl Into<String>) -> Self {
        Self::WindowIdentityChanged {
            detail: detail.into(),
        }
    }

    /// Creates an [`Error::WindowMinimized`] error.
    pub fn window_minimized(detail: impl Into<String>) -> Self {
        Self::WindowMinimized {
            detail: detail.into(),
        }
    }

    /// Creates an [`Error::MonitorNotFound`] error.
    pub fn monitor_not_found(detail: impl Into<String>) -> Self {
        Self::MonitorNotFound {
            detail: detail.into(),
        }
    }

    /// Creates an [`Error::DisplayTopologyChanged`] error.
    pub fn display_topology_changed(detail: impl Into<String>) -> Self {
        Self::DisplayTopologyChanged {
            detail: detail.into(),
        }
    }

    /// Creates an [`Error::OperationFailed`] error.
    pub fn operation_failed(
        backend: &'static str,
        operation: &'static str,
        detail: impl Into<String>,
    ) -> Self {
        Self::OperationFailed {
            backend,
            operation,
            detail: detail.into(),
        }
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::BackendUnavailable { backend, detail } => {
                write!(f, "backend '{backend}' is unavailable: {detail}")
            }
            Self::PermissionDenied { operation, detail } => {
                write!(f, "permission denied during {operation}: {detail}")
            }
            Self::DeviceLost { backend, detail } => {
                write!(f, "device lost in backend '{backend}': {detail}")
            }
            Self::InvalidArgument { detail } => write!(f, "invalid argument: {detail}"),
            Self::Timeout { operation, timeout } => {
                write!(f, "operation '{operation}' timed out after {timeout:?}")
            }
            Self::NotSupported {
                backend,
                capability,
            } => write!(f, "backend '{backend}' does not support {capability}"),
            Self::WindowNotFound { detail } => write!(f, "window not found: {detail}"),
            Self::WindowIdentityChanged { detail } => {
                write!(f, "window identity changed: {detail}")
            }
            Self::WindowMinimized { detail } => write!(f, "window minimized: {detail}"),
            Self::MonitorNotFound { detail } => write!(f, "monitor not found: {detail}"),
            Self::DisplayTopologyChanged { detail } => {
                write!(f, "display topology changed during capture: {detail}")
            }
            Self::OperationFailed {
                backend,
                operation,
                detail,
            } => write!(
                f,
                "backend '{backend}' failed during {operation}: {detail}"
            ),
        }
    }
}

impl std::error::Error for Error {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn constructors_match_their_variants() {
        assert_eq!(
            Error::backend_unavailable("wgc", "not initialized"),
            Error::BackendUnavailable {
                backend: "wgc",
                detail: "not initialized".to_string(),
            }
        );
        assert_eq!(
            Error::permission_denied("capture_screen", "access denied"),
            Error::PermissionDenied {
                operation: "capture_screen",
                detail: "access denied".to_string(),
            }
        );
        assert_eq!(
            Error::device_lost("dxgi", "DXGI_ERROR_ACCESS_LOST"),
            Error::DeviceLost {
                backend: "dxgi",
                detail: "DXGI_ERROR_ACCESS_LOST".to_string(),
            }
        );
        assert_eq!(
            Error::invalid_argument("empty region"),
            Error::InvalidArgument {
                detail: "empty region".to_string(),
            }
        );
        assert_eq!(
            Error::timeout("capture", Duration::from_millis(250)),
            Error::Timeout {
                operation: "capture",
                timeout: Duration::from_millis(250),
            }
        );
        assert_eq!(
            Error::not_supported("dxgi", "window capture"),
            Error::NotSupported {
                backend: "dxgi",
                capability: "window capture",
            }
        );
        assert_eq!(
            Error::window_not_found("window 7 is closed"),
            Error::WindowNotFound {
                detail: "window 7 is closed".to_string(),
            }
        );
        assert_eq!(
            Error::window_identity_changed("handle 0x10 now belongs to pid 9"),
            Error::WindowIdentityChanged {
                detail: "handle 0x10 now belongs to pid 9".to_string(),
            }
        );
        assert_eq!(
            Error::window_minimized("window 5 is minimized"),
            Error::WindowMinimized {
                detail: "window 5 is minimized".to_string(),
            }
        );
        assert_eq!(
            Error::monitor_not_found("monitor 7 is not present"),
            Error::MonitorNotFound {
                detail: "monitor 7 is not present".to_string(),
            }
        );
        assert_eq!(
            Error::display_topology_changed("monitor 7 was disconnected"),
            Error::DisplayTopologyChanged {
                detail: "monitor 7 was disconnected".to_string(),
            }
        );
        assert_eq!(
            Error::operation_failed("gdi", "capture_screen", "BitBlt failed"),
            Error::OperationFailed {
                backend: "gdi",
                operation: "capture_screen",
                detail: "BitBlt failed".to_string(),
            }
        );
    }

    #[test]
    fn display_identifies_each_failure_class() {
        assert!(Error::backend_unavailable("wgc", "missing")
            .to_string()
            .contains("backend 'wgc' is unavailable"));
        assert!(Error::permission_denied("capture_screen", "0x80070005")
            .to_string()
            .contains("permission denied"));
        assert!(Error::device_lost("dxgi", "ACCESS_LOST")
            .to_string()
            .contains("device lost"));
        assert!(Error::invalid_argument("bad stride")
            .to_string()
            .contains("invalid argument: bad stride"));
        assert!(Error::timeout("capture", Duration::from_millis(250))
            .to_string()
            .contains("250ms"));
        assert!(Error::not_supported("dxgi", "window capture")
            .to_string()
            .contains("does not support window capture"));
        assert!(Error::window_not_found("window 7 is closed")
            .to_string()
            .contains("window not found"));
        assert!(Error::window_identity_changed("handle recycled")
            .to_string()
            .contains("window identity changed"));
        assert!(Error::window_minimized("window 5 is minimized")
            .to_string()
            .contains("window minimized"));
        assert!(Error::monitor_not_found("monitor 7 is not present")
            .to_string()
            .contains("monitor not found"));
        assert!(Error::display_topology_changed("monitor 7 disconnected")
            .to_string()
            .contains("display topology changed"));
        assert!(Error::operation_failed("gdi", "capture_screen", "BitBlt failed")
            .to_string()
            .contains("backend 'gdi' failed"));
    }

    #[test]
    fn implements_std_error() {
        fn assert_error<E: std::error::Error>() {}
        assert_error::<Error>();
    }
}
