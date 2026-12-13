//! Canonical lowercase decoding for both sides of the TLS protocol.

pub(super) const CHUNK_BYTES: usize = 512;

pub(crate) fn from_hex(input: &str) -> Option<Vec<u8>> {
    if input.len() % 2 != 0 {
        return None;
    }
    // Keep the scalar path for values shorter than 16 decoded bytes.
    if input.len() < 32 {
        let mut bytes = Vec::with_capacity(input.len() / 2);
        for pair in input.as_bytes().chunks_exact(2) {
            bytes.push(decode_pair(pair)?);
        }
        return Some(bytes);
    }

    // Reduce invalid digits before shifting so either nibble rejects the
    // input. Bounded chunks let the compiler vectorize the loop while
    // limiting work after the first malformed pair.
    let mut bytes = vec![0; input.len() / 2];
    for (out, text) in bytes
        .chunks_mut(CHUNK_BYTES)
        .zip(input.as_bytes().chunks(CHUNK_BYTES * 2))
    {
        decode_chunk(out, text)?;
    }
    Some(bytes)
}

pub(super) fn decode_chunk(out: &mut [u8], text: &[u8]) -> Option<()> {
    debug_assert_eq!(text.len(), 2 * out.len());
    fn digit(byte: u8) -> u8 {
        match byte {
            b'0'..=b'9' => byte - b'0',
            b'a'..=b'f' => byte - b'a' + 10,
            _ => u8::MAX,
        }
    }

    let mut invalid = 0;
    for (byte, pair) in out.iter_mut().zip(text.chunks_exact(2)) {
        let high = digit(pair[0]);
        let low = digit(pair[1]);
        invalid |= high | low;
        *byte = (high << 4) | low;
    }
    if invalid == u8::MAX {
        return None;
    }
    Some(())
}

pub(super) fn decode_pair(pair: &[u8]) -> Option<u8> {
    // Only lowercase ASCII is canonical. The sentinel survives the OR
    // before shifting, even when the invalid digit is the high nibble.
    const DIGITS: [u8; 256] = {
        let mut digits = [u8::MAX; 256];
        let mut i = 0;
        while i < 16 {
            let c = if i < 10 { b'0' + i } else { b'a' + (i - 10) };
            digits[c as usize] = i;
            i += 1;
        }
        digits
    };
    let high = DIGITS[usize::from(pair[0])];
    let low = DIGITS[usize::from(pair[1])];
    ((high | low) != u8::MAX).then_some((high << 4) | low)
}
