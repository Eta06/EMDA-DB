"""Apply ONLY to a scratch archive. Changes the disposable server's status reply."""
from pathlib import Path

if not Path(".disposable-sql-probe").is_file() or Path(".git").exists():
    raise SystemExit("Use run.sh to create a disposable archive.")



def replace(path, old, new):
    p = Path(path)
    source = p.read_text()
    if source.count(old) != 1:
        raise ValueError(old)
    p.write_text(source.replace(old, new))


project = "src/bin/emda_server/project.rs"
replace(project, "struct CachedStatement {", """static LOOKUPS: [AtomicU64; 4] = [const { AtomicU64::new(0) }; 4];

struct CachedStatement {""")
replace(project, "        let parsed = cached", """        if read_only {
            let index = 2 * usize::from(credential.scope.is_some()) + usize::from(cached.is_none());
            LOOKUPS[index].fetch_add(1, Ordering::Relaxed);
        }
        let parsed = cached""")
replace(project, '            "storage": storage,', '''            "lookup_counts": LOOKUPS.each_ref().map(|c| c.swap(0, Ordering::Relaxed)),
            "storage": storage,''')
replace("scripts/benchmarks/sql_scope_load.py", """        profiles[profile] = {case: measure(pool, options, case, requests, pid, cpu_stat)
                             for case in CASES}""", """        observer = sdk.Client(**options("operator"))
        assert observer.project_status()["lookup_counts"] == [0]*4
        profiles[profile] = {}
        for case in CASES:
            measure(pool, options, case, requests, pid, cpu_stat)
            tally = observer.project_status()["lookup_counts"]
            n = requests + WARMUP
            if sum(tally) != n*4 or sum(tally[2:]) != (3*n if case == "mixed" else 0):
                raise ValueError(tally)
            profiles[profile][case] = tally""")
