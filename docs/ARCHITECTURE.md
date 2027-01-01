# Architecture & Implementation

Claude Code Multi-Account Manager의 구현 원리와 동작 방식을 설명합니다.

## 데이터 저장 구조

```
~/.claude/                          # Claude Code 기본 디렉토리
├── .claude.json                    # 현재 활성 계정 정보
├── accounts/                       # 다중 계정 데이터
│   ├── index.json                  # 계정 목록 (메타데이터)
│   ├── active-setup-token.json     # 지금 쓰는 setup-token 계정의 ID (쓰지 않으면 없음)
│   ├── .setup-token-usage.json     # setup-token 계정별 마지막 사용량과 확인 시각 (토큰 없음)
│   ├── auto-switch.json            # 자동 전환 설정 (저장한 적이 없으면 없음)
│   ├── .auto-switch-state.json     # 자동 전환의 마지막 판정과 최근 전환 20건 (토큰과 이메일 없음)
│   ├── profile_{id}.json           # 계정별 프로필
│   └── credential_{id}.json        # 계정별 OAuth credential
└── plugins/
    └── claude-hud/
        └── .usage-cache.json       # 사용량 캐시 (HUD 플러그인)

macOS Keychain                      # OAuth 토큰 보안 저장소
└── claude.ai (internet password)   # access_token, refresh_token
```

## 핵심 동작 원리

### 1. 계정 저장 (add)

현재 로그인된 계정 정보를 별도로 복사하여 저장합니다.

```mermaid
sequenceDiagram
    participant User
    participant Plugin
    participant ClaudeJSON as ~/.claude.json
    participant Keychain as macOS Keychain
    participant Accounts as accounts/

    User->>Plugin: /account:add "업무용"
    Plugin->>ClaudeJSON: 현재 계정 정보 읽기
    Plugin->>Keychain: OAuth 토큰 읽기
    Plugin->>Accounts: profile_{id}.json 저장
    Plugin->>Accounts: credential_{id}.json 저장
    Plugin->>Accounts: index.json에 계정 추가
    Plugin->>User: 저장 완료
```

**저장되는 데이터:**

```
┌─────────────────────────────────────────────────────────┐
│  ~/.claude.json (원본)                                   │
│  ┌───────────────────────────────────────────────────┐  │
│  │ oauthAccount: { email, displayName, ... }         │  │
│  │ accountUuid: "abc-123"                            │  │
│  └───────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼ 복사
┌─────────────────────────────────────────────────────────┐
│  accounts/profile_업무용.json                            │
│  ┌───────────────────────────────────────────────────┐  │
│  │ oauthAccount: { email, displayName, ... }         │  │
│  │ accountUuid: "abc-123"                            │  │
│  └───────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────┐
│  macOS Keychain (원본)                                   │
│  ┌───────────────────────────────────────────────────┐  │
│  │ accessToken: "eyJ..."                             │  │
│  │ refreshToken: "refresh_..."                       │  │
│  │ expiresAt: 1234567890                             │  │
│  └───────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼ 복사
┌─────────────────────────────────────────────────────────┐
│  accounts/credential_업무용.json                         │
│  ┌───────────────────────────────────────────────────┐  │
│  │ accessToken: "eyJ..."                             │  │
│  │ refreshToken: "refresh_..."                       │  │
│  │ expiresAt: 1234567890                             │  │
│  └───────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────┘
```

### 2. 계정 전환 (switch)

저장된 계정 정보를 Claude Code 활성 계정으로 복원합니다.

```mermaid
sequenceDiagram
    participant User
    participant Plugin
    participant Accounts as accounts/
    participant ClaudeJSON as ~/.claude.json
    participant Keychain as macOS Keychain

    User->>Plugin: /account:switch "개인용"
    Plugin->>Accounts: profile_개인용.json 읽기
    Plugin->>Accounts: credential_개인용.json 읽기
    Plugin->>ClaudeJSON: 프로필 정보 덮어쓰기
    Plugin->>Keychain: OAuth 토큰 교체
    Plugin->>User: 전환 완료 (재시작 필요)
```

**전환 과정:**

