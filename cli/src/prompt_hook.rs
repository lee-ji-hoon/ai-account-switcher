//! 사용자가 메시지를 보낼 때마다 하는 일: 전환 알림, 토큰 확인, 자동 전환 판정 시작.

mod decide;

use std::env;
use std::path::{Path, PathBuf};

use crate::account_store::AccountStore;
use crate::auto_switch;
use crate::cc_fleet;
use crate::keychain;
use crate::local_time;
use crate::log_file::LogFile;
use crate::old_python::{NeedsPython, OldPython};

pub(crate) fn run() -> Result<(), String> {
    let home = env::var_os("HOME")
        .filter(|home| !home.is_empty())
        .map(PathBuf::from)
        .ok_or("HOME 이 없다")?;
    let old_python = OldPython::beside_this_program()?;
    let store = AccountStore::new(&home);
    let log = LogFile::new(&store.folder());

    // CLAUDE_CONFIG_DIR 세션은 자동 전환이 바꾸는 전역 로그인을 쓰지 않으므로 판정하지도 알리지도 않는다.
    let is_isolated = env::var_os("CLAUDE_CONFIG_DIR").is_some_and(|folder| !folder.is_empty());
    let is_announced = !is_isolated && auto_switch::announce(&store.folder());
    let is_auto = !is_isolated && auto_switch::is_enabled(&store.folder());

    match check_tokens(&home, &store) {
        Ok(lines) => lines.iter().for_each(|line| log.info(line)),
        Err(NeedsPython) => {
            old_python.refresh_expiring(is_announced.then(|| log.open().ok()).flatten())
        }
    }
    if is_auto {
        old_python.start_auto_run(log.open().ok());
    }
    Ok(())
}

fn check_tokens(home: &Path, store: &AccountStore) -> Result<Vec<String>, NeedsPython> {
    decide::check(
        &store.index()?,
        store.login()?.as_ref(),
        &local_time::now(),
        &decide::Outside {
            leased: &cc_fleet::leased_accounts(home),
            credential: &|file_name| store.credential(file_name),
            keychain_login: &keychain::login,
        },
    )
}
