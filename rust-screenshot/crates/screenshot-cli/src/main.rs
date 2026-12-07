//! Local diagnostic, capture, and benchmark CLI for the screenshot engine.
//!
//! The CLI is a thin, honest presentation layer: it calls the real Windows
//! backends, writes real frame data, and reports native failures with
//! remediation hints. It contains no mock capture path.
#![forbid(unsafe_code)]

mod args;
mod commands;
mod encode;
mod json;
mod output;

use args::{parse, Command, ParseOutcome};
use commands::{CommandError, Outcome};
use std::process::ExitCode;

fn report_error(error: &CommandError) {
    eprintln!("error: {}", error.message);
    if let Some(hint) = &error.hint {
        eprintln!("hint:  {hint}");
    }
}

fn run_command(command: Command) -> ExitCode {
    let is_benchmark = matches!(command, Command::Benchmark(_));
    let result = match command {
        Command::Info { json } => commands::info(json),
        Command::Monitors { json } => commands::monitors(json),
        Command::Windows { json, visible_only } => commands::windows(json, visible_only),
        Command::Capture(capture) => match capture.plan() {
            Ok(plan) => commands::capture(plan),
            Err(message) => Err(CommandError::new(message)),
        },
        Command::Benchmark(benchmark) => commands::benchmark(&benchmark),
        Command::Doctor { json } => commands::doctor(json),
    };
    match result {
        Ok(Outcome::Success) => ExitCode::SUCCESS,
        Ok(Outcome::Unhealthy) => {
            if is_benchmark {
                eprintln!("error: no backend completed the benchmark");
            }
            ExitCode::from(1)
        }
        Err(error) => {
            report_error(&error);
            ExitCode::from(1)
        }
    }
}

fn main() -> ExitCode {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    match parse(&arguments) {
        Ok(ParseOutcome::Run(cli)) => run_command(cli.command),
        Ok(ParseOutcome::Help(text)) => {
            print!("{text}");
            ExitCode::SUCCESS
        }
        Ok(ParseOutcome::Version) => {
            println!("screenshot-cli {}", env!("CARGO_PKG_VERSION"));
            ExitCode::SUCCESS
        }
        Err(error) => {
            eprintln!("error: {error}");
            eprintln!();
            eprint!("{}", args::USAGE);
            ExitCode::from(2)
        }
    }
}
