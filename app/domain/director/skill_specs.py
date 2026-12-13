"""Director Agent 技能语义规则与参数契约（单一来源）。

本文件集中声明导演 Agent 可用的全部技能及其选择语义，供调试与评审时
直接对照，而无需深入 LangGraph 编排代码。每个条目包含：

- ``name``：技能标识，与注册和执行时的 skill 名称一致。
- ``description``：提交给模型的语义规则（模型据此决定是否选择该技能）。
- ``phases``：允许出现的阶段（generation / confirmation）。
- ``mutates``：是否在确认阶段变更持久状态（生成阶段禁止变更）。
- ``arguments_model``：参数 JSON Schema 的来源。

运行时请通过 :func:`get_director_skill_specs` 获取条目，避免本模块在
导入期被 LangGraph 缓存副作用所影响。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    create_model,
    model_validator,
)

from app.domain.director.schemas import (
    DirectorPhase,
)
from app.domain.npc_profile.schemas import (
    NPC_PERSONALITY_TRAIT_MAX_LENGTH,
    NPCDisclosureLevel,
)
from app.domain.world_setting.schemas import SettingKind


# ---------------------------------------------------------------------------
# 参数模型
# ---------------------------------------------------------------------------


#: 披露等级维度（复用 view_mode 三级语义）：remote < face_to_face < intimate。
NPCViewMode = NPCDisclosureLevel

#: 无论何种披露等级都必须保留的身份/来源键。
NPC_VIEW_ALWAYS_KEPT = frozenset({"source", "npc_id", "draft_id", "name"})


class TriggerEventArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1)
    actors: list[str] = Field(
        max_length=6,
        description=(
            "必填：本轮让事件中哪些具名演员出场；空数组 [] 明确表示不安排 NPC。"
            "只列出的演员进入本轮'安排参与人物'，供 Composer 补齐档案、确认端识别身份；"
            "未列出的演员不会自动入场。空白姓名或不在事件演员表内的姓名会拒绝整个请求。"
        ),
    )


class KnownAbilitySpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=25, description="能力或特长名称（<=25字，建议<=10字）")
    description: str = Field(min_length=1, max_length=180, description="能力简要说明（<=180字，建议<=60字）")


class SpontaneousNPCSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(
        min_length=1,
        max_length=40,
        description="角色姓名（<=40字，不得与既有登场 NPC、别名、主角姓名或现有 drafts 重名）",
    )
    role: str = Field(
        min_length=1,
        max_length=100,
        description="身份或职业定位（<=100字，建议<=20字）",
    )
    appearance: str = Field(
        min_length=1,
        max_length=300,
        description="外貌、体型、服饰与特征描写（<=300字，建议<=100字）",
    )
    personality_trait: str = Field(
        min_length=1,
        max_length=NPC_PERSONALITY_TRAIT_MAX_LENGTH,
        description=f"核心性格特质标签（<={NPC_PERSONALITY_TRAIT_MAX_LENGTH}字，建议10-20字）",
    )
    known_abilities: list[KnownAbilitySpec] = Field(
        default_factory=list,
        max_length=5,
        description="简要已知能力或专业技能（最多5项）",
    )


class IntroduceNPCArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    npc_id: str | None = Field(
        default=None,
        description="从 resources.drafts 中选取的准备好的 NPC 草稿 ID",
    )
    spontaneous: SpontaneousNPCSpec | None = Field(
        default=None,
        description="仅当 resources.drafts 中无匹配当前突发情境的存货时，填写的即兴人物卡",
    )
    view_mode: NPCViewMode = Field(
        description=(
            "选择该 NPC 首次披露的等级。起用已准备草稿时可选 remote/face_to_face/intimate；"
            "即兴新建 NPC（spontaneous）必须且只能使用 face_to_face（初次当面接触）。"
        ),
    )

    @model_validator(mode="after")
    def _validate_mutually_exclusive(self) -> IntroduceNPCArguments:
        if self.npc_id is not None and not self.npc_id.strip():
            self.npc_id = None
        has_id = self.npc_id is not None
        has_spontaneous = self.spontaneous is not None
        if has_id == has_spontaneous:
            raise ValueError(
                "introduce_npc requires exactly one of 'npc_id' (from resources.drafts) "
                "or 'spontaneous' (for JIT creation)"
            )
        if has_spontaneous and self.view_mode != "face_to_face":
            raise ValueError(
                "spontaneous NPC introduction requires view_mode 'face_to_face' "
                "(remote and intimate are not permitted for spontaneous creation)"
            )
        return self


class RevealNPCSecretArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    npc_id: str = Field(min_length=1)


class SettingRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: SettingKind
    setting_description: str = Field(
        min_length=1,
        max_length=500,
        description="描述 setting 本身，而不是 npc 和 事件"
    )
    matched_setting_id: str | None = None


class CreateNPCArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    setting_requirements: list[SettingRequirement] = Field(
        min_length=1,
        max_length=1,
    )


class MaintainEventArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1)
    tasks: list[Literal["update_situation", "resolve"]] = Field(min_length=1, max_length=2)
    fact_changes: str = Field(description=(
        "本轮已确认剧情中，后续处理该事件必须依据的重要事实变化。"
        "说明发生了什么变化；没有重要事实变化时填空字符串。"
    ))

    @model_validator(mode="after")
    def _unique_tasks(self):
        if len(self.tasks) != len(set(self.tasks)):
            raise ValueError("maintenance tasks must be unique")
        return self


def maintain_event_arguments(events) -> type[BaseModel]:
    variants = [
        create_model(
            f"MaintainEvent{index}", __base__=MaintainEventArguments,
            event_id=(Literal[event.event_id], Field(description="要维护的事件 ID")),
            tasks=(list[Literal["resolve"]] if event.stage == "staged"
                   else list[Literal["update_situation", "resolve"]],
                   Field(min_length=1, max_length=1 if event.stage == "staged" else 2)),
        )
        for index, event in enumerate(events) if event.is_active()
    ]
    if not variants:
        raise ValueError("event maintenance requires an active event")
    return variants[0] if len(variants) == 1 else RootModel[Union[tuple(variants)]]



# ---------------------------------------------------------------------------
# 技能语义规则
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DirectorSkillSpec:
    """一个导演技能的选择语义与参数契约。"""

    name: str
    description: str
    phases: frozenset[DirectorPhase]
    mutates: bool
    arguments_model: type[BaseModel]
    input_targets: dict[str | tuple[str, ...], int] = field(default_factory=dict)
    max_requests_per_batch: int | None = None
    prompt_rules: dict[str, str] = field(default_factory=dict)


_GENERATION: frozenset[DirectorPhase] = frozenset({"generation"})
_CONFIRMATION: frozenset[DirectorPhase] = frozenset({"confirmation"})


_CREATION_SETTING_RULES = {
    "creation_setting_reference": "\n    - `create_npc` 通过 `setting_requirements` 声明创作所依托的 Setting。",
    "creation_setting_rules": """\n\n创作目标与 Setting 需求声明：
    当你调用 `create_npc` 时，在 `arguments.setting_requirements` 中声明该创作所依托的 1 个 Setting：
    - 每一项都填写 `kind` （类型包括 location/faction/item/lore）与该 Setting 本身的 `setting_description`（描述这个 Setting 是什么、为何它是这个人的土壤，而非描述 NPC 或事件；必须符合 `kind`）。
    - 如果这一项能直接命中 `resources.settings` 中已有的某个 Setting，将其 `matched_setting_id` 原样填入；**此时必须填真实的 ID，绝对禁止错填、乱填或编造不存在的 ID**。
    - 如果设定库中暂时没有合适的 Setting，将这一项的 `matched_setting_id` 留空（`null`）。把留空视为完全正常、正当的创作操作。
    - `create_npc` 使用结构化 guidance（含 name、purpose、description 三字段），其中 `name` 填角色姓名、`purpose` 填剧情目的、`description` 只填一行以内的简短背景设想。""",
}


_DIRECTOR_SKILL_SPECS: tuple[DirectorSkillSpec, ...] = (
    DirectorSkillSpec(
        name="trigger_event",
        description=(
            "切入 staged 事件。只要玩家未明显离开可触达范围，默认本轮按 entry_point 积极切入。"
            "actors 仅选本轮出场的事件演员姓名。guidance 说明现场变化，保留主角的应对自由。"
        ),
        phases=_GENERATION,
        mutates=False,
        arguments_model=TriggerEventArguments,
        prompt_rules={"trigger_event_rules": """\n\n事件切入规则：
