"""Deterministic KV workload generator and independent reference correctness model.

Workloads are engine-independent and use disjoint per-client key partitions
(`c{client_id:04d}/k{key_num:08d}`), so 1-client and N-client runs share an exact,
race-free expected value for every `get` and an exact final global state.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

OP_TYPES = ("get", "insert", "overwrite", "delete")
WRITE_OP_TYPES = ("insert", "overwrite", "delete")
MAX_VALUE_BYTES = 65536


class SplitMix64:
    """Small deterministic 64-bit PRNG independent of CPython random internals."""

    MASK = (1 << 64) - 1

    def __init__(self, seed: int) -> None:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("seed must be an integer")
        self._state = seed & self.MASK

    def next_u64(self) -> int:
        self._state = (self._state + 0x9E3779B97F4A7C15) & self.MASK
        z = self._state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & self.MASK
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & self.MASK
        return (z ^ (z >> 31)) & self.MASK

    def randbelow(self, n: int) -> int:
        if n <= 0:
            raise ValueError("upper bound must be positive")
        limit = (1 << 64) - ((1 << 64) % n)
        while True:
            value = self.next_u64()
            if value < limit:
                return value % n

    def next_float(self) -> float:
        return (self.next_u64() >> 11) * (1.0 / (1 << 53))


@dataclass(frozen=True)
class OpWeights:
    get: int = 40
    insert: int = 20
    overwrite: int = 25
    delete: int = 15

    def __post_init__(self) -> None:
        for name in OP_TYPES:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"weight {name!r} must be a non-negative integer")
        if self.total <= 0:
            raise ValueError("at least one operation weight must be positive")

    @property
    def total(self) -> int:
        return self.get + self.insert + self.overwrite + self.delete

    def to_dict(self) -> Dict[str, int]:
        return {
            "get": self.get,
            "insert": self.insert,
            "overwrite": self.overwrite,
            "delete": self.delete,
        }


PRESET_WEIGHTS: Dict[str, OpWeights] = {
    "balanced": OpWeights(get=40, insert=20, overwrite=25, delete=15),
    "write_heavy": OpWeights(get=15, insert=30, overwrite=35, delete=20),
    "read_heavy": OpWeights(get=75, insert=10, overwrite=10, delete=5),
    "churn": OpWeights(get=20, insert=25, overwrite=30, delete=25),
}


@dataclass(frozen=True)
class WorkloadSpec:
    name: str = "balanced"
    seed: int = 20261212
    clients: int = 1
    preload_keys_per_client: int = 50
    ops_per_client: int = 200
    value_bytes: int = 128
    weights: OpWeights = OpWeights()
    miss_ratio: float = 0.2
    hot_set: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.hot_set, bool):
            raise ValueError("hot_set must be boolean")
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("workload name must be a non-empty string")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ValueError("seed must be an integer")
        if isinstance(self.clients, bool) or not isinstance(self.clients, int) or self.clients < 1:
            raise ValueError("clients must be an integer >= 1")
        if (
            isinstance(self.preload_keys_per_client, bool)
            or not isinstance(self.preload_keys_per_client, int)
            or self.preload_keys_per_client < 0
        ):
            raise ValueError("preload_keys_per_client must be an integer >= 0")
        if (
            isinstance(self.ops_per_client, bool)
            or not isinstance(self.ops_per_client, int)
            or self.ops_per_client < 1
        ):
            raise ValueError("ops_per_client must be an integer >= 1")
        if (
            isinstance(self.value_bytes, bool)
            or not isinstance(self.value_bytes, int)
            or not 1 <= self.value_bytes <= MAX_VALUE_BYTES
        ):
            raise ValueError(f"value_bytes must be between 1 and {MAX_VALUE_BYTES}")
        if not isinstance(self.weights, OpWeights):
            raise ValueError("weights must be an OpWeights instance")
        if isinstance(self.miss_ratio, bool) or not isinstance(self.miss_ratio, (int, float)):
            raise ValueError("miss_ratio must be a float in [0.0, 1.0]")
        if not 0.0 <= float(self.miss_ratio) <= 1.0:
            raise ValueError("miss_ratio must be in [0.0, 1.0]")

    def to_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "seed": self.seed,
            "clients": self.clients,
            "preload_keys_per_client": self.preload_keys_per_client,
            "ops_per_client": self.ops_per_client,
            "value_bytes": self.value_bytes,
            "weights": self.weights.to_dict(),
            "miss_ratio": float(self.miss_ratio),
            **({"hot_set": True} if self.hot_set else {}),
        }


@dataclass(frozen=True)
class Operation:
    seq: int
    client_id: int
    op: str
    key: str
    value: Optional[bytes] = None

    def __post_init__(self) -> None:
        if self.op not in OP_TYPES:
            raise ValueError(f"unsupported op {self.op!r}")
        if self.op in ("insert", "overwrite") and not isinstance(self.value, bytes):
            raise ValueError(f"op {self.op!r} requires bytes value")
        if self.op in ("get", "delete") and self.value is not None:
            raise ValueError(f"op {self.op!r} must not carry a value")


@dataclass(frozen=True)
class _Preload(Sequence[Operation]):
    """Replayable inserts. Never retain the whole payload set in the driver."""

    spec: WorkloadSpec
    client_id: int

    def __len__(self):
        return self.spec.preload_keys_per_client

    def __getitem__(self, index):
        indices = range(len(self))
        if isinstance(index, slice):
            return tuple(self[i] for i in indices[index])
        seq = indices[index]
        key = logical_key(self.client_id, seq)
        value = make_value(self.spec.seed, self.client_id, seq, "insert", key, self.spec.value_bytes)
        return Operation(seq, self.client_id, "insert", key, value)


@dataclass(frozen=True)
class ClientWorkload:
    client_id: int
    preload_ops: Sequence[Operation]
    timed_ops: Tuple[Operation, ...]


@dataclass(frozen=True)
class WorkloadPlan:
    spec: WorkloadSpec
    clients: Tuple[ClientWorkload, ...]
    digest_sha256: str
    op_counts: Dict[str, int]


def make_value(seed: int, client_id: int, seq: int, op: str, key: str, length: int) -> bytes:
    """Generate deterministic binary payload bytes via SHA-256 counter expansion."""
    header = f"kv_competitors:v1:{seed}:{client_id}:{seq}:{op}:{key}:".encode("utf-8")
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(header + counter.to_bytes(4, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def logical_key(client_id: int, key_num: int) -> str:
    return f"c{client_id:04d}/k{key_num:08d}"


def _pick_op(rng: SplitMix64, weights: OpWeights) -> str:
    roll = rng.randbelow(weights.total)
    acc = weights.get
    if roll < acc:
        return "get"
    acc += weights.insert
    if roll < acc:
        return "insert"
    acc += weights.overwrite
    if roll < acc:
        return "overwrite"
    return "delete"


def _compute_plan_digest(spec: WorkloadSpec, clients: Sequence[ClientWorkload]) -> str:
    hasher = hashlib.sha256()
    hasher.update(
        json.dumps(spec.to_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    hasher.update(b"\n")
    for client in clients:
        for phase, ops in (("preload", client.preload_ops), ("timed", client.timed_ops)):
            hasher.update(f"client:{client.client_id}:{phase}\n".encode("utf-8"))
            for op in ops:
                val_digest = hashlib.sha256(op.value).hexdigest() if op.value is not None else "-"
                line = f"{op.seq}|{op.op}|{op.key}|{val_digest}\n".encode("utf-8")
                hasher.update(line)
    return hasher.hexdigest()


def generate_workload(spec: WorkloadSpec) -> WorkloadPlan:
    """Generate an identical deterministic workload across all clients."""
    client_workloads: List[ClientWorkload] = []
    op_counts: Dict[str, int] = {op: 0 for op in OP_TYPES}

    for client_id in range(spec.clients):
        # Mix seed and client_id via SHA-256 so client streams are independent & reproducible.
        stream_seed = int.from_bytes(
            hashlib.sha256(f"{spec.seed}:client:{client_id}".encode("utf-8")).digest()[:8],
            "big",
        )
        rng = SplitMix64(stream_seed)

        preload_ops = _Preload(spec, client_id)
        live_keys = [logical_key(client_id, i) for i in range(len(preload_ops))]
        deleted_keys: List[str] = []
        next_key_num = seq = len(preload_ops)

        # Keep the operation stream and delete decisions independent of skew.
        # Deleted slots are filled by the last live key, so the hot set evolves.
        skew = SplitMix64(stream_seed ^ 0xBE54B96D)

        def pick_live() -> str:
            size = len(live_keys)
            index = rng.randbelow(size)
            if spec.hot_set and size >= 10:
                boundary = size // 10
                index = (skew.randbelow(boundary) if skew.randbelow(10) < 9
                         else boundary + skew.randbelow(size - boundary))
            return live_keys[index]

        timed_ops: List[Operation] = []
        for _ in range(spec.ops_per_client):
            chosen = _pick_op(rng, spec.weights)
            if chosen in ("overwrite", "delete") and not live_keys:
                chosen = "insert"

            if chosen == "insert":
                key = logical_key(client_id, next_key_num)
                next_key_num += 1
                value = make_value(spec.seed, client_id, seq, "insert", key, spec.value_bytes)
                op = Operation(seq=seq, client_id=client_id, op="insert", key=key, value=value)
                live_keys.append(key)
            elif chosen == "overwrite":
                key = pick_live()
                value = make_value(spec.seed, client_id, seq, "overwrite", key, spec.value_bytes)
                op = Operation(seq=seq, client_id=client_id, op="overwrite", key=key, value=value)
            elif chosen == "delete":
                idx = rng.randbelow(len(live_keys))
                key = live_keys[idx]
                last = live_keys.pop()
                if idx < len(live_keys):
                    live_keys[idx] = last
                deleted_keys.append(key)
                op = Operation(seq=seq, client_id=client_id, op="delete", key=key, value=None)
            else:  # get
                want_miss = (not live_keys) or (rng.next_float() < spec.miss_ratio)
                if want_miss:
                    if deleted_keys and (rng.next_u64() & 1):
                        key = deleted_keys[rng.randbelow(len(deleted_keys))]
                    else:
                        # A deterministic never-written key outside the allocated sequence.
                        key = f"c{client_id:04d}/missing_{rng.next_u64() & 0xFFFFFFFF:08x}"
                else:
                    key = pick_live()
                op = Operation(seq=seq, client_id=client_id, op="get", key=key, value=None)

            timed_ops.append(op)
            op_counts[op.op] += 1
            seq += 1

        client_workloads.append(
            ClientWorkload(
                client_id=client_id,
                preload_ops=preload_ops,
                timed_ops=tuple(timed_ops),
            )
        )

    clients_tuple = tuple(client_workloads)
    digest = _compute_plan_digest(spec, clients_tuple)
    return WorkloadPlan(
        spec=spec,
        clients=clients_tuple,
        digest_sha256=digest,
        op_counts=op_counts,
    )


_StoredValue = Union[bytes, Tuple[_Preload, int]]


def _resolve(value: _StoredValue) -> bytes:
    if isinstance(value, bytes):
        return value
    preload, seq = value
    result = preload[seq].value
    assert result is not None
    return result


class _LiveValues(Mapping[str, bytes]):
    """Reconstruct unchanged initial values only during final checks."""

    def __init__(self, entries: Dict[str, _StoredValue]) -> None:
        self.entries = entries

    def __getitem__(self, key: str) -> bytes:
        return _resolve(self.entries[key])

    def __iter__(self):
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)


@dataclass(frozen=True)
class CompiledOracle:
    """Independent reference-model predictions for a WorkloadPlan."""

    expected_gets: Dict[Tuple[int, int], Optional[bytes]]
    final_live: Mapping[str, bytes]
    final_deleted: Tuple[str, ...]
    preload_count: int
    timed_get_hits: int
    timed_get_misses: int


class ReferenceModel:
    """Independent sequential/partitioned KV model for correctness verification.

    Replays a WorkloadPlan from empty state without consulting generator state,
    asserting precondition semantics (`insert` on absent key, `overwrite`/`delete`
    on live key, strictly disjoint client keyspaces) and producing exact expected
    values for inline `get` checks and post-run state verification.
    """

    def __init__(self) -> None:
        self._store: Dict[str, _StoredValue] = {}
        self._deleted: Set[str] = set()
        self._key_owner: Dict[str, int] = {}

    def apply(self, op: Operation) -> Optional[bytes]:
        owner = self._key_owner.get(op.key)
        if owner is not None and owner != op.client_id:
            raise ValueError(
                f"key {op.key!r} crossed client partitions ({owner} vs {op.client_id})"
            )
        self._key_owner[op.key] = op.client_id

        if op.op == "insert":
            if op.key in self._store:
                raise ValueError(f"insert precondition violated: key {op.key!r} is already live")
            assert op.value is not None
            self._store[op.key] = op.value
            self._deleted.discard(op.key)
            return None

        if op.op == "overwrite":
            if op.key not in self._store:
                raise ValueError(f"overwrite precondition violated: key {op.key!r} is not live")
            assert op.value is not None
            self._store[op.key] = op.value
            return None

        if op.op == "delete":
            if op.key not in self._store:
                raise ValueError(f"delete precondition violated: key {op.key!r} is not live")
            del self._store[op.key]
            self._deleted.add(op.key)
            return None

        if op.op == "get":
            value = self._store.get(op.key)
            return None if value is None else _resolve(value)

        raise ValueError(f"unknown operation {op.op!r}")

    @classmethod
    def compile(cls, plan: WorkloadPlan) -> CompiledOracle:
        model = cls()
        expected_gets: Dict[Tuple[int, int], Optional[bytes]] = {}
        preload_count = 0
        hits = 0
        misses = 0

        for client in plan.clients:
            preload = client.preload_ops
            if isinstance(preload, _Preload):
                if preload.client_id != client.client_id or preload.spec != plan.spec:
                    raise ValueError("inconsistent preload recipe")
                for seq in range(len(preload)):
                    key = logical_key(client.client_id, seq)
                    if key in model._key_owner:
                        raise ValueError(f"duplicate preload key {key!r}")
                    model._key_owner[key] = client.client_id
                    model._store[key] = (preload, seq)
                preload_count += len(preload)
            else:
                for op in preload:
                    model.apply(op)
                    preload_count += 1
            for op in client.timed_ops:
                expected = model.apply(op)
                if op.op == "get":
                    expected_gets[(client.client_id, op.seq)] = expected
                    if expected is None:
                        misses += 1
                    else:
                        hits += 1

        return CompiledOracle(
            expected_gets=expected_gets,
            final_live=_LiveValues(model._store),
            final_deleted=tuple(sorted(model._deleted)),
            preload_count=preload_count,
            timed_get_hits=hits,
            timed_get_misses=misses,
        )
