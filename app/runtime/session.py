from collections import OrderedDict
from contextlib import contextmanager
import copy
from dataclasses import dataclass, field
import threading
from typing import Any, Callable, Generic, Protocol, TypeVar

from app.domain.action.schemas import ActionParseResult, Anchor
from app.domain.context_facts.schemas import (
    RetrievedContext,
    ContextHistoryEvidenceSet,
    ContextSearchPlan,
)
from app.domain.continuity.schemas import ContinuitySelection
from app.domain.npc_profile.schemas import NPCProfile, NPCProfileDirectorView
from app.domain.core_memory import InitConfig
from app.domain.current_state import CurrentState
from app.domain.director.schemas import DirectorStageResult
from app.domain.narrative_composer.schemas import NarrativeComposerContext
from app.domain.plot_outline.schemas import PlotOutlineResult
from app.runtime.settings import CampaignRules
from app.domain.roll_modifier.schemas import RollModifierBatch
from app.domain.scene_writer.schemas import SceneWriterResult
from app.domain.short_term_memory import ShortTermMemory
from app.domain.action_judgment.schemas import PlayerTurnResolution
from app.runtime.paths import (
    CampaignPaths,
    default_campaign_paths,
)
from app.runtime.campaign_open import open_campaign_resources
from app.runtime.services import RuntimeServices
from app.runtime.uow import CampaignUnitOfWork
from app.runtime.operations import OperationManager
from app.runtime.model_config import _CONFIG_WRITE_LOCK, effective_gateway_factory
from app.core.client_error import ClientValidationError
from app.core.diagnostics import NullDiagnosticLogger
from app.runtime.serialization import model_data
from app.runtime.turn_history import CampaignHistory


GENERATION_PREFIX_VERSION = 3


@dataclass(frozen=True)
class RejectedInput:
    epoch: int
    user_input: str
    rules: CampaignRules
    extraction: ActionParseResult
    token_usage: dict[str, Any] | None

    def matches(self, epoch: int, user_input: str, rules: CampaignRules) -> bool:
        return (self.epoch, self.user_input, self.rules) == (epoch, user_input, rules)


@dataclass
class GenerationPrefixSnapshot:
    action_parse_result: Any
    raw_action_parse_result: Any
    action_self_check_result: Any
    retrieved_context: RetrievedContext | None
    context_search_plan: Any
    context_history_evidence: Any
    continuity_selection: Any
    context_fact_npc_profiles: list
    matched_anchors: list
    action_npc_profiles: list
    action_npc_director_views: list
    touched_event_candidates: list
    modifier_batch: Any | None = None
    has_fallback: bool = False
    verbatim_turn_indices: tuple[int, ...] | None = None
    version: int = GENERATION_PREFIX_VERSION


class GenerationPrefixCache:
    def __init__(self, max_size: int = 16) -> None:
        self.epoch = 0
        self._max_size = max_size
        self._cache: OrderedDict[tuple[int, str, CampaignRules], GenerationPrefixSnapshot] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, epoch: int, user_input: str, rules: CampaignRules) -> GenerationPrefixSnapshot | None:
        with self._lock:
            key = (epoch, user_input, rules)
            if key not in self._cache:
                return None
            snapshot = self._cache.pop(key)
            self._cache[key] = snapshot
            return copy.deepcopy(snapshot)

    def set(self, epoch: int, user_input: str, rules: CampaignRules, snapshot: GenerationPrefixSnapshot) -> None:
        if snapshot.has_fallback:
            return
        with self._lock:
            key = (epoch, user_input, rules)
            if key in self._cache:
                self._cache.pop(key)
            elif len(self._cache) >= self._max_size:
                self._cache.popitem(last=False)
            self._cache[key] = copy.deepcopy(snapshot)

    def invalidate(self) -> None:
        with self._lock:
            self.epoch += 1
            self._cache.clear()


