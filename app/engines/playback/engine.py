"""Central backend PlaybackEngine coordinating state machine, sessions, source selection, recovery, and queue."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from sqlmodel import Session

from app.core.models import UnifiedTrack
from app.engines.playback.events import (
    PlaybackEventEmitter,
    PlaybackEventType,
    log_playback_diagnostic,
)
from app.engines.playback.queue import PlaybackQueue, QueueSnapshot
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


class _ActorPlaybackContext:
    """Isolated runtime state per actor so concurrency on one user/session never locks others."""

    def __init__(self, actor: str):
        self.actor = actor
        self.state_machine = PlaybackStateMachine()
        self.queue = PlaybackQueue()
        self.lock = threading.RLock()
        self.same_source_retries: dict[str, int] = {}
        self.active_task: asyncio.Task[Any] | None = None


class PlaybackEngine:
    """Central decoupled backend playback coordinator."""

    def __init__(
        self,
        playback_service: PlaybackService | None = None,
        *,
        session_manager: PlaybackSessionManager | None = None,
        event_emitter: PlaybackEventEmitter | None = None,
        recovery_manager: PlaybackRecoveryManager | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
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
        self._ctx_lock = threading.RLock()
        self._contexts: dict[str, _ActorPlaybackContext] = {}

    def _get_context(self, actor: str) -> _ActorPlaybackContext:
        clean_actor = (actor or "local_loopback").strip() or "local_loopback"
        with self._ctx_lock:
            ctx = self._contexts.get(clean_actor)
            if ctx is None:
                ctx = _ActorPlaybackContext(clean_actor)
                self._contexts[clean_actor] = ctx
            return ctx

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
            payload={"action": action, "total_items": snap.total_items, "repeat_mode": snap.repeat_mode.value},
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

        track = db_session.get(UnifiedTrack, track_id)
        if track is None:
            raise LookupError(f"Faixa '{track_id}' não encontrada.")

        ctx = self._get_context(actor)

        # Idempotent duplicate request check
        existing = self.session_manager.find_idempotent_active_session(ctx.actor, track_id, idempotency_key)
        if existing is not None:
            return {
                "accepted": True,
                "deduplicated": True,
                "superseded": False,
                "state": ctx.state_machine.state.value,
                "session": existing.model_dump(mode="json"),
                "selection": None,
            }

        with ctx.lock:
            prev_task = ctx.active_task
            cur_task = asyncio.current_task()
            if prev_task is not None and prev_task is not cur_task and not prev_task.done():
                prev_task.cancel()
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
            payload={"preferred_source_id": source_id, "preference": preference.value},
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
            if self.session_manager.is_session_current(sess.session_id, actor=ctx.actor, expected_generation=gen):
                self.session_manager.close_session(
                    sess.session_id,
                    reason=SessionCloseReason.SUPERSEDED,
                    final_state=PlaybackState.IDLE,
                )
            raise
        except Exception as exc:
            if not self.session_manager.is_session_current(sess.session_id, actor=ctx.actor, expected_generation=gen):
                return {
                    "accepted": False,
                    "deduplicated": False,
                    "superseded": True,
                    "state": ctx.state_machine.state.value,
                    "session": self.session_manager.get_session(sess.session_id).model_dump(mode="json")
                    if self.session_manager.get_session(sess.session_id)
                    else None,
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
                return {
                    "accepted": False,
                    "deduplicated": False,
                    "superseded": True,
                    "state": ctx.state_machine.state.value,
                }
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
                return {
                    "applied": False,
                    "stale": True,
                    "state": ctx.state_machine.state.value,
                    "session": sess.model_dump(mode="json"),
                    "reason": "Evento ignorado porque a sessão já foi encerrada ou substituída.",
                }
            ctx.state_machine.transition(
                target_state,
                session_id=session_id,
                request_id=req_id,
                reason=reason,
                expected_generation=ctx.state_machine.generation,
            )
            updated = self.session_manager.update_state(
                session_id,
                target_state,
                expected_generation=ctx.state_machine.generation,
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
        active = self.session_manager.get_active_session(ctx.actor)

        if session_id is not None:
            target = self.session_manager.require_session_access(session_id, ctx.actor)
            if not target.active or (active and active.session_id != target.session_id):
                return {
                    "stopped": False,
                    "stale": True,
                    "state": ctx.state_machine.state.value,
                    "session": target.model_dump(mode="json"),
                }

        with ctx.lock:
            if ctx.active_task is not None and not ctx.active_task.done():
                ctx.active_task.cancel()
            ctx.active_task = None
            gen = ctx.state_machine.bump_generation()
            cur_state = ctx.state_machine.state
            if cur_state != PlaybackState.IDLE:
                if cur_state != PlaybackState.STOPPING:
                    ctx.state_machine.transition(
                        PlaybackState.STOPPING,
                        session_id=active.session_id if active else None,
                        request_id=req_id,
                        reason=reason.value,
                        expected_generation=gen,
                    )
                ctx.state_machine.transition(
                    PlaybackState.IDLE,
                    session_id=active.session_id if active else None,
                    request_id=req_id,
                    reason=f"stopped:{reason.value}",
                    expected_generation=gen,
                )

            closed: PlaybackSession | None = None
            if active is not None:
                closed = self.session_manager.close_session(
                    active.session_id,
                    reason=reason,
                    final_state=PlaybackState.IDLE,
                )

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
        sess = self.session_manager.require_session_access(session_id, actor)
        ctx = self._get_context(actor)

        if not self.session_manager.is_session_current(session_id, actor=actor):
            return {
                "stale": True,
                "recovered": False,
                "action": "ignored",
                "state": ctx.state_machine.state.value,
            }

        gen = sess.generation
        cur_src_id = sess.source_id
        cur_provider_id = sess.provider_id
        cls_fail = classify_failure(
            category=category,
            status_code=status_code,
            exc=exc,
            retry_after_header=retry_after_header,
            message=message,
        )

        if cls_fail.counts_toward_circuit_breaker and cur_provider_id:
            self.circuit_breaker.record_failure(cur_provider_id, cls_fail.category)

        same_retries = ctx.same_source_retries.get(cur_src_id or "_none", 0)
        track = db_session.get(UnifiedTrack, sess.track_id)
        fallback_ids: list[str] = []
        selection: SourceSelectionDecision | None = None
        if track is not None:
            exclude = list(sess.failed_source_ids)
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
            session_recovery_attempts=sess.recovery_attempts,
            failed_source_ids=sess.failed_source_ids,
            available_fallback_source_ids=fallback_ids,
        )

        self.session_manager.record_error(
            session_id,
            category=cls_fail.category,
            message=cls_fail.reason,
            provider_id=cur_provider_id,
            source_id=cur_src_id,
            recoverable=(action.action != "abort"),
            attempt=sess.recovery_attempts + 1,
        )

        if action.action == "retry_same" and cur_src_id:
            if ctx.state_machine.state in (
                PlaybackState.READY,
                PlaybackState.PLAYING,
                PlaybackState.PAUSED,
            ):
                ctx.state_machine.transition(
                    PlaybackState.BUFFERING,
                    session_id=session_id,
                    request_id=req_id,
                    reason=f"retry_wait:{cls_fail.category.value}",
                    expected_generation=gen,
                )
                self.session_manager.update_state(session_id, PlaybackState.BUFFERING, expected_generation=gen)

            if action.delay_seconds > 0:
                await sleep_fn(action.delay_seconds)

            # Revalidate concurrency guard after async sleep
            if ctx.state_machine.generation != gen or not self.session_manager.is_session_current(
                session_id, actor=ctx.actor, expected_generation=gen
            ):
                return {"stale": True, "superseded": True, "recovered": False, "action": "superseded"}

            with ctx.lock:
                ctx.same_source_retries[cur_src_id] = same_retries + 1
            self.session_manager.update_source(
                session_id,
                source_id=cur_src_id,
                provider_id=cur_provider_id,
                increment_recovery=True,
                expected_generation=gen,
            )
            ctx.state_machine.transition(
                PlaybackState.PLAYING,
                session_id=session_id,
                request_id=req_id,
                reason="retry_resumed",
                expected_generation=gen,
            )
            self.session_manager.update_state(session_id, PlaybackState.PLAYING, expected_generation=gen)
            self.events.emit(
                PlaybackEventType.PLAYBACK_RECOVERED,
                request_id=req_id,
                session_id=session_id,
                track_id=sess.track_id,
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
            self.session_manager.mark_source_failed(session_id, cur_src_id)
            next_meta = next(
                (c for c in selection.candidates_ranked if c.source_id == action.next_source_id),
                None,
            )
            next_pid = next_meta.provider_id if next_meta else None
            next_stream_url = f"/api/audio/stream/{sess.track_id}"
            if action.next_source_id != "local":
                next_stream_url = f"/api/audio/stream/{sess.track_id}?source_id={action.next_source_id}"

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
            self.session_manager.update_state(session_id, PlaybackState.PLAYING, expected_generation=gen)

            self.events.emit(
                PlaybackEventType.SOURCE_CHANGED,
                request_id=req_id,
                session_id=session_id,
                track_id=sess.track_id,
                provider_id=next_pid,
                source_id=action.next_source_id,
                payload={"previous_source_id": cur_src_id, "previous_provider_id": cur_provider_id},
            )
            self.events.emit(
                PlaybackEventType.PLAYBACK_RECOVERED,
                request_id=req_id,
                session_id=session_id,
                track_id=sess.track_id,
                provider_id=next_pid,
                source_id=action.next_source_id,
                payload={"strategy": "switch_source", "stream_url": next_stream_url},
            )
            log_playback_diagnostic(
                request_id=req_id,
                session_id=session_id,
                track_id=sess.track_id,
                provider=next_pid,
                source_id=action.next_source_id,
                operation="handle_failure",
                result="recovered_switch",
                attempts=sess.recovery_attempts + 1,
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
        self.session_manager.mark_source_failed(session_id, cur_src_id)
        if ctx.state_machine.state != PlaybackState.ERROR:
            ctx.state_machine.transition(
                PlaybackState.ERROR,
                session_id=session_id,
                request_id=req_id,
                reason=f"abort:{cls_fail.category.value}",
                expected_generation=gen,
            )
        self.session_manager.update_state(session_id, PlaybackState.ERROR, expected_generation=gen)
        self.events.emit(
            PlaybackEventType.PLAYBACK_FAILED,
            request_id=req_id,
            session_id=session_id,
            track_id=sess.track_id,
            provider_id=cur_provider_id,
            source_id=cur_src_id,
            payload={"category": cls_fail.category.value, "reason": action.reason},
        )
        log_playback_diagnostic(
            request_id=req_id,
            session_id=session_id,
            track_id=sess.track_id,
            provider=cur_provider_id,
            source_id=cur_src_id,
            operation="handle_failure",
            result="failed",
            attempts=sess.recovery_attempts + 1,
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
        item = ctx.queue.next_item(force_advance=force_advance)
        self._emit_queue_updated(ctx.actor, ctx.queue.snapshot(), action="next")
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
        item = ctx.queue.previous_item(force_retreat=force_retreat)
        self._emit_queue_updated(ctx.actor, ctx.queue.snapshot(), action="previous")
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


_DEFAULT_PLAYBACK_ENGINE: PlaybackEngine | None = None


def get_playback_engine() -> PlaybackEngine:
    """Return shared PlaybackEngine singleton bound to the shared PlaybackService."""
    global _DEFAULT_PLAYBACK_ENGINE
    if _DEFAULT_PLAYBACK_ENGINE is None:
        from app.engines.playback_service import get_playback_service

        _DEFAULT_PLAYBACK_ENGINE = PlaybackEngine(playback_service=get_playback_service())
    return _DEFAULT_PLAYBACK_ENGINE
