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
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from .account import is_setup_token_account
from .config import ACCOUNTS_DIR
from .setup_token import MARK_ENV, TOKEN_ENV, SetupTokenError, read_token
from .storage import _atomic_write

BY_HAND = 10 * 60    # 사람이 터미널에서 연 화면이 다시 묻는 간격(초)
BY_ITSELF = 30 * 60  # 메뉴바, 대시보드, 예약 작업처럼 저절로 부르는 쪽이 다시 묻는 간격(초)
AFTER_FAILURE = 5    # 실패한 뒤에는 간격을 이만큼 나눠 일찍 다시 묻는다. 한 화면의 실패가 다른 화면을 오래 막지 않는다
ANSWER_TIMEOUT = 30
ANSWER_TAKES = 10    # 차례를 기다리다 남은 시간이 이보다 짧으면 묻지 않는다. 답을 못 받고 사용량만 쓴다
STORE_FILE = ACCOUNTS_DIR / ".setup-token-usage.json"
LOCK_FILE = ACCOUNTS_DIR / ".setup-token-usage.lock"

ANSWERED, REFUSED, LIMITED, TIMED_OUT, FAILED, NOT_STARTED = (
    "answered", "refused", "limited", "timeout", "failed", "not-started")
OUTCOME_TEXT = {
    ANSWERED: "토큰 정상",
    REFUSED: "claude 가 토큰을 거절했습니다. account add 로 새 토큰을 등록하세요",
    LIMITED: "사용 한도 초과",
    TIMED_OUT: "제한 시간 안에 답이 없었습니다",
    FAILED: "claude 가 답하지 못했고 이유를 알 수 없습니다",
    NOT_STARTED: "claude 를 찾지 못했거나 실행하지 못했습니다",
}

QUESTION = [
    "-p", "Reply with the single word OK", "--model", "haiku", "--output-format", "stream-json", "--verbose",
    "--safe-mode", "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands",
    "--tools", "", "--system-prompt", "Reply with the single word OK.",
]


def _search_path():
    # 메뉴바 앱과 launchd가 주는 PATH에는 claude와 node가 있는 폴더가 빠져 있다.
    home = Path.home()
    return os.pathsep.join([os.environ.get("PATH", os.defpath)] + [str(folder) for folder in (
        home / ".local" / "bin", home / ".claude" / "local", "/usr/local/bin", "/opt/homebrew/bin",
        home / ".npm" / "bin")])


def find_claude():
    """setup-token을 넘겨도 되는 claude CLI의 경로. 없으면 None."""
    for folder in _search_path().split(os.pathsep):
        path = shutil.which("claude", path=folder)
        # Claude 데스크톱 앱도 /usr/local/bin/claude 링크를 만든다.
        if path and not any(parent.suffix.lower() == ".app" for parent in Path(path).resolve().parents):
            return path
    return None


def ask_claude(token, deadline=None, stop=None):
    """이 토큰만 가진 claude에 한 번 묻고 저장할 기록을 돌려준다. deadline이 지나거나 stop이 켜지면 그만둔다."""
    executable = find_claude()
    if executable is None:
        return {"outcome": NOT_STARTED, "checkedAt": int(time.time())}
    environment = {name: value for name, value in os.environ.items()
                   if not name.startswith(("ANTHROPIC_", "CLAUDE")) and name != MARK_ENV}
    try:
        folder = Path(tempfile.mkdtemp(prefix="switchboard-"))
        try:
            for name in ("config", "work"):
                (folder / name).mkdir()
            environment.update({"PATH": _search_path(), "CLAUDE_CONFIG_DIR": str(folder / "config"), TOKEN_ENV: token})
            with _leaving_raises():
                record = _read(*_run([executable] + QUESTION, environment, str(folder / "work"),
                                     deadline or time.monotonic() + ANSWER_TIMEOUT, stop or threading.Event()))
        finally:
            shutil.rmtree(str(folder), ignore_errors=True)
    except OSError:
        record = {"outcome": NOT_STARTED}
    return dict(record, checkedAt=int(time.time()))


