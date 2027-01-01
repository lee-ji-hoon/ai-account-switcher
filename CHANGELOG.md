# Changelog

All notable changes to this project will be documented in this file.

## [3.6.0] - 2027-01-01

### Changed
- **메시지를 보낼 때마다 도는 훅을 Rust 실행 파일로 옮김** — 할 일이 없는 메시지에서는 Python을 띄우지 않는다. 가짜 계정으로 잰 중앙값은 시간 737ms → 110ms, CPU 200ms → 32ms, 메모리 33.4MB → 4.9MB다. 토큰을 갱신하거나 저장하는 메시지는 지금처럼 Python이 처리해 빨라지지 않는다.
- **실행 파일이 없거나 끝까지 돌지 못하면 Python으로 처음부터 다시 함** — 토큰 갱신과 자동 전환 판정이 빠지지 않는다.
- **새로 만드는 훅 로그의 권한을 0600으로 바꿈** — 로그를 회전한 뒤 만드는 파일이 해당한다.

### Security
- **실행 파일은 GitHub Actions가 만든 것만 넣음** — Apple 칩과 Intel용을 합친 파일이며, 해시와 빌드 증명을 확인한 뒤에만 릴리스한다.

### Documentation
- `README.md`와 `README.ko.md`의 동작 원리에 메시지 훅이 실행 파일로 도는 것과 Python으로 되돌아가는 조건을 추가했다. 설치 방법, 명령, 설정, 필요한 Python 버전은 그대로다.
- 개발 문서 `docs/ARCHITECTURE.md`, `docs/OAUTH.md`, `docs/RELEASING.md`에 실행 파일의 구조와 릴리스 순서를 반영했다.

## [3.5.1] - 2026-12-31

### Added
- **번호와 이름으로 계정 전환** — `account switch 2`처럼 목록에 보이는 번호나 이름을 넣어 전환한다. ID도 그대로 쓸 수 있다. 하나로 정할 수 없으면 전환하지 않고 후보를 보여 준다.

### Changed
- **인자를 넣은 전환이 실패하면 종료 코드 1로 끝남** — 스크립트에서 실패를 알 수 있다.
- **계정 목록과 `~/.claude.json`을 저장할 때 파일 권한을 0600으로 바꿈** — 본인만 읽을 수 있다.

### Fixed
- **방금 등록한 계정이 목록에서 사라지던 문제** — 다른 세션의 훅이나 명령이 먼저 읽어 둔 옛 목록을 통째로 저장하지 않고, 저장 직전에 다시 읽어 바꾼 부분만 반영한다. 업데이트한 뒤 열려 있는 Claude Code 세션을 모두 다시 켜야 옛 훅이 멈춘다.
- **ID가 겹치는 계정을 등록하면 기존 계정을 덮을 수 있던 문제** — 다른 계정이면 새 ID로 등록한다.
- **계정 삭제가 목록을 저장하지 못했을 때 토큰만 지워지던 문제** — 목록을 잠근 뒤에만 지운다. 도중에 끊기면 다시 삭제할 수 있다.

### Documentation
- `README.md`와 `README.ko.md`의 `account switch` 설명에 번호와 이름으로 전환하는 방법을 추가했다.

## [3.5.0] - 2026-12-31

### Added
- **한도에 닿으면 다른 계정으로 자동 전환** — `account auto on`으로 켠다. 기본은 꺼짐이다. 메시지를 보낼 때 5분에 한 번까지 뒤에서 지금 계정의 사용량을 확인하고, 5시간 90%나 주간 95%에 닿았으면 여유가 있는 계정으로 전환한 뒤 다음 메시지에서 알린다.
- **계정마다 한도, 우선순위, 사용 여부 설정** — `account auto set`이나 터미널의 `account auto` 화면에서 정한다. 우선순위가 같으면 5시간 사용량이 적은 계정, 주간 한도가 먼저 사라질 계정 순으로 고른다. setup-token 계정은 `use=on`으로 켤 때만 쓴다.

