from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from astrbot.api import logger

try:
    from astrbot.core import sp
except ImportError:
    sp = None


@dataclass(frozen=True)
class PersonaResolution:
    """人格解析结果：命中的人格 ID、来源与失败原因。"""

    persona_id: str = ""
    source: str = "none"
    error: str = ""
    prompt: str = field(default="", repr=False, compare=False)


class PersonaService:
    """人格解析与正式关系判定：跟随 AstrBot 会话/默认人格，维护绑定状态。"""

    def __init__(self, plugin) -> None:
        """持有插件引用，按需访问 context、storage 与运行时配置。"""
        self.plugin = plugin

    @property
    def scoped(self) -> bool:
        """兼容不提供人格服务的老宿主；服务存在但解析失败不算无人格服务。"""
        return hasattr(self.plugin.context, "persona_manager")

    async def resolve_persona_id(self, user_id: str, platform_name: str = "") -> PersonaResolution:
        """与 4.30 的主请求共用选择器；只有缺少该接口的宿主才查旧会话。"""
        umo = str(user_id or "").strip()
        if not umo:
            return PersonaResolution(error="umo_missing")
        manager = getattr(self.plugin.context, "persona_manager", None)
        selector = getattr(manager, "resolve_selected_persona", None)
        if callable(selector):
            try:
                selected, persona, special = await selector(
                    umo=umo,
                    platform_name=platform_name or umo.partition(":")[0],
                )
            except Exception:  # noqa: BLE001 - 不同版本宿主异常均不能回退到过期身份
                logger.debug("[CLV2] 无法确认当前有效人格")
                return PersonaResolution(source="effective", error="resolution_failed")
            selected = str(selected or "").strip()
            if not selected or selected == "[%None]":
                return PersonaResolution(source="effective", error="persona_missing")
            if special and selected == "_chatui_default_":
                return PersonaResolution(selected, "webchat")
            if not persona:
                return PersonaResolution(source="effective", error="persona_not_found")
            return PersonaResolution(selected, "effective", prompt=self._prompt(persona))
        if not self.scoped:
            return PersonaResolution(source="standalone")
        if sp is None:
            return PersonaResolution(error="service_provider_unavailable")
        try:
            session_config = (
                await sp.get_async(
                    scope="umo",
                    scope_id=umo,
                    key="session_service_config",
                    default={},
                )
                or {}
            )
            if not isinstance(session_config, dict):
                return PersonaResolution(
                    source="session_override",
                    error="session_config_invalid",
                )
            session_persona = str(session_config.get("persona_id") or "").strip()
            if session_persona:
                return await self.validated_persona(session_persona, "session_override")

            conversation_manager = getattr(self.plugin.context, "conversation_manager", None)
            if conversation_manager is not None:
                conversation_id = await conversation_manager.get_curr_conversation_id(umo)
                if conversation_id is not None:
                    conversation = await conversation_manager.get_conversation(umo, conversation_id)
                    conversation_persona = str(getattr(conversation, "persona_id", "") or "").strip()
                    if conversation_persona:
                        return await self.validated_persona(conversation_persona, "conversation")

            persona_manager = getattr(self.plugin.context, "persona_manager", None)
            if persona_manager is None:
                return PersonaResolution(error="persona_manager_unavailable")
            default_persona = await persona_manager.get_default_persona_v3(umo=umo)
            if not default_persona:
                return PersonaResolution(source="default", error="persona_missing")
            if isinstance(default_persona, dict):
                persona_id = str(default_persona.get("name") or default_persona.get("persona_id") or "").strip()
            else:
                persona_id = str(getattr(default_persona, "name", "") or getattr(default_persona, "persona_id", "") or "").strip()
            if not persona_id or persona_id == "[%None]":
                return PersonaResolution(source="default", error="persona_missing")
            return PersonaResolution(persona_id, "default", prompt=self._prompt(default_persona))
        except Exception as exc:  # noqa: BLE001 - 兼容旧宿主的人格服务，故障时不猜身份
            logger.debug("[CLV2] 人格解析失败: %s", type(exc).__name__)
            return PersonaResolution(error="resolution_failed")

    async def validated_persona(self, persona_id: str, source: str) -> PersonaResolution:
        """校验候选人格 ID 是否真实存在，并记录其来源。"""
        candidate = str(persona_id or "").strip()
        if not candidate or candidate == "[%None]":
            return PersonaResolution(source=source, error="persona_missing")
        persona_manager = getattr(self.plugin.context, "persona_manager", None)
        if persona_manager is None:
            return PersonaResolution(source=source, error="persona_manager_unavailable")
        resolver = getattr(persona_manager, "get_persona_v3_by_id", None)
        if callable(resolver):
            try:
                persona = resolver(candidate)
                if persona:
                    return PersonaResolution(candidate, source, prompt=self._prompt(persona))
                return PersonaResolution(source=source, error="persona_not_found")
            except Exception as exc:  # noqa: BLE001 - 兼容旧宿主的人格服务，故障时不猜身份
                logger.debug("[CLV2] 人格主查询失败: %s", type(exc).__name__)
                return PersonaResolution(source=source, error="persona_lookup_failed")
        getter = getattr(persona_manager, "get_persona", None)
        if callable(getter):
            try:
                persona = await getter(candidate)
                if persona:
                    return PersonaResolution(candidate, source, prompt=self._prompt(persona))
            except Exception as exc:  # noqa: BLE001 - 兼容旧宿主的人格服务，故障时不猜身份
                logger.debug("[CLV2] 人格回退查询失败: %s", type(exc).__name__)
        return PersonaResolution(source=source, error="persona_not_found")

    @staticmethod
    def _prompt(persona: Any) -> str:
        text = persona.get("prompt") if isinstance(persona, dict) else getattr(persona, "prompt", "")
        return str(text or "").strip()[:2000]

    async def for_profile(self, profile_id: str) -> PersonaResolution:
        """后台、回放和管理页使用已归档的身份，不能跟随窗口事后换人。"""
        umo, owner = self.plugin.storage.profile_owner(profile_id)
        if owner:
            return PersonaResolution(owner, "profile")
        if self.scoped:
            return PersonaResolution(source="legacy", error="owner_unconfirmed")
        return await self.resolve_persona_id(umo)

    async def for_event(self, event, umo: str, *, create: bool) -> tuple[str, PersonaResolution]:
        current = await self.resolve_persona_id(umo, self.plugin._event_value(event, "get_platform_name"))
        if not current.persona_id:
            if self.scoped or self.plugin.storage.profile_owner(umo)[1]:
                return "", current
            return umo, current
        return self.plugin.storage.profile_for(umo, current.persona_id, create=create), current

    def relationship_role(
        self,
        state,
        resolution: PersonaResolution,
    ) -> str:
        """按正式绑定与历史关系判定当前窗口的角色。"""
        if not resolution.persona_id:
            return "unbound"
        bond = self.plugin.storage.get_bond(resolution.persona_id)
        umo, owner = self.plugin.storage.profile_owner(state.user_id)
        if owner and owner != resolution.persona_id:
            return "unbound"
        if bond and str(bond.get("user_id") or "") == umo:
            return "bonded"
        if state.former_bond:
            return "former"
        if bond:
            return "other"
        return "unbound"

    def bond_debug_payload(
        self,
        state,
        resolution: PersonaResolution,
    ) -> dict[str, Any]:
        """生成关系档案调试所需的人格与绑定摘要。"""
        bond = self.plugin.storage.get_bond(resolution.persona_id) if resolution.persona_id else None
        role = self.relationship_role(state, resolution)
        status = {
            "bonded": "bound_current",
            "other": "occupied_elsewhere",
            "former": "former",
            "unbound": ("unresolved" if not resolution.persona_id else "unbound"),
        }[role]
        return {
            "persona_id": resolution.persona_id,
            "persona_source": resolution.source,
            "persona_error": resolution.error,
            "bond_status": status,
            "relationship_role": role,
            "bond_user_id": str(bond.get("user_id") or "") if bond else "",
            "bond_bound_at": float(bond.get("bound_at") or 0) if bond else 0,
        }

    def remember(self, user_id: str, resolution: PersonaResolution) -> None:
        """只使用角色卡或显式参考，不从已混入工具、记忆等内容的 system_prompt 取样。"""
        prompt = self.plugin.plugin_config.persona_prompt or resolution.prompt
        if prompt:
            self.plugin._persona_by_user[user_id] = prompt
        else:
            self.plugin._persona_by_user.pop(user_id, None)
