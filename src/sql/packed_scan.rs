//! Experimental transaction-local projection for numeric SQL scans.

use super::catalog::TableDef;
use super::value::{MAX_SQL_COLUMNS, SqlError, SqlType};
use crate::document::flat::FlatScalar;
use crate::log_io::LogIo;
use std::fs::File;
use std::io::{self, BufReader, Read, Write};
use std::ops::ControlFlow;
use std::sync::Arc;
use std::time::Instant;

const ROWS_PER_BLOCK: usize = 1024;
pub(super) const MAX_BYTES: usize = 16 << 20;
const BOOL: u8 = 0;
const RUN: u8 = 128;

pub(super) struct Block {
    pub(super) rows: usize,
    pub(super) len: usize,
    pub(super) checksum: u32,
}

pub(crate) struct PackedScan {
    pub(super) table: String,
    pub(super) file: File,
    pub(super) blocks: Vec<Block>,
    pub(super) bytes: usize,
    pub(super) data_start: u64,
}

impl PackedScan {
    pub(crate) fn applies_to(&self, table: &str) -> bool {
        self.table == table
    }

    fn visit_blocks<const PROJECTED: bool>(
        &self,
        table: &TableDef,
        indices: &[usize],
        deadline: Option<Instant>,
        mut visit: impl FnMut(&[FlatScalar<'_>]) -> Result<ControlFlow<()>, SqlError>,
    ) -> Result<(), SqlError> {
        let mut reader = BufReader::with_capacity(
            64 << 10,
            ProjectionReader {
                scan: self,
                offset: 0,
            },
        );
        let mut payload = Vec::new();
        let mut slots = [FlatScalar::Null; MAX_SQL_COLUMNS];
        for block in &self.blocks {
            super::packed_file::check_deadline(deadline).map_err(SqlError::Io)?;
            payload.resize(block.len, 0);
            reader.read_exact(&mut payload).map_err(SqlError::Io)?;
            if crate::record::crc32_ieee(&payload) != block.checksum {
                return Err(SqlError::Io(invalid()));
            }
            let mut bytes = payload.as_slice();
            let mut columns = [Column::Integer(&[], 0); MAX_SQL_COLUMNS];
            let columns = &mut columns[..table.columns.len()];
            for (index, (column, spec)) in columns.iter_mut().zip(&table.columns).enumerate() {
                let (&format, rest) = bytes.split_first().ok_or_else(|| SqlError::Io(invalid()))?;
                bytes = rest;
                *column = match (spec.col_type, format) {
                    (SqlType::Boolean, BOOL) => {
                        Column::Boolean(take(&mut bytes, block.rows.div_ceil(8))?)
                    }
                    (SqlType::Integer, RUN) if index == table.primary_key_index => {
                        let first = i64::from_le_bytes(take(&mut bytes, 8)?.try_into().unwrap());
                        first
                            .checked_add(block.rows as i64 - 1)
                            .ok_or_else(|| SqlError::Io(invalid()))?;
                        Column::Run(first)
                    }
                    (SqlType::Integer, 1 | 2 | 4 | 8) => {
                        let width = usize::from(format);
                        Column::Integer(take(&mut bytes, width * block.rows)?, width)
                    }
                    _ => return Err(SqlError::Io(invalid())),
                };
            }
            if !bytes.is_empty() {
                return Err(SqlError::Io(invalid()));
            }
            for row in 0..block.rows {
                // Block validation covers all columns, including unprojected values.
                if PROJECTED {
                    for &index in indices {
                        slots[index] = columns[index].at(row);
                    }
                } else {
                    for (column, slot) in columns.iter().zip(&mut slots) {
                        *slot = column.at(row);
                    }
                }
                if visit(&slots[..columns.len()])?.is_break() {
                    return Ok(());
                }
            }
        }
        Ok(())
    }
}

#[derive(Clone)]
pub(crate) struct ReusableScan {
    pub(crate) token: (u64, Option<crate::log::GenerationId>),
    pub(crate) scan: Arc<PackedScan>,
    pub(super) updates: Arc<Vec<PackedUpdate>>,
    pub(super) tail: super::packed_file::VerifiedTail,
    pub(super) managed: Arc<super::packed_file::Managed>,
}

pub(super) type PackedUpdate = (i64, Option<Arc<[FlatScalar<'static>]>>);

pub(super) fn merge_updates(prior: &[PackedUpdate], next: Vec<PackedUpdate>) -> Vec<PackedUpdate> {
    let mut merged = Vec::with_capacity(prior.len() + next.len());
    let mut prior = prior.iter().peekable();
    for update in next {
        while let Some(previous) = prior.next_if(|previous| previous.0 < update.0) {
            merged.push(previous.clone());
        }
        // A replacement or tombstone for the same key supersedes the old row.
        prior.next_if(|previous| previous.0 == update.0);
        merged.push(update);
    }
    merged.extend(prior.cloned());
    merged
}

impl ReusableScan {
    pub(super) fn visit(
        &self,
        table: &TableDef,
        needed: Option<&[bool]>,
        deadline: Option<Instant>,
        visit: impl FnMut(&[FlatScalar<'_>]) -> Result<ControlFlow<()>, SqlError>,
    ) -> Result<(), SqlError> {
        if let Some(mask) = needed {
            let mut selected = [0; MAX_SQL_COLUMNS];
            let mut count = 0;
            for (index, &wanted) in mask.iter().enumerate() {
                // The update overlay needs the primary key for its ordered merge.
                if wanted || index == table.primary_key_index {
                    selected[count] = index;
                    count += 1;
                }
            }
            if count < table.columns.len() {
                return self.scan.visit_with_updates::<true>(
                    table,
                    &self.updates,
                    &selected[..count],
                    deadline,
                    visit,
                );
            }
        }
        self.scan
            .visit_with_updates::<false>(table, &self.updates, &[], deadline, visit)
    }
}

impl PackedScan {
    pub(super) fn visit_with_updates<const PROJECTED: bool>(
        &self,
        table: &TableDef,
        updates: &[PackedUpdate],
        indices: &[usize],
        deadline: Option<Instant>,
        mut visit: impl FnMut(&[FlatScalar<'_>]) -> Result<ControlFlow<()>, SqlError>,
    ) -> Result<(), SqlError> {
        if updates.is_empty() {
            return self.visit_blocks::<PROJECTED>(table, indices, deadline, visit);
        }
        let mut updates = updates.iter().peekable();
        let mut stopped = false;
        self.visit_blocks::<PROJECTED>(table, indices, deadline, |slots| {
            let FlatScalar::Int(id) = slots[table.primary_key_index] else {
                unreachable!("integer primary key")
            };
            while let Some((key, row)) = updates.peek() {
                if *key > id {
                    break;
                }
                let same = *key == id;
                let row = row.as_deref();
                updates.next();
                if let Some(row) = row {
                    if visit(row)?.is_break() {
                        stopped = true;
                        return Ok(ControlFlow::Break(()));
                    }
                }
                if same {
                    return Ok(ControlFlow::Continue(()));
                }
            }
            let result = visit(slots)?;
            stopped = result.is_break();
            Ok(result)
        })?;
        if !stopped {
            for (_, row) in updates {
                if let Some(row) = row {
                    if visit(row)?.is_break() {
                        break;
                    }
                }
            }
        }
        Ok(())
    }
}

struct ProjectionReader<'a> {
    scan: &'a PackedScan,
    offset: usize,
}

impl Read for ProjectionReader<'_> {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        let len = buffer.len().min(self.scan.bytes - self.offset);
        if len != 0 {
            LogIo::read_exact_at(
                &self.scan.file,
                &mut buffer[..len],
                self.scan.data_start + self.offset as u64,
            )?;
            self.offset += len;
        }
        Ok(len)
    }
}

#[derive(Clone, Copy)]
enum Column<'a> {
    Boolean(&'a [u8]),
    Integer(&'a [u8], usize),
    Run(i64),
}

impl Column<'_> {
    #[inline]
    fn at(self, row: usize) -> FlatScalar<'static> {
        match self {
            Self::Boolean(bits) => FlatScalar::Bool(bits[row / 8] & (1 << (row % 8)) != 0),
            Self::Run(first) => FlatScalar::Int(first + row as i64),
            Self::Integer(bytes, width) => {
                let value = &bytes[row * width..];
                FlatScalar::Int(match width {
                    1 => value[0] as i8 as i64,
                    2 => i16::from_le_bytes(value[..2].try_into().unwrap()) as i64,
                    4 => i32::from_le_bytes(value[..4].try_into().unwrap()) as i64,
                    8 => i64::from_le_bytes(value[..8].try_into().unwrap()),
                    _ => unreachable!("validated integer width"),
                })
            }
        }
    }
}

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid transaction scan block")
}

fn take<'a>(bytes: &mut &'a [u8], len: usize) -> Result<&'a [u8], SqlError> {
    let (value, rest) = bytes
        .split_at_checked(len)
        .ok_or_else(|| SqlError::Io(invalid()))?;
    *bytes = rest;
    Ok(value)
}

pub(super) struct Builder<'a> {
    table: &'a TableDef,
    projection: PackedScan,
    columns: Vec<Vec<i64>>,
    payload: Vec<u8>,
}