### Changed
- **터미널이 아닌 곳에서 부른 `list`와 `switch`는 setup-token 계정의 사용량을 30분에 한 번만 확인** — 확인할 때마다 그 계정의 사용량을 조금 쓰기 때문이다. 터미널 화면은 그대로 10분이다.

### Fixed
- **계정을 전환하면 MCP 서버 로그인이 옛 값으로 돌아가던 문제** — 손으로 하는 전환, 메뉴바 전환, 자동 전환 모두 Claude 로그인만 바꾸고 MCP 로그인은 그대로 둔다.
- **Keychain이나 `~/.claude.json`을 읽지 못했을 때 빈 값으로 덮을 수 있던 문제** — 읽지 못하면 전환하지 않는다.

### Documentation
- `README.md`와 `README.ko.md`에 자동 전환의 설정 방법, 계정을 고르는 순서, 적용되지 않는 경우와 setup-token 사용량 확인 간격을 추가했다.

## [3.4.0] - 2026-12-30

### Added
- **setup-token 계정 등록과 전환** — 터미널의 `account add`에서 Claude를 고르면 `/login` 계정 저장과 setup-token 등록 중에서 고른다. 토큰을 만든 계정을 고르고 만료일만 적으면 이름, 이메일, 플랜은 그 계정의 정보로 채운다. 토큰은 숨김 입력으로 받아 별도 Keychain 항목에 저장하고, 저장하기 전에 `claude`에 짧은 질문을 보내 확인한다.
- **전환한 토큰은 새로 실행하는 `claude`에만 적용** — 새 터미널의 `claude`와 `account launch`가 그 프로세스에만 토큰을 넣는다. `/login` 자격 증명은 바꾸지 않으며, `/login` 계정을 고르면 원래대로 돌아간다.
- **setup-token 계정의 사용량과 만료일 표시** — `list`, `switch`, `check`, 메뉴바 앱이 5시간·주간 사용량을 확인한 시각과 함께 보여 준다. 이 토큰은 사용량 API를 쓸 수 없어 `claude`에 짧은 질문을 보내 읽으므로 사용량을 조금 쓴다. 터미널은 10분, 메뉴바와 대시보드는 30분이 지났을 때만 다시 묻는다.

### Changed
- **2.5.1에서 되돌린 setup-token 지원을 다시 추가** — 당시에는 이 토큰으로 대화형 세션을 시작할 수 없었다. Claude Code 2.1.358에서 대화형 실행과 응답을 확인했다. Remote Control은 이 토큰으로 쓸 수 없다.

### Fixed
- **사용량을 읽지 못한 계정이 메뉴바에 0%로 보이던 문제** — 값이 없으면 «확인 불가»로 보여 준다.

### Documentation
- `README.md`와 `README.ko.md`에 setup-token 계정의 등록, 전환, 사용량 표시 방식과 적용되지 않는 경우를 추가했다.

## [3.3.1] - 2026-12-28

### Fixed
- **`/login`으로 계정을 추가한 뒤 이전 계정이 만료되는 문제** — 저장된 계정의 토큰 갱신과 저장을 독립 프로세스에서 끝까지 실행한다. 훅 제한 시간이나 Ctrl+C로 갱신이 중간에 끊겨도 한 번만 쓸 수 있는 refresh token의 새 값을 잃지 않는다.
- **같은 토큰의 중복 갱신 방지** — `list`와 `switch`가 401을 받았을 때도 훅과 같은 잠금을 쓰고, 다른 프로세스가 이미 갱신했으면 저장된 새 토큰을 사용한다.

### Changed
- **계정 관리 스킬 12개의 모델 자동 호출 중지** — `list`와 `switch`를 뺀 스킬은 사용자가 슬래시 명령으로 직접 부를 때만 실행된다.

### Documentation
- `README.md`와 `README.ko.md`의 자동 토큰 갱신 설명에 중단되어도 새 토큰을 저장하는 동작을 추가했다.

## [3.3.0] - 2026-12-11

