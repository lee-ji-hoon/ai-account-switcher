//! 토큰 갱신 로그. 쓰지 못해도 하던 일을 멈추지 않는다.

use std::fs::{self, File, OpenOptions, Permissions};
use std::io::{self, Write};
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

use crate::local_time;

const MAX_BYTES: u64 = 512 * 1024;

pub(crate) struct LogFile {
    path: PathBuf,
}

impl LogFile {
    pub(crate) fn new(accounts: &Path) -> LogFile {
        LogFile {
            path: accounts.join("logs/token-refresh.log"),
        }
    }

    pub(crate) fn info(&self, message: &str) {
        let line = format!("[{}] INFO  {message}\n", local_time::log_stamp());
        let _ = self.append(&line);
    }

    /// 다른 프로세스의 출력을 이어 적을 때 쓴다.
    pub(crate) fn open(&self) -> io::Result<File> {
        if let Some(folder) = self.path.parent() {
            fs::create_dir_all(folder)?;
        }
        OpenOptions::new()
            .append(true)
            .create(true)
            .mode(0o600)
            .open(&self.path)
    }

    fn append(&self, line: &str) -> io::Result<()> {
        if let Ok(log) = fs::metadata(&self.path) {
            // 파일은 훅 스크립트의 `2>>` 가 먼저 만들 수 있고, 그때는 다른 사용자도 읽을 수 있다.
            fs::set_permissions(&self.path, Permissions::from_mode(0o600))?;
            if log.len() > MAX_BYTES {
                fs::rename(&self.path, self.path.with_extension("log.1"))?;
            }
        }
        self.open()?.write_all(line.as_bytes())
    }
}
