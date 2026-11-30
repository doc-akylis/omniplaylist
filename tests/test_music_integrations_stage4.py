"""Stage 4 tests: music provider integrations, security hygiene, matching, and discovery-to-playback."""

from __future__ import annotations

import json
import struct
from typing import Any

import httpx
import pytest
from sqlmodel import Session, SQLModel, create_engine
from starlette.requests import Request

from app.core.matcher import TrackMatcher
from app.core.models import AudioProvenance, UnifiedTrack
from app.engines.music_search_engine import MusicSearchEngine
from app.engines.playback.engine import PlaybackEngine
from app.engines.playback.source_manager import PlaybackSourceManager, QualityPreference
from app.engines.playback_service import PlaybackService, _ResolvedRemoteTarget
from app.providers.deezer import DeezerProvider
from app.providers.errors import ProviderAuthError, ProviderRateLimitError, ProviderUpstreamError
from app.providers.itunes import ITunesProvider
from app.providers.musicbrainz import MusicBrainzProvider
from app.sources.adapters.audius import AudiusAdapter
from app.sources.adapters.catalog_adapters import SpotifyDiscoveryAdapter
from app.sources.adapters.freesound import FreesoundAdapter
from app.sources.adapters.internet_archive import InternetArchiveAdapter
from app.sources.adapters.jamendo import JamendoAdapter
from app.sources.adapters.soundcloud import SoundCloudAdapter
from app.sources.adapters.wikimedia_commons import WikimediaCommonsAdapter
from app.sources.base import (
    DownloadPermission,
    NormalizedTrackResult,
    PermissionStatus,
    ProviderAdapter,
    ProviderCapabilities,
    ProviderCategory,
)
from app.sources.playback_capabilities import (
    PlaybackCapabilitiesRegistry,
    PlaybackTier,
    RangeSupport,
    ResolvedSourceType,
)
from app.sources.registry import MusicSourceRegistry


def _make_memory_engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    return engine


def _make_request(range_header: str | None = None) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if range_header:
        headers.append((b"range", range_header.encode("latin-1")))

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request(
        {"type": "http", "method": "GET", "path": "/api/audio/stream/1", "headers": headers}, receive=_receive
    )


async def _drain_streaming_response(resp: Any) -> bytes:
    if hasattr(resp, "body_iterator"):
        chunks: list[bytes] = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk if isinstance(chunk, bytes) else bytes(chunk))
        return b"".join(chunks)
    return bytes(getattr(resp, "body", b""))


def _build_wav_bytes(samples: int = 128) -> bytes:
    data_size = samples * 2
    riff_size = 36 + data_size
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        riff_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        44100,
        88200,
        2,
        16,
        b"data",
        data_size,
    )
    return header + (b"\x01\x00" * samples)


def test_all_14_providers_capabilities_tiers_and_credentials() -> None:
    registry = MusicSourceRegistry()
    cap_registry = PlaybackCapabilitiesRegistry(source_registry=registry)

    all_caps = cap_registry.list_capabilities()
    by_id = {c.provider_id: c for c in all_caps}
    assert len(by_id) == 15
    assert by_id["local_file"].playback_tier == PlaybackTier.LOCAL_FILE

    assert by_id["internet_archive"].playback_tier == PlaybackTier.STREAM
    assert by_id["wikimedia_commons"].playback_tier == PlaybackTier.STREAM
    assert by_id["wikimedia_commons"].required_stream_headers == ["User-Agent"]
    assert by_id["audius"].playback_tier == PlaybackTier.STREAM

    assert by_id["jamendo"].playback_tier == PlaybackTier.AUTHENTICATED_STREAM
    assert by_id["soundcloud"].playback_tier == PlaybackTier.AUTHENTICATED_STREAM

    assert by_id["deezer"].playback_tier == PlaybackTier.PREVIEW
    assert by_id["itunes"].playback_tier == PlaybackTier.PREVIEW
    assert by_id["freesound"].playback_tier == PlaybackTier.PREVIEW

    assert by_id["musicbrainz"].playback_tier == PlaybackTier.CATALOG
    assert by_id["discogs"].playback_tier == PlaybackTier.CATALOG
    assert by_id["spotify"].playback_tier == PlaybackTier.CATALOG

    for unplayable in ("qobuz", "sevendigital", "rights_foundry"):
        assert by_id[unplayable].playback_tier == PlaybackTier.UNAVAILABLE
        assert by_id[unplayable].supports_full_stream is False
        assert by_id[unplayable].provides_playable_url is False

    # Keyless vs credential validation checks
    for free_pid in ("internet_archive", "wikimedia_commons", "audius", "deezer", "itunes", "musicbrainz"):
        cred = registry.get_adapter(free_pid).validate_credentials()
        assert cred.requires_auth is False
        assert cred.configured is True
        assert cred.missing_credentials == []

    sc_missing = SoundCloudAdapter(client_id="").validate_credentials()
    assert sc_missing.requires_auth is True and sc_missing.configured is False
    assert "SOUNDCLOUD_CLIENT_ID" in sc_missing.missing_credentials

    sc_ready = SoundCloudAdapter(client_id="sc_valid_id").validate_credentials()
    assert sc_ready.requires_auth is True and sc_ready.configured is True

    sp_partial = SpotifyDiscoveryAdapter(client_id="only_id", client_secret="").validate_credentials()
    assert sp_partial.requires_auth is True and sp_partial.configured is False
    assert "SPOTIFY_CLIENT_SECRET" in sp_partial.missing_credentials


