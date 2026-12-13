"""Matched direct and fixed Harbor TLS trials on disposable loopback projects."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import queue
import secrets
import socket
import socketserver
import ssl
import sys
import tempfile
import threading
import time

import tls_chain_rotation as rotation

pilot = rotation.pilot
drill = pilot.drill
sys.path.insert(0, str(pilot.ROOT / "deploy/harbor"))
from route import relay  # noqa: E402

P256 = "ecdsa_secp256r1_sha256"
ML = "mldsa65"


def peak_rss(pid):
    if sys.platform != "linux":
        return None
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmHWM:"):
            _, amount, unit = line.split()
            if unit == "kB" and int(amount) > 0:
                return int(amount) * 1024
    raise RuntimeError("missing Linux process high water mark")


def setup_identity(openssl, directory, name, sig):
    chain = rotation.issue_chain(openssl, directory / name, name,
                                 key_args=pilot.P256 if sig == P256 else pilot.ML_DSA)
    cert = directory / f"{name}.pem"
    cert.write_bytes(rotation.bundle(chain.leaf, chain.intermediate))
    return chain, cert


def measure_handshake(sdk, port, chain, sig):
    # Count a separate session setup, stopping at client handshake completion.
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    context = sdk._tls_context(chain.root, session=True)
    peer = context.wrap_bio(incoming, outgoing, server_hostname="localhost")
    sent = received = 0
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        for _ in range(64):
            done = False
            try:
                peer.do_handshake()
                done = True
            except ssl.SSLWantReadError:
                pass
            data = outgoing.read()
            sock.sendall(data)
            sent += len(data)
            if done:
                pilot.tls_details(peer, sig)
                if peer.get_verified_chain() != chain.ders() or peer.selected_alpn_protocol() != sdk._SESSION_ALPN:
                    raise RuntimeError("unexpected chain or session negotiation")
                return dict(sent=sent, received=received)
            data = sock.recv(32768)
            if not data:
                break
            received += incoming.write(data)
    raise RuntimeError("incomplete handshake")


class CountedSocket:
    def __init__(self, peer):
        self.peer = peer
        self.size = 0

    def __getattr__(self, name):
        return getattr(self.peer, name)

    def recv(self, size):
        data = self.peer.recv(size)
        self.size += len(data)
        return data


def start_proxy(stack, directory, get_port, ca, spec, record):
    class Tunnel(socketserver.BaseRequestHandler):
        def handle(self):
            with socket.create_connection(("127.0.0.1", get_port()), timeout=5) as upstream:
                # Match deploy/harbor/route.py Route.connect for short TLS records.
                upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                client, server = CountedSocket(self.request), CountedSocket(upstream)
                relay(client, server, 10)
                record(dict(sent=client.size, received=server.size))

    path = directory / "route.sock"
    proxy = stack.enter_context(socketserver.UnixStreamServer(str(path), Tunnel))
    thread = threading.Thread(target=proxy.serve_forever, args=(0.05,))
    thread.start()
    stack.callback(thread.join)
    stack.callback(proxy.shutdown)
    return dict(id=spec["id"], socket=str(path), server_name="localhost", ca_file=str(ca))


def restart_samples(binary, config, sdk, directory, spec, token, marker, worker, front, sig, count):
    """Start from no worker, keeping the optional ingress alive across samples."""
    samples, transfers = [], []
    completed = queue.Queue()
    ingress = None
    with ExitStack() as workers, ExitStack() as stack:
        # UnixStreamServer handles one request at a time. Only the relay
        # thread launches a routed worker. Both relays finish before stop.
        proc = None

        def get_port():
            nonlocal proc, port, launched, ready
            if proc is None:
                launched = time.perf_counter_ns()
                proc, port = drill.start_server(workers, binary, config, "worker", [])
                ready = time.perf_counter_ns()
            return port

        port = launched = ready = 0
        if front:
            chain, cert = front
            route = start_proxy(stack, directory, get_port, worker.root, spec, completed.put)
            ingress, public = rotation.launch_ingress_process(
                stack, binary, directory, cert, [spec], [route], tls_key=chain.key)
            client = drill.make_client(sdk, port=public, project="pilot", token=token, ca_file=chain.root)
            front_handshake = measure_handshake(sdk, public, chain, sig)
        for _ in range(count):
            start = time.perf_counter_ns()
            if not front:
                client = drill.make_client(sdk, port=get_port(), project="pilot", token=token, ca_file=worker.root)
            connect = time.perf_counter_ns()
            with client.open_session() as session:
                connected = time.perf_counter_ns()
                first = session.kv_get("point")
                wake = time.perf_counter_ns()
                second = session.kv_get("point")
                warm = time.perf_counter_ns()
                pilot.tls_details(session._stream, sig)
            if front:
                transfers.extend(completed.get(timeout=5) for _ in range(2))
            if first != marker or second != marker or not proc or proc.poll() is not None:
                raise RuntimeError("incorrect restarted worker state")
            if not ((connected if front else start) <= launched < ready <= (wake if front else connect)):
                raise RuntimeError("worker did not start inside the expected operation")
            samples.append(dict(start_us=(ready-launched)/1000, before_connect_us=(connect-start)/1000,
                                connect_us=(connected-connect)/1000, wake_get_us=(wake-connected)/1000,
                                total_us=(wake-start)/1000, warm_get_us=(warm-wake)/1000,
                                worker_peak_rss=peak_rss(proc.pid)))
            workers.close()
            if proc.returncode != 0:
                raise RuntimeError("unclean worker stop")
            proc = None
        ingress_peak = peak_rss(ingress.pid) if ingress else None
    if not completed.empty() or any(min(x.values()) <= 0 for x in transfers):
        raise RuntimeError("unexpected worker transfers")
    return dict(samples=samples, ingress_peak_rss=ingress_peak, worker_exchanges=transfers,
                ingress_handshake=front_handshake if front else None)


def trial(binary, openssl, sdk, directory, profile, harbor, sig, count, restart=False):
    worker, cert = setup_identity(openssl, directory, "worker", sig)
    token = secrets.token_hex(32)
    spec = drill.build_project_spec("pilot", token, economy_bytes=16 << 20 if profile == "economy" else None)
    if not restart:
        spec["idle_timeout_ms"] = 250
    config = drill.write_server_config(directory / "config.json",
        data_root=drill.make_private_dir(directory / "data"), tls_cert=cert,
        tls_key=worker.key, projects=[spec])
    marker = secrets.token_bytes(64)
    transfers, samples = [], []
    with ExitStack() as stack:
        proc, port = drill.start_server(stack, binary, config, "worker", [])
        handshake = measure_handshake(sdk, port, worker, sig)
        direct = drill.make_client(sdk, port=port, project="pilot", token=token, ca_file=worker.root)
        if restart:
            direct.kv_put("point", marker)
            stack.close()
            front = setup_identity(openssl, directory, "front", sig) if harbor else None
            result = restart_samples(binary, config, sdk, directory, spec, token, marker, worker, front, sig, count)
            return dict(profile=profile, harbor=harbor, signature=sig, direct_handshake=handshake,
                        restart_worker=True, **result)
        front_handshake, ingress, client = None, None, direct
        if harbor:
            front, front_cert = setup_identity(openssl, directory, "front", sig)
            route = start_proxy(stack, directory, lambda: port, worker.root, spec, transfers.append)
            ingress, public = rotation.launch_ingress_process(
                stack, binary, directory, front_cert, [spec], [route], tls_key=front.key)
            front_handshake = measure_handshake(sdk, public, front, sig)
            client = drill.make_client(sdk, port=public, project="pilot", token=token, ca_file=front.root)
        with direct.open_session() as control:
            control.kv_put("point", marker)
            for _ in range(count):
                deadline = time.monotonic() + 5
                while control.project_status()["storage"] != "closed":
                    if time.monotonic() > deadline:
                        raise RuntimeError("storage never closed")
                    time.sleep(0.025)
                start = time.perf_counter_ns()
                with client.open_session() as session:
                    ready = time.perf_counter_ns()
                    first = session.kv_get("point")
                    wake = time.perf_counter_ns()
                    second = session.kv_get("point")
                    warm = time.perf_counter_ns()
                    pilot.tls_details(session._stream, sig)
                if first != marker or second != marker or control.project_status()["storage"] != "open":
                    raise RuntimeError("incorrect wake or readback")
                samples.append(dict(connect_us=(ready-start)/1000, wake_get_us=(wake-ready)/1000,
                                    total_us=(wake-start)/1000, warm_get_us=(warm-wake)/1000))
        worker_peak = peak_rss(proc.pid)
        ingress_peak = peak_rss(ingress.pid) if harbor else None
    if len(transfers) != (2*count if harbor else 0) or any(min(x.values()) <= 0 for x in transfers):
        raise RuntimeError("missing or unexpected worker transfers")
    return dict(profile=profile, harbor=harbor, signature=sig, worker_peak_rss=worker_peak,
                ingress_peak_rss=ingress_peak, direct_handshake=handshake,
                ingress_handshake=front_handshake, worker_exchanges=transfers, samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openssl", required=True, type=Path)
    parser.add_argument("--samples", type=int, default=16)
    parser.add_argument("--restart-worker", action="store_true",
                        help="restart the worker process for each session instead of closing storage")
    args = parser.parse_args()
    if not 1 <= args.samples <= 128:
        parser.error("--samples must be 1..128")
    binary = Path(os.environ["EMDA_SERVER"]).resolve(strict=True)
    sdk = drill.load_sdk(pilot.ROOT)
    trials = []
    for profile in ("ordinary", "economy"):
        for harbor in (False, True):
            for sig in (P256, ML, ML, P256):
                with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
                    trials.append(trial(binary, args.openssl, sdk, Path(tmp).resolve(),
                                        profile, harbor, sig, args.samples, args.restart_worker))
    print(json.dumps(dict(server_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                          sdk_sha256=hashlib.sha256(Path(sdk.__file__).read_bytes()).hexdigest(),
                          python=platform.python_version(), openssl=ssl.OPENSSL_VERSION,
                          platform=platform.platform(), trials=trials), indent=2))


if __name__ == "__main__":
    main()
