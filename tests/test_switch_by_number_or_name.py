"""account switch 에 번호나 이름을 주었을 때 고르는 계정."""
import json
import unittest

import test_setup_token as harness


class SwitchByNumberOrNameTest(harness.SetupTokenTestCase):
    """목록 순서: [1] home, [2] work, [3] setup-token max, [4] Codex."""

    def setUp(self):
        super().setUp()
        self.codex = self.home / ".codex"
        (self.codex / "accounts").mkdir(parents=True)
        self.codex_auth = {"tokens": {"account_id": "upstream-codex", "access_token": "codex-access"}}
        (self.codex / "accounts" / "auth_side.json").write_text(json.dumps(self.codex_auth))
        (self.codex / "accounts" / "index.json").write_text(json.dumps(
            {"accounts": [{"id": "side", "name": "코덱스 계정", "account_id": "upstream-codex"}]}))

    def rename(self, account_id, name):
        entries = self.index()["accounts"]
        next(acc for acc in entries if acc["id"] == account_id)["name"] = name
        self.write_index(entries)

    def active_setup_token(self):
        return json.loads(self.active_file.read_text())["accountId"] if self.active_file.exists() else None

    def assert_switches(self, wanted, expected_id):
        completed = self.manager("switch", *wanted)
        self.assertEqual(0, completed.returncode, completed.stdout)
        self.assertEqual(expected_id, self.active_setup_token(), completed.stdout)

    def assert_refused(self, wanted):
        before = self.index()
        completed = self.manager("switch", wanted)
        self.assertEqual(1, completed.returncode, completed.stdout)
        self.assertIsNone(self.active_setup_token())
        self.assertFalse((self.codex / "auth.json").exists())
        self.assertEqual(before, self.index())
        self.assert_login_untouched()
        return completed.stdout

    def test_number_and_name_pick_a_setup_token_account(self):
        self.rename("setup-token-max", "업무 맥스")
        for wanted in (["3"], ["업무 맥스"], ["업무", "맥스"], ["setup-token-max"]):
            with self.subTest(wanted):
                if self.active_file.exists():
                    self.active_file.unlink()
                self.assert_switches(wanted, "setup-token-max")

    def test_number_picks_the_login_account_shown_there(self):
        self.assertEqual(0, self.manager("switch", "2").returncode)
        self.assertEqual("work", self.index()["activeAccountId"])

    def test_numbers_continue_into_codex_accounts_as_the_list_shows(self):
        self.assertIn("[4]", self.manager("list").stdout)
        for wanted in ("4", "코덱스 계정", "side"):
            with self.subTest(wanted):
                completed = self.manager("switch", wanted)
                self.assertEqual(0, completed.returncode, completed.stdout)
                self.assertEqual(self.codex_auth, json.loads((self.codex / "auth.json").read_text()))
                (self.codex / "auth.json").unlink()

    def test_shared_name_lists_the_candidates_without_switching(self):
        self.rename("work", "겹침")
        self.rename("setup-token-max", "겹침")
        output = self.assert_refused("겹침")
        self.assertIn("[2] 겹침 (work)", output)
        self.assertIn("[3] 겹침 (setup-token-max)", output)
        self.assertNotIn("[1]", output)

    def test_missing_number_or_name_fails_without_switching(self):
        for wanted in ("0", "5", "없는 이름"):
            with self.subTest(wanted):
                self.assertIn("계정을 찾을 수 없습니다", self.assert_refused(wanted))


if __name__ == "__main__":
    unittest.main()
