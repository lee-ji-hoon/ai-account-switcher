"""
자동 전환: 설정과 기록을 파일에 두고, UserPromptSubmit 훅이 띄운 프로세스에서 판정하고 전환한다

어느 계정으로 옮길지는 auto_switch_rules.py 가 정한다. 기록과 알림에는 계정 ID, 이름, 사용률만 남긴다.
"""
import contextlib
import copy
import json
import os
import signal
import time
from concurrent.futures import ThreadPoolExecutor

from . import auto_switch_rules as rules
from . import setup_token_usage
from .account import is_same_account, is_setup_token_account
from .api import _fetch_usage_from_api
from .config import ACCOUNTS_DIR
from .keychain import get_keychain_credential, login_of
from .logger import log
from .owner import credential_matches_slot
from .provider_switch import LOGIN_CHANGED, switch_provider
from .setup_token import SetupTokenError, active_account, token_problem
from .shell_integration import claude_function_problem
from .storage import (
    IndexBusyError, _atomic_write, ensure_accounts_dir, get_current_account, load_index, update_index,
)
from .token import (
    RefreshError, TokenStatus, classify_refresh_error, is_token_expiring_soon, refresh_access_token,
    refresh_stored_credential,
)

SETTINGS_FILE = ACCOUNTS_DIR / "auto-switch.json"        # prompt-submit.sh 도 이 파일의 enabled를 본다
NOTICE_FILE = ACCOUNTS_DIR / ".auto-switch-notice.json"  # prompt-submit.sh 가 한 번 출력하고 지운다
STATE_FILE = ACCOUNTS_DIR / ".auto-switch-state.json"
LOCK_FILE = ACCOUNTS_DIR / ".auto-switch.lock"

CHECK_INTERVAL = 5 * 60
PAUSE_AFTER_FAILURE = 30 * 60
HISTORY_LENGTH = 20
RENEWAL_MARGIN_HOURS = 10 / 60
DEFAULTS = {"enabled": False, "fiveHour": 90, "sevenDay": 95, "accounts": {}}
DEFAULT_PRIORITY = 5

TOKEN_PROBLEMS = {
    TokenStatus.EXPIRED: "토큰 만료", TokenStatus.INVALID: "토큰 무효", TokenStatus.NO_TOKEN: "저장된 토큰 없음",
    TokenStatus.ERROR: "사용률 조회 실패",
}

LOGIN_NEEDED = "다시 로그인해야 함"
CHANGED_MEANWHILE = "판정하는 동안 설정이나 활성 계정이 바뀌어 전환하지 않았습니다"


class AutoSwitchError(Exception):
    """사람에게 그대로 보여 줄 수 있는 실패 이유."""


def _is_whole(lowest, highest):
    return lambda value: type(value) is int and lowest <= value <= highest


def _is_switch(value):
    return isinstance(value, bool)


IS_VALID = {
    "enabled": _is_switch, "use": _is_switch, "priority": _is_whole(1, 99),
    "fiveHour": _is_whole(0, 100), "sevenDay": _is_whole(0, 100),
}


def load_settings():
    """저장된 설정. 저장한 적이 없으면 기본값, 값을 믿을 수 없으면 AutoSwitchError."""
    try:
        saved = json.loads(SETTINGS_FILE.read_text())
    except FileNotFoundError:
        saved = {}
    except (OSError, ValueError):
        saved = None
    if not _are_valid(saved):
        raise AutoSwitchError("자동 전환 설정을 읽을 수 없습니다. 지우고 다시 설정하세요: %s" % SETTINGS_FILE)
    return dict(DEFAULTS, **saved)


def _are_valid(saved):
    accounts = saved.get("accounts", {}) if isinstance(saved, dict) else None
    if not isinstance(accounts, dict):
        return False
    return all(isinstance(values, dict)
               and all(IS_VALID[name](value) for name, value in values.items() if name in IS_VALID)
               for values in [saved] + list(accounts.values()))


