use serde::Serialize;

#[derive(Serialize)]
pub(super) struct Usage {
    user_cpu_microseconds: u64,
    system_cpu_microseconds: u64,
    resident_bytes: Option<u64>,
    peak_resident_bytes: u64,
}

#[cfg(any(target_os = "linux", target_os = "macos"))]
pub(super) fn sample() -> Option<Usage> {
    let resident_bytes = resident_bytes();
    let mut usage = std::mem::MaybeUninit::<libc::rusage>::uninit();
    // SAFETY: getrusage writes a rusage into the supplied storage on success.
    let status = unsafe { libc::getrusage(libc::RUSAGE_SELF, usage.as_mut_ptr()) };
    if status != 0 {
        return None;
    }
    // SAFETY: A successful getrusage initialized the result.
    let usage = unsafe { usage.assume_init() };
    #[cfg(target_os = "linux")]
    let peak_unit_bytes = 1024;
    #[cfg(target_os = "macos")]
    let peak_unit_bytes = 1;
    Some(Usage {
        user_cpu_microseconds: cpu_microseconds(usage.ru_utime)?,
        system_cpu_microseconds: cpu_microseconds(usage.ru_stime)?,
        resident_bytes,
        peak_resident_bytes: u64::try_from(usage.ru_maxrss)
            .ok()?
            .checked_mul(peak_unit_bytes)?,
    })
}

#[cfg(not(any(target_os = "linux", target_os = "macos")))]
pub(super) fn sample() -> Option<Usage> {
    None
}

#[cfg(any(target_os = "linux", target_os = "macos"))]
fn cpu_microseconds(time: libc::timeval) -> Option<u64> {
    u64::try_from(time.tv_sec)
        .ok()?
        .checked_mul(1_000_000)?
        .checked_add(u64::try_from(time.tv_usec).ok()?)
}

#[cfg(target_os = "linux")]
fn resident_bytes() -> Option<u64> {
    let stat = std::fs::read_to_string("/proc/self/statm").ok()?;
    let resident_pages: u64 = stat.split_ascii_whitespace().nth(1)?.parse().ok()?;
    // SAFETY: _SC_PAGESIZE is a valid sysconf selector.
    let page_bytes = u64::try_from(unsafe { libc::sysconf(libc::_SC_PAGESIZE) }).ok()?;
    resident_pages.checked_mul(page_bytes)
}

#[cfg(target_os = "macos")]
fn resident_bytes() -> Option<u64> {
    let mut info = std::mem::MaybeUninit::<libc::proc_taskinfo>::uninit();
    let size = std::mem::size_of::<libc::proc_taskinfo>() as libc::c_int;
    // SAFETY: PROC_PIDTASKINFO writes at most size bytes to the supplied task-info buffer.
    let copied = unsafe {
        libc::proc_pidinfo(
            libc::getpid(),
            libc::PROC_PIDTASKINFO,
            0,
            info.as_mut_ptr().cast(),
            size,
        )
    };
    if copied != size {
        return None;
    }
    // SAFETY: A full result contains the initialized proc_taskinfo.
    Some(unsafe { info.assume_init() }.pti_resident_size)
}
