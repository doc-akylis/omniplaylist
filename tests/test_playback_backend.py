import json
import logging
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select
from starlette.requests import Request

from app.config import get_settings
from app.core.database import get_session
from app.core.models import (
    AcquisitionRecord,
    AudioProvenance,
    Playlist,
    PlaylistTrackLink,
    UnifiedTrack,
    UserHistory,
)
from app.engines.playback_service import (
    MAX_PROXY_STREAM_BYTES,
    PlaybackEventRequest,
    ResolvedSourceType,
    _ResolvedRemoteTarget,
    get_playback_service,
)
from app.sources.playback_capabilities import RangeSupport
from main import fastapi_app
from tests.conftest import write_test_wav


@pytest.fixture
def playback_env(tmp_path: Path, monkeypatch):
    """Provide isolated SQLite DB, authorized media dir, and clean PlaybackService singleton."""
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", str(media_dir))
    get_settings.cache_clear()

    db_file = tmp_path / "playback_stage1.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    fastapi_app.dependency_overrides[get_session] = lambda: Session(eng)

    svc = get_playback_service()
    orig_transport = svc._stream_transport
    try:
        yield eng, media_dir, svc
    finally:
        svc._stream_transport = orig_transport
        fastapi_app.dependency_overrides.clear()
        eng.dispose()
        get_settings.cache_clear()


def _make_scope_request(headers: list[tuple[bytes, bytes]] | None = None) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/audio/stream/1",
        "headers": headers or [],
    }
    return Request(scope)


def test_capabilities_catalog_and_unplayable_streaming_discrepancy(playback_env):
    """Capabilities registry separates catalog, preview, full stream, and flags providers lacking playable URLs."""
    with TestClient(fastapi_app) as client:
        res = client.get("/api/playback/capabilities")
        assert res.status_code == 200
        by_id = {row["provider_id"]: row for row in res.json()["providers"]}

    assert by_id["local_file"]["source_kind"] == "local_file"
    assert by_id["local_file"]["range_support"] == "supported"

    for catalog_id in ("spotify", "musicbrainz", "discogs"):
        assert by_id[catalog_id]["source_kind"] == "catalog"
        assert by_id[catalog_id]["provides_playable_url"] is False
        assert by_id[catalog_id]["supports_preview"] is False
        assert by_id[catalog_id]["supports_full_stream"] is False

    for preview_id in ("deezer", "itunes", "freesound"):
        assert by_id[preview_id]["source_kind"] == "preview"
        assert by_id[preview_id]["supports_preview"] is True
        assert by_id[preview_id]["supports_full_stream"] is False
        assert by_id[preview_id]["provides_playable_url"] is True
        assert by_id[preview_id]["requires_backend_proxy"] is True

    for stream_id in ("internet_archive", "wikimedia_commons", "audius", "jamendo", "soundcloud"):
        assert by_id[stream_id]["source_kind"] == "stream"
        assert by_id[stream_id]["supports_full_stream"] is True
        assert by_id[stream_id]["provides_playable_url"] is True
        assert by_id[stream_id]["requires_backend_proxy"] is True

    # Providers declaring supports_streaming=True without returning playable stream URLs
    for fake_stream_id in ("qobuz", "sevendigital", "rights_foundry"):
        cap = by_id[fake_stream_id]
        assert cap["declared_supports_streaming"] is True
        assert cap["provides_playable_url"] is False
        assert cap["supports_full_stream"] is False
        assert cap["source_kind"] == "catalog"


