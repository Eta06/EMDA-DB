use super::tests::request;
use super::*;

const ALL_FAILURES: &[(Failure, &str)] = &[
    (Failure::InvalidRequest, "invalid_request"),
    (Failure::UnsupportedVersion, "unsupported_version"),
    (Failure::Unauthorized, "unauthorized"),
    (Failure::Forbidden, "forbidden"),
    (Failure::Busy, "busy"),
    (Failure::RateLimited, "rate_limited"),
    (Failure::Unavailable, "unavailable"),
    (Failure::Limit, "limit"),
    (Failure::Timeout, "timeout"),
    (Failure::Conflict, "conflict"),
    (Failure::OutcomeUnknown, "outcome_unknown"),
    (Failure::NotFound, "not_found"),
    (Failure::InvalidOperation, "invalid_operation"),
    (Failure::WrongShard, "wrong_shard"),
    (Failure::WriteFrozen, "write_frozen"),
    (Failure::Internal, "internal"),
];

fn failure_from_code(code: &str) -> Failure {
    ALL_FAILURES
        .iter()
        .find_map(|&(failure, name)| (name == code).then_some(failure))
        .unwrap_or_else(|| panic!("unexpected failure code: {code}"))
}

fn decode_frame(frame: &[u8]) -> Vec<u8> {
    let mut cursor = io::Cursor::new(frame);
    let body = read_frame(&mut cursor)
        .expect("valid frame IO")
        .expect("frame within limit");
    assert_eq!(cursor.position() as usize, frame.len());
    assert_eq!(
        u32::from_be_bytes(frame[..4].try_into().unwrap()) as usize,
        body.len()
    );
    body
}

