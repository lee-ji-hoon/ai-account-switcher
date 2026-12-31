"""
Account business logic: plan detection, duplicate checking, name generation
"""
import json
import os
import re
from datetime import datetime

from .config import ACCOUNTS_DIR
from .storage import load_index, update_index, update_profile_organization_name


def is_setup_token_account(acc):
    """claude setup-token 으로 등록한 계정인지. /login 정보(profile, credential 파일)가 없다."""
    return acc.get("authType") == "setup-token"


def estimate_plan(oauth_account):
    """oauthAccount 정보로 Plan 추정"""
    if not oauth_account:
        return "Unknown"

    has_extra = oauth_account.get("hasExtraUsageEnabled", False)
    org_role = oauth_account.get("organizationRole", "")
    org_name = oauth_account.get("organizationName", "")

    # Team plan: organization에 속하고 역할이 있는 경우
    if org_role in ("admin", "member", "developer", "membership_admin") and org_name and _is_real_org(org_name):
        return "Team"
    # Pro plan: 추가 사용량 활성화된 경우
    elif has_extra:
        return "Pro"
    # Free plan: 기본
    else:
        return "Free"


def _is_real_org(org_name):
    """개인 조직이 아닌 실제 Team/Organization인지 확인"""
    return bool(org_name) and "'s Organization" not in org_name


def detect_plan_from_credential(credential):
    """credential에서 Plan 자동 감지

    우선순위:
    1. subscriptionType 우선 (team/pro/max 구분에 정확)
    2. subscriptionType이 max인 경우에만 rateLimitTier로 Max5/Max20 세분화
    3. 기본값 → Free

    Note: Team Premium 좌석은 rateLimitTier가 "default_claude_max_5x"이지만
          subscriptionType은 "team"이므로 subscriptionType을 우선해야 함.
    """
    oauth = credential.get("claudeAiOauth", {})
    subscription_type = oauth.get("subscriptionType", "").lower()
    rate_limit_tier = oauth.get("rateLimitTier", "").lower()

    # subscriptionType 우선 (Team Premium이 rateLimitTier에 max_5x를 가질 수 있음)
    if "team" in subscription_type:
        return "Team"
    elif "max" in subscription_type:
        match = re.search(r'max[_\s-]?(\d+)', subscription_type)
        if match:
            num = int(match.group(1))
            return "Max20" if num >= 20 else "Max5"
        # subscriptionType에 숫자가 없으면 rateLimitTier로 세분화
        if "max_20" in rate_limit_tier or "max20" in rate_limit_tier:
            return "Max20"
        return "Max5"
    elif "pro" in subscription_type:
        return "Pro"

    # subscriptionType이 비어있거나 알 수 없으면 rateLimitTier fallback
    if "max_20" in rate_limit_tier or "max20" in rate_limit_tier:
        return "Max20"
    elif "max_5" in rate_limit_tier or "max5" in rate_limit_tier:
        return "Max5"

    return "Free"


def generate_account_name(oauth_account, email):
    """계정 이름 자동 생성

    우선순위:
    1. oauthAccount.displayName
    2. email의 username 부분
    3. "Account_{timestamp}" fallback
    """
    # displayName 시도
    display_name = oauth_account.get("displayName", "").strip()
    if display_name:
        return display_name

    # email username 시도
    if email and "@" in email:
        username = email.split("@")[0]
        if username:
            return username

    # timestamp fallback
    return f"Account_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


def generate_account_id(email, org_name=None, org_uuid=None):
    """email과 organization으로 고유 account_id 생성

    Team/Organization 계정은 org 이름을 suffix로 추가하여 동일 이메일 구분.
    동일 org 이름(case-insensitive)이지만 UUID가 다른 경우 UUID 앞 8자를 추가하여 충돌 방지.
    개인 계정은 email만 사용 (기존 호환).
    """
    base = email.split("@")[0].replace(".", "_").replace("+", "_").lower()
    if _is_real_org(org_name):
        org_suffix = re.sub(r'[^a-z0-9]', '_', org_name.lower()).strip('_')
        org_suffix = re.sub(r'_+', '_', org_suffix)
        candidate = f"{base}_{org_suffix}"
        if org_uuid and _has_id_conflict(candidate, org_uuid):
            org_suffix += f"_{org_uuid[:8]}"
        return f"{base}_{org_suffix}"
    return base


def _has_id_conflict(candidate_id, org_uuid):
    """동일 account_id가 이미 존재하면서 UUID가 다른 경우 충돌 감지"""
    index = load_index()
    for acc in index.get("accounts", []):
        if acc.get("id") == candidate_id:
            stored_uuid = acc.get("organizationUuid", "")
            if stored_uuid and stored_uuid != org_uuid:
                return True
    return False


def is_account_duplicate(email, org_uuid=None):
    """email + organizationUuid 기준 중복 계정 확인

    동일 이메일이라도 다른 Organization이면 별도 계정으로 취급.
    """
    index = load_index()
    for acc in index.get("accounts", []):
        if acc.get("email") != email:
            continue
        stored_org = acc.get("organizationUuid")
        if stored_org and org_uuid:
            if stored_org == org_uuid:
                return True
            continue
        if not stored_org and not org_uuid:
            return True
    return False


