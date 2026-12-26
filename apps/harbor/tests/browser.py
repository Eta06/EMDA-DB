"""Exercise the shipped real-only file:// application in an isolated, offline browser."""

import argparse
import base64
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

SOURCE = Path(__file__).resolve().parents[1]
APP = Path(os.environ.get("HARBOR_APP_DIR", SOURCE)).resolve()
FIXTURES = Path(__file__).resolve().parent / "fixtures"
FAKE_PROJECT_IDS = (
    "free-catalog-kv",
    "telemetry-ingest",
    "harbor-ledger",
    "eu-billing-sql",
    "staging-sandbox",
)


def check_accessibility(page, state, *, contrast_selector=None):
    if os.environ.get("HARBOR_A11Y") != "1":
        return
    if not page.evaluate("Boolean(window.axe)"):
        page.evaluate((SOURCE / "node_modules/axe-core/axe.min.js").read_text())
    page.evaluate("""async () => {
        await document.fonts.ready;
        await Promise.allSettled(document.getAnimations()
            .filter(a => a.effect?.getTiming().iterations !== Infinity)
            .map(a => a.finished));
    }""")
    manual, problems = page.evaluate("""async () => {
        const results = await axe.run(document, {
            runOnly: { type: 'tag', values: [
                'wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'
            ] }
        });
        if (!results.passes.length) throw new Error("No accessibility rules ran");
        const problems = results.violations.map(v => [v.id, v.nodes.map(n => [n.target, n.failureSummary])]);
        const manual = [];
        for (const rule of results.incomplete) {
            for (const node of rule.nodes) {
                const el = rule.id === "color-contrast" && node.target.length === 1
                    ? document.querySelector(node.target[0]) : null;
                if (!el) {
                    manual.push([rule.id, node.target]);
                    continue;
                }
                // Sticky headers can overlap text at the scroll offset left by a click.
                // Recheck only inconclusive nodes, preserving every real violation.
                const offsets = [];
                for (let parent = el.parentElement; parent; parent = parent.parentElement)
                    offsets.push([parent, parent.scrollTop, parent.scrollLeft]);
                try {
                    el.scrollIntoView({block: "center", behavior: "instant"});
                    const retry = await axe.run(el, {runOnly: ["color-contrast"]});
                    for (const v of retry.violations)
                        problems.push([v.id, v.nodes.map(n => [n.target, n.failureSummary])]);
                    if (retry.incomplete.length || !retry.passes.length)
                        manual.push([rule.id, node.target]);
                } finally {
                    for (const [parent, top, left] of offsets)
                        if (parent.scrollTop !== top || parent.scrollLeft !== left)
                            parent.scrollTo({top, left, behavior: "instant"});
                }
            }
        }
        return [manual, problems];
    }""")
    if contrast_selector:
        targets = page.locator(contrast_selector).all()
        assert targets, (state, contrast_selector)
        for target in targets:
            ratio = solid_contrast(target)
            assert ratio >= 4.5, (state, contrast_selector, ratio)
    if state == "sheet JSON":
        # Long preformatted content may extend beyond the visible drawer.
        assert solid_contrast(page.locator(".detail pre.json")) >= 4.5
    if manual:
        print("Manual review", state, page.viewport_size["width"], manual)
    assert not problems, (state, page.viewport_size, problems)


def check_solid_button_contrast(page, selector):
    """Disabled controls are exempt from axe checks. Check enabled and hover colors."""
    if os.environ.get("HARBOR_A11Y") != "1":
        return
    button = page.locator(selector)
    assert button.is_enabled()
    page.mouse.move(0, 0)
    for state in ("enabled", "hover"):
        if state == "hover":
            button.hover()
        ratio = solid_contrast(button)
        assert ratio >= 4.5, (selector, state, page.viewport_size, ratio)
    page.mouse.move(0, 0)


def solid_contrast(locator):
    return locator.evaluate("""async el => {
        const style = getComputedStyle(el);
        // Flush the hover change before waiting on color transitions.
        void style.backgroundColor;
        await Promise.allSettled(el.getAnimations().map(a => a.finished));
        const ctx = document.createElement("canvas").getContext("2d");
        function luminance(color) {
            ctx.clearRect(0, 0, 1, 1);
            ctx.fillStyle = color;
            ctx.fillRect(0, 0, 1, 1);
            const rgb = ctx.getImageData(0, 0, 1, 1).data;
            if (rgb[3] !== 255) throw Error("Expected an opaque color");
            const [r, g, b] = Array.from(rgb, c => {
                const s = c / 255;
                return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
            });
            return 0.2126*r + 0.7152*g + 0.0722*b;
        }
        // Inline code and warning descriptions sit on their card surface.
        let surface = el;
        while (surface) {
            const layer = getComputedStyle(surface);
            if (layer.backgroundImage !== "none" || layer.opacity !== "1")
                throw Error("Expected a solid surface");
            if (layer.backgroundColor !== "rgba(0, 0, 0, 0)") break;
            surface = surface.parentElement;
            if (!surface) throw Error("Missing opaque surface");
        }
        const fg = luminance(style.color), bg = luminance(getComputedStyle(surface).backgroundColor);
        return (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05);
    }""")


def check_viewport(page, width):
    assert page.evaluate("document.documentElement.scrollWidth") <= width, (
        f"Horizontal overflow at {width}px"
    )


def assert_announced(page, text):
    page.locator("#announcer").filter(has_text=text).wait_for(state="attached")


def focus_contrast(page, focused, blurred):
    """Sample the rendered indicator along the middle half of each edge."""
    return page.evaluate("""async images => {
        async function decode(encoded) {
            const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
            const image = await createImageBitmap(new Blob([bytes], {type: "image/png"}));
            const {width: w, height: h} = image;
            const canvas = document.createElement("canvas");
            canvas.width = w;
            canvas.height = h;
            const ctx = canvas.getContext("2d");
            ctx.drawImage(image, 0, 0);
            image.close();
            return {w, h, pixels: ctx.getImageData(0, 0, w, h).data};
        }
        const [on, off] = await Promise.all(images.map(decode));
        if (on.w !== off.w || on.h !== off.h) throw Error("Focus target moved");
        function channel(v) {
            v /= 255;
            return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;
        }
        // Add the contrast formula's offset once to each relative luminance.
        function light(image, i) {
            const p = image.pixels;
            return .05 + .2126 * channel(p[i]) + .7152 * channel(p[i+1]) + .0722 * channel(p[i+2]);
        }
        const ratio = (a, b) => Math.max(a, b) / Math.min(a, b);
        function edge(length, index) {
            const scores = [];
            for (let t = Math.ceil(length / 4); t < length * .75; t++) {
                let best = 1;
                // The crop has 9px padding. Search from 6px outside to
                // 6px inside. A persistent border must not count as focus.
                for (let d = 3; d < 16; d++) {
                    const i = index(t, d);
                    const ring = light(on, i);
                    best = Math.max(best, Math.min(ratio(ring, light(off, i)),
                                                   ratio(ring, light(on, index(t, d-3)))));
                }
                scores.push(best);
            }
            scores.sort((a, b) => a - b);
            return scores[Math.floor(scores.length / 2)];
        }
        const {w, h} = on;
        return [
            edge(w, (x,d) => 4*(d*w+x)),
            edge(w, (x,d) => 4*((h-1-d)*w+x)),
            edge(h, (y,d) => 4*(y*w+d)),
            edge(h, (y,d) => 4*(y*w+w-1-d)),
        ];
    }""", [base64.b64encode(image).decode("ascii") for image in (focused, blurred)])


def screenshot_around(page, element):
    # The search field paints its ring around the group, including the icon.
    if element.get_attribute("id") == "project-search":
        element = page.locator(".search-field__group")
    box, view = element.bounding_box(), page.viewport_size
    x, y = max(box["x"] - 9, 0), max(box["y"] - 9, 0)
    # The comparison samples three pixels outside the ring. A control
    # touching the viewport edge may lack that background on one side.
    edges = (box["y"] >= 9, box["y"] + box["height"] <= view["height"] - 9,
             box["x"] >= 9, box["x"] + box["width"] <= view["width"] - 9)
    return edges, page.screenshot(animations="disabled", clip={
        "x": x, "y": y,
        "width": min(box["x"] + box["width"] + 9, view["width"]) - x,
        "height": min(box["y"] + box["height"] + 9, view["height"]) - y,
    })


def assert_visible_focus(page, state, stops):
    """Each tab stop must look different while focused, however the ring is drawn."""
    page.mouse.move(0, 0)
    previous, seen = None, set()
    contrast = []
    # Compare each stop after Tab has left it. Blurring in place would be undone
    # by modal focus containment.
    for _ in range(stops + 1):
        page.keyboard.press("Tab")
        if previous:
            element, name, (edges, focused) = previous
            # A grid can redirect Tab back to the current row. Only compare
            # the focused and blurred screenshots after an actual focus move.
            if element.evaluate("e => e === document.activeElement"):
                assert (page.context.browser.browser_type.name == "firefox"
                        and element.evaluate("e => e.matches('tr.table__row')")), (state, "Focus stuck", name)
                page.keyboard.press("Tab")
                assert element.evaluate("e => e !== document.activeElement"), (state, "Focus stuck", name)
            _, blurred = screenshot_around(page, element)
            assert focused != blurred, (state, "No visible focus indicator", name)
            scores = focus_contrast(page, focused, blurred)
            visible = [score for score, complete in zip(scores, edges) if complete]
            assert len(visible) >= 3 and min(visible) >= 3, (
                state, name, "Insufficient focus contrast", scores, edges)
            contrast.extend(visible)
            seen.add(name)
            previous = None
        if page.evaluate("document.activeElement === document.body"):
            continue
        element = page.evaluate_handle("document.activeElement").as_element()
        name = element.evaluate(
            "e => e.id || e.getAttribute('aria-label') || e.textContent.trim().slice(0, 40)")
        previous = element, name, screenshot_around(page, element)
    assert len(seen) >= 2, (state, "Tab did not move between controls", seen)
    if contrast:
        print(f"Focus {state}: {len(contrast)} edges, minimum {min(contrast):.2f}:1")


