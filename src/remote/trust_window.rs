//! Keep the dates lost when rustls reduces a certificate to a trust anchor.
//! One configured bundle has one lifetime, including unused overlap roots.
use rustls::RootCertStore;
use rustls::pki_types::{CertificateDer, UnixTime};
use rustls::time_provider::TimeProvider;
use std::time::{SystemTime, UNIX_EPOCH};
use x509_cert::{Certificate, der::Decode};

#[derive(Debug)]
pub(crate) struct TrustWindow {
    start: u64,
    end: u64,
}

impl TrustWindow {
    pub(crate) fn load<E>(
        certificates: impl Iterator<Item = Result<CertificateDer<'static>, E>>,
    ) -> Result<(RootCertStore, Self), &'static str> {
        let mut roots = RootCertStore::empty();
        let mut window = Self {
            start: 0,
            end: u64::MAX,
        };
        for cert in certificates {
            let cert = cert.map_err(|_| "invalid trust certificate PEM")?;
            let validity = Certificate::from_der(cert.as_ref())
                .map_err(|_| "invalid trust certificate DER")?
                .tbs_certificate
                .validity;
            window.start = window
                .start
                .max(validity.not_before.to_unix_duration().as_secs());
            window.end = window
                .end
                .min(validity.not_after.to_unix_duration().as_secs());
            roots.add(cert).map_err(|_| "invalid trust anchor")?;
        }
        if roots.is_empty() {
            return Err("trusted issuer bundle is empty");
        }
        if window.current_time().is_none() {
            return Err("trust bundle is outside its validity window");
        }
        Ok((roots, window))
    }

    fn checked_time(&self, now: UnixTime) -> Option<UnixTime> {
        (self.start..self.end)
            .contains(&now.as_secs())
            .then_some(now)
    }
}

// rustls requires a time for peer verification. Supply the actual wall
// time only while every configured anchor is current. Never clamp time,
// bypass the standard verifier or substitute a different date for CRLs.
impl TimeProvider for TrustWindow {
    fn current_time(&self) -> Option<UnixTime> {
        let elapsed = SystemTime::now().duration_since(UNIX_EPOCH).ok()?;
        self.checked_time(UnixTime::since_unix_epoch(elapsed))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn trust_window_refuses_expiry_and_clock_rollback_without_adjusting_time() {
        let window = TrustWindow { start: 10, end: 20 };
        for seconds in [9, 10, 19, 20, 21, 8] {
            let time = UnixTime::since_unix_epoch(Duration::from_secs(seconds));
            assert_eq!(
                window.checked_time(time),
                (10..20).contains(&seconds).then_some(time)
            );
        }
    }
}
