import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const testsDir = path.dirname(fileURLToPath(import.meta.url));
const harborDir = path.resolve(testsDir, "..");
const fixturesDir = path.join(testsDir, "fixtures");

function loadBrowserScript(relativePath, sandbox) {
  const source = fs.readFileSync(path.join(harborDir, relativePath), "utf8");
  const runner = new Function("globalThis", "window", source);
  runner(sandbox, sandbox);
}

const sandbox = {};
loadBrowserScript("schema.js", sandbox);

const Schema = sandbox.HarborSchema;

let passed = 0;
let failed = 0;

function test(name, fn) {
  try {
    fn();
    passed += 1;
    console.log(`PASS  ${name}`);
  } catch (err) {
    failed += 1;
    console.error(`FAIL  ${name}`);
    console.error(err && err.stack ? err.stack : err);
  }
}

test("accepts exact uninitialized Usage payload from tests/service.rs", () => {
  const payload = {
    data: { records_file_bytes: 0, records_allocated_bytes: 0, log_limit_bytes: 4096 },
    sql: { records_file_bytes: 0, records_allocated_bytes: 0, log_limit_bytes: 16384 },
    volume: null,
    worker: null,
  };
  const parsed = Schema.parseUsageImport(JSON.stringify(payload), "alpha.json");
  assert.equal(parsed.ok, true);
  assert.equal(parsed.format, "usage");
  assert.equal(parsed.records.length, 1);
  assert.equal(parsed.records[0].project, "alpha");
  assert.deepEqual(parsed.records[0].usage, payload);

  const analysis = Schema.analyzeUsage(parsed.records[0].usage);
  assert.equal(analysis.status, "idle");
  assert.equal(analysis.hasWorker, false);
  assert.equal(analysis.hasVolume, false);
});

test("accepts protocol response envelope with full optional fields", () => {
  const envelope = {
    ok: true,
    result: {
      data: { records_file_bytes: 4096, records_allocated_bytes: 4096, log_limit_bytes: 8388608 },
      sql: { records_file_bytes: 0, records_allocated_bytes: 0, log_limit_bytes: 1048576 },
      volume: {
        capacity_bytes: 511705088,
        used_bytes: 104857600,
        available_bytes: 380000000,
        limit_bytes: 536870912,
      },
      worker: {
        user_cpu_microseconds: 120000,
        system_cpu_microseconds: 45000,
        resident_bytes: null,
        peak_resident_bytes: 48234496,
      },
      request_cpu: {
        cpu_microseconds: 85000,
        sampled_requests: 16,
      },
      economy_data: {
        limit_bytes: 268435456,
        used_bytes: 246513664,
        diagnostics: {
          index_cache_hits: 900,
          index_cache_misses: 100,
          index_cache_bytes: 4194304,
          index_cache_limit_bytes: 8388608,
          worker_read_bytes: 10485760,
          worker_write_bytes: 5242880,
          worker_merges: 3,
          worker_folds: 1,
        },
      },
    },
  };
  const parsed = Schema.parseUsageImport(JSON.stringify(envelope), "Free_Eco_01.json");
  assert.equal(parsed.ok, true);
  assert.equal(parsed.format, "envelope");
  assert.equal(parsed.records[0].project, "free-eco-01");
  assert.equal(parsed.records[0].usage.worker.resident_bytes, null);

  const analysis = Schema.analyzeUsage(parsed.records[0].usage);
  assert.equal(analysis.status, "critical");
  assert.equal(analysis.hasEconomy, true);
  assert.equal(analysis.hasRequestCpu, true);
  assert.equal(analysis.profile, "Economy");
});

test("economy pressure excludes ordinary log limits", () => {
  const usage = {
    data: { records_file_bytes: 7319, records_allocated_bytes: 8192, log_limit_bytes: 4096 },
    sql: { records_file_bytes: 0, records_allocated_bytes: 0, log_limit_bytes: 4096 },
    economy_data: { used_bytes: 9376, limit_bytes: 16777216 },
    volume: null, worker: null,
  };
  const analysis = Schema.analyzeUsage(usage);
  assert.equal(analysis.status, "nominal");
  assert.deepEqual(analysis.meters.map(m => m.key), ["economy_data"]);
  assert.equal(analysis.peakMeter.ratio, 9376 / 16777216);
});

