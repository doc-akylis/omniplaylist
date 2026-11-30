"""Deterministic source scoring, eligibility checks, and fallback ranking for playback."""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field
from sqlmodel import Session

from app.core.models import UnifiedTrack
from app.engines.playback.recovery import ProviderCircuitBreaker
from app.sources.playback_capabilities import (
    PlaybackCapabilitiesRegistry,
    RangeSupport,
    ResolvedPlaybackSource,
    ResolvedSourceType,
)

if TYPE_CHECKING:
    from app.engines.playback_service import PlaybackService

_LOSSLESS_CODECS = frozenset({"flac", "wav", "pcm_s16le", "pcm_s24le", "alac", "aiff", "aif"})


class QualityPreference(StrEnum):
    """Deterministic source ranking profile."""

    LOSSLESS_FIRST = "lossless_first"
    LOW_LATENCY = "low_latency"
    PREVIEW_FALLBACK_ONLY = "preview_fallback_only"


class SourceRankingBreakdown(BaseModel):
    """Explainable scoring and eligibility record for a resolved source candidate."""

    source_id: str
    provider_id: str
    source_type: ResolvedSourceType
    eligible: bool
    exclusion_reason: str | None = None
    score: float = 0.0
    reasons: list[str] = Field(default_factory=list)
    range_support: RangeSupport = RangeSupport.UNKNOWN
    is_preview: bool = False
    quality_evidence_type: str = "DECLARED"
    origin_classification: str = "UNKNOWN_SOURCE"
    latency_ms: float | None = None
    recent_failures: int = 0


class SourceSelectionDecision(BaseModel):
    """Deterministic source selection result with ranked fallback order and diagnostics."""

    track_id: int
    preference: QualityPreference
    selected_source_id: str | None = None
    selected_provider_id: str | None = None
    selected_source_type: ResolvedSourceType = ResolvedSourceType.UNAVAILABLE
    selected_stream_url: str | None = None
    fallback_source_ids: list[str] = Field(default_factory=list)
    candidates_ranked: list[SourceRankingBreakdown] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)
    unavailable_reason: str | None = None


