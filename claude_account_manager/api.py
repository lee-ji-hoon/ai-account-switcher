"""
Anthropic API calls for usage fetching
"""
import json
import hashlib
import os
import re
import tempfile
import urllib.request
import urllib.error
from datetime import datetime, date, timedelta

import time as _time

from .config import STATS_CACHE, CLAUDE_DIR, ACCOUNT_USAGE_CACHE, USAGE_CACHE_TTL
from .storage import load_claude_json
from .keychain import get_keychain_credential
from .token import TokenStatus, refresh_access_token, refresh_stored_credential


def get_today_usage():
    """오늘 사용량 정보 반환"""
    if not STATS_CACHE.exists():
        return None

    try:
        stats = json.loads(STATS_CACHE.read_text())
        today = date.today().isoformat()

        # 오늘 토큰 사용량 찾기
        daily_tokens = stats.get("dailyModelTokens", [])
        today_tokens = None
        for entry in daily_tokens:
            if entry.get("date") == today:
                today_tokens = entry.get("tokensByModel", {})
                break

        # 오늘 활동 찾기
        daily_activity = stats.get("dailyActivity", [])
        today_activity = None
        for entry in daily_activity:
            if entry.get("date") == today:
                today_activity = entry
                break

        if not today_tokens and not today_activity:
            return None

        total_tokens = sum(today_tokens.values()) if today_tokens else 0
        messages = today_activity.get("messageCount", 0) if today_activity else 0

        return {
            "tokens": total_tokens,
            "messages": messages,
            "models": today_tokens or {}
        }
    except (json.JSONDecodeError, KeyError):
        return None


def get_weekly_usage():
    """최근 7일 사용량 정보 반환 (로컬 stats 기반)"""
    if not STATS_CACHE.exists():
        return None

    try:
        stats = json.loads(STATS_CACHE.read_text())
        today = date.today()
        week_ago = today - timedelta(days=7)

        daily_tokens = stats.get("dailyModelTokens", [])
        daily_activity = stats.get("dailyActivity", [])

        total_tokens = 0
        total_messages = 0

        for entry in daily_tokens:
            entry_date = date.fromisoformat(entry.get("date", "1970-01-01"))
            if week_ago <= entry_date <= today:
                tokens_by_model = entry.get("tokensByModel", {})
                total_tokens += sum(tokens_by_model.values())

        for entry in daily_activity:
            entry_date = date.fromisoformat(entry.get("date", "1970-01-01"))
            if week_ago <= entry_date <= today:
                total_messages += entry.get("messageCount", 0)

        if total_tokens == 0 and total_messages == 0:
            return None

        return {
            "tokens": total_tokens,
            "messages": total_messages,
        }
    except (json.JSONDecodeError, KeyError, ValueError):
        return None


def get_real_usage():
    """실제 API 사용량 정보 반환 (항상 직접 API 호출)"""
    return _fetch_usage_from_api()


def _load_usage_cache():
    """계정별 사용량 캐시 로드"""
    try:
        if ACCOUNT_USAGE_CACHE.exists():
            cache = json.loads(ACCOUNT_USAGE_CACHE.read_text())
            # v2.5.10 and older stored raw access-token prefixes as keys.
            return {key: value for key, value in cache.items() if len(key) == 64}
    except Exception:
        pass
    return {}


def _save_usage_cache(cache):
    """계정별 사용량 캐시 저장"""
    temporary_path = None
    try:
        ACCOUNT_USAGE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(ACCOUNT_USAGE_CACHE.parent),
            prefix=".usage-cache.",
            delete=False,
        ) as temporary:
            temporary.write(json.dumps(cache))
            temporary_path = temporary.name
        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, ACCOUNT_USAGE_CACHE)
    except Exception:
        pass
    finally:
        if temporary_path:
            try:
                os.unlink(temporary_path)
            except FileNotFoundError:
                pass


def _usage_cache_key(access_token):
    return hashlib.sha256(access_token.encode("utf-8")).hexdigest()


def _get_cached_usage(account_key):
    """캐시에서 사용량 조회 (TTL 초과 시 None)"""
    cache = _load_usage_cache()
    entry = cache.get(account_key)
    if not entry:
        return None
    cached_at = entry.get("cachedAt", 0)
    if _time.time() - cached_at > USAGE_CACHE_TTL:
        return None
    # datetime 복원
    result = dict(entry.get("data", {}))
    for key in ("fiveHourResetAt", "sevenDayResetAt"):
        if result.get(key):
            try:
                result[key] = datetime.fromisoformat(result[key])
            except Exception:
                result[key] = None
    result["scopedLimits"] = [
        {**limit, "resetsAt": _parse_reset_at(limit.get("resetsAt"))}
        for limit in result.get("scopedLimits") or []
    ]
    return result


