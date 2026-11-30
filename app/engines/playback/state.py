"""Explicit validated playback state machine with monotonic generation concurrency guards."""

from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field

logger = logging.getLogger("omniplaylist.playback.state")


class PlaybackState(StrEnum):
    """Strict lifecycle states for the central playback engine."""

    IDLE = "idle"
    RESOLVING = "resolving"
    READY = "ready"
    PLAYING = "playing"
    PAUSED = "paused"
    BUFFERING = "buffering"
    STOPPING = "stopping"
    ERROR = "error"


class PlaybackErrorCategory(StrEnum):
    """Classified error taxonomy for recovery decisions and diagnostics."""

    TIMEOUT = "timeout"
    HTTP_403 = "http_403"
    HTTP_404 = "http_404"
    HTTP_429 = "http_429"
    HTTP_5XX = "http_5xx"
    SOURCE_UNAVAILABLE = "source_unavailable"
    INVALID_CREDENTIALS = "invalid_credentials"
    INCOMPATIBLE_FORMAT = "incompatible_format"
    EXPIRED_URL = "expired_url"
    RESOLUTION_ERROR = "resolution_error"
    CONNECTION_INTERRUPTED = "connection_interrupted"
    UNKNOWN = "unknown"


class InvalidStateTransitionError(ValueError):
    """Raised when an operation attempts an illegal playback state transition."""


class StaleOperationError(RuntimeError):
    """Raised when an asynchronous operation finishes after a newer request superseded its generation."""


VALID_TRANSITIONS: dict[PlaybackState, frozenset[PlaybackState]] = {
    PlaybackState.IDLE: frozenset({PlaybackState.RESOLVING}),
    PlaybackState.RESOLVING: frozenset({PlaybackState.READY, PlaybackState.ERROR, PlaybackState.STOPPING}),
    PlaybackState.READY: frozenset(
        {
            PlaybackState.PLAYING,
            PlaybackState.BUFFERING,
            PlaybackState.RESOLVING,
            PlaybackState.STOPPING,
            PlaybackState.ERROR,
        }
    ),
    PlaybackState.PLAYING: frozenset(
        {
            PlaybackState.PAUSED,
            PlaybackState.BUFFERING,
            PlaybackState.STOPPING,
            PlaybackState.RESOLVING,
            PlaybackState.ERROR,
        }
    ),
    PlaybackState.PAUSED: frozenset(
        {
            PlaybackState.PLAYING,
            PlaybackState.BUFFERING,
            PlaybackState.STOPPING,
            PlaybackState.RESOLVING,
            PlaybackState.ERROR,
        }
    ),
    PlaybackState.BUFFERING: frozenset(
        {
            PlaybackState.PLAYING,
            PlaybackState.PAUSED,
            PlaybackState.STOPPING,
            PlaybackState.RESOLVING,
            PlaybackState.ERROR,
        }
    ),
    PlaybackState.STOPPING: frozenset({PlaybackState.IDLE, PlaybackState.ERROR}),
    PlaybackState.ERROR: frozenset({PlaybackState.RESOLVING, PlaybackState.STOPPING, PlaybackState.IDLE}),
}


class StateTransitionRecord(BaseModel):
    """Diagnostic record of a validated playback state transition."""

    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    from_state: PlaybackState
    to_state: PlaybackState
    session_id: str | None = None
    request_id: str | None = None
    reason: str = ""
    generation: int = 0


class PlaybackStateMachine:
    """Thread-safe playback state machine preventing contradictory states and stale overwrites."""

    def __init__(self, initial_state: PlaybackState = PlaybackState.IDLE):
        self._lock = threading.RLock()
        self._state = initial_state
        self._generation = 0
        self._history: deque[StateTransitionRecord] = deque(maxlen=50)

    @property
    def state(self) -> PlaybackState:
        with self._lock:
            return self._state

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def bump_generation(self) -> int:
        """Advance monotonic generation to invalidate any in-flight resolution or recovery."""
        with self._lock:
            self._generation += 1
            return self._generation

    def can_transition(self, target: PlaybackState) -> bool:
        with self._lock:
            return target in VALID_TRANSITIONS[self._state]

    def transition(
        self,
        target: PlaybackState,
        *,
        session_id: str | None = None,
        request_id: str | None = None,
        reason: str = "",
        expected_generation: int | None = None,
    ) -> StateTransitionRecord:
        """Validate and apply state transition, enforcing optional expected_generation guard."""
        with self._lock:
            if expected_generation is not None and expected_generation != self._generation:
                raise StaleOperationError(
                    f"Operação obsoleta ignorada (geração esperada={expected_generation}, atual={self._generation})."
                )
            allowed = VALID_TRANSITIONS[self._state]
            if target not in allowed:
                raise InvalidStateTransitionError(
                    f"Transição de estado inválida: {self._state.value} -> {target.value}."
                )
            prev = self._state
            self._state = target
            rec = StateTransitionRecord(
                from_state=prev,
                to_state=target,
                session_id=session_id,
                request_id=request_id,
                reason=reason,
                generation=self._generation,
            )
            self._history.append(rec)
            logger.info(
                "playback.state_transition request_id=%s session_id=%s gen=%s %s->%s reason=%s",
                request_id or "-",
                session_id or "-",
                self._generation,
                prev.value,
                target.value,
                reason or "-",
            )
            return rec

    def recent_transitions(self, limit: int = 20) -> list[StateTransitionRecord]:
        with self._lock:
            if limit <= 0:
                return []
            return list(self._history)[-limit:]

