"""
cmd_remove: Remove registered accounts
"""
import json
import os
import sys

from ..config import ACCOUNTS_DIR
from ..ui import c, Colors
from ..storage import is_same_entry, load_index, save_index, update_index, get_current_account
from ..account import is_same_account, is_setup_token_account, _is_real_org
from ..auto_switch import forget as forget_auto_switch_settings
from ..codex_provider import (
    is_codex_available, load_codex_index, get_current_codex_account_id, remove_codex_account,
)
from ..agy_provider import (
    is_agy_available, load_agy_index, get_current_agy_email, remove_agy_account,
)
from ..logger import log
from ..setup_token import SetupTokenError, forget
from ..setup_token_usage import store as store_setup_token_usage
from .setup_token_cmd import active_setup_token_or_warn, print_setup_token_row


def _remove_actor():
    """삭제 실행 주체 식별 (감사 로깅용)

    누가/어떤 경로로 remove를 호출했는지는 프로세스 정보만으로 완전히 알 수 없지만,
    최소한 대화형 여부와 셸 컨텍스트는 남겨 사후 추적을 돕는다
    (2026-07-08 실사고: 반쪽 계정 항목이 원인 불명으로 두 차례 삭제됨).
    """
    interactive = "interactive" if sys.stdin.isatty() else "non-interactive"
    session = os.environ.get("CLAUDE_SESSION_ID", "") or os.environ.get("TERM_SESSION_ID", "unknown")
    return f"{interactive}, ppid={os.getppid()}, session={session}"


