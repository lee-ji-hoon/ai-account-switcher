"""AGY (Antigravity / Gemini) provider 단위 테스트 및 list_cmd 렌더링 검증."""
import base64
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

from claude_account_manager import agy_provider
from claude_account_manager.commands import list_cmd


def _usage_payload():
    return {
        "status": "SUCCESS",
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {
                                "id": "gemini-weekly",
                                "window": "weekly",
                                "remaining_fraction": 0.75,
                                "reset_time": "2099-01-08T00:00:00Z",
                            },
                            {
                                "id": "gemini-5h",
                                "window": "5h",
                                "remaining_fraction": 0.9,
                                "reset_time": "2099-01-01T05:00:00Z",
                            },
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {
                                "id": "3p-weekly",
                                "window": "weekly",
                                "remaining_fraction": 1,
                            },
                            {
                                "id": "3p-5h",
                                "window": "5h",
                                "remaining_fraction": 0.5,
                            },
                        ],
                    },
                ],
                "access_token": "must-never-leak",
            },
        },
    }


def _credits_payload(credits=42):
    return {
        "status": "SUCCESS",
        "command": {
            "name": "credits",
            "data": {
                "remaining_credits": credits,
                "upgrade_uri": "https://antigravity.google/g1-upgrade",
                "refresh_token": "must-never-leak",
            },
        },
    }


class AgyProviderParseTest(unittest.TestCase):
    def test_parse_usage_sorts_5h_before_weekly_and_prefixes_multi_groups(self):
        rows = agy_provider.parse_agy_usage(_usage_payload())
        self.assertEqual(
            [r["label"] for r in rows],
            ["Gemini 5h", "Gemini 주간", "Claude/GPT 5h", "Claude/GPT 주간"],
        )
        self.assertAlmostEqual(rows[0]["used_percent"], 10.0)
        self.assertAlmostEqual(rows[1]["used_percent"], 25.0)
        self.assertAlmostEqual(rows[2]["used_percent"], 50.0)
        self.assertAlmostEqual(rows[3]["used_percent"], 0.0)
        self.assertEqual(rows[0]["reset_at"], datetime(2099, 1, 1, 5, 0, tzinfo=timezone.utc))
        self.assertIsNone(rows[2]["reset_at"])

    def test_parse_usage_single_group_omits_group_prefix(self):
        payload = {
            "status": "SUCCESS",
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.4},
                            ],
                        }
                    ]
                }
            },
        }
        rows = agy_provider.parse_agy_usage(payload)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["label"], "5h")
        self.assertAlmostEqual(rows[0]["used_percent"], 60.0)

    def test_parse_usage_handles_malformed_and_clamps_bounds(self):
        self.assertEqual(agy_provider.parse_agy_usage(None), [])
        self.assertEqual(agy_provider.parse_agy_usage({"command": None}), [])
        payload = {
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-5h", "window": "5h", "remaining_fraction": -0.2},
                                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 1.5},
                                {"id": "bad", "window": "5h", "remaining_fraction": True},
                            ],
                        }
                    ]
                }
            }
        }
        rows = agy_provider.parse_agy_usage(payload)
        self.assertEqual([round(r["used_percent"]) for r in rows], [100, 0])

    def test_parse_credits_extracts_number_and_rejects_invalid(self):
        self.assertEqual(agy_provider.parse_agy_credits(_credits_payload(0)), 0)
        self.assertEqual(agy_provider.parse_agy_credits(_credits_payload(120)), 120)
        self.assertIsNone(agy_provider.parse_agy_credits(None))
        self.assertIsNone(agy_provider.parse_agy_credits(_credits_payload(True)))


