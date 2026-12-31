"""계정 목록을 읽고 저장하기까지 오래 걸리는 명령 사이에 다른 프로세스가 목록을 바꾸는 경우."""
import contextlib
import fcntl
import os
import pty
import select
import signal
import subprocess
import sys
import time
import unittest

import test_setup_token as harness

# HOLD 가 있는 프로세스만 첫 Keychain 호출에서 release 파일이 생길 때까지 멈춘다.
HOLDING_SECURITY = r'''#!/bin/sh
if [ -n "$HOLD" ] && [ ! -e "$HOME/held" ]; then
    : > "$HOME/held"
    while [ ! -e "$HOME/release" ]; do sleep 0.05; done
fi
exec "$HOME/bin/security-store" "$@"
'''


# 목록 화면이 조직 이름을 바꿔 저장하도록 사용량과 프로필 응답을 더한다.
ORGANIZATION_NETWORK = r'''
_blocked = urllib.request.urlopen


def _oauth(request, timeout=None):
    url = request if isinstance(request, str) else request.full_url
    if url.endswith("/api/oauth/usage"):
        return _Response({"five_hour": {"utilization": 1}, "seven_day": {"utilization": 1}})
    if url.endswith("/api/oauth/profile"):
        return _Response({"organization": {"uuid": "org-1", "name": "NewTeam"}})
    return _blocked(request, timeout)


urllib.request.urlopen = _oauth
'''

SAVE_REPEATEDLY = r'''
import json, sys
from claude_account_manager import storage
for _ in range(400):
    storage.save_index({"version": 1, "accounts": [{"id": sys.argv[1] * int(sys.argv[2])}], "activeAccountId": None})
    json.loads(storage.INDEX_FILE.read_text())
'''


