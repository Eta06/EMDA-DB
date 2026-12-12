// Decorative vectors use a local palette so the scene follows the workspace theme.
export function Coast() {
  return (
    <svg className="coast" viewBox="0 0 360 112" fill="none" aria-hidden="true">
      <defs>
        <linearGradient id="water" x2="0" y2="1">
          <stop stopColor="currentColor" stopOpacity=".32" />
          <stop offset="1" stopColor="currentColor" stopOpacity="0" />
        </linearGradient>
        <linearGradient id="beam">
          <stop stopColor="#ffbf59" stopOpacity="0" />
          <stop offset="1" stopColor="#ffbf59" stopOpacity=".7" />
        </linearGradient>
      </defs>
      <circle cx="194" cy="55" r="25" fill="var(--sun)" />
      <circle cx="204" cy="46" r="23" fill="var(--background)" className="moon-cut" />
      <path fill="currentColor" opacity=".13" d="M14 79l40-4 50-22 23 7 27-5 17 6 31-6 38 13 28-8 30 4 22-6 32 21Z" />
      <path fill="currentColor" opacity=".26" d="M0 80l67-9 45 3 56-10 31 4 23-7 46 14 44-7 44 12Z" />
      <path fill="url(#water)" d="M0 80h360l-32 5 13 3-59 3 15 3-98 16-94-12 28-3-85-5 20-3Z" />
      <path stroke="currentColor" strokeLinecap="round" opacity=".5" d="M28 84h46m-16 4h43m158 5h26m-44 5h24m-107-9h9m-56 6h17m167-8h32M70 53h23m-10-4h19m186-12h18" />
      <path stroke="var(--sun)" strokeWidth="2" strokeLinecap="round" d="M179 84h30m-23 5h16m-12 5h7m-3 5h7" />
      <g className="skiff">
        <path fill="var(--cliff)" d="M113 79h43l-7 7h-31Z" />
        <path fill="currentColor" d="M137 45v31h-19Z" />
        <path fill="var(--foam)" d="M140 51v25h13Z" />
        <path stroke="var(--cliff)" d="M138 43v36" />
      </g>
      <g stroke="var(--cliff)" strokeWidth="1.6" strokeLinecap="round">
        <path d="M142 22q4-1 7 3 1-5 6-6m7 14q3-1 5 2 1-4 5-4m122-12q4 0 6 3 2-4 6-4" />
      </g>
      <path fill="url(#beam)" className="beam" d="M255 25 104 4v44l151-19Z" />
      <path fill="var(--cliff)" d="m215 82 8-6 9-1 8-7 24-4 11 6 21 1 8 6 27 5Z" />
      <path fill="var(--foam)" d="M248 34h14l5 35h-24Z" />
      <path fill="currentColor" d="m247 42 16-4 1 9-18 5Zm-2 18 20-5 1 9-23 5Z" />
      <path fill="var(--cliff)" opacity=".26" d="M256 34h6l5 35h-10Z" />
      <path fill="var(--cliff)" d="M244 31h22l-4 5h-14Zm2-9 9-7 9 7Zm3 0h12v9h-12Zm4 47v-6a2 2 0 0 1 4 0v6Z" />
      <path stroke="var(--cliff)" d="M255 16v-5m-10 20v-5h20v5" />
      <path fill="#ffd489" d="M251 23h8v7h-8z" />
      <path fill="var(--foam)" d="M270 63h15v9h-15Z" />
      <path fill="currentColor" d="m268 64 9-7 10 7Z" />
      <path stroke="var(--cliff)" strokeWidth="3" d="M277 67v5m18-2v-8m6 12v-7" />
      <path fill="var(--cliff)" d="m294 48 5 18h-10Zm7 7 5 15h-9Z" />
    </svg>
  );
}