class PlaybackSourceManager:
    """Selects deterministic primary and fallback sources strictly among authorized playable origins."""

    def __init__(
        self,
        playback_service: PlaybackService,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        capabilities_registry: PlaybackCapabilitiesRegistry | None = None,
    ):
        self.playback_service = playback_service
        self.circuit_breaker = circuit_breaker or playback_service.circuit_breaker or ProviderCircuitBreaker()
        self.capabilities_registry = capabilities_registry or playback_service.capabilities_registry

    def _score_candidate(
        self,
        src: ResolvedPlaybackSource,
        *,
        track: UnifiedTrack,
        preference: QualityPreference,
    ) -> tuple[float, list[str], float | None, int]:
        score = 0.0
        reasons: list[str] = []

        # 1. Base tier by content class and preference
        if src.source_type == ResolvedSourceType.LOCAL_FILE and not src.is_preview:
            base = 820.0 if preference == QualityPreference.LOW_LATENCY else 1000.0
            score += base
            reasons.append(f"Arquivo local completo (+{int(base)})")
        elif src.source_type == ResolvedSourceType.AUTHORIZED_STREAM:
            base = 650.0 if preference == QualityPreference.LOW_LATENCY else 600.0
            score += base
            reasons.append(f"Stream integral autorizado (+{int(base)})")
        elif src.source_type == ResolvedSourceType.LOCAL_FILE and src.is_preview:
            score += 400.0
            reasons.append("Prévia em cache local (+400)")
        elif src.source_type == ResolvedSourceType.AUTHORIZED_PREVIEW:
            base = 180.0 if preference == QualityPreference.PREVIEW_FALLBACK_ONLY else 220.0
            score += base
            reasons.append(f"Prévia autorizada limitada (+{int(base)})")

        # 2. Audio format / quality bonuses
        codec = (src.codec or "").strip().lower()
        if codec in _LOSSLESS_CODECS:
            q_bonus = 140.0 if preference == QualityPreference.LOSSLESS_FIRST else 45.0
            score += q_bonus
            reasons.append(f"Codec lossless '{codec}' (+{int(q_bonus)})")
        elif codec:
            score += 20.0
            reasons.append(f"Codec '{codec}' (+20)")

        if src.bit_depth:
            bd_bonus = 30.0 if src.bit_depth >= 24 else (15.0 if src.bit_depth >= 16 else 0.0)
            if bd_bonus > 0:
                score += bd_bonus
                reasons.append(f"{src.bit_depth}-bit (+{int(bd_bonus)})")

        if src.sample_rate_hz:
            sr_bonus = 20.0 if src.sample_rate_hz >= 48000 else (10.0 if src.sample_rate_hz >= 44100 else 0.0)
            if sr_bonus > 0:
                score += sr_bonus
                reasons.append(f"{src.sample_rate_hz} Hz (+{int(sr_bonus)})")

        if src.bitrate_kbps and codec not in _LOSSLESS_CODECS:
            br_bonus = round(min(40.0, src.bitrate_kbps / 10.0), 1)
            score += br_bonus
            reasons.append(f"{src.bitrate_kbps} kbps (+{br_bonus})")

        # 3. Duration completeness
        if src.duration_ms and src.duration_ms >= 60_000 and not src.is_preview:
            score += 15.0
            reasons.append("Duração completa >=60s (+15)")
        elif track.duration_ms and src.is_preview and track.duration_ms > 45_000:
            score -= 10.0
            reasons.append("Duração parcial de prévia (-10)")

        # 4. Byte-range capability
        if src.range_support == RangeSupport.SUPPORTED:
            score += 35.0
            reasons.append("Suporte a HTTP Range (+35)")
        elif src.range_support == RangeSupport.UNKNOWN:
            score += 10.0
            reasons.append("Suporte a Range desconhecido (+10)")

        # 4b. Declared vs verified quality evidence and transcode penalties
        if src.quality_evidence_type in ("MEASURED", "VERIFIED"):
            score += 25.0
            reasons.append(f"Qualidade verificada [{src.quality_evidence_type}] (+25)")
        if src.suspected_transcode or src.origin_classification in ("SUSPECTED_TRANSCODE", "FAKE_LOSSLESS"):
            score -= 220.0
            reasons.append("Transcodificação suspeita / falso lossless (-220)")
        elif src.is_derivative and codec in _LOSSLESS_CODECS:
            score -= 90.0
            reasons.append("Derivativo marcado como lossless (-90)")

        # 5. Latency and failure history from circuit breaker
        stats = self.circuit_breaker.get_stats(src.provider_id)
        latency_ms = stats.get("avg_latency_ms")
        recent_failures = int(stats.get("consecutive_failures") or 0)

        if src.provider_id == "local_file" and preference == QualityPreference.LOW_LATENCY:
            score += 150.0
            reasons.append("Zero latência de rede (+150)")
        elif isinstance(latency_ms, (int, float)) and latency_ms > 0:
            divisor = 5.0 if preference == QualityPreference.LOW_LATENCY else 15.0
            cap = 220.0 if preference == QualityPreference.LOW_LATENCY else 120.0
            lat_pen = round(min(cap, float(latency_ms) / divisor), 1)
            score -= lat_pen
            reasons.append(f"Latência média {latency_ms:.0f}ms (-{lat_pen})")

        if recent_failures > 0:
            fail_pen = 70.0 * recent_failures
            score -= fail_pen
            reasons.append(f"Falhas recentes x{recent_failures} (-{int(fail_pen)})")

        return round(score, 2), reasons, latency_ms, recent_failures

    def select_sources(
        self,
        session: Session,
        track: UnifiedTrack,
        *,
        preferred_source_id: str | None = None,
        preference: QualityPreference = QualityPreference.LOSSLESS_FIRST,
        exclude_source_ids: Iterable[str] = (),
        allow_circuit_open: bool = False,
    ) -> SourceSelectionDecision:
        """Rank all resolved track sources deterministically and produce primary + fallback plan."""
        if track.id is None:
            raise ValueError("Faixa precisa possuir id persistido.")

        resolution = self.playback_service.resolve_track_sources(session, track)
        excluded = {s for s in exclude_source_ids if s}
        diagnostics: list[str] = []
        ranked: list[SourceRankingBreakdown] = []

        if preferred_source_id and preferred_source_id not in {s.source_id for s in resolution.sources}:
            diagnostics.append(f"Fonte solicitada '{preferred_source_id}' não existe para esta faixa.")

        for src in resolution.sources:
            if not src.playable:
                ranked.append(
                    SourceRankingBreakdown(
                        source_id=src.source_id,
                        provider_id=src.provider_id,
                        source_type=src.source_type,
                        eligible=False,
                        exclusion_reason=src.reason or f"Fonte '{src.source_type.value}' não reproduzível.",
                        range_support=src.range_support,
                        is_preview=src.is_preview,
                    )
                )
                diagnostics.append(f"{src.provider_id} ({src.source_id}): excluída — {src.reason}")
                continue

            if src.source_id in excluded:
                ranked.append(
                    SourceRankingBreakdown(
                        source_id=src.source_id,
                        provider_id=src.provider_id,
                        source_type=src.source_type,
                        eligible=False,
                        exclusion_reason="Fonte já falhou nesta tentativa/sessão.",
                        range_support=src.range_support,
                        is_preview=src.is_preview,
                    )
                )
                diagnostics.append(f"{src.provider_id} ({src.source_id}): excluída por falha prévia na sessão.")
                continue

            if not allow_circuit_open and self.circuit_breaker.is_open(src.provider_id):
                ranked.append(
                    SourceRankingBreakdown(
                        source_id=src.source_id,
                        provider_id=src.provider_id,
                        source_type=src.source_type,
                        eligible=False,
                        exclusion_reason=f"Circuit breaker aberto temporariamente para '{src.provider_id}'.",
                        range_support=src.range_support,
                        is_preview=src.is_preview,
                    )
                )
                diagnostics.append(f"{src.provider_id} ({src.source_id}): circuit breaker aberto.")
                continue

            sc, reasons, lat_ms, rec_fails = self._score_candidate(src, track=track, preference=preference)
            if preferred_source_id and src.source_id == preferred_source_id:
                sc += 5000.0
                reasons.insert(0, "Preferência explícita da solicitação (+5000)")

            ranked.append(
                SourceRankingBreakdown(
                    source_id=src.source_id,
                    provider_id=src.provider_id,
                    source_type=src.source_type,
                    eligible=True,
                    score=sc,
                    reasons=reasons,
                    range_support=src.range_support,
                    is_preview=src.is_preview,
                    quality_evidence_type=src.quality_evidence_type,
                    origin_classification=src.origin_classification,
                    latency_ms=lat_ms,
                    recent_failures=rec_fails,
                )
            )

        eligible = [r for r in ranked if r.eligible]
        eligible.sort(key=lambda r: (-r.score, r.source_id))
        ineligible = [r for r in ranked if not r.eligible]
        ordered_ranked = eligible + ineligible

        src_by_id = {s.source_id: s for s in resolution.sources}
        selected_src = src_by_id.get(eligible[0].source_id) if eligible else None
        fallback_ids = [r.source_id for r in eligible[1:]]

        unavailable_reason: str | None = None
        if selected_src is None:
            unavailable_reason = (
                diagnostics[0]
                if diagnostics
                else (resolution.unavailable_reason or "Nenhuma fonte reproduzível elegível encontrada.")
            )

        return SourceSelectionDecision(
            track_id=track.id,
            preference=preference,
            selected_source_id=selected_src.source_id if selected_src else None,
            selected_provider_id=selected_src.provider_id if selected_src else None,
            selected_source_type=selected_src.source_type if selected_src else ResolvedSourceType.UNAVAILABLE,
            selected_stream_url=selected_src.stream_url if selected_src else None,
            fallback_source_ids=fallback_ids,
            candidates_ranked=ordered_ranked,
            diagnostics=diagnostics,
            unavailable_reason=unavailable_reason,
        )
