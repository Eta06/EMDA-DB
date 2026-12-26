# Harbor Web — Projects Usage Console

Inspect local usage snapshots offline, or connect a single project through
the local operator process. The two modes share the React and HeroUI views.

## Portable offline ZIP

From the repository root with Python 3.11 or newer, build the archive in
a new directory and check it against the source files.

```sh
python3 scripts/package_harbor_web.py --output-dir dist/harbor
python3 scripts/package_harbor_web.py --verify --output-dir dist/harbor
```

Extract the whole ZIP on Windows, macOS or Linux, then open `index.html`
in a browser. Offline mode reads exported snapshots. For live project
operations use the operator process below.

## Live operator mode (0.7 onward)

Run from a trusted checkout in a private interactive terminal on macOS or
Linux. Use Python 3.15 with hybrid TLS support, a trusted CA and an unscoped
project admin. Point the client at a running worker to inspect sleeping
storage without starting its systemd service. Connecting through ingress
can start a stopped worker.

```sh
python3.15 -I scripts/harbor_live.py --host 127.0.0.1 --port 8443 \
  --server-name worker.example.org --ca-file /path/to/ca.pem \
  --project alpha --credential operator --audit "$HOME/harbor-alpha.jsonl"
```

Enter the token at the prompt. Open the private link in a trusted browser.
The link grants control of this project while the process runs. Keep it out
of shared terminals, screenshots and browser sync. The fragment is removed
on load. Reloading requires opening the original link. Stop the process with
Ctrl-C when done. Never forward this loopback port or expose it through a proxy.

- The database token stays in the local process. The browser receives a
  temporary capability for the fixed project. It can refresh status and
  usage, wake storage, or request economy reclaim with zero extra quota.
  It cannot supply server paths, select another tenant or issue data queries.
- Status and usage are separate samples. Refresh does not extend the idle
  deadline. Wake starts a new interval. To change the interval, edit
  `idle_timeout_ms` in the worker configuration and restart it.
- Reclaim can block the project. Type its exact name to confirm. No automatic
  retries. After an uncertain result, refresh and check the worker before
  deciding whether further action is needed. A refresh alone cannot prove
  which generation committed. A malformed wake or reclaim receipt counts
  as an uncertain result. If refresh fails, Harbor keeps the previous
  snapshot visible and disables both actions until a refresh succeeds.
- The audit path must be a private regular file owned by the operator.
  A new file is created with mode 0600. Wake and reclaim record the project,
  credential ID, UTC timestamp, operation, request ID and outcome. An entry
  with only a start record is unresolved. The file is local, mutable and
  requires operator-managed rotation and protection.

Run the transport tests against a built server from the repository root.

```sh
EMDA_SERVER="$PWD/target/debug/emda-server" python3.15 -m unittest scripts/tests/test_harbor_live.py

# Include the live browser drill with local Chrome installed.
EMDA_SERVER="$PWD/target/debug/emda-server" HARBOR_BROWSER=1 \
  CHROME_BIN='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' \
  uv run --no-project --python 3.15 --with playwright==1.66.0 python -m unittest scripts.tests.test_harbor_live

# Use Playwright's own Firefox and WebKit binaries.
uv run --no-project --python 3.15 --with playwright==1.66.0 playwright install firefox webkit
for engine in firefox webkit; do
  EMDA_SERVER="$PWD/target/debug/emda-server" HARBOR_BROWSER=1 HARBOR_ENGINE="$engine" \
    uv run --no-project --python 3.15 --with playwright==1.66.0 \
    python -m unittest scripts.tests.test_harbor_live.Controls.test_tls
done
```

The browser drill uses disposable projects. It also closes the local HTTP
connection after a real reclaim has completed and again on the first manual
refresh. The browser must keep Wake and Reclaim locked until the next
successful refresh. The test checks the request sequence, audit entries,
stored bytes and the other project's idle state.


## Offline quickstart

Open `index.html` directly in a browser via `file://`—no build step, local server, or package install is required:

```sh
open apps/harbor/index.html
```