def dispatch_file_drop(page, target_selector, files, *, check_overlay=False):
    """Simulate a native browser drag-and-drop sequence with real File objects."""
    payload = [
        {"name": name, "mime": mime, "content": content}
        for name, mime, content in files
    ]
    page.evaluate(
        """async ({ selector, files, checkOverlay }) => {
            const target = selector ? document.querySelector(selector) : window;
            if (!target) throw new Error(`Missing drop target: ${selector}`);
            const dt = new DataTransfer();
            for (const entry of files) {
                dt.items.add(new File([entry.content], entry.name, { type: entry.mime }));
            }
            const enter = new DragEvent("dragenter", { bubbles: true, cancelable: true, dataTransfer: dt });
            target.dispatchEvent(enter);
            const over = new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt });
            target.dispatchEvent(over);
            await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            if (checkOverlay) {
                if (!document.getElementById("drop-overlay")) {
                    throw new Error("Expected window drop overlay during active drag");
                }
            } else if (selector === "#import-dropzone") {
                if (target.getAttribute("data-dragging") !== "true") {
                    throw new Error("Expected dropzone data-dragging='true' during active drag");
                }
            }
            const drop = new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt });
            target.dispatchEvent(drop);
        }""",
        {"selector": target_selector, "files": payload, "checkOverlay": check_overlay},
    )


def exercise(browser, width, scheme, screenshots):
    context = browser.new_context(
        viewport={"width": width, "height": 844},
        color_scheme=scheme,
        reduced_motion="reduce" if width <= 400 else "no-preference",
        offline=True,
    )
    page = context.new_page()
    page.set_default_timeout(4000)
    failures = []
    page.on("pageerror", lambda e: failures.append(str(e)))

    def check_request(request):
        if urlsplit(request.url).scheme not in {"file", "data", "blob"}:
            failures.append(f"Unexpected external request to {urlsplit(request.url).hostname}")

    page.on("request", check_request)
    page.goto((APP / "index.html").as_uri())
    page.locator("#import-dropzone").wait_for()
    page.evaluate("document.fonts.ready")
    check_viewport(page, width)

    check_accessibility(page, "onboarding")
    check_solid_button_contrast(page, "#empty-import-btn")
    # Initial launch must be real-only onboarding with zero fake/sample projects.
    rows = page.locator("[data-project-id]")
    assert rows.count() == 0
    assert page.locator('[data-mode="sample"]').count() == 0
    initial_text = page.locator("body").inner_text()
    for fake_id in FAKE_PROJECT_IDS:
        assert fake_id not in initial_text, f"Unexpected sample project on launch: {fake_id}"
    assert "export_project_usage.py" in initial_text
    assert page.locator("#empty-import-btn").is_visible()
    assert page.locator(".coast").is_visible()
    assert page.locator(".import-art").is_visible()
    if width <= 400:
        assert page.locator(".coast").evaluate("el => !el.getAnimations({subtree:true}).length")
        assert page.locator(".import-art").evaluate("el => !el.getAnimations({subtree:true}).length")

    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
        page.wait_for_timeout(500)
        page.screenshot(path=screenshots / f"onboarding-{scheme}-{width}.png", full_page=True)

    # Appearance switching works cleanly on onboarding screen.
    for label in ("Dark", "Light", "System"):
        page.locator("#appearance").click()
        page.get_by_role("menuitemradio", name=label).click()
        page.get_by_role("menu").wait_for(state="hidden")
        target = scheme if label == "System" else label.lower()
        page.wait_for_function("mode => document.documentElement.dataset.theme === mode", arg=target)

    # Rejecting a credential file via drag-and-drop onto onboarding gives accessible alert without leaking values.
    dispatch_file_drop(
        page,
        "#import-dropzone",
        [("server-config.json", "application/json", '{"token":"onboarding-secret-123"}')],
    )
    page.get_by_role("alert").first.wait_for()
    assert "onboarding-secret-123" not in page.locator("body").inner_text()
    assert rows.count() == 0
    page.keyboard.press("Escape")
    page.locator("#import-feedback").wait_for(state="hidden")

    # Import full 5-project test fixture bundle via native drag-and-drop.
    sample_bundle_text = (FIXTURES / "sample-bundle.json").read_text()
    dispatch_file_drop(
        page,
        "#import-dropzone",
        [("sample-bundle.json", "application/json", sample_bundle_text)],
    )
    page.locator('[data-project-id="free-catalog-kv"]').wait_for()
    assert page.locator("#import-feedback").is_visible()
    assert_announced(page, "Imported 5 projects")
    check_viewport(page, width)
    if screenshots:
        page.wait_for_timeout(600)
        page.screenshot(path=screenshots / f"workspace-{scheme}-{width}.png", full_page=True)

    check_accessibility(page, "list")
    assert rows.count() == 5 and rows.first.get_attribute("data-project-id") == "free-catalog-kv"
    assert rows.locator(".project-art").count() == 5

    # A disappearing button should leave focus on the nearest useful control.
    page.get_by_role("button", name="Dismiss").press("Enter")
    page.locator("#project-search:focus").wait_for()
    page.locator("#status-filter").focus()

    # Search, filter, sort, keyboard navigation, and detail drawer.
    # The single-character shortcut belongs to the list, not the whole page.
    search = page.locator("#project-search")
    page.keyboard.press("/")
    assert page.locator("#status-filter:focus").count() == 1
    rows.first.focus()
    page.keyboard.press("/")
    assert search.evaluate("e => e === document.activeElement")
    search.fill("no-such-project")
    page.locator(".empty-art").wait_for()
    page.get_by_role("button", name="Reset filters").press("Enter")
    page.locator("#project-search:focus").wait_for()
    search.fill("sandbox")
    assert rows.count() == 1 and "staging-sandbox" in rows.inner_text()
    page.keyboard.press("Escape")
    page.locator("#status-filter").click()
    page.get_by_role("menuitemradio").filter(has_text="Critical").click()
    assert rows.count() == 1
    page.locator("#reset-filters-btn").press("Enter")
    page.locator("#project-search:focus").wait_for()
    assert rows.count() == 5
    page.locator("th.col-project").click()
    assert rows.first.get_attribute("data-project-id") == "eu-billing-sql"
    rows.first.focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    sheet = page.locator("#detail-pane")
    sheet.wait_for()
    check_accessibility(page, "detail")
    assert sheet.get_attribute("data-project") == "free-catalog-kv"
    if screenshots:
        page.wait_for_timeout(550)
        page.screenshot(path=screenshots / f"detail-{scheme}-{width}.png")
    for tab in ("Storage", "Compute", "JSON", "Overview"):
        sheet.get_by_role("tab", name=tab).click()
        panel = sheet.locator('[role=tabpanel]:visible')
        if tab != "Overview":
            check_accessibility(page, f"sheet {tab}")
        assert panel.inner_text().strip()
        if tab == "JSON":
            assert "economy_data" in json.loads(panel.inner_text())
        check_viewport(page, width)
    page.locator("#detail-next").press("Enter")
    assert "harbor-ledger, project 3 of 5" in sheet.get_by_role("status").text_content()
    assert sheet.get_attribute("data-project") == "harbor-ledger"
    page.locator("#detail-previous").click()
    assert sheet.get_attribute("data-project") == "free-catalog-kv"
    # A drop over the modal or its backdrop must never read the file or
    # replace the selected project. Escape still returns to the same row.
    page.evaluate("""() => {
        window.reads = 0;
        const read = FileReader.prototype.readAsText;
        FileReader.prototype.readAsText = function (...args) {
            window.reads++;
            return read.apply(this, args);
        };
    }""")
    for target, payload in (("#detail-pane", '{"token":"hidden-secret"}'),
                            (".detail-backdrop", (FIXTURES / "multi-project-snapshot.json").read_text())):
        dispatch_file_drop(page, target, [("private.json", "application/json", payload)])
        assert page.evaluate("window.reads") == 0
        assert sheet.get_attribute("data-project") == "free-catalog-kv"
        assert sheet.get_by_role("alert").inner_text() == "Close this project to import files."
        assert page.locator("#drop-overlay").count() == 0
        assert "private.json" not in sheet.inner_text()
        assert "hidden-secret" not in sheet.inner_text()
        check_viewport(page, width)
    check_accessibility(page, "detail drop refused")
    if width < 700:
        page.locator("#detail-back").click()
    else:
        page.keyboard.press("Escape")
    sheet.wait_for(state="hidden")
    page.locator('[data-project-id="free-catalog-kv"]:focus-within').wait_for()

    # Reopening the same record in a shorter list must reset its position.
    search.fill("free-catalog")
    rows.first.click()
    sheet.wait_for()
    assert sheet.get_by_role("alert").count() == 0
    assert page.locator("#detail-previous").is_disabled()
    assert page.locator("#detail-next").is_disabled()
    page.keyboard.press("Escape")
    sheet.wait_for(state="hidden")
    search.fill("")

    # Clear removes all projects and returns to onboarding.
    page.locator("#clear-imported-btn").press("Enter")
    page.locator("#empty-import-btn:focus").wait_for()
    page.locator("#import-dropzone").wait_for()
    assert rows.count() == 0

    # Native file picker import + second snapshot drag-and-drop for comparison.
    picker = page.locator('input[type="file"]').first
    picker.set_input_files(FIXTURES / "multi-project-snapshot.json")
    page.locator("#project-search:focus").wait_for()
    page.wait_for_function("""() => ['alpha','beta'].every(id => document.body.innerText.includes(id))
        && !document.body.innerText.includes('free-catalog-kv')""")
    check_viewport(page, width)

    updated = json.loads((FIXTURES / "multi-project-snapshot.json").read_text())
    alpha = updated["projects"][0]
    alpha["captured_at"] = "2026-12-13T00:00:00Z"
    alpha["usage"]["data"]["records_file_bytes"] += 16 << 20
    alpha["usage"]["data"]["records_allocated_bytes"] += 16 << 20
    alpha["usage"]["worker"]["peak_resident_bytes"] -= 12 << 20

    # Drag second snapshot onto loaded workspace window to verify overlay + comparison.
    dispatch_file_drop(
        page,
        None,
        [("today.json", "application/json", json.dumps(updated))],
        check_overlay=True,
    )
    page.locator('[data-project-id="alpha"] .has-comparison').wait_for()
    page.locator('[data-project-id="alpha"]').click()
    comparison = sheet.locator(".comparison")
    assert "+16.0 MiB" in comparison.inner_text() and "−12.0 MiB" in comparison.inner_text()
    check_viewport(page, width)
    if screenshots:
        page.wait_for_timeout(600)
        page.screenshot(path=screenshots / f"compare-{scheme}-{width}.png")
    page.locator("#detail-next").press("Enter")
    assert "Not comparable" in comparison.inner_text()
    page.keyboard.press("Escape")
    sheet.wait_for(state="hidden")

    # Invalid/secret file via picker keeps existing projects intact and never renders secret.
    picker.set_input_files({
        "name": "invalid.json",
        "mimeType": "application/json",
        "buffer": b'{"token":"must-never-render"}',
    })
    page.get_by_role("alert").first.wait_for()
    content = page.locator("body").inner_text()
    assert "must-never-render" not in content
    assert "alpha" in content and "beta" in content
    assert page.evaluate("sessionStorage.length === 0")
    assert page.evaluate("""Object.values(localStorage).every(
        value => ['system', 'dark', 'light'].includes(value))""")

    # Clearing resets comparison baselines; reloading wipes memory and returns to onboarding.
    page.locator("#clear-imported-btn").click()
    page.locator("#empty-import-btn").wait_for()
    assert rows.count() == 0
    picker.set_input_files(FIXTURES / "multi-project-snapshot.json")
    page.locator('[data-project-id="alpha"]').wait_for()
    assert page.locator(".has-comparison").count() == 0
    page.reload()
    page.locator("#import-dropzone").wait_for()
    assert rows.count() == 0
    reloaded_text = page.locator("body").inner_text()
    assert "alpha" not in reloaded_text
    for fake_id in FAKE_PROJECT_IDS:
        assert fake_id not in reloaded_text
    context.close()
    assert not failures, failures
    print(f"PASS {scheme} {width}px")


