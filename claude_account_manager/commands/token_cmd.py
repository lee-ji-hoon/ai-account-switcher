"""
cmd_check, cmd_refresh_all, cmd_refresh_expiring: Token management commands
"""
import fcntl
import json
import os
from datetime import datetime, timedelta

from ..config import ACCOUNTS_DIR, SOFT_BLOCK_TTL_HOURS
from ..ui import c, Colors
from ..storage import load_index, save_index, get_current_account
from ..keychain import get_keychain_credential
from ..token import TokenStatus, check_token_status, refresh_access_token, refresh_stored_credential, persist_credential_file, is_token_expiring_soon, is_token_expired, is_token_fresh, is_credential_valid, classify_refresh_error, RefreshError
from ..api import _fetch_usage_from_api
from ..account import detect_plan_from_credential, is_same_account
from ..owner import credential_matches_slot
from ..logger import log, log_token_info
from ..setup_token import SetupTokenError, active_account
from ..setup_token_usage import BY_HAND, refresh as refresh_setup_token_usage
from .setup_token_cmd import print_setup_token_status


def _is_soft_blocked(acc):
    """계정이 soft-block 상태인지 확인

    TTL 경과 시 자동 해제 (False 반환).
    """
    block = acc.get("refreshSoftBlock")
    if not block:
        return False
    try:
        until = datetime.fromisoformat(block["until"])
        if datetime.now() >= until:
            # TTL 경과 → 자동 해제
            acc.pop("refreshSoftBlock", None)
            return False
        return True
    except (KeyError, ValueError, TypeError):
        acc.pop("refreshSoftBlock", None)
        return False


def _set_soft_block(acc, reason):
    """영구 실패 시 soft-block 설정 (TTL 기반)"""
    now = datetime.now()
    acc["refreshSoftBlock"] = {
        "until": (now + timedelta(hours=SOFT_BLOCK_TTL_HOURS)).isoformat(),
        "reason": reason,
        "failedAt": now.isoformat()
    }
    log("INFO", f"[{acc['id']}] soft-block 설정 ({SOFT_BLOCK_TTL_HOURS}시간 TTL, reason={reason})")