### Added
- **Claude Fable 주간 한도 표시** — `list`, `switch`(`as`), `check`가 사용량 응답의 모델별 주간 한도(Fable)를 현재·주간 사용량 아래 별도 행으로 보여 준다. 사용량 API가 429를 돌려줘 캐시를 쓸 때도 이 값을 유지한다.
- **팀 이름 변경 자동 반영** — `list`와 `switch`가 profile API로 현재 조직 이름을 함께 조회하고, 조직 UUID가 같으면 저장된 계정과 profile 파일의 팀 이름을 새 이름으로 갱신한다.

### Documentation
- `README.md`와 `README.ko.md`의 기능 목록과 사용 예시에 Fable 한도 행과 팀 이름 자동 반영을 추가했다.

## [3.2.1] - 2026-12-11

### Changed
- **AGY 조회 병렬화** — `list`와 `switch`(`as`) 진입 시 AGY 사용량 조회를 Claude 계정 조회와 동시에 시작하고, 크레딧을 출력하지 않는 `switch`에서는 `/credits` 호출을 생략해 전체 대기 시간을 약 4초 수준으로 단축했다.

### Documentation
- `README.md`와 `README.ko.md`에 AGY 사용량의 병렬 조회 동작을 반영했다.

## [3.2.0] - 2026-12-11

### Added
- **AGY 멀티 계정 저장·전환·삭제 전체 연결** — `account add`, `account switch`(`as`), `account remove`, `switch-provider`에 AGY(Antigravity)를 연결했다. macOS Keychain(`gemini` / `antigravity`)의 `go-keyring-base64:` 자격 증명을 `~/.gemini/antigravity-cli/accounts/` 스냅샷으로 저장·동기화(downgrade·심볼릭 링크 거부)하고, 전환 시 소유자 검증·readback 검증·실패 자동 롤백을 수행한다.

### Documentation
- `README.md`와 `README.ko.md`에 CLI 플러그인의 AGY 계정 저장·전환·삭제 지원을 반영했다.

## [3.1.1] - 2026-12-11

### Fixed
- **GitHub Actions macOS 릴리스 러너 전환** — `macos-14` 러너 이미지가 은퇴(2026-11-02)되어 `v3.1.0` 릴리스 워크플로가 `The configuration 'macos-14-arm64-us-default' is not supported`로 즉시 취소되었다. `.github/workflows/release.yml`의 macOS 빌드 러너를 `macos-15`로 전환하고 계약 테스트를 갱신했다.

### Documentation
- `README.md`와 `README.ko.md`의 GitHub Actions macOS 릴리스 러너 표기를 `macos-15`로 갱신했다.

## [3.1.0] - 2026-12-11

### Added
- **AGY(Antigravity) 사용량·크레딧 조회** — 플러그인 `list`(`/account:list`)에 AGY 섹션을 추가했다. `agy --print "/usage"`와 `"/credits"` JSON을 병렬 조회해 모델 그룹별 5시간·주간 사용률, 재설정까지 남은 시간, 잔여 크레딧을 allowlist 필드로만 표시한다.

### Documentation
- `README.md`와 `README.ko.md`에 CLI 플러그인 `/account:list`의 Antigravity(`agy`) 사용량·크레딧 조회 지원을 반영했다.

## [3.0.4] - 2026-09-10

### Fixed
- **macOS 앱 릴리스 빌드 복구** — `main.swift`의 호출 인자 trailing comma는 Swift 6.1+ 컴파일러만 받는 문법(SE-0439)이라, 릴리스 러너의 Swift 5.10에서 `unexpected ',' separator`로 v3.0.3 태그 워크플로가 실패했다. 쉼표를 제거하고 정적 회귀 테스트로 고정한다. Swift는 태그 워크플로에서만 컴파일되고 `test.yml`은 Ubuntu에서 Python만 돌리므로, 최신 로컬 툴체인에서는 이 실패를 재현할 수 없어 문법 검사로 대신한다.

### Documentation
- `README.md`와 `README.ko.md`의 Codex 스냅샷 설명을 실측 범위로 정정했다 — 이미 만료된 비활성 계정 스냅샷은 동기화로 되살아나지 않으며 해당 계정의 `codex login`이 필요하다.

