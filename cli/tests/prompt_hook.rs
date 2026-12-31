//! 메시지 훅을 Claude Code 가 부르는 모양 그대로 부른다. `security` 와 `python3` 는 가짜다.

use std::cell::Cell;
use std::fs::{self, DirEntry, Permissions};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const HOOK: &str = include_str!("../../hooks-handlers/prompt-submit.sh");
const LOGIN: &str =
    r#"{"oauthAccount": {"emailAddress": "a@example.com"}, "모르는 칸": {"b": 1.50, "a": 2}}"#;
const INDEX: &str = r#"{"accounts": [
  {"id": "a", "email": "a@example.com", "credentialFile": "a.json"},
  {"id": "b", "email": "b@example.com", "credentialFile": "b.json"}]}"#;
const FAKE_SECURITY: &str = r#"#!/bin/sh
echo "security $*" >>"$HOME/calls"
[ -f "$HOME/keychain" ] || exit 44
cat "$HOME/keychain"
"#;
/// 갱신은 HOME 의 on-refresh 를 이어서 실행한다. 판정은 시험이 끝나 HOME 이 지워질 때까지 끝나지 않는다.
const FAKE_PYTHON: &str = r#"#!/bin/sh
echo "python3 ${1##*/} $2 $3 config=${CLAUDE_CONFIG_DIR-none}" >>"$HOME/calls"
echo "stdout of $2"
[ "$2" = refresh-expiring ] && [ -f "$HOME/on-refresh" ] && . "$HOME/on-refresh"
turns=0
while [ "$2" = auto-run ] && [ -d "$HOME" ] && [ $turns -lt 400 ]; do sleep 0.05; turns=$((turns + 1)); done
"#;

struct Mac {
    root: PathBuf,
    last_hook: Cell<u32>,
}

impl Drop for Mac {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

impl Mac {
    /// 계정 둘이 저장되어 있고 두 토큰 모두 다섯 시간 남은 맥.
    fn new() -> Mac {
        static COUNT: AtomicU32 = AtomicU32::new(0);
        let name = format!(
            "switchboard-hook-{}-{}",
            std::process::id(),
            COUNT.fetch_add(1, Ordering::Relaxed)
        );
        let mac = Mac {
            root: std::env::temp_dir().join(name),
            last_hook: Cell::new(0),
        };
        let fresh = credential(300);
        mac.write("home/.claude.json", LOGIN);
        mac.write("home/.claude/accounts/index.json", INDEX);
        mac.write("home/.claude/accounts/a.json", &fresh);
        mac.write("home/.claude/accounts/b.json", &fresh);
        mac.write("home/keychain", &fresh);
        mac.write("plugin/hooks-handlers/prompt-submit.sh", HOOK);
        mac.write_program("fake/security", FAKE_SECURITY.as_bytes());
        mac.write_program("fake/python3", FAKE_PYTHON.as_bytes());
        mac.write_program(
            "plugin/bin/switchboard",
            &fs::read(env!("CARGO_BIN_EXE_switchboard")).unwrap(),
        );
        mac
    }

