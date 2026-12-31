"""
cmd_switch: Switch between accounts
"""
import copy
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from ..config import ACCOUNTS_DIR
from ..ui import c, Colors, make_progress_bar, format_time_remaining, claude_usage_rows
from ..storage import (
    IndexBusyError, load_index, save_account_changes, update_index, load_claude_json, set_oauth_account,
    get_current_account,
)
from ..keychain import get_keychain_credential, read_keychain_item, set_keychain_login
from ..token import RefreshError, TokenStatus, classify_refresh_error, is_credential_valid, refresh_stored_credential
from ..logger import log
from ..account import estimate_plan, is_same_account, is_setup_token_account, _is_real_org, sync_organization_names
from ..api import _fetch_usage_from_api, fetch_organization
from ..codex_provider import (
    is_codex_available, load_codex_index, get_current_codex_account_id,
    get_codex_token_status, switch_codex_account, sync_active_codex_snapshot,
    CODEX_ACCOUNTS_DIR, read_codex_auth, get_codex_auth_info, fetch_codex_usage,
)
from ..agy_provider import (
    is_agy_available, load_agy_index, get_current_agy_email,
    switch_agy_account, sync_active_agy_snapshot, fetch_agy_status,
)
from .setup_token_cmd import (
    activate_setup_token, active_setup_token_or_warn, deactivate_setup_token, print_setup_token_row,
    refresh_usage_on_screen,
)


def _cleanup_old_backups(backup_dir, prefix, keep=5):
    """오래된 백업 파일 정리 (최근 keep개만 유지)"""
    files = sorted(backup_dir.glob(f"{prefix}_*.json"), key=lambda p: p.stat().st_mtime)
    for old_file in files[:-keep]:
        try:
            old_file.unlink()
        except Exception:
            pass


def _switch_to_codex(codex_acc):
    ok, result = switch_codex_account(codex_acc)
    plan = codex_acc.get("plan", "?")
    plan_colors = {"Pro": Colors.CYAN, "Plus": Colors.CYAN, "Free": Colors.DIM}
    plan_badge = c(plan_colors.get(plan, Colors.DIM), f"[{plan}]")
    print()
    if ok:
        print(c(Colors.GREEN, f"  계정 전환 완료: {codex_acc['name']} {plan_badge}"))
        print(c(Colors.DIM, "  " + "─" * 40))
        print(c(Colors.YELLOW, "  Codex를 재시작해야 변경사항이 적용됩니다."))
    else:
        print(c(Colors.RED, f"  전환 실패: {result}"))
    print()
    return ok


def _switch_to_agy(agy_acc):
    ok, result = switch_agy_account(agy_acc)
    print()
    if ok:
        print(c(Colors.GREEN, f"  계정 전환 완료: {agy_acc['name']} {c(Colors.CYAN, '[AGY]')}"))
        print(c(Colors.DIM, "  " + "─" * 40))
        print(c(Colors.YELLOW, "  새 AGY 세션에서 변경사항이 적용됩니다."))
    else:
        print(c(Colors.RED, f"  전환 실패: {result}"))
    print()
    return ok


def _numbered_accounts(index):
    """(종류, 계정, 이름들)을 account list 와 switch 메뉴의 번호 순서대로 돌려준다."""
    entries = [("claude", acc, {acc["name"]}) for acc in index["accounts"]]
    if is_codex_available():
        for acc in load_codex_index().get("accounts", []):
            auth_data = read_codex_auth(CODEX_ACCOUNTS_DIR / f"auth_{acc['id']}.json")
            shown = get_codex_auth_info(auth_data).get("name") if auth_data else None
            entries.append(("codex", acc, {acc.get("name"), shown or acc.get("name", acc["id"])}))
    if is_agy_available():
        for acc in load_agy_index().get("accounts", []):
            entries.append(("agy", acc, {acc.get("name", acc["id"])}))
    return entries


