import { Coast, EmptyArt } from "./art.jsx";
import { Alert, Button, CloseButton, Dropdown, Kbd, Label, SearchField, Tabs } from "@heroui/react";
import { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { ProjectDetail } from "./detail.jsx";
import {
  formatBytes, formatInteger, matchesSearch, mergeSnapshots, plural, readSnapshots, samples,
  sortRecords, STATUS_LABELS, STATUSES,
} from "./model.js";
import { HarborMark, Icon, Status } from "./parts.jsx";
import { ProjectTable } from "./table.jsx";

const MAX_LISTED_ERRORS = 10;
const THEMES = { system: "System", light: "Light", dark: "Dark" };

function AppearanceMenu() {
  const [theme, setTheme] = useState(window.HarborTheme.get);
  return (
    <Dropdown>
      <Button id="appearance" isIconOnly variant="ghost" aria-label={`Appearance: ${THEMES[theme]}`}>
        <Icon name={theme} />
      </Button>
      <Dropdown.Popover placement="bottom end" className="menu-popover">
        <Dropdown.Menu
          aria-label="Appearance"
          selectionMode="single"
          disallowEmptySelection
          selectedKeys={[theme]}
          onSelectionChange={([next]) => {
            setTheme(next);
            window.HarborTheme.set(next);
          }}
        >
          {Object.entries(THEMES).map(([id, label]) => (
            <Dropdown.Item key={id} id={id} textValue={label}>
              <Dropdown.ItemIndicator />
              <Label>{label}</Label>
            </Dropdown.Item>
          ))}
        </Dropdown.Menu>
      </Dropdown.Popover>
    </Dropdown>
  );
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
      role={status === "danger" ? "alert" : "status"}>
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

function summarize(records, mode) {
  if (records.length === 0) return "Import a usage snapshot to see where each project stands.";
  const atRisk = records.filter(({ analysis }) => ["critical", "elevated"].includes(analysis.status)).length;
  const stored = records.reduce((sum, { analysis }) => sum + analysis.meteredBytes, 0);
  const risk = atRisk === 0
    ? "No projects are close to a storage limit."
    : `${formatInteger(atRisk)} of ${plural(records.length, "project")} ${atRisk === 1 ? "is" : "are"} close to a storage limit.`;
  return `${risk} ${formatBytes(stored)} stored in ${mode === "sample" ? "this sample" : "total"}.`;
}

function App() {
  const [mode, setMode] = useState("sample");
  const [imported, setImported] = useState([]);
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const [sort, setSort] = useState({ column: "usage", direction: "descending" });
  const [selected, setSelected] = useState(null);
  const [page, setPage] = useState("Overview");
  const [feedback, setFeedback] = useState(null);
  const fileInput = useRef(null);
  const importRun = useRef(0);

  const active = mode === "imported" ? imported : samples;
  const { counts, visible } = useMemo(() => {
    const found = active.filter((record) => matchesSearch(record, query));
    const counts = { all: found.length };
    for (const id of STATUSES) {
      counts[id] = found.filter((record) => record.analysis.status === id).length;
    }
    const shown = status === "all" ? found : found.filter((r) => r.analysis.status === status);
    return { counts, visible: sortRecords(shown, sort) };
  }, [active, query, status, sort]);
  const filtered = query.trim() !== "" || status !== "all";

  function resetFilters() {
    setQuery("");
    setStatus("all");
  }

  function changeMode(next) {
    setMode(next);
    setSelected(null);
  }

  async function importFiles(files) {
    const run = ++importRun.current;
    const { records, errors } = await readSnapshots(files);
    // A newer import or a clear replaces this one.
    if (run !== importRun.current) return;
    if (records.length === 0) {
      setFeedback({ status: "danger", title: "Nothing was imported", details: errors });
      return;
    }
    const count = new Set(records.map((record) => record.project)).size;
    setImported((current) => mergeSnapshots(current, records));
    changeMode("imported");
    resetFilters();
    setFeedback(errors.length > 0
      ? {
          status: "warning",
          title: `Imported ${plural(count, "project")}. ${plural(errors.length, "problem")} found in the other files.`,
          details: errors,
        }
      : { status: "success", title: `Imported ${plural(count, "project")}` });
  }

  function clearImported() {
    importRun.current += 1;
    setFeedback({ status: "success", title: `Cleared ${plural(imported.length, "imported project")}` });
    setImported([]);
    setSelected(null);
    resetFilters();
  }

  useEffect(() => {
    // Capture runs before the components' own handlers, so an open sheet or
    // menu keeps its Escape key.
    function onKeyDown(event) {
      if (document.querySelector('[role="dialog"], [role="menu"]')) return;
      const search = document.getElementById("project-search");
      const typing = event.target.closest?.("input, textarea, select");
      if (event.key === "/" && !typing && !event.metaKey && !event.ctrlKey && !event.altKey) {
        event.preventDefault();
        event.stopPropagation();
        search?.focus();
        search?.select();
      } else if (event.key === "Escape") {
        if (event.target === search && query) return; // The field clears itself.
        if (feedback) setFeedback(null);
        else if (filtered) resetFilters();
      }
    }
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [feedback, filtered, query]);

  const chooseFiles = () => fileInput.current.click();

  let content;
  if (active.length === 0) {
    content = (
      <Empty
        title="No imported projects"
        action={<Button id="empty-import-btn" variant="outline" onPress={chooseFiles}>Choose files</Button>}
      >
        Choose one or more usage snapshots in JSON. They stay in this tab and are gone when you close it.
      </Empty>
    );
  } else if (visible.length === 0) {
    content = (
      <Empty
        search
        title="No matching projects"
        action={<Button variant="outline" onPress={resetFilters}>Reset filters</Button>}
      >
        Try a different name or status.
      </Empty>
    );
  } else {
    content = (
      <ProjectTable records={visible} selected={selected} sort={sort} onSort={setSort} onOpen={setSelected} />
    );
  }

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
        <div className="page-title">
          <Coast />
          <h1>Projects</h1>
          <p id="summary">{summarize(active, mode)}</p>
        </div>

        {feedback && <Feedback feedback={feedback} onDismiss={() => setFeedback(null)} />}

        <Tabs className="workspace" selectedKey={mode} onSelectionChange={changeMode}>
          <div className="toolbar">
            <Tabs.ListContainer className="datasets">
              <Tabs.List aria-label="Data">
                <Tabs.Tab id="sample" data-mode="sample">
                  Sample
                  <Tabs.Indicator />
                </Tabs.Tab>
                <Tabs.Tab id="imported" data-mode="imported">
                  Imported
                  {imported.length > 0 && <span id="imported-count" className="tab-count">{formatInteger(imported.length)}</span>}
                  <Tabs.Indicator />
                </Tabs.Tab>
              </Tabs.List>
            </Tabs.ListContainer>
            {mode === "imported" && imported.length > 0 && (
              <Button id="clear-imported-btn" variant="ghost" onPress={clearImported}>Clear</Button>
            )}
            {active.length > 0 && (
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
            )}
          </div>
          {["sample", "imported"].map((id) => (
            <Tabs.Panel key={id} id={id} className="dataset">{content}</Tabs.Panel>
          ))}
        </Tabs>

        {active.length > 0 && (
          <footer className="table-footer">
            <span id="result-count" role="status">
              {filtered
                ? `${formatInteger(visible.length)} of ${plural(active.length, "project")}`
                : plural(active.length, "project")}
            </span>
            {filtered && visible.length > 0 && (
              <Button id="reset-filters-btn" size="sm" variant="ghost" onPress={resetFilters}>Reset filters</Button>
            )}
            <span className="table-footer-note">
              {mode === "sample" ? "Example data included with Harbor" : "Snapshots stay in this tab"}
            </span>
          </footer>
        )}
      </main>

      <ProjectDetail
        key={mode === "imported" && imported.length ? "imports" : "sample"}
        records={visible}
        project={selected}
        page={page}
        onClose={() => setSelected(null)}
        onPage={setPage}
        onSelect={setSelected}
      />
    </>
  );
}

createRoot(document.getElementById("root")).render(<App />);
