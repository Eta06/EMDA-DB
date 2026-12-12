//! Source compatibility smoke test using only the public crate API.
use database_engine::{
    CheckpointStore, CollectionSchema, DocumentDatabase, SqlDatabase, SqlError, SqlOutcome,
    SqlValue, Store,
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
    assert_eq!(store.get(b"tracking/42")?, Some(b"parcel-1".to_vec()));
    let docs = DocumentDatabase::with_checkpoint_store(&store);
    assert_eq!(docs.get("orders", "42")?, Some(shipped));
    check_quantity(&SqlDatabase::new(docs), 2)?;
    Ok(())
}