@pytest.mark.asyncio
async def test_provider_pagination_metadata_and_no_fabricated_bitrates() -> None:
    captured_offsets: dict[str, str | None] = {}

    def ia_handler(request: httpx.Request) -> httpx.Response:
        if "/advancedsearch.php" in request.url.path:
            captured_offsets["internet_archive"] = request.url.params.get("page")
            return httpx.Response(
                200,
                json={
                    "response": {
                        "docs": [
                            {
                                "identifier": "ia-item-1",
                                "title": "Studio Session",
                                "creator": "Public Trio",
                                "licenseurl": "https://creativecommons.org/publicdomain/zero/1.0/",
                            }
                        ]
                    }
                },
            )
        if "/metadata/" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "files": [
                        {
                            "name": "session.flac",
                            "format": "FLAC",
                            "source": "original",
                            "length": "210",
                            "size": "12345678",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    def audius_handler(request: httpx.Request) -> httpx.Response:
        if "/v1/tracks/search" in request.url.path:
            captured_offsets["audius"] = request.url.params.get("offset")
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "aud-1",
                            "title": "Stream Track",
                            "duration": 180,
                            "is_downloadable": False,
                            "user": {"name": "Indie Artist"},
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"data": ["https://discoveryprovider.audius.co"]})

    def freesound_handler(request: httpx.Request) -> httpx.Response:
        captured_offsets["freesound"] = request.url.params.get("page")
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "id": 999,
                        "name": "Ambient Pad",
                        "username": "FieldRecordist",
                        "duration": 25.5,
                        "license": "http://creativecommons.org/licenses/by/4.0/",
                        "previews": {"preview-hq-mp3": "https://cdn.freesound.org/previews/0/999_hq.mp3"},
                    }
                ]
            },
        )

    def itunes_handler(request: httpx.Request) -> httpx.Response:
        captured_offsets["itunes"] = request.url.params.get("offset")
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "trackId": 555,
                        "trackName": "Test Song",
                        "artistName": "Test Artist",
                        "collectionName": "Test Album",
                        "trackTimeMillis": 200000,
                        "previewUrl": "https://audio-ssl.itunes.apple.com/itunes-assets/test.m4a",
                    }
                ]
            },
        )

    ia = InternetArchiveAdapter(transport=httpx.MockTransport(ia_handler))
    ia_res = await ia.search_tracks("Studio Session", limit=5, offset=10)
    assert captured_offsets["internet_archive"] == "3"
    assert len(ia_res) == 1
    assert ia_res[0].formats[0].codec == "flac"

    audius = AudiusAdapter(transport=httpx.MockTransport(audius_handler))
    aud_res = await audius.search_tracks("Stream Track", limit=5, offset=15)
    assert captured_offsets["audius"] == "15"
    assert len(aud_res) == 1
    assert aud_res[0].declared_bitrate_kbps is None
    assert not aud_res[0].formats or aud_res[0].formats[0].bitrate_kbps is None

    fs = FreesoundAdapter(api_key="fs_secret", transport=httpx.MockTransport(freesound_handler))
    fs_res = await fs.search_tracks("Ambient Pad", limit=5, offset=5)
    assert captured_offsets["freesound"] == "2"
    assert len(fs_res) == 1
    assert fs_res[0].declared_bitrate_kbps is None

    it_provider = ITunesProvider(transport=httpx.MockTransport(itunes_handler))
    it_matches = await it_provider.search_tracks("Test Artist Test Song", limit=5, offset=4, raise_on_error=True)
    assert captured_offsets["itunes"] == "4"
    assert it_matches[0].track_id == "555"
    assert it_matches[0].duration_ms == 200000

    # Multi-entity lookup checks for Deezer & MusicBrainz
    def dz_handler(request: httpx.Request) -> httpx.Response:
        if "/search/artist" in request.url.path:
            return httpx.Response(200, json={"data": [{"id": 10, "name": "Daft Punk", "nb_fan": 500000}]})
        if "/search/album" in request.url.path:
            return httpx.Response(
                200, json={"data": [{"id": 20, "title": "Discovery", "artist": {"name": "Daft Punk"}}]}
            )
        if "/track/42" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "id": 42,
                    "title": "Digital Love",
                    "artist": {"name": "Daft Punk"},
                    "album": {"title": "Discovery"},
                    "duration": 301,
                    "isrc": "GBDUW0000060",
                },
            )
        return httpx.Response(200, json={"data": []})

    dz = DeezerProvider(transport=httpx.MockTransport(dz_handler))
    artists = await dz.search_artists("Daft Punk")
    albums = await dz.search_albums("Discovery")
    detail = await dz.get_track("42")
    assert artists[0]["name"] == "Daft Punk"
    assert albums[0]["title"] == "Discovery"
    assert detail is not None and detail.title == "Digital Love"

    def mb_handler(request: httpx.Request) -> httpx.Response:
        if "/artist" in request.url.path:
            return httpx.Response(200, json={"artists": [{"id": "a1", "name": "Daft Punk"}]})
        if "/release" in request.url.path:
            return httpx.Response(200, json={"releases": [{"id": "rg1", "title": "Discovery"}]})
        if "/recording" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "recordings": [
                        {
                            "id": "rec-1",
                            "title": "One More Time",
                            "length": 320000,
                            "artist-credit": [{"artist": {"name": "Daft Punk"}}],
                            "isrcs": ["GBDUW0000053"],
                        }
                    ]
                },
            )
        return httpx.Response(404)

    mb = MusicBrainzProvider(transport=httpx.MockTransport(mb_handler))
    assert (await mb.search_artists("Daft Punk"))[0]["id"] == "a1"
    assert (await mb.search_albums("Discovery"))[0]["id"] == "rg1"
    mb_recs = await mb.search_recordings("One More Time", limit=5, offset=2, raise_on_error=True)
    assert len(mb_recs) == 1 and mb_recs[0].duration_ms == 320000