- 针对 `resources.events` 中的 `staged` 事件，只要玩家本轮输入没有明显离开该事件可触达的范围，就默认积极调用 `trigger_event`，按 `entry_point` 在本轮把事态摆到主角面前；不要因为“主角还没主动靠近”而放弃切入。
- `trigger_event` 的 `actors` 只填写本轮实际出场的事件演员姓名；空数组 `[]` 明确表示不安排任何演员入场。不得填写演员表之外或空白的姓名。
- `guidance` 要基于事件的 `conflict_core` 与 `entry_point`，在 `current_situation` 之上写清现场如何推进出新一步动作或变数，保留主角的应对自由。"""},
        max_requests_per_batch=1,
    ),
    DirectorSkillSpec(
        name="introduce_npc",
        description=(
            "将一名新 NPC 首次引入本轮场景。适用场景：你规划该角色在场景中初次出现（登场或提及）。"
            "优先使用 resources.drafts 中的 npc_id 起用准备好的草稿；"
            "仅当 drafts 中无任何匹配当前场景的人物时，才允许使用 spontaneous 即兴提供轻量人物卡。"
            "resources.npcs 中的已登场 NPC 禁止再引入。"
            "view_mode 是该 NPC 首次披露授权：起用草稿时可选 remote/face_to_face/intimate；"
            "即兴新建（spontaneous）必须且只能使用 face_to_face（初次当面接触）。"
        ),
        phases=_GENERATION,
        mutates=False,
        arguments_model=IntroduceNPCArguments,
        max_requests_per_batch=5,
        input_targets={
            ("spontaneous", "name"): 40,
            ("spontaneous", "personality_trait"): 40,
            ("spontaneous", "known_abilities", "name"): 20,
            ("spontaneous", "known_abilities", "description"): 120,
        },
        prompt_rules={
            "introduce_npc_rules": """\n\nNPC 引入与资源管理规则：
