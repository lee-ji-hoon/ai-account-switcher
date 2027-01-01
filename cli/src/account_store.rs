//! `~/.claude/accounts` 의 계정 목록과 계정별 토큰 파일, `~/.claude.json` 의 지금 로그인을 읽는다.

use std::path::{Path, PathBuf};

use crate::json::Value;
use crate::json_file::{self, ReadError};
use crate::old_python::NeedsPython;

pub(crate) struct AccountStore {
    home: PathBuf,
}

impl AccountStore {
    pub(crate) fn new(home: &Path) -> AccountStore {
        AccountStore {
            home: home.to_path_buf(),
        }
    }

    pub(crate) fn folder(&self) -> PathBuf {
        self.home.join(".claude/accounts")
    }

    /// 없거나 깨진 목록은 옛 판이 새로 만든다.
    pub(crate) fn index(&self) -> Result<Value, NeedsPython> {
        json_file::read(&self.folder().join("index.json")).map_err(|_| NeedsPython)
    }

    /// 계정의 토큰 파일. 없거나 읽을 수 없거나 깨졌으면 None.
    pub(crate) fn credential(&self, file_name: &str) -> Result<Option<Value>, NeedsPython> {
        match json_file::read(&self.folder().join(file_name)) {
            Ok(credential) => Ok(Some(credential)),
            Err(ReadError::Io | ReadError::Syntax) => Ok(None),
            Err(ReadError::Unsupported) => Err(NeedsPython),
        }
    }

    /// 지금 로그인한 계정. 로그아웃 상태면 None.
    pub(crate) fn login(&self) -> Result<Option<Value>, NeedsPython> {
        let path = self.home.join(".claude.json");
        if !path.exists() {
            return Ok(None);
        }
        let Ok(settings @ Value::Object(_)) = json_file::read(&path) else {
            return Err(NeedsPython);
        };
        match settings.get("oauthAccount") {
            None | Some(Value::Null) => Ok(None),
            Some(Value::Object(fields)) if fields.is_empty() => Ok(None),
            Some(login @ Value::Object(_)) => Ok(Some(login.clone())),
            Some(_) => Err(NeedsPython),
        }
    }
}
