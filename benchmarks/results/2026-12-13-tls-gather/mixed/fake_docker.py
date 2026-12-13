#!/usr/bin/env python3
"""Offline stand-in for the few docker commands gather_mixed.py uses; runs native processes."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(os.environ["FAKE_DOCKER"])
args = sys.argv[1:]


def wait_for(path):
    until = time.time() + 35
    while not (path.exists() and path.read_text()):
        if time.time() > until:
            sys.exit(f"fake docker: no {path}")
        time.sleep(.01)
    return path.read_text()


def values(flag):
    return [args[i + 1] for i, a in enumerate(args) if a == flag]


if args[0] == "supervise":
    box, command = Path(args[1]), args[2:]
    server = subprocess.Popen(command, stdout=open(box / "log", "w"), stderr=subprocess.STDOUT)
    group = ROOT / "cgroup" / box.name
    group.mkdir(parents=True)
    (ROOT / "proc" / str(server.pid)).mkdir(parents=True)
    (ROOT / "proc" / str(server.pid) / "cgroup").write_text(f"0::/{box.name}\n")
    for name, text in {"cgroup.procs": f"{server.pid}\n", "memory.current": "3000000\n", "memory.peak": "4000000\n",
                       "cpu.stat": "usage_usec 5\nuser_usec 3\nsystem_usec 2\nnr_throttled 0\nthrottled_usec 0\n",
                       "memory.stat": "anon 2048\nfile 4096\nkernel 1\nslab 1\nother 9\n",
                       "memory.events": f"max 0\noom 0\noom_kill {os.environ.get('FAKE_OOM', 0)}\n"}.items():
        (group / name).write_text(text)
    (box / "pid").write_text(str(server.pid))
    (box / "exit").write_text(str(server.wait()))
elif args[:2] == ["run", "-d"]:
    at = args.index("/server")
    binary = next(v for v in values("-v") if v.endswith(":/server:ro"))[:-len(":/server:ro")]
    cid = f"box{time.time_ns()}"
    box = ROOT / cid
    box.mkdir()
    env = dict(os.environ, **dict(v.split("=", 1) for v in values("-e")))
    subprocess.Popen([sys.executable, __file__, "supervise", box, binary, *args[at + 1:]], env=env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    wait_for(box / "pid")
    print(cid)
elif args[:2] == ["run", "--rm"]:
    binds = dict(reversed(v.removesuffix(":ro").split(":")) for v in values("-v"))
    spec = json.loads(args[-1])
    spec["sdk"] = binds["/sdk"]
    sources = [dict(p.split("=") for p in v.split(",") if "=" in p) for v in values("--mount")]
    assert len(sources) == 5 and all(Path(s["target"]).parent == Path(spec["cgroup"]) for s in sources)
    spec["cgroup"] = str(Path(sources[0]["source"]).parent)
    sys.exit(subprocess.run([sys.executable, "-B", binds["/ab.py"], "client", json.dumps(spec)]).returncode)
else:
    box = ROOT / args[-1]
    pid = int((box / "pid").read_text())
    if args[0] == "logs":
        print((box / "log").read_text(), end="")
    elif args[0] == "stop":
        os.kill(pid, signal.SIGTERM)
        wait_for(box / "exit")
    elif args[0] == "rm":
        if not (box / "exit").exists():
            os.kill(pid, signal.SIGKILL)
    elif args[0] == "inspect":
        done = (box / "exit").exists()
        fields = {"{{.State.Pid}}": str(pid), "{{.State.Running}}": str(not done).lower()}
        print(fields.get(args[2]) or wait_for(box / "exit") + " false")
    else:
        sys.exit(f"fake docker: unexpected {args}")
