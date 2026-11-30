"""Modular backend playback core engine package (OmniPlaylist 2.2 Stage 2)."""

from app.engines.playback.engine import PlaybackEngine, get_playback_engine
from app.engines.playback.events import PlaybackEvent, PlaybackEventEmitter, PlaybackEventType, PlaybackMetrics
from app.engines.playback.queue import DuplicatePolicy, PlaybackQueue, QueueItem, QueueSnapshot, RepeatMode
from app.engines.playback.recovery import (
    CircuitState,
    FailureClassification,
    PlaybackRecoveryManager,
    ProviderCircuitBreaker,
    RecoveryAction,
    classify_failure,
    is_signed_url_expired,
)
from app.engines.playback.session import (
    PlaybackSession,
    PlaybackSessionManager,
    SessionCloseReason,
    SessionErrorRecord,
)
from app.engines.playback.source_manager import (
    PlaybackSourceManager,
    QualityPreference,
    SourceRankingBreakdown,
    SourceSelectionDecision,
)
from app.engines.playback.state import (
    VALID_TRANSITIONS,
    InvalidStateTransitionError,
    PlaybackErrorCategory,
    PlaybackState,
    PlaybackStateMachine,
    StaleOperationError,
    StateTransitionRecord,
)

__all__ = [
    "CircuitState",
    "DuplicatePolicy",
    "FailureClassification",
    "InvalidStateTransitionError",
    "PlaybackEngine",
    "PlaybackErrorCategory",
    "PlaybackEvent",
    "PlaybackEventEmitter",
    "PlaybackEventType",
    "PlaybackMetrics",
    "PlaybackQueue",
    "PlaybackRecoveryManager",
    "PlaybackSession",
    "PlaybackSessionManager",
    "PlaybackSourceManager",
    "PlaybackState",
    "PlaybackStateMachine",
    "ProviderCircuitBreaker",
    "QualityPreference",
    "QueueItem",
    "QueueSnapshot",
    "RecoveryAction",
    "RepeatMode",
    "SessionCloseReason",
    "SessionErrorRecord",
    "SourceRankingBreakdown",
    "SourceSelectionDecision",
    "StaleOperationError",
    "StateTransitionRecord",
    "VALID_TRANSITIONS",
    "classify_failure",
    "get_playback_engine",
    "is_signed_url_expired",
]
