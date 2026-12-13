import {
  Alert, AlertDialog, Button, Chip, CloseButton, Description, Input, Label, Spinner, TextField,
} from "@heroui/react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Coast, ProjectArt } from "./art.jsx";
import { UsageTabs } from "./detail.jsx";
import {
  formatDurationMs, formatReclaimOutcome, normalizeLiveError, parseLiveRefresh, validateWakeOutcome,
  STORAGE_STATE_DESCRIPTIONS, STORAGE_STATES,
} from "./live-model.js";
import { formatBytes, formatCaptured } from "./model.js";
import {
  Announcer, AppearanceMenu, HarborMark, Icon, Status, useFeedback, useFocusRecovery,
} from "./parts.jsx";

const spoken = ({ title, details }) => [`${title}.`, ...details].join(" ");

function StorageStatusBadge({ storage }) {
  const label = STORAGE_STATES[storage] ?? "Unknown";
  return (
    <span
      id="live-storage-status"
      className="live-storage-pill"
      data-storage-state={storage}
    >
      <span className="live-storage-dot" aria-hidden="true" />
      <span>Storage {label.toLowerCase()}</span>
    </span>
  );
}

function OutcomeUnknownBanner({ caution, busy, onRefresh }) {
  const actionLabel = caution.action === "wake"
    ? "wake"
    : caution.action === "reclaim"
    ? "reclaim"
    : "refresh";
  return (
    <Alert
      id="live-outcome-unknown"
      className="feedback live-caution"
      status="warning"
      role="alert"
      data-error-code={caution.code}
    >
      <Alert.Indicator />
      <Alert.Content>
        <Alert.Title id="live-outcome-unknown-title">Action outcome unknown — manual refresh required</Alert.Title>
        <Alert.Description render={(props) => <div {...props} />}>
          <p id="live-outcome-unknown-detail">
            The previous {actionLabel} request ended without a confirmed server result ({caution.message}).
            Harbor never retries automatically and has paused Wake and Reclaim until you manually refresh
            to verify current storage state.
          </p>
          <div className="live-caution-meta">
            <span>
              Error code: <code id="live-outcome-unknown-code" className="live-error-code">{caution.code}</code>
            </span>
            <Button
              id="live-caution-refresh-btn"
              // Focus lands here, so the warning is read with the button.
              aria-describedby="live-outcome-unknown-title live-outcome-unknown-detail"
              size="sm"
              variant="outline"
              isDisabled={busy}
              onPress={onRefresh}
            >
              {busy ? <Spinner size="sm" color="current" /> : <Icon name="refresh" />}
              Refresh now
            </Button>
          </div>
        </Alert.Description>
      </Alert.Content>
    </Alert>
  );
}

function LiveFeedback({ feedback, onDismiss }) {
  const isAlert = feedback.status === "danger" || feedback.status === "warning";
  return (
    <Alert
      id="live-feedback"
      className="feedback"
      status={feedback.status}
      role={isAlert ? "alert" : undefined}
      data-error-code={feedback.code || undefined}
    >
      <Alert.Indicator />
      <Alert.Content>
        <Alert.Title>{feedback.title}</Alert.Title>
        {(feedback.details?.length > 0 || feedback.code) && (
          <Alert.Description render={(props) => <div {...props} />}>
            {feedback.details?.length > 0 && (
              <ul>
                {feedback.details.map((line, index) => (
                  <li key={index}>{line}</li>
                ))}
              </ul>
            )}
            {feedback.code && (
              <p className="live-error-code-line">
                Error code: <code id="live-error-code" className="live-error-code">{feedback.code}</code>
              </p>
            )}
          </Alert.Description>
        )}
      </Alert.Content>
      <CloseButton aria-label="Dismiss" onPress={onDismiss} />
    </Alert>
  );
}