def save_settings(settings):
    try:
        ensure_accounts_dir()
        _atomic_write(SETTINGS_FILE, json.dumps(settings, indent=2))
    except OSError:
        raise AutoSwitchError("자동 전환 설정을 저장하지 못했습니다")


def changed(settings, account_id, values):
    """values를 반영한 새 설정. account_id가 None이면 전체 설정이고, 값이 None이면 기본으로 되돌린다."""
    settings = copy.deepcopy(settings)
    target = settings["accounts"].setdefault(account_id, {}) if account_id else settings
    for name, value in values.items():
        target.pop(name, None)
        if value is not None:
            target[name] = value
    return dict(DEFAULTS, **settings)


def forget(account_id):
    """지운 계정의 설정을 없앤다. 같은 ID로 다시 등록한 계정이 이어받지 않게 한다."""
    with contextlib.suppress(AutoSwitchError):
        settings = load_settings()
        if settings["accounts"].pop(account_id, None) is not None:
            save_settings(settings)


def rule_for(account, settings):
    """이 계정에 적용되는 값. 따로 정하지 않은 한도는 전체 값이다."""
    # setup-token 전환은 이미 열린 세션을 옮기지 못해, 사람이 켰을 때만 쓴다.
    return dict({"use": not is_setup_token_account(account), "priority": DEFAULT_PRIORITY,
                 "fiveHour": settings["fiveHour"], "sevenDay": settings["sevenDay"]},
                **settings["accounts"].get(account["id"], {}))


def load_state():
    """마지막 판정과 전환 기록. 읽을 수 없으면 빈 기록이다."""
    try:
        state = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict):
        return {}
    if not isinstance(state.get("history", []), list):
        del state["history"]
    return state


def _save_state(state):
    _atomic_write(STATE_FILE, json.dumps(state, indent=2, ensure_ascii=False))


def _is_within(moment, seconds):
    return isinstance(moment, (int, float)) and 0 <= time.time() - moment < seconds


def paused_until(state):
    """전환에 실패해 멈춰 있으면 다시 시작하는 시각(epoch 초). 아니면 None."""
    failed_at = state.get("failedAt")
    return failed_at + PAUSE_AFTER_FAILURE if _is_within(failed_at, PAUSE_AFTER_FAILURE) else None


def active_accounts(index):
    """(활성 계정, 지금 /login 계정). 목록에 없으면 None. 활성 상태를 믿을 수 없으면 SetupTokenError."""
    current = get_current_account()
    login = next((account for account in index["accounts"] if is_same_account(account, current)), None)
    return active_account(index) or login, login


def read_usages(accounts, login):
    """계정 ID별 (사용량, 쓸 수 없는 이유). setup-token 계정은 저장된 값만 본다."""
    def read(account):
        try:
            return _setup_token_usage(account) if is_setup_token_account(account) else _login_usage(account, login)
        except Exception as error:
            log("WARN", "auto: [%s] 사용률 조회 예외 %s" % (account["id"], type(error).__name__))
            return {}, TOKEN_PROBLEMS[TokenStatus.ERROR]

    if not accounts:
        return {}
    with ThreadPoolExecutor(max_workers=min(len(accounts), 8)) as executor:
        return dict(zip([account["id"] for account in accounts], executor.map(read, accounts)))


def _setup_token_usage(account):
    record = setup_token_usage.stored(account["id"])
    if record is None or not _is_within(record["checkedAt"], setup_token_usage.BY_ITSELF):
        return {}, "30분 안에 확인한 사용량이 없음"
    if record["outcome"] not in (setup_token_usage.ANSWERED, setup_token_usage.LIMITED):
        return {}, setup_token_usage.OUTCOME_TEXT[record["outcome"]]
    return setup_token_usage.usage(record), token_problem(account["id"]) or claude_function_problem()


