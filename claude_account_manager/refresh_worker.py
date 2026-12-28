"""
저장된 계정 1개의 토큰을 갱신하는 독립 프로세스 (token.refresh_stored_credential이 띄운다)

refresh token은 1회용이라 서버가 회전시킨 뒤 새 토큰을 저장하기 전에 죽으면 계정이 만료된다.
hook timeout이나 Ctrl+C가 부모를 죽여도 저장까지 끝나도록 부모의 프로세스 트리에서 떨어져 나온다.
"""
import json
import os
import signal
import sys
from pathlib import Path


def main():
    request = json.loads(sys.stdin.read())

    # 새 세션만으로는 자손을 ppid로 찾아 죽이는 kill을 피하지 못한다.
    if os.fork():
        os._exit(0)
    for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, signal.SIG_IGN)

    from .commands.token_cmd import _safe_refresh_credential

    result = _safe_refresh_credential(
        Path(request["credentialPath"]),
        request["accountId"],
        skip_fresh_check=request["skipFreshCheck"],
        rejected_access_token=request["rejectedAccessToken"],
    )
    try:
        with os.fdopen(sys.stdout.fileno(), "w", closefd=False) as pipe:
            json.dump(result, pipe)
    except BrokenPipeError:
        pass  # 부모가 먼저 죽음. 토큰은 이미 저장됐다.
    os._exit(0)


if __name__ == "__main__":
    main()
