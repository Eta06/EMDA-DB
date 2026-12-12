//! Resumable, bounded index creation and deletion with concurrent writers.
use super::{
    index::{self, IndexDefinition},
    key,
    maintenance_key::{self, MaintenanceKey, MaintenanceProgress, Seal},
    transaction::{DocumentTransaction, Metadata},
};
use serde::{Deserialize, Serialize};
use std::io;

const MAX_STEP: usize = 128;
const BUILD_PROGRESS_DOMAIN: &[u8] = b"EMDA guarded index build v1\0";

impl MaintenanceProgress {
    /// Computes the initial token from a trusted build request and fresh key.
    pub fn initial_index_build(
        collection: &str,
        definition: &IndexDefinition,
        key: &MaintenanceKey,
    ) -> io::Result<Self> {
        maintenance_key::progress_token(
            key,
            BUILD_PROGRESS_DOMAIN,
            (collection, definition, Option::<&str>::None),
        )
    }
}

/// The key namespace currently being removed by an incremental drop.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum IndexDropPhase {
    /// Remove ordinary secondary index entries.
    Entries,
    /// Remove unique-value ownership entries.
    Unique,
}

/// A durable index maintenance job. Building indexes are not queryable;
/// dropping indexes stop being queryable as soon as the drop starts.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum IndexJobStatus {
    /// A build can be resumed after the last scanned document ID.
    Building {
        definition: IndexDefinition,
        after: Option<String>,
    },
    /// A drop is removing the indicated key namespace.
    Dropping { name: String, phase: IndexDropPhase },
}

/// Result of one bounded index maintenance transaction.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct IndexStep {
    /// Number of documents scanned or index keys removed in this step.
    pub processed: usize,
    /// Whether this step published the index or finished the drop.
    pub complete: bool,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "kind", deny_unknown_fields)]
pub(super) enum IndexJob {
    Building {
        definition: IndexDefinition,
        after: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        seal: Option<Seal>,
    },
    Dropping {
        name: String,
        phase: IndexDropPhase,
        after: Option<Vec<u8>>,
    },
}

impl IndexJob {
    pub(super) fn name(&self) -> &str {
        match self {
            Self::Building { definition, .. } => &definition.name,
            Self::Dropping { name, .. } => name,
        }
    }

    pub(super) fn building_definition(&self) -> Option<&IndexDefinition> {
        match self {
            Self::Building { definition, .. } => Some(definition),
            Self::Dropping { .. } => None,
        }
    }

    pub(super) fn validate(&self, namespace: key::Namespace, collection: &str) -> io::Result<()> {
        match self {
            Self::Building {
                definition, after, ..
            } => {
                definition.validate()?;
                if let Some(id) = after {
                    key::id(id)?;
                }
            }
            Self::Dropping { name, phase, after } => {
                key::name(name)?;
                if let Some(cursor) = after {
                    let prefix = namespace.index(
                        match phase {
                            IndexDropPhase::Entries => b'I',
                            IndexDropPhase::Unique => b'U',
                        },
                        collection,
                        name,
                    )?;
                    crate::record::validate_key(cursor)?;
                    if !cursor.starts_with(&prefix) || cursor.len() <= prefix.len() {
                        return Err(key::invalid("invalid index drop cursor"));
                    }
                }
            }
        }
        Ok(())
    }

    fn status(&self) -> IndexJobStatus {
        match self {
            Self::Building {
                definition, after, ..
            } => IndexJobStatus::Building {
                definition: definition.clone(),
                after: after.clone(),
            },
            Self::Dropping { name, phase, .. } => IndexJobStatus::Dropping {
                name: name.clone(),
                phase: *phase,
            },
        }
    }
}

fn invalid_data(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn index_prefix(
    namespace: key::Namespace,
    kind: u8,
    collection: &str,
    name: &str,
) -> io::Result<(Vec<u8>, Vec<u8>)> {
    let prefix = namespace.index(kind, collection, name)?;
    let end = key::end(&prefix);
    Ok((prefix, end))
}

// Entry and unique keys share no keyspace. A limit-1 scan is an existence
// check, not a full namespace read.
fn index_namespace_empty(
    tx: &DocumentTransaction<'_, '_>,
    kind: u8,
    collection: &str,
    name: &str,
) -> io::Result<bool> {
    let (prefix, end) = index_prefix(tx.namespace(), kind, collection, name)?;
    Ok(tx.scan(&prefix, &end, 1)?.is_empty())
}

fn first_index_key(
    tx: &DocumentTransaction<'_, '_>,
    kind: u8,
    collection: &str,
    name: &str,
) -> io::Result<Option<Vec<u8>>> {
    let (prefix, end) = index_prefix(tx.namespace(), kind, collection, name)?;
    Ok(tx
        .scan(&prefix, &end, 1)?
        .into_iter()
        .next()
        .map(|(key, _)| key))
}

fn job_position(metadata: &Metadata, name: &str) -> io::Result<usize> {
    metadata
        .jobs
        .iter()
        .position(|job| job.name() == name)
        .ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::NotFound,
                "index maintenance job does not exist",
            )
        })
}
fn validate_step(limit: usize) -> io::Result<()> {
    if limit == 0 || limit > MAX_STEP {
        return Err(key::invalid(
            "index maintenance step must be between 1 and 128",
        ));
    }
    Ok(())
}