def _login_usage(account, login):
    from .commands.token_cmd import _is_soft_blocked

    if account is login:
        # 전환 도중에는 .claude.json과 Keychain이 잠깐 다른 계정이라, 주인을 확인한 그 토큰으로만 묻는다.
        credential = get_keychain_credential()
        if credential_matches_slot(credential, account) is not True:
            return {}, "로그인 토큰의 주인을 확인하지 못함"
        # 여기서 갱신하면 같은 토큰을 갱신하는 claude와 겹쳐 로그인이 풀릴 수 있다.
        usage, status = _fetch_usage_from_api(credential, include_token_status=True, _allow_refresh=False)
        return usage or {}, TOKEN_PROBLEMS.get(status)
    if _is_soft_blocked(account):
        return {}, TOKEN_PROBLEMS[TokenStatus.EXPIRED]
    credential = _stored_credential(account)
    if credential is None:
        return {}, TOKEN_PROBLEMS[TokenStatus.NO_TOKEN]
    usage, status = _fetch_usage_from_api(credential, include_token_status=True, _allow_refresh=False)
    if status == TokenStatus.EXPIRED:
        credential, problem = _renew(account, rejected_access_token=credential["claudeAiOauth"]["accessToken"])
        if problem:
            return {}, problem
        usage, status = _fetch_usage_from_api(credential, include_token_status=True, _allow_refresh=False)
    return usage or {}, TOKEN_PROBLEMS.get(status)


def _stored_credential(account):
    """계정 파일에 저장된 토큰. 읽을 수 없으면 None."""
    try:
        return json.loads((ACCOUNTS_DIR / (account.get("credentialFile") or "")).read_text())
    except (OSError, ValueError):
        return None


def _renew(account, **options):
    """저장된 토큰을 갱신하고 (쓸 수 있는 credential, 쓸 수 없는 이유)를 돌려준다. options는 refresh_stored_credential의 것이다."""
    credential, error = refresh_stored_credential(ACCOUNTS_DIR / account["credentialFile"], account["id"], **options)
    if error and error.startswith("permanent:"):
        return None, LOGIN_NEEDED
    if not credential or error not in (None, "skip:rotated"):
        return None, "토큰을 갱신하지 못함"
    return credential, None


def _skip_until_login(account_id):
    """다시 로그인해야 하는 계정으로 표시해, 토큰 갱신 훅과 다음 판정이 한동안 건너뛰게 한다."""
    from .commands.token_cmd import _set_soft_block

    # 갱신하는 동안 다른 프로세스가 쓴 값을 덮지 않도록 저장 직전에 다시 읽는다.
    try:
        with update_index() as index:
            for account in index["accounts"]:
                if account["id"] == account_id:
                    _set_soft_block(account, LOGIN_NEEDED)
    except IndexBusyError as error:
        log("WARN", str(error))


def to_rules(account, settings, reading):
    """판정 규칙에 넣을 값. reading은 read_usages의 한 항목이다."""
    rule, (usage, problem) = rule_for(account, settings), reading

    def window(name):
        resets_at = usage.get(name + "ResetAt")
        return rules.Window(usage.get(name), resets_at.timestamp() if resets_at else None, rule[name])

    return rules.Account(account["id"], rule["use"], rule["priority"], window("fiveHour"), window("sevenDay"), problem)


def run_detached():
    """prompt-submit.sh 가 띄운다. 훅이 시간 초과로 끝나도 전환을 중간에 멈추지 않는다."""
    with contextlib.suppress(PermissionError):
        os.setsid()
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(number, signal.SIG_IGN)
    run()


def run():
    """판정하고, 떠나야 하면 전환한다. 여러 세션이 함께 불러도 CHECK_INTERVAL마다 한 번만 한다."""
    with open(str(LOCK_FILE), "w") as lock:
        if not setup_token_usage._try_lock(lock):
            return
        state = load_state()
        if _is_within(state.get("checkedAt"), CHECK_INTERVAL) or paused_until(state):
            return
        try:
            settings = load_settings()
            if not settings["enabled"]:
                return
            _save_state(dict(state, checkedAt=int(time.time())))
            reason = _judge(settings, state)
        except (AutoSwitchError, SetupTokenError) as error:
            reason = str(error)
        except Exception as error:
            reason = "판정하지 못했습니다 (%s)" % type(error).__name__
        log("INFO", "auto: %s" % reason)
        _save_state(dict(state, checkedAt=int(time.time()), lastReason=reason))