class OverlappingCommandsTest(harness.SetupTokenTestCase):
    METHOD = harness.RegisterTest.METHOD
    add = harness.RegisterTest.add
    register = harness.RegisterTest.register
    pick = harness.RegisterTest.pick

    def setUp(self):
        super().setUp()
        self.write_index(self.index()["accounts"][:2])
        self.write_keychain({harness.LOGIN_KEY: self.keychain()[harness.LOGIN_KEY]})
        self.answer(harness._limits(0.22, 0.36), harness.ANSWERED)
        binaries = self.home / "bin"
        (binaries / "security").rename(binaries / "security-store")
        (binaries / "security").write_text(HOLDING_SECURITY)
        (binaries / "security").chmod(0o755)

    def change_entry(self, account_id, **fields):
        entries = self.index()["accounts"]
        for entry in entries:
            if entry["id"] == account_id:
                entry.update(fields)
        self.write_index(entries)

    def ids(self):
        return [entry["id"] for entry in self.index()["accounts"]]

    def register_setup_token(self):
        return self.pick("")[0]["id"]

    @contextlib.contextmanager
    def held(self, command, *args):
        """command 가 목록을 읽고 Keychain 을 기다리는 동안 본문을 실행한 뒤 마저 끝낸다."""
        process = subprocess.Popen(
            [sys.executable, str(harness.MANAGER), command] + list(args),
            env=dict(self.environment, HOLD="1"), cwd=str(self.home), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        try:
            deadline = time.monotonic() + 30
            while not (self.home / "held").exists():
                self.assertIsNone(process.poll(), "Keychain 을 부르기 전에 끝남")
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
            yield
            (self.home / "release").write_text("")
            _, errors = process.communicate(timeout=30)
            self.assertNotIn("Traceback", errors)
        finally:
            process.kill()
            process.wait()

    @contextlib.contextmanager
    def waiting_for_input(self, args, answers, last_answer):
        """터미널 명령이 마지막 질문에서 답을 기다리는 동안 본문을 실행한 뒤 답한다."""
        pid, terminal = pty.fork()
        if pid == 0:
            os.chdir(str(self.home))
            os.execve(sys.executable, [sys.executable, str(harness.MANAGER)] + list(args),
                      dict(self.environment, TERM="dumb"))
        screen = [b""]

        def read_until(prompt):
            start = len(screen[0])
            while prompt is None or prompt.encode() not in screen[0][start:]:
                self.assertTrue(select.select([terminal], [], [], 30)[0], screen[0].decode(errors="replace"))
                try:
                    chunk = os.read(terminal, 4096)
                except OSError:
                    chunk = b""
                if not chunk:
                    self.assertIsNone(prompt, screen[0].decode(errors="replace"))
                    return
                screen[0] += chunk

        try:
            for prompt, answer in answers:
                read_until(prompt)
                os.write(terminal, answer.encode() + b"\n")
            read_until(last_answer[0])
            yield
            os.write(terminal, last_answer[1].encode() + b"\n")
            read_until(None)
            self.assertNotIn("Traceback", screen[0].decode(errors="replace"))
        finally:
            os.close(terminal)
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)

    def test_session_start_refresh_keeps_an_account_registered_meanwhile(self):
        self.change_entry("work", plan="Free")
        with self.held("refresh-all"):
            registered = self.register_setup_token()
        self.assertEqual(["home", "work", registered], self.ids())
        self.assertEqual("Pro", self.entry("work")["plan"], "갱신이 바꾼 값도 남아야 한다")

    def test_session_start_migration_keeps_an_account_registered_meanwhile(self):
        self.change_entry("home", credentialFile=None)
        with self.held("refresh-all"):
            registered = self.register_setup_token()
        self.assertEqual(["home", "work", registered], self.ids())
        self.assertEqual("credential_home.json", self.entry("home")["credentialFile"])

    def test_session_start_refresh_does_not_revive_a_removed_account(self):
        self.change_entry("work", plan="Free")
        with self.held("refresh-all"):
            self.manager_with_input("y\n", "remove", "work")
        self.assertEqual(["home"], self.ids())

    def test_session_start_refresh_keeps_a_rename_and_an_active_account_change(self):
        self.change_entry("work", plan="Free")
        with self.held("refresh-all"):
            self.manager("rename", "work", "새 이름")
            self.manager("switch", "work")
        self.assertEqual("새 이름", self.entry("work")["name"])
        self.assertEqual("work", self.index()["activeAccountId"])

    def test_prompt_refresh_keeps_changes_made_meanwhile(self):
        expiring = harness._login_credential("work")
        expiring["claudeAiOauth"]["expiresAt"] = int((time.time() + 600) * 1000)
        (self.accounts / "credential_work.json").write_text(harness.json.dumps(expiring))
        self.change_entry("work", plan="Free")
        with self.held("refresh-expiring"):
            registered = self.register_setup_token()
            self.manager("rename", "work", "새 이름")
        self.assertEqual(["home", "work", registered], self.ids())
        self.assertEqual(("새 이름", "Pro"), (self.entry("work")["name"], self.entry("work")["plan"]))

    def test_remove_waiting_for_confirmation_keeps_other_changes(self):
        with self.waiting_for_input(["remove", "work"], [], ("y/n", "y")):
            registered = self.register_setup_token()
            self.manager("rename", "home", "새 이름")
        self.assertEqual(["home", registered], self.ids())
        self.assertEqual("새 이름", self.entry("home")["name"])

    def test_token_only_add_waiting_for_a_choice_keeps_other_changes(self):
        answers = [(self.METHOD, "1")]
        with self.waiting_for_input(["add"], answers, ("번호를 입력", "1")):
            registered = self.register_setup_token()
            self.manager("rename", "home", "새 이름")
        self.assertEqual(["home", "work", registered], self.ids())
        self.assertEqual("새 이름", self.entry("home")["name"])

    def test_add_waiting_for_a_plan_keeps_other_changes(self):
        self.write_index([self.entry("work")])
        credential = harness._login_credential("home")
        del credential["claudeAiOauth"]["subscriptionType"]
        self.write_keychain({harness.LOGIN_KEY: harness.json.dumps(credential)})
        with self.waiting_for_input(["add"], [(self.METHOD, "1")], ("번호를 입력", "2")):
            self.manager("rename", "work", "새 이름")
        self.assertEqual(["work", "home"], self.ids())
        self.assertEqual("새 이름", self.entry("work")["name"])

    def test_list_screen_saving_a_team_name_keeps_an_account_registered_meanwhile(self):
        self.save_new_team_name_beside_a_registration("list")

    def test_switch_menu_saving_a_team_name_keeps_an_account_registered_meanwhile(self):
        self.save_new_team_name_beside_a_registration("switch")

    def save_new_team_name_beside_a_registration(self, command):
        with (self.home / "guard" / "sitecustomize.py").open("a") as network:
            network.write(ORGANIZATION_NETWORK)
        self.change_entry("work", organizationUuid="org-1", organizationName="OldTeam")
        with self.held(command):
            registered = self.register_setup_token()
        self.assertEqual(["home", "work", registered], self.ids())
        self.assertEqual("NewTeam", self.entry("work")["organizationName"])

    def test_hooks_give_up_on_a_held_lock_without_overwriting(self):
        self.change_entry("work", plan="Free")
        before = self.index()
        with open(str(self.accounts / "index.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for command in ("auto-add", "refresh-all", "refresh-expiring"):
                with self.subTest(command):
                    started = time.monotonic()
                    completed = self.manager(command, timeout=20)
                    self.assertEqual(0, completed.returncode, completed.stderr)
                    self.assertLess(time.monotonic() - started, 10)  # 세션 시작 훅 제한
            renamed = self.manager("rename", "work", "새 이름", timeout=20)
        self.assertEqual(1, renamed.returncode)
        self.assertIn("잠그고 있어", renamed.stderr)
        self.assertEqual(before, self.index())

    def test_processes_saving_at_once_never_leave_a_broken_list(self):
        writers = [subprocess.Popen(
            [sys.executable, "-c", SAVE_REPEATEDLY, name, size],
            env=dict(self.environment, PYTHONPATH=str(harness.REPO_ROOT)), cwd=str(self.home),
            stderr=subprocess.PIPE, universal_newlines=True) for name, size in (("a", "200000"), ("b", "10"))]
        for writer in writers:
            self.assertEqual("", writer.communicate(timeout=120)[1])

    def manager_with_input(self, text, *args):
        completed = subprocess.run(
            [sys.executable, str(harness.MANAGER)] + list(args), env=self.environment, cwd=str(self.home),
            input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertEqual(0, completed.returncode, completed.stderr)


if __name__ == "__main__":
    unittest.main()
