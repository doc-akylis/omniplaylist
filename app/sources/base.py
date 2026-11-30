from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.providers.errors import (  # noqa: F401
    MAX_PROVIDER_JSON_BYTES,
    ProviderAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderUpstreamError,
    check_http_status,
    parse_retry_after_seconds,
    safe_parse_json,
    sanitize_provider_error,
)


class ProviderCategory(StrEnum):
    """Strict 4-tier classification distinguishing discovery/preview from authorized acquisition."""

    DISCOVERY = "DISCOVERY"
    PREVIEW_STREAMING = "PREVIEW_STREAMING"
    AUTHORIZED_DOWNLOAD = "AUTHORIZED_DOWNLOAD"
    COMMERCIAL_DELIVERY = "COMMERCIAL_DELIVERY"


class PermissionStatus(StrEnum):
    """Explicit download authorization state for a specific track or source."""

    ALLOWED_FREE = "ALLOWED_FREE"
    ALLOWED_COMMERCIAL_REQUIRES_APPROVAL = "ALLOWED_COMMERCIAL_REQUIRES_APPROVAL"
    PREVIEW_ONLY = "PREVIEW_ONLY"
    STREAMING_ONLY = "STREAMING_ONLY"
    NOT_DOWNLOADABLE = "NOT_DOWNLOADABLE"
    REQUIRES_CREDENTIALS = "REQUIRES_CREDENTIALS"
    UNAVAILABLE = "UNAVAILABLE"


class FormatOption(BaseModel):
    """Available audio format option declared by a provider."""

    codec: str
    container: str | None = None
    bitrate_kbps: int | None = None
    sample_rate_hz: int | None = None
    bit_depth: int | None = None
    file_size_bytes: int | None = None
    is_lossless: bool = False
    is_derivative: bool = False
    download_url: str | None = None


class DownloadPermission(BaseModel):
    """Explicit permission check result for a track candidate."""

    status: PermissionStatus
    downloadable: bool = False
    requires_payment: bool = False
    requires_credentials: bool = False
    license_name: str | None = None
    license_url: str | None = None
    estimated_cost_label: str | None = None
    reason: str = ""


class ProviderCapabilities(BaseModel):
    """Metadata and operational capabilities exposed by a registered provider."""

    provider_id: str
    name: str
    category: ProviderCategory
    requires_auth: bool = False
    auth_configured: bool = True
    missing_credentials: list[str] = Field(default_factory=list)
    supports_search_tracks: bool = True
    supports_search_artists: bool = False
    supports_search_albums: bool = False
    supports_streaming: bool = False
    supports_download: bool = False
    formats: list[str] = Field(default_factory=list)
    rate_limit_info: str = ""
    cost_info: str = "Gratuito / Público"
    restrictions: str = ""
    docs_verified: bool = True


class NormalizedTrackResult(BaseModel):
    """Unified normalized representation of a track returned by any source adapter."""

    provider_id: str
    provider_name: str
    category: ProviderCategory
    source_item_id: str
    title: str
    artist: str
    album: str | None = None
    track_number: int | None = None
    duration_ms: int | None = None
    isrc: str | None = None
    mbid: str | None = None
    release_year: int | None = None
    version_type: str = "original"
    genres: list[str] = Field(default_factory=list)
    cover_url: str | None = None
    preview_url: str | None = None
    download_url: str | None = None
    is_preview_only: bool = False
    permission: DownloadPermission
    formats: list[FormatOption] = Field(default_factory=list)
    declared_codec: str | None = None
    declared_bitrate_kbps: int | None = None
    declared_sample_rate_hz: int | None = None
    declared_bit_depth: int | None = None
    measured_spectral_cutoff_hz: float | None = None
    measured_bitrate_kbps: int | None = None
    quality_evidence_type: str = "DECLARED"
    origin_classification: str = "UNKNOWN_SOURCE"
    suspected_transcode: bool = False
    license_info: str | None = None
    requires_payment: bool = False
    estimated_cost_label: str | None = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class GroupedRecording(BaseModel):
    """Cluster of NormalizedTrackResult entries representing the same musical recording and version."""

    group_key: str
    title: str
    artist: str
    album: str | None = None
    duration_ms: int | None = None
    isrc: str | None = None
    mbid: str | None = None
    version_type: str = "original"
    cover_url: str | None = None
    match_confidence: float = 1.0
    match_strategy: str = "exact"
    has_downloadable_source: bool = False
    has_free_download: bool = False
    has_commercial_download: bool = False
    has_playable_source: bool = False
    playable_providers: list[str] = Field(default_factory=list)
    candidates: list[NormalizedTrackResult] = Field(default_factory=list)
    comparison: dict[str, Any] | None = None


class CredentialValidationStatus(BaseModel):
    """Structured credential configuration check without exposing secret values."""

    provider_id: str
    requires_auth: bool
    configured: bool
    missing_credentials: list[str] = Field(default_factory=list)
    detail: str = ""


class PlaybackResolutionCandidate(BaseModel):
    """Normalized playback resolution metadata returned by ProviderAdapter.resolve_playback."""

    provider_id: str
    source_item_id: str
    stream_url: str
    is_preview: bool = False
    requires_auth: bool = False
    codec: str | None = None
    bitrate_kbps: int | None = None
    sample_rate_hz: int | None = None
    bit_depth: int | None = None
    is_lossless: bool = False
    required_headers: list[str] = Field(default_factory=list)
    unavailable_reason: str | None = None


