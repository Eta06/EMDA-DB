//! Coordinated project archives and encrypted checkpoints written by v0.9.0.
//! See fixtures/archive-v09. All keys here are public test keys.
#![cfg(feature = "encrypted-backup")]

use database_engine::{
    DocumentDatabase, FullLogRestoreLimits, PublicationFailure, SqlDatabase, SqlOutcome, SqlValue,
    Store, encrypted_project_checkpoint_offsets, restore_encrypted_project,
    restore_encrypted_project_at, restore_encrypted_project_replica_at,
    verify_encrypted_project_replica_checkpoint,
};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::fs;
use std::io::ErrorKind;
use std::path::Path;

macro_rules! released {
    ($($name:literal),* $(,)?) => {
        [$(($name, include_bytes!(concat!("fixtures/archive-v09/", $name)) as &[u8])),*]
    };
}

const FILES: [(&str, &[u8]); 10] = released![
    "checkpoint/manifest",
    "native/checkpoint.emda",
    "native/commit.state",
    "native/records.log",
    "ordinary/checkpoint.emda",
    "ordinary/commit.state",
    "ordinary/records.log",
    "project/data.emda",
    "project/manifest",
    "project/sql.emda",
];

// Printed by the v0.9.0 generator. State digests cover every live entry.
const EARLY: [&str; 2] = [
    "9ba35a93debdcb43844f169e52ba82246967f32d222f25d70b274d947a8abab5",
    "96d60ba802821b81ae0318bb7952ff1d91a877a54f6129571722ac7445f53606",
];
const LATE: [&str; 2] = [
    "c3c39bf79e5ce2eb7c41a8918d0c132350a02e17fc737ad96461df7b8d0d07c8",
    "028b252b396b7a216fcbf44ae4e562ca1ec2fd8136cb1564206b500387e0a591",
];
const EARLY_OFFSETS: [u64; 2] = [70407, 822];
const SINGLE: &str = "164ff2a65826ae84fbdc25b4e4e0e6f686c4821aa09abb6ef1cebdf9e8212760";
const ORDINARY_DIGEST: &str = "d22377adc3d7c8da97abf67028ce9a752d6d0ffced294840f1bd047d95bb8d18";
const NATIVE_DIGEST: &str = "aab4a8289193892ba37d4877a68f510253012f66d4071d6c64761a6ed09061d7";

const SCAN_LIMIT: u64 = 1 << 30;

fn key(first: u8) -> [u8; 32] {
    std::array::from_fn(|index| first + index as u8)
}

fn archive_key() -> [u8; 32] {
    key(0)
}

fn checkpoint_key() -> [u8; 32] {
    key(32)
}

fn live_key() -> [u8; 32] {
    key(64)
}

/// The destination key is chosen at restore time, not frozen.
fn store_key() -> [u8; 32] {
    key(96)
}

fn unhex(text: &str) -> [u8; 32] {
    std::array::from_fn(|index| u8::from_str_radix(&text[2 * index..][..2], 16).unwrap())
}

fn released(name: &str) -> &'static [u8] {
    FILES.iter().find(|file| file.0 == name).expect(name).1
}

fn install(root: &Path) {
    for (name, bytes) in FILES {
        let path = root.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, bytes).unwrap();
    }
    for store in ["ordinary", "native"] {
        fs::write(root.join(store).join("store.lock"), []).unwrap();
    }
}

fn assert_released(root: &Path) {
    for (name, bytes) in FILES {
        assert!(
            fs::read(root.join(name)).unwrap() == bytes,
            "{name} changed"
        );
    }
}

fn contents(store: &Store) -> String {
    let mut digest = Sha256::new();
    let mut after: Option<Vec<u8>> = None;
    loop {
        let page = store.scan(after.as_deref(), None, 1024).unwrap();
        let Some((last, _)) = page.last() else { break };
        after = Some(last.clone());
        for (key, value) in &page {
            for part in [key, value] {
                digest.update((part.len() as u64).to_le_bytes());
                digest.update(part);
            }
        }
    }
    format!("{:x}", digest.finalize())
}

