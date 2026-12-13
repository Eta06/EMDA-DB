import { Button, Dropdown, Label, Meter } from "@heroui/react";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { formatPercent, tone } from "./model.js";

const THEMES = { system: "System", light: "Light", dark: "Dark" };

// Call before an action removes or disables its trigger. Only recover focus
// if the browser dropped it and the user hasn't already moved elsewhere.
export function useFocusRecovery(targetId, ready = true) {
  const pending = useRef(false);
  useEffect(() => {
    if (!pending.current || !ready) return;
    pending.current = false;
    // Firefox and WebKit can retain the disabled trigger as activeElement
    // until after this effect. A usable control chosen by the user wins.
    const active = document.activeElement;
    if (active === document.body || active?.matches(":disabled")) {
      document.getElementById(targetId)?.focus();
    }
  });
  return () => { pending.current = document.activeElement !== document.body; };
}

/**
 * A feedback banner and the text for the persistent live region. Error alerts
 * announce themselves; a status inserted together with its text is often missed,
 * so progress and results are spoken through the region instead.
 */
export function useFeedback() {
  const [feedback, setFeedback] = useState(null);
  const [message, setMessage] = useState({ id: 0, text: "" });
  const lastId = useRef(0);
  const announce = useCallback((text) => setMessage({ id: ++lastId.current, text }), []);
  // A new id remounts the banner, so a repeated failure is announced again.
  const report = (next, spoken = "") => {
    setFeedback(next && { ...next, id: ++lastId.current });
    announce(spoken);
  };
  return { feedback, message, report, announce };
}

export function Announcer({ message }) {
  return (
    <div id="announcer" className="sr-only" role="status" aria-atomic="true">
      <span key={message.id}>{message.text}</span>
    </div>
  );
}

/** Two piers with a berth between them, drawn as an H. */
export function HarborMark() {
  return (
    <svg className="mark" viewBox="0 0 24 24" width="26" height="26" aria-hidden="true">
      <path className="mark-berth" d="M6 12.5h12a6 6 0 0 1-12 0Z" />
      <path className="mark-piers" d="M5 3v18M19 8v13" />
    </svg>
  );
}

const ICONS = {
  Overview: "M2 2h5v5H2zM10 2h4v5h-4zM2 10h5v4H2zM10 10h4v4h-4z",
  Storage: "M2.5 4a5.5 2 0 1 0 11 0 5.5 2 0 1 0-11 0v8c0 3 11 3 11 0V4M2.5 8c0 3 11 3 11 0",
  Compute: "M3 3h10v10H3zM6 6h4v4H6zM6 1v2m4-2v2M6 13v2m4-2v2M1 6h2m-2 4h2m10-4h2m-2 4h2",
  JSON: "M6 2H5Q4 2 4 4v2Q4 8 2 8q2 0 2 2v2q0 2 2 2m4-12h1q1 0 1 2v2q0 2 2 2-2 0-2 2v2q0 2-2 2",
  import: "M8 2.5v7.25M4.9 6.9 8 10l3.1-3.1M2.75 12.75h10.5",
  chevronDown: "m4.5 6.25 3.5 3.5 3.5-3.5",
  up: "m4 9.75 4-4 4 4",
  down: "m4 6.25 4 4 4-4",
  back: "M9.75 3.75 5.5 8l4.25 4.25",
  light: "M8 1.5v1.25M8 13.25v1.25M1.5 8h1.25M13.25 8h1.25M3.4 3.4l.9.9M11.7 11.7l.9.9M3.4 12.6l.9-.9M11.7 4.3l.9-.9M10.75 8a2.75 2.75 0 1 1-5.5 0 2.75 2.75 0 0 1 5.5 0Z",
  dark: "M13.5 9.4A5.75 5.75 0 0 1 6.6 2.5a5.75 5.75 0 1 0 6.9 6.9Z",
  system: "M2.25 3.25h11.5v7.5H2.25zM6 13.25h4M8 10.75v2.5",
  terminal: "M2.25 3h11.5v10H2.25zM4.75 6.25 7 8l-2.25 1.75M8.25 9.75h3",
  compare: "M3 7.5h3.75v5.5H3zM9.25 3h3.75v10H9.25z",
  shield: "M8 1.75 13 3.75v4c0 3.2-2.1 5.45-5 6.5-2.9-1.05-5-3.3-5-6.5v-4L8 1.75Z",
  copy: "M5.5 5.5h7.75v7.75H5.5zM3.25 10.5H2.75v-7.75h7.75v.5",
  check: "M3.25 8.5 6.5 11.75 12.75 4.5",
  refresh: "M13.25 8A5.25 5.25 0 1 1 11.7 4.3L13.5 6m0-3.25V6h-3.25",
  wake: "M8 2v5.25M4.65 4.25a5.25 5.25 0 1 0 6.7 0",
  reclaim: "M2.75 5.5 8 2.5l5.25 3L8 8.5 2.75 5.5ZM2.75 8.75 8 11.75l5.25-3M2.75 11.75 8 14.5l5.25-2.75",
  warning: "M8 2.25 14 13H2L8 2.25ZM8 6.25v3M8 11.25h.01",
};

export function AppearanceMenu() {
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

export function Icon({ name }) {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor"
      strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

export function Status({ status, label }) {
  return (
    <span className="status" data-status={status}>
      <span className="status-dot" aria-hidden="true" />
      {label}
    </span>
  );
}

export function UsageMeter({ meter, size = "sm" }) {
  return (
    <Meter
      aria-label={`${meter.label} used`}
      color={tone(meter.ratio)}
      size={size}
      value={Math.min(1, meter.ratio) * 100}
      valueLabel={formatPercent(meter.ratio)}
    >
      <Meter.Track>
        <Meter.Fill />
      </Meter.Track>
    </Meter>
  );
}

export function useMedia(query) {
  return useSyncExternalStore(
    (notify) => {
      const media = window.matchMedia(query);
      media.addEventListener("change", notify);
      return () => media.removeEventListener("change", notify);
    },
    () => window.matchMedia(query).matches,
  );
}