```
┌──────────────────┐     ┌──────────────────┐
│   저장된 계정     │     │   활성 계정       │
│   (accounts/)    │     │ (.claude.json)   │
└────────┬─────────┘     └────────┬─────────┘
         │                        │
         │    1. 프로필 복원       │
         │───────────────────────▶│
         │                        │
         │    2. Keychain 교체     │
         │───────────────────────▶│ (macOS Keychain)
         │                        │
         │    3. 재시작 필요       │
         │                        │
         ▼                        ▼
┌──────────────────────────────────────────────┐
│  Claude Code 재시작 후 새 계정으로 동작       │
└──────────────────────────────────────────────┘
```

Claude Code도 두 곳을 함께 쓰므로 전환과 되돌리기는 `~/.claude.json` 의 `oauthAccount` 와 Keychain 항목의 `claudeAiOauth` 만 바꿉니다. 같은 Keychain 항목에 든 MCP 서버 로그인(`mcpOAuth`)은 그대로 둡니다. Keychain을 읽지 못하면 전환하지 않습니다.

#### setup-token 계정

`claude setup-token` 으로 만든 1년짜리 토큰은 `/login` 계정과 저장소를 나눠 쓰지 않습니다.

| 항목 | 위치 |
|------|------|
| 토큰 | macOS Keychain `Switchboard-claude-setup-token` (계정 ID별) |
| 이름, 플랜, 만료일 | `index.json` 의 `authType: "setup-token"` 항목 |
| 활성 여부 | `active-setup-token.json` |
| 마지막 사용량과 확인 시각 | `.setup-token-usage.json` (계정 ID별, 토큰 없음) |

