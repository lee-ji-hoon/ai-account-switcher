"""
Command router and main entry point
"""
import contextlib
import io
import json
import sys

from ..storage import IndexBusyError
from .list_cmd import cmd_list
from .add_cmd import cmd_add, cmd_auto_add
from .auto_cmd import cmd_auto
from .switch_cmd import cmd_switch
from .remove_cmd import cmd_remove
from .token_cmd import cmd_check, cmd_refresh_all, cmd_refresh_expiring
from .misc_cmd import cmd_current, cmd_rename, cmd_set_plan, cmd_setup_hook, cmd_update, cmd_version, cmd_help
from .import_cmd import cmd_import
from .export_cmd import cmd_export_for_import
from .push_cmd import cmd_push
from .pull_cmd import cmd_pull
from .launch_cmd import cmd_launch
from .logs_cmd import cmd_logs
from .setup_token_cmd import cmd_claude_env


def _utf8(text):
    """UTF-8로 쓸 수 없는 문자를 뺀다. 인자의 깨진 바이트가 목록 저장을 막는다."""
    return text.encode("utf-8", "ignore").decode("utf-8")


def main():
    """Main entry point for CLI"""
    try:
        _dispatch(sys.argv[1:])
    except IndexBusyError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1)


def _dispatch(args):

    # 버전 옵션 처리
    if args and args[0] in ("--version", "-v", "-V", "version"):
        cmd_version()
        return

    if not args or args[0] in ("list", "ls"):
        cmd_list()
    elif args[0] == "add":
        name = _utf8(" ".join(args[1:])) if len(args) > 1 else None
        cmd_add(name)
    elif args[0] == "auto":
        raise SystemExit(0 if cmd_auto(args[1:]) else 1)
    elif args[0] == "auto-run":
        from ..auto_switch import run_detached
        run_detached()
    elif args[0] == "claude-env":
        raise SystemExit(0 if cmd_claude_env() else 1)
    elif args[0] == "import":
        json_data = " ".join(args[1:]) if len(args) > 1 else None
        cmd_import(json_data)
    elif args[0] == "export":
        cmd_export_for_import()
    elif args[0] == "push":
        cmd_push()
    elif args[0] == "pull":
        source = " ".join(args[1:]) if len(args) > 1 else None
        cmd_pull(source)
    elif args[0] == "launch":
        extra = args[1:] if len(args) > 1 else None
        cmd_launch(extra)
    elif args[0] == "switch":
        wanted = _utf8(" ".join(args[1:])) if len(args) > 1 else None
        if not cmd_switch(wanted) and wanted is not None:
            raise SystemExit(1)
    elif args[0] == "switch-provider":
        if len(args) != 4 or args[3] != "--json":
            from ..provider_switch import SwitchResult
            result = SwitchResult(
                ok=False,
                provider=args[1].lower() if len(args) > 1 else "",
                requestedAccountID=args[2] if len(args) > 2 else "",
                activeAccountID=None,
                restartRequired=False,
                message="사용법: switch-provider <provider> <account-id> --json",
            )
        else:
            from ..provider_switch import switch_provider
            # Keychain adapters can emit legacy diagnostics.  The public JSON
            # seam must remain exactly one machine-readable object.
            with contextlib.redirect_stdout(io.StringIO()):
                result = switch_provider(args[1], args[2])
        print(json.dumps(result.to_dict(), ensure_ascii=False))
        raise SystemExit(0 if result.ok else 1)
    elif args[0] in ("remove", "rm", "delete"):
        account_id = args[1] if len(args) > 1 else None
        cmd_remove(account_id)
    elif args[0] == "rename":
        new_name = _utf8(" ".join(args[2:]))
        if not new_name.strip():
            print("사용법: /account rename [계정ID] [새이름]")
            print("예: /account rename joel 조엘")
            return
        cmd_rename(args[1], new_name)
    elif args[0] == "set-plan":
        if len(args) < 3:
            print("사용법: /account set-plan [계정ID] [Plan]")
            print("Plan: Free, Pro, Team, Max5, Max20")
            print("예: /account set-plan joel Pro")
            return
        cmd_set_plan(args[1], args[2])
    elif args[0] == "auto-add":
        cmd_auto_add()
        cmd_refresh_all()  # 모든 계정 토큰 갱신
        sys.exit(0)  # Hook은 항상 0으로 종료
    elif args[0] == "refresh-all":
        count = cmd_refresh_all()
        print(f"갱신된 계정: {count}개")
        sys.exit(0)
    elif args[0] == "refresh-expiring":
        hours = int(args[1]) if len(args) > 1 else 1
        count = cmd_refresh_expiring(hours)
        if count > 0:
            print(f"만료 임박 토큰 갱신: {count}개")
        sys.exit(0)
    elif args[0] == "setup-hook":
        cmd_setup_hook()
    elif args[0] == "logs":
        subcommand = args[1] if len(args) > 1 else None
        cmd_logs(subcommand)
    elif args[0] == "check":
        cmd_check()
    elif args[0] == "update":
        cmd_update()
    elif args[0] == "current":
        cmd_current()
    elif args[0] in ("help", "-h", "--help"):
        cmd_help()
    else:
        print(f"알 수 없는 명령: {args[0]}")
        print("/account help 로 사용법을 확인하세요.")


__all__ = [
    "main",
    "cmd_list",
    "cmd_add",
    "cmd_auto_add",
    "cmd_auto",
    "cmd_switch",
    "cmd_remove",
    "cmd_import",
    "cmd_export_for_import",
    "cmd_push",
    "cmd_pull",
    "cmd_launch",
    "cmd_logs",
    "cmd_check",
    "cmd_refresh_all",
    "cmd_refresh_expiring",
    "cmd_current",
    "cmd_rename",
    "cmd_set_plan",
    "cmd_setup_hook",
    "cmd_update",
    "cmd_version",
    "cmd_help",
]
