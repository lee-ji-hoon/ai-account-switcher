"""자동 전환의 설정 명령, 백그라운드 전환, 훅을 가짜 HOME, security, claude, 네트워크 위에서 검증한다."""
import fcntl
import json
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import time
import unittest
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_setup_token import (  # noqa: E402
    FAKE_NETWORK, LOGIN_KEY, MANAGER, REPO_ROOT, SERVICE, TOKEN, SetupTokenTestCase, _login_credential, render_fragment,
)

SETUP_TOKEN = "setup-token-max"

# usage.json 의 {이름: [5시간, 주간]} 으로 답하고, expired.json 에 있는 토큰은 거절한다. 사용률을 묻거나 토큰을
# 갱신하면 on-usage.json 이나 on-refresh.json 의 파일을 써서 그 사이에 다른 프로세스가 한 일을 흉내 낸다.
FAKE_ACCOUNTS = r'''
import io, signal, urllib.parse

_log_and_block = urllib.request.urlopen


def _read(name):
    try:
        with open(os.path.join(os.environ["HOME"], name)) as source:
            return json.load(source)
    except FileNotFoundError:
        return {}


def _write_files(files):
    for path, content in files.items():
        with open(os.path.join(os.environ["HOME"], path), "w") as target:
            target.write(content)


def _answer(request, timeout=None):
    url = request if isinstance(request, str) else request.full_url
    try:
        _log_and_block(request, timeout)
    except urllib.error.URLError:
        pass
    name = request.headers.get("Authorization", "").replace("Bearer ", "").split("-")[0]
    if url.endswith("/api/oauth/profile"):
        if request.headers["Authorization"].split()[1] in _read("expired.json"):
            raise urllib.error.HTTPError(url, 401, "expired", {}, None)
        return _Response({"account": {"uuid": name + "-uuid", "email": name + "@example.test"}})
    if url.endswith("/api/oauth/usage") and _read("interrupt.json"):
        with open(os.path.join(os.environ["HOME"], "own-group"), "w") as answer:
            answer.write(str(os.getpgrp() == os.getpid()))
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            os.kill(os.getpid(), number)
    if url.endswith("/api/oauth/usage") and name in _read("usage.json"):
        _write_files(_read("on-usage.json").get(name, {}))
        if request.headers["Authorization"].split()[1] in _read("expired.json"):
            raise urllib.error.HTTPError(url, 401, "expired", {}, None)
        return _Response({window: {"utilization": used, "resets_at": "2099-01-01T00:00:00Z"}
                          for window, used in zip(("five_hour", "seven_day"), _read("usage.json")[name])})
    if url.endswith("/v1/oauth/token"):
        name = urllib.parse.parse_qs(request.data.decode())["refresh_token"][0].split("-")[0]
        _write_files(_read("on-refresh.json"))
        if name in _read("refused.json"):
            raise urllib.error.HTTPError(url, 400, "refused", {}, io.BytesIO(b'{"error": "invalid_grant"}'))
        return _Response({"access_token": name + "-access-2", "refresh_token": name + "-refresh-2",
                          "expires_in": 28800})
    raise urllib.error.URLError("network blocked in test")


urllib.request.urlopen = _answer
'''

# security를 부르기 직전마다 열려 있는 claude가 .claude.json의 numStartups를 하나 올린다.
FAKE_BUSY_CLAUDE = r'''
import json, os, sys

HOME, LOGIN_KEY = os.environ["HOME"], %r


def read(name):
    with open(os.path.join(HOME, name)) as source:
        return json.load(source)


def write(name, value):
    with open(os.path.join(HOME, name), "w") as target:
        json.dump(value, target)


def change_keychain(**changes):
    store = read("fake-keychain.json")
    item = json.loads(store[LOGIN_KEY])
    for name, values in changes.items():
        item[name] = dict(item.get(name, {}), **values)
    write("fake-keychain.json", dict(store, **{LOGIN_KEY: json.dumps(item)}))


profile = read(".claude.json")
write(".claude.json", dict(profile, numStartups=profile.get("numStartups", 0) + 1))
write("startups", read("startups") + 1)
''' % LOGIN_KEY