def install_mock_harbor_live(page):
    """Install a controllable window.HarborLive mock before Harbor boots."""
    page.add_init_script(
        """(() => {
            const calls = [];
            const queue = [];
            const deferred = new Map();
            let seq = 0;

            window.__harborMock = {
                calls,
                enqueueResolve(value) {
                    queue.push({ kind: "resolve", value });
                },
                enqueueReject(message, code) {
                    queue.push({ kind: "reject", message, code });
                },
                enqueueDeferred(tag) {
                    queue.push({ kind: "deferred", tag });
                },
                resolveDeferred(tag, value) {
                    const entry = deferred.get(tag);
                    if (!entry) throw new Error(`No deferred request for tag: ${tag}`);
                    deferred.delete(tag);
                    entry.resolve(value);
                },
                rejectDeferred(tag, message, code) {
                    const entry = deferred.get(tag);
                    if (!entry) throw new Error(`No deferred request for tag: ${tag}`);
                    deferred.delete(tag);
                    const err = new Error(message);
                    err.code = code;
                    entry.reject(err);
                },
                hasDeferred(tag) {
                    return deferred.has(tag);
                },
                resetCalls() {
                    calls.length = 0;
                },
            };

            window.HarborLive = Object.freeze({
                request(op, confirmation) {
                    const entry = { id: ++seq, op };
                    if (arguments.length > 1) entry.confirmation = confirmation;
                    calls.push(entry);
                    const next = queue.shift();
                    if (!next) {
                        const err = new Error(`Unexpected live request: ${op}`);
                        err.code = "unexpected_request";
                        return Promise.reject(err);
                    }
                    if (next.kind === "resolve") {
                        return Promise.resolve(next.value);
                    }
                    if (next.kind === "reject") {
                        const err = new Error(next.message);
                        err.code = next.code;
                        return Promise.reject(err);
                    }
                    return new Promise((resolve, reject) => {
                        deferred.set(next.tag, { resolve, reject });
                    });
                },
            });
        })();"""
    )


def make_live_refresh_payload(
    *,
    project="live-eco-01",
    storage="closed",
    idle_timeout_ms=300000,
    economy=True,
    economy_used=246513664,
    captured_at="2026-12-12T12:00:00Z",
):
    usage = {
        "data": {
            "records_file_bytes": 6291456,
            "records_allocated_bytes": 6295552,
            "log_limit_bytes": 8388608,
        },
        "sql": {
            "records_file_bytes": 0 if economy else 4194304,
            "records_allocated_bytes": 0 if economy else 4198400,
            "log_limit_bytes": 1048576 if economy else 33554432,
        },
        "volume": None,
        "worker": {
            "user_cpu_microseconds": 18420900,
            "system_cpu_microseconds": 3142600,
            "resident_bytes": 41287680,
            "peak_resident_bytes": 56623104,
        },
        "request_cpu": {
            "cpu_microseconds": 14910420,
            "sampled_requests": 84210,
        },
    }
    if economy:
        usage["economy_data"] = {
            "limit_bytes": 268435456,
            "used_bytes": economy_used,
            "diagnostics": {
                "index_cache_hits": 318420,
                "index_cache_misses": 12490,
                "index_cache_bytes": 7340032,
                "index_cache_limit_bytes": 8388608,
                "worker_read_bytes": 618659840,
                "worker_write_bytes": 342884352,
                "worker_merges": 19,
                "worker_folds": 7,
            },
        }
    return {
        "project": project,
        "status": {
            "storage": storage,
            "idle_timeout_ms": idle_timeout_ms,
        },
        "usage": usage,
        "captured_at": captured_at,
    }