@pytest.mark.asyncio
async def test_provider_resilience_malformed_json_html_429_401_5xx_timeout() -> None:
    # 1. HTML returned instead of JSON
    html_dz = DeezerProvider(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text="<html>Bad Gateway</html>"))
    )
    with pytest.raises(ProviderUpstreamError):
        await html_dz.search_tracks("Artist Track", raise_on_error=True)

    # 2. HTTP 429 with Retry-After
    rl_mb = MusicBrainzProvider(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(429, headers={"Retry-After": "12"}, text="Rate limited")
        )
    )
    with pytest.raises(ProviderRateLimitError) as rl_exc:
        await rl_mb.search_recordings("Artist Track", raise_on_error=True)
    assert rl_exc.value.retry_after_seconds == 12.0

    # 3. HTTP 401 Auth error on SoundCloud + Timeout on Jamendo
    sc = SoundCloudAdapter(
        client_id="bad_token_12345",
        transport=httpx.MockTransport(lambda req: httpx.Response(401, text="Unauthorized token=bad_token_12345")),
    )
    with pytest.raises(ProviderAuthError) as auth_exc:
        await sc.search_tracks("Test")
    assert "bad_token_12345" not in str(auth_exc.value)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("upstream read timed out", request=request)

    jam_to = JamendoAdapter(client_id="jam_12345", transport=httpx.MockTransport(timeout_handler))
    with pytest.raises((ProviderUpstreamError, httpx.TimeoutException)):
        await jam_to.search_tracks("Test")

    jam_503 = JamendoAdapter(
        client_id="jam_12345",
        transport=httpx.MockTransport(lambda req: httpx.Response(503, text="Service unavailable")),
    )
    with pytest.raises(ProviderUpstreamError):
        await jam_503.search_tracks("Test")

    # 4. Partial isolation in MusicSearchEngine when 1 provider throws and 1 succeeds
    class _FailingAdapter(ProviderAdapter):
        provider_id = "failing_test"

        def capabilities(self) -> ProviderCapabilities:
            return ProviderCapabilities(
                provider_id="failing_test",
                name="Failing Test",
                category=ProviderCategory.AUTHORIZED_DOWNLOAD,
                supports_streaming=True,
            )

        async def search_tracks(
            self, query: str, limit: int = 10, search_type: str = "track"
        ) -> list[NormalizedTrackResult]:
            raise ProviderUpstreamError(
                "Upstream failed at https://api.example.com/search?api_key=SECRET_999",
                provider_id="failing_test",
                status_code=503,
            )

        async def health_check(self) -> dict[str, Any]:
            return {"ok": False}

    class _HealthyAdapter(ProviderAdapter):
        provider_id = "healthy_test"

        def capabilities(self) -> ProviderCapabilities:
            return ProviderCapabilities(
                provider_id="healthy_test",
                name="Healthy Test",
                category=ProviderCategory.AUTHORIZED_DOWNLOAD,
                supports_streaming=True,
            )

        async def search_tracks(
            self, query: str, limit: int = 10, search_type: str = "track"
        ) -> list[NormalizedTrackResult]:
            return [
                NormalizedTrackResult(
                    provider_id="healthy_test",
                    provider_name="Healthy Test",
                    category=ProviderCategory.AUTHORIZED_DOWNLOAD,
                    source_item_id="h1",
                    title="Real Song",
                    artist="Real Artist",
                    duration_ms=200000,
                    download_url="https://archive.org/download/real/song.flac",
                    permission=DownloadPermission(
                        status=PermissionStatus.ALLOWED_FREE,
                        downloadable=True,
                    ),
                )
            ]

        async def health_check(self) -> dict[str, Any]:
            return {"ok": True}

    reg = MusicSourceRegistry(adapters=[_FailingAdapter(), _HealthyAdapter()])
    engine = MusicSearchEngine(registry=reg, max_retries=0)
    res = await engine.search("Real Song", artist="Real Artist", use_cache=False)
    assert len(res["groups"]) == 1
    statuses = {s["provider_id"]: s for s in res["provider_statuses"]}
    assert statuses["failing_test"]["status"] != "ok"
    assert statuses["failing_test"]["error"]
    assert "SECRET_999" not in statuses["failing_test"]["error"]


