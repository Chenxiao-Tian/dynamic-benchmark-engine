"""Capture the actual local app after fresh synthetic seeding, without uploading data."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from checks.test_browser import serve


def capture(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with (
        TemporaryDirectory() as tmp,
        patch.dict(
            os.environ,
            DBE_DATABASE=str(Path(tmp) / "ui.db"),
            DBE_SEED="1",
            DBE_TOKENS="",
            DBE_WORKER="1",
        ),
    ):
        with serve() as url, sync_playwright() as p:
            b = p.chromium.launch(executable_path=os.getenv("DBE_CHROMIUM"))
            page = b.new_page(
                viewport={"width": 1440, "height": 1000}, timezone_id="Asia/Shanghai"
            )
            page.goto(url)
            expect(page.locator("h1")).to_have_text("评测概览")
            page.screenshot(path=out / "overview.png", full_page=True)
            for view in ("studio", "tasks", "run", "quality", "lab"):
                page.locator(f'a[href="#{view}"]').first.click()
                if view == "lab":
                    with page.expect_response("**/experiments/acceptance") as result:
                        page.locator('[data-act="acceptance"]').first.click()
                    assert result.value.ok
                    expect(page.get_by_text("09:23", exact=False).first).to_be_visible()
                page.wait_for_timeout(300)
                page.screenshot(path=out / (view + ".png"), full_page=True)
            page.goto(url + "/#home")
            page.set_viewport_size({"width": 390, "height": 844})
            expect(page.locator("h1")).to_have_text("评测概览")
            page.screenshot(path=out / "mobile.png", full_page=True)
            b.close()


if __name__ == "__main__":
    capture(Path("evidence/screens"))
