//! Experimental, transactional JSON documents over the shared storage engine.
mod aggregate;
mod aggregate_stats;
mod bulk;
mod detailed_mutations;
mod equality;
mod filter;
pub(crate) mod flat;
mod index;
mod integrity;
mod key;
mod lifecycle;
mod maintenance_key;
mod matching;
mod online_index;
mod planner;
mod query;
mod relationship;
mod retained;
mod schema;
mod schema_migration;
mod snapshot;
mod transaction;
mod transfer;
mod update;

#[cfg(test)]
pub(crate) mod array_fault_model;

#[cfg(test)]
pub(crate) mod detailed_fault_model;

#[cfg(test)]
mod point_read_tests;

pub use aggregate::{
    AggregateGroup, AggregateRequest, AggregateResult, LookupEntry, LookupResult,
    PlannedLookupResult,
};
pub use aggregate_stats::{
    AggregateStatsGroup, AggregateStatsRequest, AggregateStatsResult, NumericFieldStats,
    PlannedAggregateStatsResult,
};
pub use bulk::{BulkOperation, BulkResult};
pub use filter::{
    Comparison, DocumentFilter, DocumentQuery, DocumentQueryResult, DocumentSort, QueryPlan,
};
pub use index::{IndexDefinition, IndexValue, PartialFilter};
pub use integrity::CollectionIntegrity;
pub use lifecycle::CollectionDropStep;
pub use maintenance_key::{MaintenanceKey, MaintenanceProgress};
pub use matching::{MAX_MATCHED_DOCUMENTS, MatchOptions, MatchSelection};
pub use online_index::{IndexDropPhase, IndexJobStatus, IndexStep};
pub use planner::{
    DocumentEstimateLimits, DocumentIndexRecommendation, DocumentQueryAccess,
    DocumentQueryEstimate, DocumentQueryEstimates, DocumentQueryExplanation, DocumentQueryProbe,
    PlannedDocumentQueryResult,
};
pub use query::{DocumentEntry, DocumentPage, IndexBound, IndexCursor, IndexQuery, IndexQueryPlan};
pub use relationship::{
    LookupManyEntry, LookupManyLimits, LookupManyResult, MAX_LOOKUP_MANY_PER_SOURCE,
    MAX_LOOKUP_MANY_RELATED, MAX_LOOKUP_MANY_RESPONSE_BYTES, PlannedLookupManyResult,
};
pub use schema::{CollectionSchema, FieldRule, FieldType};
pub use schema_migration::{
    SchemaMigrationReview, SchemaMigrationStatus, SchemaMigrationViolation, SchemaStep,
};
pub use snapshot::DocumentSnapshot;
pub(crate) use transaction::StoredDocument;
pub use transaction::{DocumentReadLimits, DocumentRequestUsage, DocumentTransaction};
pub use transfer::{MAX_COLLECTION_ARCHIVE_BYTES, MAX_COLLECTION_ARCHIVE_DOCUMENTS};
pub use update::{DocumentUpdate, FieldCondition, MAX_DOCUMENT_UPDATE_INPUT_BYTES};

use crate::retained_candidate::{AuthorizedRetainedStore, ManagedRetainedStore, RetainedAuthority};
use crate::{
    CancellationToken, CheckpointStore, CheckpointTransactionMode, ControlledTransactionError,
    Store, TimedTransactionError, TransactionFailure, TransactionMode,
};
use serde_json::Value;
use std::io;
use std::sync::Mutex;
use std::time::Instant;

/// Transaction validation and admission mode for controlled document work.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DocumentTransactionMode {
    /// Reject when any write intervenes.
    Conservative,
    /// Validate observed point keys and complete scanned ranges.
    ReadSet,
    /// Read-set validation with FIFO admission among participating callers.
    ReadSetFifo,
}

/// Logical callback reads and read-set revalidation for one transaction.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DocumentTransactionLimits {
    /// Logical point requests, scan pages, entries, and their key/value bytes.
    pub reads: DocumentReadLimits,
    /// Cumulative point and range-item checks after intervening writes.
    pub max_validation_items: u64,
}

/// Cumulative logical work ceilings for a document transaction.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DocumentRequestLimits {
    /// Callback read and read-set validation limits.
    pub transaction: DocumentTransactionLimits,
    /// Maximum individual puts and deletes submitted to staging. Includes
    /// repeated writes, metadata changes, and document index maintenance.
    pub max_write_units: usize,
    /// Maximum logical bytes submitted to staging. A put counts its key and
    /// value. A delete counts its key. Replaced staged data is charged again.
    pub max_write_bytes: usize,
}