test("rejects emda-server error envelope with server failure code", () => {
  const parsed = Schema.parseUsageImport(
    JSON.stringify({ ok: false, error: "forbidden" }),
    "denied.json"
  );
  assert.equal(parsed.ok, false);
  assert.match(parsed.errors[0], /forbidden/);
});

test("rejects unknown fields, negative numbers, floats, and invalid volume invariants", () => {
  const withUnknown = {
    data: { records_file_bytes: 0, records_allocated_bytes: 0, log_limit_bytes: 4096, extra: 1 },
    sql: { records_file_bytes: 0, records_allocated_bytes: 0, log_limit_bytes: 4096 },
    volume: null,
    worker: null,
  };
  const r1 = Schema.validateUsageObject(withUnknown);
  assert.equal(r1.ok, false);
  assert.ok(r1.errors.some((e) => e.includes("data.extra")));

  const withFloatAndBadVolume = {
    data: { records_file_bytes: 12.5, records_allocated_bytes: -1, log_limit_bytes: 4096 },
    sql: { records_file_bytes: 0, records_allocated_bytes: 0, log_limit_bytes: 4096 },
    volume: {
      capacity_bytes: 2000,
      used_bytes: 2500,
      available_bytes: 100,
      limit_bytes: 1000,
    },
    worker: null,
  };
  const r2 = Schema.validateUsageObject(withFloatAndBadVolume);
  assert.equal(r2.ok, false);
  assert.ok(r2.errors.some((e) => e.includes("records_file_bytes")));
  assert.ok(r2.errors.some((e) => e.includes("records_allocated_bytes")));
  assert.ok(r2.errors.some((e) => e.includes("capacity_bytes cannot exceed limit_bytes")));
  assert.ok(r2.errors.some((e) => e.includes("used_bytes cannot exceed capacity_bytes")));
});

test("refuses server/credential config files without echoing secret values", () => {
  const fakeConfig = {
    projects: [
      {
        id: "alpha",
        credentials: [{ id: "admin", token: "SUPER-SECRET-TOKEN-VALUE-999" }],
      },
    ],
  };
  const parsed = Schema.parseUsageImport(JSON.stringify(fakeConfig), "server.json");
  assert.equal(parsed.ok, false);
  assert.match(parsed.errors[0], /Refused file containing credential or server config key/);
  assert.equal(parsed.errors.join(" ").includes("SUPER-SECRET-TOKEN-VALUE-999"), false);
});

test("validates multi-project bundle and rejects duplicate project IDs", () => {
  const usage = {
    data: { records_file_bytes: 800, records_allocated_bytes: 4096, log_limit_bytes: 1000 },
    sql: { records_file_bytes: 0, records_allocated_bytes: 0, log_limit_bytes: 1000 },
    volume: null,
    worker: null,
  };
  const bundle = {
    projects: [
      { project: "alpha", usage },
      { project: "alpha", usage },
    ],
  };
  const dup = Schema.parseUsageImport(JSON.stringify(bundle), "bundle.json");
  assert.equal(dup.ok, false);
  assert.ok(dup.errors.some((e) => e.includes("duplicated")));

  const badId = Schema.parseUsageImport(
    JSON.stringify({ projects: [{ project: "Bad_ID!", usage }] }),
    "bundle.json"
  );
  assert.equal(badId.ok, false);
  assert.ok(badId.errors.some((e) => e.includes("1-48 lowercase")));
});

test("classifies elevated and nominal thresholds accurately", () => {
  const elevated = Schema.analyzeUsage({
    data: { records_file_bytes: 760, records_allocated_bytes: 4096, log_limit_bytes: 1000 },
    sql: { records_file_bytes: 0, records_allocated_bytes: 0, log_limit_bytes: 1000 },
    volume: null,
    worker: null,
  });
  assert.equal(elevated.status, "elevated");

  const nominal = Schema.analyzeUsage({
    data: { records_file_bytes: 400, records_allocated_bytes: 4096, log_limit_bytes: 1000 },
    sql: { records_file_bytes: 0, records_allocated_bytes: 0, log_limit_bytes: 1000 },
    volume: null,
    worker: null,
  });
  assert.equal(nominal.status, "nominal");
});

