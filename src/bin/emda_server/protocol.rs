use database_engine::remote::KvPutEntry;
use database_engine::{CollectionSchema, SqlOutcome, SqlValue};
use serde::de::value::MapAccessDeserializer;
use serde::de::{IgnoredAny, MapAccess, SeqAccess, Visitor};
use serde::{Deserialize, Deserializer, Serialize};
use serde_json::{Value, json};
use std::collections::HashSet;
use std::io::{self, Read, Write};

#[path = "../../remote/wire_hex.rs"]
mod wire_hex;
pub(crate) use wire_hex::from_hex;

/// Keep the request allocation only for the duration of the point write.
/// The first chunk overlaps its source. After that the decoded prefix
/// leaves at least one chunk between the write and read positions.
pub(super) fn decode_put(input: String) -> Option<Vec<u8>> {
    use wire_hex::{CHUNK_BYTES, decode_chunk};
    let mut bytes = input.into_bytes();
    if bytes.len() % 2 != 0 {
        return None;
    }
    let len = bytes.len() / 2;
    let mut head = [0; CHUNK_BYTES];
    let first = len.min(CHUNK_BYTES);
    decode_chunk(&mut head[..first], &bytes[..2 * first])?;
    bytes[..first].copy_from_slice(&head[..first]);
    for start in (first..len).step_by(CHUNK_BYTES) {
        let count = CHUNK_BYTES.min(len - start);
        let (dst, src) = bytes.split_at_mut(2 * start);
        decode_chunk(&mut dst[start..start + count], &src[..2 * count])?;
    }
    bytes.truncate(len);
    Some(bytes)
}

pub use database_engine::remote::{MAX_FRAME_BYTES as MAX_FRAME, PROTOCOL_VERSION as VERSION};

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Request<O = Operation> {
    pub version: u16,
    pub project: String,
    pub credential: String,
    pub token: String,
    pub kv_layout: Option<String>,
    pub operation: O,
}

#[derive(Deserialize, Serialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum Operation {
    /// Validate this credential without requesting data or the admin status.
    ProjectPing,
    ProjectStatus,
    /// Acquire and release a store lease without reading or changing user data.
    ProjectWake,
    ProjectUsage,
    /// Experimental, admin only, approved economy projects only: reclaims
    /// economy data into a compacted generation. The server chooses every
    /// path; `grant_bytes` is temporary extra quota within the configured
    /// maximum.
    EconomyReclaim {
        grant_bytes: u64,
    },
    KvKeys {
        prefix: String,
        after: Option<String>,
        limit: usize,
    },
    KvGetMany {
        keys: Vec<String>,
    },
    KvGet {
        key: String,
    },
    KvPut {
        key: String,
        value_hex: String,
    },
    /// Write every entry atomically. Keys must be distinct.
    KvPutMany {
        entries: Vec<KvPutEntry>,
    },
    KvDelete {
        key: String,
    },
    /// Require the previous SHA-256 in hex, or "missing" for insert only.
    KvComparePut {
        key: String,
        expected_sha256: String,
        value_hex: String,
    },
    /// Require the SHA-256 of an existing value before deleting it.
    KvCompareDelete {
        key: String,
        expected_sha256: String,
    },
    DocumentCreate {
        collection: String,
        schema: CollectionSchema,
    },
    DocumentGet {
        collection: String,
        id: String,
    },
    DocumentInsert {
        collection: String,
        id: String,
        document: Value,
    },
    DocumentReplace {
        collection: String,
        id: String,
        document: Value,
    },
    DocumentDelete {
        collection: String,
        id: String,
    },
    Sql {
        statement: String,
        #[serde(default)]
        params: Vec<Value>,
    },
    SqlRead {
        statement: String,
        #[serde(default)]
        params: Vec<Value>,
    },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Failure {
    InvalidRequest,
    UnsupportedVersion,
    Unauthorized,
    Forbidden,
    Busy,
    RateLimited,
    Unavailable,
    Limit,
    Timeout,
    Conflict,
    OutcomeUnknown,
    NotFound,
    InvalidOperation,
    WrongShard,
    WriteFrozen,
    Internal,
}