def _find_account(index, wanted):
    """ID, 번호, 이름 순서로 찾아 (종류, 계정)을 돌려준다. 하나로 정할 수 없으면 알리고 None."""
    entries = _numbered_accounts(index)
    # 같은 ID 가 여러 종류에 있으면 Claude, AGY, Codex 순이다.
    by_id = next(((kind, acc) for kind in ("claude", "agy", "codex")
                  for entry_kind, acc, _ in entries if entry_kind == kind and acc.get("id") == wanted), None)

    numbered = list(enumerate(entries, 1))
    if wanted.isdigit():
        if by_id:
            return by_id
        matches = [item for item in numbered if str(item[0]) == wanted]
    else:
        matches = [item for item in numbered if wanted in item[1][2]]
        if by_id:
            if all(acc.get("id") == wanted for _, (_, acc, _) in matches):
                return by_id
            matches = [item for item in numbered if item in matches or item[1][1] is by_id[1]]
    if len(matches) == 1:
        return matches[0][1][:2]

    if matches:
        print(f"{wanted} 에 해당하는 계정이 여럿입니다. 번호로 전환하세요.")
    else:
        print(f"계정을 찾을 수 없습니다: {wanted}")
        print("\n등록된 계정:")
    for number, (_, acc, _) in matches or numbered:
        print(f"   [{number}] {acc.get('name', acc['id'])} ({acc['id']})")
    return None