fn check_kv(store: &Store, late: bool) {
    let get = |key: &[u8]| store.get(key).unwrap();
    let alpha: &[u8] = if late { b"second" } else { b"first" };
    assert_eq!(get(b"alpha").as_deref(), Some(alpha));
    assert_eq!(get(&[0, 255]), Some(vec![0, 255, 1, 254, 0, 128]));
    let blob: Vec<u8> = (0..70_000_u32).map(|n| (n % 251) as u8).collect();
    assert!(get(b"blob") == Some(blob));
    assert_eq!(get(b"empty"), Some(Vec::new()));
    assert_eq!(get(b"doomed").is_none(), late);
    assert_eq!(get(b"later").is_some(), late);
}

fn check_project(root: &Path, late: bool) {
    let [data, sql] = ["data", "sql"].map(|member| {
        Store::open_encrypted_with_limits(root.join(member), &store_key(), Default::default())
            .unwrap()
    });
    let expected = if late { LATE } else { EARLY };
    assert_eq!([contents(&data), contents(&sql)], expected);
    check_kv(&data, late);

    let docs = DocumentDatabase::new(&data);
    assert_eq!(
        docs.get("notes", "one").unwrap(),
        Some(json!({"text": "é🐈", "n": u64::MAX}))
    );
    assert_eq!(
        docs.get("notes", "two").unwrap(),
        late.then(|| json!({"text": "later"}))
    );

    let rows: &[(i64, &str)] = if late {
        &[(1, "kept"), (2, "changed"), (4, "added")]
    } else {
        &[(1, "kept"), (2, "edited"), (3, "removed")]
    };
    let tables = SqlDatabase::new(DocumentDatabase::new(&sql));
    assert_eq!(
        tables
            .execute("SELECT * FROM item ORDER BY id", &[])
            .unwrap(),
        SqlOutcome::Rows {
            columns: vec!["id".into(), "label".into()],
            rows: rows
                .iter()
                .map(|&(id, label)| vec![SqlValue::Integer(id), SqlValue::Text(label.into())])
                .collect(),
        }
    );
}

#[derive(Clone, Copy, Debug)]
enum Route {
    Full,
    At,
    Replica,
}

const ROUTES: [Route; 3] = [Route::Full, Route::At, Route::Replica];

fn restore(
    root: &Path,
    route: Route,
    destination: &Path,
    key: &[u8; 32],
) -> Result<(), PublicationFailure> {
    let project = root.join("project");
    let checkpoint = root.join("checkpoint");
    let limits = FullLogRestoreLimits::default();
    match route {
        Route::Full => restore_encrypted_project(&project, destination, key, &store_key(), limits),
        Route::At => restore_encrypted_project_at(
            &project,
            &checkpoint,
            destination,
            key,
            &store_key(),
            limits,
        ),
        Route::Replica => restore_encrypted_project_replica_at(
            [&project.join("data.emda"), &project.join("sql.emda")],
            &checkpoint,
            destination,
            key,
            &store_key(),
            limits,
        ),
    }
}

/// Member failures arrive wrapped once per publication layer.
fn root_kind(failure: &PublicationFailure) -> ErrorKind {
    let (PublicationFailure::NotPublished(error) | PublicationFailure::OutcomeUnknown(error)) =
        failure
    else {
        panic!("unknown publication failure {failure}");
    };
    match error
        .get_ref()
        .and_then(|inner| inner.downcast_ref::<PublicationFailure>())
    {
        Some(inner) => root_kind(inner),
        None => error.kind(),
    }
}

fn assert_refused(root: &Path, route: Route, key: &[u8; 32], case: &str) {
    let target = tempfile::tempdir().unwrap();
    let destination = target.path().join("restored");
    let failure = restore(root, route, &destination, key).expect_err(case);
    assert!(
        matches!(failure, PublicationFailure::NotPublished(_)),
        "{route:?} {case}: {failure}"
    );
    assert_eq!(
        root_kind(&failure),
        ErrorKind::InvalidData,
        "{route:?} {case}: {failure}"
    );
    assert!(!destination.exists(), "{route:?} {case}");
}

fn verify_replica(root: &Path, key: &[u8; 32]) -> std::io::Result<()> {
    // The checkpoint manifest sits beside the two retained archives.
    let joined = tempfile::tempdir().unwrap();
    for (from, to) in [
        ("checkpoint/manifest", "manifest"),
        ("project/data.emda", "data.emda"),
        ("project/sql.emda", "sql.emda"),
    ] {
        fs::copy(root.join(from), joined.path().join(to)).unwrap();
    }
    verify_encrypted_project_replica_checkpoint(joined.path(), key, SCAN_LIMIT)
}

