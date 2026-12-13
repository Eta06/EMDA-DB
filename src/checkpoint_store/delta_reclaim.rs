//! Experimental operator-triggered reclaim of a delta-mode (economy) store.
//!
//! The log of a delta-mode store keeps every record, so a long-lived store
//! fills its byte quota regardless of live data. Reclaim folds any runs into
//! the base, computes the exact size of a compacted generation (one record
//! per live key plus its checkpoint), refuses before staging unless the old
//! generation, the new one and their metadata fit the quota plus an explicit
//! operator grant, and then reuses the blocking compact-and-exchange handoff:
//! a verified candidate is built at a sibling path and the two directories
//! are exchanged atomically. The previous generation is removed only after
//! the new one has been reopened (verified) and the parent synchronized.
//!
//! A two-phase marker next to the store names the expected sibling and the
//! old and, once known, new log ids. `recover_delta_reclaim` resolves an
//! interrupted reclaim before the store is opened: it removes only a
//! generation proven by those ids to be the candidate or the retired one,
//! and refuses (deleting nothing) when it cannot prove which is current.
use super::compact_exchange::ExchangePoint;
use super::{CheckpointCompactionLimits, CheckpointStore};
use crate::record::{CHECKSUM_SIZE, HEADER_SIZE};
use crate::witness::{LOG_HEADER_SIZE, LogId};
use std::fs;
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

use super::delta_quota::RECLAIM_METADATA_BYTES as METADATA_BYTES;
const MARKER_MAGIC: &str = "EMDARCL1";

/// A reclaimed store, or the error with the store when nothing was staged
/// (boxed: the store is large).
#[doc(hidden)]
pub type ReclaimResult =
    Result<(CheckpointStore, DeltaReclaimReport), (Option<Box<CheckpointStore>>, io::Error)>;

/// Sizes of a completed reclaim.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[doc(hidden)]
pub struct DeltaReclaimReport {
    /// The old generation after folding (log and every store file).
    pub old_bytes: u64,
    /// Exact compacted log and checkpoint, plus the metadata allowance.
    pub new_bound_bytes: u64,
    /// The new generation as published.
    pub new_bytes: u64,
    pub live_keys: u64,
    /// Runs folded into the base first.
    pub folded_runs: usize,
}

/// Points of a reclaim at which tests stop or kill the process.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[doc(hidden)]
pub enum ReclaimPoint {
    Folded,
    MarkerBegun,
    CandidateReady,
    MarkerReady,
    Exchanged,
    Verified,
    RemovalStarted,
    Removed,
}

/// How an interrupted reclaim was resolved before opening.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[doc(hidden)]
pub enum ReclaimRecovery {
    /// No reclaim marker: nothing to do.
    None,
    /// The exchange had not happened: the candidate was removed.
    RolledBack,
    /// The exchange had happened: the retired generation was removed.
    Completed,
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct Marker {
    source: PathBuf,
    previous: PathBuf,
    /// The reclaim's own staging directory and the nonce in its owner file.
    stage: PathBuf,
    nonce: LogId,
    old: LogId,
    new: Option<LogId>,
}

const STAGE_OWNER: &str = "reclaim.owner";

fn hex(id: &LogId) -> String {
    use std::fmt::Write as _;
    id.iter().fold(String::with_capacity(32), |mut text, byte| {
        let _ = write!(text, "{byte:02x}");
        text
    })
}

fn unhex(text: &str) -> io::Result<LogId> {
    let invalid = || crate::record::invalid_data("invalid reclaim marker log id");
    if text.len() != 32 || !text.is_ascii() {
        return Err(invalid());
    }
    let mut id = [0_u8; 16];
    for (i, byte) in id.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&text[2 * i..2 * i + 2], 16).map_err(|_| invalid())?;
    }
    Ok(id)
}

fn nonce() -> LogId {
    let mut id = [0_u8; 16];
    let seed = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos());
    let mixed = seed ^ (u128::from(std::process::id()) << 64);
    id.copy_from_slice(&mixed.to_le_bytes());
    // Not secret: it only distinguishes this reclaim's stage from others.
    id
}

/// The marker path for a store directory: `<parent>/<name>.emda-reclaim`.
pub(crate) fn marker_path(source: &Path) -> io::Result<PathBuf> {
    let name = source
        .file_name()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "store path has no name"))?;
    let mut file = name.to_os_string();
    file.push(".emda-reclaim");
    Ok(source.with_file_name(file))
}

