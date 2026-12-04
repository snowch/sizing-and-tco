#!/usr/bin/env python3
"""Browser regression for the existing Offline action on a served production build.

Install requirements-review.txt and serve the injected site (build-offline.py).
This check requires network access to the pinned Python runtime for the first save.
"""

import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def check(base, chromium, out):
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=chromium, headless=True)
        context = browser.new_context(has_touch=True, reduced_motion="reduce")
        page = context.new_page()
        page.goto(base + "capacity.html")
        button = page.get_by_role("button", name="Offline", exact=True)
        status = page.locator("#offline-status")

        def state(value):
            expect(button).to_have_attribute("data-state", value, timeout=120_000)
            expect(button).to_have_text("Offline")
            expect(status).to_have_attribute("role", "status")

        def screenshot(name):
            page.locator("header.top").screenshot(path=out / f"header-{name}.png")

        state("neutral")
        # Wait for actual course installation before disconnecting.
        page.evaluate("navigator.serviceWorker.ready")
        page.wait_for_function("navigator.serviceWorker.controller !== null")
        for width in (320, 360, 390, 768, 1440):
            for theme in ("light", "dark"):
                page.set_viewport_size({"width": width, "height": 960})
                page.emulate_media(color_scheme=theme)
                state("neutral")
                bounds = button.bounding_box()
                assert bounds["width"] >= 48 and bounds["height"] >= 48, bounds
                assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width, bounds
                assert page.locator("header.top").evaluate(
                    """h=>[...h.querySelectorAll('button:not([hidden]), .brand')].every(b=>{
                        const r=b.getBoundingClientRect(),hRect=h.getBoundingClientRect();
                        return r.width===0 || (r.left>=hRect.left && r.right<=hRect.right
                          && r.top>=hRect.top && r.bottom<=hRect.bottom);
                    })"""
                ), (width, theme)
                screenshot(f"{width}-{theme}")

        context.set_offline(True)
        button.focus()
        page.keyboard.press("Enter")
        state("unavailable")
        expect(page.locator("#offline-feedback")).to_be_visible()
        screenshot("runtime-unavailable")
        context.set_offline(False)
        button.tap()
        state("busy")
        assert (
            button.locator(".offline-badge svg").evaluate(
                "element=>getComputedStyle(element).animationName"
            )
            == "none"
        )
        screenshot("saving")
        state("ready")
        screenshot("saved")
        context.set_offline(True)
        offline = context.new_page()
        offline.goto(base + "capacity.html")
        expect(offline.locator("#offline")).to_have_attribute("data-state", "ready")
        # Execute the authentic exercise while disconnected, not a mocked badge. An
        # unsolved exercise may fail its grader; that is not a lost offline runtime.
        offline.locator(".check-here").first.click()
        expect(offline.locator(".verdicts").first.locator(".all")).to_be_visible(timeout=120_000)
        expect(offline.locator("#offline")).to_have_attribute("data-state", "ready")
        offline.screenshot(path=out / "actual-offline-exercise.png", full_page=True)
        offline.close()
        context.set_offline(False)
        page.on("dialog", lambda dialog: dialog.accept())
        button.click()
        state("neutral")
        screenshot("removed")
        context.close()
        browser.close()
    print(
        "PASS real Offline failure, save, disconnected Python grader, removal, and responsive themes"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="URL of the built site")
    parser.add_argument("--chromium", default=None, help="Optional Chromium executable path")
    parser.add_argument("--out", type=Path, default=Path("_build/offline-browser"))
    arguments = parser.parse_args()
    check(arguments.base.rstrip("/") + "/", arguments.chromium, arguments.out)
