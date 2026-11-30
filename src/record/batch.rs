//! Versioned, checksummed atomic-batch payloads inside one DB02 record.
use super::{
    CHECKSUM_SIZE, HEADER_SIZE, Header, MAX_VALUE, Operation, append_record, encode_header,
    encoding_buffer, invalid_data, validate, verify,
};
use std::io;

pub(crate) mod stream;

/// Maximum number of ordered operations in one atomic batch.
pub const MAX_ATOMIC_BATCH_OPERATIONS: usize = 1024;
/// Maximum encoded payload bytes in one atomic batch, including nested records.
pub const MAX_ATOMIC_BATCH_BYTES: usize = MAX_VALUE;

/// One put or delete in an ordered atomic batch.
#[derive(Clone, Copy, Debug)]
pub enum BatchOperation<'a> {
    Put { key: &'a [u8], value: &'a [u8] },
    Delete { key: &'a [u8] },
}

impl<'a> BatchOperation<'a> {
    pub(crate) fn fields(self) -> (Operation, &'a [u8], &'a [u8]) {
        match self {
            Self::Put { key, value } => (Operation::Put, key, value),
            Self::Delete { key } => (Operation::Delete, key, &[]),
        }
    }
}

pub(crate) struct Decoded<'a> {
    pub(crate) operation: Operation,
    pub(crate) key: &'a [u8],
    // Relative to the beginning of the outer batch record's value.
    pub(crate) value_offset: usize,
    pub(crate) value_len: usize,
    #[cfg(test)]
    pub(crate) checksum: u32,
}

#[cfg(test)]
pub(crate) fn encode_payload(operations: &[BatchOperation<'_>]) -> io::Result<Vec<u8>> {
    let length = payload_length(operations)?;
    let mut payload = Vec::with_capacity(length);
    append_payload(&mut payload, operations, |_, _| {})?;
    Ok(payload)
}

pub(crate) fn encode_record_admitted(
    operations: &[BatchOperation<'_>],
    admit: impl FnOnce(usize) -> io::Result<()>,
) -> io::Result<Vec<u8>> {
    let batch = BatchLayout::new(operations)?;
    admit(batch.encoded_len())?;
    batch.encode()
}

/// A validated batch whose encoded size is known without copying values.
#[derive(Clone, Copy)]
pub(crate) struct BatchLayout<'a> {
    operations: &'a [BatchOperation<'a>],
    payload_len: usize,
}

impl<'a> BatchLayout<'a> {
    pub(crate) fn new(operations: &'a [BatchOperation<'a>]) -> io::Result<Self> {
        Ok(Self {
            operations,
            payload_len: payload_length(operations)?,
        })
    }

    pub(crate) fn operations(self) -> &'a [BatchOperation<'a>] {
        self.operations
    }

    pub(crate) fn payload_len(self) -> usize {
        self.payload_len
    }

    pub(crate) fn encoded_len(self) -> usize {
        HEADER_SIZE + 1 + self.payload_len + CHECKSUM_SIZE
    }

    pub(crate) fn encode(self) -> io::Result<Vec<u8>> {
        self.encode_with_children(|_, _| {})
    }

    /// Observe each child and its value offset from the start of the DB02 record.
    pub(crate) fn encode_with_children(
        self,
        visit: impl FnMut(BatchOperation<'a>, usize),
    ) -> io::Result<Vec<u8>> {
        let mut result = encoding_buffer(self.encoded_len())?;
        let header = encode_header(Operation::Batch, &[0], self.payload_len)?;
        result.extend_from_slice(&header);
        result.push(0);
        append_payload(&mut result, self.operations, visit)?;
        result.extend_from_slice(&super::crc32_ieee(&result).to_le_bytes());
        Ok(result)
    }
}

fn payload_length(operations: &[BatchOperation<'_>]) -> io::Result<usize> {
    if operations.is_empty() || operations.len() > MAX_ATOMIC_BATCH_OPERATIONS {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "atomic batch must contain 1 to 1024 operations",
        ));
    }
    let mut total = 4_usize;
    for &operation in operations {
        let (kind, key, value) = operation.fields();
        validate(kind, key, value)?;
        total = total
            .checked_add(HEADER_SIZE + key.len() + value.len() + CHECKSUM_SIZE)
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "batch length overflow"))?;
        if total > MAX_ATOMIC_BATCH_BYTES {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "atomic batch exceeds 16 MiB encoded payload",
            ));
        }
    }
    Ok(total)
}

