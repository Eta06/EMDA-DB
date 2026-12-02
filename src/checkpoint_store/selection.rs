//! Versioned, checksummed selection for a store's managed checkpoint.
//!
//! The selection is trusted metadata: its checksum detects accidental damage,
//! not a malicious replacement of both selection and checkpoint.
use sha2::{Digest, Sha256};
use std::ffi::OsString;
use std::fs::File;
use std::io::{self, Read, Write};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::path::{Component, Path, PathBuf};

const NAME: &str = "checkpoint.selection";
const MAGIC: &[u8; 8] = b"EMDASEL1";
// Experimental manifest that also lists delta runs. It is written only when a
// delta exists, so a store without deltas keeps the exact V1 bytes. Readers
// that only know V1 reject it as an invalid selection.
const MAGIC_V2: &[u8; 8] = b"EMDASEL2";
const MAX_PATH_BYTES: usize = 4096;
const FIXED_BYTES: usize = 8 + 4 + 32 + 32;
const MAX_V1_BYTES: usize = FIXED_BYTES + MAX_PATH_BYTES;
/// Most delta runs one manifest can list.
pub(crate) const MAX_DELTA_RUNS: usize = 16;
const LOG_ID_BYTES: usize = 16;
const RUN_FIXED_BYTES: usize = 4 + 32 + 8 * 4;
const MAX_BYTES: usize =
    MAX_V1_BYTES + LOG_ID_BYTES + 4 + MAX_DELTA_RUNS * (RUN_FIXED_BYTES + MAX_PATH_BYTES);

/// One published delta run: the keys changed in `(parent, boundary]` of the
/// log, with tombstones, in the verified delta file at `path`.
#[derive(Clone, Debug, Eq, PartialEq)]
pub(crate) struct DeltaRef {
    pub(crate) path: PathBuf,
    pub(crate) digest: [u8; 32],
    pub(crate) parent: u64,
    pub(crate) boundary: u64,
    pub(crate) entries: u64,
    pub(crate) file_bytes: u64,
}

/// The ordered delta runs above the base checkpoint, bound to one log.
#[derive(Clone, Debug, Eq, PartialEq)]
pub(crate) struct DeltaChain {
    pub(crate) log_id: [u8; LOG_ID_BYTES],
    pub(crate) runs: Vec<DeltaRef>,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub(super) struct Selection {
    pub(super) checkpoint: PathBuf,
    pub(super) digest: [u8; 32],
    pub(super) deltas: Option<DeltaChain>,
}

fn valid_path(path: &Path) -> bool {
    let bytes = path.as_os_str().as_bytes();
    bytes.len() <= MAX_PATH_BYTES
        && !bytes.contains(&0)
        && path.is_absolute()
        && path.file_name().is_some()
        && path
            .components()
            .all(|component| matches!(component, Component::RootDir | Component::Normal(_)))
}

fn put_path(output: &mut Vec<u8>, path: &Path) {
    let bytes = path.as_os_str().as_bytes();
    output.extend_from_slice(&(bytes.len() as u32).to_le_bytes());
    output.extend_from_slice(bytes);
}

struct Cursor<'a>(&'a [u8]);
impl Cursor<'_> {
    fn take(&mut self, n: usize) -> Option<&[u8]> {
        if self.0.len() < n {
            return None;
        }
        let (head, rest) = self.0.split_at(n);
        self.0 = rest;
        Some(head)
    }
    fn u32(&mut self) -> Option<u32> {
        Some(u32::from_le_bytes(self.take(4)?.try_into().ok()?))
    }
    fn u64(&mut self) -> Option<u64> {
        Some(u64::from_le_bytes(self.take(8)?.try_into().ok()?))
    }
    fn array<const N: usize>(&mut self) -> Option<[u8; N]> {
        self.take(N)?.try_into().ok()
    }
    fn path(&mut self) -> Option<PathBuf> {
        let length = self.u32()? as usize;
        if length > MAX_PATH_BYTES {
            return None;
        }
        let path = PathBuf::from(OsString::from_vec(self.take(length)?.to_vec()));
        valid_path(&path).then_some(path)
    }
}