def _safe_refresh_credential(credential_path, acc_id, skip_fresh_check=False, rejected_access_token=None):
    """파일 락을 사용하여 credential을 안전하게 갱신

    동시에 여러 프로세스가 같은 refresh token을 사용하는 것을 방지합니다.
    Non-blocking 락을 사용하여 다른 프로세스가 갱신 중이면 스킵합니다.

    Args:
        credential_path: credential 파일 경로 (Path 객체)
        acc_id: 계정 ID (로깅용)
        skip_fresh_check: True이면 토큰 신선도 체크를 건너뛰고 항상 갱신 시도
        rejected_access_token: API가 401로 거절한 토큰. 파일이 이미 다른 토큰이면 갱신하지 않고 그 토큰을 반환

    Returns:
        tuple: (new_credential or None, error_message or None)
    """
    # cc-fleet single-owner refresh: 컨테이너가 refresh owner인 계정은 mac 자동 회전 skip.
    # 단일 choke-point — cmd_refresh_all / cmd_refresh_expiring(매 프롬프트 hook) / switch 모든 경로 커버.
    if acc_id in _cc_fleet_accounts():
        log("INFO", f"[{acc_id}] cc-fleet 전용 → refresh skip (single-owner)")
        return None, "skip:fleet"

    lock_path = credential_path.parent / f"{credential_path.name}.lock"
    lock_fd = None

    try:
        # 1. 락 획득. 전환은 기다린다: 갱신 중인 파일을 읽으면 이미 소비된 토큰을 Keychain에 넣는다.
        lock_fd = open(lock_path, "w")
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX if skip_fresh_check else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (IOError, OSError):
            # 다른 프로세스가 갱신 중 → 스킵
            log("INFO", f"[{acc_id}] 락 획득 실패 → 다른 프로세스 갱신 중")
            return None, "skip:locked"

        # 2. 락 획득 후 credential 파일 다시 읽기 (다른 프로세스가 이미 갱신했을 수 있음)
        try:
            credential = json.loads(credential_path.read_text())
        except (json.JSONDecodeError, IOError):
            return None, "credential 파일 읽기 실패"

        # 3. 토큰 신선도 체크 (잔여 > 7시간이면 최근 갱신된 것)
        if rejected_access_token is not None:
            if credential.get("claudeAiOauth", {}).get("accessToken") != rejected_access_token:
                log("INFO", f"[{acc_id}] 다른 프로세스가 이미 갱신함 → 저장된 토큰 사용")
                return credential, "skip:rotated"
        elif not skip_fresh_check:
            if is_token_fresh(credential):
                log("INFO", f"[{acc_id}] 토큰 신선 → 스킵")
                return credential, "skip:fresh"

        # 4. refresh_access_token 호출
        log_token_info(acc_id, credential, "갱신 전 ")
        new_credential, error = refresh_access_token(credential)

        if new_credential and not error:
            # 5. 성공 → 원본을 truncate하지 않는 원자적 저장. replace 실패 시
            # 회전된 one-time token은 private recovery 파일에 남는다.
            saved, recovery_path = persist_credential_file(
                new_credential, credential_path
            )
            if not saved:
                if recovery_path:
                    return new_credential, "파일 저장 실패; 새 credential 복구 파일: %s" % recovery_path
                return new_credential, "파일 저장 실패; 새 credential 복구도 실패"
            log_token_info(acc_id, new_credential, "갱신 후 ")
            return new_credential, None

        if new_credential and error:
            return new_credential, error

        # 6. 실패 → 파일 다시 읽기 (다른 프로세스가 갱신했을 수 있음)
        log("WARN", f"[{acc_id}] 갱신 실패: {error}")
        try:
            reread_credential = json.loads(credential_path.read_text())
            if is_token_fresh(reread_credential):
                log("INFO", f"[{acc_id}] 실패했지만 파일 토큰 신선 → 다른 프로세스가 갱신한 듯")
                return reread_credential, "skip:fresh_after_fail"
        except (json.JSONDecodeError, IOError):
            pass

        # 에러 분류: 영구 실패면 접두사 마킹
        error_type = classify_refresh_error(error)
        if error_type == RefreshError.PERMANENT:
            return None, f"permanent:{error}"
        return None, error

    finally:
        # 락 해제. 락 파일을 지우면 다음 프로세스가 새 파일로 락을 따로 잡으므로 남겨 둔다.
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                lock_fd.close()
            except Exception:
                pass