def exercise_live(browser, width, scheme, screenshots):
    context = browser.new_context(
        viewport={"width": width, "height": 844},
        color_scheme=scheme,
        reduced_motion="reduce" if width <= 400 else "no-preference",
        offline=True,
    )
    page = context.new_page()
    page.set_default_timeout(4000)
    failures = []
    page.on("pageerror", lambda e: failures.append(str(e)))

    def check_request(request):
        if urlsplit(request.url).scheme not in {"file", "data", "blob"}:
            failures.append(f"Unexpected external request to {urlsplit(request.url).hostname}")

    page.on("request", check_request)
    install_mock_harbor_live(page)

    initial_closed = make_live_refresh_payload(
        project="live-eco-01",
        storage="closed",
        idle_timeout_ms=300000,
        economy=True,
        economy_used=246513664,
        captured_at="2026-12-12T12:00:00Z",
    )
    page.add_init_script(
        f"window.__harborMock.enqueueResolve({json.dumps(initial_closed)});"
    )

    page.goto((APP / "index.html").as_uri())
    workspace = page.locator("#live-workspace")
    workspace.wait_for()
    page.evaluate("document.fonts.ready")
    check_viewport(page, width)

    check_accessibility(page, "live")
    check_solid_button_contrast(page, "#live-refresh-btn")
    # Mount must issue strictly one refresh and omit all offline import UI.
    page.wait_for_timeout(150)
    calls = page.evaluate("window.__harborMock.calls")
    assert calls == [{"id": 1, "op": "refresh"}], f"Expected single mount refresh, got {calls}"
    assert page.locator("#live-mode-badge").is_visible()
    assert page.locator("#live-project-name").inner_text() == "live-eco-01"
    assert workspace.get_attribute("data-storage-state") == "closed"
    assert workspace.get_attribute("data-stale") == "false"
    assert page.locator("#live-idle-timeout").inner_text() == "5m"
    assert page.locator("#import-trigger-btn").count() == 0
    assert page.locator("#usage-file-input").count() == 0
    assert page.locator("#import-dropzone").count() == 0
    assert page.locator("#project-list").count() == 0
    assert page.locator("#live-wake-btn").is_enabled()
    assert page.locator("#live-reclaim-btn").is_enabled()
    if width <= 400:
        assert page.locator(".coast").evaluate("el => !el.getAnimations({subtree:true}).length")

    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
        page.wait_for_timeout(350)
        page.screenshot(path=screenshots / f"live-{scheme}-{width}.png", full_page=True)

    # Theme switching works identically in live mode.
    for label in ("Dark", "Light", "System"):
        page.locator("#appearance").click()
        page.get_by_role("menuitemradio", name=label).click()
        page.get_by_role("menu").wait_for(state="hidden")
        target = scheme if label == "System" else label.lower()
        page.wait_for_function("mode => document.documentElement.dataset.theme === mode", arg=target)

    # Reused usage detail tabs all work cleanly without overflow.
    usage_panel = page.locator("#live-usage-panel")
    for tab in ("Storage", "Compute", "JSON", "Overview"):
        usage_panel.get_by_role("tab", name=tab).click()
        panel = usage_panel.locator('[role="tabpanel"]:visible')
        if tab != "Overview":
            check_accessibility(page, f"usage_panel {tab}")
        assert panel.inner_text().strip()
        if tab == "JSON":
            parsed = json.loads(panel.inner_text())
            assert parsed["economy_data"]["used_bytes"] == 246513664
        check_viewport(page, width)

    # Wake on closed: prevents double submit, disables controls while in flight, and explicitly refreshes.
    page.evaluate("""() => {
        window.__harborMock.resetCalls();
        window.__harborMock.enqueueDeferred("wake-1");
    }""")
    refreshed_open = make_live_refresh_payload(
        project="live-eco-01",
        storage="open",
        idle_timeout_ms=300000,
        economy=True,
        economy_used=246513664,
        captured_at="2026-12-12T12:01:00Z",
    )
    page.evaluate("payload => window.__harborMock.enqueueResolve(payload)", refreshed_open)
    page.locator("#live-wake-btn").click()
    page.wait_for_function('() => window.__harborMock.hasDeferred("wake-1")')
    assert page.locator("#live-wake-btn").is_disabled()
    assert page.locator("#live-refresh-btn").is_disabled()
    assert page.locator("#live-reclaim-btn").is_disabled()
    # Attempt a forced second click while in flight to confirm double-submit guard.
    page.locator("#live-wake-btn").click(force=True)
    assert len(page.evaluate("window.__harborMock.calls")) == 1
    page.locator("#appearance").focus()
    page.evaluate('() => window.__harborMock.resolveDeferred("wake-1", { storage: "open" })')
    page.wait_for_function('() => document.getElementById("live-workspace")?.getAttribute("data-storage-state") === "open"')
    calls = page.evaluate("window.__harborMock.calls")
    assert [c["op"] for c in calls] == ["wake", "refresh"], calls
    page.locator("#appearance:focus").wait_for()
    assert page.locator("#live-wake-btn").is_disabled()
    assert page.locator("#live-feedback").is_visible()
    assert_announced(page, "Storage woken.")

    # Reclaim confirmation requires exact typed project name, blocks double submit, and refreshes.
    page.locator("#live-reclaim-btn").click()
    dialog = page.locator("#reclaim-dialog")
    dialog.wait_for()
    page.locator("#reclaim-confirm-input:focus").wait_for()
    page.locator("#reclaim-confirm-input").fill("live-eco-01")
    page.keyboard.press("Escape")
    dialog.wait_for(state="hidden")
    page.locator("#live-reclaim-btn:focus").wait_for()
    assert page.evaluate("window.__harborMock.calls") == calls
    page.keyboard.press("Enter")
    page.locator("#reclaim-confirm-input:focus").wait_for()
    assert page.locator("#reclaim-confirm-input").input_value() == ""
    check_accessibility(page, "reclaim")
    dialog_text = dialog.inner_text()
    assert "blocking" in dialog_text.lower()
    assert "grant 0" in dialog_text.lower()
    assert "busy" in dialog_text.lower()
    page.locator("#reclaim-dialog:focus-within").wait_for()
    confirm_input = page.locator("#reclaim-confirm-input")
    description = confirm_input.evaluate("""el => el.getAttribute("aria-describedby").split(/ +/)
        .map(id => document.getElementById(id).textContent).join(" ")""")
    assert "Blocking operation" in description and "Must match" in description, description
    confirm_btn = page.locator("#reclaim-confirm-btn")
    assert confirm_btn.is_disabled()
    for wrong in ("live-eco", "LIVE-ECO-01", "live-eco-01 ", " live-eco-01"):
        confirm_input.fill(wrong)
        assert confirm_btn.is_disabled(), f"Expected disabled confirm button for {wrong!r}"
    confirm_input.fill("live-eco-01")
    assert confirm_btn.is_enabled()
    check_solid_button_contrast(page, "#reclaim-confirm-btn")
    if screenshots and width == 1360 and scheme == "light":
        page.wait_for_timeout(250)
        page.screenshot(path=screenshots / f"live-reclaim-dialog-{scheme}-{width}.png")

    refreshed_reclaimed = make_live_refresh_payload(
        project="live-eco-01",
        storage="open",
        idle_timeout_ms=300000,
        economy=True,
        economy_used=134217728,
        captured_at="2026-12-12T12:02:00Z",
    )
    page.evaluate("""payload => {
        window.__harborMock.resetCalls();
        window.__harborMock.enqueueDeferred("reclaim-1");
        window.__harborMock.enqueueResolve(payload);
    }""", refreshed_reclaimed)
    if width <= 400:
        confirm_input.press("Enter")
    else:
        confirm_btn.click()
    page.wait_for_function('() => window.__harborMock.hasDeferred("reclaim-1")')
    dialog.locator('[role="status"]').filter(has_text="Reclaim in progress").wait_for()
    assert not confirm_input.is_editable()
    for key in ("Tab", "Shift+Tab", "Enter"):
        page.keyboard.press(key)
        page.locator("#reclaim-confirm-input:focus").wait_for()
    check_accessibility(page, "reclaim in progress")
    assert confirm_btn.is_disabled()
    assert page.locator("#reclaim-cancel-btn").is_disabled()
    # Pressing Escape or forcing a second submit while blocking must not dismiss or double-submit.
    page.keyboard.press("Escape")
    assert dialog.is_visible()
    confirm_btn.click(force=True)
    assert len(page.evaluate("window.__harborMock.calls")) == 1
    page.evaluate("""() => window.__harborMock.resolveDeferred("reclaim-1", {
        old_bytes: 246513664, new_bytes: 134217728, new_bound_bytes: 134217728,
        live_keys: 2048, folded_runs: 1
    })""")
    dialog.wait_for(state="hidden")
    page.wait_for_function('() => document.getElementById("live-workspace")?.getAttribute("data-busy") === "false"')
    calls = page.evaluate("window.__harborMock.calls")
    assert calls[0]["op"] == "reclaim" and calls[0]["confirmation"] == "live-eco-01", calls
    assert calls[1]["op"] == "refresh", calls
    assert "Reclaimed" in page.locator("#live-feedback").inner_text()
    assert_announced(page, "Economy storage reclaimed.")
    page.locator("#live-refresh-btn:focus").wait_for()
    assert "128 MiB" in usage_panel.inner_text()

    # Refresh failure preserves prior snapshot labeled as stale and never auto-retries.
    page.evaluate("""() => {
        window.__harborMock.resetCalls();
        window.__harborMock.enqueueReject("Operator socket timed out.", "timeout");
    }""")
    page.locator("#live-refresh-btn").click()
    page.locator('#live-feedback[role="alert"]').wait_for()
    page.locator("#live-refresh-btn:focus").wait_for()
    assert page.locator("#live-error-code").inner_text() == "timeout"
    check_accessibility(page, "timeout")
    assert workspace.get_attribute("data-stale") == "true"
    assert page.locator("#live-stale-badge").is_visible()
    assert page.locator("#live-stale-banner").is_visible()
    assert page.locator("#live-reclaim-btn").is_disabled()
    assert "128 MiB" in usage_panel.inner_text()
    # Dismissing alert keeps stale badge/banner visible until a refresh succeeds.
    page.keyboard.press("Escape")
    page.locator("#live-feedback").wait_for(state="hidden")
    assert page.locator("#live-stale-badge").is_visible()
    assert page.locator("#live-stale-banner").is_visible()
    page.wait_for_timeout(150)
    assert len(page.evaluate("window.__harborMock.calls")) == 1

    # outcome_unknown displays prominent caution, disables mutations, and requires manual refresh.
    refreshed_closed_again = make_live_refresh_payload(
        project="live-eco-01",
        storage="closed",
        idle_timeout_ms=None,
        economy=True,
        economy_used=134217728,
        captured_at="2026-12-12T12:03:00Z",
    )
    page.evaluate("""payload => {
        window.__harborMock.resetCalls();
        window.__harborMock.enqueueResolve(payload);
    }""", refreshed_closed_again)
    page.locator("#live-refresh-btn").click()
    page.wait_for_function('() => document.getElementById("live-workspace")?.getAttribute("data-stale") === "false"')
    assert page.locator("#live-idle-timeout").inner_text() == "Disabled"
    assert page.locator("#live-wake-btn").is_enabled()

    # An invalid refresh must lock both actions even when the last snapshot was closed.
    page.evaluate("() => window.__harborMock.enqueueResolve({})")
    page.locator("#live-refresh-btn").click()
    page.locator("#live-stale-badge").wait_for()
    for selector in ("#live-wake-btn", "#live-reclaim-btn"):
        assert page.locator(selector).is_disabled()
        page.locator(selector).click(force=True)
    assert [c["op"] for c in page.evaluate("window.__harborMock.calls")] == ["refresh", "refresh"]
    page.evaluate("payload => window.__harborMock.enqueueResolve(payload)", refreshed_closed_again)
    page.locator("#live-refresh-btn").click()
    page.locator("#live-stale-badge").wait_for(state="hidden")

    # Malformed mutation successes require a manual refresh, with no automatic retry.
    for action, malformed in [("wake", {"storage": "closed"}), ("reclaim", {"old_bytes": 10, "new_bytes": 2})]:
        page.evaluate("""payload => {
            window.__harborMock.resetCalls();
            window.__harborMock.enqueueResolve(payload);
        }""", malformed)
        page.locator(f"#live-{action}-btn").click()
        if action == "reclaim":
            page.locator("#reclaim-confirm-input").fill("live-eco-01")
            page.locator("#reclaim-confirm-btn").click()
            page.locator("#reclaim-dialog").wait_for(state="hidden")
        page.locator("#live-outcome-unknown").wait_for()
        assert page.locator("#live-feedback").count() == 0
        assert page.locator("#live-wake-btn").is_disabled()
        assert page.locator("#live-reclaim-btn").is_disabled()
        assert [c["op"] for c in page.evaluate("window.__harborMock.calls")] == [action]
        page.evaluate("payload => window.__harborMock.enqueueResolve(payload)", refreshed_closed_again)
        page.locator("#live-caution-refresh-btn").click()
        page.locator("#live-outcome-unknown").wait_for(state="hidden")

    page.evaluate("""() => {
        window.__harborMock.resetCalls();
        window.__harborMock.enqueueReject("Connection lost before confirmation.", "outcome_unknown");
    }""")
    # Pointer activation need not focus a button on macOS. Exercise the
    # keyboard path where the disabled Wake button must surrender focus.
    page.locator("#live-wake-btn").focus()
    page.keyboard.press("Enter")
    caution = page.locator("#live-outcome-unknown")
    caution.wait_for()
    assert caution.get_attribute("role") == "alert"
    check_accessibility(page, "ambiguous write")
    page.locator("#live-caution-refresh-btn:focus").wait_for()
    assert page.locator("#live-outcome-unknown-code").inner_text() == "outcome_unknown"
    assert workspace.get_attribute("data-outcome-unknown") == "true"
    assert page.locator("#live-wake-btn").is_disabled()
    assert page.locator("#live-reclaim-btn").is_disabled()
    # Escape must not dismiss outcome_unknown caution.
    page.keyboard.press("Escape")
    assert caution.is_visible()
    check_viewport(page, width)
    if screenshots and width in (1280, 390):
        page.wait_for_timeout(250)
        page.screenshot(path=screenshots / f"live-caution-{scheme}-{width}.png", full_page=True)

    # A failed refresh during outcome_unknown keeps the caution lock active and labels snapshot stale.
    page.evaluate('() => window.__harborMock.enqueueReject("Still unreachable.", "unreachable")')
    page.locator("#live-caution-refresh-btn").click()
    page.locator('#live-feedback[role="alert"]').wait_for()
    assert caution.is_visible()
    assert workspace.get_attribute("data-stale") == "true"
    assert page.locator("#live-wake-btn").is_disabled()
    assert page.locator("#live-reclaim-btn").is_disabled()
    page.wait_for_timeout(150)
    assert [c["op"] for c in page.evaluate("window.__harborMock.calls")] == ["wake", "refresh"]

    # Successful manual refresh clears outcome_unknown and stale state, and updates storage state.
    refreshed_transitioning = make_live_refresh_payload(
        project="live-eco-01",
        storage="transitioning",
        idle_timeout_ms=45000,
        economy=True,
        economy_used=134217728,
        captured_at="2026-12-12T12:04:00Z",
    )
    page.evaluate("payload => window.__harborMock.enqueueResolve(payload)", refreshed_transitioning)
    page.locator("#live-caution-refresh-btn").click()
    caution.wait_for(state="hidden")
    assert workspace.get_attribute("data-outcome-unknown") == "false"
    assert workspace.get_attribute("data-stale") == "false"
    assert workspace.get_attribute("data-storage-state") == "transitioning"
    assert page.locator("#live-idle-timeout").inner_text() == "45s"
    assert page.locator("#live-wake-btn").is_disabled()
    assert page.locator("#live-reclaim-btn").is_enabled()

    # Non-economy project omits reclaim action completely.
    non_economy = make_live_refresh_payload(
        project="standard-log-01",
        storage="closed",
        idle_timeout_ms=60000,
        economy=False,
        captured_at="2026-12-12T12:05:00Z",
    )
    page.evaluate("payload => window.__harborMock.enqueueResolve(payload)", non_economy)
    page.locator("#live-refresh-btn").click()
    page.wait_for_function('() => document.getElementById("live-project-name")?.textContent === "standard-log-01"')
    assert page.locator("#live-reclaim-btn").count() == 0
    assert page.locator("#live-reclaim-unavailable").is_visible()
    assert page.locator("#live-wake-btn").is_enabled()

    # Post-mutation refresh failure keeps prior usage labeled stale.
    page.evaluate("""() => {
        window.__harborMock.resetCalls();
        window.__harborMock.enqueueResolve({ storage: "open" });
        window.__harborMock.enqueueReject("Refresh timed out after wake.", "refresh_timeout");
    }""")
    page.locator("#live-wake-btn").click()
    page.locator('#live-feedback[role="alert"]').wait_for()
    assert page.locator("#live-error-code").inner_text() == "refresh_timeout"
    assert page.locator("#live-wake-btn").is_disabled()
    assert workspace.get_attribute("data-stale") == "true"
    assert page.locator("#live-stale-badge").is_visible()
    assert [c["op"] for c in page.evaluate("window.__harborMock.calls")] == ["wake", "refresh"]

    # Zero persistence beyond theme.
    assert page.evaluate("sessionStorage.length === 0")
    assert page.evaluate("""Object.values(localStorage).every(
        value => ['system', 'dark', 'light'].includes(value))""")

    context.close()
    assert not failures, failures
    print(f"PASS live {scheme} {width}px")


