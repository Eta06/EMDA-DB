# Idle storage reaper with 128 sleeping projects

The shared worker previously inspected its project list on a timer.
It now waits for the earliest idle deadline or a newly opened project.
It waits without a periodic timer when every sleep-enabled project is
closed. Active leases still prevent closure.

Four paired rounds on Apple M6, macOS 27.0 and APFS alternated independent
release binaries. Each disposable TLS server was configured with 128
projects and a 100 ms idle timeout. The driver waited five seconds after
readiness without making any requests, verified no project had created a
store lock file, then terminated the server normally. These are
whole-process medians, including setup and shutdown.

| Metric | Polling baseline | Deadline-driven reaper |
| --- | ---: | ---: |
| OS-reported context switches | 101 | 13.5 |
| User plus system CPU | 21.04 ms | 17.40 ms |
| Peak RSS | 4,595,712 bytes | 4,718,592 bytes |

The CPU samples overlapped and the candidate used 120 KiB more peak RSS
at the median. The macOS wait counters reported all switches as
involuntary. This run measures the shared server with all stores closed.

A separate hybrid TLS smoke run verified that stores went back to sleep
between bursts. With a queue, all 12 cold reads returned the expected bytes.
With immediate admission, four cold reads succeeded and eight returned
`busy` at capacity. All eight always-on reads succeeded. The server project
tests also verified that an expired deadline reschedules a held lease.

Baseline source was `d1568f3de50c3af3b157575ee603a47745728578`.
The [raw results](raw-results.tar.gz) include the benchmark runner,
samples, TLS smoke results, executable hashes and exact source patch.