/// Bit flips through the header, body and footer, then length changes.
fn damaged(bytes: &[u8]) -> Vec<(String, Vec<u8>)> {
    let len = bytes.len();
    let mut offsets = vec![0, 8, 40, 48, len / 2, len - 48, len - 1];
    offsets.retain(|&offset| offset < len);
    let mut cases: Vec<_> = offsets
        .into_iter()
        .map(|offset| {
            let mut changed = bytes.to_vec();
            changed[offset] ^= 1;
            (format!("flip {offset}"), changed)
        })
        .collect();
    cases.push(("empty".into(), Vec::new()));
    cases.push(("truncated".into(), bytes[..len - 1].to_vec()));
    cases.push(("extended".into(), [bytes, &[0]].concat()));
    cases
}

#[test]
fn released_bytes_match_the_archived_digests() {
    let sums: String = FILES
        .iter()
        .map(|(name, bytes)| format!("{:x}  {name}\n", Sha256::digest(bytes)))
        .collect();
    assert_eq!(sums, include_str!("fixtures/archive-v09/SHA256SUMS"));
}

#[test]
fn project_archive_and_checkpoint_recover_exact_contents() {
    let temp = tempfile::tempdir().unwrap();
    install(temp.path());
    assert_eq!(
        encrypted_project_checkpoint_offsets(temp.path().join("checkpoint"), &archive_key())
            .unwrap(),
        EARLY_OFFSETS
    );
    verify_replica(temp.path(), &archive_key()).unwrap();
    for (member, end) in ["data", "sql"].into_iter().zip(EARLY_OFFSETS) {
        let archive = temp.path().join(format!("project/{member}.emda"));
        let length = Store::verify_encrypted_backup(archive, &archive_key(), SCAN_LIMIT).unwrap();
        assert!(length > end, "{member} has no writes past the checkpoint");
    }
    for route in ROUTES {
        let destination = temp.path().join(format!("{route:?}"));
        restore(temp.path(), route, &destination, &archive_key()).unwrap();
        check_project(&destination, matches!(route, Route::Full));
    }
    assert_released(temp.path());
}

#[test]
fn project_archive_and_checkpoint_refuse_wrong_keys() {
    let temp = tempfile::tempdir().unwrap();
    install(temp.path());
    let mut nearly = archive_key();
    nearly[31] ^= 1;
    for wrong in [nearly, checkpoint_key(), [0; 32]] {
        for route in ROUTES {
            assert_refused(temp.path(), route, &wrong, "wrong key");
        }
        for result in [
            encrypted_project_checkpoint_offsets(temp.path().join("checkpoint"), &wrong).map(drop),
            encrypted_project_checkpoint_offsets(temp.path().join("project"), &wrong).map(drop),
            verify_replica(temp.path(), &wrong),
        ] {
            assert_eq!(result.unwrap_err().kind(), ErrorKind::InvalidData);
        }
    }
    assert_released(temp.path());
}