- `resources.drafts`：尚未登场的 prepared 导演 NPC 草稿。
  - Draft-First 优先法则：当本轮需要引入新 NPC 且 `resources.drafts` 中存在能匹配当前情境的草稿时，必须优先使用 `npc_id` 引入草稿！严禁弃用可用草稿而随意捏造同质化即兴角色。
  - 标有 `authored_prepared` 的作者候场人物仅在适合实际登场时安排。调用 `introduce_npc` 时指导其如何入场，避免只在传闻里提及。
  - 即兴新建：仅当 `resources.drafts` 为空，或现存草稿的身份/阵营完全无法匹配场景时，才允许填写 `spontaneous` 字段即兴提供轻量人物卡。
  - `view_mode` 是该 NPC 首次披露授权：起用草稿时可选 `remote`/`face_to_face`/`intimate`；即兴新建（`spontaneous`）必须且只能使用 `face_to_face`（初次当面接触）。
- `resources.npcs`：已登场的普通 NPC 档案（`source: "npc_profile"`），严禁对已登场 NPC 重复调用 `introduce_npc`；每条携带 `disclosure_level`（`remote` < `face_to_face` < `intimate`）。""",
        },
    ),
    DirectorSkillSpec(
        name="reveal_npc_secret",
        description=(
            "向 Composer 揭露某位已有 NPC 档案中的 hidden_secret，"
            "授权本回合及后续正文使用该秘密。"
        ),
        phases=_GENERATION,
        mutates=False,
        arguments_model=RevealNPCSecretArguments,
        prompt_rules={
            "reveal_npc_secret_rules": """\n\n`reveal_npc_secret` 专用于把已有 NPC 档案中的 `hidden_secret` 授权给本轮正文使用。