def cmd_check():
    """현재 OAuth 토큰 상태 확인"""
    print()
    print(c(Colors.BOLD, "  OAuth 토큰 상태 확인"))
    print(c(Colors.DIM, "  " + "─" * 50))

    try:
        active_setup_token = active_account()
    except SetupTokenError as error:
        print(c(Colors.RED, f"  {error}"))
        return
    if active_setup_token:
        refresh_setup_token_usage([active_setup_token], BY_HAND)
        print_setup_token_status(active_setup_token)
        print()
        return

    current = get_current_account()
    current_email = current.get("emailAddress", "")

    if not current_email:
        print(f"  {c(Colors.YELLOW, '현재 로그인된 계정이 없습니다.')}")
        print()
        return

    print(f"  계정: {current_email}")
    print()

    # 현재 토큰 상태 확인
    token_status, message = check_token_status()

    if token_status == TokenStatus.VALID:
        print(f"  {c(Colors.GREEN, '✓')} 토큰 상태: {c(Colors.GREEN, '유효')}")
        # 추가로 사용량 정보도 표시
        usage = _fetch_usage_from_api()
        if usage:
            print()
            if usage["fiveHour"] is not None:
                print(f"  현재 세션 사용량: {usage['fiveHour']}%")
            if usage["sevenDay"] is not None:
                print(f"  주간 사용량: {usage['sevenDay']}%")
            for limit in usage.get("scopedLimits") or []:
                print(f"  {limit['label']} 주간 사용량: {limit['percent']}%")
    elif token_status == TokenStatus.REFRESHED:
        print(f"  {c(Colors.GREEN, '✓')} 토큰 상태: {c(Colors.GREEN, '자동 갱신됨')}")
        print(f"  {c(Colors.CYAN, '→')} {message}")
        # 갱신 후 사용량 정보 표시
        usage = _fetch_usage_from_api()
        if usage:
            print()
            if usage["fiveHour"] is not None:
                print(f"  현재 세션 사용량: {usage['fiveHour']}%")
            if usage["sevenDay"] is not None:
                print(f"  주간 사용량: {usage['sevenDay']}%")
            for limit in usage.get("scopedLimits") or []:
                print(f"  {limit['label']} 주간 사용량: {limit['percent']}%")
    elif token_status == TokenStatus.EXPIRED:
        print(f"  {c(Colors.RED, '✗')} 토큰 상태: {c(Colors.RED, '만료됨')}")
        print()
        print(f"  {c(Colors.YELLOW, '해결 방법:')}")
        print(f"    1. Claude Code에서 {c(Colors.CYAN, '/logout')} 실행")
        print(f"    2. {c(Colors.CYAN, '/login')} 으로 재로그인")
        print(f"    3. {c(Colors.CYAN, 'account add')} 로 토큰 다시 저장")
    elif token_status == TokenStatus.INVALID:
        print(f"  {c(Colors.RED, '✗')} 토큰 상태: {c(Colors.RED, '무효')}")
        print()
        print(f"  {c(Colors.YELLOW, '해결 방법:')}")
        print(f"    1. Claude Code에서 {c(Colors.CYAN, '/logout')} 실행")
        print(f"    2. {c(Colors.CYAN, '/login')} 으로 재로그인")
        print(f"    3. {c(Colors.CYAN, 'account add')} 로 토큰 다시 저장")
    elif token_status == TokenStatus.NO_TOKEN:
        print(f"  {c(Colors.YELLOW, '!')} 토큰 상태: {c(Colors.YELLOW, '토큰 없음')}")
        print()
        print(f"  {c(Colors.DIM, 'Keychain에 저장된 토큰이 없습니다.')}")
    else:
        print(f"  {c(Colors.YELLOW, '?')} 토큰 상태: {c(Colors.YELLOW, '확인 불가')}")
        if message:
            print(f"  {c(Colors.DIM, message)}")

    print(c(Colors.DIM, "  " + "─" * 50))
    print()


def _auto_migrate(index, current):
    """세션 시작 시 자동 마이그레이션

    레거시 필드 정리 및 누락된 credential 파일 복구.
    """
    migrated = False

    for acc in index["accounts"]:
        # v2.3.0: refreshBlocked 레거시 필드 제거
        if acc.get("refreshBlocked") is not None or acc.get("refreshBlockedAt") is not None:
            acc.pop("refreshBlocked", None)
            acc.pop("refreshBlockedAt", None)
            migrated = True
            log("INFO", f"[migrate] {acc['id']}: refreshBlocked 레거시 필드 제거")

        # credentialFile이 null인 계정 복구
        if not acc.get("credentialFile"):
            cred_file = f"credential_{acc['id']}.json"
            cred_path = ACCOUNTS_DIR / cred_file

            if current and is_same_account(acc, current):
                # 현재 활성 계정: Keychain에서 credential 저장 (소유자 검증 후)
                keychain_cred = get_keychain_credential()
                if keychain_cred and is_credential_valid(keychain_cred):
                    if credential_matches_slot(keychain_cred, acc) is not True:
                        log("WARN", f"[migrate] {acc['id']}: Keychain 토큰 소유자 불일치/확인불가 → credential 생성 스킵")
                    else:
                        saved, recovery_path = persist_credential_file(
                            keychain_cred, cred_path
                        )
                        if saved:
                            acc["credentialFile"] = cred_file
                            migrated = True
                            log("INFO", f"[migrate] {acc['id']}: credential 파일 생성 (keychain)")
                            print(f"[migrate] {acc['id']}: credential 저장됨")
                        else:
                            log("WARN", f"[migrate] {acc['id']}: credential 저장 실패 (recovery={recovery_path})")
            elif cred_path.exists():
                # 비활성 계정: 디스크에 파일이 있으면 index만 복구
                acc["credentialFile"] = cred_file
                migrated = True
                log("INFO", f"[migrate] {acc['id']}: credentialFile index 복구")
                print(f"[migrate] {acc['id']}: credentialFile 복구됨")

    if migrated:
        save_index(index)


