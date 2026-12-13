import { ProjectArt } from "./art.jsx";
import { Table } from "@heroui/react";
import { formatBytes, formatPercent, headroom } from "./model.js";
import { Status, UsageMeter, useMedia } from "./parts.jsx";

const COLUMNS = {
  project: { label: "Project" },
  status: { label: "Status", largestFirst: true },
  profile: { label: "Type" },
  usage: { label: "Highest usage", largestFirst: true },
  left: { label: "Space left", numeric: true },
  stored: { label: "Stored", numeric: true, largestFirst: true },
  memory: { label: "Peak memory", numeric: true, largestFirst: true },
};

const LAYOUTS = {
  wide: ["project", "status", "profile", "usage", "left", "stored", "memory"],
  medium: ["project", "status", "usage", "left", "stored"],
  narrow: ["project", "usage"],
};

function CellContent({ column, layout, record }) {
  const { analysis, project, usage } = record;
  const { peakMeter } = analysis;
  switch (column) {
    case "project":
      return (
        <div className="project-identity">
          <ProjectArt analysis={analysis} />
          <div className="cell-project">
            <span className="name-line">
              <span className="project-name" title={project}>{project}</span>
              {record.previous && (
                <span className="has-comparison" title="Compare with previous import" aria-label="Comparison available" role="img">
                  <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                    <rect x="2" y="6" width="5" height="8" rx="1" opacity=".5" />
                    <rect x="9" y="2" width="5" height="12" rx="1" />
                  </svg>
                </span>
              )}
            </span>
            {layout === "medium" && <span className="cell-note">{analysis.profile}</span>}
            {layout === "narrow" && (
              <span className="cell-note">
                <Status status={analysis.status} label={analysis.statusLabel} />
              </span>
            )}
          </div>
        </div>
      );
    case "status":
      return <Status status={analysis.status} label={analysis.statusLabel} />;
    case "profile":
      return <span className="cell-muted">{analysis.profile}</span>;
    case "usage":
      return (
        <div className="cell-usage">
          <span className="cell-usage-label">{peakMeter.label}</span>
          <span className="cell-usage-value">{formatPercent(peakMeter.ratio)}</span>
          <UsageMeter meter={peakMeter} />
        </div>
      );
    case "left":
      return peakMeter.used > peakMeter.limit
        ? headroom(peakMeter)
        : formatBytes(peakMeter.limit - peakMeter.used);
    case "stored":
      return formatBytes(analysis.meteredBytes);
    case "memory":
      return usage.worker ? (
        formatBytes(usage.worker.peak_resident_bytes)
      ) : (
        <span className="cell-muted">
          <span aria-hidden="true">—</span>
          <span className="sr-only">Not reported</span>
        </span>
      );
  }
}

export function ProjectTable({ records, selected, sort, onOpen, onSort }) {
  const wide = useMedia("(min-width: 1080px)");
  const medium = useMedia("(min-width: 700px)");
  const layout = wide ? "wide" : medium ? "medium" : "narrow";
  const columns = LAYOUTS[layout].map((id) => ({ id, ...COLUMNS[id] }));

  function changeSort(next) {
    // Usage, size and memory are most useful from the top down.
    const fresh = next.column !== sort.column;
    onSort(fresh && COLUMNS[next.column].largestFirst ? { ...next, direction: "descending" } : next);
  }

  return (
    <Table variant="secondary" className="projects" data-layout={layout}>
      <Table.ScrollContainer>
        <Table.Content
          key={layout}
          id="project-list"
          aria-label="Projects"
          sortDescriptor={sort}
          onSortChange={changeSort}
          onRowAction={onOpen}
        >
          <Table.Header columns={columns}>
            {(column) => (
              <Table.Column
                id={column.id}
                allowsSorting
                isRowHeader={column.id === "project"}
                className={`col-${column.id}${column.numeric ? " is-numeric" : ""}`}
              >
                {({ sortDirection }) => (
                  <Table.SortableColumnHeader sortDirection={sortDirection}>
                    {column.label}
                  </Table.SortableColumnHeader>
                )}
              </Table.Column>
            )}
          </Table.Header>
          <Table.Body items={records} dependencies={[columns, selected]}>
            {(record) => (
              <Table.Row
                id={record.project}
                columns={columns}
                dependencies={[selected]}
                textValue={record.project}
                data-project-id={record.project}
                className={record.project === selected ? "is-open" : ""}
              >
                {(column) => (
                  <Table.Cell className={column.numeric ? "is-numeric" : ""}>
                    <CellContent column={column.id} layout={layout} record={record} />
                  </Table.Cell>
                )}
              </Table.Row>
            )}
          </Table.Body>
        </Table.Content>
      </Table.ScrollContainer>
    </Table>
  );
}
