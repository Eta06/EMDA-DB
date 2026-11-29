//! An allocation-light reader for flat stored documents.
//!
//! SQL rows are JSON objects whose members are scalars. For those, building a
//! `serde_json::Value` with an owned map per row dominates scan cost. This
//! module accepts only a strict subset of JSON and returns borrowed fields:
//! a top-level object whose members are `null`, booleans, numbers, or strings
//! without escapes, with unique member names without escapes and at most
//! [`MAX_FLAT_BYTES`] encoded bytes. Anything else, including any syntax
//! error, is declined so that the caller uses the full decoder, which then
//! accepts or rejects it exactly as before.
//!
//! For an accepted document, `serde_json` would produce the same members and
//! values: integers that fit `i64` or `u64` are kept exactly, and floats are
//! parsed by `serde_json` itself so the bits match. Tree limits cannot be
//! exceeded: depth is one, members are fewer than [`MAX_FLAT_BYTES`] / 5,
//! below the node limit, and string bytes are below the encoded length.
use serde_json::{Map, Number, Value};

/// Documents larger than this always use the full decoder, which also runs
/// the complete tree validation for them.
pub(crate) const MAX_FLAT_BYTES: usize = 262_000;

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) enum FlatScalar<'a> {
    Null,
    Bool(bool),
    /// An integer that fits `i64`.
    Int(i64),
    /// An integer above `i64::MAX` that fits `u64`.
    UInt(u64),
    Float(f64),
    Str(&'a str),
}

impl FlatScalar<'_> {
    /// As `serde_json::Value::as_i64`.
    pub(crate) fn as_i64(&self) -> Option<i64> {
        match *self {
            Self::Int(n) => Some(n),
            _ => None,
        }
    }

    /// As `serde_json::Value::as_f64`.
    pub(crate) fn as_f64(&self) -> Option<f64> {
        match *self {
            Self::Int(n) => Some(n as f64),
            Self::UInt(n) => Some(n as f64),
            Self::Float(f) => Some(f),
            _ => None,
        }
    }

    pub(crate) fn to_value(self) -> Value {
        match self {
            Self::Null => Value::Null,
            Self::Bool(b) => Value::Bool(b),
            Self::Int(n) => Value::Number(Number::from(n)),
            Self::UInt(n) => Value::Number(Number::from(n)),
            Self::Float(f) => Number::from_f64(f).map_or(Value::Null, Value::Number),
            Self::Str(s) => Value::String(s.to_owned()),
        }
    }
}

/// Documents with at most this many members keep them inline, without
/// allocating; larger ones move them to a vector.
const INLINE_FIELDS: usize = 8;

type Field<'a> = (&'a str, FlatScalar<'a>);

/// The members of an accepted flat document, in encoded order.
#[derive(Debug)]
pub(crate) struct FlatDocument<'a> {
    inline: [Field<'a>; INLINE_FIELDS],
    len: usize,
    spill: Vec<Field<'a>>,
}

impl Default for FlatDocument<'_> {
    fn default() -> Self {
        Self {
            inline: [("", FlatScalar::Null); INLINE_FIELDS],
            len: 0,
            spill: Vec::new(),
        }
    }
}

impl<'a> FlatDocument<'a> {
    fn fields(&self) -> &[Field<'a>] {
        if self.len <= INLINE_FIELDS {
            &self.inline[..self.len]
        } else {
            &self.spill
        }
    }

    fn has_unique_names(&self) -> bool {
        let fields = self.fields();
        // Stored JSON normally has sorted keys, so adjacent comparisons suffice.
        if fields.windows(2).all(|pair| pair[0].0 < pair[1].0) {
            return true;
        }
        if fields.len() <= INLINE_FIELDS {
            return fields.iter().enumerate().all(|(index, (name, _))| {
                !fields[..index].iter().any(|(previous, _)| previous == name)
            });
        }
        // Preserve encoded order in the document while bounding the work for
        // wide, unordered input.
        let mut names: Vec<_> = fields.iter().map(|(name, _)| *name).collect();
        names.sort_unstable();
        names.windows(2).all(|pair| pair[0] != pair[1])
    }

    fn push(&mut self, field: Field<'a>) {
        if self.len < INLINE_FIELDS {
            self.inline[self.len] = field;
        } else {
            if self.len == INLINE_FIELDS {
                self.spill.extend_from_slice(&self.inline);
            }
            self.spill.push(field);
        }
        self.len += 1;
    }

    pub(crate) fn get(&self, name: &str) -> Option<FlatScalar<'a>> {
        self.fields()
            .iter()
            .find(|(field, _)| *field == name)
            .map(|(_, value)| *value)
    }

    /// The members `keep` selects, as `serde_json` would decode them.
    pub(crate) fn to_map_where(&self, keep: impl Fn(&str) -> bool) -> Map<String, Value> {
        self.fields()
            .iter()
            .filter(|(name, _)| keep(name))
            .map(|(name, value)| ((*name).to_owned(), value.to_value()))
            .collect()
    }

    /// The `serde_json` object this document decodes to.
    pub(crate) fn to_map(&self) -> Map<String, Value> {
        self.fields()
            .iter()
            .map(|(name, value)| ((*name).to_owned(), value.to_value()))
            .collect()
    }
}

/// Fast UTF-8 validation that avoids the non-inlined `from_utf8` call on
/// pure-ASCII slices (which make up almost all document IDs and SQL strings).
#[inline(always)]
pub(crate) fn fast_utf8(bytes: &[u8]) -> Option<&str> {
    if bytes.is_ascii() {
        // SAFETY: Every byte is < 0x80, so `bytes` is valid UTF-8.
        Some(unsafe { std::str::from_utf8_unchecked(bytes) })
    } else {
        std::str::from_utf8(bytes).ok()
    }
}

/// Generic rows validate the entire input. Schema-guided rows match known
/// field names and validate only the value slices converted to strings.
struct Cursor<'a, const VALIDATED: bool> {
    text: &'a str,
    bytes: &'a [u8],
    pos: usize,
}

