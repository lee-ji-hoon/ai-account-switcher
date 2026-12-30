import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Literal, Mapping, Optional, Sequence


SOURCE_BEGIN = "# >>> claude-account-manager source >>>"
SOURCE_BLOCK = "\n".join((
    SOURCE_BEGIN,
    'if [ -r "${XDG_CONFIG_HOME:-$HOME/.config}/claude-account-manager/shell.sh" ]; then',
    '    . "${XDG_CONFIG_HOME:-$HOME/.config}/claude-account-manager/shell.sh"',
    "fi",
    "# <<< claude-account-manager source <<<",
)) + "\n"
SOURCE_END = "# <<< claude-account-manager source <<<"


# Claude Code는 밑줄 하나로 시작하는 함수를 자기 Bash에 넘기지 않으므로 claude가 부르는 함수는 그런 이름을 쓰지 않는다.
_FRAGMENT = "\n".join((
    "account_mgr_path() {",
    '    local root version candidate best_version="" manager=""',
    "    for root in \\",
    '        "$HOME/.claude/plugins/cache/local/account" \\',
    '        "$HOME/.claude/plugins/cache/lee-ji-hoon/account"; do',
    '        [ -d "$root" ] || continue',
    "        version=$(ls -1 \"$root\" 2>/dev/null | grep -E '^[0-9]+\\.[0-9]+\\.[0-9]+$' | sort -V | tail -1)",
    '        candidate="$root/$version/account_manager.py"',
    '        [ -n "$version" ] && [ -f "$candidate" ] || continue',
    '        if [ -z "$best_version" ] || [ "$(printf \'%s\\n%s\\n\' "$best_version" "$version" | sort -V | tail -1)" = "$version" ]; then',
    '            best_version="$version"',
    '            manager="$candidate"',
    "        fi",
    "    done",
    '    if [ -z "$manager" ]; then',
    '        echo "account: installed plugin not found" >&2',
    "        return 1",
    "    fi",
    '    printf \'%s\\n\' "$manager"',
    "}",
    "_account_mgr_run() {",
    "    local manager",
    "    manager=$(account_mgr_path) || return 1",
    '    ( unset CLAUDE_CONFIG_DIR; python3 "$manager" "$@" )',
    "}",
    # 읽을 수 없는 폴더와 끊어진 링크는 «활성 계정 없음»이 아니다.
    "account_mgr_is_idle() {",
    '    local folder="$HOME/.claude/accounts"',
    '    [ ! -e "$folder/active-setup-token.json" ] && [ ! -L "$folder/active-setup-token.json" ] &&',
    '        { [ -x "$folder" ] || { [ ! -e "$folder" ] && [ ! -L "$folder" ]; }; }',
    "}",
    # claude 함수가 있으면 zsh의 백그라운드 실행에서 $!가 claude를 가리키지 않아, 쓰는 사람에게만 만든다.
    "if account_mgr_is_idle && ! grep -q '\"setup-token\"' \"$HOME/.claude/accounts/index.json\" 2>/dev/null; then",
    "    :",
    "elif typeset -f claude >/dev/null && ! typeset -f claude | grep -q claude-env; then",
    "    account_mgr_is_idle ||",
    '        echo "account: 이미 있는 claude 함수를 그대로 두어 활성 setup-token 계정이 적용되지 않습니다. account launch 로 실행하세요" >&2',
    "else",
    # 사용자의 alias claude가 먼저 있으면 claude() 정의는 구문 오류가 된다.
    "function claude {",
    '    if [ -z "${SWITCHBOARD_SETUP_TOKEN_MARK-}" ] &&',
    '        { [ -n "${CLAUDE_CONFIG_DIR-}" ] || account_mgr_is_idle; }; then',
    '        command claude "$@"',
    "        return",
    "    fi",
    "    (",
    "        set +xv",
    "        trap - DEBUG",
    "        switchboard_manager=$(account_mgr_path) &&",
    '            switchboard_changes=$(python3 "$switchboard_manager" claude-env 3>&1 >&2) && [ -n "$switchboard_changes" ] || {',
    '            echo "claude: setup-token 계정을 적용하지 못해 실행하지 않았습니다. /login 계정으로 실행하려면 command claude 를 쓰세요" >&2',
    "            exit 1",
    "        }",
    '        eval "$switchboard_changes"',
    "        unset switchboard_manager switchboard_changes",
    '        command claude "$@"',
    "    )",
    "}",
    "fi",
    "alias account='_account_mgr_run'",
    "alias account-switch='_account_mgr_run switch'",
    "alias account-list='_account_mgr_run list'",
)) + "\n"