impl DocumentTransaction<'_, '_> {
    /// Starts a durable build. Existing documents are scanned in later steps;
    /// new document writes maintain the pending index from this commit onward.
    /// A unique index is not guaranteed until the build completes.
    pub fn start_index_build(
        &mut self,
        collection: &str,
        definition: IndexDefinition,
    ) -> io::Result<()> {
        self.start_index_build_using(collection, definition, None)
    }

    /// Starts a build with progress authenticated by an independently kept key.
    pub fn start_index_build_guarded(
        &mut self,
        collection: &str,
        definition: IndexDefinition,
        maintenance_key: &MaintenanceKey,
    ) -> io::Result<()> {
        self.start_index_build_using(collection, definition, Some(maintenance_key))
    }

    fn start_index_build_using(
        &mut self,
        collection: &str,
        definition: IndexDefinition,
        maintenance_key: Option<&MaintenanceKey>,
    ) -> io::Result<()> {
        self.mutate(|this| {
            definition.validate()?;
            let mut metadata = (*this.metadata(collection)?).clone();
            if metadata
                .indexes
                .iter()
                .any(|index| index.name == definition.name)
                || metadata
                    .jobs
                    .iter()
                    .any(|job| job.name() == definition.name)
            {
                return Err(io::Error::new(
                    io::ErrorKind::AlreadyExists,
                    "index or index maintenance job already exists",
                ));
            }
            if metadata.indexes.len() + metadata.jobs.len() >= super::index::MAX_COLLECTION_INDEXES
            {
                return Err(key::invalid("collection exceeds 16 indexes and jobs"));
            }
            for kind in *b"IU" {
                let prefix = this.namespace().index(kind, collection, &definition.name)?;
                if !this.scan(&prefix, &key::end(&prefix), 1)?.is_empty() {
                    return Err(invalid_data("unexpected pre-existing index keys"));
                }
            }
            metadata.version = 2;
            let seal = maintenance_key::seal(
                maintenance_key,
                BUILD_PROGRESS_DOMAIN,
                (collection, &definition, Option::<&str>::None),
            )?;
            metadata.jobs.push(IndexJob::Building {
                definition,
                after: None,
                seal,
            });
            this.save_metadata(collection, &metadata)
        })
    }

    /// Protects an unfinished unguarded build with a fresh, separately saved
    /// key and the expected definition. Starts scanning from the beginning,
    /// checking pending entries against their documents during advancement.
    pub fn restart_index_build_guarded(
        &mut self,
        collection: &str,
        expected: &IndexDefinition,
        maintenance_key: &MaintenanceKey,
    ) -> io::Result<()> {
        self.mutate(|this| {
            let mut metadata = (*this.metadata(collection)?).clone();
            let position = job_position(&metadata, &expected.name)?;
            let IndexJob::Building {
                definition,
                after,
                seal,
            } = &mut metadata.jobs[position]
            else {
                return Err(key::invalid("index job is not a build"));
            };
            if seal.is_some() {
                return Err(key::invalid("index build is already guarded"));
            }
            if definition != expected {
                return Err(key::invalid(
                    "pending index does not match expected definition",
                ));
            }
            *seal = maintenance_key::seal(
                Some(maintenance_key),
                BUILD_PROGRESS_DOMAIN,
                (collection, expected, Option::<&str>::None),
            )?;
            *after = None;
            this.save_metadata(collection, &metadata)
        })
    }

    /// Scans at most `limit` documents and persists progress atomically. An
    /// empty page publishes the completed index. Conflicting writes can make
    /// the transaction return a conflict. Use [`crate::is_transaction_conflict`]
    /// on the directly returned error before retrying the entire step; a
    /// `WouldBlock` I/O error can instead have an uncertain outcome.
    pub fn advance_index_build(
        &mut self,
        collection: &str,
        name: &str,
        limit: usize,
    ) -> io::Result<IndexStep> {
        self.advance_index_build_using(collection, name, limit, None, None)
            .map(|(step, _)| step)
    }

