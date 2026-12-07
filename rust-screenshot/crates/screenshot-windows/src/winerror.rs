//! Translation of native Windows errors into [`screenshot_core::Error`].

use screenshot_core::Error;

/// `E_ACCESSDENIED` / `HRESULT_FROM_WIN32(ERROR_ACCESS_DENIED)`.
const E_ACCESSDENIED: u32 = 0x8007_0005;
/// `E_HANDLE`.
const E_HANDLE: u32 = 0x8007_0006;
/// `E_INVALIDARG`.
const E_INVALIDARG: u32 = 0x8007_0057;
/// `HRESULT_FROM_WIN32(ERROR_INVALID_WINDOW_HANDLE)` (Win32 1400).
const ERROR_INVALID_WINDOW_HANDLE: u32 = 0x8007_0578;
/// `E_NOTIMPL`.
const E_NOTIMPL: u32 = 0x8000_4001;
/// `DXGI_ERROR_UNSUPPORTED`.
const DXGI_ERROR_UNSUPPORTED: u32 = 0x887A_0004;
/// `DXGI_ERROR_NOT_CURRENTLY_AVAILABLE`.
const DXGI_ERROR_NOT_CURRENTLY_AVAILABLE: u32 = 0x887A_0022;
/// `DXGI_ERROR_ACCESS_LOST`.
const DXGI_ERROR_ACCESS_LOST: u32 = 0x887A_0026;
/// `DXGI_ERROR_WAIT_TIMEOUT`.
const DXGI_ERROR_WAIT_TIMEOUT: u32 = 0x887A_0027;

fn code(error: &windows::core::Error) -> u32 {
    error.code().0 as u32
}

fn detail(error: &windows::core::Error) -> String {
    format!("HRESULT 0x{:08X}: {}", code(error), error.message())
}

/// Maps a native error from `backend`/`operation` to the core error model.
pub(crate) fn map_error(
    backend: &'static str,
    operation: &'static str,
    error: &windows::core::Error,
) -> Error {
    match code(error) {
        E_ACCESSDENIED => Error::permission_denied(operation, detail(error)),
        DXGI_ERROR_ACCESS_LOST => Error::device_lost(backend, detail(error)),
        DXGI_ERROR_WAIT_TIMEOUT => Error::timeout(operation, std::time::Duration::from_secs(2)),
        E_INVALIDARG => Error::invalid_argument(detail(error)),
        E_HANDLE | ERROR_INVALID_WINDOW_HANDLE => Error::window_not_found(detail(error)),
        E_NOTIMPL | DXGI_ERROR_UNSUPPORTED => Error::not_supported(backend, operation),
        DXGI_ERROR_NOT_CURRENTLY_AVAILABLE => Error::backend_unavailable(backend, detail(error)),
        _ => Error::operation_failed(backend, operation, detail(error)),
    }
}

/// Returns whether `error` is `DXGI_ERROR_ACCESS_LOST` or an equivalent
/// device-loss code that requires recreating the capture session.
pub(crate) fn is_access_lost(error: &windows::core::Error) -> bool {
    code(error) == DXGI_ERROR_ACCESS_LOST
}

/// Returns whether `error` is `DXGI_ERROR_WAIT_TIMEOUT`.
pub(crate) fn is_wait_timeout(error: &windows::core::Error) -> bool {
    code(error) == DXGI_ERROR_WAIT_TIMEOUT
}

/// Returns whether a Win32 call that reports failure through the last-error
/// value failed with access denied.
#[allow(dead_code)]
pub(crate) fn last_error_is_access_denied() -> bool {
    unsafe { windows::Win32::Foundation::GetLastError().0 == 5 }
}

/// Returns whether the calling process holds an interactive logon token.
///
/// Screen-capture APIs reject network/NTLM logon tokens with
/// `E_ACCESSDENIED` even when the process is placed in the console session.
/// This check inspects the process token groups for
/// `NT AUTHORITY\INTERACTIVE` (S-1-5-4), `NT AUTHORITY\CONSOLE LOGON`
/// (S-1-2-1), `NT AUTHORITY\SYSTEM` (S-1-5-18), or a service logon
/// (S-1-5-6). It is advisory: the capture call itself remains authoritative.
pub fn has_interactive_token() -> bool {
    use windows::Win32::Foundation::{CloseHandle, HANDLE};
    use windows::Win32::Security::{
        GetTokenInformation, TokenGroups, TOKEN_GROUPS, TOKEN_QUERY,
    };
    use windows::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};

    // Well-known group SIDs as (revision, authority, sub-authorities).
    const INTERACTIVE: &[u32] = &[4];
    const CONSOLE_LOGON: &[u32] = &[2, 1];
    const SYSTEM: &[u32] = &[18];
    const SERVICE: &[u32] = &[6];
    const NT_AUTHORITY: [u8; 6] = [0, 0, 0, 0, 0, 5];

    fn matches(sid: &windows::Win32::Security::SID, parts: &[u32]) -> bool {
        if sid.Revision != 1 || sid.IdentifierAuthority.Value[..6] != NT_AUTHORITY {
            return false;
        }
        let count = sid.SubAuthorityCount as usize;
        if count != parts.len() {
            return false;
        }
        // SubAuthority is a flexible array; read `count` entries.
        (0..count).all(|i| {
            let value = unsafe { *sid.SubAuthority.as_ptr().add(i) };
            value == parts[i]
        })
    }

    unsafe {
        let mut raw = HANDLE::default();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut raw).is_err() {
            return false;
        }
        let mut needed = 0u32;
        let _ = GetTokenInformation(raw, TokenGroups, None, 0, &mut needed);
        let mut buffer = vec![0u8; needed as usize];
        let ok = GetTokenInformation(
            raw,
            TokenGroups,
            Some(buffer.as_mut_ptr() as *mut _),
            needed,
            &mut needed,
        )
        .is_ok();
        let _ = CloseHandle(raw);
        if !ok || buffer.len() < std::mem::size_of::<TOKEN_GROUPS>() {
            return false;
        }
        let groups = &*(buffer.as_ptr() as *const TOKEN_GROUPS);
        let entries =
            std::slice::from_raw_parts(groups.Groups.as_ptr(), groups.GroupCount as usize);
        entries.iter().any(|entry| {
            if entry.Sid.is_invalid() {
                return false;
            }
            let sid = &*(entry.Sid.0 as *const windows::Win32::Security::SID);
            matches(sid, INTERACTIVE)
                || matches(sid, CONSOLE_LOGON)
                || matches(sid, SYSTEM)
                || matches(sid, SERVICE)
        })
    }
}

