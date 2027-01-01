# Switchboard — AI Account Switcher

[English](README.md)

AI 코딩 CLI 계정을 한곳에서 모니터링하고 전환합니다. 현재 CLI 플러그인은 Claude Code·Codex·Antigravity(`agy`) 계정 저장·전환·삭제와 `/account:list`의 Grok 상태 및 AGY 사용량·크레딧 조회를 지원하며, 네이티브 macOS 메뉴바 프로토타입은 Claude·Codex·Grok·Antigravity(`agy`) 기반 Gemini 실사용량을 읽습니다.

## macOS 메뉴바 앱

![개인정보가 포함되지 않은 Switchboard 데모 화면](docs/images/switchboard-overview.png)

Claude/Codex usage API, Grok 로컬 `/usage`, Antigravity의 읽기 전용
`/usage`·`/credits` JSON을 읽습니다. 일반 실행은 `LIVE` 데이터만 표시하며,
사용량을 읽지 못한 공급자는 예시로 보강하지 않고 가용하지 않음으로 표시합니다.
`DEMO` 예시는 명시적인 `--demo-only` 캡처 모드에서만 사용할 수 있습니다.
사용량·초기화 시각·Codex 리셋 크레딧·AGY 크레딧을 표시하고 남은 한도에 따라
계정을 추천합니다.

앱은 공급자 집중 화면을 기본으로 사용합니다. 왼쪽의 `전체`에서 네 공급자를
한 번에 비교하거나 Claude·Codex·Grok·Gemini를 선택해 계정별 상세 상태와
전환 동작을 확인할 수 있습니다.

앱은 공급자를 식별하는 용도로만 각 제공사의 원본 공식 artwork·아이콘을 그대로
사용합니다. Switchboard는 Anthropic·OpenAI·xAI/X·Google과 제휴하거나 보증을
받지 않으며, 각 상표의 권리는 해당 소유자에게 있습니다.

| 공급자 | 상태 읽기 | 앱 동작 |
|---|---|---|
| Claude | 5시간/주간 사용량, 초기화, 토큰 상태 | 저장 계정 전환 후 프로필·Keychain·계정 ID readback 확인 |
| Codex | 5시간/주간 사용량, 초기화, 리셋/추가 크레딧 | 저장 계정 전환 후 `auth.json` account ID readback 확인 |
| Grok | 주간 사용량과 초기화 | 기존 세션은 유지하고 선택한 `GROK_HOME` 프로필로 새 세션 실행 |
| Antigravity (`agy`) | Gemini 모델 quota와 크레딧 | 공식 계정 전환 명령이 없어 CLI 재인증 안내만 제공 |

Codex CLI는 `~/.codex/auth.json`만 갱신하므로, 저장 스냅샷
(`~/.codex/accounts/auth_{id}.json`)은 등록 시점 토큰에 묶여 시간이 지나면
만료로 표시됩니다. 계정 목록과 전환 화면은 진입할 때 활성 `auth.json`을 그
계정의 스냅샷에 되써서 활성 계정이 이 드리프트에 빠지지 않게 합니다. 더 최신인
스냅샷을 오래된 값으로 덮지 않고, 심볼릭 링크 스냅샷은 거부합니다. 이미 만료된
비활성 계정의 스냅샷은 되살리지 못하므로 해당 계정으로 `codex login`이
필요합니다.

Grok 웹의 “사용 한도 재설정” 횟수·만료일은 안정된 로컬 API가 없으므로
앱에서 값을 추측하지 않습니다. 대신 웹 Usage 화면을 여는 링크를 제공하고,
재설정 적용·크레딧 구매·자동 충전은 실행하지 않습니다.

### 앱 설치

릴리스의 `Switchboard-macos.zip`을 풀어 `Switchboard.app`을
`~/Applications`에 놓거나, 저장소에서 직접 빌드해 설치합니다.