impl<'a, const VALIDATED: bool> Cursor<'a, VALIDATED> {
    #[inline(always)]
    fn text(&self, range: std::ops::Range<usize>) -> Option<&'a str> {
        if VALIDATED {
            Some(&self.text[range])
        } else {
            fast_utf8(&self.bytes[range])
        }
    }

    fn skip_ws(&mut self) {
        while let Some(b' ' | b'\t' | b'\n' | b'\r') = self.bytes.get(self.pos) {
            self.pos += 1;
        }
    }

    #[inline(always)]
    fn eat(&mut self, byte: u8) -> Option<()> {
        (self.bytes.get(self.pos) == Some(&byte)).then(|| self.pos += 1)
    }

    #[inline(always)]
    fn null_literal(&mut self) -> Option<FlatScalar<'a>> {
        if self.pos + 4 <= self.bytes.len()
            && u32::from_le_bytes(self.bytes[self.pos..self.pos + 4].try_into().unwrap())
                == u32::from_le_bytes(*b"null")
        {
            self.pos += 4;
            Some(FlatScalar::Null)
        } else {
            None
        }
    }

    fn literal(&mut self, text: &[u8]) -> Option<()> {
        self.bytes
            .get(self.pos..self.pos + text.len())
            .filter(|slice| *slice == text)
            .map(|_| self.pos += text.len())
    }

    #[inline(always)]
    fn skip_typed(&mut self, kind: CompiledFieldKind, nullable: bool) -> bool {
        match kind {
            CompiledFieldKind::Integer => {
                let Some(&first) = self.bytes.get(self.pos) else {
                    return false;
                };
                if first == b'n' {
                    return nullable && self.null_literal().is_some();
                }
                let negative = first == b'-';
                if negative {
                    self.pos += 1;
                }
                let Some(&b0) = self.bytes.get(self.pos) else {
                    return false;
                };
                match b0 {
                    b'0' => {
                        self.pos += 1;
                        if negative {
                            return false;
                        }
                    }
                    b'1'..=b'9' => {
                        self.pos += 1;
                        let limit = (self.pos + 17).min(self.bytes.len());
                        while self.pos < limit && self.bytes[self.pos].wrapping_sub(b'0') <= 9 {
                            self.pos += 1;
                        }
                    }
                    _ => return false,
                }
                matches!(self.bytes.get(self.pos), Some(b',' | b'}'))
            }
            _ => self.parse_typed(kind, nullable).is_some(),
        }
    }

    #[inline(always)]
    fn parse_typed(&mut self, kind: CompiledFieldKind, nullable: bool) -> Option<FlatScalar<'a>> {
        let first = *self.bytes.get(self.pos)?;
        match kind {
            CompiledFieldKind::Boolean => match first {
                b't' => {
                    if self.pos + 4 <= self.bytes.len()
                        && u32::from_le_bytes(
                            self.bytes[self.pos..self.pos + 4].try_into().unwrap(),
                        ) == u32::from_le_bytes(*b"true")
                    {
                        self.pos += 4;
                        Some(FlatScalar::Bool(true))
                    } else {
                        None
                    }
                }
                b'f' => {
                    if self.pos + 5 <= self.bytes.len()
                        && u32::from_le_bytes(
                            self.bytes[self.pos..self.pos + 4].try_into().unwrap(),
                        ) == u32::from_le_bytes(*b"fals")
                        && self.bytes[self.pos + 4] == b'e'
                    {
                        self.pos += 5;
                        Some(FlatScalar::Bool(false))
                    } else {
                        None
                    }
                }
                b'n' if nullable => self.null_literal(),
                _ => None,
            },
            CompiledFieldKind::Integer | CompiledFieldKind::IntegerRange { .. } => {
                if first == b'n' {
                    return nullable.then(|| self.null_literal()).flatten();
                }
                let negative = first == b'-';
                if negative {
                    self.pos += 1;
                }
                let b0 = *self.bytes.get(self.pos)?;
                let value = match b0 {
                    b'0' => {
                        self.pos += 1;
                        if negative {
                            // serde_json decodes "-0" as float, not integer.
                            return None;
                        }
                        0_i64
                    }
                    b'1'..=b'9' => {
                        let mut mag = i64::from(b0 - b'0');
                        self.pos += 1;
                        let limit = (self.pos + 17).min(self.bytes.len());
                        while self.pos < limit {
                            let digit = self.bytes[self.pos].wrapping_sub(b'0');
                            if digit > 9 {
                                break;
                            }
                            mag = mag * 10 + i64::from(digit);
                            self.pos += 1;
                        }
                        if negative { -mag } else { mag }
                    }
                    _ => return None,
                };
                // Decline anything other than an immediate ',' or '}' delimiter
                // (19-digit i64::MAX/MIN, floats, whitespace, invalid tokens)
                // so the full decoder accepts or rejects it identically.
                if !matches!(self.bytes.get(self.pos), Some(b',' | b'}')) {
                    return None;
                }
                if let CompiledFieldKind::IntegerRange { min, max } = kind {
                    if value < min || value > max {
                        return None;
                    }
                }
                Some(FlatScalar::Int(value))
            }
            CompiledFieldKind::Number => {
                if first == b'n' {
                    return nullable.then(|| self.null_literal()).flatten();
                }
                if !matches!(first, b'-' | b'0'..=b'9') {
                    return None;
                }
                self.number()
            }
            CompiledFieldKind::String => {
                if first == b'n' {
                    return nullable.then(|| self.null_literal()).flatten();
                }
                self.string().map(FlatScalar::Str)
            }
            CompiledFieldKind::StringBytes { min, max } => {
                if first == b'n' {
                    return nullable.then(|| self.null_literal()).flatten();
                }
                let text = self.string()?;
                (min..=max)
                    .contains(&text.len())
                    .then_some(FlatScalar::Str(text))
            }
            CompiledFieldKind::Other => {
                if first == b'n' && nullable {
                    self.null_literal()
                } else {
                    None
                }
            }
        }
    }

    /// A string without escapes or control characters, as valid UTF-8.
    fn string(&mut self) -> Option<&'a str> {
        self.eat(b'"')?;
        let start = self.pos;
        let length = self.bytes[start..]
            .iter()
            .position(|&byte| byte == b'"' || byte == b'\\' || byte < 0x20)?;
        self.pos += length;
        self.eat(b'"')?;
        self.text(start..start + length)
    }

    fn digits(&mut self) -> usize {
        let start = self.pos;
        while self.bytes.get(self.pos).is_some_and(u8::is_ascii_digit) {
            self.pos += 1;
        }
        self.pos - start
    }

    /// A number in strict JSON grammar.
    fn number(&mut self) -> Option<FlatScalar<'a>> {
        let start = self.pos;
        let negative = self.eat(b'-').is_some();
        let digit_start = self.pos;
        let mut magnitude = 0_i64;
        match self.bytes.get(self.pos)? {
            b'0' => self.pos += 1,
            b'1'..=b'9' => {
                // Up to 18 digits always fit i64. Accumulate them as we
                // recognize the integer part, rather than rescanning it.
                for &byte in self.bytes[digit_start..].iter().take(18) {
                    let digit = byte.wrapping_sub(b'0');
                    if digit > 9 {
                        break;
                    }
                    magnitude = magnitude * 10 + i64::from(digit);
                    self.pos += 1;
                }
                if self.pos - digit_start == 18 {
                    self.digits();
                }
            }
            _ => return None,
        }
        let digits = self.pos - digit_start;
        let mut integer = true;
        if self.eat(b'.').is_some() {
            integer = false;
            if self.digits() == 0 {
                return None;
            }
        }
        if let Some(b'e' | b'E') = self.bytes.get(self.pos) {
            integer = false;
            self.pos += 1;
            if let Some(b'+' | b'-') = self.bytes.get(self.pos) {
                self.pos += 1;
            }
            if self.digits() == 0 {
                return None;
            }
        }
        if integer && digits <= 18 {
            // serde_json keeps the sign of "-0" by decoding it as a float.
            return Some(if negative && magnitude == 0 {
                FlatScalar::Float(-0.0)
            } else if negative {
                FlatScalar::Int(-magnitude)
            } else {
                FlatScalar::Int(magnitude)
            });
        }
        let text = self.text(start..self.pos)?;
        if integer {
            if let Ok(n) = text.parse::<i64>() {
                return Some(FlatScalar::Int(n));
            }
            // serde_json turns larger integers into floats; decline them.
            return text.parse::<u64>().ok().map(FlatScalar::UInt);
        }
        if let Some(value) = exact_float(text) {
            return Some(FlatScalar::Float(value));
        }
        // Parse with serde_json so the value has exactly its bits; it
        // rejects floats outside the f64 range, as the full decoder would.
        let value: f64 = serde_json::from_str(text).ok()?;
        value.is_finite().then_some(FlatScalar::Float(value))
    }

    fn scalar(&mut self) -> Option<FlatScalar<'a>> {
        match *self.bytes.get(self.pos)? {
            b'"' => self.string().map(FlatScalar::Str),
            b't' => self.literal(b"true").map(|()| FlatScalar::Bool(true)),
            b'f' => self.literal(b"false").map(|()| FlatScalar::Bool(false)),
            b'n' => self.literal(b"null").map(|()| FlatScalar::Null),
            b'-' | b'0'..=b'9' => self.number(),
            // Nested objects and arrays use the full decoder.
            _ => None,
        }
    }
}

