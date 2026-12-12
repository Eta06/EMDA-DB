import { formatBytes, formatInteger } from "./model.js";

const Schema = window.HarborSchema;
const CONTROL_CHARS_TEST = /[\u0000-\u001F\u007F]/;
const CONTROL_CHARS_GLOBAL = /[\u0000-\u001F\u007F]/g;

export const STORAGE_STATES = Object.freeze({
  closed: "Closed",
  open: "Open",
  transitioning: "Transitioning",
});

export const STORAGE_STATE_DESCRIPTIONS = Object.freeze({
  closed: "Storage is closed and idle. Wake opens it for inspection or client activity.",
  open: "Storage is open and ready to serve requests.",
  transitioning: "Storage is changing state. Refresh manually to check when the transition finishes.",
});

function isPlainObject(value) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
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

export function sanitizeText(value, fallback, maxLen = 240) {
  if (typeof value !== "string") return fallback;
  const cleaned = value.replace(CONTROL_CHARS_GLOBAL, " ").replace(/\s+/g, " ").trim();
  if (!cleaned) return fallback;
  return cleaned.length > maxLen ? `${cleaned.slice(0, maxLen - 1)}…` : cleaned;
}

export function normalizeLiveError(error, fallbackMessage = "Request failed.") {
  const code = sanitizeText(error?.code, "unknown", 64);
  const message = sanitizeText(error?.message, fallbackMessage, 240);
  return { code, message };
}

export function parseLiveRefresh(raw) {
  if (!isPlainObject(raw)) {
    return { ok: false, error: "Live refresh returned an unexpected response shape." };
  }
  if (!Schema.validateProjectId(raw.project)) {
    return { ok: false, error: "Live refresh returned an invalid project identifier." };
  }
  if (!isPlainObject(raw.status)) {
    return { ok: false, error: "Live refresh is missing storage status." };
  }
  const storage = raw.status.storage;
  if (typeof storage !== "string" || !Object.prototype.hasOwnProperty.call(STORAGE_STATES, storage)) {
    return { ok: false, error: "Live refresh returned an unrecognized storage state." };
  }
  const rawTimeout = raw.status.idle_timeout_ms;
  let idleTimeoutMs = null;
  if (rawTimeout !== null && rawTimeout !== undefined) {
    if (!isUint(rawTimeout)) {
      return { ok: false, error: "Live refresh returned an invalid idle timeout." };
    }
    idleTimeoutMs = rawTimeout;
  }

  let capturedAt = null;
  if (raw.captured_at !== null && raw.captured_at !== undefined) {
    if (
      typeof raw.captured_at !== "string" ||
      raw.captured_at.trim().length === 0 ||
      raw.captured_at.length > 64 ||
      CONTROL_CHARS_TEST.test(raw.captured_at)
    ) {
      return { ok: false, error: "Live refresh returned an invalid capture timestamp." };
    }
    capturedAt = raw.captured_at.trim();
  }

  const validated = Schema.validateUsageObject(raw.usage, "usage");
  if (!validated.ok) {
    return {
      ok: false,
      error: validated.errors?.[0] || "Live refresh returned invalid usage data.",
    };
  }

  const analysis = Schema.analyzeUsage(validated.usage);
  const record = {
    project: raw.project,
    usage: validated.usage,
    analysis,
    sourceFile: "Live server",
    format: "live",
    capturedAt,
    previous: null,
  };

  return {
    ok: true,
    snapshot: {
      project: raw.project,
      status: {
        storage,
        idleTimeoutMs,
      },
      usage: validated.usage,
      capturedAt,
      record,
    },
  };
}

export function formatDurationMs(ms) {
  if (ms === null || ms === undefined) return "Disabled";
  if (ms === 0) return "0 ms";
  if (ms < 1000) return `${formatInteger(ms)} ms`;
  if (ms < 60_000) {
    const seconds = ms / 1000;
    return Number.isInteger(seconds) ? `${seconds}s` : `${seconds.toFixed(1)}s`;
  }
  const totalSeconds = Math.round(ms / 1000);
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  if (hours > 0) {
    const parts = [`${hours}h`];
    if (minutes > 0) parts.push(`${minutes}m`);
    if (seconds > 0) parts.push(`${seconds}s`);
    return parts.join(" ");
  }
  return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`;
}

function unknownOutcome() {
  return Object.assign(new Error("Unexpected operation response. Check project state and the audit log."), {
    code: "outcome_unknown",
  });
}

export function validateWakeOutcome(result) {
  if (!isPlainObject(result) || Object.keys(result).length !== 1 || result.storage !== "open") {
    throw unknownOutcome();
  }
}

export function formatReclaimOutcome(result) {
  const fields = ["old_bytes", "new_bound_bytes", "new_bytes", "live_keys", "folded_runs"];
  if (
    !isPlainObject(result) ||
    Object.keys(result).length !== fields.length ||
    !fields.every((key) => isUint(result[key])) ||
    result.new_bytes > result.new_bound_bytes
  ) {
    throw unknownOutcome();
  }
  const { old_bytes: oldBytes, new_bytes: newBytes } = result;
  if (oldBytes > newBytes) {
    return `Reclaimed ${formatBytes(oldBytes - newBytes)} (${formatBytes(oldBytes)} → ${formatBytes(newBytes)}).`;
  }
  return `Economy storage ${formatBytes(oldBytes)} → ${formatBytes(newBytes)} (0 B reclaimed).`;
}
