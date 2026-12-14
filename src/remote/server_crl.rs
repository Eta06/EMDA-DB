//! Shared revocation policy for SDK and Harbor worker TLS connections.
use rustls::client::{ServerCertVerifierBuilder, WebPkiServerVerifier};
use std::sync::Arc;
use x509_cert::{crl::CertificateList, der::Decode};

pub(crate) enum ServerCrl {
    Leaf(Vec<u8>),
    Chain { leaf: Vec<u8>, issuer: Vec<u8> },
}

impl ServerCrl {
    pub(crate) fn verifier(
        self,
        builder: ServerCertVerifierBuilder,
    ) -> Result<Arc<WebPkiServerVerifier>, &'static str> {
        let builder = builder.enforce_revocation_expiration();
        match self {
            Self::Leaf(leaf) => builder
                .with_crls([leaf.into()])
                .only_check_end_entity_revocation(),
            Self::Chain { leaf, issuer } => {
                validate_pair(&leaf, &issuer)?;
                // Keep rustls's full-chain checks and rejection of unknown status.
                builder.with_crls([leaf.into(), issuer.into()])
            }
        }
        .build()
        .map_err(|_| "invalid server CRL or trust roots")
    }
}

/// A second list for the same issuer can make revocation ambiguous.
pub(crate) fn validate_pair(leaf: &[u8], issuer: &[u8]) -> Result<(), &'static str> {
    let issuer_name = |der: &[u8]| {
        if der.len() > 1024 * 1024 {
            return Err("server chain CRL exceeds 1 MiB");
        }
        CertificateList::from_der(der)
            .map(|list| list.tbs_cert_list.issuer)
            .map_err(|_| "invalid server chain CRL")
    };
    if issuer_name(leaf)? == issuer_name(issuer)? {
        return Err("server chain CRLs must have distinct issuers");
    }
    Ok(())
}
