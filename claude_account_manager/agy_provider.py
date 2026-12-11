"""AGY (Antigravity / Gemini) 프로바이더 — 계정 저장·전환 + `/usage`·`/credits` 조회.

AGY가 유일한 Gemini 프로바이더 표면이며, 레거시 Gemini CLI 계정 메타데이터는
사용하지 않는다.

인증 저장소:
- macOS Keychain (`service="gemini"`, `account="antigravity"`), `go-keyring-base64:` 인코딩 JSON.
- 계정별 스냅샷은 `~/.gemini/antigravity-cli/accounts/` (0700)에 저장한다.
- 사용량/크레딧 출력은 allowlist 필드(사용률·재설정 시각·잔여 크레딧)만
  추출해 토큰·자격 증명이 스냅샷에 들어가지 않게 한다.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any


AGY_DIR = Path.home() / ".gemini" / "antigravity-cli"
AGY_ACCOUNTS_DIR = AGY_DIR / "accounts"
AGY_INDEX_FILE = AGY_ACCOUNTS_DIR / "index.json"

AGY_KEYCHAIN_SERVICE = "gemini"
AGY_KEYCHAIN_ACCOUNT = "antigravity"
_GO_KEYRING_PREFIX = "go-keyring-base64:"

_GROUP_LABELS = {
    "Gemini Models": "Gemini",
    "Claude and GPT models": "Claude/GPT",
}

_WINDOW_ORDER = {"5h": 0, "주간": 1}


def find_agy_executable() -> str | None:
    """설치된 agy 실행 파일 경로를 반환한다. 없으면 None."""
    found = shutil.which("agy")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "agy"
    if fallback.is_file():
        return str(fallback)
    return None


def is_agy_available() -> bool:
    return find_agy_executable() is not None


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    raw = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ── Keychain & 계정 저장소 ──────────────────────────────────────────

def decode_agy_keychain_raw(raw: str) -> dict[str, Any] | None:
    """go-keyring-base64 인코딩(또는 평문 JSON) 문자열을 파싱한다."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.startswith(_GO_KEYRING_PREFIX):
        try:
            text = base64.b64decode(text[len(_GO_KEYRING_PREFIX):]).decode("utf-8")
        except Exception:
            return None
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def read_agy_keychain_raw() -> str | None:
    """macOS Keychain에서 현재 AGY raw 자격 증명 문자열을 읽는다."""
    try:
        result = subprocess.run(
            [
                "security",
                "find-generic-password",
                "-s",
                AGY_KEYCHAIN_SERVICE,
                "-a",
                AGY_KEYCHAIN_ACCOUNT,
                "-w",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def write_agy_keychain_raw(raw: str) -> bool:
    """macOS Keychain에 AGY raw 자격 증명 문자열을 저장한다."""
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        result = subprocess.run(
            [
                "security",
                "add-generic-password",
                "-U",
                "-s",
                AGY_KEYCHAIN_SERVICE,
                "-a",
                AGY_KEYCHAIN_ACCOUNT,
                "-w",
                raw.strip(),
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def get_agy_auth_info(payload: dict[str, Any] | None) -> dict[str, str]:
    """디코딩된 Keychain JSON에서 이메일·인증 방식·토큰 만료 시각을 추출한다."""
    if not isinstance(payload, dict):
        return {"email": "", "auth_method": "", "expiry": ""}
    email = payload.get("id_token_email") or ""
    auth_method = payload.get("auth_method") or ""
    token = payload.get("token") if isinstance(payload.get("token"), dict) else {}
    expiry = token.get("expiry") or ""
    return {
        "email": str(email).strip(),
        "auth_method": str(auth_method).strip(),
        "expiry": str(expiry).strip(),
    }


def get_current_agy_email() -> str:
    """현재 Keychain에 로그인된 AGY 계정 이메일을 반환한다."""
    raw = read_agy_keychain_raw()
    if not raw:
        return ""
    return get_agy_auth_info(decode_agy_keychain_raw(raw)).get("email", "")


def _ensure_accounts_dir() -> None:
    AGY_ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(AGY_ACCOUNTS_DIR, 0o700)
    except OSError:
        pass


def load_agy_index() -> dict[str, Any]:
    if not AGY_INDEX_FILE.exists() or AGY_INDEX_FILE.is_symlink():
        return {"version": 1, "activeAccountId": None, "accounts": []}
    try:
        data = json.loads(AGY_INDEX_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("accounts"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "activeAccountId": None, "accounts": []}


def save_agy_index(index: dict[str, Any]) -> bool:
    if AGY_INDEX_FILE.is_symlink():
        return False
    _ensure_accounts_dir()
    tmp = AGY_INDEX_FILE.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, AGY_INDEX_FILE)
        return True
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def _snapshot_path(account_id: str) -> Path:
    return AGY_ACCOUNTS_DIR / f"cred_{account_id}.json"


def _read_snapshot(path: Path) -> dict[str, Any] | None:
    if not path.exists() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_snapshot(path: Path, raw: str, info: dict[str, str]) -> bool:
    if path.is_symlink():
        return False
    _ensure_accounts_dir()
    payload = {
        "raw": raw,
        "email": info.get("email", ""),
        "auth_method": info.get("auth_method", ""),
        "expiry": info.get("expiry", ""),
        "updatedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def _generate_agy_id(email: str, existing_ids: set[str]) -> str:
    local = email.split("@")[0] if "@" in email else email
    base = re.sub(r"[^a-zA-Z0-9_-]+", "_", local).strip("_").lower() or "agy"
    candidate = f"agy_{base}"
    if candidate not in existing_ids:
        return candidate
    suffix = 2
    while f"{candidate}_{suffix}" in existing_ids:
        suffix += 1
    return f"{candidate}_{suffix}"


def sync_active_agy_snapshot() -> bool:
    """현재 활성 AGY Keychain 토큰이 저장 스냅샷보다 최신이면 동기화한다."""
    raw = read_agy_keychain_raw()
    if not raw:
        return False
    parsed = decode_agy_keychain_raw(raw)
    info = get_agy_auth_info(parsed)
    email = info.get("email", "")
    if not email:
        return False

    index = load_agy_index()
    target = next((acc for acc in index.get("accounts", []) if acc.get("email") == email), None)
    if not target:
        return False

    path = _snapshot_path(target["id"])
    if path.is_symlink():
        return False
    existing = _read_snapshot(path)
    if existing:
        existing_exp = _parse_iso_datetime(existing.get("expiry"))
        live_exp = _parse_iso_datetime(info.get("expiry"))
        if existing_exp is not None and live_exp is not None and live_exp < existing_exp:
            return False
        if existing.get("raw") == raw:
            return True
    return _write_snapshot(path, raw, info)


def add_agy_account(name: str | None = None) -> tuple[bool, str]:
    """현재 Keychain에 로그인된 AGY 계정을 프로필로 저장한다."""
    raw = read_agy_keychain_raw()
    if not raw:
        return False, "현재 로그인된 AGY 계정이 없습니다. 먼저 agy login 하세요."
    parsed = decode_agy_keychain_raw(raw)
    info = get_agy_auth_info(parsed)
    email = info.get("email", "")
    if not email:
        return False, "AGY Keychain에서 계정 이메일을 읽을 수 없습니다."

    index = load_agy_index()
    accounts = index.setdefault("accounts", [])
    existing = next((acc for acc in accounts if acc.get("email") == email), None)

    if existing:
        if name:
            existing["name"] = name
        if info.get("auth_method"):
            existing["auth_method"] = info["auth_method"]
        if not _write_snapshot(_snapshot_path(existing["id"]), raw, info):
            return False, "스냅샷 파일 저장 실패 (심볼릭 링크 또는 권한 오류)"
        index["activeAccountId"] = existing["id"]
        save_agy_index(index)
        return True, f"{existing['name']} ({email}) 갱신됨"

    existing_ids = {acc.get("id", "") for acc in accounts}
    acc_id = _generate_agy_id(email, existing_ids)
    display_name = (name or email.split("@")[0]).strip()
    if not _write_snapshot(_snapshot_path(acc_id), raw, info):
        return False, "스냅샷 파일 저장 실패 (심볼릭 링크 또는 권한 오류)"

    accounts.append({
        "id": acc_id,
        "email": email,
        "name": display_name,
        "auth_method": info.get("auth_method") or "google_oauth",
        "addedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    })
    index["activeAccountId"] = acc_id
    if not save_agy_index(index):
        return False, "계정 인덱스 저장 실패"
    return True, f"{display_name} ({email})"


def switch_agy_account(account: dict[str, Any]) -> tuple[bool, str]:
    """저장된 AGY 계정 스냅샷으로 Keychain을 전환하고 readback 검증한다."""
    acc_id = account.get("id", "")
    expected_email = account.get("email", "")
    if not acc_id or not expected_email:
        return False, "AGY 계정 정보가 불완전합니다"

    # 전환 전 현재 활성 계정 토큰을 보존한다.
    sync_active_agy_snapshot()

    path = _snapshot_path(acc_id)
    if path.is_symlink():
        return False, "심볼릭 링크 스냅샷은 사용할 수 없습니다"
    snapshot = _read_snapshot(path)
    if not snapshot or not isinstance(snapshot.get("raw"), str):
        return False, f"저장된 AGY 스냅샷을 읽을 수 없습니다: {path.name}"

    target_raw = snapshot["raw"]
    target_parsed = decode_agy_keychain_raw(target_raw)
    target_info = get_agy_auth_info(target_parsed)
    if target_info.get("email") != expected_email:
        return False, "저장된 스냅샷의 이메일이 계정 슬롯과 일치하지 않습니다"

    previous_raw = read_agy_keychain_raw()
    if not write_agy_keychain_raw(target_raw):
        return False, "Keychain 저장 실패"

    # Readback 검증
    readback_email = get_current_agy_email()
    if readback_email != expected_email:
        if previous_raw:
            write_agy_keychain_raw(previous_raw)
        return False, "전환 후 AGY Keychain readback이 일치하지 않습니다"

    index = load_agy_index()
    index["activeAccountId"] = acc_id
    save_agy_index(index)
    return True, expected_email


def remove_agy_account(account: dict[str, Any]) -> tuple[bool, str]:
    """저장된 AGY 계정을 인덱스 및 스냅샷에서 삭제한다."""
    acc_id = account.get("id", "")
    if not acc_id:
        return False, "계정 ID가 없습니다"
    index = load_agy_index()
    before = len(index.get("accounts", []))
    index["accounts"] = [acc for acc in index.get("accounts", []) if acc.get("id") != acc_id]
    if len(index["accounts"]) == before:
        return False, f"저장된 AGY 계정을 찾을 수 없습니다: {acc_id}"
    if index.get("activeAccountId") == acc_id:
        index["activeAccountId"] = None

    path = _snapshot_path(acc_id)
    if path.exists() and not path.is_symlink():
        try:
            path.unlink()
        except OSError:
            pass
    if not save_agy_index(index):
        return False, "계정 인덱스 저장 실패"
    return True, acc_id


def get_agy_token_status(account: dict[str, Any]) -> str:
    """'ok' | 'expiring' | 'expired' | 'no_auth' | 'unknown'."""
    path = _snapshot_path(account.get("id", ""))
    snapshot = _read_snapshot(path)
    if not snapshot:
        return "no_auth"
    expiry = _parse_iso_datetime(snapshot.get("expiry"))
    if expiry is None:
        return "unknown"
    now = datetime.now(timezone.utc)
    if now >= expiry:
        return "expired"
    if now >= expiry - timedelta(minutes=10):
        return "expiring"
    return "ok"


# ── 라이브 사용량 / 크레딧 조회 ──────────────────────────────────────

def run_agy_command(command: str, timeout: int = 15) -> dict[str, Any] | None:
    """`agy --print <command> --output-format json`을 실행해 성공 시 JSON을 반환한다."""
    executable = find_agy_executable()
    if not executable:
        return None
    try:
        result = subprocess.run(
            [executable, "--print", command, "--output-format", "json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        payload = json.loads(result.stdout)
        if isinstance(payload, dict) and result.returncode == 0 and payload.get("status") == "SUCCESS":
            return payload
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError):
        pass
    return None


def _window_label(bucket: dict[str, Any]) -> str:
    window = str(bucket.get("window") or "").lower()
    bucket_id = str(bucket.get("id") or "").lower()
    if window == "5h" or "5h" in bucket_id:
        return "5h"
    if window == "weekly" or "weekly" in bucket_id:
        return "주간"
    return window or "제한"


def parse_agy_usage(usage_payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    """/usage JSON에서 allowlist된 사용률 윈도우 목록을 추출한다."""
    if not isinstance(usage_payload, dict):
        return []
    command = usage_payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return []

    valid_groups = [g for g in groups if isinstance(g, dict)]
    include_group_prefix = len(valid_groups) > 1
    rows: list[dict[str, Any]] = []

    for group in valid_groups:
        raw_name = str(group.get("name") or "").strip()
        short_group = _GROUP_LABELS.get(raw_name, raw_name)
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        group_rows: list[dict[str, Any]] = []
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            remaining = bucket.get("remaining_fraction")
            if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
                continue
            win_label = _window_label(bucket)
            used_percent = max(0.0, min(100.0, (1.0 - float(remaining)) * 100.0))
            label = f"{short_group} {win_label}".strip() if include_group_prefix and short_group else win_label
            group_rows.append({
                "label": label,
                "window": win_label,
                "used_percent": used_percent,
                "reset_at": _parse_iso_datetime(bucket.get("reset_time")),
            })
        group_rows.sort(key=lambda item: _WINDOW_ORDER.get(item["window"], 99))
        rows.extend(group_rows)

    return rows


def parse_agy_credits(credits_payload: dict[str, Any] | None) -> int | float | None:
    """/credits JSON에서 잔여 크레딧 수치를 추출한다."""
    if not isinstance(credits_payload, dict):
        return None
    command = credits_payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    if not isinstance(data, dict) or "remaining_credits" not in data:
        return None
    value = data.get("remaining_credits")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def fetch_agy_status(timeout: int = 15, include_credits: bool = True) -> dict[str, Any]:
    """/usage(및 선택적으로 /credits)를 조회해 allowlist 스냅샷을 반환한다."""
    if include_credits:
        with ThreadPoolExecutor(max_workers=2) as executor:
            usage_future = executor.submit(run_agy_command, "/usage", timeout)
            credits_future = executor.submit(run_agy_command, "/credits", timeout)
            usage_payload = usage_future.result()
            credits_payload = credits_future.result()
    else:
        usage_payload = run_agy_command("/usage", timeout)
        credits_payload = None

    windows = parse_agy_usage(usage_payload)
    remaining_credits = parse_agy_credits(credits_payload)
    available = bool(usage_payload or credits_payload)
    return {
        "status": "ok" if available else "unavailable",
        "windows": windows,
        "remaining_credits": remaining_credits,
    }
