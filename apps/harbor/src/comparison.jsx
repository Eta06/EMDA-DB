import { formatBytes, formatCaptured, formatRawBytes } from "./model.js";

function Metric({ label, before, after }) {
  const reported = Number.isSafeInteger(before) && Number.isSafeInteger(after);
  const change = after - before;
  const scale = Math.max(before ?? 0, after ?? 0, 1);
  const difference = !reported ? "Not comparable" : change === 0 ? "Unchanged"
    : `${change > 0 ? "+" : "−"}${formatBytes(Math.abs(change))}`;
  return (
    <div className="comparison-metric">
      <div className="comparison-label">
        <h4>{label}</h4>
        <strong>{difference}</strong>
      </div>
      {["Previous", "Current"].map((name, i) => {
        const value = i ? after : before;
        return (
          <div className="comparison-row" key={name}>
            <span>{name}</span>
            <svg viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true">
              {reported && <rect width={100 * value / scale} height="6" fill="currentColor" />}
            </svg>
            {value == null ? "Not reported" : (
              <span title={formatRawBytes(value)}>{formatBytes(value)}</span>
            )}
          </div>
        );
      })}
    </div>
  );
}

export function Comparison({ record }) {
  const prior = record.previous;
  return (
    <section className="detail-section comparison" aria-label="Import comparison">
      <h3>Change since previous import</h3>
      <p className="comparison-source">
        Comparing {prior.sourceFile} {prior.capturedAt && `(${formatCaptured(prior.capturedAt)})`}
        {" with "}{record.sourceFile} in import order.
      </p>
      <Metric label={record.analysis.hasEconomy ? "Economy storage" : "Data and SQL logs"}
        before={prior.analysis.meteredBytes} after={record.analysis.meteredBytes} />
      <Metric label="Peak worker memory"
        before={prior.usage.worker?.peak_resident_bytes} after={record.usage.worker?.peak_resident_bytes} />
    </section>
  );
}