test("test-only sample bundle fixture passes strict validation and covers all statuses", () => {
  const text = fs.readFileSync(path.join(fixturesDir, "sample-bundle.json"), "utf8");
  const parsed = Schema.parseUsageImport(text, "sample-bundle.json");
  assert.equal(parsed.ok, true, (parsed.errors || []).join("; "));
  assert.equal(parsed.format, "bundle");
  assert.equal(parsed.records.length, 5);
  const statuses = new Set();
  for (const record of parsed.records) {
    assert.equal(Schema.validateProjectId(record.project), true, record.project);
    statuses.add(Schema.analyzeUsage(record.usage).status);
  }
  assert.deepEqual(
    [...statuses].sort(),
    ["critical", "elevated", "idle", "nominal"]
  );
});

test("test-only single and multi-project JSON fixtures pass parseUsageImport cleanly", () => {
  const singleText = fs.readFileSync(
    path.join(fixturesDir, "single-project-usage.json"),
    "utf8"
  );
  const single = Schema.parseUsageImport(singleText, "single-project-usage.json");
  assert.equal(single.ok, true);
  assert.equal(single.format, "envelope");
  assert.equal(single.records.length, 1);

  const bundleText = fs.readFileSync(
    path.join(fixturesDir, "multi-project-snapshot.json"),
    "utf8"
  );
  const bundle = Schema.parseUsageImport(bundleText, "multi-project-snapshot.json");
  assert.equal(bundle.ok, true);
  assert.equal(bundle.format, "bundle");
  assert.equal(bundle.records.length, 2);
});

test("application sources use text rendering and only persist the theme", () => {
  const sources = [
    "index.html", "theme.js", "schema.js",
    ...fs.readdirSync(path.join(harborDir, "src")).map((name) => "src/" + name),
  ];
  for (const file of sources) {
    let source = fs.readFileSync(path.join(harborDir, file), "utf8");
    if (file === "theme.js") {
      assert.match(source, /var KEY = "emda\.harbor\.theme"/);
      source = source.replace("localStorage.getItem(KEY)", "")
        .replace("localStorage.setItem(KEY, next)", "");
    }
    assert.doesNotMatch(source,
      /\b(innerHTML|dangerouslySetInnerHTML|outerHTML|insertAdjacentHTML|document\.write)\b/, file);
    assert.doesNotMatch(source,
      /\b(localStorage|sessionStorage|indexedDB|document\.cookie)\b/, file);
    assert.doesNotMatch(source,
      /\b(fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon)\b/, file);
    assert.doesNotMatch(source.replaceAll("http://www.w3.org/2000/svg", ""), /https?:\/\//i, file);
  }
});

test("shipped app omits sample mode, sample-data.js, examples/, and fake projects", () => {
  assert.equal(fs.existsSync(path.join(harborDir, "sample-data.js")), false);
  assert.equal(fs.existsSync(path.join(harborDir, "examples")), false);

  const shippedFiles = [
    "index.html",
    "theme.js",
    "schema.js",
    "assets/harbor.js",
    "assets/harbor.css",
    ...fs.readdirSync(path.join(harborDir, "src")).map((name) => "src/" + name),
  ];
  const forbidden = [
    "HarborSampleData",
    "SAMPLE_PROJECTS",
    "sample-data.js",
    "free-catalog-kv",
    "telemetry-ingest",
    "harbor-ledger",
    "eu-billing-sql",
    "staging-sandbox",
  ];
  for (const file of shippedFiles) {
    const content = fs.readFileSync(path.join(harborDir, file), "utf8");
    for (const token of forbidden) {
      assert.equal(content.includes(token), false, `${file} must not reference ${token}`);
    }
  }
});

test("file:// entry loads local, prebuilt assets and disallows network connections", () => {
  const html = fs.readFileSync(path.join(harborDir, "index.html"), "utf8");
  assert.match(html, /connect-src 'none'/);
  assert.doesNotMatch(html, /type\s*=\s*["']module["']/i);
  for (const file of ["assets/harbor.js", "assets/harbor.css", "theme.js", "schema.js"]) {
    assert.ok(html.includes("./" + file), file);
    assert.ok(fs.statSync(path.join(harborDir, file)).size > 0, file);
  }
});

console.log(`\n${passed} passed, ${failed} failed`);
if (failed) throw new Error(`${failed} test(s) failed`);