impl<'a> Builder<'a> {
    pub(super) fn new(table: &'a TableDef) -> Result<Self, SqlError> {
        if !table.has_scalar_pk()
            || table.columns[table.primary_key_index].col_type != SqlType::Integer
            || table.columns.iter().any(|col| {
                !col.not_null || !matches!(col.col_type, SqlType::Boolean | SqlType::Integer)
            })
        {
            return Err(SqlError::Unsupported {
                feature: "packed scans require non-null numeric columns and an integer primary key"
                    .into(),
                offset: None,
            });
        }
        Ok(Self {
            table,
            projection: PackedScan {
                table: table.name.clone(),
                file: tempfile::tempfile().map_err(SqlError::Io)?,
                blocks: Vec::new(),
                bytes: 0,
                data_start: 0,
            },
            columns: (0..table.columns.len())
                .map(|_| Vec::with_capacity(ROWS_PER_BLOCK))
                .collect(),
            payload: Vec::new(),
        })
    }

    pub(super) fn push(
        &mut self,
        mut value_at: impl FnMut(usize) -> Result<i64, SqlError>,
    ) -> Result<(), SqlError> {
        for (index, column) in self.columns.iter_mut().enumerate() {
            column.push(value_at(index)?);
        }
        if self.columns[0].len() == ROWS_PER_BLOCK {
            self.flush()?;
        }
        Ok(())
    }

