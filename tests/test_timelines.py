"""Replay ordered evidence. These cases exercise transitions, not just prompt snapshots."""

import pytest

from astrbot_plugin_companion_lite_v2.core.models import (
    DeepEvidence,
    LightEvidence,
    RelationshipState,
    SevereEvidence,
    apply_deep_evidence,
    apply_light_evidence,
    apply_severe_evidence,
)
from astrbot_plugin_companion_lite_v2.llm.context_builder import ContextBuilder


def deep(state, n, pattern="none", **tags):
    return apply_deep_evidence(state, DeepEvidence(pattern, **{"confidence": "high", **tags}), n)


def pair(state):
    return state.trust, state.affinity


@pytest.mark.parametrize("pattern", ["degradation", "one_sided", "none", "repair"])
def test_unconfirmed_output_cannot_change_attitude_through_numeric_or_text_fields(pattern):
    state = RelationshipState("u", relationship_summary="旧摘要")
    result = deep(
        state,
        6,
        pattern,
        confidence="low",
        familiarity_change="clear",
        trust_change="strong_down",
        affinity_change="strong_down",
        relationship_summary="未经确认",
        impression_operation="revise",
        impression="未经确认",
    )
    assert pair(state) == (50, 0)
    assert state.familiarity == 0 and state.relationship_summary == "旧摘要"
    assert not state.impression and not state.active_issue
    assert state.last_deep_round == 6
    assert not result["trust_delta"]


def test_one_incident_counted_once_even_when_detected_before_reply():
    state = RelationshipState("u")
    apply_severe_evidence(state, SevereEvidence("degradation", "clear", "high"), 6)
    deep(state, 6, "degradation", trust_change="strong_down", affinity_change="down")
    assert state.posture == "guarded" and pair(state) == (46, -4)
    deep(state, 12, "degradation", evidence_round=11)
    assert state.posture == "disengaged" and pair(state) == (42, -8)
    deep(state, 18, "degradation", evidence_round=14)
    assert state.posture == "disengaged"


def test_late_analysis_cannot_repair_or_demote_a_future_incident():
    state = RelationshipState("u")
    apply_severe_evidence(state, SevereEvidence("coercion", "clear", "high"), 7)
    before = state.active_issue
    deep(state, 6, "repair", user_response_to_expression="acknowledged")
    apply_light_evidence(state, LightEvidence("one_sided", "high"), 4)
    assert state.posture == "guarded" and state.active_issue == before
    assert state.active_issue.phase == "noticed" and state.active_issue.phase_started_round == 7
    assert state.light_guidance.signal == "coercion"
    deep(state, 12, "one_sided", evidence_round=11)
    assert state.active_issue.kind == "coercion"


def test_targeted_correction_removes_only_the_misread_effect():
    state = RelationshipState("u", trust=1, affinity=-99, impression="旧印象")
    deep(state, 6, "one_sided", evidence_round=5)
    assert pair(state) == (0, -100)
    restored = RelationshipState.from_dict(state.to_dict())
    deep(restored, 12, "correction", issue_round=5, evidence_round=9, relationship_summary="几个问题都是同一份报告的步骤")
    assert not restored.active_issue and restored.posture == "normal"
    assert pair(restored) == (1, -99) and restored.impression == "旧印象"
    assert restored.familiarity == 2
    assert restored.last_change["action"] == "correction"


@pytest.mark.parametrize(
    "overrides",
    [
        {"issue_round": 4},
        {"evidence_round": 0},
        {"evidence_round": 5},
        {"evidence_round": 13},
        {"confidence": "medium"},
        {"relationship_summary": ""},
    ],
)
def test_correction_requires_specific_new_counterevidence(overrides):
    state = RelationshipState("u")
    deep(state, 6, "one_sided", evidence_round=5)
    tags = {"issue_round": 5, "evidence_round": 9, "relationship_summary": "重新核实", "trust_change": "up_small"}
    deep(state, 12, "correction", **(tags | overrides))
    assert state.active_issue and pair(state) == (48, -4)


