"""证据指向发生行为的轮次，不是模型读到它的那一轮。"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import DeepEvidence, LightEvidence, RelationshipState


def valid_reference(value: int, after: int, through: int) -> bool:
    return type(value) is int and after < value <= through


def can_repair(state: RelationshipState, evidence: LightEvidence | DeepEvidence, target: int) -> bool:
    issue = state.active_issue
    if not issue or not issue.evidence_round or issue.evidence_round != evidence.issue_round:
        return False
    # 只有本次观察新增的用户行为才可推进；第 4 轮观察仍能看到第 1、2 轮。
    after = max(issue.phase_started_round, state.last_repair_round, state.last_incident_round)
    if issue.phase == "repairing" and target - issue.phase_started_round < 2:
        return False
    return valid_reference(evidence.evidence_round, after, target)


def note_change(
    state: RelationshipState,
    target: int,
    action: str,
    source: int,
    *,
    before: str = "",
    trust: float = 0,
    affinity: float = 0,
    familiarity: float = 0,
) -> None:
    """管理页只需要变化的类型和出处，不再复制原话或私聊标识。"""
    state.last_change = {
        "round": target,
        "action": action,
        "evidence_round": source,
        "before": before or state.posture,
        "after": state.posture,
        "trust": trust,
        "affinity": affinity,
        "familiarity": familiarity,
    }
