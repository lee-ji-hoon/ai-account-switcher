//! 저장된 계정과 지금 로그인한 계정이 같은지 판정한다.

use crate::json::Value;
use crate::old_python::NeedsPython;

/// 저장된 계정의 글 칸. 없거나 null 이거나 비어 있으면 None.
pub(crate) fn text<'a>(account: &'a Value, name: &str) -> Result<Option<&'a str>, NeedsPython> {
    match account.get(name) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Text(text)) => Ok(Some(text.as_str()).filter(|text| !text.is_empty())),
        Some(_) => Err(NeedsPython),
    }
}

/// 이메일이 같고 조직까지 같아야 같은 계정이다. 한 이메일이 여러 조직에 속할 수 있다.
pub(crate) fn is_same(account: &Value, login: &Value) -> Result<bool, NeedsPython> {
    if account.get("authType").and_then(Value::as_str) == Some("setup-token") {
        return Ok(false);
    }
    let login_email = login_text(login, "emailAddress")?;
    let email = match account.get("email") {
        None | Some(Value::Null) => return Ok(false),
        Some(email) => email.as_str().ok_or(NeedsPython)?,
    };
    if email != login_email {
        return Ok(false);
    }
    let organization = login_text(login, "organizationUuid")?;
    Ok(text(account, "organizationUuid")?.unwrap_or("") == organization)
}

fn login_text<'a>(login: &'a Value, name: &str) -> Result<&'a str, NeedsPython> {
    login
        .get(name)
        .map_or(Ok(""), |value| value.as_str().ok_or(NeedsPython))
}
