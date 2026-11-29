import logging
import os
import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine
from starlette.websockets import WebSocketDisconnect

from app.config import get_settings
from app.core.auth import (
    _REVOKED_SESSIONS,
    ADMIN_SESSION_COOKIE,
    CSRF_COOKIE,
    CSRF_HEADER,
    get_token_manager,
    is_same_origin,
)
from app.core.credentials import persist_env_credentials
from app.core.database import get_session
from app.core.models import UnifiedTrack
from app.core.security import (
    SecurityValidationError,
    SSRFSafeAsyncTransport,
    safe_async_get,
    validate_authorized_audio_path,
    validate_external_url,
)
from main import fastapi_app
from tests.conftest import write_test_wav


def test_access_policy_defaults_and_lan_toggle(monkeypatch):
    cfg = get_settings()
    assert cfg.HOST == "127.0.0.1"
    assert cfg.ALLOW_LAN is False
    assert cfg.DEBUG is False
    assert cfg.effective_bind_host() == "127.0.0.1"
    assert cfg.exposure_mode() == "LOCAL_ONLY"

    # Attempt to set non-loopback HOST without ALLOW_LAN=True must stay restricted to 127.0.0.1
    monkeypatch.setenv("HOST", "0.0.0.0")
    monkeypatch.setenv("ALLOW_LAN", "false")
    get_settings.cache_clear()
    safe_cfg = get_settings()
    assert safe_cfg.effective_bind_host() == "127.0.0.1"
    assert safe_cfg.exposure_mode() == "LOCAL_ONLY"

    # Explicit ALLOW_LAN=true flips exposure mode to LAN_EXPOSED
    monkeypatch.setenv("ALLOW_LAN", "true")
    get_settings.cache_clear()
    lan_cfg = get_settings()
    assert lan_cfg.effective_bind_host() == "0.0.0.0"
    assert lan_cfg.exposure_mode() == "LAN_EXPOSED"


