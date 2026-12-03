//! Disposable single-sync commit fixture (experiment; not a store format).
//!
//! Question: can one fdatasync per commit group keep independent evidence
//! of every acknowledged group, so that recovery never silently shortens
//! acknowledged data? Nothing here is used by EMDA-DB's stores.
//!
//! Layout of one preallocated, zeroed file:
//!   page 0       header: magic, salt
//!   pages 1, 2   commit trailers, alternating by sequence number:
//!                magic, salt, seq, end, last frame digest, slot digest
//!   from 12288   frames: magic, salt, seq, prev digest, len, payload, digest
//!
//! A commit writes its frame and its trailer, then calls fdatasync once.
//! The acknowledgement follows that sync. Recovery walks the frame chain
//! from the start and reads both trailers:
//!   T = highest valid trailer sequence, L = last valid chained frame.
//!   T >  L + 1  groups after the damage were issued: fails closed
//!   T == L + 1  a trailer without its frame (a torn group, or a damaged
//!               frame): unknown, fails closed
//!   T <= L      clean only if the bytes after L are zero; otherwise a
//!               suspicious end: unknown, fails closed
//! A missing trailer is not proof that a group was never acknowledged.
//! Recovery never writes, truncates or removes anything. The model cannot
//! tell an acknowledged last group whose frame and trailer both returned to
//! their earlier images from the legitimate image before that group (the
//! selftest shows the images are byte-identical). Separate pages share one
//! failure domain; this is not a two-independent-failures argument. The
//! frame and the trailer are two pwrite calls at fixed, separate offsets
//! followed by one fdatasync (not one pwritev).
//!
//! Usage:
//!   single_sync_fixture selftest <dir>
//!   single_sync_fixture bench <dir> <commits> <records-per-group>
//!   single_sync_fixture kill <dir> <rounds>
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io::{self, BufRead};
use std::os::unix::fs::FileExt;
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

const PAGE: u64 = 4096;
const FRAMES: u64 = 3 * PAGE;
const FRAME_MAGIC: &[u8; 4] = b"SSF1";
const TRAILER_MAGIC: &[u8; 4] = b"SST1";
const HEADER_MAGIC: &[u8; 8] = b"EMDASSF1";
// magic, salt, seq, prev digest, len
const FRAME_HEAD: usize = 4 + 8 + 8 + 32 + 4;
const TRAILER_BYTES: usize = 4 + 8 + 8 + 8 + 32 + 32;

type R<T> = Result<T, Box<dyn std::error::Error>>;
// (sequence, start offset, end offset) of one committed frame.
type Frame = (u64, u64, u64);

fn sha(parts: &[&[u8]]) -> [u8; 32] {
    let mut hasher = Sha256::new();
    for part in parts {
        hasher.update(part);
    }
    hasher.finalize().into()
}

struct Log {
    file: File,
    salt: [u8; 8],
    seq: u64,
    end: u64,
    prev: [u8; 32],
}

#[derive(Debug, PartialEq)]
enum Recovery {
    /// Valid through `seq`, ending at `end`, zero bytes after.
    Clean {
        seq: u64,
        end: u64,
    },
    /// Fails closed: a trailer without its frame, or nonzero bytes after
    /// the last valid frame.
    Unknown {
        frames: u64,
        trailer: u64,
    },
    DamagedBeforeAcknowledged {
        frames: u64,
        trailer: u64,
    },
}

fn frame_bytes(salt: &[u8; 8], seq: u64, prev: &[u8; 32], payload: &[u8]) -> (Vec<u8>, [u8; 32]) {
    let mut frame = Vec::with_capacity(FRAME_HEAD + payload.len() + 32);
    frame.extend_from_slice(FRAME_MAGIC);
    frame.extend_from_slice(salt);
    frame.extend_from_slice(&seq.to_le_bytes());
    frame.extend_from_slice(prev);
    frame.extend_from_slice(&(payload.len() as u32).to_le_bytes());
    frame.extend_from_slice(payload);
    let digest = sha(&[&frame]);
    frame.extend_from_slice(&digest);
    (frame, digest)
}

fn trailer_bytes(salt: &[u8; 8], seq: u64, end: u64, digest: &[u8; 32]) -> Vec<u8> {
    let mut trailer = Vec::with_capacity(TRAILER_BYTES);
    trailer.extend_from_slice(TRAILER_MAGIC);
    trailer.extend_from_slice(salt);
    trailer.extend_from_slice(&seq.to_le_bytes());
    trailer.extend_from_slice(&end.to_le_bytes());
    trailer.extend_from_slice(digest);
    let check = sha(&[&trailer]);
    trailer.extend_from_slice(&check);
    trailer
}

