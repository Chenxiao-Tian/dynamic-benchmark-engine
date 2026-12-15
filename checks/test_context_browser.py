"""Loopback Chromium with a real seeded DBE server and synthetic requests only."""

import json
import secrets
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, expect

from checks.test_browser import browser as browser
from checks.test_browser import go, serve, submit
from checks.test_browser import page as page


def enter(page: Page) -> dict[str, Any]:
    with page.expect_response("**/api/v1/context/demo") as response:
        go(page, "context", "Context 选卷")
    assert response.value.ok
    result = response.value.json()
    expect(page.locator(".ctx-trace")).to_contain_text(result["decision_id"])
    return result


def preset(page: Page, selector: str, key: str) -> dict[str, Any]:
    with page.expect_response("**/api/v1/context/demo") as response:
        page.locator("#ctx-" + selector).select_option(key)
    assert response.value.ok
    result = response.value.json()
    assert result[selector] == key
    expect(page.locator(".ctx-trace")).to_contain_text(result["decision_id"])
    return result


def phase(page: Page, name: str) -> None:
    page.locator(f'.ctx-switch [data-id="{name}"]').click()


def test_two_rounds_recheck_and_minimal_delivery(page: Page) -> None:
    result = enter(page)
    assert result["status"] == "ready"
    expect(page.locator("#scene")).to_have_count(0)
    expect(page.locator("#ctx-scene option")).to_have_count(5)
    expect(page.locator("#ctx-variant option")).to_have_count(6)
    expect(page.locator("#ctx-compare option")).to_have_count(49)
    expect(page.locator("#ctx-delivery dt")).to_have_text(
        [result["labels"][key] for key in result["delivery"]]
    )
    expect(page.locator("#ctx-delivery dd")).to_have_text(
        [v + (" 分钟" if k == "minutes" else "") for k, v in result["delivery"].items()]
    )
    expect(page.locator(".ctx-change")).to_contain_text("45 分钟")
    expect(page.locator(".ctx-answer")).to_contain_text("20 分钟")
    for key in ("papers", "packages"):
        phase(page, key)
        pool = result[key]
        winner = next(item for item in pool if item["selected"])
        alternate = next(item for item in reversed(pool) if not item["eligible"])
        page.locator("#ctx-compare").select_option(alternate["id"])
        expect(page.locator(".ctx-winner")).to_contain_text(winner["id"])
        expect(page.locator(".ctx-winner")).to_contain_text(winner["reason"])
        expect(page.locator(".ctx-candidate").last).to_contain_text(alternate["reason"])
    phase(page, "facts")
    expect(page.locator(".ctx-fact").first).to_contain_text("45")
    expect(page.locator(".ctx-fact").first).to_contain_text("20")
    page.locator("#ctx-revoke").check()
    expect(page.locator("#ctx-delivery")).to_have_count(0)
    expect(page.locator("#ctx-review")).to_have_count(0)
    page.get_by_role("button", name="重新评测").click()
    expect(page.locator("#ctx-preview")).to_contain_text("已拦截")
    expect(page.locator("#ctx-delivery")).to_have_count(0)
    page.locator('[data-act="ctx-restore"]').click()
    expect(page.locator("#ctx-delivery")).to_be_visible()


def test_context_edit_recovery_and_task_change(page: Page) -> None:
    enter(page)
    brief = page.locator("#ctx-brief")
    rerun = page.get_by_role("button", name="重新评测")
    text = "今天在家练力量，必须全程安静，也别安排需要搭档的动作。有弹力带可用，能用上最好。"
    brief.fill(text)
    page.locator("#ctx-count").fill("1")
    rerun.click()
    expect(page.locator(".ctx-winner")).to_contain_text("参与人数")
    expect(page.locator(".ctx-winner")).not_to_contain_text("可用器材")
    expect(page.locator("#ctx-compare")).to_have_count(0)
    page.route("**/api/v1/context/demo", lambda route: route.fulfill(status=503))
    rerun.click()
    expect(page.locator("#ctx-preview")).to_contain_text("HTTP 503")
    expect(brief).to_have_value(text)
    expect(page.locator("#ctx-delivery")).to_have_count(0)
    page.unroute("**/api/v1/context/demo")
    brief.fill("请替我安排一下")
    rerun.click()
    expect(page.locator("#ctx-preview")).to_contain_text("待澄清")
    expect(page.locator("#ctx-delivery")).to_have_count(0)
    preset(page, "variant", "switch")
    expect(page.locator(".ctx-delta")).to_contain_text("新增必需项")


def test_mobile_context_catalog_and_empty_states(page: Page) -> None:
    page.set_viewport_size({"width": 375, "height": 812})
    enter(page)
    for scene in ["ride", "meeting", "shopping", "breakfast", "fitness"]:
        result = preset(page, "scene", scene)
        assert result["status"] == "ready"
        expect(page.locator("#ctx-delivery")).to_be_visible()
        for step in ("facts", "papers", "packages"):
            phase(page, step)
            assert page.evaluate("document.documentElement.scrollWidth") <= 375
    for variant in ["revoke", "expired", "noise"]:
        result = preset(page, "variant", variant)
        assert result["status"] != "ready"
        expect(page.locator("#ctx-delivery")).to_have_count(0)
        expect(page.locator("#ctx-review")).to_contain_text(result["trigger"]["reason"])
        for step in ("papers", "packages"):
            phase(page, step)
            expect(page.locator(".ctx-winner")).to_have_count(0)