def _run(command, environment, folder, deadline, stop):
    """표준출력과 시간 초과 여부. claude와 그 자식까지 모두 끝내고 돌아온다."""
    # 자식까지 한 번에 끝내려고 그룹을 나눈다. 그래서 Ctrl-C와 터미널 종료는 claude에 직접 닿지 않는다.
    process = subprocess.Popen(command, env=environment, cwd=folder, start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    is_late = False
    try:
        # 끝난 claude의 자식이 표준출력을 잡고 있으면 communicate가 돌아오지 않아, 짧게 끊어 가며 확인한다.
        while process.poll() is None and not is_late and not stop.is_set():
            try:
                return process.communicate(timeout=0.2)[0], False
            except subprocess.TimeoutExpired:
                is_late = time.monotonic() >= deadline
        _kill_group(process)
        try:
            return process.communicate(timeout=1)[0], is_late
        except subprocess.TimeoutExpired as rest:
            return rest.output or b"", is_late
    finally:
        _kill_group(process)
        process.wait()


def _kill_group(process):
    # macOS는 이미 끝난 프로세스만 남은 그룹에 PermissionError를 낸다.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


@contextlib.contextmanager
def _leaving_raises():
    """터미널 종료, Ctrl-\\, SIGTERM도 Ctrl-C처럼 예외로 바꿔, 끝나기 전에 claude를 정리하게 한다."""
    def leave(number, frame):
        sys.exit(128 + number)

    is_main = threading.current_thread() is threading.main_thread()
    signals = [number for number in (signal.SIGHUP, signal.SIGQUIT, signal.SIGTERM)
               if is_main and signal.getsignal(number) == signal.SIG_DFL]
    for number in signals:
        signal.signal(number, leave)
    try:
        yield
    finally:
        for number in signals:
            signal.signal(number, signal.SIG_DFL)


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
            utilization = _number(window.get("utilization"), sys.float_info.max) if isinstance(window, dict) else None
            if utilization is not None:
                # /login 계정의 사용량도 100%까지만 보인다.
                record[key] = round(min(utilization, 1) * 100)
                record[key + "ResetAt"] = _number(window.get("resetsAt"), datetime(2200, 1, 1).timestamp())
    return record


def _number(value, highest):
    """0부터 highest까지의 수. 모양이 다르면 None."""
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return value if is_number and 0 <= value <= highest else None


def refresh(accounts, interval, limit=ANSWER_TIMEOUT, before_asking=lambda: None):
    """마지막 확인이 interval초보다 오래된 setup-token 계정만 claude에 물어 저장한다.

    여러 프로세스가 함께 불러도 한 번만 묻고, 차례를 기다린 시간까지 합쳐 limit초 안에 돌아온다.
    메시지를 보내므로 훅에서는 부르지 않는다.
    """
    deadline = time.monotonic() + limit
    account_ids = [acc["id"] for acc in accounts if is_setup_token_account(acc)]
    if not any(_token(account_id) for account_id in _outdated(account_ids, interval)):
        return
    before_asking()
    with _leaving_raises(), _turn_to_ask(deadline) as is_my_turn:
        # 기다리는 동안 앞선 프로세스가 물어봤을 수 있다.
        can_ask = is_my_turn and deadline - time.monotonic() >= ANSWER_TAKES
        outdated = _outdated(account_ids, interval) if can_ask else []
        if outdated:
            stop = threading.Event()
            with ThreadPoolExecutor(max_workers=len(outdated)) as executor:
                try:
                    questions = {executor.submit(_ask_for_account, account_id, deadline, stop): account_id
                                 for account_id in outdated}
                    for question in as_completed(questions):
                        account_id, (token, record) = questions[question], question.result()
                        # 묻는 동안 토큰이 바뀌었거나 계정이 지워졌으면 옛 토큰의 답이다.
                        if record and _token(account_id) == token:
                            store(account_id, _after(stored(account_id), record))
                finally:
                    stop.set()


def _outdated(account_ids, interval):
    records = _load()
    return [account_id for account_id in account_ids if not _is_recent(records.get(account_id), interval)]


def _is_recent(record, interval):
    def is_within(moment, seconds):
        return 0 <= time.time() - moment < seconds

    if record is None:
        return False
    if _is_unknown(record):
        return is_within(record["checkedAt"], interval / AFTER_FAILURE)
    return (is_within(record["checkedAt"], interval)
            or is_within(record.get("failedAt", 0), interval / AFTER_FAILURE))


def _is_unknown(record):
    """토큰과 사용량에 대해 아무것도 알아내지 못한 기록."""
    return record["outcome"] in (TIMED_OUT, FAILED, NOT_STARTED) and not _has_usage(record)


def _has_usage(record):
    return any(record.get(key) is not None for key in ("fiveHour", "sevenDay"))


def _after(previous, record):
    """새 결과를 반영한 기록. 아무것도 알아내지 못했으면 앞서 알아낸 것을 남기고 실패만 덧붙인다."""
    if previous and _is_unknown(record) and not _is_unknown(previous):
        return dict(previous, failure=record["outcome"], failedAt=record["checkedAt"])
    return record


@contextlib.contextmanager
def _turn_to_ask(deadline):
    """한 번에 한 프로세스만 묻게 한다. deadline까지 차례가 오지 않으면 False."""
    try:
        lock = open(str(LOCK_FILE), "w")
    except OSError:
        yield False
        return
    with lock:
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


def _ask_for_account(account_id, deadline, stop):
    token = _token(account_id)
    return token, ask_claude(token, deadline, stop) if token else None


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
            and isinstance(record.get("checkedAt"), int)
            and record.get("failure", FAILED) in OUTCOME_TEXT and isinstance(record.get("failedAt", 0), int)}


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
    """보이는 값을 확인한 시각. 오늘이 아니면 날짜까지."""
    return _clock(record["checkedAt"])


def _clock(seconds):
    moment = datetime.fromtimestamp(seconds)
    return moment.strftime("%H:%M" if moment.date() == datetime.now().date() else "%m-%d %H:%M")


def note(record):
    """확인 결과와 확인한 시각 한 줄. 그 뒤에 다시 확인하지 못했으면 그 시각과 이유도 붙인다."""
    if not record:
        return "사용량 확인 불가 · 아직 확인하지 않았습니다"
    parts = [] if _has_usage(record) else ["사용량 확인 불가"]
    parts += [OUTCOME_TEXT[record["outcome"]], "%s 확인" % checked_at(record)]
    if "failure" in record:
        parts.append("%s 다시 확인 실패: %s" % (_clock(record["failedAt"]), OUTCOME_TEXT[record["failure"]]))
    return " · ".join(parts)