def test_resolve_local_preview_stream_catalog_and_unavailable_sources(playback_env, monkeypatch, caplog):
    """Covers local file, preview, authorized stream, catalog-only, fake-streaming, and missing-cred resolution."""
    eng, media_dir, _svc = playback_env
    wav_path = write_test_wav(media_dir / "track_local.wav")

    # Configure Jamendo key so Jamendo stream resolves; keep SoundCloud unconfigured
    monkeypatch.setenv("JAMENDO_CLIENT_ID", "jamendo-test-client-id")
    monkeypatch.setenv("SOUNDCLOUD_CLIENT_ID", "")
    get_settings.cache_clear()
    _svc.capabilities_registry.source_registry.refresh_defaults()

    with Session(eng, expire_on_commit=False) as s:
        t_local = UnifiedTrack(
            title="Local Master",
            artist="DJ Local",
            local_path=str(wav_path),
            codec="wav",
            bpm=128.0,
            camelot_code="8A",
            energy=0.82,
            integrated_lufs=-9.2,
            lyrics_plain="Local lyrics",
        )
        t_preview = UnifiedTrack(
            title="Preview Track",
            artist="Deezer Artist",
            deezer_id="12345",
            preview_url="https://cdns-preview-e.dzcdn.net/stream/c-abc123.mp3?token=SECRET_PREVIEW_TOK",
            spotify_id="sp_123",
            musicbrainz_recording_id="mb_123",
        )
        t_stream = UnifiedTrack(
            title="Archive Session",
            artist="CC Artist",
            preview_url="https://audio-ssl.itunes.apple.com/itunes-assets/sample.m4a",
        )
        t_catalog_only = UnifiedTrack(
            title="Spotify Catalog Only",
            artist="Label Artist",
            spotify_id="sp_only_1",
            musicbrainz_recording_id="mb_only_1",
        )
        t_fake_stream = UnifiedTrack(
            title="Qobuz Unplayable",
            artist="HiRes Artist",
        )
        t_unauth_sc = UnifiedTrack(
            title="SoundCloud No Creds",
            artist="SC Artist",
        )
        t_empty = UnifiedTrack(title="Missing All", artist="Ghost")

        s.add_all([t_local, t_preview, t_stream, t_catalog_only, t_fake_stream, t_unauth_sc, t_empty])
        s.commit()
        for t in (t_local, t_preview, t_stream, t_catalog_only, t_fake_stream, t_unauth_sc, t_empty):
            s.refresh(t)

        # Associate Internet Archive full stream + Jamendo stream to t_stream
        s.add(
            AudioProvenance(
                track_id=t_stream.id,
                provider="internet_archive",
                source_url="https://archive.org/download/live_set_01/track.flac",
                original_codec="flac",
                origin_classification="LOSSLESS_SOURCE",
                license_info="CC BY 4.0",
            )
        )
        s.add(
            AudioProvenance(
                track_id=t_stream.id,
                provider="jamendo",
                source_url="https://mp3d.jamendo.com/download/track/99/mp32/",
                original_codec="mp3",
            )
        )
        # Associate Qobuz / 7digital (declares streaming without playable URL) and SoundCloud without key
        s.add(AcquisitionRecord(track_id=t_fake_stream.id, provider_id="qobuz", status="AWAITING_APPROVAL"))
        s.add(AcquisitionRecord(track_id=t_fake_stream.id, provider_id="sevendigital", status="AWAITING_APPROVAL"))
        s.add(
            AudioProvenance(
                track_id=t_unauth_sc.id,
                provider="soundcloud",
                source_url="https://api.soundcloud.com/tracks/42/stream?client_id=SHOULD_NEVER_LEAK",
            )
        )
        s.commit()

    caplog.set_level(logging.INFO)
    try:
        with TestClient(fastapi_app) as client:
            # 1. Local file resolution + playback metadata
            r_local = client.get(f"/api/playback/resolve/{t_local.id}")
            assert r_local.status_code == 200
            d_local = r_local.json()
            assert d_local["playable"] is True
            assert d_local["recommended_source_type"] == "local_file"
            assert d_local["recommended_stream_url"] == f"/api/audio/stream/{t_local.id}"
            assert d_local["playback_metadata"]["bpm"] == 128.0
            assert d_local["playback_metadata"]["camelot_code"] == "8A"
            assert d_local["playback_metadata"]["has_plain_lyrics"] is True

            # 2. Authorized preview + catalog differentiation + no raw URL/token leakage
            r_prev = client.get(f"/api/playback/resolve/{t_preview.id}")
            assert r_prev.status_code == 200
            d_prev = r_prev.json()
            assert d_prev["playable"] is True
            assert d_prev["recommended_source_type"] == "authorized_preview"
            assert d_prev["recommended_stream_url"].startswith(f"/api/audio/stream/{t_preview.id}?source_id=")
            assert "SECRET_PREVIEW_TOK" not in r_prev.text
            assert "dzcdn.net" not in r_prev.text
            types_by_pid = {src["provider_id"]: src["source_type"] for src in d_prev["sources"]}
            assert types_by_pid["deezer"] == "authorized_preview"
            assert types_by_pid["spotify"] == "metadata_only"
            assert types_by_pid["musicbrainz"] == "metadata_only"

            # 3. Authorized full stream prioritized above preview
            r_stream = client.get(f"/api/playback/resolve/{t_stream.id}")
            assert r_stream.status_code == 200
            d_stream = r_stream.json()
            assert d_stream["playable"] is True
            assert d_stream["recommended_source_type"] == "authorized_stream"
            assert "archive.org" not in r_stream.text

            # 4. Catalog-only track is NOT playable
            r_cat = client.get(f"/api/playback/resolve/{t_catalog_only.id}")
            assert r_cat.status_code == 200
            d_cat = r_cat.json()
            assert d_cat["playable"] is False
            assert all(s["source_type"] == "metadata_only" for s in d_cat["sources"])

            # 5. Provider declaring supports_streaming without returning playable URL -> unavailable
            r_fake = client.get(f"/api/playback/resolve/{t_fake_stream.id}")
            assert r_fake.status_code == 200
            d_fake = r_fake.json()
            assert d_fake["playable"] is False
            assert len(d_fake["sources"]) == 2
            assert all(s["source_type"] == "unavailable" for s in d_fake["sources"])

            # 6a. SoundCloud unconfigured -> unavailable, token never exposed
            r_sc = client.get(f"/api/playback/resolve/{t_unauth_sc.id}")
            assert r_sc.status_code == 200
            d_sc = r_sc.json()
            assert d_sc["playable"] is False
            assert d_sc["sources"][0]["source_type"] == "unavailable"
            assert "SHOULD_NEVER_LEAK" not in r_sc.text

            # 6b. Track with no sources at all -> unavailable
            r_empty = client.get(f"/api/playback/resolve/{t_empty.id}")
            assert r_empty.status_code == 200
            assert r_empty.json()["playable"] is False
            assert r_empty.json()["recommended_source_type"] == "unavailable"

            # 17. Missing track returns 404
            assert client.get("/api/playback/resolve/999999").status_code == 404
    finally:
        monkeypatch.setenv("JAMENDO_CLIENT_ID", "")
        get_settings.cache_clear()
        _svc.capabilities_registry.source_registry.refresh_defaults()

    assert "SHOULD_NEVER_LEAK" not in caplog.text
    assert "SECRET_PREVIEW_TOK" not in caplog.text


