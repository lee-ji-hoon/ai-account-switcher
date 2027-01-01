//! 실행 파일이 말하는 판이 플러그인의 판과 같은지 본다.

use std::process::Command;

#[test]
fn version_is_the_plugin_version() {
    let manifest = include_str!("../../.claude-plugin/plugin.json");
    let output = Command::new(env!("CARGO_BIN_EXE_switchboard"))
        .arg("--version")
        .output()
        .unwrap();
    let version = String::from_utf8(output.stdout)
        .unwrap()
        .trim()
        .replace("switchboard ", "");
    assert!(
        manifest.contains(&format!("\"version\": \"{version}\"")),
        "{version}"
    );
}
