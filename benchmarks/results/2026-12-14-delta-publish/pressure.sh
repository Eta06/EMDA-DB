set -eu
# Reuse a 1 MiB value pool to fit the client and server in 64 MiB combined.
sed -e '/^            rows = /i\
            pool = [hashlib.shake_256(j.to_bytes(8, "big")).digest(size) for j in range(256)]' \
    -e 's/hashlib.shake_256(i.to_bytes(8, "big")).digest(size)/pool[i % len(pool)]/' \
    -e 's/range(8):/range(4):/' -e 's/"AB" if i % 4 in (0, 3) else "BA"/"BA" if i % 4 in (0, 3) else "AB"/' \
    -e '/^    print(json.dumps(dict(servers=/i\
    events = dict(line.split() for line in Path("/sys/fs/cgroup/memory.events").read_text().splitlines())\
    if any(int(events[k]) for k in ("oom", "oom_kill")): raise RuntimeError("OOM")' \
    -e 's/dict(servers=/dict(memory_events=events, servers=/' compare.py >pressure.py
sed -e 's/mkdir scratch/mkdir -p scratch/' -e 's/512m/64m/g' -e 's/compare.py/pressure.py/' run.sh >low.sh
sh low.sh
