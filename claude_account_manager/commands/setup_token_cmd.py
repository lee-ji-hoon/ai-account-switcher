"""
setup-token 계정 명령: 등록, 전환, claude 실행 환경, 화면 표시
"""
import getpass
import os
import shlex
import stat
import sys
import warnings
from datetime import date, datetime, timezone
from pathlib import Path

from .. import setup_token, setup_token_usage
from ..account import (
    _is_real_org, detect_plan_from_credential, generate_account_name, is_same_account, is_setup_token_account,
)
from ..keychain import get_keychain_credential
from ..owner import credential_matches_identity
from ..setup_token import SetupTokenError
from ..shell_integration import claude_function_problem
from ..storage import get_current_account, load_index, update_index
from ..ui import c, claude_usage_rows, Colors, make_progress_bar

PLANS = ("Pro", "Team", "Max5", "Max20")
TOKEN_PREFIX = "sk-ant-"
KNOWN_TOKEN_LENGTH = 108  # 2026-12 에 발급된 토큰의 길이. 문서에 없는 값이라 다르면 거절하지 않고 알리기만 한다.


def register_setup_token(name):
    """claude setup-token 으로 만든 토큰을 계정으로 등록한다. 이미 등록한 계정이면 토큰과 만료일만 바꾼다."""
    try:
        return _register(name)
    except (EOFError, KeyboardInterrupt):
        print()
        print("취소됨")
    except SetupTokenError as error:
        print(c(Colors.RED, f"  {error}"))
    return False


def _register(name):
    print()
    print(c(Colors.BOLD, "  setup-token 계정 등록"))
    print(c(Colors.DIM, "  다른 터미널에서 command claude setup-token 으로 만든 토큰을 준비하세요. 토큰은 마지막에 화면에 보이지 않게 받습니다."))
    index = load_index()
    login_account = _choose_login_account(index)
    name = name or (login_account["name"] if login_account else _ask("계정 이름"))
    if not name:
        raise SetupTokenError("이름이 필요합니다")

    account = _find_registered(index, name, login_account)
    if account:
        print(f"  이미 등록한 계정입니다: {account['id']}. 토큰과 만료일만 바꿉니다.")
        details = {}
    elif login_account:
        details = {"name": name, "emailLabel": login_account["email"], "plan": login_account.get("plan", "?")}
        details.update({key: login_account.get(key, "") for key in ("organizationName", "organizationUuid")})
    else:
        details = {"name": name, "emailLabel": _ask("이메일 (선택, Enter로 건너뜀)"), "plan": _ask_plan()}
    details.update(_ask_expiry())
    token = _ask_token()
    record = _check_token(token)
    is_checked = record["outcome"] == setup_token_usage.ANSWERED

    summary = dict(account or {}, **details)
    print(f"  {summary['name']} [{summary['plan']}] {_owner_text(summary)}")
    print(f"  토큰 {len(token)}자 · {setup_token.expiry_text(summary)}")
    if login_account:
        print(c(Colors.DIM, "  토큰으로는 계정을 확인할 수 없어 고른 계정의 정보를 씁니다."))
    if not token.startswith("sk-ant-oat") or len(token) != KNOWN_TOKEN_LENGTH:
        print(c(Colors.YELLOW, f"  확인된 setup-token(sk-ant-oat로 시작하는 {KNOWN_TOKEN_LENGTH}자)과 모양이 다릅니다. "
                               "두 줄로 나뉘어 붙어 잘렸는지 확인하세요."))
    question = "저장할까요? [Y/n]" if is_checked else "확인하지 못한 토큰입니다. 그래도 저장할까요? [y/N]"
    if (_ask(question).lower() or ("y" if is_checked else "n")) not in ("y", "yes"):
        print("취소됨")
        return False

    # 입력하는 동안 다른 프로세스가 index를 바꿨을 수 있어 다시 읽는다.
    index = load_index()
    account = _find_registered(index, name, login_account)
    is_new = account is None
    if is_new:
        # email이 현재 로그인과 같으면 훅이 /login 계정으로 보고 그 토큰을 이 항목에 저장한다.
        # 열려 있는 세션은 옛 버전 훅을 계속 쓰므로 email은 비우고 emailLabel에 둔다.
        account = dict(
            summary, id=setup_token.new_account_id(name, {acc["id"] for acc in index["accounts"]}),
            email="", authType="setup-token", createdAt=datetime.now().isoformat())
    account.update(details)
    _save(account, is_new, details, token)
    setup_token_usage.store(account["id"], record)

    print(c(Colors.GREEN, f"  저장 완료: {account['id']}"))
    number = [acc["id"] for acc in load_index()["accounts"]].index(account["id"]) + 1
    print(c(Colors.DIM, f"  사용하려면 새 터미널에서: account switch {number} (이름이나 ID 도 됩니다)"))
    print()
    return True