## [3.0.3] - 2026-09-10

### Added
- **Grok 계정 상태** — `list`에 Grok 섹션을 추가하고, 403의 사유가 주간 한도 소진(`spending-limit`)인지 인증 실패(401)인지 구분해 표시한다. 재로그인이 소용없는 한도 소진을 인증 문제로 오진하지 않는다.

### Changed
- **라이브 전용 데이터** — 일반 실행은 `LIVE` 사용량만 표시하고, 읽지 못한 공급자는 예시로 보강하지 않고 가용하지 않음으로 표시한다. `DEMO` 예시는 `--demo-only` 캡처 모드에서만 쓴다.
- **공급자 화면 정리** — 공급자별 레이아웃과 원본 공식 아이콘을 정리했다.

### Fixed
- **Codex 계정 목록 크래시** — `/backend-api/codex/usage`가 `additional_rate_limits`·`rate_limit`을 `null`로 돌려주는 계정(예: Plus)에서 `account` 목록이 `TypeError: 'NoneType' object is not iterable`로 죽었다. 누락 키와 `null` 값을 모두 방어한다.
- **Codex 인증 스냅샷 드리프트** — Codex CLI가 `~/.codex/auth.json`을 갱신할 때 회전하는 refresh token이 저장 스냅샷에 반영되지 않아, 다른 계정으로 로그인하면 이전 계정이 만료 토큰에 묶여 `codex login`을 다시 요구했다. 목록·전환 진입 시 활성 auth를 소유 계정 스냅샷에 되쓰고, 더 최신 스냅샷의 downgrade와 심볼릭 링크 스냅샷은 거부한다.
- **Codex 첫 등록 게이트** — 계정 인덱스가 없는 새 머신에서 등록 메뉴 자체가 뜨지 않아 첫 Codex 계정을 저장할 수 없던 닭-달걀 구조를 열었다.
- **macOS 릴리스 빌드 실패 보존** — 빌드 실패가 파이프라인에서 삼켜지지 않도록 종료 코드를 보존한다.

### Documentation
- `README.md`와 `README.ko.md`에 Codex 인증 스냅샷 동기화 계약(회전 토큰 보존·downgrade 거부·심볼릭 링크 거부)을 기록하고, 라이브 전용 데이터 정책과 공급자 아이콘·상표 고지를 반영했다.

## [3.0.2] - 2026-08-17

### Changed
- **전체 화면 UX 정리** — 공급자 요약 카드를 누르면 해당 상세 탭으로 이동하고, 계정이 하나뿐인 공급자의 중복 계정 칩과 LIVE-only 상태의 `DEMO 0개` 문구를 숨긴다. 다중 계정 전환 칩과 실제 DEMO fallback 표시는 유지한다.

### Fixed
- **GitHub macOS 앱 빌드 호환성** — Swift 패키지 도구 버전을 `macos-14` 릴리스 러너의 Swift 5.10에 맞추고 정적 회귀 테스트로 고정해, 검증된 `Switchboard-macos.zip`이 Release 생성 전에 반드시 빌드되도록 한다.

### Documentation
- `README.md`와 `README.ko.md`에 GitHub 릴리스의 Swift 5.10 빌드 호환성 검증을 기록했다.

## [3.0.1] - 2026-08-17

### Changed
- **메뉴바 UI 단일화** — 배포 앱에서 프로토타입용 A/B/C 비교 컨트롤을 제거하고 공급자 집중 화면을 기본으로 사용한다. 왼쪽 `전체` 항목에서 Claude·Codex·Grok·Gemini 상태를 한 번에 확인한 뒤 공급자별 상세 화면으로 이동할 수 있다.

### Fixed
- **Python 3.8 릴리스 호환성** — Codex 사용량 테스트의 context 구문을 Python 3.8 호환 `ExitStack`으로 바꾸고, 로컬 릴리스 게이트도 지원 최소 버전의 전체 테스트를 강제해 CI와 동일한 실패를 태그 전에 차단한다.

