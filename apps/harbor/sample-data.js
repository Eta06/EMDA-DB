(function (root) {
  "use strict";

  var SAMPLE_PROJECTS = Object.freeze([
    Object.freeze({
      project: "free-catalog-kv",
      sourceFile: "Bundled sample · Economy KV worker",
      format: "sample",
      capturedAt: "Sample snapshot (illustrative)",
      note: "Economy tier KV project approaching its 256 MiB quota with open block-cache and maintenance diagnostics.",
      usage: Object.freeze({
        data: Object.freeze({
          records_file_bytes: 6291456,
          records_allocated_bytes: 6295552,
          log_limit_bytes: 8388608,
        }),
        sql: Object.freeze({
          records_file_bytes: 0,
          records_allocated_bytes: 0,
          log_limit_bytes: 1048576,
        }),
        volume: Object.freeze({
          capacity_bytes: 511705088,
          used_bytes: 274726912,
          available_bytes: 210763776,
          limit_bytes: 536870912,
        }),
        worker: Object.freeze({
          user_cpu_microseconds: 18420900,
          system_cpu_microseconds: 3142600,
          resident_bytes: 41287680,
          peak_resident_bytes: 56623104,
        }),
        request_cpu: Object.freeze({
          cpu_microseconds: 14910420,
          sampled_requests: 84210,
        }),
        economy_data: Object.freeze({
          limit_bytes: 268435456,
          used_bytes: 246513664,
          diagnostics: Object.freeze({
            index_cache_hits: 318420,
            index_cache_misses: 12490,
            index_cache_bytes: 7340032,
            index_cache_limit_bytes: 8388608,
            worker_read_bytes: 618659840,
            worker_write_bytes: 342884352,
            worker_merges: 19,
            worker_folds: 7,
          }),
        }),
      }),
    }),
    Object.freeze({
      project: "telemetry-ingest",
      sourceFile: "Bundled sample · Shared worker",
      format: "sample",
      capturedAt: "Sample snapshot (illustrative)",
      note: "Shared-process project with elevated data log pressure and opt-in per-request CPU metering.",
      usage: Object.freeze({
        data: Object.freeze({
          records_file_bytes: 54735667,
          records_allocated_bytes: 54738944,
          log_limit_bytes: 67108864,
        }),
        sql: Object.freeze({
          records_file_bytes: 4194304,
          records_allocated_bytes: 4198400,
          log_limit_bytes: 33554432,
        }),
        volume: null,
        worker: null,
        request_cpu: Object.freeze({
          cpu_microseconds: 42380115,
          sampled_requests: 196440,
        }),
      }),
    }),
    Object.freeze({
      project: "harbor-ledger",
      sourceFile: "Bundled sample · Dedicated worker & ext4 volume",
      format: "sample",
      capturedAt: "Sample snapshot (illustrative)",
      note: "Dedicated-worker project backed by a bounded 5 GiB Linux ext4 volume with nominal storage headroom.",
      usage: Object.freeze({
        data: Object.freeze({
          records_file_bytes: 18874368,
          records_allocated_bytes: 18878464,
          log_limit_bytes: 134217728,
        }),
        sql: Object.freeze({
          records_file_bytes: 46137344,
          records_allocated_bytes: 46141440,
          log_limit_bytes: 268435456,
        }),
        volume: Object.freeze({
          capacity_bytes: 4831838208,
          used_bytes: 1417339200,
          available_bytes: 3172907008,
          limit_bytes: 5000000000,
        }),
        worker: Object.freeze({
          user_cpu_microseconds: 64120500,
          system_cpu_microseconds: 9840200,
          resident_bytes: 94371840,
          peak_resident_bytes: 121634816,
        }),
        request_cpu: Object.freeze({
          cpu_microseconds: 51204880,
          sampled_requests: 128905,
        }),
      }),
    }),
    Object.freeze({
      project: "eu-billing-sql",
      sourceFile: "Bundled sample · Dedicated worker (procfs RSS null)",
      format: "sample",
      capturedAt: "Sample snapshot (illustrative)",
      note: "SQL-heavy dedicated worker illustrating nullable current RSS alongside peak resident memory.",
      usage: Object.freeze({
        data: Object.freeze({
          records_file_bytes: 2097152,
          records_allocated_bytes: 2101248,
          log_limit_bytes: 67108864,
        }),
        sql: Object.freeze({
          records_file_bytes: 62075699,
          records_allocated_bytes: 62078976,
          log_limit_bytes: 134217728,
        }),
        volume: Object.freeze({
          capacity_bytes: 2040109465,
          used_bytes: 734003200,
          available_bytes: 1203765248,
          limit_bytes: 2147483648,
        }),
        worker: Object.freeze({
          user_cpu_microseconds: 31880400,
          system_cpu_microseconds: 4920100,
          resident_bytes: null,
          peak_resident_bytes: 109051904,
        }),
      }),
    }),
    Object.freeze({
      project: "staging-sandbox",
      sourceFile: "Bundled sample · Uninitialized stores",
      format: "sample",
      capturedAt: "Sample snapshot (illustrative)",
      note: "Freshly configured project before its first write; both stores report zero bytes without waking.",
      usage: Object.freeze({
        data: Object.freeze({
          records_file_bytes: 0,
          records_allocated_bytes: 0,
          log_limit_bytes: 16777216,
        }),
        sql: Object.freeze({
          records_file_bytes: 0,
          records_allocated_bytes: 0,
          log_limit_bytes: 33554432,
        }),
        volume: null,
        worker: null,
      }),
    }),
  ]);

  var api = Object.freeze({
    SAMPLE_PROJECTS: SAMPLE_PROJECTS,
  });

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HarborSampleData = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
