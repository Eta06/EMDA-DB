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

#[test]
fn put_entries_enforce_count_key_bytes_and_uniqueness() {
    let longest = "é".repeat(511) + "x";
    let entries: [(&str, &[u8]); 3] = [(&longest, &[0, 15, 255]), ("b", b""), ("a", b"z")];
    assert_eq!(
        serde_json::to_value(put_many_operation(&entries).unwrap()).unwrap(),
        json!({"op": "kv_put_many", "entries": [
            {"key": longest, "value_hex": "000fff"},
            {"key": "b", "value_hex": ""},
            {"key": "a", "value_hex": "7a"},
        ]})
    );

    let names: Vec<_> = (0..65).map(|i| format!("k{i}")).collect();
    let many: Vec<(&str, &[u8])> = names.iter().map(|k| (k.as_str(), &b"v"[..])).collect();
    assert_eq!(put_many_operation(&many[..64]).unwrap().entries.len(), 64);
    let too_long = "é".repeat(512);
    for bad in [
        &[][..],
        &many,
        &[("", b"v")],
        &[("k", b"v"), (&too_long, b"v")],
        &[("k", b"1"), ("other", b"2"), ("k", b"1")],
    ] {
        assert!(matches!(
            put_many_operation(bad),
            Err(Error::InvalidInput(_))
        ));
    }
}

#[test]
fn put_entries_share_one_exact_frame_limit() {
    let client = Client::new(
        ClientOptions {
            address: "127.0.0.1:1".parse().unwrap(),
            server_name: "localhost".into(),
            project: "app".into(),
            credential: "writer".into(),
            token: "00".repeat(32),
            timeout: Duration::from_secs(1),
        },
        RootCertStore::empty(),
    )
    .unwrap();
    let encode = |key: &str, size: usize| {
        let value = vec![0xab; size];
        let entries = [(key, value.as_slice()), ("b", b"")];
        let op = put_many_operation(&entries)?;
        client.encode_request(&op, None)
    };
    // Pad the key so the largest request is exactly one full frame.
    let spare = MAX_FRAME_BYTES + 4 - encode("a", 0).unwrap().len();
    let key = "a".repeat(1 + spare % 2);
    let size = spare / 2;
    assert_eq!(encode(&key, size).unwrap().len(), MAX_FRAME_BYTES + 4);
    assert!(matches!(encode(&key, size + 1), Err(Error::Limit)));
    assert!(matches!(
        encode(&format!("{key}x"), size),
        Err(Error::Limit)
    ));
    // Each value fits alone. Their sum is refused before encoding, and the
    // public call reports it without connecting.
    let half = vec![0; MAX_FRAME_BYTES / 4 + 1];
    assert!(matches!(
        client.kv_put_many(&[("a", &half), ("b", &half)]),
        Err(Error::Limit)
    ));
}

#[test]
fn put_acknowledgment_must_be_null() {
    assert!(expect_null(Value::Null).is_ok());
    for bad in [json!(true), json!([]), json!({}), json!(""), json!(0)] {
        assert!(matches!(expect_null(bad), Err(Error::ResponseUnknown(_))));
    }
}

#[test]
fn borrowed_put_entries_match_owned_wire_bytes_when_scratch_shrinks_and_grows() {
    #[derive(Serialize)]
    struct Owned {
        op: &'static str,
        entries: Vec<KvPutEntry>,
    }

    let sizes = [513, 0, 1, 511, 512, 15, 16, 17, 4096, 64];
    let data: Vec<_> = (0..64)
        .map(|i| {
            let value: Vec<_> = (0..=255u8)
                .cycle()
                .skip(i)
                .take(sizes[i % sizes.len()])
                .collect();
            (format!("猫/\"\\\0\n{i}"), value)
        })
        .collect();
    let entries: Vec<_> = data
        .iter()
        .map(|(k, v)| (k.as_str(), v.as_slice()))
        .collect();
    let expected = Owned {
        op: "kv_put_many",
        entries: entries
            .iter()
            .map(|&(key, value)| {
                let value_hex = value.iter().map(|b| format!("{b:02x}")).collect::<String>();
                assert_eq!(to_hex(value), value_hex);
                KvPutEntry {
                    key: key.to_owned(),
                    value_hex,
                }
            })
            .collect(),
    };
    let op = put_many_operation(&entries).unwrap();
    assert_eq!(
        serde_json::to_vec(&op).unwrap(),
        serde_json::to_vec(&expected).unwrap()
    );
}
