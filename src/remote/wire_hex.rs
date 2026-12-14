//! Canonical lowercase hex for both sides of the TLS protocol.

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
    // For a valid digit the other range wraps out of reach or starts
    // above 9. The smaller distance gives the nibble after adding 10
    // to the letter offset. Independently, at least one excess is zero
    // exactly inside the two permitted ranges. Check both before shifting.
    fn digit(byte: u8) -> (u8, u8) {
        let number = byte.wrapping_sub(b'0');
        let letter = byte.wrapping_sub(b'a');
        let value = number.min(letter.saturating_add(10));
        (
            value,
            number.saturating_sub(9).min(letter.saturating_sub(5)),
        )
    }
    let mut invalid = 0;
    for (byte, pair) in out.iter_mut().zip(text.chunks_exact(2)) {
        let (hi, high_excess) = digit(pair[0]);
        let (lo, low_excess) = digit(pair[1]);
        invalid |= high_excess | low_excess;
        *byte = (hi << 4) | lo;
    }
    if invalid != 0 {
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

#[test]
fn chunk_matches_canonical_pairs_for_every_byte_combination() {
    // Exercise the vectorized body and the final scalar pair together.
    let mut text = [b'0'; 34];
    for pair in 0..=u16::MAX {
        let digits = pair.to_be_bytes();
        let expected = decode_pair(&digits);
        for pos in [0, 16] {
            text[2 * pos..2 * pos + 2].copy_from_slice(&digits);
            let mut output = [0; 17];
            let actual = decode_chunk(&mut output, &text).map(|()| output[pos]);
            assert_eq!(actual, expected, "pair {digits:?} at {pos}");
            text[2 * pos..2 * pos + 2].fill(b'0');
        }
    }
}

pub(super) fn encode_hex(input: &[u8], out: &mut [u8]) {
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