function ReclaimDialog({
  formRef,
  isOpen,
  project,
  economy,
  value,
  busy,
  canReclaim,
  onChange,
  onCancel,
  onConfirm,
}) {
  const inputRef = useRef(null);
  useLayoutEffect(() => {
    // Keep a tab stop inside the modal when both actions become disabled.
    if (isOpen && busy) inputRef.current?.focus();
  }, [isOpen, busy]);

  const exactMatch = Boolean(project && value === project);
  const canSubmit = Boolean(exactMatch && canReclaim);

  function handleSubmit(event) {
    event.preventDefault();
    if (!canSubmit) return;
    onConfirm();
  }

  return (
    <AlertDialog.Backdrop
      className="live-dialog-backdrop"
      variant="blur"
      isOpen={isOpen}
      isDismissable={!busy}
      isKeyboardDismissDisabled={busy}
      onOpenChange={(open) => {
        if (!open && !busy) onCancel();
      }}
    >
      <AlertDialog.Container placement="center" size="md">
        <AlertDialog.Dialog id="reclaim-dialog" className="live-dialog">
          <AlertDialog.Header>
            <AlertDialog.Icon status="danger" />
            <AlertDialog.Heading>Reclaim economy storage</AlertDialog.Heading>
          </AlertDialog.Header>
          <form ref={formRef} id="reclaim-confirm-form" onSubmit={handleSubmit} className="live-dialog-form-wrap">
            <AlertDialog.Body>
              <p className="live-dialog-lead">
                Reclaim compacts unused space in the economy store for{" "}
                <code className="live-inline-code">{project}</code>
                {economy ? ` (currently ${formatBytes(economy.used_bytes)} of ${formatBytes(economy.limit_bytes)})` : ""}.
              </p>
              <div id="reclaim-warning" className="live-dialog-notice" role="note">
                <Icon name="warning" />
                <p>
                  <strong>Blocking operation (grant 0).</strong> New storage requests for this
                  project can return <code>busy</code> during reclaim. No extra quota is granted.
                  Harbor refreshes status and usage after a successful reclaim.
                </p>
              </div>
              <div className="live-dialog-field">
                <TextField
                  aria-describedby="reclaim-warning"
                  fullWidth
                  value={value}
                  onChange={onChange}
                  isReadOnly={busy}
                >
                  <Label htmlFor="reclaim-confirm-input">
                    Type <code className="live-inline-code">{project}</code> to confirm
                  </Label>
                  <Input
                    ref={inputRef}
                    id="reclaim-confirm-input"
                    variant="secondary"
                    autoComplete="off"
                    autoCapitalize="none"
                    autoCorrect="off"
                    spellCheck={false}
                    autoFocus
                    placeholder={project}
                  />
                  <Description role="status">
                    {busy
                      ? "Reclaim in progress. Wait for Harbor to confirm the result."
                      : "Must match the project ID exactly, including case and hyphens."}
                  </Description>
                </TextField>
              </div>
            </AlertDialog.Body>
            <AlertDialog.Footer className="live-dialog-footer">
              <Button
                id="reclaim-cancel-btn"
                type="button"
                variant="outline"
                isDisabled={busy}
                onPress={onCancel}
              >
                Cancel
              </Button>
              <Button
                id="reclaim-confirm-btn"
                type="submit"
                variant="danger"
                isDisabled={!canSubmit}
              >
                {busy ? <Spinner size="sm" color="current" /> : <Icon name="reclaim" />}
                {busy ? "Reclaiming…" : "Reclaim storage"}
              </Button>
            </AlertDialog.Footer>
          </form>
        </AlertDialog.Dialog>
      </AlertDialog.Container>
    </AlertDialog.Backdrop>
  );
}

