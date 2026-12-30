"""
한도가 찼을 때 어느 Claude 계정으로 옮길지 정하는 규칙

파일, 네트워크, 시계를 쓰지 않는다. 사용률과 지금 시각은 부르는 쪽이 넣는다.
"""
from typing import NamedTuple, Optional

HEADROOM = 10        # 후보가 한도 아래로 비워 둬야 하는 폭(%p). 없으면 옮기자마자 다시 한도에 닿는다
FIVE_HOUR_BAND = 10  # 5시간 사용률을 이 폭(%p)으로 묶어, 비슷하면 곧 사라질 주간 몫을 먼저 쓰게 한다
HOURS_PER_WEEK = 168


class Window(NamedTuple):
    used: Optional[int]         # 사용률(%). 모르면 None
    resets_at: Optional[float]  # 리셋 시각(epoch 초)
    limit: int                  # 이 사용률부터 계정을 떠난다(%)


class Account(NamedTuple):
    id: str
    is_used: bool  # 자동 전환에 쓰는 계정인지
    priority: int  # 작을수록 먼저
    five_hour: Window
    seven_day: Window
    problem: Optional[str] = None  # 토큰이나 사용률을 쓸 수 없는 이유


class Decision(NamedTuple):
    target: Optional[str]  # 옮길 계정 ID. 그대로 두면 None
    reason: str


def _used(window, now):
    is_reset = window.used is not None and window.resets_at is not None and window.resets_at <= now
    return 0 if is_reset else window.used


def windows(account, now):
    """창마다 (이름, 지금 사용률, 한도). 리셋이 지난 창은 0, 모르면 None."""
    return [(label, _used(window, now), window.limit)
            for label, window in (("5시간", account.five_hour), ("주간", account.seven_day))]


def _reached(account, now):
    """한도에 닿은 창. 없으면 빈 문자열."""
    return ", ".join("%s %d%% (한도 %d%%)" % (label, used, limit)
                     for label, used, limit in windows(account, now) if used is not None and used >= limit)


def reason_to_stay(active, now):
    """활성 계정을 떠나지 않을 이유. 떠나야 하면 None."""
    if not active.is_used:
        return "활성 계정이 자동 전환에 쓰지 않는 계정입니다"
    if _reached(active, now):
        return None
    current = windows(active, now)
    if any(used is None for _, used, _ in current):
        return "활성 계정의 사용률을 알 수 없습니다" + (": %s" % active.problem if active.problem else "")
    return "활성 계정이 한도 전입니다: " + ", ".join("%s %d%% (한도 %d%%)" % window for window in current)


def reason_not_to_use(account, now):
    """이 계정으로 옮기지 않을 이유. 옮겨도 되면 None."""
    if not account.is_used:
        return "사용 안 함"
    if account.problem:
        return account.problem
    for label, used, limit in windows(account, now):
        if used is None:
            return "%s 사용률을 모름" % label
        if used + HEADROOM > limit:
            return "%s 여유가 %d%%p보다 적음 (한도 %d%%)" % (label, HEADROOM, limit)
    return None


def _order(account, now):
    resets_at = account.seven_day.resets_at
    hours_left = (resets_at - now) / 3600 if resets_at is not None and resets_at > now else HOURS_PER_WEEK
    # 하한이 없으면 리셋 직전 계정의 시간당 몫이 한없이 커져 남은 몫을 비교하지 못한다.
    weekly_share = (account.seven_day.limit - _used(account.seven_day, now)) / max(hours_left, 1)
    return account.priority, _used(account.five_hour, now) // FIVE_HOUR_BAND, -weekly_share, account.id


def decide(active, others, now):
    """활성 계정을 떠날지와 옮길 계정. others에는 활성 계정을 넣지 않는다."""
    stay = reason_to_stay(active, now)
    if stay:
        return Decision(None, stay)
    candidates = [account for account in others if reason_not_to_use(account, now) is None]
    if not candidates:
        return Decision(None, "옮길 수 있는 계정이 없습니다: %s" % _reached(active, now))
    return Decision(min(candidates, key=lambda account: _order(account, now)).id, _reached(active, now))