### Documentation
- `README.md`, `README.ko.md`, `prototype/switchboard-menubar/README.md`에 단일 사이드바 UI와 Python 3.8 릴리스 검증을 기록하고, 개인정보 없는 최신 `전체` 화면 캡처를 반영했다.

## [3.0.0] - 2026-08-17

### Added
- **Switchboard macOS 메뉴바 앱** — Claude, Codex, Grok, Antigravity(`agy`)의 LIVE 사용량·초기화 시각·크레딧을 한 화면에서 비교하고 남은 한도로 계정을 추천한다. 개인정보 없는 데모 화면, 무광 앱 아이콘, 로컬 설치기와 `Switchboard-macos.zip` 릴리스 산출물을 포함한다.
- **검증 가능한 공급자 전환** — Claude와 Codex는 저장 credential의 실소유자와 전환 후 readback을 확인하고, Grok은 계정별 `GROK_HOME`으로 기존 세션을 건드리지 않는 새 Terminal 세션을 연다.

### Changed
- **AGY를 Gemini 단일 진실 소스로 사용** — 레거시 Gemini CLI 계정 파일을 버리고 `agy --print /usage`와 `/credits`의 읽기 전용 결과만 표시한다. AGY에 공식 계정 전환 명령이 없어 가짜 즉시 전환은 제공하지 않는다.
- **Switchboard 브랜드와 릴리스 계약 통일** — 프로젝트·문서·앱 표면을 Switchboard로 정리하고, 태그가 현재 `main`과 일치하며 기존 버전보다 높고 전체 테스트와 앱 서명을 통과한 경우에만 GitHub Release를 생성한다.

### Fixed
- **회전형 OAuth credential 보존 강화** — Claude/Codex 전환과 토큰 갱신을 원자 저장·소유권 검증·compare-and-swap rollback으로 보호해 동시 refresh/login의 최신 one-time refresh token을 덮어쓰지 않는다.
- **앱 설치 복구** — 새 앱 복사나 서명이 실패하면 불완전한 번들을 제거하고 기존 설치가 있으면 자동 복구한다.

### Documentation
- `README.md`와 `README.ko.md`에 Switchboard 설치법, 공급자별 LIVE/전환 범위, 개인정보 없는 앱 캡처, Grok 프로필과 AGY 제한을 추가했다.

## [2.5.10] - 2026-07-19

### Changed
- **Codex 계정 레이아웃을 Claude와 통일** — 이메일을 계정 헤더 아래의 별도 DIM 줄로 이동하고, reset suffix를 양수일 때만 CYAN 시계 아이콘과 총시간 `Hh Mm` 형식으로 표시한다.

## [2.5.9] - 2026-07-19

### Changed
- **Codex 사용량 의미를 Claude와 통일** — API의 `used_percent`를 그대로 12칸 막대와 `N%`로 표시하고 `남음` 문구를 제거한다. 사용량에 따른 색상 기준도 Claude 행과 동일하게 적용한다.

## [2.5.8] - 2026-07-19

### Changed
- **Codex 사용량 표시 간소화** — 사용량 막대를 Claude와 같은 12칸으로 맞추고, 별도 Spark 주간 한도 행은 숨긴다. 다른 추가 모델 한도는 기존대로 표시한다.

## [2.5.7] - 2026-07-19

### Fixed
- **`account`의 Codex 사용량·만료 표시 불일치 수정** — 현재 계정은 저장 당시 auth 사본 대신 Codex CLI가 갱신한 live `~/.codex/auth.json`을 사용한다. 이로써 사용량 행이 누락되고 정상 토큰이 `-Nd Nh 후 만료`로 표시되던 문제를 함께 해결한다.
- **Codex `/status`와 한도 의미 통일** — API의 사용률을 남은 비율로 변환하고, 5시간·일간·주간·월간·연간 윈도우를 공식 허용 범위로 판별하며, 남은 비율과 진행 막대 색을 일치시킨다.