def _choose_login_account(index):
    """이 토큰을 만든 /login 계정. 고를 계정이 없거나 직접 입력을 고르면 None."""
    current = get_current_account()
    choices = [acc for acc in index["accounts"] if not is_setup_token_account(acc)]
    default = next((number for number, acc in enumerate(choices, 1) if is_same_account(acc, current)), None)
    if default is None and current.get("emailAddress"):
        credential = get_keychain_credential()
        is_current = credential_matches_identity(
            credential, current["emailAddress"], current.get("accountUuid", ""), current.get("organizationUuid", ""))
        choices.append({
            "name": generate_account_name(current, current["emailAddress"]), "email": current["emailAddress"],
            "plan": detect_plan_from_credential(credential) if is_current else "?",
            "organizationName": current.get("organizationName", ""),
            "organizationUuid": current.get("organizationUuid", ""),
        })
        default = len(choices)
    if not choices:
        return None

    print()
    print(c(Colors.BOLD, "  어느 계정의 토큰인가요?"))
    for number, acc in enumerate(choices, 1):
        logged_in = c(Colors.GREEN, " (지금 로그인)") if number == default else ""
        print(f"  [{number}] {acc['name']} [{acc.get('plan', '?')}] {c(Colors.DIM, _owner_text(acc))}{logged_in}")
    print(f"  [{len(choices) + 1}] 목록에 없음, 직접 입력")
    number = _ask_number("계정 번호", len(choices) + 1, default)
    return choices[number - 1] if number <= len(choices) else None


def _owner_text(account):
    organization = account.get("organizationName", "")
    return " ".join(filter(None, [
        account.get("emailLabel") or account.get("email"), f"@{organization}" if _is_real_org(organization) else ""]))


def _find_registered(index, name, login_account):
    """이미 등록한 같은 계정. /login 계정을 골랐으면 이메일과 조직으로, 직접 입력했으면 이름으로 찾는다."""
    for acc in filter(is_setup_token_account, index["accounts"]):
        if login_account is None:
            is_same = acc["name"] == name and "organizationUuid" not in acc
        else:
            is_same = (acc["emailLabel"], acc.get("organizationUuid")) == (
                login_account["email"], login_account.get("organizationUuid", ""))
        if is_same:
            return acc
    return None


def _save(account, is_new, details, token):
    """Keychain과 계정 목록에 함께 저장한다. 한쪽이라도 실패하면 Keychain을 되돌리고 SetupTokenError."""
    account_id = account["id"]
    previous = setup_token.find_token(account_id)
    problem = None
    try:
        if setup_token.store_token(account_id, token):
            _save_entry(account, is_new, details)
        else:
            problem = "Keychain에 토큰을 저장하지 못해 등록하지 않았습니다. Keychain이 잠겨 있는지 확인하세요"
    except (Exception, KeyboardInterrupt) as error:
        problem = f"저장을 마치지 못해 등록하지 않았습니다 ({str(error) or type(error).__name__})"
    if problem:
        if not setup_token.restore_token(account_id, previous):
            problem += f". Keychain 항목 {account_id} 도 되돌리지 못했습니다"
        raise SetupTokenError(problem)


def _save_entry(account, is_new, details):
    with update_index() as index:
        saved = next((acc for acc in index["accounts"] if acc["id"] == account["id"]), None)
        if is_new and saved is None:
            index["accounts"].append(account)
        elif not is_new and saved is not None:
            saved.update(details)
        else:
            raise SetupTokenError("그 사이 계정 목록이 바뀌었습니다. 다시 등록하세요")


def _ask(prompt):
    value = input(f"  {prompt}: ").strip()
    if TOKEN_PREFIX in value:
        raise SetupTokenError("토큰은 마지막 숨김 입력에만 넣습니다. 방금 값은 화면에 보였으니 새 토큰을 발급해 쓰세요")
    return value


def _ask_number(prompt, count, default=None):
    while True:
        answer = _ask(f"{prompt} (기본: {default})" if default else prompt) or str(default)
        if answer in [str(number) for number in range(1, count + 1)]:
            return int(answer)
        print(f"  1부터 {count}까지의 번호를 입력하세요.")


def _ask_plan():
    print("  " + "  ".join(f"[{number}] {plan}" for number, plan in enumerate(PLANS, 1)))
    return PLANS[_ask_number("플랜 번호", len(PLANS)) - 1]