@pytest.mark.asyncio
async def test_spotify_oauth_cache_refresh_and_secret_hygiene() -> None:
    token_calls = 0
    search_calls = 0

    def spotify_handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls, search_calls
        if "accounts.spotify.com/api/token" in str(request.url):
            token_calls += 1
            return httpx.Response(200, json={"access_token": f"tok_{token_calls}", "expires_in": 3600})
        if "/v1/search" in request.url.path:
            search_calls += 1
            auth = request.headers.get("Authorization", "")
            # Force 401 on the 2nd search call to trigger transparent token refresh
            if search_calls == 2 and auth == "Bearer tok_1":
                return httpx.Response(401, json={"error": {"status": 401, "message": "expired"}})
            return httpx.Response(
                200,
                json={
                    "tracks": {
                        "items": [
                            {
                                "id": "sp-1",
                                "name": "Catalog Song",
                                "duration_ms": 215000,
                                "artists": [{"name": "Catalog Artist"}],
                                "album": {"name": "Catalog Album", "images": []},
                                "external_ids": {"isrc": "USRC17607839"},
                                "external_urls": {"spotify": "https://open.spotify.com/track/sp-1"},
                                "preview_url": "https://p.scdn.co/mp3-preview/ignore_this",
                            }
                        ]
                    }
                },
            )
        return httpx.Response(404)

    sp = SpotifyDiscoveryAdapter(
        client_id="sp_id_secret",
        client_secret="sp_secret_value",
        transport=httpx.MockTransport(spotify_handler),
    )
    r1 = await sp.search_tracks("Catalog Song")
    assert token_calls == 1
    assert len(r1) == 1
    assert r1[0].preview_url is None  # Strictly catalog-only, never promotes preview_url
    assert r1[0].download_url is None

    # 2nd search gets cached token -> receives 401 -> refreshes token once -> retries & succeeds
    r2 = await sp.search_tracks("Catalog Song")
    assert token_calls == 2
    assert search_calls == 3
    assert len(r2) == 1

    # health_check must never leak secret back
    def leak_health_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Failure using sp_secret_value and Bearer tok_2")

    sp_bad = SpotifyDiscoveryAdapter(
        client_id="sp_id_secret",
        client_secret="sp_secret_value",
        transport=httpx.MockTransport(leak_health_handler),
    )
    hc = await sp_bad.health_check()
    assert hc["ok"] is False
    assert "sp_secret_value" not in json.dumps(hc)
    assert "tok_2" not in json.dumps(hc)

    # SoundCloud client_id must NEVER appear in returned NormalizedTrackResult URLs; injected server-side in proxy
    def sc_handler(request: httpx.Request) -> httpx.Response:
        if "/tracks" in request.url.path:
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 777,
                        "title": "SC Track",
                        "duration": 195000,
                        "downloadable": True,
                        "download_url": "https://api.soundcloud.com/tracks/777/download",
                        "stream_url": "https://api.soundcloud.com/tracks/777/stream",
                        "original_format": "wav",
                        "user": {"username": "SC Artist"},
                    }
                ],
            )
        return httpx.Response(404)

    sc = SoundCloudAdapter(client_id="SC_TOP_SECRET_ID", transport=httpx.MockTransport(sc_handler))
    sc_tracks = await sc.search_tracks("SC Track")
    assert len(sc_tracks) == 1
    assert sc_tracks[0].download_url == "https://api.soundcloud.com/tracks/777/download"
    assert "SC_TOP_SECRET_ID" not in (sc_tracks[0].download_url or "")
    assert "SC_TOP_SECRET_ID" not in (sc_tracks[0].preview_url or "")

    # Verify WikimediaCommonsAdapter User-Agent header and SoundCloud auth injection via proxy
    seen_ua: list[str | None] = []
    seen_sc_cid: list[str | None] = []
    wav_data = _build_wav_bytes()

    def proxy_handler(request: httpx.Request) -> httpx.Response:
        if "upload.wikimedia.org" in (request.url.host or ""):
            seen_ua.append(request.headers.get("User-Agent"))
            return httpx.Response(200, content=wav_data, headers={"Content-Type": "audio/wav"})
        if "api.soundcloud.com" in (request.url.host or ""):
            seen_sc_cid.append(request.url.params.get("client_id"))
            return httpx.Response(200, content=wav_data, headers={"Content-Type": "audio/wav"})
        return httpx.Response(404)

    reg = MusicSourceRegistry(adapters=[WikimediaCommonsAdapter(), sc])
    cap_reg = PlaybackCapabilitiesRegistry(source_registry=reg)

    db_eng = _make_memory_engine()
    with Session(db_eng) as session:
        t = UnifiedTrack(title="Test", artist="Tester")
        session.add(t)
        session.commit()
        session.refresh(t)
        assert t.id is not None

        svc = PlaybackService(capabilities_registry=cap_reg)
        svc.register_discovered_sources(
            session,
            t,
            [
                NormalizedTrackResult(
                    provider_id="wikimedia_commons",
                    provider_name="Wikimedia Commons Audio",
                    category=ProviderCategory.AUTHORIZED_DOWNLOAD,
                    source_item_id="wm1",
                    title="Test",
                    artist="Tester",
                    download_url="https://upload.wikimedia.org/wikipedia/commons/a/ab/test.wav",
                    permission=DownloadPermission(status=PermissionStatus.ALLOWED_FREE, downloadable=True),
                ),
                sc_tracks[0],
            ],
        )
        res = svc.resolve_track_sources(session, t)
        wm_src = next(s for s in res.sources if s.provider_id == "wikimedia_commons")
        sc_src = next(s for s in res.sources if s.provider_id == "soundcloud")

        r_wm = await svc.stream_remote_source(
            session, t, _make_request(), source_id=wm_src.source_id, transport=httpx.MockTransport(proxy_handler)
        )
        await _drain_streaming_response(r_wm)

        r_sc = await svc.stream_remote_source(
            session, t, _make_request(), source_id=sc_src.source_id, transport=httpx.MockTransport(proxy_handler)
        )
        await _drain_streaming_response(r_sc)

    assert seen_ua and "OmniPlaylist" in (seen_ua[0] or "")
    assert seen_sc_cid == ["SC_TOP_SECRET_ID"]

    # Cross-host redirect must strip Authorization while preserving safe User-Agent
    redirect_headers: list[dict[str, str]] = []

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        redirect_headers.append(
            {
                "host": request.url.host or "",
                "auth": request.headers.get("Authorization", ""),
                "ua": request.headers.get("User-Agent", ""),
            }
        )
        if request.url.host == "archive.org":
            return httpx.Response(302, headers={"Location": "https://upload.wikimedia.org/commons/audio.wav"})
        return httpx.Response(200, content=wav_data, headers={"Content-Type": "audio/wav"})

    target = _ResolvedRemoteTarget(
        source_id="src-redir",
        provider_id="internet_archive",
        upstream_url="https://archive.org/download/item/audio.wav",
        allowed_hosts=("archive.org", "upload.wikimedia.org"),
        source_type=ResolvedSourceType.AUTHORIZED_STREAM,
        range_support=RangeSupport.SUPPORTED,
        request_headers=(("Authorization", "Bearer top-secret"), ("User-Agent", "OmniPlaylist-AudioProxy/1.0")),
    )
    r_redir = await svc.stream_remote_target(target, _make_request(), transport=httpx.MockTransport(redirect_handler))
    await _drain_streaming_response(r_redir)
    assert len(redirect_headers) == 2
    assert redirect_headers[0]["auth"] == "Bearer top-secret"
    assert redirect_headers[1]["host"] == "upload.wikimedia.org"
    assert redirect_headers[1]["auth"] == ""
    assert "OmniPlaylist" in redirect_headers[1]["ua"]