def test_admin_auth_cookie_session_and_csrf_protection(tmp_path: Path, admin_token: str):
    db_file = tmp_path / "auth_sec.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    fastapi_app.dependency_overrides[get_session] = lambda: Session(eng)

    try:
        with TestClient(fastapi_app) as client:
            # 1. Unauthenticated mutating endpoints blocked with 401
            assert client.post("/api/playlists", json={"name": "Unauthorized"}).status_code == 401
            assert (
                client.post("/api/sources/credentials", json={"credentials": {"DISCOGS_TOKEN": "abc"}}).status_code
                == 401
            )
            assert client.get("/api/admin/backups").status_code == 401

            # 2. Header token works (X-Admin-Token and Authorization Bearer)
            r_hdr = client.post("/api/playlists", json={"name": "OK Header"}, headers={"X-Admin-Token": admin_token})
            assert r_hdr.status_code == 200
            r_bearer = client.post(
                "/api/playlists",
                json={"name": "OK Bearer"},
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert r_bearer.status_code == 200

            # 3. Session cookie login requires valid token and sets HttpOnly + CSRF cookies
            r_bad_login = client.post("/api/auth/session", json={"token": "wrong-token"})
            assert r_bad_login.status_code == 401

            r_login = client.post("/api/auth/session", json={"token": admin_token})
            assert r_login.status_code == 200
            csrf_tok = r_login.json()["csrf_token"]
            assert ADMIN_SESSION_COOKIE in r_login.cookies
            assert CSRF_COOKIE in r_login.cookies

            # 4. Cookie-based mutation WITHOUT X-CSRF-Token must fail with 403
            r_no_csrf = client.post("/api/playlists", json={"name": "Missing CSRF"})
            assert r_no_csrf.status_code == 403

            # 5. Cookie-based mutation WITH cross-origin Origin must fail with 403
            r_cross_origin = client.post(
                "/api/playlists",
                json={"name": "Cross Origin"},
                headers={CSRF_HEADER: csrf_tok, "Origin": "https://evil.example.com"},
            )
            assert r_cross_origin.status_code == 403

            # 6. Cookie-based mutation WITH valid CSRF + same-origin succeeds
            r_ok_cookie = client.post(
                "/api/playlists",
                json={"name": "Valid Cookie CSRF"},
                headers={CSRF_HEADER: csrf_tok},
            )
            assert r_ok_cookie.status_code == 200

            # 7. Logout clears session
            assert client.post("/api/auth/logout").status_code == 200
            assert (
                client.post(
                    "/api/playlists", json={"name": "After Logout"}, headers={CSRF_HEADER: csrf_tok}
                ).status_code
                == 401
            )
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()


def test_websocket_origin_and_lan_policy(monkeypatch, admin_token: str):
    with TestClient(fastapi_app) as client:
        # Cross-origin / cross-port / cross-scheme WS rejected
        for bad_origin in (
            "https://evil.example.com",
            "http://testserver:9000",
            "https://testserver",
            "null",
            "not a url",
        ):
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect("/api/ws/progress", headers={"Origin": bad_origin}):
                    pass

        # LOCAL_ONLY allows loopback client with matching Origin
        with client.websocket_connect("/api/ws/progress", headers={"Origin": "http://testserver"}) as ws:
            assert ws is not None

        # Query string ?token= MUST be rejected even in LOCAL_ONLY mode
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                f"/api/ws/progress?token={admin_token}", headers={"Origin": "http://testserver"}
            ):
                pass

        # LAN_EXPOSED rejects unauthenticated WS and rejects ?token= query param
        monkeypatch.setenv("ALLOW_LAN", "true")
        get_settings.cache_clear()
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/api/ws/progress", headers={"Origin": "http://testserver"}):
                pass
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                f"/api/ws/progress?token={admin_token}", headers={"Origin": "http://testserver"}
            ):
                pass

        # LAN_EXPOSED rejects invalid header token
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/api/ws/progress",
                headers={"Origin": "http://testserver", "X-Admin-Token": "wrong-admin-token"},
            ):
                pass

        # LAN_EXPOSED accepts HttpOnly cookie session established via /api/auth/session
        r_login = client.post("/api/auth/session", json={"token": admin_token})
        assert r_login.status_code == 200
        with client.websocket_connect("/api/ws/progress", headers={"Origin": "http://testserver"}) as ws_cookie:
            assert ws_cookie is not None

        # Logout revokes session server-side so WebSocket and HTTP cannot replay old cookie
        saved_cookie = client.cookies.get(ADMIN_SESSION_COOKIE)
        assert saved_cookie
        assert client.post("/api/auth/logout").status_code == 200
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/api/ws/progress",
                headers={"Origin": "http://testserver", "Cookie": f"{ADMIN_SESSION_COOKIE}={saved_cookie}"},
            ):
                pass

        # Expired session cookie rejected on WebSocket in LAN_EXPOSED mode
        import time

        mgr = get_token_manager()
        monkeypatch.setattr(time, "time", lambda: 1_700_000_000.0)
        expired_cookie = mgr.sign_session(ttl_seconds=60)
        monkeypatch.setattr(time, "time", lambda: 1_700_000_120.0)
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/api/ws/progress",
                headers={"Origin": "http://testserver", "Cookie": f"{ADMIN_SESSION_COOKIE}={expired_cookie}"},
            ):
                pass


