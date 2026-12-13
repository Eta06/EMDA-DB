# Published 0.9.0 Linux package

[Release](https://github.com/Eta06/EMDA-DB/releases/tag/v0.9.0) ·
[Build and publication](https://github.com/Eta06/EMDA-DB/actions/runs/49038248460) ·
[Verification summary](verification.json) · [Linux output](linux.log)

The annotated tag 74012732ec8f00842f550c47febbaf244ba4c08a resolves to
dc6ed8e403da002dd173d1ae54f40aa174f5e7d4. Downloaded both public files
after publication. Checked the GitHub asset digests, the package verifier
against the tagged source and the [provenance policy](../../../docs/LINUX_RELEASE.md#verify-and-install).
Each file passed with the release workflow and tag. Changing just the source
ref to refs/tags/v0.8.0 or just the signer workflow to ci.yml failed for each.
The summary records diagnostics and digests. Verify signatures independently
against GitHub.

On Atlas x86_64, verified the archive hashes before extraction and both inner
checksum lists. Used an isolated container with no external network, ext4
scratch, 2 CPUs, 256 MiB, no swap and Python image
`sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d`.
The published 0.9.0 server SHA-256 was
`60f1d0c1f1ffc544a6a0d77db87e9e983a7423e8ad91bfd705fba4fcf4f8e9b6`.

With EMDA_RELEASED_SERVER and EMDA_SERVER pointing at the extracted 0.8.0
and 0.9.0 servers, respectively, ran these commands from the tagged sources.

```sh
set -eu
python -B scripts/check_packaged_recovery.py
for bin in "$EMDA_RELEASED_SERVER" "$EMDA_SERVER"; do
  base=$(mktemp -d)
  python -B scripts/cross_host_restore.py create "$bin" "$base/archives" "$base/key"
  python -B scripts/cross_host_restore.py verify "$EMDA_SERVER" "$base/archives" "$base/key"
done
```

Both recovery drills ran. Each archive set passed ordinary and economy
restore, with unchanged hashes and six expected authentication refusals.
This was same-host recovery with process kills. Physical power loss,
cross-host transfer and deployment on a clean machine remain separate checks.

[One-hour simultaneous ordinary and economy endurance runs](endurance/)
