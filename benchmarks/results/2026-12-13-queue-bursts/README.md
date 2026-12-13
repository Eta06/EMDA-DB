# SQL insert bursts during economy reclaim

With 30 submitted inserts per wave, a client cap of four outstanding
inserts and a 250 ms server admission budget completed all 960 attempts
across the two project limits. With the same client cap and the default
50 ms admission budget, 203 attempts expired in the statement queue.
A longer budget alone left 720 of 960 attempts refused at width 30.

## Paired totals

Each row combines two fresh servers, eight waves each. Each row covers
480 distinct insert attempts. The project cap is max_in_flight. Width
is the maximum number of concurrent SQL calls across clients. The
three refusal columns partition all busy replies in this run. Neither
transaction admission nor storage acquisition refused an insert.

| Project cap | Budget ms | Width | Applied | Project full | SQL queue full | SQL wait expired | Wave median ms | Wave max ms |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 16 | 50 | 30 | 16 | 0 | 336 | 128 | 142.56 | 162.80 |
| 16 | 250 | 30 | 144 | 0 | 336 | 0 | 164.93 | 191.38 |
| 16 | 250 | 4 | 480 | 0 | 0 | 0 | 243.31 | 266.73 |
| 16 | 50 | 4 | 378 | 0 | 0 | 102 | 223.42 | 258.91 |
| 6 | 50 | 30 | 16 | 384 | 0 | 80 | 144.56 | 174.10 |
| 6 | 250 | 30 | 96 | 384 | 0 | 0 | 157.42 | 184.82 |
| 6 | 250 | 4 | 480 | 0 | 0 | 0 | 248.08 | 260.72 |
| 6 | 50 | 4 | 379 | 0 | 0 | 101 | 227.00 | 251.96 |

## Method and limits

macOS arm64, Python 3.15, release server from the
[queue timing experiment](../2026-12-13-economy-admission) with the same
binary digest. Each cap runs the four arms in table order and then in
reverse. All trials opt into a 250 ms reclaim wait. The fixture opens
32 TLS sessions, filling the connection limit with 30 writers, one
observer and one maintenance client. The observer sees a transition
during grant-zero reclaim before releasing the writers. Some inserts
reach the server after reclaim finishes. A semaphore limits active
SQL calls while keeping the connection count fixed.

Wave time runs from the observer's barrier call until reclaim and all
insert responses have completed, including refusals and client queuing.
Individual insert timings start after barrier release and include the
semaphore wait. Faster waves often did less work. No request was retried.
The driver reconciles every busy response with cumulative server counters.
It verifies every key against its acknowledged integer or expected absence
before and after clean restart, for 3,840 positions per phase.

This intentionally synchronized small-store workload does not establish
a throughput ranking or recommended global concurrency limit. It does
not cover Linux memory pressure, failed reclaim, or physical power loss.
Do not reserve all connection slots for applications in deployment.

## Reproduce

From the repository root, check archived counts, binary identity and
timings with the first command. The remaining commands run a new
experiment on temporary stores. A missed transition fails the run.

```sh
r=benchmarks/results/2026-12-13-queue-bursts
python3 -B "$r/analyze.py"
cargo build --locked --release --features server,packed-sql --bin emda-server
EMDA_SERVER="${CARGO_TARGET_DIR:-target}/release/emda-server" PYTHONPATH=.:sdk/python \
  python3.15 -B "$r/burst.py" > "$(mktemp)"
```
