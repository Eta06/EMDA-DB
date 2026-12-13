import { Comparison } from "./comparison.jsx";
import { ProjectArt } from "./art.jsx";
import { Button, CloseButton, Drawer, Tabs } from "@heroui/react";
import { useRef } from "react";
import {
  formatBytes, formatCaptured, formatInteger, formatMicroseconds, formatPercent, formatRawBytes,
  headroom,
} from "./model.js";
import { Icon, Status, UsageMeter, useMedia } from "./parts.jsx";

const microseconds = (value) => `${formatInteger(value)} µs`;
const bytes = (label, value) => [label, formatBytes(value), value < 1024 ? null : formatRawBytes(value)];

/** Rows of [label, value, exact value]. */
function Facts({ rows }) {
  return (
    <dl className="facts">
      {rows.filter(Boolean).map(([label, value, exact]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
          <dd className="facts-exact">{exact}</dd>
        </div>
      ))}
    </dl>
  );
}

function Section({ title, children }) {
  return (
    <section className="detail-section">
      <h3>{title}</h3>
      {children}
    </section>
  );
}

const Missing = ({ children }) => <p className="detail-missing">{children}</p>;

function LimitRow({ meter }) {
  return (
    <li>
      <span>{meter.label}</span>
      <span className="limit-value">
        {formatBytes(meter.used)} <span>of {formatBytes(meter.limit)}</span>
      </span>
      <UsageMeter meter={meter} />
    </li>
  );
}

function Overview({ record }) {
  const { usage, analysis } = record;
  const { peakMeter, meters, hasEconomy } = analysis;
  // An economy project keeps its records in the economy store, not the SQL log.
  const others = meters.filter((m) => m !== peakMeter && !(hasEconomy && m.key === "sql"));
  const { worker, request_cpu: requests } = usage;
  return (
    <>
      <section className="lead" data-status={analysis.status}>
        <h3>{peakMeter.label}</h3>
        <p className="lead-value">
          {formatBytes(peakMeter.used)} <span>of {formatBytes(peakMeter.limit)}</span>
        </p>
        <UsageMeter meter={peakMeter} size="md" />
        <p className="lead-note">
          <span>{formatPercent(peakMeter.ratio)} used</span>
          <span>{headroom(peakMeter)}</span>
        </p>
      </section>
      {record.previous && <Comparison record={record} />}
      {others.length > 0 && (
        <Section title="Other limits">
          <ul className="limits">
            {others.map((meter) => <LimitRow key={meter.key} meter={meter} />)}
          </ul>
        </Section>
      )}
      <Section title="Activity">
        <Facts
          rows={[
            ["Peak memory", worker ? formatBytes(worker.peak_resident_bytes) : "Not reported"],
            ["Worker CPU time", worker
              ? formatMicroseconds(worker.user_cpu_microseconds + worker.system_cpu_microseconds)
              : "Not reported"],
            ["Requests measured", requests ? formatInteger(requests.sampled_requests) : "Not reported"],
          ]}
        />
      </Section>
    </>
  );
}

function LogSection({ title, log, bounded = true }) {
  const meter = { used: log.records_file_bytes, limit: log.log_limit_bytes };
  return (
    <Section title={title}>
      <Facts
        rows={[
          bytes("File size", meter.used),
          bytes("Space on disk", log.records_allocated_bytes),
          ...(bounded ? [
            bytes("Limit", meter.limit),
            meter.used > meter.limit
              ? bytes("Over limit", meter.used - meter.limit)
              : bytes("Space left", meter.limit - meter.used),
          ] : []),
        ]}
      />
    </Section>
  );
}

