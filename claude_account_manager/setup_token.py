"""
setup-token 계정: claude setup-token 으로 만든 1년짜리 토큰의 저장, 활성 상태, 실행 환경

/login 의 oauthAccount와 Claude Code Keychain 항목은 읽지도 쓰지도 않는다. 토큰은 전용 Keychain
항목에만 두고, claude를 띄울 때 CLAUDE_CODE_OAUTH_TOKEN 으로 넘긴다.
"""
import hashlib
import json
import re
import subprocess
from datetime import date

from .account import is_setup_token_account
from .config import ACCOUNTS_DIR
from .storage import _atomic_write, ensure_accounts_dir, load_index

KEYCHAIN_SERVICE = "Switchboard-claude-setup-token"
KEYCHAIN_NOT_FOUND = 44  # errSecItemNotFound 일 때 security 의 종료 코드
ACTIVE_FILE = ACCOUNTS_DIR / "active-setup-token.json"  # shell_integration.py 의 claude 함수도 이 경로를 본다
TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
MARK_ENV = "SWITCHBOARD_SETUP_TOKEN_MARK"
STRONGER_CREDENTIAL_ENVS = (
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
    "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY",
)

# security -i 의 명령 한 줄에 그대로 들어가므로 공백, 따옴표, 줄바꿈이 없어야 한다.
_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{20,1024}")
_ACCOUNT_ID = re.compile(r"setup-token-[a-z0-9_]{1,64}")


class SetupTokenError(Exception):
    """사람에게 그대로 보여 줄 수 있는 실패 이유. 토큰을 담지 않는다."""


def is_token(value):
    return bool(_TOKEN.fullmatch(value))


def new_account_id(name, taken):
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40] or "account"
    candidate, number = "setup-token-" + slug, 2
    while candidate in taken:
        candidate, number = "setup-token-%s_%d" % (slug, number), number + 1
    return candidate


def one_year_after(day):
    try:
        return day.replace(year=day.year + 1)
    except ValueError:
        return day.replace(year=day.year + 1, day=28)


def expiry_text(account):
    """만료일과 남은 날. 등록일로 짐작한 날짜면 추정이라고 쓴다."""
    expires_on = account["tokenExpiresOn"]
    days = (date.fromisoformat(expires_on) - date.today()).days
    remaining = "%d일 남음" % days if days >= 0 else "지남"
    estimated = "추정, " if account["tokenExpiryEstimated"] else ""
    return "%s 만료 (%s%s)" % (expires_on, estimated, remaining)


def is_past_expiry(account):
    return date.fromisoformat(account["tokenExpiresOn"]) < date.today()


def _run_security(args, stdin_text=""):
    try:
        return subprocess.run(["security"] + args, input=stdin_text, capture_output=True, text=True)
    except OSError:
        raise SetupTokenError("security 명령을 실행하지 못해 Keychain을 쓸 수 없습니다")


def store_token(account_id, token):
    """전용 Keychain 항목에 토큰을 쓰고 되읽어 확인한다. 저장됐으면 True."""
    if not _ACCOUNT_ID.fullmatch(account_id) or not is_token(token):
        raise SetupTokenError("토큰이나 계정 ID 형식이 올바르지 않습니다")
    # -w 인자는 ps에 보이므로 명령을 표준입력으로 준다. security -i 는 실패해도 0으로 끝날 수 있다.
    _run_security(["-i"], "add-generic-password -U -s %s -a %s -w %s\n" % (KEYCHAIN_SERVICE, account_id, token))
    try:
        return read_token(account_id) == token
    except SetupTokenError:
        return False


