//! Source compatibility smoke test using only the public crate API.
use database_engine::{
    BatchOperation, CheckpointStore, CollectionSchema, DocumentDatabase, MutationFailure,
    SqlDatabase, SqlError, SqlOutcome, SqlValue, Store,
};
use serde_json::json;

fn check_quantity(sql: &SqlDatabase<'_>, expected: i64) -> Result<(), SqlError> {
    let result = sql.execute(
        "SELECT quantity FROM inventory WHERE id = ?",
        &[SqlValue::Integer(7)],
    )?;
    assert_eq!(
        result,
        SqlOutcome::Rows {
            columns: vec!["quantity".into()],
            rows: vec![vec![SqlValue::Integer(expected)]],
        }
    );
    Ok(())
}

#[test]
fn timed_batches_reject_before_submission_and_persist_on_success()
-> Result<(), Box<dyn std::error::Error>> {
    use std::time::{Duration, Instant};
    let root = tempfile::tempdir()?;
    let path = root.path().join("store");
    let base = root.path().join("base");
    let write = |value| [BatchOperation::Put { key: b"k", value }];
    let digest = {
        let store = Store::open(&path)?;
        assert!(matches!(
            store.write_batch_detailed_until(&write(b"late"), Instant::now()),
            Err(MutationFailure::Rejected(e)) if e.kind() == std::io::ErrorKind::TimedOut
        ));
        assert_eq!(store.get(b"k")?, None);
        store.write_batch_detailed_until(
            &write(b"first"),
            Instant::now() + Duration::from_secs(30),
        )?;
        store.checkpoint_to(&base)?
    };
    {
        let store = CheckpointStore::open(&path, &base, &digest)?;
        assert!(matches!(
            store.write_batch_detailed_until(&write(b"late"), Instant::now()),
            Err(MutationFailure::Rejected(e)) if e.kind() == std::io::ErrorKind::TimedOut
        ));
        assert_eq!(store.get(b"k")?, Some(b"first".to_vec()));
        store.write_batch_detailed_until(
            &write(b"second"),
            Instant::now() + Duration::from_secs(30),
        )?;
    }
    assert_eq!(Store::open(&path)?.get(b"k")?, Some(b"second".to_vec()));
    Ok(())
}

#[test]
fn ordinary_writes_and_checkpoint_updates_survive_reopen() -> Result<(), Box<dyn std::error::Error>>
{
    let root = tempfile::tempdir()?;
    let path = root.path().join("store");
    let base = root.path().join("base");
    let key = b"order/42";
    let pending = json!({"sku": 7, "shipped": false});
    let shipped = json!({"sku": 7, "shipped": true});

    let digest: [u8; 32] = {
        let store = Store::open(&path)?;
        store.put(key, b"new")?;
        assert!(store.compare_exchange(key, Some(b"new"), Some(b"reserved"))?);
        assert!(!store.compare_exchange(key, None, Some(b"duplicate"))?);
        assert_eq!(store.get(key)?, Some(b"reserved".to_vec()));
        let keys: &[&[u8]] = &[key, b"missing", key];
        assert_eq!(
            store.get_many_bounded(keys, 15).unwrap_err().kind(),
            std::io::ErrorKind::QuotaExceeded
        );
        assert_eq!(
            store.get_many_bounded(keys, 16)?,
            vec![Some(b"reserved".to_vec()), None, Some(b"reserved".to_vec())]
        );

        let docs = DocumentDatabase::new(&store);
        docs.create_collection("orders", CollectionSchema::default())?;
        docs.insert("orders", "42", &pending)?;
        assert_eq!(docs.get("orders", "42")?, Some(pending.clone()));

        let sql = SqlDatabase::new(docs);
        sql.execute(
            "CREATE TABLE inventory (id INTEGER PRIMARY KEY, quantity INTEGER)",
            &[],
        )?;
        assert_eq!(
            sql.execute(
                "INSERT INTO inventory VALUES (?, ?)",
                &[SqlValue::Integer(7), SqlValue::Integer(3)]
            )?,
            SqlOutcome::Inserted { rows: 1 }
        );
        check_quantity(&sql, 3)?;
        store.checkpoint_to(&base)?
    };

    {
        let store = CheckpointStore::open(&path, &base, &digest)?;
        assert!(store.compare_exchange(key, Some(b"reserved"), Some(b"shipped"))?);
        assert!(!store.compare_exchange(key, Some(b"reserved"), None)?);
        store.put(b"tracking/42", b"parcel-1")?;

        let docs = DocumentDatabase::with_checkpoint_store(&store);
        assert_eq!(docs.get("orders", "42")?, Some(pending));
        docs.replace("orders", "42", &shipped, false)?;
        let sql = SqlDatabase::new(docs);
        check_quantity(&sql, 3)?;
        assert_eq!(
            sql.execute(
                "UPDATE inventory SET quantity = ? WHERE id = ?",
                &[SqlValue::Integer(2), SqlValue::Integer(7)]
            )?,
            SqlOutcome::Updated { rows: 1 }
        );
    }

    let store = CheckpointStore::open(&path, &base, &digest)?;
    assert_eq!(store.get(key)?, Some(b"shipped".to_vec()));
    let keys: &[&[u8]] = &[key, b"missing", key];
    assert_eq!(
        store.get_many_bounded(keys, 13).unwrap_err().kind(),
        std::io::ErrorKind::QuotaExceeded
    );
    assert_eq!(
        store.get_many_bounded(keys, 14)?,
        vec![Some(b"shipped".to_vec()), None, Some(b"shipped".to_vec())]
    );
    assert_eq!(store.get(b"tracking/42")?, Some(b"parcel-1".to_vec()));
    let docs = DocumentDatabase::with_checkpoint_store(&store);
    assert_eq!(docs.get("orders", "42")?, Some(shipped));
    check_quantity(&SqlDatabase::new(docs), 2)?;
    Ok(())
}

