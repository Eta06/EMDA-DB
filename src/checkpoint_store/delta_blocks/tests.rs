use super::*;
use std::collections::BTreeMap;

type Model = BTreeMap<Vec<u8>, Option<ValueLocation>>;

struct Rng(u64);
impl Rng {
    fn next(&mut self, n: u64) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0 % n
    }
    fn key(&mut self) -> Vec<u8> {
        let len = [1, 3, 16, 40, 200, 1023, 1024][self.next(7) as usize];
        (0..len).map(|_| b'a' + self.next(6) as u8).collect()
    }
}

const LIMITS: OpenLimits = OpenLimits {
    max_file_bytes: 1 << 30,
    max_directory_bytes: 1 << 24,
    max_blocks: 1 << 20,
};

fn header(parent: u64, boundary: u64) -> RunHeader {
    RunHeader {
        level: 0,
        log_id: [4; 16],
        parent,
        boundary,
        prefix_digest: [6; 32],
    }
}

fn model(rng: &mut Rng, count: usize, parent: u64, boundary: u64) -> Model {
    let mut model = Model::new();
    while model.len() < count {
        let key = rng.key();
        let location = (rng.next(4) != 0).then(|| {
            let offset = parent + rng.next(boundary - parent - 10);
            ValueLocation::new(offset, rng.next(10) as usize, rng.next(1 << 31) as u32)
        });
        model.insert(key, location);
    }
    model
}

fn entries(
    model: &Model,
) -> impl Iterator<Item = io::Result<(Box<[u8]>, Option<ValueLocation>)>> + '_ {
    model
        .iter()
        .map(|(k, v)| Ok((k.clone().into_boxed_slice(), *v)))
}

fn write(
    dir: &Path,
    name: &str,
    header: RunHeader,
    model: &Model,
) -> (std::path::PathBuf, Written) {
    let path = dir.join(name);
    let written = write_new(&path, header, 1 << 24, entries(model)).unwrap();
    (path, written)
}

fn collect(run: &BlockRun) -> Model {
    run.stream()
        .map(|entry| entry.map(|(k, v)| (k.into_vec(), v)))
        .collect::<io::Result<_>>()
        .unwrap()
}

#[test]
fn borrowed_overlay_and_owned_merge_entries_write_identical_runs() {
    let dir = tempfile::tempdir().unwrap();
    let changes = model(&mut Rng(0xcafe), 1024, 1000, 1_000_000);
    let header = header(1000, 1_000_000);
    let (owned, _) = write(dir.path(), "owned", header, &changes);
    let borrowed = dir.path().join("borrowed");
    let written = write_new(
        &borrowed,
        header,
        1 << 24,
        changes.iter().map(|(k, v)| Ok((k.as_slice(), *v))),
    )
    .unwrap();
    assert_eq!(
        std::fs::read(owned).unwrap(),
        std::fs::read(&borrowed).unwrap()
    );
    let run = BlockRun::open(&borrowed, written, LIMITS).unwrap();
    assert!(run.block_count() > 10);
    assert_eq!(collect(&run), changes);
}

#[test]
fn roundtrip_stream_and_point_reads_match_the_model() {
    let dir = tempfile::tempdir().unwrap();
    let mut rng = Rng(0xabcdef);
    let model = model(&mut rng, 3_000, 1_000, 1_000_000);
    let (path, written) = write(dir.path(), "run", header(1_000, 1_000_000), &model);
    assert_eq!(written.entries, 3_000);
    assert_eq!(std::fs::metadata(&path).unwrap().len(), written.file_bytes);
    let run = BlockRun::open(&path, written, LIMITS).unwrap();
    assert!(run.block_count() > 10);
    assert_eq!(run.header, header(1_000, 1_000_000));
    assert_eq!(collect(&run), model);
    for (key, location) in &model {
        assert_eq!(run.get(key).unwrap(), Some(*location));
    }
    for _ in 0..500 {
        let probe = rng.key();
        assert_eq!(run.get(&probe).unwrap(), model.get(&probe).copied());
    }
}

