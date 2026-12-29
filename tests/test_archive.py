"""Administrative operation tests: unit of work is a profile revision."""

import asyncio
from types import SimpleNamespace as NS

import pytest

from astrbot_plugin_companion_lite_v2.core import web as web_mod
from astrbot_plugin_companion_lite_v2.core.models import RelationshipState
from astrbot_plugin_companion_lite_v2.tests.test_main_modes import FakeContext, main_impl


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    monkeypatch.setattr(main_impl, "get_astrbot_data_path", lambda: str(tmp_path))
    plugin = main_impl.CompanionLiteV2Plugin(FakeContext(), {})
    for n in range(1, 61):
        key = str(n)
        assert plugin.storage.claim_interaction(key, "demo", f"问题 {n}")
        assert plugin.storage.complete_interaction(key, "demo", f"回复 {n}", n)
    plugin.storage.trim_completed_rounds("demo", 24)
    plugin._save_state(RelationshipState("demo", round_sequence=60, last_deep_round=60, trust=80))
    request = NS(query={}, data={"user_id": "demo"})

    async def payload(_default):
        return request.data

    request.json = payload
    monkeypatch.setattr(web_mod, "request", request)
    monkeypatch.setattr(web_mod, "json_response", lambda data: data)
    calls = []

    async def analyze(**options):
        calls.append(options["prompt"])
        return '{"signal":"none","pattern":"none","confidence":"high"}'

    plugin.reflection.request_func = analyze
    yield plugin, request, calls
    plugin.storage.close()


def test_rebuild_only_complete_windows_and_requires_explicit_apply(seeded):
    pl, request, calls = seeded

    async def run():
        meta = await pl.webui.api_state()
        assert meta["rebuild_plan"] == {"first": 37, "last": 60, "calls": 12, "partial": True}
        before = pl.storage.get_state("demo")
        assert not (await pl.webui.api_rebuild())["ok"]
        assert not calls
        request.data.update(stage="preview", profile_revision=meta["profile_revision"])
        preview = await pl.webui.api_rebuild()
        assert preview["ok"] and preview["ticket"]
        assert len(calls) == 12 and all("[round=" in c for c in calls)
        assert pl.storage.get_state("demo") == before
        assert (await pl.webui.api_rebuild())["ticket"] == preview["ticket"]
        request.data.update(stage="apply", ticket=preview["ticket"])
        assert (await pl.webui.api_rebuild())["ok"]
        assert pl.storage.get_state("demo")["trust"] == 50
        assert not (await pl.webui.api_rebuild())["ok"]
        assert len(calls) == 12

    asyncio.run(run())


def test_caps_partial_cycle_skips_old_interrupted_steps(seeded):
    pl, _, calls = seeded
    pl.storage.trim_completed_rounds("demo", 21)
    ok, _, _ = asyncio.run(pl.webui.rebuild_profile("demo"))
    assert ok
    assert len(calls) == 9
    assert "[round=43 " in calls[0]
    assert not any("[round=40 " in prompt for prompt in calls)


def test_preview_refuses_stale_or_replaced_messages(seeded):
    pl, request, calls = seeded

    async def run():
        meta = await pl.webui.api_state()
        request.data.update(stage="preview", profile_revision=meta["profile_revision"])
        preview = await pl.webui.api_rebuild()
        pl.storage.claim_interaction("61", "demo", "新问题")
        request.data.update(stage="apply", ticket=preview["ticket"])
        assert not (await pl.webui.api_rebuild())["ok"]
        assert pl.storage.get_state("demo")["trust"] == 80
        assert len(calls) == 12

    asyncio.run(run())


def test_reset_checks_profile_revision_inside_lock(seeded):
    pl, request, _ = seeded

    async def run():
        before = await pl.webui.api_state()
        assert not (await pl.webui.api_reset()).get("ok")
        request.data.update(profile_revision=before["profile_revision"])
        async with pl._analysis_lock("demo"):
            task = asyncio.create_task(pl.webui.api_reset())
            await asyncio.sleep(0)
            pl.storage.claim_interaction("after", "demo", "another")
        assert not (await task).get("ok")
        assert pl.storage.get_max_completed_round("demo") == 60
        request.data.update(profile_revision=(await pl.webui.api_state())["profile_revision"])
        assert (await pl.webui.api_reset())["ok"]
        assert not pl.storage.get_recent_messages("demo")

    asyncio.run(run())


def test_reading_unknown_session_never_creates_profile(seeded):
    pl, request, _ = seeded
    request.data["user_id"] = "new"
    assert asyncio.run(pl.webui.api_state())["error"] == "unknown_umo"
    assert not pl.storage.has_state("new")


def test_disable_interrupts_preview_after_one_in_flight_call(seeded):
    pl, _, calls = seeded
    entered, release = asyncio.Event(), asyncio.Event()
    original = pl.reflection.request_func

    async def slow(**kwargs):
        entered.set()
        await release.wait()
        return await original(**kwargs)

    async def run():
        pl.reflection.request_func = slow
        revision = pl.webui.profile_revision("demo")
        task = asyncio.create_task(pl.webui.rebuild_profile("demo", expected_revision=revision, preview=True))
        await asyncio.wait_for(entered.wait(), timeout=2)
        try:
            await asyncio.wait_for(pl.webui.set_user_enabled("demo", False), timeout=1)
            assert not pl.storage.is_user_enabled("demo")
            await pl.webui.set_user_enabled("demo", True)
        finally:
            release.set()
        assert pl.webui.profile_revision("demo") != revision
        assert (await task)[:2] == (False, "profile_changed")
        assert len(calls) == 1
        assert pl.storage.get_state("demo")["trust"] == 80

    asyncio.run(run())


def test_profile_confirmation_cannot_repeat_even_if_system_clock_stalls(seeded, monkeypatch):
    pl, request, _ = seeded
    from astrbot_plugin_companion_lite_v2.core import storage

    monkeypatch.setattr(storage, "time", NS(time=lambda: 1234567890.0))

    async def run():
        assert await pl.webui.reset_user("demo")
        request.data["profile_revision"] = pl.webui.profile_revision("demo")
        assert (await pl.webui.api_reset())["ok"]
        assert (await pl.webui.api_reset())["error"] == "profile_changed"
        _, rev = pl.storage.get_state_record("demo")
        same = pl.storage.get_state("demo")
        assert pl.storage.replace_state_if_revision("demo", rev, same)
        assert not pl.storage.replace_state_if_revision("demo", rev, same)

    asyncio.run(run())