class AutoSwitchTestCase(SetupTokenTestCase):
    """현재 /login 계정 home은 한도에 닿았고 /login 계정 work와 spare는 비어 있다."""

    def setUp(self):
        super().setUp()
        (self.home / "guard" / "sitecustomize.py").write_text(FAKE_NETWORK + FAKE_ACCOUNTS)
        self.settings_file = self.accounts / "auto-switch.json"
        self.state_file = self.accounts / ".auto-switch-state.json"
        self.notice_file = self.accounts / ".auto-switch-notice.json"
        self.use(home=[92, 40], work=[10, 20], spare=[30, 20])

    def write_accounts(self):
        super().write_accounts()
        entries = self.index()["accounts"]
        entries.insert(2, dict(entries[1], id="spare", name="spare", email="spare@example.test",
                               profileFile="profile_spare.json", credentialFile="credential_spare.json"))
        (self.accounts / "profile_spare.json").write_text(json.dumps({"emailAddress": "spare@example.test"}))
        self.write_credential("spare", _login_credential("spare"))
        self.write_index(entries)
        (self.home / "startups").write_text("0")

    def write_credential(self, name, credential):
        (self.accounts / ("credential_%s.json" % name)).write_text(json.dumps(credential))

    def credential(self, name):
        return json.loads((self.accounts / ("credential_%s.json" % name)).read_text())["claudeAiOauth"]

    def use(self, **percentages):
        (self.home / "usage.json").write_text(json.dumps(percentages))

    def configure(self, enabled=True, accounts=None, **limits):
        self.settings_file.write_text(json.dumps(dict(
            {"enabled": enabled, "fiveHour": 90, "sevenDay": 95, "accounts": accounts or {}}, **limits)))

    def state(self):
        return json.loads(self.state_file.read_text()) if self.state_file.exists() else {}

    def age_state(self, **minutes):
        """기록된 시각을 지금부터 몇 분 전으로 바꾼다."""
        self.state_file.write_text(json.dumps(dict(
            self.state(), **{name: int(time.time()) - value * 60 for name, value in minutes.items()})))

    def judge(self, env=None):
        """훅이 띄우는 프로세스를 끝까지 돌리고 판정 이유를 돌려준다."""
        self.manager("auto-run", env=env or {})
        return self.state().get("lastReason", "")

    def run_beside_busy_claude(self, extra=""):
        security = self.home / "bin" / "security"
        security.rename(security.with_name("real-security"))
        (self.home / "busy.py").write_text(FAKE_BUSY_CLAUDE + extra)
        security.write_text('#!/bin/sh\n"%s" -S "$HOME/busy.py" && exec "$HOME/bin/real-security" "$@"\n' % sys.executable)
        security.chmod(0o755)

    def assert_nothing_claude_wrote_is_lost(self):
        self.assertEqual(json.loads((self.home / "startups").read_text()),
                         json.loads((self.home / ".claude.json").read_text())["numStartups"])

    def write_login(self, name, **others):
        """이 Mac의 Keychain에 든 로그인. others는 같은 항목의 다른 키다."""
        item = json.dumps(dict(_login_credential(name), **others), ensure_ascii=False)
        self.write_keychain(dict(self.keychain(), **{LOGIN_KEY: item}))

    def login_item(self):
        return json.loads(self.keychain()[LOGIN_KEY])

    def logged_in(self):
        """(.claude.json의 계정, Keychain의 토큰, 활성 setup-token 계정)."""
        active = json.loads(self.active_file.read_text())["accountId"] if self.active_file.exists() else None
        return (json.loads((self.home / ".claude.json").read_text())["oauthAccount"]["emailAddress"].split("@")[0],
                json.loads(self.keychain()[LOGIN_KEY])["claudeAiOauth"]["accessToken"], active)

    def usage_requests(self):
        lines = self.network().splitlines()
        return [json.loads(headers)["Authorization"].split()[1]
                for url, headers in zip(lines, lines[1:]) if url.endswith("/api/oauth/usage")]

    def write_setup_token_usage(self, five_hour, seven_day, minutes=1, outcome="answered"):
        (self.accounts / ".setup-token-usage.json").write_text(json.dumps({SETUP_TOKEN: {
            "outcome": outcome, "checkedAt": int(time.time()) - minutes * 60, "fiveHour": five_hour,
            "fiveHourResetAt": 4102444800, "sevenDay": seven_day, "sevenDayResetAt": 4102444800}}))

    HOME_LOGIN = ("home", "home-access", None)
    WORK_LOGIN = ("work", "work-access-2", None)
    SPARE_LOGIN = ("spare", "spare-access-2", None)


