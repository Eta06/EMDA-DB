import { Button } from "@heroui/react";
import { useEffect, useRef, useState } from "react";
import { ImportArt } from "./art.jsx";
import { Icon } from "./parts.jsx";

const EXPORT_COMMAND = `python3.15 -I scripts/export_project_usage.py \\
  --host 127.0.0.1 --port 7443 \\
  --server-name localhost --ca-file /path/to/ca.pem \\
  --project my-project --credential operator \\
  --bundle snapshot-1.json`;

const ACCEPTED_FORMATS = [
  { name: "Snapshot bundle", hint: "{ projects: [...] }" },
  { name: "Protocol envelope", hint: "{ ok: true, result }" },
  { name: "Usage object", hint: "client.project_usage()" },
];

export function Onboarding({ dragging, onChooseFiles, onDropFiles }) {
  const [copied, setCopied] = useState(false);
  const resetTimer = useRef(null);

  useEffect(() => () => clearTimeout(resetTimer.current), []);

  async function copyCommand() {
    if (!navigator.clipboard?.writeText) return;
    try {
      await navigator.clipboard.writeText(EXPORT_COMMAND);
      setCopied(true);
      clearTimeout(resetTimer.current);
      resetTimer.current = setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard access can be unavailable on restricted file:// contexts.
    }
  }

  return (
    <div className="onboarding">
      <section
        id="import-dropzone"
        className="dropzone"
        data-dragging={dragging ? "true" : "false"}
        aria-labelledby="onboarding-drop-title"
        aria-describedby="onboarding-drop-desc"
        onDragOver={(event) => {
          event.preventDefault();
          if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
        }}
        onDrop={(event) => {
          event.preventDefault();
          event.stopPropagation();
          onDropFiles(event);
        }}
      >
        <ImportArt dragging={dragging} />
        <h2 id="onboarding-drop-title">
          {dragging ? "Release to import snapshots" : "Import emda-server usage snapshots"}
        </h2>
        <p id="onboarding-drop-desc" className="dropzone-lead">
          Drop one or more local <code>.json</code> exports here, or choose them from your computer.
          Every file is validated strictly against the <code>emda-server</code> schema in memory.
        </p>
        <div className="dropzone-actions">
          <Button id="empty-import-btn" variant="primary" onPress={onChooseFiles}>
            <Icon name="import" />
            Choose JSON files
          </Button>
        </div>
        <ul className="format-list" aria-label="Accepted snapshot formats">
          {ACCEPTED_FORMATS.map(({ name, hint }) => (
            <li key={name} className="format-chip">
              <span>{name}</span>
              <code>{hint}</code>
            </li>
          ))}
        </ul>
        <ul className="privacy-strip" aria-label="Privacy guarantees">
          <li>Offline only</li>
          <li>In-memory tab</li>
          <li>Secrets rejected</li>
        </ul>
      </section>

      <div className="onboarding-grid">
        <section className="guide-card" aria-labelledby="guide-export-title">
          <div className="guide-heading">
            <span className="guide-icon" aria-hidden="true">
              <Icon name="terminal" />
            </span>
            <div>
              <h3 id="guide-export-title">Export from a running server</h3>
              <p>Capture a real <code>project_usage</code> snapshot with an admin credential.</p>
            </div>
          </div>
          <div className="command-card">
            <div className="command-bar">
              <span>scripts/export_project_usage.py</span>
              <Button
                id="copy-export-cmd"
                size="sm"
                variant="ghost"
                className="copy-button"
                aria-label={copied ? "Copied export command" : "Copy export command"}
                onPress={copyCommand}
              >
                <Icon name={copied ? "check" : "copy"} />
                <span>{copied ? "Copied" : "Copy"}</span>
              </Button>
            </div>
            <pre className="command-code" tabIndex={0}><code>{EXPORT_COMMAND}</code></pre>
          </div>
          <p className="guide-footnote">
            Prompts for the admin token and writes a new owner-only file without saving credentials.
            You can also save <code>client.project_usage()</code> (Python) or{" "}
            <code>client.projectUsage()</code> (Node.js) directly—raw files derive their project
            label from the filename.
          </p>
        </section>

        <section className="guide-card guide-stack" aria-label="Comparison and privacy">
          <div className="guide-item">
            <span className="guide-icon" aria-hidden="true">
              <Icon name="compare" />
            </span>
            <div>
              <h3>Compare snapshots over time</h3>
              <p>
                Include <code>--bundle</code> to record the project ID and UTC capture time. Export
                two files under different names, then import or drop the earlier snapshot followed
                by the later one to inspect storage and peak memory changes in <strong>Overview</strong>.
              </p>
            </div>
          </div>

          <div className="guide-item">
            <span className="guide-icon" aria-hidden="true">
              <Icon name="shield" />
            </span>
            <div>
              <h3>Strict local privacy</h3>
              <p>
                Harbor makes zero network requests and never persists project data—only your
                appearance choice is saved. Credential or server config files (<code>token</code>,{" "}
                <code>credentials</code>, <code>tls_key</code>, <code>store_key_file</code>) are
                refused immediately without displaying their values. Clear or reload anytime to
                wipe the tab.
              </p>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