def _ask_expiry():
    default = setup_token.one_year_after(date.today()).isoformat()
    while True:
        value = _ask(f"만료일 YYYY-MM-DD (Enter: {default}, 추정)")
        if not value:
            return {"tokenExpiresOn": default, "tokenExpiryEstimated": True}
        try:
            expires_on = datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError:
            expires_on = date.min
        if expires_on > date.today():
            return {"tokenExpiresOn": expires_on.isoformat(), "tokenExpiryEstimated": False}
        print("  오늘보다 뒤인 날짜를 YYYY-MM-DD로 입력하세요.")


def _ask_token():
    with warnings.catch_warnings():
        # getpass는 화면 표시를 끌 수 없으면 경고만 하고 보이는 입력으로 넘어간다.
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            token = getpass.getpass("  토큰 (화면에 보이지 않음, 한 줄로): ").strip()
        except getpass.GetPassWarning:
            raise SetupTokenError("이 터미널에서는 숨김 입력을 할 수 없습니다")
        except UnicodeDecodeError:
            token = ""
    if not setup_token.is_token(token) or token.startswith(("sk-ant-api", "sk-ant-ort")):
        raise SetupTokenError("setup-token 형식이 아닙니다. claude setup-token 이 출력한 값을 줄바꿈 없이 넣으세요")
    return token


def _check_token(token):
    """저장하기 전에 이 토큰으로 claude에 물어본다. 거절되면 SetupTokenError."""
    print(c(Colors.DIM, f"  claude 에 짧은 질문을 보내 토큰을 확인합니다 (최대 {setup_token_usage.ANSWER_TIMEOUT}초)."))
    record = setup_token_usage.ask_claude(token)
    if record["outcome"] == setup_token_usage.REFUSED:
        raise SetupTokenError("claude 가 이 토큰을 거절해 저장하지 않았습니다. claude setup-token 으로 새로 만들어 등록하세요")
    is_checked = record["outcome"] == setup_token_usage.ANSWERED
    print(c(Colors.GREEN if is_checked else Colors.YELLOW, f"  {setup_token_usage.OUTCOME_TEXT[record['outcome']]}"))
    return record


def activate_setup_token(account):
    """switch에서 setup-token 계정을 골랐을 때. /login 계정의 저장소는 건드리지 않는다."""
    try:
        setup_token.activate(account["id"])
    except SetupTokenError as error:
        print(c(Colors.RED, f"  전환하지 않았습니다: {error}"))
        return False
    print()
    print(c(Colors.GREEN, f"  계정 전환 완료: {account['name']} [{account.get('plan', '?')}] setup-token"))
    print(c(Colors.DIM, "  " + "─" * 40))
    print(f"  {setup_token.expiry_text(account)}")
    if not print_claude_function_problem():
        print(c(Colors.YELLOW, "  새 터미널에서 실행하는 claude 와 account launch 부터 적용됩니다."))
    print(c(Colors.DIM, "  적용되지 않는 실행: command claude 나 절대경로로 부르는 함수·스크립트, IDE, CLAUDE_CONFIG_DIR 를 쓰는 세션,"))
    print(c(Colors.DIM, "  셸 설정 파일에서 나중에 직접 정의한 claude 함수. account launch 는 CLAUDE_CONFIG_DIR 를 지우고 이 계정으로 실행합니다."))
    print()
    return True


def print_claude_function_problem():
    """새 터미널의 claude가 활성 setup-token 계정을 따르지 못하면 할 일을 알린다. 알렸으면 True."""
    problem = claude_function_problem()
    if problem:
        print(c(Colors.RED, f"  ⚠ {problem}"))
        manager = shlex.quote(str(Path(__file__).resolve().parents[2] / "account_manager.py"))
        print(f"  account 명령이 없으면: python3 {manager} launch")
    return bool(problem)


def refresh_usage_on_screen(accounts):
    """list와 switch의 사용량 확인. 기다려야 하면 터미널에 먼저 알린다."""
    is_terminal = sys.stdout.isatty()

    def announce():
        if is_terminal:
            print(c(Colors.DIM, f"  사용량 확인 중 (최대 {setup_token_usage.ANSWER_TIMEOUT}초)"), flush=True)

    # 터미널이 아니면 예약 작업이나 훅이 저절로 부른 것일 수 있다.
    interval = setup_token_usage.BY_HAND if is_terminal else setup_token_usage.BY_ITSELF
    setup_token_usage.refresh(accounts, interval, before_asking=announce)


def deactivate_setup_token():
    """switch에서 /login 계정을 골랐을 때 setup-token 사용을 끝낸다. 끝내지 못하면 False."""
    try:
        if setup_token.deactivate():
            print(c(Colors.DIM, "  setup-token 사용을 끝냅니다. 새로 실행하는 claude 부터 /login 계정을 씁니다."))
        return True
    except OSError:
        print(c(Colors.RED, "  setup-token 활성 상태를 지우지 못해 전환하지 않았습니다."))
        return False


