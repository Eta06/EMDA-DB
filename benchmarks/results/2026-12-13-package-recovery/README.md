# Two-host recovery with a development Linux package

The Linux worker was built from [source](source) at `2ba662ff` with the
[build script](build.sh). The package retains the Cargo version 0.9.0.
This is a private, unsigned development build after the 0.9.0 release.
No tag was created. The archive SHA-256 was
`9de6f8f993d1b4697fb5f92a30e2e42746ad7c395edd4475251ff98ed0c452b8`.
The [binary digest](BUILD-INFO.json) matched after unpacking on Linux
and again on the independent macOS observer.

## Results

[Six SIGKILL trials](observer.jsonl) verified 286 acknowledged mutations
against independent local journals. An SSH tunnel connected the Mac
observer to a fresh private Linux worker for each trial. A supervisor
terminated its own child while the recorder was active. The observer
required a transport-unknown result, pinned the journal digest and
compared 256 key states after restarting. The last unconfirmed mutation
was present in two trials and absent in four. The Linux kernel and page
cache survived. This does not test physical power loss.

| Profile | Trigger after ACK count | Actual ACK counts | State of uncertain mutation |
| --- | --- | --- | --- |
| Ordinary | 8, 37, 96 | 8, 37, 97 | after, after, before |
| Economy | 8, 37, 96 | 9, 38, 97 | before, before, before |

[Mac to Linux](linux-verify.json) and [Linux to Mac](mac-verify.json)
restored an ordinary project pair and a single economy archive, then
tested KV, document and SQL contents, new writes, economy reclaim and
restart. Each receiver refused six invalid cases without publishing a
destination. The Linux-to-Mac leg used an explicit fresh V2 witness.
The four archive hashes matched in each direction. The archives and keys
were ephemeral. Run `python3 check.py` in this folder to compare recorded
digests, outcomes and receipt counts. This does not re-execute the servers.

## Reproduction

Use a fresh disk-backed Linux lab, the pinned Docker images and an
independent Mac with Python 3.15, hybrid TLS and SSH forwarding. Use
only isolated test systems. From the repository root export the files
below into the Linux lab and a local directory named `mac`.

```sh
git archive 2ba662ff Cargo.toml Cargo.lock LICENSE NOTICE docs/LINUX_RELEASE.md \
  src examples tests/fixtures sdk/python scripts > source.tar
```

Copy `source`, `build.sh` and `linux-cross.sh` into the Linux lab, then
run `sh build.sh`. Copy the resulting tar.gz to the Mac, verify its digest
against the Linux build output, unpack it and check the server against
BUILD-INFO.json. From a disposable Mac directory holding the unpacked
package, the local source in `mac/`, `observer.sh` and `isolate.py`:

```sh
set -eu
umask 077
(cd mac && cargo build --release --locked --features server,packed-sql --bin emda-server)
cp mac/target/release/emda-server mac-server
python3.15 -B mac/scripts/cross_host_restore.py create "$PWD/mac-server" \
  "$PWD/mac-archives" "$PWD/mac-key" >mac-create.json
ssh "$host" "cd '$lab' && mkdir -m 700 cross"
scp -qr mac-key mac-archives "$host:$lab/cross/"
ssh "$host" "cd '$lab' && sh linux-cross.sh"
scp -qr "$host:$lab/cross/linux-*" .
python3.15 -B mac/scripts/cross_host_restore.py verify "$PWD/mac-server" \
  "$PWD/linux-archives" "$PWD/linux-key" --new-witness v2 >mac-verify.json
sh observer.sh "$host" "$lab"
```

Use a private remote path matching `/var/tmp/emda-run82.XXXXXXXX`.
The SSH launcher needs access to Docker and permission to create a
private subdirectory owned by UID 65534. The supervisor and server run
as that UID with no capabilities, read-only code, a writable scratch
mount and host networking for the loopback tunnel. Other load ran on
this host. These trials make no latency claims. Remove the disposable
labs, including both sets of synthetic archive keys, after verification.