_READS_FRAGMENT = re.compile(rb"^[^#\n]*claude-account-manager/shell\.sh", re.MULTILINE)
_LEGACY_BLOCK = re.compile(
    rb"^# >>> account-manager >>>(?:\r?\n|$).*?^# <<< account-manager <<<(?:\r?\n|$)",
    re.MULTILINE | re.DOTALL,
)
_LEGACY_ALIAS = re.compile(
    rb"^[ \t]*alias[ \t]+(?:account|account-switch|account-list)=(?:"
    rb"'_account_mgr_run(?: (?:switch|list))?'|"
    rb'"_account_mgr_run(?: (?:switch|list))?"|'
    rb"'python3 [^'\r\n]*/\.claude/plugins/cache/(?:local|lee-ji-hoon)/account/"
    rb"[0-9]+\.[0-9]+\.[0-9]+/account_manager\.py[^'\r\n]*'|"
    rb'"python3 [^"\r\n]*/\.claude/plugins/cache/(?:local|lee-ji-hoon)/account/'
    rb'[0-9]+\.[0-9]+\.[0-9]+/account_manager\.py[^"\r\n]*"'
    rb")[ \t]*(?:\r?\n|$)",
    re.MULTILINE,
)


def fragment_path(environ: Optional[Mapping[str, str]] = None) -> Path:
    env = os.environ if environ is None else environ
    config_home = env.get("XDG_CONFIG_HOME")
    if config_home:
        base = Path(config_home)
    else:
        base = Path(env["HOME"]) / ".config"
    return base / "claude-account-manager" / "shell.sh"


def render_fragment() -> str:
    return _FRAGMENT


