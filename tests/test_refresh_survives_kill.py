import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from claude_account_manager import api
from claude_account_manager.commands import switch_cmd, token_cmd
from claude_account_manager.token import TokenStatus

REPO_ROOT = Path(__file__).resolve().parent.parent

# 토큰 서버 대역: 요청을 받은 순간 refresh token을 소비하고, 응답은 늦게 준다.
FAKE_TOKEN_SERVER = '''
import json, os, time, urllib.request

class _Response:
    status = 200
    def read(self):
        return json.dumps({"access_token": "rotated-access", "refresh_token": "rotated-refresh",
                           "expires_in": 28800}).encode()
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False

def _urlopen(request, timeout=None):
    open(os.path.join(os.environ["HOME"], "consumed"), "w").close()
    time.sleep(1.5)
    return _Response()

urllib.request.urlopen = _urlopen
'''


def _credential(access="old-access", refresh="old-refresh"):
    return {
        "claudeAiOauth": {
            "accessToken": access,
            "refreshToken": refresh,
            "expiresAt": int((time.time() + 5 * 3600) * 1000),
            "subscriptionType": "team",
        }
    }


def _wait_until(condition, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def _kill_tree(root_pid):
    children = {}
    listing = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout
    for line in listing.splitlines():
        pid, ppid = map(int, line.split())
        children.setdefault(ppid, []).append(pid)
    pending, victims = [root_pid], []
    while pending:
        pid = pending.pop()
        victims.append(pid)
        pending.extend(children.get(pid, []))
    for pid in victims:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


class RefreshSurvivesKillTest(unittest.TestCase):
    def _run_refresh_all(self, home, kill):
        accounts = home / ".claude" / "accounts"
        accounts.mkdir(parents=True)
        credential_path = accounts / "credential_previous.json"
        credential_path.write_text(json.dumps(_credential()))
        (accounts / "index.json").write_text(json.dumps({
            "version": 1,
            "activeAccountId": "previous",
            "accounts": [{
                "id": "previous", "name": "previous", "email": "previous@example.com",
                "plan": "Team", "credentialFile": credential_path.name,
            }],
        }))
        (home / "sitecustomize.py").write_text(FAKE_TOKEN_SERVER)
        hook = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / "account_manager.py"), "refresh-all"],
            env={"HOME": str(home), "USER": "nobody", "PATH": os.environ["PATH"],
                 "PYTHONPATH": str(home)},
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        try:
            self.assertTrue(_wait_until((home / "consumed").exists, 10), "갱신 요청이 나가지 않음")
        finally:
            if kill:
                _kill_tree(hook.pid)
            output = hook.communicate()[0]

        def saved_refresh_token():
            return json.loads(credential_path.read_text())["claudeAiOauth"]["refreshToken"]

        _wait_until(lambda: saved_refresh_token() == "rotated-refresh", 6)
        with open(str(credential_path) + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # worker가 로그까지 쓴 뒤에 임시 HOME을 지운다
        return saved_refresh_token(), output

    def test_rotated_token_is_saved_when_session_start_is_killed_mid_refresh(self):
        with tempfile.TemporaryDirectory() as temporary:
            saved, _ = self._run_refresh_all(Path(temporary), kill=True)
        self.assertEqual("rotated-refresh", saved)

    def test_session_start_reports_the_refresh_without_printing_tokens(self):
        with tempfile.TemporaryDirectory() as temporary:
            saved, output = self._run_refresh_all(Path(temporary), kill=False)
        self.assertEqual("rotated-refresh", saved)
        self.assertIn("previous: 토큰 갱신됨", output)
        self.assertNotIn("rotated-", output)


class RejectedTokenRefreshTest(unittest.TestCase):
    def test_token_rotated_by_another_process_is_reused_instead_of_refreshed_again(self):
        with tempfile.TemporaryDirectory() as temporary:
            credential_path = Path(temporary) / "credential_account.json"
            rotated = _credential("rotated-access", "rotated-refresh")
            credential_path.write_text(json.dumps(rotated))
            with mock.patch.object(token_cmd, "_cc_fleet_accounts", return_value=set()), \
                 mock.patch.object(token_cmd, "log"), \
                 mock.patch.object(token_cmd, "refresh_access_token") as refresh:
                result = token_cmd._safe_refresh_credential(
                    credential_path, "account", rejected_access_token="old-access"
                )

        self.assertEqual((rotated, "skip:rotated"), result)
        refresh.assert_not_called()

    def _fetch_after_401(self, refresh_result):
        requested = []

        def urlopen(request, timeout=None):
            requested.append(request.get_header("Authorization"))
            raise api.urllib.error.HTTPError(request.full_url, 401, "Unauthorized", None, None)

        with mock.patch.object(api.urllib.request, "urlopen", side_effect=urlopen), \
             mock.patch.object(api, "refresh_stored_credential", return_value=refresh_result):
            result = api._fetch_usage_from_api(
                _credential(), include_token_status=True, credential_file=Path("credential_account.json")
            )
        return result, requested

    def test_usage_fetch_retries_with_the_token_another_process_saved(self):
        rotated = _credential("rotated-access", "rotated-refresh")
        _, requested = self._fetch_after_401((rotated, "skip:rotated"))
        self.assertEqual(["Bearer old-access", "Bearer rotated-access"], requested)

    def test_usage_fetch_does_not_report_expiry_while_another_process_refreshes(self):
        result, _ = self._fetch_after_401((None, "skip:locked"))
        self.assertEqual((None, TokenStatus.ERROR), result)


class SwitchRefreshTest(unittest.TestCase):
    def test_switch_waits_for_a_running_refresh_instead_of_using_the_consumed_token(self):
        rotated = _credential("rotated-access", "rotated-refresh")
        latest = _credential("latest-access", "latest-refresh")
        results = []
        with tempfile.TemporaryDirectory() as temporary:
            credential_path = Path(temporary) / "credential_target.json"
            credential_path.write_text(json.dumps(_credential()))
            with mock.patch.object(token_cmd, "_cc_fleet_accounts", return_value=set()), \
                 mock.patch.object(token_cmd, "log"), \
                 mock.patch.object(token_cmd, "log_token_info"), \
                 mock.patch.object(token_cmd, "refresh_access_token", return_value=(latest, None)) as refresh:
                switching = threading.Thread(target=lambda: results.append(
                    token_cmd._safe_refresh_credential(credential_path, "target", skip_fresh_check=True)
                ))
                with open(str(credential_path) + ".lock", "w") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    switching.start()
                    switching.join(0.3)
                    credential_path.write_text(json.dumps(rotated))
                switching.join(5)

        self.assertEqual([(latest, None)], results)
        refresh.assert_called_once_with(rotated)

    def test_switch_installs_the_refreshed_credential_in_the_keychain(self):
        rotated = _credential("rotated-access", "rotated-refresh")
        account = {
            "id": "target", "name": "target", "email": "target@example.com", "plan": "Team",
            "profileFile": "profile_target.json", "credentialFile": "credential_target.json",
        }
        with tempfile.TemporaryDirectory() as temporary:
            accounts = Path(temporary)
            (accounts / "profile_target.json").write_text("{}")
            (accounts / "credential_target.json").write_text(json.dumps(_credential()))
            with mock.patch.multiple(
                switch_cmd,
                ACCOUNTS_DIR=accounts,
                load_index=mock.Mock(return_value={"accounts": [account]}),
                save_account_changes=mock.DEFAULT,
                update_index=mock.MagicMock(),
                load_claude_json=mock.Mock(return_value={}),
                set_oauth_account=mock.DEFAULT,
                get_current_account=mock.Mock(return_value={}),
                get_keychain_credential=mock.Mock(return_value=None),
                read_keychain_item=mock.Mock(return_value=None),
                set_keychain_login=mock.DEFAULT,
                refresh_stored_credential=mock.Mock(return_value=(rotated, None)),
                _fetch_usage_from_api=mock.Mock(return_value=None),
                deactivate_setup_token=mock.Mock(return_value=True),
                log=mock.DEFAULT,
            ) as patched, contextlib.redirect_stdout(io.StringIO()):
                switch_cmd.cmd_switch("target")

        patched["set_keychain_login"].assert_called_once_with(rotated, None)


if __name__ == "__main__":
    unittest.main()
