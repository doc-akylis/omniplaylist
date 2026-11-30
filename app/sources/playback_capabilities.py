"""Verified playback capability registry separating catalog, preview, full stream, and local audio sources."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from app.sources.base import ProviderCapabilities
from app.sources.registry import MusicSourceRegistry


class PlaybackSourceKind(StrEnum):
    """Canonical classification of what a music source actually provides for playback."""

    LOCAL_FILE = "local_file"
    STREAM = "stream"
    PREVIEW = "preview"
    CATALOG = "catalog"


class RangeSupport(StrEnum):
    """Known HTTP byte-range support level for an audio origin."""

    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class ResolvedSourceType(StrEnum):
    """Explicit classification of a track's resolved playback source."""

    LOCAL_FILE = "local_file"
    AUTHORIZED_PREVIEW = "authorized_preview"
    AUTHORIZED_STREAM = "authorized_stream"
    UNAVAILABLE = "unavailable"
    METADATA_ONLY = "metadata_only"


class ResolvedPlaybackSource(BaseModel):
    """Frontend-safe representation of a resolved track source (never contains raw secrets or internal URLs)."""

    source_id: str
    provider_id: str
    provider_name: str
    source_type: ResolvedSourceType
    playable: bool
    is_preview: bool = False
    requires_proxy: bool = False
    range_support: RangeSupport = RangeSupport.UNKNOWN
    stream_url: str | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None
    sample_rate_hz: int | None = None
    bit_depth: int | None = None
    duration_ms: int | None = None
    license_info: str | None = None
    reason: str = ""


class TrackPlaybackResolution(BaseModel):
    """Complete source resolution and playback metadata bundle for a track."""

    track_id: int
    title: str
    artist: str
    album: str | None = None
    duration_ms: int | None = None
    cover_url: str | None = None
    playable: bool
    recommended_source_id: str | None = None
    recommended_stream_url: str | None = None
    recommended_source_type: ResolvedSourceType
    playback_metadata: dict[str, object] = Field(default_factory=dict)
    sources: list[ResolvedPlaybackSource] = Field(default_factory=list)
    unavailable_reason: str | None = None


class PlaybackProviderCapability(BaseModel):
    """Verifiable playback, metadata, auth, proxy, and Range capability descriptor."""

    provider_id: str
    name: str
    source_kind: PlaybackSourceKind
    supports_catalog_search: bool = False
    supports_metadata: bool = True
    supports_preview: bool = False
    supports_full_stream: bool = False
    requires_auth: bool = False
    auth_configured: bool = True
    missing_credentials: list[str] = Field(default_factory=list)
    license_or_region_restrictions: str = ""
    provides_playable_url: bool = False
    declared_supports_streaming: bool = False
    requires_backend_proxy: bool = False
    range_support: RangeSupport = RangeSupport.UNKNOWN
    allowed_stream_hosts: list[str] = Field(default_factory=list)
    verified_contract_note: str = ""


@dataclass(frozen=True)
class _VerifiedProfile:
    source_kind: PlaybackSourceKind
    supports_preview: bool
    supports_full_stream: bool
    provides_playable_url: bool
    requires_backend_proxy: bool
    range_support: RangeSupport
    allowed_stream_hosts: tuple[str, ...]
    verified_contract_note: str


