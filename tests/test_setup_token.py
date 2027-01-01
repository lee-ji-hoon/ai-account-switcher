"""setup-token 계정을 가짜 HOME, security, claude, 네트워크 위에서 명령 단위로 검증한다."""
import fcntl
import json
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from datetime import date, timedelta
from getpass import GetPassWarning
from hashlib import sha256
from pathlib import Path
from unittest import mock

from claude_account_manager.commands import setup_token_cmd
from claude_account_manager.setup_token import SetupTokenError, one_year_after
from claude_account_manager.shell_integration import render_fragment

REPO_ROOT = Path(__file__).resolve().parent.parent
MANAGER = REPO_ROOT / "account_manager.py"
SHELLS = [name for name in ("zsh", "bash") if shutil.which(name)]

TOKEN = "sk-ant-oat01-FAKE-setup-token-not-real-0001"
NEW_TOKEN = "sk-ant-oat01-FAKE-setup-token-not-real-0002"
USER_TOKEN = "sk-ant-oat01-FAKE-exported-by-user-not-real"
TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
MARK_ENV = "SWITCHBOARD_SETUP_TOKEN_MARK"
SERVICE = "Switchboard-claude-setup-token"
LOGIN_KEY = "Claude Code-credentials|switchboard-test"
ARGUMENTS = ["-p", "공백 있는 한글 인자", "a  b", "", "$HOME;'\"*"]

FAKE_SECURITY = r'''#!@PYTHON@ -S
import json, os, shlex, signal, sys

home = os.environ["HOME"]
store_path = os.path.join(home, "fake-keychain.json")
with open(os.path.join(home, "security-argv.log"), "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")


def run(args):
    command, rest, options = args[0], list(args[1:]), {}
    while rest:
        name = rest.pop(0)
        takes_value = name in ("-s", "-a") or (name == "-w" and command == "add-generic-password")
        options[name] = rest.pop(0) if takes_value else True
    try:
        with open(store_path) as store_file:
            store = json.load(store_file)
    except FileNotFoundError:
        store = {}
    key = options["-s"] + "|" + options.get("-a", "")
    if command == "find-generic-password":
        if os.environ.get("FAKE_KEYCHAIN_LOCKED"):
            return 36
        if key not in store:
            return 44
        # 진짜 security처럼 ASCII로 찍을 수 없는 글자가 하나라도 있으면 전체를 16진수로 낸다.
        value = store[key]
        print(value if all(" " <= letter <= "~" for letter in value) else value.encode().hex())
        return 0
    if os.environ.get("FAKE_KEYCHAIN_DISCARDS_WRITES"):
        return 0
    if os.environ.get("FAKE_KEYCHAIN_REFUSES_DELETE") and command == "delete-generic-password":
        return 36
    if command == "add-generic-password":
        store[key] = options["-w"]
        interrupt_path = os.path.join(home, "interrupt-save")
        interrupts = os.path.exists(interrupt_path)
    elif store.pop(key, None) is None:
        return 44
    with open(store_path, "w") as store_file:
        json.dump(store, store_file)
    if command == "add-generic-password" and interrupts:
        os.unlink(interrupt_path)
        os.kill(os.getppid(), signal.SIGINT)
        signal.pause()
    return 0


if sys.argv[1:] == ["-i"]:
    for line in sys.stdin:
        run(shlex.split(line))
    sys.exit(0)
sys.exit(run(sys.argv[1:]))
'''

FAKE_CLAUDE = r'''#!/bin/sh
printf '%s\0' "$#" "$@" > "$HOME/claude-argv"
env > "$HOME/claude-env"
echo >> "$HOME/claude-calls"
[ ! -e "$HOME/claude-child" ] || { sleep 60 & echo "$$ $!" > "$HOME/claude-child"; }
[ ! -e "$HOME/claude-swaps-keychain" ] || cp "$HOME/claude-swaps-keychain" "$HOME/fake-keychain.json"
[ ! -e "$HOME/claude-answer" ] || cat "$HOME/claude-answer"
[ ! -e "$HOME/claude-pause" ] || exec sleep "$(cat "$HOME/claude-pause")"
exit "${FAKE_CLAUDE_EXIT:-0}"
'''

CLAUDE_WORDS = "claude가 출력한 말"
ANSWERED = {"type": "result", "subtype": "success", "is_error": False, "result": CLAUDE_WORDS}
FAILED = {"type": "result", "subtype": "success", "is_error": True, "result": CLAUDE_WORDS}
AUTH_FAILED = [
    {"type": "system", "subtype": "api_retry", "error_status": 401, "error": "authentication_failed"},
    {"type": "assistant", "error": "authentication_failed", "message": {"content": CLAUDE_WORDS}},
    FAILED,
]


def _limits(five_hour, seven_day, status="allowed"):
    windows = {name: {"utilization": utilization, "resetsAt": 4102444800, "status": status}
               for name, utilization in (("five_hour", five_hour), ("seven_day", seven_day))}
    return {"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": 4102444800, "rateLimitType": "five_hour", "unifiedWindows": windows}}

FAKE_NETWORK = r'''
import json, os, urllib.error, urllib.request


class _Response:
    status = 200

    def __init__(self, body):
        self._body = json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _urlopen(request, timeout=None):
    url = request if isinstance(request, str) else request.full_url
    with open(os.path.join(os.environ["HOME"], "network.log"), "ab") as log:
        log.write(url.encode() + b"\n" + json.dumps(dict(getattr(request, "headers", {}))).encode() + b"\n")
        log.write((getattr(request, "data", None) or b"") + b"\n")
    if url.startswith("https://api.telegram.org/"):
        return _Response({"ok": True, "result": {"message_id": 1}})
    if url.endswith("/v1/oauth/token"):
        return _Response({"access_token": "work-access-2", "refresh_token": "work-refresh-2", "expires_in": 28800})
    raise urllib.error.URLError("network blocked in test")


urllib.request.urlopen = _urlopen
'''


def _login_credential(name):
    return {"claudeAiOauth": {
        "accessToken": name + "-access", "refreshToken": name + "-refresh",
        "expiresAt": 4102444800000, "subscriptionType": "pro",
    }}