- 등록은 터미널에서 `account add` 를 실행해 setup-token을 고릅니다. 토큰은 숨김 입력으로 받습니다.
- 토큰만으로는 이메일과 플랜을 알 수 없어, 토큰을 만든 `/login` 계정을 골라 그 정보를 복사합니다. 같은 이메일과 조직을 다시 고르면 토큰과 만료일만 바꿉니다.
- 전환은 `active-setup-token.json` 만 쓰거나 지웁니다. `.claude.json` 과 Claude Code의 Keychain 항목은 그대로입니다.
- 셸 함수 `claude` 와 `account launch` 는 활성 계정이 있으면 `CLAUDE_CODE_OAUTH_TOKEN` 을 그 프로세스에만 넣습니다. 함께 넣는 `SWITCHBOARD_SETUP_TOKEN_MARK` (토큰의 SHA-256)로 사용자가 직접 넣은 값과 구분합니다.
- 셸 함수 `claude` 는 셸을 열 때 등록된 setup-token 계정이 있을 때만 만듭니다. 처음 등록한 뒤에는 새 터미널을 열어야 합니다. 이 함수가 있는 zsh에서는 `claude … &` 뒤의 `$!` 가 함수를 돌리는 하위 셸이라 `kill $!` 로 claude를 끝낼 수 없습니다.
- 전환할 때와 활성 계정이 있는 `list`, `current` 화면에서 `shell.sh` 에 이 함수가 있는지와 셸 설정 파일이 `shell.sh` 를 읽는지 확인하고, 아니면 `account launch` 로 실행하라고 알립니다. 열려 있는 3.3.1 세션의 훅은 `shell.sh` 를 이 함수가 없는 옛 내용으로 되돌립니다. 셸 설정 파일은 고치지 않습니다.
- 토큰이나 활성 상태를 읽지 못하면 `/login` 계정으로 넘어가지 않고 멈춥니다.
- 셸 함수는 PATH에서 처음 나오는 `claude` 를 실행합니다. `/usr/local/bin/claude` 가 데스크톱 앱이고 CLI 폴더가 PATH에 없으면 앱이 토큰을 받으므로, CLI 폴더를 PATH 앞에 두거나 `account launch` 를 씁니다.
- `CLAUDE_CONFIG_DIR` 가 있는 세션과, 셸 함수를 거치지 않는 실행(`command claude`, 절대경로, IDE)에는 적용되지 않습니다. 이미 `claude` 라는 셸 함수가 있으면 덮어쓰지 않고, 활성 계정이 있을 때 셸을 열면 알립니다. 셸 설정 파일에서 `shell.sh` 를 읽는 줄 뒤에 `claude` 함수를 정의하면 그 함수가 이기므로 알림 없이 `/login` 계정으로 실행됩니다. `account launch` 는 `CLAUDE_CONFIG_DIR` 를 지우고 실행하므로 이런 세션에서도 활성 계정을 씁니다.
- Claude Code 2.1.358은 자기 Bash에 토큰을 넘기지 않고 `SWITCHBOARD_SETUP_TOKEN_MARK` 만 넘깁니다. 훅과 MCP 서버에 넘기는지는 확인하지 않았습니다. 토큰을 물려받은 프로세스가 셸 함수를 거치지 않고 claude를 부르면 전환한 뒤에도 그 토큰을 쓰므로, 두 변수를 unset 하고 불러야 합니다.
- 등록하는 동안 토큰 갱신 훅이 겹치면 새 계정이 목록에서 빠지고 Keychain 항목만 남을 수 있습니다. 같은 이름으로 다시 등록하면 그 항목을 덮어쓰고, 그 뒤에는 `account remove` 로 지울 수 있습니다.
- 갱신하지 않고, `export` 와 `push` 에서 제외합니다.
- 사용량 API 권한이 없는 토큰이라, 사용량은 `claude -p` 로 짧은 질문을 보내고 함께 오는 `rate_limit_event` 에서 읽습니다. 플러그인 훅이 돌지 않도록 빈 `CLAUDE_CONFIG_DIR` 와 `--safe-mode` 로 실행합니다.
- 물을 때마다 그 계정의 사용량을 조금 씁니다. 그래서 터미널의 `list` 와 `switch` 선택 화면, 그리고 `check` 는 마지막 확인에서 10분, 메뉴바와 대시보드, 터미널이 아닌 곳에서 부른 `list` 와 `switch` 는 30분이 지났을 때만 다시 묻고 훅에서는 묻지 않습니다.
- 답을 받지 못하면 앞서 확인한 사용량과 그 시각을 남기고 실패만 덧붙입니다. 그 뒤에는 간격의 1/5(2분, 6분)이 지나야 다시 묻습니다. 토큰이 거절되면 앞선 사용량을 지우고 거절을 보입니다.
- 차례를 기다리는 시간까지 합쳐 메뉴바는 15초, 나머지는 30초 안에 끝냅니다. claude는 자식까지 한 프로세스 그룹으로 띄워, 답을 받거나 시간이 지나거나 화면을 닫으면 그룹 전체를 끝냅니다.
- 토큰을 넘길 claude는 사용량 조회와 `account launch` 가 같은 방법으로 찾고, `.app` 안으로 이어지는 것은 고르지 않습니다. `/usr/local/bin/claude` 가 Claude 데스크톱 앱일 수 있기 때문입니다.
- 등록할 때도 저장하기 전에 한 번 묻습니다. 인증이 거절되면 저장하지 않고, 그 밖의 이유로 확인하지 못하면 저장할지 묻습니다.

#### 자동 전환

지금 계정이 한도에 닿으면 다른 계정으로 바꿉니다. `account auto on` 으로 켜기 전에는 아무것도 하지 않습니다.

| 파일 | 역할 |
|------|------|
| `auto_switch_rules.py` | 떠날지와 옮길 계정을 정하는 순수 함수. 파일, 네트워크, 시계를 쓰지 않음 |
| `auto_switch.py` | 설정, 사용률 조회, 전환, 기록 |
| `commands/auto_cmd.py` | `account auto` 명령과 터미널 화면 |
| `hooks-handlers/prompt-submit.sh` | 켜져 있을 때 판정을 띄우고, 바뀐 뒤 한 번 알림 |

**떠나는 때:** 활성 계정의 5시간이나 주간 사용률이 그 계정의 한도 이상일 때만 떠납니다. 활성 계정이 `use=off` 이거나 사용률을 모르면 그대로 둡니다. 우선순위가 높은 계정이 회복돼도 돌아가지 않습니다.

**옮길 계정:** `use` 가 켜져 있고, 토큰이 정상이고, 두 창의 사용률을 모두 알고, 둘 다 한도까지 10%p 이상 남은 계정 가운데 다음 순서로 고릅니다. 리셋 시각이 지난 창은 0%로 봅니다.