def test_is_same_origin_comprehensive_matrix_and_trusted_proxies(tmp_path: Path, admin_token: str):
    # 1. Exact same origin + port
    assert is_same_origin({"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:8000"}, request_scheme="http") is True
    # Default port normalization
    assert is_same_origin({"host": "example.com", "origin": "http://example.com:80"}, request_scheme="http") is True
    assert is_same_origin({"host": "example.com:443", "origin": "https://example.com"}, request_scheme="https") is True

    # 2. Different host / port / scheme -> blocked
    assert (
        is_same_origin({"host": "127.0.0.1:8000", "origin": "http://evil.example:8000"}, request_scheme="http") is False
    )
    assert is_same_origin({"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:8001"}, request_scheme="http") is False
    assert (
        is_same_origin({"host": "127.0.0.1:8000", "origin": "https://127.0.0.1:8000"}, request_scheme="http") is False
    )

    # 3. Malformed Origin / Origin: null / userinfo / path in Origin -> blocked (never falls back to Referer!)
    for bad_hdrs in (
        {"host": "127.0.0.1:8000", "origin": "null"},
        {"host": "127.0.0.1:8000", "origin": ""},
        {"host": "127.0.0.1:8000", "origin": "javascript:alert(1)"},
        {"host": "127.0.0.1:8000", "origin": "http://user@127.0.0.1:8000"},
        {"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:8000/extra-path"},
        {"host": "127.0.0.1:8000", "origin": "http://evil.com", "referer": "http://127.0.0.1:8000/app"},
    ):
        assert is_same_origin(bad_hdrs, request_scheme="http") is False

    # 4. Referer fallback when Origin is absent
    assert (
        is_same_origin(
            {"host": "127.0.0.1:8000", "referer": "http://127.0.0.1:8000/playlists"},
            request_scheme="http",
        )
        is True
    )
    assert (
        is_same_origin(
            {"host": "127.0.0.1:8000", "referer": "http://127.0.0.1:9999/playlists"},
            request_scheme="http",
        )
        is False
    )
    assert (
        is_same_origin(
            {"host": "127.0.0.1:8000", "referer": "not-a-valid-url"},
            request_scheme="http",
        )
        is False
    )

    # 5. Missing Origin/Referer preserves non-browser compat; conflicting duplicate Origin fails closed
    assert is_same_origin({"host": "127.0.0.1:8000"}, request_scheme="http") is True
    assert (
        is_same_origin(
            [
                (b"host", b"127.0.0.1:8000"),
                (b"origin", b"http://127.0.0.1:8000"),
                (b"origin", b"https://evil.example"),
            ],
            request_scheme="http",
        )
        is False
    )

    # 6. Untrusted client cannot spoof X-Forwarded-Host / X-Forwarded-Proto; trusted proxy can
    untrusted_hdrs = {
        "host": "127.0.0.1:8000",
        "origin": "https://app.omni.local",
        "x-forwarded-proto": "https",
        "x-forwarded-host": "app.omni.local",
    }
    assert is_same_origin(untrusted_hdrs, request_scheme="http", client_host="10.0.0.5", trusted_proxies=[]) is False
    import ipaddress

    assert (
        is_same_origin(
            untrusted_hdrs,
            request_scheme="http",
            client_host="10.0.0.5",
            trusted_proxies=[ipaddress.ip_network("10.0.0.0/8")],
        )
        is True
    )

    # 7. Endpoint integration: /api/auth/session, cookie mutation, and /api/auth/logout reject port/scheme mismatch
    db_file = tmp_path / "origin_test.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    fastapi_app.dependency_overrides[get_session] = lambda: Session(eng)
    try:
        with TestClient(fastapi_app) as client:
            assert (
                client.post(
                    "/api/auth/session",
                    json={"token": admin_token},
                    headers={"Origin": "http://testserver:9999"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/auth/session",
                    json={"token": admin_token},
                    headers={"Origin": "https://testserver"},
                ).status_code
                == 403
            )

            login_ok = client.post(
                "/api/auth/session",
                json={"token": admin_token},
                headers={"Origin": "http://testserver"},
            )
            assert login_ok.status_code == 200
            csrf_tok = login_ok.json()["csrf_token"]

            assert (
                client.post(
                    "/api/playlists",
                    json={"name": "Bad Port"},
                    headers={CSRF_HEADER: csrf_tok, "Origin": "http://testserver:8080"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/auth/logout",
                    headers={"Origin": "https://testserver"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/playlists",
                    json={"name": "Good Origin"},
                    headers={CSRF_HEADER: csrf_tok, "Origin": "http://testserver"},
                ).status_code
                == 200
            )

            # Logout ignores forged cookies (no unbounded cache growth) and revokes valid session cookie
            captured_session_cookie = client.cookies.get(ADMIN_SESSION_COOKIE)
            assert captured_session_cookie
            with TestClient(fastapi_app) as unauth_client:
                unauth_client.cookies.set(ADMIN_SESSION_COOKIE, "forged.invalid.cookie")
                revoked_before = len(_REVOKED_SESSIONS)
                assert (
                    unauth_client.post(
                        "/api/auth/logout",
                        headers={"Origin": "http://testserver"},
                    ).status_code
                    == 200
                )
                assert len(_REVOKED_SESSIONS) == revoked_before

            assert (
                client.post(
                    "/api/auth/logout",
                    headers={"Origin": "http://testserver"},
                ).status_code
                == 200
            )
            # Replaying revoked session cookie after logout is rejected (401)
            with TestClient(fastapi_app) as replay_client:
                replay_client.cookies.set(ADMIN_SESSION_COOKIE, captured_session_cookie)
                replay_client.cookies.set(CSRF_COOKIE, csrf_tok)
                assert (
                    replay_client.post(
                        "/api/playlists",
                        json={"name": "Replay After Logout"},
                        headers={CSRF_HEADER: csrf_tok, "Origin": "http://testserver"},
                    ).status_code
                    == 401
                )
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()


def test_credentials_validation_masking_and_concurrent_atomic_writes(
    tmp_path: Path, monkeypatch, caplog, admin_headers: dict[str, str]
):
    import app.api.v22_routes as v22_routes

    monkeypatch.setattr(v22_routes, "BASE_DIR", tmp_path)
    db_file = tmp_path / "cred_test.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    fastapi_app.dependency_overrides[get_session] = lambda: Session(eng)

    secret_val = "super-secret-value-987654"
    caplog.set_level(logging.INFO)
    try:
        with TestClient(fastapi_app) as client:
            # Unknown key -> 400
            assert (
                client.post(
                    "/api/sources/credentials",
                    json={"credentials": {"ARBITRARY_ENV_VAR": "abc"}},
                    headers=admin_headers,
                ).status_code
                == 400
            )
            # Oversized -> 400
            assert (
                client.post(
                    "/api/sources/credentials",
                    json={"credentials": {"DISCOGS_TOKEN": "A" * 600}},
                    headers=admin_headers,
                ).status_code
                == 400
            )
            # CRLF / newline injection -> 400
            assert (
                client.post(
                    "/api/sources/credentials",
                    json={"credentials": {"DISCOGS_TOKEN": "abc\nMALICIOUS=1"}},
                    headers=admin_headers,
                ).status_code
                == 400
            )

            # Valid save never leaks secret in HTTP response or logs
            resp = client.post(
                "/api/sources/credentials",
                json={"credentials": {"DISCOGS_TOKEN": secret_val}},
                headers=admin_headers,
            )
            assert resp.status_code == 200
            assert secret_val not in resp.text
            assert secret_val not in caplog.text

        # Concurrency stress on .env persistence (no corruption)
        env_file = tmp_path / ".env"

        def _worker(idx: int) -> None:
            persist_env_credentials(env_file, {"LASTFM_API_KEY": f"val_{idx}"})

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(_worker, range(12)))

        content = env_file.read_text(encoding="utf-8")
        assert content.count("LASTFM_API_KEY=") == 1
        assert "DISCOGS_TOKEN=" in content
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()
        for k in ("DISCOGS_TOKEN", "LASTFM_API_KEY"):
            os.environ.pop(k, None)
        get_settings.cache_clear()


def test_audio_streaming_blocks_traversal_arbitrary_files_symlinks_and_non_audio(tmp_path: Path, monkeypatch):
    media_root = tmp_path / "media"
    media_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    valid_wav = write_test_wav(media_root / "clean.wav")
    fake_mp3 = media_root / "fake_sqlite.mp3"
    fake_mp3.write_bytes(b"SQLite format 3\x00" + b"\x00" * 32)
    secret_outside = outside_dir / "secret.wav"
    write_test_wav(secret_outside)

    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", str(media_root))
    get_settings.cache_clear()

    db_file = tmp_path / "stream_sec.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    fastapi_app.dependency_overrides[get_session] = lambda: Session(eng)

    try:
        with Session(eng) as s:
            t_valid = UnifiedTrack(title="Valid WAV", artist="A", local_path=str(valid_wav))
            t_outside = UnifiedTrack(title="Outside", artist="A", local_path=str(secret_outside))
            t_trav = UnifiedTrack(
                title="Traversal",
                artist="A",
                local_path=str(media_root / ".." / "outside" / "secret.wav"),
            )
            t_fake = UnifiedTrack(title="Disguised", artist="A", local_path=str(fake_mp3))
            s.add_all([t_valid, t_outside, t_trav, t_fake])
            s.commit()
            for row in (t_valid, t_outside, t_trav, t_fake):
                s.refresh(row)

        with TestClient(fastapi_app) as client:
            ok_res = client.get(f"/api/audio/stream/{t_valid.id}")
            assert ok_res.status_code == 200
            assert "audio/wav" in ok_res.headers.get("content-type", "")

            assert client.get(f"/api/audio/stream/{t_outside.id}").status_code == 403
            assert client.get(f"/api/audio/stream/{t_trav.id}").status_code == 403
            assert client.get(f"/api/audio/stream/{t_fake.id}").status_code == 403

        # Direct symlink check (supports mocked is_symlink if Windows Developer Mode is disabled)
        symlink_candidate = media_root / "link_out.wav"
        created_real_symlink = False
        try:
            os.symlink(secret_outside, symlink_candidate)
            created_real_symlink = True
        except OSError:
            created_real_symlink = False

        if created_real_symlink:
            with pytest.raises(SecurityValidationError):
                validate_authorized_audio_path(str(symlink_candidate), [media_root])
        else:
            symlink_candidate.write_bytes(valid_wav.read_bytes())
            monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "link_out.wav")
            with pytest.raises(SecurityValidationError):
                validate_authorized_audio_path(str(symlink_candidate), [media_root])
        with pytest.raises(SecurityValidationError):
            validate_authorized_audio_path(r"\\evil-host\share\secret.wav", [media_root])
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/test.mp3",
        "http://10.0.0.5/secret.mp3",
        "http://172.16.10.5/secret.mp3",
        "http://192.168.1.10/secret.mp3",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/cgnat",
        "http://[::1]/loopback",
        "http://[::ffff:127.0.0.1]/v4mapped",
        "http://[fe80::1]/linklocal",
        "http://[fd00:ec2::254]/aws",
        "http://localhost/admin",
        "https://printer.local/audio.wav",
        "http://2130706433/decimal-loopback",
        "http://0x7f000001/hex-loopback",
        "http://127.1/short-loopback",
        "http://0x7f.1/hex-short-loopback",
        "https://user:pass@example.com/audio.wav",
        "file:///etc/passwd",
        "http://metadata.google.internal/computeMetadata/v1/",
    ],
)
def test_ssrf_url_blocking_comprehensive(bad_url: str):
    with pytest.raises(SecurityValidationError):
        validate_external_url(bad_url, resolve_dns=False)