export function LiveApp({ transport }) {
  const [snapshot, setSnapshot] = useState(null);
  const [page, setPage] = useState("Overview");
  const [activeOp, setActiveOp] = useState(null);
  const [stale, setStale] = useState(false);
  const [outcomeUnknown, setOutcomeUnknown] = useState(null);
  const { feedback, message: announcement, report, announce } = useFeedback();
  // The modal traps focus until its exit animation finishes and the form unmounts.
  const [reclaimForm, setReclaimForm] = useState(null);
  const [reclaimOpen, setReclaimOpen] = useState(false);
  const [reclaimInput, setReclaimInput] = useState("");

  const inFlightRef = useRef(false);
  const mountedRef = useRef(false);
  const snapshotRef = useRef(null);
  snapshotRef.current = snapshot;
  const staleRef = useRef(false);
  staleRef.current = stale;
  const outcomeUnknownRef = useRef(null);
  outcomeUnknownRef.current = outcomeUnknown;

  const busy = activeOp !== null;
  const hasEconomy = Boolean(snapshot?.usage?.economy_data);
  const canMutate = Boolean(snapshot && !busy && !stale && !outcomeUnknown);
  const canWake = canMutate && snapshot.status.storage === "closed";
  const canReclaim = canMutate && hasEconomy;

  const recoverFocus = useFocusRecovery(
    outcomeUnknown ? "live-caution-refresh-btn" : "live-refresh-btn",
    !busy && !reclaimOpen && !reclaimForm,
  );

  function dismissFeedback() {
    recoverFocus();
    report(null);
  }

  async function executeRefresh({ isMount = false } = {}) {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    if (!isMount) {
      recoverFocus();
      announce("Refreshing project status…");
    }
    setActiveOp("refresh");
    const wasRecovering = Boolean(staleRef.current || outcomeUnknownRef.current);
    try {
      const raw = await transport.request("refresh");
      const parsed = parseLiveRefresh(raw);
      if (!parsed.ok) {
        if (snapshotRef.current) setStale(true);
        report({
          status: "danger",
          title: "Refresh returned invalid data",
          details: [parsed.error],
          code: "invalid_response",
        });
        return;
      }
      setSnapshot(parsed.snapshot);
      setStale(false);
      setOutcomeUnknown(null);
      if (!isMount) {
        if (wasRecovering) {
          const recovered = {
            status: "success",
            title: "Project state refreshed",
            details: ["Live storage status and usage are up to date."],
          };
          report(recovered, spoken(recovered));
        } else {
          report(null, "Project status and usage refreshed.");
        }
      }
    } catch (error) {
      const { code, message } = normalizeLiveError(error, "Could not refresh project usage.");
      if (snapshotRef.current) setStale(true);
      if (code === "outcome_unknown") {
        setOutcomeUnknown({ action: "refresh", code, message });
        report(null);
      } else {
        report({
          status: "danger",
          title: "Refresh failed",
          details: [message],
          code,
        });
      }
    } finally {
      inFlightRef.current = false;
      setActiveOp(null);
    }
  }

  async function handleWake() {
    if (inFlightRef.current || !canWake) return;
    inFlightRef.current = true;
    recoverFocus();
    announce("Waking storage…");
    setActiveOp("wake");
    try {
      validateWakeOutcome(await transport.request("wake"));
    } catch (error) {
      const { code, message } = normalizeLiveError(error, "Could not wake project storage.");
      if (code === "outcome_unknown") {
        setOutcomeUnknown({ action: "wake", code, message });
        report(null);
      } else {
        report({
          status: "danger",
          title: "Wake failed",
          details: [message],
          code,
        });
      }
      inFlightRef.current = false;
      setActiveOp(null);
      return;
    }

    // Wake succeeded; always explicitly refresh to capture live status and usage.
    setActiveOp("refresh");
    try {
      const raw = await transport.request("refresh");
      const parsed = parseLiveRefresh(raw);
      if (!parsed.ok) {
        if (snapshotRef.current) setStale(true);
        report({
          status: "warning",
          title: "Storage woken, but follow-up refresh returned invalid data",
          details: [parsed.error],
          code: "invalid_response",
        });
        return;
      }
      setSnapshot(parsed.snapshot);
      setStale(false);
      setOutcomeUnknown(null);
      const woken = {
        status: "success",
        title: "Storage woken",
        details: ["Project status and usage refreshed."],
      };
      report(woken, spoken(woken));
    } catch (error) {
      const { code, message } = normalizeLiveError(
        error,
        "Could not refresh after waking storage.",
      );
      if (snapshotRef.current) setStale(true);
      if (code === "outcome_unknown") {
        setOutcomeUnknown({ action: "refresh", code, message });
        report(null);
      } else {
        report({
          status: "warning",
          title: "Storage woken, but follow-up refresh failed",
          details: [message],
          code,
        });
      }
    } finally {
      inFlightRef.current = false;
      setActiveOp(null);
    }
  }

  async function handleConfirmReclaim() {
    if (inFlightRef.current || !canReclaim || reclaimInput !== snapshot.project) return;

    const confirmation = reclaimInput;
    inFlightRef.current = true;
    recoverFocus();
    setActiveOp("reclaim");

    let reclaimSummary;
    try {
      const result = await transport.request("reclaim", confirmation);
      reclaimSummary = formatReclaimOutcome(result);
    } catch (error) {
      const { code, message } = normalizeLiveError(error, "Could not reclaim economy storage.");
      setReclaimOpen(false);
      setReclaimInput("");
      if (code === "outcome_unknown") {
        setOutcomeUnknown({ action: "reclaim", code, message });
        report(null);
      } else {
        report({
          status: "danger",
          title: "Reclaim failed",
          details: [message],
          code,
        });
      }
      inFlightRef.current = false;
      setActiveOp(null);
      return;
    }

    setReclaimOpen(false);
    setReclaimInput("");

    // Reclaim succeeded; always explicitly refresh to capture updated usage.
    setActiveOp("refresh");
    try {
      const raw = await transport.request("refresh");
      const parsed = parseLiveRefresh(raw);
      if (!parsed.ok) {
        if (snapshotRef.current) setStale(true);
        report({
          status: "warning",
          title: "Economy storage reclaimed, but follow-up refresh returned invalid data",
          details: [reclaimSummary, parsed.error],
          code: "invalid_response",
        });
        return;
      }
      setSnapshot(parsed.snapshot);
      setStale(false);
      setOutcomeUnknown(null);
      const reclaimed = {
        status: "success",
        title: "Economy storage reclaimed",
        details: [reclaimSummary, "Project status and usage refreshed."],
      };
      report(reclaimed, spoken(reclaimed));
    } catch (error) {
      const { code, message } = normalizeLiveError(
        error,
        "Could not refresh after reclaiming economy storage.",
      );
      if (snapshotRef.current) setStale(true);
      if (code === "outcome_unknown") {
        setOutcomeUnknown({ action: "refresh", code, message });
        report(null);
      } else {
        report({
          status: "warning",
          title: "Economy storage reclaimed, but follow-up refresh failed",
          details: [reclaimSummary, message],
          code,
        });
      }
    } finally {
      inFlightRef.current = false;
      setActiveOp(null);
    }
  }

  useEffect(() => {
    if (mountedRef.current) return;
    mountedRef.current = true;
    executeRefresh({ isMount: true });
  }, []);

  useEffect(() => {
    function onKeyDown(event) {
      if (
        document.querySelector(
          '[role="dialog"]:not([data-exiting]), [role="alertdialog"]:not([data-exiting]), [role="menu"]:not([data-exiting])',
        )
      ) {
        return;
      }
      if (event.key === "Escape" && feedback) {
        dismissFeedback();
      }
    }
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [feedback]);

  function openReclaimDialog() {
    if (!canReclaim) return;
    setReclaimInput("");
    setReclaimOpen(true);
  }

  function closeReclaimDialog() {
    if (busy) return;
    setReclaimOpen(false);
    setReclaimInput("");
  }

  const refreshLabel = activeOp === "refresh" ? "Refreshing…" : "Refresh";
  const wakeHint = stale || outcomeUnknown
    ? "Manual refresh is required before waking storage."
    : snapshot?.status.storage === "closed"
    ? "Opens the project storage on the server and refreshes usage."
    : snapshot?.status.storage === "transitioning"
    ? "Unavailable while storage is transitioning. Refresh to check current state."
    : "Storage is already open.";

  return (
    <>
      <header className="app-header">
        <div className="app-header-inner">
          <span className="brand">
            <HarborMark />
            Harbor
            <Chip
              id="live-mode-badge"
              size="sm"
              variant="soft"
              color="accent"
              className="live-mode-chip"
            >
              <span className="live-mode-dot" aria-hidden="true" />
              <Chip.Label>Live</Chip.Label>
            </Chip>
          </span>
          <AppearanceMenu />
          <Button
            id="live-refresh-btn"
            variant="primary"
            isDisabled={busy}
            onPress={() => executeRefresh()}
          >
            {activeOp === "refresh" ? <Spinner size="sm" color="current" /> : <Icon name="refresh" />}
            {refreshLabel}
          </Button>
        </div>
      </header>

      <main id="main-content">
        <Announcer message={announcement} />

        <div className="page-title live-page-title">
          <Coast />
          {snapshot ? (
            <>
              <div className="live-heading-row">
                <ProjectArt analysis={snapshot.record.analysis} />
                <h1 id="live-project-name">{snapshot.project}</h1>
                {stale && (
                  <Chip
                    id="live-stale-badge"
                    size="sm"
                    variant="soft"
                    color="warning"
                    className="live-stale-chip"
                    data-stale="true"
                  >
                    <Chip.Label>Stale</Chip.Label>
                  </Chip>
                )}
              </div>
              <p id="live-summary">
                {snapshot.record.analysis.statusReason}
                {stale ? " · Showing last captured snapshot (refresh failed)." : ""}
              </p>
              <div id="live-project-meta" className="live-meta-strip">
                <Status
                  status={snapshot.record.analysis.status}
                  label={snapshot.record.analysis.statusLabel}
                />
                <span>{snapshot.record.analysis.profile}</span>
                <StorageStatusBadge storage={snapshot.status.storage} />
                {snapshot.capturedAt && (
                  <span id="live-captured-at">
                    Captured {formatCaptured(snapshot.capturedAt)}
                  </span>
                )}
              </div>
            </>
          ) : (
            <>
              <h1 id="live-project-name">Live control</h1>
              <p id="live-summary">
                {activeOp === "refresh"
                  ? "Fetching project storage status and usage from the local operator server…"
                  : "Single-project live workspace connected to the local operator server."}
              </p>
            </>
          )}
        </div>

        {outcomeUnknown && (
          <OutcomeUnknownBanner
            caution={outcomeUnknown}
            busy={busy}
            onRefresh={() => executeRefresh()}
          />
        )}

        {feedback && <LiveFeedback key={feedback.id} feedback={feedback} onDismiss={dismissFeedback} />}

        {!snapshot ? (
          activeOp === "refresh" ? (
            <section
              id="live-loading"
              className="live-state-card"
              role="status"
              aria-live="polite"
            >
              <Spinner size="md" />
              <h2>Loading live project…</h2>
              <p>Requesting current storage state and usage from the local operator server.</p>
            </section>
          ) : (
            <section id="live-empty-error" className="live-state-card">
              <span className="live-state-icon" aria-hidden="true">
                <Icon name="warning" />
              </span>
              <h2>Could not load project snapshot</h2>
              <p>
                Harbor does not retry automatically. Verify the operator session and click Refresh
                to try again.
              </p>
              <Button
                id="live-empty-refresh-btn"
                variant="primary"
                isDisabled={busy}
                onPress={() => executeRefresh()}
              >
                <Icon name="refresh" />
                Refresh
              </Button>
            </section>
          )
        ) : (
          <section
            id="live-workspace"
            className="live-workspace"
            aria-label={`Live workspace for ${snapshot.project}`}
            data-project={snapshot.project}
            data-storage-state={snapshot.status.storage}
            data-stale={stale ? "true" : "false"}
            data-outcome-unknown={outcomeUnknown ? "true" : "false"}
            data-busy={busy ? "true" : "false"}
          >
            <div className="live-rail">
              <section className="live-card" aria-labelledby="live-status-heading">
                <div className="live-card-header">
                  <h2 id="live-status-heading">Storage status</h2>
                  {stale && (
                    <span className="live-inline-stale" data-stale="true">
                      Stale
                    </span>
                  )}
                </div>
                <p className="live-card-copy">
                  {STORAGE_STATE_DESCRIPTIONS[snapshot.status.storage]}
                </p>
                <dl className="live-kv">
                  <div>
                    <dt>State</dt>
                    <dd>
                      <span
                        className="live-state-value"
                        data-storage-state={snapshot.status.storage}
                      >
                        <span className="live-storage-dot" aria-hidden="true" />
                        {STORAGE_STATES[snapshot.status.storage]}
                      </span>
                    </dd>
                  </div>
                  <div>
                    <dt>Idle timeout</dt>
                    <dd id="live-idle-timeout">
                      {formatDurationMs(snapshot.status.idleTimeoutMs)}
                    </dd>
                  </div>
                  <div>
                    <dt>Snapshot</dt>
                    <dd>{stale ? "Stale (last good capture)" : "Current"}</dd>
                  </div>
                </dl>
              </section>

              <section className="live-card" aria-labelledby="live-actions-heading">
                <div className="live-card-header">
                  <h2 id="live-actions-heading">Operations</h2>
                </div>
                {outcomeUnknown && (
                  <p className="live-lock-note" role="note">
                    Mutations are paused until a manual refresh confirms current state.
                  </p>
                )}

                <div className="live-action-row">
                  <div className="live-action-copy">
                    <h3>Wake storage</h3>
                    <p>{wakeHint}</p>
                  </div>
                  <Button
                    id="live-wake-btn"
                    variant="outline"
                    isDisabled={!canWake}
                    onPress={handleWake}
                  >
                    {activeOp === "wake" ? (
                      <Spinner size="sm" color="current" />
                    ) : (
                      <Icon name="wake" />
                    )}
                    {activeOp === "wake" ? "Waking…" : "Wake"}
                  </Button>
                </div>

                <div className="live-action-row">
                  <div className="live-action-copy">
                    <h3>Reclaim economy storage</h3>
                    {hasEconomy ? (
                      <p>
                        Blocking economy reclaim (grant 0). Requires exact project name confirmation
                        and refreshes usage afterward.
                      </p>
                    ) : (
                      <p id="live-reclaim-unavailable">
                        Available only for projects using economy storage.
                      </p>
                    )}
                  </div>
                  {hasEconomy && (
                    <Button
                      id="live-reclaim-btn"
                      variant="danger-soft"
                      isDisabled={!canReclaim}
                      onPress={openReclaimDialog}
                    >
                      {activeOp === "reclaim" ? (
                        <Spinner size="sm" color="current" />
                      ) : (
                        <Icon name="reclaim" />
                      )}
                      {activeOp === "reclaim" ? "Reclaiming…" : "Reclaim…"}
                    </Button>
                  )}
                </div>
              </section>
            </div>

            <section
              id="live-usage-panel"
              className="live-usage-card"
              aria-label="Project usage details"
              data-stale={stale ? "true" : "false"}
            >
              {stale && (
                <div id="live-stale-banner" className="live-stale-banner" role="status">
                  <Icon name="warning" />
                  <span>
                    Stale usage snapshot
                    {snapshot.capturedAt ? ` from ${formatCaptured(snapshot.capturedAt)}` : ""} —
                    latest refresh failed. Refresh successfully before waking or reclaiming storage.
                  </span>
                </div>
              )}
              <UsageTabs
                record={snapshot.record}
                page={page}
                onPage={setPage}
                className="detail-tabs live-tabs"
              />
            </section>
          </section>
        )}
      </main>

      <ReclaimDialog
        formRef={setReclaimForm}
        isOpen={reclaimOpen}
        project={snapshot?.project || ""}
        economy={snapshot?.usage?.economy_data || null}
        value={reclaimInput}
        busy={busy}
        canReclaim={canReclaim}
        onChange={setReclaimInput}
        onCancel={closeReclaimDialog}
        onConfirm={handleConfirmReclaim}
      />
    </>
  );
}