/// Reads a flat document, or returns `None` to send the caller to the full
/// decoder. `None` is never a verdict that the document is invalid.
/// Powers of ten that are exact in `f64`.
const EXACT_POWERS: [f64; 23] = [
    1e0, 1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10, 1e11, 1e12, 1e13, 1e14, 1e15, 1e16,
    1e17, 1e18, 1e19, 1e20, 1e21, 1e22,
];

/// The value of a JSON float when it is exactly representable as an
/// integer of at most 15 digits scaled by an exact power of ten of at most
/// 22. One correctly rounded multiplication or division then gives the
/// correctly rounded result, which every correct parser, `serde_json`
/// included, must return. Other floats return `None`.
fn exact_float(text: &str) -> Option<f64> {
    let bytes = text.as_bytes();
    let (negative, mut pos) = match bytes.first()? {
        b'-' => (true, 1),
        _ => (false, 0),
    };
    let mut mantissa: u64 = 0;
    let mut digits = 0_u32;
    let mut scale: i32 = 0;
    let mut seen_point = false;
    while let Some(&byte) = bytes.get(pos) {
        match byte {
            b'0'..=b'9' => {
                if mantissa != 0 || byte != b'0' {
                    digits += 1;
                }
                mantissa = mantissa
                    .checked_mul(10)?
                    .checked_add(u64::from(byte - b'0'))?;
                if seen_point {
                    scale -= 1;
                }
            }
            b'.' => seen_point = true,
            b'e' | b'E' => break,
            _ => return None,
        }
        pos += 1;
    }
    if bytes.get(pos).is_some() {
        pos += 1;
        let (sign, start) = match bytes.get(pos)? {
            b'-' => (-1, pos + 1),
            b'+' => (1, pos + 1),
            _ => (1, pos),
        };
        let exponent: i32 = std::str::from_utf8(&bytes[start..]).ok()?.parse().ok()?;
        scale = scale.checked_add(sign * exponent)?;
    }
    if digits > 15 || mantissa >= 1 << 53 {
        return None;
    }
    let magnitude = mantissa as f64;
    let power = *EXACT_POWERS.get(scale.unsigned_abs() as usize)?;
    let value = if scale >= 0 {
        magnitude * power
    } else {
        magnitude / power
    };
    // serde_json reads "-0.0" as negative zero as well.
    Some(if negative { -value } else { value })
}

#[derive(Clone, Copy)]
enum CompiledFieldKind {
    Boolean,
    Integer,
    IntegerRange { min: i64, max: i64 },
    Number,
    String,
    StringBytes { min: usize, max: usize },
    Other,
}

impl CompiledFieldKind {
    fn from_field_type(field_type: &super::FieldType) -> Self {
        match *field_type {
            super::FieldType::Boolean => Self::Boolean,
            super::FieldType::Integer => Self::Integer,
            super::FieldType::IntegerRange { min, max } => Self::IntegerRange { min, max },
            super::FieldType::Number => Self::Number,
            super::FieldType::String => Self::String,
            super::FieldType::StringBytes { min, max } => Self::StringBytes { min, max },
            super::FieldType::Object | super::FieldType::Array => Self::Other,
        }
    }
}

