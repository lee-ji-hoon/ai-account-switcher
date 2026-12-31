"""
cmd_list: Display registered accounts with usage visualization
"""
import copy
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from ..config import ACCOUNTS_DIR
from ..ui import c, Colors, make_progress_bar, claude_usage_rows
from ..storage import load_index, save_account_changes, get_current_account
from ..keychain import get_keychain_credential
from ..token import TokenStatus
from ..api import _fetch_usage_from_api, fetch_organization
from ..account import estimate_plan, is_same_account, is_setup_token_account, _is_real_org, sync_organization_names
from .auto_cmd import print_auto_switch_line
from .setup_token_cmd import (
    active_setup_token_or_warn, print_claude_function_problem, print_setup_token_row, refresh_usage_on_screen,
)


def _get_token_expires_at(credential):
    """credential에서 토큰 만료 시간(datetime) 반환"""
    if not credential:
        return None
    oauth = credential.get("claudeAiOauth", {})
    expires_at = oauth.get("expiresAt")
    if not expires_at:
        return None
    # expiresAt은 밀리초 타임스탬프
    return datetime.fromtimestamp(expires_at / 1000)


def cmd_list():
    """등록된 계정 목록 표시 (사용량 시각화 포함)"""
    index = load_index()
    before = copy.deepcopy(index)
    current = get_current_account()
    current_email = current.get("emailAddress", "")
    current_plan = estimate_plan(current)

    def _is_current(acc):
        return is_same_account(acc, current)

    from ..agy_provider import (
        is_agy_available, fetch_agy_status, load_agy_index,
        get_current_agy_email, sync_active_agy_snapshot,
    )

    # AGY 조회를 Claude 조회와 동시에 시작해 전체 대기 시간을 줄인다.
    agy_available = is_agy_available()
    agy_executor = None
    agy_status_future = None
    if agy_available:
        agy_executor = ThreadPoolExecutor(max_workers=1)
        agy_status_future = agy_executor.submit(fetch_agy_status)

    # 헤더
    print()
    print(c(Colors.BOLD, "  Claude 계정 목록"))
    print(c(Colors.DIM, "  " + "─" * 55))
    print_auto_switch_line()
    active_setup_token = active_setup_token_or_warn(index)

    if not index["accounts"]:
        print(c(Colors.DIM, "  (등록된 계정 없음)"))
        print(c(Colors.DIM, "  /account add [이름] 으로 현재 계정을 저장하세요"))
    else:
        # 병렬로 모든 계정의 사용량 가져오기
        def fetch_account_usage(acc):
            """계정별 사용량 및 토큰 상태 가져오기 (401 시 자동 갱신 포함)"""
            is_current = _is_current(acc)
            if is_current:
                # 현재 계정: Keychain 사용, credential_file=None
                usage, token_status = _fetch_usage_from_api(include_token_status=True)
                # 현재 계정의 credential에서 만료 시간 가져오기
                current_cred = get_keychain_credential()
                expires_at = _get_token_expires_at(current_cred)
                organization = fetch_organization(current_cred) if token_status == TokenStatus.VALID else None
                return (acc["id"], usage, token_status, expires_at, organization)
            else:
                # 저장된 계정: credential 파일 사용
                cred_filename = acc.get("credentialFile")
                if cred_filename:
                    credential_path = ACCOUNTS_DIR / cred_filename
                    if credential_path.exists():
                        try:
                            credential = json.loads(credential_path.read_text())
                            # credential_file 전달하여 401 갱신 시 파일에 저장
                            usage, token_status = _fetch_usage_from_api(
                                credential,
                                include_token_status=True,
                                credential_file=credential_path
                            )
                            # 갱신 후 다시 읽어서 최신 만료 시간 가져오기
                            try:
                                updated_cred = json.loads(credential_path.read_text())
                                expires_at = _get_token_expires_at(updated_cred)
                            except Exception:
                                updated_cred = credential
                                expires_at = _get_token_expires_at(credential)
                            organization = fetch_organization(updated_cred) if token_status == TokenStatus.VALID else None
                            return (acc["id"], usage, token_status, expires_at, organization)
                        except Exception:
                            pass
                return (acc["id"], None, TokenStatus.NO_TOKEN, None, None)

        # 계정별 사용량 병렬 조회 (각 계정은 서로 다른 토큰 사용 → rate limit 독립)
        usage_map = {}
        token_status_map = {}
        expires_at_map = {}
        organization_map = {}

        refresh_usage_on_screen(index["accounts"])
        max_workers = min(len(index["accounts"]), 8)
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            for result in executor.map(fetch_account_usage, index["accounts"]):
                try:
                    acc_id, usage, token_status, expires_at, organization = result
                    usage_map[acc_id] = usage
                    token_status_map[acc_id] = token_status
                    expires_at_map[acc_id] = expires_at
                    organization_map[acc_id] = organization
                except Exception:
                    pass

        try:
            if sync_organization_names(index, organization_map):
                save_account_changes(before, index)
        except Exception:
            pass

        # 결과 출력
        for i, acc in enumerate(index["accounts"], 1):
            if is_setup_token_account(acc):
                print_setup_token_row(i, acc, active_setup_token)
                continue
            is_active = acc["id"] == index.get("activeAccountId")
            is_current = _is_current(acc)

            if is_current and active_setup_token:
                marker = c(Colors.DIM, "○")
                status = c(Colors.DIM, "/login 유지")
            elif is_active and is_current:
                marker = c(Colors.GREEN, "●")
                status = c(Colors.GREEN, "활성")
            elif is_current:
                marker = c(Colors.CYAN, "→")
                status = c(Colors.CYAN, "현재")
            elif is_active:
                marker = c(Colors.DIM, "○")
                status = c(Colors.DIM, "저장됨")
            else:
                marker = " "
                status = ""

            # Plan 정보 가져오기 — API planName 우선 (stale 방지)
            real_usage = usage_map.get(acc["id"])
            api_plan = real_usage.get("planName") if real_usage else None
            if api_plan:
                plan = api_plan
                # 저장된 플랜과 다르면 index 자동 업데이트
                if acc.get("plan") != api_plan:
                    acc["plan"] = api_plan
                    try:
                        save_account_changes(before, index)
                    except Exception:
                        pass
            elif "plan" in acc:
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

            # Plan 색상
            plan_colors = {
                "Free": Colors.DIM,
                "Pro": Colors.CYAN,
                "Team": Colors.MAGENTA,
                "Max": Colors.YELLOW,
                "Max5": Colors.YELLOW,
                "Max20": Colors.GREEN,
            }
            plan_badge = c(plan_colors.get(plan, Colors.DIM), f"[{plan}]")

            # 출력: [번호] ● name (org) [Plan] - 상태
            status_text = f" - {status}" if status else ""
            acc_org_name = acc.get("organizationName", "")
            org_badge = f" {c(Colors.MAGENTA, f'@{acc_org_name}')}" if _is_real_org(acc_org_name) else ""
            print(f"  [{i}] {marker} {acc['name']}{org_badge} {plan_badge}{status_text}")
            print(f"      {c(Colors.DIM, acc['email'])}")

            # 사용량 표시 (미리 가져온 데이터 사용)
            token_status = token_status_map.get(acc["id"], TokenStatus.NO_TOKEN)
            expires_at = expires_at_map.get(acc["id"])

            # 토큰 상태에 따른 경고 표시
            if token_status == TokenStatus.EXPIRED:
                print(f"      {c(Colors.RED, '⚠ 토큰 만료')} - {c(Colors.YELLOW, '재로그인 필요')}")
            elif token_status == TokenStatus.INVALID:
                print(f"      {c(Colors.RED, '⚠ 토큰 무효')} - {c(Colors.YELLOW, '재로그인 필요')}")
            elif token_status == TokenStatus.NO_TOKEN:
                print(f"      {c(Colors.DIM, '(credential 없음)')}")
            elif token_status == TokenStatus.ERROR:
                print(f"      {c(Colors.YELLOW, '⚠ 연결 오류')} - {c(Colors.DIM, '네트워크 확인 필요')}")
            elif token_status == TokenStatus.VALID and not real_usage:
                # 토큰은 유효하지만 사용량 조회 실패 (429 rate limit 등)
                if expires_at:
                    now_local = datetime.now()
                    remaining = expires_at - now_local
                    if remaining.total_seconds() > 0:
                        hours = int(remaining.total_seconds() // 3600)
                        minutes = int((remaining.total_seconds() % 3600) // 60)
                        expire_str = f"{hours}h {minutes}m" if hours >= 1 else f"{minutes}m"
                        print(f"      {c(Colors.DIM, '토큰')} {c(Colors.DIM, f'🔑 {expire_str} 후 만료')}")
                else:
                    print(f"      {c(Colors.DIM, '(사용량 조회 일시 실패)')}")
            elif real_usage:
                # 실제 API 데이터 사용
                # API가 반환하는 resetAt은 timezone-aware(UTC)이므로 now도 aware로 생성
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

                # 토큰 만료 시간 표시
                if expires_at:
                    now_local = datetime.now()
                    remaining = expires_at - now_local
                    if remaining.total_seconds() > 0:
                        hours = int(remaining.total_seconds() // 3600)
                        minutes = int((remaining.total_seconds() % 3600) // 60)
                        # 1시간 이내면 경고 색상
                        if hours < 1:
                            expire_color = Colors.YELLOW
                            expire_str = f"{minutes}m"
                        else:
                            expire_color = Colors.DIM
                            expire_str = f"{hours}h {minutes}m"
                        print(f"      {c(Colors.DIM, '토큰')} {c(expire_color, f'🔑 {expire_str} 후 만료')}")

        if active_setup_token:
            print_claude_function_problem()

    # Codex 섹션
    from ..codex_provider import (
        is_codex_available, load_codex_index, get_current_codex_account_id,
        get_codex_token_status, CODEX_ACCOUNTS_DIR, read_codex_auth, get_codex_auth_info,
        fetch_codex_usage, sync_active_codex_snapshot,
    )

    def _disp_len(s):
        import unicodedata
        return sum(2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1 for ch in s)

    def _pad_label(s, width):
        return s + ' ' * max(0, width - _disp_len(s))

    def _codex_window_label(window):
        try:
            seconds = int(window.get("limit_window_seconds"))
        except (TypeError, ValueError):
            return "제한"
        windows = (
            (18000, "5h"),
            (86400, "일간"),
            (604800, "주간"),
            (2592000, "월간"),
            (31536000, "연간"),
        )
        for expected, label in windows:
            if abs(seconds - expected) <= expected * 0.05:
                return label
        return "제한"

    def _print_codex_usage_rows(rows):
        """rows: list of (label, window_dict). 레이블 너비 자동 정렬."""
        if not rows:
            return
        max_w = max(_disp_len(label) for label, _ in rows)
        for label, window in rows:
            try:
                used_pct = float(window.get("used_percent", 0))
            except (TypeError, ValueError):
                used_pct = 0.0
            bar = make_progress_bar(used_pct, width=12)
            try:
                reset_seconds = int(window.get("reset_after_seconds", 0))
            except (TypeError, ValueError):
                reset_seconds = 0
            reset_suffix = ""
            if reset_seconds > 0:
                hours = reset_seconds // 3600
                minutes = (reset_seconds % 3600) // 60
                reset_suffix = f" | {c(Colors.CYAN, '⏱')} {hours}h {minutes}m"
            padded = _pad_label(label, max_w)
            print(f"      {c(Colors.DIM, padded)} {bar} {used_pct:g}%{reset_suffix}")

    claude_count = len(index["accounts"])
    codex_count = 0

    if is_codex_available():
        # 목록을 그리기 전에 Codex CLI가 갱신한 활성 auth를 소유 계정 스냅샷에 반영한다.
        sync_active_codex_snapshot()
        codex_index = load_codex_index()
        codex_accounts = codex_index.get("accounts", [])
        codex_count = len(codex_accounts)
        if codex_accounts:
            current_codex_id = get_current_codex_account_id()
            print()
            print(f"  {c(Colors.DIM, 'Codex')}")
            for j, acc in enumerate(codex_accounts, claude_count + 1):
                is_current = acc.get("account_id") == current_codex_id
                marker = c(Colors.GREEN, "●") if is_current else " "

                # JWT에서 실시간 name/email/plan 추출 (저장된 값 fallback)
                auth_file = CODEX_ACCOUNTS_DIR / f"auth_{acc['id']}.json"
                auth_data = read_codex_auth() if is_current else read_codex_auth(auth_file)
                if not auth_data and is_current:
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
                status_str = c(Colors.GREEN, "활성") if is_current else ""
                status_text = f" - {status_str}" if status_str else ""
                print(f"  [{j}] {marker} {display_name} {plan_badge}{status_text}")
                if display_email:
                    print(f"      {c(Colors.DIM, display_email)}")

                # 사용량 조회 (auth_data 있는 경우) — 레이블 모아서 한번에 정렬 출력
                usage_data = fetch_codex_usage(auth_data) if auth_data else None
                if usage_data:
                    rows = []
                    rl = usage_data.get("rate_limit") or {}
                    for key in ("primary_window", "secondary_window"):
                        window = rl.get(key)
                        if window:
                            rows.append((_codex_window_label(window), window))
                    for extra in usage_data.get("additional_rate_limits") or []:
                        short_name = extra.get("limit_name", "") or ""
                        if "Spark" in short_name:
                            continue
                        short_name = short_name.replace("GPT-5.3-Codex-", "").replace("GPT-5-Codex-", "")
                        erl = extra.get("rate_limit") or {}
                        for key in ("primary_window", "secondary_window"):
                            window = erl.get(key)
                            if window:
                                label = f"{short_name} {_codex_window_label(window)}".strip()
                                rows.append((label, window))
                    _print_codex_usage_rows(rows)

                ts = get_codex_token_status(acc)
                if ts == "expired":
                    print(f"      {c(Colors.RED, '⚠ 토큰 만료')} - {c(Colors.YELLOW, 'codex login 필요')}")
                elif ts == "expiring":
                    print(f"      {c(Colors.YELLOW, '⚠ 24시간 내 만료')}")
                elif ts == "no_auth":
                    print(f"      {c(Colors.DIM, '(인증 파일 없음)')}")
                else:
                    if auth_data and auth_data.get("last_refresh"):
                        try:
                            from datetime import timedelta as _td
                            dt = datetime.strptime(auth_data["last_refresh"][:19], "%Y-%m-%dT%H:%M:%S")
                            expiry = dt + _td(hours=240)
                            remaining = expiry - datetime.utcnow()
                            days = int(remaining.total_seconds() // 86400)
                            hrs = int((remaining.total_seconds() % 86400) // 3600)
                            expire_color = Colors.YELLOW if days < 1 else Colors.DIM
                            print(f"      {c(Colors.DIM, '토큰')} {c(expire_color, f'🔑 {days}d {hrs}h 후 만료')}")
                        except Exception:
                            pass

    # ── Grok (x.ai) ────────────────────────────────────────────────
    # 사용량 %·재설정 시각은 API가 없어(실측: /v1/usage 등 404) 가져오지 못한다.
    # 대신 최소 요청 1회로 "지금 쓸 수 있나"를 판정한다 — 403 spending-limit은
    # 인증 실패가 아니라 한도 소진이라, 구분해야 재로그인 삽질을 막는다.
    from ..grok_provider import (
        is_grok_available, load_grok_accounts, get_grok_token_status,
        probe_grok_entitlement, STATUS_LABELS, GROK_USAGE_URL,
    )

    if is_grok_available():
        grok_accounts = load_grok_accounts()
        if grok_accounts:
            print()
            print(f"  {c(Colors.DIM, 'Grok')}")
            for acc in grok_accounts:
                label = acc.get("name") or acc.get("email") or "(unknown)"
                print(f"    {c(Colors.CYAN, label)} {c(Colors.DIM, acc.get('email', ''))}")

                state, detail = probe_grok_entitlement(acc.get("access_token", ""))
                text = STATUS_LABELS.get(state, state)
                if state == "ok":
                    print(f"      {c(Colors.GREEN, '● ' + text)}")
                elif state == "quota_exhausted":
                    print(f"      {c(Colors.RED, '● ' + text)} - {c(Colors.YELLOW, GROK_USAGE_URL)}")
                    print(f"      {c(Colors.DIM, '재설정 시각·일회성 리셋 티켓은 위 페이지에서만 확인된다')}")
                elif state == "unauthorized":
                    print(f"      {c(Colors.RED, '● ' + text)} - {c(Colors.YELLOW, 'grok 재로그인 필요')}")
                else:
                    print(f"      {c(Colors.DIM, '● ' + text)} {c(Colors.DIM, detail[:60])}")

                ts = get_grok_token_status(acc)
                if ts == "expired":
                    print(f"      {c(Colors.DIM, '토큰')} {c(Colors.DIM, '만료 — grok CLI 실행 시 자동 갱신')}")
                elif ts == "expiring":
                    print(f"      {c(Colors.DIM, '토큰')} {c(Colors.YELLOW, '1시간 내 만료')}")

    # ── AGY (Antigravity / Gemini) ─────────────────────────────────
    def _print_agy_usage(agy_status):
        if agy_status.get("status") == "ok":
            windows = agy_status.get("windows") or []
            if windows:
                now_utc = datetime.now(timezone.utc)
                max_w = max(_disp_len(row["label"]) for row in windows)
                for row in windows:
                    used_pct = float(row.get("used_percent", 0.0))
                    bar = make_progress_bar(used_pct, width=12)
                    reset_suffix = ""
                    reset_at = row.get("reset_at")
                    if reset_at is not None:
                        remaining = reset_at - now_utc
                        if remaining.total_seconds() > 0:
                            hours = int(remaining.total_seconds() // 3600)
                            minutes = int((remaining.total_seconds() % 3600) // 60)
                            reset_suffix = f" | {c(Colors.CYAN, '⏱')} {hours}h {minutes}m"
                    padded = _pad_label(row["label"], max_w)
                    print(f"      {c(Colors.DIM, padded)} {bar} {round(used_pct)}%{reset_suffix}")
            remaining_credits = agy_status.get("remaining_credits")
            if remaining_credits is not None:
                print(f"      {c(Colors.DIM, '크레딧')} {remaining_credits}")
        else:
            print(f"      {c(Colors.RED, '● 확인 실패')} - {c(Colors.YELLOW, 'agy 로그인 또는 상태 확인 필요')}")

    if agy_available:
        sync_active_agy_snapshot()
        agy_index = load_agy_index()
        agy_accounts = agy_index.get("accounts", [])
        current_agy_email = get_current_agy_email()
        agy_status = agy_status_future.result() if agy_status_future is not None else fetch_agy_status()
        if agy_executor is not None:
            agy_executor.shutdown(wait=False)

        print()
        print(f"  {c(Colors.DIM, 'AGY')}")
        if agy_accounts:
            for k, acc in enumerate(agy_accounts, claude_count + codex_count + 1):
                is_current_agy = bool(current_agy_email and acc.get("email") == current_agy_email)
                marker = c(Colors.GREEN, "●") if is_current_agy else " "
                status_str = c(Colors.GREEN, "활성") if is_current_agy else ""
                status_text = f" - {status_str}" if status_str else ""
                print(f"  [{k}] {marker} {acc.get('name', acc['id'])} {c(Colors.CYAN, '[AGY]')}{status_text}")
                if acc.get("email"):
                    print(f"      {c(Colors.DIM, acc['email'])}")
                if is_current_agy:
                    _print_agy_usage(agy_status)
        else:
            if agy_status.get("status") == "ok":
                label = current_agy_email or "Antigravity"
                print(f"    {c(Colors.GREEN, '●')} {label} {c(Colors.CYAN, '[AGY]')}")
                _print_agy_usage(agy_status)
                print(f"      {c(Colors.DIM, 'account add 로 현재 AGY 계정을 저장하면 전환할 수 있습니다')}")
            else:
                print(f"    {c(Colors.RED, '● 확인 실패')} - {c(Colors.YELLOW, 'agy 로그인 또는 상태 확인 필요')}")

    print(c(Colors.DIM, "  " + "─" * 55))

    if not current_email and not active_setup_token:
        print()
        print(c(Colors.YELLOW, "  현재 로그인된 계정이 없습니다."))

    print()