def cmd_switch(account_id=None, is_chosen_id=False):
    """다른 계정으로 전환. 인자는 ID, 번호, 이름이고 없으면 대화형으로 고른다.

    Args:
        is_chosen_id: account_id 가 호출자가 이미 고른 계정의 ID 라 번호·이름으로 해석하지 않는다.
    """
    index = load_index()
    before = copy.deepcopy(index)

    if account_id is not None and not is_chosen_id:
        found = _find_account(index, account_id)
        if found is None:
            return False
        kind, acc = found
        if kind == "codex":
            return _switch_to_codex(acc)
        if kind == "agy":
            return _switch_to_agy(acc)
        account_id = acc["id"]

    elif account_id is None and not index["accounts"]:
        print("등록된 계정이 없습니다.")
        print("/account add [이름] 으로 먼저 계정을 등록하세요.")
        return False

    # 대화형 선택 시 미리 가져온 사용량 데이터 (전환 후 재활용)
    prefetched_usage = None

    # 인자가 없으면 대화형 선택
    if account_id is None:
        print()
        print(c(Colors.BOLD, "  계정 선택"))
        print(c(Colors.DIM, "  " + "─" * 55))

        active_setup_token = active_setup_token_or_warn(index)
        current = get_current_account()
        current_plan = estimate_plan(current)

        def _is_current(acc):
            return is_same_account(acc, current)

        # 전체 계정 사용량 가져오기 (list와 동일)
        usage_map = {}
        token_status_map = {}
        organization_map = {}

        def _fetch_for_account(acc):
            if _is_current(acc):
                usage, ts = _fetch_usage_from_api(include_token_status=True)
                organization = fetch_organization(get_keychain_credential()) if ts == TokenStatus.VALID else None
                return (acc["id"], usage, ts, organization)
            else:
                cred_filename = acc.get("credentialFile")
                if cred_filename:
                    credential_path = ACCOUNTS_DIR / cred_filename
                    if credential_path.exists():
                        try:
                            credential = json.loads(credential_path.read_text())
                            usage, ts = _fetch_usage_from_api(
                                credential, include_token_status=True,
                                credential_file=credential_path
                            )
                            organization = fetch_organization(credential) if ts == TokenStatus.VALID else None
                            return (acc["id"], usage, ts, organization)
                        except Exception:
                            pass
                return (acc["id"], None, TokenStatus.NO_TOKEN, None)

        # AGY 사용량 조회를 Claude 조회와 동시에 시작해 대기 시간을 숨긴다.
        agy_available = is_agy_available()
        agy_executor = None
        agy_status_future = None
        if agy_available:
            agy_executor = ThreadPoolExecutor(max_workers=1)
            agy_status_future = agy_executor.submit(fetch_agy_status, include_credits=False)

        # 계정별 사용량 병렬 조회 (각 계정은 서로 다른 토큰 사용 → rate limit 독립)
        refresh_usage_on_screen(index["accounts"])
        max_workers = min(len(index["accounts"]), 8)
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            for result in executor.map(_fetch_for_account, index["accounts"]):
                try:
                    acc_id, usage, ts, organization = result
                    usage_map[acc_id] = usage
                    token_status_map[acc_id] = ts
                    organization_map[acc_id] = organization
                except Exception:
                    pass

        try:
            if sync_organization_names(index, organization_map):
                save_account_changes(before, index)
        except Exception:
            pass

        # 계정 목록 출력
        for i, acc in enumerate(index["accounts"], 1):
            if is_setup_token_account(acc):
                print_setup_token_row(i, acc, active_setup_token)
                continue
            is_current = _is_current(acc)
            marker = c(Colors.GREEN, "●") if is_current and not active_setup_token else " "

            # Plan 정보
            if "plan" in acc:
                plan = acc["plan"]
            elif is_current:
                plan = current_plan
            else:
                profile_path = ACCOUNTS_DIR / acc.get("profileFile", "")
                if profile_path.exists():
                    try:
                        profile = json.loads(profile_path.read_text())
                        plan = estimate_plan(profile)
                    except Exception:
                        plan = "?"
                else:
                    plan = "?"

            plan_colors = {"Free": Colors.DIM, "Pro": Colors.CYAN, "Team": Colors.MAGENTA, "Max": Colors.YELLOW, "Max5": Colors.YELLOW, "Max20": Colors.GREEN}
            plan_badge = c(plan_colors.get(plan, Colors.DIM), f"[{plan}]")

            acc_org_name = acc.get("organizationName", "")
            org_badge = f" {c(Colors.MAGENTA, f'@{acc_org_name}')}" if _is_real_org(acc_org_name) else ""
            print(f"  [{i}] {marker} {acc['name']}{org_badge} {plan_badge}")
            print(f"      {c(Colors.DIM, acc['email'])}")

            # 사용량 표시 (전체 계정)
            real_usage = usage_map.get(acc["id"])
            ts = token_status_map.get(acc["id"], TokenStatus.NO_TOKEN)

            if ts == TokenStatus.EXPIRED:
                print(f"      {c(Colors.RED, '⚠ 토큰 만료')} - {c(Colors.YELLOW, '재로그인 필요')}")
            elif ts == TokenStatus.INVALID:
                print(f"      {c(Colors.RED, '⚠ 토큰 무효')} - {c(Colors.YELLOW, '재로그인 필요')}")
            elif ts == TokenStatus.NO_TOKEN:
                print(f"      {c(Colors.DIM, '(credential 없음)')}")
            elif ts == TokenStatus.ERROR:
                print(f"      {c(Colors.YELLOW, '⚠ 연결 오류')}")
            elif real_usage:
                now = datetime.now(timezone.utc)
                for label, percentage, reset_at in claude_usage_rows(real_usage):
                    bar = make_progress_bar(percentage, width=12)
                    reset_str = ""
                    if reset_at:
                        remaining = reset_at - now
                        if remaining.total_seconds() > 0:
                            hours = int(remaining.total_seconds() // 3600)
                            minutes = int((remaining.total_seconds() % 3600) // 60)
                            reset_str = f" | {c(Colors.CYAN, '⏱')} {hours}h {minutes}m"
                    print(f"      {c(Colors.DIM, label)} {bar} {percentage}%{reset_str}")

        # Codex 섹션
        import unicodedata as _ud

        def _disp_len(s):
            return sum(2 if _ud.east_asian_width(ch) in ('W', 'F') else 1 for ch in s)

        def _pad_label(s, width):
            return s + ' ' * max(0, width - _disp_len(s))

        def _fmt_secs(secs):
            secs = int(secs)
            if secs <= 0:
                return "곧"
            d = secs // 86400
            h = (secs % 86400) // 3600
            m = (secs % 3600) // 60
            return f"{d}d {h}h" if d > 0 else (f"{h}h {m}m" if h > 0 else f"{m}m")

        def _print_codex_rows(rows):
            if not rows:
                return
            max_w = max(_disp_len(lbl) for lbl, _ in rows)
            for lbl, window in rows:
                pct = window.get("used_percent", 0)
                bar = make_progress_bar(pct, width=12)
                color = Colors.RED if pct >= 95 else Colors.YELLOW if pct >= 80 else Colors.GREEN
                reset_str = _fmt_secs(window.get("reset_after_seconds", 0))
                print(f"      {c(Colors.DIM, _pad_label(lbl, max_w))} {bar} {c(color, f'{pct}%')} | ⏱ {reset_str}")

        claude_count = len(index["accounts"])
        codex_accounts = []
        if is_codex_available():
            sync_active_codex_snapshot()
            codex_index = load_codex_index()
            codex_accounts = codex_index.get("accounts", [])
            if codex_accounts:
                current_codex_id = get_current_codex_account_id()
                print()
                print(f"  {c(Colors.DIM, 'Codex')}")
                for j, acc in enumerate(codex_accounts, claude_count + 1):
                    is_current_codex = acc.get("account_id") == current_codex_id
                    marker = c(Colors.GREEN, "●") if is_current_codex else " "

                    auth_file = CODEX_ACCOUNTS_DIR / f"auth_{acc['id']}.json"
                    auth_data = read_codex_auth(auth_file)
                    if auth_data:
                        info = get_codex_auth_info(auth_data)
                        display_name = info.get("name") or acc.get("name", acc["id"])
                        display_email = info.get("email") or acc.get("email", "")
                        plan = info.get("plan") or acc.get("plan", "?")
                    else:
                        display_name = acc.get("name", acc["id"])
                        display_email = acc.get("email", "")
                        plan = acc.get("plan", "?")

                    plan_colors = {"Pro": Colors.CYAN, "Plus": Colors.CYAN, "Free": Colors.DIM}
                    plan_badge = c(plan_colors.get(plan, Colors.DIM), f"[{plan}]")
                    email_str = f" {c(Colors.DIM, f'({display_email})')}" if display_email else ""
                    ts = get_codex_token_status(acc)
                    token_warn = (
                        f" {c(Colors.RED, '⚠만료')}" if ts == "expired"
                        else (f" {c(Colors.YELLOW, '⚠곧만료')}" if ts == "expiring" else "")
                    )
                    print(f"  [{j}] {marker} {display_name}{email_str} {plan_badge}{token_warn}")

                    usage_data = fetch_codex_usage(auth_data) if auth_data else None
                    if usage_data:
                        rows = []
                        rl = usage_data.get("rate_limit") or {}
                        if rl.get("primary_window"):
                            rows.append(("5h", rl["primary_window"]))
                        if rl.get("secondary_window"):
                            rows.append(("주간", rl["secondary_window"]))
                        for extra in usage_data.get("additional_rate_limits") or []:
                            sn = (extra.get("limit_name") or "").replace("GPT-5.3-Codex-", "").replace("GPT-5-Codex-", "")
                            erl = extra.get("rate_limit") or {}
                            if erl.get("primary_window"):
                                rows.append((f"{sn} 5h", erl["primary_window"]))
                            if erl.get("secondary_window"):
                                rows.append((f"{sn} 주간", erl["secondary_window"]))
                        _print_codex_rows(rows)

        agy_accounts = []
        if agy_available:
            sync_active_agy_snapshot()
            agy_index = load_agy_index()
            agy_accounts = agy_index.get("accounts", [])
            current_agy_email = get_current_agy_email()
            if agy_accounts or current_agy_email:
                agy_status = agy_status_future.result() if agy_status_future is not None else fetch_agy_status(include_credits=False)
                if agy_executor is not None:
                    agy_executor.shutdown(wait=False)
                print()
                print(f"  {c(Colors.DIM, 'AGY')}")
                if agy_accounts:
                    for k, acc in enumerate(agy_accounts, claude_count + len(codex_accounts) + 1):
                        is_current_agy = bool(current_agy_email and acc.get("email") == current_agy_email)
                        marker = c(Colors.GREEN, "●") if is_current_agy else " "
                        acc_email = acc.get("email", "")
                        email_str = f" {c(Colors.DIM, f'({acc_email})')}" if acc_email else ""
                        print(f"  [{k}] {marker} {acc.get('name', acc['id'])}{email_str} {c(Colors.CYAN, '[AGY]')}")
                        if is_current_agy and agy_status.get("status") == "ok":
                            windows = agy_status.get("windows") or []
                            if windows:
                                now_utc = datetime.now(timezone.utc)
                                max_w = max(_disp_len(row["label"]) for row in windows)
                                for row in windows:
                                    used_pct = float(row.get("used_percent", 0.0))
                                    bar = make_progress_bar(used_pct, width=12)
                                    color = Colors.RED if used_pct >= 95 else Colors.YELLOW if used_pct >= 80 else Colors.GREEN
                                    reset_suffix = ""
                                    reset_at = row.get("reset_at")
                                    if reset_at is not None:
                                        rem = int((reset_at - now_utc).total_seconds())
                                        if rem > 0:
                                            reset_suffix = f" | ⏱ {_fmt_secs(rem)}"
                                    print(f"      {c(Colors.DIM, _pad_label(row['label'], max_w))} {bar} {c(color, f'{round(used_pct)}%')}{reset_suffix}")
                else:
                    print(f"    {c(Colors.GREEN, '●')} {current_agy_email} {c(Colors.CYAN, '[AGY]')} {c(Colors.DIM, '(account add 로 저장 후 전환 가능)')}")
                    if agy_status.get("status") == "ok":
                        windows = agy_status.get("windows") or []
                        if windows:
                            now_utc = datetime.now(timezone.utc)
                            max_w = max(_disp_len(row["label"]) for row in windows)
                            for row in windows:
                                used_pct = float(row.get("used_percent", 0.0))
                                bar = make_progress_bar(used_pct, width=12)
                                color = Colors.RED if used_pct >= 95 else Colors.YELLOW if used_pct >= 80 else Colors.GREEN
                                reset_suffix = ""
                                reset_at = row.get("reset_at")
                                if reset_at is not None:
                                    rem = int((reset_at - now_utc).total_seconds())
                                    if rem > 0:
                                        reset_suffix = f" | ⏱ {_fmt_secs(rem)}"
                                print(f"      {c(Colors.DIM, _pad_label(row['label'], max_w))} {bar} {c(color, f'{round(used_pct)}%')}{reset_suffix}")
        if agy_executor is not None:
            agy_executor.shutdown(wait=False)

        print(c(Colors.DIM, "  " + "─" * 55))

        print(f"  {c(Colors.DIM, '번호를 입력하세요 (취소: q)')}: ", end="", flush=True)

        # 입력 대기 (타임아웃 없이)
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
                account_id = index["accounts"][idx]["id"]
            elif claude_count <= idx < codex_end:
                return _switch_to_codex(codex_accounts[idx - claude_count])
            elif codex_end <= idx < total_count:
                return _switch_to_agy(agy_accounts[idx - codex_end])
            else:
                print(f"잘못된 번호입니다: {choice}")
                return False
        except ValueError:
            # 숫자가 아니면 ID 나 이름으로 시도
            return cmd_switch(choice)

        # 대화형 선택 시 이미 가져온 사용량 데이터를 전환 후 재사용
        prefetched_usage = usage_map.get(account_id)

    # Find account
    account = None
    for acc in index["accounts"]:
        if acc["id"] == account_id:
            account = acc
            break

    if not account:
        print(f"계정을 찾을 수 없습니다: {account_id}")
        print("\n등록된 계정:")
        for acc in index["accounts"]:
            print(f"   - {acc['id']}: {acc['name']}")
        return False

    if is_setup_token_account(account):
        return activate_setup_token(account)

    # Load profile
    profile_path = ACCOUNTS_DIR / account["profileFile"]
    if not profile_path.exists():
        print(f"프로필 파일이 없습니다: {account['profileFile']}")
        return False

    new_oauth = json.loads(profile_path.read_text())

    is_logged_in = is_same_account(account, get_current_account())
    if not is_logged_in:
        try:
            read_keychain_item()
        except OSError as error:
            print(c(Colors.RED, f"  {error}"))
            return False

    if not deactivate_setup_token():
        return False

    # Check if already active
    if is_logged_in:
        print(f"이미 해당 계정으로 로그인되어 있습니다: {account['name']}")
        return True

    # Backup current state
    backup_dir = ACCOUNTS_DIR / "backups"
    backup_dir.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')

    # Backup claude.json
    backup_file = backup_dir / f"claude_{timestamp}.json"
    backup_file.write_text(json.dumps(load_claude_json(), indent=2, ensure_ascii=False))

    # Backup current credential
    current_credential = get_keychain_credential()
    if current_credential:
        backup_cred_file = backup_dir / f"credential_{timestamp}.json"
        backup_cred_file.write_text(json.dumps(current_credential, indent=2, ensure_ascii=False))
        os.chmod(backup_cred_file, 0o600)

    # 오래된 백업 정리
    _cleanup_old_backups(backup_dir, "claude", keep=5)
    _cleanup_old_backups(backup_dir, "credential", keep=5)

    # Replace oauthAccount
    try:
        set_oauth_account(new_oauth)
    except OSError as error:
        print(c(Colors.RED, f"  {error}"))
        return False

    # Replace Keychain credential (토큰 갱신 포함)
    credential_switched = False
    token_status = "no_credential"  # no_credential | fresh | refreshed | permanent_fail | transient_fail
    credential_file = account.get("credentialFile")

    # credentialFile이 null인 경우: 예상 파일명으로 디스크 확인 후 index 복구
    if not credential_file:
        expected_file = f"credential_{account['id']}.json"
        expected_path = ACCOUNTS_DIR / expected_file
        if expected_path.exists():
            # 파일은 있지만 index에 기록 안 됨 → index 복구
            credential_file = expected_file
            for i, acc in enumerate(index["accounts"]):
                if acc["id"] == account_id:
                    index["accounts"][i]["credentialFile"] = credential_file
                    break
            save_account_changes(before, index)
            log("INFO", f"switch: credentialFile index 복구됨 ({account['name']})")

    if credential_file:
        credential_path = ACCOUNTS_DIR / credential_file
        if credential_path.exists():
            new_credential, error = refresh_stored_credential(credential_path, account['id'], skip_fresh_check=True)
            if new_credential is not None and not error:
                token_status = "refreshed"
                log("INFO", f"switch: 토큰 갱신 성공 ({account['name']})")
            elif error and error.startswith("skip:"):
                # 락 충돌: 파일에서 직접 읽어서 사용
                if new_credential is None:
                    try:
                        new_credential = json.loads(credential_path.read_text())
                    except (json.JSONDecodeError, IOError):
                        new_credential = None
                token_status = "fresh"
            else:
                error_type = classify_refresh_error(error)
                token_status = "permanent_fail" if error_type == RefreshError.PERMANENT else "transient_fail"
                log("WARN", f"switch: 토큰 갱신 실패 ({account['name']}, {error_type}): {error}")
                # 실패해도 기존 credential 파일에서 읽어서 적용 시도
                try:
                    new_credential = json.loads(credential_path.read_text())
                except (json.JSONDecodeError, IOError):
                    new_credential = None

            try:
                credential_switched = bool(new_credential) and set_keychain_login(new_credential, read_keychain_item())
            except OSError as error:
                print(c(Colors.RED, f"  {error}"))

    # Update active account
    save_error = None
    try:
        with update_index() as latest:
            if any(acc["id"] == account_id for acc in latest["accounts"]):
                latest["activeAccountId"] = account_id
    except IndexBusyError as error:
        save_error = error

    # Plan 정보
    plan = account.get("plan", "?")
    plan_colors = {"Free": Colors.DIM, "Pro": Colors.CYAN, "Team": Colors.MAGENTA, "Max": Colors.YELLOW, "Max5": Colors.YELLOW, "Max20": Colors.GREEN}
    plan_badge = c(plan_colors.get(plan, Colors.DIM), f"[{plan}]")

    print()
    if save_error:
        print(c(Colors.YELLOW, f"  로그인은 {account['name']} 계정으로 바뀌었지만 목록의 활성 표시는 저장하지 못했습니다"))
        print(c(Colors.DIM, f"  {save_error}"))
    else:
        print(c(Colors.GREEN, f"  계정 전환 완료: {account['name']} {plan_badge}"))
    print(c(Colors.DIM, "  " + "─" * 40))
    print(f"  {account['email']}")

    if credential_switched:
        if token_status == "refreshed":
            print(f"  OAuth: {c(Colors.GREEN, '토큰 갱신 후 교체 완료')}")
        elif token_status == "permanent_fail":
            print(f"  OAuth: {c(Colors.RED, '토큰 만료 (재로그인 필요)')}")
            print(f"  {c(Colors.DIM, '→ /login 으로 재인증하세요')}")
        elif token_status == "transient_fail":
            print(f"  OAuth: {c(Colors.YELLOW, '토큰 갱신 실패 (네트워크 문제 가능)')}")
            print(f"  {c(Colors.DIM, '→ 네트워크 확인 후 /account check 로 상태를 확인하세요')}")
        else:
            print(f"  OAuth: {c(Colors.GREEN, '토큰 교체 완료')}")

        # 전환된 계정의 사용량 표시 (대화형에서 미리 가져온 데이터 우선 사용)
        real_usage = prefetched_usage
        if real_usage is None:
            try:
                real_usage = _fetch_usage_from_api()
            except Exception:
                pass  # 사용량 조회 실패 시 무시 (전환 자체는 성공)
        if real_usage:
            now = datetime.now(timezone.utc)
            for label, percentage, reset_at in claude_usage_rows(real_usage):
                bar = make_progress_bar(percentage, width=12)
                reset_str = ""
                if reset_at:
                    remaining = reset_at - now
                    if remaining.total_seconds() > 0:
                        hours = int(remaining.total_seconds() // 3600)
                        minutes = int((remaining.total_seconds() % 3600) // 60)
                        reset_str = f" | {c(Colors.CYAN, '⏱')} {format_time_remaining(hours, minutes)}"
                print(f"  {c(Colors.DIM, label)} {bar} {percentage}%{reset_str}")
    else:
        print(f"  OAuth: {c(Colors.YELLOW, '토큰 없음 (재로그인 필요)')}")
        print(f"  {c(Colors.DIM, '→ /login 후 /account:add 로 credential을 저장하세요')}")

    print()
    print(c(Colors.YELLOW, "  Claude Code를 재시작해야 변경사항이 적용됩니다."))
    print(c(Colors.DIM, "  터미널에서 'exit' 후 다시 'claude' 실행"))
    print()
    return True
