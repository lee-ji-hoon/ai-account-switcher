//! macOS Keychain 을 `security` 명령으로 읽는다. 읽은 값을 출력하거나 기록하지 않는다.

use std::process::Command;

use crate::json::{self, Value};
use crate::old_python::NeedsPython;

const LOGIN_SERVICE: &str = "Claude Code-credentials";

/// Claude Code 의 로그인. 없거나 읽지 못하면 None.
pub(crate) fn login() -> Result<Option<Value>, NeedsPython> {
    let user = std::env::var("USER")
        .ok()
        .filter(|user| !user.is_empty())
        .ok_or(NeedsPython)?;
    // 같은 이름의 항목에 MCP 로그인만 든 것이 따로 있어, 계정 이름까지 맞는 것을 먼저 본다.
    match read(&["-a", &user])? {
        Some(login) => Ok(Some(login)),
        None => read(&[]),
    }
}

fn read(account: &[&str]) -> Result<Option<Value>, NeedsPython> {
    let output = Command::new("security")
        .args(["find-generic-password", "-s", LOGIN_SERVICE])
        .args(account)
        .arg("-w")
        .output()
        .map_err(|_| NeedsPython)?;
    if !output.status.success() {
        return Ok(None);
    }
    let Some(text) = String::from_utf8(output.stdout)
        .ok()
        .and_then(|text| decode(text.trim()))
    else {
        return Ok(None);
    };
    match json::parse(&text) {
        Ok(item @ Value::Object(_)) => Ok(item.get("claudeAiOauth").is_some().then_some(item)),
        Err(json::Error::Syntax) => Ok(None),
        Ok(_) | Err(json::Error::Unsupported) => Err(NeedsPython),
    }
}

/// security 는 ASCII 로 찍을 수 없는 글자가 하나라도 있으면 값 전체를 16진수로 낸다.
fn decode(text: &str) -> Option<String> {
    if text.starts_with('{') {
        return Some(text.to_string());
    }
    let digits = text
        .chars()
        .map(|letter| letter.to_digit(16))
        .collect::<Option<Vec<u32>>>()?;
    let bytes = digits
        .chunks(2)
        .map(|pair| u8::try_from(pair[0] * 16 + pair.get(1)?).ok())
        .collect::<Option<Vec<u8>>>()?;
    String::from_utf8(bytes).ok()
}

#[cfg(test)]
mod tests {
    use super::decode;

    #[test]
    fn hex_output_is_decoded_and_other_text_is_refused() {
        assert_eq!(decode("{\"a\": 1}").as_deref(), Some("{\"a\": 1}"));
        assert_eq!(decode("7b22ed959c223a317d").as_deref(), Some("{\"한\":1}"));
        for broken in ["7b2", "zz", "ff", "비밀"] {
            assert_eq!(decode(broken), None, "{broken}");
        }
    }
}