class ProviderAdapter(ABC):
    """Common extensible contract implemented by all discovery, preview, authorized, and commercial sources."""

    provider_id: str = "base"

    @abstractmethod
    def capabilities(self) -> ProviderCapabilities:
        """Declare exact provider capabilities, auth status, formats, and restrictions."""
        pass

    def validate_credentials(self) -> CredentialValidationStatus:
        """Report whether required credentials are configured without reading or returning plaintext secrets."""
        caps = self.capabilities()
        if not caps.requires_auth:
            return CredentialValidationStatus(
                provider_id=self.provider_id,
                requires_auth=False,
                configured=True,
                missing_credentials=[],
                detail="Provedor público sem exigência de credenciais.",
            )
        if caps.auth_configured:
            return CredentialValidationStatus(
                provider_id=self.provider_id,
                requires_auth=True,
                configured=True,
                missing_credentials=[],
                detail="Credenciais configuradas.",
            )
        return CredentialValidationStatus(
            provider_id=self.provider_id,
            requires_auth=True,
            configured=False,
            missing_credentials=list(caps.missing_credentials),
            detail=f"Credenciais pendentes: {', '.join(caps.missing_credentials)}",
        )

    def get_stream_headers(self) -> dict[str, str]:
        """Return safe non-secret upstream HTTP headers required by the audio proxy when streaming this provider."""
        return {}

    def get_stream_auth(self) -> tuple[dict[str, str], dict[str, str]]:
        """Return server-only (headers, query_params) applied exclusively by the backend audio proxy."""
        return {}, {}

    @abstractmethod
    async def search_tracks(
        self, query: str, limit: int = 10, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        """Search tracks (or ISRC/album/live/remix queries) and return normalized results."""
        pass

    async def resolve_playback(self, item: NormalizedTrackResult | str) -> PlaybackResolutionCandidate | None:
        """Resolve an authorized playable stream/preview candidate without promoting catalog-only sources."""
        from app.core.security import SecurityValidationError
        from app.engines.playback.recovery import is_signed_url_expired
        from app.engines.playback_service import validate_stream_url
        from app.sources.playback_capabilities import PlaybackCapabilitiesRegistry

        resolved_item: NormalizedTrackResult | None
        if isinstance(item, str):
            resolved_item = await self.get_track_details(item)
        else:
            resolved_item = item
        if resolved_item is None:
            return None

        reg = PlaybackCapabilitiesRegistry()
        cap = reg.get_capability(self.provider_id)
        if cap is None or not cap.provides_playable_url:
            return None
        if cap.requires_auth and not cap.auth_configured:
            return None

        raw_url = (resolved_item.download_url or resolved_item.preview_url or "").strip()
        if not raw_url:
            return None

        allowed_hosts = reg.get_allowed_hosts(self.provider_id)
        try:
            validated = validate_stream_url(raw_url, allowed_hosts=allowed_hosts, resolve_dns=False)
        except SecurityValidationError:
            return None
        if is_signed_url_expired(validated):
            return None

        is_prev = bool(resolved_item.is_preview_only or cap.supports_preview and not cap.supports_full_stream)
        codec = resolved_item.declared_codec
        bitrate = resolved_item.declared_bitrate_kbps
        sr = resolved_item.declared_sample_rate_hz
        bd = resolved_item.declared_bit_depth
        is_lossless = False
        if resolved_item.formats:
            top = resolved_item.formats[0]
            codec = codec or top.codec
            bitrate = bitrate or top.bitrate_kbps
            sr = sr or top.sample_rate_hz
            bd = bd or top.bit_depth
            is_lossless = bool(top.is_lossless and not top.is_derivative)

        return PlaybackResolutionCandidate(
            provider_id=self.provider_id,
            source_item_id=resolved_item.source_item_id,
            stream_url=validated,
            is_preview=is_prev,
            requires_auth=cap.requires_auth,
            codec=codec,
            bitrate_kbps=bitrate,
            sample_rate_hz=sr,
            bit_depth=bd,
            is_lossless=is_lossless,
            required_headers=list(cap.required_stream_headers),
        )

    async def search_artists(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Search artists when supported; returns explicit unsupported marker otherwise."""
        return []

    async def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Search albums when supported; returns empty list otherwise."""
        return []

    async def get_track_details(self, item_id: str) -> NormalizedTrackResult | None:
        """Fetch detailed metadata & format options for a provider-specific item ID."""
        return None

    def get_available_formats(self, item: NormalizedTrackResult) -> list[FormatOption]:
        """Return formats explicitly exposed by this item."""
        return item.formats

    def get_download_permission(self, item: NormalizedTrackResult) -> DownloadPermission:
        """Return explicit download permission without assuming CC or catalog presence implies download."""
        return item.permission

    async def acquire_track(self, item: NormalizedTrackResult, dest_dir: Path) -> tuple[Path | None, str | None]:
        """Return local/staged path or explicit non-downloadable error if source does not allow file acquisition."""
        perm = self.get_download_permission(item)
        if not perm.downloadable:
            return None, perm.reason or f"{self.provider_id} não disponibiliza download autorizado de arquivo completo."
        return None, "Use DownloadStudioEngine com item.download_url para streaming seguro e validação."

    @abstractmethod
    async def health_check(self) -> dict[str, Any]:
        """Check connectivity / configuration readiness of the provider."""
        pass