class SetupTokenTestCase(unittest.TestCase):
    """현재 /login 계정 home, 저장된 /login 계정 work, setup-token 계정 max 를 둔 임시 HOME."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.accounts = self.home / ".claude" / "accounts"
        self.accounts.mkdir(parents=True)
        self.active_file = self.accounts / "active-setup-token.json"

        binaries = self.home / "bin"
        binaries.mkdir()
        for name, content in (
            ("security", FAKE_SECURITY.replace("@PYTHON@", sys.executable)),
            ("claude", FAKE_CLAUDE),
            ("python3", '#!/bin/sh\nexec "%s" "$@"\n' % sys.executable),
            ("pbcopy", '#!/bin/sh\ncat > "$HOME/pasteboard"\n'),
        ):
            (binaries / name).write_text(content)
            (binaries / name).chmod(0o755)
        guard = self.home / "guard"
        guard.mkdir()
        (guard / "sitecustomize.py").write_text(FAKE_NETWORK)
        self.environment = {
            "HOME": str(self.home), "USER": "switchboard-test", "LANG": "en_US.UTF-8",
            "PATH": "%s:/usr/bin:/bin" % binaries, "PYTHONPATH": str(guard), "TMPDIR": str(self.home / "tmp"),
        }
        (self.home / "tmp").mkdir()

        plugin = self.home / ".claude" / "plugins" / "cache" / "local" / "account"
        plugin.mkdir(parents=True)
        (plugin / "9.9.9").symlink_to(REPO_ROOT)
        (self.home / "shell.sh").write_text(render_fragment())
        self.write_accounts()

    def write_accounts(self):
        self.login_profile = {"emailAddress": "home@example.test", "displayName": "home"}
        (self.home / ".claude.json").write_text(json.dumps({"oauthAccount": self.login_profile}))
        entries = []
        for name in ("home", "work"):
            (self.accounts / ("profile_%s.json" % name)).write_text(
                json.dumps({"emailAddress": name + "@example.test", "displayName": name}))
            (self.accounts / ("credential_%s.json" % name)).write_text(json.dumps(_login_credential(name)))
            entries.append({
                "id": name, "name": name, "email": name + "@example.test", "plan": "Pro",
                "profileFile": "profile_%s.json" % name, "credentialFile": "credential_%s.json" % name,
            })
        entries.append({
            "id": "setup-token-max", "name": "max", "email": "", "emailLabel": "home@example.test", "plan": "Max5",
            "authType": "setup-token", "createdAt": "2026-12-30T00:00:00",
            "tokenExpiresOn": (date.today() + timedelta(days=300)).isoformat(), "tokenExpiryEstimated": True,
        })
        self.write_index(entries)
        self.write_keychain({
            LOGIN_KEY: json.dumps(_login_credential("home")),
            SERVICE + "|setup-token-max": TOKEN,
        })
        (self.accounts / ".token-owner-cache.json").write_text(json.dumps({
            sha256((name + "-access").encode()).hexdigest()[:16]:
                {"uuid": name + "-uuid", "email": name + "@example.test", "org_uuid": ""}
            for name in ("home", "work")
        }))

    def write_index(self, entries):
        (self.accounts / "index.json").write_text(
            json.dumps({"version": 1, "accounts": entries, "activeAccountId": "home"}))

    def index(self):
        return json.loads((self.accounts / "index.json").read_text())

    def entry(self, account_id):
        return next((acc for acc in self.index()["accounts"] if acc["id"] == account_id), None)

    def write_keychain(self, store):
        (self.home / "fake-keychain.json").write_text(json.dumps(store))

    def keychain(self):
        return json.loads((self.home / "fake-keychain.json").read_text())

    def activate(self, account_id="setup-token-max"):
        self.active_file.write_text(json.dumps({"accountId": account_id}))

    def answer(self, *events):
        """가짜 claude가 stream-json으로 낼 줄. 문자열은 그대로 낸다."""
        (self.home / "claude-answer").write_text("".join(
            (event if isinstance(event, str) else json.dumps(event)) + "\n" for event in events))

    def questions(self):
        """지금까지 claude를 실행한 횟수."""
        path = self.home / "claude-calls"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def usage_store(self):
        path = self.accounts / ".setup-token-usage.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def manager(self, *args, **options):
        environment = dict(self.environment, **options.pop("env", {}))
        completed = subprocess.run(
            [sys.executable, str(MANAGER)] + list(args), env=environment, cwd=str(self.home),
            stdin=options.pop("stdin", subprocess.DEVNULL), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, **options)
        self.assertNotIn("Traceback", completed.stderr)
        self.assert_token_confined(completed.stdout, completed.stderr)
        return completed

    def shell(self, name, script, env=None):
        """fragment를 읽은 셸에서 script를 실행한다. 인자 배열은 "$@" 로 준다."""
        script_path = self.home / "script.sh"
        script_path.write_text(script)
        command = {"zsh": ["zsh", "-f"], "bash": ["bash", "-O", "expand_aliases"]}[name]
        completed = subprocess.run(
            command + [str(script_path)] + ARGUMENTS, env=dict(self.environment, **(env or {})),
            cwd=str(self.home), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True)
        self.assert_token_confined(completed.stdout, completed.stderr)
        return completed

    def launched(self):
        """가짜 claude가 받은 (인자, 환경). 실행되지 않았으면 None."""
        argv_path, env_path = self.home / "claude-argv", self.home / "claude-env"
        if not argv_path.exists():
            return None
        count, *argv = argv_path.read_bytes().decode().split("\0")[:-1]
        self.assertEqual(int(count), len(argv))
        environment = dict(line.split("=", 1) for line in env_path.read_text().splitlines() if "=" in line)
        environment.pop("_", None)
        argv_path.unlink()
        env_path.unlink()
        return argv, environment

    def assert_token_confined(self, *outputs):
        """토큰은 Keychain과 claude 프로세스 환경에만 있어야 한다."""
        for token in (TOKEN, NEW_TOKEN):
            for output in outputs:
                self.assertNotIn(token, output)
            for path in self.home.rglob("*"):
                if path.is_symlink() or not path.is_file() or path.name in (
                        "fake-keychain.json", "claude-env", "claude-swaps-keychain"):
                    continue
                if REPO_ROOT in path.resolve().parents:
                    continue
                self.assertNotIn(token.encode(), path.read_bytes(), str(path))

    def assert_login_untouched(self):
        self.assertEqual({"oauthAccount": self.login_profile}, json.loads((self.home / ".claude.json").read_text()))
        self.assertEqual(json.dumps(_login_credential("home")), self.keychain()[LOGIN_KEY])

    def network(self):
        path = self.home / "network.log"
        return path.read_bytes().decode() if path.exists() else ""


class RegisterTest(SetupTokenTestCase):
    METHOD = "어떻게 등록할까요"
    SECRET = [("토큰 (화면", TOKEN), ("저장할까요", "")]
    TYPED = [("계정 이름", "업무 Max"), ("이메일", ""), ("플랜 번호", "4"), ("만료일 YYYY", "")] + SECRET
    NOT_LISTED = ("계정 번호", "3")

    def setUp(self):
        super().setUp()
        self.write_index(self.index()["accounts"][:2])
        self.write_keychain({LOGIN_KEY: json.dumps(_login_credential("home"))})
        self.answer(_limits(0.22, 0.36), ANSWERED)

    def add(self, answers, args=(), env=None):
        """실제 터미널처럼 pty에서 account add 를 돌리고 화면에 나온 글자를 돌려준다."""
        pid, terminal = pty.fork()
        if pid == 0:
            os.chdir(str(self.home))
            os.execve(sys.executable, [sys.executable, str(MANAGER), "add"] + list(args),
                      dict(self.environment, TERM="dumb", **(env or {})))
        screen, seen = b"", 0
        try:
            for prompt, answer in list(answers) + [(None, None)]:
                while prompt is None or prompt.encode() not in screen[seen:]:
                    if not select.select([terminal], [], [], 30)[0]:
                        self.fail("%r 를 기다리다 멈춤\n%s" % (prompt, screen.decode(errors="replace")))
                    try:
                        chunk = os.read(terminal, 4096)
                    except OSError:
                        chunk = b""
                    if not chunk:
                        break
                    screen += chunk
                if prompt is not None:
                    self.assertIn(prompt, screen[seen:].decode(errors="replace"))
                    seen = len(screen)
                    os.write(terminal, (answer if isinstance(answer, bytes) else answer.encode()) + b"\n")
        finally:
            os.close(terminal)
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        text = screen.decode(errors="replace")
        self.assertNotIn("Traceback", text)
        self.assert_token_confined(text)
        return text

    def register(self, answers, args=(), env=None):
        """setup-token 등록을 고른다. 계정을 고르는 순서는 home(지금 로그인), work, 직접 입력이다."""
        return self.add([(self.METHOD, "2")] + list(answers), args, env)

    def pick(self, number, expiry="", token=TOKEN, args=(), env=None):
        """/login 계정을 골라 등록하고 목록에서 마지막 항목을 돌려준다."""
        screen = self.register([("계정 번호", number), ("만료일 YYYY", expiry), ("토큰 (화면", token),
                                ("저장할까요", "")], args, env)
        return self.index()["accounts"][-1], screen

    def setup_token_items(self):
        return {key: value for key, value in self.keychain().items() if key.startswith(SERVICE)}

    def test_enter_copies_the_account_that_is_logged_in_now(self):
        started_on = date.today()
        login_files = {path: path.read_bytes() for path in self.accounts.glob("*_*.json")}
        login_entries = self.index()["accounts"]
        account, screen = self.pick("")

        self.assertEqual(("home", "home@example.test", "Pro"),
                         (account["name"], account["emailLabel"], account["plan"]), screen)
        self.assertIn(account["tokenExpiresOn"],
                      {one_year_after(day).isoformat() for day in (started_on, date.today())})
        self.assertTrue(account["tokenExpiryEstimated"])
        self.assertIn("추정", screen)
        self.assertIn("토큰으로는 계정을 확인할 수 없어", screen)
        self.assertEqual({SERVICE + "|" + account["id"]: TOKEN}, self.setup_token_items())
        self.assertFalse(self.active_file.exists())
        self.assertEqual(login_entries, self.index()["accounts"][:2])
        self.assertEqual(login_files, {path: path.read_bytes() for path in self.accounts.glob("*_*.json")})
        self.assert_login_untouched()

    def test_registered_account_is_never_taken_for_the_login_account(self):
        registered = self.pick("")[0]
        for command in ("auto-add", "refresh-all", "refresh-expiring"):
            self.manager(command)

        self.assertEqual("", registered["email"], "3.3.1 훅은 email만 보고 /login 토큰을 복사한다")
        self.assertEqual(registered, self.entry(registered["id"]))
        self.assertFalse((self.accounts / ("credential_%s.json" % registered["id"])).exists())
        self.assertEqual(2, self.manager("list").stdout.count("home@example.test"))

    def test_login_account_that_is_not_saved_yet_can_be_picked(self):
        for owner, plan in (("home-uuid", "Pro"), ("someone-else", "?")):
            with self.subTest(keychain_owner=owner):
                self.setUp()
                self.login_profile["accountUuid"] = "home-uuid"
                (self.home / ".claude.json").write_text(json.dumps({"oauthAccount": self.login_profile}))
                cache = self.accounts / ".token-owner-cache.json"
                cache.write_text(cache.read_text().replace("home-uuid", owner))
                self.write_index([self.entry("work")])
                account, screen = self.pick("")
                self.assertEqual(("home", "home@example.test", plan),
                                 (account["name"], account["emailLabel"], account["plan"]), screen)

    def test_given_name_replaces_only_the_copied_name(self):
        account = self.pick("2", args=["업무", "Max"])[0]
        self.assertEqual(("업무 Max", "work@example.test"), (account["name"], account["emailLabel"]))

    def test_picking_the_same_account_again_replaces_its_token_and_expiry(self):
        before = self.pick("", args=["업무"])[0]
        after = self.pick("", expiry="2099-01-02", token=NEW_TOKEN)[0]

        self.assertEqual(dict(before, tokenExpiresOn="2099-01-02", tokenExpiryEstimated=False), after)
        self.assertEqual(3, len(self.index()["accounts"]))
        self.assertEqual({SERVICE + "|" + after["id"]: NEW_TOKEN}, self.setup_token_items())

    def test_same_name_and_email_in_another_organization_is_another_account(self):
        self.write_index([self.entry("home"), dict(
            self.entry("home"), id="home_team", organizationName="Team A", organizationUuid="org-a")])
        self.pick("1")
        account, screen = self.pick("2", token=NEW_TOKEN)

        self.assertEqual("Team A", account["organizationName"])
        self.assertIn("@Team A", screen)
        self.assertEqual({TOKEN, NEW_TOKEN}, set(self.setup_token_items().values()))
        self.assertEqual(4, len(self.index()["accounts"]))

    def test_account_that_is_not_listed_is_typed_in(self):
        self.register([self.NOT_LISTED] + self.TYPED)
        account = self.index()["accounts"][-1]
        self.assertEqual(("업무 Max", "", "Max20"), (account["name"], account["emailLabel"], account["plan"]))

        self.register([self.NOT_LISTED, ("만료일 YYYY", ""), ("토큰 (화면", NEW_TOKEN), ("저장할까요", "")],
                      args=["업무", "Max"])
        self.assertEqual({SERVICE + "|" + account["id"]: NEW_TOKEN}, self.setup_token_items())

    def test_logged_out_mac_without_accounts_goes_straight_to_typing(self):
        (self.home / ".claude.json").write_text("{}")
        self.write_index([])
        self.assertIn("/login 하세요", self.add([(self.METHOD, "1")]))
        screen = self.register(self.TYPED)
        self.assertNotIn("어느 계정의 토큰", screen)
        self.assertEqual(["업무 Max"], [acc["name"] for acc in self.index()["accounts"]])

    def test_stray_bytes_of_an_erased_letter_are_dropped_from_the_name(self):
        for label, env in (("UTF-8", {}), ("C", {"LANG": "C"})):
            for source in ("입력", "인자"):
                with self.subTest(locale=label, source=source):
                    self.setUp()
                    typed = [("계정 이름", b"\xebsmile")] if source == "입력" else []
                    screen = self.register([self.NOT_LISTED] + typed + self.TYPED[1:],
                                           args=[] if typed else [b"\xebsmile"], env=env)
                    self.assertIn("smile [Max20]", screen)
                    self.assertEqual("smile", self.index()["accounts"][-1]["name"])

    def test_token_with_a_stray_byte_is_refused(self):
        screen = self.register([("계정 번호", ""), ("만료일 YYYY", ""), ("토큰 (화면", b"\xeb" + TOKEN.encode())])
        self.assertIn("setup-token 형식이 아닙니다", screen)
        self.assertEqual({}, self.setup_token_items())

    def test_token_is_not_read_when_the_terminal_would_show_it(self):
        def visible_input(prompt):
            warnings.warn("Can not control echo on the terminal.", GetPassWarning)
            return TOKEN

        with mock.patch("getpass.getpass", visible_input), self.assertRaises(SetupTokenError):
            setup_token_cmd._ask_token()

    def test_failed_save_puts_the_keychain_back(self):
        def unwritable_folder():
            self.accounts.chmod(0o500)
            self.addCleanup(self.accounts.chmod, 0o700)

        def unwritable_text():
            index = self.index()
            index["accounts"][1]["createdAt"] = "\udceb"
            self.write_index(index["accounts"])

        def interrupted():
            (self.home / "interrupt-save").touch()

        def discarded():
            return {"FAKE_KEYCHAIN_DISCARDS_WRITES": "1"}

        for failure in (unwritable_folder, unwritable_text, interrupted, discarded):
            for already_registered in (False, True):
                with self.subTest(failure=failure.__name__, already_registered=already_registered):
                    self.setUp()
                    if already_registered:
                        self.pick("")
                    env = failure()
                    before = self.index()["accounts"], self.setup_token_items()
                    screen = self.pick("", expiry="2099-01-02", token=NEW_TOKEN, env=env)[1]
                    self.assertIn("등록하지 않았습니다", screen)
                    self.assertNotIn("되돌리지 못했습니다", screen)
                    self.assertEqual(before, (self.index()["accounts"], self.setup_token_items()))

    def test_token_left_in_the_keychain_is_reported(self):
        self.accounts.chmod(0o500)
        self.addCleanup(self.accounts.chmod, 0o700)
        screen = self.pick("", env={"FAKE_KEYCHAIN_REFUSES_DELETE": "1"})[1]
        self.assertIn("setup-token-home 도 되돌리지 못했습니다", screen)

    def test_keychain_item_that_is_not_a_token_can_be_replaced(self):
        account_id = self.pick("")[0]["id"]
        self.write_keychain(dict(self.keychain(), **{SERVICE + "|" + account_id: "cut off token value"}))
        self.assertIn("형식", self.manager("list").stdout)
        self.pick("", token=NEW_TOKEN)
        self.assertEqual({SERVICE + "|" + account_id: NEW_TOKEN}, self.setup_token_items())

    def test_locked_keychain_keeps_the_registered_token(self):
        account_id = self.pick("")[0]["id"]
        screen = self.pick("", token=NEW_TOKEN, env={"FAKE_KEYCHAIN_LOCKED": "1"})[1]
        self.assertIn("잠겨", screen)
        self.assertEqual({SERVICE + "|" + account_id: TOKEN}, self.setup_token_items())

    def test_token_that_claude_refuses_is_not_saved(self):
        self.answer(*AUTH_FAILED)
        screen = self.register([("계정 번호", ""), ("만료일 YYYY", ""), ("토큰 (화면", TOKEN)])
        self.assertIn("거절", screen)
        self.assertNotIn("저장할까요", screen)
        self.assertNotIn(CLAUDE_WORDS, screen)
        self.assertEqual({}, self.setup_token_items())
        self.assertEqual(2, len(self.index()["accounts"]))

    def test_token_that_could_not_be_checked_is_saved_only_when_asked(self):
        def broken_claude():
            (self.home / "bin" / "claude").write_text("#!/nonexistent/interpreter\n")

        for reason, prepare in (
            ("한도 초과", lambda: self.answer(_limits(1, 0.5, "rejected"), dict(FAILED, error="rate_limit"))),
            ("이유를 알 수 없습니다", lambda: self.answer()),
            ("실행하지 못했습니다", broken_claude),
        ):
            for answer, saved in (("", 0), ("y", 1)):
                with self.subTest(reason=reason, answer=answer):
                    self.setUp()
                    prepare()
                    screen = self.register([("계정 번호", ""), ("만료일 YYYY", ""), ("토큰 (화면", TOKEN),
                                            ("저장할까요", answer)])
                    self.assertIn(reason, screen)
                    self.assertEqual(saved, len(self.setup_token_items()))
                    self.assertEqual(2 + saved, len(self.index()["accounts"]))

    def test_check_before_saving_is_what_the_screens_show(self):
        self.pick("")
        self.answer(_limits(0.51, 0.62), ANSWERED)
        self.pick("", token=NEW_TOKEN)
        output = self.manager("list").stdout
        self.assertIn("51%", output)
        self.assertEqual(2, self.questions())

    def test_default_expiry_of_a_leap_day_registration_is_a_real_date(self):
        self.assertEqual(date(2029, 2, 28), one_year_after(date(2028, 2, 29)))

    def test_choice_follows_the_provider_menu(self):
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "auth.json").write_text("{}")
        screen = self.add([("어떤 계정을 추가할까요", "1"), (self.METHOD, "2"), ("계정 번호", ""), ("만료일 YYYY", "")]
                          + self.SECRET)
        self.assertRegex(screen, r"\[1\] Claude .*setup-token")
        self.assertEqual(1, len(self.setup_token_items()))

    def test_enter_at_the_choice_saves_the_login_account(self):
        self.write_index([self.entry("work")])
        screen = self.add([(self.METHOD, "")])
        self.assertEqual("home@example.test", self.index()["accounts"][-1]["email"], screen)

    def test_piped_answer_still_goes_to_the_login_account_question(self):
        saved = self.accounts / "credential_home.json"
        saved.write_text("{}")
        (self.home / "one").write_text("1\n")
        with open(str(self.home / "one")) as answer:
            completed = self.manager("add", stdin=answer)
        self.assertNotIn(self.METHOD, completed.stdout)
        self.assertEqual(_login_credential("home"), json.loads(saved.read_text()), completed.stdout)

    def test_token_given_as_the_name_is_refused(self):
        self.write_index([self.entry("work")])
        completed = self.manager("add", TOKEN)
        self.assertIn("인자", completed.stdout)
        self.assertEqual(["work"], [acc["id"] for acc in self.index()["accounts"]])


class SwitchTest(SetupTokenTestCase):
    def test_selecting_setup_token_only_records_the_active_state(self):
        completed = self.manager("switch", "setup-token-max")

        self.assertEqual({"accountId": "setup-token-max"}, json.loads(self.active_file.read_text()), completed.stdout)
        self.assert_login_untouched()
        self.assertEqual("", self.network())

    def test_selecting_the_current_login_account_ends_setup_token_use(self):
        self.activate()
        completed = self.manager("switch", "home")

        self.assertFalse(self.active_file.exists(), completed.stdout)
        self.assert_login_untouched()

    def test_selecting_another_login_account_ends_setup_token_use_and_switches(self):
        self.activate()
        self.manager("switch", "work")

        self.assertFalse(self.active_file.exists())
        self.assertEqual("work@example.test",
                         json.loads((self.home / ".claude.json").read_text())["oauthAccount"]["emailAddress"])
        self.assertIn("work-access-2", self.keychain()[LOGIN_KEY])

    def test_active_state_that_cannot_be_cleared_keeps_the_login_account(self):
        self.active_file.mkdir()
        for command in (("switch", "work"), ("switch-provider", "claude", "work", "--json")):
            with self.subTest(command[0]):
                output = self.manager(*command).stdout
                self.assertNotIn("전환 완료", output)
                self.assert_login_untouched()
                self.assertEqual("home", self.index()["activeAccountId"])

    def test_switch_says_when_claude_will_not_follow_it(self):
        fragment = self.home / ".config" / "claude-account-manager" / "shell.sh"
        fragment.parent.mkdir(parents=True)
        reads = '. "${XDG_CONFIG_HOME:-$HOME/.config}/claude-account-manager/shell.sh"\n'
        old_fragment = "alias account='_account_mgr_run'\n"
        for shell, startup_files, fragment_text, follows in (
            ("zsh", {".zshrc": reads}, render_fragment(), True),
            ("zsh", {".zprofile": reads}, render_fragment(), True),
            ("bash", {".bash_profile": reads}, render_fragment(), True),
            ("bash", {".bash_profile": ". ~/.bashrc\n", ".bashrc": reads}, render_fragment(), True),
            ("bash", {".bashrc": reads}, render_fragment(), False),
            ("bash", {".bash_profile": "", ".profile": reads}, render_fragment(), False),
            ("zsh", {".zshrc": "# " + reads}, render_fragment(), False),
            ("zsh", {".bash_profile": reads}, render_fragment(), False),
            ("zsh", {".zshrc": reads}, old_fragment, False),
            ("zsh", {".zshrc": reads}, None, False),
        ):
            with self.subTest(shell=shell, startup_files=startup_files, fragment=fragment_text and len(fragment_text)):
                for name, text in startup_files.items():
                    (self.home / name).write_text(text)
                if fragment_text is None:
                    fragment.unlink()
                else:
                    fragment.write_text(fragment_text)
                for command in (("switch", "setup-token-max"),
                                ("switch-provider", "claude", "setup-token-max", "--json")):
                    output = self.manager(*command, env={"SHELL": "/bin/" + shell}).stdout
                    self.assertIn("전환 완료", output)
                    self.assertEqual(follows, "claude 에는 적용되지 않" not in output, output)
                for name, text in startup_files.items():
                    self.assertEqual(text, (self.home / name).read_text())
                    (self.home / name).unlink()

    def test_account_whose_token_cannot_be_read_is_not_activated(self):
        for reason, env in (("잠긴 Keychain", {"FAKE_KEYCHAIN_LOCKED": "1"}), ("없는 토큰", {})):
            if not env:
                self.write_keychain({LOGIN_KEY: json.dumps(_login_credential("home"))})
            with self.subTest(reason):
                completed = self.manager("switch", "setup-token-max", env=env)
                self.assertFalse(self.active_file.exists())
                self.assertIn("Keychain", completed.stdout)

    def test_menubar_switch_handles_both_kinds_of_account(self):
        completed = self.manager("switch-provider", "claude", "setup-token-max", "--json")
        self.assertEqual("setup-token-max", json.loads(completed.stdout)["activeAccountID"], completed.stdout)
        self.assertTrue(self.active_file.exists())
        self.assert_login_untouched()

        failed = self.manager("switch-provider", "claude", "work", "--json",
                              env={"FAKE_KEYCHAIN_DISCARDS_WRITES": "1"})
        self.assertFalse(json.loads(failed.stdout)["ok"])
        self.assertTrue(self.active_file.exists())
        self.assert_login_untouched()

        completed = self.manager("switch-provider", "claude", "work", "--json")
        self.assertTrue(json.loads(completed.stdout)["ok"], completed.stdout)
        self.assertFalse(self.active_file.exists())


class UntrustedActiveStateTest(SetupTokenTestCase):
    """활성 상태를 믿을 수 없으면 /login 계정으로 실행하지 않는다."""

    def null_account(self):
        self.active_file.write_text('{"accountId": null}')

    def dangling_link(self):
        self.active_file.symlink_to(self.home / "missing.json")

    def unreadable_folder(self):
        self.accounts.chmod(0)
        self.addCleanup(self.accounts.chmod, 0o700)

    def dangling_folder(self):
        shutil.rmtree(str(self.accounts))
        self.accounts.symlink_to(self.home / "unmounted")

    def test_claude_is_not_started(self):
        for damage in (self.null_account, self.dangling_link, self.unreadable_folder, self.dangling_folder):
            self.setUp()
            damage()
            for shell in SHELLS:
                with self.subTest(damage=damage.__name__, start=shell):
                    completed = self.shell(shell, '. "$HOME/shell.sh"\nclaude "$@"\n')
                    self.assertIsNone(self.launched())
                    self.assertNotEqual(0, completed.returncode)
                    self.assertIn("command claude", completed.stderr)
            with self.subTest(damage=damage.__name__, start="launcher"):
                completed = self.launcher()
                self.assertIsNone(self.launched())
                self.assertNotEqual(0, completed.returncode)

    def test_linked_accounts_folder_is_not_mistaken_for_a_broken_one(self):
        self.accounts.rename(self.home / "elsewhere")
        self.accounts.symlink_to(self.home / "elsewhere")
        for shell in SHELLS:
            with self.subTest(start=shell):
                completed = self.shell(shell, '. "$HOME/shell.sh"\nclaude "$@"\n')
                self.assertIsNotNone(self.launched(), completed.stderr)
        with self.subTest(start="launcher"):
            completed = self.launcher()
            self.assertIsNotNone(self.launched(), completed.stderr)

    def launcher(self):
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "bin" / "claude-launch"), "-c"], env=self.environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


@unittest.skipUnless(SHELLS, "zsh와 bash가 없음")
class ShellFunctionTest(SetupTokenTestCase):
    SOURCE = '. "$HOME/shell.sh"\n'

    def test_claude_function_exists_only_when_a_setup_token_account_is_registered(self):
        registered = self.index()["accounts"]
        for shell in SHELLS:
            for entries, kind in ((registered[:2], "none"), (registered, "function")):
                with self.subTest(shell=shell, accounts=len(entries)):
                    self.write_index(entries)
                    completed = self.shell(shell, self.SOURCE + (
                        'if typeset -f claude >/dev/null; then echo function; else echo none; fi\n'))
                    self.assertEqual((kind + "\n", ""), (completed.stdout, completed.stderr))

    def test_mark_without_a_token_from_a_parent_claude_is_harmless(self):
        inherited = {MARK_ENV: sha256(TOKEN.encode()).hexdigest()}
        for shell in SHELLS:
            for active, token in ((False, None), (True, TOKEN)):
                with self.subTest(shell=shell, active=active):
                    if active:
                        self.activate()
                    self.shell(shell, self.SOURCE + 'claude "$@"\n', inherited)
                    argv, environment = self.launched()
                    self.assertEqual((ARGUMENTS, token), (argv, environment.get(TOKEN_ENV)))
                    self.assertEqual(active, MARK_ENV in environment)
                    self.assertEqual((ARGUMENTS, None), (
                        self.direct_launch(shell, inherited)[0], self.launched_token(shell, inherited)))
            self.active_file.unlink()

    def launched_token(self, shell, env):
        return self.direct_launch(shell, env)[1].get(TOKEN_ENV)

    def direct_launch(self, shell, env=None):
        self.shell(shell, 'command claude "$@"\n', env)
        return self.launched()

    def test_without_active_account_claude_runs_exactly_as_before(self):
        for shell in SHELLS:
            for env in ({}, {TOKEN_ENV: USER_TOKEN}):
                with self.subTest(shell=shell, env=env):
                    env = dict(env, FAKE_CLAUDE_EXIT="7")
                    expected = self.direct_launch(shell, env)
                    completed = self.shell(shell, self.SOURCE + 'claude "$@"\n', env)
                    self.assertEqual((7, "", ""), (completed.returncode, completed.stdout, completed.stderr))
                    self.assertEqual(expected, self.launched())

    def test_active_account_adds_only_the_token_and_its_mark(self):
        self.activate()
        for shell in SHELLS:
            with self.subTest(shell=shell):
                env = {"FAKE_CLAUDE_EXIT": "7"}
                expected_argv, expected_env = self.direct_launch(shell, env)
                completed = self.shell(shell, self.SOURCE + 'claude "$@"\n', env)
                argv, environment = self.launched()
                self.assertEqual((7, ""), (completed.returncode, completed.stdout), completed.stderr)
                self.assertEqual(expected_argv, argv)
                self.assertEqual(TOKEN, environment.pop(TOKEN_ENV))
                self.assertNotIn(TOKEN, environment.pop(MARK_ENV))
                # 새 bash 는 서브셸의 마지막 명령을 exec 하면서 SHLVL 을 하나 줄인다.
                for variables in (expected_env, environment):
                    del variables["SHLVL"]
                self.assertEqual(expected_env, environment)

    def test_token_stays_out_of_the_calling_shell_and_its_trace(self):
        self.activate()
        for shell in SHELLS:
            with self.subTest(shell=shell):
                completed = self.shell(shell, self.SOURCE + (
                    'set -xv\nclaude "$@"\nset +xv\n'
                    'echo "after:${CLAUDE_CODE_OAUTH_TOKEN-unset}:${SWITCHBOARD_SETUP_TOKEN_MARK-unset}"\n'))
                self.assertIn("after:unset:unset", completed.stdout)
                self.assertEqual(TOKEN, self.launched()[1][TOKEN_ENV])

    def test_token_stays_out_of_a_debug_trap(self):
        self.activate()
        traps = {"zsh": "trap 'print -r -- \"$ZSH_DEBUG_CMD\"' DEBUG\n",
                 "bash": "set -T\ntrap 'printf \"%s\\n\" \"$BASH_COMMAND\"' DEBUG\n"}
        for shell in SHELLS:
            with self.subTest(shell=shell):
                completed = self.shell(shell, self.SOURCE + traps[shell] + 'claude "$@"\necho after\n')
                self.assertIn("echo after", completed.stdout)
                self.assertEqual(TOKEN, self.launched()[1][TOKEN_ENV])

    def test_aliases_that_start_claude_receive_the_token(self):
        self.activate()
        aliases = ("alias claude='claude --dangerously-skip-permissions'\n"
                   "alias cly='claude --dangerously-skip-permissions'\n")
        for shell in SHELLS:
            for order, prelude in (("먼저", aliases + self.SOURCE), ("나중", self.SOURCE + aliases)):
                for name, flags in (("claude", 1), ("cly", 2)):
                    with self.subTest(shell=shell, alias=order, name=name):
                        completed = self.shell(shell, prelude + name + ' "$@"\n')
                        launched = self.launched()
                        self.assertIsNotNone(launched, completed.stderr)
                        self.assertEqual(["--dangerously-skip-permissions"] * flags + ARGUMENTS, launched[0])
                        self.assertEqual(TOKEN, launched[1][TOKEN_ENV])

    def test_claude_function_the_user_already_has_is_kept(self):
        own = 'function claude { command claude --mine "$@"; }\n'
        for shell in SHELLS:
            for active in (False, True):
                with self.subTest(shell=shell, active=active):
                    if active:
                        self.activate()
                    completed = self.shell(shell, own + self.SOURCE + 'claude "$@"\n')
                    self.assertEqual(["--mine"] + ARGUMENTS, self.launched()[0])
                    self.assertEqual(active, "account launch" in completed.stderr)
            self.active_file.unlink()

    def test_sourcing_the_fragment_again_keeps_the_token_working(self):
        self.activate()
        for shell in SHELLS:
            with self.subTest(shell=shell):
                completed = self.shell(shell, self.SOURCE * 2 + 'claude "$@"\n')
                self.assertEqual("", completed.stderr)
                self.assertEqual(TOKEN, self.launched()[1][TOKEN_ENV])

    def test_isolated_config_dir_session_never_gets_the_token(self):
        self.activate()
        for shell in SHELLS:
            self.shell(shell, self.SOURCE + 'claude\n')
            inherited = {name: value for name, value in self.launched()[1].items() if name in (TOKEN_ENV, MARK_ENV)}
            for label, env in (("새 세션", {}), ("setup-token 세션 안", inherited)):
                with self.subTest(shell=shell, start=label):
                    env = dict(env, CLAUDE_CONFIG_DIR=str(self.home / "isolated"))
                    self.shell(shell, self.SOURCE + 'claude "$@"\n', env)
                    argv, environment = self.launched()
                    self.assertEqual(ARGUMENTS, argv)
                    self.assertNotIn(TOKEN_ENV, environment)
                    self.assertNotIn(MARK_ENV, environment)
                    self.assertEqual(env["CLAUDE_CONFIG_DIR"], environment["CLAUDE_CONFIG_DIR"])

    def test_token_exported_by_the_user_is_kept(self):
        self.activate()
        for shell in SHELLS:
            for label, env in (("표식 없음", {}), ("옛 표식이 남음", {MARK_ENV: "0" * 64})):
                with self.subTest(shell=shell, mark=label):
                    completed = self.shell(shell, self.SOURCE + 'claude\n', dict(env, **{TOKEN_ENV: USER_TOKEN}))
                    environment = self.launched()[1]
                    self.assertEqual(USER_TOKEN, environment[TOKEN_ENV])
                    self.assertNotIn(MARK_ENV, environment)
                    self.assertIn(TOKEN_ENV, completed.stderr)
                    self.assertNotIn(USER_TOKEN, completed.stderr)

    def test_claude_started_inside_claude_follows_a_later_switch(self):
        for shell in SHELLS:
            self.activate()
            self.write_keychain(dict(self.keychain(), **{SERVICE + "|setup-token-max": TOKEN}))
            self.shell(shell, self.SOURCE + 'claude\n')
            inherited = {name: value for name, value in self.launched()[1].items() if name in (TOKEN_ENV, MARK_ENV)}

            with self.subTest(shell=shell, switched_to="다른 토큰"):
                self.write_keychain(dict(self.keychain(), **{SERVICE + "|setup-token-max": NEW_TOKEN}))
                self.shell(shell, self.SOURCE + 'claude\n', inherited)
                self.assertEqual(NEW_TOKEN, self.launched()[1][TOKEN_ENV])
            with self.subTest(shell=shell, switched_to="/login 계정"):
                self.active_file.unlink()
                self.shell(shell, self.SOURCE + 'claude\n', inherited)
                environment = self.launched()[1]
                self.assertNotIn(TOKEN_ENV, environment)
                self.assertNotIn(MARK_ENV, environment)

    def test_claude_does_not_start_when_the_token_cannot_be_applied(self):
        plugin = self.home / ".claude" / "plugins" / "cache" / "local" / "account" / "9.9.9"
        old_plugin = self.home / "old-plugin"
        old_plugin.mkdir()
        (old_plugin / "account_manager.py").write_text("print('알 수 없는 명령')\n")

        def broken_state():
            self.active_file.write_text("{")

        def removed_account():
            self.activate("setup-token-gone")

        def outdated_plugin():
            plugin.unlink()
            plugin.symlink_to(old_plugin)

        def missing_plugin():
            plugin.unlink()

        cases = (
            ("잠긴 Keychain", {"FAKE_KEYCHAIN_LOCKED": "1"}, self.activate),
            ("깨진 상태 파일", {}, broken_state),
            ("목록에 없는 계정", {}, removed_account),
            ("명령을 모르는 옛 플러그인", {}, outdated_plugin),
            ("플러그인 없음", {}, missing_plugin),
        )
        for label, env, prepare in cases:
            self.activate()
            prepare()
            for shell in SHELLS:
                with self.subTest(reason=label, shell=shell):
                    completed = self.shell(shell, self.SOURCE + 'claude "$@"\n', env)
                    self.assertIsNone(self.launched())
                    self.assertNotEqual(0, completed.returncode)
                    self.assertIn("claude", completed.stderr)

    def test_stronger_credential_variables_are_reported_by_name_only(self):
        self.activate()
        for shell in SHELLS:
            with self.subTest(shell=shell):
                completed = self.shell(shell, self.SOURCE + 'claude\n', {"ANTHROPIC_API_KEY": "fake-api-key-value"})
                self.assertIn("ANTHROPIC_API_KEY", completed.stderr)
                self.assertNotIn("fake-api-key-value", completed.stderr)
                self.assertEqual(TOKEN, self.launched()[1][TOKEN_ENV])

    def test_internal_command_does_not_print_the_token_when_run_by_hand(self):
        self.activate()
        with open(str(self.home / "saved"), "w") as saved:
            completed = subprocess.run(
                ["bash", "-c", '"$0" "$1" claude-env 3>&1', sys.executable, str(MANAGER)],
                env=self.environment, stdout=saved, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertNotEqual(0, completed.returncode)
        self.assertNotIn("Traceback", completed.stderr)
        self.assert_token_confined(completed.stderr)


class LauncherTest(SetupTokenTestCase):
    def launch(self, env=None):
        completed = subprocess.run(
            [sys.executable, str(REPO_ROOT / "bin" / "claude-launch"), "-c", "한글 인자"],
            env=dict(self.environment, **(env or {})), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertNotIn("Traceback", completed.stderr)
        self.assert_token_confined(completed.stdout, completed.stderr)
        return completed

    def test_launcher_applies_the_active_account_only(self):
        self.launch()
        argv, without = self.launched()
        self.assertEqual(["-c", "한글 인자"], argv)
        self.assertNotIn(TOKEN_ENV, without)

        self.activate()
        completed = self.launch({"FAKE_CLAUDE_EXIT": "7"})
        argv, environment = self.launched()
        self.assertEqual(7, completed.returncode)
        self.assertEqual(["-c", "한글 인자"], argv)
        self.assertEqual(TOKEN, environment[TOKEN_ENV])

    def test_launcher_says_when_the_token_is_past_its_expiry(self):
        self.activate()
        self.write_index([dict(acc, **({"tokenExpiresOn": "2026-01-01"} if acc["id"] == "setup-token-max" else {}))
                          for acc in self.index()["accounts"]])
        self.assertIn("2026-01-01 만료", self.launch().stderr)
        self.assertEqual(TOKEN, self.launched()[1][TOKEN_ENV])

    def test_launcher_stops_when_the_token_cannot_be_read(self):
        self.activate()
        completed = self.launch({"FAKE_KEYCHAIN_LOCKED": "1"})
        self.assertIsNone(self.launched())
        self.assertNotEqual(0, completed.returncode)
        self.assertIn("Keychain", completed.stdout + completed.stderr)


class UsageTest(SetupTokenTestCase):
    ID = "setup-token-max"

    def setUp(self):
        super().setUp()
        self.answer(_limits(0.22, 0.36), ANSWERED)

    def write_usage(self, store):
        (self.accounts / ".setup-token-usage.json").write_text(json.dumps(store))

    def run_script(self, script, expression):
        completed = subprocess.run(
            [sys.executable, "-c", "import json, runpy, sys; loaded = runpy.run_path(sys.argv[1]); print(%s)" % expression,
             str(REPO_ROOT / script)],
            env=self.environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assert_token_confined(completed.stdout, completed.stderr)
        return completed.stdout

    def terminal(self, *args):
        """자기 터미널에서 도는 명령의 (pid, 터미널)."""
        pid, terminal = pty.fork()
        if pid == 0:
            os.chdir(str(self.home))
            os.execve(sys.executable, [sys.executable, str(MANAGER)] + list(args), self.environment)
        return pid, terminal

    def screen(self, terminal, until=None):
        """until이 나올 때까지, 없으면 명령이 끝날 때까지 터미널에 나온 글자."""
        output = b""
        while until is None or until.encode() not in output:
            self.assertTrue(select.select([terminal], [], [], 40)[0], output.decode("utf-8", "replace"))
            try:
                chunk = os.read(terminal, 4096)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
        return output.decode("utf-8", "replace")

    def assert_processes_ended(self):
        """가짜 claude와 그 자식이 모두 끝났다."""
        for pid in map(int, (self.home / "claude-child").read_text().split()):
            deadline = time.monotonic() + 5
            with self.subTest(pid=pid), self.assertRaises(ProcessLookupError):
                while time.monotonic() < deadline:
                    os.kill(pid, 0)
                    time.sleep(0.05)
                os.kill(pid, signal.SIGKILL)

    def old_record(self, minutes=31, **changes):
        """minutes분 전에 22%, 36%로 답을 받은 기록."""
        return dict({"outcome": "answered", "checkedAt": int(time.time()) - minutes * 60, "fiveHour": 22,
                     "fiveHourResetAt": 4102444800, "sevenDay": 36, "sevenDayResetAt": 4102444800}, **changes)

    def snapshot_account(self):
        snapshot = json.loads(self.run_script(
            "prototype/switchboard-menubar/Resources/live_snapshot.py", "json.dumps(loaded['claude_provider']())"))
        return next(acc for acc in snapshot["accounts"] if acc["name"] == "max")

    def dashboard_row(self):
        page = self.run_script("bin/claude-dashboard", "loaded['render_dashboard']()")
        return next(line for line in page.splitlines() if "| max |" in line)

    def test_screens_share_one_answer_and_say_when_it_was_checked(self):
        self.activate()
        for command in ("list", "switch", "check", "current"):
            with self.subTest(command):
                output = self.manager(command).stdout
                self.assertRegex(output, r"현재 .*22% \| ⏱ \d+h \d+m")
                self.assertRegex(output, r"주간 .*36% \| ⏱ \d+h \d+m")
                self.assertRegex(output, r"\d\d:\d\d 확인")
        self.assertRegex(self.dashboard_row(), r"22%.*36%.*\d\d:\d\d 확인")
        account = self.snapshot_account()
        self.assertEqual([("5시간", 22), ("주간", 36)],
                         [(window["label"], window["usedPercent"]) for window in account["usage"]])
        self.assertRegex(account["benefits"][0]["detail"], r"사용량 \d\d:\d\d 확인$")
        self.assertEqual(1, self.questions())
        self.assertNotIn(TOKEN, self.network())

    def test_question_is_asked_in_an_isolated_claude(self):
        self.manager("list", env={
            "ANTHROPIC_API_KEY": "fake-key", "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDECODE": "1",
            TOKEN_ENV: USER_TOKEN, MARK_ENV: "fake-mark"})
        argv, environment = self.launched()

        self.assertEqual("-p", argv[0])
        for option in ("--safe-mode", "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands"):
            self.assertIn(option, argv)
        self.assertEqual("", argv[argv.index("--tools") + 1])
        self.assertNotIn(TOKEN, " ".join(argv))
        self.assertEqual(TOKEN, environment[TOKEN_ENV])
        self.assertEqual({TOKEN_ENV, "CLAUDE_CONFIG_DIR"}, {
            name for name in environment if name.startswith(("CLAUDE", "ANTHROPIC", "SWITCHBOARD"))})
        for folder in (environment["CLAUDE_CONFIG_DIR"], environment["PWD"]):
            self.assertIn(self.home / "tmp", Path(folder).resolve().parents)
        self.assertEqual([], list((self.home / "tmp").iterdir()))

    def test_question_is_repeated_only_after_the_interval_of_the_screen(self):
        def list_on_terminal():
            pid, terminal = self.terminal("list")
            self.screen(terminal)
            os.waitpid(pid, 0)
            os.close(terminal)

        self.activate()
        self.manager("list")
        record = self.usage_store()[self.ID]
        by_hand = {9: 0, 11: 1, -60: 1}
        by_itself = {11: 0, 29: 0, 31: 1}
        for name, show, minutes_to_questions in (
            ("list on a terminal", list_on_terminal, by_hand),
            ("list", lambda: self.manager("list"), by_itself),
            ("switch", lambda: self.manager("switch"), by_itself),
            ("check", lambda: self.manager("check"), by_hand),
            ("current", lambda: self.manager("current"), {31: 0}),
            ("menubar", self.snapshot_account, by_itself),
            ("dashboard", self.dashboard_row, by_itself),
        ):
            for minutes, questions in minutes_to_questions.items():
                with self.subTest(screen=name, minutes=minutes):
                    self.write_usage({self.ID: dict(record, checkedAt=int(time.time()) - minutes * 60)})
                    before = self.questions()
                    show()
                    self.assertEqual(questions, self.questions() - before)

    def test_failure_delays_the_next_question_only_briefly(self):
        self.activate()
        for show, minutes_to_questions in (
                (lambda: self.manager("check"), {1: 0, 3: 1}), (self.snapshot_account, {5: 0, 7: 1})):
            for minutes, questions in minutes_to_questions.items():
                failed_at = int(time.time()) - minutes * 60
                for record in ({"outcome": "not-started", "checkedAt": failed_at},
                               self.old_record(failure="not-started", failedAt=failed_at)):
                    with self.subTest(minutes=minutes, record=record):
                        self.write_usage({self.ID: record})
                        before = self.questions()
                        show()
                        self.assertEqual(questions, self.questions() - before)
        self.write_usage({self.ID: self.old_record(5, failure="not-started", failedAt=int(time.time()) - 240)})
        self.manager("check")
        self.assertEqual(4, self.questions())

        self.answer(FAILED)
        self.write_usage({self.ID: {"outcome": "not-started", "checkedAt": int(time.time()) - 180}})
        for _ in range(2):
            self.assertNotIn("찾지 못했거나", self.manager("check").stdout)
        self.assertEqual(5, self.questions())

    def test_failure_keeps_the_last_usage_and_says_when_it_was_checked(self):
        self.activate()
        record = self.old_record()
        checked = time.strftime("%H:%M", time.localtime(record["checkedAt"]))

        def unusable_claude():
            (self.home / "bin" / "claude").write_text("#!/nonexistent/interpreter\n")

        for fail, reason in ((lambda: self.answer(FAILED), "이유를 알 수 없습니다"), (unusable_claude, "찾지 못했거나")):
            with self.subTest(reason):
                self.setUp()
                self.activate()
                fail()
                self.write_usage({self.ID: record})
                for command in ("list", "current"):
                    output = self.manager(command).stdout
                    self.assertRegex(output, r"현재 .*22%")
                    self.assertRegex(output, r"토큰 정상 · (\d\d-\d\d )?%s 확인 · .*%s" % (checked, reason))
                self.assertRegex(self.dashboard_row(), r"22%%.*36%%.*%s 확인" % checked)
                account = self.snapshot_account()
                self.assertEqual([22, 36], [window["usedPercent"] for window in account["usage"]])
                self.assertRegex(account["benefits"][0]["detail"], r"%s 확인$" % checked)

    def test_refused_token_is_never_hidden_by_an_older_or_a_failed_answer(self):
        self.write_usage({self.ID: self.old_record()})
        self.answer(*AUTH_FAILED)
        self.manager("list")
        self.write_usage({self.ID: dict(self.usage_store()[self.ID], checkedAt=int(time.time()) - 31 * 60)})
        self.answer(FAILED)
        output = self.manager("list").stdout
        self.assertEqual(2, self.questions())
        self.assertIn("claude 가 토큰을 거절했습니다", output)
        self.assertNotIn("22%", output)
        self.assertEqual("unavailable", self.snapshot_account()["health"])

    def test_usage_above_the_limit_is_shown_as_full(self):
        self.answer(_limits(1.03, 0.36), ANSWERED)
        output = self.manager("list").stdout
        self.assertRegex(output, r"현재 .*100%")
        self.assertRegex(output, r"주간 .*36%")

    def test_failures_are_named_kept_and_never_quoted(self):
        def shape(five_hour):
            return {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"five_hour": five_hour}}}

        cases = {
            "거절": [AUTH_FAILED],
            "한도 초과": [[_limits(1, 0.5, "rejected"), FAILED], [dict(FAILED, error="rate_limit")]],
            "이유를 알 수 없습니다": [[], ["{\"type\": \"result\", ", CLAUDE_WORDS], [FAILED], ["[]", "1", "null"]],
            "사용량 확인 불가 · 토큰 정상": [
                [ANSWERED], [{"type": "rate_limit_event", "rate_limit_info": CLAUDE_WORDS}, ANSWERED],
                [shape({"resetsAt": 4102444800}), ANSWERED], [shape({"utilization": "0.2"}), ANSWERED],
                [shape({"utilization": -0.1}), ANSWERED], [shape({"utilization": float("nan")}), ANSWERED],
                [shape({"utilization": float("inf")}), ANSWERED], [shape(0.2), ANSWERED],
            ],
        }
        for reason, streams in cases.items():
            for events in streams:
                with self.subTest(reason=reason, events=events):
                    self.setUp()
                    self.answer(*events)
                    for _ in range(2):
                        output = self.manager("list").stdout
                        self.assertRegex(output, re.escape(reason) + r".* \d\d:\d\d 확인")
                        self.assertNotIn(CLAUDE_WORDS, output + json.dumps(self.usage_store(), ensure_ascii=False))
                    self.assertEqual(1, self.questions())

    def test_reset_time_of_another_shape_leaves_only_the_percentage(self):
        for resets_at in ("soon", 4102444800000, None):
            with self.subTest(resets_at=resets_at):
                self.setUp()
                event = _limits(0.22, 0.36)
                event["rate_limit_info"]["unifiedWindows"]["five_hour"]["resetsAt"] = resets_at
                self.answer(event, ANSWERED)
                self.assertRegex(self.manager("list").stdout, r"현재 .*22%\n")

    def test_claude_that_does_not_finish_is_stopped(self):
        (self.home / "claude-pause").write_text("60")
        for events, outcome in (([], "timeout"), ([_limits(1, 0.5, "rejected")], "limited")):
            with self.subTest(outcome=outcome):
                (self.home / "claude-child").write_text("")
                self.answer(*events)
                completed = subprocess.run(
                    [sys.executable, "-c",
                     "from claude_account_manager import setup_token_usage as usage\n"
                     "usage.ANSWER_TIMEOUT = 2\n"
                     "print(usage.ask_claude('%s')['outcome'])" % TOKEN],
                    env=dict(self.environment, PYTHONPATH=str(REPO_ROOT)), cwd=str(self.home), timeout=30,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
                self.assertEqual(outcome, completed.stdout.strip(), completed.stderr)
                self.assertEqual([], list((self.home / "tmp").iterdir()))
                self.assert_processes_ended()

    def test_process_left_by_claude_does_not_hold_the_answer(self):
        (self.home / "claude-child").write_text("")
        started = time.monotonic()
        self.assertIn("22%", self.manager("list").stdout)
        self.assertLess(time.monotonic() - started, 20)
        self.assert_processes_ended()

    def test_waiting_for_another_screen_counts_toward_the_limit(self):
        (self.home / "claude-pause").write_text("60")
        self.answer()
        self.write_usage({self.ID: self.old_record()})
        self.assertLess(self.refresh_while_another_screen_asks(""), 6.5)
        self.assertEqual((0, None), (self.questions(), self.usage_store()[self.ID].get("failure")),
                         "답을 받기 어려운 시간만 남았는데 물었다")
        self.assertLess(self.refresh_while_another_screen_asks("usage.ANSWER_TAKES = 0\n"), 6.5)
        record = self.usage_store()[self.ID]
        self.assertEqual((1, "timeout", 22), (self.questions(), record["failure"], record["fiveHour"]))

    def refresh_while_another_screen_asks(self, setting):
        """차례를 기다렸다가 묻는 확인에 걸린 시간."""
        completed = subprocess.run(
            [sys.executable, "-c",
             "import fcntl, threading, time\n"
             "from claude_account_manager import setup_token_usage as usage\n" + setting +
             "lock = open(str(usage.LOCK_FILE), 'w')\n"
             "fcntl.flock(lock, fcntl.LOCK_EX)\n"
             "threading.Timer(2, lock.close).start()\n"
             "started = time.monotonic()\n"
             "usage.refresh([{'id': '%s', 'authType': 'setup-token'}], usage.BY_HAND, limit=5)\n"
             "print(time.monotonic() - started)" % self.ID],
            env=dict(self.environment, PYTHONPATH=str(REPO_ROOT)), cwd=str(self.home), timeout=60,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual("", completed.stderr)
        return float(completed.stdout)

    def test_menubar_shows_the_stored_usage_when_another_screen_keeps_asking(self):
        self.write_usage({self.ID: self.old_record()})
        with open(str(self.accounts / ".setup-token-usage.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            started = time.monotonic()
            account = self.snapshot_account()
        self.assertLess(time.monotonic() - started, 25)
        self.assertEqual((0, 22), (self.questions(), account["usage"][0]["usedPercent"]))

    def test_leaving_the_screen_ends_the_question_and_keeps_no_record(self):
        def press(key):
            def leave(terminal):
                os.write(terminal, key)
                # macOS에서는 남은 출력을 읽어 주지 않으면 프로세스가 끝나지 못한다.
                self.screen(terminal)
                os.close(terminal)
            return leave

        for name, leave in (("Ctrl-C", press(b"\x03")), ("Ctrl-\\", press(b"\x1c")), ("터미널 닫기", os.close)):
            with self.subTest(name):
                self.setUp()
                (self.home / "claude-pause").write_text("60")
                (self.home / "claude-child").write_text("")
                pid, terminal = self.terminal("list")
                ended, deadline = 0, time.monotonic() + 40
                try:
                    self.assertIn("사용량 확인 중", self.screen(terminal, until="사용량 확인 중"))
                    while not (self.home / "claude-child").read_text() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    left = time.monotonic()
                    leave(terminal)
                    while not ended and time.monotonic() < deadline:
                        time.sleep(0.05)
                        ended = os.waitpid(pid, os.WNOHANG)[0]
                finally:
                    if not ended:
                        os.kill(pid, signal.SIGKILL)
                        os.waitpid(pid, 0)
                self.assertEqual(pid, ended, "화면을 떠나도 끝나지 않음")
                self.assertLess(time.monotonic() - left, 15)
                self.assert_processes_ended()
                self.assertEqual({}, self.usage_store())
                self.assertEqual([], list((self.home / "tmp").iterdir()))

    def test_ending_the_registration_check_ends_claude_too(self):
        (self.home / "claude-pause").write_text("60")
        (self.home / "claude-child").write_text("")
        check = subprocess.Popen(
            [sys.executable, "-c", "from claude_account_manager import setup_token_usage as usage\n"
                                   "usage.ask_claude('%s')" % TOKEN],
            env=dict(self.environment, PYTHONPATH=str(REPO_ROOT)), cwd=str(self.home))
        deadline = time.monotonic() + 20
        while not (self.home / "claude-child").read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        check.terminate()
        self.assertNotEqual(0, check.wait(timeout=20))
        self.assert_processes_ended()
        self.assertEqual([], list((self.home / "tmp").iterdir()))

    def test_only_a_terminal_that_waits_for_an_answer_is_told(self):
        notice = "사용량 확인 중"
        self.assertNotIn(notice, self.manager("list").stdout)
        pid, terminal = self.terminal("list")
        self.assertNotIn(notice, self.screen(terminal))
        os.waitpid(pid, 0)
        os.close(terminal)

        self.write_usage({})
        pid, terminal = self.terminal("switch")
        self.assertIn(notice, self.screen(terminal, until="22%"))
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        os.close(terminal)

        self.write_usage({})
        self.write_keychain({key: value for key, value in self.keychain().items() if not key.startswith(SERVICE)})
        pid, terminal = self.terminal("list")
        self.assertNotIn(notice, self.screen(terminal))
        os.waitpid(pid, 0)
        os.close(terminal)

    def test_token_is_given_to_the_cli_and_never_to_the_desktop_app(self):
        cli = self.home / ".claude" / "local" / "claude"
        cli.parent.mkdir()
        (self.home / "bin" / "claude").rename(cli)
        app = self.home / "Claude.app" / "Contents" / "MacOS" / "Claude"
        app.parent.mkdir(parents=True)
        app.write_text('#!/bin/sh\ntouch "$HOME/desktop-app"\n')
        app.chmod(0o755)
        (self.home / "bin" / "claude").symlink_to(app)
        launch = [sys.executable, str(REPO_ROOT / "bin" / "claude-launch"), "-c"]

        self.assertIn("22%", self.manager("list").stdout)
        self.assertIsNotNone(self.launched())
        self.activate()
        subprocess.run(launch, env=self.environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.assertEqual(TOKEN, self.launched()[1][TOKEN_ENV])
        self.assertFalse((self.home / "desktop-app").exists())

        self.active_file.unlink()
        subprocess.run(launch, env=self.environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.assertTrue((self.home / "desktop-app").exists())

    def test_several_accounts_are_asked_together_with_their_own_token(self):
        self.write_index(self.index()["accounts"] + [dict(self.entry(self.ID), id="setup-token-team", name="team")])
        self.write_keychain(dict(self.keychain(), **{SERVICE + "|setup-token-team": NEW_TOKEN}))
        self.assertEqual(2, self.manager("list").stdout.count("22%"))
        self.assertEqual(2, self.questions())
        self.assertEqual({self.ID, "setup-token-team"}, set(self.usage_store()))

    def test_claude_that_cannot_be_started_is_named(self):
        (self.home / "bin" / "claude").write_text("#!/nonexistent/interpreter\n")
        self.assertRegex(self.manager("list").stdout, r"확인 불가 · claude 를 찾지 못했거나 .* \d\d:\d\d 확인")

    def test_screens_opened_together_ask_once(self):
        (self.home / "claude-pause").write_text("1")
        screens = [subprocess.Popen([sys.executable, str(MANAGER), "list"], env=self.environment, cwd=str(self.home),
                                    stdout=subprocess.PIPE, universal_newlines=True) for _ in range(3)]
        for screen in screens:
            self.assertIn("22%", screen.communicate()[0])
        self.assertEqual(1, self.questions())

    def test_answer_for_a_token_replaced_meanwhile_is_dropped(self):
        (self.home / "claude-swaps-keychain").write_text(
            json.dumps(dict(self.keychain(), **{SERVICE + "|" + self.ID: NEW_TOKEN})))
        self.manager("list")
        self.assertEqual({}, self.usage_store())

    def test_record_that_cannot_be_read_is_asked_again(self):
        now = int(time.time())
        for number, store in enumerate((
                [], {self.ID: None}, {self.ID: {"outcome": "answered", "checkedAt": "12:00"}},
                {self.ID: {"outcome": "다음 버전의 결과", "checkedAt": now}}), 1):
            with self.subTest(store=store):
                self.write_usage(store)
                self.assertIn("22%", self.manager("list").stdout)
                self.assertEqual(number, self.questions())

    def test_removing_the_account_forgets_its_usage(self):
        self.manager("list")
        self.assertEqual({self.ID}, set(self.usage_store()))
        (self.home / "yes").write_text("y\n")
        with open(str(self.home / "yes")) as answer:
            self.manager("remove", self.ID, stdin=answer)
        self.assertEqual({}, self.usage_store())

    def test_refused_token_is_not_offered_for_switching_in_the_menubar(self):
        self.answer(*AUTH_FAILED)
        account = self.snapshot_account()
        self.assertEqual(("unavailable", False, []), (account["health"], account["switchable"], account["usage"]))
        self.assertRegex(account["benefits"][0]["detail"], r"사용량 \d\d:\d\d 확인 실패$")


class OtherCommandsTest(SetupTokenTestCase):
    def test_list_check_and_current_describe_the_active_setup_token_account(self):
        self.activate()
        for command in ("list", "check", "current"):
            with self.subTest(command):
                output = self.manager(command).stdout
                self.assertIn("max", output)
                self.assertIn("추정", output)
                self.assertIn("확인 불가", output)
        self.assertNotIn(TOKEN, self.network())

    def test_list_and_current_say_when_claude_stopped_following_the_active_account(self):
        fragment = self.home / ".config" / "claude-account-manager" / "shell.sh"
        fragment.parent.mkdir(parents=True)
        (self.home / ".zshrc").write_text('. "$HOME/.config/claude-account-manager/shell.sh"\n')
        for text, active, warned in (
                (render_fragment(), True, False), ("alias account='_account_mgr_run'\n", True, True),
                ("alias account='_account_mgr_run'\n", False, False)):
            fragment.write_text(text)
            self.activate() if active else self.active_file.unlink()
            for command in ("list", "current"):
                with self.subTest(command, active=active, warned=warned):
                    output = self.manager(command, env={"SHELL": "/bin/zsh"}).stdout
                    self.assertEqual(warned, "claude 에는 적용되지 않" in output, output)

    def test_check_does_not_blame_the_network_or_ask_for_login(self):
        self.activate()
        output = self.manager("check").stdout
        self.assertNotIn("네트워크", output)
        self.assertNotIn("/login", output)
        self.assertEqual("", self.network())

    def test_interactive_screens_list_the_setup_token_account(self):
        for command in ("switch", "remove"):
            with self.subTest(command):
                self.assertIn("max", self.manager(command).stdout)

    def test_logged_out_mac_does_not_look_up_usage_for_the_setup_token_account(self):
        (self.home / ".claude.json").write_text("{}")
        self.write_index([self.entry("setup-token-max")])
        for command in ("list", "switch", "refresh-all"):
            with self.subTest(command):
                self.manager(command)
                self.assertEqual("", self.network())

    def test_hooks_leave_the_setup_token_account_alone(self):
        self.activate()
        before = self.entry("setup-token-max")
        for command in ("auto-add", "refresh-all", "refresh-expiring"):
            with self.subTest(command):
                completed = self.manager(command)
                self.assertEqual(0, completed.returncode)
                self.assertNotIn("setup-token-max", completed.stdout + completed.stderr)
        self.assertEqual(before, self.entry("setup-token-max"))
        self.assertTrue(self.active_file.exists())
        self.assertEqual(("", 0), (self.network(), self.questions()))

    def test_rename_needs_a_name_that_can_be_written(self):
        for typed, name in ((b"\xeb", "work"), (b"\xebsmile", "smile")):
            with self.subTest(typed=typed):
                self.manager("rename", "work", typed)
                self.assertEqual(name, self.entry("work")["name"])

    def test_auto_add_registers_a_login_account_that_shares_the_email(self):
        self.write_index([acc for acc in self.index()["accounts"] if acc["id"] != "home"])
        self.manager("auto-add")
        self.assertIsNotNone(self.entry("home"))

    def test_remove_erases_the_token_and_the_active_state(self):
        self.activate()
        (self.home / "yes").write_text("y\n")
        with open(str(self.home / "yes")) as answer:
            refused = self.manager("remove", "setup-token-max", stdin=answer,
                                   env={"FAKE_KEYCHAIN_REFUSES_DELETE": "1"})
        self.assertIsNotNone(self.entry("setup-token-max"), refused.stdout)
        self.assertTrue(self.active_file.exists())

        with open(str(self.home / "yes")) as answer:
            removed = self.manager("remove", "setup-token-max", stdin=answer)
        self.assertIn("max (setup-token)", removed.stdout)
        self.assertIn("/login 계정을 씁니다", removed.stdout)
        self.assertIsNone(self.entry("setup-token-max"))
        self.assertNotIn(SERVICE + "|setup-token-max", self.keychain())
        self.assertFalse(self.active_file.exists())
        self.assert_login_untouched()

    def test_remove_keeps_the_token_while_the_active_state_is_unreadable(self):
        self.active_file.write_text("{")
        (self.home / "yes").write_text("y\n")
        with open(str(self.home / "yes")) as answer:
            self.manager("remove", "setup-token-max", stdin=answer)
        self.assertIsNotNone(self.entry("setup-token-max"))
        self.assertIn(SERVICE + "|setup-token-max", self.keychain())

    def test_removing_a_login_account_never_makes_setup_token_the_login_account(self):
        self.write_index([acc for acc in self.index()["accounts"] if acc["id"] != "work"][::-1])
        (self.home / "yes").write_text("y\n")
        with open(str(self.home / "yes")) as answer:
            self.manager("remove", "home", stdin=answer)
        self.assertIsNone(self.index()["activeAccountId"])

    def test_set_plan_changes_only_the_plan(self):
        self.manager("set-plan", "setup-token-max", "Max20")
        self.assertEqual("Max20", self.entry("setup-token-max")["plan"])

    def test_export_and_push_leave_the_setup_token_account_out_and_say_so(self):
        self.activate()
        config = self.home / ".claude" / "hooks"
        config.mkdir()
        (config / "telegram-config.json").write_text(json.dumps({"bot_token": "fake-bot", "chat_id": 1}))

        exported = self.manager("export").stdout
        self.assertIn("home-access", exported)
        pushed = self.manager("push").stdout
        self.assertIn("work-refresh", self.network())
        self.assertNotIn("setup-token-max", self.network())
        for output in (exported, pushed):
            self.assertIn("제외", output)

    def test_menubar_snapshot_shows_the_active_account_without_the_token(self):
        self.activate()
        script = REPO_ROOT / "prototype" / "switchboard-menubar" / "Resources" / "live_snapshot.py"
        completed = subprocess.run(
            [sys.executable, "-c",
             "import json, runpy, sys; print(json.dumps(runpy.run_path(sys.argv[1])['claude_provider']()))", str(script)],
            env=self.environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assert_token_confined(completed.stdout, completed.stderr)
        snapshot = json.loads(completed.stdout)
        account = next(acc for acc in snapshot["accounts"] if acc["name"] == "max")
        self.assertEqual(account["id"], snapshot["activeAccountID"])
        self.assertIn("claude 에는 적용되지 않", snapshot["note"])
        self.assertEqual(("ready", True, []), (account["health"], account["switchable"], account["usage"]))


if __name__ == "__main__":
    unittest.main()