```bash
git clone https://github.com/lee-ji-hoon/ai-account-switcher.git
cd ai-account-switcher
prototype/switchboard-menubar/install.sh
open "$HOME/Applications/Switchboard.app"
```

앱의 LIVE 조회·전환에는 Python 3.8 이상이 필요합니다(Homebrew Python 또는
Xcode Command Line Tools의 `python3`). 로컬 빌드는 Xcode Command Line Tools와
macOS 14 이상이 필요합니다. GitHub 릴리스 앱은 ad-hoc 서명이라 macOS가 차단하면 Finder에서 앱을 Control-클릭한
뒤 **열기**를 선택하거나 위 로컬 빌드 설치를 사용하세요.

릴리스 전 로컬 게이트와 GitHub Actions는 지원 최소 버전인 Python 3.8에서
전체 Python 테스트를 실행합니다. GitHub `macos-15` 러너에서 앱을
빌드하고 번들·서명을 검증한 뒤에만 릴리스 ZIP을 게시합니다.

Grok 계정을 여러 개 쓰려면 인증 파일을 복사하지 말고 프로필마다 한 번씩
공식 로그인을 진행합니다.

```bash
mkdir -p "$HOME/.grok-profiles/personal"
GROK_HOME="$HOME/.grok-profiles/personal" grok login --oauth

mkdir -p "$HOME/.grok-profiles/work"
GROK_HOME="$HOME/.grok-profiles/work" grok login --oauth
```

Switchboard는 `~/.grok`과 `~/.grok-profiles/*`의 로그인된 프로필만 표시하며,
`auth.json`을 복사하거나 서로 교체하지 않습니다.

## Claude 플러그인 설치

```bash
# 마켓플레이스 등록 (최초 1회)
claude plugin marketplace add https://github.com/lee-ji-hoon/ai-account-switcher.git

# 플러그인 설치
claude plugin install account@lee-ji-hoon

# Claude Code 재시작
```

설치 후 세션을 시작하면 현재 계정이 자동으로 등록되고, 터미널 alias(`account`, `account-list`, `account-switch`)가 설정됩니다.

## 주요 기능

- **계정 전환** — 로그아웃 없이 저장된 계정으로 즉시 전환
- **setup-token 계정** — `claude setup-token`으로 만든 1년짜리 토큰도 등록해 `/login` 계정과 번갈아 사용
- **자동 전환** — 지금 계정이 5시간이나 주간 한도에 닿으면 다른 계정으로 전환 (기본은 꺼짐)
- **자동 토큰 갱신** — 세션 시작 시 모든 계정, 메시지 입력 시 만료 임박 토큰 갱신. 세션이나 훅이 도중에 끊겨도 새 토큰을 저장
- **사용량 모니터링** — 현재 세션(5h) / 주간(7d) 사용량과 Fable 같은 모델별 주간 한도 프로그레스 바 (AGY 사용량은 Claude 계정과 병렬 조회)
- **Plan 자동 감지** — Free / Pro / Team / Max5 / Max20
- **Organization 지원** — 같은 이메일이라도 개인/조직 계정 별도 관리, 팀 이름이 바뀌면 `list`·`switch`가 자동으로 반영

## 명령어

| 명령어 | 설명 |
|--------|------|
| `/account:list` | 계정 목록 + 실시간 사용량 |
| `/account:add [이름]` | 현재 계정 저장 (setup-token은 터미널의 `account add`에서 등록) |
| `/account:switch [번호\|이름]` | 계정 전환 (ID도 가능) |
| `/account:remove [id]` | 계정 삭제 |
| `/account:check` | 토큰 상태 확인 |
| `/account:set-plan [id] [plan]` | Plan 수동 설정 |
| `/account:export` | 계정 정보 JSON 추출 |
| `/account:import [json]` | 다른 PC에서 계정 가져오기 |
| `/account:logs` | 토큰 갱신 로그 확인 |
| `/account:repair` | 설치 문제 진단 및 수리 |
| `/account:report` | 버그 리포트 GitHub Issue 자동 생성 |

