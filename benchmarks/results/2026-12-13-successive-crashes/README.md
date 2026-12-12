# Successive writer crashes during an upgrade

Both ordinary and economy retained the acknowledged KV, document and
SQL edits through three SIGKILLs per profile on each platform. The last
kill followed a separate session reading a new two-row SQL revision.
Both rows recovered at that revision. An untouched third row retained its
original value. The writer never read the final reply in any of the three
processes. No ambiguous mutation was retried.

| Platform | Released writer | Candidate writer | Evidence |
|---|---|---|---|
| Atlas Linux x86-64, ext4 | Published 0.8.0 | Published 0.9.0-alpha.1 | [Linux report](linux.json) |
| macOS arm64 | v0.8.0 debug | 773da30f release profile | [Mac report](mac.json) |

The first writer sent a 64 KiB KV overwrite immediately before process
loss. The driver preserved the stopped generation and upgraded a copy.
The economy copy went through grant-zero reclaim and restart. After new
acknowledged writes, the second writer sent a two-row SQL update from
revision 1 to 2 immediately before process loss. In both reports the KV
value stayed at its old value and the SQL rows stayed at 1. Both outcomes
remained stable at clean restart. The execution points of those two
requests are unknown. Either complete outcome would be legal.

The third writer sent a new two-row update to revision 3. A second TLS
session saw 3 on both rows before the writer process was killed. Recovery
had to return 3 on both rows. This check exercises a visible change without
a received write acknowledgement. It cannot place the kill inside a disk
write. The OS and page cache survived all three kills.

## Reproduction

Follow the [upgrade drill](../../../docs/UPGRADE_DRILL.md#successive-writer-crashes).
Run the mandatory tests and capture a separate run for the JSON report.

```sh
python3.15 -B scripts/check_packaged_recovery.py
python3.15 -B scripts/crash_upgrade_drill.py "$EMDA_RELEASED_SERVER" "$EMDA_SERVER"
```

Set the two environment variables to the respective executables. The
reports include SHA-256 digests of both binaries. On Linux we checked
the outer archive digests against 625c1c18…bfdcd094 for 0.8.0 and
4374a491…e4b4a259 for the [alpha](../2026-12-12-09-alpha), then verified
both inner SHA256SUMS files. The test container used
`python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d`,
Python 3.15.3 and OpenSSL 3.5.10 with no external network, two CPUs,
256 MiB and no swap. A private ext4 directory was mounted at /tmp.
The preserved trees retained two Linux extended attributes in ordinary
and one in economy. On Mac we built both binaries with Rust 1.100.0
and `--locked --features server,packed-sql`, adding `--release` for the
candidate. Python 3.15.2 used OpenSSL 4.1.0. The Mac binary includes
changes since the published Linux alpha. Repeat with each shipping build.