fn parent(path: &Path) -> io::Result<&Path> {
    path.parent()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "store path has no parent"))
}

impl Marker {
    fn encode(&self) -> String {
        format!(
            "{MARKER_MAGIC}\nsource={}\nprevious={}\nstage={}\nnonce={}\nold={}\nnew={}\n",
            self.source.display(),
            self.previous.display(),
            self.stage.display(),
            hex(&self.nonce),
            hex(&self.old),
            self.new.as_ref().map_or_else(|| "-".to_owned(), hex)
        )
    }

    fn decode(text: &str) -> io::Result<Self> {
        let invalid = || crate::record::invalid_data("invalid reclaim marker");
        let mut lines = text.lines();
        if lines.next() != Some(MARKER_MAGIC) {
            return Err(invalid());
        }
        let mut field = |name: &str| {
            lines
                .next()
                .and_then(|line| line.strip_prefix(name)?.strip_prefix('='))
                .map(str::to_owned)
                .ok_or_else(invalid)
        };
        let source = PathBuf::from(field("source")?);
        let previous = PathBuf::from(field("previous")?);
        let stage = PathBuf::from(field("stage")?);
        let nonce = unhex(&field("nonce")?)?;
        let old = unhex(&field("old")?)?;
        let new = match field("new")?.as_str() {
            "-" => None,
            text => Some(unhex(text)?),
        };
        if !source.is_absolute()
            || previous.parent() != source.parent()
            || stage != stage_path(&source)?
            || previous == source
            || previous == stage
            || previous.file_name().is_none()
            || new == Some(old)
            || lines.next().is_some()
        {
            return Err(invalid());
        }
        Ok(Self {
            source,
            previous,
            stage,
            nonce,
            old,
            new,
        })
    }

    // Written durably: a synchronized temporary file renamed into place,
    // then the parent directory synchronized.
    fn write(&self) -> io::Result<()> {
        let path = marker_path(&self.source)?;
        let encoded = self.encode();
        if encoded.len() > 4096 || Self::decode(&encoded)? != *self {
            return Err(crate::record::invalid_data(
                "unrepresentable reclaim marker",
            ));
        }
        let mut file = tempfile::NamedTempFile::new_in(parent(&path)?)?;
        file.write_all(encoded.as_bytes())?;
        file.as_file().sync_all()?;
        if self.new.is_some() {
            let expected = Self {
                new: None,
                ..self.clone()
            };
            if Self::read(&self.source)? != Some(expected) {
                return Err(io::Error::other("reclaim marker changed"));
            }
            file.persist(&path).map_err(|e| e.error)?;
        } else {
            file.persist_noclobber(&path).map_err(|e| e.error)?;
        }
        crate::directory::sync_existing(parent(&path)?)
    }

    fn read(source: &Path) -> io::Result<Option<Self>> {
        let path = marker_path(source)?;
        match fs::symlink_metadata(&path) {
            Ok(meta) if !meta.is_file() => {
                return Err(crate::record::invalid_data("invalid marker type"));
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error),
            Ok(_) => {}
        }
        let mut text = String::new();
        match fs::File::open(&path) {
            Ok(file) => {
                file.take(4097).read_to_string(&mut text)?;
                if text.len() > 4096 {
                    return Err(crate::record::invalid_data("oversized reclaim marker"));
                }
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error),
        }
        let marker = Self::decode(&text)?;
        if marker.source != source {
            return Err(crate::record::invalid_data(
                "reclaim marker names a different store",
            ));
        }
        Ok(Some(marker))
    }

    fn remove(&self) -> io::Result<()> {
        let path = marker_path(&self.source)?;
        fs::remove_file(&path)?;
        crate::directory::sync_existing(parent(&path)?)
    }
}

/// The log id of a generation, or `None` when its log is missing or its
/// header cannot be read (a partly removed or partly built directory).
///
/// Both versioned headers (the separate witness and the metadata witness)
/// are read by the log's own identity check; a legacy log has no id.
fn log_id(directory: &Path) -> Option<LogId> {
    let file = fs::File::open(directory.join("records.log")).ok()?;
    crate::log::log_identity(&file).ok()?.0
}

