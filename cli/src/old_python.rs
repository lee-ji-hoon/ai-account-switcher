//! 아직 옮기지 않은 일을 옛 Python 판에 넘긴다. 모든 일을 옮기면 이 파일을 지운다.

use std::fs::File;
use std::path::PathBuf;
use std::process::{Command, Stdio};

/// 이 판이 옛 판과 똑같이 할 수 없는 입력이나 일. 아무것도 바꾸기 전에 돌려주고 옛 판이 처음부터 한다.
#[derive(Debug, PartialEq)]
pub(crate) struct NeedsPython;

pub(crate) struct OldPython {
    manager: PathBuf,
}

impl OldPython {
    /// 이 실행 파일이 든 플러그인 폴더(`bin/..`)의 옛 판.
    pub(crate) fn beside_this_program() -> Result<OldPython, String> {
        let program = std::env::current_exe().map_err(|error| error.to_string())?;
        let plugin = program
            .parent()
            .and_then(|bin| bin.parent())
            .ok_or("플러그인 폴더를 찾지 못했다")?;
        let plugin = plugin.canonicalize().map_err(|error| error.to_string())?;
        Ok(OldPython {
            manager: plugin.join("account_manager.py"),
        })
    }

    /// 끝날 때까지 기다린다. output 이 없으면 이 프로그램의 출력으로 내보낸다.
    pub(crate) fn refresh_expiring(&self, output: Option<File>) {
        let mut command = Command::new("python3");
        command
            .arg(&self.manager)
            .args(["refresh-expiring", "1"])
            .env_remove("CLAUDE_CONFIG_DIR");
        if let Some(output) = output {
            command.stdout(output);
        }
        if let Err(error) = command.status() {
            eprintln!("python3: {error}");
        }
    }

    /// 자동 전환 판정을 배경에서 시작하고 바로 돌아온다.
    pub(crate) fn start_auto_run(&self, errors: Option<File>) {
        // 셸의 배경 실행은 SIGINT 를 무시한다. 판정이 스스로 신호를 막기 전에 Ctrl-C 로 끊기지 않게 셸로 띄운다.
        let started = Command::new("/bin/sh")
            .args(["-c", r#""$@" &"#, "sh", "python3"])
            .arg(&self.manager)
            .arg("auto-run")
            .env_remove("CLAUDE_CONFIG_DIR")
            .stdin(Stdio::null())
            // 훅의 출력을 물려받으면 Claude Code 가 이 프로세스까지 기다린다.
            .stdout(Stdio::null())
            .stderr(errors.map_or_else(Stdio::null, Stdio::from))
            .status();
        if let Err(error) = started {
            eprintln!("sh: {error}");
        }
    }
}