def find_token(account_id):
    """Keychain 항목의 값 그대로. 항목이 없으면 None, 읽지 못하면 SetupTokenError."""
    result = _run_security(["find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account_id, "-w"])
    if result.returncode == KEYCHAIN_NOT_FOUND:
        return None
    if result.returncode != 0:
        raise SetupTokenError(
            "Keychain에서 토큰을 읽지 못했습니다 (security 종료 코드 %d). Keychain이 잠겨 있는지 확인하세요"
            % result.returncode)
    return result.stdout.strip()


def read_token(account_id):
    token = find_token(account_id)
    if token is None:
        raise SetupTokenError("Keychain에 이 계정의 토큰이 없습니다. account add 로 다시 등록하세요")
    if not is_token(token):
        raise SetupTokenError("Keychain에 저장된 값이 토큰 형식이 아닙니다. account add 로 다시 등록하세요")
    return token


def restore_token(account_id, previous):
    """등록이 실패했을 때 Keychain을 저장 전으로 되돌린다. 전에 쓸 수 있는 토큰이 없었으면 항목을 지운다."""
    if previous is not None and is_token(previous):
        return store_token(account_id, previous)
    return _delete_token(account_id).returncode in (0, KEYCHAIN_NOT_FOUND)


def _delete_token(account_id):
    return _run_security(["delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account_id])


def token_problem(account_id):
    """토큰을 읽을 수 없는 이유. 읽을 수 있으면 None."""
    try:
        read_token(account_id)
    except SetupTokenError as error:
        return str(error)
    return None


def activate(account_id):
    """이 계정을 활성으로 기록한다. 토큰을 읽을 수 없으면 기록하지 않는다."""
    read_token(account_id)
    try:
        ensure_accounts_dir()
        _atomic_write(ACTIVE_FILE, json.dumps({"accountId": account_id}))
    except OSError:
        raise SetupTokenError("활성 상태를 저장하지 못했습니다")


def deactivate():
    """활성 상태를 지운다. 지울 것이 있었으면 True. 지우지 못하면 OSError."""
    try:
        ACTIVE_FILE.unlink()
        return True
    except FileNotFoundError:
        return False


def _active_account_id():
    account_id = None
    try:
        account_id = json.loads(ACTIVE_FILE.read_text())["accountId"]
    except FileNotFoundError:
        if not any(path.is_symlink() and not path.exists() for path in (ACCOUNTS_DIR, ACTIVE_FILE)):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if not isinstance(account_id, str):
        raise SetupTokenError("활성 setup-token 상태를 읽을 수 없습니다. account switch 로 계정을 다시 고르세요")
    return account_id


def active_account(index=None):
    """활성 setup-token 계정의 index 항목. 활성 계정이 없으면 None, 상태를 믿을 수 없으면 SetupTokenError."""
    account_id = _active_account_id()
    if account_id is None:
        return None
    for account in (index or load_index())["accounts"]:
        if account["id"] == account_id and is_setup_token_account(account):
            return account
    raise SetupTokenError("활성 setup-token 계정이 목록에 없습니다. account switch 로 계정을 다시 고르세요")


def forget(account_id):
    """Keychain의 토큰과, 이 계정이 활성이면 활성 상태까지 지운다. 활성이었으면 True."""
    is_active = _active_account_id() == account_id
    result = _delete_token(account_id)
    if result.returncode not in (0, KEYCHAIN_NOT_FOUND):
        raise SetupTokenError("Keychain에서 토큰을 지우지 못했습니다 (security 종료 코드 %d)" % result.returncode)
    if is_active:
        try:
            deactivate()
        except OSError:
            raise SetupTokenError("토큰은 지웠지만 활성 상태를 지우지 못했습니다")
    return is_active


def _mark(token):
    return hashlib.sha256(token.encode()).hexdigest()


def launch_changes(environ):
    """claude를 띄우기 전에 바꿀 환경변수와 사람에게 알릴 문구.

    Returns:
        ({이름: 새 값 또는 None(제거)}, [문구]). 활성 계정을 적용할 수 없으면 SetupTokenError이고,
        호출부는 다른 계정으로 실행하지 말고 멈춰야 한다.
    """
    changes, user_token = {}, environ.get(TOKEN_ENV)
    if environ.get(MARK_ENV):
        changes[MARK_ENV] = None
        if user_token and _mark(user_token) == environ[MARK_ENV]:
            changes[TOKEN_ENV] = user_token = None

    if environ.get("CLAUDE_CONFIG_DIR"):
        return changes, []
    account = active_account()
    if account is None:
        return changes, []
    if user_token:
        return changes, ["이미 설정된 %s 으로 실행합니다. 활성 setup-token 계정(%s)은 쓰지 않습니다"
                         % (TOKEN_ENV, account["name"])]

    token = read_token(account["id"])
    changes.update({TOKEN_ENV: token, MARK_ENV: _mark(token)})
    notices = []
    stronger = [name for name in STRONGER_CREDENTIAL_ENVS if environ.get(name)]
    if stronger:
        notices.append("setup-token보다 우선하는 인증 변수가 있습니다: %s" % ", ".join(stronger))
    if is_past_expiry(account):
        notices.append("setup-token %s. 인증 오류가 나면 account add 로 새 토큰을 등록하세요"
                       % expiry_text(account))
    return changes, notices