    /// Verifies the guarded build definition and cursor before scanning or
    /// publishing. Use the key saved before starting the build.
    pub fn advance_index_build_guarded(
        &mut self,
        collection: &str,
        name: &str,
        limit: usize,
        maintenance_key: &MaintenanceKey,
    ) -> io::Result<IndexStep> {
        self.advance_index_build_using(collection, name, limit, Some(maintenance_key), None)
            .map(|(step, _)| step)
    }

    /// Advances only if the authenticated build matches the independently
    /// saved token. The returned token is provisional until commit. A
    /// completed step returns no successor token.
    pub fn advance_index_build_guarded_matching(
        &mut self,
        collection: &str,
        name: &str,
        limit: usize,
        maintenance_key: &MaintenanceKey,
        expected: MaintenanceProgress,
    ) -> io::Result<(IndexStep, Option<MaintenanceProgress>)> {
        self.advance_index_build_using(
            collection,
            name,
            limit,
            Some(maintenance_key),
            Some(expected),
        )
    }

    fn advance_index_build_using(
        &mut self,
        collection: &str,
        name: &str,
        limit: usize,
        maintenance_key: Option<&MaintenanceKey>,
        expected: Option<MaintenanceProgress>,
    ) -> io::Result<(IndexStep, Option<MaintenanceProgress>)> {
        self.mutate(|this| {
            validate_step(limit)?;
            let mut metadata = (*this.metadata(collection)?).clone();
            let position = job_position(&metadata, name)?;
            let (definition, after) = match &metadata.jobs[position] {
                IndexJob::Building {
                    definition,
                    after,
                    seal,
                } => {
                    maintenance_key::verify(
                        maintenance_key,
                        seal.as_ref(),
                        BUILD_PROGRESS_DOMAIN,
                        (collection, definition, after.as_deref()),
                        expected,
                    )?;
                    (definition.clone(), after.clone())
                }
                _ => return Err(key::invalid("index job is not a build")),
            };
            let prefix = this.namespace().collection(b'D', collection)?;
            let end = key::end(&prefix);
            let cursor = match after {
                Some(id) => this.namespace().document(collection, &id)?,
                None => prefix.clone(),
            };
            let rows = this.scan_document_page(&cursor, &end, limit)?;
            if rows.is_empty() {
                metadata.jobs.remove(position);
                metadata.indexes.push(definition);
                this.save_metadata(collection, &metadata)?;
                return Ok((
                    IndexStep {
                        processed: 0,
                        complete: true,
                    },
                    None,
                ));
            }
            let mut last = None;
            for (key_bytes, bytes) in &rows {
                let id = std::str::from_utf8(
                    key_bytes
                        .strip_prefix(prefix.as_slice())
                        .ok_or_else(|| invalid_data("invalid document key"))?,
                )
                .map_err(|_| invalid_data("invalid document ID"))?;
                key::id(id).map_err(|_| invalid_data("invalid document ID"))?;
                let document = Self::decode_document(bytes, &metadata.schema)?;
                if let Some(keys) =
                    index::keys(this.namespace(), collection, &definition, &document, id)?
                {
                    if this.has_index_entry(&keys.entry)? {
                        if let Some(unique) = &keys.unique {
                            if this.read_unique_owner(unique)?.as_deref() != Some(id.as_bytes()) {
                                return Err(invalid_data("invalid pending unique index entry"));
                            }
                        }
                    } else {
                        if let Some(unique) = &keys.unique {
                            if let Some(owner) = this.read_unique_owner(unique)? {
                                if owner == id.as_bytes() {
                                    return Err(invalid_data(
                                        "unique entry has no document index entry",
                                    ));
                                }
                                return Err(io::Error::new(
                                    io::ErrorKind::AlreadyExists,
                                    "unique index build found a duplicate",
                                ));
                            }
                        }
                        this.write(&keys.entry, &[])?;
                        if let Some(unique) = keys.unique {
                            this.write(&unique, id.as_bytes())?;
                        }
                    }
                }
                last = Some(id.to_owned());
            }
            let seal = maintenance_key::seal(
                maintenance_key,
                BUILD_PROGRESS_DOMAIN,
                (collection, &definition, last.as_deref()),
            )?;
            metadata.jobs[position] = IndexJob::Building {
                definition,
                after: last,
                seal,
            };
            this.save_metadata(collection, &metadata)?;
            Ok((
                IndexStep {
                    processed: rows.len(),
                    complete: false,
                },
                seal.map(MaintenanceProgress::from_bytes),
            ))
        })
    }

