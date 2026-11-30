"""Error classification, signed-URL expiry detection, retry/backoff policy, and provider circuit breaker."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from pydantic import BaseModel

from app.core.security import SecurityValidationError
from app.engines.playback.state import PlaybackErrorCategory


class CircuitState(StrEnum):
    """Per-provider circuit breaker states."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class FailureClassification(BaseModel):
    """Structured recoverability policy derived from an HTTP status, exception, or category."""

    category: PlaybackErrorCategory
    retryable_same_source: bool = False
    allows_source_fallback: bool = True
    max_retries: int = 0
    retry_after_seconds: float | None = None
    counts_toward_circuit_breaker: bool = False
    reason: str = ""


class RecoveryAction(BaseModel):
    """Deterministic recovery step returned by PlaybackRecoveryManager."""

    action: str  # "retry_same" | "switch_source" | "abort"
    delay_seconds: float = 0.0
    next_source_id: str | None = None
    category: PlaybackErrorCategory
    reason: str = ""


def _parse_retry_after(raw: str | None, *, max_seconds: float = 120.0) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.isascii() and cleaned.isdigit():
        return min(max_seconds, float(max(0, int(cleaned))))
    try:
        target_dt = parsedate_to_datetime(cleaned)
        delta = target_dt.timestamp() - time.time()
        if delta > 0:
            return min(max_seconds, round(delta, 2))
    except (TypeError, ValueError):
        return None
    return None


def is_signed_url_expired(url: str | None, *, now_ts: int | None = None, leeway_seconds: int = 2) -> bool:
    """Detect whether a signed/temporary stream URL carries an expired timestamp without exposing the URL."""
    if not url:
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False

    qs = parse_qs(parsed.query, keep_blank_values=False)
    current = int(time.time()) if now_ts is None else int(now_ts)

    for key in ("exp", "expires", "Expires", "x-exp", "hdnea"):
        vals = qs.get(key)
        if not vals:
            continue
        raw_val = vals[0].strip()
        if key == "hdnea":
            # Akamai/CDN tokens like exp=1700000000~acl=...
            for part in raw_val.split("~"):
                if part.startswith("exp=") and part[4:].isdigit():
                    if int(part[4:]) <= current + leeway_seconds:
                        return True
        elif raw_val.isascii() and raw_val.isdigit():
            ts = int(raw_val)
            # Only compare plausible epoch timestamps (>= year 2001)
            if ts >= 1_000_000_000 and ts <= current + leeway_seconds:
                return True
    return False


