use std::cell::Cell;

use super::{NeedsPython, Outside, check};
use crate::json::{self, Value};
use crate::local_time::Now;

const NOW_MS: i64 = 1_800_000_000_000;
const MINUTE: i64 = 60_000;
const START: &str = "--- PromptSubmit: cmd_refresh_expiring 시작 (기준: 1시간) ---";
const END: &str = "cmd_refresh_expiring: 만료 임박 계정 없음";

/// a 는 지금 로그인한 계정, b 는 저장만 된 계정이다. 시각은 지금부터 남은 분이고 None 이면 파일이 없다.
struct Case {
    index: String,
    login: Option<&'static str>,
    leased: Vec<String>,
    a_file: Option<i64>,
    a_keychain: Option<i64>,
    b_file: Option<i64>,
    keychain_reads: Cell<usize>,
}

const A: &str = r#"{"id": "a", "email": "a@example.com", "organizationUuid": "org", "credentialFile": "a.json"}"#;
const B: &str = r#"{"id": "b", "email": "b@example.com", "credentialFile": "b.json"}"#;

impl Case {
    fn new() -> Case {
        Case {
            index: accounts(&[A, B]),
            login: Some(r#"{"emailAddress": "a@example.com", "organizationUuid": "org"}"#),
            leased: Vec::new(),
            a_file: Some(300),
            a_keychain: Some(300),
            b_file: Some(300),
            keychain_reads: Cell::new(0),
        }
    }

    fn check(&self) -> Result<Vec<String>, NeedsPython> {
        let login = self.login.map(value);
        let now = Now {
            epoch_ms: NOW_MS as f64,
            iso: "2027-01-15T17:00:00.000001".to_string(),
        };
        let outside = Outside {
            leased: &self.leased,
            credential: &|file_name| {
                Ok(if file_name == "a.json" {
                    self.a_file
                } else {
                    self.b_file
                }
                .map(credential))
            },
            keychain_login: &|| {
                self.keychain_reads.set(self.keychain_reads.get() + 1);
                Ok(self.a_keychain.map(credential))
            },
        };
        check(&value(&self.index), login.as_ref(), &now, &outside)
    }

    fn assert_skips(&self, expected: &[&str]) {
        let lines: Vec<&str> = [&[START], expected, &[END]].concat();
        assert_eq!(
            self.check().as_deref(),
            Ok(&lines
                .iter()
                .map(|line| line.to_string())
                .collect::<Vec<_>>()[..])
        );
    }
}

fn value(text: &str) -> Value {
    json::parse(text).unwrap()
}

fn accounts(entries: &[&str]) -> String {
    format!(r#"{{"version": 1, "accounts": [{}]}}"#, entries.join(", "))
}

fn credential(minutes_left: i64) -> Value {
    value(&format!(
        r#"{{"claudeAiOauth": {{"accessToken": "FAKE", "expiresAt": {}}}}}"#,
        NOW_MS + minutes_left * MINUTE
    ))
}

#[test]
fn nothing_to_do_is_finished_here_and_reads_the_keychain_once() {
    let case = Case::new();
    case.assert_skips(&[]);
    assert_eq!(case.keychain_reads.get(), 1);
}

#[test]
fn stored_token_is_handed_over_only_in_its_last_hour() {
    for (minutes_left, is_handed_over) in
        [(61, false), (60, false), (59, true), (6, true), (5, true)]
    {
        let case = Case {
            b_file: Some(minutes_left),
            ..Case::new()
        };
        assert_eq!(
            case.check().is_err(),
            is_handed_over,
            "{minutes_left}분 남음"
        );
        assert_eq!(
            case.keychain_reads.get(),
            usize::from(!is_handed_over),
            "넘길 때는 Keychain 을 읽지 않는다"
        );
    }
    Case {
        b_file: Some(4),
        ..Case::new()
    }
    .assert_skips(&["[b] 이미 만료된 토큰 → PromptSubmit에서 스킵 (SessionStart 담당)"]);
    Case {
        b_file: None,
        ..Case::new()
    }
    .assert_skips(&[]);
}

#[test]
fn soft_blocked_account_waits_until_its_time_comes() {
    let blocked = |until: &str| {
        let block =
            format!(r#", "refreshSoftBlock": {{"until": "{until}", "reason": "invalid_grant"}}}}"#);
        Case {
            index: accounts(&[A, &B.replace('}', &block)]),
            b_file: Some(30),
            ..Case::new()
        }
    };
    for later in [
        "2027-01-15T17:00:00.000002",
        "2027-01-15T17:00:01",
        "2099-01-01T00:00:00",
    ] {
        blocked(later).assert_skips(&["[b] soft-block 활성 → PromptSubmit에서 스킵"]);
    }
    for over in [
        "2027-01-15T17:00:00.000001",
        "2027-01-15T17:00:00",
        "2026-12-31T23:59:59.999999",
        "2099-01-01",
        "내일",
    ] {
        assert_eq!(blocked(over).check(), Err(NeedsPython), "{over}");
    }
}

#[test]
fn newer_keychain_token_is_handed_over_because_its_owner_must_be_checked() {
    for (a_keychain, a_file, is_handed_over) in [
        (Some(300), Some(299), true),
        (Some(299), Some(300), false),
        (Some(300), None, true),
        (None, Some(300), false),
        (None, None, false),
    ] {
        let case = Case {
            a_keychain,
            a_file,
            ..Case::new()
        };
        assert_eq!(
            case.check().is_err(),
            is_handed_over,
            "Keychain {a_keychain:?}, 파일 {a_file:?}"
        );
    }
}

#[test]
fn leased_current_account_is_left_to_its_container() {
    let case = Case {
        leased: vec!["a".to_string()],
        a_file: None,
        ..Case::new()
    };
    case.assert_skips(&["[a] cc-fleet 전용 → current Keychain 동기화 skip (single-owner)"]);
    assert_eq!(case.keychain_reads.get(), 0);
}

#[test]
fn current_account_is_matched_by_email_and_organization() {
    let expiring = |index: String, login| {
        Case {
            index,
            login,
            a_file: Some(30),
            ..Case::new()
        }
        .check()
        .is_err()
    };
    let same = Some(r#"{"emailAddress": "a@example.com", "organizationUuid": "org"}"#);
    let other_organization =
        Some(r#"{"emailAddress": "a@example.com", "organizationUuid": "other"}"#);
    let personal = Some(r#"{"emailAddress": "a@example.com"}"#);
    assert!(
        expiring(accounts(&[A]), other_organization),
        "다른 조직이면 저장된 계정으로 본다"
    );
    assert!(expiring(accounts(&[A]), personal));
    assert!(
        expiring(accounts(&[A]), None),
        "로그아웃 상태에서는 모두 저장된 계정이다"
    );
    let same_login = Case {
        index: accounts(&[A]),
        login: same,
        a_file: Some(30),
        a_keychain: Some(30),
        ..Case::new()
    };
    same_login.assert_skips(&[]);
}

#[test]
fn setup_token_account_is_never_the_current_account() {
    let setup = r#"{"id": "s", "authType": "setup-token", "email": ""}"#;
    let case = Case {
        index: accounts(&[setup]),
        login: Some("{\"displayName\": \"x\"}"),
        ..Case::new()
    };
    case.assert_skips(&[]);
    assert_eq!(case.keychain_reads.get(), 0);
}

#[test]
fn empty_list_leaves_no_log() {
    assert_eq!(
        Case {
            index: accounts(&[]),
            ..Case::new()
        }
        .check(),
        Ok(Vec::new())
    );
}

#[test]
fn unfamiliar_shapes_are_handed_over() {
    for index in [
        "[]",
        "{}",
        r#"{"accounts": {}}"#,
        r#"{"accounts": [1]}"#,
        r#"{"accounts": [{"email": 1}]}"#,
    ] {
        assert_eq!(
            Case {
                index: index.to_string(),
                ..Case::new()
            }
            .check(),
            Err(NeedsPython),
            "{index}"
        );
    }
    let nameless = accounts(&[r#"{"email": "b@example.com", "credentialFile": "b.json"}"#]);
    assert_eq!(
        Case {
            index: nameless,
            b_file: Some(1),
            ..Case::new()
        }
        .check(),
        Err(NeedsPython)
    );
}