    /// Cancels a build and changes its job into an incremental cleanup.
    pub fn cancel_index_build(&mut self, collection: &str, name: &str) -> io::Result<()> {
        self.mutate(|this| {
            let mut metadata = (*this.metadata(collection)?).clone();
            let position = job_position(&metadata, name)?;
            if !matches!(metadata.jobs[position], IndexJob::Building { .. }) {
                return Err(key::invalid("index job is not a build"));
            }
            metadata.jobs[position] = IndexJob::Dropping {
                name: name.to_owned(),
                phase: IndexDropPhase::Entries,
                after: None,
            };
            this.save_metadata(collection, &metadata)
        })
    }

    /// Makes an active index unavailable and starts durable incremental removal.
    pub fn start_index_drop(&mut self, collection: &str, name: &str) -> io::Result<()> {
        self.mutate(|this| {
            let mut metadata = (*this.metadata(collection)?).clone();
            let position = metadata
                .indexes
                .iter()
                .position(|index| index.name == name)
                .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "index does not exist"))?;
            metadata.indexes.remove(position);
            metadata.version = 2;
            metadata.jobs.push(IndexJob::Dropping {
                name: name.to_owned(),
                phase: IndexDropPhase::Entries,
                after: None,
            });
            this.save_metadata(collection, &metadata)
        })
    }

    /// Removes at most `limit` index keys and persists its cursor atomically.
    /// An empty entries page advances to unique keys; an empty unique page
    /// completes the job and releases the index name. A cursor that still has
    /// an entry or unique key at or before its position fails the step before
    /// any key is removed. The unique phase also requires the entry namespace
    /// to be empty, so a phase change cannot release the name while entry keys
    /// remain. The failed step is not submitted; earlier steps stay durable.
    pub fn advance_index_drop(
        &mut self,
        collection: &str,
        name: &str,
        limit: usize,
    ) -> io::Result<IndexStep> {
        self.mutate(|this| {
            validate_step(limit)?;
            let mut metadata = (*this.metadata(collection)?).clone();
            let position = job_position(&metadata, name)?;
            let (phase, after) = match &metadata.jobs[position] {
                IndexJob::Dropping { phase, after, .. } => (*phase, after.clone()),
                _ => return Err(key::invalid("index job is not a drop")),
            };
            // Unique cleanup is only valid after every entry key is gone.
            // Checking first refuses a forged unique phase before it deletes
            // the unique namespace and then reports completion.
            if phase == IndexDropPhase::Unique
                && !index_namespace_empty(this, b'I', collection, name)?
            {
                return Err(invalid_data("index drop cursor skipped existing keys"));
            }
            let kind = match phase {
                IndexDropPhase::Entries => b'I',
                IndexDropPhase::Unique => b'U',
            };
            // The saved cursor is the last removed key. A surviving key at or
            // before it was not removed, so continuing would skip it or treat
            // a non-empty namespace as finished.
            if let Some(cursor) = &after {
                if first_index_key(this, kind, collection, name)?
                    .is_some_and(|first| first.as_slice() <= cursor.as_slice())
                {
                    return Err(invalid_data("index drop cursor skipped existing keys"));
                }
            }
            let (prefix, end) = index_prefix(this.namespace(), kind, collection, name)?;
            let cursor = after.unwrap_or(prefix);
            let rows = this.scan(&cursor, &end, limit)?;
            if rows.is_empty() {
                if phase == IndexDropPhase::Entries {
                    metadata.jobs[position] = IndexJob::Dropping {
                        name: name.to_owned(),
                        phase: IndexDropPhase::Unique,
                        after: None,
                    };
                    this.save_metadata(collection, &metadata)?;
                    return Ok(IndexStep {
                        processed: 0,
                        complete: false,
                    });
                }
                metadata.jobs.remove(position);
                this.save_metadata(collection, &metadata)?;
                return Ok(IndexStep {
                    processed: 0,
                    complete: true,
                });
            }
            for (key, _) in &rows {
                this.remove(key)?;
            }
            let after = rows.last().map(|(key, _)| key.clone());
            metadata.jobs[position] = IndexJob::Dropping {
                name: name.to_owned(),
                phase,
                after,
            };
            this.save_metadata(collection, &metadata)?;
            Ok(IndexStep {
                processed: rows.len(),
                complete: false,
            })
        })
    }

    /// Lists resumable index jobs without exposing partially built indexes.
    pub fn index_jobs(&self, collection: &str) -> io::Result<Vec<IndexJobStatus>> {
        Ok(self
            .metadata(collection)?
            .jobs
            .iter()
            .map(IndexJob::status)
            .collect())
    }
}
