import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from astrbot_plugin_companion_lite_v2.core.models import DeepEvidence, SevereEvidence
from astrbot_plugin_companion_lite_v2.llm.reflection import ReflectionOutcome
from astrbot_plugin_companion_lite_v2.tests.test_main_modes import FakeContext, FakeEvent, main_impl

UID = "test:FriendMessage:private"


def create(tmp_path, monkeypatch, mode="active"):
    monkeypatch.setattr(main_impl, "get_astrbot_data_path", lambda: str(tmp_path))
    return main_impl.CompanionLiteV2Plugin(FakeContext(), {"operation_mode": mode})


async def turn(pl, i):
    event = FakeEvent(str(i))
    req = NS(prompt="问题", system_prompt="不应交给分析模型")
    await pl.inject_companion_context(event, req)
    await pl.capture_llm_response(event, NS(completion_text="答复"))
    task = pl.reflection_service.tasks.get(UID)
    if task:
        await task
    return req


@pytest.mark.parametrize("mode", ["active", "observe"])
@pytest.mark.parametrize("valid", [True, False])
def test_120_round_api_budget_even_when_every_analysis_fails(tmp_path, monkeypatch, valid, mode):
    calls = []
    pl = create(tmp_path, monkeypatch, mode)

    async def request(**kw):
        calls.append(kw["system_prompt"].partition("]")[0])
        assert "不应交给分析模型" not in kw["system_prompt"]
        return '{"signal":"none","pattern":"none","confidence":"high"}' if valid else "error"

    async def run():
        pl.reflection.request_func = request
        await pl.initialize()
        for i in range(1, 121):
            await turn(pl, i)
        await pl.terminate()
        reopened = create(tmp_path, monkeypatch, mode)
        reopened.reflection.request_func = request
        await reopened.initialize()
        await asyncio.gather(*list(reopened._background_tasks))
        await turn(reopened, 121)
        await reopened.terminate()

    asyncio.run(run())
    assert len(calls) == 60
    assert sum(tag.startswith("[deep") for tag in calls) == 20
    assert sum(tag.startswith("[light") for tag in calls) == 40


def test_late_sixth_round_cannot_repair_seventh(tmp_path, monkeypatch):
    pl = create(tmp_path, monkeypatch, "observe")
    ready = asyncio.Event()
    release = asyncio.Event()

    async def slow(*_, **__):
        ready.set()
        await release.wait()
        return ReflectionOutcome(
            DeepEvidence(pattern="repair", confidence="high", user_response_to_expression="acknowledged"), {}
        )

    async def severe(*_, **__):
        return ReflectionOutcome(SevereEvidence("coercion", "clear", "high"), {})

    async def blank(**kw):
        return json.dumps({"signal": "none"})

    async def run():
        pl.reflection.request_func = blank
        pl.reflection.analyze_deep = slow
        pl.reflection.analyze_severe = severe
        await pl.initialize()
        for i in range(1, 6):
            await turn(pl, i)
        pending = asyncio.create_task(turn(pl, 6))
        await asyncio.wait_for(ready.wait(), timeout=2)
        event = FakeEvent("7")
        event.get_message_str = lambda: "你必须服从"
        await asyncio.wait_for(pl.inject_companion_context(event, NS()), 1)
        release.set()
        await pending
        result = await pl._load_state(UID)
        assert result.posture == "guarded" and result.active_issue.phase_started_round == 7
        assert result.last_change["round"] == 7
        await pl.terminate()

    asyncio.run(run())


def test_fast_next_turn_does_not_cancel_or_reissue_slow_analysis(tmp_path, monkeypatch):
    plugin = create(tmp_path, monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()
    called = []

    async def slow(**kwargs):
        called.append(True)
        entered.set()
        await release.wait()
        return '{"signal":"none","confidence":"high"}'

    async def run():
        await plugin.initialize()
        plugin.reflection.request_func = slow
        plugin.reflection_service.wait_seconds = 0.01
        await turn(plugin, 1)
        second = asyncio.create_task(turn(plugin, 2))
        await asyncio.wait_for(entered.wait(), timeout=2)
        event = FakeEvent("3")
        req = NS(prompt="问题", system_prompt="")
        await asyncio.wait_for(plugin.inject_companion_context(event, req), timeout=1)
        assert "<companion_state>" in req.prompt
        release.set()
        await second
        assert len(called) == 1
        assert (await plugin._load_state(UID)).last_analysis_status == "none"
        await plugin.terminate()

    asyncio.run(run())