impl Failure {
    fn code(self) -> &'static str {
        match self {
            Self::InvalidRequest => "invalid_request",
            Self::UnsupportedVersion => "unsupported_version",
            Self::Unauthorized => "unauthorized",
            Self::Forbidden => "forbidden",
            Self::Busy => "busy",
            Self::RateLimited => "rate_limited",
            Self::Unavailable => "unavailable",
            Self::Limit => "limit",
            Self::Timeout => "timeout",
            Self::Conflict => "conflict",
            Self::OutcomeUnknown => "outcome_unknown",
            Self::NotFound => "not_found",
            Self::InvalidOperation => "invalid_operation",
            Self::WrongShard => "wrong_shard",
            Self::WriteFrozen => "write_frozen",
            Self::Internal => "internal",
        }
    }
}

// Serde buffers internally tagged enums before decoding variant fields.
// Inspect parameter arrays directly on the JSON stream before Operation can
// materialize them. Other fields (including document arrays) are skipped.
#[derive(Deserialize)]
struct ParameterCheck {
    #[serde(default, rename = "params", deserialize_with = "check_params")]
    over_limit: bool,
    #[serde(default, rename = "keys", deserialize_with = "check_keys")]
    _keys: (),
    #[serde(default, rename = "entries", deserialize_with = "check_entries")]
    _entries: (),
}

// Bound the array before serde buffers the internally tagged operation.
// The second pass owns the keys only after this shape check succeeds.
fn check_keys<'de, D: Deserializer<'de>>(decoder: D) -> Result<(), D::Error> {
    struct Keys;
    impl<'de> Visitor<'de> for Keys {
        type Value = ();
        fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            f.write_str("one to 64 KV keys")
        }

        fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<(), A::Error> {
            let mut count = 0;
            while let Some(key) = seq.next_element::<String>()? {
                count += 1;
                if count > 64 || !(1..=1023).contains(&key.len()) {
                    return Err(serde::de::Error::custom("invalid KV key list"));
                }
            }
            if count == 0 {
                return Err(serde::de::Error::custom("empty KV key list"));
            }
            Ok(())
        }
    }
    decoder.deserialize_seq(Keys)
}

// Serde's derived structs also accept positional arrays. Require objects
// for both the batch operation and each entry.
struct Object<T>(T);

impl<'de, T: Deserialize<'de>> Deserialize<'de> for Object<T> {
    fn deserialize<D: Deserializer<'de>>(decoder: D) -> Result<Self, D::Error> {
        struct Map<T>(std::marker::PhantomData<T>);
        impl<'de, T: Deserialize<'de>> Visitor<'de> for Map<T> {
            type Value = Object<T>;
            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("a JSON object")
            }

            fn visit_map<A: MapAccess<'de>>(self, map: A) -> Result<Self::Value, A::Error> {
                T::deserialize(MapAccessDeserializer::new(map)).map(Object)
            }
        }
        decoder.deserialize_map(Map(std::marker::PhantomData))
    }
}

fn check_entries<'de, D: Deserializer<'de>>(decoder: D) -> Result<(), D::Error> {
    visit_entries(decoder, |_| {})
}

fn read_entries<'de, D: Deserializer<'de>>(decoder: D) -> Result<Vec<KvPutEntry>, D::Error> {
    let mut entries = Vec::new();
    visit_entries(decoder, |entry| entries.push(entry))?;
    Ok(entries)
}

fn visit_entries<'de, D: Deserializer<'de>>(
    decoder: D,
    accept: impl FnMut(KvPutEntry),
) -> Result<(), D::Error> {
    struct Entries<F>(F);
    impl<'de, F: FnMut(KvPutEntry)> Visitor<'de> for Entries<F> {
        type Value = ();
        fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            f.write_str("one to 64 KV entries")
        }

        fn visit_seq<A: SeqAccess<'de>>(mut self, mut seq: A) -> Result<(), A::Error> {
            let mut count = 0;
            while let Some(Object(entry)) = seq.next_element::<Object<KvPutEntry>>()? {
                count += 1;
                if count > 64 || !(1..=1023).contains(&entry.key.len()) {
                    return Err(serde::de::Error::custom("invalid KV entry list"));
                }
                (self.0)(entry);
            }
            if count == 0 {
                return Err(serde::de::Error::custom("empty KV entry list"));
            }
            Ok(())
        }
    }
    decoder.deserialize_seq(Entries(accept))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PutMany {
    op: String,
    #[serde(deserialize_with = "read_entries")]
    entries: Vec<KvPutEntry>,
}

