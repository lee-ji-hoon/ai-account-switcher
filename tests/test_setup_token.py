"""setup-token 계정을 가짜 HOME, security, claude, 네트워크 위에서 명령 단위로 검증한다."""
import json
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path

from claude_account_manager.setup_token import one_year_after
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
import json, os, shlex, sys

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
        print(store[key])
        return 0
    if os.environ.get("FAKE_KEYCHAIN_DISCARDS_WRITES"):
        return 0
    if os.environ.get("FAKE_KEYCHAIN_REFUSES_DELETE") and command == "delete-generic-password":
        return 36
    if command == "add-generic-password":
        store[key] = options["-w"]
    elif store.pop(key, None) is None:
        return 44
    with open(store_path, "w") as store_file:
        json.dump(store, store_file)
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
exit "${FAKE_CLAUDE_EXIT:-0}"
'''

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
            "PATH": "%s:/usr/bin:/bin" % binaries, "PYTHONPATH": str(guard),
        }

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
                if path.is_symlink() or not path.is_file() or path.name in ("fake-keychain.json", "claude-env"):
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
    def register(self, answers, args=(), env=None):
        """실제 터미널처럼 pty에서 등록 명령을 돌리고 화면에 나온 글자를 돌려준다."""
        pid, terminal = pty.fork()
        if pid == 0:
            os.chdir(str(self.home))
            os.execve(sys.executable, [sys.executable, str(MANAGER), "add-setup-token"] + list(args),
                      dict(self.environment, TERM="dumb", **(env or {})))
        screen, seen, deadline = b"", 0, time.monotonic() + 30
        for prompt, answer in list(answers) + [(None, None)]:
            while prompt is None or prompt.encode() not in screen[seen:]:
                self.assertLess(time.monotonic(), deadline, screen.decode(errors="replace"))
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
                os.write(terminal, answer.encode() + b"\n")
        os.close(terminal)
        status = os.waitpid(pid, 0)[1]
        text = screen.decode(errors="replace")
        self.assertNotIn("Traceback", text)
        self.assert_token_confined(text)
        return os.WEXITSTATUS(status), text

    NEW_ACCOUNT = [
        ("계정 이름", "업무 Max"), ("이메일", ""), ("플랜 번호", "4"), ("만료일", ""),
        ("토큰", TOKEN), ("저장할까요", ""),
    ]

    def setUp(self):
        super().setUp()
        self.write_index(self.index()["accounts"][:2])
        self.write_keychain({LOGIN_KEY: json.dumps(_login_credential("home"))})

    def test_registers_token_from_hidden_prompt_into_its_own_keychain_item(self):
        started_on = date.today()
        code, screen = self.register(self.NEW_ACCOUNT)

        self.assertEqual(0, code, screen)
        account = self.index()["accounts"][-1]
        self.assertEqual("업무 Max", account["name"])
        self.assertEqual("Max20", account["plan"])
        self.assertIn(account["tokenExpiresOn"],
                      {one_year_after(day).isoformat() for day in (started_on, date.today())})
        self.assertTrue(account["tokenExpiryEstimated"])
        self.assertIn("추정", screen)
        self.assertEqual(TOKEN, self.keychain()[SERVICE + "|" + account["id"]])
        self.assertFalse(self.active_file.exists())
        self.assert_login_untouched()

    def test_account_registered_with_the_login_email_is_not_taken_for_the_login_account(self):
        answers = [(prompt, "home@example.test" if prompt == "이메일" else answer)
                   for prompt, answer in self.NEW_ACCOUNT]
        self.assertEqual(0, self.register(answers)[0])
        registered = self.index()["accounts"][-1]
        for command in ("auto-add", "refresh-all", "refresh-expiring"):
            self.manager(command)

        self.assertEqual(registered, self.entry(registered["id"]))
        self.assertFalse((self.accounts / ("credential_%s.json" % registered["id"])).exists())
        self.assertEqual(2, self.manager("list").stdout.count("home@example.test"))

    def test_default_expiry_of_a_leap_day_registration_is_a_real_date(self):
        self.assertEqual(date(2029, 2, 28), one_year_after(date(2028, 2, 29)))

    def test_same_name_replaces_the_token_instead_of_adding_an_account(self):
        self.register(self.NEW_ACCOUNT)
        before = self.index()["accounts"][-1]
        code, screen = self.register(
            [("만료일", "2099-01-02"), ("토큰", NEW_TOKEN), ("저장할까요", "y")], args=["업무", "Max"])

        self.assertEqual(0, code, screen)
        self.assertEqual(3, len(self.index()["accounts"]))
        after = self.index()["accounts"][-1]
        self.assertEqual((before["id"], "Max20", "2099-01-02", False),
                         (after["id"], after["plan"], after["tokenExpiresOn"], after["tokenExpiryEstimated"]))
        self.assertEqual(NEW_TOKEN, self.keychain()[SERVICE + "|" + after["id"]])

    def test_keychain_that_drops_the_write_leaves_no_account(self):
        code, screen = self.register(self.NEW_ACCOUNT, env={"FAKE_KEYCHAIN_DISCARDS_WRITES": "1"})

        self.assertNotEqual(0, code)
        self.assertEqual(["home", "work"], [acc["id"] for acc in self.index()["accounts"]])
        self.assertIn("Keychain", screen)

    def test_token_is_refused_as_an_argument_and_without_a_terminal(self):
        for label, value in (("토큰을 인자로 줌", TOKEN), ("터미널이 아님", "업무 Max")):
            with self.subTest(label):
                completed = self.manager("add-setup-token", value)
                self.assertNotEqual(0, completed.returncode)
                self.assertEqual(["home", "work"], [acc["id"] for acc in self.index()["accounts"]])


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


@unittest.skipUnless(SHELLS, "zsh와 bash가 없음")
class ShellFunctionTest(SetupTokenTestCase):
    SOURCE = '. "$HOME/shell.sh"\n'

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

    def test_launcher_stops_when_the_token_cannot_be_read(self):
        self.activate()
        completed = self.launch({"FAKE_KEYCHAIN_LOCKED": "1"})
        self.assertIsNone(self.launched())
        self.assertNotEqual(0, completed.returncode)
        self.assertIn("Keychain", completed.stdout + completed.stderr)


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
        self.assertEqual("", self.network())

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
        self.assertEqual(("ready", True, []), (account["health"], account["switchable"], account["usage"]))


if __name__ == "__main__":
    unittest.main()
