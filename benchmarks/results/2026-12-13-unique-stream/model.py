"""Compute the complete ordered scan independently of either engine."""
from hashlib import sha256

N = 1_000_000
MASK = (1 << 64) - 1


def expected():
    def permute(n):
        return (n * 0x9E3779B97F4A7C15) & MASK

    h = sha256()
    for n in sorted(range(N), key=permute):
        ordinal = n.to_bytes(8, "big")
        key = permute(n).to_bytes(8, "big") + ordinal
        value = ordinal + bytes([n % 251]) * 56
        for item in (key, value):
            h.update(len(item).to_bytes(8, "little"))
            h.update(item)
    return h.hexdigest()


if __name__ == "__main__":
    print(expected())