/// The reclaim stage directory for a store: `<parent>/<name>.reclaim-stage`.
pub(crate) fn stage_path(source: &Path) -> io::Result<PathBuf> {
    let mut name = source
        .file_name()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "store path has no name"))?
        .to_os_string();
    name.push(".reclaim-stage");
    Ok(source.with_file_name(name))
}

// Created only after the begin marker naming it is durable, then owned by
// the nonce file written durably before any copy is staged inside it.
fn create_stage(marker: &Marker) -> io::Result<()> {
    use std::os::unix::fs::DirBuilderExt;
    fs::DirBuilder::new().mode(0o700).create(&marker.stage)?;
    initialize_stage(marker).inspect_err(|_| {
        // A failed mkdir confers no ownership. Only remove files created
        // inside the directory we just made, never a racing directory tree.
        if stage_is_removable(marker).unwrap_or(false) {
            for name in ["reclaim.owner.tmp", STAGE_OWNER] {
                let _ = fs::remove_file(marker.stage.join(name));
            }
            let _ = fs::remove_dir(&marker.stage);
        }
    })
}

fn initialize_stage(marker: &Marker) -> io::Result<()> {
    crate::directory::sync_existing(parent(&marker.stage)?)?;
    let temporary = marker.stage.join("reclaim.owner.tmp");
    let mut file = fs::File::create_new(&temporary)?;
    file.write_all(hex(&marker.nonce).as_bytes())?;
    file.sync_all()?;
    drop(file);
    fs::rename(&temporary, marker.stage.join(STAGE_OWNER))?;
    crate::directory::sync_existing(&marker.stage)
}

/// Whether the stage named by `marker` may be removed: absent, owned by its
/// nonce, or empty apart from an unfinished owner file. Anything else is
/// foreign or unidentified and is never touched.
fn stage_is_removable(marker: &Marker) -> io::Result<bool> {
    match fs::symlink_metadata(&marker.stage) {
        Ok(meta) if !meta.is_dir() => return Ok(false),
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(true),
        Err(e) => return Err(e),
        Ok(_) => {}
    }
    if stage_owned(marker)? {
        return Ok(true);
    }
    let mut entries = fs::read_dir(&marker.stage)?;
    let Some(entry) = entries.next().transpose()? else {
        return Ok(true);
    };
    if entry.file_name() != "reclaim.owner.tmp"
        || !entry.file_type()?.is_file()
        || entries.next().is_some()
    {
        return Ok(false);
    }
    let mut partial = Vec::new();
    fs::File::open(entry.path())?
        .take(33)
        .read_to_end(&mut partial)?;
    Ok(hex(&marker.nonce).as_bytes().starts_with(&partial))
}

fn stage_owned(marker: &Marker) -> io::Result<bool> {
    let path = marker.stage.join(STAGE_OWNER);
    match fs::symlink_metadata(&path) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(e),
        Ok(meta) if !meta.is_file() => return Ok(false),
        Ok(_) => {}
    }
    let mut owner = Vec::new();
    fs::File::open(path)?.take(33).read_to_end(&mut owner)?;
    Ok(owner == hex(&marker.nonce).as_bytes())
}

/// Bytes of staging entries (`.emda-stage-*`) in the store's parent that
/// this reclaim does not own. They are counted, never removed.
fn foreign_stage_bytes(source: &Path) -> io::Result<u64> {
    let mut total = 0_u64;
    for entry in fs::read_dir(parent(source)?)? {
        let entry = entry?;
        if entry
            .file_name()
            .to_string_lossy()
            .starts_with(".emda-stage-")
        {
            total = total.saturating_add(crate::staging::tree_bytes(&entry.path())?);
        }
    }
    Ok(total)
}

fn remove_generation(directory: &Path) -> io::Result<()> {
    match fs::remove_dir_all(directory) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error),
    }
    crate::directory::sync_existing(parent(directory)?)
}

/// Delta-mode source files allowed in the blocking handoff after a fold:
/// the ordinary checkpoint-store files plus managed base checkpoints.
fn delta_directory_is_owned(path: &Path) -> io::Result<()> {
    for entry in fs::read_dir(path)? {
        let entry = entry?;
        let name = entry.file_name();
        let kind = entry.file_type()?;
        let known = [
            "store.lock",
            "records.log",
            "commit.state",
            "checkpoint.selection",
            crate::COMPACTED_CHECKPOINT_FILE,
        ]
        .iter()
        .any(|allowed| name == *allowed);
        let name_text = name.to_string_lossy();
        let base = name_text.ends_with(".emda-cp") || name_text.ends_with(".emda-base");
        if !(kind.is_file() && (known || base)) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                format!(
                    "economy reclaim found an unexpected entry {:?}; runs, stages and orphans must be gone",
                    name
                ),
            ));
        }
    }
    Ok(())
}

