"""
File I/O operations for account data persistence
"""
import contextlib
import fcntl
import json
import os
import tempfile
import time

from .config import ACCOUNTS_DIR, INDEX_FILE, CLAUDE_JSON
from .logger import log

# 잠금을 못 얻어도 훅이 시간 제한 전에 끝나야 한다.
INDEX_LOCK_TIMEOUT = 2.0
_ABSENT = object()


class IndexBusyError(OSError):
    """다른 프로세스가 계정 목록 잠금을 놓지 않아 저장하지 못했다."""


def _atomic_write(path, content):
    """원자적 파일 쓰기 (임시 파일 → rename)"""
    # 임시 파일 이름이 고정이면 동시에 쓰는 프로세스의 내용이 섞인다.
    handle, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with open(handle, "w", encoding="utf-8") as file:
            file.write(content)
        os.replace(tmp, str(path))  # POSIX에서 원자적
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def ensure_accounts_dir():
    """accounts 디렉토리와 index.json 초기화"""
    ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)
    if not INDEX_FILE.exists():
        _create_index()


def _create_index():
    """빈 목록을 만든다. 그 사이 다른 프로세스가 만든 목록은 덮지 않는다."""
    handle, tmp = tempfile.mkstemp(prefix=INDEX_FILE.name + ".", suffix=".tmp", dir=str(INDEX_FILE.parent))
    try:
        with open(handle, "w", encoding="utf-8") as file:
            json.dump({"version": 1, "accounts": [], "activeAccountId": None}, file, indent=2)
        with contextlib.suppress(FileExistsError):
            os.link(tmp, str(INDEX_FILE))
    finally:
        os.unlink(tmp)


def load_index():
    """index.json 로드"""
    ensure_accounts_dir()
    try:
        return json.loads(INDEX_FILE.read_text())
    except json.JSONDecodeError:
        # 손상된 index.json 복구
        default_index = {
            "version": 1,
            "accounts": [],
            "activeAccountId": None
        }
        save_index(default_index)
        return default_index


def save_index(data):
    """index.json 저장. 읽은 목록을 고쳐 저장할 때는 update_index 를 쓴다."""
    _atomic_write(INDEX_FILE, json.dumps(data, indent=2, ensure_ascii=False))


@contextlib.contextmanager
def update_index():
    """잠금 안에서 최신 목록을 읽어 넘기고, 본문이 바꿨으면 저장한다.

    본문에서는 네트워크나 사용자 입력을 기다리지 않는다.
    """
    ensure_accounts_dir()
    with open(str(INDEX_FILE.with_name("index.lock")), "a") as lock:
        deadline = time.monotonic() + INDEX_LOCK_TIMEOUT
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise IndexBusyError("다른 작업이 계정 목록을 잠그고 있어 저장하지 못했습니다. 잠시 후 다시 실행하세요")
                time.sleep(0.05)
        index = load_index()
        before = json.dumps(index, sort_keys=True)
        yield index
        if json.dumps(index, sort_keys=True) != before:
            save_index(index)


def save_account_changes(before, after):
    """after 가 before 에서 바꾼 계정 필드만 최신 목록에 반영한다.

    그 사이 다른 프로세스가 바꾼 필드와 지운 계정은 그대로 둔다. 화면과 훅이 쓰는 부가 정보라
    잠금을 얻지 못하면 이번 저장을 건너뛴다.
    """
    originals = {account["id"]: account for account in before["accounts"]}
    changes = []
    for account in after["accounts"]:
        original = originals.get(account["id"])
        if original is None:
            continue
        fields = [key for key in set(original) | set(account)
                  if original.get(key, _ABSENT) != account.get(key, _ABSENT)]
        if fields:
            changes.append((original, account, fields))
    if not changes:
        return
    try:
        with update_index() as index:
            latest = {account["id"]: account for account in index["accounts"]}
            for original, account, fields in changes:
                target = latest.get(account["id"])
                if target is None or target.get("createdAt") != original.get("createdAt"):
                    continue
                for key in fields:
                    if target.get(key, _ABSENT) != original.get(key, _ABSENT):
                        continue
                    if key in account:
                        target[key] = account[key]
                    else:
                        target.pop(key, None)
    except IndexBusyError as error:
        log("WARN", str(error))


def put_account(entry, make_active=False):
    """계정 하나를 최신 목록에 넣는다. 같은 ID 가 있으면 그 항목을 갱신한다."""
    with update_index() as index:
        for account in index["accounts"]:
            if account["id"] == entry["id"]:
                account.update(entry)
                break
        else:
            index["accounts"].append(entry)
        if make_active:
            index["activeAccountId"] = entry["id"]


def set_active_account_id(account_id):
    """index.json 의 activeAccountId만 바꾼다."""
    with update_index() as index:
        index["activeAccountId"] = account_id


def update_profile_organization_name(profile_file, org_name):
    """profile 파일의 organizationName만 바꾼다. switch가 이 파일을 oauthAccount로 되돌려 쓴다."""
    if not profile_file:
        return
    path = ACCOUNTS_DIR / profile_file
    try:
        profile = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return
    if profile.get("organizationName") == org_name:
        return
    profile["organizationName"] = org_name
    _atomic_write(path, json.dumps(profile, indent=2, ensure_ascii=False))
    os.chmod(path, 0o600)


def load_claude_json():
    """~/.claude.json 로드"""
    if not CLAUDE_JSON.exists():
        return {}
    try:
        return json.loads(CLAUDE_JSON.read_text())
    except json.JSONDecodeError as e:
        print(f"~/.claude.json 파싱 오류: {e}")
        return {}


def save_claude_json(data):
    """~/.claude.json 저장"""
    _atomic_write(CLAUDE_JSON, json.dumps(data, indent=2, ensure_ascii=False))


def set_oauth_account(profile):
    """~/.claude.json 의 oauthAccount만 바꾼다. profile이 None이면 뺀다. 파일을 읽을 수 없으면 쓰지 않고 OSError."""
    # 열려 있는 claude도 이 파일을 쓰므로 저장 직전에 다시 읽는다.
    try:
        data = json.loads(CLAUDE_JSON.read_text())
    except FileNotFoundError:
        data = {}
    except ValueError:
        raise OSError("~/.claude.json 을 해석하지 못했습니다")
    if profile is None:
        data.pop("oauthAccount", None)
    else:
        data["oauthAccount"] = profile
    save_claude_json(data)


def get_current_account():
    """현재 oauthAccount 반환"""
    data = load_claude_json()
    return data.get("oauthAccount", {})