### Added
- live/stale auth 분리, 음수 만료 방지, 한도 윈도우·남은 비율·막대 색을 검증하는 오프라인 회귀 테스트.

## [2.5.6] - 2026-07-10

### Fixed
- **shell rc 소유권 분리** — SessionStart가 `~/.zshrc`/`~/.bashrc`를 읽거나 수정하지 않고 plugin-owned runtime fragment만 atomic/idempotent하게 보장한다. installer는 exact source block을 먼저 확인하고 symlink, Git tracked rc, 불확실한 Git 환경에서는 기존 파일을 보존한 채 fail-closed한다.
- **릴리스 무결성 강화** — Python 3.8 호환성과 세 version metadata 정합성을 CI에 고정하고, single-branch marketplace clone에서도 explicit refspec, clean/equality gate, exact release SHA, no-ff main merge와 tag 순서를 검증한다.

### Added
- 실제 symlink/tracked rc/alternate Git index, fragment replace 실패, single-branch Git checkout partial failure를 재현하는 회귀 테스트.

## [2.5.5] - 2026-07-08

### Fixed
- **`CLAUDE_CONFIG_DIR`이 설정된 세션에서 hook/alias가 엉뚱한 Keychain을 참조하던 문제** — 이 플러그인의 계정 저장소(`~/.claude/accounts`)는 `CLAUDE_CONFIG_DIR`과 무관하게 항상 고정 경로인데(`config.py`), `keychain.py`의 Keychain 조회는 `CLAUDE_CONFIG_DIR`을 반영해 서비스명이 갈린다. 커스텀 config-dir로 실행되는 세션(예: 플러그인 로드를 줄이려는 프로필 전환 스크립트)에서 SessionStart/PromptSubmit hook이 돌면, 공유 저장소에 그 프로필 전용(별도) Keychain의 토큰이 쓰여 계정이 뒤섞이는 원인이 됐다.
  - `hooks-handlers/session-start.sh` / `prompt-submit.sh`: `account_manager.py` 호출 전 `CLAUDE_CONFIG_DIR`을 명시적으로 unset
  - 터미널 alias(`_account_mgr_run`, `account`/`account-switch`/`account-list`) 생성 블록도 동일하게 unset 하도록 갱신, 마커 버전 v2 → v3 (기존 v1/v2 설치는 세션 시작 시 자동 마이그레이션, 사용자 설정 앞뒤 내용 보존)
  - `tests/test_hooks_shell.sh` 추가 — hook의 unset 동작 + v2→v3 자동 교체 + idempotency 회귀 테스트 (bash, 12케이스)

## [2.5.4] - 2026-07-08

### Fixed
- **credential 교차 오염 수정** — switch나 `/login` 직후 `~/.claude.json`(oauthAccount)과 Keychain이 잠깐 어긋나는 desync 윈도우에, hook이 Keychain의 새 계정 토큰을 이전 계정 슬롯에 저장하던 문제 (2026-07-08 실사고: gmail 토큰이 soop 슬롯에 저장되어 두 계정이 동일 사용량으로 표시됨)
  - `owner.py` 신설: `/api/oauth/profile`로 토큰 실소유 계정(uuid/email/org)을 확인, 토큰 해시 키로 캐시 (신규 토큰당 API 1회)
  - Keychain credential을 슬롯 파일에 쓰는 5개 경로 전부에 소유자 검증 가드 추가: `cmd_refresh_all`(현재 계정 저장), `cmd_refresh_expiring`(Keychain→파일 동기화), `_auto_migrate`(credential 복구), `cmd_add`(토큰만 갱신 + 신규 저장), `cmd_auto_add`
  - 소유자 불일치 또는 확인 불가 시 저장을 스킵하고 로그/메시지 출력 (fail-closed — 다음 hook에서 자동 재시도)
  - 동일 이메일이 여러 org에 속한 경우 org uuid까지 비교하여 org 단위 슬롯 구분 유지