export function EmptyArt({ search }) {
  return (
    <svg className="empty-art" viewBox="0 0 176 112" aria-hidden="true" fill="none">
      <circle cx="88" cy="54" r="49" fill="currentColor" opacity=".08" />
      <path d="M12 80h152m-137 7h32m53 0h39m-84 8h40" stroke="currentColor" opacity=".38" strokeLinecap="round" />
      <g className="skiff" stroke="currentColor" strokeWidth="2" strokeLinejoin="round">
        {search ? <>
          <path d="m43 71 8-37 23 6 23-9 21 7-9 39-18-6-23 8Z" fill="var(--background)" />
          <path d="m74 40-6 39m29-48-6 40" opacity=".4" />
          <path d="M55 61q16-20 37-6" strokeDasharray="3 4" />
          <path d="m110 59 19 19" strokeWidth="8" strokeLinecap="round" />
          <circle cx="97" cy="46" r="20" fill="var(--background)" strokeWidth="5" />
          <path d="m91 41 11 11m0-11L91 52" strokeLinecap="round" />
        </> : <>
          <path d="M46 74V31h32l7 7h42v36Z" fill="currentColor" fillOpacity=".2" />
          <path d="M62 67V21h38l13 13v33Z" fill="var(--background)" />
          <path d="M100 21v13h13M74 36h12m-12 8h25" />
          <path d="M46 77 38 51h100l-11 26Z" fill="currentColor" />
          <path d="M87 57v12m-5-5 5 5 5-5" stroke="white" strokeLinecap="round" />
        </>}
      </g>
    </svg>
  );
}

/** Snapshot JSON sheets settling into a harbor berth for the onboarding dropzone. */
export function ImportArt({ dragging = false }) {
  return (
    <svg
      className="import-art"
      data-dragging={dragging ? "true" : "false"}
      viewBox="0 0 216 124"
      aria-hidden="true"
      fill="none"
    >
      <circle cx="108" cy="60" r="52" fill="currentColor" opacity=".08" />
      <circle cx="108" cy="60" r="38" fill="currentColor" opacity=".06" />
      <path
        d="M22 94h172m-150 8h38m62 0h46m-96 8h48"
        stroke="currentColor"
        opacity=".34"
        strokeLinecap="round"
        strokeWidth="1.75"
      />
      <g className="import-art-sheets" stroke="currentColor" strokeWidth="2" strokeLinejoin="round">
        <path
          d="M54 84V36h34l8 8h54v40Z"
          fill="currentColor"
          fillOpacity=".14"
        />
        <path
          d="M72 78V20h46l16 16v42Z"
          fill="var(--background)"
        />
        <path d="M118 20v16h16" />
        <path d="M85 37h18m-18 9h34m-34 9h22" strokeLinecap="round" opacity=".75" />
        <rect x="112" y="51" width="10" height="8" rx="2" fill="currentColor" fillOpacity=".24" stroke="none" />
      </g>
      <path
        d="M52 90 43 60h130l-12 30Z"
        fill="currentColor"
      />
      <path
        className="import-art-arrow"
        d="M108 67v14m-5.5-5.5L108 81l5.5-5.5"
        stroke="var(--accent-foreground)"
        strokeWidth="2.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** Isometric storage glyphs distinguish economy, dedicated volumes and shared logs. */
export function ProjectArt({ analysis }) {
  const type = analysis.hasEconomy ? "keys" : analysis.hasVolume ? "volume" : "log";
  return (
    <svg aria-hidden="true" className="project-art" data-kind={type} viewBox="0 0 32 32" fill="currentColor">
      <rect width="32" height="32" rx="9" opacity=".1" />
      {type === "keys" ? <>
        <path opacity=".6" d="m6 11 10-5 10 5-10 5Z" />
        <path d="m6 13 9 4.5V26l-9-5Zm20 0-9 4.5V26l9-5Z" />
      </> : type === "volume" ? <>
        <ellipse cx="16" cy="10" rx="9" ry="4" opacity=".6" />
        <path d="M7 13q9 6 18 0v4q-9 6-18 0Zm0 6q9 6 18 0v3c0 5-18 5-18 0Z" />
      </> : <>
        <path d="m5 12 11-6 11 6-11 6Z" opacity=".6" />
        <path d="m5 17 2.5-1.5L16 20l8.5-4.5L27 17l-11 6Zm0 5 2.5-1.5L16 25l8.5-4.5L27 22l-11 6Z" transform="translate(0 -1)" />
      </>}
    </svg>
  );
}