def test_unauthorized_hosts_and_ssrf_blocked_in_resolution_and_proxy(playback_env, monkeypatch):
    """Blocks non-allowlisted hosts, private/metadata IPs, plain HTTP, DNS rebinding, and private redirects."""
    eng, _media_dir, svc = playback_env

    with Session(eng, expire_on_commit=False) as s:
        t_unauth_host = UnifiedTrack(
            title="Evil Host Preview",
            artist="Attacker",
            preview_url="https://evil.example.org/track.mp3",
        )
        t_loopback = UnifiedTrack(
            title="Loopback SSRF",
            artist="Attacker",
            preview_url="https://127.0.0.1/secret.mp3",
        )
        t_http_deezer = UnifiedTrack(
            title="Plain HTTP Deezer",
            artist="Downgrade",
            preview_url="http://cdns-preview-e.dzcdn.net/stream/insecure.mp3",
        )
        t_redir_private = UnifiedTrack(
            title="Redirect To Private",
            artist="Attacker",
            preview_url="https://cdns-preview-e.dzcdn.net/stream/redir.mp3",
        )
        s.add_all([t_unauth_host, t_loopback, t_http_deezer, t_redir_private])
        s.commit()
        for t in (t_unauth_host, t_loopback, t_http_deezer, t_redir_private):
            s.refresh(t)

    with TestClient(fastapi_app) as client:
        # Unauthorized host blocked on resolution and stream proxy (403)
        res_unauth = client.get(f"/api/playback/resolve/{t_unauth_host.id}")
        assert res_unauth.status_code == 200
        assert res_unauth.json()["playable"] is False
        sid_unauth = res_unauth.json()["sources"][0]["source_id"]
        assert client.get(f"/api/audio/stream/{t_unauth_host.id}?source_id={sid_unauth}").status_code == 403
        assert client.get(f"/api/audio/stream/{t_unauth_host.id}").status_code == 403

        # Loopback SSRF blocked (403)
        res_loop = client.get(f"/api/playback/resolve/{t_loopback.id}")
        assert res_loop.json()["playable"] is False
        assert client.get(f"/api/audio/stream/{t_loopback.id}").status_code == 403

        # Non-HTTPS scheme blocked (403)
        res_http = client.get(f"/api/playback/resolve/{t_http_deezer.id}")
        assert res_http.json()["playable"] is False
        assert client.get(f"/api/audio/stream/{t_http_deezer.id}").status_code == 403

        # Frontend cannot pass an arbitrary external URL parameter to bypass backend resolution
        assert (
            client.get(
                f"/api/audio/stream/{t_unauth_host.id}",
                params={"url": "https://cdns-preview-e.dzcdn.net/stream/bypass.mp3"},
            ).status_code
            == 403
        )

        # Redirect from authorized Deezer host -> internal 169.254.169.254 blocked (403)
        def _redir_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"Location": "https://169.254.169.254/latest/meta-data/"})

        svc._stream_transport = httpx.MockTransport(_redir_handler)
        res_r = client.get(f"/api/playback/resolve/{t_redir_private.id}").json()
        sid_r = res_r["recommended_source_id"]
        r_proxy = client.get(f"/api/audio/stream/{t_redir_private.id}?source_id={sid_r}")
        assert r_proxy.status_code == 403

        # Redirect to another unauthorized external host also blocked (403)
        svc._stream_transport = httpx.MockTransport(
            lambda req: httpx.Response(302, headers={"Location": "https://evil.example.org/payload.mp3"})
        )
        assert client.get(f"/api/audio/stream/{t_redir_private.id}?source_id={sid_r}").status_code == 403

    # DNS rebinding check using real SSRFSafeAsyncTransport (inner=None) -> 403
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port or 443))],
    )
    svc._stream_transport = None
    with TestClient(fastapi_app) as client:
        assert client.get(f"/api/audio/stream/{t_redir_private.id}?source_id={sid_r}").status_code == 403


