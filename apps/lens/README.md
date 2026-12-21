# Lens

A native macOS client for EMDA-DB. Save connection profiles, browse text
keys, edit JSON documents and run parameterized SQL. Writes require
explicit confirmation.

## Requirements

- macOS 14 or later and a Swift 6 toolchain (Xcode or Command Line Tools).
- Python 3.15 or later with an OpenSSL that supports X25519MLKEM768. It is not
  bundled, not even in the `.app`. Lens talks to the server through
  [bridge.py](bridge.py), which uses the SDK in [sdk/python](../../sdk/python).
- A running EMDA-DB server, its CA certificate, and a project credential ID with
  its 64-digit hex token.

## Run

Double-click `Lens.command` in Finder or launch from the repository root.

```sh
cd apps/lens
./run.sh
```

Lens picks the interpreter in this order:

1. `EMDA_LENS_PYTHON`
2. `/opt/homebrew/bin/python3.15` (Homebrew on Apple silicon)
3. `/usr/local/bin/python3.15` (Homebrew on Intel, or python.org)
4. `/Library/Frameworks/Python.framework/Versions/3.15/bin/python3.15` (python.org)
5. `python3` on `PATH`

It always runs Python in isolated mode (`-I`). The system `/usr/bin/python3` is too old.

```sh
EMDA_LENS_PYTHON=/path/to/python3.15 ./run.sh
```

A `run.sh` build uses `bridge.py` and the SDK from this checkout. It finds them
beside the `.build` directory, so do not pass `--scratch-path` elsewhere.

## Build an app

```sh
cd apps/lens
./package.sh
```

This makes a clean release build and writes `dist/Lens.app`. Move it anywhere,
such as `/Applications`. It carries its own copy of `bridge.py`, the Python SDK,
`LICENSE` and `NOTICE`, and reads nothing from the checkout. Rebuild to pick up
changes to any of them. It never uses another copy of the SDK: without the
bundled one it fails.