def classify_failure(
    *,
    category: PlaybackErrorCategory | None = None,
    status_code: int | None = None,
    exc: BaseException | None = None,
    retry_after_header: str | None = None,
    message: str | None = None,
) -> FailureClassification:
    """Classify playback failure into recoverability, retry cap, and circuit-breaker policy."""
    retry_after = _parse_retry_after(retry_after_header)
    resolved_cat = category
    msg = (message or (str(exc) if exc is not None else "") or "").strip()
    low_msg = msg.lower()

    if resolved_cat is None:
        if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
            resolved_cat = PlaybackErrorCategory.TIMEOUT
        elif isinstance(exc, SecurityValidationError):
            if "expirad" in low_msg or "expired" in low_msg:
                resolved_cat = PlaybackErrorCategory.EXPIRED_URL
            else:
                resolved_cat = PlaybackErrorCategory.HTTP_403
        elif isinstance(exc, (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError, ConnectionError)):
            resolved_cat = PlaybackErrorCategory.CONNECTION_INTERRUPTED
        elif status_code is not None:
            if status_code == 401:
                resolved_cat = PlaybackErrorCategory.INVALID_CREDENTIALS
            elif status_code == 403:
                resolved_cat = PlaybackErrorCategory.HTTP_403
            elif status_code in (404, 410):
                resolved_cat = PlaybackErrorCategory.HTTP_404
            elif status_code == 429:
                resolved_cat = PlaybackErrorCategory.HTTP_429
            elif status_code == 504:
                resolved_cat = PlaybackErrorCategory.TIMEOUT
            elif 500 <= status_code < 600:
                resolved_cat = PlaybackErrorCategory.HTTP_5XX
            elif status_code == 415:
                resolved_cat = PlaybackErrorCategory.INCOMPATIBLE_FORMAT
            else:
                resolved_cat = PlaybackErrorCategory.SOURCE_UNAVAILABLE
        elif "expirad" in low_msg or "expired" in low_msg:
            resolved_cat = PlaybackErrorCategory.EXPIRED_URL
        elif "credencial" in low_msg or "credential" in low_msg or "unauthorized" in low_msg:
            resolved_cat = PlaybackErrorCategory.INVALID_CREDENTIALS
        elif "content-type" in low_msg or "formato" in low_msg or "codec" in low_msg:
            resolved_cat = PlaybackErrorCategory.INCOMPATIBLE_FORMAT
        elif "disconnect" in low_msg or "interromp" in low_msg or "connection" in low_msg:
            resolved_cat = PlaybackErrorCategory.CONNECTION_INTERRUPTED
        else:
            resolved_cat = PlaybackErrorCategory.UNKNOWN

    if resolved_cat in (
        PlaybackErrorCategory.TIMEOUT,
        PlaybackErrorCategory.CONNECTION_INTERRUPTED,
        PlaybackErrorCategory.HTTP_5XX,
    ):
        return FailureClassification(
            category=resolved_cat,
            retryable_same_source=True,
            allows_source_fallback=True,
            max_retries=2,
            retry_after_seconds=retry_after,
            counts_toward_circuit_breaker=True,
            reason=msg or f"Falha transitória ({resolved_cat.value}) elegível a retry limitado e fallback.",
        )

    if resolved_cat == PlaybackErrorCategory.HTTP_429:
        return FailureClassification(
            category=resolved_cat,
            retryable_same_source=True,
            allows_source_fallback=True,
            max_retries=2,
            retry_after_seconds=retry_after if retry_after is not None else 1.0,
            counts_toward_circuit_breaker=True,
            reason=msg or "Limite de taxa da origem (HTTP 429); respeitando Retry-After / fallback.",
        )

    if resolved_cat == PlaybackErrorCategory.INVALID_CREDENTIALS:
        return FailureClassification(
            category=resolved_cat,
            retryable_same_source=False,
            allows_source_fallback=True,
            max_retries=0,
            counts_toward_circuit_breaker=True,
            reason=msg or "Credencial inválida para o provedor; não repetir na mesma fonte.",
        )

    if resolved_cat in (
        PlaybackErrorCategory.HTTP_403,
        PlaybackErrorCategory.HTTP_404,
        PlaybackErrorCategory.EXPIRED_URL,
        PlaybackErrorCategory.INCOMPATIBLE_FORMAT,
        PlaybackErrorCategory.SOURCE_UNAVAILABLE,
        PlaybackErrorCategory.RESOLUTION_ERROR,
    ):
        return FailureClassification(
            category=resolved_cat,
            retryable_same_source=False,
            allows_source_fallback=True,
            max_retries=0,
            counts_toward_circuit_breaker=(
                resolved_cat
                in (
                    PlaybackErrorCategory.HTTP_403,
                    PlaybackErrorCategory.HTTP_404,
                    PlaybackErrorCategory.EXPIRED_URL,
                )
            ),
            reason=msg or f"Erro permanente para esta fonte ({resolved_cat.value}); tentar fallback se houver.",
        )

    return FailureClassification(
        category=PlaybackErrorCategory.UNKNOWN,
        retryable_same_source=False,
        allows_source_fallback=True,
        max_retries=0,
        counts_toward_circuit_breaker=False,
        reason=msg or "Falha desconhecida de reprodução.",
    )