## 사용 예시

```
/account:list

  Claude 계정 목록
  ───────────────────────────────────────────────────────
  [1] ● work @Team [Max5] - 활성
      work@company.com
      현재  ██░░░░░░░░░░ 24% | ⏱ 4h 27m
      주간  ██████░░░░░░ 51% | ⏱ 87h 27m
      Fable ███░░░░░░░░░ 28% | ⏱ 87h 27m
      토큰 🔑 6h 15m 후 만료

  [2]   personal [Pro]
      me@gmail.com
      주간 ███░░░░░░░░░ 30% | ⏱ 120h 10m
      토큰 🔑 3h 42m 후 만료
  ───────────────────────────────────────────────────────
```

## 동작 원리

```mermaid
flowchart LR
    subgraph Hooks
        A[세션 시작] --> B[계정 자동 등록 + 모든 토큰 갱신]
        C[메시지 입력] --> D{만료 1시간 이내?}
        D -->|Yes| E[해당 토큰 갱신]
        D -->|No| F[스킵]
    end

    subgraph 계정관리
        G["account:add"] --> H[Keychain에 저장]
        I["account:switch"] --> J[토큰 교체]
    end
```

메시지를 입력할 때의 확인은 미리 빌드한 실행 파일 `bin/switchboard`(Apple 칩과 Intel 공용)가 맡아, 갱신할 것이 없으면 Python을 띄우지 않습니다. 토큰 갱신은 지금처럼 Python이 하며, 실행 파일이 없거나 끝까지 돌지 못하면 확인부터 Python이 처음부터 합니다.

### 데이터 저장 위치

| 항목 | 위치 |
|------|------|
| 계정 목록 | `~/.claude/accounts/index.json` |
| OAuth 토큰 | macOS Keychain + `~/.claude/accounts/credential_*.json` |
| setup-token | macOS Keychain `Switchboard-claude-setup-token` |
| 프로필 | `~/.claude/accounts/profile_*.json` |
| 갱신 로그 | `~/.claude/accounts/logs/token-refresh.log` |

## 터미널 사용

설치 후 터미널에서도 직접 사용할 수 있습니다:

```bash
account              # 도움말
account list         # 계정 목록
account switch       # 대화형 전환
account switch 2     # 목록에 보이는 번호나 이름으로 전환
account auto         # 자동 전환 설정과 상태
account-list         # 단축 alias
account-switch       # 단축 alias
```

### setup-token 계정

`claude setup-token`으로 만든 토큰은 터미널에서 등록합니다. 토큰은 화면에 보이지 않게 입력받으며, 대화창이나 명령 인자로는 받지 않습니다.

```bash
account add          # Claude → setup-token 으로 등록
account switch 3     # 등록한 계정을 목록 번호나 이름으로 선택
claude               # 새 터미널에서 실행하면 그 토큰을 사용
```

- 처음 등록한 뒤에는 새 터미널을 열어야 `claude`에 적용됩니다. `account launch`로도 실행할 수 있습니다.
- `/login` 자격 증명은 바뀌지 않습니다. `account switch`에서 `/login` 계정을 고르면 원래대로 돌아갑니다.
- 사용량은 `claude`에 짧은 질문을 보내 읽으므로 그 계정의 사용량을 조금 씁니다. 터미널 화면은 10분, 메뉴바와 대시보드, 터미널이 아닌 곳에서 부른 `list`(`/account:list`, 예약 작업)는 30분이 지났을 때만 다시 묻습니다.
- `command claude`, 절대경로, IDE로 실행하거나 `CLAUDE_CONFIG_DIR`를 쓰는 세션에는 적용되지 않습니다.
- Remote Control은 이 토큰으로 쓸 수 없습니다. 토큰은 자동으로 갱신되지 않으니 만료되면 새로 등록하세요.
- 토큰은 `export`와 `push`에 포함되지 않습니다.