#[test]
fn layout_damage_fails_the_open_and_data_damage_fails_the_block() {
    let dir = tempfile::tempdir().unwrap();
    let mut rng = Rng(0x1234);
    // Small enough to flip every byte quickly, large enough for several
    // blocks so the directory and block boundaries are covered.
    let model = model(&mut rng, 60, 10, 100_000);
    let (path, written) = write(dir.path(), "run", header(10, 100_000), &model);
    assert!(
        BlockRun::open(&path, written, LIMITS)
            .unwrap()
            .block_count()
            >= 3
    );
    let original = std::fs::read(&path).unwrap();
    let data = u64_at(&original, 96) as usize;
    // Keep every single-byte fault and reopen, without truncating and
    // rewriting the entire run for each byte under concurrent sync load.
    let file = std::fs::OpenOptions::new().write(true).open(&path).unwrap();
    for (index, &byte) in original.iter().enumerate() {
        file.write_all_at(&[byte ^ 0x10], index as u64).unwrap();
        let opened = BlockRun::open(&path, written, LIMITS);
        if (HEADER_BYTES..HEADER_BYTES + data).contains(&index) {
            // Data bytes are checked when their block is read.
            let run = opened.unwrap();
            assert!(
                run.stream().any(|entry| entry.is_err()),
                "data byte {index}"
            );
        } else {
            assert!(opened.is_err(), "layout byte {index} was accepted");
        }
        file.write_all_at(&[byte], index as u64).unwrap();
    }
    drop(file);
    assert_eq!(std::fs::read(&path).unwrap(), original);
    std::fs::write(&path, &original[..original.len() - 1]).unwrap();
    assert!(BlockRun::open(&path, written, LIMITS).is_err());
    let mut longer = original.clone();
    longer.push(0);
    std::fs::write(&path, &longer).unwrap();
    assert!(BlockRun::open(&path, written, LIMITS).is_err());
    std::fs::write(&path, &original).unwrap();
    // Every recorded value must match the manifest exactly.
    for wrong in [
        Written {
            digest: [0; 32],
            ..written
        },
        Written {
            file_bytes: written.file_bytes + 1,
            ..written
        },
        Written {
            entries: written.entries + 1,
            ..written
        },
    ] {
        assert!(BlockRun::open(&path, wrong, LIMITS).is_err());
    }
    BlockRun::open(&path, written, LIMITS).unwrap();
}

/// Rewrites the directory (and optionally a block) and re-signs everything,
/// so only the structural checks can refuse it.
fn resign(
    original: &[u8],
    edit: impl FnOnce(&mut Vec<u8>, &mut Vec<u8>, &mut Vec<u8>),
) -> (Vec<u8>, Written) {
    let data = u64_at(original, 96) as usize;
    let directory_len = u64_at(original, original.len() - TRAILER_BYTES) as usize;
    let mut head = original[..HEADER_BYTES].to_vec();
    let mut body = original[HEADER_BYTES..HEADER_BYTES + data].to_vec();
    let mut directory = original[HEADER_BYTES + data..HEADER_BYTES + data + directory_len].to_vec();
    edit(&mut head, &mut body, &mut directory);
    head[96..104].copy_from_slice(&(body.len() as u64).to_le_bytes());
    let mut meta = Sha256::new();
    meta.update(&head);
    meta.update(&directory);
    let digest: [u8; 32] = meta.finalize().into();
    let mut out = head;
    out.extend_from_slice(&body);
    out.extend_from_slice(&directory);
    out.extend_from_slice(&(directory.len() as u64).to_le_bytes());
    out.extend_from_slice(&digest);
    let entries = u64_at(&out, 80);
    let written = Written {
        digest,
        file_bytes: out.len() as u64,
        entries,
    };
    (out, written)
}

