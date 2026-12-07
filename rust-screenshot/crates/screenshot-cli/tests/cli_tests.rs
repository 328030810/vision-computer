//! Offline CLI contract tests: help, version, and usage errors.
//!
//! These tests do not claim to capture. Real capture is verified by
//! `run_phase6_real_tests.ps1` with an interactive logon token and its results
//! are recorded in `results/phase6/`.

use std::process::Command;

fn cli(arguments: &[&str]) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_screenshot-cli"))
        .args(arguments)
        .output()
        .expect("screenshot-cli must run")
}

#[test]
fn help_lists_every_command() {
    let output = cli(&["--help"]);
    assert!(output.status.success());
    let text = String::from_utf8_lossy(&output.stdout);
    for command in ["info", "monitors", "windows", "capture", "benchmark", "doctor"] {
        assert!(text.contains(command), "help must mention {command}: {text}");
    }
}

#[test]
fn version_is_printed() {
    let output = cli(&["--version"]);
    assert!(output.status.success());
    let text = String::from_utf8_lossy(&output.stdout);
    assert!(text.contains(env!("CARGO_PKG_VERSION")), "{text}");
}

#[test]
fn command_help_is_specific() {
    let output = cli(&["capture", "--help"]);
    assert!(output.status.success());
    let text = String::from_utf8_lossy(&output.stdout);
    assert!(text.contains("--region"));
    assert!(text.contains("--monitor"));
    assert!(text.contains("--window"));
}

#[test]
fn unknown_command_is_a_usage_error() {
    let output = cli(&["frobnicate"]);
    assert_eq!(output.status.code(), Some(2));
    let text = String::from_utf8_lossy(&output.stderr);
    assert!(text.contains("unknown command"), "{text}");
}

#[test]
fn invalid_region_is_rejected_before_capture() {
    let output = cli(&["capture", "--region", "1,2,3"]);
    assert_eq!(output.status.code(), Some(2));
    let text = String::from_utf8_lossy(&output.stderr);
    assert!(text.contains("x,y,width,height"), "{text}");
}

#[test]
fn conflicting_targets_are_rejected() {
    let output = cli(&[
        "capture",
        "--monitor",
        "primary",
        "--window",
        "Notepad",
    ]);
    assert_eq!(output.status.code(), Some(2));
    let text = String::from_utf8_lossy(&output.stderr);
    assert!(text.contains("cannot be used together"), "{text}");
}

#[test]
fn conflicting_format_and_extension_are_rejected() {
    let output = cli(&[
        "capture",
        "--output",
        "shot.png",
        "--format",
        "bmp",
    ]);
    assert_eq!(output.status.code(), Some(2));
    let text = String::from_utf8_lossy(&output.stderr);
    assert!(text.contains("conflicts"), "{text}");
}
