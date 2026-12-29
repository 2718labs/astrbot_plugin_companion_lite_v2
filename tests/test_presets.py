import asyncio
from types import SimpleNamespace

import pytest

from astrbot_plugin_companion_lite_v2.core import web as web_mod
from astrbot_plugin_companion_lite_v2.core.models import ActiveIssue, DeepEvidence, apply_deep_evidence
from astrbot_plugin_companion_lite_v2.tests.test_main_modes import FakeContext, FakeEvent, main_impl


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.setattr(main_impl, "get_astrbot_data_path", lambda: str(tmp_path))
    return main_impl.CompanionLiteV2Plugin(FakeContext(), {"Basic_Settings": {"operation_mode": "active"}})


@pytest.mark.parametrize(
    "preset,stage,expression",
    [
        ("stranger", "stranger", "自然接话"),
        ("acquaintance", "acquaintance", "稍微松弛"),
        ("familiar", "familiar", "熟稔"),
        ("friend", "close", "明显更上心"),
    ],
)
def test_presets_reach_real_injection_and_continue_evolving(plugin, preset, stage, expression):
    async def run():
        await plugin.initialize()
        user_id = "test:FriendMessage:preset-user"
        await plugin._load_state(user_id)
        result = await plugin.webui.apply_preset(user_id, preset)
        assert result == {"ok": True, "user_id": user_id, "preset": preset}
        request = SimpleNamespace(prompt="你好", system_prompt="人格", extra_user_content_parts=None)
        await plugin.inject_companion_context(FakeEvent("preset-message", unified_msg_origin=user_id), request)
        state = await plugin._load_state(user_id)
        assert state.relationship_stage == stage
        assert state.last_context_injected
        assert expression in state.last_compiled_context
        assert "伴侣称谓" not in state.last_compiled_context or "不使用伴侣称谓" in state.last_compiled_context
        assert "搪塞" not in state.last_compiled_context
        before = state.familiarity
        apply_deep_evidence(state, DeepEvidence(familiarity_change="small", confidence="high"), 6)
        # The normal analysis path can still change a manually set starting point.
        assert state.familiarity > before
        await plugin.terminate()

    asyncio.run(run())


def test_preset_preserves_other_state_and_isolates_sessions(plugin):
    async def run():
        await plugin.initialize()
        user_id = "test:FriendMessage:preset-user"
        state = await plugin._load_state(user_id)
        state.posture = "guarded"
        state.active_issue = ActiveIssue(kind="boundary_violation", phase="noticed", summary="明确边界仍需尊重")
        state.round_sequence = 8
        state.last_deep_round = 6
        state.impression = "仍需观察"
        state.last_compiled_context = "上一轮实际内容"
        plugin._save_state(state)
        await plugin.webui.set_user_enabled(user_id, False)
        plugin.storage.bind_persona("test-persona", user_id)
        other = await plugin._load_state("test:FriendMessage:other-user")
        before = (await plugin._load_state(user_id)).to_dict()
        bond = plugin.storage.get_bond("test-persona")
        messages = plugin.storage.get_recent_messages(user_id)
        await plugin.webui.apply_preset(user_id, "friend")
        after = (await plugin._load_state(user_id)).to_dict()
        changed = {key for key in before if before[key] != after[key]}
        assert changed == {"familiarity", "trust", "affinity", "last_change"}
        change = after["last_change"]
        assert change["action"] == "preset" and change["evidence_round"] == 0
        assert change["affinity"] == after["affinity"] - before["affinity"]
        assert not plugin.storage.is_user_enabled(user_id)
        assert plugin.storage.get_bond("test-persona") == bond
        assert plugin.storage.get_recent_messages(user_id) == messages
        assert (await plugin._load_state(other.user_id)).to_dict() == other.to_dict()
        assert "拒绝" in plugin.context_builder.build(await plugin._load_state(user_id))
        await plugin.terminate()

    asyncio.run(run())


@pytest.mark.parametrize(
    "body,error",
    [
        ([], "invalid_request_body"),
        ({"preset": "friend"}, "user_id_required"),
        ({"user_id": "existing", "preset": []}, "invalid_preset"),
        ({"user_id": "existing", "preset": "unknown"}, "invalid_preset"),
        ({"user_id": "missing", "preset": "friend"}, "unknown_umo"),
    ],
)
def test_preset_api_rejects_bad_inputs_without_creating_state(plugin, monkeypatch, body, error):
    async def json_body(_default):
        return body

    monkeypatch.setattr(web_mod, "request", SimpleNamespace(json=json_body))
    monkeypatch.setattr(web_mod, "json_response", lambda value: value)

    async def run():
        await plugin.initialize()
        before = (await plugin._load_state("existing")).to_dict()
        assert (await plugin.webui.api_preset())["error"] == error
        assert not plugin.storage.has_state("missing")
        assert (await plugin._load_state("existing")).to_dict() == before
        await plugin.terminate()

    asyncio.run(run())


def test_preset_api_waits_for_analysis_and_saves_latest_state(plugin, monkeypatch):
    async def json_body(_default):
        return {"user_id": "existing", "preset": "familiar"}

    monkeypatch.setattr(web_mod, "request", SimpleNamespace(json=json_body))
    monkeypatch.setattr(web_mod, "json_response", lambda value: value)

    async def run():
        await plugin.initialize()
        await plugin._load_state("existing")
        async with plugin._analysis_lock("existing"):
            task = asyncio.create_task(plugin.webui.api_preset())
            await asyncio.sleep(0)
            assert not task.done()
            state = await plugin._load_state("existing")
            state.relationship_summary = "分析刚刚写入的内容"
            plugin._save_state(state)
        assert (await task)["ok"]
        state = await plugin._load_state("existing")
        assert state.relationship_summary == "分析刚刚写入的内容"
        assert state.familiarity == 45
        assert any(route[0].endswith("/preset") and route[2] == ["POST"] for route in plugin.context.routes)
        await plugin.terminate()

    asyncio.run(run())


def test_preset_rechecks_the_version_shown_before_commit(plugin):
    async def run():
        await plugin.initialize()
        uid = "test:FriendMessage:preset"
        state = await plugin._load_state(uid)
        _, earlier = plugin.storage.get_state_record(uid)
        state.trust += 20
        plugin._save_state(state)
        result = await plugin.webui.apply_preset(uid, "friend", expected_updated_at=earlier)
        assert not result["ok"] and result["error"] == "profile_changed"
        assert (await plugin._load_state(uid)).trust == 70
        _, latest = plugin.storage.get_state_record(uid)
        assert (await plugin.webui.apply_preset(uid, "friend", expected_updated_at=latest))["ok"]
        assert (await plugin._load_state(uid)).trust == 75
        await plugin.terminate()

    asyncio.run(run())