def test_proxy_range_preservation_206_416_fallback_timeout_and_content_checks(playback_env, caplog):
    """Tests Range forwarding, 206 partial response, 416 handling, 200 fallback, 504 timeout, and non-audio 502."""
    eng, _media_dir, svc = playback_env
    audio_bytes = b"ID3\x04\x00" + bytes(range(256)) + b"OMNIPLAYLIST_AUDIO_TAIL"

    with Session(eng, expire_on_commit=False) as s:
        track = UnifiedTrack(
            title="Streamable IA",
            artist="Archive Artist",
            preview_url="https://archive.org/download/item123/audio.mp3?secret_q=HIDE_ME",
        )
        s.add(track)
        s.commit()
        s.refresh(track)

    seen_ranges: list[str | None] = []

    def _range_handler(req: httpx.Request) -> httpx.Response:
        rng = req.headers.get("Range")
        seen_ranges.append(rng)
        if req.url.path == "/redirect-start":
            return httpx.Response(302, headers={"Location": "https://ia800100.us.archive.org/final.mp3"})
        if rng == "bytes=999999-":
            return httpx.Response(
                416,
                headers={"Content-Range": f"bytes */{len(audio_bytes)}"},
            )
        if rng and rng.startswith("bytes="):
            spec = rng.split("=", 1)[1]
            s_str, e_str = spec.split("-", 1)
            start = int(s_str) if s_str else 0
            end = int(e_str) if e_str else len(audio_bytes) - 1
            end = min(end, len(audio_bytes) - 1)
            slice_bytes = audio_bytes[start : end + 1]
            return httpx.Response(
                206,
                content=slice_bytes,
                headers={
                    "Content-Type": "audio/mpeg",
                    "Content-Range": f"bytes {start}-{end}/{len(audio_bytes)}",
                    "Content-Length": str(len(slice_bytes)),
                    "Accept-Ranges": "bytes",
                },
            )
        return httpx.Response(
            200,
            content=audio_bytes,
            headers={
                "Content-Type": "audio/mpeg",
                "Content-Length": str(len(audio_bytes)),
                "Accept-Ranges": "bytes",
            },
        )

    with TestClient(fastapi_app) as client:
        resolved = client.get(f"/api/playback/resolve/{track.id}").json()
        assert resolved["playable"] is True
        stream_url = resolved["recommended_stream_url"]

        # 10 & 11. Range forwarded + 206 Partial Content + headers + no-store cache
        svc._stream_transport = httpx.MockTransport(_range_handler)
        r_206 = client.get(stream_url, headers={"Range": "bytes=5-24"})
        assert r_206.status_code == 206
        assert seen_ranges[-1] == "bytes=5-24"
        assert r_206.content == audio_bytes[5:25]
        assert r_206.headers.get("content-range") == f"bytes 5-24/{len(audio_bytes)}"
        assert r_206.headers.get("content-length") == "20"
        assert r_206.headers.get("accept-ranges") == "bytes"
        assert r_206.headers.get("content-type") == "audio/mpeg"
        assert "no-store" in (r_206.headers.get("cache-control") or "")

        # 12a. Malformed client Range rejected immediately with 416
        assert client.get(stream_url, headers={"Range": "bytes=50-10"}).status_code == 416
        assert client.get(stream_url, headers={"Range": "items=0-5"}).status_code == 416

        # 12b. Upstream 416 preserved properly
        r_416 = client.get(stream_url, headers={"Range": "bytes=999999-"})
        assert r_416.status_code == 416
        assert r_416.headers.get("content-range") == f"bytes */{len(audio_bytes)}"

        # 13. Origin without Range support (returns 200 despite Range header) -> safe 200 fallback
        svc._stream_transport = httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                content=audio_bytes,
                headers={"Content-Type": "audio/mpeg", "Content-Length": str(len(audio_bytes))},
            )
        )
        r_fallback = client.get(stream_url, headers={"Range": "bytes=0-15"})
        assert r_fallback.status_code == 200
        assert r_fallback.content == audio_bytes
        assert r_fallback.headers.get("accept-ranges") == "none"
        assert r_fallback.headers.get("x-omni-range-fallback") == "origin-no-range"
        assert "content-range" not in {k.lower() for k in r_fallback.headers.keys()}

        # 15. Upstream timeout -> 504 Gateway Timeout without leaking secret query string
        def _timeout_handler(req: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("Upstream read timed out", request=req)

        caplog.set_level(logging.WARNING)
        svc._stream_transport = httpx.MockTransport(_timeout_handler)
        r_timeout = client.get(stream_url)
        assert r_timeout.status_code == 504
        assert "HIDE_ME" not in r_timeout.text
        assert "HIDE_ME" not in caplog.text

        # Non-audio upstream Content-Type rejected (502)
        svc._stream_transport = httpx.MockTransport(
            lambda req: httpx.Response(200, content=b"<html>bad</html>", headers={"Content-Type": "text/html"})
        )
        assert client.get(stream_url).status_code == 502

        # Excessive Content-Length rejected (502)
        svc._stream_transport = httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                content=b"0",
                headers={"Content-Type": "audio/mpeg", "Content-Length": str(MAX_PROXY_STREAM_BYTES + 1)},
            )
        )
        assert client.get(stream_url).status_code == 502