def exercise_live_initial_failure(browser, scheme):
    """Initial mount refresh failure shows empty error state without auto-retrying, then recovers."""
    context = browser.new_context(viewport={"width": 1280, "height": 844}, color_scheme=scheme, offline=True)
    page = context.new_page()
    page.set_default_timeout(4000)
    failures = []
    page.on("pageerror", lambda e: failures.append(str(e)))
    install_mock_harbor_live(page)
    page.add_init_script('window.__harborMock.enqueueReject("Operator server unavailable.", "daemon_offline");')

    page.goto((APP / "index.html").as_uri())
    page.locator("#live-empty-error").wait_for()
    page.locator('#live-feedback[role="alert"]').wait_for()
    assert page.locator("#live-error-code").inner_text() == "daemon_offline"
    check_accessibility(page, "initial failure")
    page.wait_for_timeout(150)
    calls = page.evaluate("window.__harborMock.calls")
    assert [c["op"] for c in calls] == ["refresh"], calls

    # Manual refresh recovers cleanly.
    payload = make_live_refresh_payload(project="recovered-01", storage="open", economy=True)
    page.evaluate("p => window.__harborMock.enqueueResolve(p)", payload)
    page.locator("#live-empty-refresh-btn").press("Enter")
    page.locator("#live-refresh-btn:focus").wait_for()
    page.locator("#live-workspace").wait_for()
    assert page.locator("#live-project-name").inner_text() == "recovered-01"
    assert page.locator("#live-workspace").get_attribute("data-stale") == "false"

    # Reclaim failure with normal error closes dialog, clears confirmation input, and reports code.
    page.locator("#live-reclaim-btn").click()
    page.locator("#reclaim-dialog").wait_for()
    page.locator("#reclaim-confirm-input").fill("recovered-01")
    page.evaluate("""() => {
        window.__harborMock.resetCalls();
        window.__harborMock.enqueueReject("Store busy with maintenance.", "busy");
    }""")
    page.locator("#reclaim-confirm-btn").click()
    page.locator("#reclaim-dialog").wait_for(state="hidden")
    page.locator('#live-feedback[role="alert"]').wait_for()
    assert page.locator("#live-error-code").inner_text() == "busy"
    check_accessibility(page, "reclaim failure")
    assert page.locator("#live-workspace").get_attribute("data-outcome-unknown") == "false"

    # Reclaim failure with outcome_unknown shows prominent caution and locks reclaim/wake until refresh.
    page.locator("#live-reclaim-btn").click()
    page.locator("#reclaim-dialog").wait_for()
    assert page.locator("#reclaim-confirm-input").input_value() == ""
    page.locator("#reclaim-confirm-input").fill("recovered-01")
    page.evaluate("""() => {
        window.__harborMock.resetCalls();
        window.__harborMock.enqueueReject("Reclaim stream interrupted.", "outcome_unknown");
    }""")
    page.locator("#reclaim-confirm-btn").click()
    page.locator("#reclaim-dialog").wait_for(state="hidden")
    page.locator("#live-outcome-unknown").wait_for()
    page.locator("#live-caution-refresh-btn:focus").wait_for()
    assert page.locator("#live-outcome-unknown-code").inner_text() == "outcome_unknown"
    assert page.locator("#live-reclaim-btn").is_disabled()
    assert page.locator("#live-wake-btn").is_disabled()
    assert [c["op"] for c in page.evaluate("window.__harborMock.calls")] == ["reclaim"]

    context.close()
    assert not failures, failures
    print("PASS live initial-failure and reclaim-error recovery")


def exercise_keyboard(browser, scheme, forced_colors):
    """Keyboard-only paths and focus visibility, including Windows-style forced colors."""
    options = dict(viewport={"width": 1280, "height": 844}, color_scheme=scheme,
                   forced_colors=forced_colors, reduced_motion="reduce", offline=True)
    context = browser.new_context(**options)
    page = context.new_page()
    page.set_default_timeout(4000)
    failures = []
    page.on("pageerror", lambda e: failures.append(str(e)))
    page.goto((APP / "index.html").as_uri())
    page.locator("#import-dropzone").wait_for()
    assert page.evaluate("matchMedia('(forced-colors: active)').matches") == (forced_colors == "active")
    assert_visible_focus(page, "onboarding", 6)

    page.locator("#empty-import-btn").focus()
    page.locator("#usage-file-input").set_input_files(FIXTURES / "sample-bundle.json")
    page.locator("#project-search:focus").wait_for()
    assert_visible_focus(page, "list", 12)

    # Menus and column sorting work without a pointer and give focus back.
    for trigger in ("#appearance", "#status-filter"):
        page.locator(trigger).focus()
        page.keyboard.press("Enter")
        page.get_by_role("menu").wait_for()
        page.keyboard.press("Escape")
        page.get_by_role("menu").wait_for(state="hidden")
        page.locator(f"{trigger}:focus").wait_for()
    rows = page.locator("[data-project-id]")
    rows.first.focus()
    page.keyboard.press("ArrowUp")
    header = page.locator("th:focus")
    header.wait_for()
    before = header.get_attribute("aria-sort")
    page.keyboard.press("Enter")
    page.wait_for_function(
        "before => document.activeElement.getAttribute('aria-sort') !== before", arg=before)

    rows.first.focus()
    page.keyboard.press("Enter")
    sheet = page.locator("#detail-pane")
    sheet.wait_for()
    assert_visible_focus(page, "detail", 8)
    assert page.locator("#detail-pane :focus").count() == 1, "Focus left the open sheet"
    sheet.get_by_role("tab", name="Overview").focus()
    page.keyboard.press("ArrowRight")
    page.locator('[role="tab"][aria-selected="true"]:focus').filter(has_text="Storage").wait_for()
    if forced_colors == "active":
        assert page.locator('[role="tab"][aria-selected="true"]').evaluate(
            "e => getComputedStyle(e).textDecorationLine") == "underline"
    page.keyboard.press("Escape")
    sheet.wait_for(state="hidden")
    context.close()

    context = browser.new_context(**options)
    page = context.new_page()
    page.set_default_timeout(4000)
    page.on("pageerror", lambda e: failures.append(str(e)))
    install_mock_harbor_live(page)
    payload = make_live_refresh_payload()
    page.add_init_script(f"window.__harborMock.enqueueResolve({json.dumps(payload)});")
    page.goto((APP / "index.html").as_uri())
    page.locator("#live-workspace").wait_for()
    assert_visible_focus(page, "live", 8)
    page.locator("#live-reclaim-btn").focus()
    page.keyboard.press("Enter")
    page.locator("#reclaim-confirm-input:focus").wait_for()
    page.locator("#reclaim-confirm-input").fill(payload["project"])
    assert_visible_focus(page, "reclaim dialog", 6)
    assert page.locator("#reclaim-dialog :focus").count() == 1, "Focus left the dialog"
    page.locator("#reclaim-cancel-btn").focus()
    page.keyboard.press("Enter")
    page.locator("#reclaim-dialog").wait_for(state="hidden")
    page.locator("#live-reclaim-btn:focus").wait_for()
    context.close()
    assert not failures, failures
    print(f"PASS keyboard {scheme} forced-colors={forced_colors}")


