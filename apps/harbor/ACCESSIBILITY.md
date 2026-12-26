# Harbor accessibility acceptance for 1.0

Recorded on 2026-12-26. Three headless engines passed the automated suite.
Screen readers, interactive Safari and real high-contrast systems still
need manual checks before a conformance assessment.

## Automated results

Environment on macOS included Google Chrome 159.0.8154.113,
Playwright Firefox 162.0 and Playwright WebKit 27.2,
Python 3.15.2, Playwright 1.66.0 and assets rebuilt with Deno 2.9.8.
The offline suite used `HARBOR_APP_DIR` to open the extracted development
ZIP with SHA-256 `6ddd058732efb07152ed82c93d18e14e451bface7d55f365041f4397ab30de70`.
The live TLS suite used the checkout and a local debug server with SHA-256
`2519c11c05a6bf1a49788c87aac4cac9ee8cb242f5f78f0c1baf2c4af0ab2300`.
Repeat against the signed release artifacts.

The extracted files matched the rebuilt assets by SHA-256.

- `assets/harbor.css` — `c92ab05417f59f21bf4a54dde410480cd5026ce45463bf65e3302d5942e3a408`
- `assets/harbor.js` — `4e65fcc1de5bc94360133530fd6879a64b772c635eec6a86710ea22507511a39`
- `assets/LICENSES.txt` — `ed751400aeb6325db71bc2feef6d695d8eab0422cde8dd3bc1ebeb19cf1e8616` (unchanged)

| Check | Result |
| --- | --- |
| `deno run --allow-read apps/harbor/tests/schema.test.mjs` | 13 passed |
| `HARBOR_A11Y=1` `apps/harbor/tests/browser.py` | 26 scenarios passed in each engine, 78 total, including import order, 200% root fonts, simulated zoom, text spacing and reduced motion |
| `EMDA_SERVER=... HARBOR_BROWSER=1 python -m unittest scripts.tests.test_harbor_live` | 8 passed in each engine, including live TLS and lost maintenance replies |

A Firefox content process exited during page creation in one trial with
an extra macOS sandbox around the test runner. The final run used each
browser's default settings and completed all 24 live checks without retries.

The live drill needs a server built from the current sources. An older
`target/debug/emda-server` without `project_wake` fails it at the wake step.
Build the CSS and JavaScript with `deno run -A build.mjs` in `apps/harbor`.

At 320 CSS pixels the import test checks that long filenames differing
by a single space remain visually distinct. It checks both filenames,
capture times, the order warning and signed differences down to the
last byte in the accessibility tree. Eleven pairs cover time zone
offsets, fractional seconds, equal instants, missing times and invalid
calendar dates.

## Fixed

| Problem | Change | Criterion |
| --- | --- | --- |
| At 390×844 with 200% root fonts, inline code and the unknown-outcome alert exceeded their containers by 19 and 18 CSS pixels in Chrome. | Allow code and recovery controls to wrap and stack the alert icon above its message on narrow screens. Check overflow within the card as well as at the viewport. | 1.4.4, 1.4.10 |
| Only the right edge of the first selected tab showed a distinct focus ring. The command block’s default ring measured below 3:1 in WebKit. | Inset the tab outline clear of the selection bar. Give the command block an explicit outline in both themes. | 1.4.11, 2.4.7 |
| Larger default fonts left headings and body text unchanged. Enlarged controls could extend beyond the reclaim dialog. | Use root-relative typography and sheet width. Stack exact values in narrow containers, wrap dialog actions and allow whole-sheet scrolling on narrow screens. | 1.4.4 |
| After an uncertain keyboard Wake, Firefox and WebKit could leave focus on the page body. The disabled trigger briefly remained active while React ran the recovery effect. | Recover to the warning’s refresh button from a disabled control as well as the body. Preserve focus on any usable control selected meanwhile. | 2.4.3 |
| A repeated identical error left the old alert in place, so nothing was announced | Each report mounts a new alert | 4.1.3 |
| Success messages arrived together with their status region; refresh text never changed and survived later failures; wake and refresh progress was silent | One persistent live region carries progress and results | 4.1.3 |
| Focus moved to "Refresh now" after an unknown write without the warning | The button is described by the warning | 4.1.3, 3.3.1 |
| The focusable tab panel had no focus ring | Ring added | 2.4.7 |
| Forced colors removed every focus ring and the selected-tab mark | Outline and underline in that mode only | 2.4.7, 1.4.11 |
| The sticky header covered most of a row after `Home` | Scroll padding | 2.4.11 |
| `/` was a page-wide single-character shortcut | It now works only while focus is in the project list | 2.1.4 (A) |
| "Not reported" was an `aria-label` on a plain span, which is not exposed | Hidden text | 1.3.1 |
| Reclaim dialog body was crushed to 6px at 400% zoom (`320×256`) and cramped at 200% zoom (`640×400`) because header and footer stayed pinned inside `overflow: clip` | Below 520px viewport height the dialog scrolls as a whole, with tighter outer padding below 360px | 1.4.4, 1.4.10 |
| Project detail sheet body shrank to 40px at 400% zoom (`320×256`) | Below 520px viewport height the sheet scrolls as a whole | 1.4.4, 1.4.10, 1.4.12 |
| Live header overflowed horizontally at 320px during `"Refreshing…"` (`340px`) and under WCAG 1.4.12 text spacing (`342px`); sticky header took ~25% of `320×256` | Header uses `min-height: 60px` with flex wrap, and switches to `position: static` below 360px height | 1.4.10, 1.4.12, 2.4.11 |
| Tab lists (`Overview`, `Storage`, `Compute`, `JSON`) overflowed and clipped inside the live usage card at 320px with WCAG 1.4.12 text spacing (`323px–344px`) | Tab lists use `width: 100%` and wrap cleanly with flexible tab height | 1.4.10, 1.4.12 |
| Live heading overlapped the `.coast` graphic by 12px at 200% zoom (`640px`), and fixed heights/tracks risked crowding under narrow reflow and custom text spacing | Adjusted `.live-heading-row` clearance, converted rigid heights/rows to flexible wrapping layouts, stacked exact-byte facts below 20rem of available width, and widened comparison grid tracks to `minmax(..., auto)` | 1.4.10, 1.4.12 |

