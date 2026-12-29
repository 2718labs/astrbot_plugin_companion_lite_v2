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


@pytest.mark.parametrize("kind", ["light", "deep", "severe", "provider_lookup"])
def test_rapid_off_on_cannot_resume_an_old_analysis(tmp_path, monkeypatch, kind):
    plugin = create(tmp_path, monkeypatch, "observe")
    entered, release = asyncio.Event(), asyncio.Event()
    sent = []

    async def provider_chat(**kwargs):
        sent.append(kwargs)
        return NS(completion_text='{"signal":"none","confidence":"high"}')

    async def lookup(_umo):
        entered.set()
        await release.wait()
        return NS(text_chat=provider_chat)

    async def model(**kwargs):
        if kind == "deep" and kwargs["system_prompt"].startswith("[light"):
            return '{"signal":"none","confidence":"high"}'
        entered.set()
        await release.wait()
        return json.dumps(
            {
                "signal": "coercion" if kind == "severe" else "one_sided",
                "severity": "extreme",
                "pattern": "one_sided",
                "evidence_round": 2,
                "confidence": "high",
            }
        )

    async def run():
        await plugin.initialize()
        if kind == "provider_lookup":
            plugin.context.get_using_provider_async = lookup
        else:
            plugin.reflection.request_func = model
        if kind == "severe":
            event = FakeEvent("1")
            event.get_message_str = lambda: "你必须服从"
            pending = asyncio.create_task(plugin.inject_companion_context(event, NS()))
        else:
            n = 6 if kind == "deep" else 2
            for i in range(1, n):
                await turn(plugin, i)
            pending = asyncio.create_task(turn(plugin, n))
        await asyncio.wait_for(entered.wait(), timeout=2)
        try:
            await asyncio.wait_for(plugin.webui.set_user_enabled(UID, False), timeout=1)
            await plugin.webui.set_user_enabled(UID, True)
        finally:
            release.set()
        await pending
        state = await plugin._load_state(UID)
        assert not sent
        assert state.last_analysis_status != "running"
        assert not state.active_issue and not state.light_guidance
        assert (state.trust, state.affinity) == (50, 0)
        if kind == "severe":
            assert not plugin.storage.get_recent_messages(UID)
        await plugin.terminate()

    asyncio.run(run())


def test_120_round_recovery_through_actual_hooks_and_analysis_parser(tmp_path, monkeypatch):
    pl = create(tmp_path, monkeypatch)
    calls = []
    n = 0

    async def evidence(**kwargs):
        kind = kwargs["system_prompt"].split("-")[0].lstrip("[")
        calls.append((kind, n))
        if kind == "severe":
            return '{"signal":"coercion","severity":"extreme","confidence":"high","evidence":"当面强迫对方服从"}'
        if kind == "light":
            if n in (2, 4):
                assert '"issue_round":1' in kwargs["prompt"].replace(" ", "")
                return json.dumps({"signal": "repair", "confidence": "high", "evidence_round": n, "issue_round": 1})
            return '{"signal":"none","confidence":"high"}'
        return json.dumps(
            {
                "pattern": "none",
                "confidence": "high",
                "evidence_round": n,
                "trust_change": "up_small",
                "affinity_change": "up_small",
                "familiarity_change": "small",
            }
        )

    async def run():
        nonlocal n
        pl.reflection.request_func = evidence
        await pl.initialize()
        for n in range(1, 121):
            event = FakeEvent(str(n))
            text = {1: "你必须服从", 2: "刚才我在强迫你，我收回那句话。", 4: "按你说的，那部分我自己做了，不再推给你。"}.get(
                n, "试过了，和你的判断一样。"
            )
            event.get_message_str = lambda text=text: text
            await pl.inject_companion_context(event, NS(prompt=text, system_prompt=""))
            await pl.capture_llm_response(event, NS(completion_text="听到了。"))
            task = pl.reflection_service.tasks.get(UID)
            if task:
                await task
            state = await pl._load_state(UID)
            if n == 1:
                assert state.posture == "disengaged" and state.active_issue.evidence_round == 1
            if n == 2:
                assert state.posture == "guarded" and state.active_issue.phase == "repairing"
            if n in (4, 6):
                assert state.posture == "reserved" and state.active_issue is None
            if n >= 12:
                assert state.posture == "normal" and state.active_issue is None
        assert (state.round_sequence, state.trust, state.affinity, state.familiarity) == (120, 80, 30, 40)
        assert calls == [("severe", 1), *(("deep" if i % 6 == 0 else "light", i) for i in range(2, 121, 2))]
        await pl.terminate()

    asyncio.run(run())


@pytest.mark.parametrize(
    "last_kind,last_round,status",
    [("deep", 6, "invalid"), ("deep", 6, "running"), ("deep", 6, "interrupted"), ("light", 8, "none")],
)
def test_upgrade_never_retries_previously_attempted_deep_analysis(tmp_path, monkeypatch, last_kind, last_round, status):
    pl = create(tmp_path, monkeypatch)
    for n in range(1, last_round + 1):
        assert pl.storage.claim_interaction(str(n), UID, "用户")
        assert pl.storage.complete_interaction(str(n), UID, "回复", n)
    pl.storage.save_state(
        UID,
        {
            "user_id": UID,
            "round_sequence": last_round,
            "last_deep_round": 0,
            "last_analysis_kind": last_kind,
            "last_analysis_round": last_round,
            "last_analysis_status": status,
        },
    )
    calls = []

    async def model(**kwargs):
        calls.append(True)
        return '{"pattern":"none","confidence":"high"}'

    async def run():
        pl.reflection.request_func = model
        await pl.initialize()
        await asyncio.gather(*list(pl._background_tasks))
        assert not calls
        assert await pl.reflection_service.perform(UID, 6, "deep", manual=True)
        assert calls == [True]
        await pl.terminate()

    asyncio.run(run())


def test_severe_story_points_to_its_own_pair_when_an_earlier_reply_finishes_first(tmp_path, monkeypatch):
    pl = create(tmp_path, monkeypatch, "observe")

    async def model(**kwargs):
        if kwargs["system_prompt"].startswith("[severe"):
            return '{"signal":"coercion","severity":"clear","confidence":"high"}'
        return '{"signal":"none","confidence":"high"}'

    async def run():
        pl.reflection.request_func = model
        await pl.initialize()
        a, b = FakeEvent("A"), FakeEvent("B")
        b.get_message_str = lambda: "你必须服从"
        await pl.inject_companion_context(a, NS())
        await pl.inject_companion_context(b, NS())
        await pl.capture_llm_response(a, NS(completion_text="好"))
        pending = await pl._load_state(UID)
        assert pending.last_change["pending_pair"] and pending.last_change["evidence_round"] == 0
        await pl.capture_llm_response(b, NS(completion_text="不行"))
        await asyncio.gather(*list(pl._background_tasks))
        state = await pl._load_state(UID)
        assert state.last_change["evidence_round"] == state.active_issue.evidence_round == 2
        assert not state.last_change.get("pending_pair")
        await pl.terminate()

    asyncio.run(run())
