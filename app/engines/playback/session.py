"""Isolated playback session lifecycle management with actor ownership and stale-event protection."""

from __future__ import annotations

import threading
import uuid
from collections import deque
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from app.engines.playback.state import PlaybackErrorCategory, PlaybackState

MAX_SESSION_ERRORS = 50


class SessionCloseReason(StrEnum):
    """Explicit reason why a playback session ended."""

    COMPLETED = "completed"
    TRACK_CHANGED = "track_changed"
    USER_STOPPED = "user_stopped"
    SUPERSEDED = "superseded"
    ERROR = "error"
    EXPIRED = "expired"
    CLIENT_DISCONNECTED = "client_disconnected"


class SessionErrorRecord(BaseModel):
    """Secret-free error entry stored inside a PlaybackSession."""

    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    category: PlaybackErrorCategory
    provider_id: str | None = None
    source_id: str | None = None
    message: str
    recoverable: bool = False
    attempt: int = 0


class PlaybackSession(BaseModel):
    """Self-contained state and diagnostic metadata for a single track playback lifecycle."""

    session_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    actor: str = "local_loopback"
    track_id: int
    source_id: str | None = None
    provider_id: str | None = None
    request_origin: str = "api"
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_activity_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    ended_at: datetime | None = None
    state: PlaybackState = PlaybackState.RESOLVING
    generation: int = 0
    position_seconds: float = 0.0
    duration_seconds: float | None = None
    recovery_attempts: int = 0
    failed_source_ids: list[str] = Field(default_factory=list)
    errors: list[SessionErrorRecord] = Field(default_factory=list)
    close_reason: SessionCloseReason | None = None
    history_recorded: bool = False
    active: bool = True
    idempotency_key: str | None = None