@dataclass
class PendingTurn:
    turn_id: str
    group_id: str
    version_index: int
    user_input: str
    rules: CampaignRules
    state_before: CurrentState
    context: NarrativeComposerContext
    outline: PlotOutlineResult
    scene_result: SceneWriterResult
    director_stage: DirectorStageResult | None = None
    player_resolution: PlayerTurnResolution = field(
        default_factory=PlayerTurnResolution
    )
    turn_index: int = 1
    short_term_memory: ShortTermMemory | None = None
    confirmation_cache: dict[str, Any] = field(default_factory=dict)
    original_scene_text: str | None = None
    token_usage: dict[str, Any] | None = None
    director_log_entry: dict[str, Any] | None = None
    prefix_snapshot: GenerationPrefixSnapshot | None = None


@dataclass
class PendingOpening:
    turn_id: str
    group_id: str
    version_index: int
    initialization_fingerprint: str
    config: InitConfig
    rules: CampaignRules
    current_state: CurrentState
    scene_result: SceneWriterResult
    confirmation_cache: dict[str, Any] = field(default_factory=dict)
    original_scene_text: str | None = None
    token_usage: dict[str, Any] | None = None


_T = TypeVar("_T", bound="_PendingItem")


class _PendingItem(Protocol):
    turn_id: str
    group_id: str
    version_index: int


class _PendingRepository(Generic[_T]):
    """Thread-safe owner of pending items for one campaign."""

    def __init__(self) -> None:
        self._items: dict[str, _T] = {}
        self._lock = threading.RLock()
        self._on_add = None
        self._on_remove = None

    def configure_callbacks(self, *, on_add=None, on_remove=None) -> None:
        self._on_add = on_add
        self._on_remove = on_remove

    def get(self, turn_id: str) -> _T | None:
        with self._lock:
            return self._items.get(turn_id)

    def __contains__(self, turn_id: str) -> bool:
        return self.get(turn_id) is not None

    def add(self, pending: _T) -> None:
        with self._lock:
            self._items[pending.turn_id] = pending
        try:
            if self._on_add:
                self._on_add(pending)
        except BaseException:
            with self._lock:
                if self._items.get(pending.turn_id) is pending:
                    self._items.pop(pending.turn_id, None)
            raise

    def variants(self, group_id: str) -> list[_T]:
        with self._lock:
            return sorted(
                (
                    pending
                    for pending in self._items.values()
                    if pending.group_id == group_id
                ),
                key=lambda pending: pending.version_index,
            )

    def values(self) -> list[_T]:
        with self._lock:
            return list(self._items.values())

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def discard_group(self, group_id: str) -> None:
        with self._lock:
            turn_ids = [
                pending.turn_id
                for pending in self._items.values()
                if pending.group_id == group_id
            ]
            for turn_id in turn_ids:
                self._items.pop(turn_id, None)
        if self._on_remove:
            self._on_remove(turn_ids)

    def remove(self, turn_id: str) -> None:
        with self._lock:
            removed = self._items.pop(turn_id, None)
        if removed is not None and self._on_remove:
            self._on_remove([turn_id])

    def restore(self, pending: _T) -> None:
        with self._lock:
            self._items[pending.turn_id] = pending

    def clear(self, *, discard: bool = False) -> None:
        with self._lock:
            turn_ids = list(self._items)
            self._items.clear()
        if discard and self._on_remove:
            self._on_remove(turn_ids)


class PendingTurnRepository(_PendingRepository[PendingTurn]):
    """Thread-safe owner of pending generation variants for one campaign."""


class PendingOpeningRepository(_PendingRepository[PendingOpening]):
    """Thread-safe owner of pending openings for one campaign."""

    def remove(self, turn_id: str) -> None:
        with self._lock:
            self._items.pop(turn_id, None)
        if self._on_remove:
            self._on_remove([turn_id])