@pytest.mark.asyncio
async def test_proxy_valid_redirect_and_client_disconnect_closes_upstream(playback_env):
    """Verifies safe allowlisted redirect succeeds and client disconnection closes the upstream stream immediately."""
    _eng, _media_dir, svc = playback_env
    stream_closed = False
    chunks_pulled = 0

    class _TrackedAsyncStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal chunks_pulled
            for i in range(5):
                chunks_pulled += 1
                yield bytes([65 + i]) * 65536

        async def aclose(self) -> None:
            nonlocal stream_closed
            stream_closed = True

    class _RedirectAndDisconnectTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/entry":
                return httpx.Response(302, headers={"Location": "https://ia800100.us.archive.org/audio.flac"})
            return httpx.Response(
                200,
                headers={"Content-Type": "audio/flac", "Accept-Ranges": "bytes"},
                stream=_TrackedAsyncStream(),
            )

    class _DisconnectingRequest:
        def __init__(self):
            self.headers: dict[str, str] = {}
            self._checks = 0

        async def is_disconnected(self) -> bool:
            self._checks += 1
            # Simulate client disconnecting right after first chunk is yielded
            return self._checks >= 2

    target = _ResolvedRemoteTarget(
        source_id="internet_archive_1",
        provider_id="internet_archive",
        upstream_url="https://archive.org/entry",
        allowed_hosts={"archive.org"},
        source_type=ResolvedSourceType.AUTHORIZED_STREAM,
        range_support=RangeSupport.SUPPORTED,
    )

    req = _DisconnectingRequest()
    resp = await svc.stream_remote_target(
        target,
        req,  # type: ignore[arg-type]
        transport=_RedirectAndDisconnectTransport(),
    )
    assert resp.status_code == 200

    received: list[bytes] = []
    async for chunk in resp.body_iterator:
        received.append(chunk)

    assert len(received) == 1
    assert chunks_pulled == 1
    assert stream_closed is True


