//! Versioned, length-delimited keys reserved for the document layer.
use std::borrow::Cow;
use std::io;

const DOCUMENT_PREFIX: &[u8] = b"\0emda-document\x01";
const ISOLATED_SQL_PREFIX: &[u8] = b"\0emda-sql-rows\x01";
/// What every SQL catalog key starts with, as `sql::catalog` writes it. The
/// byte after it is the record kind, `T`, which no document key kind uses.
const SQL_CATALOG_NAMESPACE: &[u8] = b"\0emda-sql\x01";
// Key buffers are sized for one prefix length.
const _: () = assert!(DOCUMENT_PREFIX.len() == ISOLATED_SQL_PREFIX.len());
const MAX_NAME_BYTES: usize = 128;
pub(super) const MAX_ID_BYTES: usize = 256;

pub(super) fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

pub(super) fn name(name: &str) -> io::Result<()> {
    if name.is_empty() || name.len() > MAX_NAME_BYTES {
        return Err(invalid("name must contain between 1 and 128 UTF-8 bytes"));
    }
    Ok(())
}

pub(super) fn id(id: &str) -> io::Result<()> {
    if id.is_empty() || id.len() > MAX_ID_BYTES {
        return Err(invalid(
            "document ID must contain between 1 and 256 UTF-8 bytes",
        ));
    }
    Ok(())
}

fn component(out: &mut Vec<u8>, value: &str) -> io::Result<()> {
    name(value)?;
    out.extend_from_slice(&(value.len() as u16).to_be_bytes());
    out.extend_from_slice(value.as_bytes());
    Ok(())
}

/// The reserved keyspace holding a view's collections, documents and indexes.
///
/// Every key builder is a method here, so no key can be built without naming
/// the keyspace. The two prefixes have equal length and differ before either
/// ends, so no collection name, ID or index value makes them overlap.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Namespace {
    /// Public document collections, and SQL views built over them.
    Documents,
    /// Tables of an isolated SQL view, together with their catalog.
    IsolatedSql,
}

impl Namespace {
    pub(super) const fn prefix(self) -> &'static [u8] {
        match self {
            Self::Documents => DOCUMENT_PREFIX,
            Self::IsolatedSql => ISOLATED_SQL_PREFIX,
        }
    }

    pub(super) fn collection(self, kind: u8, name: &str) -> io::Result<Vec<u8>> {
        let mut result = self.prefix().to_vec();
        result.push(kind);
        component(&mut result, name)?;
        Ok(result)
    }

    pub(super) fn document(self, collection_name: &str, id_value: &str) -> io::Result<Vec<u8>> {
        id(id_value)?;
        let mut result = self.collection(b'D', collection_name)?;
        result.extend_from_slice(id_value.as_bytes());
        Ok(result)
    }

    pub(super) fn index(
        self,
        kind: u8,
        collection_name: &str,
        index_name: &str,
    ) -> io::Result<Vec<u8>> {
        let mut result = self.collection(kind, collection_name)?;
        component(&mut result, index_name)?;
        Ok(result)
    }

    /// The stored key for a raw operation made through a view.
    ///
    /// Public views take any key outside the reserved document prefixes. An
    /// isolated SQL view is private to the SQL layer, whose only raw keys are
    /// catalog entries; those move under the view's own prefix, and any other
    /// key is refused.
    pub(super) fn raw_key(self, key: &[u8]) -> io::Result<Cow<'_, [u8]>> {
        let stored = match self {
            Self::Documents => {
                if key.starts_with(DOCUMENT_PREFIX) || key.starts_with(ISOLATED_SQL_PREFIX) {
                    return Err(invalid("key is reserved for the document layer"));
                }
                Cow::Borrowed(key)
            }
            Self::IsolatedSql => {
                let entry = key
                    .strip_prefix(SQL_CATALOG_NAMESPACE)
                    .filter(|entry| entry.first() == Some(&b'T'))
                    .ok_or_else(|| invalid("isolated SQL views only store catalog keys"))?;
                Cow::Owned([ISOLATED_SQL_PREFIX, entry].concat())
            }
        };
        crate::record::validate_key(&stored)?;
        Ok(stored)
    }
}

/// The smallest byte string greater than every string with this prefix.
pub(super) fn end(prefix: &[u8]) -> Vec<u8> {
    let mut end = prefix.to_vec();
    while let Some(last) = end.pop() {
        if last != u8::MAX {
            end.push(last + 1);
            return end;
        }
    }
    unreachable!("reserved prefixes contain non-0xff bytes")
}

#[cfg(test)]
mod namespace_tests {
    use super::*;

    #[test]
    fn isolated_sql_keys_never_share_a_keyspace_with_public_keys() {
        let (public, sql) = (Namespace::Documents, Namespace::IsolatedSql);
        assert_eq!(public.prefix(), b"\0emda-document\x01");
        assert!(!public.prefix().starts_with(sql.prefix()));
        assert!(!sql.prefix().starts_with(public.prefix()));
        assert!(!SQL_CATALOG_NAMESPACE.starts_with(sql.prefix()));
        assert!(!sql.prefix().starts_with(SQL_CATALOG_NAMESPACE));

        let catalog = sql.raw_key(b"\0emda-sql\x01Tnotes").unwrap();
        assert_eq!(&*catalog, b"\0emda-sql-rows\x01Tnotes");
        for foreign in [
            &b"k"[..],
            b"\0emda-sql\x01",
            b"\0emda-sql\x01Xnotes",
            b"\0emda-document\x01Tnotes",
            b"\0emda-sql-rows\x01Tnotes",
        ] {
            assert!(sql.raw_key(foreign).is_err(), "{foreign:?}");
        }

        let shared = public.raw_key(b"\0emda-sql\x01Tnotes").unwrap();
        assert_eq!(&*shared, b"\0emda-sql\x01Tnotes");
        for reserved in [public.prefix(), sql.prefix(), &catalog[..]] {
            assert!(public.raw_key(reserved).is_err(), "{reserved:?}");
        }
    }
}