Or open the absolute path directly in your browser address bar (`file:///.../apps/harbor/index.html`).

### Importing real snapshots

Harbor opens directly to the local import onboarding screen—there is no bundled sample mode or placeholder project data in the shipped app.

- **Drag and drop** one or more `.json` files onto the project list or onboarding screen, or click **Import** / **Choose JSON files** to select local files with the native file picker. Close the project sheet first. While it is open, Harbor declines file drops across the window and shows an instruction inside the sheet.
- Every file is validated strictly against the `emda-server` `project_usage` schema before rendering.
- Imported snapshots stay strictly in memory for the current tab, are never persisted, and can be wiped at any time with **Clear** or by reloading the page.

To export a real local snapshot from a running `emda-server`, run `scripts/export_project_usage.py` or save the output of `client.project_usage()` (Python) / `client.projectUsage()` (Node.js) to a `.json` file, then drop or select it in Harbor.

From the repository root, export one project with an admin credential.
The script prompts for the token and creates a new owner-only file. For raw
snapshots the console uses the filename as the project label.

```sh
python3.15 -I scripts/export_project_usage.py --host 127.0.0.1 --port 7443 \
  --server-name localhost --ca-file /path/to/ca.pem --project demo \
  --credential operator --bundle demo.json
```

### Compare two snapshots

Keep `--bundle` on the export command above to include the project ID and UTC
capture time. Save two files with different names and import or drop the earlier
file first, then the later one. Select the project row marked with two bars.
In **Overview**, **Previous import** and **Current import** show each filename
and capture time. Each change is the current value minus the previous value.
When a change reaches 1 KiB in either direction, its exact signed byte count
appears beside the rounded value. Each pair of bars has its own scale.

**Imported out of time order** means the current snapshot was captured earlier.
Harbor keeps your import order. It compares only valid ISO timestamps with an
explicit offset (`Z` or `±HH:MM`). Equal instants show **Same capture time**.
Missing or unrecognized times don't trigger a warning. Times normally appear
in your local time zone. If two different captures would look identical or
appear in reverse order when clocks go back, Harbor shows both in UTC with
seconds and any fractional digits.

Harbor keeps only the current and previous imports for each project ID.
Only compare files from the same server environment. Identical project IDs
across hosts cannot be distinguished. Raw files use filename labels and cannot
supply a comparison baseline. Switching between normal and economy storage
also resets the baseline. Clear or reload to remove all snapshots.

Normal storage totals the logical data and SQL log sizes. Economy storage
uses the reported directory usage. Peak memory is the worker process high
water mark and can reset on restart. Exact byte counts appear alongside rounded
values when available. If either value is missing, the metric shows
**Not comparable** and the missing value reads **Not reported**.

### Appearance and navigation

Select System, Light or Dark. Only the theme choice is stored locally when
the browser permits it. Reduced motion follows your system setting. Select
a project to open its details. Switch between Overview, Storage, Compute
and JSON. The arrows in the panel move through the filtered projects in
the current sort order while keeping your selected section. On phones,
use Projects to return to the list.

The table starts with the highest usage first. Select a column heading to
sort. Space left refers to the resource shown under Highest usage.

### Keyboard navigation

- `/` — From the project list, focus the project search field
- `↑` / `↓` / `Home` / `End` — Move focus in the project list
- `Enter` — Open the focused project
- `Esc` — Close a panel or menu, clear the search field, dismiss notifications or reset filters

### Offline security & privacy boundaries

- **Zero network activity**: No `fetch`, `XMLHttpRequest`, `WebSocket`, CDN fonts, or remote assets.
- **Text rendering** — React displays imported strings and JSON as text. Application components never inject imported HTML.
- **No saved project data**: Files containing credential or server configuration keys (such as `token`, `credentials`, `tls_key`, or `store_key_file`) are rejected immediately without displaying their values.

---

## Supported JSON Schema

Harbor Web validates imports strictly against the real `emda-server` `project_usage` response structs defined in:

- `src/bin/emda_server/project/usage.rs` (`Usage`, `LogUsage`, `VolumeUsage`, `EconomyUsage`, `EconomyDiagnostics`)
- `src/bin/emda_server/project/usage/worker.rs` (`worker::Usage`)
- `src/bin/emda_server/project/request_cpu.rs` (`request_cpu::Snapshot`)
- `src/bin/emda_server/protocol.rs` (`Response::Success` / `Response::Rejected`)

Unknown keys inside `Usage` and its sub-objects are rejected. All byte, count, and microsecond fields must be non-negative safe integers.

### Accepted top-level import shapes

1. **Direct `Usage` object** (returned by Python `client.project_usage()` and Node.js `client.projectUsage()`):
   - Project ID is derived from the filename (e.g., `alpha.json` → `alpha`).

```json
{
  "data": {
    "records_file_bytes": 4096,
    "records_allocated_bytes": 4096,
    "log_limit_bytes": 8388608
  },
  "sql": {
    "records_file_bytes": 0,
    "records_allocated_bytes": 0,
    "log_limit_bytes": 1048576
  },
  "volume": null,
  "worker": null
}
```

2. **Protocol response envelope** (raw JSON response from `emda-server` to `{"op": "project_usage"}`):

```json
{
  "ok": true,
  "result": { "...Usage..." }
}
```

Rejected server responses (`{"ok": false, "error": "..."}`) are detected and reported with their server error code.

3. **Multi-project snapshot bundle** (for inspecting multiple projects from one file):

```json
{
  "projects": [
    {
      "project": "alpha",
      "captured_at": "2026-12-12T00:00:00Z",
      "usage": { "...Usage or { ok: true, result: Usage }..." }
    }
  ]
}
```

- `project` must match `emda-server`'s project identifier rule (`^[a-z0-9-]{1,48}$`) and be unique within the bundle.
- `captured_at` is optional (printable string, max 64 characters).

### `Usage` field reference

| Field | Type | Notes |
| --- | --- | --- |
| `data` | `LogUsage` (required) | `{ records_file_bytes, records_allocated_bytes, log_limit_bytes }` |
| `sql` | `LogUsage` (required) | `{ records_file_bytes, records_allocated_bytes, log_limit_bytes }` |
| `volume` | `VolumeUsage \| null` (required) | `{ capacity_bytes, used_bytes, available_bytes, limit_bytes }` with `0 < capacity_bytes <= limit_bytes` and `used_bytes, available_bytes <= capacity_bytes` |
| `worker` | `WorkerUsage \| null` (required) | `{ user_cpu_microseconds, system_cpu_microseconds, resident_bytes: uint \| null, peak_resident_bytes }` |
| `request_cpu` | `RequestCpu \| null` (optional) | `{ cpu_microseconds, sampled_requests }` (present when `measure_request_cpu: true`) |
| `economy_data` | `EconomyUsage \| null` (optional) | `{ limit_bytes, used_bytes, diagnostics?: EconomyDiagnostics \| null }` |
| `economy_data.diagnostics` | `EconomyDiagnostics \| null` (optional) | `{ index_cache_hits, index_cache_misses, index_cache_bytes, index_cache_limit_bytes, worker_read_bytes, worker_write_bytes, worker_merges, worker_folds }` |

### Derived quota status thresholds

Status badges are derived deterministically from the peak utilization ratio across applicable quotas. Economy projects use the shared economy data quota. Ordinary projects use the data and SQL log quotas. Both include the dedicated volume if present. Headroom measures unused bytes and does not deduct maintenance reserves.

- **Critical**: peak utilization `>= 90.0%`
- **Elevated**: peak utilization `>= 75.0%` and `< 90.0%`
- **Idle**: `0 B` recorded across `data`, `sql`, and `economy_data` (when below elevated threshold)
- **Nominal**: active stores with peak utilization `< 75.0%`

---

## Rebuilding the interface

Use Node.js 20 or later and npm from `apps/harbor`. Development dependencies
are pinned in `package-lock.json`. The build bundles React, HeroUI and the
Geist font for offline use.

```sh
npm ci
npm run build
```

