"""Instrument a disposable copy of the mixed driver, keeping traces separate."""
from pathlib import Path

path = Path("scripts/benchmarks/kv_competitors/soak.py")
src = path.read_text()
for old, new in [
    ("    begin = 0", """    begin = 0
    traces = [[] for _ in range(6)]
    clock = Path("/proc/self/timens_offsets").read_text()
    require(clock.split()[:3] == ["monotonic", "0", "0"], "clock offset")"""),
    ("                    us = ns // 1000", """                    us = ns // 1000
                    if ns >= 50_000_000:
                        require(len(traces[worker]) < 10_000, "too many slow requests")
                        traces[worker].append((start, ns, action))"""),
    ("    return dict(**({\"atomic_cycles\"", """    elapsed = (time.monotonic_ns() - begin) / 1e9
    Path("/state/trace.json").write_text(json.dumps(dict(
        start_ns=begin, clock=clock, slow={
            f"{KINDS[i%3]}_{i//3}": spans for i, spans in enumerate(traces)})))
    return dict(**({"atomic_cycles" """.rstrip()),
    ("elapsed_seconds=(time.monotonic_ns() - begin) / 1e9", "elapsed_seconds=elapsed"),
    ('    print(json.dumps(report, indent=2))', '''    Path(args.profile + "-trace.json").write_bytes((folder.parent / "state/trace.json").read_bytes())
    print(json.dumps(report, indent=2))'''),
]:
    if src.count(old) != 1:
        raise ValueError(old)
    src = src.replace(old, new)
compile(src, str(path), "exec")
path.write_text(src)