    fn write(&self, name: &str, text: &str) {
        let path = self.root.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    fn write_program(&self, name: &str, bytes: &[u8]) {
        self.write(name, "");
        fs::write(self.root.join(name), bytes).unwrap();
        fs::set_permissions(self.root.join(name), Permissions::from_mode(0o755)).unwrap();
    }

    fn accounts(&self) -> PathBuf {
        self.root.join("home/.claude/accounts")
    }

    fn start(&self, config_dir: Option<&str>) -> Child {
        let mut hook = Command::new("bash");
        hook.arg(self.root.join("plugin/hooks-handlers/prompt-submit.sh"))
            .env_clear()
            .env("HOME", self.root.join("home"))
            .env("USER", "tester")
            .env(
                "PATH",
                format!("{}:/usr/bin:/bin", self.root.join("fake").display()),
            )
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .process_group(0);
        if let Some(folder) = config_dir {
            hook.env("CLAUDE_CONFIG_DIR", folder);
        }
        let hook = hook.spawn().unwrap();
        self.last_hook.set(hook.id());
        hook
    }

    /// 훅이 출력한 것. 훅은 언제나 성공으로 끝나고 stderr 에 아무것도 쓰지 않아야 한다.
    fn prompt(&self, config_dir: Option<&str>) -> String {
        finish(self.start(config_dir))
    }

    fn notices_left(&self) -> usize {
        let is_notice = |entry: &DirEntry| {
            let name = entry.file_name();
            name.to_string_lossy().starts_with(".auto-switch-notice")
        };
        let entries = fs::read_dir(self.accounts()).unwrap();
        entries.map(Result::unwrap).filter(is_notice).count()
    }

    /// 마지막 훅이 끝난 뒤에도 그 훅이 띄운 프로세스가 남아 있는지.
    fn is_judging(&self) -> bool {
        self.signal_last_hook("-0")
    }

    /// 마지막 훅과 그 훅이 띄운 프로세스 모두에 신호를 보낸다. 하나도 없으면 false.
    fn signal_last_hook(&self, signal: &str) -> bool {
        Command::new("/bin/kill")
            .args([signal, "--", &format!("-{}", self.last_hook.get())])
            .stderr(Stdio::null())
            .status()
            .unwrap()
            .success()
    }

    /// 훅이 부른 명령. count 개가 될 때까지 기다리고, 읽은 뒤 비운다.
    fn calls(&self, count: usize) -> Vec<String> {
        let path = self.root.join("home/calls");
        let deadline = Instant::now() + Duration::from_secs(20);
        loop {
            let calls: Vec<String> = read(&path).lines().map(str::to_string).collect();
            if calls.len() >= count || Instant::now() > deadline {
                let _ = fs::remove_file(&path);
                return calls;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    fn log(&self) -> String {
        read(&self.accounts().join("logs/token-refresh.log"))
    }
}

fn finish(hook: Child) -> String {
    let output = hook.wait_with_output().unwrap();
    assert_eq!(
        (
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).as_ref()
        ),
        (Some(0), "")
    );
    String::from_utf8(output.stdout).unwrap()
}

fn read(path: &Path) -> String {
    fs::read_to_string(path).unwrap_or_default()
}

fn credential(minutes_left: u128) -> String {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
    let expires_at = now.as_millis() + minutes_left * 60_000;
    format!(r#"{{"claudeAiOauth": {{"accessToken": "FAKE-ACCESS", "expiresAt": {expires_at}}}}}"#)
}

const SECURITY: &str = "security find-generic-password -s Claude Code-credentials -a tester -w";
const REFRESH: &str = "python3 account_manager.py refresh-expiring 1 config=none";
const AUTO_RUN: &str = "python3 account_manager.py auto-run  config=none";
const NOTICE_FILE: &str = "home/.claude/accounts/.auto-switch-notice.json";
const NOTICE: &str = r#"{"systemMessage": "자동 전환: a → b"}"#;

#[test]
fn quiet_prompt_ends_without_python_and_changes_only_the_log() {
    let mac = Mac::new();
    mac.write(
        "home/.claude/accounts/auto-switch.json",
        r#"{"enabled": false}"#,
    );
    assert_eq!(mac.prompt(None), "");
    assert!(!mac.is_judging());
    assert_eq!(mac.calls(1), [SECURITY]);
    let messages: Vec<String> = mac
        .log()
        .lines()
        .map(|line| line[22..].to_string())
        .collect();
    assert_eq!(
        messages,
        [
            "INFO  --- PromptSubmit: cmd_refresh_expiring 시작 (기준: 1시간) ---",
            "INFO  cmd_refresh_expiring: 만료 임박 계정 없음",
        ]
    );
    assert_eq!(read(&mac.root.join("home/.claude.json")), LOGIN);
    assert_eq!(read(&mac.accounts().join("index.json")), INDEX);
    assert!(!mac.log().contains("FAKE-ACCESS"));
    let log = fs::metadata(mac.accounts().join("logs/token-refresh.log")).unwrap();
    assert_eq!(log.permissions().mode() & 0o777, 0o600);
}

#[test]
fn expiring_token_is_left_to_python_and_its_output_reaches_claude() {
    let mac = Mac::new();
    mac.write("home/.claude/accounts/b.json", &credential(30));
    assert_eq!(
        mac.prompt(Some("/tmp/isolated")),
        "stdout of refresh-expiring\n"
    );
    assert_eq!(mac.calls(1), [REFRESH]);
    assert_eq!(mac.log(), "");
}

#[test]
fn hook_returns_while_the_judgement_is_still_running() {
    let mac = Mac::new();
    mac.write(
        "home/.claude/accounts/auto-switch.json",
        r#"{"enabled": true}"#,
    );
    assert_eq!(mac.prompt(None), "");
    assert!(mac.is_judging());
    assert_eq!(mac.calls(2), [SECURITY, AUTO_RUN]);
}

#[test]
fn switch_is_announced_once_as_the_only_output() {
    let mac = Mac::new();
    mac.write(NOTICE_FILE, NOTICE);
    mac.write(
        "home/.claude/accounts/auto-switch.json",
        r#"{"enabled": true}"#,
    );
    mac.write("home/.claude/accounts/b.json", &credential(30));
    assert_eq!(
        mac.prompt(Some("/tmp/isolated")),
        "stdout of refresh-expiring\n",
        "격리된 세션은 알리지 않는다"
    );
    assert!(!mac.is_judging(), "격리된 세션은 판정하지 않는다");
    assert_eq!(mac.calls(1), [REFRESH]);
    assert_eq!(mac.prompt(None), NOTICE);
    assert!(mac.is_judging(), "알린 훅도 판정을 기다리지 않는다");
    assert_eq!(mac.calls(2), [REFRESH, AUTO_RUN]);
    assert!(mac.log().contains("stdout of refresh-expiring"));
    assert_eq!(mac.prompt(None), "stdout of refresh-expiring\n");
    assert_eq!(mac.notices_left(), 0);
}

#[test]
fn switch_is_still_announced_when_the_program_dies_during_a_refresh() {
    let mac = Mac::new();
    mac.write("home/.claude/accounts/b.json", &credential(30));
    mac.write(NOTICE_FILE, NOTICE);
    mac.write("home/on-refresh", r#"rm "$HOME/on-refresh"; kill -9 $PPID"#);
    assert_eq!(mac.prompt(None), NOTICE);
    assert_eq!(mac.calls(2), [REFRESH, REFRESH]);
    assert_eq!(mac.notices_left(), 0);
}

#[test]
fn next_prompt_announces_a_switch_when_the_whole_hook_was_killed_during_a_refresh() {
    let mac = Mac::new();
    mac.write("home/.claude/accounts/b.json", &credential(30));
    mac.write(NOTICE_FILE, NOTICE);
    mac.write("home/on-refresh", "sleep 20");
    let hook = mac.start(None);
    assert_eq!(mac.calls(1), [REFRESH]);
    assert!(mac.signal_last_hook("-9"));
    assert_eq!(hook.wait_with_output().unwrap().stdout, b"");

    mac.write("home/on-refresh", "");
    assert_eq!(mac.prompt(None), NOTICE);
    assert_eq!(mac.notices_left(), 0);
}

#[test]
fn overlapping_prompts_announce_a_switch_once() {
    let mac = Mac::new();
    mac.write("home/.claude/accounts/b.json", &credential(30));
    mac.write(NOTICE_FILE, NOTICE);
    mac.write(
        "home/on-refresh",
        "while [ \"$(grep -c refresh-expiring \"$HOME/calls\")\" -lt 3 ]; do sleep 0.02; done",
    );
    let hooks: Vec<Child> = (0..3).map(|_| mac.start(None)).collect();
    let mut outputs: Vec<String> = hooks.into_iter().map(finish).collect();
    outputs.sort();
    assert_eq!(outputs, ["", "", NOTICE]);
    assert_eq!(mac.notices_left(), 0);
}

#[test]
fn log_is_moved_aside_only_after_it_grows_past_its_limit() {
    const LIMIT: usize = 512 * 1024;
    for (size, lines_moved, lines_left) in [
        (LIMIT - 1000, None, 2),
        (LIMIT, Some(1), 1),
        (LIMIT + 1, Some(0), 2),
    ] {
        let mac = Mac::new();
        let log = "home/.claude/accounts/logs/token-refresh.log";
        mac.write(log, &"x".repeat(size));
        mac.prompt(None);
        let moved = mac.root.join(format!("{log}.1"));
        let count = |text: &str| text.matches("INFO").count();
        assert_eq!(
            moved.exists().then(|| count(&read(&moved))),
            lines_moved,
            "{size}"
        );
        assert_eq!(count(&mac.log()), lines_left, "{size}");
        assert_eq!(
            fs::metadata(mac.root.join(log))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o600
        );
    }
}

#[test]
fn account_leased_to_a_container_is_not_read_from_the_keychain() {
    let mac = Mac::new();
    mac.write("home/.claude/accounts/a.json", &credential(200));
    mac.write("home/cc-fleet/lease/a.lock", "");
    assert_eq!(mac.prompt(None), "");
    assert_eq!(mac.calls(0), [""; 0]);
    assert!(mac.log().contains("[a] cc-fleet 전용"));
}

#[test]
fn every_account_is_a_stored_one_while_logged_out() {
    let mac = Mac::new();
    mac.write("home/.claude.json", r#"{"oauthAccount": {}}"#);
    let nameless = r#"{"accounts": [{"id": "a", "email": "", "credentialFile": "a.json"}]}"#;
    mac.write("home/.claude/accounts/index.json", nameless);
    mac.write("home/.claude/accounts/a.json", &credential(30));
    mac.prompt(None);
    assert_eq!(mac.calls(1), [REFRESH]);
}