/// Encoded JSON field prefix `"{name}":` optimized for inline comparison
/// without calling libc `memcmp` on short SQL column names.
enum FieldPrefix {
    Short8 {
        word: u64,
        mask: u64,
        len: u8,
        bytes: [u8; 8],
    },
    Short16 {
        word0: u64,
        word1: u64,
        mask1: u64,
        len: u8,
        bytes: [u8; 16],
    },
    Heap(Box<[u8]>),
}

impl FieldPrefix {
    fn new(name: &str) -> Self {
        let mut raw = Vec::with_capacity(name.len() + 3);
        raw.push(b'"');
        raw.extend_from_slice(name.as_bytes());
        raw.extend_from_slice(b"\":");
        if raw.len() <= 8 {
            let mut bytes = [0_u8; 8];
            bytes[..raw.len()].copy_from_slice(&raw);
            let word = u64::from_le_bytes(bytes);
            let mask = if raw.len() == 8 {
                u64::MAX
            } else {
                (1_u64 << (raw.len() * 8)) - 1
            };
            Self::Short8 {
                word,
                mask,
                len: raw.len() as u8,
                bytes,
            }
        } else if raw.len() <= 16 {
            let mut bytes = [0_u8; 16];
            bytes[..raw.len()].copy_from_slice(&raw);
            let word0 = u64::from_le_bytes(bytes[0..8].try_into().unwrap());
            let word1 = u64::from_le_bytes(bytes[8..16].try_into().unwrap());
            let rem = raw.len() - 8;
            let mask1 = if rem == 8 {
                u64::MAX
            } else {
                (1_u64 << (rem * 8)) - 1
            };
            Self::Short16 {
                word0,
                word1,
                mask1,
                len: raw.len() as u8,
                bytes,
            }
        } else {
            Self::Heap(raw.into_boxed_slice())
        }
    }

    #[inline(always)]
    fn matches(&self, hay: &[u8], pos: usize) -> Option<usize> {
        match self {
            Self::Short8 {
                word,
                mask,
                len,
                bytes,
            } => {
                let n = usize::from(*len);
                let end = pos + n;
                if pos + 8 <= hay.len() {
                    let w = u64::from_le_bytes(hay[pos..pos + 8].try_into().unwrap());
                    return ((w & *mask) == *word).then_some(end);
                }
                if end > hay.len() {
                    return None;
                }
                let slice = &hay[pos..end];
                let mut i = 0;
                while i < n {
                    if slice[i] != bytes[i] {
                        return None;
                    }
                    i += 1;
                }
                Some(end)
            }
            Self::Short16 {
                word0,
                word1,
                mask1,
                len,
                bytes,
            } => {
                let n = usize::from(*len);
                let end = pos + n;
                if pos + 16 <= hay.len() {
                    let w0 = u64::from_le_bytes(hay[pos..pos + 8].try_into().unwrap());
                    let w1 = u64::from_le_bytes(hay[pos + 8..pos + 16].try_into().unwrap());
                    return (w0 == *word0 && (w1 & *mask1) == *word1).then_some(end);
                }
                if end > hay.len() {
                    return None;
                }
                let slice = &hay[pos..end];
                let mut i = 0;
                while i < n {
                    if slice[i] != bytes[i] {
                        return None;
                    }
                    i += 1;
                }
                Some(end)
            }
            Self::Heap(prefix) => {
                let end = pos + prefix.len();
                (hay.get(pos..end) == Some(prefix.as_ref())).then_some(end)
            }
        }
    }
}

struct CompiledField {
    prefix: FieldPrefix,
    name: Box<str>,
    kind: CompiledFieldKind,
    required: bool,
    nullable: bool,
}

/// Recognizes the compact, sorted JSON emitted for SQL rows. It checks the
/// schema as each scalar is decoded, avoiding a second search for every rule.
/// Any other representation goes through the normal stored-document decoder.
pub(crate) struct FlatLayout {
    fields: Vec<CompiledField>,
    all_required: bool,
}

impl FlatLayout {
    pub(crate) fn new(schema: &super::CollectionSchema) -> Option<Self> {
        let mut raw_fields = Vec::with_capacity(schema.fields.len());
        for rule in &schema.fields {
            let [name] = rule.path.as_slice() else {
                return None;
            };
            if name.bytes().any(|b| matches!(b, b'"' | b'\\' | 0..=31)) {
                return None;
            }
            raw_fields.push((name.as_str(), rule));
        }
        raw_fields.sort_unstable_by(|a, b| a.0.cmp(b.0));
        if raw_fields.windows(2).any(|pair| pair[0].0 == pair[1].0) {
            return None;
        }
        let mut all_required = true;
        let fields = raw_fields
            .into_iter()
            .map(|(name, rule)| {
                if !rule.required {
                    all_required = false;
                }
                CompiledField {
                    prefix: FieldPrefix::new(name),
                    name: name.into(),
                    kind: CompiledFieldKind::from_field_type(&rule.field_type),
                    required: rule.required,
                    nullable: rule.nullable,
                }
            })
            .collect();
        Some(Self {
            fields,
            all_required,
        })
    }

    pub(crate) fn parse<'a>(&'a self, bytes: &'a [u8]) -> Option<FlatDocument<'a>> {
        if bytes.len() > MAX_FLAT_BYTES || bytes.first() != Some(&b'{') {
            return None;
        }
        let mut cursor = Cursor::<false> {
            text: "",
            bytes,
            pos: 1,
        };
        let mut document = FlatDocument::default();
        if self.all_required && !self.fields.is_empty() {
            let last = self.fields.len() - 1;
            for (idx, field) in self.fields.iter().enumerate() {
                cursor.pos = field.prefix.matches(bytes, cursor.pos)?;
                let value = cursor.parse_typed(field.kind, field.nullable)?;
                document.push((&field.name, value));
                if idx < last {
                    if bytes.get(cursor.pos) != Some(&b',') {
                        return None;
                    }
                    cursor.pos += 1;
                } else if bytes.get(cursor.pos) != Some(&b'}') || cursor.pos + 1 != bytes.len() {
                    return None;
                }
            }
            return Some(document);
        }
        for field in &self.fields {
            let Some(after_prefix) = field.prefix.matches(bytes, cursor.pos) else {
                if field.required {
                    return None;
                }
                continue;
            };
            cursor.pos = after_prefix;
            let value = cursor.parse_typed(field.kind, field.nullable)?;
            document.push((&field.name, value));
            if bytes.get(cursor.pos) != Some(&b'}') {
                cursor.eat(b',')?;
                if bytes.get(cursor.pos) != Some(&b'"') {
                    return None;
                }
            }
        }
        cursor.eat(b'}')?;
        (cursor.pos == bytes.len()).then_some(document)
    }
}

