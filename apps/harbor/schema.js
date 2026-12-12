(function (root) {
  "use strict";

  var MAX_IMPORT_BYTES = 2 * 1024 * 1024;
  var MAX_BUNDLE_PROJECTS = 256;
  var PROJECT_ID_PATTERN = /^[a-z0-9-]{1,48}$/;
  var CONTROL_CHARS_PATTERN = /[\u0000-\u001F\u007F]/;
  var THRESHOLDS = Object.freeze({
    elevated: 0.75,
    critical: 0.9,
  });

  var SECRET_KEY_NAMES = Object.freeze([
    "token",
    "tokens",
    "credential",
    "credentials",
    "secret",
    "secrets",
    "password",
    "passwords",
    "tls_key",
    "private_key",
    "store_key",
    "store_key_file",
    "api_key",
    "authorization",
    "client_secret",
    "probe_token_file",
  ]);
  var SECRET_KEY_SET = new Set(SECRET_KEY_NAMES);

  function isPlainObject(value) {
    if (value === null || typeof value !== "object" || Array.isArray(value)) {
      return false;
    }
    var proto = Object.getPrototypeOf(value);
    return proto === Object.prototype || proto === null;
  }

  function isUint(value) {
    return (
      typeof value === "number" &&
      Number.isFinite(value) &&
      Number.isInteger(value) &&
      Number.isSafeInteger(value) &&
      value >= 0
    );
  }

  function hasOwn(obj, key) {
    return Object.prototype.hasOwnProperty.call(obj, key);
  }

  function findSecretKey(value, depth) {
    if (depth > 6 || value === null || typeof value !== "object") {
      return null;
    }
    if (Array.isArray(value)) {
      for (var i = 0; i < value.length; i += 1) {
        var nestedInArray = findSecretKey(value[i], depth + 1);
        if (nestedInArray) {
          return nestedInArray;
        }
      }
      return null;
    }
    var keys = Object.keys(value);
    for (var j = 0; j < keys.length; j += 1) {
      var key = keys[j];
      if (SECRET_KEY_SET.has(key.toLowerCase())) {
        return key;
      }
      var nested = findSecretKey(value[key], depth + 1);
      if (nested) {
        return nested;
      }
    }
    return null;
  }

  function checkKeys(obj, requiredKeys, optionalKeys, path, errors) {
    var allowed = new Set(requiredKeys.concat(optionalKeys));
    for (var i = 0; i < requiredKeys.length; i += 1) {
      var req = requiredKeys[i];
      if (!hasOwn(obj, req)) {
        errors.push(path + "." + req + " is required.");
      }
    }
    var keys = Object.keys(obj);
    for (var j = 0; j < keys.length; j += 1) {
      var key = keys[j];
      if (!allowed.has(key)) {
        errors.push(path + "." + key + " is not a recognized emda-server field.");
      }
    }
  }

  function requireUint(obj, key, path, errors) {
    if (!hasOwn(obj, key)) {
      return null;
    }
    var value = obj[key];
    if (!isUint(value)) {
      errors.push(path + "." + key + " must be a non-negative integer.");
      return null;
    }
    return value;
  }

  function validateLogUsage(value, path, errors) {
    if (!isPlainObject(value)) {
      errors.push(path + " must be an object.");
      return null;
    }
    checkKeys(
      value,
      ["records_file_bytes", "records_allocated_bytes", "log_limit_bytes"],
      [],
      path,
      errors
    );
    var fileBytes = requireUint(value, "records_file_bytes", path, errors);
    var allocatedBytes = requireUint(value, "records_allocated_bytes", path, errors);
    var limitBytes = requireUint(value, "log_limit_bytes", path, errors);
    if (fileBytes === null || allocatedBytes === null || limitBytes === null) {
      return null;
    }
    return {
      records_file_bytes: fileBytes,
      records_allocated_bytes: allocatedBytes,
      log_limit_bytes: limitBytes,
    };
  }

  function validateVolumeUsage(value, path, errors) {
    if (value === null) {
      return null;
    }
    if (!isPlainObject(value)) {
      errors.push(path + " must be an object or null.");
      return null;
    }
    checkKeys(
      value,
      ["capacity_bytes", "used_bytes", "available_bytes", "limit_bytes"],
      [],
      path,
      errors
    );
    var capacityBytes = requireUint(value, "capacity_bytes", path, errors);
    var usedBytes = requireUint(value, "used_bytes", path, errors);
    var availableBytes = requireUint(value, "available_bytes", path, errors);
    var limitBytes = requireUint(value, "limit_bytes", path, errors);
    if (
      capacityBytes === null ||
      usedBytes === null ||
      availableBytes === null ||
      limitBytes === null
    ) {
      return null;
    }
    if (capacityBytes === 0) {
      errors.push(path + ".capacity_bytes must be greater than zero.");
    }
    if (capacityBytes > limitBytes) {
      errors.push(path + ".capacity_bytes cannot exceed limit_bytes.");
    }
    if (usedBytes > capacityBytes) {
      errors.push(path + ".used_bytes cannot exceed capacity_bytes.");
    }
    if (availableBytes > capacityBytes) {
      errors.push(path + ".available_bytes cannot exceed capacity_bytes.");
    }
    return {
      capacity_bytes: capacityBytes,
      used_bytes: usedBytes,
      available_bytes: availableBytes,
      limit_bytes: limitBytes,
    };
  }

  function validateWorkerUsage(value, path, errors) {
    if (value === null) {
      return null;
    }
    if (!isPlainObject(value)) {
      errors.push(path + " must be an object or null.");
      return null;
    }
    checkKeys(
      value,
      [
        "user_cpu_microseconds",
        "system_cpu_microseconds",
        "resident_bytes",
        "peak_resident_bytes",
      ],
      [],
      path,
      errors
    );
    var userCpu = requireUint(value, "user_cpu_microseconds", path, errors);
    var systemCpu = requireUint(value, "system_cpu_microseconds", path, errors);
    var peakResident = requireUint(value, "peak_resident_bytes", path, errors);
    var residentBytes = null;
    if (hasOwn(value, "resident_bytes")) {
      if (value.resident_bytes === null) {
        residentBytes = null;
      } else if (isUint(value.resident_bytes)) {
        residentBytes = value.resident_bytes;
      } else {
        errors.push(path + ".resident_bytes must be a non-negative integer or null.");
      }
    }
    if (userCpu === null || systemCpu === null || peakResident === null) {
      return null;
    }
    return {
      user_cpu_microseconds: userCpu,
      system_cpu_microseconds: systemCpu,
      resident_bytes: residentBytes,
      peak_resident_bytes: peakResident,
    };
  }

  function validateRequestCpu(value, path, errors) {
    if (value === undefined || value === null) {
      return null;
    }
    if (!isPlainObject(value)) {
      errors.push(path + " must be an object or null when present.");
      return null;
    }
    checkKeys(value, ["cpu_microseconds", "sampled_requests"], [], path, errors);
    var cpuUs = requireUint(value, "cpu_microseconds", path, errors);
    var sampled = requireUint(value, "sampled_requests", path, errors);
    if (cpuUs === null || sampled === null) {
      return null;
    }
    return {
      cpu_microseconds: cpuUs,
      sampled_requests: sampled,
    };
  }

  function validateEconomyDiagnostics(value, path, errors) {
    if (value === undefined || value === null) {
      return null;
    }
    if (!isPlainObject(value)) {
      errors.push(path + " must be an object or null when present.");
      return null;
    }
    checkKeys(
      value,
      [
        "index_cache_hits",
        "index_cache_misses",
        "index_cache_bytes",
        "index_cache_limit_bytes",
        "worker_read_bytes",
        "worker_write_bytes",
        "worker_merges",
        "worker_folds",
      ],
      [],
      path,
      errors
    );
    var hits = requireUint(value, "index_cache_hits", path, errors);
    var misses = requireUint(value, "index_cache_misses", path, errors);
    var cacheBytes = requireUint(value, "index_cache_bytes", path, errors);
    var cacheLimit = requireUint(value, "index_cache_limit_bytes", path, errors);
    var readBytes = requireUint(value, "worker_read_bytes", path, errors);
    var writeBytes = requireUint(value, "worker_write_bytes", path, errors);
    var merges = requireUint(value, "worker_merges", path, errors);
    var folds = requireUint(value, "worker_folds", path, errors);
    if (
      hits === null ||
      misses === null ||
      cacheBytes === null ||
      cacheLimit === null ||
      readBytes === null ||
      writeBytes === null ||
      merges === null ||
      folds === null
    ) {
      return null;
    }
    return {
      index_cache_hits: hits,
      index_cache_misses: misses,
      index_cache_bytes: cacheBytes,
      index_cache_limit_bytes: cacheLimit,
      worker_read_bytes: readBytes,
      worker_write_bytes: writeBytes,
      worker_merges: merges,
      worker_folds: folds,
    };
  }

  function validateEconomyUsage(value, path, errors) {
    if (value === undefined || value === null) {
      return null;
    }
    if (!isPlainObject(value)) {
      errors.push(path + " must be an object or null when present.");
      return null;
    }
    checkKeys(value, ["limit_bytes", "used_bytes"], ["diagnostics"], path, errors);
    var limitBytes = requireUint(value, "limit_bytes", path, errors);
    var usedBytes = requireUint(value, "used_bytes", path, errors);
    var diagnostics = hasOwn(value, "diagnostics")
      ? validateEconomyDiagnostics(value.diagnostics, path + ".diagnostics", errors)
      : null;
    if (limitBytes === null || usedBytes === null) {
      return null;
    }
    var normalized = {
      limit_bytes: limitBytes,
      used_bytes: usedBytes,
    };
    if (diagnostics !== null) {
      normalized.diagnostics = diagnostics;
    }
    return normalized;
  }

  function validateUsageObject(value, path) {
    var rootPath = path || "usage";
    var errors = [];
    if (!isPlainObject(value)) {
      return {
        ok: false,
        errors: [rootPath + " must be a JSON object matching emda-server Usage."],
      };
    }
    checkKeys(
      value,
      ["data", "sql", "volume", "worker"],
      ["request_cpu", "economy_data"],
      rootPath,
      errors
    );
    var data = hasOwn(value, "data")
      ? validateLogUsage(value.data, rootPath + ".data", errors)
      : null;
    var sql = hasOwn(value, "sql")
      ? validateLogUsage(value.sql, rootPath + ".sql", errors)
      : null;
    var volume = hasOwn(value, "volume")
      ? validateVolumeUsage(value.volume, rootPath + ".volume", errors)
      : null;
    var worker = hasOwn(value, "worker")
      ? validateWorkerUsage(value.worker, rootPath + ".worker", errors)
      : null;
    var requestCpu = hasOwn(value, "request_cpu")
      ? validateRequestCpu(value.request_cpu, rootPath + ".request_cpu", errors)
      : null;
    var economyData = hasOwn(value, "economy_data")
      ? validateEconomyUsage(value.economy_data, rootPath + ".economy_data", errors)
      : null;

    if (errors.length > 0 || !data || !sql) {
      return { ok: false, errors: errors };
    }

    var usage = {
      data: data,
      sql: sql,
      volume: volume,
      worker: worker,
    };
    if (requestCpu !== null) {
      usage.request_cpu = requestCpu;
    }
    if (economyData !== null) {
      usage.economy_data = economyData;
    }
    return { ok: true, usage: usage };
  }

  function validateEnvelopeOrUsage(value, path) {
    if (!isPlainObject(value)) {
      return {
        ok: false,
        errors: [path + " must be an emda-server Usage object or protocol response envelope."],
      };
    }
    if (hasOwn(value, "ok")) {
      if (value.ok === false) {
        var code =
          typeof value.error === "string" &&
          value.error.length > 0 &&
          value.error.length <= 48 &&
          !CONTROL_CHARS_PATTERN.test(value.error)
            ? value.error
            : "unknown";
        return {
          ok: false,
          errors: [
            path +
              ' is a rejected emda-server response (error: "' +
              code +
              '") rather than project usage data.',
          ],
        };
      }
      if (value.ok !== true) {
        return {
          ok: false,
          errors: [path + ".ok must be boolean true for a protocol response envelope."],
        };
      }
      var envelopeErrors = [];
      checkKeys(value, ["ok", "result"], [], path, envelopeErrors);
      if (envelopeErrors.length > 0) {
        return { ok: false, errors: envelopeErrors };
      }
      var nested = validateUsageObject(value.result, path + ".result");
      if (!nested.ok) {
        return nested;
      }
      return { ok: true, format: "envelope", usage: nested.usage };
    }
    var direct = validateUsageObject(value, path);
    if (!direct.ok) {
      return direct;
    }
    return { ok: true, format: "usage", usage: direct.usage };
  }

  function deriveProjectIdFromFilename(filename) {
    var base = String(filename || "")
      .split(/[\\/]/)
      .pop()
      .replace(/\.json$/i, "")
      .toLowerCase()
      .replace(/[^a-z0-9-]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 48);
    return base || "imported-project";
  }

  function validateProjectId(id) {
    return typeof id === "string" && PROJECT_ID_PATTERN.test(id);
  }

  function parseUsageImport(rawText, filename) {
    var sourceFile = String(filename || "usage.json");
    if (typeof rawText !== "string") {
      return { ok: false, errors: ["File content must be UTF-8 JSON text."] };
    }
    if (rawText.length > MAX_IMPORT_BYTES) {
      return {
        ok: false,
        errors: [
          "File exceeds the 2 MiB import limit (" + formatBytes(rawText.length) + ").",
        ],
      };
    }
    if (rawText.trim().length === 0) {
      return { ok: false, errors: ["File is empty."] };
    }

    var parsed;
    try {
      parsed = JSON.parse(rawText);
    } catch (err) {
      return {
        ok: false,
        errors: ["Invalid JSON syntax: " + (err && err.message ? err.message : "parse error")],
      };
    }

    var secretKey = findSecretKey(parsed, 0);
    if (secretKey) {
      return {
        ok: false,
        errors: [
          'Refused file containing credential or server config key "' +
            secretKey +
            '". Harbor Web only imports emda-server project_usage responses.',
        ],
      };
    }

    if (!isPlainObject(parsed)) {
      return {
        ok: false,
        errors: [
          "Top-level JSON must be an emda-server Usage object, a {ok: true, result: ...} response envelope, or a {projects: [...]} snapshot bundle.",
        ],
      };
    }

    if (hasOwn(parsed, "projects")) {
      var bundleErrors = [];
      checkKeys(parsed, ["projects"], [], "bundle", bundleErrors);
      if (bundleErrors.length > 0) {
        return { ok: false, errors: bundleErrors };
      }
      if (!Array.isArray(parsed.projects)) {
        return { ok: false, errors: ["bundle.projects must be an array."] };
      }
      if (parsed.projects.length === 0) {
        return { ok: false, errors: ["bundle.projects must contain at least one project."] };
      }
      if (parsed.projects.length > MAX_BUNDLE_PROJECTS) {
        return {
          ok: false,
          errors: ["bundle.projects exceeds the maximum of " + MAX_BUNDLE_PROJECTS + " projects."],
        };
      }

      var seenIds = new Set();
      var records = [];
      for (var i = 0; i < parsed.projects.length; i += 1) {
        var entry = parsed.projects[i];
        var entryPath = "projects[" + i + "]";
        if (!isPlainObject(entry)) {
          bundleErrors.push(entryPath + " must be an object with project and usage fields.");
          continue;
        }
        checkKeys(entry, ["project", "usage"], ["captured_at"], entryPath, bundleErrors);
        if (!validateProjectId(entry.project)) {
          bundleErrors.push(
            entryPath +
              ".project must be 1-48 lowercase ASCII letters, digits, or hyphens (matching emda-server project IDs)."
          );
        } else if (seenIds.has(entry.project)) {
          bundleErrors.push(
            entryPath + '.project "' + entry.project + '" is duplicated in this bundle.'
          );
        } else {
          seenIds.add(entry.project);
        }

        var capturedAt = null;
        if (hasOwn(entry, "captured_at") && entry.captured_at !== null) {
          if (
            typeof entry.captured_at !== "string" ||
            entry.captured_at.trim().length === 0 ||
            entry.captured_at.length > 64 ||
            CONTROL_CHARS_PATTERN.test(entry.captured_at)
          ) {
            bundleErrors.push(
              entryPath + ".captured_at must be a printable string up to 64 characters."
            );
          } else {
            capturedAt = entry.captured_at.trim();
          }
        }

        if (hasOwn(entry, "usage")) {
          var validated = validateEnvelopeOrUsage(entry.usage, entryPath + ".usage");
          if (!validated.ok) {
            for (var e = 0; e < validated.errors.length; e += 1) {
              bundleErrors.push(validated.errors[e]);
            }
          } else if (validateProjectId(entry.project)) {
            records.push({
              project: entry.project,
              usage: validated.usage,
              sourceFile: sourceFile,
              format: "bundle",
              capturedAt: capturedAt,
            });
          }
        }
      }

      if (bundleErrors.length > 0) {
        return { ok: false, errors: bundleErrors };
      }
      return { ok: true, format: "bundle", records: records };
    }

    var single = validateEnvelopeOrUsage(parsed, "usage");
    if (!single.ok) {
      return single;
    }

    return {
      ok: true,
      format: single.format,
      records: [
        {
          project: deriveProjectIdFromFilename(sourceFile),
          usage: single.usage,
          sourceFile: sourceFile,
          format: single.format,
          capturedAt: null,
        },
      ],
    };
  }

  function safeRatio(used, limit) {
    if (!limit || limit <= 0) {
      return used > 0 ? 1 : 0;
    }
    return used / limit;
  }

  function analyzeUsage(usage) {
    var meters = [];
    if (usage.economy_data) {
      var ecoRatio = safeRatio(usage.economy_data.used_bytes, usage.economy_data.limit_bytes);
      meters.push({
        key: "economy_data",
        label: "Economy data",
        used: usage.economy_data.used_bytes,
        limit: usage.economy_data.limit_bytes,
        ratio: ecoRatio,
      });
    }
    if (usage.volume) {
      var volRatio = safeRatio(usage.volume.used_bytes, usage.volume.capacity_bytes);
      meters.push({
        key: "volume",
        label: "Dedicated volume",
        used: usage.volume.used_bytes,
        limit: usage.volume.capacity_bytes,
        ratio: volRatio,
      });
    }
    // Economy enforces a shared store quota. Log limits in the common
    // usage response apply only to ordinary projects.
    if (!usage.economy_data) {
      meters.push({
        key: "data",
        label: "Data log",
        used: usage.data.records_file_bytes,
        limit: usage.data.log_limit_bytes,
        ratio: safeRatio(usage.data.records_file_bytes, usage.data.log_limit_bytes),
      });
      meters.push({
        key: "sql",
        label: "SQL log",
        used: usage.sql.records_file_bytes,
        limit: usage.sql.log_limit_bytes,
        ratio: safeRatio(usage.sql.records_file_bytes, usage.sql.log_limit_bytes),
      });
    }

    var peakMeter = meters[0];
    for (var i = 1; i < meters.length; i += 1) {
      if (meters[i].ratio > peakMeter.ratio) {
        peakMeter = meters[i];
      }
    }

    var primaryMeter;
    if (usage.economy_data) {
      primaryMeter = meters[0];
    } else if (usage.volume) {
      primaryMeter = meters[0];
    } else {
      primaryMeter = meters[0].ratio >= meters[1].ratio ? meters[0] : meters[1];
    }

    var isUninitialized =
      usage.data.records_file_bytes === 0 &&
      usage.sql.records_file_bytes === 0 &&
      (!usage.economy_data || usage.economy_data.used_bytes === 0);

    var status;
    var statusLabel;
    var statusReason;
    if (peakMeter.ratio >= THRESHOLDS.critical) {
      status = "critical";
      statusLabel = "Critical";
      statusReason =
        peakMeter.label +
        " at " +
        formatPercent(peakMeter.ratio) +
        " of " +
        formatBytes(peakMeter.limit) +
        " quota";
    } else if (peakMeter.ratio >= THRESHOLDS.elevated) {
      status = "elevated";
      statusLabel = "Elevated";
      statusReason =
        peakMeter.label +
        " at " +
        formatPercent(peakMeter.ratio) +
        " of " +
        formatBytes(peakMeter.limit) +
        " quota";
    } else if (isUninitialized) {
      status = "idle";
      statusLabel = "Idle";
      statusReason = "No records written yet (0 B across data and SQL stores)";
    } else {
      status = "nominal";
      statusLabel = "Nominal";
      statusReason =
        "Peak usage " +
        formatPercent(peakMeter.ratio) +
        " on " +
        peakMeter.label.toLowerCase();
    }

    var profile = usage.economy_data
      ? "Economy"
      : usage.volume
      ? "Dedicated Volume"
      : "Standard Log";

    var meteredBytes = usage.economy_data
      ? usage.economy_data.used_bytes
      : usage.data.records_file_bytes + usage.sql.records_file_bytes;

    return {
      status: status,
      statusLabel: statusLabel,
      statusReason: statusReason,
      profile: profile,
      meters: meters,
      peakMeter: peakMeter,
      primaryMeter: primaryMeter,
      meteredBytes: meteredBytes,
      hasWorker: usage.worker !== null,
      hasVolume: usage.volume !== null,
      hasEconomy: Boolean(usage.economy_data),
      hasRequestCpu: Boolean(usage.request_cpu),
    };
  }

  function formatInteger(n) {
    if (!Number.isFinite(n)) {
      return "0";
    }
    var rounded = Math.round(n);
    var sign = rounded < 0 ? "-" : "";
    var digits = String(Math.abs(rounded));
    return sign + digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) {
      return "0 B";
    }
    if (bytes < 1024) {
      return formatInteger(bytes) + " B";
    }
    var units = ["KiB", "MiB", "GiB", "TiB"];
    var value = bytes / 1024;
    var idx = 0;
    while (value >= 1024 && idx < units.length - 1) {
      value /= 1024;
      idx += 1;
    }
    var decimals = value >= 100 ? 0 : value >= 10 ? 1 : 2;
    return value.toFixed(decimals) + " " + units[idx];
  }

  function formatRawBytes(bytes) {
    return formatInteger(bytes) + " B";
  }

  function formatPercent(ratio) {
    if (!Number.isFinite(ratio) || ratio <= 0) {
      return "0.0%";
    }
    return (ratio * 100).toFixed(1) + "%";
  }

  function formatMicroseconds(us) {
    if (!Number.isFinite(us) || us <= 0) {
      return "0 µs";
    }
    if (us < 1000) {
      return formatInteger(us) + " µs";
    }
    if (us < 1000000) {
      return (us / 1000).toFixed(1) + " ms";
    }
    var seconds = us / 1000000;
    if (seconds < 60) {
      return seconds.toFixed(2) + " s";
    }
    var minutes = Math.floor(seconds / 60);
    var remainder = seconds - minutes * 60;
    return minutes + "m " + remainder.toFixed(1) + "s";
  }

  var api = Object.freeze({
    MAX_IMPORT_BYTES: MAX_IMPORT_BYTES,
    MAX_BUNDLE_PROJECTS: MAX_BUNDLE_PROJECTS,
    PROJECT_ID_PATTERN: PROJECT_ID_PATTERN,
    THRESHOLDS: THRESHOLDS,
    validateProjectId: validateProjectId,
    deriveProjectIdFromFilename: deriveProjectIdFromFilename,
    validateUsageObject: validateUsageObject,
    parseUsageImport: parseUsageImport,
    analyzeUsage: analyzeUsage,
    formatInteger: formatInteger,
    formatBytes: formatBytes,
    formatRawBytes: formatRawBytes,
    formatPercent: formatPercent,
    formatMicroseconds: formatMicroseconds,
  });

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.HarborSchema = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : window);
