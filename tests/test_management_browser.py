"""Optional offline UI test. Set CLV2_TEST_CHROMIUM to an installed Chromium executable."""

import os
from pathlib import Path

import pytest

BROWSER = os.getenv("CLV2_TEST_CHROMIUM")
pytestmark = pytest.mark.skipif(not BROWSER, reason="needs local Chromium and playwright; no auto-install")

BRIDGE = """<script>
const samples = ["A", "B"].map(id => ({
    user_id: id, umo: "test:FriendMessage:sample", sender_id: "用户", persona_id: "人格" + id,
    platform: "test", familiarity: 10, trust: 50, affinity: 0, round_sequence: 60, enabled: true,
    posture: "normal", relationship_stage: "acquaintance", effective_relationship_stage: "acquaintance",
    last_analysis_status: "applied", last_analysis_kind: "deep", last_analysis_round: 60, last_deep_round: 60,
    relationship_summary: "最近常来讨论同一个问题。", impression: "我愿意陪他多试几次",
    last_compiled_context: "<感受>我愿意陪他多试几次</感受>", last_context_injected: false, active_injection: false,
    updated_at: 23.5, profile_revision: id + ".1", analysis_enabled: true, rebuild_plan: {first: 37, last: 60, calls: 12, partial: true},
    last_change: {round:60, action:"correction", evidence_round:58, affinity:4, trust:2,
                  before:"reserved", after:"normal", has_summary:true},
}));
window.sent = [];
window.AstrBotPluginPage = {
    apiGet: async (route, data) => {
        if (route.endsWith("sessions")) return {sessions: samples};
        if (route.endsWith("state")) return samples.find(s => s.user_id === data.user_id);
        if (route.endsWith("health")) return {operation_mode: "observe", capture_enabled: true,
            relationship_presets:{friend:[70,75,45],stranger:[0,50,0]},
            silence_bridge:{enabled:false,managed:false,active:false,capture_enabled:true,plugin_installed:false}};
        return {messages:[
            {role:"user",completed_round:58,content:"<b>其实都是同一份报告</b>"},
            {role:"assistant",completed_round:58,content:"知道啦。"}
        ]};
    },
    apiPost: async (route, data) => {
        window.sent.push([route, data]);
        if(route.endsWith("enabled")) samples.forEach(item=>{item.enabled=data.enabled;});
        if (data.stage === "preview") return {ok: true, ...data, ticket: "proposal", state: {...samples[1], trust: 60}};
        return {ok: true, ...data};
    },
};
</script>"""


def test_confirmations_cannot_move_between_profiles():
    sync = pytest.importorskip("playwright.sync_api")
    markup = (Path(__file__).parents[1] / "pages/debug/index.html").read_text(encoding="utf-8")
    with sync.sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=BROWSER, headless=True)
        page = browser.new_page(offline=True)
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_content(markup.replace("</head>", BRIDGE + "</head>"))
        reset = page.locator("[data-action=reset]")
        reset.wait_for()
        assert "仅预览" in page.locator(".status-strip").inner_text()
        reset.click()
        assert "人格A" in page.locator("#approval").inner_text()
        page.locator("[data-user-id=B]").click()
        reset.click()
        assert page.evaluate("sent") == []
        assert "人格B" in page.locator("#approval").inner_text()
        page.locator("[data-view=management]").click()
        assert page.locator("#management-total").inner_text() == "1"
        page.locator("[data-view=profile]").click()
        assert not page.locator("#approval").is_visible()
        reset.click()
        page.locator("[data-approve]").click()
        page.wait_for_function("sent.length === 1")
        assert page.evaluate("sent[0]") == ["page/reset", {"user_id": "B", "profile_revision": "B.1"}]
        page.locator("[data-action=rebuild]").click()
        assert "12 次" in page.locator("#approval").inner_text()
        assert page.evaluate("sent.length") == 1
        page.locator("[data-approve]").click()
        page.get_by_text("用预览替换原档案").wait_for()
        assert "50 → 60" in page.locator("#approval").inner_text()
        assert page.evaluate("sent[1][1].stage") == "preview"
        page.locator("[data-approve]").click()
        assert page.evaluate("sent[2][1].ticket") == "proposal"
        assert not errors
        browser.close()


