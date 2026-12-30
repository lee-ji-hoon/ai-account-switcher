"""
File I/O operations for account data persistence
"""
import json
import os

from .config import ACCOUNTS_DIR, INDEX_FILE, CLAUDE_JSON


def _atomic_write(path, content):
    """원자적 파일 쓰기 (임시 파일 → rename)"""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)  # POSIX에서 원자적


def ensure_accounts_dir():
    """accounts 디렉토리와 index.json 초기화"""
    ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)
    if not INDEX_FILE.exists():
        INDEX_FILE.write_text(json.dumps({
            "version": 1,
            "accounts": [],
            "activeAccountId": None
        }, indent=2, ensure_ascii=False))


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
    """index.json 저장"""
    _atomic_write(INDEX_FILE, json.dumps(data, indent=2, ensure_ascii=False))


def set_active_account_id(account_id):
    """index.json 의 activeAccountId만 바꾼다."""
    index = load_index()
    index["activeAccountId"] = account_id
    save_index(index)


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
