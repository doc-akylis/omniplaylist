"""Backend playback service: source resolution, anti-SSRF streaming proxy, history, and queue optimization."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.config import get_settings
from app.core.matcher import TrackMatcher
from app.core.models import AcquisitionRecord, AudioProvenance, DownloadJob, UnifiedTrack, UserHistory
from app.core.security import (
    SecurityValidationError,
    build_safe_async_client,
    validate_authorized_audio_path,
    validate_external_url,
)
from app.engines.dj_intelligence import DJIntelligenceEngine, SequencerConfig
from app.engines.music_discovery import MusicDiscoveryEngine
from app.engines.playback.recovery import ProviderCircuitBreaker, is_signed_url_expired
from app.engines.playback.state import PlaybackErrorCategory
from app.sources.base import NormalizedTrackResult
from app.sources.playback_capabilities import (
    PlaybackCapabilitiesRegistry,
    PlaybackSourceKind,
    PlaybackTier,
    RangeSupport,
    ResolvedPlaybackSource,
    ResolvedSourceType,
    TrackPlaybackResolution,
)

logger = logging.getLogger("omniplaylist.playback")

MAX_PROXY_STREAM_BYTES = 150 * 1024 * 1024  # 150 MB ceiling for streamed audio proxy
MAX_PROXY_REDIRECTS = 5
PROXY_CHUNK_SIZE = 65536
DEFAULT_DEDUP_WINDOW_SECONDS = 30.0
MIN_COMPLETION_RATIO_FOR_PLAY = 0.50

_CLIENT_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_UPSTREAM_CONTENT_RANGE_RE = re.compile(r"^bytes (\d+)-(\d+)/(\d+|\*)$")
_UPSTREAM_416_RANGE_RE = re.compile(r"^bytes \*/(\d+)$")
_CATALOG_PROVIDERS = ("spotify", "musicbrainz", "discogs")
_STREAMING_NO_URL_PROVIDERS = ("qobuz", "sevendigital", "rights_foundry")


class PlaybackEventRequest(BaseModel):
    """Playback progress/completion payload used to record real listen events."""

    session_id: str | None = Field(default=None, max_length=128)
    source_id: str | None = Field(default=None, max_length=80)
    played_seconds: float | None = Field(default=None, ge=0.0)
    duration_seconds: float | None = Field(default=None, gt=0.0)
    progress_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    completed: bool = False
    trigger: str = Field(default="playback_progress", max_length=40)


class QueueOptimizeRequest(BaseModel):
    """Queue ordering request using existing DJIntelligenceEngine metrics."""

    track_ids: list[int] = Field(..., min_length=1, max_length=200)
    current_track_id: int | None = None
    mode: str = Field(default="harmonic_flow")
    bpm_tolerance_pct: float = Field(default=6.0, ge=0.5, le=30.0)
    allow_half_time: bool = True
    allow_double_time: bool = True
    allow_repeated_artists: bool = True


@dataclass(frozen=True)
class _ResolvedRemoteTarget:
    """Server-only remote stream target kept strictly internal to the backend."""

    source_id: str
    provider_id: str
    upstream_url: str | None
    allowed_hosts: set[str]
    source_type: ResolvedSourceType
    range_support: RangeSupport
    request_headers: tuple[tuple[str, str], ...] = ()
    auth_query_params: tuple[tuple[str, str], ...] = ()
    security_blocked_reason: str | None = None


def redact_url_for_log(url: str | None) -> str:
    """Return only scheme://host for logging without query strings, credentials, or paths."""
    if not url:
        return "[empty-url]"
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return "[invalid-url]"
    if not parsed.scheme or not parsed.hostname:
        return "[invalid-url]"
    return f"{parsed.scheme.lower()}://{parsed.hostname.lower()}"


def validate_stream_url(
    url: str,
    allowed_hosts: set[str],
    *,
    resolve_dns: bool = False,
) -> str:
    """Strictly validate an HTTPS stream URL against a provider host allowlist and anti-SSRF policy."""
    if not allowed_hosts:
        raise SecurityValidationError("Allowlist de hosts vazia para streaming remoto.")
    clean = (url or "").strip()
    if not clean:
        raise SecurityValidationError("URL de stream vazia não permitida.")
    parsed = urlparse(clean)
    if parsed.scheme.lower() != "https":
        raise SecurityValidationError(f"Esquema '{parsed.scheme}' não permitido para streaming remoto (exigido HTTPS).")
    return validate_external_url(
        clean,
        allowed_hosts=allowed_hosts,
        resolve_dns=resolve_dns,
        fail_closed_on_dns_error=resolve_dns,
    )


def _validate_client_range_header(raw_range: str | None) -> str | None:
    """Validate incoming Range header syntax before querying an upstream origin."""
    if raw_range is None or not raw_range.strip():
        return None
    cleaned = raw_range.strip()
    match = _CLIENT_RANGE_RE.fullmatch(cleaned)
    if not match or (not match.group(1) and not match.group(2)):
        raise HTTPException(status_code=416, detail="Cabeçalho Range inválido.")
    if match.group(1) and match.group(2):
        if int(match.group(1)) > int(match.group(2)):
            raise HTTPException(status_code=416, detail="Intervalo Range inválido (início > fim).")
    return cleaned


def _parse_safe_content_type(raw_ct: str | None) -> str | None:
    if not raw_ct:
        return None
    media_type = raw_ct.split(";", 1)[0].strip().lower()
    if media_type.startswith("audio/") or media_type == "application/ogg":
        return media_type
    return None


def _parse_safe_content_length(raw_len: str | None, max_bytes: int) -> int | None:
    if raw_len is None or not raw_len.strip():
        return None
    cleaned = raw_len.strip()
    if not cleaned.isascii() or not cleaned.isdigit() or len(cleaned) > 15:
        raise HTTPException(status_code=502, detail="Content-Length inválido retornado pela origem.")
    val = int(cleaned)
    if val > max_bytes:
        raise HTTPException(status_code=502, detail="Stream remoto excede o limite máximo permitido.")
    return val