function EconomySections({ economy }) {
  const { used_bytes: used, limit_bytes: limit, diagnostics } = economy;
  const lookups = diagnostics ? diagnostics.index_cache_hits + diagnostics.index_cache_misses : 0;
  return (
    <>
      <Section title="Economy data">
        <Facts
          rows={[
            bytes("Used", used),
            bytes("Limit", limit),
            used > limit ? bytes("Over limit", used - limit) : bytes("Space left", limit - used),
          ]}
        />
        {!diagnostics && (
          <Missing>Cache and maintenance counters are reported only while the store is open.</Missing>
        )}
      </Section>
      {diagnostics && (
        <>
          <Section title="Index cache">
            <Facts
              rows={[
                bytes("In memory", diagnostics.index_cache_bytes),
                bytes("Limit", diagnostics.index_cache_limit_bytes),
                ["Hit rate", lookups ? formatPercent(diagnostics.index_cache_hits / lookups) : "No lookups yet"],
                ["Hits", formatInteger(diagnostics.index_cache_hits)],
                ["Misses", formatInteger(diagnostics.index_cache_misses)],
              ]}
            />
          </Section>
          <Section title="Maintenance">
            <Facts
              rows={[
                bytes("Read", diagnostics.worker_read_bytes),
                bytes("Written", diagnostics.worker_write_bytes),
                ["Merges", formatInteger(diagnostics.worker_merges)],
                ["Folds", formatInteger(diagnostics.worker_folds)],
              ]}
            />
          </Section>
        </>
      )}
    </>
  );
}

function Storage({ record: { usage } }) {
  const { volume } = usage;
  const reserved = volume ? volume.capacity_bytes - volume.used_bytes - volume.available_bytes : 0;
  return (
    <>
      {usage.economy_data && <EconomySections economy={usage.economy_data} />}
      <LogSection title="Data log" log={usage.data} bounded={!usage.economy_data} />
      {!usage.economy_data && <LogSection title="SQL log" log={usage.sql} />}
      <Section title="Dedicated volume">
        {volume ? (
          <Facts
            rows={[
              bytes("Used", volume.used_bytes),
              bytes("Available", volume.available_bytes),
              reserved > 0 && bytes("Reserved by filesystem", reserved),
              bytes("Capacity", volume.capacity_bytes),
              bytes("Configured limit", volume.limit_bytes),
            ]}
          />
        ) : (
          <Missing>This project has no dedicated volume.</Missing>
        )}
      </Section>
    </>
  );
}

function Compute({ record: { usage } }) {
  const { worker, request_cpu: requests } = usage;
  return (
    <>
      <Section title="Worker">
        {worker ? (
          <>
            <Facts
              rows={[
                worker.resident_bytes === null
                  ? ["Memory now", "Not available"]
                  : bytes("Memory now", worker.resident_bytes),
                bytes("Peak memory", worker.peak_resident_bytes),
                ["User CPU time", formatMicroseconds(worker.user_cpu_microseconds), microseconds(worker.user_cpu_microseconds)],
                ["System CPU time", formatMicroseconds(worker.system_cpu_microseconds), microseconds(worker.system_cpu_microseconds)],
              ]}
            />
            <Missing>These totals restart with the worker.</Missing>
          </>
        ) : (
          <Missing>Projects on a shared worker don’t report memory or CPU.</Missing>
        )}
      </Section>
      <Section title="Requests">
        {requests ? (
          <Facts
            rows={[
              ["Requests measured", formatInteger(requests.sampled_requests)],
              ["CPU time", formatMicroseconds(requests.cpu_microseconds), microseconds(requests.cpu_microseconds)],
              ["Average per request", requests.sampled_requests
                ? formatMicroseconds(requests.cpu_microseconds / requests.sampled_requests)
                : "No requests yet"],
            ]}
          />
        ) : (
          <Missing>
            Turn on <code>measure_request_cpu</code> for this project to see CPU time per request.
          </Missing>
        )}
      </Section>
    </>
  );
}

function Json({ record }) {
  return <pre className="json" tabIndex={0}>{JSON.stringify(record.usage, null, 2)}</pre>;
}

const PAGES = { Overview, Storage, Compute, JSON: Json };

export function UsageTabs({ record, page, onPage, className = "detail-tabs", direction }) {
  return (
    <Tabs variant="secondary" className={className} selectedKey={page} onSelectionChange={onPage}>
      <Tabs.ListContainer>
        <Tabs.List aria-label="Project details">
          {Object.keys(PAGES).map((name) => (
            <Tabs.Tab key={name} id={name}>
              <Icon name={name} />
              {name}
              <Tabs.Indicator />
            </Tabs.Tab>
          ))}
        </Tabs.List>
      </Tabs.ListContainer>
      <div className="detail-body live-usage-body" key={`${page}:${record.project}`}>
        {Object.entries(PAGES).map(([name, Page]) => (
          <Tabs.Panel key={name} id={name}>
            <div className="detail-page" data-direction={direction}>
              <Page record={record} />
            </div>
          </Tabs.Panel>
        ))}
      </div>
    </Tabs>
  );
}