impl Selection {
    pub(super) fn new(checkpoint: PathBuf, digest: [u8; 32]) -> io::Result<Self> {
        if !valid_path(&checkpoint) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid managed checkpoint path",
            ));
        }
        Ok(Self {
            checkpoint,
            digest,
            deltas: None,
        })
    }

    /// The same base with `deltas`, validated as a contiguous chain of
    /// increasing log ranges. An empty chain selects the V1 encoding.
    pub(super) fn with_deltas(&self, deltas: Option<DeltaChain>) -> io::Result<Self> {
        let invalid = |message| io::Error::new(io::ErrorKind::InvalidInput, message);
        if let Some(chain) = &deltas {
            if chain.runs.is_empty() || chain.runs.len() > MAX_DELTA_RUNS {
                return Err(invalid("delta run count out of range"));
            }
            for (index, run) in chain.runs.iter().enumerate() {
                if !valid_path(&run.path) || run.path == self.checkpoint {
                    return Err(invalid("invalid delta run path"));
                }
                if run.boundary <= run.parent {
                    return Err(invalid("delta run range is empty or reversed"));
                }
                if index > 0 && run.parent != chain.runs[index - 1].boundary {
                    return Err(invalid("delta runs are not contiguous"));
                }
                if chain.runs[..index]
                    .iter()
                    .any(|other| other.path == run.path)
                {
                    return Err(invalid("delta run path repeated"));
                }
            }
        }
        Ok(Self {
            checkpoint: self.checkpoint.clone(),
            digest: self.digest,
            deltas,
        })
    }

    /// Exact length of the encoded selection file.
    pub(super) fn encoded_len(&self) -> u64 {
        self.encode().len() as u64
    }

    fn encode(&self) -> Vec<u8> {
        let Some(chain) = &self.deltas else {
            return self.encode_v1();
        };
        let mut output = Vec::new();
        output.extend_from_slice(MAGIC_V2);
        put_path(&mut output, &self.checkpoint);
        output.extend_from_slice(&self.digest);
        output.extend_from_slice(&chain.log_id);
        output.extend_from_slice(&(chain.runs.len() as u32).to_le_bytes());
        for run in &chain.runs {
            put_path(&mut output, &run.path);
            output.extend_from_slice(&run.digest);
            for value in [run.parent, run.boundary, run.entries, run.file_bytes] {
                output.extend_from_slice(&value.to_le_bytes());
            }
        }
        let checksum = Sha256::digest(&output);
        output.extend_from_slice(&checksum);
        output
    }

    fn decode_v2(bytes: &[u8]) -> io::Result<Self> {
        let invalid = || io::Error::new(io::ErrorKind::InvalidData, "invalid checkpoint selection");
        if bytes.len() < 8 + 32 || bytes.len() > MAX_BYTES || &bytes[..8] != MAGIC_V2 {
            return Err(invalid());
        }
        let checksum_offset = bytes.len() - 32;
        if Sha256::digest(&bytes[..checksum_offset]).as_slice() != &bytes[checksum_offset..] {
            return Err(invalid());
        }
        let mut cursor = Cursor(&bytes[8..checksum_offset]);
        let parse = |cursor: &mut Cursor<'_>| -> Option<Self> {
            let checkpoint = cursor.path()?;
            let digest = cursor.array::<32>()?;
            let log_id = cursor.array::<LOG_ID_BYTES>()?;
            let count = cursor.u32()? as usize;
            if count == 0 || count > MAX_DELTA_RUNS {
                return None;
            }
            let mut runs = Vec::with_capacity(count);
            for _ in 0..count {
                runs.push(DeltaRef {
                    path: cursor.path()?,
                    digest: cursor.array::<32>()?,
                    parent: cursor.u64()?,
                    boundary: cursor.u64()?,
                    entries: cursor.u64()?,
                    file_bytes: cursor.u64()?,
                });
            }
            if !cursor.0.is_empty() {
                return None;
            }
            Self::new(checkpoint, digest)
                .ok()?
                .with_deltas(Some(DeltaChain { log_id, runs }))
                .ok()
        };
        parse(&mut cursor).ok_or_else(invalid)
    }

    fn encode_v1(&self) -> Vec<u8> {
        let path = self.checkpoint.as_os_str().as_bytes();
        let mut output = Vec::with_capacity(FIXED_BYTES + path.len());
        output.extend_from_slice(MAGIC);
        output.extend_from_slice(&(path.len() as u32).to_le_bytes());
        output.extend_from_slice(path);
        output.extend_from_slice(&self.digest);
        let checksum = Sha256::digest(&output);
        output.extend_from_slice(&checksum);
        output
    }

    fn decode(bytes: &[u8]) -> io::Result<Self> {
        if bytes.starts_with(MAGIC_V2) {
            return Self::decode_v2(bytes);
        }
        Self::decode_v1(bytes)
    }

    // The only decoder released readers have: anything else, including V2,
    // is an invalid selection.
    fn decode_v1(bytes: &[u8]) -> io::Result<Self> {
        let invalid = || io::Error::new(io::ErrorKind::InvalidData, "invalid checkpoint selection");
        if bytes.len() < FIXED_BYTES || bytes.len() > MAX_V1_BYTES || &bytes[..8] != MAGIC {
            return Err(invalid());
        }
        let length =
            u32::from_le_bytes(bytes[8..12].try_into().expect("four-byte length")) as usize;
        if length > MAX_PATH_BYTES || FIXED_BYTES.checked_add(length) != Some(bytes.len()) {
            return Err(invalid());
        }
        let checksum_offset = bytes.len() - 32;
        if Sha256::digest(&bytes[..checksum_offset]).as_slice() != &bytes[checksum_offset..] {
            return Err(invalid());
        }
        let checkpoint = PathBuf::from(OsString::from_vec(bytes[12..12 + length].to_vec()));
        let digest = bytes[12 + length..checksum_offset]
            .try_into()
            .expect("verified digest length");
        Self::new(checkpoint, digest).map_err(|_| invalid())
    }
}