def _validate_upstream_content_range(raw_cr: str | None) -> str:
    if not raw_cr:
        raise HTTPException(status_code=502, detail="Resposta parcial 206 da origem sem Content-Range.")
    cleaned = raw_cr.strip()
    match = _UPSTREAM_CONTENT_RANGE_RE.fullmatch(cleaned)
    if not match:
        raise HTTPException(status_code=502, detail="Content-Range inválido retornado pela origem.")
    start = int(match.group(1))
    end = int(match.group(2))
    total_str = match.group(3)
    if end < start:
        raise HTTPException(status_code=502, detail="Content-Range inconsistente retornado pela origem.")
    if total_str != "*":
        total = int(total_str)
        if end >= total:
            raise HTTPException(status_code=502, detail="Content-Range excede tamanho total declarado.")
    return cleaned


def _to_utc_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class PlaybackService:
    """Coordinates verified source resolution, SSRF-safe audio proxying, play history, and queue sequencing."""

    def __init__(
        self,
        capabilities_registry: PlaybackCapabilitiesRegistry | None = None,
        discovery_engine: MusicDiscoveryEngine | None = None,
        dj_intelligence: DJIntelligenceEngine | None = None,
        stream_transport: httpx.AsyncBaseTransport | None = None,
        circuit_breaker: ProviderCircuitBreaker | None = None,
    ):
        self.capabilities_registry = capabilities_registry or PlaybackCapabilitiesRegistry()
        self.discovery_engine = discovery_engine or MusicDiscoveryEngine()
        self.dj_intelligence = dj_intelligence or DJIntelligenceEngine()
        self._stream_transport = stream_transport
        self.circuit_breaker = circuit_breaker or ProviderCircuitBreaker()

    def _build_playback_metadata(self, track: UnifiedTrack) -> dict[str, Any]:
        return {
            "bpm": track.bpm,
            "key": track.key,
            "camelot_code": track.camelot_code,
            "energy": track.energy,
            "integrated_lufs": track.integrated_lufs,
            "true_peak_dbfs": track.true_peak_dbfs,
            "replay_gain": track.replay_gain,
            "has_synced_lyrics": bool(track.lyrics_synced),
            "has_plain_lyrics": bool(track.lyrics_plain),
            "play_count": track.play_count,
            "last_played_at": track.last_played_at.isoformat() if track.last_played_at else None,
            "codec": track.codec,
            "bitrate_kbps": track.bitrate_kbps,
            "sample_rate_hz": track.sample_rate_hz,
            "bit_depth": track.bit_depth,
            "is_preview": track.is_preview,
        }

    def _collect_track_sources(
        self,
        session: Session,
        track: UnifiedTrack,
    ) -> tuple[list[ResolvedPlaybackSource], dict[str, _ResolvedRemoteTarget]]:
        sources: list[ResolvedPlaybackSource] = []
        remote_targets: dict[str, _ResolvedRemoteTarget] = {}
        seen_urls: set[str] = set()
        represented_providers: set[str] = set()
        remote_counter = 0

        # 1. Local file source (strict path containment + magic-byte verification)
        if track.local_path:
            allowed_dirs = get_settings().authorized_media_dirs()
            try:
                _path, _mime = validate_authorized_audio_path(
                    track.local_path,
                    allowed_dirs,
                    check_magic_bytes=True,
                )
                local_type = (
                    ResolvedSourceType.AUTHORIZED_PREVIEW if track.is_preview else ResolvedSourceType.LOCAL_FILE
                )
                sources.append(
                    ResolvedPlaybackSource(
                        source_id="local",
                        provider_id="local_file",
                        provider_name="Arquivo Local",
                        source_type=local_type,
                        playable=True,
                        is_preview=bool(track.is_preview),
                        requires_proxy=False,
                        range_support=RangeSupport.SUPPORTED,
                        stream_url=f"/api/audio/stream/{track.id}",
                        codec=track.codec,
                        bitrate_kbps=track.bitrate_kbps,
                        sample_rate_hz=track.sample_rate_hz,
                        bit_depth=track.bit_depth,
                        duration_ms=track.duration_ms,
                        license_info="Acervo local autorizado",
                        quality_evidence_type="MEASURED"
                        if (track.analyzed_at is not None or track.integrated_lufs is not None)
                        else "DECLARED",
                        origin_classification="LOCAL_FILE",
                        playback_tier=PlaybackTier.LOCAL_FILE.value,
                        reason=(
                            "Arquivo local autorizado disponível para streaming com suporte a HTTP Range."
                            if not track.is_preview
                            else "Prévia local autorizada disponível."
                        ),
                    )
                )
            except FileNotFoundError:
                sources.append(
                    ResolvedPlaybackSource(
                        source_id="local",
                        provider_id="local_file",
                        provider_name="Arquivo Local",
                        source_type=ResolvedSourceType.UNAVAILABLE,
                        playable=False,
                        is_preview=False,
                        requires_proxy=False,
                        range_support=RangeSupport.SUPPORTED,
                        reason="Arquivo local configurado não encontrado no disco.",
                    )
                )
            except SecurityValidationError as sec_err:
                sources.append(
                    ResolvedPlaybackSource(
                        source_id="local",
                        provider_id="local_file",
                        provider_name="Arquivo Local",
                        source_type=ResolvedSourceType.UNAVAILABLE,
                        playable=False,
                        is_preview=False,
                        requires_proxy=False,
                        range_support=RangeSupport.SUPPORTED,
                        reason=f"Arquivo local bloqueado pela política de segurança: {sec_err}",
                    )
                )
            represented_providers.add("local_file")

        def _register_remote_candidate(
            provider_hint: str | None,
            raw_url: str | None,
            *,
            license_info: str | None = None,
            codec: str | None = None,
            bitrate_kbps: int | None = None,
            sample_rate_hz: int | None = None,
            bit_depth: int | None = None,
            quality_evidence_type: str = "DECLARED",
            origin_classification: str = "UNKNOWN_SOURCE",
            suspected_transcode: bool = False,
            is_derivative: bool = False,
        ) -> None:
            nonlocal remote_counter
            clean_url = (raw_url or "").strip() or None
            if clean_url and clean_url in seen_urls:
                return

            inferred = self.capabilities_registry.infer_provider_from_url(clean_url) if clean_url else None
            pid = (provider_hint or inferred or "").strip().lower()
            cap = self.capabilities_registry.get_capability(pid) if pid else None

            if clean_url:
                seen_urls.add(clean_url)

            if cap is None:
                if not clean_url:
                    return
                remote_counter += 1
                sid = f"remote_{remote_counter}"
                sources.append(
                    ResolvedPlaybackSource(
                        source_id=sid,
                        provider_id=pid or "external_unverified",
                        provider_name="Fonte Externa Não Verificada",
                        source_type=ResolvedSourceType.UNAVAILABLE,
                        playable=False,
                        requires_proxy=False,
                        range_support=RangeSupport.UNSUPPORTED,
                        reason="Provedor/host sem contrato verificado nem allowlist autorizada.",
                    )
                )
                remote_targets[sid] = _ResolvedRemoteTarget(
                    source_id=sid,
                    provider_id=pid or "external_unverified",
                    upstream_url=clean_url,
                    allowed_hosts=set(),
                    source_type=ResolvedSourceType.UNAVAILABLE,
                    range_support=RangeSupport.UNSUPPORTED,
                    security_blocked_reason="Provedor/host fora da allowlist autorizada.",
                )
                return

            represented_providers.add(cap.provider_id)

            # Catalog-only or providers declaring streaming without playable URLs
            if not cap.provides_playable_url:
                remote_counter += 1
                sid = f"provider_{cap.provider_id}_{remote_counter}"
                if cap.declared_supports_streaming:
                    sources.append(
                        ResolvedPlaybackSource(
                            source_id=sid,
                            provider_id=cap.provider_id,
                            provider_name=cap.name,
                            source_type=ResolvedSourceType.UNAVAILABLE,
                            playable=False,
                            requires_proxy=False,
                            range_support=RangeSupport.UNSUPPORTED,
                            reason=(
                                f"{cap.name} declara streaming, porém não fornece URL reproduzível "
                                f"({cap.verified_contract_note})."
                            ),
                        )
                    )
                else:
                    sources.append(
                        ResolvedPlaybackSource(
                            source_id=sid,
                            provider_id=cap.provider_id,
                            provider_name=cap.name,
                            source_type=ResolvedSourceType.METADATA_ONLY,
                            playable=False,
                            requires_proxy=False,
                            range_support=RangeSupport.UNSUPPORTED,
                            reason=f"{cap.name} fornece apenas metadados/catálogo (sem áudio reproduzível).",
                        )
                    )
                return

            # Credential check for authenticated playable sources (e.g., SoundCloud, Jamendo, Freesound)
            if cap.requires_auth and not cap.auth_configured:
                remote_counter += 1
                sid = f"provider_{cap.provider_id}_{remote_counter}"
                missing = ", ".join(cap.missing_credentials) or "credenciais"
                sources.append(
                    ResolvedPlaybackSource(
                        source_id=sid,
                        provider_id=cap.provider_id,
                        provider_name=cap.name,
                        source_type=ResolvedSourceType.UNAVAILABLE,
                        playable=False,
                        is_preview=(cap.source_kind == PlaybackSourceKind.PREVIEW),
                        requires_proxy=cap.requires_backend_proxy,
                        range_support=cap.range_support,
                        reason=f"{cap.name} indisponível: configure {missing}.",
                    )
                )
                return

            if not clean_url:
                remote_counter += 1
                sid = f"provider_{cap.provider_id}_{remote_counter}"
                sources.append(
                    ResolvedPlaybackSource(
                        source_id=sid,
                        provider_id=cap.provider_id,
                        provider_name=cap.name,
                        source_type=ResolvedSourceType.UNAVAILABLE,
                        playable=False,
                        is_preview=(cap.source_kind == PlaybackSourceKind.PREVIEW),
                        requires_proxy=cap.requires_backend_proxy,
                        range_support=cap.range_support,
                        reason=f"{cap.name} não possui URL reproduzível associada a esta faixa.",
                    )
                )
                return

            allowed_hosts = self.capabilities_registry.get_allowed_hosts(cap.provider_id)
            remote_counter += 1
            sid = f"{cap.provider_id}_{remote_counter}"
            try:
                validated = validate_stream_url(clean_url, allowed_hosts=allowed_hosts, resolve_dns=False)
                if is_signed_url_expired(validated):
                    raise SecurityValidationError("URL assinada de stream expirada.")
            except SecurityValidationError as sec_err:
                logger.warning(
                    "Blocked unsafe source URL for track_id=%s provider=%s (%s)",
                    track.id,
                    cap.provider_id,
                    sec_err,
                )
                sources.append(
                    ResolvedPlaybackSource(
                        source_id=sid,
                        provider_id=cap.provider_id,
                        provider_name=cap.name,
                        source_type=ResolvedSourceType.UNAVAILABLE,
                        playable=False,
                        is_preview=(cap.source_kind == PlaybackSourceKind.PREVIEW),
                        requires_proxy=False,
                        range_support=cap.range_support,
                        reason=f"URL de stream bloqueada por política de segurança ({sec_err}).",
                    )
                )
                remote_targets[sid] = _ResolvedRemoteTarget(
                    source_id=sid,
                    provider_id=cap.provider_id,
                    upstream_url=clean_url,
                    allowed_hosts=allowed_hosts,
                    source_type=ResolvedSourceType.UNAVAILABLE,
                    range_support=cap.range_support,
                    security_blocked_reason=str(sec_err),
                )
                return

            is_prev = cap.source_kind == PlaybackSourceKind.PREVIEW
            res_type = ResolvedSourceType.AUTHORIZED_PREVIEW if is_prev else ResolvedSourceType.AUTHORIZED_STREAM
            adapter = self.capabilities_registry.source_registry.get_adapter(cap.provider_id)
            req_hdrs: tuple[tuple[str, str], ...] = ()
            auth_qs: tuple[tuple[str, str], ...] = ()
            if adapter is not None:
                base_hdrs = adapter.get_stream_headers()
                extra_hdrs, extra_qs = adapter.get_stream_auth()
                merged_hdrs = {**base_hdrs, **extra_hdrs}
                req_hdrs = tuple((str(k), str(v)) for k, v in merged_hdrs.items() if v)
                auth_qs = tuple((str(k), str(v)) for k, v in extra_qs.items() if v)

            sources.append(
                ResolvedPlaybackSource(
                    source_id=sid,
                    provider_id=cap.provider_id,
                    provider_name=cap.name,
                    source_type=res_type,
                    playable=True,
                    is_preview=is_prev,
                    requires_proxy=cap.requires_backend_proxy,
                    range_support=cap.range_support,
                    stream_url=f"/api/audio/stream/{track.id}?source_id={sid}",
                    codec=codec,
                    bitrate_kbps=bitrate_kbps,
                    sample_rate_hz=sample_rate_hz,
                    bit_depth=bit_depth,
                    duration_ms=30000 if is_prev and cap.provider_id in ("deezer", "itunes") else track.duration_ms,
                    license_info=license_info or cap.license_or_region_restrictions,
                    quality_evidence_type=quality_evidence_type,
                    origin_classification=origin_classification,
                    suspected_transcode=suspected_transcode,
                    is_derivative=is_derivative,
                    playback_tier=cap.playback_tier.value,
                    reason=(
                        f"Prévia autorizada via {cap.name} (proxy seguro)."
                        if is_prev
                        else f"Stream autorizado via {cap.name} (proxy seguro)."
                    ),
                )
            )
            remote_targets[sid] = _ResolvedRemoteTarget(
                source_id=sid,
                provider_id=cap.provider_id,
                upstream_url=validated,
                allowed_hosts=allowed_hosts,
                source_type=res_type,
                range_support=cap.range_support,
                request_headers=req_hdrs,
                auth_query_params=auth_qs,
            )

        # 2. Provenance, download jobs, and acquisition records linked to this track
        if track.id is not None:
            provenances = session.exec(select(AudioProvenance).where(AudioProvenance.track_id == track.id)).all()
            for prov in provenances:
                if prov.provider or prov.source_url:
                    ev_type = "VERIFIED" if prov.verification_status == "VERIFIED" else "DECLARED"
                    orig_cls = prov.origin_classification or "UNKNOWN_SOURCE"
                    susp = bool(
                        orig_cls in ("SUSPECTED_TRANSCODE", "FAKE_LOSSLESS")
                        or prov.verification_status == "SUSPECTED_TRANSCODE"
                    )
                    _register_remote_candidate(
                        prov.provider,
                        prov.source_url,
                        license_info=prov.license_info,
                        codec=prov.original_codec or prov.current_codec,
                        bitrate_kbps=prov.original_bitrate_kbps,
                        sample_rate_hz=prov.original_sample_rate_hz,
                        bit_depth=prov.original_bit_depth,
                        quality_evidence_type=ev_type,
                        origin_classification=orig_cls,
                        suspected_transcode=susp,
                        is_derivative=bool(orig_cls == "LOSSY_DERIVATIVE"),
                    )

            jobs = session.exec(select(DownloadJob).where(DownloadJob.track_id == track.id)).all()
            for job in jobs:
                if job.provider or job.source_url:
                    hint = None if job.provider in ("authorized_url", "local_conversion") else job.provider
                    _register_remote_candidate(
                        hint,
                        job.source_url,
                        license_info=job.license_info,
                    )

            records = session.exec(select(AcquisitionRecord).where(AcquisitionRecord.track_id == track.id)).all()
            for rec in records:
                if rec.provider_id and rec.provider_id not in represented_providers:
                    _register_remote_candidate(rec.provider_id, None, license_info=rec.license_info)

        # 3. UnifiedTrack preview_url fallback
        if track.preview_url:
            inferred_pid = self.capabilities_registry.infer_provider_from_url(track.preview_url)
            if not inferred_pid and track.deezer_id:
                # Only treat as deezer if host matches deezer allowlist; otherwise keep None so allowlist blocks it
                inferred_pid = None
            _register_remote_candidate(inferred_pid, track.preview_url)

        # 4. Catalog / unplayable metadata IDs associated with the track
        if track.spotify_id and "spotify" not in represented_providers:
            _register_remote_candidate("spotify", None)
        if track.musicbrainz_recording_id and "musicbrainz" not in represented_providers:
            _register_remote_candidate("musicbrainz", None)
        if track.deezer_id and "deezer" not in represented_providers:
            _register_remote_candidate("deezer", None)

        return sources, remote_targets

    def resolve_track_sources(self, session: Session, track: UnifiedTrack) -> TrackPlaybackResolution:
        """Resolve all authorized, unavailable, and metadata-only sources for a track safely."""
        if track.id is None:
            raise ValueError("Faixa precisa possuir id persistido.")

        sources, _targets = self._collect_track_sources(session, track)

        playable_sources = [s for s in sources if s.playable]
        priority_map = {
            ResolvedSourceType.LOCAL_FILE: 0,
            ResolvedSourceType.AUTHORIZED_STREAM: 1,
            ResolvedSourceType.AUTHORIZED_PREVIEW: 2,
        }
        playable_sources.sort(key=lambda s: (priority_map.get(s.source_type, 9), 1 if s.is_preview else 0))

        recommended = playable_sources[0] if playable_sources else None
        unavailable_reason: str | None = None
        if recommended is None:
            if sources:
                unavailable_reason = sources[0].reason or "Nenhuma fonte de áudio reproduzível disponível."
            else:
                unavailable_reason = "Faixa sem arquivo local nem fonte de streaming ou prévia configurada."

        return TrackPlaybackResolution(
            track_id=track.id,
            title=track.title,
            artist=track.artist,
            album=track.album,
            duration_ms=track.duration_ms,
            cover_url=track.hd_cover_url or track.cover_url,
            playable=recommended is not None,
            recommended_source_id=recommended.source_id if recommended else None,
            recommended_stream_url=recommended.stream_url if recommended else None,
            recommended_source_type=(
                recommended.source_type
                if recommended
                else (sources[0].source_type if sources else ResolvedSourceType.UNAVAILABLE)
            ),
            playback_metadata=self._build_playback_metadata(track),
            sources=sources,
            unavailable_reason=unavailable_reason,
        )

    def resolve_remote_target(
        self,
        session: Session,
        track: UnifiedTrack,
        source_id: str | None = None,
    ) -> _ResolvedRemoteTarget:
        """Look up an internal validated remote stream target for a track and optional source_id."""
        sources, targets = self._collect_track_sources(session, track)

        if source_id is not None:
            if source_id in targets:
                target = targets[source_id]
                if target.security_blocked_reason:
                    raise SecurityValidationError(target.security_blocked_reason)
                return target
            matching = next((s for s in sources if s.source_id == source_id), None)
            if matching is not None:
                if matching.source_type == ResolvedSourceType.METADATA_ONLY:
                    raise SecurityValidationError(
                        f"Fonte '{matching.provider_id}' fornece apenas metadados e não pode ser reproduzida."
                    )
                raise LookupError(matching.reason or "Fonte selecionada não possui stream disponível.")
            raise LookupError(f"Fonte de reprodução '{source_id}' não encontrada para esta faixa.")

        playable_targets = [
            t
            for t in targets.values()
            if not t.security_blocked_reason
            and t.upstream_url
            and t.source_type in (ResolvedSourceType.AUTHORIZED_STREAM, ResolvedSourceType.AUTHORIZED_PREVIEW)
        ]
        if playable_targets:
            playable_targets.sort(key=lambda t: 0 if t.source_type == ResolvedSourceType.AUTHORIZED_STREAM else 1)
            return playable_targets[0]

        blocked_targets = [t for t in targets.values() if t.security_blocked_reason]
        if blocked_targets:
            raise SecurityValidationError(
                blocked_targets[0].security_blocked_reason or "Fonte bloqueada por segurança."
            )

        raise LookupError("Nenhuma fonte de áudio local ou remota reproduzível encontrada para esta faixa.")

    async def stream_remote_target(
        self,
        target: _ResolvedRemoteTarget,
        request: Request,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_bytes: int = MAX_PROXY_STREAM_BYTES,
        timeout: float = 15.0,
    ) -> Response:
        """Proxy an already-authorized remote stream with Range, redirect checks, and disconnect handling."""
        if target.security_blocked_reason or not target.upstream_url:
            raise HTTPException(
                status_code=403,
                detail=target.security_blocked_reason or "Fonte de áudio não autorizada para streaming.",
            )

        client_range = _validate_client_range_header(request.headers.get("range"))

        try:
            current_url = validate_stream_url(
                target.upstream_url,
                allowed_hosts=target.allowed_hosts,
                resolve_dns=False,
            )
            if is_signed_url_expired(current_url):
                raise SecurityValidationError("URL assinada de stream expirada.")
        except SecurityValidationError as sec_err:
            logger.warning(
                "Rejected remote stream for provider=%s (%s)",
                target.provider_id,
                sec_err,
            )
            raise HTTPException(status_code=403, detail=str(sec_err)) from sec_err

        started_mono = time.monotonic()
        client_timeout = httpx.Timeout(timeout, connect=min(timeout, 8.0), read=timeout, write=10.0)
        effective_transport = transport if transport is not None else self._stream_transport
        client = build_safe_async_client(
            timeout=client_timeout,
            allowed_hosts=target.allowed_hosts,
            transport=effective_transport,
        )

        upstream_headers: dict[str, str] = {k: v for k, v in target.request_headers}
        if client_range:
            upstream_headers["Range"] = client_range

        initial_host = (urlparse(current_url).hostname or "").lower().strip(".")
        if target.auth_query_params:
            current_url = str(httpx.URL(current_url).copy_merge_params(dict(target.auth_query_params)))

        resp: httpx.Response | None = None
        try:
            for _ in range(MAX_PROXY_REDIRECTS + 1):
                req = client.build_request("GET", current_url, headers=upstream_headers)
                resp = await client.send(req, stream=True)
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("Location")
                    await resp.aclose()
                    resp = None
                    if not loc:
                        raise SecurityValidationError("Redirecionamento HTTP sem cabeçalho Location.")
                    next_url = urljoin(current_url, loc)
                    current_url = validate_stream_url(
                        next_url,
                        allowed_hosts=target.allowed_hosts,
                        resolve_dns=False,
                    )
                    if is_signed_url_expired(current_url):
                        raise SecurityValidationError("URL assinada de redirecionamento expirada.")
                    # Strip sensitive auth headers if redirected to another CDN host
                    next_host = (urlparse(current_url).hostname or "").lower().strip(".")
                    if next_host != initial_host:
                        upstream_headers.pop("Authorization", None)
                    continue
                break
            else:
                raise SecurityValidationError("Número máximo de redirecionamentos de stream excedido.")
        except SecurityValidationError as sec_err:
            if resp is not None:
                await resp.aclose()
            await client.aclose()
            logger.warning(
                "Blocked redirect/SSRF on remote stream provider=%s target=%s (%s)",
                target.provider_id,
                redact_url_for_log(current_url),
                sec_err,
            )
            raise HTTPException(status_code=403, detail=str(sec_err)) from sec_err
        except httpx.TimeoutException as exc:
            if resp is not None:
                await resp.aclose()
            await client.aclose()
            self.circuit_breaker.record_failure(target.provider_id, PlaybackErrorCategory.TIMEOUT)
            logger.warning("Upstream timeout streaming provider=%s", target.provider_id)
            raise HTTPException(status_code=504, detail="Tempo limite excedido ao conectar à origem de áudio.") from exc
        except httpx.HTTPError as exc:
            if resp is not None:
                await resp.aclose()
            await client.aclose()
            self.circuit_breaker.record_failure(target.provider_id, PlaybackErrorCategory.CONNECTION_INTERRUPTED)
            logger.warning("Upstream HTTP error streaming provider=%s", target.provider_id)
            raise HTTPException(status_code=502, detail="Erro de comunicação com a origem de áudio.") from exc

        assert resp is not None

        if resp.status_code == 416:
            resp_headers = {"Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff"}
            raw_cr = (resp.headers.get("Content-Range") or "").strip()
            if _UPSTREAM_416_RANGE_RE.fullmatch(raw_cr):
                resp_headers["Content-Range"] = raw_cr
            await resp.aclose()
            await client.aclose()
            return Response(status_code=416, headers=resp_headers)

        if resp.status_code in (404, 410):
            await resp.aclose()
            await client.aclose()
            self.circuit_breaker.record_failure(target.provider_id, PlaybackErrorCategory.HTTP_404)
            raise HTTPException(status_code=404, detail="Fonte de áudio remota indisponível na origem.")

        if resp.status_code not in (200, 206):
            status = resp.status_code
            await resp.aclose()
            await client.aclose()
            fail_cat = (
                PlaybackErrorCategory.HTTP_429
                if status == 429
                else (PlaybackErrorCategory.HTTP_403 if status == 403 else PlaybackErrorCategory.HTTP_5XX)
            )
            self.circuit_breaker.record_failure(target.provider_id, fail_cat)
            logger.warning("Unexpected upstream status=%s for provider=%s", status, target.provider_id)
            raise HTTPException(status_code=502, detail=f"Origem de áudio respondeu com status inválido ({status}).")

        media_type = _parse_safe_content_type(resp.headers.get("Content-Type"))
        if media_type is None:
            await resp.aclose()
            await client.aclose()
            raise HTTPException(status_code=502, detail="Origem de áudio não retornou um Content-Type de áudio válido.")

        try:
            content_len = _parse_safe_content_length(resp.headers.get("Content-Length"), max_bytes=max_bytes)
            out_headers: dict[str, str] = {
                "Cache-Control": "no-store, private",
                "X-Content-Type-Options": "nosniff",
                "X-Omni-Audio-Source": target.provider_id,
            }
            if content_len is not None:
                out_headers["Content-Length"] = str(content_len)

            if resp.status_code == 206:
                out_headers["Content-Range"] = _validate_upstream_content_range(resp.headers.get("Content-Range"))
                out_headers["Accept-Ranges"] = "bytes"
                out_status = 206
            else:
                out_status = 200
                raw_ar = (resp.headers.get("Accept-Ranges") or "").strip().lower()
                if client_range:
                    # Origin ignored Range and returned full 200 payload: degrade cleanly
                    out_headers["Accept-Ranges"] = "none"
                    out_headers["X-Omni-Range-Fallback"] = "origin-no-range"
                elif raw_ar in ("bytes", "none"):
                    out_headers["Accept-Ranges"] = raw_ar
                else:
                    out_headers["Accept-Ranges"] = "bytes" if target.range_support == RangeSupport.SUPPORTED else "none"
        except HTTPException:
            await resp.aclose()
            await client.aclose()
            raise

        self.circuit_breaker.record_success(
            target.provider_id,
            latency_ms=(time.monotonic() - started_mono) * 1000.0,
        )

        async def _stream_chunks() -> AsyncIterator[bytes]:
            total_sent = 0
            try:
                async for chunk in resp.aiter_bytes(chunk_size=PROXY_CHUNK_SIZE):
                    if await request.is_disconnected():
                        break
                    total_sent += len(chunk)
                    if total_sent > max_bytes:
                        logger.warning(
                            "Aborted remote stream for provider=%s after exceeding max_bytes=%s",
                            target.provider_id,
                            max_bytes,
                        )
                        break
                    yield chunk
                    if await request.is_disconnected():
                        break
            except (asyncio.CancelledError, GeneratorExit):
                raise
            except httpx.TimeoutException:
                self.circuit_breaker.record_failure(target.provider_id, PlaybackErrorCategory.TIMEOUT)
                logger.warning("Mid-stream timeout for provider=%s", target.provider_id)
            except httpx.HTTPError:
                self.circuit_breaker.record_failure(target.provider_id, PlaybackErrorCategory.CONNECTION_INTERRUPTED)
                logger.warning("Mid-stream connection error for provider=%s", target.provider_id)
            finally:
                await resp.aclose()
                await client.aclose()

        return StreamingResponse(
            _stream_chunks(),
            status_code=out_status,
            media_type=media_type,
            headers=out_headers,
        )

    async def stream_remote_source(
        self,
        session: Session,
        track: UnifiedTrack,
        request: Request,
        *,
        source_id: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> Response:
        """Resolve an authorized remote target for track and stream it safely through the proxy."""
        try:
            target = self.resolve_remote_target(session, track, source_id=source_id)
        except SecurityValidationError as sec_err:
            raise HTTPException(status_code=403, detail=str(sec_err)) from sec_err
        except LookupError as not_found:
            raise HTTPException(status_code=404, detail=str(not_found)) from not_found

        return await self.stream_remote_target(target, request, transport=transport)

    def register_discovered_sources(
        self,
        session: Session,
        track: UnifiedTrack,
        candidates: list[NormalizedTrackResult],
    ) -> TrackPlaybackResolution:
        """Persist verified playable discovery candidates into AudioProvenance cleanly for PlaybackSourceManager."""
        if track.id is None:
            raise ValueError("Faixa precisa possuir id persistido.")

        existing_provs = session.exec(select(AudioProvenance).where(AudioProvenance.track_id == track.id)).all()
        existing_pairs = {(p.provider, (p.source_url or "").strip()) for p in existing_provs}
        added = False

        for cand in candidates:
            cap = self.capabilities_registry.get_capability(cand.provider_id)
            if cap is None or not cap.provides_playable_url:
                continue
            if cap.requires_auth and not cap.auth_configured:
                continue

            raw_url = (cand.download_url or cand.preview_url or "").strip()
            if not raw_url:
                continue
            allowed = self.capabilities_registry.get_allowed_hosts(cand.provider_id)
            try:
                validated = validate_stream_url(raw_url, allowed_hosts=allowed, resolve_dns=False)
            except SecurityValidationError:
                continue
            if is_signed_url_expired(validated):
                continue

            pair = (cand.provider_id, validated)
            if pair in existing_pairs:
                continue
            existing_pairs.add(pair)

            top_fmt = cand.formats[0] if cand.formats else None
            is_deriv = bool(top_fmt.is_derivative) if top_fmt is not None else False
            orig_cls = cand.origin_classification or "UNKNOWN_SOURCE"
            if is_deriv and orig_cls == "LOSSLESS_SOURCE":
                orig_cls = "LOSSY_DERIVATIVE"

            session.add(
                AudioProvenance(
                    track_id=track.id,
                    provider=cand.provider_id,
                    source_url=validated,
                    license_info=cand.license_info or cand.permission.license_name,
                    original_codec=cand.declared_codec or (top_fmt.codec if top_fmt else None),
                    original_bitrate_kbps=cand.declared_bitrate_kbps or (top_fmt.bitrate_kbps if top_fmt else None),
                    original_sample_rate_hz=cand.declared_sample_rate_hz
                    or (top_fmt.sample_rate_hz if top_fmt else None),
                    original_bit_depth=cand.declared_bit_depth or (top_fmt.bit_depth if top_fmt else None),
                    origin_classification=orig_cls,
                    verification_status="SUSPECTED_TRANSCODE" if cand.suspected_transcode else "DECLARED",
                )
            )
            added = True

        if added:
            session.commit()

        return self.resolve_track_sources(session, track)

    async def discover_and_register_sources(
        self,
        session: Session,
        track: UnifiedTrack,
        search_engine: Any,
        *,
        provider_ids: list[str] | None = None,
        limit_per_provider: int = 5,
    ) -> TrackPlaybackResolution:
        """Discover candidates across enabled providers, filter equivalent tracks, and register playable sources."""
        if track.id is None:
            raise ValueError("Faixa precisa possuir id persistido.")

        matcher = TrackMatcher()
        search_res = await search_engine.search(
            artist=track.artist,
            title=track.title,
            session=None,
            provider_ids=provider_ids,
            limit_per_provider=limit_per_provider,
            use_cache=True,
        )

        matched_candidates: list[NormalizedTrackResult] = []
        for grp_raw in search_res.get("groups") or []:
            for cand_raw in grp_raw.get("candidates") or []:
                cand = NormalizedTrackResult.model_validate(cand_raw)
                cand_track = UnifiedTrack(
                    title=cand.title,
                    artist=cand.artist,
                    album=cand.album,
                    duration_ms=cand.duration_ms,
                    isrc=cand.isrc,
                )
                m = matcher.match(track, cand_track, strict_version=True)
                if m.matched:
                    matched_candidates.append(cand)

        return self.register_discovered_sources(session, track, matched_candidates)

    def record_playback_event(
        self,
        session: Session,
        track_id: int,
        payload: PlaybackEventRequest,
        *,
        actor: str = "admin",
        dedup_window_seconds: float = DEFAULT_DEDUP_WINDOW_SECONDS,
    ) -> dict[str, Any]:
        """Record a real 'played' UserHistory event when completion (>=50% or completed) criteria are met."""
        track = session.get(UnifiedTrack, track_id)
        if not track:
            raise LookupError("Faixa não encontrada.")

        if payload.trigger not in {"playback_progress", "playback_completed", "manual_confirm"}:
            return {
                "recorded": False,
                "qualified": False,
                "deduplicated": False,
                "track_id": track_id,
                "play_count": track.play_count,
                "reason": f"Evento '{payload.trigger}' não caracteriza reprodução real.",
            }

        ref_duration = payload.duration_seconds
        if ref_duration is None and track.duration_ms and track.duration_ms > 0:
            ref_duration = track.duration_ms / 1000.0

        effective_ratio: float | None = payload.progress_ratio
        if effective_ratio is None and payload.played_seconds is not None and ref_duration and ref_duration > 0:
            effective_ratio = min(1.0, payload.played_seconds / ref_duration)

        qualified = bool(
            payload.completed
            or payload.trigger == "playback_completed"
            or (effective_ratio is not None and effective_ratio >= MIN_COMPLETION_RATIO_FOR_PLAY)
        )
        if not qualified:
            return {
                "recorded": False,
                "qualified": False,
                "deduplicated": False,
                "track_id": track_id,
                "play_count": track.play_count,
                "effective_ratio": round(effective_ratio, 3) if effective_ratio is not None else None,
                "reason": "Reprodução abaixo do limiar mínimo de 50% ou não concluída.",
            }

        now = datetime.now(UTC)
        clean_session = (payload.session_id or "").strip() or None
        recent_rows = session.exec(
            select(UserHistory)
            .where(UserHistory.track_id == track_id, UserHistory.event_type == "played")
            .order_by(UserHistory.timestamp.desc())
            .limit(10)
        ).all()

        for row in recent_rows:
            meta: dict[str, Any] = {}
            if row.notes and row.notes.startswith("{"):
                try:
                    parsed_notes = json.loads(row.notes)
                    if isinstance(parsed_notes, dict):
                        meta = parsed_notes
                except json.JSONDecodeError:
                    meta = {}
            prev_session = meta.get("session_id")
            prev_actor = meta.get("actor")
            if clean_session and prev_session and clean_session == prev_session:
                return {
                    "recorded": False,
                    "qualified": True,
                    "deduplicated": True,
                    "track_id": track_id,
                    "play_count": track.play_count,
                    "reason": "Reprodução já registrada para esta sessão.",
                }
            if row.timestamp is not None:
                age_sec = (now - _to_utc_aware(row.timestamp)).total_seconds()
                if age_sec < dedup_window_seconds and (prev_actor is None or prev_actor == actor):
                    return {
                        "recorded": False,
                        "qualified": True,
                        "deduplicated": True,
                        "track_id": track_id,
                        "play_count": track.play_count,
                        "reason": "Evento duplicado ignorado dentro da janela de deduplicação.",
                    }

        note_payload = {
            "actor": actor,
            "session_id": clean_session,
            "source_id": payload.source_id,
            "trigger": payload.trigger,
            "completed": payload.completed,
            "progress_ratio": round(effective_ratio, 3) if effective_ratio is not None else None,
            "played_seconds": round(payload.played_seconds, 2) if payload.played_seconds is not None else None,
        }
        self.discovery_engine.record_event(
            session,
            track_id,
            "played",
            notes=json.dumps(note_payload, ensure_ascii=False),
        )
        track.play_count = (track.play_count or 0) + 1
        track.last_played_at = now
        track.updated_at = now
        session.add(track)
        session.commit()
        session.refresh(track)

        return {
            "recorded": True,
            "qualified": True,
            "deduplicated": False,
            "track_id": track_id,
            "play_count": track.play_count,
            "last_played_at": track.last_played_at.isoformat() if track.last_played_at else None,
            "effective_ratio": note_payload["progress_ratio"],
        }

    def optimize_playback_queue(self, session: Session, payload: QueueOptimizeRequest) -> dict[str, Any]:
        """Suggest harmonic queue ordering for library tracks without mutating persisted playlists."""
        dedup_ids: list[int] = []
        seen_ids: set[int] = set()
        for tid in payload.track_ids:
            if tid not in seen_ids:
                dedup_ids.append(tid)
                seen_ids.add(tid)

        rows = session.exec(select(UnifiedTrack).where(UnifiedTrack.id.in_(dedup_ids))).all()
        by_id = {t.id: t for t in rows if t.id is not None}

        valid_tracks: list[UnifiedTrack] = []
        invalid_track_ids: list[int] = []
        for tid in dedup_ids:
            if tid in by_id:
                valid_tracks.append(by_id[tid])
            else:
                invalid_track_ids.append(tid)

        if not valid_tracks:
            raise LookupError("Nenhuma faixa válida encontrada na biblioteca para os IDs informados.")

        def _missing_fields(t: UnifiedTrack) -> list[str]:
            missing: list[str] = []
            if t.bpm is None:
                missing.append("bpm")
            if not (t.camelot_code or t.key):
                missing.append("key")
            if t.energy is None:
                missing.append("energy")
            return missing

        def _serialize_track_entry(t: UnifiedTrack, pos: int) -> dict[str, Any]:
            return {
                "position": pos,
                "track_id": t.id,
                "title": t.title,
                "artist": t.artist,
                "bpm": t.bpm,
                "key": t.key,
                "camelot_code": t.camelot_code,
                "energy": t.energy,
                "missing_fields": _missing_fields(t),
            }

        tracks_with_musical_data = sum(
            1 for t in valid_tracks if t.bpm is not None or bool(t.camelot_code or t.key) or t.energy is not None
        )
        warnings: list[str] = []
        if invalid_track_ids:
            warnings.append(f"IDs ignorados por não existirem na biblioteca: {invalid_track_ids}.")

        if len(valid_tracks) == 1:
            return {
                "mode": payload.mode,
                "sufficient_data": tracks_with_musical_data == 1,
                "order_changed": False,
                "ordered_track_ids": [valid_tracks[0].id],
                "ordered_tracks": [_serialize_track_entry(valid_tracks[0], 0)],
                "transitions": [],
                "average_score": 1.0 if tracks_with_musical_data == 1 else None,
                "invalid_track_ids": invalid_track_ids,
                "warnings": warnings,
            }

        if tracks_with_musical_data < 2:
            warnings.append(
                "Metadados musicais insuficientes (menos de 2 faixas com BPM, tonalidade ou energia); "
                "ordem original preservada sem pontuação inventada."
            )
            return {
                "mode": payload.mode,
                "sufficient_data": False,
                "order_changed": False,
                "ordered_track_ids": [t.id for t in valid_tracks],
                "ordered_tracks": [_serialize_track_entry(t, idx) for idx, t in enumerate(valid_tracks)],
                "transitions": [],
                "average_score": None,
                "invalid_track_ids": invalid_track_ids,
                "warnings": warnings,
            }

        seq_cfg = SequencerConfig(
            mode=payload.mode,
            bpm_tolerance_pct=payload.bpm_tolerance_pct,
            allow_half_time=payload.allow_half_time,
            allow_double_time=payload.allow_double_time,
            allow_repeated_artists=payload.allow_repeated_artists,
        )

        if payload.current_track_id is not None and payload.current_track_id in by_id:
            anchor = by_id[payload.current_track_id]
            remaining = [t for t in valid_tracks if t.id != anchor.id]
            ordered = [anchor]
            while remaining:
                last = ordered[-1]
                step_idx = len(ordered)
                best_cand = max(
                    remaining,
                    key=lambda cand: self.dj_intelligence._score_pair_for_sequencer(
                        last, cand, step_idx, len(valid_tracks), seq_cfg
                    )["score"],
                )
                ordered.append(best_cand)
                remaining.remove(best_cand)
            transitions = [
                self.dj_intelligence._score_pair_for_sequencer(ordered[i], ordered[i + 1], i + 1, len(ordered), seq_cfg)
                for i in range(len(ordered) - 1)
            ]
            avg_score = round(sum(tr["score"] for tr in transitions) / len(transitions), 3) if transitions else None
            missing_bpm_count = sum(1 for t in ordered if t.bpm is None)
            if missing_bpm_count:
                warnings.append(f"{missing_bpm_count} faixa(s) sem BPM analisado receberam pontuação neutra de ritmo.")
        else:
            seq_result = self.dj_intelligence.generate_sequence(valid_tracks, seq_cfg)
            ordered = seq_result["ordered_tracks"]
            transitions = seq_result["transitions"]
            avg_score = seq_result["average_score"]
            warnings.extend(seq_result.get("warnings") or [])

        ordered_ids = [t.id for t in ordered]
        original_ids = [t.id for t in valid_tracks]
        missing_key_count = sum(1 for t in ordered if not (t.camelot_code or t.key))
        if missing_key_count:
            warnings.append(
                f"{missing_key_count} faixa(s) sem tonalidade/Camelot receberam pontuação neutra harmônica."
            )

        return {
            "mode": payload.mode,
            "sufficient_data": True,
            "order_changed": ordered_ids != original_ids,
            "ordered_track_ids": ordered_ids,
            "ordered_tracks": [_serialize_track_entry(t, idx) for idx, t in enumerate(ordered)],
            "transitions": transitions,
            "average_score": avg_score,
            "invalid_track_ids": invalid_track_ids,
            "warnings": warnings,
        }


_DEFAULT_PLAYBACK_SERVICE: PlaybackService | None = None


def get_playback_service() -> PlaybackService:
    """Return shared PlaybackService singleton used across /api/playback/* and /api/audio/stream/*."""
    global _DEFAULT_PLAYBACK_SERVICE
    if _DEFAULT_PLAYBACK_SERVICE is None:
        _DEFAULT_PLAYBACK_SERVICE = PlaybackService()
    return _DEFAULT_PLAYBACK_SERVICE
