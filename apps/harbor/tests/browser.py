"""Exercise the shipped real-only file:// application in an isolated, offline browser."""

import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

APP = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
FAKE_PROJECT_IDS = (
    "free-catalog-kv",
    "telemetry-ingest",
    "harbor-ledger",
    "eu-billing-sql",
    "staging-sandbox",
)


def check_viewport(page, width):
    assert page.evaluate("document.documentElement.scrollWidth") <= width, (
        f"Horizontal overflow at {width}px"
    )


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
    assert page.locator('#import-feedback[role="status"]').is_visible()
    check_viewport(page, width)
    if screenshots:
        page.wait_for_timeout(600)
        page.screenshot(path=screenshots / f"workspace-{scheme}-{width}.png", full_page=True)

    assert rows.count() == 5 and rows.first.get_attribute("data-project-id") == "free-catalog-kv"
    assert rows.locator(".project-art").count() == 5

    # Search, filter, sort, keyboard navigation, and detail drawer.
    page.keyboard.press("/")
    search = page.locator("#project-search")
    assert search.evaluate("e => e === document.activeElement")
    search.fill("no-such-project")
    page.locator(".empty-art").wait_for()
    search.fill("sandbox")
    assert rows.count() == 1 and "staging-sandbox" in rows.inner_text()
    page.keyboard.press("Escape")
    page.locator("#status-filter").click()
    page.get_by_role("menuitemradio").filter(has_text="Critical").click()
    assert rows.count() == 1
    page.locator("#reset-filters-btn").click()
    assert rows.count() == 5
    page.locator("th.col-project").click()
    assert rows.first.get_attribute("data-project-id") == "eu-billing-sql"
    rows.first.focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    sheet = page.locator("#detail-pane")
    sheet.wait_for()
    assert sheet.get_attribute("data-project") == "free-catalog-kv"
    if screenshots:
        page.wait_for_timeout(550)
        page.screenshot(path=screenshots / f"detail-{scheme}-{width}.png")
    for tab in ("Storage", "Compute", "JSON", "Overview"):
        sheet.get_by_role("tab", name=tab).click()
        panel = sheet.locator('[role=tabpanel]:visible')
        assert panel.inner_text().strip()
        if tab == "JSON":
            assert "economy_data" in json.loads(panel.inner_text())
        check_viewport(page, width)
    page.locator("#detail-next").click()
    assert sheet.get_attribute("data-project") == "harbor-ledger"
    page.locator("#detail-previous").click()
    assert sheet.get_attribute("data-project") == "free-catalog-kv"
    if width < 700:
        page.locator("#detail-back").click()
    else:
        page.keyboard.press("Escape")
    sheet.wait_for(state="hidden")

    # Reopening the same record in a shorter list must reset its position.
    search.fill("free-catalog")
    rows.first.click()
    sheet.wait_for()
    assert page.locator("#detail-previous").is_disabled()
    assert page.locator("#detail-next").is_disabled()
    page.keyboard.press("Escape")
    sheet.wait_for(state="hidden")
    search.fill("")

    # Clear removes all projects and returns to onboarding.
    page.locator("#clear-imported-btn").click()
    page.locator("#import-dropzone").wait_for()
    assert rows.count() == 0

    # Native file picker import + second snapshot drag-and-drop for comparison.
    picker = page.locator('input[type="file"]').first
    picker.set_input_files(FIXTURES / "multi-project-snapshot.json")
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
    page.locator("#detail-next").click()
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROME_BIN"))
        for width, scheme in [(1360, "light"), (1280, "dark"), (768, "light"), (390, "dark"), (360, "light")]:
            exercise(browser, width, scheme, args.screenshots)
        browser.close()


if __name__ == "__main__":
    main()
