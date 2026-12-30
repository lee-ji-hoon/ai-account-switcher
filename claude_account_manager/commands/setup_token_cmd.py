"""
setup-token 계정 명령: 등록, 전환, claude 실행 환경, 화면 표시
"""
import getpass
import os
import shlex
import stat
import sys
import warnings
from datetime import date, datetime

from .. import setup_token
from ..account import is_setup_token_account
from ..setup_token import SetupTokenError
from ..storage import load_index, save_index
from ..ui import c, Colors

PLANS = ("Pro", "Team", "Max5", "Max20")
TOKEN_PREFIX = "sk-ant-"


def cmd_add_setup_token(args):
    """claude setup-token 으로 만든 토큰을 계정으로 등록한다. 같은 이름이 있으면 그 계정의 토큰을 바꾼다."""
    name = " ".join(args).strip()
    if TOKEN_PREFIX in name:
        print(c(Colors.RED, "  토큰은 명령 인자로 받지 않습니다. 셸 기록에 남았으니 새 토큰을 발급해 쓰세요."))
        return False
    if name.startswith("-"):
        print("사용법: account add-setup-token [이름]")
        return False
    if not sys.stdin.isatty():
        print(c(Colors.RED, "  토큰은 숨김 입력으로만 받습니다. 터미널에서 직접 실행하세요: account add-setup-token"))
        return False
    try:
        return _register(name)
    except (EOFError, KeyboardInterrupt):
        print()
        print("취소됨")
    except SetupTokenError as error:
        print(c(Colors.RED, f"  {error}"))
    return False


def _find_by_name(index, name):
    return next((acc for acc in index["accounts"] if is_setup_token_account(acc) and acc["name"] == name), None)


def _register(name):
    print()
    print(c(Colors.BOLD, "  setup-token 계정 등록"))
    print(c(Colors.DIM, "  다른 터미널에서 command claude setup-token 으로 만든 토큰을 준비하세요. 토큰은 마지막에 화면에 보이지 않게 받습니다."))
    name = name or _ask("계정 이름")
    if not name:
        raise SetupTokenError("이름이 필요합니다")
    existing = _find_by_name(load_index(), name)
    if existing:
        print(f"  이미 있는 계정입니다: {existing['id']}. 토큰과 만료일만 바꿉니다.")
        details = {}
    else:
        details = {"emailLabel": _ask("이메일 (선택, Enter로 건너뜀)"), "plan": _ask_plan()}
    details.update(_ask_expiry())
    token = _ask_token()

    print(f"  {name} · 토큰 {len(token)}자 · {setup_token.expiry_text(details)}")
    print(c(Colors.DIM, "  두 줄로 나뉘어 붙었다면 뒷부분이 잘렸을 수 있으니 글자 수를 확인하세요."))
    if not token.startswith("sk-ant-oat"):
        print(c(Colors.YELLOW, "  setup-token에서 흔한 모양(sk-ant-oat…)이 아닙니다."))
    if _ask("저장할까요? [Y/n]").lower() not in ("", "y", "yes"):
        print("취소됨")
        return False

    # 입력하는 동안 다른 프로세스가 index를 바꿨을 수 있어 다시 읽는다.
    index = load_index()
    account = _find_by_name(index, name)
    is_new = account is None
    if is_new:
        # email이 현재 로그인과 같으면 훅이 /login 계정으로 보고 그 토큰을 이 항목에 저장한다.
        # 열려 있는 세션은 옛 버전 훅을 계속 쓰므로 email은 비우고 emailLabel에 둔다.
        account = {
            "id": setup_token.new_account_id(name, {acc["id"] for acc in index["accounts"]}),
            "name": name, "email": "", "plan": "?",
            "authType": "setup-token", "createdAt": datetime.now().isoformat(),
        }
        index["accounts"].append(account)
    account.update(details)
    if not setup_token.store_token(account["id"], token):
        raise SetupTokenError("Keychain에 토큰을 저장하지 못해 등록하지 않았습니다. Keychain이 잠겨 있는지 확인하세요")
    try:
        save_index(index)
    except OSError:
        if is_new:
            setup_token.forget(account["id"])
        raise SetupTokenError("계정 목록을 저장하지 못했습니다")

    print(c(Colors.GREEN, f"  저장 완료: {account['id']}"))
    print(c(Colors.DIM, f"  사용하려면: account switch {account['id']}"))
    print()
    return True


def _ask(prompt):
    value = input(f"  {prompt}: ").strip()
    if TOKEN_PREFIX in value:
        raise SetupTokenError("토큰은 마지막 숨김 입력에만 넣습니다. 방금 값은 화면에 보였으니 새 토큰을 발급해 쓰세요")
    return value


def _ask_plan():
    print("  " + "  ".join(f"[{number}] {plan}" for number, plan in enumerate(PLANS, 1)))
    while True:
        choice = _ask("플랜 번호")
        if choice in [str(number) for number in range(1, len(PLANS) + 1)]:
            return PLANS[int(choice) - 1]
        print(f"  1부터 {len(PLANS)}까지의 번호를 입력하세요.")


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
    if not setup_token.is_token(token) or token.startswith(("sk-ant-api", "sk-ant-ort")):
        raise SetupTokenError("setup-token 형식이 아닙니다. claude setup-token 이 출력한 값을 줄바꿈 없이 넣으세요")
    return token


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
    print(c(Colors.YELLOW, "  새 터미널에서 실행하는 claude 와 account launch 부터 적용됩니다."))
    print(c(Colors.DIM, "  command claude 나 절대경로로 부르는 함수·스크립트, IDE, CLAUDE_CONFIG_DIR 세션에는 적용되지 않습니다."))
    print()
    return True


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
    print(f"      {c(Colors.DIM, ' · '.join(filter(None, [account.get('emailLabel'), 'setup-token'])))}")
    _print_token_state(account, "      ")


def print_setup_token_status(account):
    """check와 current에서 보이는 활성 setup-token 계정."""
    print(f"  계정: {account['name']} [{account.get('plan', '?')}] setup-token")
    if account.get("emailLabel"):
        print(f"  이메일: {account['emailLabel']}")
    _print_token_state(account, "  ")


def _print_token_state(account, indent):
    problem = setup_token.token_problem(account["id"])
    if problem:
        print(f"{indent}{c(Colors.RED, '⚠ ' + problem)}")
    color = Colors.YELLOW if setup_token.is_past_expiry(account) else Colors.DIM
    print(f"{indent}{c(Colors.DIM, '토큰')} {c(color, setup_token.expiry_text(account))}")
    print(f"{indent}{c(Colors.DIM, '사용량 확인 불가')}")


def print_setup_token_exclusion(accounts):
    """토큰을 밖으로 내보내는 명령에서 setup-token 계정을 뺐다고 알린다."""
    names = [acc["name"] for acc in accounts if is_setup_token_account(acc)]
    if names:
        print(c(Colors.YELLOW, f"  setup-token 계정 {len(names)}개는 토큰을 내보내지 않아 제외합니다: {', '.join(names)}"))
