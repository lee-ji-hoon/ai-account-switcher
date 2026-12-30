"""
setup-token 계정의 사용량: claude에 짧은 질문을 한 번 보내고, 답과 함께 오는 한도 정보를 읽는다

이 토큰은 사용량 API 권한이 없다. 물을 때마다 그 계정의 사용량을 조금 쓰므로 결과를 계정별로 저장해
화면들이 나눠 쓴다. claude의 출력은 화면이나 파일에 옮기지 않고 정해 둔 결과 이름과 숫자만 남긴다.
"""
import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from .account import is_setup_token_account
from .config import ACCOUNTS_DIR
from .setup_token import MARK_ENV, TOKEN_ENV, SetupTokenError, read_token
from .storage import _atomic_write

BY_HAND = 10 * 60    # 사람이 연 화면이 다시 묻는 간격(초)
BY_ITSELF = 30 * 60  # 메뉴바와 대시보드처럼 저절로 도는 화면이 다시 묻는 간격(초)
ANSWER_TIMEOUT = 30
STORE_FILE = ACCOUNTS_DIR / ".setup-token-usage.json"
LOCK_FILE = ACCOUNTS_DIR / ".setup-token-usage.lock"

ANSWERED, REFUSED, LIMITED, TIMED_OUT, FAILED, NOT_STARTED = (
    "answered", "refused", "limited", "timeout", "failed", "not-started")
OUTCOME_TEXT = {
    ANSWERED: "토큰 정상",
    REFUSED: "claude 가 토큰을 거절했습니다. account add 로 새 토큰을 등록하세요",
    LIMITED: "사용 한도 초과",
    TIMED_OUT: "%d초 안에 답이 없었습니다" % ANSWER_TIMEOUT,
    FAILED: "claude 가 답하지 못했고 이유를 알 수 없습니다",
    NOT_STARTED: "claude 를 찾지 못했거나 실행하지 못했습니다",
}

QUESTION = [
    "-p", "Reply with the single word OK", "--model", "haiku", "--output-format", "stream-json", "--verbose",
    "--safe-mode", "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands",
    "--tools", "", "--system-prompt", "Reply with the single word OK.",
]


def ask_claude(token):
    """이 토큰만 가진 claude에 한 번 묻고 저장할 기록을 돌려준다."""
    # 메뉴바 앱과 launchd가 주는 PATH에는 claude와 node가 있는 폴더가 빠져 있다.
    search_path = os.pathsep.join([
        os.environ.get("PATH", os.defpath), str(Path.home() / ".local" / "bin"), "/usr/local/bin", "/opt/homebrew/bin"])
    environment = {name: value for name, value in os.environ.items()
                   if not name.startswith(("ANTHROPIC_", "CLAUDE")) and name != MARK_ENV}
    try:
        folder = Path(tempfile.mkdtemp(prefix="switchboard-"))
        try:
            for name in ("config", "work"):
                (folder / name).mkdir()
            environment.update({"PATH": search_path, "CLAUDE_CONFIG_DIR": str(folder / "config"), TOKEN_ENV: token})
            executable = shutil.which("claude", path=search_path) or "claude"
            record = _read(*_run([executable] + QUESTION, environment, str(folder / "work")))
        finally:
            shutil.rmtree(str(folder), ignore_errors=True)
    except OSError:
        record = {"outcome": NOT_STARTED}
    return dict(record, checkedAt=int(time.time()))


