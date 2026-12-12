import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const testsDir = path.dirname(fileURLToPath(import.meta.url));
const harborDir = path.resolve(testsDir, "..");

function loadBrowserScript(relativePath, sandbox) {
  const source = fs.readFileSync(path.join(harborDir, relativePath), "utf8");
  const runner = new Function("globalThis", "window", source);
  runner(sandbox, sandbox);
}

const sandbox = {};
loadBrowserScript("schema.js", sandbox);
loadBrowserScript("sample-data.js", sandbox);

const Schema = sandbox.HarborSchema;
const SampleData = sandbox.HarborSampleData;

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
  assert.equal(analysis.profile, "Economy KV");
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

test("all bundled sample projects pass strict emda-server Usage validation", () => {
  assert.ok(SampleData.SAMPLE_PROJECTS.length >= 4);
  const statuses = new Set();
  for (const sample of SampleData.SAMPLE_PROJECTS) {
    assert.equal(Schema.validateProjectId(sample.project), true, sample.project);
    const checked = Schema.validateUsageObject(sample.usage, sample.project);
    assert.equal(checked.ok, true, `${sample.project}: ${(checked.errors || []).join("; ")}`);
    statuses.add(Schema.analyzeUsage(checked.usage).status);
  }
  assert.deepEqual(
    [...statuses].sort(),
    ["critical", "elevated", "idle", "nominal"]
  );
});

test("example JSON fixtures pass parseUsageImport cleanly", () => {
  const singleText = fs.readFileSync(
    path.join(harborDir, "examples/single-project-usage.json"),
    "utf8"
  );
  const single = Schema.parseUsageImport(singleText, "single-project-usage.json");
  assert.equal(single.ok, true);
  assert.equal(single.format, "envelope");
  assert.equal(single.records.length, 1);

  const bundleText = fs.readFileSync(
    path.join(harborDir, "examples/multi-project-snapshot.json"),
    "utf8"
  );
  const bundle = Schema.parseUsageImport(bundleText, "multi-project-snapshot.json");
  assert.equal(bundle.ok, true);
  assert.equal(bundle.format, "bundle");
  assert.equal(bundle.records.length, 2);
});

test("static safety invariants: no innerHTML, no network, no project persistence, file:// compatible", () => {
  const appFiles = ["index.html", "styles.css", "schema.js", "sample-data.js", "app.js"];
  for (const file of appFiles) {
    const content = fs.readFileSync(path.join(harborDir, file), "utf8");
    assert.equal(
      /\b(innerHTML|outerHTML|insertAdjacentHTML|document\.write)\b/.test(content),
      false,
      `${file} must not use unsafe HTML injection APIs`
    );
    assert.equal(
      /\b(fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon)\b/.test(content),
      false,
      `${file} must not make network calls`
    );
    assert.equal(
      /\b(localStorage|sessionStorage|indexedDB|document\.cookie)\b/.test(content
        .replace('localStorage.getItem("emda.harbor.theme")', '')
        .replace('localStorage.setItem("emda.harbor.theme", picker.value)', '')),
      false,
      `${file} must not persist data`
    );
    assert.equal(
      /https?:\/\//i.test(content),
      false,
      `${file} must not reference remote URLs`
    );
  }
  const html = fs.readFileSync(path.join(harborDir, "index.html"), "utf8");
  assert.equal(
    /type\s*=\s*["']module["']/i.test(html),
    false,
    "index.html must use classic scripts so file:// opens without CORS errors"
  );
});

function createMockDom(html) {
  const byId = new Map();
  const docListeners = new Map();
  let activeElement = null;

  class MockText {
    constructor(text) {
      this.textContent = String(text);
    }
  }

  class MockElement {
    constructor(tagName, id = null) {
      this.tagName = tagName.toUpperCase();
      this.id = id;
      this.attrs = new Map();
      this.children = [];
      this.listeners = new Map();
      this.style = {setProperty(k,v){ this[k] = v; }};
      this.className = "";
      this.hidden = false;
      this.disabled = false;
      this.value = "";
      this.files = [];
      this.tabIndex = 0;
      this._text = "";
    }
    set textContent(v) {
      this._text = String(v);
      this.children = [];
    }
    get textContent() {
      if (this.children.length === 0) return this._text;
      return this.children.map((c) => c.textContent).join("");
    }
    setAttribute(k, v) {
      this.attrs.set(k, String(v));
    }
    getAttribute(k) {
      return this.attrs.has(k) ? this.attrs.get(k) : null;
    }
    appendChild(child) {
      this.children.push(child);
      return child;
    }
    replaceChildren(...nodes) {
      this._text = "";
      this.children = nodes;
    }
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }
    dispatch(type, event = {}) {
      event.preventDefault = event.preventDefault || (() => {});
      for (const fn of this.listeners.get(type) || []) fn(event);
    }
    click() {
      this.dispatch("click", {});
    }
    focus() {
      activeElement = this;
    }
    select() {}
    querySelector(selector) {
      const match = /^\[data-project-id="([^"]+)"\]$/.exec(selector);
      if (!match) return null;
      const target = match[1];
      const stack = [...this.children];
      while (stack.length) {
        const node = stack.shift();
        if (node instanceof MockElement) {
          if (node.getAttribute("data-project-id") === target) return node;
          stack.push(...node.children);
        }
      }
      return null;
    }
  }

  const idMatches = html.matchAll(/id="([^"]+)"/g);
  for (const m of idMatches) {
    const id = m[1];
    byId.set(id, new MockElement(id.includes("input") ? "input" : "div", id));
  }

  const document = {
    documentElement: {dataset:{}},
    get activeElement() {
      return activeElement;
    },
    getElementById: (id) => byId.get(id) || null,
    createElement: (tag) => new MockElement(tag),
    createTextNode: (text) => new MockText(text),
    addEventListener: (type, fn) => {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    dispatch: (type, event = {}) => {
      event.preventDefault = event.preventDefault || (() => {});
      for (const fn of docListeners.get(type) || []) fn(event);
    },
  };

  class MockFileReader {
    readAsText(file) {
      this.result = file.content;
      if (this.onload) this.onload();
    }
  }

  const appSandbox = {
    matchMedia: () => ({matches:false, addEventListener() {}}),
    HarborSchema: Schema,
    HarborSampleData: SampleData,
    document,
    FileReader: MockFileReader,
    Promise,
  };

  const appSource = fs.readFileSync(path.join(harborDir, "app.js"), "utf8");
  new Function("window", "document", "FileReader", appSource)(
    appSandbox,
    document,
    MockFileReader
  );

  return { byId, document };
}