1. 우선순위 숫자가 작은 계정
2. 5시간 사용률을 10%p로 나눈 구간이 낮은 계정
3. (주간 한도 − 주간 사용률) ÷ 주간 리셋까지 남은 시간(최소 1시간)이 큰 계정
4. 계정 ID 순

**실행:** `UserPromptSubmit` 훅은 `auto-switch.json` 의 `enabled` 를 셸에서 읽어, 켜져 있을 때만 `auto-run` 을 기다리지 않고 띄웁니다. 여러 세션이 함께 불러도 파일 잠금과 마지막 판정 시각으로 5분에 한 번만 판정합니다. 활성 계정이 한도 전이면 다른 계정의 사용률은 묻지 않습니다.

- 현재 로그인의 사용률은 Keychain 토큰의 주인을 확인한 뒤 그 토큰으로만 묻습니다. 활성 계정이 `/login` 계정이면 401이 와도 갱신하지 않고 Claude Code에 맡깁니다.
- 옮길 계정의 토큰은 전환 전에 갱신하고 주인을 확인합니다. 갱신하지 못하면 다음 후보를 봅니다. 만료된 토큰은 사용률을 물을 때 갱신합니다. 다시 로그인해야 하는 계정은 토큰 갱신 훅과 같은 `refreshSoftBlock` 으로 표시해 한 시간 동안 건너뜁니다.
- Keychain을 덮어쓰기 전에 토큰의 주인을 확인하고 최신 토큰을 credential 파일에 저장합니다. 하나라도 못 하면 전환하지 않습니다.
- 지금 로그인한 토큰의 만료가 10분 안이거나 지났으면 Claude Code가 갱신하는 중일 수 있어 덮어쓰지 않습니다. 쓰기 직전에도 Keychain의 로그인이 저장한 것과 같은지 다시 봅니다.
- 활성 계정이 setup-token이면 로그인 토큰을 갱신할 claude가 없을 수 있어, 이미 만료된 로그인은 기다리지 않고 바꿉니다. 그 로그인도 옮길 후보면 `account list` 와 같은 함수로 먼저 갱신해 Keychain과 계정 파일에 저장하고, 저장하지 못하면 전환하지 않습니다. 만료된 토큰은 주인을 물을 수 없어, 전에 확인한 기록이 있거나 계정 파일에 같은 토큰이 있을 때만 갱신하거나 바꿉니다.
- 로그인한 계정과 Keychain의 토큰이 서로 다른 계정인 상태가 두 번 이어지면 `/login` 하라고 한 번 알립니다.
- 컨테이너가 토큰을 갱신하는 계정이 로그인되어 있으면 전환하지 않습니다.
- 전환 직전에 설정과 활성 계정을 다시 읽어, 그 사이에 바뀌었으면 그만둡니다.
- 전환은 메뉴바와 같은 `provider_switch.py` 로 하고, 실패하면 로그인을 되돌린 뒤 30분 동안 멈춥니다.
- setup-token 계정의 사용률은 `.setup-token-usage.json` 에서 30분 안에 확인한 값만 씁니다. 판정하면서 claude에 묻지 않습니다. 새 터미널의 claude가 setup-token을 따르지 못하는 상태면 후보에서 뺍니다.
- `CLAUDE_CONFIG_DIR` 세션의 훅은 판정하지도 알리지도 않습니다. 자동 전환은 전역 로그인만 바꾸고 이 세션은 그 로그인을 쓰지 않습니다.

### 3. 토큰 자동 갱신

**세션 시작 시 모든 계정의 토큰을 무조건 갱신**합니다.

이 방식의 장점:
- 장기간 미사용 계정의 토큰 만료 방지
- 세션 중간에 토큰이 만료되는 상황 방지
- A 계정 사용 중에도 B 계정 토큰이 항상 최신 유지