    fn flush(&mut self) -> Result<(), SqlError> {
        let rows = self.columns[0].len();
        if rows == 0 {
            return Ok(());
        }
        self.payload.clear();
        for (index, (spec, values)) in self.table.columns.iter().zip(&mut self.columns).enumerate()
        {
            if spec.col_type == SqlType::Boolean {
                self.payload.push(BOOL);
                for chunk in values.chunks(8) {
                    let bits = chunk
                        .iter()
                        .enumerate()
                        .fold(0, |bits, (at, value)| bits | (u8::from(*value != 0) << at));
                    self.payload.push(bits);
                }
            } else if index == self.table.primary_key_index
                && values
                    .iter()
                    .enumerate()
                    .all(|(at, &value)| values[0].checked_add(at as i64) == Some(value))
            {
                self.payload.push(RUN);
                self.payload.extend_from_slice(&values[0].to_le_bytes());
            } else {
                let width = values.iter().copied().map(integer_width).max().unwrap();
                self.payload.push(width as u8);
                for &value in values.iter() {
                    self.payload
                        .extend_from_slice(&value.to_le_bytes()[..width]);
                }
            }
            values.clear();
        }
        let len = self.payload.len();
        if self.projection.bytes + len > MAX_BYTES {
            return Err(SqlError::Bounds("packed scan exceeds 16 MiB".into()));
        }
        self.projection
            .file
            .write_all(&self.payload)
            .map_err(SqlError::Io)?;
        self.projection.bytes += len;
        self.projection.blocks.push(Block {
            rows,
            len,
            checksum: crate::record::crc32_ieee(&self.payload),
        });
        Ok(())
    }