def _set_cached_usage(account_key, data):
    """사용량을 캐시에 저장"""
    if not data:
        return
    cache = _load_usage_cache()
    # datetime 직렬화
    serializable = dict(data)
    for key in ("fiveHourResetAt", "sevenDayResetAt"):
        if serializable.get(key):
            serializable[key] = serializable[key].isoformat()
    serializable.pop("tokenStatus", None)
    serializable["scopedLimits"] = [
        {**limit, "resetsAt": limit["resetsAt"].isoformat() if limit.get("resetsAt") else None}
        for limit in serializable.get("scopedLimits") or []
    ]
    cache[account_key] = {
        "data": serializable,
        "cachedAt": _time.time(),
    }
    _save_usage_cache(cache)


def _parse_usage_data(data):
    """사용량 데이터 파싱"""
    result = {
        "planName": data.get("planName"),
        "fiveHour": data.get("fiveHour"),
        "sevenDay": data.get("sevenDay"),
        "fiveHourResetAt": None,
        "sevenDayResetAt": None,
    }

    if data.get("fiveHourResetAt"):
        try:
            result["fiveHourResetAt"] = datetime.fromisoformat(
                str(data["fiveHourResetAt"]).replace("Z", "+00:00")
            )
        except Exception:
            pass
    if data.get("sevenDayResetAt"):
        try:
            result["sevenDayResetAt"] = datetime.fromisoformat(
                str(data["sevenDayResetAt"]).replace("Z", "+00:00")
            )
        except Exception:
            pass

    return result


def _parse_reset_at(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _parse_scoped_limits(limits):
    """limits[]에서 모델 한정 주간 한도(예: Fable)를 [{label, percent, resetsAt}]로 추린다."""
    parsed = []
    for limit in limits or []:
        if not isinstance(limit, dict) or limit.get("kind") != "weekly_scoped":
            continue
        model = ((limit.get("scope") or {}).get("model") or {})
        label = model.get("display_name")
        percent = limit.get("percent")
        if not label or percent is None:
            continue
        parsed.append({
            "label": label,
            "percent": max(0, min(100, round(percent))),
            "resetsAt": _parse_reset_at(limit.get("resets_at")),
        })
    return parsed


def _parse_retry_response(api_data, plan_name):
    """429 재시도 후 API 응답 파싱"""
    result = {
        "planName": plan_name,
        "fiveHour": None,
        "sevenDay": None,
        "fiveHourResetAt": None,
        "sevenDayResetAt": None,
        "tokenStatus": TokenStatus.VALID,
    }
    if api_data.get("five_hour"):
        util = api_data["five_hour"].get("utilization")
        if util is not None:
            result["fiveHour"] = max(0, min(100, round(util)))
        if api_data["five_hour"].get("resets_at"):
            try:
                result["fiveHourResetAt"] = datetime.fromisoformat(
                    api_data["five_hour"]["resets_at"].replace("Z", "+00:00")
                )
            except Exception:
                pass
    if api_data.get("seven_day"):
        util = api_data["seven_day"].get("utilization")
        if util is not None:
            result["sevenDay"] = max(0, min(100, round(util)))
        if api_data["seven_day"].get("resets_at"):
            try:
                result["sevenDayResetAt"] = datetime.fromisoformat(
                    api_data["seven_day"]["resets_at"].replace("Z", "+00:00")
                )
            except Exception:
                pass
    result["scopedLimits"] = _parse_scoped_limits(api_data.get("limits"))
    return result


def _fetch_usage_from_api(
    credential=None,
    include_token_status=False,
    credential_file=None,
    _allow_refresh=True,
    _allow_cache=True,
):
    """
    Anthropic API에서 직접 사용량 가져오기 (429 시 캐시 활용)

    Args:
        credential: credential 딕셔너리 (None이면 Keychain에서 읽음)
        include_token_status: 토큰 상태도 함께 반환할지 여부
        credential_file: credential 파일 경로 (저장된 계정용, 토큰 갱신 시 저장에 사용)
    """
    # 401 갱신 시 현재 계정의 새 one-time refresh token을 Keychain에 되써야 한다.
    from_keychain = credential is None

    # credential이 없으면 Keychain에서 읽기
    if credential is None:
        credential = get_keychain_credential()
    if not credential:
        if include_token_status:
            return None, TokenStatus.NO_TOKEN
        return None

    access_token = credential.get("claudeAiOauth", {}).get("accessToken")
    subscription_type = credential.get("claudeAiOauth", {}).get("subscriptionType", "")

    if not access_token:
        if include_token_status:
            return None, TokenStatus.NO_TOKEN
        return None

    cache_key = _usage_cache_key(access_token)

    # Plan 이름 결정 (subscriptionType 우선, Team Premium은 rateLimitTier에 max_5x가 있을 수 있음)
    sub_lower = subscription_type.lower()
    if "team" in sub_lower:
        plan_name = "Team"
    elif "max" in sub_lower:
        match = re.search(r'max[_\s-]?(\d+)', sub_lower)
        if match:
            num = int(match.group(1))
            plan_name = "Max20" if num >= 20 else "Max5"
        else:
            # subscriptionType이 "max"만이면 rateLimitTier로 세분화 (Max20 → Max5 오표기 방지)
            rate_limit_tier = credential.get("claudeAiOauth", {}).get("rateLimitTier", "").lower()
            plan_name = "Max20" if ("max_20" in rate_limit_tier or "max20" in rate_limit_tier) else "Max5"
    elif "pro" in sub_lower:
        plan_name = "Pro"
    elif not subscription_type or "api" in sub_lower:
        if include_token_status:
            return None, TokenStatus.VALID
        return None
    else:
        plan_name = subscription_type.capitalize()

    try:
        req = urllib.request.Request(
            "https://api.anthropic.com/api/oauth/usage",
            headers={
                "Authorization": f"Bearer {access_token}",
                "anthropic-beta": "oauth-2025-04-20",
                "User-Agent": f"claude-account-manager/{__import__('claude_account_manager.config', fromlist=['__version__']).__version__}",
            },
        )

        with urllib.request.urlopen(req, timeout=5) as response:
            if response.status != 200:
                if include_token_status:
                    return None, TokenStatus.ERROR
                return None
            api_data = json.loads(response.read().decode())

        result = _parse_retry_response(api_data, plan_name)

        # 성공 시 캐시에 저장
        _set_cached_usage(cache_key, result)

        if include_token_status:
            return result, TokenStatus.VALID
        return result

    except urllib.error.HTTPError as e:
        if e.code == 401:
            if not _allow_refresh:
                if include_token_status:
                    return None, TokenStatus.EXPIRED
                return None
            if credential_file:
                new_credential, refresh_error = refresh_stored_credential(
                    credential_file,
                    credential_file.stem[len("credential_"):],
                    rejected_access_token=access_token,
                )
                if refresh_error and refresh_error.startswith("skip:"):
                    if new_credential is None:
                        if include_token_status:
                            return None, TokenStatus.ERROR
                        return None
                    refresh_error = None
            else:
                new_credential, refresh_error = refresh_access_token(
                    None if from_keychain else credential,
                    credential_file=None,
                )
            if new_credential:
                if refresh_error:
                    if include_token_status:
                        return None, TokenStatus.ERROR
                    return None
                return _fetch_usage_from_api(
                    new_credential,
                    include_token_status,
                    credential_file=None,
                    _allow_refresh=False,
                    _allow_cache=_allow_cache,
                )
            if include_token_status:
                return None, TokenStatus.EXPIRED
            return None
        elif e.code == 403:
            if include_token_status:
                return None, TokenStatus.INVALID
            return None
        elif e.code == 429:
            # Rate limited → 캐시에서 반환 (재시도 없이 즉시)
            cached = _get_cached_usage(cache_key) if _allow_cache else None
            if cached:
                if include_token_status:
                    return cached, TokenStatus.VALID
                return cached
            # 캐시 없으면 1회 재시도 (3초 후)
            _time.sleep(3)
            try:
                retry_req = urllib.request.Request(
                    "https://api.anthropic.com/api/oauth/usage",
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "anthropic-beta": "oauth-2025-04-20",
                        "User-Agent": "claude-account-manager/2.2.2",
                    },
                )
                with urllib.request.urlopen(retry_req, timeout=5) as response:
                    if response.status == 200:
                        api_data = json.loads(response.read().decode())
                        result = _parse_retry_response(api_data, plan_name)
                        _set_cached_usage(cache_key, result)
                        if include_token_status:
                            return result, TokenStatus.VALID
                        return result
            except Exception:
                pass
            if include_token_status:
                return None, TokenStatus.VALID
            return None
        else:
            if include_token_status:
                return None, TokenStatus.ERROR
            return None

    except (urllib.error.URLError, json.JSONDecodeError, KeyError):
        if include_token_status:
            return None, TokenStatus.ERROR
        return None