// Decode the complete envelope, including the tag. Retain the bounded
// entries directly instead of buffering them again in the tagged enum.
fn parse_put_many(body: &[u8]) -> Option<Request> {
    let Request {
        version,
        project,
        credential,
        token,
        kv_layout,
        operation: Object(batch),
    } = serde_json::from_slice::<Request<Object<PutMany>>>(body).ok()?;
    (batch.op == "kv_put_many").then_some(Request {
        version,
        project,
        credential,
        token,
        kv_layout,
        operation: Operation::KvPutMany {
            entries: batch.entries,
        },
    })
}

/// Checks the entry count, key lengths and key uniqueness of a `kv_put_many`
/// request. Values are not decoded here.
pub(super) fn valid_put_many(entries: &[KvPutEntry]) -> bool {
    let mut seen = HashSet::new();
    (1..=64).contains(&entries.len())
        && entries
            .iter()
            .all(|entry| (1..=1023).contains(&entry.key.len()) && seen.insert(entry.key.as_str()))
}

struct Scalar;

impl<'de> Deserialize<'de> for Scalar {
    fn deserialize<D: Deserializer<'de>>(decoder: D) -> Result<Self, D::Error> {
        struct ScalarVisitor;

        impl Visitor<'_> for ScalarVisitor {
            type Value = Scalar;

            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("a scalar SQL parameter")
            }

            fn visit_unit<E>(self) -> Result<Scalar, E> {
                Ok(Scalar)
            }

            fn visit_bool<E>(self, _: bool) -> Result<Scalar, E> {
                Ok(Scalar)
            }

            fn visit_i64<E>(self, _: i64) -> Result<Scalar, E> {
                Ok(Scalar)
            }

            fn visit_u64<E>(self, _: u64) -> Result<Scalar, E> {
                Ok(Scalar)
            }

            fn visit_f64<E>(self, _: f64) -> Result<Scalar, E> {
                Ok(Scalar)
            }

            fn visit_str<E>(self, _: &str) -> Result<Scalar, E> {
                Ok(Scalar)
            }
        }

        decoder.deserialize_any(ScalarVisitor)
    }
}

fn check_params<'de, D: Deserializer<'de>>(decoder: D) -> Result<bool, D::Error> {
    struct Params;

    impl<'de> Visitor<'de> for Params {
        type Value = bool;

        fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            f.write_str("an array of scalar SQL parameters")
        }

        fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<bool, A::Error> {
            for _ in 0..256 {
                if seq.next_element::<Scalar>()?.is_none() {
                    return Ok(false);
                }
            }
            let mut excess = false;
            while seq.next_element::<IgnoredAny>()?.is_some() {
                excess = true;
            }
            Ok(excess)
        }
    }

    decoder.deserialize_seq(Params)
}