To include both Apple silicon and Intel slices, build a universal binary.
The [RC1 Intel graphics check](../../benchmarks/results/2026-12-21-rc1-review/#signed-mac-downloads) remains open.

```sh
./package.sh --universal
```

This cross-builds `arm64` and `x86_64` release slices, each targeting macOS 14,
and combines them with `lipo` into a single `Lens.app`. Without the flag,
`package.sh` still builds for this Mac's architecture only. Set `LENS_DIST` or
`LENS_SCRATCH` to redirect the output directory or the Swift build scratch. A custom output directory must not already contain `Lens.app`.

`package.sh` renders the Finder icon from the same artwork as the Dock icon, so
no image file is kept in the repository.

The Mac running the app still needs Python 3.15 from the list above. An app
opened from Finder does not see your shell's variables or `PATH`. To use another
interpreter, start it like this:

```sh
open --env EMDA_LENS_PYTHON=/path/to/python3.15 /Applications/Lens.app
```

To see which interpreter and bridge an app will use:

```sh
/Applications/Lens.app/Contents/MacOS/Lens --check-runtime
```

It starts the bridge once and sets up TLS without connecting anywhere. It runs
from your shell, so your `PATH` and `EMDA_LENS_PYTHON` apply.

The default local build is only ad-hoc signed. It has no Developer ID signature and is not
notarized, so Gatekeeper can block a copy downloaded or received from elsewhere.

### Distribute outside this Mac (manual)

Nothing in this repository signs or notarizes Lens. To distribute it you need an
Apple Developer Program membership, a Developer ID Application certificate in
your keychain, Xcode or its Command Line Tools, and a `notarytool` keychain
profile (`xcrun notarytool store-credentials`). Replace `TEAMID1234`, `NAME` and
`PROFILE` below, and keep the order:

1. Finish `./test_app.sh` first. It and `package.sh` replace `dist/Lens.app`,
   so sign a copy:

   ```sh
   mkdir release
   ditto dist/Lens.app release/Lens.app
   ```

2. Sign with the hardened runtime and a secure timestamp:

   ```sh
   codesign --force --options runtime --timestamp \
       --sign "Developer ID Application: NAME (TEAMID1234)" release/Lens.app
   ```

3. Submit a ZIP to Apple, wait for `Accepted`, then staple the ticket to the app:

   ```sh
   ditto -c -k --keepParent release/Lens.app release/submit.zip
   xcrun notarytool submit release/submit.zip --keychain-profile PROFILE --wait
   xcrun stapler staple release/Lens.app
   ```

4. From the matching source checkout, test and export the download. Use the
   same test server setup as step 1. Keep the stapled app in a directory
   without an existing `Lens.zip`.

   ```sh
   ./test_app.sh --distribution TEAMID1234 release/Lens.app
   ```

   This skips the rebuild. It verifies the supplied app, makes a temporary
   ZIP, verifies its extracted copy before launch and runs the packaged
   checks including the minimal Finder environment and TLS bridge tests.
   Damaged-copy and ad-hoc signing tests run only in step 1. On success it
   exports the tested ZIP as `release/Lens.zip` and prints its SHA-256.
   Keep that digest. The earlier `submit.zip` lacks the stapled ticket.

5. Download that ZIP in a browser on another Mac with Python 3.15.
   Compare its SHA-256 with the recorded digest, open Lens from
   Finder and connect to a test server. Record the signing team, package digest, macOS version
   and connection result.

`verify_distribution.sh` changes nothing. It requires a valid strict signature, a
Developer ID certificate of the given team, the bundle identifier from
`Info.plist`, the hardened runtime, a stapled ticket, and Gatekeeper reporting
`Notarized Developer ID`. It rejects ad-hoc builds, and it also fails if a tool is
missing or Gatekeeper is off. `stapler` and Gatekeeper may contact Apple.

## Use

Pick System, Light or Dark in the appearance control. Lens remembers your
choice and respects the macOS Reduce Motion setting.

Fill in the profile, choose the CA certificate, paste the token and press Return.
Lens authenticates with `project_ping` on 0.7 servers. Older servers use a
KV probe, which may wake storage. For a scoped credential on those servers,
enter a readable key prefix. The prefix stays in memory until disconnect.
A successful check does not imply access to all workspaces.

Choose **Browse** on an unsharded server running 0.7 or later. Search by
prefix, then use Next and Previous to page through up to 40 key names at a
time. Select a key to read its value. A restricted credential needs read
access to the entire prefix. Each page reflects the current store and can
change while you browse. Exact-key lookup still works on older servers.

### Editing

Editing is always an explicit, confirmed step; browsing and reading never change
anything. When a key's value is on screen, **Edit** replaces it and **Delete**
removes the key. When a lookup reports no value, **Create** adds the key. Each of
these opens a confirmation that spells out the exact key, project and server, and
checks the original bytes on the server at commit time. Creation requires a
missing key. If another writer changes the value, close the editor, read the
key again and decide how to merge your draft. Requires an unsharded server
with 0.8 conditional edits. Lens never falls back to unconditional writes.

Values are UTF-8 text, up to 128 KiB. A key whose stored value is binary cannot
be read as text, so it is never offered for editing through this text UI.

A write is attempted once and never retried automatically. If the result cannot
be confirmed — a timeout, a cancelled process, or a server that could not say
either way — Lens reports that the change **may or may not** have applied and asks
you to re-read the key before editing it again. Re-reading shows the stored value
so you can decide what to do; neither the token nor the value appears in these
messages.

### Documents and SQL

Use **Documents** to look up a JSON object by collection name and exact ID.
Create an empty collection or enter a document to insert, replace or delete.
Actions on a result use its original collection and ID. If you edit the
lookup fields, run the lookup again to work on the new document. A replacement
sends the whole object and can overwrite a concurrent change. JSON keys must be unique. Lens rejects
non-finite numbers and limits the body to 256 KiB. The encoded request must
also fit the server frame. Configure typed schemas through the SDK.

In **SQL**, enter one statement and optionally a JSON array of positional
parameters. For example, use `SELECT id FROM items WHERE id = ?` with
`[42]`. **Run** uses the server-enforced read-only operation. **Run as write**
shows the full statement, parameters and destination before sending.
Lens warns when the current statement or parameters differ from those used
for the displayed result. Editing the query does not run it again.
Read the current state after an interrupted operation. Do not repeat an
uncertain write blindly. Changing workspace discards its unsaved editor.

Economy workers require `economy_documents` and `economy_sql` respectively.
Roles, table and collection scopes, row filters, quotas and SQL limits are
enforced on the server.

| Shortcut | Action |
| --- | --- |
| ⌘1 / ⌘2 / ⌘3 | Keys / Documents / SQL |
| ⌘Return in SQL | Run read-only |
| ⇧⌘N in Documents | Create a collection |
| Tab / Shift-Tab | Move between fields |
| Return | Connect, or inspect the key |
| Esc | Cancel a connection attempt |
| ⌘N, ⌘D | New or duplicate profile |
| ⇧⌘[ , ⇧⌘] | Previous or next profile |
| ⌘K | Focus the key field |
| ⌘B | Browse keys |
| ⌘[ / ⌘] in Browse | Previous / next page |
| ⌘R, ⇧⌘C | Refresh or copy the value |
| ⌘E | Edit the value, or create a missing key |
| ⌘Return in a value or document editor | Open the confirmation dialog |
| ⇧⌘D | Disconnect |

Selecting another profile disconnects. Tab reaches buttons only when macOS
Keyboard navigation is turned on in System Settings. Tab and Shift-Tab
leave multiline editors without changing the draft. Use ⌘⌫ for text editing.
To delete a document by ID, use the
Delete button next to the lookup controls and review the target in the dialog.

## Data handling

Profiles are saved to `~/Library/Application Support/EMDA Lens/profiles.json`
(mode 0600). The token is never saved and is not put in process arguments or the
environment. It reaches the bridge through a pipe and stays in app memory until
you disconnect. Values are not cached to disk, and a value you type for a write
travels to the bridge the same way, through the pipe, never on the command line.
Copy puts the value on the system pasteboard.

## Build and test

```sh
(cd ../.. && cargo build --locked --features server --bin emda-server)
swift build
./test.sh
./run.sh --snapshot-theme light --snapshot /tmp/lens-light.png
./run.sh --snapshot-theme dark --snapshot /tmp/lens-dark.png
./test_app.sh
```

`test_app.sh` packages the app, extracts its ZIP into a temporary folder and runs it with
reads of the checkout and access to saved user profiles blocked
(`--check-runtime`, including under a Finder-like minimal `PATH`,
`--check-accessibility`, both snapshots and the icon export). It verifies
`Info.plist`, bundled legal/SDK files, system-only dynamic library linkage,
an empty SwiftPM dependency list and standard-library-only static Python
imports apart from the bundled SDK. Dynamic Python imports are outside this
check. The suite also verifies strict code signing, PNG snapshot dimensions and light/dark difference, icon
sizes, and that copies missing the bundled SDK or `bridge.py` fail closed. It
then runs the server tests against the moved app's bridge. Set
`LENS_SNAPSHOT_DIR` to an existing folder to keep the snapshots. Pass
`--universal` to run the whole suite against a universal package; it then also
asserts the moved binary contains both the `arm64` and `x86_64` slices.

A second temporary copy gets an ad-hoc hardened runtime signature. The suite
checks its runtime, accessibility tree and seal without contacting Apple.
It also runs `test_distribution.sh`, which you can run alone after `package.sh`.
That checks offline that `verify_distribution.sh` rejects the ad-hoc app and an
edited copy. The other cases use stub tools, so no real Developer ID app is tested.

### Manual accessibility checks

The Swift tests exercise conflict and unconfirmed responses with a simulated
bridge, and `--check-accessibility` audits the packaged app's offscreen
accessibility tree, multiline editor Tab exit and theme contrast. Automated
checks still do not verify live VoiceOver speech and announcements, interactive
SwiftUI focus traversal across modals/sheets, or OS Reduce Motion behavior.
Use a disposable project and test credentials for these checks.

- With Keyboard navigation on, move through each editor in both directions.
  Check that Tab leaves the draft intact, Escape dismisses the confirmation
  without writing, and ⌘[ and ⌘] change pages in Browse.
- With VoiceOver on, check the certificate picker and token validation hint.
  With an existing result displayed, press ⌘⌫ in the key, collection and ID
  fields. Check that text editing works without a deletion dialog. Use the
  displayed result’s Delete button and cancel. Verify the target separately
  for deletion by entered ID. Listen for confirmed saves, deletes, absent
  documents and SQL row counts. Refusals must never announce success.
- Change a test key from another client while its editor is open. Confirm
  the stale edit and check that VoiceOver reaches the conflict message and
  the draft stays available. With a simulated unconfirmed response, check
  that the spoken guidance names the correct workspace action. Verify the
  stored state before any further write.
- With Reduce Motion on, check the connection route, invalid-field feedback,
  key browser loading indicator and appearance switch for motion.

## Limitations

- KV edits operate on one key at a time. Documents require an exact ID.
  SQL follows the server subset. No multi-statement editor transactions.
- Values must be UTF-8 text, at most 128 KiB. Binary values are reported, not
  shown, and cannot be edited through this text UI.
- The comparison checks content, so a value changed and then restored to the
  same bytes still matches. Document and SQL writes use their own contracts.
  Writes are never retried automatically, and an unconfirmed result is reported
  as such rather than guessed.
- `host` must be an IP address.
- Each request starts a Python process and a new TLS connection. "Connected"
  means the last check succeeded, not that a socket is held open.
- `package.sh` builds for the host architecture only unless `--universal` is
  passed. On an Apple-silicon Mac without Rosetta 2 the x86_64 slice of a
  universal build is built and sealed but not executed.
- `package.sh` does not add a Developer ID signature or notarization. There is no
  installer or updater.
- Python and OpenSSL are not bundled.
- The `.app` and `run.sh` share saved profiles but remember the appearance
  choice separately.
