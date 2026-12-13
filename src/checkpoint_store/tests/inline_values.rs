//! Experimental inline values (`EMDAIDX2`) in delta-mode base checkpoints.
use super::*;
use crate::BatchOperation;

// A delta-mode store over the v2 fixture ("base" = "acknowledged").
fn delta_fixture() -> (tempfile::TempDir, PathBuf) {
    let (dir, path, checkpoint, digest) = fixture();
    retry_lock(|| CheckpointStore::open(&path, &checkpoint, &digest))
        .unwrap()
        .rollover_managed(path.join("managed.emda-cp"))
        .unwrap();
    (dir, path)
}

fn open(path: &Path, inline: bool) -> CheckpointStore {
    let store = retry_lock(|| CheckpointStore::open_managed_with_deltas(path)).unwrap();
    store.set_delta_quota(Some(u64::MAX / 4)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_reclaim_reserve_options(true, true).unwrap();
    store.set_delta_inline_values(inline).unwrap();
    store
}

// Values on both sides of the 64-byte threshold, including empty.
fn value(n: u32) -> Vec<u8> {
    let len = [0, 1, 63, 64, 65, 300][n as usize % 6];
    (0..len).map(|i| (n as usize + i) as u8).collect()
}

fn key(n: u32) -> Vec<u8> {
    format!("inline-{n:05}").into_bytes()
}

fn write(store: &CheckpointStore, range: std::ops::Range<u32>) {
    let keys: Vec<_> = range.clone().map(key).collect();
    let values: Vec<_> = range.map(value).collect();
    let ops: Vec<_> = keys
        .iter()
        .zip(&values)
        .map(|(key, value)| BatchOperation::Put { key, value })
        .collect();
    store.write_batch(&ops).unwrap();
}

fn base_path(store: &CheckpointStore) -> PathBuf {
    store
        .read()
        .unwrap()
        .selection
        .as_ref()
        .unwrap()
        .checkpoint
        .clone()
}

fn magic(path: &Path) -> Vec<u8> {
    fs::read(path).unwrap()[..8].to_vec()
}

fn check(store: &CheckpointStore, range: std::ops::Range<u32>) {
    for n in range.clone() {
        assert_eq!(store.get(&key(n)).unwrap(), Some(value(n)), "{n}");
    }
    let keys: Vec<_> = range.clone().map(key).collect();
    let refs: Vec<&[u8]> = keys.iter().map(Vec::as_slice).collect();
    let values = store.get_many(&refs).unwrap();
    for (n, got) in range.zip(values) {
        assert_eq!(got, Some(value(n)), "get_many {n}");
    }
    assert_eq!(
        store.get(b"base").unwrap().as_deref(),
        Some(&b"acknowledged"[..])
    );
}

// Folded into an inline base: reads are served from the verified block,
// every small value is inline and matches the log, and large ones are not.
fn folded_inline(path: &Path) -> CheckpointStore {
    let store = open(path, true);
    write(&store, 0..120);
    store.publish_delta().unwrap();
    write(&store, 120..240);
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    assert_eq!(store.delta_runs().unwrap(), 0);
    store
}

#[test]
fn fixed_stride_does_not_imply_fixed_key_length_or_value_storage() {
    // All entries occupy 84 bytes. Each shorter key is a proper prefix
    // of the next key. Empty inline and log-backed values add no payload.
    let (_dir, path) = delta_fixture();
    let store = open(&path, true);
    store.delete(b"base").unwrap();
    let mut expected = Vec::new();
    for n in 0..512u16 {
        let mut key = n.to_be_bytes().to_vec();
        if n % 4 < 2 {
            key.resize(16, 0);
        }
        expected.push((key.clone(), vec![n as u8; 66 - key.len()]));
        key.resize(66, 0xff);
        let len = if n % 2 == 0 { 0 } else { 65 };
        expected.push((key, vec![n as u8; len]));
    }
    for chunk in expected.chunks(256) {
        let ops: Vec<_> = chunk
            .iter()
            .map(|(key, value)| BatchOperation::Put { key, value })
            .collect();
        store.write_batch(&ops).unwrap();
    }
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    assert_eq!(store.audit_delta_inline_values().unwrap(), 768);
    drop(store);

    // The existing EMDAIDX2 base must also work with inline writes disabled.
    let reopened = open(&path, false);
    for (i, (key, value)) in expected.iter().enumerate() {
        let mut gap = key.clone();
        gap.push(0);
        assert_eq!(reopened.get(key).unwrap().as_ref(), Some(value));
        assert_eq!(reopened.get(&gap).unwrap(), None);
        let end = (i + 4).min(expected.len());
        let upper = expected.get(end).map(|(k, _)| k.as_slice());
        assert_eq!(
            reopened.scan(Some(&gap), upper, 4).unwrap(),
            expected[i + 1..end]
        );
    }
}

#[test]
fn folds_write_emdaidx2_and_reads_return_inline_values() {
    let (_dir, path) = delta_fixture();
    let store = folded_inline(&path);
    assert_eq!(magic(&base_path(&store)), b"EMDAIDX2");
    check(&store, 0..240);
    // 0, 1, 63 and 64-byte values (4 of every 6) and the 12-byte base value.
    assert_eq!(store.audit_delta_inline_values().unwrap(), 240 / 6 * 4 + 1);
    let scanned = store.scan(None, None, 1024).unwrap();
    assert_eq!(scanned.len(), 241);
    for (key_bytes, value_bytes) in &scanned {
        if key_bytes.as_slice() != b"base" {
            let n: u32 = std::str::from_utf8(&key_bytes[7..])
                .unwrap()
                .parse()
                .unwrap();
            assert_eq!(value_bytes, &value(n));
        }
    }
    drop(store);
    // Any reader opens it, inline or not; turning the writer off does not
    // change how an existing inline base is read.
    let reopened = open(&path, false);
    assert_eq!(magic(&base_path(&reopened)), b"EMDAIDX2");
    check(&reopened, 0..240);
}

#[test]
fn newer_versions_shadow_inline_values_and_snapshots_keep_theirs() {
    let (_dir, path) = delta_fixture();
    let store = folded_inline(&path);
    let snapshot = store.snapshot().unwrap();
    store.put(&key(2), b"newer").unwrap();
    store.delete(&key(3)).unwrap();
    assert_eq!(store.get(&key(2)).unwrap().as_deref(), Some(&b"newer"[..]));
    assert_eq!(store.get(&key(3)).unwrap(), None);
    assert_eq!(snapshot.get(&key(2)).unwrap(), Some(value(2)));
    assert_eq!(snapshot.get(&key(3)).unwrap(), Some(value(3)));
    let low = key(1);
    let high = key(5);
    let old = vec![(key(2), value(2)), (key(3), value(3)), (key(4), value(4))];
    let updated = vec![(key(2), b"newer".to_vec()), (key(4), value(4))];
    assert_eq!(snapshot.scan(Some(&low), Some(&high), 64).unwrap(), old);
    assert_eq!(store.scan(Some(&low), Some(&high), 64).unwrap(), updated);
    drop(snapshot);
    // A run over the inline base, then reopened.
    store.publish_delta().unwrap();
    assert_eq!(store.get(&key(2)).unwrap().as_deref(), Some(&b"newer"[..]));
    drop(store);
    let reopened = open(&path, true);
    assert_eq!(
        reopened.get(&key(2)).unwrap().as_deref(),
        Some(&b"newer"[..])
    );
    assert_eq!(reopened.get(&key(3)).unwrap(), None);
    assert_eq!(reopened.scan(Some(&low), Some(&high), 64).unwrap(), updated);
    // A read set over an inline base value detects a later change.
    let conflict = reopened.transaction_with_read_set(|tx| {
        assert_eq!(tx.get(&key(4))?, Some(value(4)));
        reopened.put(&key(4), b"changed")?;
        tx.put(b"other", b"x")
    });
    assert!(
        conflict.is_err(),
        "the read of an inline value is validated"
    );
}

#[test]
fn inline_point_sessions_respect_shadowing_and_read_set_conflicts() {
    let (_dir, path) = delta_fixture();
    let store = folded_inline(&path);
    store.put(&key(1), b"run").unwrap();
    store.delete(&key(2)).unwrap();
    store.publish_delta().unwrap();
    store.put(&key(3), b"overlay").unwrap();
    let snapshot = store.snapshot().unwrap();
    snapshot
        .with_point_session(|points| {
            for (n, expected) in [
                (1, Some(b"run".to_vec())),
                (2, None),
                (3, Some(b"overlay".to_vec())),
                (6, Some(vec![])),
            ] {
                assert_eq!(
                    points.get_admitted_with_peek(&key(n), |_| Ok(()), |_| {})?,
                    expected
                );
            }
            Ok(())
        })
        .unwrap();
    let conflict = store.transaction_with_read_set(|tx| {
        tx.put(&key(1), b"staged")?;
        tx.delete(&key(3))?;
        tx.with_point_session(|points| {
            assert_eq!(
                points.get_admitted_with_peek(&key(1), |_| Ok(()), |_| {})?,
                Some(b"staged".to_vec())
            );
            assert_eq!(
                points.get_admitted_with_peek(&key(3), |_| unreachable!(), |_| {})?,
                None
            );
            assert_eq!(
                points.get_admitted_with_peek(&key(7), |_| Ok(()), |_| {})?,
                Some(value(7))
            );
            Ok(())
        })?;
        store.put(&key(7), b"changed")
    });
    assert!(crate::is_transaction_conflict(&conflict.unwrap_err()));
}

// Semantics: an inline value is served from its verified checkpoint block,
// so damage done to the log afterwards under an open handle is not seen by
// that read (a value read from the log is checked and fails). Reopening
// verifies the whole log prefix and refuses the damaged log.
#[test]
fn inline_reads_do_not_see_later_log_damage_but_reopen_refuses_it() {
    let (_dir, path) = delta_fixture();
    let store = folded_inline(&path);
    let inline_key = key(3); // 64 bytes
    let large_key = key(4); // 65 bytes
    let inline_at = store
        .read()
        .unwrap()
        .view
        .location(&inline_key)
        .unwrap()
        .unwrap();
    let large_at = store
        .read()
        .unwrap()
        .view
        .location(&large_key)
        .unwrap()
        .unwrap();
    let log = fs::OpenOptions::new()
        .write(true)
        .open(path.join("records.log"))
        .unwrap();
    for location in [inline_at, large_at] {
        std::os::unix::fs::FileExt::write_all_at(&log, &[0xff], location.offset).unwrap();
    }
    log.sync_all().unwrap();
    assert_eq!(store.get(&inline_key).unwrap(), Some(value(3)));
    assert!(
        store.get(&large_key).is_err(),
        "a log read checks the value"
    );
    let expected = vec![(inline_key.clone(), value(3))];
    let bounds = (key(2), key(4));
    let lower = Some(bounds.0.as_slice());
    let upper = Some(bounds.1.as_slice());
    assert_eq!(store.scan(lower, upper, 64).unwrap(), expected);
    assert_eq!(
        store
            .read()
            .unwrap()
            .view
            .base
            .scan(lower, upper, 64)
            .unwrap(),
        expected
    );
    let snapshot = store.snapshot().unwrap();
    assert_eq!(snapshot.scan(lower, upper, 64).unwrap(), expected);
    assert!(store.scan(lower, None, 64).is_err());
    // Point sessions use the verified base after admission. Log-backed
    // values and the separate audit still check the damaged log.
    let admit = |length| {
        assert_eq!(length, 64);
        Ok(())
    };
    let no_peek = |_: &mut dyn FnMut(&[u8]) -> bool| panic!("inline read requested log hints");
    store
        .read()
        .unwrap()
        .view
        .base
        .with_point_session(|points| {
            assert_eq!(
                points.get_admitted_with_peek(&inline_key, admit, no_peek)?,
                Some(value(3))
            );
            assert!(
                points
                    .get_admitted_with_peek(&large_key, |_| Ok(()), |_| {})
                    .is_err()
            );
            Ok(())
        })
        .unwrap();
    snapshot
        .with_point_session(|points| {
            assert_eq!(
                points.get_admitted_with_peek(&inline_key, admit, no_peek)?,
                Some(value(3))
            );
            assert!(
                points
                    .get_admitted_with_peek(&large_key, |_| Ok(()), |_| {})
                    .is_err()
            );
            Ok(())
        })
        .unwrap();
    store
        .transaction(|tx| {
            tx.with_point_session(|points| {
                assert_eq!(
                    points.get_admitted_with_peek(&inline_key, admit, no_peek)?,
                    Some(value(3))
                );
                let rejected = points.get_admitted_with_peek(
                    &inline_key,
                    |_| Err(io::Error::other("denied")),
                    no_peek,
                );
                assert_eq!(rejected.unwrap_err().to_string(), "denied");
                // Hint the inline entry from a log-backed read. It must not be
                // cached as a bare location for the following visit.
                let first = points.visit_admitted_with_peek(
                    &key(5),
                    true,
                    |_| Ok(()),
                    |push| {
                        push(&inline_key);
                    },
                    |bytes, _| Ok(bytes.to_vec()),
                )?;
                assert_eq!(first, Some(value(5)));
                let nested = points.visit_admitted_with_peek(
                    &inline_key,
                    true,
                    admit,
                    no_peek,
                    |bytes, sub| {
                        for n in [235, 3] {
                            assert!(sub(
                                &key(n),
                                false,
                                &mut |_| Ok(()),
                                &mut |_| {},
                                &mut |owner| {
                                    assert_eq!(owner, value(n));
                                    Ok(())
                                }
                            )?);
                        }
                        // Nested lookups may have replaced the current checkpoint block.
                        Ok(bytes.to_vec())
                    },
                )?;
                assert_eq!(nested, Some(value(3)));
                Ok(())
            })
        })
        .unwrap();
    assert!(store.audit_delta_inline_values().is_err());
    drop(snapshot);
    drop(store);
    assert!(CheckpointStore::open_managed_with_deltas(&path).is_err());
}

#[test]
fn damaged_inline_bytes_fail_the_open_with_no_fallback() {
    let (_dir, path) = delta_fixture();
    let store = folded_inline(&path);
    let base = base_path(&store);
    drop(store);
    let mut bytes = fs::read(&base).unwrap();
    // The 63-byte value of key 2 is stored inline right after its entry.
    let needle = key(2);
    let at = bytes
        .windows(needle.len())
        .position(|window| window == needle.as_slice())
        .unwrap();
    bytes[at + needle.len() + 16 + 10] ^= 0x01;
    fs::write(&base, &bytes).unwrap();
    assert!(CheckpointStore::open_managed_with_deltas(&path).is_err());
}

#[test]
fn the_audit_rejects_inline_bytes_that_differ_from_the_log() {
    let (_dir, path) = delta_fixture();
    let store = folded_inline(&path);
    let location = store
        .read()
        .unwrap()
        .view
        .location(&key(2))
        .unwrap()
        .unwrap();
    let mut audit = crate::checkpoint::InlineAudit::new(&store.log);
    audit.push(location, &value(2)).unwrap();
    assert_eq!(audit.finish().unwrap(), 1);
    let mut wrong = value(2);
    wrong[0] ^= 1;
    let mut audit = crate::checkpoint::InlineAudit::new(&store.log);
    audit.push(location, &wrong).unwrap();
    assert!(audit.finish().is_err());
}

#[test]
fn reclaim_writes_emdaidx2_when_on_and_emdaidx1_when_off_even_without_runs() {
    let (_dir, path) = delta_fixture();
    let previous = path.with_file_name("store.reclaim");
    // Inline on: the reclaimed base is EMDAIDX2 and matches the log.
    let store = folded_inline(&path);
    let (store, _) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, e)| e)
        .unwrap();
    store.set_delta_quota(Some(u64::MAX / 4)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_inline_values(true).unwrap();
    assert_eq!(magic(&base_path(&store)), b"EMDAIDX2");
    assert!(store.audit_delta_inline_values().unwrap() > 0);
    check(&store, 0..240);
    // Inline off, no runs: a reclaim writes EMDAIDX1 and a v1 selection,
    // which a binary without inline support opens.
    store.set_delta_inline_values(false).unwrap();
    assert_eq!(store.delta_runs().unwrap(), 0);
    let (store, _) = store
        .reclaim_delta(&previous, 0)
        .map_err(|(_, e)| e)
        .unwrap();
    assert_eq!(magic(&base_path(&store)), b"EMDAIDX1");
    assert_eq!(
        &fs::read(path.join("checkpoint.selection")).unwrap()[..8],
        b"EMDASEL1"
    );
    check(&store, 0..240);
    drop(store);
    check(&open(&path, false), 0..240);
}

