//! JSON 파일 읽기.

use std::path::Path;

use crate::json::{self, Value};

pub(crate) enum ReadError {
    /// 파일이 없거나 열 수 없다.
    Io,
    Syntax,
    /// 옛 판은 이 파일에서 다르게 움직인다(UTF-8 이 아니거나 이 판이 담지 못하는 글).
    Unsupported,
}

pub(crate) fn read(path: &Path) -> Result<Value, ReadError> {
    let bytes = std::fs::read(path).map_err(|_| ReadError::Io)?;
    let text = String::from_utf8(bytes).map_err(|_| ReadError::Unsupported)?;
    json::parse(&text).map_err(|error| match error {
        json::Error::Syntax => ReadError::Syntax,
        json::Error::Unsupported => ReadError::Unsupported,
    })
}
