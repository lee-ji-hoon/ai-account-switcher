//! 명령마다 맡은 일을 부르고 종료 코드를 정한다. 0 이 아니면 부른 셸이 옛 Python 으로 간다.

use std::ffi::OsString;
use std::process::ExitCode;

use crate::cli::{self, Command};
use crate::json;
use crate::prompt_hook;

const PLUGIN_MANIFEST: &str = include_str!("../../.claude-plugin/plugin.json");

pub fn run(args: impl IntoIterator<Item = OsString>) -> ExitCode {
    let done = match cli::parse(args) {
        Some(Command::Version) => {
            println!("switchboard {}", version());
            Ok(())
        }
        Some(Command::PromptHook) => prompt_hook::run(),
        None => Err("사용: switchboard --version | prompt-hook".to_string()),
    };
    match done {
        Ok(()) => ExitCode::SUCCESS,
        Err(reason) => {
            eprintln!("switchboard: {reason}");
            ExitCode::from(2)
        }
    }
}

fn version() -> String {
    json::parse(PLUGIN_MANIFEST)
        .ok()
        .and_then(|manifest| Some(manifest.get("version")?.as_str()?.to_string()))
        .expect("plugin.json 의 version")
}
