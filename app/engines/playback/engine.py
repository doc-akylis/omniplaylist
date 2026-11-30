"""Central backend PlaybackEngine coordinating state machine, sessions, source selection, recovery, and queue."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlmodel import Session

from app.core.models import UnifiedTrack
from app.engines.playback.events import (
    PlaybackEventEmitter,
    PlaybackEventType,
    PlaybackMetrics,
    log_playback_diagnostic,
)
from app.engines.playback.queue import DuplicatePolicy, PlaybackQueue, QueueSnapshot, RepeatMode
from app.engines.playback.recovery import (
    PlaybackRecoveryManager,
    ProviderCircuitBreaker,
    classify_failure,
)
from app.engines.playback.session import (
    PlaybackSession,
    PlaybackSessionManager,
    SessionCloseReason,
)
from app.engines.playback.source_manager import (
    PlaybackSourceManager,
    QualityPreference,
    SourceSelectionDecision,
)
from app.engines.playback.state import (
    PlaybackErrorCategory,
    PlaybackState,
    PlaybackStateMachine,
    StaleOperationError,
)

if TYPE_CHECKING:
    from app.engines.playback_service import PlaybackService

ResolveHook = Callable[[int, int], Awaitable[None]]
SleepFn = Callable[[float], Awaitable[None]]

logger = logging.getLogger("omniplaylist.playback.engine")

DEFAULT_CLEANUP_INTERVAL_SECONDS = 300.0
DEFAULT_IDLE_TTL_SECONDS = 1800.0
DEFAULT_CLOSED_SESSION_TTL_SECONDS = 3600.0


class _ActorPlaybackContext:
    """Isolated runtime state per actor so concurrency on one user/session never locks others."""

    def __init__(self, actor: str):
        self.actor = actor
        self.state_machine = PlaybackStateMachine()
        self.queue = PlaybackQueue()
        self.lock = threading.RLock()
        self.same_source_retries: dict[str, int] = {}
        self.active_task: asyncio.Task[Any] | None = None
        self.active_recovery_task: asyncio.Task[Any] | None = None
        self.last_activity_monotonic: float = time.monotonic()


class PlaybackEngine:
    """Central decoupled backend playback coordinator (single-process in-memory engine)."""

    def __init__(
        self,
        playback_service: PlaybackService | None = None,
        *,
        session_manager: PlaybackSessionManager | None = None,
        event_emitter: PlaybackEventEmitter | None = None,
        recovery_manager: PlaybackRecoveryManager | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        max_actors: int = 256,
    ):
        if playback_service is None:
            from app.engines.playback_service import get_playback_service

            playback_service = get_playback_service()
        self.playback_service = playback_service
        self.circuit_breaker = circuit_breaker or self.playback_service.circuit_breaker
        self.playback_service.circuit_breaker = self.circuit_breaker
        self.source_manager = PlaybackSourceManager(
            playback_service=self.playback_service,
            circuit_breaker=self.circuit_breaker,
        )
        self.session_manager = session_manager or PlaybackSessionManager()
        self.events = event_emitter or PlaybackEventEmitter()
        self.recovery_manager = recovery_manager or PlaybackRecoveryManager()
        self.metrics = PlaybackMetrics()
        self._max_actors = max(8, int(max_actors))
        self._ctx_lock = threading.RLock()
        self._contexts: dict[str, _ActorPlaybackContext] = {}
        self._cleanup_lock = threading.RLock()
        self._cleanup_task: asyncio.Task[Any] | None = None
        self._cleanup_stop_event: asyncio.Event | None = None
        self._cleanup_runs = 0
        self._last_cleanup_at: datetime | None = None
        self._last_cleanup_summary: dict[str, int] | None = None
        self._shutdown_count = 0
        self._last_shutdown_at: datetime | None = None

    def _evict_idle_actor_unlocked(self) -> None:
        if len(self._contexts) < self._max_actors:
            return
        idle_candidates: list[tuple[float, str]] = []
        for actor_key, ctx in self._contexts.items():
            if self.session_manager.get_active_session(actor_key) is not None:
                continue
            has_live_task = (ctx.active_task is not None and not ctx.active_task.done()) or (
                ctx.active_recovery_task is not None and not ctx.active_recovery_task.done()
            )
            if has_live_task or ctx.state_machine.state != PlaybackState.IDLE:
                continue
            idle_candidates.append((ctx.last_activity_monotonic, actor_key))
        if idle_candidates:
            _, victim = min(idle_candidates)
            self._contexts.pop(victim, None)

    def _get_context(self, actor: str) -> _ActorPlaybackContext:
        clean_actor = (actor or "local_loopback").strip() or "local_loopback"
        now_mono = time.monotonic()
        with self._ctx_lock:
            ctx = self._contexts.get(clean_actor)
            if ctx is None:
                self._evict_idle_actor_unlocked()
                ctx = _ActorPlaybackContext(clean_actor)
                self._contexts[clean_actor] = ctx
            ctx.last_activity_monotonic = now_mono
            return ctx

    @staticmethod
    def _cancel_pending_tasks_unlocked(
        ctx: _ActorPlaybackContext,
        *,
        exclude_task: asyncio.Task[Any] | None = None,
    ) -> int:
        cancelled = 0
        for attr in ("active_task", "active_recovery_task"):
            task = getattr(ctx, attr)
            if task is not None and task is not exclude_task and not task.done():
                task.cancel()
                cancelled += 1
            if task is not exclude_task:
                setattr(ctx, attr, None)
        return cancelled

    @staticmethod
    def _reset_state_to_idle_unlocked(
        ctx: _ActorPlaybackContext,
        *,
        session_id: str | None,
        request_id: str,
        reason: str,
        generation: int,
    ) -> None:
        cur_state = ctx.state_machine.state
        if cur_state == PlaybackState.IDLE:
            return
        if cur_state != PlaybackState.STOPPING:
            ctx.state_machine.transition(
                PlaybackState.STOPPING,
                session_id=session_id,
                request_id=request_id,
                reason=reason,
                expected_generation=generation,
            )
        ctx.state_machine.transition(
            PlaybackState.IDLE,
            session_id=session_id,
            request_id=request_id,
            reason=f"idle:{reason}",
            expected_generation=generation,
        )

    def get_queue(self, actor: str) -> PlaybackQueue:
        return self._get_context(actor).queue

    def get_state_snapshot(self, actor: str) -> dict[str, Any]:
        """Return safe consolidated snapshot of engine state, active session, queue, and recent transitions."""
        ctx = self._get_context(actor)
        active = self.session_manager.get_active_session(ctx.actor)
        return {
            "actor": ctx.actor,
            "state": ctx.state_machine.state.value,
            "generation": ctx.state_machine.generation,
            "active_session": active.model_dump(mode="json") if active else None,
            "queue": ctx.queue.snapshot().model_dump(mode="json"),
            "recent_transitions": [t.model_dump(mode="json") for t in ctx.state_machine.recent_transitions(10)],
        }

    def _emit_queue_updated(self, actor: str, snap: QueueSnapshot, *, action: str) -> None:
        active = self.session_manager.get_active_session(actor)
        self.events.emit(
            PlaybackEventType.QUEUE_UPDATED,
            session_id=active.session_id if active else None,
            track_id=snap.current_item.track_id if snap.current_item else None,
            payload={
                "actor": actor,
                "action": action,
                "total_items": snap.total_items,
                "repeat_mode": snap.repeat_mode.value,
            },
        )

    @staticmethod
    def _infer_selection_failure_category(selection: SourceSelectionDecision) -> PlaybackErrorCategory:
        diag_text = " ".join(selection.diagnostics + [selection.unavailable_reason or ""]).lower()
        if "expirad" in diag_text:
            return PlaybackErrorCategory.EXPIRED_URL
        if "credencial" in diag_text or "configure " in diag_text:
            return PlaybackErrorCategory.INVALID_CREDENTIALS
        if "bloqueada" in diag_text or "allowlist" in diag_text:
            return PlaybackErrorCategory.HTTP_403
        return PlaybackErrorCategory.SOURCE_UNAVAILABLE

    async def request_play(
        self,
        db_session: Session,
        *,
        actor: str,
        track_id: int,
        source_id: str | None = None,
        preference: QualityPreference = QualityPreference.LOSSLESS_FIRST,
        auto_play: bool = True,
        request_origin: str = "api",
        idempotency_key: str | None = None,
        request_id: str | None = None,
        resolve_hook: ResolveHook | None = None,
    ) -> dict[str, Any]:
        """Request playback for track_id with generation-based concurrency safety and deterministic selection."""
        req_id = request_id or uuid.uuid4().hex[:12]
        started_mono = time.monotonic()
        self.metrics.inc("play_requests")

        track = db_session.get(UnifiedTrack, track_id)
        if track is None:
            raise LookupError(f"Faixa '{track_id}' não encontrada.")

        ctx = self._get_context(actor)

        with ctx.lock:
            # Atomic idempotent duplicate request check inside actor lock
            existing = self.session_manager.find_idempotent_active_session(ctx.actor, track_id, idempotency_key)
            if existing is not None:
                self.metrics.inc("play_deduplicated")
                return {
                    "accepted": True,
                    "deduplicated": True,
                    "superseded": False,
                    "state": ctx.state_machine.state.value,
                    "session": existing.model_dump(mode="json"),
                    "selection": None,
                }

            cur_task = asyncio.current_task()
            self._cancel_pending_tasks_unlocked(ctx, exclude_task=cur_task)
            ctx.active_task = cur_task

            gen = ctx.state_machine.bump_generation()
            ctx.same_source_retries.clear()

            if ctx.state_machine.state == PlaybackState.RESOLVING:
                ctx.state_machine.transition(
                    PlaybackState.STOPPING,
                    request_id=req_id,
                    reason="preempt_resolving",
                    expected_generation=gen,
                )
            if ctx.state_machine.state == PlaybackState.STOPPING:
                ctx.state_machine.transition(
                    PlaybackState.IDLE,
                    request_id=req_id,
                    reason="reset_from_stopping",
                    expected_generation=gen,
                )

            dur_sec = (track.duration_ms / 1000.0) if track.duration_ms and track.duration_ms > 0 else None
            sess, closed_prev = self.session_manager.create_session(
                actor=ctx.actor,
                track_id=track_id,
                generation=gen,
                request_origin=request_origin,
                duration_seconds=dur_sec,
                idempotency_key=idempotency_key,
                previous_close_reason=SessionCloseReason.TRACK_CHANGED,
            )
            self.metrics.inc("sessions_created")
            if closed_prev is not None:
                self.metrics.inc("sessions_closed")

            ctx.state_machine.transition(
                PlaybackState.RESOLVING,
                session_id=sess.session_id,
                request_id=req_id,
                reason=f"play_requested(track_id={track_id})",
                expected_generation=gen,
            )
            self.session_manager.update_state(sess.session_id, PlaybackState.RESOLVING, expected_generation=gen)

        if closed_prev is not None:
            self.events.emit(
                PlaybackEventType.SESSION_CLOSED,
                request_id=req_id,
                session_id=closed_prev.session_id,
                track_id=closed_prev.track_id,
                provider_id=closed_prev.provider_id,
                source_id=closed_prev.source_id,
                payload={"close_reason": str(closed_prev.close_reason or SessionCloseReason.TRACK_CHANGED)},
            )

        self.events.emit(
            PlaybackEventType.SESSION_CREATED,
            request_id=req_id,
            session_id=sess.session_id,
            track_id=track_id,
            payload={"actor": ctx.actor, "generation": gen, "origin": request_origin},
        )
        self.events.emit(
            PlaybackEventType.PLAYBACK_REQUESTED,
            request_id=req_id,
            session_id=sess.session_id,
            track_id=track_id,
            payload={"actor": ctx.actor, "preferred_source_id": source_id, "preference": preference.value},
        )

        try:
            if resolve_hook is not None:
                await resolve_hook(track_id, gen)

            selection = self.source_manager.select_sources(
                db_session,
                track,
                preferred_source_id=source_id,
                preference=preference,
            )
        except asyncio.CancelledError:
            with ctx.lock:
                if ctx.active_task is asyncio.current_task():
                    ctx.active_task = None
                if self.session_manager.is_session_current(sess.session_id, actor=ctx.actor, expected_generation=gen):
                    self.session_manager.close_session(
                        sess.session_id,
                        reason=SessionCloseReason.SUPERSEDED,
                        final_state=PlaybackState.IDLE,
                    )
                    self.metrics.inc("sessions_closed")
                    self.metrics.inc("play_superseded")
                    try:
                        self._reset_state_to_idle_unlocked(
                            ctx,
                            session_id=sess.session_id,
                            request_id=req_id,
                            reason="cancelled_during_resolve",
                            generation=gen,
                        )
                    except (StaleOperationError, Exception):
                        pass
                else:
                    self.metrics.inc("play_superseded")
            raise
        except Exception as exc:
            with ctx.lock:
                if ctx.active_task is asyncio.current_task():
                    ctx.active_task = None
                if not self.session_manager.is_session_current(
                    sess.session_id, actor=ctx.actor, expected_generation=gen
                ):
                    self.metrics.inc("play_superseded")
                    self.metrics.inc("stale_events_ignored")
                    cur_snap = self.session_manager.get_session(sess.session_id)
                    return {
                        "accepted": False,
                        "deduplicated": False,
                        "superseded": True,
                        "state": ctx.state_machine.state.value,
                        "session": cur_snap.model_dump(mode="json") if cur_snap else None,
                        "selection": None,
                    }
                cls_err = classify_failure(category=PlaybackErrorCategory.RESOLUTION_ERROR, exc=exc, message=str(exc))
                self.session_manager.record_error(
                    sess.session_id,
                    category=cls_err.category,
                    message=cls_err.reason,
                    recoverable=False,
                )
                try:
                    ctx.state_machine.transition(
                        PlaybackState.ERROR,
                        session_id=sess.session_id,
                        request_id=req_id,
                        reason="resolution_exception",
                        expected_generation=gen,
                    )
                except StaleOperationError:
                    self.metrics.inc("play_superseded")
                    self.metrics.inc("stale_events_ignored")
                    return {
                        "accepted": False,
                        "deduplicated": False,
                        "superseded": True,
                        "state": ctx.state_machine.state.value,
                    }
                self.metrics.inc("play_failed")
                self.metrics.record_error_category(cls_err.category.value)
                self.session_manager.update_state(sess.session_id, PlaybackState.ERROR, expected_generation=gen)
            self.events.emit(
                PlaybackEventType.PLAYBACK_FAILED,
                request_id=req_id,
                session_id=sess.session_id,
                track_id=track_id,
                payload={"category": cls_err.category.value, "reason": cls_err.reason},
            )
            updated_sess = self.session_manager.get_session(sess.session_id)
            return {
                "accepted": False,
                "deduplicated": False,
                "superseded": False,
                "state": PlaybackState.ERROR.value,
                "session": updated_sess.model_dump(mode="json") if updated_sess else None,
                "selection": None,
            }

        # Critical stale-resolution guard: never let slow track A overwrite newer track B
        with ctx.lock:
            if ctx.active_task is asyncio.current_task():
                ctx.active_task = None
            if ctx.state_machine.generation != gen or not self.session_manager.is_session_current(
                sess.session_id, actor=ctx.actor, expected_generation=gen
            ):
                closed_stale = self.session_manager.close_session(
                    sess.session_id,
                    reason=SessionCloseReason.SUPERSEDED,
                    final_state=PlaybackState.IDLE,
                )
                self.metrics.inc("play_superseded")
                self.metrics.inc("stale_events_ignored")
                if closed_stale is not None:
                    self.metrics.inc("sessions_closed")
                log_playback_diagnostic(
                    request_id=req_id,
                    session_id=sess.session_id,
                    track_id=track_id,
                    provider=selection.selected_provider_id,
                    source_id=selection.selected_source_id,
                    operation="request_play",
                    result="superseded",
                    duration_ms=(time.monotonic() - started_mono) * 1000.0,
                )
                return {
                    "accepted": False,
                    "deduplicated": False,
                    "superseded": True,
                    "state": ctx.state_machine.state.value,
                    "session": closed_stale.model_dump(mode="json") if closed_stale else None,
                    "selection": selection.model_dump(mode="json"),
                }

            if selection.selected_source_id is None:
                err_cat = self._infer_selection_failure_category(selection)
                err_msg = selection.unavailable_reason or "Nenhuma fonte reproduzível disponível."
                self.session_manager.record_error(
                    sess.session_id,
                    category=err_cat,
                    message=err_msg,
                    recoverable=False,
                )
                ctx.state_machine.transition(
                    PlaybackState.ERROR,
                    session_id=sess.session_id,
                    request_id=req_id,
                    reason=err_cat.value,
                    expected_generation=gen,
                )
                self.session_manager.update_state(sess.session_id, PlaybackState.ERROR, expected_generation=gen)
                self.metrics.inc("play_failed")
                self.metrics.record_error_category(err_cat.value)
                self.events.emit(
                    PlaybackEventType.PLAYBACK_FAILED,
                    request_id=req_id,
                    session_id=sess.session_id,
                    track_id=track_id,
                    payload={"category": err_cat.value, "reason": err_msg},
                )
                log_playback_diagnostic(
                    request_id=req_id,
                    session_id=sess.session_id,
                    track_id=track_id,
                    provider=None,
                    source_id=None,
                    operation="request_play",
                    result="error",
                    duration_ms=(time.monotonic() - started_mono) * 1000.0,
                    error_category=err_cat.value,
                    detail=err_msg,
                )
                err_sess = self.session_manager.get_session(sess.session_id)
                return {
                    "accepted": False,
                    "deduplicated": False,
                    "superseded": False,
                    "state": PlaybackState.ERROR.value,
                    "session": err_sess.model_dump(mode="json") if err_sess else None,
                    "selection": selection.model_dump(mode="json"),
                }

            # Valid source resolved -> transition RESOLVING -> READY (and optionally PLAYING)
            self.session_manager.update_source(
                sess.session_id,
                source_id=selection.selected_source_id,
                provider_id=selection.selected_provider_id,
                expected_generation=gen,
            )
            ctx.state_machine.transition(
                PlaybackState.READY,
                session_id=sess.session_id,
                request_id=req_id,
                reason="source_resolved",
                expected_generation=gen,
            )
            self.session_manager.update_state(sess.session_id, PlaybackState.READY, expected_generation=gen)
            ctx.queue.sync_current_track(track_id)

            final_state = PlaybackState.READY
            if auto_play:
                ctx.state_machine.transition(
                    PlaybackState.PLAYING,
                    session_id=sess.session_id,
                    request_id=req_id,
                    reason="auto_play_started",
                    expected_generation=gen,
                )
                self.session_manager.update_state(sess.session_id, PlaybackState.PLAYING, expected_generation=gen)
                final_state = PlaybackState.PLAYING
            self.metrics.inc("play_succeeded")

        self.events.emit(
            PlaybackEventType.SOURCE_RESOLVED,
            request_id=req_id,
            session_id=sess.session_id,
            track_id=track_id,
            provider_id=selection.selected_provider_id,
            source_id=selection.selected_source_id,
            payload={
                "source_type": selection.selected_source_type.value,
                "fallback_count": len(selection.fallback_source_ids),
            },
        )
        self.events.emit(
            PlaybackEventType.TRACK_CHANGED,
            request_id=req_id,
            session_id=sess.session_id,
            track_id=track_id,
            provider_id=selection.selected_provider_id,
            source_id=selection.selected_source_id,
            payload={"previous_track_id": closed_prev.track_id if closed_prev else None},
        )
        if final_state == PlaybackState.PLAYING:
            self.events.emit(
                PlaybackEventType.PLAYBACK_STARTED,
                request_id=req_id,
                session_id=sess.session_id,
                track_id=track_id,
                provider_id=selection.selected_provider_id,
                source_id=selection.selected_source_id,
                payload={"stream_url": selection.selected_stream_url},
            )

        log_playback_diagnostic(
            request_id=req_id,
            session_id=sess.session_id,
            track_id=track_id,
            provider=selection.selected_provider_id,
            source_id=selection.selected_source_id,
            operation="request_play",
            result=final_state.value,
            duration_ms=(time.monotonic() - started_mono) * 1000.0,
        )
        cur_sess = self.session_manager.get_session(sess.session_id)
        return {
            "accepted": True,
            "deduplicated": False,
            "superseded": False,
            "state": final_state.value,
            "session": cur_sess.model_dump(mode="json") if cur_sess else None,
            "selection": selection.model_dump(mode="json"),
        }

    def _transition_session_state(
        self,
        *,
        actor: str,
        session_id: str,
        target_state: PlaybackState,
        event_type: PlaybackEventType,
        reason: str,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        req_id = request_id or uuid.uuid4().hex[:12]
        sess = self.session_manager.require_session_access(session_id, actor)
        ctx = self._get_context(actor)

        with ctx.lock:
            if not self.session_manager.is_session_current(
                session_id, actor=actor, expected_generation=sess.generation
            ):
                self.metrics.inc("stale_events_ignored")
                return {
                    "applied": False,
                    "stale": True,
                    "state": ctx.state_machine.state.value,
                    "session": sess.model_dump(mode="json"),
                    "reason": "Evento ignorado porque a sessão já foi encerrada ou substituída.",
                }
            try:
                ctx.state_machine.transition(
                    target_state,
                    session_id=session_id,
                    request_id=req_id,
                    reason=reason,
                    expected_generation=sess.generation,
                )
            except StaleOperationError:
                self.metrics.inc("stale_events_ignored")
                latest = self.session_manager.get_session(session_id)
                return {
                    "applied": False,
                    "stale": True,
                    "state": ctx.state_machine.state.value,
                    "session": latest.model_dump(mode="json") if latest else sess.model_dump(mode="json"),
                    "reason": "Transição obsoleta ignorada porque outra geração já assumiu a sessão.",
                }
            updated = self.session_manager.update_state(
                session_id,
                target_state,
                expected_generation=sess.generation,
            )

        self.events.emit(
            event_type,
            request_id=req_id,
            session_id=session_id,
            track_id=sess.track_id,
            provider_id=sess.provider_id,
            source_id=sess.source_id,
            payload={"reason": reason},
        )
        return {
            "applied": True,
            "stale": False,
            "state": target_state.value,
            "session": updated.model_dump(mode="json") if updated else None,
        }

    def mark_playing(self, *, actor: str, session_id: str, request_id: str | None = None) -> dict[str, Any]:
        return self._transition_session_state(
            actor=actor,
            session_id=session_id,
            target_state=PlaybackState.PLAYING,
            event_type=PlaybackEventType.PLAYBACK_STARTED,
            reason="playback_started",
            request_id=request_id,
        )

    def pause(self, *, actor: str, session_id: str, request_id: str | None = None) -> dict[str, Any]:
        """Pause active playback without recording any false 'played' history event."""
        return self._transition_session_state(
            actor=actor,
            session_id=session_id,
            target_state=PlaybackState.PAUSED,
            event_type=PlaybackEventType.PLAYBACK_PAUSED,
            reason="user_paused",
            request_id=request_id,
        )

    def resume(self, *, actor: str, session_id: str, request_id: str | None = None) -> dict[str, Any]:
        return self._transition_session_state(
            actor=actor,
            session_id=session_id,
            target_state=PlaybackState.PLAYING,
            event_type=PlaybackEventType.PLAYBACK_RESUMED,
            reason="user_resumed",
            request_id=request_id,
        )

    def mark_buffering(self, *, actor: str, session_id: str, request_id: str | None = None) -> dict[str, Any]:
        return self._transition_session_state(
            actor=actor,
            session_id=session_id,
            target_state=PlaybackState.BUFFERING,
            event_type=PlaybackEventType.PLAYBACK_BUFFERING,
            reason="buffering",
            request_id=request_id,
        )

    def stop(
        self,
        *,
        actor: str,
        session_id: str | None = None,
        reason: SessionCloseReason = SessionCloseReason.USER_STOPPED,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Stop active playback cleanly, cancel pending operations, and close the active session."""
        req_id = request_id or uuid.uuid4().hex[:12]
        ctx = self._get_context(actor)

        with ctx.lock:
            active = self.session_manager.get_active_session(ctx.actor)

            if session_id is not None:
                target = self.session_manager.require_session_access(session_id, ctx.actor)
                if not target.active or (active and active.session_id != target.session_id):
                    self.metrics.inc("stale_events_ignored")
                    return {
                        "stopped": False,
                        "stale": True,
                        "state": ctx.state_machine.state.value,
                        "session": target.model_dump(mode="json"),
                    }

            self._cancel_pending_tasks_unlocked(ctx)
            ctx.same_source_retries.clear()
            gen = ctx.state_machine.bump_generation()
            self._reset_state_to_idle_unlocked(
                ctx,
                session_id=active.session_id if active else None,
                request_id=req_id,
                reason=reason.value,
                generation=gen,
            )

            closed: PlaybackSession | None = None
            if active is not None:
                closed = self.session_manager.close_session(
                    active.session_id,
                    reason=reason,
                    final_state=PlaybackState.IDLE,
                )
                if closed is not None:
                    self.metrics.inc("sessions_closed")

        if closed is not None:
            self.events.emit(
                PlaybackEventType.PLAYBACK_STOPPED,
                request_id=req_id,
                session_id=closed.session_id,
                track_id=closed.track_id,
                provider_id=closed.provider_id,
                source_id=closed.source_id,
                payload={"close_reason": reason.value},
            )
            self.events.emit(
                PlaybackEventType.SESSION_CLOSED,
                request_id=req_id,
                session_id=closed.session_id,
                track_id=closed.track_id,
                provider_id=closed.provider_id,
                source_id=closed.source_id,
                payload={"close_reason": reason.value},
            )

        return {
            "stopped": True,
            "stale": False,
            "state": PlaybackState.IDLE.value,
            "session": closed.model_dump(mode="json") if closed else None,
        }

    def report_progress(
        self,
        db_session: Session,
        *,
        actor: str,
        session_id: str,
        played_seconds: float,
        duration_seconds: float | None = None,
        progress_ratio: float | None = None,
        completed: bool = False,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Update playback position and record qualified UserHistory event, ignoring stale sessions."""
        req_id = request_id or uuid.uuid4().hex[:12]
        sess = self.session_manager.require_session_access(session_id, actor)
        if not self.session_manager.is_session_current(session_id, actor=actor):
            self.metrics.inc("stale_events_ignored")
            return {
                "stale": True,
                "recorded": False,
                "qualified": False,
                "deduplicated": False,
                "session_id": session_id,
                "reason": "Evento de progresso atrasado ignorado para sessão encerrada/inativa.",
            }

        self.session_manager.update_progress(
            session_id,
            position_seconds=played_seconds,
            duration_seconds=duration_seconds,
        )

        # Interrupted sessions (error/user_stopped/superseded) never report completed=True through active handler
        from app.engines.playback_service import PlaybackEventRequest

        hist_res = self.playback_service.record_playback_event(
            db_session,
            sess.track_id,
            PlaybackEventRequest(
                session_id=session_id,
                source_id=sess.source_id,
                played_seconds=played_seconds,
                duration_seconds=duration_seconds or sess.duration_seconds,
                progress_ratio=progress_ratio,
                completed=completed,
                trigger="playback_completed" if completed else "playback_progress",
            ),
            actor=actor,
        )
        if hist_res.get("recorded"):
            self.session_manager.mark_history_recorded(session_id)
            self.metrics.inc("history_events_recorded")

        if completed:
            self.events.emit(
                PlaybackEventType.PLAYBACK_COMPLETED,
                request_id=req_id,
                session_id=session_id,
                track_id=sess.track_id,
                provider_id=sess.provider_id,
                source_id=sess.source_id,
                payload={"played_seconds": played_seconds, "recorded": hist_res.get("recorded")},
            )

        return {"stale": False, "session_id": session_id, **hist_res}

    def _superseded_failure_result(self, ctx: _ActorPlaybackContext) -> dict[str, Any]:
        self.metrics.inc("play_superseded")
        self.metrics.inc("stale_events_ignored")
        return {
            "stale": True,
            "superseded": True,
            "recovered": False,
            "action": "superseded",
            "state": ctx.state_machine.state.value,
        }

    async def handle_failure(
        self,
        db_session: Session,
        *,
        actor: str,
        session_id: str,
        category: PlaybackErrorCategory | None = None,
        status_code: int | None = None,
        exc: BaseException | None = None,
        retry_after_header: str | None = None,
        message: str | None = None,
        request_id: str | None = None,
        sleep_fn: SleepFn = asyncio.sleep,
    ) -> dict[str, Any]:
        """Classify failure, apply bounded retry/backoff or non-looping source fallback, or transition to ERROR."""
        req_id = request_id or uuid.uuid4().hex[:12]
        ctx = self._get_context(actor)
        cur_task = asyncio.current_task()

        with ctx.lock:
            sess = self.session_manager.require_session_access(session_id, ctx.actor)
            if not self.session_manager.is_session_current(session_id, actor=ctx.actor):
                self.metrics.inc("stale_events_ignored")
                return {
                    "stale": True,
                    "recovered": False,
                    "action": "ignored",
                    "state": ctx.state_machine.state.value,
                }
            ctx.active_recovery_task = cur_task
            gen = sess.generation
            cur_src_id = sess.source_id
            cur_provider_id = sess.provider_id
            same_retries = ctx.same_source_retries.get(cur_src_id or "_none", 0)
            failed_ids_snapshot = list(sess.failed_source_ids)
            recovery_attempts_snapshot = sess.recovery_attempts
            track_id = sess.track_id

        try:
            self.metrics.inc("recoveries_attempted")
            cls_fail = classify_failure(
                category=category,
                status_code=status_code,
                exc=exc,
                retry_after_header=retry_after_header,
                message=message,
            )
            self.metrics.record_error_category(cls_fail.category.value)

            if cls_fail.counts_toward_circuit_breaker and cur_provider_id:
                self.circuit_breaker.record_failure(cur_provider_id, cls_fail.category)

            track = db_session.get(UnifiedTrack, track_id)
            fallback_ids: list[str] = []
            selection: SourceSelectionDecision | None = None
            if track is not None:
                exclude = list(failed_ids_snapshot)
                if cur_src_id and cur_src_id not in exclude:
                    exclude.append(cur_src_id)
                selection = self.source_manager.select_sources(
                    db_session,
                    track,
                    exclude_source_ids=exclude,
                )
                if selection.selected_source_id:
                    fallback_ids = [selection.selected_source_id, *selection.fallback_source_ids]

            action = self.recovery_manager.decide_recovery(
                cls_fail,
                current_source_id=cur_src_id,
                same_source_retries=same_retries,
                session_recovery_attempts=recovery_attempts_snapshot,
                failed_source_ids=failed_ids_snapshot,
                available_fallback_source_ids=fallback_ids,
            )

            self.session_manager.record_error(
                session_id,
                category=cls_fail.category,
                message=cls_fail.reason,
                provider_id=cur_provider_id,
                source_id=cur_src_id,
                recoverable=(action.action != "abort"),
                attempt=recovery_attempts_snapshot + 1,
            )

            if action.action == "retry_same" and cur_src_id:
                with ctx.lock:
                    if ctx.state_machine.generation != gen or not self.session_manager.is_session_current(
                        session_id, actor=ctx.actor, expected_generation=gen
                    ):
                        return self._superseded_failure_result(ctx)
                    if ctx.state_machine.state in (
                        PlaybackState.READY,
                        PlaybackState.PLAYING,
                        PlaybackState.PAUSED,
                    ):
                        try:
                            ctx.state_machine.transition(
                                PlaybackState.BUFFERING,
                                session_id=session_id,
                                request_id=req_id,
                                reason=f"retry_wait:{cls_fail.category.value}",
                                expected_generation=gen,
                            )
                        except StaleOperationError:
                            return self._superseded_failure_result(ctx)
                        self.session_manager.update_state(session_id, PlaybackState.BUFFERING, expected_generation=gen)

                if action.delay_seconds > 0:
                    try:
                        await sleep_fn(action.delay_seconds)
                    except asyncio.CancelledError:
                        with ctx.lock:
                            if ctx.state_machine.generation != gen or not self.session_manager.is_session_current(
                                session_id, actor=ctx.actor, expected_generation=gen
                            ):
                                return self._superseded_failure_result(ctx)
                        raise

                # Revalidate concurrency guard atomically inside ctx.lock after async sleep
                with ctx.lock:
                    if ctx.state_machine.generation != gen or not self.session_manager.is_session_current(
                        session_id, actor=ctx.actor, expected_generation=gen
                    ):
                        return self._superseded_failure_result(ctx)
                    ctx.same_source_retries[cur_src_id] = same_retries + 1
                    self.session_manager.update_source(
                        session_id,
                        source_id=cur_src_id,
                        provider_id=cur_provider_id,
                        increment_recovery=True,
                        expected_generation=gen,
                    )
                    try:
                        ctx.state_machine.transition(
                            PlaybackState.PLAYING,
                            session_id=session_id,
                            request_id=req_id,
                            reason="retry_resumed",
                            expected_generation=gen,
                        )
                    except StaleOperationError:
                        return self._superseded_failure_result(ctx)
                    self.session_manager.update_state(session_id, PlaybackState.PLAYING, expected_generation=gen)
                    self.metrics.inc("recoveries_succeeded")

                self.events.emit(
                    PlaybackEventType.PLAYBACK_RECOVERED,
                    request_id=req_id,
                    session_id=session_id,
                    track_id=track_id,
                    provider_id=cur_provider_id,
                    source_id=cur_src_id,
                    payload={"strategy": "retry_same", "delay_seconds": action.delay_seconds},
                )
                updated = self.session_manager.get_session(session_id)
                return {
                    "stale": False,
                    "recovered": True,
                    "action": "retry_same",
                    "delay_seconds": action.delay_seconds,
                    "source_id": cur_src_id,
                    "state": PlaybackState.PLAYING.value,
                    "session": updated.model_dump(mode="json") if updated else None,
                }

            if action.action == "switch_source" and action.next_source_id and selection is not None:
                next_meta = next(
                    (c for c in selection.candidates_ranked if c.source_id == action.next_source_id),
                    None,
                )
                next_pid = next_meta.provider_id if next_meta else None
                next_stream_url = f"/api/audio/stream/{track_id}"
                if action.next_source_id != "local":
                    next_stream_url = f"/api/audio/stream/{track_id}?source_id={action.next_source_id}"

                with ctx.lock:
                    if ctx.state_machine.generation != gen or not self.session_manager.is_session_current(
                        session_id, actor=ctx.actor, expected_generation=gen
                    ):
                        return self._superseded_failure_result(ctx)
                    self.session_manager.mark_source_failed(session_id, cur_src_id)
                    try:
                        if ctx.state_machine.state in (
                            PlaybackState.READY,
                            PlaybackState.PLAYING,
                            PlaybackState.PAUSED,
                            PlaybackState.BUFFERING,
                            PlaybackState.ERROR,
                        ):
                            ctx.state_machine.transition(
                                PlaybackState.RESOLVING,
                                session_id=session_id,
                                request_id=req_id,
                                reason=f"fallback_switch:{action.next_source_id}",
                                expected_generation=gen,
                            )
                        self.session_manager.update_source(
                            session_id,
                            source_id=action.next_source_id,
                            provider_id=next_pid,
                            increment_recovery=True,
                            expected_generation=gen,
                        )
                        ctx.state_machine.transition(
                            PlaybackState.READY,
                            session_id=session_id,
                            request_id=req_id,
                            reason="fallback_resolved",
                            expected_generation=gen,
                        )
                        ctx.state_machine.transition(
                            PlaybackState.PLAYING,
                            session_id=session_id,
                            request_id=req_id,
                            reason="fallback_playing",
                            expected_generation=gen,
                        )
                    except StaleOperationError:
                        return self._superseded_failure_result(ctx)
                    self.session_manager.update_state(session_id, PlaybackState.PLAYING, expected_generation=gen)
                    self.metrics.inc("recoveries_succeeded")
                    self.metrics.inc("fallback_switches")

                self.events.emit(
                    PlaybackEventType.SOURCE_CHANGED,
                    request_id=req_id,
                    session_id=session_id,
                    track_id=track_id,
                    provider_id=next_pid,
                    source_id=action.next_source_id,
                    payload={"previous_source_id": cur_src_id, "previous_provider_id": cur_provider_id},
                )
                self.events.emit(
                    PlaybackEventType.PLAYBACK_RECOVERED,
                    request_id=req_id,
                    session_id=session_id,
                    track_id=track_id,
                    provider_id=next_pid,
                    source_id=action.next_source_id,
                    payload={"strategy": "switch_source", "stream_url": next_stream_url},
                )
                log_playback_diagnostic(
                    request_id=req_id,
                    session_id=session_id,
                    track_id=track_id,
                    provider=next_pid,
                    source_id=action.next_source_id,
                    operation="handle_failure",
                    result="recovered_switch",
                    attempts=recovery_attempts_snapshot + 1,
                    error_category=cls_fail.category.value,
                )
                updated = self.session_manager.get_session(session_id)
                return {
                    "stale": False,
                    "recovered": True,
                    "action": "switch_source",
                    "source_id": action.next_source_id,
                    "provider_id": next_pid,
                    "stream_url": next_stream_url,
                    "state": PlaybackState.PLAYING.value,
                    "session": updated.model_dump(mode="json") if updated else None,
                }

            # No recovery possible -> transition to ERROR cleanly
            with ctx.lock:
                if ctx.state_machine.generation != gen or not self.session_manager.is_session_current(
                    session_id, actor=ctx.actor, expected_generation=gen
                ):
                    return self._superseded_failure_result(ctx)
                self.session_manager.mark_source_failed(session_id, cur_src_id)
                try:
                    if ctx.state_machine.state != PlaybackState.ERROR:
                        ctx.state_machine.transition(
                            PlaybackState.ERROR,
                            session_id=session_id,
                            request_id=req_id,
                            reason=f"abort:{cls_fail.category.value}",
                            expected_generation=gen,
                        )
                except StaleOperationError:
                    return self._superseded_failure_result(ctx)
                self.session_manager.update_state(session_id, PlaybackState.ERROR, expected_generation=gen)
                self.metrics.inc("recoveries_aborted")

            self.events.emit(
                PlaybackEventType.PLAYBACK_FAILED,
                request_id=req_id,
                session_id=session_id,
                track_id=track_id,
                provider_id=cur_provider_id,
                source_id=cur_src_id,
                payload={"category": cls_fail.category.value, "reason": action.reason},
            )
            log_playback_diagnostic(
                request_id=req_id,
                session_id=session_id,
                track_id=track_id,
                provider=cur_provider_id,
                source_id=cur_src_id,
                operation="handle_failure",
                result="failed",
                attempts=recovery_attempts_snapshot + 1,
                error_category=cls_fail.category.value,
                detail=action.reason,
            )
            updated = self.session_manager.get_session(session_id)
            return {
                "stale": False,
                "recovered": False,
                "action": "abort",
                "category": cls_fail.category.value,
                "reason": action.reason,
                "state": PlaybackState.ERROR.value,
                "session": updated.model_dump(mode="json") if updated else None,
            }
        finally:
            with ctx.lock:
                if ctx.active_recovery_task is cur_task:
                    ctx.active_recovery_task = None

    def queue_load_playlist(
        self,
        db_session: Session,
        *,
        actor: str,
        playlist_id: int,
        replace: bool = True,
    ) -> QueueSnapshot:
        """Load a library playlist into actor's independent queue without mutating the DB playlist."""
        ctx = self._get_context(actor)
        with ctx.lock:
            snap = ctx.queue.load_from_playlist(db_session, playlist_id, replace=replace)
        self._emit_queue_updated(ctx.actor, snap, action="load_playlist")
        return snap

    def queue_add(
        self,
        *,
        actor: str,
        track_ids: list[int],
        duplicate_policy: DuplicatePolicy | None = None,
    ) -> QueueSnapshot:
        """Append track_ids to actor's queue through the engine."""
        ctx = self._get_context(actor)
        with ctx.lock:
            snap = ctx.queue.add(track_ids, duplicate_policy=duplicate_policy)
        self._emit_queue_updated(ctx.actor, snap, action="add")
        return snap

    def queue_play_next(
        self,
        *,
        actor: str,
        track_id: int,
        duplicate_policy: DuplicatePolicy | None = None,
    ) -> QueueSnapshot:
        """Insert track_id immediately after current queue item."""
        ctx = self._get_context(actor)
        with ctx.lock:
            snap = ctx.queue.play_next(track_id, duplicate_policy=duplicate_policy)
        self._emit_queue_updated(ctx.actor, snap, action="play_next")
        return snap

    def queue_insert_priority(
        self,
        *,
        actor: str,
        track_id: int,
        duplicate_policy: DuplicatePolicy | None = None,
    ) -> QueueSnapshot:
        """Insert a priority track into actor's queue."""
        ctx = self._get_context(actor)
        with ctx.lock:
            snap = ctx.queue.insert_priority(track_id, duplicate_policy=duplicate_policy)
        self._emit_queue_updated(ctx.actor, snap, action="insert_priority")
        return snap

    async def queue_play_now(
        self,
        db_session: Session,
        *,
        actor: str,
        track_id: int,
        source_id: str | None = None,
        preference: QualityPreference = QualityPreference.LOSSLESS_FIRST,
    ) -> dict[str, Any]:
        """Validate track existence, insert at current queue slot, and start playback."""
        if db_session.get(UnifiedTrack, track_id) is None:
            raise LookupError(f"Faixa '{track_id}' não encontrada.")
        ctx = self._get_context(actor)
        with ctx.lock:
            _item, snap = ctx.queue.play_now(track_id)
        self._emit_queue_updated(ctx.actor, snap, action="play_now")
        play_res = await self.request_play(
            db_session,
            actor=ctx.actor,
            track_id=track_id,
            source_id=source_id,
            preference=preference,
            request_origin="queue_play_now",
        )
        return {"queue": ctx.queue.snapshot().model_dump(mode="json"), "playback": play_res}

    def queue_remove_item(self, *, actor: str, item_id: str) -> tuple[bool, QueueSnapshot]:
        """Remove an item by item_id from actor's queue consistently."""
        ctx = self._get_context(actor)
        with ctx.lock:
            removed, snap = ctx.queue.remove(item_id=item_id)
        if removed:
            self._emit_queue_updated(ctx.actor, snap, action="remove")
        return removed, snap

    def queue_reorder(
        self,
        *,
        actor: str,
        from_index: int | None = None,
        to_index: int | None = None,
        ordered_track_ids: list[int] | None = None,
    ) -> QueueSnapshot:
        """Reorder actor's queue by ordered_track_ids or index pair."""
        ctx = self._get_context(actor)
        with ctx.lock:
            if ordered_track_ids is not None:
                snap = ctx.queue.apply_ordered_track_ids(ordered_track_ids)
            elif from_index is not None and to_index is not None:
                snap = ctx.queue.reorder(from_index, to_index)
            else:
                raise ValueError("Informe 'from_index' e 'to_index' ou 'ordered_track_ids'.")
        self._emit_queue_updated(ctx.actor, snap, action="reorder")
        return snap

    def queue_set_shuffle(self, *, actor: str, enabled: bool, seed: int | None = None) -> QueueSnapshot:
        """Toggle shuffle on actor's queue."""
        ctx = self._get_context(actor)
        with ctx.lock:
            snap = ctx.queue.set_shuffle(enabled, seed=seed)
        self._emit_queue_updated(ctx.actor, snap, action="shuffle")
        return snap

    def queue_set_repeat_mode(self, *, actor: str, repeat_mode: RepeatMode) -> QueueSnapshot:
        """Update repeat mode on actor's queue."""
        ctx = self._get_context(actor)
        with ctx.lock:
            snap = ctx.queue.set_repeat_mode(repeat_mode)
        self._emit_queue_updated(ctx.actor, snap, action="repeat")
        return snap

    def queue_clear(self, *, actor: str, stop_playback: bool = False) -> QueueSnapshot:
        """Clear actor's queue cleanly, optionally stopping active playback."""
        ctx = self._get_context(actor)
        with ctx.lock:
            snap = ctx.queue.clear()
        self._emit_queue_updated(ctx.actor, snap, action="clear")
        if stop_playback:
            self.stop(actor=ctx.actor, reason=SessionCloseReason.USER_STOPPED)
        return snap

    async def next_track(
        self,
        db_session: Session,
        *,
        actor: str,
        force_advance: bool = True,
        preference: QualityPreference = QualityPreference.LOSSLESS_FIRST,
    ) -> dict[str, Any]:
        """Advance actor's independent queue and start playing the resulting track if present."""
        ctx = self._get_context(actor)
        with ctx.lock:
            item = ctx.queue.next_item(force_advance=force_advance)
            snap = ctx.queue.snapshot()
        self._emit_queue_updated(ctx.actor, snap, action="next")
        if item is None:
            stop_res = self.stop(actor=ctx.actor, reason=SessionCloseReason.COMPLETED)
            return {"has_track": False, "queue": ctx.queue.snapshot().model_dump(mode="json"), "stop": stop_res}
        play_res = await self.request_play(
            db_session,
            actor=ctx.actor,
            track_id=item.track_id,
            preference=preference,
            request_origin="queue_next",
        )
        return {"has_track": True, "queue": ctx.queue.snapshot().model_dump(mode="json"), **play_res}

    async def previous_track(
        self,
        db_session: Session,
        *,
        actor: str,
        force_retreat: bool = True,
        preference: QualityPreference = QualityPreference.LOSSLESS_FIRST,
    ) -> dict[str, Any]:
        """Step backward in actor's independent queue and start playing the resulting track if present."""
        ctx = self._get_context(actor)
        with ctx.lock:
            item = ctx.queue.previous_item(force_retreat=force_retreat)
            snap = ctx.queue.snapshot()
        self._emit_queue_updated(ctx.actor, snap, action="previous")
        if item is None:
            return {"has_track": False, "queue": ctx.queue.snapshot().model_dump(mode="json")}
        play_res = await self.request_play(
            db_session,
            actor=ctx.actor,
            track_id=item.track_id,
            preference=preference,
            request_origin="queue_previous",
        )
        return {"has_track": True, "queue": ctx.queue.snapshot().model_dump(mode="json"), **play_res}

    def is_periodic_cleanup_running(self) -> bool:
        """Return True iff the background periodic cleanup task exists and has not finished."""
        with self._cleanup_lock:
            return self._cleanup_task is not None and not self._cleanup_task.done()

    def start_periodic_cleanup(
        self,
        *,
        interval_seconds: float = DEFAULT_CLEANUP_INTERVAL_SECONDS,
        idle_ttl_seconds: float = DEFAULT_IDLE_TTL_SECONDS,
        closed_session_ttl_seconds: float = DEFAULT_CLOSED_SESSION_TTL_SECONDS,
    ) -> bool:
        """Start a single background periodic cleanup task on the active event loop."""
        loop = asyncio.get_running_loop()
        clean_interval = max(0.01, float(interval_seconds))
        with self._cleanup_lock:
            existing = self._cleanup_task
            if existing is not None and not existing.done():
                if existing.get_loop() is loop:
                    return False
                old_stop = self._cleanup_stop_event
                old_loop = existing.get_loop()
                if not old_loop.is_closed():
                    if old_stop is not None:
                        old_loop.call_soon_threadsafe(old_stop.set)
                    old_loop.call_soon_threadsafe(existing.cancel)
            stop_event = asyncio.Event()
            task = loop.create_task(
                self._periodic_cleanup_loop(
                    interval_seconds=clean_interval,
                    idle_ttl_seconds=idle_ttl_seconds,
                    closed_session_ttl_seconds=closed_session_ttl_seconds,
                    stop_event=stop_event,
                ),
                name="omniplaylist_playback_cleanup",
            )
            self._cleanup_stop_event = stop_event
            self._cleanup_task = task
            return True

    async def _periodic_cleanup_loop(
        self,
        *,
        interval_seconds: float,
        idle_ttl_seconds: float,
        closed_session_ttl_seconds: float,
        stop_event: asyncio.Event,
    ) -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
                break
            except TimeoutError:
                pass
            except asyncio.CancelledError:
                break

            try:
                summary = self.cleanup_inactive(
                    idle_ttl_seconds=idle_ttl_seconds,
                    closed_session_ttl_seconds=closed_session_ttl_seconds,
                )
                with self._cleanup_lock:
                    self._cleanup_runs += 1
                    self._last_cleanup_at = datetime.now(UTC)
                    self._last_cleanup_summary = summary
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("PlaybackEngine periodic cleanup failed cleanly: %s", exc)

    async def stop_periodic_cleanup(self) -> bool:
        """Stop and await the periodic cleanup task so no orphan tasks remain across shutdowns."""
        with self._cleanup_lock:
            task = self._cleanup_task
            stop_event = self._cleanup_stop_event
            self._cleanup_task = None
            self._cleanup_stop_event = None

        if task is None:
            return False

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        task_loop = task.get_loop()
        if not task_loop.is_closed():
            if stop_event is not None:
                if running_loop is task_loop:
                    stop_event.set()
                else:
                    task_loop.call_soon_threadsafe(stop_event.set)
            if not task.done():
                if running_loop is task_loop:
                    task.cancel()
                else:
                    task_loop.call_soon_threadsafe(task.cancel)

        if running_loop is task_loop:
            await asyncio.gather(task, return_exceptions=True)
        elif task.done():
            try:
                task.exception()
            except (asyncio.CancelledError, BaseException):
                pass
        return True

    def cleanup_inactive(
        self,
        *,
        idle_ttl_seconds: float = DEFAULT_IDLE_TTL_SECONDS,
        closed_session_ttl_seconds: float = DEFAULT_CLOSED_SESSION_TTL_SECONDS,
    ) -> dict[str, int]:
        """Expire idle sessions, align orphaned state machines to IDLE, and prune inactive actor contexts."""
        with self._ctx_lock:
            items = list(self._contexts.items())

        # Protect every actor with running tasks or in-flight transient resolution/buffering
        protected_actors: set[str] = set()
        for actor_key, ctx in items:
            with ctx.lock:
                has_live_task = (ctx.active_task is not None and not ctx.active_task.done()) or (
                    ctx.active_recovery_task is not None and not ctx.active_recovery_task.done()
                )
                in_flight_state = ctx.state_machine.state in (
                    PlaybackState.RESOLVING,
                    PlaybackState.BUFFERING,
                )
                if has_live_task or in_flight_state:
                    protected_actors.add(actor_key)

        session_cleanup = self.session_manager.cleanup_expired_sessions(
            idle_ttl_seconds=idle_ttl_seconds,
            closed_ttl_seconds=closed_session_ttl_seconds,
            protected_actors=protected_actors,
        )
        now_mono = time.monotonic()
        reset_actors = 0
        evicted_actors = 0

        for actor_key, ctx in items:
            with ctx.lock:
                has_active = self.session_manager.get_active_session(actor_key) is not None
                has_live_task = (ctx.active_task is not None and not ctx.active_task.done()) or (
                    ctx.active_recovery_task is not None and not ctx.active_recovery_task.done()
                )
                if not has_active and not has_live_task:
                    ctx.same_source_retries.clear()
                    if ctx.state_machine.state != PlaybackState.IDLE:
                        gen = ctx.state_machine.bump_generation()
                        self._reset_state_to_idle_unlocked(
                            ctx,
                            session_id=None,
                            request_id="cleanup",
                            reason="idle_ttl_expired",
                            generation=gen,
                        )
                        reset_actors += 1

        with self._ctx_lock:
            for actor_key, ctx in list(self._contexts.items()):
                if self.session_manager.get_active_session(actor_key) is not None:
                    continue
                with ctx.lock:
                    has_live_task = (ctx.active_task is not None and not ctx.active_task.done()) or (
                        ctx.active_recovery_task is not None and not ctx.active_recovery_task.done()
                    )
                    is_idle_state = ctx.state_machine.state == PlaybackState.IDLE
                    idle_age = now_mono - ctx.last_activity_monotonic
                if not has_live_task and is_idle_state and idle_age >= idle_ttl_seconds:
                    self._contexts.pop(actor_key, None)
                    evicted_actors += 1

        pruned_providers = self.circuit_breaker.cleanup_stale_providers(idle_ttl_seconds=closed_session_ttl_seconds)
        pruned_events = self.events.prune_stale_events(max_age_seconds=closed_session_ttl_seconds)

        return {
            **session_cleanup,
            "reset_actors": reset_actors,
            "evicted_actors": evicted_actors,
            "pruned_providers": pruned_providers,
            "pruned_events": pruned_events,
        }

    def shutdown(self, *, reason: SessionCloseReason = SessionCloseReason.USER_STOPPED) -> dict[str, Any]:
        """Cancel pending tasks, close active sessions cleanly, and reset engine state for shutdown."""
        req_id = f"shutdown_{uuid.uuid4().hex[:8]}"
        cancelled_tasks = 0
        reset_actors = 0
        closed_sessions: list[PlaybackSession] = []

        with self._cleanup_lock:
            cleanup_task = self._cleanup_task
            cleanup_stop = self._cleanup_stop_event
            self._cleanup_task = None
            self._cleanup_stop_event = None
        if cleanup_task is not None and not cleanup_task.done():
            tloop = cleanup_task.get_loop()
            if not tloop.is_closed():
                try:
                    rloop = asyncio.get_running_loop()
                except RuntimeError:
                    rloop = None
                if rloop is tloop:
                    if cleanup_stop is not None:
                        cleanup_stop.set()
                    cleanup_task.cancel()
                else:
                    if cleanup_stop is not None:
                        tloop.call_soon_threadsafe(cleanup_stop.set)
                    tloop.call_soon_threadsafe(cleanup_task.cancel)
                cancelled_tasks += 1

        with self._ctx_lock:
            actor_entries = list(self._contexts.items())

        for actor_key, ctx in actor_entries:
            with ctx.lock:
                cancelled_tasks += self._cancel_pending_tasks_unlocked(ctx)
                ctx.same_source_retries.clear()
                active = self.session_manager.get_active_session(actor_key)
                gen = ctx.state_machine.bump_generation()
                if ctx.state_machine.state != PlaybackState.IDLE:
                    self._reset_state_to_idle_unlocked(
                        ctx,
                        session_id=active.session_id if active else None,
                        request_id=req_id,
                        reason=f"shutdown:{reason.value}",
                        generation=gen,
                    )
                    reset_actors += 1
                if active is not None:
                    closed = self.session_manager.close_session(
                        active.session_id,
                        reason=reason,
                        final_state=PlaybackState.IDLE,
                    )
                    if closed is not None:
                        self.metrics.inc("sessions_closed")
                        closed_sessions.append(closed)

        stray_closed = self.session_manager.close_all_active(reason=reason)
        if stray_closed:
            self.metrics.inc("sessions_closed", delta=len(stray_closed))
            closed_sessions.extend(stray_closed)

        for closed in closed_sessions:
            self.events.emit(
                PlaybackEventType.PLAYBACK_STOPPED,
                request_id=req_id,
                session_id=closed.session_id,
                track_id=closed.track_id,
                provider_id=closed.provider_id,
                source_id=closed.source_id,
                payload={"close_reason": reason.value, "shutdown": True},
            )
            self.events.emit(
                PlaybackEventType.SESSION_CLOSED,
                request_id=req_id,
                session_id=closed.session_id,
                track_id=closed.track_id,
                provider_id=closed.provider_id,
                source_id=closed.source_id,
                payload={"close_reason": reason.value, "shutdown": True},
            )

        self._shutdown_count += 1
        self._last_shutdown_at = datetime.now(UTC)
        log_playback_diagnostic(
            request_id=req_id,
            session_id=None,
            track_id=None,
            provider=None,
            source_id=None,
            operation="engine_shutdown",
            result="completed",
            detail=(
                f"closed_sessions={len(closed_sessions)} cancelled_tasks={cancelled_tasks} reset_actors={reset_actors}"
            ),
        )
        return {
            "shutdown": True,
            "closed_sessions": len(closed_sessions),
            "cancelled_tasks": cancelled_tasks,
            "reset_actors": reset_actors,
        }

    def get_diagnostics_snapshot(self, actor: str) -> dict[str, Any]:
        """Return secret-free runtime diagnostics, metrics, provider stats, and actor-isolated events."""
        ctx = self._get_context(actor)
        with self._ctx_lock:
            actors_count = len(self._contexts)

        filtered_events: list[dict[str, Any]] = []
        for ev in self.events.recent_events(limit=100):
            if ev.session_id is not None:
                if self.session_manager.is_owned_by(ev.session_id, ctx.actor):
                    filtered_events.append(ev.model_dump(mode="json"))
            elif ev.payload.get("actor") == ctx.actor:
                filtered_events.append(ev.model_dump(mode="json"))

        return {
            "architecture_mode": "single_process_in_memory",
            "persistence_boundary": {
                "transient_in_memory": [
                    "playback_state_machine",
                    "playback_sessions",
                    "playback_queue",
                    "provider_circuit_breakers",
                    "playback_metrics",
                    "playback_events_ring_buffer",
                ],
                "persisted_sqlite": [
                    "UnifiedTrack.play_count",
                    "UnifiedTrack.last_played_at",
                    "UserHistory",
                    "AudioProvenance",
                    "Playlist",
                ],
            },
            "actor_state": self.get_state_snapshot(ctx.actor),
            "runtime": {
                "actors_count": actors_count,
                "max_actors": self._max_actors,
                "sessions": self.session_manager.counts(),
                "cleanup_task_running": self.is_periodic_cleanup_running(),
                "cleanup_runs": self._cleanup_runs,
                "last_cleanup_at": self._last_cleanup_at.isoformat() if self._last_cleanup_at else None,
                "shutdown_count": self._shutdown_count,
                "last_shutdown_at": self._last_shutdown_at.isoformat() if self._last_shutdown_at else None,
            },
            "metrics": self.metrics.snapshot(),
            "providers": self.circuit_breaker.get_all_stats(),
            "recent_events": filtered_events[-25:],
        }


_DEFAULT_PLAYBACK_ENGINE: PlaybackEngine | None = None


def get_playback_engine() -> PlaybackEngine:
    """Return shared PlaybackEngine singleton bound to the shared PlaybackService."""
    global _DEFAULT_PLAYBACK_ENGINE
    if _DEFAULT_PLAYBACK_ENGINE is None:
        from app.engines.playback_service import get_playback_service

        _DEFAULT_PLAYBACK_ENGINE = PlaybackEngine(playback_service=get_playback_service())
    return _DEFAULT_PLAYBACK_ENGINE