fn trailer_at(seq: u64) -> u64 {
    PAGE * (1 + seq % 2)
}

impl Log {
    fn create(path: &Path, capacity: u64, salt: [u8; 8]) -> io::Result<Self> {
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .open(path)?;
        // Zeroed, not sparse: commits then overwrite initialized blocks.
        let zeros = vec![0_u8; 1 << 20];
        let mut at = 0;
        while at < capacity {
            let count = (capacity - at).min(zeros.len() as u64) as usize;
            file.write_all_at(&zeros[..count], at)?;
            at += count as u64;
        }
        let mut header = HEADER_MAGIC.to_vec();
        header.extend_from_slice(&salt);
        file.write_all_at(&header, 0)?;
        file.sync_all()?;
        Ok(Self {
            file,
            salt,
            seq: 0,
            end: FRAMES,
            prev: [0; 32],
        })
    }

    /// Writes one group (its frame and trailer) and syncs once. Returns
    /// after the sync: the group is acknowledged.
    fn commit(&mut self, payload: &[u8]) -> io::Result<u64> {
        let seq = self.seq + 1;
        let (frame, digest) = frame_bytes(&self.salt, seq, &self.prev, payload);
        let end = self.end + frame.len() as u64;
        if end > self.file.metadata()?.len() {
            return Err(io::Error::other("fixture capacity exceeded"));
        }
        self.file.write_all_at(&frame, self.end)?;
        self.file.write_all_at(
            &trailer_bytes(&self.salt, seq, end, &digest),
            trailer_at(seq),
        )?;
        self.file.sync_data()?;
        (self.seq, self.end, self.prev) = (seq, end, digest);
        Ok(seq)
    }
}

/// Read-only recovery; never modifies the file.
fn recover(file: &File) -> io::Result<(Recovery, [u8; 8])> {
    let mut header = [0_u8; 16];
    file.read_exact_at(&mut header, 0)?;
    if &header[..8] != HEADER_MAGIC {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "not a fixture"));
    }
    let salt: [u8; 8] = header[8..16].try_into().unwrap();
    let len = file.metadata()?.len();
    let (mut seq, mut at, mut prev) = (0_u64, FRAMES, [0_u8; 32]);
    loop {
        let mut head = [0_u8; FRAME_HEAD];
        if at + FRAME_HEAD as u64 > len || file.read_exact_at(&mut head, at).is_err() {
            break;
        }
        let payload_len = u32::from_le_bytes(head[52..56].try_into().unwrap()) as u64;
        let total = FRAME_HEAD as u64 + payload_len + 32;
        if &head[..4] != FRAME_MAGIC
            || head[4..12] != salt
            || u64::from_le_bytes(head[12..20].try_into().unwrap()) != seq + 1
            || head[20..52] != prev
            || at + total > len
        {
            break;
        }
        let mut frame = vec![0_u8; total as usize];
        file.read_exact_at(&mut frame, at)?;
        let body = total as usize - 32;
        let digest = sha(&[&frame[..body]]);
        if frame[body..] != digest {
            break;
        }
        (seq, at, prev) = (seq + 1, at + total, digest);
    }
    let mut trailer_seq = 0;
    for slot in [PAGE, 2 * PAGE] {
        let mut trailer = [0_u8; TRAILER_BYTES];
        file.read_exact_at(&mut trailer, slot)?;
        let body = TRAILER_BYTES - 32;
        if &trailer[..4] == TRAILER_MAGIC
            && trailer[4..12] == salt
            && trailer[body..] == sha(&[&trailer[..body]])
        {
            trailer_seq = trailer_seq.max(u64::from_le_bytes(trailer[12..20].try_into().unwrap()));
        }
    }
    let recovery = if trailer_seq > seq + 1 {
        Recovery::DamagedBeforeAcknowledged {
            frames: seq,
            trailer: trailer_seq,
        }
    } else if trailer_seq == seq + 1 || nonzero_after(file, at, len)? {
        Recovery::Unknown {
            frames: seq,
            trailer: trailer_seq,
        }
    } else {
        Recovery::Clean { seq, end: at }
    };
    Ok((recovery, salt))
}

// The fixture's frames are far smaller than this window; a torn frame
// leaves nonzero bytes within it.
const SUSPECT_WINDOW: u64 = 64 << 10;