function Source({ record }) {
  return (
    <>
      <span>{record.sourceFile}</span>
      {record.capturedAt && <span>{formatCaptured(record.capturedAt)}</span>}
    </>
  );
}

export function ProjectDetail({ records, project, dropBlocked, page, onClose, onPage, onSelect }) {
  const narrow = useMedia("(max-width: 699px)");
  const index = records.findIndex((record) => record.project === project);
  // Keep showing the last project while the sheet slides away.
  const last = useRef({ index: 0, record: null, direction: "next" });
  if (index !== -1 && (last.current.index !== index || last.current.record !== records[index])) {
    last.current = {
      index,
      record: records[index],
      direction: index < last.current.index ? "previous" : "next",
    };
  }
  const { record, direction } = last.current;
  const position = last.current.index;
  function step(next) {
    if (!records[next]) return;
    // At an endpoint the pressed button becomes disabled. Keep keyboard
    // focus in the sheet so Escape and Tab still work.
    if (next === 0 || next === records.length - 1) {
      document.getElementById("detail-pane")?.focus({ preventScroll: true });
    }
    onSelect(records[next].project);
  }

  return (
    <Drawer.Backdrop
      className="detail-backdrop"
      isOpen={index !== -1}
      onOpenChange={(open) => { if (!open) onClose(); }}
    >
      <Drawer.Content placement="right" className="detail-content">
        <Drawer.Dialog id="detail-pane" className="detail" data-project={record?.project}>
          {record && (
            <>
              <Drawer.Header className="detail-header">
                <div className="detail-bar">
                  {narrow && (
                    <Button id="detail-back" variant="ghost" size="sm" onPress={onClose}>
                      <Icon name="back" />
                      Projects
                    </Button>
                  )}
                  <div className="detail-step">
                    <Button id="detail-previous" isIconOnly size="sm" variant="ghost"
                      aria-label="Previous project" isDisabled={position === 0}
                      onPress={() => step(position - 1)}>
                      <Icon name="up" />
                    </Button>
                    <Button id="detail-next" isIconOnly size="sm" variant="ghost"
                      aria-label="Next project" isDisabled={position >= records.length - 1}
                      onPress={() => step(position + 1)}>
                      <Icon name="down" />
                    </Button>
                    <span role="status" aria-atomic="true">
                      <span className="sr-only">{record.project}, project </span>
                      {position + 1} of {records.length}
                    </span>
                  </div>
                  {!narrow && (
                    <CloseButton id="detail-close" aria-label="Close project" onPress={onClose} />
                  )}
                </div>
                {dropBlocked && <p role="alert">Close this project to import files.</p>}
                <div className="detail-title" key={record.project} data-direction={direction}>
                  <div className="project-identity">
                    <ProjectArt analysis={record.analysis} />
                    <Drawer.Heading>{record.project}</Drawer.Heading>
                  </div>
                  <p className="detail-meta">
                    <Status status={record.analysis.status} label={record.analysis.statusLabel} />
                    <span>{record.analysis.profile}</span>
                    <Source record={record} />
                  </p>
                </div>
              </Drawer.Header>
              <Tabs variant="secondary" className="detail-tabs" selectedKey={page} onSelectionChange={onPage}>
                <Tabs.ListContainer>
                  <Tabs.List aria-label="Project details">
                    {Object.keys(PAGES).map((name) => (
                      <Tabs.Tab key={name} id={name}>
                        <Icon name={name} />
                        {name}
                        <Tabs.Indicator />
                      </Tabs.Tab>
                    ))}
                  </Tabs.List>
                </Tabs.ListContainer>
                <Drawer.Body className="detail-body" key={`${page}:${record.project}`}>
                  {Object.entries(PAGES).map(([name, Page]) => (
                    <Tabs.Panel key={name} id={name}>
                      <div className="detail-page" data-direction={direction}>
                        <Page record={record} />
                      </div>
                    </Tabs.Panel>
                  ))}
                </Drawer.Body>
              </Tabs>
            </>
          )}
        </Drawer.Dialog>
      </Drawer.Content>
    </Drawer.Backdrop>
  );
}