pub(super) fn path(store: &Path) -> PathBuf {
    store.join(NAME)
}

// Refuse symlinks and avoid blocking on a FIFO. The containing directory is
// still required to be trusted; external path replacement is unsupported.
pub(super) fn open_regular(path: &Path) -> io::Result<File> {
    use rustix::fs::{Mode, OFlags, open};
    let fd = open(
        path,
        OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NOFOLLOW | OFlags::NONBLOCK,
        Mode::empty(),
    )?;
    let file = File::from(fd);
    if !file.metadata()?.is_file() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "checkpoint selection must be a regular file",
        ));
    }
    Ok(file)
}

/// Loads a selection for a caller that only understands a base checkpoint.
/// A manifest with delta runs is refused rather than opened from its base.
pub(super) fn load(store: &Path) -> io::Result<Option<Selection>> {
    let selection = load_with_deltas(store)?;
    if selection
        .as_ref()
        .is_some_and(|selected| selected.deltas.is_some())
    {
        return Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "managed selection lists delta runs; this open path does not support them",
        ));
    }
    Ok(selection)
}

/// Loads a selection, including any delta runs, for a delta-aware caller.
pub(super) fn load_with_deltas(store: &Path) -> io::Result<Option<Selection>> {
    let file = match open_regular(&path(store)) {
        Ok(file) => file,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error),
    };
    if file.metadata()?.len() > MAX_BYTES as u64 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "checkpoint selection too large",
        ));
    }
    let mut bytes = Vec::new();
    file.take((MAX_BYTES + 1) as u64).read_to_end(&mut bytes)?;
    Selection::decode(&bytes).map(Some)
}

pub(super) fn require_unchanged(store: &Path, expected: &Option<Selection>) -> io::Result<()> {
    if &load(store)? != expected {
        return Err(crate::record::invalid_data(
            "managed checkpoint selection changed during rebuild",
        ));
    }
    Ok(())
}

pub(super) fn synchronize(store: &Path) -> io::Result<()> {
    synchronize_with(store, File::sync_all, sync_ancestors)
}

// A durable file name also depends on the directory entries naming all of
// its ancestors. Call only with an absolute, resolved directory path.
pub(super) fn sync_ancestors(directory: &Path) -> io::Result<()> {
    crate::directory::sync_existing(directory)
}

#[cfg(test)]
pub(super) fn sync_ancestors_with(
    directory: &Path,
    sync: impl FnMut(&Path) -> io::Result<()>,
) -> io::Result<()> {
    crate::directory::sync_existing_with(directory, sync)
}

