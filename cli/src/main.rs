use std::process::ExitCode;

fn main() -> ExitCode {
    switchboard::run::run(std::env::args_os().skip(1))
}