def cmd_remove(account_id=None):
    """계정 삭제 (대화형 선택 지원)"""
    index = load_index()

    if not index["accounts"]:
        print("등록된 계정이 없습니다.")
        return False

    account = None

    # 인자가 없으면 대화형 선택
    if account_id is None:
        print()
        print(c(Colors.BOLD, "  삭제할 계정 선택"))
        print(c(Colors.DIM, "  " + "─" * 55))

        current = get_current_account()
        active_setup_token = active_setup_token_or_warn(index)

        for i, acc in enumerate(index["accounts"], 1):
            if is_setup_token_account(acc):
                print_setup_token_row(i, acc, active_setup_token)
                continue
            is_current = is_same_account(acc, current) if current and not active_setup_token else False
            marker = c(Colors.GREEN, "●") if is_current else " "
            plan_badge = c(Colors.DIM, f"[{acc.get('plan', '?')}]")
            print(f"  [{i}] {marker} {acc['name']} {plan_badge}")
            org_display = ""
            acc_org_name = acc.get("organizationName", "")
            if _is_real_org(acc_org_name):
                org_display = f" ({acc_org_name})"
            print(f"      {c(Colors.DIM, acc['email'] + org_display)}")

        # Codex 섹션
        claude_count = len(index["accounts"])
        codex_accounts = []
        if is_codex_available():
            codex_index = load_codex_index()
            codex_accounts = codex_index.get("accounts", [])
            if codex_accounts:
                current_codex_id = get_current_codex_account_id()
                print()
                print(f"  {c(Colors.DIM, 'Codex')}")
                for j, acc in enumerate(codex_accounts, claude_count + 1):
                    is_current_codex = acc.get("account_id") == current_codex_id
                    marker = c(Colors.GREEN, "●") if is_current_codex else " "
                    plan_badge = c(Colors.DIM, f"[{acc.get('plan', '?')}]")
                    print(f"  [{j}] {marker} {acc['name']} {plan_badge}")

        # AGY 섹션
        agy_accounts = []
        if is_agy_available():
            agy_index = load_agy_index()
            agy_accounts = agy_index.get("accounts", [])
            if agy_accounts:
                current_agy_email = get_current_agy_email()
                print()
                print(f"  {c(Colors.DIM, 'AGY')}")
                for k, acc in enumerate(agy_accounts, claude_count + len(codex_accounts) + 1):
                    is_current_agy = bool(current_agy_email and acc.get("email") == current_agy_email)
                    marker = c(Colors.GREEN, "●") if is_current_agy else " "
                    print(f"  [{k}] {marker} {acc['name']} {c(Colors.DIM, '[AGY]')}")
                    if acc.get("email"):
                        print(f"      {c(Colors.DIM, acc['email'])}")

        print(c(Colors.DIM, "  " + "─" * 55))
        print(f"  {c(Colors.DIM, '번호를 입력하세요 (취소: q)')}: ", end="", flush=True)

        try:
            choice = input().strip()
        except (EOFError, KeyboardInterrupt):
            print()
            print("취소됨")
            return False

        if choice.lower() in ('q', 'quit', 'exit', ''):
            print("취소됨")
            return False

        try:
            idx = int(choice) - 1
            codex_end = claude_count + len(codex_accounts)
            total_count = codex_end + len(agy_accounts)
            if 0 <= idx < claude_count:
                account = index["accounts"][idx]
                account_id = account["id"]
            elif claude_count <= idx < codex_end:
                codex_acc = codex_accounts[idx - claude_count]
                print()
                print(c(Colors.YELLOW, "  정말 삭제하시겠습니까?"))
                print(f"  계정: {codex_acc['name']} (Codex)")
                print(c(Colors.DIM, "  " + "─" * 40))
                print(f"  {c(Colors.DIM, 'y/n (기본: n)')}: ", end="", flush=True)
                try:
                    confirm = input().strip().lower()
                except (EOFError, KeyboardInterrupt):
                    print("\n취소됨")
                    return False
                if confirm not in ('y', 'yes'):
                    print("취소됨")
                    return False
                log("WARN", f"[codex:{codex_acc.get('id','?')}] 계정 삭제 실행 ({codex_acc.get('email','?')}, actor={_remove_actor()})")
                ok, result = remove_codex_account(codex_acc)
                if ok:
                    print(f"계정 삭제 완료: {codex_acc['name']} (Codex)")
                else:
                    print(c(Colors.RED, f"삭제 실패: {result}"))
                return ok
            elif codex_end <= idx < total_count:
                agy_acc = agy_accounts[idx - codex_end]
                print()
                print(c(Colors.YELLOW, "  정말 삭제하시겠습니까?"))
                print(f"  계정: {agy_acc['name']} (AGY)")
                print(c(Colors.DIM, "  " + "─" * 40))
                print(f"  {c(Colors.DIM, 'y/n (기본: n)')}: ", end="", flush=True)
                try:
                    confirm = input().strip().lower()
                except (EOFError, KeyboardInterrupt):
                    print("\n취소됨")
                    return False
                if confirm not in ('y', 'yes'):
                    print("취소됨")
                    return False
                log("WARN", f"[agy:{agy_acc.get('id','?')}] 계정 삭제 실행 ({agy_acc.get('email','?')}, actor={_remove_actor()})")
                ok, result = remove_agy_account(agy_acc)
                if ok:
                    print(f"계정 삭제 완료: {agy_acc['name']} (AGY)")
                else:
                    print(c(Colors.RED, f"삭제 실패: {result}"))
                return ok
            else:
                print(f"잘못된 번호입니다: {choice}")
                return False
        except ValueError:
            account_id = choice

    # Find account
    if account is None:
        account = next((acc for acc in index["accounts"] if acc["id"] == account_id), None)

    if not account:
        print(f"계정을 찾을 수 없습니다: {account_id}")
        return False

    # 삭제 확인
    print()
    print(c(Colors.YELLOW, f"  정말 삭제하시겠습니까?"))
    print(f"  계정: {account['name']} ({account['email'] or 'setup-token'})")
    print(c(Colors.DIM, "  " + "─" * 40))
    print(f"  {c(Colors.DIM, 'y/n (기본: n)')}: ", end="", flush=True)

    try:
        confirm = input().strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        print("취소됨")
        return False

    if confirm not in ('y', 'yes'):
        print("취소됨")
        return False

    # 감사 로깅: 삭제 직전 who/what/when 기록 (사후 추적용)
    # credential 파일 실존 여부까지 남긴다 — "credentialFile 없음"으로 반쪽 상태였던 계정이
    # 삭제된 것인지, 정상 상태에서 삭제된 것인지 사후 구분 가능해야 한다 (2026-07-08 실사고).
    cred_file = account.get("credentialFile")
    cred_exists = bool(cred_file) and (ACCOUNTS_DIR / cred_file).exists()
    log("WARN", f"[{account_id}] 계정 삭제 실행 ({account.get('email','?')} @ {account.get('organizationName','-')}, "
                f"credential={'있음' if cred_exists else '없음'}, actor={_remove_actor()})")

    # 목록을 먼저 저장해, 저장하지 못하면 파일과 토큰을 그대로 둔다.
    with update_index() as latest:
        position = next((i for i, acc in enumerate(latest["accounts"]) if is_same_entry(acc, account)), None)
        if position is None:
            print(c(Colors.RED, "  그 사이 계정 목록이 바뀌어 삭제하지 않았습니다. 다시 실행하세요."))
            return False
        removed = latest["accounts"].pop(position)
        active_id = latest["activeAccountId"]
        # 같은 ID 의 다른 항목은 파일과 토큰을 함께 쓴다.
        is_shared = any(acc["id"] == account_id for acc in latest["accounts"])
        if active_id == account_id and not is_shared:
            latest["activeAccountId"] = next(
                (acc["id"] for acc in latest["accounts"] if not is_setup_token_account(acc)), None)
        save_index(latest)

        if not is_shared:
            if is_setup_token_account(removed):
                try:
                    was_active = forget(account_id)
                except SetupTokenError as error:
                    latest["accounts"].insert(position, removed)
                    latest["activeAccountId"] = active_id
                    save_index(latest)
                    print(c(Colors.RED, f"  계정을 삭제하지 못했습니다: {error}"))
                    return False
                store_setup_token_usage(account_id, None)
                print(c(Colors.DIM, "  이 Mac의 토큰만 지웠습니다. 발급된 토큰 자체는 만료일까지 유효할 수 있습니다."))
                if was_active:
                    print(c(Colors.YELLOW, "  쓰고 있던 계정이라 새로 실행하는 claude 부터 /login 계정을 씁니다."))
            for key in ("profileFile", "credentialFile"):
                if removed.get(key):
                    path = ACCOUNTS_DIR / removed[key]
                    if path.exists():
                        path.unlink()
    if not is_shared:
        forget_auto_switch_settings(account_id)

    print(f"계정 삭제 완료: {account_id} ({account['name']})")
    return True
