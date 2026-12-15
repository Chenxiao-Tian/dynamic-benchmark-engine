"""Local merchant host using the real R3.1 runner and an isolated test identity."""

import json
import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import Browser, Page, expect

from checks.test_browser import browser as browser
from dbe.context_flow import simulate
from dbe.merchant_portal import merchant_router
from dbe.store import Store


@pytest.fixture
def portal(browser: Browser, tmp_path: Path) -> Iterator[Page]:
    app = FastAPI()
    db = Store(str(tmp_path / "merchant-ui.db"))
    db.migrate()

    def identity(request: Request) -> tuple[str, str, str]:
        role = request.headers.get("x-test-role", "operator")
        return "demo", role, role

    app.include_router(merchant_router(db, identity, simulate))
    app.mount(
        "/assets", StaticFiles(directory=Path(__file__).resolve().parents[1] / "web")
    )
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
            page.goto(f"http://127.0.0.1:{sock.getsockname()[1]}/merchant")
            expect(page.locator("#live")).to_contain_text("0 条任务")
            yield page
        finally:
            page.close()
            server.should_exit = True
            thread.join(8)
            assert not thread.is_alive()
            assert not errors


def evidence(page: Page, label: str) -> None:
    if folder := os.getenv("DBE_MERCHANT_EVIDENCE"):
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=Path(folder) / (label + ".png"), full_page=True)


def test_keyboard_approval_and_narrow_layout(portal: Page) -> None:
    page = portal
    expect(page.locator("#scene option")).to_have_count(5)
    evidence(page, "merchant-empty")
    page.locator('#fields input[value="equipment"]').focus()
    page.keyboard.press("Space")
    expect(page.locator("#capacity")).to_contain_text("7 / 8")
    page.locator("#run").focus()
    with page.expect_response("**/fitness/trial") as reply:
        page.keyboard.press("Enter")
    payload = reply.value.json()
    assert payload["control"]["n"] == 12
    assert payload["control"]["complete"] > payload["candidate"]["complete"]
    assert "弹力带" not in reply.value.text() and "reference" not in reply.value.text()
    if folder := os.getenv("DBE_MERCHANT_EVIDENCE"):
        (Path(folder) / "merchant-response.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
    expect(page.locator("#request")).to_be_focused()
    expect(page.locator("#report")).to_contain_text("移除 可用器材")
    evidence(page, "merchant-comparison")
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.evaluate("document.documentElement.scrollWidth") <= 375
    evidence(page, "merchant-mobile")
    page.locator("#request").click()
    page.keyboard.press("Escape")
    expect(page.locator("#confirm")).not_to_be_visible()
    page.locator("#request").click()
    page.get_by_role("button", name="确认").click()
    expect(page.locator("#hint")).to_contain_text("等待独立审批")
    page.set_extra_http_headers({"x-test-role": "approver"})
    page.reload()
    page.locator("#approve").click()
    page.get_by_role("button", name="确认").click()
    expect(page.locator("#notice")).to_contain_text("本地生效")
    for name in ["shopping", "breakfast", "ride", "meeting", "fitness"]:
        page.locator("#scene").select_option(name)
        expect(page.locator("#scene")).to_be_enabled()
        assert page.evaluate("document.documentElement.scrollWidth") <= 375


def test_timeouts_errors_and_retry(portal: Page) -> None:
    page = portal
    pattern = "**/fitness/trial"
    page.route(pattern, lambda route: route.fulfill(status=503, body="NO-RAW-ERROR"))
    page.locator("#run").click()
    expect(page.locator("#notice")).to_contain_text("服务暂时不可用")
    expect(page.locator("body")).not_to_contain_text("NO-RAW-ERROR")
    page.unroute(pattern)
    page.evaluate(
        "window.realTimeout=AbortSignal.timeout; AbortSignal.timeout=()=>AbortSignal.abort(new DOMException('expired','TimeoutError'))"
    )
    page.get_by_role("button", name="重试").click()
    expect(page.locator("#notice")).to_contain_text("请求超时")
    page.evaluate("AbortSignal.timeout=window.realTimeout")
    page.get_by_role("button", name="重试").click()
    expect(page.locator("#request")).to_be_visible()
    expect(page.locator("#version option")).to_have_count(2)
    page.set_extra_http_headers({"x-test-role": "consumer"})
    page.reload()
    expect(page.locator("#notice")).to_contain_text("无权操作")
    expect(page.locator("#content")).to_be_empty()