#[test]
fn re_signed_structural_errors_are_refused() {
    let dir = tempfile::tempdir().unwrap();
    let mut rng = Rng(0x77);
    // Short keys so each block's directory entry has a known shape.
    let mut model = Model::new();
    for n in 0..2_000u32 {
        model.insert(
            format!("k{n:06}").into_bytes(),
            Some(ValueLocation::new(500, 4, n)),
        );
    }
    let _ = &mut rng;
    let (path, written) = write(dir.path(), "run", header(100, 1_000), &model);
    let original = std::fs::read(&path).unwrap();
    BlockRun::open(&path, written, LIMITS).unwrap();
    let entry = 2 + 7 + DIRECTORY_FIXED - 2; // one directory entry for a 7-byte key
    type Edit = Box<dyn Fn(&mut Vec<u8>, &mut Vec<u8>, &mut Vec<u8>)>;
    let open_cases: Vec<(&str, Edit)> = vec![
        (
            "second offset shifted",
            Box::new(move |_, _, d| d[entry + 2 + 7] ^= 1),
        ),
        (
            "entry count changed",
            Box::new(move |_, _, d| d[2 + 7 + 12] ^= 1),
        ),
        ("header entries changed", Box::new(|h, _, _| h[80] ^= 1)),
        ("block count changed", Box::new(|h, _, _| h[88] ^= 1)),
        (
            "first keys unordered",
            Box::new(move |_, _, d| d[entry + 2] = b'a'),
        ),
        ("directory trailing byte", Box::new(|_, _, d| d.push(0))),
        (
            "empty range",
            Box::new(|h, _, _| h[40..48].copy_from_slice(&100u64.to_le_bytes())),
        ),
        ("unknown codec", Box::new(|h, _, _| h[8] = 9)),
    ];
    for (name, edit) in open_cases {
        let (bytes, written) = resign(&original, edit);
        std::fs::write(&path, &bytes).unwrap();
        assert!(BlockRun::open(&path, written, LIMITS).is_err(), "{name}");
    }
    // A re-signed block that disagrees with its directory fails when read.
    let (bytes, written) = resign(&original, |_, body, directory| {
        // Make the first entry's key differ from the directory's first key,
        // and re-sign the block digest.
        body[2 + 6] ^= 1;
        let length = u32_at(directory, 2 + 7 + 8) as usize;
        let digest = Sha256::digest(&body[..length]);
        directory[2 + 7 + 16..2 + 7 + 48].copy_from_slice(&digest);
    });
    std::fs::write(&path, &bytes).unwrap();
    let run = BlockRun::open(&path, written, LIMITS).unwrap();
    assert!(run.read_block(0).is_err());
    // A non-canonical tombstone, re-signed, fails when read.
    let mut tomb = Model::new();
    tomb.insert(b"t".to_vec(), None);
    let (tpath, twritten) = write(dir.path(), "tomb", header(100, 1_000), &tomb);
    let original = std::fs::read(&tpath).unwrap();
    let (bytes, written) = resign(&original, |_, body, directory| {
        body[2 + 1] = 1; // tombstone offset
        let digest = Sha256::digest(&body[..]);
        directory[2 + 1 + 16..2 + 1 + 48].copy_from_slice(&digest);
    });
    let _ = twritten;
    std::fs::write(&tpath, &bytes).unwrap();
    let run = BlockRun::open(&tpath, written, LIMITS).unwrap();
    assert!(run.read_block(0).is_err());
}

#[test]
fn point_reads_require_a_valid_whole_block_even_after_a_match() {
    let dir = tempfile::tempdir().unwrap();
    let location = ValueLocation::new(101, 2, 3);
    let model = Model::from([
        (b"a".to_vec(), Some(location)),
        (b"c".to_vec(), None),
        (b"z".to_vec(), None),
    ]);
    let (path, written) = write(dir.path(), "run", header(100, 1_000), &model);
    let original = std::fs::read(&path).unwrap();
    let run = BlockRun::open(&path, written, LIMITS).unwrap();
    assert_eq!(run.get(b"a").unwrap(), Some(Some(location)));
    assert_eq!(run.get(b"b").unwrap(), None);
    assert_eq!(run.get(b"c").unwrap(), Some(None));
    drop(run);

    // The final tombstone has an invalid checksum field. Re-sign its block
    // and directory so only the decoder can catch it.
    let (bytes, written) = resign(&original, |_, body, directory| {
        *body.last_mut().unwrap() = 1;
        let digest = Sha256::digest(&body[..]);
        directory[2 + 1 + 16..].copy_from_slice(&digest);
    });
    std::fs::write(&path, bytes).unwrap();
    let run = BlockRun::open(&path, written, LIMITS).unwrap();
    for key in [b"a", b"b", b"c"] {
        assert_eq!(run.get(key).unwrap_err().kind(), io::ErrorKind::InvalidData);
    }
    assert!(run.stream().next().unwrap().is_err());
}