/// Returns whether the current process token is a network logon token
/// (`NT AUTHORITY\NETWORK`, S-1-5-2), which cannot capture the desktop.
pub fn is_network_logon() -> bool {
    use windows::Win32::Foundation::{CloseHandle, HANDLE};
    use windows::Win32::Security::{
        GetTokenInformation, TokenGroups, TOKEN_GROUPS, TOKEN_QUERY,
    };
    use windows::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};

    unsafe {
        let mut raw = HANDLE::default();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut raw).is_err() {
            return false;
        }
        let mut needed = 0u32;
        let _ = GetTokenInformation(raw, TokenGroups, None, 0, &mut needed);
        let mut buffer = vec![0u8; needed as usize];
        let ok = GetTokenInformation(
            raw,
            TokenGroups,
            Some(buffer.as_mut_ptr() as *mut _),
            needed,
            &mut needed,
        )
        .is_ok();
        let _ = CloseHandle(raw);
        if !ok || buffer.len() < std::mem::size_of::<TOKEN_GROUPS>() {
            return false;
        }
        let groups = &*(buffer.as_ptr() as *const TOKEN_GROUPS);
        let entries =
            std::slice::from_raw_parts(groups.Groups.as_ptr(), groups.GroupCount as usize);
        entries.iter().any(|entry| {
            if entry.Sid.is_invalid() {
                return false;
            }
            let sid = &*(entry.Sid.0 as *const windows::Win32::Security::SID);
            sid.Revision == 1
                && sid.IdentifierAuthority.Value[..6] == [0, 0, 0, 0, 0, 5]
                && sid.SubAuthorityCount == 1
                && *sid.SubAuthority.as_ptr() == 2
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use windows::Win32::Foundation::{E_ACCESSDENIED, E_HANDLE, E_INVALIDARG};
    use windows::Win32::Graphics::Dxgi::{
        DXGI_ERROR_ACCESS_LOST, DXGI_ERROR_NOT_CURRENTLY_AVAILABLE,
    };

    #[test]
    fn access_denied_maps_to_permission_denied() {
        let native = windows::core::Error::from_hresult(E_ACCESSDENIED);
        match map_error("wgc", "capture_screen", &native) {
            Error::PermissionDenied { operation, .. } => assert_eq!(operation, "capture_screen"),
            other => panic!("unexpected mapping: {other:?}"),
        }
    }

    #[test]
    fn access_lost_maps_to_device_lost() {
        let native = windows::core::Error::from_hresult(DXGI_ERROR_ACCESS_LOST);
        assert!(matches!(
            map_error("dxgi", "capture_screen", &native),
            Error::DeviceLost { .. }
        ));
        assert!(is_access_lost(&native));
    }

    #[test]
    fn wait_timeout_is_detected() {
        let native = windows::core::Error::from_hresult(
            windows::Win32::Graphics::Dxgi::DXGI_ERROR_WAIT_TIMEOUT,
        );
        assert!(is_wait_timeout(&native));
        assert!(!is_access_lost(&native));
    }

    #[test]
    fn invalid_argument_and_handles_map_to_their_categories() {
        let invalid = windows::core::Error::from_hresult(E_INVALIDARG);
        assert!(matches!(
            map_error("wgc", "capture_window", &invalid),
            Error::InvalidArgument { .. }
        ));

        let handle = windows::core::Error::from_hresult(E_HANDLE);
        assert!(matches!(
            map_error("wgc", "capture_window", &handle),
            Error::WindowNotFound { .. }
        ));
    }

    #[test]
    fn unavailable_duplication_maps_to_backend_unavailable() {
        let native = windows::core::Error::from_hresult(DXGI_ERROR_NOT_CURRENTLY_AVAILABLE);
        assert!(matches!(
            map_error("dxgi", "capture_screen", &native),
            Error::BackendUnavailable { .. }
        ));
    }
}
