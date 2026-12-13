# Harbor accessibility acceptance for 1.0

Recorded on 2026-12-13. This covers automated checks in one browser engine. It
is not a conformance claim: no screen reader, real high-contrast system,
Firefox or Safari session has been run yet.

## Automated results

Environment: macOS, the installed Google Chrome driven headless by Playwright,
Python 3.15, assets rebuilt with Deno.

| Check | Result |
| --- | --- |
| `tests/schema.test.mjs` | 13 passed |
| `tests/browser.py` with `HARBOR_A11Y=1` | all scenarios passed |
| `scripts.tests.test_harbor_live` with `HARBOR_BROWSER=1` | 8 passed, including the real TLS browser drill |

The live drill needs a server built from the current sources. An older
`target/debug/emda-server` without `project_wake` fails it at the wake step.
The rebuild did not use Node.js. Before these changes, `deno run -A build.mjs`
reproduced the committed assets byte for byte.

## Fixed

| Problem | Change | Criterion |
| --- | --- | --- |
| A repeated identical error left the old alert in place, so nothing was announced | Each report mounts a new alert | 4.1.3 |
| Success messages arrived together with their status region; refresh text never changed and survived later failures; wake and refresh progress was silent | One persistent live region carries progress and results | 4.1.3 |
| Focus moved to "Refresh now" after an unknown write without the warning | The button is described by the warning | 4.1.3, 3.3.1 |
| The focusable tab panel had no focus ring | Ring added | 2.4.7 |
| Forced colors removed every focus ring and the selected-tab mark | Outline and underline in that mode only | 2.4.7, 1.4.11 |
| The sticky header covered most of a row after `Home` | Scroll padding | 2.4.11 |
| `/` was a page-wide single-character shortcut | It now works only while focus is in the project list | 2.1.4 (A) |
| "Not reported" was an `aria-label` on a plain span, which is not exposed | Hidden text | 1.3.1 |

The `/` change alters behavior: it no longer works from the header, the toolbar
or an unfocused page. The key hint in the search field is unchanged.

## Covered in the browser test

- Keyboard: theme and status menus return focus, column sorting, opening and
  closing a project, arrow keys between tabs, focus containment in the sheet
  and reclaim dialog, Cancel returning focus, and focus after import, Clear,
  reset, refresh and reclaim.
- Visible focus at each sampled tab stop, light and dark, with and without
  forced colors. The test only detects a pixel change. It does not measure the
  ring's contrast or thickness.
- Alerts: repeated failures in live and offline modes, progress and result
  text, the unknown-outcome description, and the existing no-retry and
  disabled-action rules.
- axe-core WCAG 2.0, 2.1 and 2.2 A/AA rules on the states listed in the README.

Live scenarios in `browser.py` use a mocked transport. Only the TLS drill uses a
real server.

## Manual gaps before 1.0

- [ ] VoiceOver with Safari and Chrome on macOS: import success and failure,
      refresh, wake, reclaim, and the unknown-outcome warning. Confirm each is
      heard once, and that focus moving to "Refresh now" does not cut it off.
- [ ] NVDA or Orca on Linux, the other platform supported for live mode.
- [ ] Firefox and Safari keyboard paths. Safari needs full keyboard access on.
- [ ] Windows High Contrast on real hardware. Offline mode can be opened there.
      Chrome emulation drops the meter fills and status dots; the text beside
      them still gives each value, but check that the result is readable.
- [ ] Browser zoom at 200% and 400%, and custom text spacing (1.4.4, 1.4.12).
      A 320px viewport showed no horizontal page scroll in a one-off check.
- [ ] Focus ring contrast against each surface (1.4.11).
- [ ] Dropping a file while a project sheet is open: the result appears behind
      the sheet and may not be announced.
- [ ] Voice control names for the icon buttons.