class CampaignRuntime:
    """Mutable runtime resources scoped to one campaign."""

    def __init__(
        self,
        campaign_id: str = "default",
        *,
        paths: CampaignPaths | None = None,
        stores: CampaignUnitOfWork | None = None,
        gateway_factory: Callable | None = None,
        max_workers: int = 2,
    ) -> None:
        self.campaign_id = campaign_id
        self.paths = paths or default_campaign_paths()
        if self.paths is None:
            raise ClientValidationError("请先创建或导入存档。")
        if stores is None:
            opened = open_campaign_resources(self.paths)
            self.history = opened.history
            self.stores = opened.stores
            self.initialization = opened.initialization
        else:
            self.stores = stores
            self.history = CampaignHistory(self.paths.data_dir)
            self.history.recover_interrupted()
            from app.runtime.initialization import InitializationStore

            self.initialization = InitializationStore(self.paths.initialization_json)
        self.gateway_factory = gateway_factory or effective_gateway_factory()
        set_session_id = getattr(self.gateway_factory, "set_session_id", None)
        if set_session_id is not None:
            set_session_id(campaign_id)
        self.diagnostics = getattr(
            self.gateway_factory,
            "diagnostic_logger",
            NullDiagnosticLogger(),
        )
        self._max_workers = max_workers
        self.pending_turns = PendingTurnRepository()
        self.pending_openings = PendingOpeningRepository()
        self.operations = OperationManager(
            campaign_id,
            max_workers=max_workers,
            diagnostics=self.diagnostics,
        )
        # Runtime-local generation key for the prefix cache.
        self.generation_prefix_cache = GenerationPrefixCache(max_size=16)
        self.rejected_input: RejectedInput | None = None
        self._rebuild_runtime_services()
        self._confirmation_lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._saving = False
        self._on_save_played = None
        self._configure_pending_persistence()
        self._restore_pending_transactions()

    def uow(self, *, write: bool = False) -> CampaignUnitOfWork:
        return CampaignUnitOfWork(self.paths, write=write)

    @contextmanager
    def save_task(self, *, reject_active_operations: bool = True):
        """Reserve the save, drain accepted workers, then exclude synchronous access."""
        if not self._lifecycle_lock.acquire(blocking=False):
            raise ClientValidationError("Another save management task is already running")
        try:
            if reject_active_operations and self.has_active_operations():
                raise ClientValidationError(
                    "Current save has an active operation. Wait for it to finish."
                )
            previous = self._saving
            self._saving = True
            try:
                self.operations.wait_for_idle()
                with self._confirmation_lock:
                    yield
            finally:
                self._saving = previous
        finally:
            self._lifecycle_lock.release()

    def _run_offline_restore(self, fn: Callable[[], Any]) -> Any:
        """Close connections, install files, and reopen complete saved progress."""
        self.stores.close()
        restore_failure = None
        try:
            result = fn()
        except BaseException as exc:
            if self.history.get_control_state()["restore_target"] is not None:
                raise
            restore_failure = exc
        opened = open_campaign_resources(self.paths)
        self.history = opened.history
        self.stores = opened.stores
        self.initialization = opened.initialization
        self._rebuild_runtime_services()
        self._configure_pending_persistence()
        if restore_failure is not None:
            raise restore_failure
        return result

    def fail_confirmation(self, turn_id: str, exc: BaseException) -> None:
        """Record a rolled-back attempt, or finish cleanup for an already saved turn."""
        self.history.fail_confirmation(turn_id, exc)
        record = self.history.get_transaction(turn_id)
        if record is not None and record["status"] == "completed":
            try:
                self.history.complete_confirmation(turn_id, record["group_id"])
            finally:
                self.invalidate_generation_cache()
                for repository in (self.pending_turns, self.pending_openings):
                    repository.discard_group(record["group_id"])

    @property
    def confirmation_lock(self) -> threading.RLock:
        """Serialize commits inside this campaign while allowing other runtimes."""
        return self._confirmation_lock

    @contextmanager
    def campaign_access(self):
        """Keep a synchronous save request on the campaign it entered with."""
        with self.operation_submission(), self._confirmation_lock:
            yield

    @property
    def generation_cache_epoch(self) -> int:
        return self.generation_prefix_cache.epoch

    def invalidate_generation_cache(self) -> None:
        """Advance epoch and clear runtime-level generation prefix cache on canonical mutations."""
        self.generation_prefix_cache.invalidate()
        self.rejected_input = None

    def has_pending_content(self) -> bool:
        return bool(len(self.pending_turns) or len(self.pending_openings))

    def has_active_operations(self) -> bool:
        return bool(self.operations.list(active_only=True, limit=1))

    def is_model_configured(self) -> bool:
        configured = getattr(self.gateway_factory, "is_configured", None)
        return True if configured is None else bool(configured)

    def replace_gateway_factory(self, factory, *, persist=None) -> None:
        """Atomically install model settings for future pipeline work."""
        with self.save_task():
            if persist is not None:
                persist()
            set_session_id = getattr(factory, "set_session_id", None)
            if set_session_id is not None:
                set_session_id(self.campaign_id)
            self.gateway_factory = factory
            self.diagnostics = getattr(
                factory,
                "diagnostic_logger",
                self.diagnostics,
            )
            self.operations.diagnostics = self.diagnostics
            self._rebuild_runtime_services(gateway_factory=factory)

    def configure_save_touch(self, callback) -> None:
        self._on_save_played = callback

    def _touch_save_played(self) -> None:
        if self._on_save_played is not None:
            try:
                self._on_save_played()
            except (OSError, ValueError):
                # Narrative state is already committed at this point. A
                # secondary display timestamp must never turn that success
                # into a retryable confirmation failure.
                pass

    @contextmanager
    def operation_submission(self):
        """Serialize pipeline submission against save lifecycle mutations."""
        if self._saving:
            raise ClientValidationError("A save management task is currently running")
        campaign = self.operations
        self._lifecycle_lock.acquire()
        try:
            if self._saving or campaign is not self.operations:
                raise ClientValidationError("A save management task is currently running")
            if self.stores.is_closed:
                raise ClientValidationError("The save is closed. Reopen it or retry the interrupted restore.")
            yield
        finally:
            self._lifecycle_lock.release()

    def discard_pending_turn(self, turn_id: str) -> dict[str, Any]:
        with self.campaign_access():
            pending = self.pending_turns.get(turn_id)
            if pending is None:
                raise ClientValidationError("Pending turn not found")
            variants = self.pending_turns.variants(pending.group_id)
            discarded_turn_ids = [variant.turn_id for variant in variants]
            self.pending_turns.discard_group(pending.group_id)
            return {
                "group_id": pending.group_id,
                "user_input": pending.user_input,
                "difficulty": pending.rules.difficulty,
                "max_chars": pending.rules.max_chars,
                "discarded_turn_ids": discarded_turn_ids,
            }

    def save_pending_scene_edit(
        self,
        turn_id: str,
        scene_text: str | None,
    ) -> dict[str, Any]:
        with self.campaign_access():
            pending = self.pending_turns.get(turn_id)
            opening = self.pending_openings.get(turn_id)
            selected = pending or opening
            if selected is None:
                raise ClientValidationError("Pending turn not found")

            source_text = (
                selected.original_scene_text
                if selected.original_scene_text is not None
                else selected.scene_result.scene_text
            )
            requested_text = source_text if scene_text is None else str(scene_text)
            if not requested_text.strip():
                raise ClientValidationError("Scene text cannot be empty")

            selected.scene_result = selected.scene_result.model_copy(
                update={"scene_text": requested_text}
            )
            selected.original_scene_text = (
                None if requested_text == source_text else source_text
            )
            if isinstance(selected, PendingTurn):
                self._persist_pending_turn(selected)
            else:
                self._persist_pending_opening(selected)
            return {
                "turn_id": selected.turn_id,
                "scene_text": source_text,
                "saved_scene_text": (
                    selected.scene_result.scene_text
                    if selected.original_scene_text is not None
                    else None
                ),
            }

    def _configure_pending_persistence(self) -> None:
        self.pending_turns.configure_callbacks(
            on_add=self._persist_pending_turn,
            on_remove=self.history.discard,
        )
        self.pending_openings.configure_callbacks(
            on_add=self._persist_pending_opening,
            on_remove=self.history.discard,
        )

    def _persist_pending_turn(self, pending: PendingTurn) -> None:
        payload = {
            "turn_id": pending.turn_id,
            "group_id": pending.group_id,
            "version_index": pending.version_index,
            "user_input": pending.user_input,
            "rules": model_data(pending.rules),
            "state_before": model_data(pending.state_before),
            "context": model_data(pending.context),
            "outline": model_data(pending.outline),
            "scene_result": model_data(pending.scene_result),
            "director_stage": model_data(pending.director_stage),
            "player_resolution": model_data(pending.player_resolution),
            "turn_index": pending.turn_index,
            "short_term_memory": model_data(pending.short_term_memory),
            "original_scene_text": pending.original_scene_text,
            "token_usage": pending.token_usage,
            "director_log_entry": pending.director_log_entry,
            "prefix_snapshot": (
                model_data(pending.prefix_snapshot)
                if pending.prefix_snapshot is not None
                else None
            ),
            # Futures and locks in the in-process cache are deliberately not
            # durable. Confirmation will rebuild these values after restart.
            "confirmation_cache": {},
        }
        self.history.save_pending(
            turn_id=pending.turn_id,
            kind="turn",
            group_id=pending.group_id,
            turn_index=pending.turn_index,
            payload=payload,
        )

    def _persist_pending_opening(self, pending: PendingOpening) -> None:
        payload = {
            "turn_id": pending.turn_id,
            "group_id": pending.group_id,
            "version_index": pending.version_index,
            "initialization_fingerprint": pending.initialization_fingerprint,
            "config": model_data(pending.config),
            "rules": model_data(pending.rules),
            "current_state": model_data(pending.current_state),
            "scene_result": model_data(pending.scene_result),
            "original_scene_text": pending.original_scene_text,
            "token_usage": pending.token_usage,
            "confirmation_cache": {},
        }
        self.history.save_pending(
            turn_id=pending.turn_id,
            kind="opening",
            group_id=pending.group_id,
            turn_index=0,
            payload=payload,
        )

    def _restore_pending_transactions(self) -> None:
        for record in self.history.pending_records():
            payload = record["payload_json"]
            import json

            data = json.loads(payload)
            required_fields = (
                {
                    "turn_id",
                    "group_id",
                    "version_index",
                    "user_input",
                    "state_before",
                    "context",
                    "outline",
                    "scene_result",
                    "turn_index",
                    "original_scene_text",
                }
                if record["kind"] == "turn"
                else {
                    "turn_id",
                    "group_id",
                    "version_index",
                    "initialization_fingerprint",
                    "config",
                    "current_state",
                    "scene_result",
                    "original_scene_text",
                }
            )
            if "rules" not in data:
                required_fields.add("experience_mode")
                if record["kind"] == "turn":
                    required_fields.update(("difficulty", "max_chars"))
            missing_fields = sorted(required_fields.difference(data))
            if missing_fields:
                raise RuntimeError(
                    f"Pending {record['kind']} journal {record['turn_id']} "
                    "does not match the current storage contract; missing fields: "
                    f"{', '.join(missing_fields)}"
                )
            rules = CampaignRules.from_settings(data.get("rules", data))
            if record.get("scene_text"):
                data["scene_result"]["scene_text"] = record["scene_text"]
            if record["kind"] == "turn":
                self.pending_turns.restore(PendingTurn(
                    turn_id=data["turn_id"],
                    group_id=data["group_id"],
                    version_index=data["version_index"],
                    user_input=data["user_input"],
                    rules=rules,
                    state_before=CurrentState.model_validate(data["state_before"]),
                    context=NarrativeComposerContext.model_validate(data["context"]),
                    outline=PlotOutlineResult.model_validate(data["outline"]),
                    scene_result=SceneWriterResult.model_validate(data["scene_result"]),
                    director_stage=(
                        DirectorStageResult.model_validate(data["director_stage"])
                        if data.get("director_stage") else None
                    ),
                    player_resolution=PlayerTurnResolution.model_validate(
                        data.get("player_resolution") or {}
                    ),
                    turn_index=data["turn_index"],
                    short_term_memory=(
                        ShortTermMemory.model_validate(data["short_term_memory"])
                        if data.get("short_term_memory") else None
                    ),
                    original_scene_text=data["original_scene_text"],
                    token_usage=data.get("token_usage"),
                    director_log_entry=data.get("director_log_entry"),
                    prefix_snapshot=(
                        GenerationPrefixSnapshot(
                            action_parse_result=ActionParseResult.model_validate(
                                data["prefix_snapshot"]["action_parse_result"]
                            ),
                            raw_action_parse_result=(
                                ActionParseResult.model_validate(
                                    data["prefix_snapshot"]["raw_action_parse_result"]
                                )
                                if data["prefix_snapshot"].get("raw_action_parse_result")
                                else None
                            ),
                            action_self_check_result=data["prefix_snapshot"].get("action_self_check_result"),
                            retrieved_context=(
                                RetrievedContext.model_validate(data["prefix_snapshot"]["retrieved_context"])
                                if data["prefix_snapshot"].get("retrieved_context") is not None
                                else None
                            ),
                            context_search_plan=(
                                ContextSearchPlan.model_validate(
                                    data["prefix_snapshot"]["context_search_plan"]
                                )
                                if data["prefix_snapshot"].get("context_search_plan")
                                else None
                            ),
                            context_history_evidence=(
                                ContextHistoryEvidenceSet.model_validate(
                                    data["prefix_snapshot"]["context_history_evidence"]
                                )
                                if data["prefix_snapshot"].get("context_history_evidence")
                                else None
                            ),
                            continuity_selection=(
                                ContinuitySelection.model_validate(
                                    data["prefix_snapshot"]["continuity_selection"]
                                )
                                if data["prefix_snapshot"].get("continuity_selection")
                                else None
                            ),
                            context_fact_npc_profiles=[
                                NPCProfile.model_validate(item)
                                for item in data["prefix_snapshot"].get("context_fact_npc_profiles", [])
                            ],
                            matched_anchors=[
                                Anchor.model_validate(item)
                                for item in data["prefix_snapshot"].get("matched_anchors", [])
                            ],
                            action_npc_profiles=[
                                NPCProfile.model_validate(item)
                                for item in data["prefix_snapshot"].get("action_npc_profiles", [])
                            ],
                            action_npc_director_views=[
                                NPCProfileDirectorView.model_validate(item)
                                for item in data["prefix_snapshot"].get("action_npc_director_views", [])
                            ],
                            touched_event_candidates=data["prefix_snapshot"].get("touched_event_candidates", []),
                            modifier_batch=(
                                RollModifierBatch.model_validate(
                                    data["prefix_snapshot"]["modifier_batch"]
                                )
                                if data["prefix_snapshot"].get("modifier_batch")
                                else None
                            ),
                            has_fallback=bool(data["prefix_snapshot"].get("has_fallback", False)),
                            version=data["prefix_snapshot"].get("version", 0),
                            verbatim_turn_indices=(
                                tuple(data["prefix_snapshot"]["verbatim_turn_indices"])
                                if data["prefix_snapshot"].get("verbatim_turn_indices") is not None
                                else None
                            ),
                        )
                        if data.get("prefix_snapshot") and data["prefix_snapshot"].get("action_parse_result")
                        else None
                    ),
                ))
            else:
                self.pending_openings.restore(PendingOpening(
                    turn_id=data["turn_id"],
                    group_id=data["group_id"],
                    version_index=data["version_index"],
                    initialization_fingerprint=data["initialization_fingerprint"],
                    config=InitConfig.model_validate(data["config"]),
                    rules=rules,
                    current_state=CurrentState.model_validate(data["current_state"]),
                    scene_result=SceneWriterResult.model_validate(data["scene_result"]),
                    original_scene_text=data["original_scene_text"],
                    token_usage=data.get("token_usage"),
                ))

    def begin_confirmation(
        self,
        pending: PendingTurn | PendingOpening,
        *,
        write_db: bool,
        scene_text: str | None,
    ) -> bool:
        if not write_db:
            return False
        record = self.history.get_transaction(pending.turn_id)
        if record is not None and record["status"] == "completed":
            raise ClientValidationError("这一版本已确认，请刷新界面，不要重复确认。")
        if isinstance(pending, PendingTurn):
            self._persist_pending_turn(pending)
        else:
            self._persist_pending_opening(pending)
        self.operations.wait_for_idle(operation_type="maintenance_scene_summary")
        self.history.begin_confirmation(
            pending.turn_id,
            write_db=write_db,
            scene_text=scene_text,
        )
        return True

    def complete_confirmation(self, pending: PendingTurn | PendingOpening) -> None:
        self.history.complete_confirmation(pending.turn_id, pending.group_id)
        self.invalidate_generation_cache()
        self._touch_save_played()

    def undo(self) -> dict[str, Any]:
        with self.save_task(reject_active_operations=False):
            if self.has_pending_content():
                raise ClientValidationError("Confirm or discard pending content before undo")
            result = self._run_offline_restore(lambda: self.history.undo())
            self._restore_pending_transactions()
            self.invalidate_generation_cache()
            self._touch_save_played()
            return result

    def redo(self) -> dict[str, Any]:
        with self.save_task(reject_active_operations=False):
            restored_ids = set(self.history.redo_pending_turn_ids())
            pending_ids = {
                *(pending.turn_id for pending in self.pending_turns.values()),
                *(pending.turn_id for pending in self.pending_openings.values()),
            }
            if pending_ids and pending_ids != restored_ids:
                raise ClientValidationError("Confirm or discard pending content before redo")
            result = self._run_offline_restore(lambda: self.history.redo())
            self.pending_turns.clear(discard=False)
            self.pending_openings.clear(discard=False)
            self.invalidate_generation_cache()
            self._touch_save_played()
            return result

    def _rebuild_runtime_services(
        self,
        *,
        gateway_factory: Callable | None = None,
    ) -> None:
        self.services = RuntimeServices(
            stores=self.stores,
            gateway_factory=gateway_factory or self.gateway_factory,
            diagnostics=self.diagnostics,
        )

    def reconfigure(self, campaign_id: str, paths: CampaignPaths) -> None:
        """Prepare the target first, reopening the old save if activation fails."""
        with self.save_task():
            opened = open_campaign_resources(paths)
            old_campaign_id, old_paths = self.campaign_id, self.paths
            self.operations.shutdown(wait=True)
            self.stores.close()
            try:
                self._activate_campaign(campaign_id, paths, opened)
            except BaseException:
                self.operations.shutdown(wait=True)
                self.stores.close()
                self._activate_campaign(old_campaign_id, old_paths, open_campaign_resources(old_paths))
                raise

    def _activate_campaign(self, campaign_id: str, paths: CampaignPaths, opened) -> None:
        self.campaign_id, self.paths = campaign_id, paths
        self.history, self.stores, self.initialization = opened.history, opened.stores, opened.initialization
        try:
            self.operations = OperationManager(
                campaign_id, max_workers=self._max_workers,
                diagnostics=self.diagnostics,
            )
            set_session_id = getattr(self.gateway_factory, "set_session_id", None)
            if set_session_id is not None:
                set_session_id(campaign_id)
            self.pending_turns.clear(discard=False)
            self.pending_openings.clear(discard=False)
            self.invalidate_generation_cache()
            self._rebuild_runtime_services()
            self._configure_pending_persistence()
            self._restore_pending_transactions()
        except BaseException:
            self.stores.close()
            raise

    def close(self) -> None:
        with self.save_task(reject_active_operations=False):
            self.operations.shutdown(wait=True)
            self.stores.close()

    def begin_shutdown(self) -> int:
        return self.operations.cancel_active(stop_accepting_new=True)


_default_runtime: CampaignRuntime | None = None


def current_campaign_runtime() -> CampaignRuntime | None:
    """Return the runtime only if it has already been opened."""
    return _default_runtime


def get_active_campaign_runtime() -> CampaignRuntime | None:
    global _default_runtime
    if _default_runtime is None:
        # Serialize runtime startup with model activation so it loads the saved configuration.
        with _CONFIG_WRITE_LOCK:
            if _default_runtime is None:
                paths = default_campaign_paths()
                if paths is None:
                    return None
                _default_runtime = CampaignRuntime(paths.data_dir.name, paths=paths)
    return _default_runtime


def get_campaign_runtime() -> CampaignRuntime:
    runtime = get_active_campaign_runtime()
    if runtime is None:
        raise ClientValidationError("请先创建或导入旅程。")
    return runtime