The `/` change alters behavior: it no longer works from the header, the toolbar
or an unfocused page. The key hint in the search field is unchanged.

## Covered in the browser test

- Keyboard: theme and status menus return focus, column sorting, opening and
  closing a project, arrow keys between tabs, focus containment in the sheet
  and reclaim dialog, Cancel returning focus, and focus after import, Clear,
  reset, refresh and reclaim.
- Visible focus at each sampled tab stop, light and dark, with and without
  forced colors. The test confirms that the requested media query matches.
  Each fully sampled edge must reach 3:1, with at least three
  edges per control. A crop near the viewport boundary can lack the
  outer pixels needed for the fourth edge.
- The contrast test decodes focused and blurred screenshots as sRGB.
  Across the middle half of each edge it scans six pixels either side
  of the boundary. Each candidate pixel must contrast with both its
  blurred counterpart and the focused surface three pixels farther out.
  The score is the median of the best ratios along that edge, using
  the lower of those two comparisons. This catches clipped rings and
  ignores unchanged borders. It does not establish indicator thickness,
  complete perimeter coverage or contrast for unvisited controls.
  In each color mode the two themes together yielded 286 Chrome, 278
  Firefox and 286 WebKit edge samples, including repeat visits. The normal
  minimum was 3.60:1 in each engine. With forced colors the minima were
  9.10:1 in Chrome, 17.34:1 in Firefox and 3.67:1 in WebKit. The earlier
  Highlight outline scored 2.94:1 on the Firefox appearance button and
  1.46:1 on the Chrome dark Overview tab's top edge. The current outline
  uses CanvasText and keeps the tab's 6px inset. A separate Chrome run
  with a deliberately faint normal tab outline failed at 1.20:1.
- File drops with the project sheet open. Synthetic file drags over the
  sheet and backdrop show a close-first alert inside the dialog. Neither a
  credential file nor a valid snapshot reaches FileReader. The project stays
  selected, focus returns to its row on close and the alert clears on reopen.
- Alerts: repeated failures in live and offline modes, progress and result
  text, the unknown-outcome description, and the existing no-retry and
  disabled-action rules.
- The two inline SDK examples and the live warning after a failed manual
  refresh must have at least 4.5:1 text contrast. The test resolves the
  first opaque background through transparent parents and checks computed
  colors via sRGB canvas. At 390×844 with 200% root fonts, both examples
  measured 16.15:1 in all three engines. The warning measured 5.12:1 in
  Chrome and WebKit and 5.10:1 in Firefox.
- Root font size raised to 200% at 1280×844 and 390×844, with page zoom
  unchanged. Offline and live headings and summaries must double in computed
  size. Onboarding, project comparisons, storage details and reclaim controls
  must reflow. The tests check the dimensions of fact labels, values and
  confirmation buttons for text overflow.