class PlaybackSessionManager:
    """Thread-safe manager isolating sessions across actors and preventing cross-session contamination."""

    def __init__(self, max_history: int = 100, max_sessions: int = 200):
        self._lock = threading.RLock()
        self._max_history = max(10, int(max_history))
        self._max_sessions = max(self._max_history, int(max_sessions))
        self._sessions: dict[str, PlaybackSession] = {}
        self._active_by_actor: dict[str, str] = {}
        self._closed_order: deque[str] = deque()

    def _snapshot(self, sess: PlaybackSession) -> PlaybackSession:
        return sess.model_copy(deep=True)

    def _evict_if_needed(self, max_keep: int | None = None) -> int:
        limit = self._max_sessions if max_keep is None else max(1, int(max_keep))
        evicted = 0
        while (len(self._closed_order) > self._max_history or len(self._sessions) > limit) and self._closed_order:
            oldest_id = self._closed_order.popleft()
            existing = self._sessions.get(oldest_id)
            if existing is not None and not existing.active:
                self._sessions.pop(oldest_id, None)
                evicted += 1
        return evicted

    def create_session(
        self,
        *,
        actor: str,
        track_id: int,
        generation: int,
        request_origin: str = "api",
        source_id: str | None = None,
        provider_id: str | None = None,
        duration_seconds: float | None = None,
        idempotency_key: str | None = None,
        previous_close_reason: SessionCloseReason = SessionCloseReason.TRACK_CHANGED,
    ) -> tuple[PlaybackSession, PlaybackSession | None]:
        """Create a new active session for actor, cleanly closing any previous active session."""
        now = datetime.now(UTC)
        with self._lock:
            closed_prev: PlaybackSession | None = None
            prev_id = self._active_by_actor.get(actor)
            if prev_id and prev_id in self._sessions:
                prev = self._sessions[prev_id]
                if prev.active:
                    prev.active = False
                    prev.ended_at = now
                    prev.last_activity_at = now
                    prev.close_reason = previous_close_reason
                    prev.state = PlaybackState.IDLE
                    self._closed_order.append(prev.session_id)
                    closed_prev = self._snapshot(prev)

            sess = PlaybackSession(
                actor=actor,
                track_id=track_id,
                source_id=source_id,
                provider_id=provider_id,
                request_origin=request_origin,
                started_at=now,
                last_activity_at=now,
                state=PlaybackState.RESOLVING,
                generation=generation,
                duration_seconds=duration_seconds,
                idempotency_key=idempotency_key,
            )
            self._sessions[sess.session_id] = sess
            self._active_by_actor[actor] = sess.session_id
            self._evict_if_needed()
            return self._snapshot(sess), closed_prev

    def find_idempotent_active_session(
        self,
        actor: str,
        track_id: int,
        idempotency_key: str | None,
    ) -> PlaybackSession | None:
        """Return matching active session if duplicate request shares actor, track_id, and idempotency_key."""
        if not idempotency_key:
            return None
        with self._lock:
            sid = self._active_by_actor.get(actor)
            if not sid:
                return None
            sess = self._sessions.get(sid)
            if (
                sess is not None
                and sess.active
                and sess.track_id == track_id
                and sess.idempotency_key == idempotency_key
            ):
                return self._snapshot(sess)
            return None

    def get_session(self, session_id: str, *, actor: str | None = None) -> PlaybackSession | None:
        """Return session snapshot, enforcing actor ownership when actor is specified."""
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                return None
            if actor is not None and sess.actor != actor:
                raise PermissionError("Acesso negado à sessão de reprodução de outro usuário.")
            return self._snapshot(sess)

    def require_session_access(self, session_id: str, actor: str) -> PlaybackSession:
        """Fetch session verifying existence and actor ownership."""
        sess = self.get_session(session_id, actor=actor)
        if sess is None:
            raise KeyError(f"Sessão de reprodução '{session_id}' não encontrada.")
        return sess

    def get_active_session(self, actor: str) -> PlaybackSession | None:
        with self._lock:
            sid = self._active_by_actor.get(actor)
            if not sid:
                return None
            sess = self._sessions.get(sid)
            if sess is None or not sess.active:
                return None
            return self._snapshot(sess)

    def is_session_current(
        self,
        session_id: str,
        *,
        actor: str | None = None,
        expected_generation: int | None = None,
    ) -> bool:
        """Return True iff session exists, is active, matches actor/generation, and is actor's current session."""
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None or not sess.active:
                return False
            if actor is not None and (sess.actor != actor or self._active_by_actor.get(actor) != session_id):
                return False
            if expected_generation is not None and sess.generation != expected_generation:
                return False
            return True

    def update_state(
        self,
        session_id: str,
        state: PlaybackState,
        *,
        expected_generation: int | None = None,
    ) -> PlaybackSession | None:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None or not sess.active:
                return None
            if expected_generation is not None and sess.generation != expected_generation:
                return None
            sess.state = state
            sess.last_activity_at = datetime.now(UTC)
            return self._snapshot(sess)

    def update_source(
        self,
        session_id: str,
        *,
        source_id: str | None,
        provider_id: str | None,
        duration_seconds: float | None = None,
        increment_recovery: bool = False,
        expected_generation: int | None = None,
    ) -> PlaybackSession | None:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None or not sess.active:
                return None
            if expected_generation is not None and sess.generation != expected_generation:
                return None
            sess.source_id = source_id
            sess.provider_id = provider_id
            if duration_seconds is not None:
                sess.duration_seconds = duration_seconds
            if increment_recovery:
                sess.recovery_attempts += 1
            sess.last_activity_at = datetime.now(UTC)
            return self._snapshot(sess)

    def update_progress(
        self,
        session_id: str,
        *,
        position_seconds: float,
        duration_seconds: float | None = None,
    ) -> PlaybackSession | None:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None or not sess.active:
                return None
            sess.position_seconds = max(0.0, float(position_seconds))
            if duration_seconds is not None and duration_seconds > 0:
                sess.duration_seconds = float(duration_seconds)
            sess.last_activity_at = datetime.now(UTC)
            return self._snapshot(sess)

    def mark_source_failed(
        self,
        session_id: str,
        source_id: str | None,
    ) -> PlaybackSession | None:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                return None
            if source_id and source_id not in sess.failed_source_ids:
                sess.failed_source_ids.append(source_id)
            sess.last_activity_at = datetime.now(UTC)
            return self._snapshot(sess)

    def record_error(
        self,
        session_id: str,
        *,
        category: PlaybackErrorCategory,
        message: str,
        provider_id: str | None = None,
        source_id: str | None = None,
        recoverable: bool = False,
        attempt: int = 0,
    ) -> PlaybackSession | None:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                return None
            sess.errors.append(
                SessionErrorRecord(
                    category=category,
                    provider_id=provider_id,
                    source_id=source_id,
                    message=message[:400],
                    recoverable=recoverable,
                    attempt=attempt,
                )
            )
            if len(sess.errors) > MAX_SESSION_ERRORS:
                del sess.errors[:-MAX_SESSION_ERRORS]
            if source_id and source_id not in sess.failed_source_ids and not recoverable:
                sess.failed_source_ids.append(source_id)
            sess.last_activity_at = datetime.now(UTC)
            return self._snapshot(sess)

    def mark_history_recorded(self, session_id: str) -> PlaybackSession | None:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                return None
            sess.history_recorded = True
            sess.last_activity_at = datetime.now(UTC)
            return self._snapshot(sess)

    def close_session(
        self,
        session_id: str,
        *,
        reason: SessionCloseReason,
        final_state: PlaybackState = PlaybackState.IDLE,
    ) -> PlaybackSession | None:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                return None
            if not sess.active:
                return self._snapshot(sess)
            now = datetime.now(UTC)
            sess.active = False
            sess.ended_at = now
            sess.last_activity_at = now
            sess.close_reason = reason
            sess.state = final_state
            if self._active_by_actor.get(sess.actor) == session_id:
                self._active_by_actor.pop(sess.actor, None)
            self._closed_order.append(session_id)
            self._evict_if_needed()
            return self._snapshot(sess)

    def list_sessions(self, *, actor: str, active_only: bool = False) -> list[PlaybackSession]:
        with self._lock:
            out = [self._snapshot(s) for s in self._sessions.values() if s.actor == actor]
        if active_only:
            out = [s for s in out if s.active]
        out.sort(key=lambda s: s.started_at, reverse=True)
        return out

    def is_owned_by(self, session_id: str, actor: str) -> bool:
        """Return True iff session exists and belongs strictly to actor."""
        with self._lock:
            sess = self._sessions.get(session_id)
            return bool(sess is not None and sess.actor == actor)

    def counts(self) -> dict[str, int]:
        """Return thread-safe session capacity and active/closed counts."""
        with self._lock:
            total = len(self._sessions)
            active = len(self._active_by_actor)
            return {
                "total_sessions": total,
                "active_sessions": active,
                "closed_sessions": max(0, total - active),
                "max_sessions": self._max_sessions,
                "max_history": self._max_history,
            }

    def cleanup_expired_sessions(
        self,
        *,
        idle_ttl_seconds: float = 1800.0,
        closed_ttl_seconds: float = 3600.0,
        now: datetime | None = None,
        protected_actors: set[str] | frozenset[str] | None = None,
    ) -> dict[str, int]:
        """Expire idle active sessions and purge aged closed sessions atomically."""
        ref_now = now or datetime.now(UTC)
        protected = protected_actors or frozenset()
        expired_active = 0
        purged_closed = 0
        with self._lock:
            for sid, sess in list(self._sessions.items()):
                if sess.active:
                    if sess.actor in protected:
                        continue
                    idle_age = (ref_now - sess.last_activity_at).total_seconds()
                    if idle_age >= idle_ttl_seconds:
                        sess.active = False
                        sess.ended_at = ref_now
                        sess.last_activity_at = ref_now
                        sess.close_reason = SessionCloseReason.EXPIRED
                        sess.state = PlaybackState.IDLE
                        if self._active_by_actor.get(sess.actor) == sid:
                            self._active_by_actor.pop(sess.actor, None)
                        self._closed_order.append(sid)
                        expired_active += 1

            for sid, sess in list(self._sessions.items()):
                if not sess.active:
                    closed_ref = sess.ended_at or sess.last_activity_at
                    closed_age = (ref_now - closed_ref).total_seconds()
                    if closed_age >= closed_ttl_seconds:
                        self._sessions.pop(sid, None)
                        purged_closed += 1

            if purged_closed > 0:
                self._closed_order = deque(sid for sid in self._closed_order if sid in self._sessions)
            self._evict_if_needed()

        return {"expired_active": expired_active, "purged_closed": purged_closed}

    def close_all_active(
        self, *, reason: SessionCloseReason = SessionCloseReason.USER_STOPPED
    ) -> list[PlaybackSession]:
        """Close every active session across all actors atomically for graceful shutdown."""
        now = datetime.now(UTC)
        closed_list: list[PlaybackSession] = []
        with self._lock:
            for sid in list(self._active_by_actor.values()):
                sess = self._sessions.get(sid)
                if sess is not None and sess.active:
                    sess.active = False
                    sess.ended_at = now
                    sess.last_activity_at = now
                    sess.close_reason = reason
                    sess.state = PlaybackState.IDLE
                    self._closed_order.append(sid)
                    closed_list.append(self._snapshot(sess))
            self._active_by_actor.clear()
            self._evict_if_needed()
        return closed_list
