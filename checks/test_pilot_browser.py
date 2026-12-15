"""Local merchant host using the real R3.1 runner and an isolated test identity."""

import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import Browser, Page, expect

from checks.test_browser import browser as browser
from dbe.local_pilot import create_app


@pytest.fixture
def portal(browser: Browser, tmp_path: Path) -> Iterator[Page]:
    app = create_app(str(tmp_path / "pilot.sqlite"), allow_local=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        page = browser.new_page(viewport={"width": 1366, "height": 980})
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            deadline = time.monotonic() + 15
            while (
                not server.started and thread.is_alive() and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            assert server.started
            page.goto(f"http://127.0.0.1:{sock.getsockname()[1]}/")
            expect(page.locator("h1")).to_contain_text("场景配置")
            yield page
        finally:
            page.close()
            server.should_exit = True
            thread.join(8)
            assert not thread.is_alive()
            assert not errors


def evidence(page: Page, label: str) -> None:
    if folder := os.getenv("DBE_PILOT_EVIDENCE"):
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=Path(folder) / (label + ".png"), full_page=True)


def switch(page, role):
    page.goto(page.url.rsplit("/", 1)[0] + "/")
    page.locator("select[name=role]").select_option(role)
    page.locator("button[type=submit]").click()


def test_pilot(portal: Page):
    page = portal
    page.set_default_timeout(10000)
    evidence(page, "pilot-entry")
    switch(page, "reviewer")
    expect(page.locator("#result")).to_contain_text("刷新参考")
    expect(page.locator("#result")).to_contain_text("45")
    expect(page.locator("#result")).to_contain_text("20")
    page.select_option("#count", "50")
    page.locator("#run").click()
    expect(page.locator("#result")).to_contain_text("2 份")
    page.locator("summary").first.click()
    evidence(page, "pilot-review")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.check("#late")
    page.locator("#run").click()
    expect(page.locator("#result")).to_contain_text("已拦截")
    expect(page.locator("#result")).not_to_contain_text("弹力带")
    evidence(page, "pilot-blocked")
    page.set_viewport_size({"width": 1366, "height": 980})
    switch(page, "operator")
    page.locator("#run").click()
    expect(page.locator("#request")).to_be_enabled()
    page.locator("#request").click()
    page.get_by_role("button", name="确认").click()
    expect(page.locator("#hint")).to_contain_text("等待独立审批")
    switch(page, "approver")
    page.locator("#approve").click()
    page.get_by_role("button", name="确认").click()
    expect(page.locator("#notice")).to_contain_text("本地生效")
    evidence(page, "pilot-merchant")
    page.set_viewport_size({"width": 390, "height": 844})
    switch(page, "consumer")
    with page.expect_response("**/api/r3/consume") as reply:
        page.click("#send")
    assert set(reply.value.json()) == {"message"}
    expect(page.locator("#message")).to_contain_text("20 分钟")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    evidence(page, "pilot-consumer")
    for v in ("base", "switch", "revoke", "expired"):
        page.select_option("#variant", v)
        page.click("#send")
        expect(page.locator("#message")).to_be_visible()
    switch(page, "operator")
    expect(page.locator("#live")).to_contain_text("任务修订5")
    evidence(page, "pilot-summary")
