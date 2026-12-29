from __future__ import annotations

import functools
import time
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from astrbot.api import logger

from .. import __version__
from ..config import load_config
from . import web as web_mod
from .models import (
    LightAnalysisRecord,
    RelationshipState,
    analysis_kind_for_round,
    apply_deep_evidence,
    apply_light_evidence,
)
from .persona import PersonaResolution
from .protocol import COMPANION_PROTOCOL_VERSION
from .timeline import note_manual_change

# 一次应用的三轴起点；不保存档位，不覆盖冲突或正式绑定。
RELATIONSHIP_PRESETS = {
    "stranger": (0.0, 50.0, 0.0),
    "acquaintance": (20.0, 55.0, 5.0),
    "familiar": (45.0, 65.0, 20.0),
    "friend": (70.0, 75.0, 45.0),
}

PAGE_PREFIX = "/astrbot_plugin_companion_lite_v2/page"


@dataclass(frozen=True)
class _RebuildPreview:
    ticket: str
    revision: str
    expires: float
    state: RelationshipState


class WebUIController:
    """调试页 Web API 与档案管理操作：注册路由、查询/重置/重建关系档案。"""

    def __init__(self, plugin) -> None:
        """持有插件引用；路由在插件初始化时注册。"""
        self.plugin = plugin
        self._previews: dict[str, _RebuildPreview] = {}

    @staticmethod
    def _guarded(handler):
        """包装 API handler：异常统一收敛为 JSON 错误响应，避免裸 500。"""

        @functools.wraps(handler)
        async def wrapped(*args, **kwargs):
            try:
                return await handler(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - 插件 API 边界不返回内部异常或请求正文
                logger.error("[CLV2] API 处理失败: %s", type(exc).__name__)
                return web_mod.json_response({"error": "internal_error"})

        return wrapped

    def register(self) -> None:
        """向 AstrBot 注册 /page 前缀下的全部调试 API。"""
        if not hasattr(self.plugin.context, "register_web_api"):
            return
        context = self.plugin.context
        context.register_web_api(
            f"{PAGE_PREFIX}/state",
            self._guarded(self.api_state),
            ["GET"],
            "Get V2 relationship state",
        )
        context.register_web_api(
            f"{PAGE_PREFIX}/sessions",
            self._guarded(self.api_sessions),
            ["GET"],
            "List V2 private relationship sessions",
        )
        context.register_web_api(
            f"{PAGE_PREFIX}/messages",
            self._guarded(self.api_messages),
            ["GET"],
            "Get V2 message buffer",
        )
        context.register_web_api(
            f"{PAGE_PREFIX}/health",
            self._guarded(self.api_health),
            ["GET"],
            "Get V2 plugin health",
        )
        context.register_web_api(
            f"{PAGE_PREFIX}/reset",
            self._guarded(self.api_reset),
            ["POST"],
            "Reset V2 relationship state",
        )
        context.register_web_api(
            f"{PAGE_PREFIX}/reset/<path:user_id>",
            self._guarded(self.api_reset_path),
            ["POST"],
            "Reset V2 relationship state by UMO",
        )
        context.register_web_api(
            f"{PAGE_PREFIX}/enabled",
            self._guarded(self.api_enabled),
            ["POST"],
            "Enable or disable V2 processing for an existing UMO",
        )
        context.register_web_api(
            f"{PAGE_PREFIX}/preset",
            self._guarded(self.api_preset),
            ["POST"],
            "Apply a relationship preset to an existing UMO",
        )
        context.register_web_api(
            f"{PAGE_PREFIX}/reflect",
            self._guarded(self.api_reflect),
            ["POST"],
            "Run V2 deep reflection",
        )
        context.register_web_api(
            f"{PAGE_PREFIX}/rebuild",
            self._guarded(self.api_rebuild),
            ["POST"],
            "Rebuild V2 relationship state while preserving messages",
        )
        context.register_web_api(
            f"{PAGE_PREFIX}/silence_bridge",
            self._guarded(self.api_silence_bridge),
            ["POST"],
            "Set polite_silence bridge enabled state",
        )

    async def api_state(self):
        """返回指定 UMO 的完整关系状态载荷。"""
        user_id = await self.resolve_user_id()
        if not user_id:
            return web_mod.json_response({"error": "user_id_required"})
        if not self.plugin.storage.has_state(user_id):
            return web_mod.json_response({"error": "unknown_umo"})
        state = await self.plugin._load_state(user_id)
        resolution = await self.plugin.persona.for_profile(user_id)
        return web_mod.json_response(self.state_payload(state, resolution))

    async def api_sessions(self):
        """列出全部私聊关系会话，限制在管理页安全上限内。"""
        sessions: list[dict[str, Any]] = []
        for item in self.plugin.storage.list_states(limit=1000):
            state = RelationshipState.from_dict(
                item.get("state"),
                user_id=str(item.get("user_id") or ""),
            )
            sessions.append(
                {
                    "user_id": state.user_id,
                    **self.identity_parts(item.get("umo") or state.user_id),
                    "persona_id": item.get("persona_id", ""),
                    "legacy": bool(self.plugin.persona.scoped and not item.get("persona_id")),
                    "round_sequence": state.round_sequence,
                    "relationship_stage": state.relationship_stage,
                    "familiarity": state.familiarity,
                    "trust": state.trust,
                    "affinity": state.affinity,
                    "posture": state.posture,
                    "former_bond": state.former_bond,
                    "enabled": bool(item.get("enabled", True)),
                    "updated_at": item.get("updated_at", 0),
                }
            )
        return web_mod.json_response({"sessions": sessions, "count": len(sessions)})

    async def api_messages(self):
        """返回指定 UMO 的最近消息缓冲。"""
        user_id = await self.resolve_user_id()
        if not user_id:
            return web_mod.json_response({"error": "user_id_required"})
        limit = web_mod.request.query.get("limit", 40, type=int) if web_mod.request is not None else 40
        messages = self.plugin.storage.get_recent_messages(user_id, limit=limit)
        return web_mod.json_response({"messages": messages, "count": len(messages)})

    async def api_health(self):
        """返回插件健康状态与桥接运行摘要。"""
        return web_mod.json_response(
            {
                "initialized": self.plugin._initialized,
                "plugin_id": "astrbot_plugin_companion_lite_v2",
                "version": __version__,
                "operation_mode": self.plugin.plugin_config.operation_mode,
                "capture_enabled": self.plugin.plugin_config.enable_message_capture,
                "active_injection": self.plugin.plugin_config.active,
                "background_tasks": len(self.plugin._background_tasks),
                "relationship_presets": RELATIONSHIP_PRESETS,
                "silence_bridge": self.plugin.silence_bridge.payload(),
            }
        )

    def profile_revision(self, user_id: str) -> str:
        """确认绑定到同一档案、人格、消息集和状态。监控页刷新不修改版本。"""
        storage = self.plugin.storage
        _, updated_at = storage.get_state_record(user_id)
        count, last_id = storage.get_message_revision(user_id)
        _, owner = storage.profile_owner(user_id)
        bond = storage.get_bond(owner)
        bound_at = bond["bound_at"] if bond else 0
        enabled, switched_at = storage.window_setting(user_id)
        return f"{user_id}/{updated_at}/{count}/{last_id}/{bound_at}/{int(enabled)}/{switched_at}/{owner}"

    @staticmethod
    async def _action_body() -> dict | None:
        try:
            body = await web_mod.request.json({}) if web_mod.request is not None else None
        except (ValueError, TypeError, RuntimeError, AttributeError):
            return None
        return body if isinstance(body, dict) else None

    async def api_reset(self):
        """按请求体/查询参数中的 UMO 重置档案。"""
        user_id = await self.resolve_user_id()
        if not user_id:
            return web_mod.json_response({"error": "user_id_required"})
        if not self.plugin.storage.has_state(user_id):
            return web_mod.json_response({"error": "unknown_umo"})
        return await self.reset_response(user_id)

    async def api_reset_path(self, user_id: str):
        """兼容 URL 编码路径的 UMO 重置入口。"""
        user_id = str(user_id or "").strip()
        if not user_id:
            return web_mod.json_response({"error": "user_id_required"})
        for _ in range(3):
            if self.plugin.storage.has_state(user_id):
                return await self.reset_response(user_id)
            decoded = unquote(user_id)
            if decoded == user_id:
                break
            user_id = decoded
        return web_mod.json_response({"error": "unknown_umo"})

    async def api_enabled(self):
        """启停指定 UMO 的采集、注入与分析。"""
        if web_mod.request is None:
            return web_mod.json_response({"error": "request_unavailable"})
        body = await self._action_body()
        if not isinstance(body, dict):
            return web_mod.json_response({"error": "invalid_request_body"})
        user_id = str(body.get("user_id", "") or "").strip()
        enabled_value = body.get("enabled")
        if not user_id:
            return web_mod.json_response({"error": "user_id_required"})
        if not isinstance(enabled_value, bool):
            return web_mod.json_response({"error": "invalid_enabled_value"})
        result = await self.set_user_enabled(user_id, enabled_value)
        return web_mod.json_response(result)

    async def api_preset(self):
        """读取一次性关系预设请求，拒绝未知档位与未建立的会话。"""
        if web_mod.request is None:
            return web_mod.json_response({"error": "request_unavailable"})
        body = await self._action_body()
        if not isinstance(body, dict):
            return web_mod.json_response({"error": "invalid_request_body"})
        user_id = body.get("user_id")
        if not isinstance(user_id, str) or not user_id.strip():
            return web_mod.json_response({"error": "user_id_required"})
        result = await self.apply_preset(user_id.strip(), body.get("preset"), expected_updated_at=body.get("updated_at"))
        return web_mod.json_response(result)

    async def apply_preset(self, user_id: str, preset: str, *, expected_updated_at: float | None = None) -> dict[str, Any]:
        """与分析及消息写入串行，只修改三轴，后续互动照常演化。"""
        if not isinstance(preset, str) or preset not in RELATIONSHIP_PRESETS:
            return {"ok": False, "error": "invalid_preset"}
        async with self.plugin._analysis_lock(user_id), self.plugin._response_lock(user_id):
            if not self.plugin.storage.has_state(user_id):
                return {"ok": False, "error": "unknown_umo", "user_id": user_id}
            if self.plugin.persona.scoped and not self.plugin.storage.profile_owner(user_id)[1]:
                return {"ok": False, "error": "analysis_unavailable"}
            if expected_updated_at is not None:
                _, updated_at = self.plugin.storage.get_state_record(user_id)
                if type(expected_updated_at) not in (int, float) or updated_at != expected_updated_at:
                    return {"ok": False, "error": "profile_changed", "user_id": user_id}
            state = await self.plugin._load_state(user_id)
            if state.active_issue:
                state.active_issue.discard_refund()
            previous = state.familiarity, state.trust, state.affinity
            state.familiarity, state.trust, state.affinity = RELATIONSHIP_PRESETS[preset]
            note_manual_change(state, "preset", previous)
            self.plugin._save_state(state)
        return {"ok": True, "user_id": user_id, "preset": preset}

    async def api_reflect(self):
        """手动触发一次深度反思。"""
        user_id = await self.resolve_user_id()
        if not user_id:
            return web_mod.json_response({"error": "user_id_required"})
        if not self.plugin.storage.is_user_enabled(user_id):
            return web_mod.json_response({"ok": False, "user_id": user_id, "error": "umo_disabled"})
        if not self.plugin.can_analyze(user_id) or not self.plugin.storage.has_state(user_id):
            return web_mod.json_response({"ok": False, "error": "analysis_unavailable"})
        state = await self.plugin._load_state(user_id)
        target_round = (state.round_sequence // 6) * 6
        if target_round <= 0:
            return web_mod.json_response({"ok": False, "user_id": user_id, "error": "no_completed_deep_cycle"})
        ok = await self.plugin.reflection_service.perform(user_id, target_round, "deep", manual=True)
        return web_mod.json_response({"ok": ok, "user_id": user_id, "target_round": target_round})

    async def api_rebuild(self):
        """两阶段重建：预览只计算，确认仅使用原票据与同一档案版本，不额外调用模型。"""
        body = await self._action_body() or {}
        uid = str(body.get("user_id") or "").strip()
        stage = body.get("stage")
        revision = body.get("profile_revision")
        if not uid or not self.plugin.storage.has_state(uid):
            return web_mod.json_response({"ok": False, "error": "unknown_umo"})
        if not revision or stage not in ("preview", "apply"):
            return web_mod.json_response({"ok": False, "error": "confirmation_required"})
        ok, error, state = await self.rebuild_profile(
            uid, expected_revision=revision, preview=stage == "preview", ticket=body.get("ticket") or ""
        )
        payload = {"ok": ok, "user_id": uid, "error": error}
        if ok and state:
            if stage == "preview":
                payload["ticket"] = self._previews[uid].ticket
            payload["state"] = self.state_payload(state, await self.plugin.persona.for_profile(uid))
        return web_mod.json_response(payload)

    async def api_silence_bridge(self):
        """WebUI 开关：写回 AstrBotConfig 并持久化，立即接管/还原桥接。"""
        if web_mod.request is None:
            return web_mod.json_response({"error": "request_unavailable"})
        body = await self._action_body()
        if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
            return web_mod.json_response({"error": "invalid_enabled_value"})
        if self.plugin.raw_config is None:
            return web_mod.json_response({"error": "config_unavailable"})
        enabled = body["enabled"]
        raw_config = self.plugin.raw_config
        key = "Silence_Bridge_Settings"
        existed = key in raw_config
        previous = raw_config.get(key)
        try:
            group = dict(previous) if isinstance(previous, dict) else {}
            group["bridge_polite_silence"] = enabled
            raw_config[key] = group
            saver = getattr(raw_config, "save_config", None)
            if callable(saver):
                saver()
        except Exception as exc:  # noqa: BLE001 - 宿主保存异常时恢复内存设置，避免下次误存
            if existed:
                raw_config[key] = previous
            else:
                raw_config.pop(key, None)
            logger.warning("[CLV2] 保存桥接配置失败: %s", type(exc).__name__)
            return web_mod.json_response({"error": "save_failed"})
        self.plugin.plugin_config = load_config(self.plugin.raw_config)
        await self.plugin.silence_bridge.sync()
        return web_mod.json_response(
            {
                "ok": True,
                "enabled": enabled,
                "silence_bridge": self.plugin.silence_bridge.payload(),
            }
        )

    async def resolve_user_id(self) -> str:
        """从查询参数或 JSON 请求体解析目标 UMO。"""
        if web_mod.request is None:
            return ""
        user_id = str(web_mod.request.query.get("user_id", "") or "").strip()
        if user_id:
            return user_id
        body = await self._action_body()
        if not isinstance(body, dict):
            return ""
        return str(body.get("user_id", "") or "").strip()

    async def set_user_enabled(self, user_id: str, enabled: bool) -> dict[str, Any]:
        """关闭不等分析锁。先清除在途交互，再使旧窗口的队列与预览失效。"""
        storage = self.plugin.storage
        async with self.plugin._response_lock(user_id):
            if not storage.has_state(user_id):
                return {"ok": False, "error": "unknown_umo", "user_id": user_id}
            storage.set_user_enabled(user_id, enabled)
            if not enabled:
                for profile in storage.window_profiles(user_id):
                    # worker 可能仍持有队列引用；快速重启时继续向同一队列追加。
                    queue = self.plugin.reflection_service.queues.get(profile)
                    if queue is not None:
                        queue.clear()
                    self.plugin._persona_by_user.pop(profile, None)
                    self._previews.pop(profile, None)
                    if storage.has_state(profile):
                        state = await self.plugin._load_state(profile)
                        if state.last_analysis_status == "running":
                            state.last_analysis_status = "interrupted"
                            state.last_analysis_note = "窗口已关闭，不再采用本次分析结果。"
                            self.plugin._save_state(state)
        return {
            "ok": True,
            "user_id": user_id,
            "enabled": enabled,
            "active_injection": bool(self.plugin.plugin_config.active and enabled),
        }

    async def reset_user(self, user_id: str, expected_revision: str = "") -> dict[str, int] | None:
        """仅重置目标档案及对应人格的本窗口绑定；同一窗口其他人格和总开关不变。"""
        async with self.plugin._analysis_lock(user_id), self.plugin._response_lock(user_id):
            if expected_revision and self.profile_revision(user_id) != expected_revision:
                return None
            queue = self.plugin.reflection_service.queues.pop(user_id, None)
            if queue is not None:
                queue.clear()
            self.plugin._persona_by_user.pop(user_id, None)
            self._previews.pop(user_id, None)
            before_messages, _ = self.plugin.storage.get_message_revision(user_id)
            before_rounds = self.plugin.storage.get_max_completed_round(user_id)
            self.plugin.storage.reset_user(
                user_id,
                keep_unassigned_bonds=self.plugin.persona.scoped,
                initial_state=RelationshipState(user_id=user_id).to_dict(),
            )
            return {"messages_deleted": before_messages, "rounds_deleted": before_rounds}

    async def reset_response(self, user_id: str):
        body = await self._action_body() or {}
        revision = body.get("profile_revision")
        if not revision or body.get("user_id") != user_id:
            return web_mod.json_response({"ok": False, "error": "confirmation_required"})
        deleted = await self.reset_user(user_id, revision)
        if deleted is None:
            return web_mod.json_response({"ok": False, "error": "profile_changed"})
        state = await self.plugin._load_state(user_id)
        remaining_messages = len(self.plugin.storage.get_recent_messages(user_id, limit=10000))
        return web_mod.json_response(
            {
                "ok": True,
                "user_id": user_id,
                **deleted,
                "remaining_messages": remaining_messages,
                "posture": state.posture,
                "round_sequence": state.round_sequence,
            }
        )

    def rebuild_plan(self, user_id: str) -> dict[str, Any]:
        storage = self.plugin.storage
        targets = storage.replay_rounds(user_id, self.plugin.plugin_config.max_buffer_rounds)
        return {
            "first": targets[0] - 1 if targets else None,
            "last": storage.get_max_completed_round(user_id),
            "calls": len(targets),
            "partial": bool(targets and targets[0] > 2),
        }

    async def rebuild_profile(
        self, user_id: str, *, expected_revision: str = "", preview: bool = False, ticket: str = ""
    ) -> tuple[bool, str, RelationshipState | None]:
        """只重放仍有配对消息的周期。写入前核对原状态；Web 请求需先预览再确认。"""
        async with self.plugin._analysis_lock(user_id):
            if not self.plugin.storage.is_user_enabled(user_id):
                return False, "umo_disabled", None
            if not self.plugin.can_analyze(user_id):
                return False, "analysis_unavailable", None
            if self.plugin.plugin_config.operation_mode != "observe":
                return False, "observe_mode_required", None
            if not self.plugin.storage.has_state(user_id):
                return False, "unknown_umo", None
            version = self.profile_revision(user_id)
            if expected_revision and version != expected_revision:
                return False, "profile_changed", None
            current_state = await self.plugin._load_state(user_id)
            persona_resolution = await self.plugin.persona.for_profile(user_id)
            relationship_role = self.plugin.persona.relationship_role(current_state, persona_resolution)
            if relationship_role == "bonded":
                return False, "bonded_rebuild_forbidden", None
            _, revision = self.plugin.storage.get_state_record(user_id)
            if revision is None:
                return False, "state_revision_missing", None
            now = time.monotonic()
            self._previews = {key: value for key, value in self._previews.items() if value.expires > now}
            proposal = self._previews.get(user_id)
            if expected_revision and not preview:
                if not proposal or proposal.ticket != ticket or proposal.revision != version:
                    return False, "preview_expired", None
                async with self.plugin._response_lock(user_id):
                    if self.profile_revision(user_id) != version or self._previews.get(user_id) is not proposal:
                        return False, "profile_changed", None
                    if not self.plugin.storage.replace_state_if_revision(user_id, revision, proposal.state.to_dict()):
                        return False, "atomic_replace_conflict", None
                    self._previews.pop(user_id, None)
                    return True, "", proposal.state
            if preview and proposal and proposal.revision == version:
                return True, "", proposal.state
            max_round = self.plugin.storage.get_max_completed_round(user_id)
            targets = self.plugin.storage.replay_rounds(user_id, self.plugin.plugin_config.max_buffer_rounds)
            if not targets:
                return False, "not_enough_completed_rounds", None

            rebuilt = RelationshipState(
                user_id=user_id,
                former_bond=current_state.former_bond,
                last_deep_round=targets[0] - 2,
                silence_count=current_state.silence_count,
                last_silence_event=current_state.last_silence_event,
                last_context_at=current_state.last_context_at,
                last_context_injected=current_state.last_context_injected,
                last_compiled_context=current_state.last_compiled_context,
                severe_window=current_state.severe_window,
                severe_confirmation_count=current_state.severe_confirmation_count,
                severe_last_message_hash=current_state.severe_last_message_hash,
            )
            steps: list[dict[str, Any]] = []
            last_model_trace: dict[str, Any] = {}
            for target_round in targets:
                if self.profile_revision(user_id) != version or not self.plugin.can_analyze(user_id):
                    return False, "profile_changed", None
                kind = analysis_kind_for_round(target_round)
                if kind == "deep":
                    messages = self.plugin.storage.get_completed_rounds(user_id, 10, target_round)
                    messages = [m for m in messages if m["completed_round"] >= targets[0] - 1]
                    if len(messages) < 12:
                        return False, "incomplete_cycle", None
                    rebuilt.round_sequence = target_round
                    outcome = await self.plugin.reflection.analyze_deep(
                        rebuilt,
                        messages,
                        persona_prompt=self.plugin._persona_by_user.get(user_id, ""),
                        relationship_role=relationship_role,
                    )
                else:
                    messages = self.plugin.reflection_service.light_messages(user_id, target_round, rebuilt)
                    if not messages:
                        return False, "incomplete_cycle", None
                    rebuilt.round_sequence = target_round
                    outcome = await self.plugin.reflection.analyze_light(
                        rebuilt,
                        messages,
                        target_round,
                        relationship_role=relationship_role,
                    )
                if outcome.value is None:
                    return (
                        False,
                        f"{kind}_analysis_invalid_at_round_{target_round}",
                        None,
                    )
                if kind == "deep":
                    decision = apply_deep_evidence(
                        rebuilt,
                        outcome.value,
                        target_round,
                        is_bonded=relationship_role == "bonded",
                    )
                    signal = decision.get("pattern", "none")
                    confidence = outcome.value.confidence
                else:
                    decision = apply_light_evidence(
                        rebuilt,
                        outcome.value,
                        target_round,
                        is_bonded=relationship_role == "bonded",
                    )
                    signal = decision.get("signal", "none")
                    confidence = outcome.value.confidence
                    rebuilt.remember_light_analysis(
                        LightAnalysisRecord(
                            source_round=target_round,
                            status="none" if signal == "none" else "signal",
                            signal=signal,
                            confidence=confidence,
                            evidence=outcome.value.evidence,
                            reminder=str(decision.get("reminder") or ""),
                            analyzed_at=time.time(),
                            prompt_version=str(outcome.trace.get("prompt_version") or ""),
                            code_decision=decision,
                        )
                    )
                last_model_trace = dict(outcome.trace)
                steps.append(
                    {
                        "round": target_round,
                        "kind": kind,
                        "prompt_version": outcome.trace.get("prompt_version", ""),
                        "prompt_chars": outcome.trace.get("prompt_chars"),
                        "usage": outcome.trace.get("usage", {}),
                        "model_tags": outcome.trace.get("model_tags", {}),
                        "code_decision": decision,
                    }
                )

            rebuilt.round_sequence = max_round
            rebuilt.last_analysis_kind = "rebuild"
            rebuilt.last_analysis_round = targets[-1]
            rebuilt.last_analysis_status = "applied"
            rebuilt.last_analysis_signal = signal
            rebuilt.last_analysis_confidence = confidence
            rebuilt.last_analysis_note = "保留消息的档案重建已由模型观察与代码裁决完成"
            rebuilt.last_analysis_at = time.time()
            rebuilt.last_analysis_trace = {
                **last_model_trace,
                "kind": "rebuild",
                "operation_version": "rebuild-v2",
                "steps": steps[-6:],
                "code_decision": {
                    "message_count": self.plugin.storage.get_message_revision(user_id)[0],
                    "first_round": targets[0] - 1,
                    "analysis_calls": len(targets),
                    "round_sequence": max_round,
                    "atomic_replace": True,
                },
            }

            async with self.plugin._response_lock(user_id):
                if self.profile_revision(user_id) != version:
                    return False, "profile_changed", None
                if preview:
                    self._previews[user_id] = _RebuildPreview(uuid.uuid4().hex, version, time.monotonic() + 300, rebuilt)
                    return True, "", rebuilt
                if not self.plugin.storage.replace_state_if_revision(user_id, revision, rebuilt.to_dict()):
                    return False, "atomic_replace_conflict", None
            return True, "", rebuilt

    def state_payload(
        self,
        state: RelationshipState,
        resolution: PersonaResolution | None = None,
    ) -> dict[str, Any]:
        """组装前端档案载荷：状态快照 + 身份/绑定/阶段/投影预览。"""
        persona = resolution or PersonaResolution(error="persona_not_resolved")
        bond_debug = self.plugin.persona.bond_debug_payload(state, persona)
        payload = state.to_dict()
        umo, owner = self.plugin.storage.profile_owner(state.user_id)
        payload.update(self.identity_parts(umo))
        payload["legacy"] = bool(self.plugin.persona.scoped and not owner)
        payload.update(bond_debug)
        enabled = self.plugin.storage.is_user_enabled(state.user_id)
        payload["enabled"] = enabled
        payload["active_injection"] = bool(self.plugin.plugin_config.active and enabled and not payload["legacy"])
        payload["profile_revision"] = self.profile_revision(state.user_id)
        payload["rebuild_plan"] = self.rebuild_plan(state.user_id)
        payload["analysis_enabled"] = self.plugin.can_analyze(state.user_id)
        payload["relationship_stage"] = state.relationship_stage
        payload["effective_relationship_stage"] = (
            "familiar"
            if bond_debug["relationship_role"] == "former" and state.relationship_stage in {"long_familiar", "close"}
            else state.relationship_stage
        )
        payload["relationship_semantics"] = state.relationship_semantics
        payload["companion_protocol_version"] = COMPANION_PROTOCOL_VERSION
        payload["next_compiled_preview"] = (
            self.plugin.context_builder.build(
                state,
                max_chars=self.plugin.plugin_config.max_context_chars,
                next_round=state.round_sequence + 1,
                relationship_role=str(bond_debug["relationship_role"] or "unbound"),
            )
            if enabled and not payload["legacy"]
            else ""
        )
        return payload

    @staticmethod
    def identity_parts(user_id: str) -> dict[str, str]:
        """把 UMO 拆分为平台、会话类型与目标 ID 等展示字段。"""
        parts = user_id.split(":", 2)
        if len(parts) < 3:
            return {
                "umo": user_id,
                "platform": "",
                "session_type": "",
                "session_target": user_id,
                "session_id": user_id,
                "sender_id": user_id,
            }
        platform, session_type, session_target = parts
        return {
            "umo": user_id,
            "platform": platform,
            "session_type": session_type,
            "session_target": session_target,
            "session_id": user_id,
            "sender_id": session_target,
        }