/// Column type expectation for aligning a [`FlatRowLayout`] directly with a
/// SQL table's column indices.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum FlatColumnKind {
    Integer,
    Real,
    Text,
    Boolean,
}

#[derive(Clone, Copy)]
pub(crate) struct FlatColumnSpec<'a> {
    pub(crate) name: &'a str,
    pub(crate) kind: FlatColumnKind,
    pub(crate) not_null: bool,
    pub(crate) needed: bool,
}

struct RowField {
    prefix: FieldPrefix,
    kind: CompiledFieldKind,
    required: bool,
    nullable: bool,
    /// Target SQL column index, or `usize::MAX` for an extra schema field.
    slot: usize,
}

impl RowField {
    #[inline(always)]
    fn read<'a>(&self, cursor: &mut Cursor<'a, false>, slots: &mut [FlatScalar<'a>]) -> Option<()> {
        cursor.pos = self.prefix.matches(cursor.bytes, cursor.pos)?;
        if self.slot == usize::MAX {
            cursor.skip_typed(self.kind, self.nullable).then_some(())
        } else {
            slots[self.slot] = cursor.parse_typed(self.kind, self.nullable)?;
            Some(())
        }
    }
}

/// Schema-guided flat parser that writes validated scalars directly into SQL
/// column slots in O(1), avoiding `FlatDocument` construction and name lookups.
pub(crate) struct FlatRowLayout {
    fields: Vec<RowField>,
    col_count: usize,
    all_required: bool,
}

impl FlatRowLayout {
    pub(crate) fn new(
        schema: &super::CollectionSchema,
        columns: &[FlatColumnSpec<'_>],
    ) -> Option<Self> {
        let mut raw_fields = Vec::with_capacity(schema.fields.len());
        for rule in &schema.fields {
            let [name] = rule.path.as_slice() else {
                return None;
            };
            if name.bytes().any(|b| matches!(b, b'"' | b'\\' | 0..=31)) {
                return None;
            }
            raw_fields.push((name.as_str(), rule));
        }
        raw_fields.sort_unstable_by(|a, b| a.0.cmp(b.0));
        if raw_fields.windows(2).any(|pair| pair[0].0 == pair[1].0) {
            return None;
        }
        // Verify every SQL column has a compatible schema rule so direct slot
        // reads preserve exact type and NOT NULL validation.
        let mut matched_cols = 0_usize;
        let mut all_required = true;
        let mut fields = Vec::with_capacity(raw_fields.len());
        for (name, rule) in raw_fields {
            if !rule.required {
                all_required = false;
            }
            let slot = match columns.iter().position(|col| col.name == name) {
                Some(col_idx) => {
                    let col = columns[col_idx];
                    let type_ok = match col.kind {
                        FlatColumnKind::Integer => matches!(
                            rule.field_type,
                            super::FieldType::Integer | super::FieldType::IntegerRange { .. }
                        ),
                        FlatColumnKind::Real => {
                            matches!(rule.field_type, super::FieldType::Number)
                        }
                        FlatColumnKind::Text => matches!(
                            rule.field_type,
                            super::FieldType::String | super::FieldType::StringBytes { .. }
                        ),
                        FlatColumnKind::Boolean => {
                            matches!(rule.field_type, super::FieldType::Boolean)
                        }
                    };
                    if !type_ok || (col.not_null && (!rule.required || rule.nullable)) {
                        return None;
                    }
                    matched_cols += 1;
                    if col.needed { col_idx } else { usize::MAX }
                }
                None => usize::MAX,
            };
            fields.push(RowField {
                prefix: FieldPrefix::new(name),
                kind: CompiledFieldKind::from_field_type(&rule.field_type),
                required: rule.required,
                nullable: rule.nullable,
                slot,
            });
        }
        if matched_cols != columns.len() {
            return None;
        }
        Some(Self {
            fields,
            col_count: columns.len(),
            all_required,
        })
    }

    /// Parses `bytes` directly into `slots[..col_count]`, validating every
    /// schema rule. Returns `false` to decline to the full decoder.
    #[inline]
    pub(crate) fn parse_into<'a>(&self, bytes: &'a [u8], slots: &mut [FlatScalar<'a>]) -> bool {
        debug_assert!(slots.len() >= self.col_count);
        if bytes.len() > MAX_FLAT_BYTES || bytes.first() != Some(&b'{') {
            return false;
        }
        let mut cursor = Cursor::<false> {
            text: "",
            bytes,
            pos: 1,
        };
        if self.all_required && !self.fields.is_empty() {
            if let [a, b, c, d] = self.fields.as_slice() {
                return a.read(&mut cursor, slots).is_some()
                    && cursor.eat(b',').is_some()
                    && b.read(&mut cursor, slots).is_some()
                    && cursor.eat(b',').is_some()
                    && c.read(&mut cursor, slots).is_some()
                    && cursor.eat(b',').is_some()
                    && d.read(&mut cursor, slots).is_some()
                    && cursor.eat(b'}').is_some()
                    && cursor.pos == bytes.len();
            }
            let last = self.fields.len() - 1;
            for (idx, field) in self.fields.iter().enumerate() {
                if field.read(&mut cursor, slots).is_none() {
                    return false;
                }
                if idx < last {
                    if bytes.get(cursor.pos) != Some(&b',') {
                        return false;
                    }
                    cursor.pos += 1;
                } else {
                    return bytes.get(cursor.pos) == Some(&b'}') && cursor.pos + 1 == bytes.len();
                }
            }
            return true;
        }
        slots[..self.col_count].fill(FlatScalar::Null);
        for field in &self.fields {
            let Some(after_prefix) = field.prefix.matches(bytes, cursor.pos) else {
                if field.required {
                    return false;
                }
                continue;
            };
            cursor.pos = after_prefix;
            if field.slot != usize::MAX {
                let Some(value) = cursor.parse_typed(field.kind, field.nullable) else {
                    return false;
                };
                slots[field.slot] = value;
            } else if !cursor.skip_typed(field.kind, field.nullable) {
                return false;
            }
            if bytes.get(cursor.pos) != Some(&b'}')
                && (cursor.eat(b',').is_none() || bytes.get(cursor.pos) != Some(&b'"'))
            {
                return false;
            }
        }
        cursor.eat(b'}').is_some() && cursor.pos == bytes.len()
    }
}

pub(crate) fn parse(bytes: &[u8]) -> Option<FlatDocument<'_>> {
    if bytes.len() > MAX_FLAT_BYTES {
        return None;
    }
    let text = std::str::from_utf8(bytes).ok()?;
    let mut cursor = Cursor::<true> {
        text,
        bytes,
        pos: 0,
    };
    let mut document = FlatDocument::default();
    cursor.skip_ws();
    cursor.eat(b'{')?;
    cursor.skip_ws();
    if cursor.eat(b'}').is_none() {
        loop {
            cursor.skip_ws();
            let name = cursor.string()?;
            cursor.skip_ws();
            cursor.eat(b':')?;
            cursor.skip_ws();
            let value = cursor.scalar()?;
            document.push((name, value));
            cursor.skip_ws();
            if cursor.eat(b',').is_some() {
                continue;
            }
            cursor.eat(b'}')?;
            break;
        }
    }
    cursor.skip_ws();
    // serde_json keeps the last duplicate; leave duplicates to it.
    (cursor.pos == bytes.len() && document.has_unique_names()).then_some(document)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Every accepted input decodes to exactly what serde_json produces;
    /// every input serde_json rejects is declined.
    fn check(input: &str) {
        let full: Result<Value, _> = serde_json::from_str(input);
        if let Some(flat) = parse(input.as_bytes()) {
            let full = full.unwrap_or_else(|e| panic!("accepted invalid {input:?}: {e}"));
            let flat = Value::Object(flat.to_map());
            assert_eq!(flat, full, "{input:?}");
            // Value equality treats -0.0 and 0.0 as equal; text does not.
            assert_eq!(flat.to_string(), full.to_string(), "{input:?}");
        }
    }

