"""
cmd_auto: 한도가 차면 다른 Claude 계정으로 바꾸는 자동 전환의 설정과 상태
"""
import sys
import time
from datetime import datetime

from .. import auto_switch_rules as rules
from ..account import is_setup_token_account
from ..auto_switch import (
    DEFAULTS, IS_VALID, AutoSwitchError, active_accounts, changed, load_settings, load_state, paused_until,
    read_usages, rule_for, save_settings, to_rules,
)
from ..setup_token import SetupTokenError
from ..storage import load_index
from ..ui import c, Colors

LINE = c(Colors.DIM, "  " + "─" * 55)
USAGE = """  사용법
    account auto                       설정과 «지금이라면 무엇을 할지» (터미널에서는 번호로 바꾸기)
    account auto on|off                켜기, 끄기
    account auto set 5h=90 week=95     전체 한도(%)
    account auto set <계정ID> use=on|off priority=1 5h=80 week=default
                                       계정별 설정. default 는 기본값이나 전체 값으로 되돌림"""
SETUP_TOKEN_LIMITS = (
    "setup-token 계정은 새로 실행하는 claude 에만 적용되고, 이미 열린 세션은 옮기지 못합니다. "
    "사용률은 30분 안에 확인한 값만 씁니다.")

LIMITS = {"5h": "fiveHour", "week": "sevenDay"}
ACCOUNT_NAMES = dict(LIMITS, use="use", priority="priority")
ALLOWED = {"use": "on 또는 off", "priority": "1부터 99까지의 정수", "5h": "0부터 100까지의 정수",
           "week": "0부터 100까지의 정수"}


def cmd_auto(args):
    """account auto 뒤의 인자를 처리한다. 바꾸지 못했으면 False."""
    try:
        if not args:
            return _show()
        if args in (["on"], ["off"]):
            return _turn(args[0] == "on")
        if args[0] == "set" and len(args) > 1:
            account_id, pairs = (None, args[1:]) if "=" in args[1] else (args[1], args[2:])
            return _set(account_id, pairs)
    except (AutoSwitchError, SetupTokenError) as error:
        print(c(Colors.RED, f"  {error}"))
        return False
    print(USAGE)
    return False


def print_auto_switch_line():
    """list의 계정 위에 보이는 한 줄. 꺼져 있으면 아무것도 보이지 않는다."""
    try:
        settings = load_settings()
    except AutoSwitchError as error:
        print(c(Colors.RED, f"  {error}"))
        return
    if settings["enabled"]:
        print(f"  자동 전환 {_switch_text(settings)} · 5시간 {settings['fiveHour']}% · 주간 {settings['sevenDay']}%")


def _switch_text(settings):
    if not settings["enabled"]:
        return c(Colors.DIM, "꺼짐")
    until = paused_until(load_state())
    pause = f" · 전환에 실패해 {_clock(until)}까지 멈춤" if until else ""
    return c(Colors.GREEN, "켜짐") + c(Colors.YELLOW, pause)


def _clock(seconds):
    moment = datetime.fromtimestamp(seconds)
    return moment.strftime("%H:%M" if moment.date() == datetime.now().date() else "%m-%d %H:%M")


def _turn(is_on):
    save_settings(dict(load_settings(), enabled=is_on))
    if not is_on:
        print("  자동 전환을 껐습니다.")
        return True
    print(c(Colors.GREEN, "  자동 전환을 켰습니다."))
    print("  메시지를 보낼 때 5분에 한 번까지 확인해, 지금 계정이 한도에 닿으면 이 Mac의 Claude 로그인을 다른 계정으로 바꿉니다.")
    print(c(Colors.DIM, "  열려 있는 대화를 이어 갈 때 Claude Code가 어느 계정으로 계속할지 물을 수 있습니다. VS Code와 백그라운드 세션도 같습니다."))
    print(c(Colors.DIM, "  전환하면 이 Mac에서 켜 둔 Remote Control이 멈출 수 있습니다."))
    return True


def _set(account_id, pairs):
    accounts = {account["id"]: account for account in load_index()["accounts"]}
    if account_id is not None and account_id not in accounts:
        raise AutoSwitchError("계정을 찾을 수 없습니다: %s\n  등록된 계정: %s" % (account_id, ", ".join(accounts)))
    values = _parse(pairs, LIMITS if account_id is None else ACCOUNT_NAMES)
    settings = changed(load_settings(), account_id, values)
    save_settings(settings)
    if account_id is None:
        print(f"  전체 한도: 5시간 {settings['fiveHour']}% · 주간 {settings['sevenDay']}%")
        return True
    account = accounts[account_id]
    print(f"  {account['name']}: {_rule_text(account, settings)}")
    if is_setup_token_account(account) and values.get("use"):
        print(c(Colors.YELLOW, f"  {SETUP_TOKEN_LIMITS}"))
    return True


def _parse(pairs, names):
    """이름=값 목록을 설정 값으로 바꾼다. 하나라도 틀리면 AutoSwitchError."""
    values = {}
    for pair in pairs:
        name, _, text = pair.partition("=")
        if name not in names:
            raise AutoSwitchError("바꿀 수 없는 항목입니다: %s (%s)" % (name, ", ".join(names)))
        if text == "default":
            values[names[name]] = None
            continue
        value = {"on": True, "off": False}.get(text) if name == "use" else _whole(text)
        if not IS_VALID[names[name]](value):
            raise AutoSwitchError("저장하지 않았습니다. %s 에 쓸 수 있는 값: %s (입력: %s)" % (name, ALLOWED[name], text))
        values[names[name]] = value
    if not values:
        raise AutoSwitchError("바꿀 항목이 없습니다 (%s)" % ", ".join(names))
    return values