- **Max20 계정이 `Max5`로 표시되던 문제** — `_fetch_usage_from_api`의 planName 계산이 `subscriptionType: "max"`(숫자 없음)일 때 rateLimitTier를 무시하고 무조건 Max5로 표기. `detect_plan_from_credential`과 동일하게 rateLimitTier로 세분화
- **계정 삭제 감사 로그 부재** — `account remove`가 실행돼도 누가/언제/어떤 상태의 계정을 지웠는지 기록이 없어 사후 추적이 불가능했음 (2026-07-08: `dlwlgns1240_soop` 계정 항목이 원인 불명으로 두 차례 삭제됨). 삭제 확정 직후 계정 식별자·이메일·조직·credential 실존 여부·actor 컨텍스트(대화형 여부, 부모 프로세스 id, 세션 id)를 `token-refresh.log`에 WARN으로 기록 (Claude/Codex 삭제 경로 모두)

### Added
- `tests/test_owner_guard.py` — 소유자 검증 단위 테스트 + 교차 오염 시나리오 회귀 테스트 (오프라인, 전부 mock)
- `tests/test_remove_audit.py` — 계정 삭제 감사 로깅 회귀 테스트 (반쪽 상태 삭제 시나리오 포함)
- cc-fleet single-owner refresh (`_cc_fleet_accounts`) — 이전 릴리즈 이후 설치 캐시에만 존재하던 핫패치를 git 이력에 포팅 (컨테이너가 refresh owner로 lease 중인 계정은 mac 쪽 자동 토큰 회전을 skip해 회전 충돌 방지)

## [2.5.3] - 2026-05-31

### Fixed
- **Codex 사용량(`남은 %`) 미표시 수정** — `fetch_codex_usage`의 `/backend-api/codex/usage` 호출이 `403 Forbidden`으로 차단되어 `list` / `switch` UI에 사용량이 안 뜨던 문제. OpenAI WAF가 `originator` 헤더 없는 요청을 봇으로 간주해 차단함이 원인. codex CLI와 동일하게 `originator: codex_cli_rs` 헤더를 추가해 통과.

## [2.5.2] - 2026-05-31

### Fixed
- **Codex 토큰 만료 오표시 수정** — `account switch` / `list` UI에서 정상 작동하는 Codex 계정이 `⚠만료`로 잘못 표시되던 문제. `get_codex_token_status`가 저장된 사본(`accounts/auth_{id}.json`)의 오래된 `last_refresh` + 240h 고정 윈도우를 기준으로 판정해, Codex CLI가 실제로는 토큰을 갱신했는데도 만료로 표시되던 괴리.
  - 현재 활성 계정이면 `~/.codex/auth.json`(Codex CLI가 자동 갱신)을 기준으로 판정
  - 임의의 240h 윈도우 대신 access_token JWT의 실제 `exp`를 사용 (exp 없으면 기존 `last_refresh + 240h`로 폴백)

## [2.5.1] - 2026-05-13

### Removed
- **v2.5.0의 Long-lived OAuth token 지원 전면 revert** — `claude setup-token`이 발급하는 토큰은 `user:inference` scope만 가지고 `user:sessions:claude_code` scope가 없어 **인터랙티브 Claude Code 세션을 시작할 수 없음** (Anthropic 정책상 제한). 등록·switch는 가능하지만 활성화 시 "Not logged in" 표시되어 실용성 없음.
- 제거된 항목:
  - `/account:add`의 Long-lived 분기, `cmd_add_long_lived` 함수
  - `/account:export-token` 명령
  - `/account:switch --shell-export` 플래그, `build_shell_export_lines` 함수
  - `list` / `switch` UI의 `[CI]` 배지 + D-day 표시
  - SessionStart hook의 long-lived 만료 임박 경고
  - `refresh-all` / `refresh-expiring` / `check`의 long-lived skip 분기
  - zsh wrapper v4 → v2 (Codex 시점 기본)
  - `claude_account_manager/long_lived.py`, `commands/export_token_cmd.py`, 관련 테스트 5개

### Note
CI/스크립트 환경에서 `claude -p "..."` 같은 비인터랙티브 호출이 필요하면 그대로 `CLAUDE_CODE_OAUTH_TOKEN` 환경변수를 export하여 사용 가능 (이 플러그인 외부에서 직접 관리).

