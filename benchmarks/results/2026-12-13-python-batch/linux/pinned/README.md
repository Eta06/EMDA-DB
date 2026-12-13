# Paired Python sessions on Linux

Follow-up to the [unbound small-batch controls](../README.md). Same host,
server bytes and Python image. Each run shares 512 MiB with swap disabled
and uses Docker `--network none --cpuset-cpus=4,6`. The server inherits
vCPU 4 at launch. The driver then moves to vCPU 6. The two vCPUs are
shared VM resources. Host scheduling, disk and CPU speeds can vary.

Each file contains 12 session pairs per profile against one live server.
Each session warms up on 100 calls and times 2,000 calls. Within each pair
the two SDKs take turns in 100-call bursts, ABBA or BAAB repeated ten times.
Both sessions stay open. Opening order alternates across pairs. Only one
request is outstanding. The default uses 64 copies of one hot key. The
distinct cases use 64 keys with different 64-byte values, all resident
in the small fixture. Every call checks its ordered result.

Raw times are nanoseconds. Wall time covers one SDK call. Process CPU per
call includes the client loop, clock reads and value checks. The table
reports median within-pair changes (B/A minus one) and pairs with lower B.
Negative is faster. Session p99 uses the 1,980th ordered sample.

## Replay

Put [paired.py](paired.py), test_conditional_kv.py and both SDKs together
in the container, named base.py (A) and emda_db.py (B). Set EMDA_SERVER
as in the [original run](../README.md). Use Python 3.15 with -B. The first
line of every file pins the inputs. In chronological order:

- ab, aa, repeat compare a0824934 with 0ef92539, with a0824934 on both
  sides of aa. These used the repeated-key case before the optional
  distinct modes were added.
- ascii and distinct compare 0ef92539 with the [intermediate](intermediate.patch)
  applied to a disposable copy of the final SDK. Use `--distinct` for
  distinct. Combined compares a0824934 with that intermediate.
- final, unicode, hot compare 0ef92539 with the final SDK. Use
  `--distinct`, `--unicode` and no arguments respectively.
- [validation.py](validation.py) uses the final pair and a sink in place of
  sending requests. [Output](validation.jsonl) is median process CPU ns/call
  for input handling alone, 12 runs of 10,000 per arm. The validation
  program exercises list and tuple callers. TLS runs use lists.

Run `python3 summarize.py {ab,aa,repeat,ascii,distinct,combined,final,unicode,hot}.jsonl`
in Bash for the following table.

| File | Profile | Mean time | p99 time | Client CPU |
|---|---|---:|---:|---:|
| ab | ordinary | -0.4% (7/12) | +1.2% (5/12) | -0.1% (6/12) |
| ab | economy | -1.6% (9/12) | -5.3% (8/12) | -1.7% (7/12) |
| aa | ordinary | -1.6% (9/12) | -8.1% (8/12) | -1.6% (8/12) |
| aa | economy | -1.7% (7/12) | +0.8% (6/12) | -2.3% (7/12) |
| repeat | ordinary | -1.2% (8/12) | -5.6% (8/12) | -1.5% (8/12) |
| repeat | economy | +2.6% (5/12) | +1.7% (6/12) | +1.4% (3/12) |
| ascii | ordinary | -6.0% (12/12) | -4.1% (10/12) | -8.1% (12/12) |
| ascii | economy | -4.3% (11/12) | -1.8% (6/12) | -6.0% (12/12) |
| distinct | ordinary | -3.9% (11/12) | -0.8% (6/12) | -5.5% (12/12) |
| distinct | economy | -5.4% (12/12) | -8.8% (10/12) | -7.4% (12/12) |
| combined | ordinary | -5.9% (11/12) | -3.8% (10/12) | -8.4% (11/12) |
| combined | economy | -5.7% (12/12) | -6.3% (10/12) | -8.2% (12/12) |
| final | ordinary | -3.6% (12/12) | -4.1% (8/12) | -5.5% (12/12) |
| final | economy | -5.6% (12/12) | -7.8% (11/12) | -6.8% (12/12) |
| unicode | ordinary | -0.9% (7/12) | +4.3% (5/12) | -1.7% (7/12) |
| unicode | economy | +0.0% (5/12) | -1.8% (7/12) | -0.9% (8/12) |
| hot | ordinary | -4.0% (12/12) | -5.8% (8/12) | -5.7% (12/12) |
| hot | economy | -4.0% (11/12) | -9.4% (8/12) | -6.5% (12/12) |

## Interpretation

The earlier decoder's small-response slowdown did not consistently
reproduce with pinned sessions. The two economy mean changes had opposite
signs. The A/A comparison also shows measurable differences on this host.

With the final input validation change, 64 distinct ASCII keys reduced
client CPU and mean time in every pair for both profiles. Input handling
alone fell from 22.8 to 9.7 µs for an ASCII list. For the UTF-8 list the
same isolated measure fell from 23.6 to 21.2 µs. End-to-end UTF-8 means
were close and ordinary p99 rose 4.3%. Do not extrapolate ASCII results
to all key distributions. The nine TLS series verified 864,000 timed
calls plus 43,200 warmups across the arms, including intermediate builds
and A/A. This does not measure concurrent clients or large working sets.

The final SDK bounds the copied input to 65 items before checking the
1–64 limit. Subclasses reporting one item but yielding more than 64 are
rejected before sending. Plain ASCII strings use their length directly.
Other strings retain UTF-8 encoding and byte-based admission.