fn nonzero_after(file: &File, at: u64, len: u64) -> io::Result<bool> {
    let end = (at + SUSPECT_WINDOW).min(len);
    let mut bytes = vec![0_u8; (end - at) as usize];
    file.read_exact_at(&mut bytes, at)?;
    Ok(bytes.iter().any(|byte| *byte != 0))
}

fn payload(seq: u64, bytes: usize) -> Vec<u8> {
    (0..bytes).map(|i| (seq as usize * 31 + i) as u8).collect()
}

fn fresh(dir: &Path, name: &str, commits: u64) -> io::Result<(std::path::PathBuf, Vec<Frame>)> {
    let path = dir.join(name);
    let _ = std::fs::remove_file(&path);
    let mut log = Log::create(&path, 1 << 20, *b"salt-one")?;
    let mut frames = Vec::new();
    for _ in 0..commits {
        let start = log.end;
        let seq = log.commit(&payload(log.seq + 1, 110))?;
        frames.push((seq, start, log.end));
    }
    Ok((path, frames))
}

fn open(path: &Path) -> io::Result<Recovery> {
    Ok(recover(&File::open(path)?)?.0)
}

fn flip(path: &Path, at: u64) -> io::Result<()> {
    let file = OpenOptions::new().read(true).write(true).open(path)?;
    let mut byte = [0_u8];
    file.read_exact_at(&mut byte, at)?;
    file.write_all_at(&[byte[0] ^ 0x40], at)
}

fn check(name: &str, got: Recovery, ok: impl Fn(&Recovery) -> bool) -> R<()> {
    if !ok(&got) {
        return Err(format!("{name}: unexpected {got:?}").into());
    }
    println!("ok {name}: {got:?}");
    Ok(())
}