def _judge(settings, state):
    """판정하고 전환한 뒤 이유를 돌려준다. 전환하거나 실패했으면 state에 기록한다."""
    from .commands.token_cmd import _cc_fleet_accounts

    index = load_index()
    active, login = active_accounts(index)
    if active is None:
        return "지금 로그인한 계정이 목록에 없습니다"
    if login:
        _report_mismatch(login, state)
    now = time.time()
    active_values = to_rules(active, settings, read_usages([active], login)[active["id"]])
    stay = rules.reason_to_stay(active_values, now)
    if stay:
        return stay
    if login and login["id"] in _cc_fleet_accounts():
        return "컨테이너가 토큰을 갱신하는 계정이 로그인되어 있어 전환하지 않습니다"

    # 그 사이에 사람이 로그인한 계정을 갱신하면 그 로그인의 토큰이 죽어, 갱신할 수 있는 단계마다 먼저 확인한다.
    if not _is_unchanged(settings, active, login):
        return CHANGED_MEANWHILE
    accounts = {account["id"]: account for account in index["accounts"]
                if account is not active and rule_for(account, settings)["use"]}
    if login and login["id"] in accounts:
        _renew_unused_login(login)
    others = {}
    for account_id, reading in read_usages(list(accounts.values()), login).items():
        if reading[1] == LOGIN_NEEDED:
            _skip_until_login(account_id)
        others[account_id] = to_rules(accounts[account_id], settings, reading)
    decision = rules.decide(active_values, list(others.values()), now)
    while decision.target:
        if not _is_unchanged(settings, active, login):
            return CHANGED_MEANWHILE
        target = accounts[decision.target]
        saved_login = None if is_setup_token_account(target) else _save_login(login, is_active=active is login)
        if _is_ready(target, login):
            break
        others.pop(decision.target)
        decision = rules.decide(active_values, list(others.values()), now)
    if decision.target is None:
        return decision.reason
    if not _is_unchanged(settings, active, login):
        return CHANGED_MEANWHILE
    return _switch(active, target, decision.reason, state, saved_login)


def _report_mismatch(login, state):
    """로그인한 계정과 Keychain의 토큰이 다른 계정인 상태가 다음 판정까지 이어지면 한 번 알린다."""
    is_matched = credential_matches_slot(get_keychain_credential(), login)
    if is_matched is None:
        return
    state["mismatches"] = 0 if is_matched else state.get("mismatches", 0) + 1
    if state["mismatches"] == 2:
        _announce("자동 전환이 멈춰 있습니다: 로그인한 계정(%s)과 Keychain의 토큰이 서로 다른 계정입니다. "
                  "claude에서 /login 으로 다시 로그인하세요" % login["name"])


def _is_ready(account, login):
    """전환하면 바로 쓸 수 있는 계정인지. 저장된 토큰을 갱신하고 주인을 확인한다."""
    if is_setup_token_account(account) or account is login:
        return True
    # 새로 갱신한 토큰이어야 다른 세션의 갱신 훅이 전환 뒤에 이 토큰을 다시 회전시키지 않는다.
    credential, problem = _renew(account, skip_fresh_check=True)
    if problem == LOGIN_NEEDED:
        _skip_until_login(account["id"])
    is_ready = credential is not None and credential_matches_slot(credential, account) is True
    if not is_ready:
        log("WARN", "auto: [%s] 토큰을 갱신하지 못했거나 주인이 달라 건너뜀" % account["id"])
    return is_ready


def _is_expired(credential):
    return bool(credential) and is_token_expiring_soon(credential, hours=0)


def _owns_expired(login, credential):
    """만료된 Keychain 토큰을 바꿔도 다른 계정의 토큰을 잃지 않는지."""
    is_owned = credential_matches_slot(credential, login)
    # 만료된 토큰은 주인을 물을 수 없지만, 계정 파일에 같은 토큰이 있으면 덮어써도 잃는 것이 없다.
    return login_of(credential) == login_of(_stored_credential(login)) if is_owned is None else is_owned


