"""
macOS Keychain operations for credential management
"""
import hashlib
import json
import os
import pwd
import subprocess


def get_keychain_service():
    """Claude Code가 사용하는 실제 keychain service name 결정"""
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR", "")
    if config_dir:
        hash_suffix = hashlib.sha256(config_dir.encode()).hexdigest()[:8]
        return f"Claude Code-credentials-{hash_suffix}"
    return "Claude Code-credentials"


KEYCHAIN_SERVICE = get_keychain_service()
KEYCHAIN_ACCOUNT = os.environ.get("USER") or pwd.getpwuid(os.getuid()).pw_name
KEYCHAIN_NOT_FOUND = 44  # errSecItemNotFound 일 때 security 의 종료 코드


def _parse(output):
    """security -w 의 출력을 읽는다. JSON이 아니면 ValueError."""
    text = output.strip()
    # security는 ASCII로 찍을 수 없는 글자가 하나라도 있으면 값 전체를 16진수로 낸다.
    return json.loads(text if text.startswith("{") else bytes.fromhex(text).decode())


def _read_keychain_entry(service, account=None):
    """Keychain 항목 1건 읽기 (내부 헬퍼)"""
    cmd = ["security", "find-generic-password", "-s", service]
    if account:
        cmd += ["-a", account]
    cmd.append("-w")
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode == 0:
            return _parse(result.stdout)
    except (subprocess.SubprocessError, ValueError):
        pass
    return None


def get_keychain_credential():
    """Keychain에서 Claude Code credential 읽기

    Claude Code 2.1.x+는 동일 service에 여러 account 항목을 저장:
      - account=username: claudeAiOauth + mcpOAuth (실제 credential)
      - account=unknown: mcpOAuth만 (MCP 전용)
    -a 없이 검색하면 잘못된 항목이 반환될 수 있으므로
    account를 지정하여 정확한 항목을 먼저 시도한다.
    """
    # 1차: -a username 지정 (Claude Code 2.1.x+ 구조)
    cred = _read_keychain_entry(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
    if cred and "claudeAiOauth" in cred:
        return cred

    # 2차: -a 없이 검색 (이전 버전 호환)
    cred_no_account = _read_keychain_entry(KEYCHAIN_SERVICE)
    if cred_no_account and "claudeAiOauth" in cred_no_account:
        return cred_no_account

    # claudeAiOauth가 없는 credential이라도 반환 (호출부에서 판단)
    return cred or cred_no_account


def read_keychain_item():
    """Claude Code가 쓰는 Keychain 항목 그대로. 없으면 None, 있는지 모르거나 읽지 못하면 OSError."""
    result = subprocess.run(
        ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
        capture_output=True, text=True)
    if result.returncode == KEYCHAIN_NOT_FOUND:
        return None
    if result.returncode != 0:
        raise OSError("Keychain을 읽지 못해 전환하지 않았습니다 (security 종료 코드 %d)" % result.returncode)
    try:
        item = _parse(result.stdout)
    except ValueError:
        item = None
    if not isinstance(item, dict):
        raise OSError("Keychain의 로그인 항목을 해석하지 못해 전환하지 않았습니다. claude에서 /login 으로 다시 로그인하세요")
    return item


def login_of(item):
    """Keychain 항목이나 계정 파일의 내용에 든 계정 로그인. 없으면 None."""
    return (item or {}).get("claudeAiOauth")


def with_login(item, login):
    """item에서 계정 로그인만 바꾼 것. login이 None이면 계정 로그인만 뺀다."""
    others = {name: value for name, value in item.items() if name != "claudeAiOauth"}
    return others if login is None else dict(others, claudeAiOauth=login)


def set_keychain_login(credential, item):
    """read_keychain_item으로 읽은 item의 계정 로그인을 credential의 것으로 바꿔 저장한다. 저장됐으면 True."""
    # 같은 항목에 MCP 서버 로그인도 있고, 계정 파일에 든 것은 그 파일을 저장했던 때의 옛 값이다.
    return set_keychain_credential(credential if item is None else with_login(item, login_of(credential)))


def set_keychain_credential(credential_data):
    """Keychain credential을 기존 항목 삭제 없이 갱신하고 readback한다."""
    try:
        credential_json = json.dumps(credential_data)

        # NOTE: macOS security CLI는 -w 인자로만 password를 받을 수 있어
        # 프로세스 목록(ps)에 순간적으로 credential이 노출될 수 있음.
        # security CLI의 제약으로 stdin/pipe 전달은 불가.
        # -U는 기존 항목을 제자리 갱신한다. delete-then-add는 add 실패 시
        # one-time refresh token의 유일한 영속 사본을 제거하므로 금지한다.
        result = subprocess.run(
            [
                "security",
                "add-generic-password",
                "-U",
                "-s",
                KEYCHAIN_SERVICE,
                "-a",
                KEYCHAIN_ACCOUNT,
                "-w",
                credential_json,
            ],
            capture_output=True, text=True
        )

        if result.returncode != 0:
            print(f"  Keychain 저장 실패: {result.stderr}")
            return False
        saved = _read_keychain_entry(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
        if saved is None or login_of(saved) != login_of(credential_data):
            print("  Keychain 저장 실패: readback 불일치")
            return False
        return True
    except (OSError, subprocess.SubprocessError, TypeError, ValueError) as e:
        print(f"  Keychain 저장 실패: {e}")
        return False
