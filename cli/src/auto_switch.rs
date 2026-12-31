//! 자동 전환이 켜져 있는지와, 전환했다는 알림 한 번.

use std::fs;
use std::io::{self, Write};
use std::path::Path;

pub(crate) fn is_enabled(accounts: &Path) -> bool {
    fs::read(accounts.join("auto-switch.json"))
        .is_ok_and(|settings| says_enabled(&String::from_utf8_lossy(&settings)))
}

fn says_enabled(settings: &str) -> bool {
    settings.split("\"enabled\"").skip(1).any(|rest| {
        rest.trim_ascii_start()
            .strip_prefix(':')
            .is_some_and(|value| value.trim_ascii_start().starts_with("true"))
    })
}

/// 남은 알림이 있으면 출력하고 지운다. 출력했으면 true 이고, 그 뒤로는 아무것도 출력하면 안 된다.
/// 출력이 JSON 하나뿐이어야 Claude Code 가 사용자에게 보인다.
pub(crate) fn announce(accounts: &Path) -> bool {
    let notice = accounts.join(".auto-switch-notice.json");
    let mine = accounts.join(format!(".auto-switch-notice.json.{}", std::process::id()));
    // 여러 세션이 함께 들어와도 파일 이름을 바꾼 하나만 알린다.
    if !notice.is_file() || fs::rename(&notice, &mine).is_err() {
        return false;
    }
    if let Ok(text) = fs::read(&mine) {
        let _ = io::stdout().write_all(&text);
    }
    let _ = fs::remove_file(&mine);
    true
}

#[cfg(test)]
mod tests {
    use super::says_enabled;

    #[test]
    fn enabled_is_found_the_way_the_shell_hook_finds_it() {
        for on in [
            "{\"enabled\": true}",
            "{\n  \"enabled\" :true\n}",
            "{\"enabled\"\n:\ttrue, \"fiveHour\": 90}",
        ] {
            assert!(says_enabled(on), "{on}");
        }
        for off in [
            "",
            "{",
            "{\"enabled\": false}",
            "{\"enabled\": \"true\"}",
            "{\"isenabled\": true}",
            "{\"enabled\" true}",
        ] {
            assert!(!says_enabled(off), "{off}");
        }
    }
}
