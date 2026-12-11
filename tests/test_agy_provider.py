"""AGY (Antigravity / Gemini) provider 단위 테스트 및 list_cmd 렌더링 검증."""
import io
import json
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


class AgyListRenderTest(unittest.TestCase):
    def _render_list(self, agy_status):
        stdout = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(list_cmd, "load_index", return_value={"accounts": []}))
            stack.enter_context(mock.patch.object(list_cmd, "get_current_account", return_value={}))
            stack.enter_context(mock.patch("claude_account_manager.codex_provider.is_codex_available", return_value=False))
            stack.enter_context(mock.patch("claude_account_manager.grok_provider.is_grok_available", return_value=False))
            stack.enter_context(mock.patch("claude_account_manager.agy_provider.is_agy_available", return_value=True))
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
