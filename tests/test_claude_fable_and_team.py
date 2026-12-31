import io
import json
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import ANY, patch

from claude_account_manager import api, storage
from claude_account_manager.account import sync_organization_names
from claude_account_manager.commands import list_cmd
from claude_account_manager.token import TokenStatus
from claude_account_manager.ui import claude_usage_rows, display_width

USAGE_WITH_FABLE = {
    "five_hour": {"utilization": 0.0, "resets_at": None},
    "seven_day": {"utilization": 100.0, "resets_at": "2026-12-16T02:00:00.183998+00:00"},
    "limits": [
        {"kind": "session", "group": "session", "percent": 0, "resets_at": None, "scope": None},
        {
            "kind": "weekly_all",
            "group": "weekly",
            "percent": 100,
            "resets_at": "2026-12-16T02:00:00.183998+00:00",
            "scope": None,
        },
        {
            "kind": "weekly_scoped",
            "group": "weekly",
            "percent": 87,
            "resets_at": "2026-12-16T02:00:00.184190+00:00",
            "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None},
        },
    ],
}


class FableLimitTest(unittest.TestCase):
    def test_model_scoped_weekly_limit_is_parsed(self):
        usage = api._parse_retry_response(USAGE_WITH_FABLE, "Team")

        self.assertEqual(
            [
                {
                    "label": "Fable",
                    "percent": 87,
                    "resetsAt": datetime(2026, 12, 16, 2, 0, 0, 184190, tzinfo=timezone.utc),
                }
            ],
            usage["scopedLimits"],
        )

    def test_scoped_limits_survive_usage_cache(self):
        usage = api._parse_retry_response(USAGE_WITH_FABLE, "Team")

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(api, "ACCOUNT_USAGE_CACHE", Path(tmp) / ".usage-cache.json"):
            api._set_cached_usage("k" * 64, usage)
            cached = api._get_cached_usage("k" * 64)

        self.assertEqual(usage["scopedLimits"], cached["scopedLimits"])

    def test_usage_rows_align_model_label_with_korean_labels(self):
        rows = claude_usage_rows(api._parse_retry_response(USAGE_WITH_FABLE, "Team"))

        self.assertEqual(["현재", "주간", "Fable"], [label.strip() for label, _, _ in rows])
        self.assertEqual({5}, {display_width(label) for label, _, _ in rows})


class TeamRenameTest(unittest.TestCase):
    def _index(self):
        return {
            "accounts": [
                {
                    "id": "team_member",
                    "organizationName": "SOOP",
                    "organizationUuid": "org-1",
                    "profileFile": "profile_team_member.json",
                }
            ]
        }

    def test_renamed_team_updates_index_and_profile(self):
        index = self._index()

        with tempfile.TemporaryDirectory() as tmp, patch.object(storage, "ACCOUNTS_DIR", Path(tmp)):
            profile = Path(tmp) / "profile_team_member.json"
            profile.write_text(json.dumps({"emailAddress": "a@example.com", "organizationName": "SOOP"}))
            changed = sync_organization_names(
                index, {"team_member": {"uuid": "org-1", "name": "SOOP_APEX_1"}}
            )
            saved_profile = json.loads(profile.read_text())

        self.assertTrue(changed)
        self.assertEqual("SOOP_APEX_1", index["accounts"][0]["organizationName"])
        self.assertEqual(
            {"emailAddress": "a@example.com", "organizationName": "SOOP_APEX_1"}, saved_profile
        )

    def test_name_from_a_different_organization_is_ignored(self):
        index = self._index()

        with tempfile.TemporaryDirectory() as tmp, patch.object(storage, "ACCOUNTS_DIR", Path(tmp)):
            changed = sync_organization_names(index, {"team_member": {"uuid": "org-2", "name": "OTHER"}})

        self.assertFalse(changed)
        self.assertEqual("SOOP", index["accounts"][0]["organizationName"])


class ClaudeListDisplayTest(unittest.TestCase):
    def test_list_shows_fable_limit_and_saves_renamed_team(self):
        index = {
            "accounts": [
                {
                    "id": "team_member",
                    "name": "work",
                    "email": "work@example.com",
                    "plan": "Team",
                    "organizationName": "SOOP",
                    "organizationUuid": "org-1",
                    "credentialFile": "credential_team_member.json",
                    "profileFile": "profile_team_member.json",
                }
            ],
            "activeAccountId": "team_member",
        }
        current = {"emailAddress": "work@example.com", "organizationUuid": "org-1"}
        usage = api._parse_retry_response(USAGE_WITH_FABLE, "Team")
        stdout = io.StringIO()

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            stack.enter_context(patch.object(storage, "ACCOUNTS_DIR", Path(tmp)))
            stack.enter_context(patch.object(list_cmd, "c", side_effect=lambda color, text: text))
            stack.enter_context(patch.object(list_cmd, "load_index", return_value=index))
            stack.enter_context(patch.object(list_cmd, "get_current_account", return_value=current))
            stack.enter_context(
                patch.object(list_cmd, "_fetch_usage_from_api", return_value=(usage, TokenStatus.VALID))
            )
            stack.enter_context(
                patch.object(list_cmd, "get_keychain_credential", return_value={"claudeAiOauth": {}})
            )
            stack.enter_context(
                patch.object(
                    list_cmd, "fetch_organization", return_value={"uuid": "org-1", "name": "SOOP_APEX_1"}
                )
            )
            save_changes = stack.enter_context(patch.object(list_cmd, "save_account_changes"))
            stack.enter_context(
                patch("claude_account_manager.codex_provider.is_codex_available", return_value=False)
            )
            stack.enter_context(
                patch("claude_account_manager.grok_provider.is_grok_available", return_value=False)
            )
            stack.enter_context(
                patch("claude_account_manager.agy_provider.is_agy_available", return_value=False)
            )
            stack.enter_context(redirect_stdout(stdout))
            list_cmd.cmd_list()

        output = stdout.getvalue()
        self.assertIn("work @SOOP_APEX_1 [Team]", output)
        self.assertRegex(output, r"Fable \S+ 87%")
        save_changes.assert_called_with(ANY, index)


if __name__ == "__main__":
    unittest.main()