#[cfg(feature = "remote-client")]
#[test]
fn remote_client_constructs_typed_operations() -> Result<(), Box<dyn std::error::Error>> {
    use database_engine::remote::{Client, ClientOptions, Error, KvPutEntry, Operation, Session};
    use std::time::Duration;

    let options = ClientOptions {
        address: "127.0.0.1:443".parse()?,
        server_name: "localhost".into(),
        project: "app".into(),
        credential: "reader".into(),
        token: "00".repeat(32),
        timeout: Duration::from_secs(1),
    };
    let client = Client::new(options, rustls::RootCertStore::empty())?;
    assert!(matches!(
        client.kv_get_many(&[]),
        Err(Error::InvalidInput(_))
    ));
    // Check downstream call signatures without making a network connection.
    type Batch = Result<Vec<Option<Vec<u8>>>, Error>;
    let _: fn(&mut Session<'_>, &[&str]) -> Batch = |session, keys| session.kv_get_many(keys);
    assert!(matches!(
        client.kv_put_many(&[("order/42", b"a"), ("order/42", b"b")]),
        Err(Error::InvalidInput(_))
    ));
    type Entries<'a> = &'a [(&'a str, &'a [u8])];
    let _: fn(&Client, Entries<'_>) -> Result<(), Error> =
        |client, entries| client.kv_put_many(entries);
    let _: fn(&mut Session<'_>, Entries<'_>) -> Result<(), Error> =
        |session, entries| session.kv_put_many(entries);
    assert_eq!(
        serde_json::to_value(KvPutEntry {
            key: "order/42".into(),
            value_hex: "000fff".into(),
        })?,
        json!({"key": "order/42", "value_hex": "000fff"})
    );
    let _: fn(ClientOptions, rustls::RootCertStore, Vec<u8>) -> Result<Client, Error> =
        Client::with_server_crl;
    let _: fn(ClientOptions, std::path::PathBuf, Vec<u8>) -> Result<Client, Error> =
        Client::with_ca_pem_and_server_crl;
    type ChainClient =
        fn(ClientOptions, std::path::PathBuf, Vec<u8>, Vec<u8>) -> Result<Client, Error>;
    let _: ChainClient = Client::with_ca_pem_and_server_chain_crls;
    assert_eq!(
        serde_json::to_value(Operation::kv_put("order/42", &[0, 15, 255])?)?,
        json!({"op": "kv_put", "key": "order/42", "value_hex": "000fff"})
    );
    assert_eq!(
        serde_json::to_value(Operation::sql_read(
            "SELECT quantity FROM inventory WHERE id = ?",
            &[SqlValue::Integer(7)],
        )?)?,
        json!({
            "op": "sql_read",
            "statement": "SELECT quantity FROM inventory WHERE id = ?",
            "params": [7],
        })
    );
    Ok(())
}

#[cfg(feature = "packed-sql")]
#[test]
fn packed_sql_projection_supports_downstream_queries() -> Result<(), Box<dyn std::error::Error>> {
    let root = tempfile::tempdir()?;
    let store = Store::open(root.path().join("store"))?;
    let sql = SqlDatabase::new(DocumentDatabase::new(&store));
    sql.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)",
        &[],
    )?;
    for start in (0..1025).step_by(200) {
        let rows = (start..(start + 200).min(1025))
            .map(|id| format!("({id},1)"))
            .collect::<Vec<_>>()
            .join(",");
        sql.execute(&format!("INSERT INTO events VALUES {rows}"), &[])?;
    }

    assert!(sql.enable_packed_scans("events", &root.path().join("events.pack"), [51; 32])?);
    assert_eq!(
        sql.execute("SELECT n FROM events WHERE id = 7", &[])?,
        SqlOutcome::Rows {
            columns: vec!["n".into()],
            rows: vec![vec![SqlValue::Integer(1)]],
        }
    );
    assert_eq!(sql.packed_scan_publication_error(), None);
    Ok(())
}

#[cfg(feature = "encrypted-backup")]
#[test]
fn encrypted_backup_verifies_and_restores() -> Result<(), Box<dyn std::error::Error>> {
    let root = tempfile::tempdir()?;
    let store = Store::open(root.path().join("store"))?;
    store.put(b"order/42", b"shipped")?;
    let archive = root.path().join("backup.emda");
    let key = [73; 32];
    store.backup_encrypted_detailed(&archive, &key, Default::default())?;
    assert!(Store::verify_encrypted_backup(&archive, &key, u64::MAX)? > 0);

    let restored = root.path().join("restored");
    Store::restore_encrypted_detailed(&archive, &restored, &key, Default::default())?;
    assert_eq!(
        Store::open(restored)?.get(b"order/42")?,
        Some(b"shipped".to_vec())
    );
    Ok(())
}

#[path = "public_consumer/v09.rs"]
mod v09;
