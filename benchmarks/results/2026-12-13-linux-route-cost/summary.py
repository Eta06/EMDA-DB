"""Recompute medians from the Linux TLS run, checking binary and trial counts."""
import json
import math
from pathlib import Path
from statistics import median

root = Path(__file__).parent
routes = json.loads((root / "routes.json").read_text())
gateway = json.loads((root / "gateway.json").read_text())
digest = "f336bf6593a4bda507bb3be878e157b8609203c5a16f49d50fb1a8d61b1b5c9a"
assert routes["server_sha256"] == gateway["tools"]["server"]["sha256"] == digest
assert routes["platform"] == gateway["platform"]
for log in ("chain.log", "management.log"):
    assert digest in (root / log).read_text()

p, m = "ecdsa_secp256r1_sha256", "mldsa65"
order = [p, m, m, p]


def med(rows, *keys):
    assert rows and all(math.isfinite(r[k]) and r[k] > 0 for r in rows for k in keys)
    return [round(median(r[k] for r in rows), 1) for k in keys]


def peak(items, field):
    assert all(t[field] > 0 for t in items)
    return round(max(t[field] for t in items) / 1048576, 2)


assert len(routes["trials"]) == 16
for profile in ("ordinary", "economy"):
    for harbor in (False, True):
        trials = [t for t in routes["trials"] if t["profile"] == profile and t["harbor"] is harbor]
        assert [t["signature"] for t in trials] == order
        for sig in (p, m):
            pair = [t for t in trials if t["signature"] == sig]
            assert all(len(t["samples"]) == 16 and len(t["worker_exchanges"]) == 32*harbor for t in pair)
            samples = [s for t in pair for s in t["samples"]]
            assert all(abs(s["connect_us"] + s["wake_get_us"] - s["total_us"]) < 0.001 for s in samples)
            print(profile, "via" if harbor else "direct", sig,
                  med(samples, "connect_us", "wake_get_us", "total_us", "warm_get_us"),
                  peak(pair, "worker_peak_rss"), peak(pair, "ingress_peak_rss") if harbor else "-",
                  med([t["ingress_handshake" if harbor else "direct_handshake"] for t in pair],
                      "sent", "received"),
                  med([x for t in pair for x in t["worker_exchanges"]], "sent", "received") if harbor else "-")

assert [t["signature"] for t in gateway["gateways"]] == order
for sig in (p, m):
    pair = [t for t in gateway["gateways"] if t["signature"] == sig]
    assert all(len(t["samples"]) == 16 for t in pair)
    print("gateway", sig, med([s for t in pair for s in t["samples"]], "handshake_us",
          "request_us", "total_us", "client_to_server_bytes", "server_to_client_bytes"),
          peak(pair, "server_vmhwm_bytes"))
