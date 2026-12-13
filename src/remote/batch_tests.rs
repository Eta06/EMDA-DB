use super::*;
use serde_json::json;

#[test]
fn batch_keys_use_utf8_byte_limits_and_preserve_input_order() {
    let longest = "é".repeat(511) + "x";
    let keys = [longest.as_str(); 64];
    let encoded = serde_json::to_value(many_operation(&keys).unwrap()).unwrap();
    assert_eq!(encoded, json!({"op":"kv_get_many","keys":keys.as_slice()}));
    let too_long = "é".repeat(512);
    for bad in [&[][..], &[""], &["k", &too_long], &["k"; 65]] {
        assert!(matches!(many_operation(bad), Err(Error::InvalidInput(_))));
    }
}

#[test]
fn batch_values_preserve_missing_empty_and_binary_at_decoder_boundaries() {
    for size in [0, 1, 15, 16, 17, 511, 512, 513, 32512] {
        let bytes: Vec<_> = (0..=255u8).cycle().take(size).collect();
        let hex = bytes.iter().map(|b| format!("{b:02x}")).collect::<String>();
        let result = decode_many(json!([hex, null, "", hex, hex, hex]), 6).unwrap();
        let v = Some(bytes);
        assert_eq!(
            result,
            [v.clone(), None, Some(vec![]), v.clone(), v.clone(), v]
        );
    }
}

#[test]
fn malformed_batches_are_unknown_even_after_a_valid_value() {
    for bad in [
        json!(null),
        json!("ff"),
        json!([]),
        json!([null]),
        json!([null, null, null]),
        json!([null, 1]),
        json!(["", "FF"]),
        json!(["a", null]),
        json!(["ff ", null]),
        json!(["ff".repeat(127 * 1024), "00"]),
        json!(["00", "é"]),
        json!(["00", false]),
    ] {
        assert!(matches!(
            decode_many(bad, 2),
            Err(Error::ResponseUnknown(_))
        ));
    }
    for i in [0, 1, 30, 31, 1022, 1023, 1024, 1025, 2047] {
        let mut hex = "ff".repeat(1024);
        hex.replace_range(i..=i, "F");
        assert!(matches!(
            decode_many(json!(["ff", hex]), 2),
            Err(Error::ResponseUnknown(_))
        ));
    }
}