def _whole(text):
    try:
        return int(text)
    except ValueError:
        return None


def _rule_text(account, settings):
    rule = rule_for(account, settings)
    if not rule["use"]:
        return "사용 안 함"
    return f"사용 · 우선순위 {rule['priority']} · 한도 {rule['fiveHour']}%/{rule['sevenDay']}%"


def _show():
    """설정과 지금의 판정을 보이고, 터미널이면 바꿀 것을 묻는다. 여기서는 전환하지 않는다."""
    load_settings()
    index = load_index()
    active, login = active_accounts(index)
    readings = read_usages(index["accounts"], login)
    is_interactive = sys.stdin.isatty() and sys.stdout.isatty()
    while True:
        _print_status(index["accounts"], active, readings)
        if not is_interactive or not _change_by_number(index["accounts"]):
            return True


def _print_status(accounts, active, readings):
    settings, state, now = load_settings(), load_state(), time.time()
    values = {account["id"]: to_rules(account, settings, readings[account["id"]]) for account in accounts}
    names = {account["id"]: account["name"] for account in accounts}

    print()
    print(c(Colors.BOLD, "  자동 전환 ") + _switch_text(settings))
    print(LINE)
    print(f"  전체 한도: 5시간 {settings['fiveHour']}% · 주간 {settings['sevenDay']}%")
    for number, account in enumerate(accounts, 1):
        marker = c(Colors.GREEN, "●") if account is active else " "
        print(f"  [{number}] {marker} {account['name']} {c(Colors.DIM, '(%s)' % account['id'])} "
              f"{_rule_text(account, settings)}")
        usage = [f"{label} {used}%" for label, used, _ in rules.windows(values[account["id"]], now) if used is not None]
        note = None if account is active else rules.reason_not_to_use(values[account["id"]], now) or "옮길 수 있음"
        detail = " · ".join(filter(None, usage + [note if note != "사용 안 함" else None]))
        if detail:
            print(f"      {c(Colors.DIM, detail)}")
    print()

    if active is None:
        print("  지금이라면: 그대로 둠 · 지금 로그인한 계정이 목록에 없습니다")
    else:
        decision = rules.decide(
            values[active["id"]], [values[account["id"]] for account in accounts if account is not active], now)
        action = f"{active['name']} → {names[decision.target]}" if decision.target else "그대로 둠"
        off = "" if settings["enabled"] else c(Colors.DIM, " (꺼져 있어 바꾸지 않습니다)")
        print(f"  지금이라면: {action} · {decision.reason}{off}")
    if state.get("lastReason"):
        print(c(Colors.DIM, f"  마지막 확인 {_clock(state['checkedAt'])}: {state['lastReason']}"))
    if state.get("history"):
        print("  자동으로 바꾼 기록")
        for move in reversed(state["history"]):
            route = f"{names.get(move['from'], move['from'])} → {names.get(move['to'], move['to'])}"
            print(f"    {_clock(move['at'])} {route} · {move['reason']}")
    print(LINE)


def _change_by_number(accounts):
    """번호로 고른 것을 바꾼다. 끝내려고 Enter를 눌렀으면 False."""
    settings = load_settings()
    toggle = "끄기" if settings["enabled"] else "켜기"
    print(f"  [1] {toggle}  [2] 전체 한도  [3] 계정별 설정")
    try:
        choice = _ask("번호 (Enter: 끝내기)")
        if choice in ("", "q"):
            return False
        if choice == "1":
            _turn(not settings["enabled"])
        elif choice == "2":
            _set_by_question(None, [("5h", "5시간 한도", settings["fiveHour"]), ("week", "주간 한도", settings["sevenDay"])])
        elif choice == "3":
            number = _whole(_ask("계정 번호"))
            if number is None or not 1 <= number <= len(accounts):
                raise AutoSwitchError("목록에 있는 계정 번호를 입력하세요")
            account = accounts[number - 1]
            rule = rule_for(account, settings)
            _set_by_question(account["id"], [
                ("use", "자동 전환에 쓰기 on/off", "on" if rule["use"] else "off"), ("priority", "우선순위", rule["priority"]),
                ("5h", "5시간 한도", rule["fiveHour"]), ("week", "주간 한도", rule["sevenDay"])])
        else:
            raise AutoSwitchError("1부터 3까지의 번호를 입력하세요")
    except AutoSwitchError as error:
        print(c(Colors.RED, f"  {error}"))
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return True


def _ask(prompt):
    return input(f"  {prompt}: ").strip()


def _set_by_question(account_id, questions):
    """항목마다 새 값을 묻고 함께 저장한다. 틀린 값은 다시 묻고, Enter는 그대로 둔다."""
    names, pairs = LIMITS if account_id is None else ACCOUNT_NAMES, []
    for name, label, value in questions:
        while True:
            answer = _ask(f"{label} (지금 {value}, Enter: 그대로, default: 기본값)")
            try:
                if answer:
                    _parse([f"{name}={answer}"], names)
                    pairs.append(f"{name}={answer}")
                break
            except AutoSwitchError as error:
                print(c(Colors.RED, f"  {error}"))
    if pairs:
        _set(account_id, pairs)