```mermaid
flowchart TD
    A[세션 시작] --> B[모든 계정 순회]
    B --> C{현재 계정?}
    C -->|Yes| D[Keychain에서 토큰 저장]
    C -->|No| E[refresh_token으로 갱신]
    E --> F[Anthropic OAuth 서버]
    F --> G{성공?}
    G -->|Yes| H[credential 파일 업데이트]
    G -->|No| I[갱신 실패 로그]
    D --> J[다음 계정]
    H --> J
    I --> J
    J --> K{더 있음?}
    K -->|Yes| B
    K -->|No| L[완료]
```

**핵심 방어 로직:**

```
┌─────────────────────────────────────────────────────────┐
│  세션 시작 (SessionStart Hook)                           │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────┐
│  refresh-all 실행                                        │
│  ├─ 계정 A (현재): Keychain → credential 파일 저장       │
│  ├─ 계정 B: refresh_token → 새 access_token 발급        │
│  └─ 계정 C: refresh_token → 새 access_token 발급        │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────┐
│  결과: 모든 계정이 최신 토큰 보유                          │
│  - 만료 여부와 관계없이 무조건 갱신                        │
│  - 오랫동안 안 쓴 계정도 토큰 유효                         │
└─────────────────────────────────────────────────────────┘
```

**갱신 API 호출:**

```
POST https://platform.claude.com/v1/oauth/token
Content-Type: application/x-www-form-urlencoded

grant_type=refresh_token
&refresh_token={refresh_token}
&client_id=9d1c250a-e61b-44d9-88ed-5944d1962f5e

Response:
{
  "token_type": "Bearer",
  "access_token": "sk-ant-oat01-...(새 토큰)",
  "refresh_token": "sk-ant-ort01-...(새 갱신 토큰)",
  "expires_in": 28800,
  "scope": "user:inference user:mcp_servers user:profile user:sessions:claude_code"
}
```

**중요:** refresh_token은 일회용입니다. 갱신 시 새 refresh_token이 발급되고 기존 토큰은 무효화됩니다.

### 4. 사용량 조회

Claude.ai API에서 실시간 사용량을 조회합니다.

```mermaid
flowchart LR
    A[사용량 요청] --> B{캐시 유효?}
    B -->|Yes| C[캐시 반환]
    B -->|No| D[API 호출]
    D --> E[claude.ai/api/usage]
    E --> F[사용량 데이터]
    F --> G[캐시 저장]
    G --> H[시각화 표시]
```

**API 응답 데이터:**

```json
{
  "daily": {
    "standard": { "limit": 100, "remaining": 72, "resetsAt": "..." },
    "premium": { "limit": 50, "remaining": 35, "resetsAt": "..." }
  },
  "weekly": {
    "standard": { "limit": 500, "remaining": 280, "resetsAt": "..." },
    "premium": { "limit": 250, "remaining": 100, "resetsAt": "..." }
  }
}
```

## 실행 파일 (Rust)

`cli/` 는 Python 판을 단계마다 옮겨 받는 Rust 코드이고, `bin/switchboard` 는 그것을 Apple 칩과 Intel 맥에서 모두 돌게 만든 실행 파일입니다. 지금은 메시지 훅만 맡습니다. 설치하는 맥에서는 아무것도 컴파일하지 않습니다.

| 파일 | 역할 |
|------|------|
| `run.rs` | 명령마다 맡은 일을 부르고 종료 코드를 정함 |
| `prompt_hook.rs` | 메시지 훅이 하는 일의 순서 |
| `prompt_hook/decide.rs`, `token.rs`, `account.rs` | 판정만 함. 파일, 네트워크, 시계를 쓰지 않음 |
| `account_store.rs`, `keychain.rs`, `cc_fleet.rs`, `auto_switch.rs`, `log_file.rs`, `local_time.rs` | 바깥 대상마다 파일 하나 |
| `old_python.rs` | 아직 옮기지 않은 일을 Python 판에 넘김 |

실행 파일은 0으로 끝났을 때만 일을 마친 것입니다. 없거나, 비었거나, 돌지 않거나, 다른 값으로 끝나면 `prompt-submit.sh` 가 Python으로 처음부터 합니다. 자동 전환 알림은 실행 파일이 아니라 `prompt-submit.sh` 가 일을 마친 뒤에 보여 줍니다. 그래서 실행 파일이나 훅이 도중에 죽어도 알림 파일이 남아 다음에 보입니다. 저장소에는 `.github/workflows/binary.yml` 이 만든 것만 넣고 `scripts/check-binary.sh` 가 그것을 확인합니다.