def exercise_alerts(browser):
    """What a screen reader is given: repeated errors, progress and results."""
    context = browser.new_context(viewport={"width": 1280, "height": 400}, offline=True)
    page = context.new_page()
    page.set_default_timeout(4000)
    failures = []
    page.on("pageerror", lambda e: failures.append(str(e)))
    install_mock_harbor_live(page)
    payload = make_live_refresh_payload()
    page.add_init_script(f"window.__harborMock.enqueueResolve({json.dumps(payload)});")
    page.goto((APP / "index.html").as_uri())
    page.locator("#live-workspace").wait_for()
    # The region must exist before it is written to, or its first message is lost.
    assert page.locator('#announcer[role="status"]').count() == 1

    def reinserted(selector, action):
        page.evaluate("s => { window.__old = document.querySelector(s); }", selector)
        action()
        page.wait_for_function(
            "s => !window.__old.isConnected && document.querySelector(s)", arg=selector)

    def refresh(kind, *args):
        method = {"resolve": "enqueueResolve", "reject": "enqueueReject"}[kind]
        page.evaluate("([m, a]) => window.__harborMock[m](...a)", [method, list(args)])
        page.locator("#live-refresh-btn").press("Enter")

    refresh("resolve", payload)
    assert_announced(page, "Project status and usage refreshed.")
    reinserted("#announcer > span", lambda: refresh("resolve", payload))
    assert_announced(page, "Project status and usage refreshed.")

    refresh("reject", "Down.", "unavailable")
    page.locator('#live-feedback[role="alert"]').wait_for()
    assert page.locator("#announcer").text_content() == "", "Stale success left behind"
    reinserted("#live-feedback", lambda: refresh("reject", "Down.", "unavailable"))
    refresh("resolve", payload)
    assert_announced(page, "Project state refreshed.")

    page.evaluate("() => window.__harborMock.enqueueDeferred('wake')")
    page.locator("#live-wake-btn").press("Enter")
    assert_announced(page, "Waking storage…")
    page.evaluate("""() => window.__harborMock.rejectDeferred(
        'wake', 'Connection lost.', 'outcome_unknown')""")
    retry = page.locator("#live-caution-refresh-btn:focus")
    retry.wait_for()
    description = retry.evaluate("""e => e.getAttribute("aria-describedby").split(/ +/)
        .map(id => document.getElementById(id).textContent).join(" ")""")
    assert "outcome unknown" in description and "never retries" in description, description
    context.close()

    context = browser.new_context(viewport={"width": 1280, "height": 400}, offline=True)
    page = context.new_page()
    page.set_default_timeout(4000)
    page.on("pageerror", lambda e: failures.append(str(e)))
    page.goto((APP / "index.html").as_uri())
    page.locator("#import-dropzone").wait_for()
    assert page.locator('#announcer[role="status"]').count() == 1
    bad = [("bad.json", "application/json", "{")]
    dispatch_file_drop(page, "#import-dropzone", bad)
    page.locator('#import-feedback[role="alert"]').wait_for()
    page.get_by_role("button", name="Dismiss").focus()
    reinserted("#import-feedback", lambda: dispatch_file_drop(page, "#import-dropzone", bad))
    # Replacing the focused alert must not strand keyboard focus.
    page.locator("#empty-import-btn:focus").wait_for()

    # A row reached from the keyboard stays clear of the sticky header.
    base = json.loads((FIXTURES / "sample-bundle.json").read_text())["projects"]
    many = {"projects": [dict(base[i % 5], project=f"p-{i:02d}") for i in range(30)]}
    page.locator("#usage-file-input").set_input_files({
        "name": "many.json", "mimeType": "application/json",
        "buffer": json.dumps(many).encode(),
    })
    page.locator("#project-search:focus").wait_for()
    page.locator("[data-project-id]").first.focus()
    for key in ("End", "Home"):
        page.keyboard.press(key)
    page.wait_for_function("""() => document.activeElement.getBoundingClientRect().top
        >= document.querySelector('.app-header').getBoundingClientRect().bottom""")
    page.locator("#clear-imported-btn").press("Enter")
    assert_announced(page, "Cleared 30 imported projects")
    context.close()
    assert not failures, failures
    print("PASS alerts, announcements and unobscured focus")


WCAG_TEXT_SPACING_CSS = """
* {
  line-height: 1.5 !important;
  letter-spacing: 0.12em !important;
  word-spacing: 0.16em !important;
}
p {
  margin-bottom: 2em !important;
}
"""


def assert_reflow_clean(page, width, label):
    """Check no horizontal page scroll, clipped tabs/controls, or header/art collisions."""
    check_viewport(page, width)
    issues = page.evaluate("""(vw) => {
        const problems = [];
        for (const el of document.querySelectorAll(
            "header, header *, main *, [role='dialog'] *, [role='alertdialog'] *"
        )) {
            if (el.closest(".sr-only, svg")) continue;
            const s = getComputedStyle(el);
            if (s.display === "none" || s.visibility === "hidden" || s.opacity === "0") continue;
            const r = el.getBoundingClientRect();
            if (r.width === 0 || r.height === 0) continue;
            if (!el.closest(".command-code, pre.json, .table__scroll-container") && r.right > vw + 1) {
                problems.push(["right-overflow", el.id || el.className || el.tagName, Math.round(r.right), vw]);
            }
            if (el.matches(".facts dt, .facts dd, .live-dialog-footer button")
                && (el.scrollWidth > el.clientWidth + 2 || el.scrollHeight > el.clientHeight + 2)) {
                problems.push(["overflowing-text", el.id || el.tagName, el.textContent]);
            }
            if (el.tagName !== "INPUT"
                && (s.overflowX === "hidden" || s.overflowX === "clip") && s.textOverflow !== "ellipsis"
                && el.scrollWidth > el.clientWidth + 2) {
                problems.push(["clip-x", el.id || el.className || el.tagName, el.scrollWidth, el.clientWidth]);
            }
        }
        // A long line can spill out of a card without reaching the viewport edge.
        for (const box of document.querySelectorAll(".guide-footnote, .live-caution")) {
            if (box.scrollWidth > box.clientWidth + 1)
                problems.push(["card-overflow", box.className, box.scrollWidth, box.clientWidth]);
        }
        const coast = document.querySelector(".coast");
        const liveHeading = document.querySelector(".live-heading-row");
        if (coast && liveHeading && getComputedStyle(coast).display !== "none") {
            const cr = coast.getBoundingClientRect();
            const lr = liveHeading.getBoundingClientRect();
            const ox = Math.min(cr.right, lr.right) - Math.max(cr.left, lr.left);
            const oy = Math.min(cr.bottom, lr.bottom) - Math.max(cr.top, lr.top);
            if (ox > 2 && oy > 2) {
                problems.push(["coast-overlap", Math.round(ox), Math.round(oy)]);
            }
        }
        return problems.slice(0, 12);
    }""", width)
    assert not issues, (label, issues)


def exercise_comparison_capture_order(browser):
    """Compare capture instants without changing the order of the imported metrics."""
    width = 320
    with browser.new_context(
        viewport={"width": width, "height": 844}, color_scheme="dark",
        reduced_motion="reduce", locale="en-US", timezone_id="UTC", offline=True,
    ) as context:
        page = context.new_page()
        # The first navigation includes cold browser startup. Keep the
        # four-second limit for the UI actions that follow.
        page.goto((APP / "index.html").as_uri(), timeout=15000)
        page.set_default_timeout(4000)
        page.locator("#import-dropzone").wait_for()
        page.evaluate("document.fonts.ready")

        earlier = "2026-12-12T11:00:00+04:00"  # 07:00 UTC
        later = "2026-12-12T08:00:00-01:00"  # 09:00 UTC, despite the earlier wall time
        same_instant = "2026-12-12T12:00:00+03:00"  # Also 09:00 UTC
        invalid = "2026-13-12T09:00:00Z"
        rolled = "2026-02-30T09:00:00Z"  # Date.parse can normalize this to March.
        local = "2026-12-12T07:00:00"  # No explicit offset
        first = "2026-12-12T09:00:00.0000001Z"
        second = "2026-12-12T09:00:00.0000002Z"
        omitted = object()
        seven, nine = page.evaluate("""() => [7, 9].map(hour =>
            new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "short"})
                .format(new Date(Date.UTC(2026, 11, 12, hour))))""")
        cases = (
            ("reversed-offsets", later, earlier, [nine, seven], "reversed"),
            ("ordered-offsets", earlier, later, [seven, nine], "ordered"),
            ("equal-offsets", later, same_instant, [nine, nine], "same"),
            ("equal-fractions", first, "2026-12-12T12:00:00.000000100+03:00", [nine, nine], "same"),
            ("precise", second, first, [
                "2026-12-12 09:00:00.0000002 UTC", "2026-12-12 09:00:00.0000001 UTC",
            ], "reversed"),
            ("omitted-previous", omitted, earlier, [seven], "missing"),
            ("null-current", later, None, [nine], "missing"),
            ("invalid-previous", invalid, earlier, [seven], "invalid"),
            ("invalid-current", later, invalid, [nine], "invalid"),
            ("invalid-day", later, rolled, [nine], "invalid"),
            ("no-offset", later, local, [nine], "invalid"),
        )
        # Only the space count distinguishes these two valid filenames.
        suffix = "A" * 128 + ".json"
        filenames = ("daily copy " + suffix, "daily  copy " + suffix)
        fixture = json.loads((FIXTURES / "multi-project-snapshot.json").read_text())["projects"][0]
        picker = page.locator("#usage-file-input")
        for index, filename in enumerate(filenames):
            projects = []
            for project, previous, current, _, _ in cases:
                entry = {"project": project, "usage": fixture["usage"]}
                captured_at = (previous, current)[index]
                if captured_at is not omitted:
                    entry["captured_at"] = captured_at
                projects.append(entry)
            picker.set_input_files({
                "name": filename, "mimeType": "application/json",
                "buffer": json.dumps({"projects": projects}).encode(),
            })
            if index == 0:
                assert_announced(page, f"Imported {len(cases)} projects")
                # The final byte is invisible at the displayed MiB precision.
                fixture["usage"]["data"]["records_file_bytes"] += (16 << 20) + 1
                fixture["usage"]["data"]["records_allocated_bytes"] += (16 << 20) + 1
                fixture["usage"]["worker"]["peak_resident_bytes"] -= (12 << 20) + 1

        sheet = page.locator("#detail-pane")
        warning = "Imported out of time order"
        for project, previous, current, times, order in cases:
            row = page.locator(f'[data-project-id="{project}"]')
            row.locator(".has-comparison").wait_for()
            row.press("Enter")
            comparison = sheet.get_by_role("region", name="Import comparison")
            comparison.wait_for()
            content = comparison.inner_text()
            for label, case in ((warning, "reversed"), ("Same capture time", "same"),
                                ("Capture time not reported", "missing"), ("Unrecognized capture time", "invalid")):
                assert (label in content) == (order == case), (project, label, content)
            assert comparison.locator("time").all_inner_texts() == times, (project, content)
            for source, filename, stamp in zip(("Previous", "Current"), filenames, (previous, current)):
                detail = comparison.locator(".comparison-source > div").filter(has_text=f"{source} import")
                name = detail.locator(".comparison-filename")
                assert name.is_visible() and name.inner_text() == filename, (project, source, filename)
                if stamp in (invalid, rolled, local):
                    assert stamp in detail.inner_text(), (project, stamp)
                elif stamp is not None and stamp is not omitted:
                    assert detail.locator("time").get_attribute("datetime") == stamp, (project, stamp)

            if order == "reversed":
                differences = ("+16.0 MiB", "+16,777,217 B", "−12.0 MiB", "−12,582,913 B")
                for difference in differences:
                    assert comparison.get_by_text(difference, exact=True).is_visible(), difference
                snapshot = comparison.aria_snapshot()
                # Accessibility trees can normalize consecutive spaces.
                assert " ".join(snapshot.split()).count(filenames[0]) >= 2, snapshot
                for text in (warning, *times, *differences):
                    assert text in snapshot, snapshot
                assert_reflow_clean(page, width, project)
                # Check the rendered text fragments so an overflowing or truncated
                # filename cannot pass just because its element fits the drawer.
                for filename in filenames:
                    lines, fits = comparison.evaluate("""(region, filename) => {
                        const bounds = region.getBoundingClientRect();
                        const nodes = document.createTreeWalker(region, NodeFilter.SHOW_TEXT);
                        for (let node = nodes.nextNode(); node; node = nodes.nextNode()) {
                            const offset = node.data.indexOf(filename);
                            if (offset < 0) continue;
                            const range = document.createRange();
                            range.setStart(node, offset);
                            range.setEnd(node, offset + filename.length);
                            const boxes = Array.from(range.getClientRects());
                            return [new Set(boxes.map(box => Math.round(box.top))).size,
                                boxes.every(box => box.left >= bounds.left - 1 &&
                                    box.right <= bounds.right + 1 && box.right <= innerWidth + 1)];
                        }
                        return [0, false];
                    }""", filename)
                    assert lines > 1 and fits, (project, filename, lines, fits)
                check_accessibility(page, "reversed import comparison")

            page.keyboard.press("Escape")
            sheet.wait_for(state="hidden")
    print("PASS import comparison capture times, order and narrow reflow")