    #[test]
    fn extreme_negative_exponents_preserve_signed_zero() {
        let input = br#"{"x":1.0e-2147483647,"y":-1.0e-2147483647}"#;
        let flat = parse(input).unwrap();
        let full: Value = serde_json::from_slice(input).unwrap();
        for key in ["x", "y"] {
            assert_eq!(
                flat.get(key).unwrap().as_f64().unwrap().to_bits(),
                full[key].as_f64().unwrap().to_bits()
            );
        }
    }

    #[test]
    fn wide_sorted_names_and_nonadjacent_duplicates() {
        let members = (0..512)
            .map(|i| format!(r#""m{i:03}":{i}"#))
            .collect::<Vec<_>>()
            .join(",");
        let sorted = format!("{{{members}}}");
        assert_eq!(parse(sorted.as_bytes()).unwrap().fields().len(), 512);
        let duplicate = format!(r#"{{{members},"m003":0}}"#);
        assert!(parse(duplicate.as_bytes()).is_none());
    }

    #[test]
    fn accepted_documents_match_serde_json_exactly() {
        for input in [
            "{}",
            " { } ",
            r#"{"a":1}"#,
            r#"{"a":-0,"b":0,"c":-9223372036854775808,"d":9223372036854775807}"#,
            r#"{"a":-999999999999999999,"b":999999999999999999,"c":1000000000000000000}"#,
            r#"{"a":999999999999999999.5,"b":999999999999999999e-2}"#,
            r#"{"big":18446744073709551615,"over":18446744073709551616}"#,
            r#"{"f":1.5,"g":-2.25e-3,"h":1E10,"i":0.1,"j":123456789.123456789}"#,
            r#"{"f":2.2250738585072014e-308,"g":1.7976931348623157e308,"h":1e400}"#,
            r#"{"t":true,"f":false,"n":null,"s":"héllo","e":""}"#,
            "{\"a\" : 1 ,\n\t\"b\":\"x\" }",
            r#"{"esc":"a\nb"}"#,
            r#"{"a\"b":1}"#,
            r#"{"nested":{"x":1}}"#,
            r#"{"arr":[1,2]}"#,
            r#"{"dup":1,"dup":2}"#,
            r#"{"a":01}"#,
            r#"{"a":1.}"#,
            r#"{"a":.5}"#,
            r#"{"a":+1}"#,
            r#"{"a":1e}"#,
            r#"{"a":NaN}"#,
            r#"{"a":tru}"#,
            r#"{"a":1,}"#,
            r#"{"a":1} x"#,
            r#"{"a" 1}"#,
            "[1]",
            "\"s\"",
            "",
            "{",
            "{\"a\":\"\u{1}\"}",
        ] {
            check(input);
        }
    }

    /// Documents past the inline capacity keep every member, in order.
    #[test]
    fn documents_with_many_members_are_read_whole() {
        for members in [7, 8, 9, 16, 40] {
            let text = format!(
                "{{{}}}",
                (0..members)
                    .map(|i| format!(
                        "\"m{i}\":{}",
                        match i % 4 {
                            0 => format!("{}", i * 1_000_003),
                            1 => format!("\"s{i}\""),
                            2 => "-1.5".to_owned(),
                            _ => "null".to_owned(),
                        }
                    ))
                    .collect::<Vec<_>>()
                    .join(",")
            );
            let document = parse(text.as_bytes()).expect("flat");
            let expected: Value = serde_json::from_str(&text).unwrap();
            assert_eq!(Value::Object(document.to_map()), expected, "{members}");
            assert_eq!(document.fields().len(), members);
            let names: Vec<_> = document.fields().iter().map(|(name, _)| *name).collect();
            assert_eq!(
                names,
                (0..members).map(|i| format!("m{i}")).collect::<Vec<_>>()
            );
            assert!(document.get(&format!("m{}", members - 1)).is_some());
            // A duplicate past the inline members still sends the caller away.
            let duplicate = format!("{},\"m0\":1}}", &text[..text.len() - 1]);
            assert!(parse(duplicate.as_bytes()).is_none(), "{members}");
        }
    }

    #[test]
    fn random_flat_documents_match_serde_json() {
        let mut state = 0x9e37_79b9_7f4a_7c15_u64;
        let mut next = || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state
        };
        let pieces = [
            "1",
            "-1",
            "0",
            "-0",
            "1.5",
            "-0.0",
            "1e5",
            "1E-5",
            "123456789012345678901",
            "9223372036854775808",
            "-9223372036854775809",
            "true",
            "false",
            "null",
            "\"\"",
            "\"x\"",
            "\"é\"",
            "\"a\\\"b\"",
            "{}",
            "[]",
            "0.1",
            "1.7976931348623157e309",
            "00",
            "1.",
            "-",
            "\"\\u0041\"",
            "999999999999999999",
            "-999999999999999999",
            "1000000000000000000",
            "9223372036854775807",
            "-9223372036854775808",
            "18446744073709551615",
            "18446744073709551616",
        ];
        // Up to 14 members, beyond the inline capacity of 8.
        for _ in 0..40_000 {
            let members = next() % 15;
            let mut text = String::from("{");
            for index in 0..members {
                if index > 0 {
                    text.push(',');
                }
                let name = ["a", "b", "c", "a"][(next() % 4) as usize];
                text.push_str(&format!("\"{name}{}\":", next() % 8));
                text.push_str(pieces[(next() % pieces.len() as u64) as usize]);
            }
            text.push('}');
            check(&text);
        }
    }

    #[test]
    fn exact_float_fast_path_matches_serde_json_bits() {
        let mut state = 0x2545_f491_4f6c_dd1d_u64;
        let mut next = || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state
        };
        let mut checked = 0;
        for _ in 0..200_000 {
            let digits = 1 + next() % 17;
            let mut text = String::new();
            if next() % 2 == 0 {
                text.push('-');
            }
            let point = next() % (digits + 1);
            for index in 0..digits {
                if index == point && index > 0 {
                    text.push('.');
                }
                let digit = if index == 0 {
                    1 + next() % 9
                } else {
                    next() % 10
                };
                text.push(char::from(b'0' + digit as u8));
            }
            if next() % 3 == 0 {
                text.push_str(&format!("e{}", (next() % 50) as i64 - 25));
            }
            let Some(fast) = exact_float(&text) else {
                continue;
            };
            let expected: f64 = serde_json::from_str(&text).unwrap();
            assert_eq!(fast.to_bits(), expected.to_bits(), "{text}");
            checked += 1;
        }
        assert!(checked > 50_000, "{checked}");
    }

    #[test]
    fn large_documents_use_the_full_decoder() {
        let text = format!("{{\"a\":\"{}\"}}", "x".repeat(MAX_FLAT_BYTES));
        assert!(parse(text.as_bytes()).is_none());
    }
}

#[cfg(test)]
mod schema_tests {
    use super::FlatLayout;
    use crate::document::schema::{CollectionSchema, FieldRule, FieldType};
    use crate::document::{DocumentTransaction, StoredDocument};

