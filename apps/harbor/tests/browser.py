"""Exercise the shipped file:// application in an isolated, offline browser."""

import argparse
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

    # Sample and imported records must never appear together.
    picker = page.locator('input[type="file"]').first
    picker.set_input_files(APP / "examples/multi-project-snapshot.json")
    page.wait_for_function("""() => ['alpha','beta'].every(id => document.body.innerText.includes(id))
        && !document.body.innerText.includes('free-catalog-kv')""")
    check_viewport(page, width)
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