def assert_dialog_usable(page, dialog_selector, body_selector, reachable_selectors, label):
    """Ensure a dialog or sheet fits horizontally and scrolls to expose all key controls."""
    info = page.evaluate("""({ dialogSelector, bodySelector, reachable }) => {
        const vw = window.innerWidth, vh = window.innerHeight;
        const dlg = document.querySelector(dialogSelector);
        if (!dlg) return { missing: dialogSelector };
        const dr = dlg.getBoundingClientRect();
        const body = bodySelector ? dlg.querySelector(bodySelector) : null;
        const scroller = getComputedStyle(dlg).overflowY === "auto" ? dlg : (body || dlg);
        const results = {};
        scroller.scrollTop = 0;
        for (const sel of reachable) {
            const el = dlg.querySelector(sel);
            if (!el) {
                results[sel] = { missing: true };
                continue;
            }
            el.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
            const r = el.getBoundingClientRect();
            let inViewY = r.top >= dr.top - 1 && r.bottom <= dr.bottom + 1;
            if (!inViewY && r.height > dr.height + 1) {
                el.scrollIntoView({ block: "start", inline: "nearest", behavior: "instant" });
                const topR = el.getBoundingClientRect();
                el.scrollIntoView({ block: "end", inline: "nearest", behavior: "instant" });
                const botR = el.getBoundingClientRect();
                inViewY = topR.top >= dr.top - 1 && topR.top < dr.bottom
                    && botR.bottom <= dr.bottom + 1 && botR.bottom > dr.top;
            }
            results[sel] = {
                inViewY,
                inViewX: r.left >= dr.left - 1 && r.right <= dr.right + 1,
                top: Math.round(r.top),
                bottom: Math.round(r.bottom),
            };
        }
        return {
            vw, vh,
            dlgScrollWidth: dlg.scrollWidth,
            dlgClientWidth: dlg.clientWidth,
            dlgLeft: Math.round(dr.left),
            dlgRight: Math.round(dr.right),
            scrollerClientHeight: scroller.clientHeight,
            results,
        };
    }""", {
        "dialogSelector": dialog_selector,
        "bodySelector": body_selector,
        "reachable": list(reachable_selectors),
    })
    assert "missing" not in info, (label, info)
    assert info["dlgScrollWidth"] <= info["dlgClientWidth"] + 1, (label, info)
    assert info["dlgLeft"] >= -1 and info["dlgRight"] <= info["vw"] + 1, (label, info)
    assert info["scrollerClientHeight"] >= 180, (label, "Scrollable area crushed", info)
    for sel, state in info["results"].items():
        assert not state.get("missing"), (label, sel, info)
        assert state["inViewY"] and state["inViewX"], (label, sel, state, info)


def double_root_font(page, summary):
    elements = page.locator(f"h1, {summary}")
    sizes = "els => els.map(e => parseFloat(getComputedStyle(e).fontSize))"
    before = elements.evaluate_all(sizes)
    page.add_style_tag(content="html { font-size: 200% !important; }")
    after = elements.evaluate_all(sizes)
    assert len(before) == 2 and after == [2 * n for n in before], (summary, before, after)


def exercise_zoom_reflow_and_text_spacing(browser):
    """WCAG 1.4.4 / 1.4.10 (200-400% zoom reflow) and 1.4.12 (text spacing) on offline, live and reclaim."""
    cases = [
        # (label, width, height, dpr, scheme, text_spacing)
        ("zoom-200%", 640, 400, 2, "light", False),
        ("zoom-400%-reflow", 320, 256, 4, "dark", False),
        ("text-spacing-desktop", 1280, 844, 1, "light", True),
        ("zoom-400%-text-spacing", 320, 256, 4, "light", True),
        ("text-only-200%", 1280, 844, 1, "dark", False),
        ("text-only-200%-mobile", 390, 844, 1, "light", False),
    ]
    for label, width, height, dpr, scheme, spacing in cases:
        options = dict(
            viewport={"width": width, "height": height},
            device_scale_factor=dpr,
            color_scheme=scheme,
            reduced_motion="reduce",
            offline=True,
        )
        failures = []

        def guard_requests(request):
            if urlsplit(request.url).scheme not in {"file", "data", "blob"}:
                failures.append(f"Unexpected external request to {urlsplit(request.url).hostname}")

        # Offline: onboarding, imported workspace with comparison, and project detail sheet.
        context = browser.new_context(**options)
        page = context.new_page()
        page.set_default_timeout(4000)
        page.on("pageerror", lambda e: failures.append(str(e)))
        page.on("request", guard_requests)
        page.goto((APP / "index.html").as_uri())
        page.locator("#import-dropzone").wait_for()
        page.evaluate("document.fonts.ready")
        if spacing:
            page.add_style_tag(content=WCAG_TEXT_SPACING_CSS)
        if label.startswith("text-only-"):
            double_root_font(page, "#summary")
        assert_reflow_clean(page, width, f"{label}:onboarding")
        check_accessibility(page, f"{label} onboarding", contrast_selector=".guide-footnote code")

        page.locator("#usage-file-input").set_input_files(FIXTURES / "multi-project-snapshot.json")
        page.locator('[data-project-id="alpha"]').wait_for()
        updated = json.loads((FIXTURES / "multi-project-snapshot.json").read_text())
        updated["projects"][0]["captured_at"] = "2026-12-13T00:00:00Z"
        updated["projects"][0]["usage"]["data"]["records_file_bytes"] += 16 << 20
        updated["projects"][0]["usage"]["worker"]["peak_resident_bytes"] -= 12 << 20
        dispatch_file_drop(page, None, [("today.json", "application/json", json.dumps(updated))])
        page.locator('[data-project-id="alpha"] .has-comparison').wait_for()
        assert_reflow_clean(page, width, f"{label}:list")
        check_accessibility(page, f"{label} list")

        page.locator('[data-project-id="alpha"]').click()
        sheet = page.locator("#detail-pane")
        sheet.wait_for()
        assert_dialog_usable(
            page,
            "#detail-pane",
            ".detail-body",
            [".detail-title h2", '[role="tab"]', ".lead-value", ".comparison"],
            f"{label}:detail-overview",
        )
        for tab in ("Overview", "Storage", "Compute", "JSON"):
            sheet.get_by_role("tab", name=tab).click()
            assert_reflow_clean(page, width, f"{label}:detail-{tab}")
            if tab != "Overview":
                check_accessibility(page, f"{label} detail {tab}")
        page.keyboard.press("Escape")
        sheet.wait_for(state="hidden")
        context.close()

        # Live workspace, in-flight refresh, caution/stale banners, and reclaim dialog.
        context = browser.new_context(**options)
        page = context.new_page()
        page.set_default_timeout(4000)
        page.on("pageerror", lambda e: failures.append(str(e)))
        page.on("request", guard_requests)
        install_mock_harbor_live(page)
        project_id = "prod-economy-billing-ledger-eu-west-01"
        payload = make_live_refresh_payload(project=project_id, storage="closed", economy=True)
        page.add_init_script(f"window.__harborMock.enqueueResolve({json.dumps(payload)});")
        page.goto((APP / "index.html").as_uri())
        page.locator("#live-workspace").wait_for()
        page.evaluate("document.fonts.ready")
        if spacing:
            page.add_style_tag(content=WCAG_TEXT_SPACING_CSS)
        if label.startswith("text-only-"):
            double_root_font(page, "#live-summary")
        assert_reflow_clean(page, width, f"{label}:live")
        check_accessibility(page, f"{label} live")

        # Header must not overflow while the Refresh button widens to "Refreshing…".
        page.evaluate('() => window.__harborMock.enqueueDeferred("refresh-zoom")')
        page.locator("#live-refresh-btn").click()
        page.wait_for_function('() => window.__harborMock.hasDeferred("refresh-zoom")')
        assert_reflow_clean(page, width, f"{label}:live-refreshing")
        page.evaluate('p => window.__harborMock.resolveDeferred("refresh-zoom", p)', payload)
        page.wait_for_function('() => document.getElementById("live-workspace")?.getAttribute("data-busy") === "false"')

        # All usage tabs stay inside the live usage card without horizontal clipping.
        usage_panel = page.locator("#live-usage-panel")
        for tab in ("Storage", "Compute", "JSON", "Overview"):
            usage_panel.get_by_role("tab", name=tab).click()
            assert_reflow_clean(page, width, f"{label}:live-tab-{tab}")

        # Reclaim confirmation dialog: readable, scrollable, and interactive even at 320x256 + text spacing.
        page.locator("#live-reclaim-btn").click()
        dialog = page.locator("#reclaim-dialog")
        dialog.wait_for()
        assert_reflow_clean(page, width, f"{label}:reclaim-open")
        assert_dialog_usable(
            page,
            "#reclaim-dialog",
            ".alert-dialog__body",
            [".alert-dialog__heading", "#reclaim-warning", "#reclaim-confirm-input",
             "#reclaim-cancel-btn", "#reclaim-confirm-btn"],
            f"{label}:reclaim-dialog",
        )
        check_accessibility(page, f"{label} reclaim")
        page.locator("#reclaim-confirm-input").fill(project_id)
        assert page.locator("#reclaim-confirm-btn").is_enabled()
        page.evaluate("""payload => {
            window.__harborMock.enqueueDeferred("reclaim-zoom");
            window.__harborMock.enqueueResolve(payload);
        }""", payload)
        page.locator("#reclaim-confirm-btn").click()
        page.wait_for_function('() => window.__harborMock.hasDeferred("reclaim-zoom")')
        assert_reflow_clean(page, width, f"{label}:reclaim-busy")
        check_accessibility(page, f"{label} reclaim busy")
        page.evaluate("""() => window.__harborMock.resolveDeferred("reclaim-zoom", {
            old_bytes: 246513664, new_bytes: 134217728, new_bound_bytes: 134217728,
            live_keys: 2048, folded_runs: 1
        })""")
        dialog.wait_for(state="hidden")
        page.wait_for_function('() => document.getElementById("live-workspace")?.getAttribute("data-busy") === "false"')

        # Uncertain write + stale banner also stay cleanly reflowed.
        page.evaluate('() => window.__harborMock.enqueueReject("Connection lost.", "outcome_unknown")')
        page.locator("#live-wake-btn").click()
        page.locator("#live-outcome-unknown").wait_for()
        page.evaluate('() => window.__harborMock.enqueueReject("Still unreachable.", "unreachable")')
        page.locator("#live-caution-refresh-btn").click()
        page.locator("#live-stale-banner").wait_for()
        assert_reflow_clean(page, width, f"{label}:live-caution-stale")
        check_accessibility(page, f"{label} live caution stale",
                            contrast_selector="#live-outcome-unknown-detail")
        context.close()
        assert not failures, failures
        print(f"PASS {label} ({width}x{height} @{dpr}x spacing={spacing})")