def test_track_matcher_deduplication_mbid_preview_replacement_and_versions() -> None:
    matcher = TrackMatcher()
    candidates = [
        # Preview 30s from deezer
        NormalizedTrackResult(
            provider_id="deezer",
            provider_name="Deezer",
            category=ProviderCategory.PREVIEW_STREAMING,
            source_item_id="dz-1",
            title="Aurora",
            artist="Neon Pulse",
            duration_ms=30000,
            is_preview_only=True,
            preview_url="https://cdns-preview-0.dzcdn.net/stream/dz-1.mp3",
            permission=DownloadPermission(status=PermissionStatus.PREVIEW_ONLY),
        ),
        # Exact duplicate (provider_id, source_item_id) -> must be deduplicated
        NormalizedTrackResult(
            provider_id="deezer",
            provider_name="Deezer",
            category=ProviderCategory.PREVIEW_STREAMING,
            source_item_id="dz-1",
            title="Aurora",
            artist="Neon Pulse",
            duration_ms=30000,
            is_preview_only=True,
            preview_url="https://cdns-preview-0.dzcdn.net/stream/dz-1.mp3",
            permission=DownloadPermission(status=PermissionStatus.PREVIEW_ONLY),
        ),
        # Full track replacing 30s group duration!
        NormalizedTrackResult(
            provider_id="internet_archive",
            provider_name="Internet Archive",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            source_item_id="ia-1",
            title="Aurora",
            artist="Neon Pulse",
            duration_ms=245000,
            download_url="https://archive.org/download/neon/aurora.flac",
            permission=DownloadPermission(status=PermissionStatus.ALLOWED_FREE, downloadable=True),
        ),
        # Live version -> separate group
        NormalizedTrackResult(
            provider_id="internet_archive",
            provider_name="Internet Archive",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            source_item_id="ia-2",
            title="Aurora (Live at Olympia)",
            artist="Neon Pulse",
            duration_ms=260000,
            download_url="https://archive.org/download/neon/aurora-live.flac",
            permission=DownloadPermission(status=PermissionStatus.ALLOWED_FREE, downloadable=True),
        ),
        # Homonym track by completely different artist -> separate group, NOT merged
        NormalizedTrackResult(
            provider_id="audius",
            provider_name="Audius",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            source_item_id="aud-9",
            title="Aurora",
            artist="Symphony Orchestra",
            duration_ms=245000,
            download_url="https://discoveryprovider.audius.co/v1/tracks/aud-9/stream",
            permission=DownloadPermission(status=PermissionStatus.STREAMING_ONLY),
        ),
        # Divergent MBID -> separate group even with identical artist/title
        NormalizedTrackResult(
            provider_id="musicbrainz",
            provider_name="MusicBrainz",
            category=ProviderCategory.DISCOVERY,
            source_item_id="mb-1",
            mbid="mbid-1111",
            title="Satellite",
            artist="Starship",
            duration_ms=210000,
            permission=DownloadPermission(status=PermissionStatus.NOT_DOWNLOADABLE),
        ),
        NormalizedTrackResult(
            provider_id="musicbrainz",
            provider_name="MusicBrainz",
            category=ProviderCategory.DISCOVERY,
            source_item_id="mb-2",
            mbid="mbid-2222",
            title="Satellite",
            artist="Starship",
            duration_ms=210000,
            permission=DownloadPermission(status=PermissionStatus.NOT_DOWNLOADABLE),
        ),
    ]

    groups = matcher.group_recordings(candidates)
    assert len(groups) == 5

    aurora_main = next(g for g in groups if g.artist == "Neon Pulse" and g.version_type == "original")
    assert len(aurora_main.candidates) == 2
    assert aurora_main.duration_ms == 245000

    mb_groups = [g for g in groups if g.title == "Satellite"]
    assert len(mb_groups) == 2