// Move the proven sibling into the nonce-owned stage before deleting any
// of its files. Even an interruption halfway through removal cannot leave
// an unidentifiable partial store at the public sibling path.
fn retire_sibling(marker: &Marker, expected: Option<LogId>) -> io::Result<()> {
    let previous = &marker.previous;
    let meta = match fs::symlink_metadata(previous) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
        result => result?,
    };
    if !meta.is_dir()
        || expected.is_none()
        || !fs::symlink_metadata(previous.join("records.log")).is_ok_and(|m| m.is_file())
        || log_id(previous) != expected
        || !stage_is_removable(marker)?
        || !stage_owned(marker)?
    {
        return Err(io::Error::other(
            "unproven reclaim sibling; nothing was removed",
        ));
    }
    delta_directory_is_owned(previous)?;
    crate::backup::publish_noreplace(previous, &marker.stage.join("retired"))?;
    crate::directory::sync_existing(&marker.stage)?;
    crate::directory::sync_existing(parent(previous)?)
}

/// Whether a reclaim marker exists next to the store at `source` (an
/// interrupted reclaim that `recover_delta_reclaim` must resolve).
#[doc(hidden)]
pub fn reclaim_marker_exists(source: &Path) -> io::Result<bool> {
    Ok(marker_path(&fs::canonicalize(source)?)?.exists())
}

/// Resolves an interrupted reclaim of the store at `source` before it is
/// opened. See the module notes.
#[doc(hidden)]
pub fn recover_delta_reclaim(source: &Path) -> io::Result<ReclaimRecovery> {
    let source = &fs::canonicalize(source)?;
    let Some(marker) = Marker::read(source)? else {
        return Ok(ReclaimRecovery::None);
    };
    let unproven = |detail: &str| {
        io::Error::other(format!(
            "economy reclaim cannot prove which generation is current ({detail}); nothing was removed"
        ))
    };
    if !stage_is_removable(&marker)? {
        return Err(unproven("the reclaim stage is not owned by this reclaim"));
    }
    let current = log_id(source);
    if current == Some(marker.old) {
        retire_sibling(&marker, marker.new)?;
        remove_generation(&marker.stage)?;
        marker.remove()?;
        return Ok(ReclaimRecovery::RolledBack);
    }
    match (current, marker.new) {
        (Some(current), Some(new)) if current == new => {
            // Exchanged: the sibling holds the retired generation (or what
            // is left of its removal). Verify the new one before removing.
            crate::directory::sync_existing(parent(source)?)?;
            drop(CheckpointStore::open_managed_with_deltas(source)?);
            retire_sibling(&marker, Some(marker.old))?;
            remove_generation(&marker.stage)?;
            marker.remove()?;
            Ok(ReclaimRecovery::Completed)
        }
        _ => Err(unproven("the store holds neither the old nor the new log")),
    }
}

impl CheckpointStore {
    /// Experimental: reclaims a delta-mode store into a compacted generation
    /// (see the module notes). `previous` is the sibling used for the
    /// candidate and then the retired generation; it must not exist. `grant`
    /// is explicit, temporary extra quota from the operator.
    ///
    /// On error the store is returned when nothing was staged; otherwise
    /// the caller must drop everything and run `recover_delta_reclaim`
    /// before opening the store again.
    #[doc(hidden)]
    pub fn reclaim_delta(self, previous: &Path, grant: u64) -> ReclaimResult {
        self.reclaim_delta_with(previous, grant, |_| Ok(()))
    }

