"""Structured internal playback event bus and secret-safe diagnostic logging."""

from __future__ import annotations

import inspect
import logging
import threading
import uuid
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger("omniplaylist.playback.events")
diag_logger = logging.getLogger("omniplaylist.playback.diagnostic")

_SENSITIVE_KEY_TOKENS = (
    "token",
    "secret",
    "password",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "upstream_url",
    "client_id",
)


class PlaybackEventType(StrEnum):
    """Canonical internal events emitted by the central playback engine."""

    PLAYBACK_REQUESTED = "playback.requested"
    SOURCE_RESOLVED = "playback.source_resolved"
    PLAYBACK_STARTED = "playback.started"
    PLAYBACK_PAUSED = "playback.paused"
    PLAYBACK_RESUMED = "playback.resumed"
    PLAYBACK_BUFFERING = "playback.buffering"
    SOURCE_CHANGED = "playback.source_changed"
    TRACK_CHANGED = "playback.track_changed"
    PLAYBACK_FAILED = "playback.failed"
    PLAYBACK_RECOVERED = "playback.recovered"
    PLAYBACK_COMPLETED = "playback.completed"
    PLAYBACK_STOPPED = "playback.stopped"
    QUEUE_UPDATED = "queue.updated"
    SESSION_CREATED = "session.created"
    SESSION_CLOSED = "session.closed"


class PlaybackEvent(BaseModel):
    """Immutable internal event emitted for subscribers and diagnostics."""

    event_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    event_type: PlaybackEventType
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    request_id: str | None = None
    session_id: str | None = None
    track_id: int | None = None
    provider_id: str | None = None
    source_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


def _sanitize_value(key: str, value: Any) -> Any:
    low_key = key.lower()
    if any(tok in low_key for tok in _SENSITIVE_KEY_TOKENS):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _sanitize_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_value(key, item) for item in value]
    return value


def sanitize_diagnostic_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Strip sensitive keys recursively before storing or logging diagnostic payloads."""
    if not payload:
        return {}
    return {str(k): _sanitize_value(str(k), v) for k, v in payload.items()}


EventHandler = Callable[[PlaybackEvent], Any]


class PlaybackEventEmitter:
    """Thread-safe lightweight pub/sub emitter with bounded ring buffer for internal events."""

    def __init__(self, max_history: int = 200):
        self._lock = threading.RLock()
        self._subscribers: dict[str, tuple[EventHandler, frozenset[PlaybackEventType] | None]] = {}
        self._history: deque[PlaybackEvent] = deque(maxlen=max(10, max_history))

    def subscribe(
        self,
        handler: EventHandler,
        event_types: set[PlaybackEventType] | list[PlaybackEventType] | None = None,
    ) -> str:
        """Register an event handler optionally filtered by event_types; returns subscription ID."""
        sub_id = uuid.uuid4().hex
        allowed = frozenset(event_types) if event_types else None
        with self._lock:
            self._subscribers[sub_id] = (handler, allowed)
        return sub_id

    def unsubscribe(self, sub_id: str) -> bool:
        """Remove a previously registered subscription ID."""
        with self._lock:
            return self._subscribers.pop(sub_id, None) is not None

    def emit(
        self,
        event_type: PlaybackEventType,
        *,
        request_id: str | None = None,
        session_id: str | None = None,
        track_id: int | None = None,
        provider_id: str | None = None,
        source_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> PlaybackEvent:
        """Create, record, and dispatch a sanitized PlaybackEvent without letting handler errors fail playback."""
        event = PlaybackEvent(
            event_type=event_type,
            request_id=request_id,
            session_id=session_id,
            track_id=track_id,
            provider_id=provider_id,
            source_id=source_id,
            payload=sanitize_diagnostic_payload(payload),
        )
        with self._lock:
            self._history.append(event)
            targets = list(self._subscribers.items())

        for sub_id, (handler, allowed) in targets:
            if allowed is not None and event_type not in allowed:
                continue
            try:
                res = handler(event)
                if inspect.isawaitable(res):
                    # Synchronous emitter never awaits arbitrary coroutines; close unawaited coroutine cleanly
                    close_fn = getattr(res, "close", None)
                    if callable(close_fn):
                        close_fn()
            except Exception as exc:
                logger.warning("Playback event subscriber %s failed on %s: %s", sub_id, event_type.value, exc)

        return event

    def recent_events(
        self,
        *,
        limit: int = 50,
        session_id: str | None = None,
        event_type: PlaybackEventType | None = None,
    ) -> list[PlaybackEvent]:
        """Return recent internal events optionally filtered by session_id or event_type."""
        with self._lock:
            items = list(self._history)
        if session_id is not None:
            items = [ev for ev in items if ev.session_id == session_id]
        if event_type is not None:
            items = [ev for ev in items if ev.event_type == event_type]
        if limit <= 0:
            return []
        return items[-limit:]

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()


def log_playback_diagnostic(
    *,
    request_id: str | None,
    session_id: str | None,
    track_id: int | None,
    provider: str | None,
    source_id: str | None,
    operation: str,
    result: str,
    duration_ms: float | None = None,
    attempts: int = 0,
    error_category: str | None = None,
    detail: str | None = None,
) -> None:
    """Emit structured playback diagnostic log without leaking secrets or sensitive query URLs."""
    diag_logger.info(
        "playback_diag request_id=%s session_id=%s track_id=%s provider=%s source_id=%s "
        "op=%s result=%s duration_ms=%s attempts=%s error_category=%s detail=%s",
        request_id or "-",
        session_id or "-",
        track_id if track_id is not None else "-",
        provider or "-",
        source_id or "-",
        operation,
        result,
        round(duration_ms, 2) if duration_ms is not None else "-",
        attempts,
        error_category or "-",
        detail or "-",
    )