fn assert_rejection_frame(rejection: &Value) {
    assert_eq!(rejection["ok"], json!(false));
    let code = rejection["error"]
        .as_str()
        .expect("rejection error must be string");
    let failure = failure_from_code(code);
    let frame = response_frame(Err(failure)).unwrap();
    let body = decode_frame(&frame);
    assert_eq!(
        body,
        format!(r#"{{"error":"{code}","ok":false}}"#).into_bytes()
    );
    assert_eq!(serde_json::from_slice::<Value>(&body).unwrap(), *rejection);
}

#[test]
fn wire_v07_and_v08_fixtures_parse_and_frame_with_historical_semantics() {
    use std::collections::BTreeSet;

    let fixtures = [
        (
            "v0.7.0",
            "aad4bbdd7c3c544437975aa98c326b8f0464f9bc",
            include_str!("../../../../scripts/tests/fixtures/sdk_wire_v07.json"),
        ),
        (
            "v0.8.0",
            "09d5af8ed21d9321fe5eb7a0a1f674ba11cda18b",
            include_str!("../../../../scripts/tests/fixtures/sdk_wire_v08.json"),
        ),
        (
            "post-v0.9",
            "e6d9ba1536d86165a46679082a76e72ac02a2543",
            include_str!("../../../../scripts/tests/fixtures/sdk_wire_rc.json"),
        ),
    ];

    let mut seen_ops = BTreeSet::new();

    for (expected_release, expected_commit, raw) in fixtures {
        let fixture: Value = serde_json::from_str(raw).expect("valid fixture JSON");
        assert_eq!(fixture["release"], json!(expected_release));
        let commit = fixture["commit"].as_str().expect("commit string");
        assert_eq!(commit, expected_commit);

        let exchanges = fixture["exchanges"].as_array().expect("exchanges array");
        assert!(!exchanges.is_empty());

        for exchange in exchanges {
            let req_value = &exchange["request"];
            let reply_value = &exchange["reply"];

            let req_bytes = serde_json::to_vec(req_value).unwrap();
            let mut framed = Vec::new();
            write_frame(&mut framed, &req_bytes).unwrap();
            assert_eq!(decode_frame(&framed), req_bytes);

            let parsed = parse_request(&req_bytes).expect("fixture request must parse");
            assert_eq!(parsed.version, VERSION);
            assert_eq!(parsed.project, "app");
            assert_eq!(parsed.credential, "operator");
            assert!(from_hex_array::<32>(&parsed.token).is_some());
            assert_eq!(
                parsed.kv_layout.as_deref(),
                req_value.get("kv_layout").and_then(Value::as_str)
            );

            let op_name = match &parsed.operation {
                Operation::ProjectPing => {
                    assert_eq!(reply_value["result"], json!({"authenticated": true}));
                    "project_ping"
                }
                Operation::ProjectStatus => {
                    assert_eq!(reply_value["result"]["storage"], json!("open"));
                    "project_status"
                }
                Operation::ProjectWake => {
                    assert_eq!(reply_value["result"], json!({"storage": "open"}));
                    "project_wake"
                }
                Operation::ProjectUsage => {
                    assert!(reply_value["result"]["data"].is_object());
                    assert!(reply_value["result"]["sql"].is_object());
                    assert!(reply_value["result"]["economy_data"].is_object());
                    "project_usage"
                }
                Operation::EconomyReclaim { grant_bytes } => {
                    assert_eq!(*grant_bytes, 1_048_576);
                    assert!(reply_value["result"]["live_keys"].is_u64());
                    "economy_reclaim"
                }
                Operation::KvKeys {
                    prefix,
                    after,
                    limit,
                } => {
                    assert_eq!(prefix, "old/");
                    assert_eq!(after.as_deref(), None);
                    assert_eq!(*limit, 64);
                    "kv_keys"
                }
                Operation::KvGetMany { keys } => {
                    assert_eq!(expected_release, "post-v0.9");
                    assert!((1..=64).contains(&keys.len()));
                    let result_items = reply_value["result"]
                        .as_array()
                        .expect("kv_get_many reply must be array");
                    assert_eq!(result_items.len(), keys.len());
                    let decoded: Vec<Option<Vec<u8>>> = result_items
                        .iter()
                        .map(|item| match item {
                            Value::Null => None,
                            Value::String(hex) => {
                                Some(from_hex(hex).expect("canonical lowercase hex"))
                            }
                            other => panic!("unexpected kv_get_many result item: {other}"),
                        })
                        .collect();
                    let batch_frame = project_frame(batch_reply(&decoded)).unwrap();
                    let json_frame = response_frame(Ok(reply_value["result"].clone())).unwrap();
                    assert_eq!(batch_frame, json_frame);
                    "kv_get_many"
                }
                Operation::KvGet { key } => {
                    assert_eq!(key, "old/🐈");
                    "kv_get"
                }
                Operation::KvPut { key, value_hex } => {
                    assert_eq!(key, "old/🐈");
                    assert_eq!(from_hex(value_hex), Some(vec![0x00, 0xff]));
                    "kv_put"
                }
                Operation::KvPutMany { entries } => {
                    assert!(valid_put_many(entries));
                    assert!(
                        entries
                            .iter()
                            .all(|entry| from_hex(&entry.value_hex).is_some())
                    );
                    assert_eq!(reply_value["result"], Value::Null);
                    "kv_put_many"
                }
                Operation::KvDelete { key } => {
                    assert_eq!(key, "old/🐈");
                    "kv_delete"
                }
                Operation::KvComparePut {
                    key,
                    expected_sha256,
                    value_hex,
                } => {
                    assert_eq!(key, "old/🐈");
                    assert!(
                        expected_sha256 == "missing"
                            || from_hex_array::<32>(expected_sha256).is_some()
                    );
                    assert!(from_hex(value_hex).is_some());
                    "kv_compare_put"
                }
                Operation::KvCompareDelete {
                    key,
                    expected_sha256,
                } => {
                    assert_eq!(key, "old/🐈");
                    assert!(from_hex_array::<32>(expected_sha256).is_some());
                    "kv_compare_delete"
                }
                Operation::DocumentCreate { collection, schema } => {
                    assert_eq!(collection, "items");
                    assert!(schema.fields.is_empty());
                    "document_create"
                }
                Operation::DocumentGet { collection, id } => {
                    assert_eq!(collection, "items");
                    assert_eq!(id, "1");
                    "document_get"
                }
                Operation::DocumentInsert {
                    collection,
                    id,
                    document,
                } => {
                    assert_eq!(collection, "items");
                    assert_eq!(id, "1");
                    assert_eq!(document, &json!({"label": "before"}));
                    "document_insert"
                }
                Operation::DocumentReplace {
                    collection,
                    id,
                    document,
                } => {
                    assert_eq!(collection, "items");
                    assert_eq!(id, "1");
                    assert_eq!(document, &json!({"label": "after"}));
                    "document_replace"
                }
                Operation::DocumentDelete { collection, id } => {
                    assert_eq!(collection, "items");
                    assert_eq!(id, "1");
                    "document_delete"
                }
                Operation::Sql { statement, params } => {
                    assert!(!statement.is_empty());
                    let expected_params = req_value["operation"]
                        .get("params")
                        .and_then(Value::as_array)
                        .map_or(0, Vec::len);
                    assert_eq!(params.len(), expected_params);
                    for param in params {
                        sql_value(param.clone()).expect("scalar SQL param");
                    }
                    if expected_params > 0 {
                        assert_eq!(
                            sql_result(SqlOutcome::Inserted { rows: 1 }).unwrap(),
                            reply_value["result"]
                        );
                    } else {
                        assert_eq!(
                            sql_result(SqlOutcome::TableCreated).unwrap(),
                            reply_value["result"]
                        );
                    }
                    "sql"
                }
                Operation::SqlRead { statement, params } => {
                    assert_eq!(statement, "SELECT label FROM items WHERE id = ?");
                    assert_eq!(params, &vec![json!(1)]);
                    assert_eq!(sql_value(params[0].clone()).unwrap(), SqlValue::Integer(1));
                    assert_eq!(
                        sql_result(SqlOutcome::Rows {
                            columns: vec!["label".into()],
                            rows: vec![vec![SqlValue::Text("after".into())]],
                        })
                        .unwrap(),
                        reply_value["result"]
                    );
                    "sql_read"
                }
            };
            seen_ops.insert(op_name);

            // Round-trip serialization preserves historical field names and defaults.
            let mut expected_roundtrip = req_value.clone();
            let obj = expected_roundtrip.as_object_mut().unwrap();
            obj.entry("kv_layout").or_insert(Value::Null);
            if matches!(op_name, "sql" | "sql_read") {
                obj["operation"]
                    .as_object_mut()
                    .unwrap()
                    .entry("params")
                    .or_insert_with(|| json!([]));
            }
            assert_eq!(serde_json::to_value(&parsed).unwrap(), expected_roundtrip);

            assert_eq!(reply_value["ok"], json!(true));
            let result = reply_value
                .get("result")
                .expect("success reply must contain result");
            let frame = response_frame(Ok(result.clone())).unwrap();
            let body = decode_frame(&frame);
            assert!(body.starts_with(br#"{"ok":true,"result":"#));
            assert_eq!(
                serde_json::from_slice::<Value>(&body).unwrap(),
                *reply_value
            );
            if result.is_null() {
                assert_eq!(body, br#"{"ok":true,"result":null}"#);
            } else if op_name == "kv_get" {
                assert_eq!(body, br#"{"ok":true,"result":"00ff"}"#);
            } else if op_name == "project_wake" {
                assert_eq!(body, br#"{"ok":true,"result":{"storage":"open"}}"#);
            }
        }

        assert_rejection_frame(&fixture["rejection"]);
        if let Some(rejections) = fixture.get("rejections").and_then(Value::as_array) {
            assert!(!rejections.is_empty());
            for rejection in rejections {
                assert_rejection_frame(rejection);
            }
        }
    }

    assert_eq!(
        seen_ops.len(),
        20,
        "v07 + v08 + rc fixtures cover every Operation"
    );
}

#[test]
fn wire_historical_rejections_and_frame_semantics() {
    // Unknown operation maps to InvalidRequest, matching v0.7.0 server semantics.
    assert_eq!(
        request(r#"{"op":"future_operation"}"#).err(),
        Some(Failure::InvalidRequest)
    );
    // Unknown top-level or operation fields are denied.
    for extra_top in [
        br#"{"version":1,"project":"p","credential":"c","token":"t","extra":1,"operation":{"op":"project_status"}}"#.as_slice(),
        br#"{"version":1,"project":"p","credential":"c","token":"t","extra":1,"operation":{"op":"project_wake"}}"#.as_slice(),
        br#"{"version":1,"project":"p","credential":"c","token":"t","extra":1,"operation":{"op":"kv_get_many","keys":["k"]}}"#.as_slice(),
    ] {
        assert_eq!(
            parse_request(extra_top).err(),
            Some(Failure::InvalidRequest)
        );
    }
    for bad_op in [
        r#"{"op":"kv_get_many"}"#,
        r#"{"op":"kv_get_many","keys":[]}"#,
        r#"{"op":"kv_get_many","keys":"k"}"#,
        r#"{"op":"kv_get_many","keys":["k",null]}"#,
        r#"{"op":"kv_get_many","keys":[""]}"#,
        r#"{"op":"kv_get_many","keys":["k"],"extra":true}"#,
        r#"{"op":"kv_compare_put","key":"k","expected_sha256":"missing","value_hex":"00","extra":true}"#,
        r#"{"op":"kv_compare_put","key":"k","value_hex":"00"}"#,
        r#"{"op":"kv_compare_delete","key":"k"}"#,
        r#"{"op":"kv_compare_delete","key":"k","expected_sha256":"00","value_hex":"00"}"#,
        r#"{"op":"economy_reclaim"}"#,
        r#"{"op":"economy_reclaim","grant_bytes":-1}"#,
        r#"{"op":"economy_reclaim","grant_bytes":0,"extra":1}"#,
        r#"{"op":"sql","params":[1]}"#,
        r#"{"op":"sql","statement":"SELECT 1","extra":1}"#,
    ] {
        assert_eq!(
            request(bad_op).err(),
            Some(Failure::InvalidRequest),
            "bad op: {bad_op}"
        );
    }

    // kv_get_many key count (1..=64) and UTF-8 byte length (1..=1023) boundaries.
    let max_key = format!("{}x", "é".repeat(511));
    assert_eq!(max_key.len(), 1023);
    assert!(request(&json!({"op": "kv_get_many", "keys": vec!["k"; 64]}).to_string()).is_ok());
    assert!(request(&json!({"op": "kv_get_many", "keys": [&max_key]}).to_string()).is_ok());
    assert_eq!(
        request(&json!({"op": "kv_get_many", "keys": vec!["k"; 65]}).to_string()).err(),
        Some(Failure::InvalidRequest)
    );
    assert_eq!(
        request(&json!({"op": "kv_get_many", "keys": [format!("{max_key}y")]}).to_string()).err(),
        Some(Failure::InvalidRequest)
    );

    // Frame length boundaries fail closed with Limit.
    for bad_len in [0u32, (MAX_FRAME as u32) + 1] {
        let header = bad_len.to_be_bytes();
        let mut cursor = io::Cursor::new(&header[..]);
        assert_eq!(read_frame(&mut cursor).unwrap(), Err(Failure::Limit));
    }

    // Every Failure variant frames with canonical {"error":...,"ok":false}.
    for &(failure, code) in ALL_FAILURES {
        assert_eq!(failure.code(), code);
        assert_rejection_frame(&json!({"error": code, "ok": false}));
    }

    // SQL scalar decoding and outcome encoding preserve historical shapes.
    assert_eq!(sql_value(Value::Null).unwrap(), SqlValue::Null);
    assert_eq!(sql_value(json!(false)).unwrap(), SqlValue::Boolean(false));
    assert_eq!(sql_value(json!(-42)).unwrap(), SqlValue::Integer(-42));
    assert_eq!(sql_value(json!(2.5)).unwrap(), SqlValue::Real(2.5));
    assert_eq!(sql_value(json!("ok")).unwrap(), SqlValue::Text("ok".into()));
    for bad_val in [json!((i64::MAX as u64) + 1), json!([]), json!({})] {
        assert_eq!(sql_value(bad_val).err(), Some(Failure::InvalidRequest));
    }

    for (outcome, expected) in [
        (
            SqlOutcome::Rows {
                columns: ["a", "b", "c", "d", "e"].map(String::from).to_vec(),
                rows: vec![vec![
                    SqlValue::Null,
                    SqlValue::Boolean(true),
                    SqlValue::Integer(7),
                    SqlValue::Real(1.5),
                    SqlValue::Text("x".into()),
                ]],
            },
            json!({"columns": ["a", "b", "c", "d", "e"], "rows": [[null, true, 7, 1.5, "x"]]}),
        ),
        (
            SqlOutcome::Inserted { rows: 2 },
            json!({"status": "inserted", "rows": 2}),
        ),
        (
            SqlOutcome::Updated { rows: 3 },
            json!({"status": "updated", "rows": 3}),
        ),
        (
            SqlOutcome::Deleted { rows: 4 },
            json!({"status": "deleted", "rows": 4}),
        ),
        (SqlOutcome::TableCreated, json!({"status": "table_created"})),
        (SqlOutcome::IndexCreated, json!({"status": "index_created"})),
        (SqlOutcome::IndexDropped, json!({"status": "index_dropped"})),
        (SqlOutcome::TableDropped, json!({"status": "table_dropped"})),
        (SqlOutcome::TableAltered, json!({"status": "table_altered"})),
    ] {
        assert_eq!(sql_result(outcome).unwrap(), expected);
    }
}

#[test]
fn put_many_requests_have_a_strict_bounded_shape() {
    let entry = |key: &str| json!({"key": key, "value_hex": "00ff"});
    let wire = |entries: &[Value]| json!({"op": "kv_put_many", "entries": entries}).to_string();

    // Order, empty values and escapes survive. Duplicate keys parse and are
    // then refused by valid_put_many.
    let sent = json!([
        {"key": "é\"\n", "value_hex": ""},
        {"value_hex": "00ff", "key": "a"},
    ]);
    let parsed = request(&wire(sent.as_array().unwrap())).unwrap();
    assert_eq!(
        serde_json::to_value(&parsed.operation).unwrap(),
        json!({"op": "kv_put_many", "entries": sent})
    );

    let max_key = format!("{}x", "é".repeat(511));
    let full: Vec<_> = (0..65).map(|i| entry(&format!("k{i}"))).collect();
    for good in [&full[..1], &full[..64], &[entry(&max_key)]] {
        assert!(request(&wire(good)).is_ok());
    }
    for bad in [
        &[][..],
        &full,
        &[entry("")],
        &[entry("k"), entry(&format!("{max_key}y"))],
    ] {
        assert_eq!(request(&wire(bad)).err(), Some(Failure::InvalidRequest));
    }

    for entries in [
        r#"null"#,
        r#"{}"#,
        r#""k""#,
        r#"[null]"#,
        r#"["k"]"#,
        r#"[["k","00"]]"#,
        r#"[{"key":"k"}]"#,
        r#"[{"value_hex":"00"}]"#,
        r#"[{"key":1,"value_hex":"00"}]"#,
        r#"[{"key":"k","value_hex":null}]"#,
        r#"[{"key":"k","value_hex":[0]}]"#,
        r#"[{"key":"k","value_hex":"00","extra":1}]"#,
        r#"[{"key":"k","key":"j","value_hex":"00"}]"#,
        r#"[{"key":"k","value_hex":"00"},0]"#,
    ] {
        let op = format!(r#"{{"op":"kv_put_many","entries":{entries}}}"#);
        assert_eq!(request(&op).err(), Some(Failure::InvalidRequest), "{op}");
    }
    for op in [
        r#"{"op":"kv_put_many"}"#,
        r#"{"op":"kv_put_many","entries":[{"key":"k","value_hex":"00"}],"extra":1}"#,
        r#"{"op":"kv_put_many","entries":[{"key":"k","value_hex":"00"}],"entries":[]}"#,
        r#"["kv_put_many",[{"key":"k","value_hex":"00"}]]"#,
    ] {
        assert_eq!(request(op).err(), Some(Failure::InvalidRequest), "{op}");
    }
}

#[test]
fn put_many_list_is_bounded_while_streaming_and_under_escaped_names() {
    // The bound fires at entry 65, so a syntax error after it is never read.
    let entry = r#"{"key":"k","value_hex":""},"#;
    let check = |text: &str| {
        check_entries(&mut serde_json::Deserializer::from_str(text))
            .unwrap_err()
            .to_string()
    };
    assert!(check(&format!("[{}!", entry.repeat(65))).starts_with("invalid KV entry list"));
    assert!(!check(&format!("[{}!", entry.repeat(64))).starts_with("invalid KV entry list"));

    let list = entry.repeat(5000);
    let op = format!(
        r#"{{"\u0065ntries":[{}],"op":"kv_put_many"}}"#,
        list.trim_end_matches(',')
    );
    assert_eq!(request(&op).err(), Some(Failure::InvalidRequest));
}

#[test]
fn put_many_validation_covers_count_key_bytes_and_uniqueness_only() {
    let list = |keys: &[&str]| -> Vec<KvPutEntry> {
        keys.iter()
            .map(|key| KvPutEntry {
                key: (*key).into(),
                value_hex: "not hex".into(),
            })
            .collect()
    };
    let names: Vec<_> = (0..65).map(|i| format!("k{i}")).collect();
    let names: Vec<_> = names.iter().map(String::as_str).collect();
    let longest = format!("{}x", "é".repeat(511));
    for good in [&names[..1], &names[..64], &[&longest, "a", "A"]] {
        assert!(valid_put_many(&list(good)));
    }
    let too_long = "é".repeat(512);
    for bad in [&[][..], &names, &[""], &["a", &too_long], &["a", "b", "a"]] {
        assert!(!valid_put_many(&list(bad)));
    }
}

#[test]
fn sql_rows_move_text_and_preserve_the_bounded_wire_frame() {
    let name = String::from("名\"");
    let text = "çığ\n\0🐈".repeat(32);
    let expected = json!({
        "columns": [name, "n", "f"],
        "rows": [[text, i64::MIN, -0.0], ["", i64::MAX, null]],
    });
    let name_ptr = name.as_ptr();
    let text_ptr = text.as_ptr();
    let result = sql_result(SqlOutcome::Rows {
        columns: vec![name, "n".into(), "f".into()],
        rows: vec![
            vec![
                SqlValue::Text(text),
                SqlValue::Integer(i64::MIN),
                SqlValue::Real(-0.0),
            ],
            vec![
                SqlValue::Text(String::new()),
                SqlValue::Integer(i64::MAX),
                SqlValue::Null,
            ],
        ],
    })
    .unwrap();
    assert_eq!(result["columns"][0].as_str().unwrap().as_ptr(), name_ptr);
    assert_eq!(result["rows"][0][0].as_str().unwrap().as_ptr(), text_ptr);
    assert_eq!(
        response_frame(Ok(result)).unwrap(),
        response_frame(Ok(expected)).unwrap()
    );

    let frame = |n| {
        response_frame(sql_result(SqlOutcome::Rows {
            columns: vec!["a".into()],
            rows: vec![vec![SqlValue::Text("x".repeat(n))]],
        }))
        .unwrap()
    };
    let available = MAX_FRAME + 4 - frame(0).len();
    assert_eq!(frame(available).len(), MAX_FRAME + 4);
    assert_eq!(
        frame(available + 1),
        response_frame(Err(Failure::Limit)).unwrap()
    );
}

#[test]
fn streamed_atomic_batches_match_the_general_parser() {
    fn compare(body: &[u8]) {
        let encode = |r: Request| serde_json::to_vec(&r).unwrap();
        let reference = parse_with_array_check(body).map(encode);
        assert_eq!(parse_request(body).map(encode), reference);
        if let Some(direct) = parse_put_many(body) {
            assert_eq!(Ok(encode(direct)), reference);
        }
    }

    let wrap = |op: &str| {
        format!(
            r#"{{"version":1,"project":"p","token":"t","credential":"c","kv_layout":null,"operation":{op}}}"#
        )
    };
    let op = r#"{"op":"kv_put_many","entries":[{"key":"é\u0000","value_hex":""},{"value_hex":"00ff","key":"second"}]}"#;
    let body = wrap(op);
    assert!(parse_put_many(body.as_bytes()).is_some());
    compare(body.as_bytes());
    for length in 0..body.len() {
        compare(&body.as_bytes()[..length]);
    }
    for i in 0..body.len() {
        let mut bytes = body.as_bytes().to_vec();
        for replacement in [b'[', b']', b'0', b' ', b'"', b'\\', 0, 255] {
            bytes[i] = replacement;
            compare(&bytes);
        }
    }
    // Check tag, positional-shape and duplicate handling independently
    // of the SDK spelling hint. Unknown params can carry a distinct Limit.
    for text in [
        wrap(&op.replace("kv_put_many", "project_wake")),
        wrap(&op.replace("kv_put_many", "kv_get_many")),
        wrap(&op.replace("kv_put_many", r#"kv_put_\u006dany"#)),
        wrap(&op.replace("second", "é\\u0000")),
        wrap(&op.replace("00ff", "A0")),
        wrap(&op.replace("00ff", &"ff".repeat(128_000))),
        wrap(&op.replace("second", &"x".repeat(1024))),
        wrap(&op.replace(r#""op":"#, r#""op":"kv_put_many","op":"#)),
        wrap(&op.replace(r#""entries":"#, r#""entries":[],"entries":"#)),
        wrap(r#"["kv_put_many",[{"key":"k","value_hex":"00"}]]"#),
        wrap(r#"{"op":"kv_put_many","entries":[["k","00"]]}"#),
        wrap(&format!(
            r#"{},"params":[{}]}}"#,
            &op[..op.len() - 1],
            vec!["0"; 257].join(",")
        )),
        body.replace(r#""token":"t""#, r#""token":"t","token":"t""#),
        body.replace(r#""project":"p""#, r#""project":"p[""#),
        body.replace("null", r#""layout""#),
        format!("{body}{{}}"),
    ] {
        compare(text.as_bytes());
    }
}