def test_light_dismissal_and_new_evidence_cannot_cancel_threat():
    state = RelationshipState("u")
    apply_severe_evidence(state, SevereEvidence("coercion", "extreme", "high"), 1)
    deep(state, 6, light_disposition="dismiss", impression_operation="revise", impression="全好了")
    deep(state, 12, "correction", issue_round=1, evidence_round=9, relationship_summary="重新核实")
    assert state.active_issue.kind == "coercion"
    assert state.posture == "disengaged" and pair(state) == (40, -10)
    assert "全好了" not in ContextBuilder().build(state)


def test_two_observations_of_same_behavior_are_not_two_repairs():
    state = RelationshipState("u")
    deep(state, 6, "one_sided", evidence_round=6)
    once = LightEvidence("repair", "high", "第7轮承接", evidence_round=7, issue_round=6)
    apply_light_evidence(state, once, 8)
    apply_light_evidence(state, once, 10)
    assert state.active_issue.phase == "repairing"
    deep(state, 12, "repair", evidence_round=7, issue_round=6, user_response_to_expression="acknowledged")
    assert state.active_issue.phase == "repairing"
    apply_light_evidence(state, LightEvidence("repair", "high", evidence_round=13, issue_round=6), 14)
    assert not state.active_issue


def test_complete_recovery_after_independent_positive_cycles_not_just_time():
    state = RelationshipState("u")
    apply_severe_evidence(state, SevereEvidence("coercion", "extreme", "high"), 1)
    for n in (2, 4):
        apply_light_evidence(state, LightEvidence("repair", "high", evidence_round=n, issue_round=1), n)
    assert state.posture == "reserved" and not state.active_issue
    for n in (6, 12):
        deep(state, n)
    assert state.posture == "reserved"
    for n in range(18, 133, 6):
        deep(state, n, trust_change="up_small", affinity_change="up_small", evidence_round=n)
    assert pair(state) == (80, 30)
    assert state.posture == "normal" and not state.active_issue
    rendered = ContextBuilder().build(state)
    assert "明显不满" not in rendered and "还有些不满" not in rendered


def test_positive_echo_is_short_lived_not_an_upgrade_or_a_copied_message():
    state = RelationshipState("u")
    positive = LightEvidence("received", "high", "不会抄进提示的原话", evidence_round=2)
    assert apply_light_evidence(state, positive, 2)["reminder"] == "acknowledge"
    assert pair(state) == (50, 0) and not state.impression
    builder = ContextBuilder()
    active = builder.build(state, next_round=3)
    assert "认真回应了你的话" in active and "不必特意表扬" in active
    assert "不会抄进提示的原话" not in active and "普通关系距离" in active
    assert "认真回应了你的话" not in builder.build(state, next_round=5)
    assert apply_light_evidence(state, positive, 4)["signal"] == "none"
    apply_severe_evidence(state, SevereEvidence("coercion", "clear", "high"), 5)
    apply_light_evidence(state, LightEvidence("received", "high", evidence_round=6), 6)
    assert "认真回应了你的话" not in builder.build(state, next_round=7)


def test_early_distance_does_not_turn_into_mockery_on_expiry():
    state = RelationshipState("u")
    deep(state, 6, "premature_intimacy", evidence_round=6)
    apply_light_evidence(state, LightEvidence("none", "high"), 8)
    next_context = ContextBuilder().build(state, next_round=9)
    assert "距离" in next_context
    for phrase in ("挖苦", "尖锐", "明显不耐烦"):
        assert phrase not in next_context


def test_unbound_positive_does_not_force_tone_or_treat_former_as_partner():
    state = RelationshipState("u", familiarity=95, trust=90, affinity=65)
    builder = ContextBuilder()
    assert "自己" not in builder.build(state, relationship_role="former").split("</投入>")[0]
    assert "普通熟人" in builder.build(state, relationship_role="former")
    assert "有兴致" in builder.build(state)
    assert "长篇解释很耗神" not in builder.build(state)