def stored_org_uuid(account):
    """저장 항목의 조직 UUID. 항목에 없으면 그 항목의 profile 파일에서 읽고, 둘 다 없으면 None."""
    if account.get("organizationUuid"):
        return account["organizationUuid"]
    try:
        profile = json.loads((ACCOUNTS_DIR / account["profileFile"]).read_text())
        return profile.get("organizationUuid") or None
    except (KeyError, OSError, ValueError, AttributeError):
        return None


def _is_owner(account, entry):
    """account 가 entry 와 같은 계정의 항목인지. 확실하지 않으면 False."""
    if account.get("email") != entry["email"]:
        return False
    stored_org, new_org = stored_org_uuid(account), entry.get("organizationUuid")
    if stored_org or not new_org:
        return stored_org == new_org
    # 조직 정보 없이 저장한 옛 항목. 팀 조직은 이름까지 같아야 같은 계정이다.
    stored_name, new_name = account.get("organizationName"), entry.get("organizationName")
    return stored_name == new_name if stored_name else not _is_real_org(new_name)


def register_account(entry, profile, credential, make_active=False, keep_name=False, keep_credential=False):
    """목록에 계정을 넣고 profile·credential 파일을 쓴다. entry["id"] 를 다른 계정이 쓰면 새 ID 를 만든다.

    Args:
        credential: None 이면 credential 파일을 쓰지 않는다.
        keep_name: 같은 계정의 항목이 있으면 그 이름을 두고, 조직까지 같으면 아무것도 하지 않는다.
        keep_credential: 같은 계정의 저장된 credential 파일을 덮지 않는다.

    Returns:
        저장한 항목. 아무것도 하지 않았으면 None.
    """
    with update_index() as index:
        account_id, number = entry["id"], 1
        while True:
            holders = [acc for acc in index["accounts"] if acc.get("id") == account_id]
            if all(_is_owner(acc, entry) for acc in holders):
                break
            number += 1
            account_id = f"{entry['id']}_{number}"
        existing = holders[0] if holders else None
        if existing and keep_name and existing.get("organizationUuid") == entry.get("organizationUuid"):
            return None

        saved = dict(entry, id=account_id, profileFile=f"profile_{account_id}.json",
                     credentialFile=f"credential_{account_id}.json")
        if existing:
            for key in ("createdAt", "profileFile", "credentialFile") + (("name",) if keep_name else ()):
                saved[key] = existing.get(key) or saved[key]

        _write_private(ACCOUNTS_DIR / saved["profileFile"], profile)
        credential_path = ACCOUNTS_DIR / saved["credentialFile"]
        is_new_token = credential is not None and not (existing and keep_credential and credential_path.exists())
        if is_new_token:
            _write_private(credential_path, credential)

        if existing:
            existing.update(saved)
            if is_new_token:
                lift_refresh_block(existing)
        else:
            index["accounts"].append(saved)
        if make_active:
            index["activeAccountId"] = account_id
    return saved


def lift_refresh_block(account):
    for key in ("refreshBlocked", "refreshBlockedAt", "refreshSoftBlock"):
        account.pop(key, None)


def _write_private(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    os.chmod(path, 0o600)


def is_same_account(acc, current_oauth):
    """저장된 계정(index entry)과 현재 oauthAccount가 동일한지 확인

    organizationUuid가 저장된 계정은 email + org로 비교.
    org 없는 계정은 현재 계정도 org가 없을 때만 매칭.
    """
    if is_setup_token_account(acc) or acc.get("email") != current_oauth.get("emailAddress", ""):
        return False
    stored_org = acc.get("organizationUuid")
    current_org = current_oauth.get("organizationUuid", "")
    if stored_org:
        return stored_org == current_org
    # 저장된 계정에 org 없으면, 현재 계정도 org 없어야 동일 계정
    return not current_org


def sync_organization_names(index, live_orgs):
    """팀 이름은 바뀔 수 있어, 같은 조직 UUID면 저장된 organizationName을 현재 이름으로 맞춘다.

    live_orgs: {account_id: {"uuid", "name"}} (profile API 결과). UUID가 다르면 다른 조직 토큰이라 무시한다.
    Returns: index 항목이 바뀌었으면 True (저장은 호출부가 한다)
    """
    changed = False
    for acc in index.get("accounts", []):
        live = live_orgs.get(acc.get("id"))
        stored_uuid = acc.get("organizationUuid")
        if not live or not stored_uuid or live["uuid"] != stored_uuid:
            continue
        if acc.get("organizationName") == live["name"]:
            continue
        acc["organizationName"] = live["name"]
        update_profile_organization_name(acc.get("profileFile"), live["name"])
        changed = True
    return changed


def get_org_info(oauth_account):
    """oauthAccount에서 organization 정보 추출

    Returns:
        tuple: (org_name, org_uuid) - 없으면 ("", "")
    """
    if not oauth_account:
        return "", ""
    return (
        oauth_account.get("organizationName", ""),
        oauth_account.get("organizationUuid", ""),
    )
