import { comparisonTimes, formatBytes, formatRawBytes } from "./model.js";
import { Icon } from "./parts.jsx";

function Source({ label, record, capture }) {
  return (
    <div>
      <dt>{label} import</dt>
      <dd className="comparison-filename"><bdi>{record.sourceFile}</bdi></dd>
      <dd className="comparison-capture">
        {capture ? (
          <>Captured <time dateTime={record.capturedAt}>{capture}</time></>
        ) : record.capturedAt ? (
          <>Unrecognized capture time · <bdi>{record.capturedAt}</bdi></>
        ) : "Capture time not reported"}
      </dd>
    </div>
  );
}

function Metric({ label, before, after }) {
  const reported = Number.isSafeInteger(before) && Number.isSafeInteger(after);
  const change = reported ? after - before : null;
  const scale = Math.max(before ?? 0, after ?? 0, 1);
  const sign = change > 0 ? "+" : "−";
  const difference = !reported ? "Not comparable" : change === 0 ? "Unchanged"
    : `${sign}${formatBytes(Math.abs(change))}`;
  return (
    <div className="comparison-metric">
      <div className="comparison-label">
        <h4>{label}</h4>
        <div className="comparison-delta">
          <strong className={change ? "comparison-change" : undefined}>{difference}</strong>
          {reported && Math.abs(change) >= 1024 && (
            <span className="comparison-exact">{sign}{formatRawBytes(Math.abs(change))}</span>
          )}
        </div>
      </div>
      <dl>
        {["Previous", "Current"].map((name, i) => {
          const value = i ? after : before;
          // Two valid log sizes can add up to more than a safe integer.
          const exact = Number.isSafeInteger(value) ? formatRawBytes(value) : undefined;
          return (
            <div className="comparison-row" key={name}>
              <dt>{name}</dt>
              {reported && (
                <dd className="comparison-bar" aria-hidden="true">
                  <svg viewBox="0 0 100 6" preserveAspectRatio="none">
                    <rect width={100 * value / scale} height="6" fill="currentColor" />
                  </svg>
                </dd>
              )}
              <dd className="comparison-value" title={exact}>
                {value == null ? "Not reported" : formatBytes(value)}
              </dd>
              {exact && value >= 1024 && <dd className="comparison-exact">{exact}</dd>}
            </div>
          );
        })}
      </dl>
    </div>
  );
}

export function Comparison({ record }) {
  const prior = record.previous;
  const times = comparisonTimes(prior.capturedAt, record.capturedAt);
  return (
    <section className="detail-section comparison" aria-label="Import comparison">
      <h3>Change since previous import</h3>
      {times.reversed ? (
        <div className="comparison-warning" role="note">
          <Icon name="warning" />
          <div>
            <strong>Imported out of time order</strong>
            <p>The current snapshot was captured earlier. Changes follow import order.</p>
          </div>
        </div>
      ) : (
        <p className="comparison-order">
          {times.same && "Same capture time. "}Changes follow import order.
        </p>
      )}
      <dl className="comparison-source">
        <Source label="Previous" record={prior} capture={times.previous} />
        <Source label="Current" record={record} capture={times.current} />
      </dl>
      <Metric label={record.analysis.hasEconomy ? "Economy storage" : "Data and SQL logs"}
        before={prior.analysis.meteredBytes} after={record.analysis.meteredBytes} />
      <Metric label="Peak worker memory"
        before={prior.usage.worker?.peak_resident_bytes} after={record.usage.worker?.peak_resident_bytes} />
    </section>
  );
}
