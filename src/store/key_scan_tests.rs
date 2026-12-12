//! A keys-only page must not serve an index left uncertain by a failed write.
use super::*;
use crate::log_io::LogIo;
use std::io::Write;
use std::os::unix::fs::FileExt;
use std::sync::atomic::Ordering;

struct FailingSync {
    file: File,
    fail: Arc<AtomicBool>,
}

impl LogIo for FailingSync {
    fn len(&self) -> io::Result<u64> {
        Ok(self.file.metadata()?.len())
    }
    fn read_exact_at(&self, buffer: &mut [u8], offset: u64) -> io::Result<()> {
        FileExt::read_exact_at(&self.file, buffer, offset)
    }
    fn append_all(&self, bytes: &[u8]) -> io::Result<()> {
        (&self.file).write_all(bytes)
    }
    fn sync_data(&self) -> io::Result<()> {
        if self.fail.load(Ordering::SeqCst) {
            return Err(io::Error::other("injected sync failure"));
        }
        self.file.sync_data()
    }
}

#[test]
fn an_uncertain_write_rejects_key_pages() {
    let dir = tempfile::tempdir().unwrap();
    let fail = Arc::new(AtomicBool::new(false));
    let store = Store::open_using(dir.path(), |path, _| {
        let file = OpenOptions::new()
            .read(true)
            .append(true)
            .create(true)
            .open(path.join("records.log"))?;
        File::open(path)?.sync_all()?;
        Log::from_io(Box::new(FailingSync {
            file,
            fail: Arc::clone(&fail),
        }))
    })
    .unwrap();
    store.put(b"key", b"value").unwrap();
    assert_eq!(
        store.scan_keys(b"", None, 1).unwrap(),
        vec![b"key".to_vec()]
    );
    fail.store(true, Ordering::SeqCst);
    store.put(b"other", b"value").unwrap_err();
    let error = store.scan_keys(b"", None, 1).unwrap_err();
    assert_eq!(error.to_string(), uncertain_error().to_string());
}