    fn rule(name: &str, field_type: FieldType, required: bool, nullable: bool) -> FieldRule {
        FieldRule {
            path: vec![name.into()],
            field_type,
            required,
            nullable,
        }
    }

    #[test]
    fn compact_layout_checks_required_optional_and_bounded_fields() {
        let schema = CollectionSchema {
            fields: vec![
                rule("s", FieldType::StringBytes { min: 0, max: 2 }, false, true),
                rule("i", FieldType::IntegerRange { min: 0, max: 1 }, true, false),
                rule("b", FieldType::Boolean, false, false),
            ],
        };
        let layout = FlatLayout::new(&schema).unwrap();
        for text in [
            r#"{"b":false,"i":1,"s":null}"#,
            r#"{"i":0}"#,
            r#"{"i":1,"s":"é"}"#,
        ] {
            let doc = layout.parse(text.as_bytes()).unwrap();
            assert_eq!(
                serde_json::Value::Object(doc.to_map()),
                DocumentTransaction::decode_document(text.as_bytes(), &schema).unwrap()
            );
        }
        for text in [
            r#"{}"#,
            r#"{"i":null}"#,
            r#"{"b":null,"i":1}"#,
            r#"{"i":2}"#,
            r#"{"i":1,"s":"éé"}"#,
            r#"{"i":1,"s":true}"#,
            r#"{"i":1,}"#,
            r#"{"i":1,"i":0}"#,
            r#"{"i":1}x"#,
            r#"{"s":null,"i":1}"#,
            r#"{"extra":1,"i":0}"#,
            r#"{"i":0, "s":null}"#,
            r#"{"i":0,"s":"\n"}"#,
        ] {
            assert!(layout.parse(text.as_bytes()).is_none(), "{text}");
        }
    }

    #[test]
    fn compact_layout_validates_utf8_in_field_names_and_values() {
        let schema = CollectionSchema {
            fields: vec![rule("é", FieldType::String, true, false)],
        };
        let layout = FlatLayout::new(&schema).unwrap();
        let valid = r#"{"é":"水"}"#.as_bytes();
        assert_eq!(
            layout.parse(valid).unwrap().get("é"),
            Some(super::FlatScalar::Str("水"))
        );
        for invalid in [
            b"{\"\xc3\":\"value\"}".as_slice(),
            b"{\"\xc3\xa9\":\"\xed\xa0\x80\"}",
            b"{\"\xc3\xa9\":\"value\"}\xff",
        ] {
            assert!(layout.parse(invalid).is_none());
        }
    }