class SwitchTest(AutoSwitchTestCase):
    def test_nothing_happens_until_it_is_turned_on(self):
        for prepare in (lambda: None, lambda: self.configure(enabled=False)):
            prepare()
            self.assertEqual("", self.judge())
        self.assertEqual(("", {}), (self.network(), self.state()))
        self.assert_login_untouched()

    def test_full_account_is_left_for_the_best_candidate(self):
        self.configure()
        # claude가 갱신해 Keychain에만 있는 최신 토큰
        renewed = _login_credential("home")
        renewed["claudeAiOauth"].update(accessToken="home-access-renewed", expiresAt=4102444800001)
        self.write_keychain(dict(self.keychain(), **{LOGIN_KEY: json.dumps(renewed)}))

        self.judge()

        self.assertEqual(self.WORK_LOGIN, self.logged_in())
        self.assertEqual("work", self.index()["activeAccountId"])
        self.assertEqual("home-access-renewed", self.credential("home")["accessToken"])
        move = self.state()["history"][0]
        self.assertEqual(("home", "work", "5시간 92% (한도 90%)"), (move["from"], move["to"], move["reason"]))
        message = json.loads(self.notice_file.read_text())["systemMessage"]
        self.assertIn("home → work", message)
        self.assertIn("5시간 92% (한도 90%)", message)
        for path in (self.state_file, self.notice_file):
            self.assertNotRegex(path.read_text(), "@|access|refresh")
        self.assertRegex(self.manager("auto").stdout, r"\d\d:\d\d home → work · 5시간 92% \(한도 90%\)")

    def test_account_below_its_limit_is_the_only_one_asked(self):
        self.configure()
        self.use(home=[89, 94], work=[0, 0])
        self.assertIn("한도 전", self.judge())
        self.assertEqual(["home-access"], self.usage_requests())
        self.assert_login_untouched()

    def test_judgement_is_repeated_only_after_five_minutes(self):
        self.configure()
        self.use(home=[10, 10])
        self.judge()
        for minutes, requests in ((4, 1), (6, 2), (-60, 3)):
            with self.subTest(minutes=minutes):
                self.age_state(checkedAt=minutes)
                self.judge()
                self.assertEqual(requests, len(self.usage_requests()))

    def test_session_does_nothing_while_another_one_judges(self):
        self.configure()
        with open(str(self.accounts / ".auto-switch.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.judge()
            self.assertEqual("", self.network())
        self.judge()
        self.assertEqual(self.WORK_LOGIN, self.logged_in())

    def test_sessions_that_ask_together_switch_once(self):
        self.configure()
        self.use(home=[92, 40], work=[95, 40], spare=[30, 20])
        processes = [subprocess.Popen([sys.executable, str(MANAGER), "auto-run"], env=self.environment)
                     for _ in range(5)]
        for process in processes:
            self.assertEqual(0, process.wait())
        self.assertEqual(self.SPARE_LOGIN, self.logged_in())
        self.assertEqual(1, len(self.state()["history"]))
        self.assertEqual(1, self.usage_requests().count("home-access"))

    def test_change_made_by_a_person_meanwhile_wins(self):
        self.configure()
        settings = json.loads(self.settings_file.read_text())
        for name, path, content in (
            ("another login", ".claude.json", {"oauthAccount": {"emailAddress": "spare@example.test"}}),
            ("setup-token", ".claude/accounts/active-setup-token.json", {"accountId": SETUP_TOKEN}),
            ("turned off", ".claude/accounts/auto-switch.json", dict(settings, enabled=False)),
            ("account excluded", ".claude/accounts/auto-switch.json",
             dict(settings, accounts={"work": {"use": False}})),
        ):
            with self.subTest(name):
                self.write_accounts()
                self.configure()
                self.active_file.unlink() if self.active_file.exists() else None
                self.state_file.unlink() if self.state_file.exists() else None
                (self.home / "on-refresh.json").write_text(json.dumps({path: json.dumps(content)}))
                before = self.logged_in()

                self.assertIn("바뀌어", self.judge())

                self.assertEqual(content, json.loads((self.home / path).read_text()))
                self.assertEqual(before[1], self.logged_in()[1])
                self.assertEqual({"history", "failedAt"} & set(self.state()), set())

    def test_failed_switch_is_undone_and_paused_for_half_an_hour(self):
        self.configure()
        broken = {"FAKE_KEYCHAIN_DISCARDS_WRITES": "1"}
        self.assertIn("실패", self.judge(env=broken))
        self.assert_login_untouched()
        self.assertEqual("home", self.index()["activeAccountId"])
        self.assertIn("실패", json.loads(self.notice_file.read_text())["systemMessage"])
        self.assertNotIn("history", self.state())
        self.assertRegex(self.manager("auto").stdout, r"\d\d:\d\d까지 멈춤")

        for minutes, expected in ((29, self.HOME_LOGIN), (31, self.WORK_LOGIN)):
            with self.subTest(minutes=minutes):
                self.age_state(checkedAt=minutes, failedAt=minutes)
                self.judge()
                self.assertEqual(expected, self.logged_in())
        self.assertNotIn("까지 멈춤", self.manager("auto").stdout)

    def test_unusable_candidate_is_passed_over(self):
        def refused_refresh():
            (self.home / "refused.json").write_text(json.dumps({"work": True}))

        def token_of_another_account():
            self.write_credential("work", _login_credential("stranger"))

        def missing_file():
            (self.accounts / "credential_work.json").unlink()

        def expired_before():
            entries = self.index()["accounts"]
            entries[1]["refreshSoftBlock"] = {"until": "2099-01-01T00:00:00", "reason": "invalid_grant"}
            self.write_index(entries)

        self.configure()
        self.use(home=[92, 40], work=[0, 0], stranger=[0, 0], spare=[30, 20])
        for prepare in (refused_refresh, token_of_another_account, missing_file, expired_before):
            with self.subTest(prepare.__name__):
                self.write_accounts()
                self.age_state(checkedAt=60)
                prepare()
                self.judge()
                self.assertEqual(self.SPARE_LOGIN, self.logged_in())
                self.assertNotIn("failedAt", self.state())
                (self.home / "refused.json").write_text("{}")
        self.assertEqual("spare-access", self.usage_requests()[-1])
        self.assertNotIn("work-access", self.usage_requests()[-2:])

    def test_account_excluded_from_auto_switching_is_neither_asked_nor_left(self):
        self.configure(accounts={"work": {"use": False}})
        self.judge()
        self.assertEqual(self.SPARE_LOGIN, self.logged_in())
        self.assertNotIn("work-access", self.usage_requests())

        self.configure(accounts={"spare": {"use": False}})
        self.use(spare=[100, 100], work=[0, 0])
        self.age_state(checkedAt=60)
        self.assertIn("쓰지 않는 계정", self.judge())
        self.assertEqual(self.SPARE_LOGIN, self.logged_in())

    def test_hook_that_is_stopped_does_not_stop_the_switch(self):
        self.configure()
        (self.home / "interrupt.json").write_text("true")
        self.judge()
        self.assertEqual(self.WORK_LOGIN, self.logged_in())
        # 훅이 시간 초과로 끝날 때 함께 죽는 프로세스 그룹에 남아 있지 않다.
        self.assertEqual("True", (self.home / "own-group").read_text())

    def test_login_token_of_another_account_is_not_taken_for_the_active_usage(self):
        """전환하는 도중에는 .claude.json과 Keychain이 잠깐 다른 계정이다."""
        self.configure()
        self.write_keychain(dict(self.keychain(), **{LOGIN_KEY: json.dumps(_login_credential("spare"))}))
        self.use(home=[0, 0], spare=[99, 99], work=[0, 0])
        self.assertIn("알 수 없습니다", self.judge())
        self.assertEqual("spare-access", self.logged_in()[1])

    def test_candidate_a_person_has_just_logged_in_to_is_not_renewed(self):
        """refresh token은 한 번만 쓸 수 있어, 여기서 갱신하면 방금 로그인한 쪽의 토큰이 죽는다."""
        self.configure()
        login = json.dumps({"oauthAccount": {"emailAddress": "work@example.test"}})
        for asked, expired in (("home", ["work-access"]), ("spare", [])):
            with self.subTest("logs in while the usage of %s is read" % asked):
                self.write_accounts()
                self.age_state(checkedAt=60)
                (self.home / "expired.json").write_text(json.dumps(expired))
                (self.home / "on-usage.json").write_text(json.dumps({asked: {".claude.json": login}}))
                self.assertIn("바뀌어", self.judge())
                self.assertNotIn("/v1/oauth/token", self.network())

    def test_expired_login_token_is_left_for_claude_to_renew(self):
        self.configure()
        (self.home / "expired.json").write_text(json.dumps(["home-access"]))
        self.assertIn("토큰 만료", self.judge())
        self.assertNotIn("/v1/oauth/token", self.network())
        self.assert_login_untouched()

    def test_candidate_whose_token_expired_overnight_is_renewed_and_used(self):
        self.configure()
        (self.home / "expired.json").write_text(json.dumps(["work-access", "spare-access"]))
        self.judge()
        self.assertEqual(self.WORK_LOGIN, self.logged_in())
        self.assertEqual("spare-access-2", self.credential("spare")["accessToken"])

    def test_login_whose_newest_token_cannot_be_kept_is_not_replaced(self):
        self.configure()
        (self.accounts / "credential_home.json").unlink()
        (self.accounts / "credential_home.json").mkdir()
        self.assertIn("저장하지 못해", self.judge())
        self.assert_login_untouched()

    def test_only_the_last_twenty_moves_are_kept(self):
        self.configure()
        self.state_file.write_text(json.dumps({"history": [
            {"at": number, "from": "a", "to": "b", "reason": str(number)} for number in range(20)]}))
        self.judge()
        history = self.state()["history"]
        self.assertEqual((20, "1", "work"), (len(history), history[0]["reason"], history[-1]["to"]))

    def test_switch_is_recorded_even_when_the_old_history_is_broken(self):
        self.configure()
        self.state_file.write_text('{"history": "broken"}')
        self.judge()
        self.assertEqual(["work"], [move["to"] for move in self.state()["history"]])
        self.assertIn("home → work", self.notice_file.read_text())

    def test_unreadable_settings_change_nothing(self):
        for content in ("{", '{"enabled": true, "fiveHour": "90"}', '{"enabled": true, "accounts": {"work": []}}'):
            with self.subTest(content):
                self.settings_file.write_text(content)
                self.age_state(checkedAt=60)
                self.assertIn("읽을 수 없습니다", self.judge())
                self.assert_login_untouched()


class SharedWithClaudeTest(AutoSwitchTestCase):
    """열려 있는 claude도 .claude.json과 Keychain의 같은 항목을 쓴다."""

    def commands(self):
        return (("auto-run",), ("switch", "work"), ("switch-provider", "claude", "work", "--json"))

    def test_switch_changes_only_the_login(self):
        self.configure()
        self.run_beside_busy_claude()
        for command in self.commands():
            with self.subTest(command[0]):
                self.write_accounts()
                self.age_state(checkedAt=60)
                self.write_login("home", mcpOAuth={"한글 서버": "now"})
                self.write_credential("work", dict(_login_credential("work"), mcpOAuth={"한글 서버": "old"}))
                self.manager(*command)
                self.assertEqual("work", self.logged_in()[0])
                self.assertEqual("work", self.login_item()["claudeAiOauth"]["accessToken"].split("-")[0])
                self.assertEqual({"한글 서버": "now"}, self.login_item()["mcpOAuth"])
                self.assertTrue(self.keychain()[LOGIN_KEY].isascii())
                self.assert_nothing_claude_wrote_is_lost()

    def test_switch_succeeds_while_claude_saves_an_mcp_login(self):
        self.configure()
        self.write_login("home", mcpOAuth={"server": "now"})
        self.run_beside_busy_claude('''
if json.loads(read("fake-keychain.json")[LOGIN_KEY])["claudeAiOauth"]["accessToken"].startswith("work"):
    change_keychain(mcpOAuth={"server": "newer"})
''')
        self.judge()
        self.assertEqual(self.WORK_LOGIN, self.logged_in())
        self.assertEqual({"server": "newer"}, self.login_item()["mcpOAuth"])

    def test_failed_switch_takes_back_only_the_login(self):
        self.configure()
        self.run_beside_busy_claude('''
if json.loads(read("fake-keychain.json")[LOGIN_KEY])["claudeAiOauth"]["accessToken"].startswith("work"):
    change_keychain(mcpOAuth={"server": "newer"})
''')
        for name, env, mcp in (("Keychain", {"FAKE_KEYCHAIN_DISCARDS_WRITES": "1"}, "now"), ("index", {}, "newer")):
            with self.subTest("%s cannot be saved" % name):
                self.write_accounts()
                self.age_state(checkedAt=60, failedAt=60)
                self.write_login("home", mcpOAuth={"server": "now"})
                if name == "index":
                    if (self.accounts / "index.lock").exists():
                        (self.accounts / "index.lock").unlink()
                    (self.accounts / "index.lock").mkdir()
                reason = self.judge(env=env)
                self.assertIn("전환 실패", reason)
                self.assertNotIn("복구 실패", reason)
                self.assertEqual(self.HOME_LOGIN, self.logged_in())
                self.assertEqual({"server": mcp}, self.login_item()["mcpOAuth"])
                self.assert_nothing_claude_wrote_is_lost()

    def test_login_claude_renewed_after_it_was_saved_is_not_replaced(self):
        self.configure()
        self.write_login("home-renewed")
        self.run_beside_busy_claude('''
if read(".claude/accounts/credential_home.json")["claudeAiOauth"]["accessToken"] == "home-renewed-access":
    change_keychain(claudeAiOauth={"accessToken": "home-newest-access", "refreshToken": "home-newest-refresh"})
''')
        store = self.keychain()
        renewed = json.loads(store[LOGIN_KEY])
        renewed["claudeAiOauth"]["expiresAt"] += 1
        self.write_keychain(dict(store, **{LOGIN_KEY: json.dumps(renewed)}))

        self.assertIn("갱신", self.judge())

        self.assertEqual(("home", "home-newest-access", None), self.logged_in())
        self.assertEqual({"history", "failedAt"} & set(self.state()), set())
        self.assertFalse(self.notice_file.exists())

    def test_login_claude_is_about_to_renew_is_not_replaced(self):
        self.configure()
        for minutes, expected in ((-1, "home"), (9, "home"), (11, "work")):
            self.assertEqual("work-access", self.credential("work")["accessToken"])
            with self.subTest(minutes=minutes):
                login = _login_credential("home")
                login["claudeAiOauth"]["expiresAt"] = int((time.time() + minutes * 60) * 1000)
                self.write_keychain(dict(self.keychain(), **{LOGIN_KEY: json.dumps(login)}))
                self.age_state(checkedAt=60)
                reason = self.judge()
                self.assertEqual(expected, self.logged_in()[0])
                self.assertEqual(expected == "home", "만료" in reason)
                self.assertNotIn("failedAt", self.state())

    def test_unreadable_keychain_is_not_overwritten(self):
        self.configure()
        for env, item in (({"FAKE_KEYCHAIN_LOCKED": "1"}, json.dumps(_login_credential("home"))), ({}, "not json")):
            for command in self.commands():
                with self.subTest(command=command[0], env=env):
                    self.write_accounts()
                    self.age_state(checkedAt=60)
                    self.write_keychain(dict(self.keychain(), **{LOGIN_KEY: item}))
                    self.assertNotIn("전환 완료", self.manager(*command, env=env).stdout)
                    self.assertEqual(item, self.keychain()[LOGIN_KEY])
                    self.assertEqual(self.login_profile,
                                     json.loads((self.home / ".claude.json").read_text())["oauthAccount"])

    def test_unreadable_claude_json_is_not_replaced(self):
        self.configure()
        for command in self.commands():
            with self.subTest(command[0]):
                self.write_accounts()
                self.age_state(checkedAt=60)
                (self.home / ".claude.json").write_text('{"numStartups": 1')
                self.assertNotIn("전환 완료", self.manager(*command).stdout)
                self.assertEqual('{"numStartups": 1', (self.home / ".claude.json").read_text())
                self.assertEqual(_login_credential("home"), self.login_item())

    def test_login_and_token_of_different_accounts_are_reported_once(self):
        """전환 뒤에 claude가 이전 계정의 토큰을 다시 쓰면 이 상태가 되고, 판정은 계속 멈춘다."""
        self.configure()
        for name in ("spare", "home", "spare"):
            self.use(home=[0, 0], spare=[0, 0])
            self.write_login(name)
            for number in range(3):
                with self.subTest(name=name, number=number):
                    self.age_state(checkedAt=60)
                    self.judge()
                    is_told = self.notice_file.exists()
                    self.assertEqual(name == "spare" and number == 1, is_told)
                    if is_told:
                        self.assertIn("/login", json.loads(self.notice_file.read_text())["systemMessage"])
                        self.notice_file.unlink()

    def test_login_whose_token_a_container_renews_is_not_replaced(self):
        self.configure()
        lease = self.home / "cc-fleet" / "lease"
        lease.mkdir(parents=True)
        (lease / "home.lock").touch()
        self.assertIn("컨테이너", self.judge())
        self.assert_login_untouched()

    def test_account_that_needs_a_new_login_is_not_asked_again(self):
        self.configure(accounts={"spare": {"use": False}})
        (self.home / "refused.json").write_text(json.dumps({"work": True}))
        renamed = self.index()
        renamed["accounts"][2]["name"] = "그 사이에 바꾼 이름"
        (self.home / "on-refresh.json").write_text(json.dumps({".claude/accounts/index.json": json.dumps(renamed)}))
        for expired in ([], ["work-access"]):
            with self.subTest(expired=expired):
                self.write_accounts()
                work = _login_credential("work")
                work["claudeAiOauth"]["expiresAt"] = int((time.time() + 7200) * 1000)
                self.write_credential("work", work)
                (self.home / "expired.json").write_text(json.dumps(expired))
                before = self.network().count("/v1/oauth/token")
                for _ in range(2):
                    self.age_state(checkedAt=60)
                    self.judge()
                self.assertEqual(1, self.network().count("/v1/oauth/token") - before)
                self.assertEqual("그 사이에 바꾼 이름", self.entry("spare")["name"])
        self.assert_login_untouched()


class SetupTokenSwitchTest(AutoSwitchTestCase):
    """setup-token 계정은 켰을 때만, 저장된 사용량으로만 쓴다."""

    def setUp(self):
        super().setUp()
        self.fragment = self.home / ".config" / "claude-account-manager" / "shell.sh"
        self.fragment.parent.mkdir(parents=True)
        self.fragment.write_text(render_fragment())
        (self.home / ".zshrc").write_text('. "$HOME/.config/claude-account-manager/shell.sh"\n')

    def test_used_only_when_turned_on_and_checked_within_half_an_hour(self):
        self.use(home=[92, 40])
        for accounts, usage, is_chosen in (
            ({}, (0, 0, 1), False),
            ({SETUP_TOKEN: {"use": True}}, (0, 0, 31), False),
            ({SETUP_TOKEN: {"use": True}}, (0, 0, 1, "refused"), False),
            ({SETUP_TOKEN: {"use": True}}, (85, 0, 1), False),
            ({SETUP_TOKEN: {"use": True}}, (0, 0, 29), True),
        ):
            with self.subTest(accounts=accounts, usage=usage):
                self.configure(accounts=accounts)
                self.write_setup_token_usage(*usage)
                self.age_state(checkedAt=60)
                self.judge()
                self.assertEqual(self.HOME_LOGIN[:2] + (SETUP_TOKEN if is_chosen else None,), self.logged_in())
        self.assert_login_untouched()
        self.assertEqual(0, self.questions())
        self.assertIn("새로 실행하는 claude", json.loads(self.notice_file.read_text())["systemMessage"])

    def test_not_chosen_while_a_new_claude_would_not_use_it(self):
        """고르면 claude는 한도에 닿은 /login 계정으로 계속 실행되고, 그 계정은 더 이상 판정하지 않는다."""
        self.use(home=[92, 40])
        self.configure(accounts={SETUP_TOKEN: {"use": True}})
        self.write_setup_token_usage(0, 0)
        self.fragment.unlink()
        self.judge()
        self.assertEqual(self.HOME_LOGIN, self.logged_in())
        self.assertIn("account launch", self.manager("auto").stdout)

    def test_login_token_of_another_account_is_not_overwritten(self):
        self.activate()
        self.write_setup_token_usage(100, 100)
        self.configure(accounts={SETUP_TOKEN: {"use": True}})
        self.write_keychain(dict(self.keychain(), **{LOGIN_KEY: json.dumps(_login_credential("stranger"))}))
        self.assertIn("저장하지 못해", self.judge())
        self.assertEqual(("home", "stranger-access", SETUP_TOKEN), self.logged_in())

    def expire_login(self, minutes, in_file="home-access", file_lasts=0):
        """Keychain의 로그인은 minutes분 뒤 만료되고, home의 파일에는 그보다 file_lasts밀리초 뒤에 만료되는 in_file 토큰이 있다."""
        login = dict(_login_credential("home"), mcpOAuth={"server": "now"})
        login["claudeAiOauth"]["expiresAt"] = int((time.time() + minutes * 60) * 1000)
        self.write_keychain(dict(self.keychain(), **{LOGIN_KEY: json.dumps(login)}))
        login["claudeAiOauth"].update(accessToken=in_file, expiresAt=login["claudeAiOauth"]["expiresAt"] + file_lasts)
        self.write_credential("home", login)
        (self.home / "expired.json").write_text(json.dumps(["home-access"] if minutes < 0 else []))

    def set_owner(self, name):
        """home-access 토큰의 주인을 확인한 기록. name이 None이면 확인한 적이 없다."""
        (self.accounts / ".token-owner-cache.json").write_text(json.dumps({} if name is None else {
            sha256(b"home-access").hexdigest()[:16]:
                {"uuid": name + "-uuid", "email": name + "@example.test", "org_uuid": ""}}))

    def judge_again(self):
        """활성 setup-token 계정이 한도에 닿은 때의 판정."""
        self.write_setup_token_usage(100, 100)
        self.age_state(checkedAt=60)
        return self.judge()

    def test_login_that_expired_while_it_was_not_used_is_replaced(self):
        """활성이 setup-token이면 /login 토큰을 갱신할 claude가 없을 수 있어, 만료된 것을 기다리면 계속 멈춘다."""
        self.configure(accounts={SETUP_TOKEN: {"use": True}, "home": {"use": False}})
        for minutes, expected in ((-1, self.WORK_LOGIN), (3, self.HOME_LOGIN[:2] + (SETUP_TOKEN,))):
            with self.subTest(minutes=minutes):
                self.write_accounts()
                self.activate()
                self.expire_login(minutes, "home-older-access", file_lasts=-1)
                reason = self.judge_again()
                self.assertEqual(expected, self.logged_in(), reason)
                self.assertEqual(expected == self.WORK_LOGIN,
                                 self.credential("home")["accessToken"] == "home-access")

    def test_expired_login_is_replaced_only_when_no_token_is_lost(self):
        self.configure(accounts={SETUP_TOKEN: {"use": True}, "home": {"use": False}})
        for owner, minutes, in_file, file_lasts, is_replaced in (
            (None, -1, "home-older-access", -1, False),
            (None, -1, "home-other-access", 1, False),
            (None, 60, "home-access", 0, False),
            ("stranger", -1, "home-access", 0, False),
            (None, -1, "home-access", 0, True),
        ):
            with self.subTest(owner=owner, minutes=minutes, in_file=in_file):
                self.write_accounts()
                self.activate()
                self.expire_login(minutes, in_file, file_lasts)
                (self.home / "expired.json").write_text(json.dumps(["home-access"]))
                self.set_owner(owner)
                reason = self.judge_again()
                self.assertEqual(self.WORK_LOGIN if is_replaced else self.HOME_LOGIN[:2] + (SETUP_TOKEN,),
                                 self.logged_in(), reason)
                self.assertEqual(in_file, self.credential("home")["accessToken"])

    def test_expired_login_is_renewed_when_it_is_the_only_place_to_go(self):
        self.configure(accounts={SETUP_TOKEN: {"use": True}, "work": {"use": False}, "spare": {"use": False}})
        self.use(home=[10, 10])
        self.activate()
        self.expire_login(-1)
        reason = self.judge_again()
        self.assertEqual(("home", "home-access-2", None), self.logged_in(), reason)
        self.assertEqual("home-access-2", self.credential("home")["accessToken"])
        self.assertEqual({"server": "now"}, self.login_item()["mcpOAuth"])

    def test_login_that_something_else_may_renew_is_not_renewed(self):
        self.configure(accounts={SETUP_TOKEN: {"use": True}, "work": {"use": False}, "spare": {"use": False}})
        self.use(home=[10, 10])
        lease = self.home / "cc-fleet" / "lease" / "home.lock"
        lease.parent.mkdir(parents=True)
        for name, active, minutes, owner in (
            ("아직 만료 전", SETUP_TOKEN, 3, "home"), ("활성이 /login", None, -1, "home"),
            ("컨테이너가 갱신", SETUP_TOKEN, -1, "home"), ("주인이 다름", SETUP_TOKEN, -1, "stranger"),
        ):
            with self.subTest(name):
                self.write_accounts()
                self.activate() if active else self.active_file.unlink()
                self.expire_login(minutes)
                self.set_owner(owner)
                lease.touch() if name == "컨테이너가 갱신" else lease.exists() and lease.unlink()
                reason = self.judge_again()
                self.assertNotIn("/v1/oauth/token", self.network(), reason)
                self.assertEqual(self.HOME_LOGIN[:2] + (active,), self.logged_in(), reason)

    def test_refused_renewal_of_the_login_changes_nothing_and_is_not_repeated(self):
        self.configure(accounts={SETUP_TOKEN: {"use": True}, "work": {"use": False}, "spare": {"use": False}})
        self.use(home=[10, 10])
        (self.home / "refused.json").write_text(json.dumps(["home"]))
        self.activate()
        self.expire_login(-1)
        before = self.keychain(), self.credential("home")
        for _ in range(2):
            reason = self.judge_again()
            self.assertEqual(before, (self.keychain(), self.credential("home")), reason)
            self.assertEqual(self.HOME_LOGIN[:2] + (SETUP_TOKEN,), self.logged_in(), reason)
        self.assertEqual(1, self.network().count("/v1/oauth/token"))

    def test_nothing_is_switched_when_the_renewed_login_cannot_be_saved(self):
        self.configure(accounts={SETUP_TOKEN: {"use": True}})
        for name, env in (("Keychain", {"FAKE_KEYCHAIN_DISCARDS_WRITES": "1"}), ("계정 파일", {})):
            with self.subTest(name):
                self.write_accounts()
                self.activate()
                self.expire_login(-1)
                if name == "계정 파일":
                    (self.accounts / "credential_home.json").unlink()
                    (self.accounts / "credential_home.json").mkdir()
                self.write_setup_token_usage(100, 100)
                self.age_state(checkedAt=60)
                self.assertIn("갱신했지만 저장하지 못해", self.judge(env=env))
                self.assertEqual(("home", SETUP_TOKEN), self.logged_in()[::2])
                self.assertTrue(self.logged_in()[1].startswith("home"))

    def test_active_one_is_kept_unless_it_is_used_for_auto_switching(self):
        self.activate()
        self.use(home=[0, 0], work=[50, 0], spare=[50, 0])
        self.write_setup_token_usage(100, 100)
        self.configure()
        self.assertIn("쓰지 않는 계정", self.judge())
        self.assertEqual(SETUP_TOKEN, self.logged_in()[2])

        self.configure(accounts={SETUP_TOKEN: {"use": True}})
        self.age_state(checkedAt=60)
        self.judge()
        self.assertEqual(self.HOME_LOGIN, self.logged_in())
        # 지금 로그인된 계정으로 돌아갈 때 토큰을 갱신하면 열린 세션이 쓰는 토큰이 죽는다.
        self.assertNotIn("/v1/oauth/token", self.network())

    def test_login_that_is_not_registered_is_not_overwritten(self):
        self.activate()
        self.write_setup_token_usage(100, 100)
        self.configure(accounts={SETUP_TOKEN: {"use": True}})
        (self.home / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "new@example.test"}}))
        self.judge()
        self.assertEqual(("new", "home-access", SETUP_TOKEN), self.logged_in())


