//! cc-fleet 이 빌려 간 계정. 빌려 간 동안 그 계정의 토큰은 컨테이너만 갱신한다.

use std::path::Path;

pub(crate) fn leased_accounts(home: &Path) -> Vec<String> {
    let Ok(entries) = std::fs::read_dir(home.join("cc-fleet/lease")) else {
        return Vec::new();
    };
    entries
        .filter_map(|entry| entry.ok()?.file_name().into_string().ok())
        .filter(|name| !name.starts_with('.'))
        .filter_map(|name| name.strip_suffix(".lock").map(str::to_string))
        .collect()
}