def _read_or_empty(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def claude_function_problem(environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """새 터미널의 claude가 활성 setup-token 계정을 따르지 못하면 할 일과 이유. 따르면 None. 파일은 읽기만 한다."""
    env = os.environ if environ is None else environ
    if b"claude-env" not in _read_or_empty(fragment_path(env)):
        reason = "셸 함수 파일에 claude 함수가 없습니다"
    elif not any(_READS_FRAGMENT.search(_read_or_empty(path)) for path in _startup_files(env)):
        reason = "셸 설정 파일에서 셸 함수를 읽는 줄을 찾지 못했습니다"
    else:
        return None
    return "claude 에는 적용되지 않으니 account launch 로 실행하세요 (%s)" % reason


def _startup_files(env: Mapping[str, str]) -> Sequence[Path]:
    """macOS 터미널이 여는 로그인 셸이 읽는 파일."""
    home = Path(env["HOME"])
    if os.path.basename(env.get("SHELL", "")) != "bash":
        folder = Path(env.get("ZDOTDIR") or home)
        return [folder / name for name in (".zshenv", ".zprofile", ".zshrc", ".zlogin")]
    # 로그인 bash는 셋 중 처음 있는 파일만 읽고, .bashrc는 그 파일이 부를 때만 읽는다.
    names = [name for name in (".bash_profile", ".bash_login", ".profile") if (home / name).is_file()][:1]
    if names and b".bashrc" in _read_or_empty(home / names[0]):
        names.append(".bashrc")
    return [home / name for name in names]


def _atomic_replace(path: Path, content: bytes, mode: int) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=".%s." % path.name, dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as temp_file:
            fd = -1
            temp_file.write(content)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_name, str(path))
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def ensure_fragment(path: Optional[Path] = None) -> bool:
    destination = fragment_path() if path is None else Path(path)
    desired = render_fragment().encode("utf-8")
    try:
        metadata = destination.lstat()
    except FileNotFoundError:
        metadata = None

    if (
        metadata is not None
        and stat.S_ISREG(metadata.st_mode)
        and metadata.st_uid == os.getuid()
        and stat.S_IMODE(metadata.st_mode) == 0o600
    ):
        try:
            current = destination.read_bytes()
        except FileNotFoundError:
            current = None
        if current == desired:
            return False

    destination.parent.mkdir(parents=True, exist_ok=True)
    _atomic_replace(destination, desired, 0o600)
    return True


def is_git_tracked(path: Path) -> bool:
    actual_path = Path(path).resolve()
    ambiguous_git_variables = {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_CONFIG",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_DIR",
        "GIT_GLOB_PATHSPECS",
        "GIT_GRAFT_FILE",
        "GIT_ICASE_PATHSPECS",
        "GIT_IMPLICIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_LITERAL_PATHSPECS",
        "GIT_NAMESPACE",
        "GIT_NOGLOB_PATHSPECS",
        "GIT_NO_REPLACE_OBJECTS",
        "GIT_OBJECT_DIRECTORY",
        "GIT_PREFIX",
        "GIT_QUARANTINE_PATH",
        "GIT_REPLACE_REF_BASE",
        "GIT_SHALLOW_FILE",
        "GIT_WORK_TREE",
    }
    if any(
        variable in ambiguous_git_variables or variable.startswith("GIT_CONFIG_")
        for variable in os.environ
    ):
        return True

    repository_context_present = False
    for directory in (actual_path.parent,) + tuple(actual_path.parent.parents):
        try:
            (directory / ".git").lstat()
        except FileNotFoundError:
            continue
        except OSError:
            repository_context_present = True
            break
        repository_context_present = True
        break

    git_env = {
        variable: os.environ[variable]
        for variable in ("HOME", "PATH", "TMPDIR")
        if variable in os.environ
    }
    git_env.update({
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "LC_ALL": "C",
    })

    try:
        worktree = subprocess.run(
            ["git", "-C", str(actual_path.parent), "rev-parse", "--show-toplevel"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=git_env,
        )
    except OSError:
        return True
    if worktree.returncode != 0:
        error = (worktree.stderr or "").strip()
        outside_worktree = (
            worktree.returncode == 128
            and error == "fatal: not a git repository (or any of the parent directories): .git"
            and not repository_context_present
        )
        return not outside_worktree

    root_text = worktree.stdout.strip()
    if not root_text:
        return True
    root = Path(root_text).resolve()
    try:
        relative_path = actual_path.relative_to(root)
    except ValueError:
        return True

    try:
        tracked = subprocess.run(
            [
                "git",
                "--literal-pathspecs",
                "-C",
                str(root),
                "ls-files",
                "--error-unmatch",
                "--",
                str(relative_path),
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=git_env,
        )
    except OSError:
        return True
    if tracked.returncode == 0:
        return True
    return tracked.returncode != 1


def install_source_block(rc_path: Path) -> Literal["installed", "already", "unsafe"]:
    path = Path(rc_path)
    try:
        original = path.read_bytes()
    except OSError:
        original = None

    source_block = SOURCE_BLOCK.encode("utf-8")
    if original is not None and source_block in original:
        return "already"
    if path.is_symlink():
        return "unsafe"
    if original is None or not path.is_file():
        return "unsafe"
    if is_git_tracked(path.resolve()):
        return "unsafe"

    cleaned = _LEGACY_BLOCK.sub(b"", original)
    cleaned = _LEGACY_ALIAS.sub(b"", cleaned)
    if cleaned and not cleaned.endswith(b"\n"):
        cleaned += b"\n"
    replacement = cleaned + source_block
    mode = stat.S_IMODE(path.stat().st_mode)
    _atomic_replace(path, replacement, mode)
    return "installed"


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["ensure-fragment"]:
        ensure_fragment()
        return 0
    if len(args) == 2 and args[0] == "install-rc":
        result = install_source_block(Path(args[1]))
        return 3 if result == "unsafe" else 0

    print(
        "usage: shell_integration.py ensure-fragment\n"
        "       shell_integration.py install-rc <path>",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
