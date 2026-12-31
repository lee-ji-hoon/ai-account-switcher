#!/usr/bin/env bash

# Check and refresh expiring tokens on user prompt
# 사용자 메시지 입력 시 만료 임박(1시간 이내) 토큰 자동 갱신, 자동 전환을 켰으면 그 판정도 띄움

ACCOUNTS_DIR="$HOME/.claude/accounts"
LOG_DIR="$ACCOUNTS_DIR/logs"
[ -d "$LOG_DIR" ] || mkdir -p "$LOG_DIR"

# 실행 파일이 이 훅의 일을 모두 한다. 없거나 끝까지 돌지 못했을 때만 아래의 Python 길로 간다.
SWITCHBOARD="${0%/*}/../bin/switchboard"
if [ -x "$SWITCHBOARD" ]; then
    { "$SWITCHBOARD" prompt-hook; } 2>>"$LOG_DIR/token-refresh.log" && exit 0
fi

SCRIPT_DIR="$(dirname "$(dirname "$0")")"

# CLAUDE_CONFIG_DIR 세션은 자동 전환이 바꾸는 전역 로그인을 쓰지 않으므로 판정하지도 알리지도 않는다.
AUTO_SWITCH=""
if [ -z "${CLAUDE_CONFIG_DIR:-}" ]; then
    NOTICE="$ACCOUNTS_DIR/.auto-switch-notice.json"
    # 여러 세션이 함께 들어와도 파일 이름을 바꾼 하나만 알린다.
    if [ -f "$NOTICE" ] && mv "$NOTICE" "$NOTICE.$$" 2>/dev/null; then
        cat "$NOTICE.$$"
        rm -f "$NOTICE.$$"
        # 출력이 JSON 하나뿐이어야 Claude Code가 사용자에게 보인다.
        exec >>"$LOG_DIR/token-refresh.log"
    fi
    if [ -f "$ACCOUNTS_DIR/auto-switch.json" ]; then
        IFS= read -r -d '' SETTINGS <"$ACCOUNTS_DIR/auto-switch.json"
        IS_ENABLED='"enabled"[[:space:]]*:[[:space:]]*true'
        [[ "$SETTINGS" =~ $IS_ENABLED ]] && AUTO_SWITCH=1
    fi
fi

# session-start.sh와 동일한 이유로 고정: 계정 저장소는 CLAUDE_CONFIG_DIR 무관 고정 경로.
unset CLAUDE_CONFIG_DIR
python3 "$SCRIPT_DIR/account_manager.py" refresh-expiring 1 2>>"$LOG_DIR/token-refresh.log"

if [ -n "$AUTO_SWITCH" ]; then
    # 훅의 출력을 물려받으면 Claude Code가 이 프로세스까지 기다린다.
    (python3 "$SCRIPT_DIR/account_manager.py" auto-run </dev/null >/dev/null 2>>"$LOG_DIR/token-refresh.log" &)
fi

exit 0