#[test]
fn inline_values_need_the_reclaim_reserve() {
    let (_dir, path) = delta_fixture();
    let store = retry_lock(|| CheckpointStore::open_managed_with_deltas(&path)).unwrap();
    assert_eq!(
        store.set_delta_inline_values(true).unwrap_err().kind(),
        io::ErrorKind::Unsupported
    );
}

// The block cache limit set on a delta-mode store survives a fold (a new
// base) and a reclaim (a new store); a reopen starts at the default and the
// server sets it again.
#[test]
fn the_block_cache_limit_survives_folds_and_reclaims() {
    let (_dir, path) = delta_fixture();
    let limit = 1 << 20;
    let store = open(&path, false);
    store.set_checkpoint_block_cache_limit(limit).unwrap();
    write(&store, 0..120);
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    assert_eq!(store.delta_runs().unwrap(), 0);
    let status = |store: &CheckpointStore| {
        store
            .checkpoint_memory_status()
            .unwrap()
            .block_cache
            .limit_bytes
    };
    assert_eq!(status(&store), limit, "after a fold");
    check(&store, 0..120);
    let (store, _) = store
        .reclaim_delta(&path.with_file_name("store.reclaim"), 0)
        .map_err(|(_, e)| e)
        .unwrap();
    assert_eq!(status(&store), limit, "after a reclaim");
    check(&store, 0..120);
    drop(store);
    let reopened = open(&path, false);
    assert_ne!(status(&reopened), limit, "a reopen starts at the default");
}

