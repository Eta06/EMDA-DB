//! Linux-only reclaim measurement for economy data: fold, then a compacted
//! copy into a disposable sibling directory, then reopen and verify the
//! copy. Each phase runs in its own process so its peak RSS (VmHWM) and its
//! container's cgroup peak are its own. Nothing is exchanged or replaced;
//! the source directory stays the active store.
//!
//! usage: economy_reclaim_probe sizes <store> [<sibling>]
//!        economy_reclaim_probe fold <store>
//!        economy_reclaim_probe compact <store> <sibling>
//!        economy_reclaim_probe verify <store|sibling> <keys> [<digest-file>]
//!
//! `verify` checks the TLS acceptance harness model after churn: store key
//! `K` + the KV key
//! `{i:010x}` (the server prefixes KV keys with `K`), deleted when (i * 7 + 1) % 5 == 0, else value(i, 1). With a
//! digest file it opens the compacted copy by its checkpoint and digest.
use database_engine::{COMPACTED_CHECKPOINT_FILE, CheckpointStore};
use std::error::Error;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::{Duration, Instant};

type R<T> = Result<T, Box<dyn Error + Send + Sync>>;

fn proc_field(file: &str, field: &str) -> u64 {
    std::fs::read_to_string(file)
        .ok()
        .and_then(|s| {
            s.lines()
                .find(|l| l.starts_with(field))
                .and_then(|l| l.split_whitespace().nth(1)?.parse().ok())
        })
        .unwrap_or(0)
}

fn mib(kib: u64) -> f64 {
    kib as f64 / 1024.0
}

fn rss() -> String {
    format!(
        "rss_mib={:.1} hwm_mib={:.1}",
        mib(proc_field("/proc/self/status", "VmRSS:")),
        mib(proc_field("/proc/self/status", "VmHWM:"))
    )
}

fn cgroup() -> String {
    let read = |name: &str| std::fs::read_to_string(format!("/sys/fs/cgroup/{name}"));
    let stat = read("memory.stat").unwrap_or_default();
    let field = |key: &str| {
        stat.lines()
            .find_map(|l| l.strip_prefix(key)?.trim().parse::<u64>().ok())
            .unwrap_or(0)
    };
    let events = read("memory.events").unwrap_or_default().replace('\n', " ");
    format!(
        "cgroup_peak_mib={:.1} anon_mib={:.1} file_mib={:.1} events=[{}]",
        read("memory.peak")
            .ok()
            .and_then(|v| v.trim().parse::<u64>().ok())
            .unwrap_or(0) as f64
            / 1048576.0,
        field("anon ") as f64 / 1048576.0,
        field("file ") as f64 / 1048576.0,
        events.trim()
    )
}

// (log bytes, other file bytes) below a store directory.
fn sizes(dir: &Path) -> (u64, u64) {
    fn walk(dir: &Path, top: bool, log: &mut u64, other: &mut u64) {
        let Ok(entries) = std::fs::read_dir(dir) else {
            return;
        };
        for entry in entries.flatten() {
            let Ok(meta) = std::fs::symlink_metadata(entry.path()) else {
                continue;
            };
            if meta.is_dir() {
                walk(&entry.path(), false, log, other);
            } else if top && entry.file_name() == "records.log" {
                *log += meta.len();
            } else if meta.is_file() {
                *other += meta.len();
            }
        }
    }
    let (mut log, mut other) = (0, 0);
    walk(dir, true, &mut log, &mut other);
    (log, other)
}

/// Samples the combined size of the given directories every 10 ms.
struct DiskPeak {
    stop: Arc<AtomicBool>,
    peak: Arc<AtomicU64>,
    thread: Option<std::thread::JoinHandle<()>>,
}

impl DiskPeak {
    fn start(dirs: Vec<PathBuf>) -> Self {
        let stop = Arc::new(AtomicBool::new(false));
        let peak = Arc::new(AtomicU64::new(0));
        let (s, p) = (Arc::clone(&stop), Arc::clone(&peak));
        let thread = std::thread::spawn(move || {
            while !s.load(Ordering::Relaxed) {
                let total: u64 = dirs
                    .iter()
                    .map(|d| {
                        let (log, other) = sizes(d);
                        log + other
                    })
                    .sum();
                p.fetch_max(total, Ordering::Relaxed);
                std::thread::sleep(Duration::from_millis(10));
            }
        });
        Self {
            stop,
            peak,
            thread: Some(thread),
        }
    }

    fn finish(mut self) -> u64 {
        self.stop.store(true, Ordering::Relaxed);
        self.thread.take().unwrap().join().unwrap();
        self.peak.load(Ordering::Relaxed)
    }
}

fn print_sizes(label: &str, dir: &Path) -> u64 {
    let (log, other) = sizes(dir);
    println!(
        "{label} dir={} log_bytes={log} other_bytes={other} total_bytes={}",
        dir.display(),
        log + other
    );
    log + other
}

