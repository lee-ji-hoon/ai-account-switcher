"""AGY (Antigravity / Gemini) 프로바이더 — `agy --print "/usage"` 및 `"/credits"` 조회.

AGY가 유일한 Gemini 프로바이더 표면이며, 레거시 Gemini CLI 계정 메타데이터는
사용하지 않는다. 출력은 allowlist 필드(사용률·재설정 시각·잔여 크레딧)만
추출해 토큰·자격 증명이 스냅샷에 들어가지 않게 한다.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any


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


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    raw = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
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


def fetch_agy_status(timeout: int = 15) -> dict[str, Any]:
    """/usage와 /credits를 병렬 조회해 allowlist 스냅샷을 반환한다."""
    with ThreadPoolExecutor(max_workers=2) as executor:
        usage_future = executor.submit(run_agy_command, "/usage", timeout)
        credits_future = executor.submit(run_agy_command, "/credits", timeout)
        usage_payload = usage_future.result()
        credits_payload = credits_future.result()

    windows = parse_agy_usage(usage_payload)
    remaining_credits = parse_agy_credits(credits_payload)
    available = bool(usage_payload or credits_payload)
    return {
        "status": "ok" if available else "unavailable",
        "windows": windows,
        "remaining_credits": remaining_credits,
    }