def assert_no_running_animations(page, label):
    """Verify prefers-reduced-motion suppresses animations and transitions everywhere."""
    found = page.evaluate("""() => {
        const active = document.getAnimations().map(a => ({
            name: a.animationName || a.transitionProperty || a.id || "animation",
            target: a.effect?.target?.tagName || "",
            state: a.playState,
        }));
        const badCss = [];
        for (const el of document.querySelectorAll(
            ".coast, .skiff, .beam, .import-art, .import-art-sheets, .feedback, " +
            ".detail-page, .detail-page .meter__fill, .comparison-row rect, " +
            ".live-workspace, .live-dialog, [data-slot='spinner']"
        )) {
            const s = getComputedStyle(el);
            const animNone = s.animationName === "none" || s.animationDuration === "0s";
            const transZero = s.transitionDuration.split(",").every(d => parseFloat(d) === 0);
            if (!animNone || !transZero) {
                badCss.push({
                    cls: el.className?.baseVal || el.className || el.tagName,
                    animation: `${s.animationName} ${s.animationDuration}`,
                    transition: s.transitionDuration,
                });
            }
        }
        return { active, badCss };
    }""")
    assert not found["active"] and not found["badCss"], (label, found)


def exercise_reduced_motion(browser):
    """Verify prefers-reduced-motion: reduce across offline, live, theme switches and reclaim dialog."""
    for width, height, dpr in [(1280, 844, 1), (320, 256, 4)]:
        options = dict(
            viewport={"width": width, "height": height},
            device_scale_factor=dpr,
            reduced_motion="reduce",
            offline=True,
        )
        failures = []

        # Offline onboarding, theme toggle without View Transition, list hover, comparison and detail sheet.
        context = browser.new_context(**options)
        page = context.new_page()
        page.set_default_timeout(4000)
        page.on("pageerror", lambda e: failures.append(str(e)))
        page.goto((APP / "index.html").as_uri())
        page.locator("#import-dropzone").wait_for()
        assert_no_running_animations(page, f"offline-onboarding-{width}")

        vt = page.evaluate("""() => {
            let called = false;
            const orig = document.startViewTransition;
            document.startViewTransition = function (...args) {
                called = true;
                return orig?.apply(this, args);
            };
            window.HarborTheme.set("dark");
            window.HarborTheme.set("light");
            return { called, hasClass: document.documentElement.classList.contains("theme-changing") };
        }""")
        assert not vt["called"] and not vt["hasClass"], (width, vt)

        page.locator("#usage-file-input").set_input_files(FIXTURES / "multi-project-snapshot.json")
        page.locator('[data-project-id="alpha"]').wait_for()
        updated = json.loads((FIXTURES / "multi-project-snapshot.json").read_text())
        updated["projects"][0]["usage"]["data"]["records_file_bytes"] += 16 << 20
        dispatch_file_drop(page, None, [("today.json", "application/json", json.dumps(updated))])
        page.locator('[data-project-id="alpha"] .has-comparison').wait_for()
        page.locator('[data-project-id="alpha"]').hover()
        assert_no_running_animations(page, f"offline-list-hover-{width}")

        page.locator('[data-project-id="alpha"]').click()
        page.locator("#detail-pane").wait_for()
        assert_no_running_animations(page, f"offline-detail-{width}")
        page.keyboard.press("Escape")
        page.locator("#detail-pane").wait_for(state="hidden")
        assert_no_running_animations(page, f"offline-detail-closed-{width}")
        context.close()

        # Live workspace, in-flight wake/refresh, and reclaim dialog open/in-progress/close.
        context = browser.new_context(**options)
        page = context.new_page()
        page.set_default_timeout(4000)
        page.on("pageerror", lambda e: failures.append(str(e)))
        install_mock_harbor_live(page)
        payload = make_live_refresh_payload(project="live-eco-01", storage="closed", economy=True)
        page.add_init_script(f"window.__harborMock.enqueueResolve({json.dumps(payload)});")
        page.goto((APP / "index.html").as_uri())
        page.locator("#live-workspace").wait_for()
        assert_no_running_animations(page, f"live-workspace-{width}")

        page.locator("#live-reclaim-btn").click()
        dialog = page.locator("#reclaim-dialog")
        dialog.wait_for()
        assert_no_running_animations(page, f"reclaim-open-{width}")

        page.locator("#reclaim-confirm-input").fill("live-eco-01")
        page.evaluate("""payload => {
            window.__harborMock.enqueueDeferred("reclaim-rm");
            window.__harborMock.enqueueResolve(payload);
        }""", payload)
        page.locator("#reclaim-confirm-btn").click()
        page.wait_for_function('() => window.__harborMock.hasDeferred("reclaim-rm")')
        assert_no_running_animations(page, f"reclaim-in-progress-{width}")
        page.evaluate("""() => window.__harborMock.resolveDeferred("reclaim-rm", {
            old_bytes: 246513664, new_bytes: 134217728, new_bound_bytes: 134217728,
            live_keys: 2048, folded_runs: 1
        })""")
        dialog.wait_for(state="hidden")
        page.wait_for_function('() => document.getElementById("live-workspace")?.getAttribute("data-busy") === "false"')
        assert_no_running_animations(page, f"reclaim-done-{width}")
        context.close()
        assert not failures, failures
        print(f"PASS reduced-motion ({width}x{height} @{dpr}x)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--engine", choices=("chromium", "firefox", "webkit"), default="chromium")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        engine = getattr(playwright, args.engine)
        executable = os.environ.get("CHROME_BIN") if args.engine == "chromium" else None
        browser = engine.launch(executable_path=executable)
        exercise_comparison_capture_order(browser)
        for width, scheme in [(1360, "light"), (1280, "dark"), (768, "light"), (390, "dark"), (360, "light")]:
            exercise(browser, width, scheme, args.screenshots)
        for width, scheme in [(1360, "light"), (1280, "dark"), (768, "light"), (390, "dark"), (360, "light")]:
            exercise_live(browser, width, scheme, args.screenshots)
        for scheme in ("light", "dark"):
            exercise_live_initial_failure(browser, scheme)
        for scheme in ("light", "dark"):
            for forced_colors in ("none", "active"):
                exercise_keyboard(browser, scheme, forced_colors)
        exercise_alerts(browser)
        exercise_zoom_reflow_and_text_spacing(browser)
        exercise_reduced_motion(browser)
        browser.close()


if __name__ == "__main__":
    main()
