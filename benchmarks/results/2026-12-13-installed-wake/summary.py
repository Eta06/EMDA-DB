"""Recompute matched process, storage and gateway tables from pinned Linux runs."""
import json
import math
from pathlib import Path
from statistics import median

ROOT = Path(__file__).parent
SERVER = "fa9b728bb9b28f228c15f32c3913d9132743b86c696f7c0e4b5b0118819f6498"
P, M = "ecdsa_secp256r1_sha256", "mldsa65"
ORDER = [P, M, M, P]


def require(ok, name):
    if not ok:
        raise ValueError(name)


def values(rows, key):
    entries = [r[key] for r in rows]
    require(entries and all(type(v) in (int, float) and v > 0 and math.isfinite(v) for v in entries), key)
    return entries


def med(rows, key):
    return f"{median(values(rows, key))/1000:.3f}"


def peak(rows, key):
    return f"{max(values(rows, key)) / 2**20:.2f}"


def wire(rows, sent="sent", received="received"):
    return f"{median(values(rows, sent)):g} / {median(values(rows, received)):g}"


def row(*items):
    print("|", " | ".join(items), "|")


def check_times(samples, fields):
    for sample in samples:
        require(abs(sum(sample[k] for k in fields) - sample["total_us"]) < .001, "total_us")


def routes(data, restart):
    trials = data["trials"]
    require(data["server_sha256"] == SERVER and len(trials) == 16, "trial count or server")
    print("##", "Stopped worker" if restart else "Closed storage")
    print()
    row("Profile", "Route", "Identity", "Start", "Setup", "First GET", "Total", "Second GET",
        "Worker", "Ingress", "Listener bytes", "Upstream bytes")
    print("|" + "---|" * 12)
    for profile in ("ordinary", "economy"):
        for harbor in (False, True):
            group = [t for t in trials if t["profile"] == profile and t["harbor"] is harbor]
            require([t["signature"] for t in group] == ORDER, "ABBA")
            for sig in (P, M):
                pair = [t for t in group if t["signature"] == sig]
                for t in pair:
                    require(t.get("restart_worker", False) is restart and len(t["samples"]) == 16, "mode/count")
                    require(len(t["worker_exchanges"]) == 32 * harbor, "upstream count")
                    require(harbor or t["ingress_peak_rss"] is t["ingress_handshake"] is None, "unexpected ingress")
                samples = [s for t in pair for s in t["samples"]]
                fields = ["connect_us", "wake_get_us"]
                if restart:
                    fields.append("before_connect_us")
                    budget = "wake_get_us" if harbor else "before_connect_us"
                    require(all(0 <= s["before_connect_us"] and s["start_us"] <= s[budget] for s in samples),
                            "launch interval")
                check_times(samples, fields)
                handshakes = [t["ingress_handshake" if harbor else "direct_handshake"] for t in pair]
                row(profile, "Harbor" if harbor else "direct", "P-256" if sig == P else "ML-DSA-65",
                    med(samples, "start_us") if restart else "—", med(samples, "connect_us"),
                    med(samples, "wake_get_us"), med(samples, "total_us"), med(samples, "warm_get_us"),
                    peak(samples if restart else pair, "worker_peak_rss"),
                    peak(pair, "ingress_peak_rss") if harbor else "—", wire(handshakes),
                    wire([x for t in pair for x in t["worker_exchanges"]]) if harbor else "—")
    print()


def main():
    stopped, closed, gateway = [json.loads((ROOT / name).read_text())
                                for name in ("restart.json", "routes.json", "gateway.json")]
    require(stopped["platform"] == closed["platform"] == gateway["platform"], "platform")
    require(stopped["sdk_sha256"] == closed["sdk_sha256"] ==
            next(line.split()[0] for line in (ROOT / "sources").read_text().splitlines()
                 if line.endswith("  sdk/python/emda_db.py")), "SDK")
    require(gateway["tools"]["server"]["sha256"] == SERVER, "gateway server")
    routes(stopped, True)
    routes(closed, False)
    print("## Management mTLS\n")
    row("Identity", "Handshake", "List", "Total", "Gateway", "TLS bytes")
    print("|" + "---|" * 6)
    require([g["signature"] for g in gateway["gateways"]] == ORDER, "gateway order")
    for sig in (P, M):
        pair = [g for g in gateway["gateways"] if g["signature"] == sig]
        require(all(len(g["samples"]) == 16 for g in pair), "gateway count")
        samples = [s for g in pair for s in g["samples"]]
        check_times(samples, ["tcp_connect_us", "handshake_us", "request_us"])
        row("P-256" if sig == P else "ML-DSA-65", med(samples, "handshake_us"),
            med(samples, "request_us"), med(samples, "total_us"), peak(pair, "server_vmhwm_bytes"),
            wire(samples, "client_to_server_bytes", "server_to_client_bytes"))


    cold = json.loads((ROOT / "cold.json").read_text())
    require(cold["server"] == SERVER and cold["hz"] == 100, "tick settings")
    require([(t["pause_ms"], t["sig"]) for t in cold["trials"]] ==
            [(delay, sig) for delay in (0, 100, 100, 0) for sig in ORDER], "cold groups")
    print("\n## First connection control\n")
    row("Wait ms", "Identity", "First", "Second", "Third", "First worker CPU ms range")
    print("|" + "---|" * 6)
    for delay in (0, 100):
        for sig in (P, M):
            trials = [t["samples"] for t in cold["trials"] if t["pause_ms"] == delay and t["sig"] == sig]
            require(all(len(t) == 3 and all(s["worker_ticks"] >= 0 for s in t) for t in trials), "cold sessions")
            ticks = [t[0]["worker_ticks"] * 1000 / cold["hz"] for t in trials]
            row(str(delay), "P-256" if sig == P else "ML-DSA-65",
                *(med(samples, "setup_us") for samples in zip(*trials)),
                f"{min(ticks):g}–{max(ticks):g}")


if __name__ == "__main__":
    main()
