const Schema = window.HarborSchema;
const { SAMPLE_PROJECTS } = window.HarborSampleData;

export const {
  MAX_IMPORT_BYTES,
  THRESHOLDS,
  formatBytes,
  formatInteger,
  formatMicroseconds,
  formatPercent,
  formatRawBytes,
} = Schema;

export const STATUSES = ["critical", "elevated", "nominal", "idle"];
export const STATUS_LABELS = {
  critical: "Critical",
  elevated: "Elevated",
  nominal: "Nominal",
  idle: "Idle",
};

function hydrate(record) {
  return { ...record, analysis: Schema.analyzeUsage(record.usage) };
}

export const samples = SAMPLE_PROJECTS.flatMap((entry) => {
  const checked = Schema.validateUsageObject(entry.usage, entry.project);
  return checked.ok ? [hydrate({ ...entry, usage: checked.usage, isSample: true })] : [];
});

export function plural(count, noun) {
  return `${formatInteger(count)} ${noun}${count === 1 ? "" : "s"}`;
}

/** Bytes between a meter's usage and its limit, in words. */
export function headroom({ used, limit }) {
  return used > limit ? `${formatBytes(used - limit)} over` : `${formatBytes(limit - used)} left`;
}

export function tone(ratio) {
  if (ratio >= THRESHOLDS.critical) return "danger";
  if (ratio >= THRESHOLDS.elevated) return "warning";
  return "accent";
}

const SORT_VALUES = {
  project: (r) => r.project,
  status: (r) => STATUSES.length - STATUSES.indexOf(r.analysis.status),
  profile: (r) => r.analysis.profile,
  usage: (r) => r.analysis.peakMeter.ratio,
  left: (r) => r.analysis.peakMeter.limit - r.analysis.peakMeter.used,
  stored: (r) => r.analysis.meteredBytes,
  memory: (r) => r.usage.worker?.peak_resident_bytes ?? null,
};

export function sortRecords(records, { column, direction }) {
  const value = SORT_VALUES[column];
  const sign = direction === "descending" ? -1 : 1;
  return [...records].sort((a, b) => {
    const x = value(a);
    const y = value(b);
    if (x !== y) {
      // Unreported values stay last in both directions.
      if (x === null) return 1;
      if (y === null) return -1;
      return (x < y ? -1 : 1) * sign;
    }
    return a.project < b.project ? -1 : 1;
  });
}

export function matchesSearch(record, query) {
  const { profile, statusLabel, statusReason } = record.analysis;
  return [record.project, profile, statusLabel, statusReason, record.sourceFile || ""]
    .join(" ")
    .toLowerCase()
    .includes(query.trim().toLowerCase());
}

function readText(file) {
  return new Promise((resolve, reject) => {
    if (file.size > MAX_IMPORT_BYTES) {
      reject(new Error(`File exceeds the 2 MiB import limit (${formatBytes(file.size)}).`));
      return;
    }
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("Could not read this file."));
    reader.readAsText(file);
  });
}

/** Reads and validates files. Results follow the order the files were chosen in. */
export async function readSnapshots(files) {
  const results = await Promise.all(
    files.map(async (file) => {
      try {
        const parsed = Schema.parseUsageImport(await readText(file), file.name);
        return parsed.ok
          ? { records: parsed.records.map(hydrate), errors: [] }
          : { records: [], errors: parsed.errors.map((error) => `${file.name}: ${error}`) };
      } catch (error) {
        return { records: [], errors: [`${file.name}: ${error.message}`] };
      }
    }),
  );
  return {
    records: results.flatMap((result) => result.records),
    errors: results.flatMap((result) => result.errors),
  };
}

/** Import order defines the pair. Never infer project identity from a filename. */
export function mergeSnapshots(current, incoming) {
  const byProject = new Map(current.map((record) => [record.project, record]));
  for (const record of incoming) {
    const prior = byProject.get(record.project);
    const comparable = prior?.format === "bundle" && record.format === "bundle"
      && prior.analysis.hasEconomy === record.analysis.hasEconomy;
    // Keep exactly one baseline. Copying prior.previous would retain the entire history.
    const previous = comparable ? { ...prior, previous: null } : null;
    byProject.set(record.project, { ...record, previous });
  }
  return [...byProject.values()];
}

const ISO_TIME = /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:\d\d)$/;

export function formatCaptured(text) {
  if (!ISO_TIME.test(text) || Number.isNaN(Date.parse(text))) return text;
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(text),
  );
}