def test_context_hidden_from_viewer(
    browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = secrets.token_hex(24)
    monkeypatch.setenv("DBE_DATABASE", str(tmp_path / "viewer.sqlite3"))
    monkeypatch.setenv(
        "DBE_TOKENS", json.dumps({token: {"tenant": "read", "role": "viewer"}})
    )
    monkeypatch.setenv("DBE_SIGNING_KEY", secrets.token_hex(32))
    with serve() as url:
        page = browser.new_page()
        hits = []

        def record(request: Any) -> None:
            if "/api/v1/context/" in request.url:
                hits.append(request.url)

        page.on("request", record)
        try:
            page.goto(url)
            page.locator("#token").fill(token)
            submit(page)
            expect(page.locator("h1")).to_have_text("评测概览")
            expect(page.locator('nav a[href="#context"]')).to_have_count(0)
            page.goto(url + "/#context")
            expect(page.locator("#screen")).to_contain_text("仅可查看汇总数据")
            expect(page.locator("#ctx-input")).to_have_count(0)
            assert hits == []
        finally:
            page.close()


def test_instant_trigger_keeps_an_unused_slot_for_revocation(page: Page) -> None:
    go(page, "lab", "实验室")
    page.locator("#strategy").select_option("responsive")
    page.locator("#quota").fill("5")
    page.locator('[data-act="apply-lab"]').click()
    expect(page.locator("#message")).to_contain_text("至少需要 6 道题")
    page.locator("#quota").fill("7")
    page.locator('[data-act="apply-lab"]').click()
    expect(page.locator("#message")).to_contain_text("6 / 6 题通过验证")
    go(page, "tasks", "动态命题")
    expect(page.locator("#screen")).to_contain_text("为撤权检查保留额度")


def test_disconnected_synthetic_replay(browser: Browser, tmp_path: Path) -> None:
    from probes.context_showcase import SCENES, VARIANTS, inert_json, render

    sentinel = "</script><b>合成测试</b>"
    assert "<" not in inert_json(sentinel)
    assert json.loads(inert_json(sentinel)) == sentinel
    path = tmp_path / "replay.html"
    path.write_text(render(), encoding="utf-8")
    page = browser.new_page(viewport={"width": 375, "height": 812})
    requests: list[str] = []
    errors: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.context.set_offline(True)
    try:
        page.goto(path.as_uri())
        expect(page.locator("header")).to_contain_text("只读 · 离线合成回放")
        expect(page.locator("textarea, form, a, script[src]")).to_have_count(0)
        samples = json.loads(page.locator("#records").inner_text())["samples"]
        assert len(samples) == 60
        for scene in SCENES:
            page.locator("#ctx-scene").select_option(scene)
            for variant in VARIANTS:
                page.locator("#ctx-variant").select_option(variant)
                for late in (False, True):
                    page.locator("#ctx-revoke").set_checked(late)
                    result = samples[f"{scene}/{variant}/{int(late)}"]
                    expect(page.locator(".ctx-trace")).to_contain_text(
                        result["decision_id"]
                    )
                    expect(page.locator("#ctx-delivery")).to_have_count(
                        int(result["status"] == "ready")
                    )
                    if late:
                        assert not result["delivery"]
                    assert page.evaluate("document.documentElement.scrollWidth") <= 375
        page.locator('[data-act="restore"]').click()
        for step in ("papers", "packages"):
            phase(page, step)
            options = page.locator("#ctx-compare option")
            last_id = options.last.get_attribute("value")
            assert last_id
            page.locator("#ctx-compare").select_option(last_id)
            expect(page.locator(".ctx-candidate").last).to_contain_text(last_id)
        assert errors == []
        assert requests == [path.as_uri()]
    finally:
        page.close()


def test_context_manual_roles_and_recovery(page: Page) -> None:
    enter(page)
    original = page.locator("#ctx-brief").input_value()
    page.locator("#ctx-manual summary").click()
    roles = page.locator("#ctx-manual select")
    expect(roles).to_have_count(8)
    button = page.get_by_role("button", name="按确认条件重测")
    for k in ("minutes", "equipment", "place"):
        page.locator(f'#ctx-manual select[name="{k}"]').select_option("ignore")
    expect(page.locator("#ctx-delivery")).to_have_count(0)
    button.click()
    expect(page.locator("#ctx-preview")).to_contain_text("至少选择一项必需条件")
    for k in ("place", "noise", "partner"):
        page.locator(f'#ctx-manual select[name="{k}"]').select_option("required")
    with page.expect_response("**/api/v1/context/demo") as response:
        button.click()
    body = response.value.request.post_data_json
    assert body["brief"] == "" and body["confirmed"]["noise"] == "required"
    assert response.value.json()["interpretation"] == "confirmed"
    expect(page.locator("#ctx-manual-mode")).to_contain_text("按人工确认条件评测")
    expect(page.locator("#ctx-delivery")).to_contain_text("单人")
    expect(page.locator("#ctx-brief")).to_have_value(original)
    page.locator("#ctx-revoke").check()
    expect(page.locator("#ctx-delivery")).to_have_count(0)
    button.click()
    expect(page.locator("#ctx-preview")).to_contain_text("已拦截")
    page.locator("#ctx-revoke").uncheck()
    page.locator("#ctx-auto").click()
    expect(page.locator("#ctx-manual-mode")).to_contain_text("按原文自动识别")
    expect(page.locator("#ctx-delivery")).to_contain_text("20 分钟")
    page.locator("#ctx-manual summary").click()
    page.locator('#ctx-manual select[name="partner"]').select_option("required")
    preset(page, "scene", "ride")
    expect(page.locator('#ctx-manual select[name="partner"]')).to_have_count(0)
    expect(page.locator("#ctx-manual-mode")).to_contain_text("按原文自动识别")