pub fn parse_request(body: &[u8]) -> Result<Request, Failure> {
    // JSON arrays always have a literal opening bracket, even with escaped
    // field names. Avoid a second parse for ordinary KV traffic.
    if !body.contains(&b'[') {
        return serde_json::from_slice(body).map_err(|_| Failure::InvalidRequest);
    }
    // The SDK spelling is only a hint. Bound the extra scan for unrelated
    // arrays and preserve the general parser's exact error classification.
    let prefix = &body[..body.len().min(1024)];
    if prefix
        .iter()
        .position(|&b| b == b'[')
        .is_some_and(|start| prefix[..start].ends_with(br#""op":"kv_put_many","entries":"#))
    {
        if let Some(request) = parse_put_many(body) {
            return Ok(request);
        }
    }
    parse_with_array_check(body)
}

fn parse_with_array_check(body: &[u8]) -> Result<Request, Failure> {
    let check: Request<ParameterCheck> =
        serde_json::from_slice(body).map_err(|_| Failure::InvalidRequest)?;
    if check.operation.over_limit {
        return Err(Failure::Limit);
    }
    serde_json::from_slice(body).map_err(|_| Failure::InvalidRequest)
}

pub fn read_frame(stream: &mut impl Read) -> io::Result<Result<Vec<u8>, Failure>> {
    let mut header = [0; 4];
    stream.read_exact(&mut header)?;
    let len = u32::from_be_bytes(header) as usize;
    if len == 0 || len > MAX_FRAME {
        return Ok(Err(Failure::Limit));
    }
    let mut body = vec![0; len];
    stream.read_exact(&mut body)?;
    Ok(Ok(body))
}

pub fn write_frame(stream: &mut impl Write, body: &[u8]) -> io::Result<()> {
    stream.write_all(&(body.len() as u32).to_be_bytes())?;
    stream.write_all(body)?;
    stream.flush()
}

const HEX_PREFIX: &[u8] = br#"{"ok":true,"result":""#;
const HEX_SUFFIX: &[u8] = br#""}"#;
pub(super) const MAX_KV_REPLY_BYTES: usize = (MAX_FRAME - HEX_PREFIX.len() - HEX_SUFFIX.len()) / 2;

pub(super) const MAX_BATCH_BYTES: usize = 127 * 1024;

pub(super) enum ProjectReply {
    Json(Value),
    Framed(Vec<u8>),
}

#[cfg(test)]
impl ProjectReply {
    pub(super) fn into_value(self) -> Value {
        match self {
            Self::Json(value) => value,
            Self::Framed(frame) => {
                let mut body: Value = serde_json::from_slice(&frame[4..]).unwrap();
                body["result"].take()
            }
        }
    }
}

// Encode the bytes directly into the wire buffer. Only the hex encoder
// writes between the static quotes, so no escaping or second pass is needed.
pub(super) fn kv_reply(value: Option<&[u8]>) -> Result<ProjectReply, Failure> {
    let Some(bytes) = value else {
        return Ok(ProjectReply::Json(Value::Null));
    };
    if bytes.len() > MAX_KV_REPLY_BYTES {
        return Err(Failure::Limit);
    }
    let len = HEX_PREFIX.len() + 2 * bytes.len() + HEX_SUFFIX.len();
    let mut frame = Vec::with_capacity(len + 4);
    frame.extend_from_slice(&(len as u32).to_be_bytes());
    frame.extend_from_slice(HEX_PREFIX);
    let start = frame.len();
    frame.resize(start + 2 * bytes.len(), 0);
    encode_hex(bytes, &mut frame[start..]);
    frame.extend_from_slice(HEX_SUFFIX);
    Ok(ProjectReply::Framed(frame))
}

pub(super) fn project_frame(reply: Result<ProjectReply, Failure>) -> io::Result<Vec<u8>> {
    match reply {
        Ok(ProjectReply::Framed(frame)) => Ok(frame),
        Ok(ProjectReply::Json(value)) => response_frame(Ok(value)),
        Err(error) => response_frame(Err(error)),
    }
}

// Only static JSON syntax and lowercase hex enter this frame. Compute its
// complete size before allocation, including each occurrence of a duplicate.
pub(super) fn batch_reply(values: &[Option<Vec<u8>>]) -> Result<ProjectReply, Failure> {
    const PREFIX: &[u8] = br#"{"ok":true,"result":["#;
    const SUFFIX: &[u8] = b"]}";
    if !(1..=64).contains(&values.len()) {
        return Err(Failure::InvalidRequest);
    }
    let mut remaining = MAX_BATCH_BYTES;
    let mut len = PREFIX.len() + SUFFIX.len() + values.len() - 1;
    for value in values {
        len += if let Some(bytes) = value {
            remaining = remaining.checked_sub(bytes.len()).ok_or(Failure::Limit)?;
            2 + bytes.len() * 2
        } else {
            4
        };
    }
    if len > MAX_FRAME {
        return Err(Failure::Limit);
    }
    let mut frame = Vec::with_capacity(len + 4);
    frame.extend_from_slice(&(len as u32).to_be_bytes());
    frame.extend_from_slice(PREFIX);
    for (i, value) in values.iter().enumerate() {
        if i != 0 {
            frame.push(b',');
        }
        if let Some(bytes) = value {
            frame.push(b'"');
            let start = frame.len();
            frame.resize(start + bytes.len() * 2, 0);
            encode_hex(bytes, &mut frame[start..]);
            frame.push(b'"');
        } else {
            frame.extend_from_slice(b"null");
        }
    }
    frame.extend_from_slice(SUFFIX);
    debug_assert_eq!(frame.len(), len + 4);
    Ok(ProjectReply::Framed(frame))
}

pub fn response_frame(result: Result<Value, Failure>) -> io::Result<Vec<u8>> {
    let response = match result {
        Ok(result) => Response::Success { ok: true, result },
        Err(failure) => error_body(failure),
    };
    let mut body = Frame(Vec::with_capacity(64));
    body.0.extend_from_slice(&[0; 4]);
    if serde_json::to_writer(&mut body, &response).is_err() {
        body.0.truncate(4);
        serde_json::to_writer(&mut body, &error_body(Failure::Limit))?;
    }
    let len = (body.0.len() - 4) as u32;
    body.0[..4].copy_from_slice(&len.to_be_bytes());
    Ok(body.0)
}

#[derive(Serialize)]
#[serde(untagged)]
enum Response {
    Success { ok: bool, result: Value },
    Rejected { error: &'static str, ok: bool },
}

fn error_body(failure: Failure) -> Response {
    Response::Rejected {
        error: failure.code(),
        ok: false,
    }
}

struct Frame(Vec<u8>);

impl Write for Frame {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        if data.len() > (MAX_FRAME + 4).saturating_sub(self.0.len()) {
            return Err(io::Error::other("response exceeds frame limit"));
        }
        self.0.extend_from_slice(data);
        Ok(data.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

pub fn from_hex_array<const N: usize>(input: &str) -> Option<[u8; N]> {
    if input.len() != N.checked_mul(2)? {
        return None;
    }
    let mut bytes = [0; N];
    for (byte, pair) in bytes.iter_mut().zip(input.as_bytes().chunks_exact(2)) {
        *byte = wire_hex::decode_pair(pair)?;
    }
    Some(bytes)
}

pub fn hex(input: &[u8]) -> String {
    let mut out = vec![0; input.len() * 2];
    encode_hex(input, &mut out);
    String::from_utf8(out).expect("ASCII hex digits")
}

fn encode_hex(input: &[u8], out: &mut [u8]) {
    fn digit(nibble: u8) -> u8 {
        if nibble < 10 {
            b'0' + nibble
        } else {
            b'a' + (nibble - 10)
        }
    }

    // Independent two-byte destinations let the compiler vectorize long values.
    debug_assert_eq!(out.len(), input.len() * 2);
    for (pair, &byte) in out.chunks_exact_mut(2).zip(input) {
        pair[0] = digit(byte >> 4);
        pair[1] = digit(byte & 15);
    }
}

pub fn sql_value(value: Value) -> Result<SqlValue, Failure> {
    Ok(match value {
        Value::Null => SqlValue::Null,
        Value::Bool(value) => SqlValue::Boolean(value),
        Value::String(value) => SqlValue::Text(value),
        Value::Number(value) if value.is_i64() => SqlValue::Integer(value.as_i64().unwrap()),
        Value::Number(value) if value.is_f64() => SqlValue::Real(value.as_f64().unwrap()),
        _ => return Err(Failure::InvalidRequest),
    })
}

fn sql_cell(value: SqlValue) -> Value {
    match value {
        SqlValue::Null => Value::Null,
        SqlValue::Boolean(value) => value.into(),
        SqlValue::Integer(value) => value.into(),
        SqlValue::Real(value) => value.into(),
        SqlValue::Text(value) => value.into(),
    }
}

pub fn sql_result(outcome: SqlOutcome) -> Result<Value, Failure> {
    Ok(match outcome {
        SqlOutcome::Rows { columns, rows } => {
            // Move names and cells into the final response. Passing the nested
            // values back through json! would serialize and copy them again.
            let columns = columns.into_iter().map(Value::String).collect();
            let rows = rows
                .into_iter()
                .map(|row| Value::Array(row.into_iter().map(sql_cell).collect()))
                .collect();
            let mut result = serde_json::Map::new();
            result.insert("columns".into(), Value::Array(columns));
            result.insert("rows".into(), Value::Array(rows));
            Value::Object(result)
        }
        SqlOutcome::Inserted { rows } => json!({"status": "inserted", "rows": rows}),
        SqlOutcome::Updated { rows } => json!({"status": "updated", "rows": rows}),
        SqlOutcome::Deleted { rows } => json!({"status": "deleted", "rows": rows}),
        SqlOutcome::TableCreated => json!({"status": "table_created"}),
        SqlOutcome::IndexCreated => json!({"status": "index_created"}),
        SqlOutcome::IndexDropped => json!({"status": "index_dropped"}),
        SqlOutcome::TableDropped => json!({"status": "table_dropped"}),
        SqlOutcome::TableAltered => json!({"status": "table_altered"}),
        _ => return Err(Failure::Internal),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    pub(super) fn request(operation: &str) -> Result<Request, Failure> {
        let body = format!(
            r#"{{"version":1,"project":"p","credential":"c","token":"t","operation":{operation}}}"#
        );
        assert!(body.len() <= MAX_FRAME);
        parse_request(body.as_bytes())
    }

    #[test]
    fn sql_parameter_check_preserves_scalars_and_statement_limits() {
        let mut params = vec![Value::Null; 256];
        params[..6].clone_from_slice(&[
            json!(true),
            json!(i64::MIN),
            json!(i64::MAX),
            json!(-1.25),
            json!("é".repeat(2048)),
            json!("\\[quoted]"),
        ]);
        for op in ["sql", "sql_read"] {
            let wire = format!(
                r#"{{"params":{},"statement":"SELECT ?","op":"{op}"}}"#,
                json!(params)
            );
            let parsed = request(&wire).unwrap();
            assert_eq!(
                serde_json::to_value(parsed.operation).unwrap()["params"],
                json!(params)
            );
            let omitted = format!(r#"{{"op":"{op}","statement":"SELECT 1"}}"#);
            let parsed = request(&omitted).unwrap();
            assert_eq!(
                serde_json::to_value(parsed.operation).unwrap()["params"],
                json!([])
            );
        }
    }

    #[test]
    fn sql_parameter_check_rejects_excess_or_nested_values_without_truncating() {
        for op in ["sql", "sql_read"] {
            for count in [257, 120_000] {
                let wire = format!(
                    r#"{{"p\u0061rams":[{}0],"statement":"DELETE FROM t","op":"{op}"}}"#,
                    "0,".repeat(count - 1)
                );
                assert_eq!(request(&wire).err(), Some(Failure::Limit));
            }
            for nested in ["[0]", "{}", r#"{"value":1}"#] {
                let wire = format!(r#"{{"op":"{op}","statement":"SELECT ?","params":[{nested}]}}"#);
                assert_eq!(request(&wire).err(), Some(Failure::InvalidRequest));
            }
        }
        let doc =
            r#"{"op":"document_insert","collection":"c","id":"1","document":{"params":[[1],{}]}}"#;
        assert!(request(doc).is_ok());
    }

    #[test]
    fn point_frames_match_json_including_absence_empty_and_overflow() {
        assert_eq!(
            project_frame(kv_reply(None)).unwrap(),
            response_frame(Ok(Value::Null)).unwrap()
        );
        let data: Vec<u8> = (0..=255).cycle().take(MAX_KV_REPLY_BYTES + 1).collect();
        for n in [
            0,
            1,
            63,
            64,
            65,
            511,
            512,
            513,
            4096,
            65536,
            MAX_KV_REPLY_BYTES,
            MAX_KV_REPLY_BYTES + 1,
        ] {
            let bytes = &data[..n];
            let actual = project_frame(kv_reply(Some(bytes))).unwrap();
            let expected = response_frame(Ok(Value::String(hex(bytes)))).unwrap();
            assert_eq!(actual, expected, "length {n}");
        }
    }

    #[test]
    fn batch_frames_match_json_at_all_counts_and_byte_limits() {
        fn check(values: &[Option<Vec<u8>>]) {
            let expected = Value::Array(
                values
                    .iter()
                    .map(|v| {
                        v.as_deref()
                            .map_or(Value::Null, |bytes| Value::String(hex(bytes)))
                    })
                    .collect(),
            );
            let frame = project_frame(batch_reply(values)).unwrap();
            assert_eq!(frame, response_frame(Ok(expected)).unwrap());
            assert_eq!(
                frame.len() - 4,
                u32::from_be_bytes(frame[..4].try_into().unwrap()) as usize
            );
        }
        let mut mixed = Vec::new();
        for i in 0..64 {
            mixed.push(match i % 4 {
                0 => None,
                1 => Some(Vec::new()),
                2 => Some((0..=255).collect()),
                _ => Some(vec![0xfe; i]),
            });
            check(&mixed);
        }
        let mut full = vec![Some(vec![0xab; MAX_BATCH_BYTES / 4]); 4];
        full.resize(64, None);
        check(&full);
        full[63] = Some(vec![0]);
        assert_eq!(
            project_frame(batch_reply(&full)).unwrap(),
            response_frame(Err(Failure::Limit)).unwrap()
        );
        for count in [0, 65] {
            assert!(matches!(
                batch_reply(&vec![None; count]),
                Err(Failure::InvalidRequest)
            ));
        }
    }

    #[test]
    fn hex_encoder_is_canonical_across_vector_and_frame_boundaries() {
        use std::fmt::Write as _;
        let mut expected = String::new();
        let bytes: Vec<_> = (0..=255u8).cycle().take(MAX_FRAME / 2).collect();
        for byte in &bytes {
            write!(expected, "{byte:02x}").unwrap();
        }
        for n in [
            0,
            1,
            7,
            8,
            15,
            16,
            17,
            31,
            32,
            33,
            63,
            64,
            65,
            256,
            bytes.len(),
        ] {
            assert_eq!(hex(&bytes[..n]), expected[..2 * n]);
        }
    }

    #[test]
    fn hex_decoder_accepts_only_complete_lowercase_pairs() {
        for first in 0..=127u8 {
            for second in 0..=127u8 {
                let pair = [first, second];
                let text = std::str::from_utf8(&pair).unwrap();
                let expected = (0..=255u8).find(|&n| {
                    const D: &[u8] = b"0123456789abcdef";
                    pair == [D[usize::from(n >> 4)], D[usize::from(n & 15)]]
                });
                assert_eq!(from_hex_array::<1>(text), expected.map(|b| [b]));
                assert_eq!(from_hex(text), expected.map(|b| vec![b]));
                assert_eq!(decode_put(text.to_owned()), expected.map(|b| vec![b]));
                // Exercise the same pair in the bulk decoder as well.
                assert_eq!(from_hex(&text.repeat(16)), expected.map(|b| vec![b; 16]));
            }
        }
        for text in ["å", "0", "0f1", "００", "😺"] {
            assert_eq!(from_hex(text), None);
        }
        assert_eq!(from_hex(""), Some(vec![]));
        assert_eq!(from_hex_array::<32>(&"00".repeat(31)), None);
        assert_eq!(from_hex_array::<32>(&"00".repeat(33)), None);
        let bytes: Vec<u8> = (0..=255).cycle().take(MAX_FRAME / 2).collect();
        assert_eq!(from_hex(&hex(&bytes)), Some(bytes));
    }

    #[test]
    fn put_reuses_input_and_rejects_invalid_digits_before_returning_bytes() {
        let bytes: Vec<_> = (0..=255u8).cycle().take(MAX_FRAME / 2).collect();
        for n in [
            0,
            1,
            15,
            16,
            17,
            511,
            512,
            513,
            1023,
            1024,
            1025,
            bytes.len(),
        ] {
            let text = hex(&bytes[..n]);
            let ptr = text.as_ptr();
            let decoded = decode_put(text).unwrap();
            assert_eq!(decoded, bytes[..n]);
            if n != 0 {
                assert_eq!(decoded.as_ptr(), ptr);
            }
        }

        let text = hex(&bytes[..1025]);
        for i in 0..text.len() {
            let mut bad = text.clone();
            bad.replace_range(i..=i, "A");
            assert!(decode_put(bad).is_none(), "accepted uppercase at {i}");
        }
        let mut bad = text.clone();
        bad.replace_range(1023..1025, "å");
        assert!(decode_put(bad).is_none());
        assert!(decode_put(text[..2049].to_owned()).is_none());
    }

    #[test]
    fn hex_decoder_rejects_bad_digits_across_chunk_boundaries() {
        let bytes: Vec<_> = (0..=255u8).cycle().take(1025).collect();
        let text = hex(&bytes);
        for n in [15, 16, 17, 511, 512, 513, 1023, 1024, 1025] {
            assert_eq!(from_hex(&text[..2 * n]).as_deref(), Some(&bytes[..n]));
            assert!(from_hex(&text[..2 * n - 1]).is_none());
        }
        for index in [0, 1, 1022, 1023, 1024, 1025, 2047, 2048, 2049] {
            for invalid in ["A", "g", ":", "/", " ", "\0"] {
                let mut bad = text.clone();
                bad.replace_range(index..=index, invalid);
                assert!(from_hex(&bad).is_none(), "index {index}, {invalid:?}");
            }
        }
        let mut bad = text;
        bad.replace_range(1023..1025, "å");
        assert!(from_hex(&bad).is_none());
    }

    #[test]
    fn string_frames_match_serde_including_escapes_and_overflow() {
        fn check(text: String) {
            let value = Value::String(text);
            let expected = serde_json::to_vec(&Response::Success {
                ok: true,
                result: value.clone(),
            })
            .unwrap();
            let frame = response_frame(Ok(value)).unwrap();
            let len = u32::from_be_bytes(frame[..4].try_into().unwrap()) as usize;
            assert_eq!(len, frame.len() - 4);
            if expected.len() <= MAX_FRAME {
                assert_eq!(&frame[4..], expected);
            } else {
                assert_eq!(&frame[4..], br#"{"error":"limit","ok":false}"#);
            }
        }

        let overhead = br#"{"ok":true,"result":""}"#.len();
        for n in [
            0,
            126,
            127,
            128,
            129,
            130,
            MAX_FRAME - overhead - 1,
            MAX_FRAME - overhead,
            MAX_FRAME - overhead + 1,
        ] {
            check("0123456789abcdef".repeat(n.div_ceil(16))[..n].to_owned());
        }
        for replacement in ["\"", "\\", "\n", "\0", "A", "é", "😺"] {
            for offset in [0, 31, 127, 254 - replacement.len()] {
                let mut text = "af".repeat(127);
                text.replace_range(offset..offset + replacement.len(), replacement);
                check(text);
            }
        }
        // Raw bytes fit, but escaping the last control byte exceeds the limit.
        let mut text = "a".repeat(MAX_FRAME - overhead - 1);
        text.pop();
        text.push('\0');
        check(text);
    }

    #[test]
    fn response_buffer_excludes_the_header_from_its_limit() {
        let overhead = br#"{"ok":true,"result":""}"#.len();
        for extra in [0, 1] {
            let value = Value::String("x".repeat(MAX_FRAME - overhead + extra));
            let frame = response_frame(Ok(value)).unwrap();
            let size = u32::from_be_bytes(frame[..4].try_into().unwrap()) as usize;
            assert_eq!(size, frame.len() - 4);
            if extra == 0 {
                assert_eq!(size, MAX_FRAME);
            } else {
                assert_eq!(&frame[4..], br#"{"error":"limit","ok":false}"#);
            }
        }
    }
}

#[cfg(test)]
mod wire_tests;