def test_record_playback_event_history_validation_and_deduplication(playback_env, admin_headers: dict[str, str]):
    """Records real UserHistory 'played' events, rejects invalid track IDs, ignores metadata_open, and deduplicates."""
    eng, _media_dir, svc = playback_env

    with Session(eng, expire_on_commit=False) as s:
        t1 = UnifiedTrack(title="Playable Song", artist="Artist One", duration_ms=200_000)
        s.add(t1)
        s.commit()
        s.refresh(t1)
        tid = t1.id

    with TestClient(fastapi_app) as client:
        # Auth enforcement on mutating playback history endpoint
        assert client.post(f"/api/playback/tracks/{tid}/played", json={"completed": True}).status_code == 401

        # 17. Non-existent track -> 404
        assert (
            client.post(
                "/api/playback/tracks/999999/played",
                json={"completed": True},
                headers=admin_headers,
            ).status_code
            == 404
        )

        # Metadata inspection must NOT count as playback
        r_meta = client.post(
            f"/api/playback/tracks/{tid}/played",
            json={"trigger": "metadata_open", "completed": True},
            headers=admin_headers,
        )
        assert r_meta.status_code == 200
        assert r_meta.json()["recorded"] is False
        assert r_meta.json()["play_count"] == 0

        # Playback below 50% and not completed must NOT count as full listen
        r_early = client.post(
            f"/api/playback/tracks/{tid}/played",
            json={"session_id": "sess-1", "played_seconds": 40.0, "completed": False},
            headers=admin_headers,
        )
        assert r_early.status_code == 200
        assert r_early.json()["recorded"] is False
        assert r_early.json()["qualified"] is False
        assert r_early.json()["play_count"] == 0

        # 16. Qualified >= 50% listen records UserHistory and increments play_count
        r_play = client.post(
            f"/api/playback/tracks/{tid}/played",
            json={
                "session_id": "sess-1",
                "source_id": "local",
                "played_seconds": 120.0,
                "completed": False,
            },
            headers=admin_headers,
        )
        assert r_play.status_code == 200
        assert r_play.json()["recorded"] is True
        assert r_play.json()["qualified"] is True
        assert r_play.json()["play_count"] == 1
        assert r_play.json()["last_played_at"] is not None

        # 18. Duplicate submission for same session_id is deduplicated (even if completed=True later)
        r_dup_sess = client.post(
            f"/api/playback/tracks/{tid}/played",
            json={"session_id": "sess-1", "completed": True},
            headers=admin_headers,
        )
        assert r_dup_sess.status_code == 200
        assert r_dup_sess.json()["recorded"] is False
        assert r_dup_sess.json()["deduplicated"] is True
        assert r_dup_sess.json()["play_count"] == 1

        # Rapid replay with different session within dedup window is also prevented
        r_dup_win = client.post(
            f"/api/playback/tracks/{tid}/played",
            json={"session_id": "sess-2", "completed": True},
            headers=admin_headers,
        )
        assert r_dup_win.status_code == 200
        assert r_dup_win.json()["recorded"] is False
        assert r_dup_win.json()["deduplicated"] is True

    # Simulate elapsed time past dedup window -> new session records cleanly
    with Session(eng, expire_on_commit=False) as s:
        row = s.exec(select(UserHistory).where(UserHistory.track_id == tid)).one()
        row.timestamp = datetime.now(UTC) - timedelta(seconds=120)
        s.add(row)
        s.commit()

        res_new = svc.record_playback_event(
            s,
            tid,
            PlaybackEventRequest(session_id="sess-3", completed=True, trigger="playback_completed"),
            actor="token",
        )
        assert res_new["recorded"] is True
        assert res_new["play_count"] == 2
        all_events = s.exec(select(UserHistory).where(UserHistory.track_id == tid)).all()
        assert len(all_events) == 2
        assert all(ev.event_type == "played" for ev in all_events)
        notes_data = json.loads(all_events[0].notes or "{}")
        assert notes_data["session_id"] == "sess-1"