- 适用时机：当剧情推进到该 NPC 的隐藏秘密适合松动、试探、逼问、交易或败露的关键节点时调用。
- 面对追问或局势升级时，优先调用本技能消费角色已有的 `hidden_secret` 推动剧情，而不是在 `guidance` 中即兴编造后续或线索。
- 在 `guidance` 中说明该秘密如何通过剧情自然流露，避免让正文生硬旁白全盘托出；没有合适时机时不要强行揭露。""",
        },
    ),
    DirectorSkillSpec(
        name="create_npc",
        description=(
            "基于未来可能的剧情需求，在幕后招募一名新的导演 NPC 草案。"
            "在 arguments.setting_requirements 中声明该人物真实生活依托的 1 个 Setting："
            "命中已有 Setting 时填其 matched_setting_id，否则该项留空。"
            "在 guidance 中，name 填写你要为该角色设定的专有姓名；purpose 填写其系统功能或剧情目的（50字以内）；"
            "description 填写背景，性格和设想。"
        ),
        phases=_CONFIRMATION,
        mutates=True,
        arguments_model=CreateNPCArguments,
        prompt_rules={
            **_CREATION_SETTING_RULES,
            "create_npc_rules": "\n    - `create_npc` 专用于在幕后凭空招募全新的备用棋子存入 `resources.drafts`，绝不用于正文已出场角色（正文角色已在生成端由 `introduce_npc` 权威引入并由系统自动入库）。",
        },
    ),
    DirectorSkillSpec(
        name="maintain_event",
        description=(
            "本轮出现后续处理事件必须依据的重要事实、已有事实不再成立、"
            "主角已脱离冲突或核心冲突已经收束时，调用本技能。"
            "event_id 选择事件，tasks 选择处理事项，fact_changes 描述重要事实变化；"
            "guidance 说明选择这些操作的原因。"
            "update_situation 更新事件的重要已发生事实；resolve 结束事件。"
        ),
        phases=_CONFIRMATION,
        mutates=True,
        arguments_model=MaintainEventArguments,
        prompt_rules={
            "maintain_event_rules": """\n\n事件维护的事实依据与收束边界：
    维护已有事件时，区分已经发生的事实与对事件走向的判断。fact_changes 描述正文确认的重要事实变化，guidance 说明操作选择的原因。以事件为单位说明，省去场景中的零碎动作和日常互动。创作背景与未来安排的权限用于创建任务，维护任务依据已确认剧情，保留事实实际成立的范围。
    对照 `stakes_and_resolution.resolution_criteria` 判断收束。局部冲突结束、主角主动或被迫脱离冲突、或尚未切入的事件已彻底失去接触机会时，选择 `resolve`。仅 active 事件可以更新当前事实。""",
        },
    ),
)


def get_director_skill_specs() -> tuple[DirectorSkillSpec, ...]:
    """返回全部技能语义规则（新增条目时应同时补充本函数返回值）。"""
    return _DIRECTOR_SKILL_SPECS


def register_skill(
    service,
    name: str,
    *,
    handler,
    arguments_validator=None,
    batch_validator=None,
    arguments_model=None,
    description=None,
) -> None:
    """Register a skill using its semantic spec declared in this module."""
    spec = next(
        (item for item in _DIRECTOR_SKILL_SPECS if item.name == name),
        None,
    )
    if spec is None:
        raise ValueError(f"unknown director skill spec: {name}")
    service.register(
        name=spec.name,
        description=description if description is not None else spec.description,
        phases=set(spec.phases),
        mutates=spec.mutates,
        arguments_model=arguments_model or spec.arguments_model,
        handler=handler,
        arguments_validator=arguments_validator,
        max_requests_per_batch=spec.max_requests_per_batch,
        batch_validator=batch_validator,
        input_targets=spec.input_targets,
        prompt_rules=spec.prompt_rules,
    )