## [2.5.0] - 2026-05-13

### Added
- **Long-lived OAuth token 지원** — `claude setup-token`이 발급하는 1년 유효 토큰을 일반 계정과 동일하게 등록·전환·관리
  - `/account:add` 진입 시 `[2] Long-lived 토큰 등록` 선택지 추가
  - `/account:export-token <id>` 명령 신설 — `export CLAUDE_CODE_OAUTH_TOKEN='...'` stdout 출력
  - `/account:switch --shell-export` 플래그 — long-lived 활성화 시 env 라인 자동 emit, 일반 OAuth로 복귀 시 `unset` 라인 emit
  - `list` / `switch` UI에 `[CI]` 배지 + D-day 만료 표시 (inference-only scope라 usage API skip)
  - SessionStart hook이 D-7 이내 만료 임박 long-lived 토큰 stderr 경고
  - `refresh-all` / `refresh-expiring` / `check`가 `tokenType=="long-lived"` 계정 자동 skip
- zsh wrapper v4 — `account switch <id>` 와 `account-switch <id>` 둘 다 `CLAUDE_CODE_OAUTH_TOKEN` env 자동 동기화 (분기 로직을 `_account_mgr_run` 한 곳으로 통합)

### Fixed
- `switch --shell-export`가 동일 계정 재선택 시에도 env 라인 출력 (새 셸 첫 활성화 시 env 동기화 보장)
- `switch` 대화형 선택 UI가 long-lived 토큰으로 `/api/oauth/usage` 호출하여 INVALID 표시되던 회귀

### Documentation
- README.md / README.ko.md에 "Long-lived OAuth Token (CI/Scripts)" 섹션 추가
- `docs/superpowers/specs/` 및 `docs/superpowers/plans/` 에 설계·구현 문서 보관
- `scripts/poc_long_lived.sh` POC 검증 스크립트

## [0.1.0] - 2026-02-01

### What's changed

**Added**
- UserPromptSubmit hook으로 만료 임박(1시간 이내) 토큰 자동 갱신
- 세션 중간에 토큰 만료 방지 기능

**Fixed**
- README Mermaid 다이어그램 렌더링 오류 수정

**Improved**
- Claude 세션 내 설치 방법 안내 추가
- CLAUDE.md에 OAuth 상세 정보 추가

### Commits

```
03676cf fix: Mermaid syntax error and add session install guide
```

### Full Changelog

https://github.com/lee-ji-hoon/claude-multi-account-manager/compare/v0.0.1...v0.1.0

---

## [0.0.1] - 2026-02-01

### What's changed

**Added**
- Initial release of Claude Code multi-account manager plugin
- Multiple account management without logout (`/account:add`, `/account:switch`, `/account:remove`)
- Real-time usage monitoring with visual progress bars
- Automatic token refresh for all accounts on session start
- Plan auto-detection (Free / Pro / Team / Max5 / Max20)
- SessionStart hook for automatic account registration
- macOS Keychain integration for secure token storage

**Technical Details**
- OAuth token refresh via `platform.claude.com/v1/oauth/token`
- Refresh token rotation (single-use tokens)
- Token validity: 8 hours (28800 seconds)

### Commits

```
b360843 feat: Initial release - Claude Code multi-account manager plugin
deef16d fix: Correct SessionStart hook configuration format
6121cff docs: Update installation to plugin-based approach
eb40c43 docs: Add marketplace installation method
404c682 refactor: Simplify command structure and add marketplace support
03c0a04 feat: Always refresh all account tokens on session start
efad03b fix: Use correct OAuth endpoint for token refresh
e8dd30c docs: Add architecture documentation with diagrams
092bb67 docs: Add both dialog and terminal installation methods
2c4c8a4 docs: Update README with new command structure
b96b08b docs: Simplify README with Mermaid diagram
```

### Full Changelog

https://github.com/lee-ji-hoon/claude-multi-account-manager/commits/main
