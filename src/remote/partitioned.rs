//! Point routing and bounded read fan-out for independently hosted partitions.

use super::{Client, Error, Operation, SqlValue, Value, kv_shard_index};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::time::{Duration, Instant};

/// Cumulative limits for one multi-shard read.
pub struct PartitionReadLimits {
    pub timeout: Duration,
    pub max_response_bytes: usize,
}

/// Fixed partitions provisioned in index order. Each worker enforces the
/// caller's credentials and each transaction is local to its worker.
pub struct PartitionedProject {
    shards: Vec<Client>,
}

impl PartitionedProject {
    pub fn new(shards: Vec<Client>) -> Result<Self, Error> {
        let count = shards.len();
        if !(2..=256).contains(&count) {
            return Err(Error::InvalidInput("expected 2 to 256 project partitions"));
        }
        let mut identities = HashSet::with_capacity(count);
        if shards
            .iter()
            .any(|shard| !identities.insert((shard.options.address, &shard.options.project)))
        {
            return Err(Error::InvalidInput(
                "project partitions must have distinct worker projects",
            ));
        }
        Ok(Self { shards })
    }

    /// Routes one collection/id operation. Provision the collection on all
    /// partitions before issuing point operations.
    pub fn document(&self, operation: &Operation<'_>) -> Result<Value, Error> {
        let (collection, id) = match operation {
            Operation::DocumentGet { collection, id }
            | Operation::DocumentInsert { collection, id, .. }
            | Operation::DocumentReplace { collection, id, .. }
            | Operation::DocumentDelete { collection, id } => (*collection, *id),
            _ => return Err(Error::InvalidInput("expected a document point operation")),
        };
        self.document_shard(collection, id)?.request(operation)
    }

    /// Returns values in input order. The operation returns an error instead
    /// of a partial result if any read or total response admission fails.
    pub fn document_get_many(
        &self,
        collection: &str,
        ids: &[&str],
        limits: PartitionReadLimits,
    ) -> Result<Vec<Value>, Error> {
        if ids.len() > 128 {
            return Err(Error::Limit);
        }
        let shards = ids
            .iter()
            .map(|id| self.document_shard(collection, id))
            .collect::<Result<Vec<_>, _>>()?;
        let mut read = ReadBudget::new(limits)?;
        let mut values = Vec::with_capacity(ids.len());
        for (shard, id) in shards.into_iter().zip(ids) {
            values.push(read.request(shard, &Operation::DocumentGet { collection, id })?);
        }
        Ok(values)
    }

    /// Executes SQL on the partition chosen by the caller's application key.
    pub fn sql_on(
        &self,
        partition_key: &str,
        statement: &str,
        params: &[SqlValue],
    ) -> Result<Value, Error> {
        let index = kv_shard_index(partition_key, self.shards.len() as u16)
            .ok_or(Error::InvalidInput("invalid SQL partition key length"))?;
        self.shards[usize::from(index)].request(&Operation::sql(statement, params)?)
    }

    /// Runs the same server-enforced read-only statement on each partition.
    /// Results retain partition order and local SQL semantics. Reads can
    /// observe different committed points across partitions.
    pub fn sql_read_all(
        &self,
        statement: &str,
        params: &[SqlValue],
        limits: PartitionReadLimits,
    ) -> Result<Vec<Value>, Error> {
        let operation = Operation::sql_read(statement, params)?;
        let mut read = ReadBudget::new(limits)?;
        let mut results: Vec<Value> = Vec::with_capacity(self.shards.len());
        for shard in &self.shards {
            let result = read.request(shard, &operation)?;
            let columns = result
                .get("columns")
                .and_then(Value::as_array)
                .ok_or(Error::InvalidInput("invalid partition query result"))?;
            if results
                .first()
                .is_some_and(|first| first["columns"].as_array() != Some(columns))
            {
                return Err(Error::InvalidInput("partition query columns differ"));
            }
            results.push(result);
        }
        Ok(results)
    }

    fn document_shard(&self, collection: &str, id: &str) -> Result<&Client, Error> {
        let index = document_partition_index(collection, id, self.shards.len() as u16).ok_or(
            Error::InvalidInput("invalid collection name or document ID length"),
        )?;
        Ok(&self.shards[usize::from(index)])
    }
}

/// Computes the fixed shard owner of a document using a length-delimited
/// collection and ID, so moving between languages preserves placement.
pub fn document_partition_index(collection: &str, id: &str, count: u16) -> Option<u16> {
    if !(2..=256).contains(&count)
        || !(1..=128).contains(&collection.len())
        || !(1..=256).contains(&id.len())
    {
        return None;
    }
    let mut hash = Sha256::new();
    hash.update((collection.len() as u16).to_be_bytes());
    hash.update(collection.as_bytes());
    hash.update((id.len() as u16).to_be_bytes());
    hash.update(id.as_bytes());
    let bytes = hash.finalize();
    let prefix = u64::from_be_bytes(bytes[..8].try_into().expect("SHA-256 prefix"));
    Some((prefix % u64::from(count)) as u16)
}

struct ReadBudget {
    deadline: Instant,
    left: usize,
    first: bool,
}

impl ReadBudget {
    fn new(limits: PartitionReadLimits) -> Result<Self, Error> {
        if limits.timeout.is_zero()
            || limits.timeout > Duration::from_secs(60)
            || !(2..=8 * 1024 * 1024).contains(&limits.max_response_bytes)
        {
            return Err(Error::InvalidInput("invalid partition read limits"));
        }
        Ok(Self {
            deadline: Instant::now() + limits.timeout,
            left: limits.max_response_bytes - 2,
            first: true,
        })
    }

    fn request(&mut self, client: &Client, operation: &Operation<'_>) -> Result<Value, Error> {
        let deadline = self.deadline.min(Instant::now() + client.options.timeout);
        let result = client.request_until(operation, None, deadline)?;
        let size = serde_json::to_vec(&result).map_err(|_| Error::Limit)?.len();
        self.left = self
            .left
            .checked_sub(size + usize::from(!self.first))
            .ok_or(Error::Limit)?;
        self.first = false;
        Ok(result)
    }
}