### 자동 전환

기본은 꺼져 있습니다. 켜면 메시지를 보낼 때 5분에 한 번까지 뒤에서 지금 계정을 확인하고, 한도에 닿았으면 이 Mac의 Claude 로그인을 다른 계정으로 바꿉니다.

```bash
account auto                             # 설정, 사용량, 지금이라면 무엇을 할지
account auto on                          # 끄기는 account auto off
account auto set 5h=90 week=95           # 모든 계정의 한도(%)
account auto set work priority=1 5h=80   # 계정 하나. 우선순위 숫자가 작을수록 먼저
account auto set personal use=off        # 이 계정으로 옮기지도, 이 계정에서 떠나지도 않음
```

- 토큰이 정상이고, 두 창의 사용률을 모두 알고, 둘 다 자기 한도까지 10%p 이상 남은 계정으로만 옮깁니다. 사용률을 모르는 계정으로는 옮기지 않습니다.
- 우선순위, 10%p 단위로 묶은 5시간 사용률, 먼저 사라질 주간 몫이 큰 순서로 고릅니다. 우선순위가 높은 계정이 회복돼도 돌아가지 않습니다.
- setup-token 계정은 `use=on` 으로 켤 때까지 쓰지 않습니다. 이 계정으로 옮기면 새로 실행하는 `claude` 에만 적용되고, 사용률은 30분 안에 확인한 값만 씁니다. 새 터미널이 Switchboard의 `claude` 셸 함수를 읽지 않으면 후보에서 뺍니다.
- 전환에 실패하면 되돌리고 30분 동안 멈춥니다. 최근 20번의 전환은 `account auto` 에서 보이고, 바뀐 뒤 처음 메시지를 보낼 때 알립니다.
- `CLAUDE_CONFIG_DIR` 를 쓰는 세션은 자동 전환을 일으키지도 따라가지도 않습니다.
- 사람이 직접 고른 계정에서도 한도에 닿으면 떠납니다. 머무르려면 그 계정을 `use=off` 로 두세요.
- 전환하면 이 Mac에서 켜 둔 Remote Control이 멈출 수 있습니다.
- Claude Code 2.1.339부터는 열려 있던 대화를 다른 계정으로 이어 가기 전에 어느 계정을 쓸지 물을 수 있습니다. VS Code와 백그라운드 세션도 같습니다. 사람 없이 이어 가야 하면 그 창에서 «다시 묻지 않기» 를 고르거나 `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1` 을 설정하세요.

## 다중 PC 동기화 (선택)

Telegram Bot을 통해 여러 Mac 간 계정 데이터를 동기화할 수 있습니다.

```bash
# Mac A에서 전송
/account:push

# Mac B에서 수신
/account:pull
```

설정: `~/.claude/hooks/telegram-config.json`에 `bot_token`, `chat_id` 추가 필요.

## 문제 해결

### `/account:repair` — 자동 진단

설치 문제, 토큰 오류, 중복 계정 등을 자동으로 진단하고 수리합니다.

### `/account:report` — 버그 리포트

문제가 해결되지 않으면 `/account:report`로 진단 정보를 수집하여 GitHub Issue를 자동 생성할 수 있습니다.

### 수동 확인

```bash
# 토큰 상태
/account:check

# 갱신 로그 확인
/account:logs

# 로그 파일 직접 확인
cat ~/.claude/accounts/logs/token-refresh.log
```

## 요구사항

- macOS (Keychain 사용)
- Python 3.8+
- Claude Code CLI

## 기여

버그 리포트나 기능 제안은 [Issues](https://github.com/lee-ji-hoon/ai-account-switcher/issues)에 등록해주세요.
Claude Code 세션에서 `/account:report`를 실행하면 진단 정보가 포함된 Issue가 자동 생성됩니다.

## 라이선스

MIT