fn append_payload<'a>(
    result: &mut Vec<u8>,
    operations: &[BatchOperation<'a>],
    mut visit: impl FnMut(BatchOperation<'a>, usize),
) -> io::Result<()> {
    result.extend_from_slice(&(operations.len() as u32).to_le_bytes());
    for &operation in operations {
        let (kind, key, value) = operation.fields();
        let header = encode_header(kind, key, value.len())?;
        let value_offset = result.len() + HEADER_SIZE + key.len();
        append_record(result, &header, key, value);
        visit(operation, value_offset);
    }
    Ok(())
}

pub(crate) fn payload_count(payload: &[u8]) -> io::Result<usize> {
    let bytes: [u8; 4] = payload
        .get(..4)
        .ok_or_else(|| invalid_data("incomplete batch count"))?
        .try_into()
        .expect("four bytes");
    let count = u32::from_le_bytes(bytes) as usize;
    if count == 0 || count > MAX_ATOMIC_BATCH_OPERATIONS {
        return Err(invalid_data("invalid batch operation count"));
    }
    Ok(count)
}

#[cfg(test)]
pub(crate) fn decode_payload(payload: &[u8]) -> io::Result<Vec<Decoded<'_>>> {
    let count = payload_count(payload)?;
    decode_payload_into(payload, Vec::with_capacity(count))
}

pub(crate) fn decode_payload_into<'a>(
    payload: &'a [u8],
    mut result: Vec<Decoded<'a>>,
) -> io::Result<Vec<Decoded<'a>>> {
    visit_payload(payload, |entry| {
        result.push(entry);
        Ok(())
    })?;
    Ok(result)
}

/// Check each child before visiting it. The caller must keep its output private
/// until the full payload has passed validation.
pub(crate) fn visit_payload<'a>(
    payload: &'a [u8],
    mut visit: impl FnMut(Decoded<'a>) -> io::Result<()>,
) -> io::Result<()> {
    let count = payload_count(payload)?;
    let mut cursor = 4_usize;
    for _ in 0..count {
        let header_end = cursor
            .checked_add(HEADER_SIZE)
            .ok_or_else(|| invalid_data("batch offset overflow"))?;
        let header: &[u8; HEADER_SIZE] = payload
            .get(cursor..header_end)
            .ok_or_else(|| invalid_data("incomplete nested header"))?
            .try_into()
            .expect("fixed header");
        let parsed = Header::parse(header)?;
        if parsed.operation == Operation::Batch {
            return Err(invalid_data("nested batches are not supported"));
        }
        let value_offset = header_end
            .checked_add(parsed.key_len)
            .ok_or_else(|| invalid_data("batch offset overflow"))?;
        let data_end = value_offset
            .checked_add(parsed.value_len)
            .ok_or_else(|| invalid_data("batch offset overflow"))?;
        let end = data_end
            .checked_add(CHECKSUM_SIZE)
            .ok_or_else(|| invalid_data("batch offset overflow"))?;
        let bytes = payload
            .get(header_end..data_end)
            .ok_or_else(|| invalid_data("incomplete nested payload"))?;
        let checksum: [u8; 4] = payload
            .get(data_end..end)
            .ok_or_else(|| invalid_data("incomplete nested checksum"))?
            .try_into()
            .expect("four bytes");
        verify(header, bytes, u32::from_le_bytes(checksum))?;
        visit(Decoded {
            operation: parsed.operation,
            key: &payload[header_end..value_offset],
            value_offset,
            value_len: parsed.value_len,
            #[cfg(test)]
            checksum: crc32fast::hash(&payload[value_offset..data_end]),
        })?;
        cursor = end;
    }
    if cursor != payload.len() {
        return Err(invalid_data("trailing bytes in atomic batch"));
    }
    Ok(())
}

#[cfg(test)]
#[test]
fn encoded_batch_child_locations_match_replay() {
    let operations = [
        BatchOperation::Put {
            key: b"repeat",
            value: b"first",
        },
        BatchOperation::Delete { key: b"repeat" },
        BatchOperation::Put {
            key: b"nul\0key",
            value: b"",
        },
        BatchOperation::Put {
            key: b"repeat",
            value: b"\0\xfflast",
        },
    ];
    let layout = BatchLayout::new(&operations).unwrap();
    let mut observed = Vec::new();
    let encoded = layout
        .encode_with_children(|operation, offset| {
            observed.push((operation.fields(), offset));
        })
        .unwrap();
    assert_eq!(encoded, layout.encode().unwrap());
    let payload_start = HEADER_SIZE + 1;
    let decoded = decode_payload(&encoded[payload_start..encoded.len() - CHECKSUM_SIZE]).unwrap();
    assert_eq!(decoded.len(), observed.len());
    for (decoded, ((operation, key, value), offset)) in decoded.iter().zip(observed) {
        assert!(decoded.operation == operation);
        assert_eq!(decoded.key, key);
        assert_eq!(offset, payload_start + decoded.value_offset);
        assert_eq!(decoded.value_len, value.len());
        assert_eq!(&encoded[offset..offset + decoded.value_len], value);
        assert_eq!(decoded.checksum, crc32fast::hash(value));
    }
}