def _renew_unused_login(login):
    """활성이 setup-token인 동안 만료된 /login 토큰을 account list처럼 갱신해 Keychain과 계정 파일에 저장한다.

    갱신한 토큰을 저장하지 못했으면 AutoSwitchError.
    """
    from .commands.token_cmd import _is_soft_blocked, save_current_credential

    credential = get_keychain_credential()
    if not _is_expired(credential) or _is_soft_blocked(login) or not _owns_expired(login, credential):
        return
    renewed, error = refresh_access_token()
    if renewed is None:
        if classify_refresh_error(error) == RefreshError.PERMANENT:
            _skip_until_login(login["id"])
    elif error or not save_current_credential(login):
        raise AutoSwitchError("지금 로그인의 토큰을 갱신했지만 저장하지 못해 전환하지 않았습니다")


def _save_login(login, is_active):
    """덮어써도 잃는 것이 없게 지금 로그인을 파일에 저장하고 그 내용을 돌려준다. 로그인이 없으면 빈 dict.

    is_active는 이 로그인이 활성 계정인지다. 덮어쓰면 안 되면 AutoSwitchError.
    """
    from .commands.token_cmd import save_current_credential

    if login is None:
        if get_current_account().get("emailAddress"):
            raise AutoSwitchError("지금 로그인한 계정이 목록에 없어 전환하지 않았습니다")
        return {}
    credential = get_keychain_credential()
    # 활성이 setup-token이면 이 로그인을 갱신할 claude가 없을 수 있어, 이미 만료된 것을 기다리면 계속 멈춘다.
    is_abandoned = not is_active and _is_expired(credential)
    # claude가 갱신을 요청한 뒤에 바꾸면, 응답으로 온 이전 계정의 새 토큰이 새 로그인을 덮는다.
    if credential and not is_abandoned and is_token_expiring_soon(credential, hours=RENEWAL_MARGIN_HOURS):
        raise AutoSwitchError("지금 로그인한 토큰의 만료가 10분 안이거나 지나 전환하지 않았습니다")
    is_owned = _owns_expired(login, credential) if is_abandoned else credential_matches_slot(credential, login)
    if is_owned is not True or not save_current_credential(login):
        raise AutoSwitchError("지금 로그인의 최신 토큰을 저장하지 못해 전환하지 않았습니다")
    return credential


def _is_unchanged(settings, active, login):
    now_active, now_login = active_accounts(load_index())
    return load_settings() == settings and [
        account and account["id"] for account in (now_active, now_login)] == [
        account and account["id"] for account in (active, login)]


def _switch(active, target, reason, state, saved_login):
    result = switch_provider("claude", target["id"], expected_login=saved_login)
    if result.message == LOGIN_CHANGED:
        return result.message
    route = "%s → %s" % (active["name"], target["name"])
    if result.ok:
        state["history"] = (state.get("history", []) + [
            {"at": int(time.time()), "from": active["id"], "to": target["id"], "reason": reason}])[-HISTORY_LENGTH:]
        applies = ". 새로 실행하는 claude 부터 적용됩니다" if is_setup_token_account(target) else ""
        _announce("자동 전환: %s · %s%s. 기록: account auto" % (route, reason, applies))
        return "전환했습니다: %s → %s · %s" % (active["id"], target["id"], reason)
    state["failedAt"] = int(time.time())
    _announce("자동 전환 실패, 30분 동안 멈춤: %s · %s" % (route, result.message))
    return "전환 실패: %s → %s · %s" % (active["id"], target["id"], result.message)


def _announce(message):
    """다음 UserPromptSubmit 훅이 사용자 화면에 보일 한 줄을 남긴다."""
    with contextlib.suppress(OSError):
        _atomic_write(NOTICE_FILE, json.dumps({"systemMessage": message}, ensure_ascii=False))
