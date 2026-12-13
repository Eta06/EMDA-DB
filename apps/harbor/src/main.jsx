import { Coast, EmptyArt } from "./art.jsx";
import { Alert, Button, CloseButton, Dropdown, Kbd, Label, SearchField } from "@heroui/react";
import { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { ProjectDetail } from "./detail.jsx";
import { LiveApp } from "./live.jsx";
import {
  formatBytes, formatInteger, matchesSearch, mergeSnapshots, plural, readSnapshots,
  sortRecords, STATUS_LABELS, STATUSES,
} from "./model.js";
import { Onboarding } from "./onboarding.jsx";
import {
  Announcer, AppearanceMenu, HarborMark, Icon, Status, useFeedback, useFocusRecovery,
} from "./parts.jsx";
import { ProjectTable } from "./table.jsx";

const MAX_LISTED_ERRORS = 10;

function hasDraggedFiles(event) {
  const types = event.dataTransfer?.types;
  return Boolean(types && Array.from(types).includes("Files"));
}

function StatusFilter({ counts, status, onChange }) {
  return (
    <Dropdown>
      <Button id="status-filter" variant="outline" className="filter-button">
        {status === "all" ? "All statuses" : <Status status={status} label={STATUS_LABELS[status]} />}
        <Icon name="chevronDown" />
      </Button>
      <Dropdown.Popover placement="bottom end" className="menu-popover">
        <Dropdown.Menu
          aria-label="Filter by status"
          selectionMode="single"
          disallowEmptySelection
          selectedKeys={[status]}
          onSelectionChange={([next]) => onChange(next)}
        >
          {["all", ...STATUSES].map((id) => (
            <Dropdown.Item key={id} id={id} textValue={STATUS_LABELS[id] ?? "All statuses"}>
              <Dropdown.ItemIndicator />
              <Label>
                {id === "all" ? "All statuses" : <Status status={id} label={STATUS_LABELS[id]} />}
              </Label>
              <span className="menu-count">{formatInteger(counts[id])}</span>
            </Dropdown.Item>
          ))}
        </Dropdown.Menu>
      </Dropdown.Popover>
    </Dropdown>
  );
}

function Feedback({ feedback, onDismiss }) {
  const { status, title, details = [] } = feedback;
  const hidden = details.length - MAX_LISTED_ERRORS;
  return (
    <Alert id="import-feedback" className="feedback" status={status}
      role={status === "danger" ? "alert" : undefined}>
      <Alert.Indicator />
      <Alert.Content>
        <Alert.Title>{title}</Alert.Title>
        {details.length > 0 && (
          <Alert.Description render={(props) => <div {...props} />}>
            <ul>
              {details.slice(0, MAX_LISTED_ERRORS).map((line, i) => <li key={i}>{line}</li>)}
              {hidden > 0 && <li>{plural(hidden, "more problem")} not shown</li>}
            </ul>
          </Alert.Description>
        )}
      </Alert.Content>
      <CloseButton aria-label="Dismiss" onPress={onDismiss} />
    </Alert>
  );
}

function Empty({ search, title, children, action }) {
  return (
    <div className="empty">
      <EmptyArt search={search} />
      <h2>{title}</h2>
      <p>{children}</p>
      {action}
    </div>
  );
}

function summarize(records) {
  if (records.length === 0) {
    return "Inspect real emda-server usage snapshots offline. Nothing leaves this tab.";
  }
  const atRisk = records.filter(({ analysis }) => ["critical", "elevated"].includes(analysis.status)).length;
  const stored = records.reduce((sum, { analysis }) => sum + analysis.meteredBytes, 0);
  const risk = atRisk === 0
    ? "No projects are close to a storage limit."
    : `${formatInteger(atRisk)} of ${plural(records.length, "project")} ${atRisk === 1 ? "is" : "are"} close to a storage limit.`;
  return `${risk} ${formatBytes(stored)} stored in total.`;
}

function App() {
  const [records, setRecords] = useState([]);
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const [sort, setSort] = useState({ column: "usage", direction: "descending" });
  const [selected, setSelected] = useState(null);
  const [page, setPage] = useState("Overview");
  const { feedback, message, report } = useFeedback();
  const sheetOpen = selected !== null;
  const [dropBlocked, setDropBlocked] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [session, setSession] = useState(0);
  const recoverFocus = useFocusRecovery(records.length ? "project-search" : "empty-import-btn");
  const fileInput = useRef(null);
  const importRun = useRef(0);
  const dragDepth = useRef(0);
  const importRef = useRef(null);

  const { counts, visible } = useMemo(() => {
    const found = records.filter((record) => matchesSearch(record, query));
    const counts = { all: found.length };
    for (const id of STATUSES) {
      counts[id] = found.filter((record) => record.analysis.status === id).length;
    }
    const shown = status === "all" ? found : found.filter((r) => r.analysis.status === status);
    return { counts, visible: sortRecords(shown, sort) };
  }, [records, query, status, sort]);
  const filtered = query.trim() !== "" || status !== "all";

  function dismissFeedback() {
    recoverFocus();
    report(null);
  }

  function resetFilters() {
    recoverFocus();
    setQuery("");
    setStatus("all");
  }

  async function importFiles(files) {
    if (!files || files.length === 0) return;
    const run = ++importRun.current;
    const { records: imported, errors } = await readSnapshots(files);
    // A newer import or a clear replaces this one.
    if (run !== importRun.current) return;
    if (imported.length === 0) {
      recoverFocus();
      report({ status: "danger", title: "Nothing was imported", details: errors });
      return;
    }
    const count = new Set(imported.map((record) => record.project)).size;
    setRecords((current) => mergeSnapshots(current, imported));
    setSelected(null);
    resetFilters();
    const result = errors.length > 0
      ? {
          status: "warning",
          title: `Imported ${plural(count, "project")}. ${plural(errors.length, "problem")} found in the other files.`,
          details: errors,
        }
      : { status: "success", title: `Imported ${plural(count, "project")}` };
    report(result, result.title);
  }
  importRef.current = importFiles;

  function handleDropFiles(event) {
    dragDepth.current = 0;
    setDragging(false);
    const files = Array.from(event.dataTransfer?.files ?? []);
    if (files.length > 0) {
      importRef.current(files);
    } else {
      report({
        status: "danger",
        title: "Nothing was imported",
        details: ["Drop one or more local JSON snapshot files from your computer."],
      });
    }
  }

  function clearImported() {
    importRun.current += 1;
    const cleared = `Cleared ${plural(records.length, "imported project")}`;
    report({ status: "success", title: cleared }, cleared);
    setRecords([]);
    setSelected(null);
    setSession((value) => value + 1);
    resetFilters();
  }

  useEffect(() => {
    // Block the entire window, including the backdrop. A rejected drag
    // may never dispatch drop, so give feedback as soon as it enters.
    function blockSheetDrop(event) {
      if (!sheetOpen) return false;
      if (event.dataTransfer) event.dataTransfer.dropEffect = "none";
      resetDrag();
      setDropBlocked(true);
      return true;
    }
    function onDragEnter(event) {
      if (!hasDraggedFiles(event)) return;
      event.preventDefault();
      if (blockSheetDrop(event)) return;
      dragDepth.current += 1;
      setDragging(true);
    }
    function onDragOver(event) {
      if (!hasDraggedFiles(event)) return;
      event.preventDefault();
      if (blockSheetDrop(event)) return;
      if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
      setDragging(true);
    }
    function onDragLeave(event) {
      if (!hasDraggedFiles(event)) return;
      dragDepth.current = Math.max(0, dragDepth.current - 1);
      if (dragDepth.current === 0) setDragging(false);
    }
    function onDrop(event) {
      if (!hasDraggedFiles(event) && !(event.dataTransfer?.files?.length > 0)) return;
      event.preventDefault();
      if (blockSheetDrop(event)) return;
      handleDropFiles(event);
    }
    function resetDrag() {
      dragDepth.current = 0;
      setDragging(false);
    }
    if (sheetOpen) resetDrag();
    else setDropBlocked(false);
    window.addEventListener("dragenter", onDragEnter);
    window.addEventListener("dragover", onDragOver);
    window.addEventListener("dragleave", onDragLeave);
    window.addEventListener("drop", onDrop);
    window.addEventListener("dragend", resetDrag);
    window.addEventListener("blur", resetDrag);
    return () => {
      window.removeEventListener("dragenter", onDragEnter);
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("dragleave", onDragLeave);
      window.removeEventListener("drop", onDrop);
      window.removeEventListener("dragend", resetDrag);
      window.removeEventListener("blur", resetDrag);
    };
  }, [sheetOpen]);

  useEffect(() => {
    // Capture runs before the components' own handlers, so an open sheet or
    // menu keeps its Escape key.
    function onKeyDown(event) {
      if (document.querySelector('[role="dialog"]:not([data-exiting]), [role="menu"]:not([data-exiting])')) return;
      const search = document.getElementById("project-search");
      const typing = event.target.closest?.("input, textarea, select");
      if (event.key === "/" && !typing && !event.metaKey && !event.ctrlKey && !event.altKey) {
        // A single-character shortcut acts only while its own list has focus (WCAG 2.1.4).
        if (!search || !event.target.closest?.(".dataset")) return;
        event.preventDefault();
        event.stopPropagation();
        search.focus();
        search.select();
      } else if (event.key === "Escape") {
        if (event.target === search && query) return; // The field clears itself.
        if (feedback) dismissFeedback();
        else if (filtered) resetFilters();
      }
    }
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [feedback, filtered, query]);

  const chooseFiles = () => fileInput.current.click();

  return (
    <>
      <header className="app-header">
        <div className="app-header-inner">
          <span className="brand"><HarborMark />Harbor</span>
          <AppearanceMenu />
          <Button id="import-trigger-btn" variant="primary" onPress={chooseFiles}>
            <Icon name="import" />
            Import
          </Button>
          <input
            ref={fileInput}
            id="usage-file-input"
            type="file"
            accept=".json,application/json"
            multiple
            hidden
            aria-label="Usage snapshots"
            onChange={(event) => {
              const files = [...event.target.files];
              event.target.value = "";
              if (files.length > 0) importFiles(files);
            }}
          />
        </div>
      </header>

      <main id="main-content">
        <Announcer message={message} />
        <div className="page-title">
          <Coast />
          <h1>Projects</h1>
          <p id="summary">{summarize(records)}</p>
        </div>

        {feedback && <Feedback key={feedback.id} feedback={feedback} onDismiss={dismissFeedback} />}

        {records.length === 0 ? (
          <Onboarding
            dragging={dragging}
            onChooseFiles={chooseFiles}
            onDropFiles={handleDropFiles}
          />
        ) : (
          <section className="workspace" aria-label="Imported projects">
            <div className="toolbar">
              <div className="workspace-meta">
                <span id="imported-count" className="workspace-count">
                  {plural(records.length, "project")} loaded
                </span>
                <Button id="clear-imported-btn" variant="ghost" onPress={clearImported}>Clear</Button>
              </div>
              <div className="filters">
                <SearchField aria-label="Search projects" value={query} onChange={setQuery} className="search">
                  <SearchField.Group>
                    <SearchField.SearchIcon />
                    <SearchField.Input id="project-search" placeholder="Search projects" spellCheck="false" />
                    {query ? <SearchField.ClearButton /> : <Kbd aria-hidden="true">/</Kbd>}
                  </SearchField.Group>
                </SearchField>
                <StatusFilter counts={counts} status={status} onChange={setStatus} />
              </div>
            </div>

            <div className="dataset">
              {visible.length === 0 ? (
                <Empty
                  search
                  title="No matching projects"
                  action={<Button variant="outline" onPress={resetFilters}>Reset filters</Button>}
                >
                  Try a different name or status.
                </Empty>
              ) : (
                <ProjectTable
                  records={visible}
                  selected={selected}
                  sort={sort}
                  onSort={setSort}
                  onOpen={setSelected}
                />
              )}
            </div>

            <footer className="table-footer">
              <span id="result-count" role="status">
                {filtered
                  ? `${formatInteger(visible.length)} of ${plural(records.length, "project")}`
                  : plural(records.length, "project")}
              </span>
              {filtered && visible.length > 0 && (
                <Button id="reset-filters-btn" size="sm" variant="ghost" onPress={resetFilters}>
                  Reset filters
                </Button>
              )}
              <span className="table-footer-note">
                Drop JSON snapshots to add or compare · Stays in this tab
              </span>
            </footer>
          </section>
        )}
      </main>

      {records.length > 0 && dragging && (
        <div id="drop-overlay" className="drop-overlay" role="status" aria-live="polite">
          <div className="drop-overlay-card">
            <span className="drop-overlay-icon" aria-hidden="true">
              <Icon name="import" />
            </span>
            <h2>Drop JSON snapshots to import</h2>
            <p>Matching bundled projects will compare with your previous import.</p>
          </div>
        </div>
      )}

      <ProjectDetail
        key={session}
        records={visible}
        project={selected}
        dropBlocked={dropBlocked}
        page={page}
        onClose={() => setSelected(null)}
        onPage={setPage}
        onSelect={setSelected}
      />
    </>
  );
}

const liveTransport = typeof window.HarborLive?.request === "function" ? window.HarborLive : null;
createRoot(document.getElementById("root")).render(
  liveTransport ? <LiveApp transport={liveTransport} /> : <App />,
);