@pytest.mark.asyncio
async def test_ssrf_integrated_transport_blocks_dns_rebinding_redirects_and_oversized(monkeypatch):
    # 1. DNS rebinding simulation returning private IP inside SSRFSafeAsyncTransport
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port or 443))],
    )
    transport_rebind = SSRFSafeAsyncTransport(
        inner=httpx.MockTransport(lambda req: httpx.Response(200, text="should-never-connect")),
        resolve_dns=True,
        fail_closed_on_dns_error=True,
    )
    async with httpx.AsyncClient(transport=transport_rebind) as client:
        with pytest.raises(SecurityValidationError):
            await client.get("https://rebind.example.org/file.wav")

    # 2. safe_async_get blocks redirects to internal hosts
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))
        ],
    )
    redirect_transport = httpx.MockTransport(
        lambda req: httpx.Response(302, headers={"Location": "http://10.0.0.1/internal"})
    )
    async with httpx.AsyncClient(transport=redirect_transport, follow_redirects=False) as client:
        with pytest.raises(SecurityValidationError):
            await safe_async_get(client, "https://example.org/start")

    # 3. safe_async_get enforces max_bytes
    big_transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"A" * 2048))
    async with httpx.AsyncClient(transport=big_transport, follow_redirects=False) as client:
        with pytest.raises(SecurityValidationError):
            await safe_async_get(client, "https://example.org/big", max_bytes=512)