def test_change_attribution_and_responsive_layout():
    sync = pytest.importorskip("playwright.sync_api")
    markup = (Path(__file__).parents[1] / "pages/debug/index.html").read_text(encoding="utf-8")
    with sync.sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=BROWSER, headless=True)
        page = browser.new_page(offline=True)
        page.set_default_timeout(4000)
        page.set_content(markup.replace("</head>", BRIDGE + "</head>"))
        summary = page.locator(".change-summary")
        summary.wait_for()
        assert "澄清" in summary.inner_text() and "信任 +2" in summary.inner_text()
        assert "第 58 轮" in summary.inner_text()
        assert not summary.locator("blockquote").is_visible()
        summary.locator("summary").click()
        assert summary.locator("blockquote").inner_text() == "<b>其实都是同一份报告</b>"
        assert not summary.locator("blockquote b").count()
        page.evaluate("refresh({force:true})")
        assert summary.locator("blockquote").is_visible()
        page.evaluate("samples[0].last_change.evidence_round=59")
        page.evaluate("refresh({force:true})")
        assert not summary.locator("blockquote").count()
        assert "第 59 轮" in summary.inner_text()
        for width in (1280, 1024, 800, 761, 760, 390, 320):
            page.set_viewport_size({"width": width, "height": 880})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.locator(".narrative-block p").first.evaluate("el => el.clientWidth") >= 165
            page.locator("[data-view=management]").click()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.locator("[data-view=profile]").click()
            page.wait_for_function("!loading")
        assert page.evaluate("sent") == []
        browser.close()


def test_same_window_has_one_switch_and_persona_specific_confirmations():
    sync = pytest.importorskip("playwright.sync_api")
    markup = (Path(__file__).parents[1] / "pages/debug/index.html").read_text(encoding="utf-8")
    with sync.sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=BROWSER, headless=True)
        page = browser.new_page(offline=True, viewport={"width": 1440, "height": 900})
        page.set_default_timeout(4500)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_content(markup.replace("</head>", BRIDGE + "</head>"))
        page.wait_for_selector(".identity")
        assert page.locator("header").bounding_box()["height"] < 80
        assert page.locator(".projection").bounding_box()["x"] > page.locator(".hero-panel").bounding_box()["x"]
        page.locator("[data-jump=record]").click()
        assert page.locator(".record").evaluate("el => document.activeElement === el")
        page.locator("[data-jump=top]").click()
        page.locator("[data-jump=diagnostics]").click()
        assert page.locator(".diagnostics-shell").evaluate("el => el.open")
        page.locator("[data-view=management]").click()
        assert page.locator(".session-card").count() == 1
        assert page.locator("[data-management-toggle]").count() == 1
        assert page.locator(".persona-row").count() == 2
        page.locator("#management-search").fill("人格B")
        assert page.locator(".persona-row").count() == 2
        pick = page.locator("[data-relationship-preset=B][data-preset=friend]")
        pick.click()
        assert "信任 50 → 75" in page.locator(".preset-review").inner_text()
        assert page.evaluate("sent") == []
        page.keyboard.press("Escape")
        assert not page.locator("[data-apply-preset]").count()
        pick.click()
        page.locator("[data-view=profile]").click()
        page.locator("[data-view=management]").click()
        assert page.evaluate("sent") == [] and not page.locator("[data-apply-preset]").count()
        page.set_viewport_size({"width": 320, "height": 780})
        pick.click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("[data-apply-preset=B]").click()
        page.wait_for_function("sent.length === 1")
        assert page.evaluate("sent[0]") == ["page/preset", {"user_id": "B", "preset": "friend", "updated_at": 23.5}]
        page.locator("[data-management-toggle]").click()
        page.wait_for_function("sent.length === 2 && !pendingManagementToggles.size")
        assert page.evaluate("sent[1]") == ["page/enabled", {"user_id": "A", "enabled": False}]
        assert page.locator("#management-disabled").inner_text() == "1"
        assert page.locator("[data-management-toggle]").get_attribute("aria-checked") == "false"
        page.locator("[data-open-profile=B]").click()
        page.wait_for_function('displayed?.user_id === "B" && !loading')
        assert "已关闭" in page.locator(".status-strip").inner_text()
        assert not errors
        browser.close()