    /// decode_stored accepts and rejects exactly what the full decoder does,
    /// and decodes accepted documents to the same value.
    #[test]
    fn flat_validation_matches_full_validation() {
        let schema = CollectionSchema {
            fields: vec![
                rule("id", FieldType::Integer, true, false),
                rule("r", FieldType::Number, false, true),
                rule("s", FieldType::StringBytes { min: 0, max: 3 }, false, true),
                rule("b", FieldType::Boolean, true, true),
                rule(
                    "n",
                    FieldType::IntegerRange { min: -5, max: 5 },
                    false,
                    false,
                ),
            ],
        };
        let values = [
            "1",
            "-7",
            "2.5",
            "-0",
            "9223372036854775808",
            "true",
            "false",
            "null",
            "\"\"",
            "\"abc\"",
            "\"abcd\"",
            "\"é\"",
            "\"éé\"",
        ];
        let names = ["id", "r", "s", "b", "n", "extra"];
        let mut state = 0x1234_5678_9abc_def1_u64;
        let mut next = || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state
        };
        let layout = FlatLayout::new(&schema).unwrap();
        let (mut accepted, mut rejected, mut layout_rows) = (0, 0, 0);
        for iteration in 0..30_000 {
            let mut members: Vec<String> = Vec::new();
            for name in names {
                if next() % 4 != 0 {
                    // Mostly type-correct values, so both outcomes occur.
                    let valid = match name {
                        "id" => "3",
                        "r" => "1.25",
                        "s" => "\"ab\"",
                        "b" => "true",
                        "n" => "-2",
                        _ => "\"x\"",
                    };
                    let value = if next() % 3 == 0 {
                        values[(next() % values.len() as u64) as usize]
                    } else {
                        valid
                    };
                    members.push(format!("\"{name}\":{value}"));
                }
            }
            if iteration % 2 == 0 {
                members.sort_unstable();
            }
            let text = format!("{{{}}}", members.join(","));
            let bytes = text.as_bytes();
            let full = DocumentTransaction::decode_document(bytes, &schema);
            if let Some(row) = layout.parse(bytes) {
                assert_eq!(
                    full.as_ref().unwrap(),
                    &serde_json::Value::Object(row.to_map()),
                    "{text}"
                );
                layout_rows += 1;
            }
            let fast = DocumentTransaction::decode_stored(bytes, &schema);
            match (&full, &fast) {
                (Ok(value), Ok(StoredDocument::Flat(flat))) => {
                    assert_eq!(&serde_json::Value::Object(flat.to_map()), value, "{text}");
                    accepted += 1;
                }
                (Ok(value), Ok(StoredDocument::Full(other))) => assert_eq!(value, other),
                (Err(a), Err(b)) => {
                    assert_eq!(a.to_string(), b.to_string(), "{text}");
                    rejected += 1;
                }
                _ => panic!("{text}: full {full:?}, fast {:?}", fast.is_ok()),
            }
        }
        assert!(
            accepted > 1_000 && rejected > 1_000,
            "{accepted} {rejected}"
        );
        assert!(layout_rows > 100);
    }

    #[test]
    fn flat_row_layout_validates_all_fields_and_maps_slots() {
        use super::{FlatColumnKind, FlatColumnSpec, FlatRowLayout, FlatScalar};
        let schema = CollectionSchema {
            fields: vec![
                rule("id", FieldType::Integer, true, false),
                rule("active", FieldType::Boolean, true, false),
                rule("kind", FieldType::Integer, true, false),
                rule("val", FieldType::Integer, true, false),
                rule(
                    "very_long_column_name_over_sixteen",
                    FieldType::StringBytes { min: 0, max: 16 },
                    true,
                    true,
                ),
            ],
        };
        let specs = [
            FlatColumnSpec {
                name: "id",
                kind: FlatColumnKind::Integer,
                not_null: true,
                needed: true,
            },
            FlatColumnSpec {
                name: "kind",
                kind: FlatColumnKind::Integer,
                not_null: true,
                needed: false,
            },
            FlatColumnSpec {
                name: "val",
                kind: FlatColumnKind::Integer,
                not_null: true,
                needed: true,
            },
            FlatColumnSpec {
                name: "active",
                kind: FlatColumnKind::Boolean,
                not_null: true,
                needed: false,
            },
            FlatColumnSpec {
                name: "very_long_column_name_over_sixteen",
                kind: FlatColumnKind::Text,
                not_null: false,
                needed: true,
            },
        ];
        let layout = FlatRowLayout::new(&schema, &specs).unwrap();
        let mut slots = [FlatScalar::Null; 5];
        let valid = br#"{"active":true,"id":42,"kind":-7,"val":999,"very_long_column_name_over_sixteen":"hi"}"#;
        assert!(layout.parse_into(valid, &mut slots));
        assert_eq!(slots[0], FlatScalar::Int(42));
        assert_eq!(slots[2], FlatScalar::Int(999));
        assert_eq!(slots[4], FlatScalar::Str("hi"));

        // Invalid unneeded fields must still be declined so full decoder rejects them.
        for bad in [
            br#"{"active":1,"id":42,"kind":7,"val":999,"very_long_column_name_over_sixteen":null}"#
                .as_slice(),
            br#"{"active":true,"id":42,"kind":-0,"val":999,"very_long_column_name_over_sixteen":null}"#,
            br#"{"active":true,"id":42,"kind":01,"val":999,"very_long_column_name_over_sixteen":null}"#,
            br#"{"active":true,"id":42,"kind":1.5,"val":999,"very_long_column_name_over_sixteen":null}"#,
            br#"{"active":true,"id":42,"kind":9223372036854775807,"val":999,"very_long_column_name_over_sixteen":null}"#,
            br#"{"active":true,"id":42,"kind":7,"val":999,"very_long_column_name_over_sixteen":"0123456789abcdefX"}"#,
            b"{\"active\":true,\"id\":42,\"kind\":7,\"val\":999,\"very_long_column_name_over_sixteen\":\"\xff\"}",
        ] {
            assert!(!layout.parse_into(bad, &mut slots));
        }

        // Nullable/optional schema initializes absent slots to Null.
        let opt_schema = CollectionSchema {
            fields: vec![
                rule("id", FieldType::Integer, true, false),
                rule("note", FieldType::String, false, true),
            ],
        };
        let opt_specs = [
            FlatColumnSpec {
                name: "id",
                kind: FlatColumnKind::Integer,
                not_null: true,
                needed: true,
            },
            FlatColumnSpec {
                name: "note",
                kind: FlatColumnKind::Text,
                not_null: false,
                needed: true,
            },
        ];
        let opt_layout = FlatRowLayout::new(&opt_schema, &opt_specs).unwrap();
        let mut opt_slots = [FlatScalar::Int(123); 2];
        assert!(opt_layout.parse_into(br#"{"id":5}"#, &mut opt_slots));
        assert_eq!(opt_slots, [FlatScalar::Int(5), FlatScalar::Null]);
    }
}