def test_queue_harmonic_optimization_and_incomplete_metadata(playback_env):
    """Tests harmonic queue ordering via DJIntelligenceEngine without mutating playlists or inventing scores."""
    eng, _media_dir, svc = playback_env

    with Session(eng, expire_on_commit=False) as s:
        t1 = UnifiedTrack(title="A - Intro", artist="DJ 1", bpm=124.0, camelot_code="8A", energy=0.60)
        t2_clash = UnifiedTrack(title="B - Clash", artist="DJ 2", bpm=165.0, camelot_code="2B", energy=0.95)
        t3_match = UnifiedTrack(title="C - Match", artist="DJ 3", bpm=125.0, camelot_code="9A", energy=0.68)
        t4_partial = UnifiedTrack(title="D - Partial BPM Only", artist="DJ 4", bpm=124.5)

        t_no_meta_1 = UnifiedTrack(title="Unanalyzed 1", artist="Raw 1")
        t_no_meta_2 = UnifiedTrack(title="Unanalyzed 2", artist="Raw 2")

        pl = Playlist(name="Original Set")
        s.add_all([t1, t2_clash, t3_match, t4_partial, t_no_meta_1, t_no_meta_2, pl])
        s.commit()
        for row in (t1, t2_clash, t3_match, t4_partial, t_no_meta_1, t_no_meta_2, pl):
            s.refresh(row)

        # Save original playlist links in intentional "clashing" order
        for pos, tr in enumerate([t1, t2_clash, t3_match, t4_partial]):
            s.add(PlaylistTrackLink(playlist_id=pl.id, track_id=tr.id, position=pos))
        s.commit()

    with TestClient(fastapi_app) as client:
        # 19. Harmonic ordering from t1 puts harmonic/BPM match (t3) ahead of clash (t2) and keeps all 4 tracks
        r_opt = client.post(
            "/api/playback/queue/optimize",
            json={
                "track_ids": [t1.id, t2_clash.id, t3_match.id, t4_partial.id, 999999],
                "current_track_id": t1.id,
                "mode": "harmonic_flow",
            },
        )
        assert r_opt.status_code == 200
        d_opt = r_opt.json()
        assert d_opt["sufficient_data"] is True
        assert d_opt["ordered_track_ids"][0] == t1.id
        assert d_opt["ordered_track_ids"][1] == t3_match.id
        assert set(d_opt["ordered_track_ids"]) == {t1.id, t2_clash.id, t3_match.id, t4_partial.id}
        assert d_opt["invalid_track_ids"] == [999999]
        assert isinstance(d_opt["average_score"], float)
        assert len(d_opt["transitions"]) == 3
        assert all("justification" in tr and "score" in tr for tr in d_opt["transitions"])
        partial_entry = next(x for x in d_opt["ordered_tracks"] if x["track_id"] == t4_partial.id)
        assert "key" in partial_entry["missing_fields"]
        assert "energy" in partial_entry["missing_fields"]

        # 20. Tracks completely lacking musical metadata -> keeps original order, never invents scores
        r_empty_meta = client.post(
            "/api/playback/queue/optimize",
            json={"track_ids": [t_no_meta_1.id, t_no_meta_2.id]},
        )
        assert r_empty_meta.status_code == 200
        d_em = r_empty_meta.json()
        assert d_em["sufficient_data"] is False
        assert d_em["order_changed"] is False
        assert d_em["ordered_track_ids"] == [t_no_meta_1.id, t_no_meta_2.id]
        assert d_em["average_score"] is None
        assert d_em["transitions"] == []
        assert len(d_em["warnings"]) >= 1

        # All invalid IDs -> 404
        assert client.post("/api/playback/queue/optimize", json={"track_ids": [999998, 999999]}).status_code == 404

    # Confirm persisted playlist order in SQLite was NOT altered
    with Session(eng, expire_on_commit=False) as s:
        links = s.exec(
            select(PlaylistTrackLink)
            .where(PlaylistTrackLink.playlist_id == pl.id)
            .order_by(PlaylistTrackLink.position.asc())
        ).all()
        assert [lnk.track_id for lnk in links] == [t1.id, t2_clash.id, t3_match.id, t4_partial.id]
        assert svc is get_playback_service()