def cmd_claude_env():
    """셸 함수 claude가 eval할 문장을 fd 3에 쓴다. 토큰이 들어 있어 받는 쪽이 pipe일 때만 쓴다."""
    try:
        has_reader = stat.S_ISFIFO(os.fstat(3).st_mode)
    except OSError:
        has_reader = False
    if not has_reader:
        print("셸 함수 claude가 부르는 내부 명령입니다.", file=sys.stderr)
        return False
    try:
        changes = _launch_changes()
    except SetupTokenError as error:
        print(f"account: {error}", file=sys.stderr)
        return False
    statements = ["unset %s" % name if value is None else "export %s=%s" % (name, shlex.quote(value))
                  for name, value in changes.items()]
    with os.fdopen(3, "w") as reader:
        reader.write("\n".join(statements or [":"]))
    return True


def launch_environment():
    """런처가 claude에 넘길 환경. 활성 계정을 적용할 수 없으면 이유를 알리고 끝낸다."""
    environment = dict(os.environ)
    try:
        changes = _launch_changes()
    except SetupTokenError as error:
        print(c(Colors.RED, f"  claude를 실행하지 않았습니다: {error}"), file=sys.stderr)
        raise SystemExit(1)
    for name, value in changes.items():
        environment.pop(name, None)
        if value is not None:
            environment[name] = value
    return environment


def _launch_changes():
    changes, notices = setup_token.launch_changes(os.environ)
    for notice in notices:
        print(f"account: {notice}", file=sys.stderr)
    return changes


def active_setup_token_or_warn(index):
    """화면 표시용 활성 setup-token 계정. 상태를 믿을 수 없으면 알리고 None."""
    try:
        return setup_token.active_account(index)
    except SetupTokenError as error:
        print(c(Colors.RED, f"  {error}"))
        return None


def print_setup_token_row(number, account, active):
    """계정 목록 화면의 setup-token 계정 한 칸."""
    is_active = active is not None and account["id"] == active["id"]
    marker = c(Colors.GREEN, "●") if is_active else " "
    status = f" - {c(Colors.GREEN, '활성')}" if is_active else ""
    print(f"  [{number}] {marker} {account['name']} {c(Colors.DIM, '[%s]' % account.get('plan', '?'))}{status}")
    print(f"      {c(Colors.DIM, ' · '.join(filter(None, [_owner_text(account), 'setup-token'])))}")
    _print_token_state(account, "      ")


def print_setup_token_status(account):
    """check와 current에서 보이는 활성 setup-token 계정."""
    print(f"  계정: {account['name']} [{account.get('plan', '?')}] setup-token")
    if _owner_text(account):
        print(f"  이메일: {_owner_text(account)}")
    _print_token_state(account, "  ")


def _print_token_state(account, indent):
    problem = setup_token.token_problem(account["id"])
    if problem:
        print(f"{indent}{c(Colors.RED, '⚠ ' + problem)}")
    _print_usage(setup_token_usage.stored(account["id"]), indent)
    color = Colors.YELLOW if setup_token.is_past_expiry(account) else Colors.DIM
    print(f"{indent}{c(Colors.DIM, '토큰')} {c(color, setup_token.expiry_text(account))}")


def _print_usage(record, indent):
    """저장된 사용량. 여기서는 claude에 묻지 않는다."""
    for label, percentage, reset_at in claude_usage_rows(setup_token_usage.usage(record)):
        minutes = int((reset_at - datetime.now(timezone.utc)).total_seconds() // 60) if reset_at else 0
        reset_text = f" | {c(Colors.CYAN, '⏱')} {minutes // 60}h {minutes % 60}m" if minutes > 0 else ""
        print(f"{indent}{c(Colors.DIM, label)} {make_progress_bar(percentage, width=12)} {percentage}%{reset_text}")
    is_refused = bool(record) and record["outcome"] == setup_token_usage.REFUSED
    print(f"{indent}{c(Colors.RED if is_refused else Colors.DIM, setup_token_usage.note(record))}")


def print_setup_token_exclusion(accounts):
    """토큰을 밖으로 내보내는 명령에서 setup-token 계정을 뺐다고 알린다."""
    names = [acc["name"] for acc in accounts if is_setup_token_account(acc)]
    if names:
        print(c(Colors.YELLOW, f"  setup-token 계정 {len(names)}개는 토큰을 내보내지 않아 제외합니다: {', '.join(names)}"))
