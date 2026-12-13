"""Apply only inside a disposable export. Collect arrivals without waiting."""
from pathlib import Path


def replace(path, old, new):
    file = Path(path)
    s = file.read_text()
    if s.count(old) != 1:
        raise ValueError(old)
    file.write_text(s.replace(old, new))


commit = "src/store/commit.rs"
replace(commit, "struct State {", r"""
#[derive(Default)]
struct Arrivals {
    start: Option<std::time::Instant>,
    rounds: usize,
    records: usize,
    later: usize,
    by_us: [[usize; 5]; 2],
}

impl Drop for Arrivals {
    fn drop(&mut self) {
        if self.rounds > 0 {
            eprintln!("GATHER_STATS {}", serde_json::json!({
                "profile": "ordinary", "enabled": false, "waits": 0,
                "records": self.records, "rounds": self.rounds,
                "later": self.later, "by_us": self.by_us,
            }));
        }
    }
}

struct State {
    arrivals: Arrivals,""")
replace(commit, "active_completions: Vec::new(),", "active_completions: Vec::new(), arrivals: Arrivals::default(),")
replace(commit, "state.queue.push_back(entry);", """
        if let Some(start) = state.arrivals.start {
            let elapsed = start.elapsed().as_nanos();
            let rank = state.queue.len();
            state.arrivals.later += 1;
            if rank < 2 {
                for (i, us) in [100u128, 150, 200, 250, 300].into_iter().enumerate() {
                    if elapsed <= us * 1000 {
                        state.arrivals.by_us[rank][i] += 1;
                    }
                }
            }
        }
        state.queue.push_back(entry);""")
replace(commit, "let batch: Vec<_> = state.queue.drain(..ready).collect();", """
                state.arrivals.start = Some(std::time::Instant::now());
                state.arrivals.records += ready;
                state.arrivals.rounds += 1;
                let batch: Vec<_> = state.queue.drain(..ready).collect();""")
replace(commit, "state.active_completions.clear();\n        state.active = false;", """
        state.arrivals.start = None;
        state.active_completions.clear();
        state.active = false;""")
driver = "gather_mixed.py"
replace(driver, "for arm in [0, 1, 1, 0] * opts.cycles:", "for arm in [0] * opts.cycles:")
replace(driver, "print(report(profile, clients, rows), file=sys.stderr, flush=True)", "pass")
# Restart only reads. The probe emits a row only for a coordinator that wrote.
replace(driver, 'while "GATHER_STATS " not in read():',
        'while spec["phase"] != "restart" and "GATHER_STATS " not in read():')
replace(driver, 'if sum(name == "GATHER_STATS" for name, _ in stats) != 1:',
        'if sum(name == "GATHER_STATS" for name, _ in stats) != int(spec["phase"] != "restart"):')
