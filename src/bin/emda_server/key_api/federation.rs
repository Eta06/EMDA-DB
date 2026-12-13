use super::{Config, Grant, config_error};
use aws_lc_rs::signature::{RSA_PKCS1_2048_8192_SHA256, RsaPublicKeyComponents};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD as BASE64URL};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::io;

#[cfg(test)]
#[path = "federation/tests.rs"]
mod tests;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Federation {
    issuer: String,
    audience: String,
    max_token_lifetime_seconds: u64,
    jwks: KeySet,
    subjects: Vec<SubjectGrant>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct KeySet {
    keys: Vec<RsaKey>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct RsaKey {
    kid: String,
    kty: String,
    alg: String,
    #[serde(rename = "use", skip_serializing_if = "Option::is_none")]
    usage: Option<String>,
    n: String,
    e: String,
}

impl RsaKey {
    fn components(&self) -> Option<RsaPublicKeyComponents<Vec<u8>>> {
        let n = BASE64URL.decode(&self.n).ok()?;
        let e = BASE64URL.decode(&self.e).ok()?;
        if !(256..=1024).contains(&n.len()) || n.first() == Some(&0) || e.as_slice() != [1, 0, 1] {
            return None;
        }
        Some(RsaPublicKeyComponents { n, e })
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct SubjectGrant {
    sub: String,
    client_id: String,
    expires_unix_seconds: u64,
    projects: HashMap<String, Grant>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Header {
    typ: String,
    alg: String,
    kid: String,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Audience {
    One(String),
    Many(Vec<String>),
}

impl Audience {
    fn matches(&self, expected: &str) -> bool {
        match self {
            Self::One(value) => value == expected,
            Self::Many(values) => values.iter().any(|value| value == expected),
        }
    }
}

#[derive(Deserialize)]
struct Claims {
    iss: String,
    sub: String,
    client_id: String,
    aud: Audience,
    exp: u64,
    iat: u64,
    jti: String,
    nbf: Option<u64>,
}

fn valid_identifier(value: &str) -> bool {
    (1..=512).contains(&value.len()) && !value.chars().any(char::is_control)
}

impl Federation {
    pub(super) fn subjects(&self) -> &[SubjectGrant] {
        &self.subjects
    }

    pub(super) fn grant(&mut self, grant: SubjectGrant, now: u64) -> io::Result<()> {
        if grant.expires_unix_seconds <= now {
            return Err(config_error(
                "federated management grant must expire in the future",
            ));
        }
        if let Some(existing) = self
            .subjects
            .iter_mut()
            .find(|subject| subject.sub == grant.sub && subject.client_id == grant.client_id)
        {
            *existing = grant;
        } else {
            self.subjects.push(grant);
        }
        Ok(())
    }

    pub(super) fn revoke(&mut self, sub: &str, client_id: &str) -> io::Result<()> {
        let position = self
            .subjects
            .iter()
            .position(|subject| subject.sub == sub && subject.client_id == client_id)
            .ok_or_else(|| config_error("federated management grant does not exist"))?;
        self.subjects.remove(position);
        Ok(())
    }

    pub(super) fn validate(&self, config: &Config) -> io::Result<()> {
        let valid_issuer = self.issuer.starts_with("https://")
            && self.issuer.len() > "https://".len()
            && !self.issuer.contains(['?', '#'])
            && !self.issuer.chars().any(char::is_whitespace);
        if !valid_issuer
            || !valid_identifier(&self.issuer)
            || !valid_identifier(&self.audience)
            || !(1..=3600).contains(&self.max_token_lifetime_seconds)
            || !(1..=32).contains(&self.jwks.keys.len())
            || self.subjects.len() > 128
        {
            return Err(config_error("invalid management federation configuration"));
        }
        let mut key_ids = HashSet::new();
        for key in &self.jwks.keys {
            if !valid_identifier(&key.kid)
                || !key_ids.insert(&key.kid)
                || key.kty != "RSA"
                || key.alg != "RS256"
                || key.usage.as_deref().is_some_and(|usage| usage != "sig")
                || key.components().is_none()
            {
                return Err(config_error("invalid management federation signing key"));
            }
        }
        let mut subjects = HashSet::new();
        for account in &self.subjects {
            if !valid_identifier(&account.sub)
                || !valid_identifier(&account.client_id)
                || !subjects.insert((&account.sub, &account.client_id))
                || account.expires_unix_seconds == 0
                || account.projects.len() > 128
                || !account
                    .projects
                    .keys()
                    .all(|id| config.projects.iter().any(|project| project.id == *id))
            {
                return Err(config_error("invalid management federation grant"));
            }
        }
        Ok(())
    }

    pub(super) fn authorize(
        &self,
        token: &str,
        project: &str,
        now: u64,
    ) -> Result<(Grant, u64), &'static str> {
        let claims = self.verified_claims(token, now).ok_or("unauthorized")?;
        let account = self
            .subjects
            .iter()
            .find(|account| account.sub == claims.sub && account.client_id == claims.client_id)
            .filter(|account| now < account.expires_unix_seconds)
            .ok_or("unauthorized")?;
        let grant = *account.projects.get(project).ok_or("forbidden")?;
        Ok((grant, claims.exp.min(account.expires_unix_seconds)))
    }

    fn verified_claims(&self, token: &str, now: u64) -> Option<Claims> {
        if token.len() > 16 * 1024 {
            return None;
        }
        let (signed, signature) = token.rsplit_once('.')?;
        let (header, claims) = signed.split_once('.')?;
        let header: Header = serde_json::from_slice(&BASE64URL.decode(header).ok()?).ok()?;
        if !matches!(header.typ.as_str(), "at+jwt" | "application/at+jwt") || header.alg != "RS256"
        {
            return None;
        }
        let key = self.jwks.keys.iter().find(|key| key.kid == header.kid)?;
        key.components()?
            .verify(
                &RSA_PKCS1_2048_8192_SHA256,
                signed.as_bytes(),
                &BASE64URL.decode(signature).ok()?,
            )
            .ok()?;
        let claims: Claims = serde_json::from_slice(&BASE64URL.decode(claims).ok()?).ok()?;
        if claims.iss != self.issuer
            || !claims.aud.matches(&self.audience)
            || !valid_identifier(&claims.jti)
            || claims.iat > now
            || claims.nbf.is_some_and(|nbf| nbf > now)
            || claims.exp <= now
            || claims.exp - claims.iat > self.max_token_lifetime_seconds
        {
            return None;
        }
        Some(claims)
    }
}