def test_source_manager_scoring_evidence_and_anti_transcode() -> None:
    db_eng = _make_memory_engine()
    with Session(db_eng) as session:
        t = UnifiedTrack(title="Evidence Track", artist="Studio Band", duration_ms=240000)
        session.add(t)
        session.commit()
        session.refresh(t)
        assert t.id is not None

        session.add(
            AudioProvenance(
                track_id=t.id,
                provider="internet_archive",
                source_url="https://archive.org/download/ev/studio.flac",
                original_codec="flac",
                origin_classification="LOSSLESS_SOURCE",
                verification_status="VERIFIED",
            )
        )
        session.add(
            AudioProvenance(
                track_id=t.id,
                provider="audius",
                source_url="https://discoveryprovider.audius.co/v1/tracks/ev-2/stream",
                original_codec="flac",
                origin_classification="SUSPECTED_TRANSCODE",
                verification_status="SUSPECTED_TRANSCODE",
            )
        )
        t.preview_url = "https://cdns-preview-0.dzcdn.net/stream/ev-preview.mp3"
        session.commit()

        svc = PlaybackService()
        mgr = PlaybackSourceManager(playback_service=svc)
        decision = mgr.select_sources(session, t, preference=QualityPreference.LOSSLESS_FIRST)

        assert decision.selected_provider_id == "internet_archive"
        ranked = {c.provider_id: c for c in decision.candidates_ranked if c.eligible}
        assert ranked["internet_archive"].quality_evidence_type == "VERIFIED"
        assert ranked["internet_archive"].score > ranked["audius"].score
        assert ranked["audius"].score > ranked["deezer"].score