class SettingsTest(AutoSwitchTestCase):
    def settings(self):
        return json.loads(self.settings_file.read_text())

    def test_settings_are_changed_and_shown(self):
        for args, changed in (
            (["on"], {"enabled": True}),
            (["off"], {"enabled": False}),
            (["set", "5h=0", "week=100"], {"fiveHour": 0, "sevenDay": 100}),
            (["set", "5h=default"], {"fiveHour": 90}),
            (["set", "work", "use=off", "priority=1", "5h=50"],
             {"accounts": {"work": {"use": False, "priority": 1, "fiveHour": 50}}}),
            (["set", "work", "use=on", "priority=default", "5h=default", "week=70"],
             {"accounts": {"work": {"use": True, "sevenDay": 70}}}),
        ):
            with self.subTest(args):
                before = self.settings() if self.settings_file.exists() else {
                    "enabled": False, "fiveHour": 90, "sevenDay": 95, "accounts": {}}
                self.assertEqual(0, self.manager("auto", *args).returncode)
                self.assertEqual(dict(before, **changed), self.settings())
        self.assertRegex(self.manager("auto").stdout, r"work .*사용 · 우선순위 5 · 한도 90%/70%")

    def test_wrong_value_saves_nothing(self):
        self.manager("auto", "on")
        before = self.settings_file.read_bytes()
        for args in (
            ["set", "5h=101"], ["set", "week=-1"], ["set", "5h=90.5"], ["set", "5h="], ["set", "5h=80", "week=101"],
            ["set", "work", "priority=0"], ["set", "work", "use=maybe"], ["set", "nobody", "use=off"],
            ["set", "use=off"], ["set", "work", "color=red"], ["set", "work"], ["set"], ["onn"], ["on", "work"],
        ):
            with self.subTest(args):
                completed = self.manager("auto", *args)
                self.assertNotEqual(0, completed.returncode)
                self.assertNotEqual("", completed.stdout.strip())
                self.assertEqual(before, self.settings_file.read_bytes())

    def test_turning_on_a_setup_token_account_says_what_it_cannot_do(self):
        self.assertIn("새로 실행하는 claude", self.manager("auto", "set", SETUP_TOKEN, "use=on").stdout)
        self.assertNotIn("새로 실행하는 claude", self.manager("auto", "set", "work", "use=on").stdout)

    def test_status_says_what_it_would_do_without_doing_it(self):
        output = self.manager("auto").stdout
        self.assertIn("꺼짐", output)
        self.assertIn("home → work", output)
        self.assertIn("5시간 92% (한도 90%)", output)
        self.assertRegex(output, r"max .*사용 안 함")

        self.use(home=[92, 40], work=[95, 0], spare=[0, 90])
        output = self.manager("auto").stdout
        self.assertIn("옮길 수 있는 계정이 없습니다", output)
        self.assertIn("5시간 95% · 주간 0% · 5시간 여유가 10%p보다 적음 (한도 90%)", output)
        self.assert_login_untouched()
        self.assertEqual({}, self.state())
        self.assertNotIn("/v1/oauth/token", self.network())

    def test_list_adds_one_line_above_the_accounts_only_when_on(self):
        def lines():
            # 남은 시간은 부르는 사이에 분이 바뀌면 달라진다.
            return re.sub(r"\d+h \d+m", "<남은 시간>", self.manager("list").stdout).splitlines()

        before = lines()
        self.manager("auto", "off")
        self.assertEqual(before, lines())
        self.manager("auto", "on")
        after = lines()
        added = [line for line in after if "자동 전환" in line]
        self.assertEqual(1, len(added))
        self.assertIn("켜짐", added[0])
        after.remove(added[0])
        self.assertEqual(before, after)
        self.assertLess(lines().index(added[0]), next(i for i, line in enumerate(lines()) if "[1]" in line))

    def test_removed_account_does_not_keep_its_settings(self):
        self.manager("auto", "set", SETUP_TOKEN, "use=on")
        completed = subprocess.run(
            [sys.executable, str(MANAGER), "remove", SETUP_TOKEN], env=self.environment, input="y\n",
            stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(0, completed.returncode)
        self.assertEqual({}, self.settings()["accounts"])

    def test_terminal_menu_changes_the_same_settings(self):
        pid, terminal = pty.fork()
        if pid == 0:
            os.chdir(str(self.home))
            os.execve(sys.executable, [sys.executable, str(MANAGER), "auto"], self.environment)
        output = b""

        def answer(prompt, text):
            nonlocal output
            start = len(output)
            while prompt.encode() not in output[start:]:
                self.assertTrue(select.select([terminal], [], [], 40)[0], output.decode("utf-8", "replace"))
                chunk = os.read(terminal, 4096)
                self.assertNotEqual(b"", chunk, output.decode("utf-8", "replace"))
                output += chunk
            os.write(terminal, text.encode() + b"\n")

        answer("번호", "1")
        answer("번호", "2")
        answer("5시간 한도", "101")
        answer("5시간 한도", "80")
        answer("주간 한도", "")
        answer("번호", "3")
        answer("계정 번호", "2")
        answer("자동 전환에", "")
        answer("우선순위", "1")
        answer("5시간 한도", "")
        answer("주간 한도", "70")
        answer("번호", "")
        self.assertEqual(0, os.waitpid(pid, 0)[1])
        os.close(terminal)
        self.assertEqual({"enabled": True, "fiveHour": 80, "sevenDay": 95,
                          "accounts": {"work": {"priority": 1, "sevenDay": 70}}}, self.settings())


class HookTest(AutoSwitchTestCase):
    """UserPromptSubmit 훅."""

    NOTICE = {"systemMessage": "자동 전환: home → work"}

    def setUp(self):
        super().setUp()
        self.plugin = self.home / "plugin"
        (self.plugin / "hooks-handlers").mkdir(parents=True)
        shutil.copy(str(REPO_ROOT / "hooks-handlers" / "prompt-submit.sh"), str(self.plugin / "hooks-handlers"))
        # auto-run은 release 파일이 생기거나 시험이 끝나 HOME이 지워질 때까지 끝나지 않는다.
        (self.plugin / "account_manager.py").write_text(
            "import os, sys, time\n"
            "home = os.environ['HOME']\n"
            "with open(home + '/commands', 'a') as log:\n"
            "    log.write(sys.argv[1] + '\\n')\n"
            "print('stdout of ' + sys.argv[1])\n"
            "while sys.argv[1] == 'auto-run' and os.path.isdir(home) and not os.path.exists(home + '/release'):\n"
            "    time.sleep(0.05)\n")

    def prompt(self, plugin=None, env=None):
        completed = subprocess.run(
            ["bash", str((plugin or self.plugin) / "hooks-handlers" / "prompt-submit.sh")],
            env=dict(self.environment, **(env or {})), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        self.assertEqual((0, ""), (completed.returncode, completed.stderr))
        return completed.stdout

    def commands(self, count):
        """훅이 부른 명령. count개가 될 때까지 기다린다."""
        path, deadline = self.home / "commands", time.monotonic() + 20
        while time.monotonic() < deadline:
            commands = path.read_text().splitlines() if path.exists() else []
            if len(commands) >= count:
                break
            time.sleep(0.05)
        path.unlink()
        return commands

    def test_hook_returns_while_the_judgement_is_still_running(self):
        self.configure()
        self.assertEqual("stdout of refresh-expiring\n", self.prompt())
        self.assertEqual(["refresh-expiring", "auto-run"], self.commands(2))

    def test_no_process_is_started_while_it_is_off_or_the_session_is_isolated(self):
        (self.home / "release").touch()
        for settings, env in (
            (None, {}), ('{"enabled": false, "fiveHour": 90}', {}), ("{", {}),
            ('{"enabled": true}', {"CLAUDE_CONFIG_DIR": str(self.home / "isolated")}),
        ):
            with self.subTest(settings=settings, env=env):
                if settings:
                    self.settings_file.write_text(settings)
                self.assertEqual("stdout of refresh-expiring\n", self.prompt(env=env))
                # 켠 세션의 auto-run이 올 때까지 기다려, 앞 훅이 띄운 것이 없음을 확인한다.
                self.settings_file.write_text('{\n  "enabled" :true\n}')
                self.prompt()
                self.assertEqual(["refresh-expiring", "refresh-expiring", "auto-run"], self.commands(3))
                self.settings_file.unlink()

    def test_switch_is_announced_once_as_the_only_output(self):
        self.notice_file.write_text(json.dumps(self.NOTICE))
        isolated = self.prompt(env={"CLAUDE_CONFIG_DIR": str(self.home / "isolated")})
        self.assertNotIn("systemMessage", isolated)
        self.assertEqual(self.NOTICE, json.loads(self.prompt()))
        self.assertEqual("stdout of refresh-expiring\n", self.prompt())
        self.assertEqual([], list(self.accounts.glob(".auto-switch-notice*")))

    def test_prompt_moves_the_login_and_the_next_one_says_so(self):
        self.manager("auto", "on")
        self.prompt(REPO_ROOT)
        deadline = time.monotonic() + 40
        while not self.notice_file.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.WORK_LOGIN, self.logged_in())
        self.assertIn("home → work", json.loads(self.prompt(REPO_ROOT))["systemMessage"])


if __name__ == "__main__":
    unittest.main()