def _run(command, environment, folder):
    """표준출력과 시간 초과 여부. claude를 끝내고 돌아온다."""
    # 터미널과 같은 프로세스 그룹에 두어 Ctrl-C와 터미널 종료가 claude에도 닿는다.
    process = subprocess.Popen(command, env=environment, cwd=folder,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        return process.communicate(timeout=ANSWER_TIMEOUT)[0], False
    except subprocess.TimeoutExpired as late:
        return late.output or b"", True
    finally:
        process.kill()
        process.wait()


def _read(output, is_late):
    """stream-json 출력에서 결과 이름과 사용률만 꺼낸다."""
    events = []
    for line in output.decode("utf-8", "replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    errors = [event.get("error") for event in events]
    limits = [event["rate_limit_info"] for event in events
              if event.get("type") == "rate_limit_event" and isinstance(event.get("rate_limit_info"), dict)]

    # API 오류로 끝나도 subtype은 success라서 is_error로 가른다.
    if any(event.get("type") == "result" and event.get("is_error") is False for event in events):
        record = {"outcome": ANSWERED}
    elif "authentication_failed" in errors:
        record = {"outcome": REFUSED}
    elif "rate_limit" in errors or any(limit.get("status") == "rejected" for limit in limits):
        record = {"outcome": LIMITED}
    else:
        record = {"outcome": TIMED_OUT if is_late else FAILED}

    for limit in limits:
        windows = limit.get("unifiedWindows")
        for name, key in (("five_hour", "fiveHour"), ("seven_day", "sevenDay")):
            window = windows.get(name) if isinstance(windows, dict) else None
            utilization = _number(window.get("utilization"), 1) if isinstance(window, dict) else None
            if utilization is not None:
                record[key] = round(utilization * 100)
                record[key + "ResetAt"] = _number(window.get("resetsAt"), datetime(2200, 1, 1).timestamp())
    return record


def _number(value, highest):
    """0부터 highest까지의 수. 모양이 다르면 None."""
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return value if is_number and 0 <= value <= highest else None


def refresh(accounts, interval):
    """마지막 확인이 interval초보다 오래된 setup-token 계정만 claude에 물어 저장한다.

    여러 프로세스가 함께 불러도 한 번만 묻는다. 메시지를 보내므로 훅에서는 부르지 않는다.
    """
    account_ids = [acc["id"] for acc in accounts if is_setup_token_account(acc)]
    if not _outdated(account_ids, interval):
        return
    with _turn_to_ask() as is_my_turn:
        # 기다리는 동안 앞선 프로세스가 물어봤을 수 있다.
        outdated = _outdated(account_ids, interval) if is_my_turn else []
        if outdated:
            with ThreadPoolExecutor(max_workers=len(outdated)) as executor:
                questions = {executor.submit(_ask_for_account, account_id): account_id for account_id in outdated}
                for question in as_completed(questions):
                    account_id, (token, record) = questions[question], question.result()
                    # 묻는 동안 토큰이 바뀌었거나 계정이 지워졌으면 옛 토큰의 답이다.
                    if record and _token(account_id) == token:
                        store(account_id, record)


def _outdated(account_ids, interval):
    records, now = _load(), time.time()
    return [account_id for account_id in account_ids
            if not 0 <= now - records.get(account_id, {}).get("checkedAt", 0) < interval]


@contextlib.contextmanager
def _turn_to_ask():
    """한 번에 한 프로세스만 묻게 한다. 앞선 프로세스가 끝나지 않으면 False."""
    try:
        lock = open(str(LOCK_FILE), "w")
    except OSError:
        yield False
        return
    with lock:
        deadline = time.monotonic() + ANSWER_TIMEOUT + 10
        is_my_turn = _try_lock(lock)
        while not is_my_turn and time.monotonic() < deadline:
            time.sleep(0.2)
            is_my_turn = _try_lock(lock)
        yield is_my_turn


def _try_lock(lock):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _ask_for_account(account_id):
    token = _token(account_id)
    return token, ask_claude(token) if token else None


def _token(account_id):
    try:
        return read_token(account_id)
    except SetupTokenError:
        return None


def _load():
    """계정 ID별 기록. 다른 버전이 썼거나 깨져 읽을 수 없는 기록은 없는 것으로 본다."""
    try:
        records = json.loads(STORE_FILE.read_text()).items()
    except (OSError, ValueError, AttributeError):
        return {}
    return {account_id: record for account_id, record in records
            if isinstance(record, dict) and record.get("outcome") in OUTCOME_TEXT
            and isinstance(record.get("checkedAt"), int)}


def stored(account_id):
    """마지막으로 확인한 기록. 없으면 None."""
    return _load().get(account_id)


def store(account_id, record):
    """이 계정의 기록을 바꾼다. record가 None이면 지운다."""
    records = _load()
    records.pop(account_id, None)
    if record:
        records[account_id] = record
    with contextlib.suppress(OSError):
        _atomic_write(STORE_FILE, json.dumps(records))


def usage(record):
    """화면이 /login 계정의 사용량과 똑같이 그릴 수 있는 dict."""
    values = {}
    for key in ("fiveHour", "sevenDay"):
        values[key] = (record or {}).get(key)
        resets_at = (record or {}).get(key + "ResetAt")
        values[key + "ResetAt"] = datetime.fromtimestamp(resets_at, timezone.utc) if resets_at else None
    return values


def checked_at(record):
    """확인한 시각. 오늘이 아니면 날짜까지."""
    moment = datetime.fromtimestamp(record["checkedAt"])
    return moment.strftime("%H:%M" if moment.date() == datetime.now().date() else "%m-%d %H:%M")


def note(record):
    """확인 결과와 확인한 시각 한 줄."""
    if not record:
        return "사용량 확인 불가 · 아직 확인하지 않았습니다"
    has_usage = any(record.get(key) is not None for key in ("fiveHour", "sevenDay"))
    return " · ".join(([] if has_usage else ["사용량 확인 불가"])
                      + [OUTCOME_TEXT[record["outcome"]], "%s 확인" % checked_at(record)])
