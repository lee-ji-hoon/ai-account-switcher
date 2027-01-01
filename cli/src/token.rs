//! 로그인 토큰의 만료 판정. 토큰 값은 있는지만 본다.

use crate::json::Value;
use crate::local_time::Now;
use crate::old_python::NeedsPython;

const MINUTE_MS: f64 = 60_000.0;
// Python datetime 이 담는 마지막 해의 끝.
const LAST_DATETIME_MS: f64 = 253_402_300_800_000.0;

/// credential 의 만료 시각(밀리초). 적혀 있지 않으면 None.
pub(crate) fn expires_at(credential: &Value) -> Result<Option<f64>, NeedsPython> {
    let Some(login) = login(credential)? else {
        return Ok(None);
    };
    match login.get("expiresAt") {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Number(digits)) => match digits.parse::<f64>() {
            Ok(0.0) => Ok(None),
            Ok(at) if at > 0.0 && at < LAST_DATETIME_MS => Ok(Some(at)),
            _ => Err(NeedsPython),
        },
        Some(_) => Err(NeedsPython),
    }
}

/// 파일에 저장해도 되는 credential 이면 그 만료 시각. Claude Code 가 갱신하는 동안에는 칸이 빠져 있을 수 있다.
pub(crate) fn usable_until(credential: &Value) -> Result<Option<f64>, NeedsPython> {
    let has_token = match login(credential)?.and_then(|login| login.get("accessToken")) {
        None | Some(Value::Null) => false,
        Some(Value::Text(token)) => !token.is_empty(),
        Some(_) => return Err(NeedsPython),
    };
    if has_token {
        expires_at(credential)
    } else {
        Ok(None)
    }
}

pub(crate) fn is_expiring_soon(expires_at: f64, now: &Now) -> bool {
    now.epoch_ms > expires_at - 60.0 * MINUTE_MS
}

pub(crate) fn is_expired(expires_at: f64, now: &Now) -> bool {
    now.epoch_ms > expires_at - 5.0 * MINUTE_MS
}

/// 갱신이 거절되어 잠시 다시 시도하지 않기로 한 계정인지.
pub(crate) fn is_soft_blocked(account: &Value, now: &Now) -> Result<bool, NeedsPython> {
    let block = match account.get("refreshSoftBlock") {
        None | Some(Value::Null) => return Ok(false),
        Some(block) => block,
    };
    let until = block
        .get("until")
        .and_then(Value::as_str)
        .ok_or(NeedsPython)?;
    if !is_iso_local(until) {
        return Err(NeedsPython);
    }
    // 같은 모양의 ISO 시각은 글자 순서가 시간 순서다.
    Ok(now.iso.as_str() < until)
}

fn is_iso_local(text: &str) -> bool {
    let shape = |digits: &str| {
        text.len() == digits.len()
            && text.bytes().zip(digits.bytes()).all(|(byte, expected)| {
                if expected == b'0' {
                    byte.is_ascii_digit()
                } else {
                    byte == expected
                }
            })
    };
    shape("0000-00-00T00:00:00") || shape("0000-00-00T00:00:00.000000")
}

fn login(credential: &Value) -> Result<Option<&Value>, NeedsPython> {
    match credential {
        Value::Object(_) => match credential.get("claudeAiOauth") {
            None => Ok(None),
            Some(login @ Value::Object(_)) => Ok(Some(login)),
            Some(_) => Err(NeedsPython),
        },
        _ => Err(NeedsPython),
    }
}

#[cfg(test)]
mod tests {
    use super::{NeedsPython, expires_at};
    use crate::json;

    #[test]
    fn only_times_python_can_hold_are_judged_here() {
        let read = |time: &str| {
            let credential = format!(r#"{{"claudeAiOauth": {{"expiresAt": {time}}}}}"#);
            expires_at(&json::parse(&credential).unwrap())
        };
        for absent in ["null", "0", "0.0"] {
            assert_eq!(read(absent), Ok(None), "{absent}");
        }
        assert_eq!(read("1800000000000.5"), Ok(Some(1_800_000_000_000.5)));
        for odd in [
            "-5",
            "253402300800000",
            "1e300",
            "NaN",
            "Infinity",
            "\"1800000000000\"",
            "true",
        ] {
            assert_eq!(read(odd), Err(NeedsPython), "{odd}");
        }
    }
}