def fetch_organization(credential):
    """토큰이 속한 조직의 현재 {uuid, name}을 profile API로 조회한다. 실패하면 None."""
    try:
        access_token = credential["claudeAiOauth"]["accessToken"]
        req = urllib.request.Request(
            "https://api.anthropic.com/api/oauth/profile",
            headers={
                "Authorization": f"Bearer {access_token}",
                "anthropic-beta": "oauth-2025-04-20",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as response:
            organization = json.loads(response.read().decode()).get("organization") or {}
    except Exception:
        return None
    if not organization.get("uuid") or not organization.get("name"):
        return None
    return {"uuid": organization["uuid"], "name": organization["name"]}


def get_last_activity_time():
    """마지막 활동 시간 가져오기"""
    try:
        claude_data = load_claude_json()
        projects = claude_data.get("projects", {})

        last_time = None
        for project in projects.values():
            session_id = project.get("lastSessionId")
            if session_id:
                # sessions 디렉토리에서 마지막 수정 시간 확인
                sessions_dir = CLAUDE_DIR / "projects"
                for p in sessions_dir.glob(f"**/{session_id}*"):
                    mtime = datetime.fromtimestamp(p.stat().st_mtime)
                    if last_time is None or mtime > last_time:
                        last_time = mtime

        if last_time is None:
            # 대안: stats-cache.json 수정 시간 사용
            if STATS_CACHE.exists():
                last_time = datetime.fromtimestamp(STATS_CACHE.stat().st_mtime)

        return last_time
    except Exception:
        return None
