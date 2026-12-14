"""Chromium against a real loopback uvicorn application and a fresh SQLite DB."""

import json
import os
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import Browser, Page, expect, sync_playwright

from dbe.api import create_app


@contextmanager
def serve() -> Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level="error"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while (
                not server.started and thread.is_alive() and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            assert server.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(8)
            assert not thread.is_alive()


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as p:
        binary = os.getenv("DBE_CHROMIUM")
        chrome = p.chromium.launch(executable_path=binary, headless=True)
        try:
            yield chrome
        finally:
            chrome.close()


@pytest.fixture
def page(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Page]:
    monkeypatch.setenv("DBE_DATABASE", str(tmp_path / "ui.sqlite3"))
    monkeypatch.delenv("DBE_TOKENS", raising=False)
    monkeypatch.delenv("DBE_SIGNING_KEY", raising=False)
    monkeypatch.setenv("DBE_SEED", "1")
    monkeypatch.setenv("DBE_WORKER", "1")
    with serve() as address:
        page = browser.new_page(
            viewport={"width": 1366, "height": 900}, timezone_id="Asia/Shanghai"
        )
        errors = []
        page.on("pageerror", lambda ex: errors.append(str(ex)))
        page.set_default_timeout(8000)
        try:
            page.goto(address)
            expect(page.locator("h1")).to_have_text("评测概览")
            yield page
        finally:
            page.close()
            assert errors == []


def go(page: Page, route: str, title: str) -> None:
    if page.viewport_size and page.viewport_size["width"] <= 1060:
        page.locator('[data-act="menu"]').click()
    page.locator(f'nav a[href="#{route}"]').click()
    expect(page.locator("h1")).to_have_text(title)


def action(page: Page, name: str) -> None:
    page.locator(f'[data-act="{name}"]').first.click()


def submit(page: Page) -> None:
    page.locator("#popup button[type=submit]").click()
    expect(page.locator("#popup")).not_to_be_visible()


def test_experiments_and_audit(page: Page) -> None:
    expect(page.locator(".runs-table tbody tr")).to_have_count(4)
    go(page, "lab", "实验室")
    action(page, "acceptance")
    expect(page.locator("#screen")).to_contain_text("中间时点")
    expect(page.locator("#screen")).to_contain_text("09:23")
    expect(page.locator("#screen")).to_contain_text("切断变化输出")
    action(page, "compare")
    expect(page.locator("#screen")).to_contain_text("双方均未发现", timeout=20_000)
    page.locator("#detector").uncheck()
    action(page, "apply-lab")
    expect(page.locator("#message")).to_contain_text("已重建试卷")
    go(page, "quality", "基准质量")
    expect(page.locator("#screen")).to_contain_text("undetected")
    expect(page.locator("#screen")).to_contain_text("95% 配对区间")
    go(page, "audit", "发布与审计")
    action(page, "manifest")
    expect(page.locator("#popup")).to_contain_text("生成与预算配置")
    page.keyboard.press("Escape")
    action(page, "verify-chain")
    expect(page.locator("#message")).to_contain_text("审计链完整性校验通过")


def test_compose_publish_inspect_and_replay(page: Page) -> None:
    go(page, "studio", "场景工坊")
    action(page, "new-scene")
    page.locator("#new-title").fill("边界实验 <svg onload=alert('xss')>")
    submit(page)
    expect(page.locator("#screen")).to_contain_text("<svg onload=")
    assert page.locator("svg[onload]").count() == 0
    page.get_by_text("局部更正", exact=True).first.click()
    action(page, "compose")
    expect(page.locator("dd").filter(has_text="correction")).to_be_visible()
    action(page, "save-scene")
    expect(page.locator("#message")).to_contain_text("已保存场景")
    action(page, "validate")
    expect(page.locator("h1")).to_have_text("动态命题")
    action(page, "origin")
    expect(page.locator("h1")).to_have_text("环境时间线")
    expect(page.locator("#screen")).to_contain_text("独立参考")
    page.locator("#k-at").fill("2026-12-08T09:20")
    page.locator("#v-at").fill("2026-12-08T09:20")
    action(page, "query-view")
    expect(page.locator("#screen table")).to_contain_text("B")
    go(page, "tasks", "动态命题")
    action(page, "publish")
    expect(page.locator("h1")).to_have_text("发布与审计")
    action(page, "diff")
    expect(page.locator("#popup")).to_contain_text("added")
    page.keyboard.press("Escape")
    go(page, "run", "评测控制台")
    action(page, "launch")
    page.locator("#candidate").select_option("rule")
    submit(page)
    expect(page.locator("#judgment")).to_contain_text("逐字段判决", timeout=15_000)
    action(page, "replay")
    expect(page.locator("#screen")).to_contain_text("已重判")
    with page.expect_download() as info:
        action(page, "export-run")
    report = json.loads(info.value.path().read_text())
    assert report["candidate"] == "rule" and report["metrics"]["strict"] == 1
    action(page, "retry-row")
    submit(page)
    expect(page.locator("#judgment")).to_contain_text("逐字段判决")
    expect(page.locator('[data-act="row"]')).to_have_count(2)


def test_native_edit_and_candidate_failure(page: Page) -> None:
    go(page, "studio", "场景工坊")
    page.locator('[data-act="remove-event"][data-id="3"]').click()
    expect(page.locator('[data-act="edit-event"]')).to_have_count(6)
    action(page, "new-correction")
    page.locator("#obs-occurred_at").fill("2026-12-08T09:22")
    page.locator("#obs-text").fill("更正 location=露台")
    submit(page)
    expect(page.locator('[data-act="edit-event"]')).to_have_count(7)
    action(page, "validate")
    expect(page.locator("#screen")).to_contain_text("露台")
    action(page, "publish")
    expect(page.locator("h1")).to_have_text("发布与审计")
    go(page, "run", "评测控制台")
    action(page, "launch")
    page.locator("#candidate").select_option("miss_partial")
    page.locator("#popup summary").click()
    page.locator("#b-max_tokens").fill("8888")
    submit(page)
    expect(page.locator("#judgment")).to_contain_text("露台", timeout=15_000)
    expect(page.locator("#judgment")).to_contain_text("失败")


@pytest.mark.parametrize("width,height", [(390, 844), (820, 1180)])
def test_responsive_navigation(page: Page, width: int, height: int) -> None:
    page.set_viewport_size({"width": width, "height": height})
    for route, title in [
        ("studio", "场景工坊"),
        ("time", "环境时间线"),
        ("tasks", "动态命题"),
        ("run", "评测控制台"),
        ("lab", "实验室"),
        ("quality", "基准质量"),
        ("audit", "发布与审计"),
        ("home", "评测概览"),
    ]:
        go(page, route, title)
        assert page.evaluate("document.documentElement.scrollWidth") <= width, route


def test_viewer_authentication(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = secrets.token_hex(24)
    monkeypatch.setenv("DBE_DATABASE", str(tmp_path / "auth.sqlite3"))
    monkeypatch.setenv(
        "DBE_TOKENS", json.dumps({token: {"tenant": "public", "role": "viewer"}})
    )
    monkeypatch.setenv("DBE_SIGNING_KEY", secrets.token_hex(32))
    with serve() as url:
        page = browser.new_page()
        try:
            page.goto(url)
            page.locator("#token").fill(token)
            submit(page)
            expect(page.locator("#screen")).to_contain_text("只读权限")
            page.locator('nav a[href="#time"]').click()
            expect(page.locator("#screen")).to_contain_text("当前身份仅可查看汇总数据")
            assert "独立参考" not in page.locator("body").inner_text()
            assert token not in page.evaluate(
                "JSON.stringify([localStorage, sessionStorage])"
            )
        finally:
            page.close()


def test_review_rollback_and_withdrawal(page: Page) -> None:
    go(page, "tasks", "动态命题")
    action(page, "review")
    page.locator("#review-reason").fill("已对照原始更正记录和时间字段证据。")
    submit(page)
    expect(page.locator("#message")).to_contain_text("复核决定已记录")
    go(page, "lab", "实验室")
    page.locator("#strategy").select_option("fixed")
    action(page, "apply-lab")
    expect(page.locator("#message")).to_contain_text("已重建试卷")
    go(page, "tasks", "动态命题")
    action(page, "publish")
    expect(page.locator("h1")).to_have_text("发布与审计")
    action(page, "rollback")
    submit(page)
    expect(page.locator("#message")).to_contain_text("已更新发布状态")
    expect(page.locator("#screen")).to_contain_text("review.reviewed")
    action(page, "withdraw")
    submit(page)
    expect(page.locator("#screen")).to_contain_text("已撤回")
    action(page, "verify-chain")
    expect(page.locator("#message")).to_contain_text("审计链完整性校验通过")


def test_reserved_quota_validation_and_dispatch(page: Page) -> None:
    go(page, "lab", "实验室")
    page.locator("#strategy").select_option("reserved")
    page.locator("#quota").fill("5")
    action(page, "apply-lab")
    expect(page.locator("#message")).to_contain_text("至少需要 6 道题")
    page.locator("#quota").fill("6")
    action(page, "apply-lab")
    expect(page.locator("#message")).to_contain_text("6 / 6 题通过验证")
    page.locator("#quota").fill("7")
    action(page, "lab-run")
    page.locator("#candidate").select_option("rule")
    submit(page)
    expect(page.locator("#judgment")).to_contain_text("逐字段判决", timeout=15_000)
    with page.expect_download() as info:
        action(page, "export-run")
    rows = json.loads(info.value.path().read_text())["rows"]
    assert [r["at"][11:16] for r in rows if r["channel"] == "fixed"] == [
        "09:00",
        "09:10",
        "09:20",
        "09:25",
        "09:30",
        "09:35",
    ]
    assert [r["at"][11:16] for r in rows if r["channel"] == "dynamic"] == ["09:23"]
