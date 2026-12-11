"""
UI utilities: colors, formatting, progress bars
"""
import os
import sys
import unicodedata


class Colors:
    """ANSI 색상 코드"""
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"

    BLACK = "\033[30m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    WHITE = "\033[37m"

    BG_RED = "\033[41m"
    BG_GREEN = "\033[42m"
    BG_YELLOW = "\033[43m"
    BG_BLUE = "\033[44m"
    BG_MAGENTA = "\033[45m"
    BG_CYAN = "\033[46m"


def supports_color():
    """터미널이 색상을 지원하는지 확인"""
    return sys.stdout.isatty() and os.environ.get("TERM") != "dumb"


USE_COLOR = supports_color()


def c(color, text):
    """색상 적용 (지원 시에만)"""
    if USE_COLOR:
        return f"{color}{text}{Colors.RESET}"
    return text


def format_tokens(n):
    """토큰 수를 읽기 쉽게 포맷"""
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    elif n >= 1_000:
        return f"{n/1_000:.1f}K"
    return str(n)


def make_progress_bar(percentage, width=20, filled_char="█", empty_char="░", color=None):
    """아스키 진행 막대 생성"""
    percentage = max(0, min(100, percentage))
    filled = int(width * percentage / 100)
    empty = width - filled

    bar = filled_char * filled + empty_char * empty

    if color is not None:
        return c(color, bar)

    # 색상 적용 (사용량에 따라)
    if percentage >= 90:
        return c(Colors.RED, bar)
    elif percentage >= 70:
        return c(Colors.YELLOW, bar)
    elif percentage >= 50:
        return c(Colors.CYAN, bar)
    else:
        return c(Colors.GREEN, bar)


def display_width(text):
    """터미널 표시 폭 (전각 문자는 2칸)"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def claude_usage_rows(usage):
    """Claude 사용량을 표시 폭이 같은 (레이블, 사용률, 리셋 시각) 행으로 펼친다."""
    rows = []
    if usage.get("fiveHour") is not None:
        rows.append(("현재", usage["fiveHour"], usage.get("fiveHourResetAt")))
    if usage.get("sevenDay") is not None:
        rows.append(("주간", usage["sevenDay"], usage.get("sevenDayResetAt")))
    for limit in usage.get("scopedLimits") or []:
        rows.append((limit["label"], limit["percent"], limit.get("resetsAt")))
    width = max((display_width(label) for label, _, _ in rows), default=0)
    return [
        (label + " " * (width - display_width(label)), percent, reset_at)
        for label, percent, reset_at in rows
    ]


def format_time_remaining(hours, minutes):
    """남은 시간 포맷"""
    if hours > 0:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"
