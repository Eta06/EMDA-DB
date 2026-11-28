//! A source attestation covers one immutable placement and final checkpoint.

use super::KvShard;
use hmac::{Hmac, Mac};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::io;

/// The authenticated fields issued by a frozen source shard.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct FreezeReceiptBody {
    pub project: String,
    pub shard: KvShard,
    pub transition: [u8; 32],
    pub checkpoint_sha256: [u8; 32],
}

/// An archive-key authenticated freeze attestation.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct FreezeReceipt {
    pub body: FreezeReceiptBody,
    pub checkpoint: Vec<u8>,
    pub mac: [u8; 32],
}

impl FreezeReceipt {
    /// Sign a final captured checkpoint after acquiring the shard's write gate.
    pub fn sign(
        project: String,
        shard: KvShard,
        transition: [u8; 32],
        checkpoint: &[u8; 120],
        archive_key: &[u8; 32],
    ) -> io::Result<Self> {
        let body = FreezeReceiptBody {
            project,
            shard,
            transition,
            checkpoint_sha256: Sha256::digest(checkpoint).into(),
        };
        let mac = authenticator(&body, archive_key)?
            .finalize()
            .into_bytes()
            .into();
        Ok(Self {
            body,
            checkpoint: checkpoint.to_vec(),
            mac,
        })
    }

    /// Verify the receipt and confirm it identifies these exact checkpoint bytes.
    /// The caller matches the authenticated project, layout and transition to its plan.
    pub fn verify(&self, checkpoint: &[u8; 120], archive_key: &[u8; 32]) -> io::Result<()> {
        authenticator(&self.body, archive_key)?
            .verify_slice(&self.mac)
            .map_err(|_| super::invalid("KV freeze receipt authentication failed"))?;
        if self.checkpoint != checkpoint
            || self.body.checkpoint_sha256 != <[u8; 32]>::from(Sha256::digest(checkpoint))
        {
            return Err(super::invalid(
                "KV freeze receipt identifies a different checkpoint",
            ));
        }
        Ok(())
    }
}

fn authenticator(body: &FreezeReceiptBody, key: &[u8; 32]) -> io::Result<Hmac<Sha256>> {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).expect("fixed-length key");
    mac.update(b"EMDA KV freeze receipt v1\0");
    mac.update(&serde_json::to_vec(body)?);
    Ok(mac)
}
