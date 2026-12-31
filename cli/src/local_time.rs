//! 지금 시각. libc 를 부르는 곳은 여기뿐이다.
#![allow(unsafe_code)]

use std::ffi::{c_char, c_int, c_long};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

pub(crate) struct Now {
    pub(crate) epoch_ms: f64,
    /// Python `datetime.now().isoformat()` 와 같은 모양의 이 맥 시각.
    pub(crate) iso: String,
}

#[repr(C)]
struct Tm {
    sec: c_int,
    min: c_int,
    hour: c_int,
    mday: c_int,
    mon: c_int,
    year: c_int,
    wday: c_int,
    yday: c_int,
    isdst: c_int,
    gmtoff: c_long,
    zone: *const c_char,
}

unsafe extern "C" {
    fn localtime_r(seconds: *const i64, broken_down: *mut Tm) -> *mut Tm;
}

pub(crate) fn now() -> Now {
    at(since_epoch())
}

fn at(since_epoch: Duration) -> Now {
    let (seconds, micros) = (since_epoch.as_secs(), since_epoch.subsec_micros());
    let fraction = if micros == 0 {
        String::new()
    } else {
        format!(".{micros:06}")
    };
    Now {
        epoch_ms: seconds as f64 * 1000.0 + f64::from(micros) / 1000.0,
        iso: format!("{}{fraction}", format_local(seconds, 'T')),
    }
}

/// 로그에 적는 이 맥 시각.
pub(crate) fn log_stamp() -> String {
    format_local(since_epoch().as_secs(), ' ')
}

fn since_epoch() -> Duration {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
}

fn format_local(seconds: u64, separator: char) -> String {
    let seconds = i64::try_from(seconds).unwrap_or(i64::MAX);
    let mut parts = std::mem::MaybeUninit::<Tm>::zeroed();
    // SAFETY: 두 포인터는 부르는 동안 살아 있고, 0 으로 채운 Tm 은 유효하다.
    let parts = unsafe {
        localtime_r(&raw const seconds, parts.as_mut_ptr());
        parts.assume_init()
    };
    format!(
        "{:04}-{:02}-{:02}{separator}{:02}:{:02}:{:02}",
        parts.year + 1900,
        parts.mon + 1,
        parts.mday,
        parts.hour,
        parts.min,
        parts.sec
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fraction_of_a_second_is_kept_the_way_python_writes_it() {
        let later = at(Duration::new(1_800_000_000, 250_001_999));
        assert_eq!(later.epoch_ms, 1_800_000_000_250.001);
        assert_eq!(&later.iso[19..], ".250001");
        assert_eq!(at(Duration::from_secs(1_800_000_000)).iso, later.iso[..19]);
    }
}
