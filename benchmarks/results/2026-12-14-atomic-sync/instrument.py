"""Apply only to a disposable Linux export."""
from pathlib import Path

def replace(path, before, after):
    file = Path(path)
    text = file.read_text()
    if text.count(before) != 1:
        raise ValueError(path)
    file.write_text(text.replace(before, after))

replace('Cargo.toml', 'features = ["thread"]', 'features = ["thread", "time"]')
replace('src/lib.rs', 'mod metadata_witness;', '''mod metadata_witness;

pub mod sync_probe {
    use std::sync::{LazyLock, Mutex};
    static EVENTS: Mutex<Vec<(i64,i64)>> = Mutex::new(Vec::new());
    static OUTPUT: LazyLock<Option<std::ffi::OsString>> =
        LazyLock::new(|| std::env::var_os("PROBE_SYNC_FILE"));

    pub fn now() -> i64 {
        let t = rustix::time::clock_gettime(rustix::time::ClockId::Monotonic);
        t.tv_sec * 1_000_000_000 + t.tv_nsec
    }

    pub fn enabled() -> bool { OUTPUT.is_some() }

    pub fn record(start: i64, end: i64) {
        EVENTS.lock().unwrap().push((start,end));
    }

    pub struct Flush;
    impl Drop for Flush {
        fn drop(&mut self) {
            use std::io::Write;
            if let Some(path) = OUTPUT.as_ref() {
                let mut out = std::io::BufWriter::new(std::fs::File::create_new(path).unwrap());
                for (start,end) in EVENTS.lock().unwrap().iter() {
                    writeln!(out, "{start} {end}").unwrap();
                }
                out.flush().unwrap();
            }
        }
    }
}''')
replace('src/metadata_witness.rs', '            self.0.borrow().sync_all()', '''            use crate::sync_probe;
            if !sync_probe::enabled() { return self.0.borrow().sync_all(); }
            let start = sync_probe::now();
            let result = self.0.borrow().sync_all();
            let end = sync_probe::now();
            sync_probe::record(start, end);
            result''')
replace('src/bin/emda_server/main.rs', 'fn main() -> ExitCode {', '''fn main() -> ExitCode {
    let _flush = database_engine::sync_probe::Flush;''')