Commit the generated files under `assets/` with source changes, including
the license notices. The build traces bundled JavaScript and CSS imports,
includes the inlined font, and checks package versions and license identifiers
against the lockfile. Live mode also serves the bundled notices at
`/assets/LICENSES.txt`. The checked-in build opens directly in a browser.

## Running tests

Targeted tests validate the schema parser, error paths, status classification, test-only JSON fixtures under `tests/fixtures/`, real-only shipped bundle invariants, and static offline/XSS/persistence invariants using either Node.js or Deno:

```sh
deno run --allow-read apps/harbor/tests/schema.test.mjs
# or with Node.js:
node apps/harbor/tests/schema.test.mjs
```

### Offline browser check

Run from the repository root with uv and Chrome installed. This test uses a
fresh browser context with networking disabled. It opens the local page in
both themes at phone, tablet and desktop widths, verifies the real-only
onboarding screen, exercises both native drag-and-drop and file-picker
imports using test-only fixtures from `tests/fixtures/`, compares two bundle
snapshots, rejects credential files without rendering secret values, and
verifies that imported records disappear on Clear and reload.

```sh
CHROME_BIN='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' \
  uv run --no-project --with playwright python apps/harbor/tests/browser.py \
  --screenshots target/ui-review
```

On other platforms set `CHROME_BIN` to the Chrome executable or omit it to
use Playwright's installed Chromium. To repeat the same offline and simulated
live checks in the other two engines, run these commands from the repo root
after installing the Harbor dependencies.

```sh
uv run --no-project --python 3.15 --with playwright==1.66.0 playwright install firefox webkit
for engine in firefox webkit; do
  HARBOR_A11Y=1 uv run --no-project --python 3.15 --with playwright==1.66.0 \
    python apps/harbor/tests/browser.py --engine "$engine" || exit 1
done
```

To test a portable ZIP, extract it first and set `HARBOR_APP_DIR` to the
directory containing its `index.html`. The browser opens the extracted
files directly. Test fixtures and axe-core still come from the checkout.

### Accessibility checks

After running `npm ci` in `apps/harbor`, run the browser check with
`HARBOR_A11Y=1` to include the same axe-core checks as the Linux job. Only
the test process loads axe-core. The shipped app does not include it.

The check covers onboarding, the project list, each detail tab, the live
workspace with simulated replies, reclaim confirmation and an ambiguous
write result. It runs across five viewport and color scheme combinations.
The keyboard checks cover focus after import, filter reset, Clear, and
closing project details. Live checks cover confirmation focus, the warning
associated with the confirmation field, cancellation and reopening with a
cleared field, keyboard focus inside the dialog during a blocking reclaim,
and focus on manual refresh after
an uncertain operation. A delayed reply must preserve focus if the operator
has already moved to another control.

The keyboard scenarios verify the requested forced-colors mode and use
[edge sampling](ACCESSIBILITY.md) in both normal and forced colors.
They check rendered keyboard indicators for at least 3:1 contrast against
adjacent surfaces and the unfocused state. The alert scenarios check that repeated failures,
progress and results reach a live region. Additional scenarios verify 200%–400%
zoom/reflow (`640×400 @2x`, `320×256 @4x`), 200% root font size at desktop and phone widths,
WCAG 1.4.12 text spacing, and
`prefers-reduced-motion: reduce` across offline views, live views, and the
reclaim confirmation dialog.

Automation fails on reported violations in the WCAG 2.0 and 2.1 A/AA
and 2.2 AA rule groups. If the scroll position obscures text, the test
centers the affected node and reruns inconclusive contrast checks, then
restores scroll positions. It keeps any original violations. It also checks
the computed colors of the JSON drawer and of enabled and hovered solid
action buttons against a 4.5:1 threshold. Remaining incomplete results
still need human review.
Before release, check reading order, focus visibility and announcements
with a screen reader. In particular, verify the operator hears that a
write result is unknown before attempting another action.

Current results and the remaining manual checks are in
[ACCESSIBILITY.md](ACCESSIBILITY.md).