class AgyProviderCommandTest(unittest.TestCase):
    def test_run_agy_command_parses_success_json(self):
        completed = mock.Mock(returncode=0, stdout=json.dumps(_credits_payload(10)))
        with mock.patch.object(agy_provider, "find_agy_executable", return_value="/usr/local/bin/agy"):
            with mock.patch("subprocess.run", return_value=completed) as run_mock:
                result = agy_provider.run_agy_command("/credits")
        self.assertEqual(result["status"], "SUCCESS")
        run_mock.assert_called_once_with(
            ["/usr/local/bin/agy", "--print", "/credits", "--output-format", "json"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    def test_fetch_agy_status_allowlists_output_and_handles_failure(self):
        with mock.patch.object(
            agy_provider,
            "run_agy_command",
            side_effect=lambda cmd, timeout=15: _usage_payload() if cmd == "/usage" else _credits_payload(7),
        ):
            status = agy_provider.fetch_agy_status()
        self.assertEqual(status["status"], "ok")
        self.assertEqual(status["remaining_credits"], 7)
        self.assertNotIn("must-never-leak", json.dumps(status, default=str))

        with mock.patch.object(agy_provider, "run_agy_command", return_value=None):
            failed = agy_provider.fetch_agy_status()
        self.assertEqual(failed["status"], "unavailable")
        self.assertEqual(failed["windows"], [])
        self.assertIsNone(failed["remaining_credits"])


class AgyAccountStorageTest(unittest.TestCase):
    def _make_raw(self, email, expiry="2099-01-01T00:00:00Z", token="tok"):
        payload = {
            "auth_method": "google_oauth",
            "id_token_email": email,
            "token": {"access_token": token, "expiry": expiry},
        }
        return "go-keyring-base64:" + base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")

    def _patched_storage(self, tmp):
        accounts_dir = Path(tmp) / "accounts"
        index_file = accounts_dir / "index.json"
        stack = ExitStack()
        stack.enter_context(mock.patch.object(agy_provider, "AGY_ACCOUNTS_DIR", accounts_dir))
        stack.enter_context(mock.patch.object(agy_provider, "AGY_INDEX_FILE", index_file))
        return stack, accounts_dir

    def test_add_switch_and_remove_agy_accounts(self):
        with TemporaryDirectory() as tmp:
            stack, _ = self._patched_storage(tmp)
            keychain = {"value": self._make_raw("a@example.com", token="tok-a")}

            def read_kc():
                return keychain["value"]

            def write_kc(val):
                keychain["value"] = val
                return True

            with stack:
                with mock.patch.object(agy_provider, "read_agy_keychain_raw", side_effect=read_kc), \
                     mock.patch.object(agy_provider, "write_agy_keychain_raw", side_effect=write_kc):
                    ok, _ = agy_provider.add_agy_account("계정A")
                    self.assertTrue(ok)

                    keychain["value"] = self._make_raw("b@example.com", token="tok-b")
                    ok, _ = agy_provider.add_agy_account("계정B")
                    self.assertTrue(ok)

                    accounts = agy_provider.load_agy_index()["accounts"]
                    self.assertEqual([a["email"] for a in accounts], ["a@example.com", "b@example.com"])

                    ok, msg = agy_provider.switch_agy_account(accounts[0])
                    self.assertTrue(ok, msg)
                    self.assertEqual(agy_provider.get_current_agy_email(), "a@example.com")

                    ok, _ = agy_provider.remove_agy_account(accounts[1])
                    self.assertTrue(ok)
                    self.assertEqual(len(agy_provider.load_agy_index()["accounts"]), 1)

    def test_switch_rolls_back_on_readback_mismatch(self):
        with TemporaryDirectory() as tmp:
            stack, _ = self._patched_storage(tmp)
            orig_raw = self._make_raw("orig@example.com", token="orig")
            target_raw = self._make_raw("target@example.com", token="target")
            writes = []

            with stack:
                with mock.patch.object(agy_provider, "read_agy_keychain_raw", return_value=target_raw):
                    agy_provider.add_agy_account("타겟")
                target_acc = agy_provider.load_agy_index()["accounts"][0]

                with mock.patch.object(agy_provider, "read_agy_keychain_raw", return_value=orig_raw), \
                     mock.patch.object(agy_provider, "write_agy_keychain_raw", side_effect=lambda v: (writes.append(v), True)[1]):
                    ok, msg = agy_provider.switch_agy_account(target_acc)
                self.assertFalse(ok)
                self.assertIn("readback", msg)
                self.assertEqual(writes, [target_raw, orig_raw])

    def test_sync_rejects_downgrade_and_updates_newer_token(self):
        with TemporaryDirectory() as tmp:
            stack, accounts_dir = self._patched_storage(tmp)
            newer = self._make_raw("a@example.com", expiry="2099-02-01T00:00:00Z", token="new")
            older = self._make_raw("a@example.com", expiry="2099-01-01T00:00:00Z", token="old")
            with stack:
                with mock.patch.object(agy_provider, "read_agy_keychain_raw", return_value=newer):
                    agy_provider.add_agy_account("A")
                acc_id = agy_provider.load_agy_index()["accounts"][0]["id"]
                snap_path = accounts_dir / f"cred_{acc_id}.json"

                with mock.patch.object(agy_provider, "read_agy_keychain_raw", return_value=older):
                    self.assertFalse(agy_provider.sync_active_agy_snapshot())
                self.assertEqual(json.loads(snap_path.read_text())["raw"], newer)


class AgyListRenderTest(unittest.TestCase):
    def _render_list(self, agy_status, agy_accounts=None, current_email=""):
        stdout = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(list_cmd, "load_index", return_value={"accounts": []}))
            stack.enter_context(mock.patch.object(list_cmd, "get_current_account", return_value={}))
            stack.enter_context(mock.patch("claude_account_manager.codex_provider.is_codex_available", return_value=False))
            stack.enter_context(mock.patch("claude_account_manager.grok_provider.is_grok_available", return_value=False))
            stack.enter_context(mock.patch("claude_account_manager.agy_provider.is_agy_available", return_value=True))
            stack.enter_context(mock.patch("claude_account_manager.agy_provider.sync_active_agy_snapshot", return_value=False))
            stack.enter_context(mock.patch("claude_account_manager.agy_provider.load_agy_index", return_value={"accounts": agy_accounts or []}))
            stack.enter_context(mock.patch("claude_account_manager.agy_provider.get_current_agy_email", return_value=current_email))
            stack.enter_context(mock.patch("claude_account_manager.agy_provider.fetch_agy_status", return_value=agy_status))
            stack.enter_context(redirect_stdout(stdout))
            list_cmd.cmd_list()
        return stdout.getvalue()

    def test_list_renders_agy_usage_reset_and_credits(self):
        future = datetime.now(timezone.utc) + timedelta(hours=3, minutes=30)
        output = self._render_list({
            "status": "ok",
            "windows": [
                {"label": "Gemini 5h", "window": "5h", "used_percent": 12.4, "reset_at": future},
                {"label": "Gemini 주간", "window": "주간", "used_percent": 0.0, "reset_at": None},
            ],
            "remaining_credits": 25,
        })
        self.assertIn("AGY", output)
        self.assertIn("Antigravity", output)
        self.assertIn("Gemini 5h", output)
        self.assertIn("12%", output)
        self.assertRegex(output, r"⏱ 3h (29|30)m")
        self.assertIn("크레딧", output)
        self.assertIn("25", output)

    def test_list_renders_agy_failure_message(self):
        output = self._render_list({
            "status": "unavailable",
            "windows": [],
            "remaining_credits": None,
        })
        self.assertIn("AGY", output)
        self.assertIn("확인 실패", output)


if __name__ == "__main__":
    unittest.main()