    pub(super) fn finish(mut self) -> Result<PackedScan, SqlError> {
        self.flush()?;
        Ok(self.projection)
    }
}

fn integer_width(value: i64) -> usize {
    if i8::try_from(value).is_ok() {
        1
    } else if i16::try_from(value).is_ok() {
        2
    } else if i32::try_from(value).is_ok() {
        4
    } else {
        8
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::sql::catalog;
    use crate::{DocumentDatabase, SqlDatabase, Store};
    use std::io::{Seek, SeekFrom};

    #[test]
    fn packed_merge_preserves_order_shares_rows_and_applies_tombstones() {
        let row = |value| Some(Arc::from([FlatScalar::Int(value)]));
        let prior: Vec<PackedUpdate> = vec![
            (i64::MIN, row(1)),
            (-2, row(2)),
            (0, row(3)),
            (i64::MAX, None),
        ];
        let next = vec![(-3, row(4)), (-2, None), (0, row(5)), (i64::MAX, row(6))];
        let merged = merge_updates(&prior, next);
        assert_eq!(
            merged,
            vec![
                (i64::MIN, row(1)),
                (-3, row(4)),
                (-2, None),
                (0, row(5)),
                (i64::MAX, row(6)),
            ]
        );
        assert!(Arc::ptr_eq(
            merged[0].1.as_ref().unwrap(),
            prior[0].1.as_ref().unwrap(),
        ));
        assert!(prior[1].1.is_some());
    }

    #[test]
    fn rejects_corrupted_block_before_visiting() {
        let root = tempfile::tempdir().unwrap();
        let store = Store::open(root.path()).unwrap();
        let db = SqlDatabase::new(DocumentDatabase::new(&store));
        db.execute(
            "CREATE TABLE numbers (id INTEGER PRIMARY KEY, unused INTEGER NOT NULL)",
            &[],
        )
        .unwrap();
        db.document_database()
            .transaction(|tx| {
                let cache = catalog::TableCache::new();
                let table = catalog::load_table_cached(tx, "numbers", &cache).unwrap();
                let mut builder = Builder::new(&table.def).unwrap();
                builder.push(|index| Ok(index as i64)).unwrap();
                let mut packed = builder.finish().unwrap();
                let expired = packed
                    .visit_blocks::<true>(&table.def, &[0], Some(Instant::now()), |_| {
                        panic!("expired packed scan visited a row")
                    })
                    .unwrap_err();
                assert_eq!(
                    expired.as_io_error().unwrap().kind(),
                    io::ErrorKind::TimedOut
                );
                let file = &mut packed.file;
                file.seek(SeekFrom::Start(packed.data_start + packed.bytes as u64 - 1))?;
                file.write_all(&[0xff])?;
                let mut visited = 0;
                let error = packed
                    .visit_blocks::<true>(&table.def, &[0], None, |_| {
                        visited += 1;
                        Ok(ControlFlow::Continue(()))
                    })
                    .unwrap_err();
                assert_eq!(visited, 0);
                assert_eq!(
                    error.as_io_error().unwrap().kind(),
                    io::ErrorKind::InvalidData
                );
                Ok(())
            })
            .unwrap();
    }
}
