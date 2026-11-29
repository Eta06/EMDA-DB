use serde::Serialize;
use std::sync::atomic::{AtomicU64, Ordering};

#[derive(Default)]
pub(super) struct Meter {
    nanoseconds: AtomicU64,
    sampled_requests: AtomicU64,
}

#[derive(Serialize)]
pub(super) struct Snapshot {
    cpu_microseconds: u64,
    sampled_requests: u64,
}

pub(super) struct Sample<'a> {
    meter: &'a Meter,
    start: u64,
    // A thread CPU sample must start and finish on the same handler thread.
    _thread: std::marker::PhantomData<*const ()>,
}

impl Meter {
    pub(super) fn start(&self) -> Option<Sample<'_>> {
        Some(Sample {
            meter: self,
            start: thread_nanoseconds()?,
            _thread: std::marker::PhantomData,
        })
    }

    pub(super) fn snapshot(&self) -> Snapshot {
        Snapshot {
            cpu_microseconds: self.nanoseconds.load(Ordering::Relaxed) / 1_000,
            sampled_requests: self.sampled_requests.load(Ordering::Relaxed),
        }
    }
}

impl Drop for Sample<'_> {
    fn drop(&mut self) {
        if let Some(elapsed) = thread_nanoseconds().and_then(|end| end.checked_sub(self.start)) {
            self.meter.nanoseconds.fetch_add(elapsed, Ordering::Relaxed);
            self.meter.sampled_requests.fetch_add(1, Ordering::Relaxed);
        }
    }
}

#[cfg(any(target_os = "linux", target_os = "macos"))]
fn thread_nanoseconds() -> Option<u64> {
    let mut time = std::mem::MaybeUninit::<libc::timespec>::uninit();
    // SAFETY: The thread CPU clock writes one timespec on success.
    if unsafe { libc::clock_gettime(libc::CLOCK_THREAD_CPUTIME_ID, time.as_mut_ptr()) } != 0 {
        return None;
    }
    // SAFETY: A successful call initialized the timespec.
    let time = unsafe { time.assume_init() };
    u64::try_from(time.tv_sec)
        .ok()?
        .checked_mul(1_000_000_000)?
        .checked_add(u64::try_from(time.tv_nsec).ok()?)
}

#[cfg(not(any(target_os = "linux", target_os = "macos")))]
fn thread_nanoseconds() -> Option<u64> {
    None
}