#[test]
fn damaged_project_files_are_refused_without_output() {
    use Route::{At, Full, Replica};
    let temp = tempfile::tempdir().unwrap();
    install(temp.path());
    let cases: [(&str, &[Route]); 4] = [
        ("project/manifest", &[Full, At]),
        ("project/data.emda", &[Full, At, Replica]),
        ("project/sql.emda", &[Full, At, Replica]),
        ("checkpoint/manifest", &[At, Replica]),
    ];
    for (name, routes) in cases {
        let path = temp.path().join(name);
        for (case, bytes) in damaged(released(name)) {
            fs::write(&path, bytes).unwrap();
            for &route in routes {
                // A short header or footer read may report end of file.
                let short = name.ends_with("manifest")
                    && matches!(case.as_str(), "empty" | "truncated")
                    || case == "empty";
                if short {
                    let target = tempfile::tempdir().unwrap();
                    let destination = target.path().join("restored");
                    let failure =
                        restore(temp.path(), route, &destination, &archive_key()).expect_err(&case);
                    assert_eq!(
                        root_kind(&failure),
                        ErrorKind::UnexpectedEof,
                        "{name} {case}"
                    );
                    assert!(!destination.exists(), "{name} {case}");
                } else {
                    assert_refused(
                        temp.path(),
                        route,
                        &archive_key(),
                        &format!("{name} {case}"),
                    );
                }
            }
            if name != "project/manifest" {
                assert!(
                    verify_replica(temp.path(), &archive_key()).is_err(),
                    "{name} {case}"
                );
            }
        }
        fs::write(&path, released(name)).unwrap();
    }

    for name in ["project/manifest", "checkpoint/manifest"] {
        let path = temp.path().join(name);
        for offset in 0..released(name).len() {
            let mut bytes = released(name).to_vec();
            bytes[offset] ^= 1;
            fs::write(&path, bytes).unwrap();
            let error =
                encrypted_project_checkpoint_offsets(path.parent().unwrap(), &archive_key())
                    .expect_err(name);
            assert_eq!(error.kind(), ErrorKind::InvalidData, "{name} {offset}");
        }
        fs::write(&path, released(name)).unwrap();
    }

    // Authentic members in each other's roles.
    fs::write(
        temp.path().join("project/data.emda"),
        released("project/sql.emda"),
    )
    .unwrap();
    fs::write(
        temp.path().join("project/sql.emda"),
        released("project/data.emda"),
    )
    .unwrap();
    for route in [Route::Full, Route::At] {
        assert_refused(temp.path(), route, &archive_key(), "swapped members");
    }
    // Without the project manifest, the shorter SQL archive cannot hold the
    // data boundary. That refusal reports invalid input.
    let destination = temp.path().join("swapped");
    let failure = restore(temp.path(), Route::Replica, &destination, &archive_key()).unwrap_err();
    assert_eq!(root_kind(&failure), ErrorKind::InvalidInput, "{failure}");
    assert!(!destination.exists());
    assert!(verify_replica(temp.path(), &archive_key()).is_err());
}

fn open_checkpoint(
    root: &Path,
    native: bool,
    digest: &[u8; 32],
    index_key: &[u8; 32],
    store_key: Option<&[u8; 32]>,
) -> std::io::Result<Store> {
    let store = root.join(if native { "native" } else { "ordinary" });
    Store::open_with_encrypted_checkpoint(
        &store,
        store.join("checkpoint.emda"),
        digest,
        index_key,
        store_key,
    )
}

#[test]
fn encrypted_checkpoints_recover_the_tail_and_refuse_wrong_secrets_and_damage() {
    let temp = tempfile::tempdir().unwrap();
    install(temp.path());
    let live = live_key();
    for (native, name, digest) in [
        (false, "ordinary", ORDINARY_DIGEST),
        (true, "native", NATIVE_DIGEST),
    ] {
        let digest = unhex(digest);
        let store_key = native.then_some(&live);
        let open = |digest: &[u8; 32], index_key: &[u8; 32], store_key| {
            open_checkpoint(temp.path(), native, digest, index_key, store_key)
        };

        let store = open(&digest, &checkpoint_key(), store_key).unwrap();
        assert_eq!(contents(&store), SINGLE, "{name}");
        check_kv(&store, true);
        drop(store);
        assert_released(temp.path());

        assert!(open(&digest, &archive_key(), store_key).is_err(), "{name}");
        let mut wrong = digest;
        wrong[0] ^= 1;
        assert!(
            open(&wrong, &checkpoint_key(), store_key).is_err(),
            "{name}"
        );
        if native {
            assert!(open(&digest, &checkpoint_key(), None).is_err());
            let wrong = archive_key();
            let opened = open_checkpoint(
                temp.path(),
                native,
                &digest,
                &checkpoint_key(),
                Some(&wrong),
            );
            assert!(opened.is_err());
        }

        let file = format!("{name}/checkpoint.emda");
        let path = temp.path().join(&file);
        let bytes = released(&file);
        let mut cases = damaged(bytes);
        cases.extend((0..bytes.len()).map(|offset| {
            let mut changed = bytes.to_vec();
            changed[offset] ^= 0x80;
            (format!("flip high {offset}"), changed)
        }));
        for (case, changed) in cases {
            fs::write(&path, changed).unwrap();
            let kind = open(&digest, &checkpoint_key(), store_key)
                .err()
                .expect(&case)
                .kind();
            assert!(
                matches!(kind, ErrorKind::InvalidData | ErrorKind::UnexpectedEof),
                "{name} {case}: {kind}"
            );
        }
        fs::write(&path, bytes).unwrap();
        assert_released(temp.path());
    }
}