pub(super) fn synchronize_with(
    store: &Path,
    sync_file: impl FnOnce(&File) -> io::Result<()>,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
) -> io::Result<()> {
    let file = open_regular(&path(store))?;
    sync_file(&file)?;
    sync_parent(store)
}

// The caller holds the exclusive store lock and verified the previous
// selection. Stage and replacement are in the same directory/filesystem.
pub(super) fn publish(
    store: &Path,
    selection: &Selection,
    before_rename: impl FnOnce() -> io::Result<()>,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
) -> io::Result<()> {
    publish_tracked(
        store,
        selection,
        before_rename,
        sync_parent,
        &Default::default(),
    )
}

pub(super) fn publish_tracked(
    store: &Path,
    selection: &Selection,
    before_rename: impl FnOnce() -> io::Result<()>,
    sync_parent: impl FnOnce(&Path) -> io::Result<()>,
    tracker: &crate::publication_outcome::Tracker,
) -> io::Result<()> {
    let (mut stage, mut file) = crate::staging::Stage::file(store)?;
    file.write_all(&selection.encode())?;
    file.sync_all()?;
    drop(file);
    before_rename()?;
    tracker.begin_publication();
    stage.replace_file(&path(store))?;
    sync_parent(store)?;
    stage.publication_synchronized();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn codec_roundtrips_non_utf8_and_rejects_every_single_byte_mutation_and_truncation() {
        let path = PathBuf::from(OsString::from_vec(b"/tmp/check-\xff".to_vec()));
        let original = Selection::new(path, [37; 32]).unwrap();
        let encoded = original.encode();
        assert_eq!(Selection::decode(&encoded).unwrap(), original);
        for length in 0..encoded.len() {
            assert!(
                Selection::decode(&encoded[..length]).is_err(),
                "truncated at {length}"
            );
        }
        for index in 0..encoded.len() {
            let mut damaged = encoded.clone();
            damaged[index] ^= 1;
            assert!(Selection::decode(&damaged).is_err(), "damaged at {index}");
        }
        let mut trailing = encoded;
        trailing.push(0);
        assert!(Selection::decode(&trailing).is_err());
    }

    fn chain(runs: &[(u64, u64)]) -> DeltaChain {
        DeltaChain {
            log_id: [9; LOG_ID_BYTES],
            runs: runs
                .iter()
                .enumerate()
                .map(|(i, (parent, boundary))| DeltaRef {
                    path: PathBuf::from(format!("/tmp/delta-{i}")),
                    digest: [i as u8; 32],
                    parent: *parent,
                    boundary: *boundary,
                    entries: 3 + i as u64,
                    file_bytes: 200 + i as u64,
                })
                .collect(),
        }
    }

    #[test]
    fn v2_roundtrips_rejects_damage_and_is_invalid_to_a_v1_reader() {
        let base = Selection::new(PathBuf::from("/tmp/base"), [7; 32]).unwrap();
        assert_eq!(base.encode(), base.encode_v1(), "no deltas keeps V1 bytes");
        assert!(base.encode().starts_with(MAGIC));
        let selected = base
            .with_deltas(Some(chain(&[(100, 150), (150, 400)])))
            .unwrap();
        let encoded = selected.encode();
        assert!(encoded.starts_with(MAGIC_V2));
        assert_eq!(Selection::decode(&encoded).unwrap(), selected);
        assert_eq!(selected.encoded_len(), encoded.len() as u64);
        // Released readers decode V1 only and refuse the manifest.
        assert_eq!(
            Selection::decode_v1(&encoded).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        for length in 0..encoded.len() {
            assert!(Selection::decode(&encoded[..length]).is_err(), "{length}");
        }
        for index in 0..encoded.len() {
            let mut damaged = encoded.clone();
            damaged[index] ^= 1;
            assert!(Selection::decode(&damaged).is_err(), "damaged at {index}");
        }
        let mut unknown = encoded.clone();
        unknown[7] = b'3';
        assert!(Selection::decode(&unknown).is_err());
    }

    #[test]
    fn base_only_load_refuses_a_manifest_with_deltas() {
        let root = tempfile::tempdir().unwrap();
        let store = std::fs::canonicalize(root.path()).unwrap();
        let base = Selection::new(store.join("base"), [7; 32]).unwrap();
        publish(&store, &base, || Ok(()), |_| Ok(())).unwrap();
        assert_eq!(load(&store).unwrap(), Some(base.clone()));
        let mut runs = chain(&[(10, 20)]);
        runs.runs[0].path = store.join("delta-0");
        let selected = base.with_deltas(Some(runs)).unwrap();
        publish(&store, &selected, || Ok(()), |_| Ok(())).unwrap();
        assert_eq!(load(&store).unwrap_err().kind(), io::ErrorKind::Unsupported);
        assert_eq!(load_with_deltas(&store).unwrap(), Some(selected));
    }

    #[test]
    fn delta_chains_must_be_contiguous_increasing_and_bounded() {
        let base = Selection::new(PathBuf::from("/tmp/base"), [7; 32]).unwrap();
        for runs in [
            vec![],
            vec![(5, 5)],
            vec![(6, 5)],
            vec![(1, 2), (3, 4)],
            vec![(1, 2), (2, 2)],
        ] {
            assert!(base.with_deltas(Some(chain(&runs))).is_err(), "{runs:?}");
        }
        let too_many: Vec<_> = (0..=MAX_DELTA_RUNS as u64)
            .map(|i| (i + 1, i + 2))
            .collect();
        assert!(base.with_deltas(Some(chain(&too_many))).is_err());
        let mut repeated = chain(&[(1, 2), (2, 3)]);
        repeated.runs[1].path = repeated.runs[0].path.clone();
        assert!(base.with_deltas(Some(repeated)).is_err());
        let mut same_as_base = chain(&[(1, 2)]);
        same_as_base.runs[0].path = PathBuf::from("/tmp/base");
        assert!(base.with_deltas(Some(same_as_base)).is_err());
        let max: Vec<_> = (0..MAX_DELTA_RUNS as u64).map(|i| (i + 1, i + 2)).collect();
        let selected = base.with_deltas(Some(chain(&max))).unwrap();
        assert_eq!(Selection::decode(&selected.encode()).unwrap(), selected);
    }

    #[test]
    fn codec_rejects_invalid_paths_even_with_valid_checksums() {
        for bytes in [b"".as_slice(), b"relative", b"/", b"/nul\0byte"] {
            assert!(
                Selection::new(PathBuf::from(OsString::from_vec(bytes.to_vec())), [0; 32]).is_err()
            );
            let mut encoded = Vec::new();
            encoded.extend_from_slice(MAGIC);
            encoded.extend_from_slice(&(bytes.len() as u32).to_le_bytes());
            encoded.extend_from_slice(bytes);
            encoded.extend_from_slice(&[0; 32]);
            let checksum = Sha256::digest(&encoded);
            encoded.extend_from_slice(&checksum);
            assert!(Selection::decode(&encoded).is_err());
        }
        assert!(
            Selection::new(
                PathBuf::from(format!("/{}", "a".repeat(MAX_PATH_BYTES))),
                [0; 32]
            )
            .is_err()
        );
    }

    #[test]
    fn every_ancestor_is_synced_bottom_up_and_errors_stop_publication() {
        let root = tempfile::tempdir().unwrap();
        let directory = root.path().join("one").join("two");
        std::fs::create_dir_all(&directory).unwrap();
        let directory = std::fs::canonicalize(directory).unwrap();
        let ancestors = directory
            .ancestors()
            .map(Path::to_path_buf)
            .collect::<Vec<_>>();
        for fail_at in 0..ancestors.len() {
            let mut seen = Vec::new();
            let result = sync_ancestors_with(&directory, |path| {
                seen.push(path.to_path_buf());
                if seen.len() - 1 == fail_at {
                    Err(io::Error::other("injected directory sync failure"))
                } else {
                    Ok(())
                }
            });
            assert!(result.is_err());
            assert_eq!(seen, ancestors[..=fail_at]);
        }
        let mut seen = Vec::new();
        sync_ancestors_with(&directory, |path| {
            seen.push(path.to_path_buf());
            Ok(())
        })
        .unwrap();
        assert_eq!(seen, ancestors);
    }
}