_VERIFIED_PROFILES: dict[str, _VerifiedProfile] = {
    "local_file": _VerifiedProfile(
        source_kind=PlaybackSourceKind.LOCAL_FILE,
        supports_preview=False,
        supports_full_stream=True,
        provides_playable_url=True,
        requires_backend_proxy=False,
        range_support=RangeSupport.SUPPORTED,
        allowed_stream_hosts=(),
        verified_contract_note="Arquivo local validado em DOWNLOAD_DIR / ALLOWED_MEDIA_DIRS com suporte a Range 206.",
    ),
    "internet_archive": _VerifiedProfile(
        source_kind=PlaybackSourceKind.STREAM,
        supports_preview=False,
        supports_full_stream=True,
        provides_playable_url=True,
        requires_backend_proxy=True,
        range_support=RangeSupport.SUPPORTED,
        allowed_stream_hosts=("archive.org",),
        verified_contract_note="Retorna URLs diretas FLAC/WAV/MP3/OGG em archive.org/download.",
    ),
    "wikimedia_commons": _VerifiedProfile(
        source_kind=PlaybackSourceKind.STREAM,
        supports_preview=False,
        supports_full_stream=True,
        provides_playable_url=True,
        requires_backend_proxy=True,
        range_support=RangeSupport.SUPPORTED,
        allowed_stream_hosts=("wikimedia.org",),
        verified_contract_note="Retorna URLs diretas imageinfo em upload.wikimedia.org para arquivos de áudio.",
    ),
    "audius": _VerifiedProfile(
        source_kind=PlaybackSourceKind.STREAM,
        supports_preview=False,
        supports_full_stream=True,
        provides_playable_url=True,
        requires_backend_proxy=True,
        range_support=RangeSupport.UNKNOWN,
        allowed_stream_hosts=("audius.co", "audius.org"),
        verified_contract_note="Retorna endpoint de stream v1 por track_id; redirecionamentos e Range variam por nó.",
    ),
    "jamendo": _VerifiedProfile(
        source_kind=PlaybackSourceKind.STREAM,
        supports_preview=False,
        supports_full_stream=True,
        provides_playable_url=True,
        requires_backend_proxy=True,
        range_support=RangeSupport.SUPPORTED,
        allowed_stream_hosts=("jamendo.com", "jamendo.org"),
        verified_contract_note=(
            "Fornece URL de stream ('audio') e download quando audiodownload_allowed=true; requer JAMENDO_CLIENT_ID."
        ),
    ),
    "soundcloud": _VerifiedProfile(
        source_kind=PlaybackSourceKind.STREAM,
        supports_preview=False,
        supports_full_stream=True,
        provides_playable_url=True,
        requires_backend_proxy=True,
        range_support=RangeSupport.UNKNOWN,
        allowed_stream_hosts=("soundcloud.com", "sndcdn.com"),
        verified_contract_note=(
            "Exige SOUNDCLOUD_CLIENT_ID; stream/download URLs não devem ser expostas diretamente ao cliente."
        ),
    ),
    "freesound": _VerifiedProfile(
        source_kind=PlaybackSourceKind.PREVIEW,
        supports_preview=True,
        supports_full_stream=False,
        provides_playable_url=True,
        requires_backend_proxy=True,
        range_support=RangeSupport.SUPPORTED,
        allowed_stream_hosts=("freesound.org",),
        verified_contract_note="Com FREESOUND_API_KEY fornece apenas preview-hq-mp3; arquivo original requer OAuth2.",
    ),
    "deezer": _VerifiedProfile(
        source_kind=PlaybackSourceKind.PREVIEW,
        supports_preview=True,
        supports_full_stream=False,
        provides_playable_url=True,
        requires_backend_proxy=True,
        range_support=RangeSupport.SUPPORTED,
        allowed_stream_hosts=("dzcdn.net", "deezer.com"),
        verified_contract_note="API pública fornece prévia MP3 30s em CDN dzcdn.net; nunca áudio integral.",
    ),
    "itunes": _VerifiedProfile(
        source_kind=PlaybackSourceKind.PREVIEW,
        supports_preview=True,
        supports_full_stream=False,
        provides_playable_url=True,
        requires_backend_proxy=True,
        range_support=RangeSupport.SUPPORTED,
        allowed_stream_hosts=("mzstatic.com", "apple.com"),
        verified_contract_note="API pública fornece prévia AAC 30s em audio-ssl.itunes.apple.com / mzstatic.com.",
    ),
    "musicbrainz": _VerifiedProfile(
        source_kind=PlaybackSourceKind.CATALOG,
        supports_preview=False,
        supports_full_stream=False,
        provides_playable_url=False,
        requires_backend_proxy=False,
        range_support=RangeSupport.UNSUPPORTED,
        allowed_stream_hosts=(),
        verified_contract_note="Fonte exclusiva de metadados canônicos, MBID, ISRC e capas.",
    ),
    "discogs": _VerifiedProfile(
        source_kind=PlaybackSourceKind.CATALOG,
        supports_preview=False,
        supports_full_stream=False,
        provides_playable_url=False,
        requires_backend_proxy=False,
        range_support=RangeSupport.UNSUPPORTED,
        allowed_stream_hosts=(),
        verified_contract_note="Fonte exclusiva de catálogo/lançamentos; não fornece stream de áudio.",
    ),
    "spotify": _VerifiedProfile(
        source_kind=PlaybackSourceKind.CATALOG,
        supports_preview=False,
        supports_full_stream=False,
        provides_playable_url=False,
        requires_backend_proxy=False,
        range_support=RangeSupport.UNSUPPORTED,
        allowed_stream_hosts=(),
        verified_contract_note=(
            "Fonte de catálogo/ISRC/playlists; preview_url não garantido via Client Credentials "
            "e download proibido por ToS."
        ),
    ),
    "sevendigital": _VerifiedProfile(
        source_kind=PlaybackSourceKind.CATALOG,
        supports_preview=False,
        supports_full_stream=False,
        provides_playable_url=False,
        requires_backend_proxy=False,
        range_support=RangeSupport.UNSUPPORTED,
        allowed_stream_hosts=(),
        verified_contract_note=(
            "Adaptador declara supports_streaming=True, porém retorna apenas downloadUrl B2B "
            "e nenhuma preview_url/stream reproduzível."
        ),
    ),
    "rights_foundry": _VerifiedProfile(
        source_kind=PlaybackSourceKind.CATALOG,
        supports_preview=False,
        supports_full_stream=False,
        provides_playable_url=False,
        requires_backend_proxy=False,
        range_support=RangeSupport.UNSUPPORTED,
        allowed_stream_hosts=(),
        verified_contract_note=(
            "Adaptador declara supports_streaming=True, porém retorna apenas master_download_url B2B "
            "e nenhuma stream URL reproduzível."
        ),
    ),
    "qobuz": _VerifiedProfile(
        source_kind=PlaybackSourceKind.CATALOG,
        supports_preview=False,
        supports_full_stream=False,
        provides_playable_url=False,
        requires_backend_proxy=False,
        range_support=RangeSupport.UNSUPPORTED,
        allowed_stream_hosts=(),
        verified_contract_note=(
            "Adaptador declara supports_streaming=True, porém não retorna stream/preview URL "
            "reproduzível para reprodução direta."
        ),
    ),
}