- Zoom/reflow (200% at `640×400 @2x`, 400% / WCAG 1.4.10 at `320×256 @4x`) and
  WCAG 1.4.12 text spacing (`line-height: 1.5`, `letter-spacing: 0.12em`,
  `word-spacing: 0.16em`, paragraph bottom margin `2em`) at `1280×844` and
  combined with 400% zoom (`320×256`) on offline onboarding, imported workspace
  with comparison, detail sheet tabs, live workspace (including `"Refreshing…"`,
  stale, and `outcome_unknown` banners), and reclaim dialog (open and in
  progress). Checks zero horizontal page scroll, no clipped tabs/controls, no
  `.coast` overlap, and usable scrollable dialog/sheet height (`>= 180px`) with
  every key control reachable.
- Reduced motion (`prefers-reduced-motion: reduce`) at `1280×844` and
  `320×256`: checks zero active Web Animations and zero animation/transition
  durations across offline onboarding, theme switching (no
  `document.startViewTransition` or `.theme-changing`), list hover, comparison
  bars, detail sheet open/close, live workspace, and reclaim dialog
  open/in-progress (including spinner)/close.
- axe-core WCAG 2.0, 2.1 and 2.2 A/AA rules on the states listed in the README
  and the zoom/reflow and text-spacing states above.

Live scenarios in `browser.py` use a mocked transport. Only the TLS drill uses a
real server. The TLS drill also drops the HTTP reply after a successful
reclaim and the next refresh. It checks focus on the recovery button,
the stale warning after the failed refresh and the absence of automatic
retries through a successful second manual refresh.

## Limitations and manual gaps before 1.0

- Changing the CSS root size simulates larger default fonts. Browser-specific
  minimum sizes and Firefox's Zoom Text Only still need interactive checks.
- The three engines used viewport and device scale emulation
  (`640×400 @2x` and `320×256 @4x`). Browser zoom controls and Safari
  itself remain untested. The live TLS browser drill ran in Chrome, Firefox and WebKit.
- Firefox sometimes left the same grid row focused after Tab. The test
  allows a second Tab on that row before checking the blurred appearance.
  Verify keyboard traversal with the user's actual platform preferences.
- [ ] VoiceOver with Safari and Chrome on macOS: import success and failure,
      refresh, wake, reclaim, and the unknown-outcome warning. Confirm each is
      heard once, and that focus moving to "Refresh now" does not cut it off.
- [ ] NVDA or Orca on Linux, the other platform supported for live mode.
- [ ] Firefox and Safari keyboard paths. Safari needs full keyboard access on.
- [ ] Windows High Contrast on real hardware. Offline mode can be opened there.
      Chrome emulation drops the meter fills and status dots; the text beside
      them still gives each value, but check that the result is readable.
- [ ] Interactive browser zoom at 200% and 400% (plus Firefox Zoom Text Only)
      and custom text spacing in Firefox and Safari.
- [ ] Inspect focus ring contrast on remaining controls, corners and forced-color surfaces (1.4.11).
- [ ] Drag a file from the desktop with a project sheet open. Check the
      refusal cursor and spoken alert, then close the sheet and retry.
- [ ] Voice control names for the icon buttons.

## Firefox and Orca import check, 2026-12-21

The draft RC1 offline ZIP (SHA-256
`c21507cb2502c4d5e4a564a94a2586a9bd01bae1642c4a877d40678cb39f3084`)
passed [both keyboard scenarios](tests/orca_import.sh) on Debian 13 ARM64
with Firefox ESR 153.9.0 and Orca 48.1. The Orca speech log recorded one
syntax alert for invalid input. For valid input it recorded search focus,
one five-project announcement, the status filter and the project table.
Audio went to a null sink. Human listening, live mode and the remaining
manual checklist are open.

Run each case in a fresh disposable container as an unprivileged user,
without a network or access to the host display. Install orca,
speech-dispatcher-espeak-ng, xvfb, xauth, xdotool, firefox-esr, openbox,
dbus-x11, fonts-dejavu-core and at-spi2-core. In the same working directory
put the extracted emda-harbor-web-* directory, the script, and
`tests/fixtures/sample-bundle.json` as valid.json. Use `valid` or `invalid`
as the script argument.

```sh
printf '{\n' > invalid.json
mkdir -p ~/.config/speech-dispatcher
printf 'AudioOutputMethod "alsa"\nAudioALSADevice "null"\nDefaultModule "espeak-ng"\n' > ~/.config/speech-dispatcher/speechd.conf
echo 'pcm.!default { type null }' > ~/.asoundrc
bash orca_import.sh valid
```