@pytest.mark.asyncio
async def test_end_to_end_discovery_to_playback_fallback_and_range() -> None:
    wav_payload = _build_wav_bytes(samples=256)

    def ia_search_handler(request: httpx.Request) -> httpx.Response:
        if "/advancedsearch.php" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "response": {
                        "docs": [
                            {
                                "identifier": "ia-fallback-demo",
                                "title": "Midnight Signal",
                                "creator": "Signal Band",
                                "licenseurl": "https://creativecommons.org/licenses/by/4.0/",
                            }
                        ]
                    }
                },
            )
        if "/metadata/" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "files": [
                        {
                            "name": "midnight_signal.flac",
                            "format": "FLAC",
                            "source": "original",
                            "length": "205",
                            "size": "15000000",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    def wm_search_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": {
                        "1": {
                            "title": "File:Midnight_Signal.ogg",
                            "imageinfo": [
                                {
                                    "url": "https://upload.wikimedia.org/wikipedia/commons/5/55/Midnight_Signal.ogg",
                                    "mime": "audio/ogg",
                                    "size": len(wav_payload),
                                    "extmetadata": {
                                        "Artist": {"value": "Signal Band"},
                                        "Duration": {"value": "205.0"},
                                        "LicenseShortName": {"value": "CC BY-SA 4.0"},
                                    },
                                }
                            ],
                        }
                    }
                }
            },
        )

    class _ErroringAdapter(ProviderAdapter):
        provider_id = "broken_provider"

        def capabilities(self) -> ProviderCapabilities:
            return ProviderCapabilities(
                provider_id="broken_provider",
                name="Broken",
                category=ProviderCategory.AUTHORIZED_DOWNLOAD,
                supports_streaming=True,
            )

        async def search_tracks(
            self, query: str, limit: int = 10, search_type: str = "track"
        ) -> list[NormalizedTrackResult]:
            raise ProviderUpstreamError("503 Service Unavailable", provider_id="broken_provider", status_code=503)

        async def health_check(self) -> dict[str, Any]:
            return {"ok": False}

    class _CatalogOnlyAndHomonymAdapter(ProviderAdapter):
        provider_id = "spotify"

        def capabilities(self) -> ProviderCapabilities:
            return ProviderCapabilities(
                provider_id="spotify",
                name="Spotify",
                category=ProviderCategory.DISCOVERY,
                supports_streaming=False,
            )

        async def search_tracks(
            self, query: str, limit: int = 10, search_type: str = "track"
        ) -> list[NormalizedTrackResult]:
            return [
                NormalizedTrackResult(
                    provider_id="spotify",
                    provider_name="Spotify",
                    category=ProviderCategory.DISCOVERY,
                    source_item_id="sp-99",
                    title="Midnight Signal",
                    artist="Signal Band",
                    duration_ms=205000,
                    permission=DownloadPermission(status=PermissionStatus.NOT_DOWNLOADABLE),
                ),
                NormalizedTrackResult(
                    provider_id="audius",
                    provider_name="Audius",
                    category=ProviderCategory.AUTHORIZED_DOWNLOAD,
                    source_item_id="wrong-artist",
                    title="Midnight Signal",
                    artist="Totally Different Band",
                    duration_ms=205000,
                    download_url="https://discoveryprovider.audius.co/v1/tracks/wrong/stream",
                    permission=DownloadPermission(status=PermissionStatus.STREAMING_ONLY),
                ),
            ]

        async def health_check(self) -> dict[str, Any]:
            return {"ok": True}

    reg = MusicSourceRegistry(
        adapters=[
            _ErroringAdapter(),
            _CatalogOnlyAndHomonymAdapter(),
            InternetArchiveAdapter(transport=httpx.MockTransport(ia_search_handler)),
            WikimediaCommonsAdapter(transport=httpx.MockTransport(wm_search_handler)),
        ]
    )
    cap_reg = PlaybackCapabilitiesRegistry(source_registry=reg)

    search_engine = MusicSearchEngine(registry=reg, max_retries=0)
    svc = PlaybackService(capabilities_registry=cap_reg)
    pb_engine = PlaybackEngine(playback_service=svc)

    db_eng = _make_memory_engine()
    with Session(db_eng) as session:
        track = UnifiedTrack(title="Midnight Signal", artist="Signal Band", duration_ms=205000)
        session.add(track)
        session.commit()
        session.refresh(track)
        assert track.id is not None

        resolution = await svc.discover_and_register_sources(session, track, search_engine)
        playable_providers = [s.provider_id for s in resolution.sources if s.playable]
        assert "internet_archive" in playable_providers
        assert "wikimedia_commons" in playable_providers
        assert "spotify" not in playable_providers
        assert "audius" not in playable_providers  # Rejected by TrackMatcher (wrong artist)

        # Request play via PlaybackEngine -> selects internet_archive lossless stream first
        play_res = await pb_engine.request_play(
            session, actor="tester", track_id=track.id, preference=QualityPreference.LOSSLESS_FIRST
        )
        assert play_res["accepted"] is True
        sess_id = play_res["session"]["session_id"]
        assert play_res["selection"]["selected_provider_id"] == "internet_archive"

        # Runtime upstream 404 on IA stream -> engine switches cleanly to wikimedia_commons fallback
        fail_res = await pb_engine.handle_failure(
            session,
            actor="tester",
            session_id=sess_id,
            status_code=404,
            message="IA file 404",
        )
        assert fail_res["recovered"] is True
        assert fail_res["action"] == "switch_source"
        assert fail_res["session"]["provider_id"] == "wikimedia_commons"
        fallback_source_id = fail_res["source_id"]

        # Stream Range bytes=0-15 through proxy and verify User-Agent + 206 Content-Range
        seen_headers: dict[str, str] = {}

        def wm_stream_handler(request: httpx.Request) -> httpx.Response:
            seen_headers["ua"] = request.headers.get("User-Agent", "")
            seen_headers["range"] = request.headers.get("Range", "")
            slice_bytes = wav_payload[:16]
            return httpx.Response(
                206,
                content=slice_bytes,
                headers={
                    "Content-Type": "audio/ogg",
                    "Content-Range": f"bytes 0-15/{len(wav_payload)}",
                    "Content-Length": str(len(slice_bytes)),
                    "Accept-Ranges": "bytes",
                },
            )

        resp = await svc.stream_remote_source(
            session,
            track,
            _make_request("bytes=0-15"),
            source_id=fallback_source_id,
            transport=httpx.MockTransport(wm_stream_handler),
        )
        body = await _drain_streaming_response(resp)
        assert resp.status_code == 206
        assert len(body) == 16
        assert "OmniPlaylist" in seen_headers["ua"]
        assert seen_headers["range"] == "bytes=0-15"
        assert resp.headers["Content-Range"] == f"bytes 0-15/{len(wav_payload)}"
