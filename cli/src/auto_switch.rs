//! 자동 전환이 켜져 있는지.

use std::fs;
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
