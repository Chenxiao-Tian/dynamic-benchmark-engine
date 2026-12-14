"""Run explicitly with the browser suite. Automated forms are never human evidence."""

from pathlib import Path

from playwright.sync_api import Browser

from checks.test_browser import browser as browser
from checks.test_review import submit
from dbe import review


def test_offline_review(browser: Browser, tmp_path: Path):
    root = tmp_path / "panel"
    plan_sha = review.prepare(root)["plan_sha256"]
    page = browser.new_page(viewport={"width": 1240, "height": 850})
    page.set_default_timeout(8000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "request",
        lambda req: (
            errors.append(req.url) if req.url.startswith(("http:", "https:")) else None
        ),
    )
    path = Path(__file__).resolve().parents[1] / "engineering/review_form.html"
    try:
        page.goto(path.as_uri())
        page.locator("#upload").set_input_files(root / "A.json")
        page.locator("#work").wait_for()
        page.locator("#alias").fill("r1")
        page.locator("#kind").select_option("automated")
        page.locator("#independent").select_option("false")
        page.locator("#prior_exposure").select_option("true")
        page.locator("#seconds").fill("25")
        page.locator("#answers select").first.select_option("known")
        value = page.locator("#answers input:not([type=checkbox])").first
        value.fill("synthetic")
        page.locator("#answers input[type=checkbox]").first.check()
        page.locator("#next").click()
        page.locator("#prev").click()
        page.set_viewport_size({"width": 390, "height": 840})
        assert page.evaluate("document.body.scrollWidth <= window.innerWidth")
        with page.expect_download() as draft:
            page.locator("#draft").click()
        draft.value.save_as(root / "draft.json")
        page.reload()
        page.locator("#upload").set_input_files(root / "draft.json")
        page.locator("#work").wait_for()
        assert value.input_value() == "synthetic"
        page.reload()
        page.locator("#upload").set_input_files(submit(root / "A.json", "r1"))
        page.locator("#work").wait_for()
        with page.expect_download() as finished:
            page.locator("#finish").click()
        response = root / "response.json"
        finished.value.save_as(response)
        pair = review.compare(
            root / "plan.private.json",
            plan_sha,
            response,
            submit(root / "B.json", "r2"),
            tmp_path / "pair",
        )
        assert pair["disputes"] == 0
        assert not errors
    finally:
        page.close()