async function runAsyncTests() {
  try {
    const html = fs.readFileSync(path.join(harborDir, "index.html"), "utf8");
    const { byId, document } = createMockDom(html);

    // 1. Boots in clearly labeled Sample mode with 5 projects and 0 imported
    assert.equal(byId.get("mode-sample-btn").getAttribute("aria-pressed"), "true");
    assert.equal(byId.get("mode-imported-btn").getAttribute("aria-pressed"), "false");
    assert.equal(byId.get("sample-count-badge").textContent, "5");
    assert.equal(byId.get("imported-count-badge").textContent, "0");
    assert.equal(byId.get("project-list").children.length, 5);
    assert.equal(byId.get("clear-imported-btn").disabled, true);
    assert.match(byId.get("detail-pane").textContent, /free-catalog-kv/);

    for (const choice of ["light", "dark", "system"]) {
      byId.get("appearance").value = choice;
      byId.get("appearance").dispatch("change");
      assert.equal(document.documentElement.dataset.theme, choice === "dark" ? "dark" : "light");
    }
    const [, sections, panel] = byId.get("detail-pane").children;
    for (const button of sections.children) {
      button.click();
      assert.equal(button.getAttribute("aria-pressed"), "true");
      assert.ok(panel.textContent.length > 0);
      if (button.textContent === "JSON") assert.ok(JSON.parse(panel.textContent).economy_data);
    }
    sections.children[0].click();

    // 2. Keyboard navigation selects next project
    byId.get("project-list").children[0].dispatch("keydown", { key: "ArrowDown" });
    assert.match(byId.get("detail-pane").textContent, /telemetry-ingest/);

    // 3. Search and status filtering work cleanly
    byId.get("project-search").value = "sandbox";
    byId.get("project-search").dispatch("input");
    assert.equal(byId.get("project-list").children.length, 1);
    assert.match(byId.get("detail-pane").textContent, /staging-sandbox/);

    // Escape clears search
    byId.get("project-search").focus();
    document.dispatch("keydown", { key: "Escape" });
    assert.equal(byId.get("project-list").children.length, 5);

    // 4. Imported mode is strictly separate from sample data
    byId.get("mode-imported-btn").click();
    assert.equal(byId.get("mode-imported-btn").getAttribute("aria-pressed"), "true");
    assert.match(byId.get("detail-pane").textContent, /Open a project snapshot/);

    // 5. Importing real example bundle populates Imported mode and preserves Sample mode
    const bundleContent = fs.readFileSync(
      path.join(harborDir, "examples/multi-project-snapshot.json"),
      "utf8"
    );
    byId.get("usage-file-input").files = [
      { name: "multi-project-snapshot.json", size: bundleContent.length, content: bundleContent },
    ];
    byId.get("usage-file-input").dispatch("change");
    await new Promise((r) => setTimeout(r, 0));

    assert.equal(byId.get("imported-count-badge").textContent, "2");
    assert.equal(byId.get("sample-count-badge").textContent, "5");
    assert.equal(byId.get("project-list").children.length, 2);
    assert.equal(byId.get("clear-imported-btn").disabled, false);
    assert.match(byId.get("detail-pane").textContent, /alpha/);

    // 6. Rejecting invalid JSON shows error alert without erasing imported data
    byId.get("usage-file-input").files = [
      { name: "bad.json", size: 32, content: '{"token":"secret","ok":true}' },
    ];
    byId.get("usage-file-input").dispatch("change");
    await new Promise((r) => setTimeout(r, 0));

    assert.equal(byId.get("import-feedback").hidden, false);
    assert.equal(byId.get("import-feedback").getAttribute("role"), "alert");
    assert.equal(byId.get("imported-count-badge").textContent, "2");

    // 7. Clear imported wipes imported projects cleanly
    byId.get("clear-imported-btn").click();
    assert.equal(byId.get("imported-count-badge").textContent, "0");
    assert.equal(byId.get("clear-imported-btn").disabled, true);
    assert.equal(byId.get("sample-count-badge").textContent, "5");

    passed += 1;
    console.log("PASS  app.js end-to-end UI flow (modes, keyboard nav, filter, import, validation, clear)");
  } catch (err) {
    failed += 1;
    console.error("FAIL  app.js end-to-end UI flow");
    console.error(err && err.stack ? err.stack : err);
  }

  console.log(`\n${passed} passed, ${failed} failed`);
  if (failed > 0) {
    throw new Error(`${failed} test(s) failed`);
  }
}

await runAsyncTests();