/// A document view over one already-open store. The document namespace must
/// not be modified using the raw key/value API. This is not a security boundary.
pub struct DocumentDatabase<'a> {
    backend: Backend<'a>,
}

enum Backend<'a> {
    Store(&'a Store),
    /// The namespace is fixed when the view is created.
    Checkpoint(&'a CheckpointStore, key::Namespace),
    Retained(Mutex<&'a mut dyn retained::Backend>),
}

impl<'a> DocumentDatabase<'a> {
    #[cfg(feature = "packed-sql")]
    pub(crate) fn packed_projection_snapshot(&self) -> io::Result<Option<crate::Snapshot<'a>>> {
        match self.backend {
            Backend::Store(store) => store.packed_projection_snapshot().map(Some),
            _ => Ok(None),
        }
    }

    /// Uses the ordinary in-memory-index store.
    pub fn new(store: &'a Store) -> Self {
        Self {
            backend: Backend::Store(store),
        }
    }

    /// Uses the checkpoint-backed writable store.
    pub fn with_checkpoint_store(store: &'a CheckpointStore) -> Self {
        Self {
            backend: Backend::Checkpoint(store, key::Namespace::Documents),
        }
    }

    /// A view over tables that no public document view can read or write.
    /// Only the SQL layer may hold one; never hand it to a caller.
    pub(crate) fn isolated_sql(store: &'a CheckpointStore) -> Self {
        Self {
            backend: Backend::Checkpoint(store, key::Namespace::IsolatedSql),
        }
    }

    /// Exclusively borrows a managed retained catalog for document work.
    /// All modes serialize transactions. A concurrent or reentrant call
    /// returns `WouldBlock` immediately. Separate views cannot borrow the
    /// same catalog at once.
    pub fn with_managed_retained_store(store: &'a mut ManagedRetainedStore) -> Self {
        Self {
            backend: Backend::Retained(Mutex::new(store)),
        }
    }

    /// Exclusively borrows an authority-checked retained catalog. Document
    /// transactions, including read-only transactions, validate authority.
    /// All modes serialize transactions and reject concurrent or reentrant calls.
    pub fn with_authorized_retained_store<A: RetainedAuthority + Send>(
        store: &'a mut AuthorizedRetainedStore<A>,
    ) -> Self {
        Self {
            backend: Backend::Retained(Mutex::new(store)),
        }
    }

    /// Runs a conservative serializable transaction containing document and
    /// unreserved raw key/value operations. No automatic retry is performed.
    /// Commit errors may have an unknown outcome, as with the underlying store.
    pub fn transaction<T>(
        &self,
        action: impl FnOnce(&mut DocumentTransaction<'_, '_>) -> io::Result<T>,
    ) -> io::Result<T> {
        match self.backend {
            Backend::Store(store) => store.transaction(|tx| {
                let mut transaction = DocumentTransaction::ordinary(tx);
                let result = action(&mut transaction);
                transaction.finish(result)
            }),
            Backend::Checkpoint(store, namespace) => store.transaction(|tx| {
                let mut transaction = DocumentTransaction::checkpoint(tx, namespace);
                let result = action(&mut transaction);
                transaction.finish(result)
            }),
            Backend::Retained(ref store) => retained::run(store, None, None, action)
                .map_err(|error| retained::into_timed(error).into_io()),
        }
    }

    /// Runs a transaction with bounded point and complete-range validation.
    /// Unrelated intervening writes need not conflict. Callbacks are not
    /// retried; callers must handle conflicts and external side effects.
    pub fn transaction_with_read_set<T>(
        &self,
        action: impl FnOnce(&mut DocumentTransaction<'_, '_>) -> io::Result<T>,
    ) -> io::Result<T> {
        match self.backend {
            Backend::Store(store) => store.transaction_with_read_set(|tx| {
                let mut transaction = DocumentTransaction::ordinary(tx);
                let result = action(&mut transaction);
                transaction.finish(result)
            }),
            Backend::Checkpoint(store, namespace) => store.transaction_with_read_set(|tx| {
                let mut transaction = DocumentTransaction::checkpoint(tx, namespace);
                let result = action(&mut transaction);
                transaction.finish(result)
            }),
            Backend::Retained(ref store) => retained::run(store, None, None, action)
                .map_err(|error| retained::into_timed(error).into_io()),
        }
    }

    /// Runs a transaction with an operation-boundary deadline. Expiry before
    /// commit means no staged writes were submitted. I/O errors can still have
    /// unknown outcomes; callbacks and I/O are not forcibly interrupted.
    pub fn transaction_until<T>(
        &self,
        deadline: Instant,
        mode: DocumentTransactionMode,
        action: impl FnOnce(&mut DocumentTransaction<'_, '_>) -> io::Result<T>,
    ) -> Result<T, TimedTransactionError> {
        match self.backend {
            Backend::Store(store) => {
                let mode = match mode {
                    DocumentTransactionMode::Conservative => TransactionMode::Conservative,
                    DocumentTransactionMode::ReadSet => TransactionMode::ReadSet,
                    DocumentTransactionMode::ReadSetFifo => TransactionMode::ReadSetFifo,
                };
                store.transaction_until(deadline, mode, |tx| {
                    let mut transaction = DocumentTransaction::ordinary(tx);
                    let result = action(&mut transaction);
                    transaction.finish(result)
                })
            }
            Backend::Checkpoint(store, namespace) => {
                let mode = match mode {
                    DocumentTransactionMode::Conservative => {
                        CheckpointTransactionMode::Conservative
                    }
                    DocumentTransactionMode::ReadSet => CheckpointTransactionMode::ReadSet,
                    DocumentTransactionMode::ReadSetFifo => CheckpointTransactionMode::ReadSetFifo,
                };
                store.transaction_until(deadline, mode, |tx| {
                    let mut transaction = DocumentTransaction::checkpoint(tx, namespace);
                    let result = action(&mut transaction);
                    transaction.finish(result)
                })
            }
            Backend::Retained(ref store) => {
                retained::run(store, Some(deadline), None, action).map_err(retained::into_timed)
            }
        }
    }

    /// Runs document and raw-key work with cooperative cancellation and an
    /// optional deadline, preserving the underlying atomic commit semantics.
    /// Cancellation is only reported before staged changes are submitted;
    /// commit I/O errors can still have an unknown outcome. Callback side
    /// effects, I/O and ordinary lock waits cannot be forcibly interrupted.
    pub fn transaction_controlled<T>(
        &self,
        cancellation: &CancellationToken,
        deadline: Option<Instant>,
        mode: DocumentTransactionMode,
        action: impl FnOnce(&mut DocumentTransaction<'_, '_>) -> io::Result<T>,
    ) -> Result<T, ControlledTransactionError> {
        match self.backend {
            Backend::Store(store) => {
                let mode = match mode {
                    DocumentTransactionMode::Conservative => TransactionMode::Conservative,
                    DocumentTransactionMode::ReadSet => TransactionMode::ReadSet,
                    DocumentTransactionMode::ReadSetFifo => TransactionMode::ReadSetFifo,
                };
                store.transaction_controlled(cancellation, deadline, mode, |tx| {
                    let mut transaction = DocumentTransaction::ordinary(tx);
                    let result = action(&mut transaction);
                    transaction.finish(result)
                })
            }
            Backend::Checkpoint(store, namespace) => {
                let mode = match mode {
                    DocumentTransactionMode::Conservative => {
                        CheckpointTransactionMode::Conservative
                    }
                    DocumentTransactionMode::ReadSet => CheckpointTransactionMode::ReadSet,
                    DocumentTransactionMode::ReadSetFifo => CheckpointTransactionMode::ReadSetFifo,
                };
                store.transaction_controlled(cancellation, deadline, mode, |tx| {
                    let mut transaction = DocumentTransaction::checkpoint(tx, namespace);
                    let result = action(&mut transaction);
                    transaction.finish(result)
                })
            }
            Backend::Retained(ref store) => {
                retained::run(store, deadline, Some(cancellation), action)
                    .map_err(retained::into_controlled)
            }
        }
    }

    /// Runs document and raw-key work with structured transaction outcomes.
    ///
    /// Callback failures include a document mutation failure detected while
    /// finishing staging. Confirmed aborts apply only to this transaction's
    /// staged changes; independent writes and other callback effects remain.
    /// Reconcile unknown outcomes before retry; recovery alone may not show
    /// whether a particular operation took effect. Deadlines and cancellation
    /// are cooperative, and panics unwind instead of returning a failure.
    pub fn transaction_detailed<T>(
        &self,
        mode: DocumentTransactionMode,
        deadline: Option<Instant>,
        cancellation: Option<&CancellationToken>,
        action: impl FnOnce(&mut DocumentTransaction<'_, '_>) -> io::Result<T>,
    ) -> Result<T, TransactionFailure> {
        self.transaction_detailed_with_validation_limit(mode, deadline, cancellation, None, action)
    }

    fn transaction_detailed_with_validation_limit<T>(
        &self,
        mode: DocumentTransactionMode,
        deadline: Option<Instant>,
        cancellation: Option<&CancellationToken>,
        validation_limit: Option<u64>,
        action: impl FnOnce(&mut DocumentTransaction<'_, '_>) -> io::Result<T>,
    ) -> Result<T, TransactionFailure> {
        match self.backend {
            Backend::Store(store) => {
                let mode = match mode {
                    DocumentTransactionMode::Conservative => TransactionMode::Conservative,
                    DocumentTransactionMode::ReadSet => TransactionMode::ReadSet,
                    DocumentTransactionMode::ReadSetFifo => TransactionMode::ReadSetFifo,
                };
                store.transaction_detailed_with_validation_limit(
                    mode,
                    deadline,
                    cancellation,
                    validation_limit,
                    |tx| {
                        let mut transaction = DocumentTransaction::ordinary(tx);
                        let result = action(&mut transaction);
                        transaction.finish(result)
                    },
                )
            }
            Backend::Checkpoint(store, namespace) => {
                let mode = match mode {
                    DocumentTransactionMode::Conservative => {
                        CheckpointTransactionMode::Conservative
                    }
                    DocumentTransactionMode::ReadSet => CheckpointTransactionMode::ReadSet,
                    DocumentTransactionMode::ReadSetFifo => CheckpointTransactionMode::ReadSetFifo,
                };
                store.transaction_detailed_with_validation_limit(
                    mode,
                    deadline,
                    cancellation,
                    validation_limit,
                    |tx| {
                        let mut transaction = DocumentTransaction::checkpoint(tx, namespace);
                        let result = action(&mut transaction);
                        transaction.finish(result)
                    },
                )
            }
            Backend::Retained(ref store) => retained::run(store, deadline, cancellation, action),
        }
    }

    /// Runs a detailed transaction with cumulative logical read limits.
    /// Reads of staged data, documents, metadata, indexes and raw keys all
    /// count. The first over-limit read returns an error and aborts the
    /// transaction even if the callback handles it. Logical limits do not
    /// bound every byte of I/O, elapsed time, or allocation.
    pub fn transaction_with_read_limits<T>(
        &self,
        limits: DocumentReadLimits,
        mode: DocumentTransactionMode,
        deadline: Option<Instant>,
        cancellation: Option<&CancellationToken>,
        action: impl FnOnce(&mut DocumentTransaction<'_, '_>) -> io::Result<T>,
    ) -> Result<T, TransactionFailure> {
        self.transaction_detailed(mode, deadline, cancellation, |tx| {
            tx.limit_reads(limits);
            action(tx)
        })
    }

    /// Runs a detailed transaction with independent callback-read and
    /// read-set validation limits. On the ordinary store validation happens
    /// at commit. Checkpoint-backed transactions share the budget between
    /// callback revalidation and commit. An observed point or compared range
    /// item costs one validation unit. Initial observations and checks of
    /// the same generation use zero validation units. Conservative and
    /// serialized retained transactions do not replay a read set.
    /// Exceeding either limit prevents append even if the callback catches
    /// the error. Limits are inclusive and measure logical work.
    pub fn transaction_with_limits<T>(
        &self,
        limits: DocumentTransactionLimits,
        mode: DocumentTransactionMode,
        deadline: Option<Instant>,
        cancellation: Option<&CancellationToken>,
        action: impl FnOnce(&mut DocumentTransaction<'_, '_>) -> io::Result<T>,
    ) -> Result<T, TransactionFailure> {
        self.transaction_detailed_with_validation_limit(
            mode,
            deadline,
            cancellation,
            Some(limits.max_validation_items),
            |tx| {
                tx.limit_reads(limits.reads);
                action(tx)
            },
        )
    }

    /// Runs a detailed transaction under inclusive read, validation, and
    /// cumulative staging limits. The first over-limit staging write aborts
    /// the transaction even if the callback handles the error. Limits count
    /// logical work and exclude encoding, allocations, and elapsed time.
    pub fn transaction_with_request_limits<T>(
        &self,
        limits: DocumentRequestLimits,
        mode: DocumentTransactionMode,
        deadline: Option<Instant>,
        cancellation: Option<&CancellationToken>,
        action: impl FnOnce(&mut DocumentTransaction<'_, '_>) -> io::Result<T>,
    ) -> Result<T, TransactionFailure> {
        self.transaction_with_limits(limits.transaction, mode, deadline, cancellation, |tx| {
            tx.limit_writes(limits.max_write_units, limits.max_write_bytes);
            action(tx)
        })
    }

    /// Creates an empty collection and persists its schema atomically.
    pub fn create_collection(&self, collection: &str, schema: CollectionSchema) -> io::Result<()> {
        self.transaction(|tx| tx.create_collection(collection, schema))
    }

    /// Reviews one page against the current database view. For a stable
    /// multi-page review while other writes run, use a document snapshot.
    pub fn review_schema_migration(
        &self,
        collection: &str,
        schema: &CollectionSchema,
        after: Option<&str>,
        limit: usize,
    ) -> io::Result<SchemaMigrationReview> {
        self.transaction(|tx| tx.review_schema_migration(collection, schema, after, limit))
    }

    /// Starts a durable incremental schema migration.
    pub fn start_schema_migration(
        &self,
        collection: &str,
        schema: CollectionSchema,
    ) -> io::Result<()> {
        self.transaction(|tx| tx.start_schema_migration(collection, schema))
    }

    /// Starts an incremental schema migration with authenticated progress.
    pub fn start_schema_migration_guarded(
        &self,
        collection: &str,
        schema: CollectionSchema,
        key: &MaintenanceKey,
    ) -> io::Result<()> {
        self.transaction(|tx| tx.start_schema_migration_guarded(collection, schema, key))
    }

    /// Restarts an unguarded migration with a fresh key and a verified definition.
    pub fn restart_schema_migration_guarded(
        &self,
        collection: &str,
        expected: &CollectionSchema,
        key: &MaintenanceKey,
    ) -> io::Result<()> {
        self.transaction(|tx| tx.restart_schema_migration_guarded(collection, expected, key))
    }

    /// Advances a schema migration by a bounded number of documents.
    pub fn advance_schema_migration(
        &self,
        collection: &str,
        limit: usize,
    ) -> io::Result<SchemaStep> {
        self.transaction(|tx| tx.advance_schema_migration(collection, limit))
    }

    /// Advances a guarded migration using its independently saved key.
    pub fn advance_schema_migration_guarded(
        &self,
        collection: &str,
        limit: usize,
        key: &MaintenanceKey,
    ) -> io::Result<SchemaStep> {
        self.transaction(|tx| tx.advance_schema_migration_guarded(collection, limit, key))
    }

    /// Cancels a pending schema migration without changing the active schema.
    pub fn cancel_schema_migration(&self, collection: &str) -> io::Result<()> {
        self.transaction(|tx| tx.cancel_schema_migration(collection))
    }

    /// Inspects the pending schema migration, if any.
    pub fn schema_migration(&self, collection: &str) -> io::Result<Option<SchemaMigrationStatus>> {
        self.transaction(|tx| tx.schema_migration(collection))
    }

    /// Validates existing documents and replaces a collection schema atomically.
    pub fn set_schema(&self, collection: &str, schema: CollectionSchema) -> io::Result<()> {
        self.transaction(|tx| tx.set_schema(collection, schema))
    }

    /// Removes a bounded collection and its indexes atomically.
    pub fn drop_collection(&self, collection: &str) -> io::Result<()> {
        self.transaction(|tx| tx.drop_collection(collection))
    }

    /// Starts an irreversible, resumable collection deletion.
    pub fn start_collection_drop(&self, collection: &str) -> io::Result<()> {
        self.transaction(|tx| tx.start_collection_drop(collection))
    }

    /// Reports a collection's pending incremental deletion marker.
    pub fn collection_drop_in_progress(&self, collection: &str) -> io::Result<bool> {
        self.transaction(|tx| tx.collection_drop_in_progress(collection))
    }

    /// Advances an incremental collection deletion by at most `limit` keys.
    pub fn advance_collection_drop(
        &self,
        collection: &str,
        limit: usize,
    ) -> io::Result<CollectionDropStep> {
        self.transaction(|tx| tx.advance_collection_drop(collection, limit))
    }

    /// Runs a bounded atomic batch of document operations.
    pub fn bulk(&self, operations: &[BulkOperation<'_>]) -> io::Result<Vec<BulkResult>> {
        self.transaction(|tx| tx.bulk(operations))
    }

    /// Atomically applies `updates` to every document matching `filter` in
    /// one transaction and returns how many changed. See
    /// [`DocumentTransaction::update_matching`].
    pub fn update_matching(
        &self,
        collection: &str,
        filter: &DocumentFilter,
        updates: &[DocumentUpdate],
        options: MatchOptions,
    ) -> io::Result<usize> {
        self.transaction(|tx| tx.update_matching(collection, filter, updates, options))
    }

    /// Atomically deletes every document matching `filter` in one transaction
    /// and returns how many were deleted. See
    /// [`DocumentTransaction::delete_matching`].
    pub fn delete_matching(
        &self,
        collection: &str,
        filter: &DocumentFilter,
        options: MatchOptions,
    ) -> io::Result<usize> {
        self.transaction(|tx| tx.delete_matching(collection, filter, options))
    }

    /// Reads a document by ID. Missing documents return `None`.
    ///
    /// On the ordinary store, this captures the metadata and document
    /// locations together without copying the full index. It still conflicts
    /// if any write intervenes, checks the store's health, verifies both
    /// values, and shares the per-store snapshot admission count. Separate
    /// calls do not form a snapshot. The checkpoint-backed path retains its
    /// existing transaction behavior.
    pub fn get(&self, collection: &str, id: &str) -> io::Result<Option<Value>> {
        self.point_get(collection, id, false)
    }

    /// Reads a document with read-set validation. On ordinary stores,
    /// unrelated writes do not invalidate the captured metadata and document.
    /// A changed binding or replaced log can still produce a conflict.
    pub fn get_with_read_set(&self, collection: &str, id: &str) -> io::Result<Option<Value>> {
        self.point_get(collection, id, true)
    }

    fn point_get(&self, collection: &str, id: &str, read_set: bool) -> io::Result<Option<Value>> {
        if let Backend::Store(store) = self.backend {
            let keys = key::Namespace::Documents
                .collection(b'M', collection)
                .and_then(|metadata| {
                    key::Namespace::Documents
                        .document(collection, id)
                        .map(|document| (metadata, document))
                });
            if let Ok((metadata, document)) = keys {
                let decode =
                    |metadata, read_document: &mut dyn FnMut() -> io::Result<Option<Vec<u8>>>| {
                        let metadata = DocumentTransaction::decode_metadata(
                            key::Namespace::Documents,
                            collection,
                            metadata,
                        )?;
                        read_document()?
                            .map(|bytes| {
                                DocumentTransaction::decode_document(&bytes, &metadata.schema)
                            })
                            .transpose()
                    };
                return if read_set {
                    store.read_two_validated(&metadata, &document, true, decode)
                } else {
                    store.read_two_consistent(&metadata, &document, decode)
                };
            }
        }
        if read_set {
            return self.transaction_with_read_set(|tx| tx.get(collection, id));
        }
        self.transaction(|tx| tx.get(collection, id))
    }

    /// Inserts a new document, failing if its ID already exists.
    pub fn insert(&self, collection: &str, id: &str, document: &Value) -> io::Result<()> {
        self.transaction(|tx| tx.insert(collection, id, document))
    }

    /// Replaces an existing document, or inserts it when `upsert` is true.
    pub fn replace(
        &self,
        collection: &str,
        id: &str,
        document: &Value,
        upsert: bool,
    ) -> io::Result<()> {
        self.transaction(|tx| tx.replace(collection, id, document, upsert))
    }

    /// Conditionally applies ordered updates in one transaction.
    pub fn update_if(
        &self,
        collection: &str,
        id: &str,
        conditions: &[FieldCondition],
        updates: &[DocumentUpdate],
        upsert: bool,
    ) -> io::Result<bool> {
        self.transaction(|tx| tx.update_if(collection, id, conditions, updates, upsert))
    }

    /// Checks every document and index key within bounded verification limits.
    pub fn verify_collection(&self, collection: &str) -> io::Result<CollectionIntegrity> {
        self.transaction(|tx| tx.verify_collection(collection))
    }

    /// Atomically rebuilds a bounded index from valid collection documents.
    pub fn rebuild_index(&self, collection: &str, name: &str) -> io::Result<()> {
        self.transaction(|tx| tx.rebuild_index(collection, name))
    }

    /// Starts a durable incremental index build.
    pub fn start_index_build(
        &self,
        collection: &str,
        definition: IndexDefinition,
    ) -> io::Result<()> {
        self.transaction(|tx| tx.start_index_build(collection, definition))
    }

    /// Starts an incremental index build with authenticated progress.
    pub fn start_index_build_guarded(
        &self,
        collection: &str,
        definition: IndexDefinition,
        key: &MaintenanceKey,
    ) -> io::Result<()> {
        self.transaction(|tx| tx.start_index_build_guarded(collection, definition, key))
    }

    /// Restarts an unguarded index build with a fresh key and a verified definition.
    pub fn restart_index_build_guarded(
        &self,
        collection: &str,
        expected: &IndexDefinition,
        key: &MaintenanceKey,
    ) -> io::Result<()> {
        self.transaction(|tx| tx.restart_index_build_guarded(collection, expected, key))
    }

    /// Advances an incremental index build by a bounded number of documents.
    pub fn advance_index_build(
        &self,
        collection: &str,
        name: &str,
        limit: usize,
    ) -> io::Result<IndexStep> {
        self.transaction(|tx| tx.advance_index_build(collection, name, limit))
    }

    /// Advances a guarded build using its independently saved key.
    pub fn advance_index_build_guarded(
        &self,
        collection: &str,
        name: &str,
        limit: usize,
        key: &MaintenanceKey,
    ) -> io::Result<IndexStep> {
        self.transaction(|tx| tx.advance_index_build_guarded(collection, name, limit, key))
    }

    /// Cancels an incremental index build and starts cleanup.
    pub fn cancel_index_build(&self, collection: &str, name: &str) -> io::Result<()> {
        self.transaction(|tx| tx.cancel_index_build(collection, name))
    }

    /// Makes an index unavailable and starts incremental cleanup.
    pub fn start_index_drop(&self, collection: &str, name: &str) -> io::Result<()> {
        self.transaction(|tx| tx.start_index_drop(collection, name))
    }

    /// Advances an incremental index drop by a bounded number of keys.
    /// A cursor with a surviving key at or before it, or a unique phase that
    /// still has entry keys, returns `InvalidData` and does not submit the step.
    pub fn advance_index_drop(
        &self,
        collection: &str,
        name: &str,
        limit: usize,
    ) -> io::Result<IndexStep> {
        self.transaction(|tx| tx.advance_index_drop(collection, name, limit))
    }

    /// Lists durable, resumable index builds and drops.
    pub fn index_jobs(&self, collection: &str) -> io::Result<Vec<IndexJobStatus>> {
        self.transaction(|tx| tx.index_jobs(collection))
    }

    /// Builds a secondary index atomically within the documented limits.
    pub fn create_index(&self, collection: &str, definition: IndexDefinition) -> io::Result<()> {
        self.transaction(|tx| tx.create_index(collection, definition))
    }

    /// Drops a secondary index atomically within the documented limits.
    pub fn drop_index(&self, collection: &str, name: &str) -> io::Result<()> {
        self.transaction(|tx| tx.drop_index(collection, name))
    }

    /// Aggregates a bounded collection scan.
    pub fn aggregate(
        &self,
        collection: &str,
        request: &AggregateRequest,
    ) -> io::Result<AggregateResult> {
        self.transaction(|tx| tx.aggregate(collection, request))
    }

    /// Computes bounded grouped integer statistics over one collection scan.
    pub fn aggregate_stats(
        &self,
        collection: &str,
        request: &AggregateStatsRequest,
    ) -> io::Result<AggregateStatsResult> {
        self.transaction(|tx| tx.aggregate_stats(collection, request))
    }

    /// Computes bounded grouped integer statistics using a qualifying index
    /// or a complete scan and reports the chosen access path.
    pub fn aggregate_stats_planned(
        &self,
        collection: &str,
        request: &AggregateStatsRequest,
    ) -> io::Result<PlannedAggregateStatsResult> {
        self.transaction(|tx| tx.aggregate_stats_planned(collection, request))
    }

    /// Follows string IDs from a bounded source query into another collection.
    pub fn lookup(
        &self,
        collection: &str,
        query: &DocumentQuery,
        local_path: &[String],
        foreign_collection: &str,
    ) -> io::Result<LookupResult> {
        self.transaction(|tx| tx.lookup(collection, query, local_path, foreign_collection))
    }

    /// Uses the bounded query planner for the source of an ID lookup.
    pub fn lookup_planned(
        &self,
        collection: &str,
        query: &DocumentQuery,
        local_path: &[String],
        foreign_collection: &str,
    ) -> io::Result<PlannedLookupResult> {
        self.transaction(|tx| tx.lookup_planned(collection, query, local_path, foreign_collection))
    }

    /// Follows complete scalar tuples into a named unique index in one
    /// transaction. Supply the local paths in the foreign index's field order.
    pub fn lookup_unique_index(
        &self,
        collection: &str,
        query: &DocumentQuery,
        local_paths: &[Vec<String>],
        foreign_collection: &str,
        foreign_index: &str,
    ) -> io::Result<LookupResult> {
        self.transaction(|tx| {
            tx.lookup_unique_index(
                collection,
                query,
                local_paths,
                foreign_collection,
                foreign_index,
            )
        })
    }

    /// Resolves every foreign document related to each source row through a
    /// named non-unique index, in one transaction. See
    /// [`DocumentTransaction::lookup_many`].
    pub fn lookup_many(
        &self,
        collection: &str,
        query: &DocumentQuery,
        local_paths: &[Vec<String>],
        foreign: (&str, &str),
        limits: LookupManyLimits,
    ) -> io::Result<LookupManyResult> {
        self.transaction(|tx| tx.lookup_many(collection, query, local_paths, foreign, limits))
    }

    /// Like [`Self::lookup_many`], selecting source rows with the planner.
    pub fn lookup_many_planned(
        &self,
        collection: &str,
        query: &DocumentQuery,
        local_paths: &[Vec<String>],
        foreign: (&str, &str),
        limits: LookupManyLimits,
    ) -> io::Result<PlannedLookupManyResult> {
        self.transaction(|tx| {
            tx.lookup_many_planned(collection, query, local_paths, foreign, limits)
        })
    }

    /// Uses the bounded query planner for the source of a unique-tuple lookup.
    pub fn lookup_unique_index_planned(
        &self,
        collection: &str,
        query: &DocumentQuery,
        local_paths: &[Vec<String>],
        foreign_collection: &str,
        foreign_index: &str,
    ) -> io::Result<PlannedLookupResult> {
        self.transaction(|tx| {
            tx.lookup_unique_index_planned(
                collection,
                query,
                local_paths,
                foreign_collection,
                foreign_index,
            )
        })
    }

    /// Executes a bounded collection scan with filter, sorting and projection.
    pub fn query(
        &self,
        collection: &str,
        query: &DocumentQuery,
    ) -> io::Result<DocumentQueryResult> {
        self.transaction(|tx| tx.query(collection, query))
    }

    /// Describes how `query_planned` would execute using only the collection
    /// metadata observed by this call.
    pub fn explain_query(
        &self,
        collection: &str,
        query: &DocumentQuery,
    ) -> io::Result<DocumentQueryExplanation> {
        self.transaction(|tx| tx.explain_query(collection, query))
    }

    /// Suggests a secondary index without creating it. See
    /// [`DocumentTransaction::recommend_query_index`].
    pub fn recommend_query_index(
        &self,
        collection: &str,
        query: &DocumentQuery,
    ) -> io::Result<Option<DocumentIndexRecommendation>> {
        self.transaction(|tx| tx.recommend_query_index(collection, query))
    }

    /// Executes a bounded query using qualifying index probes, including
    /// unions of independently indexable disjuncts. Falls back to a collection
    /// scan. Partial indexes require a provably implied guard.
    pub fn query_planned(
        &self,
        collection: &str,
        query: &DocumentQuery,
    ) -> io::Result<PlannedDocumentQueryResult> {
        self.transaction(|tx| tx.query_planned(collection, query))
    }

    /// Like [`Self::query_planned`], choosing among eligible range paths by
    /// bounded index-entry counts limited by `limits`. See
    /// [`DocumentTransaction::query_planned_estimated`].
    pub fn query_planned_estimated(
        &self,
        collection: &str,
        query: &DocumentQuery,
        limits: DocumentEstimateLimits,
    ) -> io::Result<(PlannedDocumentQueryResult, DocumentQueryEstimates)> {
        self.transaction(|tx| tx.query_planned_estimated(collection, query, limits))
    }

    /// Describes how [`Self::query_planned_estimated`] would execute.
    pub fn explain_query_estimated(
        &self,
        collection: &str,
        query: &DocumentQuery,
        limits: DocumentEstimateLimits,
    ) -> io::Result<(DocumentQueryExplanation, DocumentQueryEstimates)> {
        self.transaction(|tx| tx.explain_query_estimated(collection, query, limits))
    }

    /// Reads a bounded page using a named secondary index.
    pub fn query_index(
        &self,
        collection: &str,
        name: &str,
        query: &IndexQuery,
    ) -> io::Result<DocumentPage> {
        self.transaction(|tx| tx.query_index(collection, name, query))
    }

    /// Lists a collection's index definitions.
    pub fn indexes(&self, collection: &str) -> io::Result<Vec<IndexDefinition>> {
        self.transaction(|tx| tx.indexes(collection))
    }

    /// Deletes an existing document and returns whether one existed.
    pub fn delete(&self, collection: &str, id: &str) -> io::Result<bool> {
        self.transaction(|tx| tx.delete(collection, id))
    }
}