def _cc_fleet_accounts():
    """cc-fleet single-owner refresh: **현재 lease된**(컨테이너가 refresh owner인) 계정 집합.
    lease 중인 계정만 mac 자동 refresh에서 제외(토큰 회전 충돌 방지). down 상태(lease 없음)면
    mac이 정상 refresh → 다음 up 위해 토큰 신선 유지(무조건 제외 시 down 토큰이 썩는 순환 회피).
    데이터 소스=~/cc-fleet/lease/<id>.lock (없으면 빈 집합 — 영향 0)."""
    import os, glob
    out = set()
    try:
        for p in glob.glob(os.path.expanduser("~/cc-fleet/lease/*.lock")):
            out.add(os.path.basename(p)[:-5])  # strip ".lock"
    except Exception:
        pass
    return out


def cmd_refresh_all():
    """모든 등록된 계정의 토큰 갱신 (Hook용, 비대화형)

    세션 시작 시 모든 계정을 무조건 갱신하여:
    - 장기간 미사용 계정의 토큰 만료 방지
    - 세션 중간에 토큰 만료되는 상황 방지
    - 모든 계정이 항상 최신 토큰 유지

    Returns:
        int: 갱신 성공한 계정 수
    """
    index = load_index()
    if not index["accounts"]:
        log("INFO", "cmd_refresh_all: 등록된 계정 없음")
        return 0

    # 자동 마이그레이션 (v2.2.6+: keychain -a 수정 후 복구)
    current = get_current_account()
    _auto_migrate(index, current)
    # 마이그레이션 후 index 다시 읽기 (save 되었을 수 있음)
    index = load_index()

    log("INFO", f"=== SessionStart: cmd_refresh_all 시작 (계정 {len(index['accounts'])}개) ===")
    refreshed_count = 0
    skipped_count = 0
    error_count = 0
    fleet = _cc_fleet_accounts()

    for acc in index["accounts"]:
        # cc-fleet single-owner refresh: fleet 전용 계정은 컨테이너가 refresh owner → mac skip
        if acc.get("id") in fleet:
            log("INFO", f"[{acc.get('id')}] cc-fleet 전용 → refresh skip (single-owner)")
            skipped_count += 1
            continue
        credential_file = acc.get("credentialFile")
        if not credential_file:
            continue

        credential_path = ACCOUNTS_DIR / credential_file

        # 현재 로그인된 계정 처리
        if current and is_same_account(acc, current):
            # Keychain에서 최신 토큰 가져와서 저장
            current_credential = get_keychain_credential()
            if current_credential:
                # 유효성 검증: 불완전한 credential 저장 방지
                if not is_credential_valid(current_credential):
                    log("WARN", f"[{acc['id']}] Keychain credential 불완전 → 파일 저장 스킵")
                    skipped_count += 1
                    continue

                # 소유자 검증: switch나 /login 직후 claude.json↔Keychain desync 윈도우에
                # 다른 계정 토큰이 이 슬롯에 저장되는 교차 오염 방지
                owner_ok = credential_matches_slot(current_credential, acc)
                if owner_ok is not True:
                    if owner_ok is False:
                        log("WARN", f"[{acc['id']}] Keychain 토큰 소유자 불일치 → 저장 스킵 (교차 오염 방지)")
                        print(f"[refresh] {acc['id']}: Keychain 토큰이 다른 계정 소유 → 저장 스킵")
                    else:
                        log("WARN", f"[{acc['id']}] 토큰 소유자 확인 불가 → 저장 스킵 (다음 세션 재시도)")
                    skipped_count += 1
                    continue

                lock_path = credential_path.parent / f"{credential_path.name}.lock"
                lock_fd = None
                locked = False
                stored = False
                try:
                    lock_fd = open(lock_path, "w")
                    try:
                        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                    except (IOError, OSError):
                        log("WARN", f"[{acc['id']}] 현재 계정 credential 락 획득 실패 → 스킵")

                    if locked:
                        stored, recovery_path = persist_credential_file(
                            current_credential, credential_path
                        )
                        if not stored:
                            log("WARN", f"[{acc['id']}] 현재 계정 credential 저장 실패 (recovery={recovery_path})")
                finally:
                    if lock_fd is not None:
                        try:
                            fcntl.flock(lock_fd, fcntl.LOCK_UN)
                            lock_fd.close()
                        except Exception:
                            pass

                if not stored:
                    skipped_count += 1
                    continue

                # Plan도 갱신
                detected_plan = detect_plan_from_credential(current_credential)
                acc["plan"] = detected_plan

                refreshed_count += 1
                log_token_info(acc["id"], current_credential, "현재 계정 저장 ")
                print(f"[refresh] {acc['id']}: 현재 계정 토큰 저장됨 [{detected_plan}]")
            else:
                log("WARN", f"[{acc['id']}] 현재 계정이지만 Keychain credential 없음")
            continue

        # 다른 계정은 안전한 갱신 (파일 락 + 신선도 체크)
        if not credential_path.exists():
            log("WARN", f"[{acc['id']}] credential 파일 없음: {credential_file}")
            continue

        # Soft-block 확인: TTL 경과 시 자동 해제 후 1회 재시도 허용
        if _is_soft_blocked(acc):
            block = acc["refreshSoftBlock"]
            log("INFO", f"[{acc['id']}] soft-block 활성 (until={block['until']}, reason={block['reason']}) → 스킵")
            print(f"[refresh] {acc['id']}: 토큰 만료 - 해당 계정으로 재로그인 후 /account:add 필요")
            skipped_count += 1
            continue

        new_credential, error = refresh_stored_credential(credential_path, acc["id"])

        if error and error.startswith("skip:"):
            # 스킵된 경우 (락 획득 실패 또는 이미 신선한 토큰)
            skipped_count += 1
            reason = error.split(":", 1)[1]
            if reason == "locked":
                print(f"[refresh] {acc['id']}: 다른 프로세스 갱신 중 → 스킵")
            elif reason in ("fresh", "fresh_after_fail"):
                # 이미 신선한 토큰 → Plan 업데이트만
                if new_credential:
                    detected_plan = detect_plan_from_credential(new_credential)
                    acc["plan"] = detected_plan
                print(f"[refresh] {acc['id']}: 최근 갱신됨 → 스킵 [{acc.get('plan', '?')}]")
            continue

        if new_credential and not error:
            # 갱신 성공 → soft-block 해제 (TTL 재시도로 성공한 경우)
            acc.pop("refreshSoftBlock", None)

            # Plan도 갱신
            detected_plan = detect_plan_from_credential(new_credential)
            acc["plan"] = detected_plan

            refreshed_count += 1
            print(f"[refresh] {acc['id']}: 토큰 갱신됨 [{detected_plan}]")
        elif error:
            actual_error = error[len("permanent:"):] if error.startswith("permanent:") else error
            is_permanent = error.startswith("permanent:")
            log("ERROR", f"[{acc['id']}] 갱신 실패 ({'영구' if is_permanent else '일시'}): {actual_error}")
            if is_permanent:
                _set_soft_block(acc, actual_error)
                print(f"[refresh] {acc['id']}: 토큰 만료 - 해당 계정으로 재로그인 후 /account:add 필요")
            else:
                print(f"[refresh] {acc['id']}: 갱신 실패 - {actual_error}")
            error_count += 1

    # index 저장 (Plan 정보 갱신)
    save_index(index)

    log("INFO", f"cmd_refresh_all 완료 (갱신: {refreshed_count}, 스킵: {skipped_count}, 실패: {error_count})")
    return refreshed_count


