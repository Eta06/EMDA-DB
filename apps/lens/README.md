# Lens

A native macOS client for EMDA-DB. This first slice saves named connection
profiles and inspects UTF-8 key/value entries. It never writes to the server.

## Requirements

- macOS 14 or later and a Swift 6 toolchain (Xcode or Command Line Tools).
- Python 3.15 or later with an OpenSSL that supports X25519MLKEM768. Lens talks
  to the server through [bridge.py](bridge.py), which uses the SDK in
  [sdk/python](../../sdk/python).
- A running EMDA-DB server, its CA certificate, and a project credential ID with
  its 64-digit hex token.

## Run

Double-click `Lens.command` in Finder or launch from the repository root.

```sh
cd apps/lens
./run.sh
```

Lens picks the interpreter in this order: `EMDA_LENS_PYTHON`,
`/opt/homebrew/bin/python3.15`, then `python3` on `PATH`. It always runs Python in
isolated mode (`-I`). The system `/usr/bin/python3` is too old.

```sh
EMDA_LENS_PYTHON=/path/to/python3.15 ./run.sh
```

The bridge is found next to the sources the app was built from, so keep the
checkout in place after building.

## Use

Pick System, Light or Dark in the appearance control. Lens remembers your
choice and respects the macOS Reduce Motion setting.

Fill in the profile, choose the CA certificate, paste the token and press Return.
Lens issues one read of a random key to check KV permissions. This can wake
a sleeping project. It works with a read credential and does not need admin
status access. Enter an exact key to inspect a value.

| Shortcut | Action |
| --- | --- |
| Tab / Shift-Tab | Move between fields |
| Return | Connect, or inspect the key |
| Esc | Cancel a connection attempt |
| ⌘N, ⌘D | New or duplicate profile |
| ⇧⌘[ , ⇧⌘] | Previous or next profile |
| ⌘K | Focus the key field |
| ⌘R, ⇧⌘C | Refresh or copy the value |
| ⇧⌘D | Disconnect |

Selecting another profile disconnects. Tab reaches buttons only when macOS
Keyboard navigation is turned on in System Settings.

## Data handling

Profiles are saved to `~/Library/Application Support/EMDA Lens/profiles.json`
(mode 0600). The token is never saved and is not put in process arguments or the
environment. It reaches the bridge through a pipe and stays in app memory until
you disconnect. Values are not cached to disk. Copy puts the value on the system
pasteboard.

## Build and test

```sh
(cd ../.. && cargo build --locked --features server --bin emda-server)
swift build
./test.sh
./run.sh --snapshot-theme light --snapshot /tmp/lens-light.png
./run.sh --snapshot-theme dark --snapshot /tmp/lens-dark.png
```

## Limitations

- KV reads by exact key only. There is no key listing, SQL, document browser or
  any write operation.
- Values must be UTF-8. Binary values are reported, not shown.
- `host` must be an IP address.
- Each request starts a Python process and a new TLS connection. "Connected"
  means the last check succeeded, not that a socket is held open.
- Run from source. There is no signed or bundled `.app`.