def _host_matches_allowlist(hostname: str, allowlist: tuple[str, ...] | set[str]) -> bool:
    clean = (hostname or "").lower().strip(".")
    if not clean or not allowlist:
        return False
    return any(clean == allowed or clean.endswith(f".{allowed}") for allowed in allowlist)


class PlaybackCapabilitiesRegistry:
    """Central registry translating raw provider adapter declarations into verified playback capabilities."""

    def __init__(self, source_registry: MusicSourceRegistry | None = None):
        self.source_registry = source_registry or MusicSourceRegistry()

    @staticmethod
    def _build_local_capability() -> PlaybackProviderCapability:
        prof = _VERIFIED_PROFILES["local_file"]
        return PlaybackProviderCapability(
            provider_id="local_file",
            name="Arquivo Local Autorizado",
            source_kind=prof.source_kind,
            supports_catalog_search=False,
            supports_metadata=True,
            supports_preview=prof.supports_preview,
            supports_full_stream=prof.supports_full_stream,
            requires_auth=False,
            auth_configured=True,
            missing_credentials=[],
            license_or_region_restrictions="Restrito a DOWNLOAD_DIR e ALLOWED_MEDIA_DIRS locais.",
            provides_playable_url=prof.provides_playable_url,
            declared_supports_streaming=False,
            requires_backend_proxy=prof.requires_backend_proxy,
            range_support=prof.range_support,
            allowed_stream_hosts=list(prof.allowed_stream_hosts),
            verified_contract_note=prof.verified_contract_note,
        )

    @staticmethod
    def _from_adapter_caps(caps: ProviderCapabilities) -> PlaybackProviderCapability:
        prof = _VERIFIED_PROFILES.get(caps.provider_id)
        if prof is None:
            # Fail closed for any unknown adapter: treat as catalog-only until verified
            return PlaybackProviderCapability(
                provider_id=caps.provider_id,
                name=caps.name,
                source_kind=PlaybackSourceKind.CATALOG,
                supports_catalog_search=caps.supports_search_tracks,
                supports_metadata=True,
                supports_preview=False,
                supports_full_stream=False,
                requires_auth=caps.requires_auth,
                auth_configured=caps.auth_configured,
                missing_credentials=list(caps.missing_credentials),
                license_or_region_restrictions=caps.restrictions,
                provides_playable_url=False,
                declared_supports_streaming=caps.supports_streaming,
                requires_backend_proxy=False,
                range_support=RangeSupport.UNSUPPORTED,
                allowed_stream_hosts=[],
                verified_contract_note="Provedor sem contrato verificado de reprodução; tratado como catálogo.",
            )

        return PlaybackProviderCapability(
            provider_id=caps.provider_id,
            name=caps.name,
            source_kind=prof.source_kind,
            supports_catalog_search=caps.supports_search_tracks,
            supports_metadata=True,
            supports_preview=prof.supports_preview,
            supports_full_stream=prof.supports_full_stream,
            requires_auth=caps.requires_auth,
            auth_configured=caps.auth_configured,
            missing_credentials=list(caps.missing_credentials),
            license_or_region_restrictions=caps.restrictions,
            provides_playable_url=prof.provides_playable_url,
            declared_supports_streaming=caps.supports_streaming,
            requires_backend_proxy=prof.requires_backend_proxy,
            range_support=prof.range_support,
            allowed_stream_hosts=list(prof.allowed_stream_hosts),
            verified_contract_note=prof.verified_contract_note,
        )

    def list_capabilities(self) -> list[PlaybackProviderCapability]:
        """Return verified playback capabilities for local audio plus all registered adapters."""
        out = [self._build_local_capability()]
        for adapter in self.source_registry.all_adapters():
            out.append(self._from_adapter_caps(adapter.capabilities()))
        return out

    def get_capability(self, provider_id: str) -> PlaybackProviderCapability | None:
        """Return verified capability descriptor for local_file or a registered provider_id."""
        clean_id = (provider_id or "").strip().lower()
        if clean_id == "local_file":
            return self._build_local_capability()
        adapter = self.source_registry.get_adapter(clean_id)
        if adapter is None:
            return None
        return self._from_adapter_caps(adapter.capabilities())

    def get_allowed_hosts(self, provider_id: str) -> set[str]:
        """Return allowed stream hosts for provider_id, empty if provider cannot stream."""
        cap = self.get_capability(provider_id)
        if not cap or not cap.provides_playable_url:
            return set()
        return {h.lower().strip(".") for h in cap.allowed_stream_hosts if h.strip()}

    def is_host_allowed(self, provider_id: str, hostname: str) -> bool:
        """Return True iff hostname matches provider_id's explicit stream host allowlist."""
        allowed = self.get_allowed_hosts(provider_id)
        return _host_matches_allowlist(hostname, allowed)

    def infer_provider_from_url(self, url: str) -> str | None:
        """Infer verified playable provider_id from URL hostname via strict suffix matching."""
        try:
            host = (urlparse(url).hostname or "").lower().strip(".")
        except ValueError:
            return None
        if not host:
            return None
        for pid, prof in _VERIFIED_PROFILES.items():
            if prof.provides_playable_url and prof.allowed_stream_hosts:
                if _host_matches_allowlist(host, prof.allowed_stream_hosts):
                    return pid
        return None