def cmd_refresh_expiring(hours=1):
    """만료 임박 토큰만 갱신 (UserPromptSubmit Hook용)

    세션 중간에 토큰 만료를 방지하기 위해,
    만료 N시간 이내인 토큰만 선택적으로 갱신합니다.

    Args:
        hours: 만료 임박 기준 시간 (기본 1시간)

    Returns:
        int: 갱신 성공한 계정 수
    """
    index = load_index()
    if not index["accounts"]:
        return 0

    log("INFO", f"--- PromptSubmit: cmd_refresh_expiring 시작 (기준: {hours}시간) ---")
    refreshed_count = 0
    expiring_found = 0
    current = get_current_account()

    # 현재 계정: Keychain → 파일 credential 동기화
    # Claude CLI가 자체적으로 토큰을 갱신하면 Keychain만 업데이트됨
    # account manager의 파일은 stale 상태가 됨 → 여기서 동기화 (이슈 #12)
    if current:
        for acc in index["accounts"]:
            if is_same_account(acc, current):
                # cc-fleet single-owner: fleet 계정이 현재 전역계정이어도 컨테이너가 owner →
                # Keychain→파일 동기화 skip (choke-point를 안 타는 current-account 경로 가드).
                if acc.get("id") in _cc_fleet_accounts():
                    log("INFO", f"[{acc['id']}] cc-fleet 전용 → current Keychain 동기화 skip (single-owner)")
                    continue
                credential_file = acc.get("credentialFile")
                if credential_file:
                    credential_path = ACCOUNTS_DIR / credential_file
                    kc_cred = get_keychain_credential()
                    if kc_cred and is_credential_valid(kc_cred):
                        kc_expires = kc_cred.get("claudeAiOauth", {}).get("expiresAt", 0)
                        try:
                            file_cred = json.loads(credential_path.read_text())
                            file_expires = file_cred.get("claudeAiOauth", {}).get("expiresAt", 0)
                        except (json.JSONDecodeError, IOError, FileNotFoundError):
                            file_expires = 0
                        if kc_expires > file_expires:
                            # 소유자 검증: desync 윈도우 교차 오염 방지 (cmd_refresh_all과 동일)
                            if credential_matches_slot(kc_cred, acc) is not True:
                                log("WARN", f"[{acc['id']}] Keychain 토큰 소유자 불일치/확인불가 → 동기화 스킵")
                            else:
                                saved, recovery_path = persist_credential_file(
                                    kc_cred, credential_path
                                )
                                if saved:
                                    log("INFO", f"[{acc['id']}] Keychain → 파일 credential 동기화")
                                else:
                                    log("WARN", f"[{acc['id']}] credential 동기화 실패 (recovery={recovery_path})")
                break

    for acc in index["accounts"]:
        # 현재 계정은 스킵 (이미 활성 상태)
        if current and is_same_account(acc, current):
            continue

        credential_file = acc.get("credentialFile")
        if not credential_file:
            continue

        credential_path = ACCOUNTS_DIR / credential_file
        if not credential_path.exists():
            continue

        # 만료 임박 여부 먼저 확인 (락 획득 전 빠른 필터링)
        try:
            credential = json.loads(credential_path.read_text())
        except (json.JSONDecodeError, IOError):
            continue

        if not is_token_expiring_soon(credential, hours=hours):
            continue

        # 이미 만료된 토큰은 SessionStart(cmd_refresh_all)에서 처리 → 여기선 스킵 (#14)
        if is_token_expired(credential):
            log("INFO", f"[{acc['id']}] 이미 만료된 토큰 → PromptSubmit에서 스킵 (SessionStart 담당)")
            continue

        # Soft-block 확인: 영구 실패한 토큰 재시도 방지 (#13)
        if _is_soft_blocked(acc):
            log("INFO", f"[{acc['id']}] soft-block 활성 → PromptSubmit에서 스킵")
            continue

        expiring_found += 1
        log_token_info(acc["id"], credential, "만료 임박 감지 ")

        # 안전한 갱신 (파일 락 + 신선도 체크)
        new_credential, error = refresh_stored_credential(credential_path, acc["id"])

        if error and error.startswith("skip:"):
            continue

        if new_credential and not error:
            # 갱신 성공 → soft-block 해제
            acc.pop("refreshSoftBlock", None)

            detected_plan = detect_plan_from_credential(new_credential)
            acc["plan"] = detected_plan

            refreshed_count += 1
            print(f"[refresh] {acc['id']}: 만료 임박 토큰 갱신됨 [{detected_plan}]")
        elif error:
            actual_error = error[len("permanent:"):] if error.startswith("permanent:") else error
            is_permanent = error.startswith("permanent:")
            if is_permanent:
                _set_soft_block(acc, actual_error)
            log("ERROR", f"[{acc['id']}] 만료 임박 갱신 실패: {actual_error}")

    # soft-block 설정/해제 또는 갱신 성공 시 index 저장
    if refreshed_count > 0 or any(acc.get("refreshSoftBlock") for acc in index["accounts"]):
        save_index(index)

    if expiring_found == 0:
        log("INFO", "cmd_refresh_expiring: 만료 임박 계정 없음")
    else:
        log("INFO", f"cmd_refresh_expiring 완료 (감지: {expiring_found}, 갱신: {refreshed_count})")

    return refreshed_count
