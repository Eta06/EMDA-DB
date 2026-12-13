# Atomic KV recovery after Linux process loss

A macOS Python 3.15 observer recorded 285 acknowledged requests, including
94 two-key batches, against six fresh Linux x86-64 stores. After each
SIGKILL and restart, all 256 planned key positions and the complete live
key listing matched the independent journal's final-state model.

| Profile | Kill thresholds | ACKs recorded | Batch ACKs | Last unknown request |
|---|---|---|---|---|
| Ordinary | 8, 37, 96 | 9, 37, 96 | 3, 12, 32 | create, batch, create |
| Economy | 8, 37, 96 | 9, 37, 97 | 3, 12, 32 | create, batch, batch |

The controller can lag the observer. All six final requests lost their
transport reply and recovered the before-state. For the three pending
batches the first key retained its original bytes and the second was
absent. The observer cannot establish whether those requests reached the
worker. Unit tests cover the complete after-state and reject both split
outcomes. Each completed conditional delete supersedes the second key's
insert, so the final-state check cannot reconstruct its earlier contents.

[Reports](reports.jsonl) bind the SHA-256 of each [journal](journals/)
named by profile and threshold. The reader also checked all six archived
[v1 journals](../2026-12-13-observer-writer/journals/) against their reports.

## Reproduction

Build server sources at `88e99ce0` with
`cargo build --locked --release --features server,packed-sql -j3 --bin emda-server`
in `rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.
The binary SHA-256 was
`5af8e50469ff869d950f305bd16267268f5c24afd5ee0218ce68c5cfebe76439`.
Use the [two-host drill](../../../docs/DURABILITY_OBSERVER.md#two-host-process-loss-drill)
with the scripts accompanying this report and append `--atomic` to the
`run` command. The batch count calculation was moved into a history
property during the trials. All counts were independently checked from
the archived ACK totals.

[Linux tests](focused.log) passed 42/42 with EMDA_SERVER pointing at that
binary in `python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d`.
Run `python -B -W error -m unittest -v scripts.tests.test_durability_observer scripts.tests.test_power_cut_evidence scripts.tests.test_power_cut_capture`.

The kernel and page cache survived. Physical power loss and qualification
of the signed candidate remain open.
