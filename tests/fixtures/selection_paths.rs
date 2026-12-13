//! Moves a frozen selection manifest to a new directory. Kept independent of
//! the engine's selection encoder, which must not build its own test inputs.
use sha2::{Digest, Sha256};
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};

/// Checks the source checksum, replaces only the embedded absolute paths and
/// rewrites the checksum. `place` receives the base path, then each run path.
pub fn rebase(selection: &[u8], mut place: impl FnMut(&Path) -> PathBuf) -> Vec<u8> {
    let (payload, hash) = selection.split_at(selection.len() - 32);
    assert_eq!(&Sha256::digest(payload)[..], hash);
    let mut output = payload[..8].to_vec();
    let mut rest = &payload[8..];
    let mut entry = |rest: &mut &[u8], metadata: usize| {
        let size = u32::from_le_bytes(rest[..4].try_into().unwrap()) as usize;
        let target = place(Path::new(std::ffi::OsStr::from_bytes(&rest[4..4 + size])));
        let name = target.as_os_str().as_bytes();
        output.extend_from_slice(&(name.len() as u32).to_le_bytes());
        output.extend_from_slice(name);
        let end = 4 + size + metadata;
        output.extend_from_slice(&rest[4 + size..end]);
        *rest = &rest[end..];
    };
    match &payload[..8] {
        b"EMDASEL1" => entry(&mut rest, 32),
        // Base digest, log ID and run count, then each run's fixed fields.
        b"EMDASEL2" => {
            entry(&mut rest, 32 + 16 + 4);
            while !rest.is_empty() {
                entry(&mut rest, 32 + 4 * 8);
            }
        }
        _ => panic!("unknown fixture"),
    }
    assert!(rest.is_empty());
    let hash = Sha256::digest(&output);
    output.extend_from_slice(&hash);
    output
}
