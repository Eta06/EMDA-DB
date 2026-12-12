"""Exercise the shipped file:// application in an isolated, offline browser."""

import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

APP = Path(__file__).resolve().parents[1]


def check_viewport(page, width):
    assert page.evaluate("document.documentElement.scrollWidth") <= width, (
        f"Horizontal overflow at {width}px"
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
    page.wait_for_function("document.body.innerText.includes('free-catalog-kv')")
    page.evaluate("document.fonts.ready")
    check_viewport(page, width)
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
        page.wait_for_timeout(700)
        page.screenshot(path=screenshots / f"harbor-{scheme}-{width}.png", full_page=True)

    rows = page.locator("[data-project-id]")
    assert rows.count() == 5 and rows.first.get_attribute("data-project-id") == "free-catalog-kv"
    assert rows.locator(".project-art").count() == 5
    assert page.locator(".coast").is_visible()
    if width <= 400:
        assert page.locator(".coast").evaluate("el => !el.getAnimations({subtree:true}).length")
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
    for label in ("Dark", "Light", "System"):
        page.locator("#appearance").click()
        page.get_by_role("menuitemradio", name=label).click()
        target = scheme if label == "System" else label.lower()
        page.wait_for_function("mode => document.documentElement.dataset.theme === mode", arg=target)

    # Reopening the same record in a shorter list must reset its position.
    search.fill("free-catalog")
    rows.first.click()
    sheet.wait_for()
    assert page.locator("#detail-previous").is_disabled()
    assert page.locator("#detail-next").is_disabled()
    page.keyboard.press("Escape")
    sheet.wait_for(state="hidden")
    search.fill("")

    # Sample and imported records must never appear together.
    picker = page.locator('input[type="file"]').first
    picker.set_input_files(APP / "examples/multi-project-snapshot.json")
    page.wait_for_function("""() => ['alpha','beta'].every(id => document.body.innerText.includes(id))
        && !document.body.innerText.includes('free-catalog-kv')""")
    check_viewport(page, width)
    updated = json.loads((APP / "examples/multi-project-snapshot.json").read_text())
    alpha = updated["projects"][0]
    alpha["captured_at"] = "2026-12-13T00:00:00Z"
    alpha["usage"]["data"]["records_file_bytes"] += 16 << 20
    alpha["usage"]["data"]["records_allocated_bytes"] += 16 << 20
    alpha["usage"]["worker"]["peak_resident_bytes"] -= 12 << 20
    picker.set_input_files({
        "name": "today.json",
        "mimeType": "application/json",
        "buffer": json.dumps(updated).encode(),
    })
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
    page.locator("#clear-imported-btn").click()
    page.locator("#empty-import-btn").wait_for()
    assert rows.count() == 0
    page.locator(".empty-art").wait_for()
    if screenshots:
        page.wait_for_timeout(500)
        page.screenshot(path=screenshots / f"empty-{scheme}-{width}.png", full_page=True)
    picker.set_input_files(APP / "examples/multi-project-snapshot.json")
    page.locator('[data-project-id="alpha"]').wait_for()
    assert page.locator(".has-comparison").count() == 0
    page.reload()
    page.wait_for_function("document.body.innerText.includes('free-catalog-kv')")
    assert "alpha" not in page.locator("body").inner_text()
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