fn value(i: u64, round: u64) -> Vec<u8> {
    let mut one = Vec::with_capacity(16);
    one.extend_from_slice(&i.to_be_bytes());
    one.extend_from_slice(&round.to_be_bytes());
    one.repeat(4)
}

fn main() -> R<()> {
    let args: Vec<String> = std::env::args().collect();
    let phase = args.get(1).map(String::as_str).unwrap_or_default();
    match phase {
        "sizes" => {
            print_sizes("source", Path::new(&args[2]));
            if let Some(sibling) = args.get(3) {
                print_sizes("sibling", Path::new(sibling));
            }
        }
        "fold" => {
            let store_dir = PathBuf::from(&args[2]);
            let before = print_sizes("before_fold", &store_dir);
            let opened = Instant::now();
            let store = CheckpointStore::open_managed_with_deltas(&store_dir)?;
            println!(
                "open_ms={} runs={} {}",
                opened.elapsed().as_millis(),
                store.delta_runs()?,
                rss()
            );
            let disk = DiskPeak::start(vec![store_dir.clone()]);
            let started = Instant::now();
            let outcome = store.fold_deltas_into_base()?;
            let ms = started.elapsed().as_millis();
            let peak = disk.finish();
            drop(store);
            let after = print_sizes("after_fold", &store_dir);
            println!(
                "fold_ms={ms} outcome={outcome:?} disk_peak_bytes={peak} extra_over_before={} {} {}",
                peak.saturating_sub(before),
                rss(),
                cgroup()
            );
            let _ = after;
        }
        "compact" => {
            let store_dir = PathBuf::from(&args[2]);
            let sibling = PathBuf::from(&args[3]);
            assert!(!sibling.exists(), "sibling must not exist");
            let before = print_sizes("source_before_compact", &store_dir);
            let opened = Instant::now();
            let store = CheckpointStore::open_managed_with_deltas(&store_dir)?;
            let runs = store.delta_runs()?;
            println!(
                "open_ms={} runs={runs} {}",
                opened.elapsed().as_millis(),
                rss()
            );
            let disk = DiskPeak::start(vec![store_dir.clone(), sibling.clone()]);
            let started = Instant::now();
            let digest = store.compact_to(&sibling)?;
            let ms = started.elapsed().as_millis();
            let peak = disk.finish();
            drop(store);
            std::fs::write(sibling.with_extension("digest"), digest)?;
            print_sizes("source_after_compact", &store_dir);
            let copy = print_sizes("sibling", &sibling);
            println!(
                "compact_ms={ms} disk_peak_bytes={peak} source_plus_copy={} copy_share={:.3} {} {}",
                before + copy,
                copy as f64 / before as f64,
                rss(),
                cgroup()
            );
        }
        "verify" => {
            let dir = PathBuf::from(&args[2]);
            let keys: u64 = args[3].parse()?;
            let opened = Instant::now();
            let store = match args.get(4) {
                Some(digest_file) => {
                    let digest: [u8; 32] = std::fs::read(digest_file)?
                        .try_into()
                        .map_err(|_| "digest file must hold 32 bytes")?;
                    CheckpointStore::open(&dir, dir.join(COMPACTED_CHECKPOINT_FILE), &digest)?
                }
                None => CheckpointStore::open_managed_with_deltas(&dir)?,
            };
            println!(
                "reopen_ms={} {} {}",
                opened.elapsed().as_millis(),
                rss(),
                cgroup()
            );
            let started = Instant::now();
            let (mut live, mut deleted, mut mismatches) = (0u64, 0u64, 0u64);
            for i in 0..keys {
                let key = format!("K{i:010x}");
                let actual = store.get(key.as_bytes())?;
                let expected = ((i * 7 + 1) % 5 != 0).then(|| value(i, 1));
                match (&actual, &expected) {
                    (a, e) if a == e && e.is_some() => live += 1,
                    (a, e) if a == e => deleted += 1,
                    _ => mismatches += 1,
                }
            }
            // No other key exists: a full scan finds exactly the live keys.
            let (mut scanned, mut after) = (0u64, None::<Vec<u8>>);
            loop {
                let page = store.scan(after.as_deref(), None, 1024)?;
                let Some(last) = page.last() else { break };
                after = Some(last.0.clone());
                scanned += page.len() as u64;
            }
            println!(
                "verify_ms={} live_matched={live} deleted_matched={deleted} mismatches={mismatches} scanned_keys={scanned} {} {}",
                started.elapsed().as_millis(),
                rss(),
                cgroup()
            );
            if mismatches > 0 || scanned != live {
                std::process::exit(1);
            }
        }
        _ => {
            eprintln!("see the module documentation for usage");
            std::process::exit(2);
        }
    }
    Ok(())
}
