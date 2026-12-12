import { Meter } from "@heroui/react";
import { useSyncExternalStore } from "react";
import { formatPercent, tone } from "./model.js";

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
  import: "M8 2.5v7.25M4.9 6.9 8 10l3.1-3.1M2.75 12.75h10.5",
  chevronDown: "m4.5 6.25 3.5 3.5 3.5-3.5",
  up: "m4 9.75 4-4 4 4",
  down: "m4 6.25 4 4 4-4",
  back: "M9.75 3.75 5.5 8l4.25 4.25",
  light: "M8 1.5v1.25M8 13.25v1.25M1.5 8h1.25M13.25 8h1.25M3.4 3.4l.9.9M11.7 11.7l.9.9M3.4 12.6l.9-.9M11.7 4.3l.9-.9M10.75 8a2.75 2.75 0 1 1-5.5 0 2.75 2.75 0 0 1 5.5 0Z",
  dark: "M13.5 9.4A5.75 5.75 0 0 1 6.6 2.5a5.75 5.75 0 1 0 6.9 6.9Z",
  system: "M2.25 3.25h11.5v7.5H2.25zM6 13.25h4M8 10.75v2.5",
};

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
