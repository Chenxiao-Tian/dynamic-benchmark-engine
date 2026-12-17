"""Explicit Playwright integration checks for the R3.4 reviewer console."""

import json
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import Browser, BrowserContext, Page, expect

from checks.test_browser import browser as browser
from dbe.r34_service import create_app
from probes.r34_examples import cases


@pytest.fixture
def console(
    browser: Browser,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Iterator[tuple[BrowserContext, str, str]]:
    """One temporary service per test, on a port reserved by the OS."""
    token = secrets.token_hex(24) if getattr(request, "param", False) else ""
    monkeypatch.setenv("R34_DATABASE", str(tmp_path / "console.sqlite3"))
    monkeypatch.setenv("R34_SIGNING_KEY", secrets.token_hex(32))
    monkeypatch.setenv("DBE_RPM", "600")
    monkeypatch.delenv("DBE_TOKENS", raising=False)
    if token:
        monkeypatch.setenv(
            "DBE_TOKENS", json.dumps({token: {"tenant": "ui", "role": "reviewer"}})
        )
    with socket.socket() as sock, browser.new_context() as context:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(), proxy_headers=False, log_level="error", ws="none"
            )
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        context.set_default_timeout(8000)
        errors: list[str] = []
        context.on(
            "page",
            lambda page: page.on("pageerror", lambda exc: errors.append(str(exc))),
        )
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while (
                not server.started and thread.is_alive() and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            assert server.started
            yield context, f"http://127.0.0.1:{sock.getsockname()[1]}/r34", token
        finally:
            server.should_exit = True
            thread.join(8)
            assert not thread.is_alive()
            assert not errors


def test_examples_and_review(console):
    context, url, _ = console
    page = context.new_page()
    page.goto(url)
    stories = cases()
    expect(page.locator("#scenarios button")).to_have_count(len(stories))
    for story in stories:
        page.locator("#scenarios button").filter(has_text=story["title"]).click()
        page.click("#create")
        total = len(story["steps"])
        for index, step in enumerate(story["steps"]):
            if index:
                page.click("#advance")
            expect(page.locator("#progress")).to_contain_text(f"{index + 1} / {total}")
            expect(page.locator("#headline")).to_contain_text(step["event"])
            for width in (1280, 390, 320):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.evaluate("document.documentElement.scrollWidth") <= width
            if step["status"] == "ready":
                page.click("#evaluate")
                expect(page.locator("#pending")).to_have_text("待复核")
                if index:
                    page.click("#verify")
                    expect(page.locator("#pending")).to_have_text("已复核")
            else:
                expect(page.locator("#evaluate")).to_be_disabled()
                if story["id"] == "gallery" and index == 1:
                    expect(page.locator("#pending")).to_have_text("已失效")
                    expect(page.locator("#verify")).to_be_hidden()
        page.reload()
        expect(page.locator("#progress")).to_contain_text(f"{total} / {total}")
        expect(page.locator("#headline")).to_contain_text(story["steps"][-1]["event"])
        expect(page.locator("#advance")).to_be_disabled()


@pytest.mark.parametrize("console", [True], indirect=True, ids=["authenticated"])
def test_stale_tab_and_reauthentication(console):
    context, url, token = console

    def sign_in(page: Page):
        expect(page.locator("#credentials")).to_be_visible()
        expect(page.locator("#token")).to_have_value("")
        page.fill("#token", token)
        page.click("#connect")
        expect(page.locator("#create")).to_be_enabled()
        expect(page.locator("#token")).to_have_value("")
        assert page.evaluate("localStorage.length + sessionStorage.length") == 0
        assert token not in page.content() and token not in page.url

    a, b = context.new_page(), context.new_page()
    a.goto(url)
    sign_in(a)
    a.locator('#scenarios [data-id="gallery"]').click()
    a.click("#create")
    expect(a.locator("#progress")).to_contain_text("1 / 6")
    b.goto(a.url)
    sign_in(b)
    expect(b.locator("#progress")).to_contain_text("1 / 6")
    a.click("#advance")
    expect(a.locator("#progress")).to_contain_text("2 / 6")
    with b.expect_response("**/queue-demo") as reply:
        b.click("#evaluate")
    assert reply.value.status == 409
    expect(b.locator("#progress")).to_contain_text("2 / 6")
    expect(b.locator("#message")).to_contain_text("操作未生效")
    a.reload()
    sign_in(a)
    expect(a.locator("#progress")).to_contain_text("2 / 6")
    a.click("#access")
    a.click("#clear")
    expect(a.locator("#workspace")).to_be_hidden()
    expect(a.locator("#credentials")).to_be_visible()