#[test]
fn impossible_block_counts_are_rejected_before_entry_allocation() {
    let dir = tempfile::tempdir().unwrap();
    let model = Model::from([(b"a".to_vec(), None)]);
    let (path, _) = write(dir.path(), "run", header(100, 1_000), &model);
    let original = std::fs::read(&path).unwrap();
    for count in [2, u32::MAX] {
        let (bytes, written) = resign(&original, |head, _, directory| {
            head[80..88].copy_from_slice(&u64::from(count).to_le_bytes());
            directory[2 + 1 + 12..2 + 1 + 16].copy_from_slice(&count.to_le_bytes());
        });
        std::fs::write(&path, bytes).unwrap();
        assert_eq!(
            BlockRun::open(&path, written, LIMITS).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }

    // Keep the header and total count valid, but claim two entries in the
    // last block, which only has room for one minimum-size entry.
    let full = TARGET_BLOCK.div_ceil(MIN_ENTRY);
    let keys: Model = (0..=full)
        .map(|i| (vec![u8::try_from(i).unwrap()], None))
        .collect();
    let (path, _) = write(dir.path(), "two", header(100, 1_000), &keys);
    let original = std::fs::read(&path).unwrap();
    let (bytes, written) = resign(&original, |_, _, directory| {
        let (first, last) = directory.split_at_mut(DIRECTORY_FIXED + 1);
        first[15..19].copy_from_slice(&((full - 1) as u32).to_le_bytes());
        last[15..19].copy_from_slice(&2u32.to_le_bytes());
    });
    std::fs::write(&path, bytes).unwrap();
    assert_eq!(
        BlockRun::open(&path, written, LIMITS).unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
}

#[test]
fn limits_refuse_before_reading_the_directory() {
    let dir = tempfile::tempdir().unwrap();
    let mut rng = Rng(0x99);
    let model = model(&mut rng, 1_000, 10, 100_000);
    let (path, written) = write(dir.path(), "run", header(10, 100_000), &model);
    let run = BlockRun::open(&path, written, LIMITS).unwrap();
    let blocks = run.block_count() as u64;
    drop(run);
    for limits in [
        OpenLimits {
            max_file_bytes: written.file_bytes - 1,
            ..LIMITS
        },
        OpenLimits {
            max_blocks: blocks - 1,
            ..LIMITS
        },
        OpenLimits {
            max_directory_bytes: 100,
            ..LIMITS
        },
    ] {
        assert!(
            BlockRun::open(&path, written, limits).is_err(),
            "{limits:?}"
        );
    }
    // The writer enforces its directory limit and removes its own file.
    let small = dir.path().join("small");
    assert!(write_new(&small, header(10, 100_000), 100, entries(&model)).is_err());
    assert!(!small.exists());
    // Unordered input and an empty run are refused, leaving no file.
    let unordered: Vec<io::Result<RunEntry>> = vec![
        Ok((Box::from(&b"b"[..]), None)),
        Ok((Box::from(&b"a"[..]), None)),
    ];
    assert!(write_new(&small, header(10, 100_000), 1 << 20, unordered).is_err());
    assert!(!small.exists());
    assert!(
        write_new(
            &small,
            header(10, 100_000),
            1 << 20,
            Vec::<io::Result<RunEntry>>::new()
        )
        .is_err()
    );
    assert!(!small.exists());
}

#[test]
fn merge_keeps_the_newest_change_and_tombstones() {
    let dir = tempfile::tempdir().unwrap();
    let mut rng = Rng(0x4242);
    let ranges = [(100, 10_000), (10_000, 50_000), (50_000, 90_000)];
    let mut expected = Model::new();
    let mut runs = Vec::new();
    let mut shared: Vec<Vec<u8>> = Vec::new();
    for (index, (parent, boundary)) in ranges.into_iter().enumerate() {
        let mut part = model(&mut rng, 600, parent, boundary);
        // Keys repeated across runs: rewritten, deleted, written again.
        for key in &shared {
            let location = (index != 1).then(|| ValueLocation::new(parent + 5, 3, index as u32));
            part.insert(key.clone(), location);
        }
        if index == 0 {
            shared = part.keys().take(80).cloned().collect();
        }
        expected.extend(part.clone());
        let (path, written) = write(
            dir.path(),
            &format!("run{index}"),
            header(parent, boundary),
            &part,
        );
        runs.push(BlockRun::open(&path, written, LIMITS).unwrap());
    }
    let refs: Vec<&BlockRun> = runs.iter().collect();
    let merged: Model = merge(&refs)
        .unwrap()
        .map(|entry| entry.map(|(k, v)| (k.into_vec(), v)))
        .collect::<io::Result<_>>()
        .unwrap();
    assert_eq!(merged, expected);
    assert!(merged.values().any(Option::is_none), "tombstones are kept");
    // Written as one run covering the whole range, it reads back equal and
    // matches a second, independent merge stream entry by entry.
    let output = dir.path().join("merged");
    let combined = RunHeader {
        level: 1,
        parent: ranges[0].0,
        boundary: ranges[2].1,
        ..header(0, 1)
    };
    let written = write_new(&output, combined, 1 << 24, merge(&refs).unwrap()).unwrap();
    let out = BlockRun::open(&output, written, LIMITS).unwrap();
    assert_eq!(out.header.level, 1);
    let mut again = merge(&refs).unwrap();
    for entry in out.stream() {
        assert_eq!(entry.unwrap(), again.next().unwrap().unwrap());
    }
    assert!(again.next().is_none());
    // Gaps, reversed order and another log are refused.
    assert!(merge(&[refs[0], refs[2]]).is_err());
    assert!(merge(&[refs[1], refs[0]]).is_err());
    let mut other = model(&mut rng, 10, 90_000, 95_000);
    other.insert(b"zz".to_vec(), None);
    let (path, written) = write(
        dir.path(),
        "other",
        RunHeader {
            log_id: [9; 16],
            ..header(90_000, 95_000)
        },
        &other,
    );
    let foreign = BlockRun::open(&path, written, LIMITS).unwrap();
    assert!(merge(&[refs[2], &foreign]).is_err());
}

#[test]
fn a_damaged_input_stops_the_merge_and_leaves_no_output() {
    let dir = tempfile::tempdir().unwrap();
    let mut rng = Rng(0x5151);
    let first = model(&mut rng, 500, 10, 1_000);
    let second = model(&mut rng, 500, 1_000, 2_000);
    let (p1, w1) = write(dir.path(), "a", header(10, 1_000), &first);
    let (p2, w2) = write(dir.path(), "b", header(1_000, 2_000), &second);
    let mut bytes = std::fs::read(&p2).unwrap();
    bytes[HEADER_BYTES + 50] ^= 1;
    std::fs::write(&p2, &bytes).unwrap();
    let a = BlockRun::open(&p1, w1, LIMITS).unwrap();
    let b = BlockRun::open(&p2, w2, LIMITS).unwrap();
    let output = dir.path().join("merged");
    let combined = RunHeader {
        level: 1,
        ..header(10, 2_000)
    };
    assert!(write_new(&output, combined, 1 << 24, merge(&[&a, &b]).unwrap()).is_err());
    assert!(!output.exists());
}

// Damages one byte in every block of an open run, under the handle.
fn damage_every_block(path: &Path, run: &BlockRun) {
    use std::os::unix::fs::FileExt;
    let file = std::fs::OpenOptions::new().write(true).open(path).unwrap();
    for info in &run.blocks {
        let at = HEADER_BYTES as u64 + info.offset + u64::from(info.length / 2);
        let mut byte = [0_u8];
        run.file.read_exact_at(&mut byte, at).unwrap();
        file.write_all_at(&[byte[0] ^ 0x55], at).unwrap();
    }
    file.sync_all().unwrap();
}

#[test]
fn the_key_filter_is_built_only_by_a_complete_verified_stream() {
    let dir = tempfile::tempdir().unwrap();
    let mut rng = Rng(0x5eed);
    let model = model(&mut rng, 2_000, 1_000, 1_000_000);
    let (path, written) = write(dir.path(), "run", header(1_000, 1_000_000), &model);
    let run = BlockRun::open(&path, written, LIMITS).unwrap();
    assert_eq!(run.filter_bytes(), 0, "open alone builds no filter");
    // A partial stream builds none.
    assert_eq!(run.stream().take(10).count(), 10);
    assert_eq!(run.filter_bytes(), 0);
    assert_eq!(collect(&run), model);
    // About 10 bits per key.
    assert_eq!(run.filter_bytes(), (2_000 * 10_usize).div_ceil(64) * 8);
    // No false negatives: every key and tombstone is still found.
    for (key, location) in &model {
        assert_eq!(run.get(key).unwrap(), Some(*location));
    }
    // A stream after the filter exists builds nothing new and agrees.
    assert_eq!(collect(&run), model);

    // With every block damaged, a lookup that reads a block fails, so a
    // successful miss proves the filter skipped the read. Keys outside the
    // model's alphabet are absent.
    damage_every_block(&path, &run);
    let skipped = (0..10_000)
        .filter(|n| run.get(format!("zz-absent-{n}").as_bytes()).is_ok())
        .count();
    assert!(
        skipped >= 9_700,
        "only {skipped} of 10000 misses skipped the read"
    );
    let present = model.keys().next().unwrap();
    assert!(
        run.get(present).is_err(),
        "present keys still read and verify the block"
    );
}

#[test]
fn a_failed_stream_builds_no_filter() {
    let dir = tempfile::tempdir().unwrap();
    let mut rng = Rng(0xfeed);
    let model = model(&mut rng, 2_000, 1_000, 1_000_000);
    let (path, written) = write(dir.path(), "run", header(1_000, 1_000_000), &model);
    let run = BlockRun::open(&path, written, LIMITS).unwrap();
    damage_every_block(&path, &run);
    assert!(run.stream().any(|entry| entry.is_err()));
    assert!(run.stream().collect::<io::Result<Vec<_>>>().is_err());
    assert_eq!(run.filter_bytes(), 0);
    assert!(
        run.get(b"zz-absent").is_err(),
        "without a filter a miss reads the block"
    );
}

#[test]
fn borrowed_comparison_requires_an_exact_match_before_installing_the_filter() {
    let dir = tempfile::tempdir().unwrap();
    let changes = model(&mut Rng(0xcafe), 1024, 1000, 1_000_000);
    let (path, written) = write(dir.path(), "run", header(1000, 1_000_000), &changes);
    let run = BlockRun::open(&path, written, LIMITS).unwrap();
    let expected = || changes.iter().map(|(key, value)| (key.as_slice(), *value));
    assert!(
        !run.matches_entries(expected().take(changes.len() - 1))
            .unwrap()
    );
    assert!(
        !run.matches_entries(expected().chain(expected().take(1)))
            .unwrap()
    );
    assert!(!run.matches_entries(expected().rev()).unwrap());
    assert!(
        !run.matches_entries(expected().map(|(key, _)| (key, None)))
            .unwrap()
    );
    assert_eq!(run.filter_bytes(), 0);
    assert!(run.matches_entries(expected()).unwrap());
    let reference = BlockRun::open(&path, written, LIMITS).unwrap();
    assert_eq!(collect(&reference), changes);
    assert_eq!(
        run.filter.get().unwrap().bits,
        reference.filter.get().unwrap().bits
    );

    let fresh = BlockRun::open(&path, written, LIMITS).unwrap();
    assert!(run.blocks.len() > 1);
    let mut bytes = std::fs::read(&path).unwrap();
    bytes[HEADER_BYTES + run.blocks.last().unwrap().offset as usize] ^= 1;
    std::fs::write(&path, bytes).unwrap();
    for candidate in [&fresh, &run] {
        assert_eq!(
            candidate.matches_entries(expected()).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }
    assert_eq!(fresh.filter_bytes(), 0);
}