#[test]
fn oversized_inline_length_is_rejected_before_reading_its_bytes() {
    let (_dir, path) = delta_fixture();
    let store = folded_inline(&path);
    let base = base_path(&store);
    drop(store);
    let mut bytes = fs::read(&base).unwrap();
    // First entry is "base", with the length after the eight-byte offset.
    let at = 68 + 2 + b"base".len() + 8;
    assert_eq!(&bytes[70..74], b"base");
    bytes[at..at + 4].copy_from_slice(&((1_u32 << 31) | 1025).to_le_bytes());
    fs::write(&base, bytes).unwrap();
    let err = CheckpointStore::open_managed_with_deltas(&path)
        .err()
        .expect("must fail");
    assert_eq!(err.kind(), io::ErrorKind::InvalidData);
    assert!(
        err.to_string()
            .contains("inline value exceeds format limit"),
        "{err}"
    );
}

#[test]
fn maintenance_verifies_the_file_without_filling_or_evicting_the_point_cache() {
    let (_dir, path) = delta_fixture();
    drop(folded_inline(&path));
    let store = open(&path, true);
    let cache = || store.checkpoint_memory_status().unwrap().block_cache;
    assert_eq!(cache().cached_blocks, 0);
    assert_eq!(store.audit_delta_inline_values().unwrap(), 161);
    assert_eq!(cache().cached_blocks, 0);
    let n = 2;
    assert_eq!(store.get(&key(n)).unwrap(), Some(value(n)));
    let pinned = cache();
    assert!(pinned.cached_blocks > 0);
    store.set_delta_reclaim_reserve(true).unwrap();
    assert_eq!(cache(), pinned);

    // Repeat the calculation with a published run and no warm blocks.
    store.put(b"additional", b"v").unwrap();
    store.publish_delta().unwrap();
    drop(store);
    let store = open(&path, true);
    assert_eq!(store.delta_runs().unwrap(), 1);
    assert_eq!(
        store
            .checkpoint_memory_status()
            .unwrap()
            .block_cache
            .cached_blocks,
        0
    );
    assert_eq!(store.get(&key(n)).unwrap(), Some(value(n)));

    // Corrupt the very block served from cache. Neither full-file pass may
    // silently substitute the cached bytes for the damaged file.
    let base = base_path(&store);
    let mut bytes = fs::read(&base).unwrap();
    let needle = key(n);
    let at = bytes
        .windows(needle.len())
        .position(|k| k == needle)
        .unwrap();
    bytes[at + needle.len() + 16] ^= 1;
    fs::write(base, bytes).unwrap();
    assert_eq!(store.get(&key(n)).unwrap(), Some(value(n)));
    assert_eq!(
        store.audit_delta_inline_values().unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
    assert_eq!(
        store.set_delta_reclaim_reserve(true).unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
}

#[test]
fn point_reads_follow_folds_with_old_snapshot_and_reclaim() {
    let (_dir, path) = delta_fixture();
    let store = retry_lock(|| CheckpointStore::open_managed_with_delta_point_reads(&path)).unwrap();
    store.set_delta_quota(Some(u64::MAX / 4)).unwrap();
    store.set_delta_reclaim_reserve(true).unwrap();
    store.set_delta_reclaim_reserve_options(true, true).unwrap();
    store.set_delta_inline_values(true).unwrap();
    store.set_checkpoint_block_cache_limit(0).unwrap();
    let verify = |store: &CheckpointStore, end| {
        let status = store.checkpoint_memory_status().unwrap();
        assert_eq!(status.requested_block_bytes, 4096);
        assert_eq!(status.effective_block_bytes, 4096);
        assert!(status.blocks > 1);
        check(store, 0..end);
        assert_eq!(
            store.scan(None, None, 1024).unwrap().len(),
            end as usize + 1
        );
    };
    write(&store, 0..240);
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    verify(&store, 240);
    let old = store.snapshot().unwrap();
    write(&store, 240..480);
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    verify(&store, 480);
    assert_eq!(old.get(&key(239)).unwrap(), Some(value(239)));
    assert_eq!(old.get(&key(240)).unwrap(), None);
    drop(old);
    let (store, _) = store
        .reclaim_delta(&path.with_file_name("store.reclaim"), 0)
        .map_err(|(_, e)| e)
        .unwrap();
    verify(&store, 480);
    drop(store);
    let default = open(&path, true);
    check(&default, 0..480);
    assert_eq!(
        default
            .checkpoint_memory_status()
            .unwrap()
            .requested_block_bytes,
        crate::checkpoint_view::requested_block_bytes()
    );
}

#[test]
fn admitted_bulk_read_keeps_inline_log_run_and_overlay_values_through_fold() {
    let (_dir, path) = delta_fixture();
    let store = folded_inline(&path);
    store.put(&key(7), b"run").unwrap();
    store.publish_delta().unwrap();
    store.put(&key(8), b"overlay").unwrap();
    store.delete(&key(9)).unwrap();
    let keys = [key(0), key(3), key(4), key(7), key(8), key(9), key(3)];
    let refs = keys.each_ref().map(Vec::as_slice);
    let total = value(3).len() * 2 + value(4).len() + b"run".len() + b"overlay".len();
    assert_eq!(
        store.get_many_bounded(&refs, total - 1).unwrap_err().kind(),
        io::ErrorKind::QuotaExceeded
    );
    assert_eq!(
        store.get_many_bounded(&refs, total).unwrap(),
        store.get_many(&refs).unwrap()
    );
    assert_eq!(
        store.get_many_bounded(&[&key(0), &key(9)], 0).unwrap(),
        [Some(Vec::new()), None]
    );
    let batch = store
        .read()
        .unwrap()
        .view
        .prepare_many(&refs, total)
        .unwrap();
    for k in &keys {
        store.put(k, b"changed").unwrap();
    }
    store.publish_delta().unwrap();
    store.fold_deltas_into_base().unwrap();
    assert_eq!(
        batch.finish().unwrap(),
        [
            Some(value(0)),
            Some(value(3)),
            Some(value(4)),
            Some(b"run".to_vec()),
            Some(b"overlay".to_vec()),
            None,
            Some(value(3)),
        ]
    );
    assert_eq!(
        store.get_many(&refs).unwrap(),
        vec![Some(b"changed".to_vec()); keys.len()]
    );
}
