"""Synthetic host sessions only: no actual model, account or running bot."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_companion_lite_v2.core import persona
from astrbot_plugin_companion_lite_v2.core.models import RelationshipState
from astrbot_plugin_companion_lite_v2.tests.test_main_modes import FakeContext, FakeEvent, main_impl

UMO = "test:FriendMessage:sample"


class EffectiveContext(FakeContext):
    def __init__(self):
        super().__init__()
        self.selected = "B"
        self.persona_manager = NS(resolve_selected_persona=self.select)
        self.conversation_manager = NS(
            get_curr_conversation_id=AsyncMock(return_value="old"),
            get_conversation=AsyncMock(return_value=NS(persona_id="A")),
        )

    async def select(self, *, umo, platform_name):
        if self.selected == "error":
            raise RuntimeError("not ready")
        if self.selected == "web":
            assert platform_name == "webchat"
            return "_chatui_default_", None, True
        if self.selected in {"[%None]", "unknown"}:
            return self.selected, None, False
        return self.selected, {"name": self.selected, "prompt": "role-" + self.selected}, False


def make(tmp_path, monkeypatch, **cfg):
    monkeypatch.setattr(main_impl, "get_astrbot_data_path", lambda: str(tmp_path))
    monkeypatch.setattr(persona, "sp", NS(get_async=AsyncMock(return_value={"persona_id": "A"})))
    return main_impl.CompanionLiteV2Plugin(EffectiveContext(), {"operation_mode": "active", **cfg})


async def request(plugin, key="m", text="你好"):
    event = FakeEvent(key, unified_msg_origin=UMO)
    event.get_message_str = lambda: text
    req = NS(system_prompt="not a persona; unrelated runtime instructions", prompt=text)
    await plugin.inject_companion_context(event, req)
    return event, req


def test_effective_persona_owns_profile_messages_and_bond(tmp_path, monkeypatch):
    pl = make(tmp_path, monkeypatch)
    pl.storage.bind_persona("A", UMO)
    pl._save_state(RelationshipState(UMO, affinity=45, impression="仅属于甲"))

    async def run():
        await pl.initialize()
        event, req = await request(pl)
        assert "正式亲密" not in req.prompt and "仅属于甲" not in req.prompt
        other = pl.storage.profile_for(UMO, "B")
        assert other and other != UMO
        assert pl._persona_by_user[other] == "role-B"
        pl.context.selected = "A"
        await pl.capture_llm_response(event, NS(completion_text="B answer"))
        assert pl.storage.get_max_completed_round(other) == 1
        assert not pl.storage.get_recent_messages(UMO)
        event_a, a = await request(pl, "a")
        assert "仅属于甲" in a.prompt and "正式" in a.prompt
        assert (await pl.persona.for_profile(other)).persona_id == "B"
        await pl.webui.set_user_enabled(other, False)
        assert not pl.storage.is_user_enabled(UMO)
        assert not pl.storage.get_pending_interaction(pl._interaction_key(event_a, UMO))
        await pl.webui.reset_user(other)
        assert pl.storage.get_bond("A")
        assert not pl.storage.is_user_enabled(other)
        await pl.terminate()

    asyncio.run(run())


@pytest.mark.parametrize("selected", ["[%None]", "unknown", "error"])
def test_do_not_guess_default_or_use_old_bond_on_failure(tmp_path, monkeypatch, selected):
    pl = make(tmp_path, monkeypatch)
    pl.context.selected = selected
    pl.storage.bind_persona("A", UMO)

    async def run():
        await pl.initialize()
        _, req = await request(pl)
        assert req.prompt == "你好"
        assert not pl.storage.list_states()
        assert not (await pl.persona.resolve_persona_id(UMO)).persona_id
        await pl.terminate()

    asyncio.run(run())


def test_webchat_is_not_ordinary_default(tmp_path, monkeypatch):
    pl = make(tmp_path, monkeypatch)
    pl.context.selected = "web"
    found = asyncio.run(pl.persona.resolve_persona_id(UMO, "webchat"))
    assert found.persona_id == "_chatui_default_"
    pl.storage.close()


def test_capture_switch_blocks_model_even_for_precheck_and_backfill(tmp_path, monkeypatch):
    pl = make(tmp_path, monkeypatch, enable_message_capture=False)
    pl._save_state(RelationshipState(UMO, round_sequence=6))
    pl.reflection.analyze_severe = AsyncMock()
    pl.reflection_service.enqueue = lambda *_: pytest.fail("capture disabled")

    async def run():
        await pl.initialize()
        await request(pl, text="你必须服从")
        pl.reflection.analyze_severe.assert_not_awaited()
        assert not await pl.reflection_service.perform(UMO, 6, "deep")
        assert not (await pl.webui.rebuild_profile(UMO))[0]
        assert pl.storage.get_message_revision(UMO) == (0, 0)
        await pl.terminate()

    asyncio.run(run())


def test_configured_provider_never_falls_back(tmp_path, monkeypatch):
    pl = make(tmp_path, monkeypatch)
    default = NS(text_chat=AsyncMock(return_value=NS(completion_text="{}")))
    pl.context.get_using_provider = lambda _: default
    result = asyncio.run(pl._llm_generate(prompt="demo", provider_id="missing"))
    assert result.error == "configured_provider_unavailable"
    default.text_chat.assert_not_awaited()
    pl.storage.close()


def test_upgrade_does_not_fan_out_legacy_state(tmp_path, monkeypatch):
    pl = make(tmp_path, monkeypatch)
    pl._save_state(RelationshipState(UMO, familiarity=85, impression="归属未核实", round_sequence=6))
    pl.reflection_service.enqueue = lambda *_: pytest.fail("unassigned legacy profile")

    async def run():
        await pl.initialize()
        _, req = await request(pl)
        assert "归属未核实" not in req.prompt
        assert (await pl._load_state(UMO)).impression == "归属未核实"
        assert pl.storage.profile_for(UMO, "B") != UMO
        assert not (await pl.webui.rebuild_profile(UMO))[0]
        assert pl.storage.claim_legacy(UMO, "A")
        assert not pl.storage.claim_legacy(UMO, "B")
        assert pl.storage.profile_for(UMO, "A") == UMO
        await pl.terminate()

    asyncio.run(run())


def test_claim_needs_same_persona_confirmation_and_survives_reload(tmp_path, monkeypatch):
    plugin = make(tmp_path, monkeypatch)
    plugin._save_state(RelationshipState(UMO, impression="延续过去的态度"))
    event = FakeEvent("claim", unified_msg_origin=UMO)
    event.plain_result = lambda value: value

    async def send(*args):
        return "".join([msg async for msg in plugin.cmd_claim(event, *args)])

    async def run():
        await plugin.initialize()
        assert "确认" in await send()
        plugin.context.selected = "A"
        assert "重新" in await send("确认")
        assert not plugin.storage.profile_owner(UMO)[1]
        assert "确认" in await send()
        assert "已接续" in await send("确认")
        await plugin.terminate()

        next_plugin = make(tmp_path, monkeypatch)
        await next_plugin.initialize()
        _, b = await request(next_plugin, "msg-b")
        assert "延续过去" not in b.prompt
        next_plugin.context.selected = "A"
        _, a = await request(next_plugin, "msg-a")
        assert "延续过去" in a.prompt
        await next_plugin.terminate()

    asyncio.run(run())


def test_no_unintended_adoption_when_multiple_old_bonds(tmp_path, monkeypatch):
    pl = make(tmp_path, monkeypatch)
    pl._save_state(RelationshipState(UMO, impression="未确认归属"))
    for p in ("A", "B"):
        pl.storage.bind_persona(p, UMO)

    async def run():
        await pl.initialize()
        assert pl.storage.profile_owner(UMO) == (UMO, "")
        _, b = await request(pl)
        assert "未确认归属" not in b.prompt
        assert "正式" in b.prompt
        other = pl.storage.profile_for(UMO, "B")
        await pl.webui.reset_user(other)
        assert pl.storage.get_bond("A") and pl.storage.get_bond("B") is None
        assert pl.storage.get_state(UMO)["impression"] == "未确认归属"
        await pl.terminate()

    asyncio.run(run())