    #[doc(hidden)]
    pub fn reclaim_delta_with(
        self,
        previous: &Path,
        grant: u64,
        mut hook: impl FnMut(ReclaimPoint) -> io::Result<()>,
    ) -> ReclaimResult {
        // The new store keeps this store's verified-block cache limit.
        let block_cache_limit = self
            .block_cache_limit
            .load(std::sync::atomic::Ordering::Acquire);
        // The sibling by its resolved parent, as the store path is resolved.
        let resolved = previous
            .parent()
            .zip(previous.file_name())
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "invalid reclaim sibling"))
            .and_then(|(parent, name)| Ok(fs::canonicalize(parent)?.join(name)));
        let previous = match resolved {
            Ok(previous) => previous,
            Err(error) => return Err((Some(Box::new(self)), error)),
        };
        let previous = previous.as_path();
        let prepared = self.prepare_reclaim(previous, grant, &mut hook);
        let (report, marker) = match prepared {
            Ok(prepared) => prepared,
            Err(error) => return Err((Some(Box::new(self)), error)),
        };
        let source = self.path.clone();
        let point_reads = self.point_reads;
        let mut new_id = None;
        let mut exchange_hook = |point: ExchangePoint| -> io::Result<()> {
            if let ExchangePoint::CopyStaged(id) = point {
                // Persist the identity before the sibling name can appear.
                Marker {
                    new: Some(id),
                    ..marker.clone()
                }
                .write()?;
                new_id = Some(id);
            }
            if point == ExchangePoint::CandidateReady {
                // The candidate's selection must name its final path.
                let selection = super::selection::load(previous)?.ok_or_else(|| {
                    io::Error::other("reclaim candidate has no managed selection")
                })?;
                if selection.checkpoint != source.join(crate::COMPACTED_CHECKPOINT_FILE) {
                    return Err(io::Error::other(
                        "reclaim candidate selection does not name its final path",
                    ));
                }
                hook(ReclaimPoint::CandidateReady)?;
                let id = log_id(previous)
                    .ok_or_else(|| io::Error::other("reclaim candidate log id unreadable"))?;
                if new_id != Some(id) {
                    return Err(io::Error::other("candidate log identity changed"));
                }
                hook(ReclaimPoint::MarkerReady)?;
            }
            Ok(())
        };
        let limits = CheckpointCompactionLimits {
            max_target_log_bytes: Some(report.new_bound_bytes),
            ..Default::default()
        };
        let exchanged = self.compact_and_replace_tracked(
            previous,
            limits,
            (&mut exchange_hook, crate::directory::sync_existing),
            (delta_directory_is_owned, Some(&marker.stage)),
            None,
        );
        let candidate = match exchanged {
            Ok((candidate, _digest)) => candidate,
            Err(error) => return Err((None, error)),
        };
        drop(candidate);
        let mut finish = || -> io::Result<(Self, DeltaReclaimReport)> {
            hook(ReclaimPoint::Exchanged)?;
            if log_id(&source) != new_id {
                return Err(io::Error::other(
                    "reclaimed store does not hold the new log",
                ));
            }
            // Verify the new generation before the old one is removed.
            let store = CheckpointStore::open_delta_reader(&source, point_reads)?;
            store.set_checkpoint_block_cache_limit(block_cache_limit)?;
            hook(ReclaimPoint::Verified)?;
            retire_sibling(&marker, Some(marker.old))?;
            hook(ReclaimPoint::RemovalStarted)?;
            remove_generation(&marker.stage.join("retired"))?;
            hook(ReclaimPoint::Removed)?;
            remove_generation(&marker.stage)?;
            marker.remove()?;
            let (log, files) = (
                store.log.len()?,
                super::delta_quota::file_bytes(&source, true)?,
            );
            Ok((
                store,
                DeltaReclaimReport {
                    new_bytes: log + files,
                    ..report
                },
            ))
        };
        finish().map_err(|error| (None, error))
    }

    // Everything before staging: no file of the candidate exists on error.
    fn prepare_reclaim(
        &self,
        previous: &Path,
        grant: u64,
        hook: &mut impl FnMut(ReclaimPoint) -> io::Result<()>,
    ) -> io::Result<(DeltaReclaimReport, Marker)> {
        if !self.delta_mode {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "reclaim needs open_managed_with_deltas",
            ));
        }
        if !cfg!(any(target_os = "linux", target_os = "macos")) {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "reclaim needs an atomic directory exchange (Linux or macOS APFS)",
            ));
        }
        if previous.exists()
            || marker_path(&self.path)?.exists()
            || stage_path(&self.path)?.exists()
        {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "a reclaim sibling or marker already exists; recover it first",
            ));
        }
        if previous.parent() != self.path.parent() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "the reclaim sibling must share the store's parent",
            ));
        }
        if self.snapshot_budget_status()?.active > 0 {
            return Err(io::Error::new(
                io::ErrorKind::WouldBlock,
                "snapshots are open; drain them before reclaiming",
            ));
        }
        let limit = self.delta_quota_status()?.limit;
        // Maintenance within the operator's grant; restored on every path.
        // The reclaim reserve exists for this: the reclaim may use it.
        let granted = limit.map(|limit| limit.saturating_add(grant));
        self.set_delta_quota(granted)?;
        self.set_reclaiming(true);
        let prepared = (|| {
            self.cleanup_delta_orphans()?;
            let folded_runs = self.delta_runs()?;
            if folded_runs > 0 {
                self.fold_deltas_into_base()?;
            }
            if self.delta_runs()? != 0 {
                return Err(io::Error::other("runs remain after folding"));
            }
            hook(ReclaimPoint::Folded)?;
            let old_bytes = self.log.len()? + super::delta_quota::file_bytes(&self.path, true)?;
            let (live_keys, log_bytes, key_bytes, small_bytes) = self.live_record_bytes()?;
            // An inline checkpoint also holds every small value.
            let inline = if self.delta_inline_values() {
                small_bytes
            } else {
                0
            };
            let checkpoint = crate::checkpoint::file_bytes(live_keys, key_bytes)
                .and_then(|bytes| bytes.checked_add(inline))
                .ok_or_else(|| io::Error::other("reclaim checkpoint size overflow"))?;
            let new_log = log_bytes + LOG_HEADER_SIZE as u64;
            let new_bound_bytes = new_log + checkpoint + METADATA_BYTES;
            // Leftover stages this reclaim does not own still occupy space.
            let foreign = foreign_stage_bytes(&self.path)?;
            let needed = old_bytes
                .saturating_add(new_bound_bytes)
                .saturating_add(foreign);
            if let Some(available) = granted {
                if needed > available {
                    return Err(io::Error::new(
                        io::ErrorKind::StorageFull,
                        format!(
                            "economy reclaim needs {needed} bytes at once (old {old_bytes} + new at most {new_bound_bytes} + unowned stages {foreign}); quota and grant allow {available}, short by {}",
                            needed - available
                        ),
                    ));
                }
            }
            let old =
                log_id(&self.path).ok_or_else(|| io::Error::other("store log id unreadable"))?;
            let marker = Marker {
                source: self.path.clone(),
                previous: previous.to_path_buf(),
                stage: stage_path(&self.path)?,
                nonce: crate::checkpoint_store::delta_reclaim::nonce(),
                old,
                new: None,
            };
            // Stage creation cleans up only after a successful mkdir.
            marker.write()?;
            if let Err(error) = create_stage(&marker) {
                let _ = marker.remove();
                return Err(error);
            }
            hook(ReclaimPoint::MarkerBegun)?;
            Ok((
                DeltaReclaimReport {
                    old_bytes,
                    new_bound_bytes,
                    new_bytes: 0,
                    live_keys,
                    folded_runs,
                },
                marker,
            ))
        })();
        if prepared.is_err() {
            let _ = self.set_delta_quota(limit);
            self.set_reclaiming(false);
        }
        prepared
    }

    // Exact compacted log record bytes: one put record per live key.
    fn live_record_bytes(&self) -> io::Result<(u64, u64, u64, u64)> {
        let state = self.read()?;
        // With no later versions, the authenticated base totals are exact.
        // Copy still verifies the source blocks before candidate publication.
        if state.view.deltas.is_empty() && state.view.overlay.is_empty() {
            let live = state.view.base.verified_live_size();
            return Ok((
                live.keys,
                live.record_bytes,
                live.key_bytes,
                live.small_value_bytes,
            ));
        }
        let threshold = crate::checkpoint::inline_threshold();
        let (mut count, mut bytes, mut key_bytes, mut small) = (0_u64, 0_u64, 0_u64, 0_u64);
        // The merged index already identifies the winning version and length.
        // Copy still reads and validates every value before publication.
        state.view.visit_entries(None, None, |key, location| {
            let len = location.length();
            count += 1;
            key_bytes += key.len() as u64;
            bytes += (HEADER_SIZE + key.len() + len + CHECKSUM_SIZE) as u64;
            if len <= threshold {
                small += len as u64;
            }
            Ok(std::ops::ControlFlow::Continue(()))
        })?;
        Ok((count, bytes, key_bytes, small))
    }
}

#[cfg(test)]
mod tests;