class ProviderCircuitBreaker:
    """Thread-safe per-provider circuit breaker tracking consecutive failures and observed latency."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        cooldown_seconds: float = 30.0,
        max_providers: int = 128,
        clock: Callable[[], float] | None = None,
    ):
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_seconds = max(0.05, float(cooldown_seconds))
        self.max_providers = max(16, int(max_providers))
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._states: dict[str, dict[str, Any]] = {}

    def _evict_oldest_provider_unlocked(self) -> None:
        if len(self._states) < self.max_providers:
            return
        closed_candidates = [
            (entry.get("last_touched_at", 0.0), pid)
            for pid, entry in self._states.items()
            if entry["state"] == CircuitState.CLOSED
        ]
        if closed_candidates:
            _, victim = min(closed_candidates)
        else:
            _, victim = min((entry.get("last_touched_at", 0.0), pid) for pid, entry in self._states.items())
        self._states.pop(victim, None)

    def _entry(self, provider_id: str) -> dict[str, Any]:
        now = self._clock()
        entry = self._states.get(provider_id)
        if entry is None:
            self._evict_oldest_provider_unlocked()
            entry = {
                "state": CircuitState.CLOSED,
                "consecutive_failures": 0,
                "total_failures": 0,
                "opened_at": None,
                "half_open_probe_in_flight": False,
                "last_touched_at": now,
                "last_error_category": None,
                "last_latency_ms": None,
                "avg_latency_ms": None,
                "success_count": 0,
            }
            self._states[provider_id] = entry
        else:
            entry["last_touched_at"] = now
        return entry

    def _refresh_cooldown_unlocked(self, entry: dict[str, Any]) -> None:
        if entry["state"] != CircuitState.OPEN:
            return
        opened_at = entry["opened_at"]
        if opened_at is not None and (self._clock() - opened_at) >= self.cooldown_seconds:
            entry["state"] = CircuitState.HALF_OPEN
            entry["half_open_probe_in_flight"] = False

    def is_open(self, provider_id: str) -> bool:
        """Return True while provider circuit is OPEN or a HALF_OPEN probe is already in flight."""
        with self._lock:
            entry = self._entry(provider_id)
            self._refresh_cooldown_unlocked(entry)
            if entry["state"] == CircuitState.OPEN:
                return True
            if entry["state"] == CircuitState.HALF_OPEN and entry["half_open_probe_in_flight"]:
                return True
            return False

    def try_acquire_probe(self, provider_id: str) -> bool:
        """Allow at most one concurrent probe when HALF_OPEN; return True if request may proceed."""
        with self._lock:
            entry = self._entry(provider_id)
            self._refresh_cooldown_unlocked(entry)
            if entry["state"] == CircuitState.CLOSED:
                return True
            if entry["state"] == CircuitState.OPEN:
                return False
            if entry["half_open_probe_in_flight"]:
                return False
            entry["half_open_probe_in_flight"] = True
            return True

    def release_probe(self, provider_id: str) -> None:
        """Release an in-flight HALF_OPEN probe guard without changing failure/success counters."""
        with self._lock:
            entry = self._states.get(provider_id)
            if entry is not None:
                entry["half_open_probe_in_flight"] = False

    def record_latency(self, provider_id: str, latency_ms: float) -> None:
        with self._lock:
            entry = self._entry(provider_id)
            clean_ms = max(0.0, float(latency_ms))
            entry["last_latency_ms"] = round(clean_ms, 2)
            prev_avg = entry["avg_latency_ms"]
            if prev_avg is None:
                entry["avg_latency_ms"] = round(clean_ms, 2)
            else:
                entry["avg_latency_ms"] = round(prev_avg * 0.7 + clean_ms * 0.3, 2)

    def record_success(self, provider_id: str, *, latency_ms: float | None = None) -> None:
        with self._lock:
            entry = self._entry(provider_id)
            entry["state"] = CircuitState.CLOSED
            entry["consecutive_failures"] = 0
            entry["opened_at"] = None
            entry["half_open_probe_in_flight"] = False
            entry["success_count"] += 1
            if latency_ms is not None:
                self.record_latency(provider_id, latency_ms)

    def record_failure(self, provider_id: str, category: PlaybackErrorCategory) -> CircuitState:
        with self._lock:
            entry = self._entry(provider_id)
            entry["consecutive_failures"] += 1
            entry["total_failures"] += 1
            entry["last_error_category"] = category.value
            entry["half_open_probe_in_flight"] = False
            if entry["state"] == CircuitState.HALF_OPEN or entry["consecutive_failures"] >= self.failure_threshold:
                entry["state"] = CircuitState.OPEN
                entry["opened_at"] = self._clock()
            return CircuitState(entry["state"])

    def get_stats(self, provider_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._states.get(provider_id)
            if entry is None:
                entry = self._entry(provider_id)
            else:
                self._refresh_cooldown_unlocked(entry)
            return {
                "provider_id": provider_id,
                "state": str(entry["state"].value),
                "consecutive_failures": entry["consecutive_failures"],
                "total_failures": entry["total_failures"],
                "opened_at": entry["opened_at"],
                "half_open_probe_in_flight": bool(entry["half_open_probe_in_flight"]),
                "last_error_category": entry["last_error_category"],
                "last_latency_ms": entry["last_latency_ms"],
                "avg_latency_ms": entry["avg_latency_ms"],
                "success_count": entry["success_count"],
            }

    def get_all_stats(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            pids = list(self._states.keys())
        return {pid: self.get_stats(pid) for pid in pids}

    def cleanup_stale_providers(self, *, idle_ttl_seconds: float = 3600.0) -> int:
        """Prune idle CLOSED provider entries older than idle_ttl_seconds without touching active/open circuits."""
        now = self._clock()
        pruned = 0
        with self._lock:
            for pid, entry in list(self._states.items()):
                if (
                    entry["state"] == CircuitState.CLOSED
                    and entry["consecutive_failures"] == 0
                    and not entry["half_open_probe_in_flight"]
                    and (now - float(entry.get("last_touched_at", 0.0))) >= idle_ttl_seconds
                ):
                    self._states.pop(pid, None)
                    pruned += 1
        return pruned

    def reset(self, provider_id: str | None = None) -> None:
        with self._lock:
            if provider_id is None:
                self._states.clear()
            else:
                self._states.pop(provider_id, None)


class PlaybackRecoveryManager:
    """Decides bounded exponential retries or non-looping fallback switches on playback failure."""

    def __init__(
        self,
        *,
        base_backoff_seconds: float = 0.25,
        max_backoff_seconds: float = 8.0,
        max_retry_after_seconds: float = 30.0,
        max_session_recoveries: int = 4,
    ):
        self.base_backoff_seconds = max(0.0, float(base_backoff_seconds))
        self.max_backoff_seconds = max(0.05, float(max_backoff_seconds))
        self.max_retry_after_seconds = max(0.05, float(max_retry_after_seconds))
        self.max_session_recoveries = max(1, int(max_session_recoveries))

    def compute_backoff(self, attempt_index: int, retry_after_seconds: float | None = None) -> float:
        """Compute bounded exponential delay or honored Retry-After delay."""
        if retry_after_seconds is not None and retry_after_seconds >= 0:
            return round(min(self.max_retry_after_seconds, float(retry_after_seconds)), 3)
        delay = self.base_backoff_seconds * (2 ** max(0, int(attempt_index)))
        return round(min(self.max_backoff_seconds, delay), 3)

    def decide_recovery(
        self,
        classification: FailureClassification,
        *,
        current_source_id: str | None,
        same_source_retries: int,
        session_recovery_attempts: int,
        failed_source_ids: Iterable[str],
        available_fallback_source_ids: Iterable[str],
    ) -> RecoveryAction:
        """Determine next bounded recovery step without revisiting failed sources or looping."""
        if session_recovery_attempts >= self.max_session_recoveries:
            return RecoveryAction(
                action="abort",
                category=classification.category,
                reason=f"Limite máximo de recuperações da sessão ({self.max_session_recoveries}) atingido.",
            )

        if classification.retryable_same_source and same_source_retries < classification.max_retries:
            delay = self.compute_backoff(same_source_retries, classification.retry_after_seconds)
            return RecoveryAction(
                action="retry_same",
                delay_seconds=delay,
                next_source_id=current_source_id,
                category=classification.category,
                reason=(
                    f"Retry #{same_source_retries + 1} na mesma fonte após {delay:.2f}s "
                    f"({classification.category.value})."
                ),
            )

        failed_set = set(failed_source_ids)
        if current_source_id:
            failed_set.add(current_source_id)

        if classification.allows_source_fallback:
            for candidate_sid in available_fallback_source_ids:
                if candidate_sid and candidate_sid not in failed_set:
                    return RecoveryAction(
                        action="switch_source",
                        delay_seconds=0.0,
                        next_source_id=candidate_sid,
                        category=classification.category,
                        reason=f"Alternando para fonte de fallback autorizada '{candidate_sid}'.",
                    )

        return RecoveryAction(
            action="abort",
            category=classification.category,
            reason=classification.reason or "Nenhuma fonte alternativa autorizada disponível para recuperação.",
        )