fn selftest(dir: &Path) -> R<()> {
    // Baseline: a clean reopen holds every acknowledged group.
    let (path, frames) = fresh(dir, "clean", 5)?;
    check("clean", open(&path)?, |r| {
        *r == Recovery::Clean {
            seq: 5,
            end: frames[4].2,
        }
    })?;

    // Two acknowledged groups after the start; damage the first one in
    // several ways. A shorter successful reopen must never happen.
    for (name, how) in [
        ("flip", 0),
        ("zeroed", 1),
        ("stale-page", 2),
        ("foreign-salt", 3),
    ] {
        let (path, frames) = fresh(dir, name, 4)?;
        let (_, start, end) = frames[1];
        let file = OpenOptions::new().read(true).write(true).open(&path)?;
        match how {
            0 => flip(&path, start + 30)?,
            1 => file.write_all_at(&vec![0; (end - start) as usize], start)?,
            2 => {
                // Replace group 2 with group 1's bytes (an older valid frame).
                let mut older = vec![0_u8; (frames[0].2 - frames[0].1) as usize];
                file.read_exact_at(&mut older, frames[0].1)?;
                file.write_all_at(&older, start)?;
            }
            _ => {
                let mut other = Log::create(&dir.join("other"), 1 << 20, *b"salt-two")?;
                for _ in 0..2 {
                    other.commit(&payload(other.seq + 1, 110))?;
                }
                let mut foreign = vec![0_u8; (end - start) as usize];
                other.file.read_exact_at(&mut foreign, start)?;
                std::fs::remove_file(dir.join("other"))?;
                file.write_all_at(&foreign, start)?;
            }
        }
        check(
            &format!("damaged-before-acknowledged/{name}"),
            open(&path)?,
            |r| {
                matches!(
                    r,
                    Recovery::DamagedBeforeAcknowledged {
                        frames: 1,
                        trailer: 4
                    }
                )
            },
        )?;
    }

    // The last acknowledged frame damaged, its trailer intact: unknown,
    // fails closed (no automatic adoption of a shorter log).
    let (path, frames) = fresh(dir, "last", 3)?;
    flip(&path, frames[2].1 + 60)?;
    check("last-acknowledged-damaged", open(&path)?, |r| {
        matches!(
            r,
            Recovery::Unknown {
                frames: 2,
                trailer: 3
            }
        )
    })?;

    // The model's limit: after group 3 is acknowledged, its frame and its
    // trailer slot both return to their earlier images. The result is
    // byte-identical to the legitimate image after group 2, so no reader
    // can tell them apart; it reopens as group 2.
    let (reverted, frames) = fresh(dir, "reverted", 3)?;
    let (legit, _) = fresh(dir, "legit", 2)?;
    let (after_one, _) = fresh(dir, "after-one", 1)?;
    {
        let file = OpenOptions::new().write(true).open(&reverted)?;
        file.write_all_at(&vec![0; (frames[2].2 - frames[2].1) as usize], frames[2].1)?;
        let mut slot = vec![0_u8; PAGE as usize];
        File::open(&after_one)?.read_exact_at(&mut slot, trailer_at(3))?;
        file.write_all_at(&slot, trailer_at(3))?;
    }
    if std::fs::read(&reverted)? != std::fs::read(&legit)? {
        return Err("reverted image differs from the legitimate earlier image".into());
    }
    check(
        "limit/acknowledged-group-reverted (byte-identical to group 2's image)",
        open(&reverted)?,
        |r| matches!(r, Recovery::Clean { seq: 2, .. }),
    )?;

    // An interrupted group: its frame persisted up to every byte offset,
    // its trailer not at all. Nothing proves the group was not
    // acknowledged: any partial frame is unknown and fails closed; no
    // bytes at all is the image before the group; the whole frame without
    // its trailer is a valid chain (that group may appear).
    let (path, _) = fresh(dir, "base", 3)?;
    let mut writer = Log::create(&dir.join("model"), 1 << 20, *b"salt-one")?;
    for _ in 0..3 {
        writer.commit(&payload(writer.seq + 1, 110))?;
    }
    let (frame, _) = frame_bytes(&writer.salt, 4, &writer.prev, &payload(4, 110));
    std::fs::remove_file(dir.join("model"))?;
    let at = writer.end;
    for cut in 0..=frame.len() {
        let image = dir.join("cut");
        std::fs::copy(&path, &image)?;
        OpenOptions::new()
            .write(true)
            .open(&image)?
            .write_all_at(&frame[..cut], at)?;
        let got = open(&image)?;
        let expected = match cut {
            0 => matches!(got, Recovery::Clean { seq: 3, .. }),
            n if n == frame.len() => matches!(got, Recovery::Clean { seq: 4, .. }),
            _ => matches!(
                got,
                Recovery::Unknown {
                    frames: 3,
                    trailer: 3
                }
            ),
        };
        if !expected {
            return Err(format!("cut {cut}: {got:?}").into());
        }
    }
    println!(
        "ok payload-only cut at every byte (0..={}): none = group 3, partial = unknown (fails closed), whole = group 4",
        frame.len()
    );
    // Trailer only, with every partial frame: unknown until the frame is
    // whole.
    let trailer = trailer_bytes(
        &writer.salt,
        4,
        at + frame.len() as u64,
        &sha(&[&frame[..frame.len() - 32]]),
    );
    for cut in 0..frame.len() {
        let image = dir.join("cut");
        std::fs::copy(&path, &image)?;
        let file = OpenOptions::new().write(true).open(&image)?;
        file.write_all_at(&frame[..cut], at)?;
        file.write_all_at(&trailer, trailer_at(4))?;
        if !matches!(
            open(&image)?,
            Recovery::Unknown {
                frames: 3,
                trailer: 4
            }
        ) {
            return Err(format!("cut {cut} with trailer").into());
        }
    }
    println!("ok trailer-only (frame cut at every byte below whole): unknown, fails closed");
    // A torn trailer alone is never mistaken for evidence.
    for cut in 0..TRAILER_BYTES {
        let image = dir.join("cut");
        std::fs::copy(&path, &image)?;
        OpenOptions::new()
            .write(true)
            .open(&image)?
            .write_all_at(&trailer[..cut], trailer_at(4))?;
        // The slot held group 2's trailer; a torn overwrite leaves it
        // invalid, and group 3's trailer in the other slot still matches.
        if !matches!(open(&image)?, Recovery::Clean { seq: 3, .. }) {
            return Err(format!("trailer cut {cut}").into());
        }
    }
    std::fs::remove_file(dir.join("cut"))?;
    println!("ok trailer-cut at every byte: earlier groups kept");

    // Recovery reads only: the bytes of a damaged image are unchanged.
    let (path, frames) = fresh(dir, "readonly", 3)?;
    flip(&path, frames[0].1 + 70)?;
    let before = std::fs::read(&path)?;
    let _ = open(&path)?;
    if std::fs::read(&path)? != before {
        return Err("recovery modified the file".into());
    }
    println!("ok recovery never writes");
    for name in [
        "clean",
        "flip",
        "zeroed",
        "stale-page",
        "foreign-salt",
        "last",
        "base",
        "readonly",
        "reverted",
        "legit",
        "after-one",
    ] {
        std::fs::remove_file(dir.join(name))?;
    }
    Ok(())
}