## 세션 시작 Hook

플러그인 설치 시 SessionStart Hook이 자동으로 등록됩니다.

```
┌─────────────────────────────────────────────────────────┐
│  Claude Code 시작                                        │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────┐
│  SessionStart Hook 실행                                  │
│  └─ hooks-handlers/session-start.sh                     │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────┐
│  account_manager.py auto-add                            │
│  ├─ 현재 계정이 등록되어 있는가?                          │
│  │   └─ No → 자동 등록                                   │
│  └─ 모든 저장된 계정 토큰 갱신                            │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────┐
│  출력 예시:                                              │
│  [auto-add] 새 계정 등록: 코니 [Max5]                    │
│  [refresh] 업무용: 토큰 갱신됨 [Max5]                     │
│  갱신 완료: 2개 계정                                      │
└─────────────────────────────────────────────────────────┘
```

## 보안 고려사항

### OAuth 토큰 저장

| 데이터 | 저장 위치 | 보안 수준 |
|--------|----------|----------|
| access_token | macOS Keychain | 높음 (시스템 암호화) |
| refresh_token | macOS Keychain | 높음 (시스템 암호화) |
| credential 백업 | accounts/credential_*.json | 중간 (파일 권한) |
| 프로필 정보 | accounts/profile_*.json | 낮음 (공개 정보) |

### Keychain 접근

```bash
# 토큰 읽기
security find-internet-password -s "claude.ai" -w

# 토큰 쓰기
security add-internet-password -s "claude.ai" -a "default" -w "{token_json}"
```

## Plan 감지 로직

```
┌─────────────────────────────────────────────────────────┐
│  credential.json 분석                                    │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────┐
│  organizationSettings 확인                               │
│  ├─ claudeProExpiry 존재? → Pro                         │
│  ├─ maxApiProjectLimit = 20? → Max20                    │
│  ├─ maxApiProjectLimit = 5? → Max5                      │
│  └─ canUseClaudeTeam? → Team                            │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────┐
│  membershipPlan 확인                                     │
│  ├─ "max" → Max5                                        │
│  ├─ "pro" → Pro                                         │
│  └─ 없음 → Free                                         │
└─────────────────────────────────────────────────────────┘
```

## 사용량 시각화

```
  Claude 계정 목록
  ───────────────────────────────────────────────────────
  [1] → 업무용 [Max5] - 현재
      work@company.com
      현재 ███░░░░░░░░░ 28% | ⏱ 3h 41m    ← 현재 세션 사용량
      주간 ███████░░░░░ 60% | ⏱ 69h 41m   ← 주간 누적 사용량
  ───────────────────────────────────────────────────────

  Progress Bar 계산:
  ┌────────────────────────────────────────┐
  │ 사용량 % = (limit - remaining) / limit │
  │ 바 길이 = 12칸                          │
  │ 채워진 칸 = round(% * 12)               │
  └────────────────────────────────────────┘
```

## 파일 포맷

### index.json

```json
{
  "accounts": [
    {
      "id": "work",
      "name": "업무용",
      "email": "work@company.com",
      "plan": "Max5",
      "is_current": true,
      "created_at": "2024-01-15T09:00:00Z",
      "last_used": "2024-01-20T14:30:00Z"
    },
    {
      "id": "personal",
      "name": "개인용",
      "email": "me@gmail.com",
      "plan": "Pro",
      "is_current": false,
      "created_at": "2024-01-10T10:00:00Z",
      "last_used": "2024-01-18T20:00:00Z"
    }
  ]
}
```

### credential_{id}.json

```json
{
  "accessToken": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...",
  "refreshToken": "refresh_abc123...",
  "expiresAt": 1705766400,
  "claudeAiSessionKey": "sk-ant-sid01-..."
}
```

### profile_{id}.json

```json
{
  "oauthAccount": {
    "email": "work@company.com",
    "displayName": "Work Account",
    "uuid": "abc-123-def-456"
  },
  "accountUuid": "abc-123-def-456"
}
```
