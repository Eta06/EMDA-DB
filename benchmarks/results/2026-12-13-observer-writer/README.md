# Two-host process loss and writer identification

Built Linux x86-64 server sources at `5d318969` with
`cargo build --locked --release --features server,packed-sql --bin emda-server -j2`
in `rust@sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.
The remote and downloaded executables both hashed to
`22bfc8f0bdc399fb790cdeadb1418ce2eebb3ac5258b722d3f718b83dfcb98a8`.
The host evidence scripts and tests are at `4f4fd203`.

The [two-host drill](../../../docs/DURABILITY_OBSERVER.md#two-host-process-loss-drill)
used a macOS Python 3.15 observer and a disposable Linux worker over SSH.
Each row represents three fresh stores. Delivery can lag the trigger.

| Profile | Triggers | Recorded ACKs | Key positions verified |
|---|---|---|---|
| Ordinary | 8, 37, 96 | 9, 38, 97 | 768 |
| Economy | 8, 37, 96 | 9, 37, 97 | 768 |

All six recovered states matched the journal model for 287 acknowledged
operations. Each trial ended with one additional transport-unknown operation.
All six recovered its before-state. These operations remain unacknowledged.
[Reports](reports.jsonl) pin the SHA-256 of each [journal](journals/)
named by profile and trigger. Each restart verified 256 key positions.

[Linux tests](focused.log) passed 33/33 with EMDA_SERVER pointing to the
same build. Run `python -B -W error -m unittest -v scripts.tests.test_power_cut_capture scripts.tests.test_power_cut_evidence scripts.tests.test_durability_observer`
in `python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d`.
The descriptor test uses real Linux procfs. Pi device metadata is synthetic.
SIGKILL leaves the kernel and page cache alive. Hardware power loss and
qualification of the final signed candidate remain open.
