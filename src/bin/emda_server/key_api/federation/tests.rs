use super::super::{Config, Grant, read_accounts};
use aws_lc_rs::rand::SystemRandom;
use aws_lc_rs::rsa::KeySize;
use aws_lc_rs::signature::{KeyPair as _, RSA_PKCS1_SHA256, RsaKeyPair};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD as BASE64URL};
use serde_json::{Value, json};
use std::fs;
use std::io::Write;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;

const NOW: u64 = 1_800_000_000;
const GRANT_EXPIRY: u64 = NOW + 3_600;

struct SigningKey {
    kid: &'static str,
    pair: RsaKeyPair,
}

impl SigningKey {
    fn new(kid: &'static str) -> Self {
        Self {
            kid,
            pair: RsaKeyPair::generate(KeySize::Rsa2048).unwrap(),
        }
    }

    fn jwk(&self) -> Value {
        let public_key = self.pair.public_key().as_ref();
        let mut der = public_key;
        let mut sequence = der_element(&mut der, 0x30);
        assert!(der.is_empty());
        let modulus = der_integer(&mut sequence);
        let exponent = der_integer(&mut sequence);
        assert!(sequence.is_empty());
        assert_eq!(exponent, [1, 0, 1]);
        json!({
            "kid": self.kid,
            "kty": "RSA",
            "alg": "RS256",
            "use": "sig",
            "n": BASE64URL.encode(modulus),
            "e": BASE64URL.encode(exponent),
        })
    }

    fn token(&self, id: &str) -> String {
        let header = json!({"typ":"at+jwt","alg":"RS256","kid":self.kid});
        let claims = json!({
            "iss": "https://issuer.example",
            "sub": "tenant-user",
            "client_id": "emda-web",
            "aud": "emda-management",
            "exp": NOW + 300,
            "iat": NOW,
            "jti": id,
        });
        let signed = format!(
            "{}.{}",
            BASE64URL.encode(header.to_string()),
            BASE64URL.encode(claims.to_string())
        );
        let mut signature = vec![0; self.pair.public_modulus_len()];
        self.pair
            .sign(
                &RSA_PKCS1_SHA256,
                &SystemRandom::new(),
                signed.as_bytes(),
                &mut signature,
            )
            .unwrap();
        format!("{signed}.{}", BASE64URL.encode(signature))
    }
}

fn der_element<'a>(input: &mut &'a [u8], tag: u8) -> &'a [u8] {
    assert!(input.len() >= 2);
    assert_eq!(input[0], tag);
    let first = input[1] as usize;
    let (length, offset) = if first & 0x80 == 0 {
        (first, 2)
    } else {
        let octets = first & 0x7f;
        assert!((1..=size_of::<usize>()).contains(&octets));
        assert!(input.len() >= 2 + octets);
        let length = input[2..2 + octets]
            .iter()
            .fold(0, |length, byte| (length << 8) | *byte as usize);
        (length, 2 + octets)
    };
    assert!(input.len() >= offset + length);
    let value = &input[offset..offset + length];
    *input = &input[offset + length..];
    value
}

fn der_integer<'a>(input: &mut &'a [u8]) -> &'a [u8] {
    let value = der_element(input, 0x02);
    assert!(!value.is_empty());
    value.strip_prefix(&[0]).unwrap_or(value)
}

fn publish(path: &Path, keys: &[&SigningKey]) {
    let mut staged = tempfile::NamedTempFile::new_in(path.parent().unwrap()).unwrap();
    let identities = json!({
        "accounts": [],
        "federation": {
            "issuer": "https://issuer.example",
            "audience": "emda-management",
            "max_token_lifetime_seconds": 600,
            "jwks": {"keys": keys.iter().map(|key| key.jwk()).collect::<Vec<_>>()},
            "subjects": [{
                "sub": "tenant-user",
                "client_id": "emda-web",
                "expires_unix_seconds": GRANT_EXPIRY,
                "projects": {"alpha": "manage_read"},
            }],
        },
    });
    staged
        .write_all(serde_json::to_string(&identities).unwrap().as_bytes())
        .unwrap();
    staged
        .as_file()
        .set_permissions(fs::Permissions::from_mode(0o600))
        .unwrap();
    staged.persist(path).unwrap();
}

fn authorize(
    config: &Config,
    identities: &Path,
    token: &str,
    project: &str,
) -> Result<(Grant, u64), &'static str> {
    let current = read_accounts(config, identities).map_err(|_| "unavailable")?;
    current
        .federation
        .as_ref()
        .unwrap()
        .authorize(token, project, NOW)
}

fn assert_manage_read(result: Result<(Grant, u64), &'static str>) {
    let (grant, expiry) = result.unwrap();
    assert!(matches!(grant, Grant::ManageRead));
    assert_eq!(expiry, NOW + 300);
}

fn assert_error(result: Result<(Grant, u64), &'static str>, expected: &'static str) {
    assert!(matches!(result, Err(error) if error == expected));
}

#[test]
fn rs256_rollover_overlaps_distinct_kids_and_rejects_retired_tokens() {
    let directory = tempfile::tempdir().unwrap();
    fs::set_permissions(directory.path(), fs::Permissions::from_mode(0o700)).unwrap();
    let identities = directory.path().join("accounts.json");
    let config: Config = serde_json::from_value(json!({
        "bind": "127.0.0.1:0",
        "data_root": directory.path(),
        "tls_cert": "cert.pem",
        "tls_key": "key.pem",
        "max_connections": 1,
        "timeout_ms": 1000,
        "projects": [
            {"id":"alpha","data_log_bytes":4096,"sql_log_bytes":4096,"max_live_keys_per_store":128,"max_in_flight":1},
            {"id":"beta","data_log_bytes":4096,"sql_log_bytes":4096,"max_live_keys_per_store":128,"max_in_flight":1},
        ],
    }))
    .unwrap();
    let old = SigningKey::new("issuer-2026-12-old");
    let new = SigningKey::new("issuer-2027-01-new");
    assert_ne!(old.jwk()["n"], new.jwk()["n"]);
    let old_token = old.token("old-token");
    let new_token = new.token("new-token");

    publish(&identities, &[&old]);
    assert_manage_read(authorize(&config, &identities, &old_token, "alpha"));
    assert_error(
        authorize(&config, &identities, &old_token, "beta"),
        "forbidden",
    );
    assert_error(
        authorize(&config, &identities, &new_token, "alpha"),
        "unauthorized",
    );

    publish(&identities, &[&old, &new]);
    assert_manage_read(authorize(&config, &identities, &old_token, "alpha"));
    assert_manage_read(authorize(&config, &identities, &new_token, "alpha"));
    assert_error(
        authorize(&config, &identities, &new_token, "beta"),
        "forbidden",
    );

    publish(&identities, &[&new]);
    assert_error(
        authorize(&config, &identities, &old_token, "alpha"),
        "unauthorized",
    );
    assert_manage_read(authorize(&config, &identities, &new_token, "alpha"));
}
