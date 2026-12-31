"""ID 가 겹치는 계정, 그리고 목록을 저장하지 못할 때 파일과 안내가 목록과 어긋나지 않는지."""
import contextlib
import fcntl
import io
import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest import mock

import test_setup_token as harness
from claude_account_manager import storage

PERSONAL_ORG = {"organizationUuid": "org-personal", "organizationName": "home's Organization"}


class DuplicateIdTest(harness.SetupTokenTestCase):
    add = harness.RegisterTest.add

    def login_as(self, email, token, **organization):
        profile = dict(emailAddress=email, displayName="둘째", **organization)
        (self.home / ".claude.json").write_text(json.dumps({"oauthAccount": profile}))
        self.write_keychain(dict(self.keychain(), **{harness.LOGIN_KEY: json.dumps(harness._login_credential(token))}))
        path = self.accounts / ".token-owner-cache.json"
        cache = json.loads(path.read_text())
        cache[sha256((token + "-access").encode()).hexdigest()[:16]] = {
            "uuid": token + "-uuid", "email": email, "org_uuid": organization.get("organizationUuid", "")}
        path.write_text(json.dumps(cache))
        return profile

    def holders(self, account_id):
        return [acc for acc in self.index()["accounts"] if acc["id"] == account_id]

    def accounts_by_email(self):
        return {acc["email"]: acc for acc in self.index()["accounts"] if acc["email"]}

    def saved_token(self, account_id):
        path = self.accounts / ("credential_%s.json" % account_id)
        return json.loads(path.read_text())["claudeAiOauth"]["accessToken"]

    def add_duplicate(self, account_id, **fields):
        entries = self.index()["accounts"]
        original = next(acc for acc in entries if acc["id"] == account_id)
        entries.append(dict(original, **fields))
        self.write_index(entries)

    @contextlib.contextmanager
    def locked(self):
        with open(str(self.accounts / "index.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def run_with_input(self, text, *args):
        import subprocess, sys
        return subprocess.run(
            [sys.executable, str(harness.MANAGER)] + list(args), env=self.environment, cwd=str(self.home),
            input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)

    def assert_hooks_keep_the_list(self):
        before = [(a["id"], a["name"], a["email"], a.get("organizationUuid")) for a in self.index()["accounts"]]
        for command in ("refresh-expiring", "refresh-all", "auto-add"):
            self.manager(command)
            self.assertEqual(before, [(a["id"], a["name"], a["email"], a.get("organizationUuid"))
                                      for a in self.index()["accounts"]], command)

    def test_hooks_keep_two_accounts_that_differ_only_by_mail_domain(self):
        entries = self.index()["accounts"]
        entries[1]["createdAt"] = "2026-01-01T00:00:00"
        self.write_index(entries)
        self.add_duplicate("work", name="둘째", email="work@second.test", createdAt="2026-02-01T00:00:00")
        self.assert_hooks_keep_the_list()

    def test_hooks_keep_the_organization_of_an_entry_beside_an_old_one_without_it(self):
        self.login_as("home@example.test", "home", **PERSONAL_ORG)
        self.add_duplicate("home", createdAt="2026-02-01T00:00:00", **PERSONAL_ORG)
        self.assert_hooks_keep_the_list()

    def test_entries_that_cannot_be_told_apart_are_left_alone(self):
        self.add_duplicate("work", name="둘째", email="work@second.test")
        self.assert_hooks_keep_the_list()

    def assert_both_work_accounts(self):
        saved = self.accounts_by_email()
        self.assertEqual("work", saved["work@example.test"]["id"])
        self.assertEqual("work_2", saved["work@second.test"]["id"])
        self.assertEqual("work-access", self.saved_token("work"))
        self.assertEqual("work@example.test",
                         json.loads((self.accounts / "profile_work.json").read_text())["emailAddress"])
        self.assertEqual("second-access", self.saved_token("work_2"))

    def test_add_gives_another_account_with_the_same_id_its_own_id(self):
        self.login_as("work@second.test", "second")
        self.add([("어떻게 등록할까요", "1")])
        self.assert_both_work_accounts()

    def test_session_start_gives_another_account_with_the_same_id_its_own_id(self):
        self.login_as("work@second.test", "second")
        for _ in range(2):
            self.manager("auto-add")
            self.assert_both_work_accounts()
            self.assertEqual(1, len(self.holders("work_2")))

    def test_import_and_pull_give_another_account_with_the_same_id_its_own_id(self):
        profile = {"emailAddress": "work@second.test", "displayName": "work"}
        credential = harness._login_credential("second")
        bundle = self.home / "bundle.json"
        bundle.write_text(json.dumps({"type": "claude_account_sync", "accounts": [{
            "id": "work", "name": "둘째", "email": "work@second.test", "profile": profile, "credential": credential}]}))
        original = self.index()
        for command in (("import", json.dumps({"profile": profile, "credential": credential})), ("pull", str(bundle))):
            with self.subTest(command[0]):
                (self.accounts / "index.json").write_text(json.dumps(original))
                self.manager(*command)
                self.assert_both_work_accounts()

    def test_old_entry_without_organization_gets_it_instead_of_a_second_entry(self):
        self.login_as("home@example.test", "home", **PERSONAL_ORG)
        self.manager("auto-add")
        self.assertEqual(1, len(self.holders("home")))
        self.assertEqual(("home", "org-personal"),
                         (self.holders("home")[0]["name"], self.holders("home")[0].get("organizationUuid")))
        self.assertEqual("org-personal",
                         json.loads((self.accounts / "profile_home.json").read_text())["organizationUuid"])

    def test_import_fills_the_organization_and_keeps_the_saved_token(self):
        profile = dict(emailAddress="work@example.test", displayName="work", **PERSONAL_ORG)
        self.manager("import", json.dumps({"profile": profile, "credential": harness._login_credential("stale")}))
        self.assertEqual(1, len(self.holders("work")))
        self.assertEqual("org-personal", self.holders("work")[0].get("organizationUuid"))
        self.assertEqual("work-access", self.saved_token("work"))

    def test_same_mail_with_unknown_organization_is_not_overwritten(self):
        entries = self.index()["accounts"]
        entries[1].update(organizationUuid="org-team", organizationName="Team")
        self.write_index(entries)
        self.login_as("work@example.test", "second")
        self.manager("auto-add")
        self.assertEqual("org-team", self.holders("work")[0]["organizationUuid"])
        self.assertEqual("work-access", self.saved_token("work"))
        self.assertEqual("second-access", self.saved_token("work_2"))

    def test_remove_that_cannot_save_the_list_deletes_nothing(self):
        for account_id in ("work", "setup-token-max"):
            with self.subTest(account_id), self.locked():
                completed = self.run_with_input("y\n", "remove", account_id)
                self.assertEqual(1, completed.returncode, completed.stdout)
                self.assertIsNotNone(self.entry(account_id))
        self.assertEqual("work-access", self.saved_token("work"))
        self.assertTrue((self.accounts / "profile_work.json").exists())
        self.assertIn(harness.SERVICE + "|setup-token-max", self.keychain())

    def test_remove_takes_one_of_two_entries_and_keeps_the_files_they_share(self):
        self.add_duplicate("work", name="둘째", email="work@second.test", createdAt="2026-02-01T00:00:00")
        self.run_with_input("y\n", "remove", "work")
        self.assertEqual(["work@second.test"], [acc["email"] for acc in self.holders("work")])
        self.assertEqual("work-access", self.saved_token("work"))
        self.assertTrue((self.accounts / "profile_work.json").exists())

    def test_remove_by_number_takes_the_entry_shown_at_that_number(self):
        self.add_duplicate("work", name="둘째", email="work@second.test", createdAt="2026-02-01T00:00:00")
        self.run_with_input("4\ny\n", "remove")
        self.assertEqual(["work@example.test"], [acc["email"] for acc in self.holders("work")])

    def test_switch_says_when_the_active_mark_was_not_saved(self):
        with self.locked():
            completed = self.manager("switch", "work", timeout=30)
        self.assertIn("활성 표시는 저장하지 못했습니다", completed.stdout)
        self.assertNotIn("계정 전환 완료", completed.stdout)

    def test_name_that_is_another_accounts_id_switches_nothing(self):
        entries = self.index()["accounts"]
        entries[2]["name"] = "work"
        self.write_index(entries)
        completed = self.manager("switch", "work")
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertIn("[2] work (work)", completed.stdout)
        self.assertIn("[3] work (setup-token-max)", completed.stdout)
        self.assertFalse(self.active_file.exists())
        self.assert_login_untouched()


    def test_launch_number_starts_the_account_shown_even_if_its_name_is_an_id(self):
        entries = self.index()["accounts"]
        entries[0]["name"] = "work"
        self.write_index(entries)
        completed = self.run_with_input("1\n", "launch")
        self.assertTrue((self.home / "claude-calls").exists(), completed.stdout)

    @contextlib.contextmanager
    def security_that_stops_at_delete(self, after_deleting):
        real = self.home / "bin" / "security"
        fast = real.with_name("security-fast")
        real.rename(fast)
        delete = '"$HOME/bin/security-fast" "$@"; ' if after_deleting else ""
        real.write_text('#!/bin/sh\ncase "$1" in delete*) %s: > "$HOME/deleting"; exec sleep 30;; esac\n'
                        'exec "$HOME/bin/security-fast" "$@"\n' % delete)
        real.chmod(0o755)
        try:
            yield
        finally:
            fast.replace(real)
            (self.home / "deleting").unlink()

    def start_remove_and_stop_it(self, account_id, signal_number):
        import os, subprocess, sys, time
        process = subprocess.Popen(
            [sys.executable, str(harness.MANAGER), "remove", account_id], env=self.environment, cwd=str(self.home),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
            start_new_session=True)
        process.stdin.write("y\n")
        process.stdin.flush()
        deadline = time.monotonic() + 30
        while not (self.home / "deleting").exists():
            self.assertIsNone(process.poll())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        os.killpg(process.pid, signal_number)
        process.communicate(timeout=30)

    def test_interrupted_remove_can_be_run_again(self):
        import signal
        original, keychain = self.index(), self.keychain()
        for signal_number in (signal.SIGKILL, signal.SIGINT):
            for after_deleting in (False, True):
                with self.subTest(signal=signal_number, after_deleting=after_deleting):
                    (self.accounts / "index.json").write_text(json.dumps(original))
                    self.write_keychain(keychain)
                    with self.security_that_stops_at_delete(after_deleting):
                        self.start_remove_and_stop_it("setup-token-max", signal_number)
                    self.assertIsNotNone(self.entry("setup-token-max"))
                    self.run_with_input("y\n", "remove", "setup-token-max")
                    self.assertEqual([], self.holders("setup-token-max"))
                    self.assertNotIn(harness.SERVICE + "|setup-token-max", self.keychain())

    def test_remove_finishes_when_files_or_token_are_already_gone(self):
        (self.accounts / "credential_work.json").unlink()
        (self.accounts / "profile_work.json").unlink()
        self.write_keychain({k: v for k, v in self.keychain().items() if k != harness.SERVICE + "|setup-token-max"})
        for account_id in ("work", "setup-token-max"):
            self.run_with_input("y\n", "remove", account_id)
            self.assertEqual([], self.holders(account_id))

    def keep_team_only_in_profile(self):
        path = self.accounts / "profile_home.json"
        profile = json.loads(path.read_text())
        profile.update(organizationUuid="org-team", organizationName="Team")
        path.write_text(json.dumps(profile))
        return self.saved_token("home")

    def test_personal_login_does_not_take_an_old_entry_whose_profile_is_a_team(self):
        saved_token = self.keep_team_only_in_profile()
        self.login_as("home@example.test", "personal", **PERSONAL_ORG)
        for register in (lambda: self.manager("auto-add"),
                         lambda: self.add([("어떻게 등록할까요", "1"), ("번호를 입력", "1")])):
            register()
            self.assertIsNone(self.holders("home")[0].get("organizationUuid"))
            self.assertEqual(saved_token, self.saved_token("home"))
            self.assertEqual("personal-access", self.saved_token("home_2"))

    def test_team_login_fills_an_old_entry_whose_profile_is_that_team(self):
        self.keep_team_only_in_profile()
        self.login_as("home@example.test", "team", organizationUuid="org-team", organizationName="Team")
        self.add([("어떻게 등록할까요", "1"), ("번호를 입력", "1")])
        self.assertEqual("org-team", self.holders("home")[0].get("organizationUuid"))
        self.assertEqual("team-access", self.saved_token("home"))

    def test_new_token_for_an_old_entry_lifts_its_refresh_block(self):
        entries = self.index()["accounts"]
        entries[0]["refreshSoftBlock"] = {"reason": "old", "at": "2099-01-01T00:00:00"}
        self.write_index(entries)
        self.login_as("home@example.test", "home", **PERSONAL_ORG)
        self.manager("auto-add")
        self.assertNotIn("refreshSoftBlock", self.holders("home")[0])

    def test_import_and_pull_say_when_the_offered_token_was_not_used(self):
        profile = dict(emailAddress="work@example.test", displayName="work", **PERSONAL_ORG)
        credential = harness._login_credential("stale")
        bundle = self.home / "bundle.json"
        bundle.write_text(json.dumps({"type": "claude_account_sync", "accounts": [{
            "id": "work", "email": "work@example.test", "organizationUuid": "org-personal",
            "organizationName": "home's Organization", "profile": profile, "credential": credential}]}))
        original = self.index()
        for command in (("import", json.dumps({"profile": profile, "credential": credential})), ("pull", str(bundle))):
            with self.subTest(command[0]):
                (self.accounts / "index.json").write_text(json.dumps(original))
                self.assertIn("가져온 토큰은 쓰지 않았습니다", self.manager(*command).stdout)


class BusyLockTest(unittest.TestCase):
    def test_waits_again_after_a_save_that_got_the_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            index_file = Path(temporary) / "index.json"
            with mock.patch.object(storage, "ACCOUNTS_DIR", Path(temporary)), \
                 mock.patch.object(storage, "INDEX_FILE", index_file), \
                 mock.patch.object(storage, "INDEX_LOCK_TIMEOUT", 0.2), \
                 mock.patch.object(storage, "_has_given_up", True), \
                 open(str(index_file.with_name("index.lock")), "a") as lock:
                with storage.update_index():
                    pass
                fcntl.flock(lock, fcntl.LOCK_EX)
                with mock.patch.object(storage.time, "sleep") as sleep, \
                     self.assertRaises(storage.IndexBusyError):
                    with storage.update_index():
                        pass
        sleep.assert_called()

    def test_second_save_after_giving_up_does_not_wait(self):
        with tempfile.TemporaryDirectory() as temporary:
            index_file = Path(temporary) / "index.json"
            with mock.patch.object(storage, "ACCOUNTS_DIR", Path(temporary)), \
                 mock.patch.object(storage, "INDEX_FILE", index_file), \
                 mock.patch.object(storage, "INDEX_LOCK_TIMEOUT", 0.2), \
                 mock.patch.object(storage, "_has_given_up", False, create=True), \
                 open(str(index_file.with_name("index.lock")), "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaises(storage.IndexBusyError):
                    with storage.update_index():
                        pass
                with mock.patch.object(storage.time, "sleep") as sleep, \
                     self.assertRaises(storage.IndexBusyError):
                    with storage.update_index():
                        pass
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