fn bench(dir: &Path, commits: u64, per_group: usize) -> R<()> {
    let path = dir.join("bench");
    let _ = std::fs::remove_file(&path);
    let capacity = FRAMES + commits * (FRAME_HEAD as u64 + 32 + 110 * per_group as u64) + PAGE;
    let mut log = Log::create(&path, capacity, *b"benchsal")?;
    let mut latencies = Vec::with_capacity(commits as usize);
    let start = Instant::now();
    for _ in 0..commits {
        let t = Instant::now();
        log.commit(&payload(log.seq + 1, 110 * per_group))?;
        latencies.push(t.elapsed().as_secs_f64() * 1e6);
    }
    let seconds = start.elapsed().as_secs_f64();
    latencies.sort_by(f64::total_cmp);
    let at = |q: f64| latencies[((latencies.len() - 1) as f64 * q) as usize];
    let (recovery, _) = recover(&File::open(&path)?)?;
    if !matches!(recovery, Recovery::Clean { seq, .. } if seq == commits) {
        return Err(format!("bench reopen: {recovery:?}").into());
    }
    println!(
        "bench commits={commits} records_per_group={per_group} groups_per_s={:.0} records_per_s={:.0} p50_us={:.0} p99_us={:.0} reopen=exact",
        commits as f64 / seconds,
        (commits * per_group as u64) as f64 / seconds,
        at(0.5),
        at(0.99)
    );
    std::fs::remove_file(&path)?;
    Ok(())
}

fn kill_child(path: &Path) -> R<()> {
    let file = OpenOptions::new().read(true).write(true).open(path)?;
    let (recovery, salt) = recover(&file)?;
    let Recovery::Clean { seq, end } = recovery else {
        return Err(format!("child open: {recovery:?}").into());
    };
    // Resume the chain at the recovered end.
    let mut prev = [0_u8; 32];
    file.read_exact_at(&mut prev, end - 32)?;
    if seq == 0 {
        prev = [0; 32];
    }
    let mut log = Log {
        file,
        salt,
        seq,
        end,
        prev,
    };
    let mut out = std::io::stdout().lock();
    loop {
        let acked = log.commit(&payload(log.seq + 1, 110))?;
        use std::io::Write;
        writeln!(out, "{acked}")?;
        out.flush()?;
    }
}

fn kill(dir: &Path, rounds: u64) -> R<()> {
    let path = dir.join("kill");
    let _ = std::fs::remove_file(&path);
    Log::create(&path, 256 << 20, *b"killsalt")?;
    let exe = std::env::current_exe()?;
    let mut acknowledged = 0;
    let mut seed = 0x9e37_79b9_u64;
    for round in 0..rounds {
        let mut child = Command::new(&exe)
            .args(["kill-child", path.to_str().unwrap()])
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()?;
        let mut lines = std::io::BufReader::new(child.stdout.take().unwrap()).lines();
        let first: u64 = lines
            .next()
            .ok_or("child exited before acknowledging")??
            .parse()?;
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        std::thread::sleep(Duration::from_millis(5 + seed % 200));
        child.kill()?;
        child.wait()?;
        acknowledged = acknowledged.max(first);
        for line in lines {
            acknowledged = acknowledged.max(line?.parse()?);
        }
        match open(&path)? {
            // At most the one group in flight beyond the acknowledged ones.
            Recovery::Clean { seq, .. } if seq >= acknowledged && seq <= acknowledged + 1 => {
                acknowledged = seq;
            }
            other => {
                return Err(
                    format!("round {round}: acknowledged {acknowledged}, {other:?}").into(),
                );
            }
        }
    }
    println!("kill rounds={rounds} acknowledged_groups={acknowledged} every reopen exact");
    std::fs::remove_file(&path)?;
    Ok(())
}

fn main() -> R<()> {
    let args: Vec<String> = std::env::args().collect();
    let dir = Path::new(args.get(2).ok_or("usage: see the module docs")?);
    match args[1].as_str() {
        "selftest" => selftest(dir),
        "bench" => bench(dir, args[3].parse()?, args[4].parse()?),
        "kill" => kill(dir, args[3].parse()?),
        "kill-child" => kill_child(dir),
        _ => Err("usage: see the module docs".into()),
    }
}
