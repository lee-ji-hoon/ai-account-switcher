//! 네트워크 없이 끝낼 수 있는지 판정한다. 끝낼 수 있으면 남길 로그를, 아니면 [`NeedsPython`] 을 돌려준다.

#[cfg(test)]
mod tests;

use crate::account;
use crate::json::Value;
use crate::local_time::Now;
use crate::old_python::NeedsPython;
use crate::token;

type Read<T> = Result<Option<T>, NeedsPython>;

/// 판정하다가 필요할 때만 읽는 바깥 값.
pub(crate) struct Outside<'a> {
    pub(crate) leased: &'a [String],
    pub(crate) credential: &'a dyn Fn(&str) -> Read<Value>,
    pub(crate) keychain_login: &'a dyn Fn() -> Read<Value>,
}

pub(crate) fn check(
    index: &Value,
    login: Option<&Value>,
    now: &Now,
    outside: &Outside,
) -> Result<Vec<String>, NeedsPython> {
    let Some(Value::List(accounts)) = index.get("accounts") else {
        return Err(NeedsPython);
    };
    if accounts.is_empty() {
        return Ok(Vec::new());
    }
    let (current, others) = split_by_login(accounts, login)?;

    let mut skipped = Vec::new();
    for other in others {
        skipped.extend(check_stored(other, now, outside)?);
    }
    // Keychain 은 다른 이유로 옛 판에 넘기지 않을 때만 읽는다. 넘기면 옛 판이 다시 읽는다.
    let kept = current.map_or(Ok(None), |current| check_current(current, outside))?;

    let mut lines =
        vec!["--- PromptSubmit: cmd_refresh_expiring 시작 (기준: 1시간) ---".to_string()];
    lines.extend(kept);
    lines.extend(skipped);
    lines.push("cmd_refresh_expiring: 만료 임박 계정 없음".to_string());
    Ok(lines)
}

/// 지금 로그인한 계정과 나머지. 같은 로그인으로 저장된 항목이 여럿이면 첫 항목만 지금 계정이고, 나머지는 어느 쪽도 아니다.
fn split_by_login<'a>(
    accounts: &'a [Value],
    login: Option<&Value>,
) -> Result<(Option<&'a Value>, Vec<&'a Value>), NeedsPython> {
    let (mut current, mut others) = (None, Vec::new());
    for stored in accounts {
        if !matches!(stored, Value::Object(_)) {
            return Err(NeedsPython);
        }
        if login.map_or(Ok(false), |login| account::is_same(stored, login))? {
            current = current.or(Some(stored));
        } else {
            others.push(stored);
        }
    }
    Ok((current, others))
}

/// 저장된 계정 하나. 갱신할 때가 됐으면 옛 판에 넘긴다.
fn check_stored(stored: &Value, now: &Now, outside: &Outside) -> Read<String> {
    let Some(file_name) = account::text(stored, "credentialFile")? else {
        return Ok(None);
    };
    let Some(credential) = (outside.credential)(file_name)? else {
        return Ok(None);
    };
    let Some(expires_at) = token::expires_at(&credential)? else {
        return Ok(None);
    };
    if !token::is_expiring_soon(expires_at, now) {
        return Ok(None);
    }
    let id = account::text(stored, "id")?.ok_or(NeedsPython)?;
    if token::is_expired(expires_at, now) {
        return Ok(Some(format!(
            "[{id}] 이미 만료된 토큰 → PromptSubmit에서 스킵 (SessionStart 담당)"
        )));
    }
    if token::is_soft_blocked(stored, now)? {
        return Ok(Some(format!(
            "[{id}] soft-block 활성 → PromptSubmit에서 스킵"
        )));
    }
    Err(NeedsPython)
}

/// 지금 로그인한 계정. Keychain 의 토큰이 계정 파일의 것보다 새것이면 주인을 확인해 저장해야 하므로 옛 판에 넘긴다.
fn check_current(current: &Value, outside: &Outside) -> Read<String> {
    let id = account::text(current, "id")?;
    if let Some(id) = id.filter(|id| outside.leased.iter().any(|leased| leased == id)) {
        return Ok(Some(format!(
            "[{id}] cc-fleet 전용 → current Keychain 동기화 skip (single-owner)"
        )));
    }
    let in_keychain = (outside.keychain_login)()?
        .as_ref()
        .map_or(Ok(None), token::usable_until)?;
    let Some((in_keychain, file_name)) = in_keychain.zip(account::text(current, "credentialFile")?)
    else {
        return Ok(None);
    };
    let in_file = (outside.credential)(file_name)?
        .as_ref()
        .map_or(Ok(None), token::expires_at)?;
    if in_keychain > in_file.unwrap_or(0.0) {
        Err(NeedsPython)
    } else {
        Ok(None)
    }
}
