"""Operational hardening regression tests: persistent revocation, multi-worker, junctions, and anti-TOCTOU."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine
from starlette.websockets import WebSocketDisconnect

import app.core.auth as auth_mod
from app.config import get_settings
from app.core.auth import (
    _REVOKED_SESSIONS,
    ADMIN_SESSION_COOKIE,
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_TTL_SECONDS,
    AdminTokenManager,
    get_token_manager,
)
from app.core.database import get_session, init_db
from app.core.models import DownloadJob, UnifiedTrack
from app.core.security import (
    SecurityValidationError,
    is_symlink_or_junction,
    open_authorized_audio_fd,
    validate_authorized_audio_path,
    validate_authorized_output_dir,
)
from app.engines.backup_engine import BackupEngine
from app.engines.download_studio import AuthorizedSourceProvider, _copy_local_audio_safely
from app.engines.technical_analysis import TechnicalAnalysisEngine
from main import fastapi_app
from tests.conftest import write_test_wav

REPO_ROOT = str(Path(__file__).resolve().parents[1])


def test_persistent_session_revocation_survives_restart_across_http_and_ws(
    tmp_path: Path, monkeypatch, admin_token: str
):
    """Logged-out sessions remain revoked across simulated server restarts in HTTP and WebSocket checks."""
    db_file = tmp_path / "restart_revocation.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    init_db(eng)

    def _override_session():
        with Session(eng) as s:
            yield s

    fastapi_app.dependency_overrides[get_session] = _override_session

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("ALLOW_LAN", "true")
    get_settings.cache_clear()

    try:
        with TestClient(fastapi_app) as client:
            login_res = client.post(
                "/api/auth/session",
                json={"token": admin_token},
                headers={"Origin": "http://testserver"},
            )
            assert login_res.status_code == 200
            csrf_tok = login_res.json()["csrf_token"]
            session_cookie = client.cookies.get(ADMIN_SESSION_COOKIE)
            assert session_cookie

            # Active session works on HTTP & WebSocket
            assert (
                client.post(
                    "/api/playlists",
                    json={"name": "Before Logout"},
                    headers={CSRF_HEADER: csrf_tok, "Origin": "http://testserver"},
                ).status_code
                == 200
            )
            with client.websocket_connect("/api/ws/progress", headers={"Origin": "http://testserver"}) as ws:
                assert ws is not None

            # Logout revokes session persistently
            assert client.post("/api/auth/logout", headers={"Origin": "http://testserver"}).status_code == 200

        # Simulate complete server process restart: clear in-memory cache and settings cache
        _REVOKED_SESSIONS.clear()
        get_settings.cache_clear()
        fresh_mgr = AdminTokenManager(get_settings())
        assert fresh_mgr.verify_session_cookie(session_cookie) is False

        # Verify from an independent Python subprocess with fresh memory space
        probe_env = os.environ.copy()
        probe_env["DATABASE_URL"] = f"sqlite:///{db_file}"
        probe_env["ADMIN_TOKEN_FILE"] = str(get_settings().ADMIN_TOKEN_FILE)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import os; from app.core.auth import get_token_manager; "
                    "ok = not get_token_manager().verify_session_cookie(os.environ['PROBE_COOKIE']); "
                    "print('OK' if ok else 'FAIL')"
                ),
            ],
            env={**probe_env, "PROBE_COOKIE": session_cookie},
            cwd=REPO_ROOT,
            timeout=30,
            capture_output=True,
            text=True,
            check=True,
        )
        assert proc.stdout.strip() == "OK"

        # Replay after restart blocked for both HTTP (401) and LAN WebSocket (1008)
        with TestClient(fastapi_app) as replay_client:
            replay_client.cookies.set(ADMIN_SESSION_COOKIE, session_cookie)
            replay_client.cookies.set(CSRF_COOKIE, csrf_tok)
            assert (
                replay_client.post(
                    "/api/playlists",
                    json={"name": "Replay After Restart"},
                    headers={CSRF_HEADER: csrf_tok, "Origin": "http://testserver"},
                ).status_code
                == 401
            )
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with replay_client.websocket_connect("/api/ws/progress", headers={"Origin": "http://testserver"}):
                    pass
            assert exc_info.value.code == 1008
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()


def test_multi_worker_session_revocation_and_bounded_store(tmp_path: Path, monkeypatch):
    """Independent worker OS processes share SQLite revocations immediately and bound table capacity."""
    db_file = tmp_path / "multiworker.db"
    token_file = tmp_path / ".multiworker_token"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    init_db(eng)
    eng.dispose()

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("ADMIN_TOKEN_FILE", str(token_file))
    get_settings.cache_clear()

    worker_env = os.environ.copy()
    worker_env["DATABASE_URL"] = f"sqlite:///{db_file}"
    worker_env["ADMIN_TOKEN_FILE"] = str(token_file)

    # Worker A creates two sessions and revokes one
    worker_a = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json; from app.core.auth import get_token_manager; "
                "m = get_token_manager(); "
                "c_rev = m.sign_session(); c_ok = m.sign_session(); "
                "revoked = m.revoke_session_cookie(c_rev); "
                "assert revoked is True; "
                "print(json.dumps({'revoked': c_rev, 'active': c_ok}))"
            ),
        ],
        env=worker_env,
        cwd=REPO_ROOT,
        timeout=30,
        capture_output=True,
        text=True,
        check=True,
    )
    cookies = json.loads(worker_a.stdout.strip())

    # Worker B (separate OS process with cold memory) observes Worker A revocation immediately
    worker_b = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import os, json; from app.core.auth import get_token_manager; "
                "m = get_token_manager(); "
                "print(json.dumps({"
                "'revoked_valid': m.verify_session_cookie(os.environ['C_REV']), "
                "'active_valid': m.verify_session_cookie(os.environ['C_ACT'])"
                "}))"
            ),
        ],
        env={**worker_env, "C_REV": cookies["revoked"], "C_ACT": cookies["active"]},
        cwd=REPO_ROOT,
        timeout=30,
        capture_output=True,
        text=True,
        check=True,
    )
    state = json.loads(worker_b.stdout.strip())
    assert state["revoked_valid"] is False
    assert state["active_valid"] is True

    # Forged / expired cookies are ignored; valid revocations obey bounded cap
    mgr = get_token_manager()
    assert mgr.revoke_session_cookie("99999999999.fake.sig") is False
    assert mgr.revoke_session_cookie("1.fake.sig") is False
    for _ in range(5):
        c = mgr.sign_session()
        assert mgr.revoke_session_cookie(c, max_entries=3) is True
    assert mgr.count_revoked_sessions() == 3


def test_session_expiration_replay_and_sqlite_pruning(tmp_path: Path, monkeypatch, admin_token: str):
    """Expired session cookies fail validation and are automatically pruned from revokedsession."""
    db_file = tmp_path / "expiry.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    init_db(eng)

    def _override_session():
        with Session(eng) as s:
            yield s

    fastapi_app.dependency_overrides[get_session] = _override_session

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("ALLOW_LAN", "true")
    get_settings.cache_clear()

    try:
        mgr = get_token_manager()
        base_now = int(time.time())
        monkeypatch.setattr(auth_mod.time, "time", lambda: float(base_now))
        short_cookie = mgr.sign_session(ttl_seconds=2)
        assert mgr.verify_session_cookie(short_cookie) is True
        assert mgr.revoke_session_cookie(short_cookie) is True
        assert mgr.count_revoked_sessions() == 1

        # Advance clock past TTL -> expired cookie is rejected and pruned upon next revocation
        monkeypatch.setattr(auth_mod.time, "time", lambda: float(base_now + 10))
        fresh_cookie = mgr.sign_session(ttl_seconds=60)
        assert mgr.verify_session_cookie(short_cookie) is False
        assert mgr.verify_session_cookie(fresh_cookie) is True
        assert mgr.revoke_session_cookie(fresh_cookie) is True

        with sqlite3.connect(str(db_file)) as conn:
            total_rows = conn.execute("SELECT COUNT(*) FROM revokedsession").fetchone()[0]
        assert total_rows == 1

        # Replay of expired cookie over HTTP & WS is rejected
        expired_direct = mgr.sign_session(ttl_seconds=1)
        monkeypatch.setattr(auth_mod.time, "time", lambda: float(base_now + 20))
        with TestClient(fastapi_app) as client:
            client.cookies.set(ADMIN_SESSION_COOKIE, expired_direct)
            client.cookies.set(CSRF_COOKIE, "csrf-val")
            assert (
                client.post(
                    "/api/playlists",
                    json={"name": "Expired Replay"},
                    headers={CSRF_HEADER: "csrf-val", "Origin": "http://testserver"},
                ).status_code
                == 401
            )
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect("/api/ws/progress", headers={"Origin": "http://testserver"}):
                    pass
            assert exc_info.value.code == 1008
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()


@pytest.mark.asyncio
async def test_windows_junction_and_symlink_protection_everywhere(tmp_path: Path, monkeypatch):
    """NTFS junctions (Windows) and symlinks (POSIX/Windows) pointing outside authorized dirs are blocked."""
    media_root = tmp_path / "media"
    media_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()

    secret_wav = write_test_wav(outside_dir / "secret.wav", duration_sec=0.5)
    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", str(media_root))
    get_settings.cache_clear()

    provider = AuthorizedSourceProvider(max_local_bytes=1024 * 1024)
    cancel_ev = asyncio.Event()
    pause_ev = asyncio.Event()

    # Out-of-root direct paths always fail in both validate and open_authorized_audio_fd
    with pytest.raises(SecurityValidationError):
        validate_authorized_audio_path(str(secret_wav), [media_root])
    with pytest.raises(SecurityValidationError):
        open_authorized_audio_fd(secret_wav, [media_root])

    if os.name == "nt":
        import _winapi

        junc_dir = media_root / "ntfs_junction"
        _winapi.CreateJunction(str(outside_dir), str(junc_dir))
        try:
            assert is_symlink_or_junction(junc_dir) is True
            via_junction = junc_dir / "secret.wav"

            with pytest.raises(SecurityValidationError) as sec_err:
                validate_authorized_audio_path(str(via_junction), [media_root])
            assert "symlink" in str(sec_err.value).lower() or "junction" in str(sec_err.value).lower()

            with pytest.raises(SecurityValidationError):
                open_authorized_audio_fd(via_junction, [media_root])

            staged, acq_err = await provider.acquire(
                DownloadJob(id=701, provider="local_conversion", source_path=str(via_junction)),
                staging_dir,
                lambda *_: None,
                cancel_ev,
                pause_ev,
            )
            assert staged is None and acq_err is not None
            assert "symlink" in acq_err.lower() or "junction" in acq_err.lower()
        finally:
            os.rmdir(junc_dir)
    else:
        sym_dir = media_root / "posix_sym_dir"
        os.symlink(outside_dir, sym_dir)
        via_sym_dir = sym_dir / "secret.wav"
        with pytest.raises(SecurityValidationError):
            validate_authorized_audio_path(str(via_sym_dir), [media_root])
        with pytest.raises(SecurityValidationError):
            open_authorized_audio_fd(via_sym_dir, [media_root])
        staged, acq_err = await provider.acquire(
            DownloadJob(id=702, provider="local_conversion", source_path=str(via_sym_dir)),
            staging_dir,
            lambda *_: None,
            cancel_ev,
            pause_ev,
        )
        assert staged is None and acq_err is not None
        assert "symlink" in acq_err.lower()


def test_toctou_file_and_directory_swap_blocked_before_read(tmp_path: Path):
    """Replacing a validated file or swapping an ancestor dir before open is detected and blocked."""
    media_root = tmp_path / "media"
    sub_dir = media_root / "sub"
    sub_dir.mkdir(parents=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()

    target_wav = write_test_wav(sub_dir / "target.wav", duration_sec=0.5)
    replacement_wav = write_test_wav(media_root / "replacement.wav", freq=880.0, duration_sec=0.5)
    write_test_wav(outside_dir / "target.wav", freq=220.0, duration_sec=0.5)

    # 1. File inode swap between validation and safe open
    resolved_src, _ = validate_authorized_audio_path(str(target_wav), [media_root])
    st = os.lstat(resolved_src)
    expected_identity = (st.st_dev, st.st_ino)
    os.replace(replacement_wav, target_wav)

    dest = staging_dir / "staged.wav"
    cancel_ev = asyncio.Event()
    with pytest.raises(SecurityValidationError) as exc_swap:
        _copy_local_audio_safely(
            resolved_src,
            dest,
            max_bytes=1024 * 1024,
            cancel_event=cancel_ev,
            allowed_dirs=[media_root],
            expected_identity=expected_identity,
        )
    assert "toctou" in str(exc_swap.value).lower() or "substituído" in str(exc_swap.value).lower()
    assert not dest.exists()

    # 2. In-place non-audio overwrite keeping same file identity caught by post-copy magic-byte check
    resolved_after, _ = validate_authorized_audio_path(str(target_wav), [media_root])
    st_after = os.lstat(resolved_after)
    same_id = (st_after.st_dev, st_after.st_ino)
    target_wav.write_bytes(b"<!DOCTYPE html><html>swapped-in-place</html>")
    with pytest.raises(SecurityValidationError):
        _copy_local_audio_safely(
            resolved_after,
            dest,
            max_bytes=1024 * 1024,
            cancel_event=cancel_ev,
            allowed_dirs=[media_root],
            expected_identity=same_id,
        )
    assert not dest.exists()

    # 3. Directory swapped to NTFS junction (Windows) or symlink (POSIX) between validation and open
    os.unlink(target_wav)
    os.rmdir(sub_dir)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside_dir), str(sub_dir))
        try:
            with pytest.raises(SecurityValidationError):
                open_authorized_audio_fd(resolved_after, [media_root], expected_identity=same_id)
        finally:
            os.rmdir(sub_dir)
    else:
        os.symlink(outside_dir, sub_dir)
        with pytest.raises(SecurityValidationError):
            open_authorized_audio_fd(resolved_after, [media_root], expected_identity=same_id)


@pytest.mark.asyncio
async def test_ecc_security_and_distribution_edge_cases(tmp_path: Path, monkeypatch, admin_token: str):
    """Verify >4300-digit DoS cookie, Win 8.3 paths, intra-root swaps, ADS, output dir, streaming & restore."""
    import app.api.routes as api_routes

    db_file = tmp_path / "ecc_edge.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    init_db(eng)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("ALLOW_LAN", "true")
    get_settings.cache_clear()

    def _override_session():
        with Session(eng) as s:
            yield s

    fastapi_app.dependency_overrides[get_session] = _override_session

    media_root = tmp_path / "media_long_folder_name"
    sub_dir = media_root / "sub"
    other_dir = media_root / "other"
    sub_dir.mkdir(parents=True)
    other_dir.mkdir(parents=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    wav_sub = write_test_wav(sub_dir / "long track title.wav", duration_sec=0.5)
    wav_other = write_test_wav(other_dir / "long track title.wav", freq=660.0, duration_sec=0.5)
    wav_out = write_test_wav(outside_dir / "forbidden.wav", duration_sec=0.5)
    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", str(media_root))
    get_settings.cache_clear()

    try:
        # 1. >4300-digit exp_str DoS cookie & symmetric TTL upper bound rejected safely (no ValueError/500)
        mgr = get_token_manager()
        huge_cookie = ("9" * 5000) + ".nonce.sig"
        long_ttl_cookie = mgr.sign_session(ttl_seconds=SESSION_TTL_SECONDS + 3600)
        assert mgr.verify_session_cookie(huge_cookie) is False
        assert mgr.revoke_session_cookie(huge_cookie) is False
        assert mgr.verify_session_cookie(long_ttl_cookie) is False
        assert mgr.revoke_session_cookie(long_ttl_cookie) is False

        with TestClient(fastapi_app) as client:
            client.cookies.set(ADMIN_SESSION_COOKIE, huge_cookie)
            client.cookies.set(CSRF_COOKIE, "csrf")
            assert (
                client.post(
                    "/api/playlists",
                    json={"name": "DoS Check"},
                    headers={CSRF_HEADER: "csrf", "Origin": "http://testserver"},
                ).status_code
                == 401
            )
            with pytest.raises(WebSocketDisconnect) as ws_err:
                with client.websocket_connect("/api/ws/progress", headers={"Origin": "http://testserver"}):
                    pass
            assert ws_err.value.code == 1008

        # 2. Windows 8.3 short paths + NTFS ADS check + intra-root junction/symlink swap (expected_identity=None)
        if os.name == "nt":
            import _winapi
            import ctypes
            import ctypes.wintypes as wt

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetShortPathNameW.argtypes = [wt.LPCWSTR, wt.LPWSTR, wt.DWORD]
            k32.GetShortPathNameW.restype = wt.DWORD
            buf = ctypes.create_unicode_buffer(1024)
            n = k32.GetShortPathNameW(str(wav_sub), buf, 1024)
            assert n > 0
            short_path_str = buf.value[:n]
            safe_short, _ = validate_authorized_audio_path(short_path_str, [media_root])
            fd_short = open_authorized_audio_fd(Path(short_path_str), [media_root])
            os.close(fd_short)

            with pytest.raises(SecurityValidationError):
                validate_authorized_audio_path(str(media_root / "notes.txt:fake.wav"), [media_root])

            # Intra-root junction swap without expected_identity must still fail on GetFinalPathNameByHandleW
            swap_sub = media_root / "swap_sub"
            swap_sub.mkdir()
            swap_wav = write_test_wav(swap_sub / "long track title.wav", duration_sec=0.4)
            os.unlink(swap_wav)
            os.rmdir(swap_sub)
            _winapi.CreateJunction(str(other_dir), str(swap_sub))
            try:
                with pytest.raises(SecurityValidationError):
                    open_authorized_audio_fd(swap_wav, [media_root], expected_identity=None)
            finally:
                os.rmdir(swap_sub)
        else:
            swap_sub = media_root / "swap_sub"
            os.symlink(other_dir, swap_sub)
            with pytest.raises(SecurityValidationError):
                open_authorized_audio_fd(swap_sub / wav_other.name, [media_root], expected_identity=None)

        # 3. validate_authorized_output_dir blocks UNC, NUL, intermediate junction/symlink, and regular file
        regular_file = media_root / "not_a_dir.wav"
        regular_file.write_bytes(b"RIFF1234WAVEfmt ")
        with pytest.raises(SecurityValidationError):
            validate_authorized_output_dir(r"\\attacker\share\out", media_root, [media_root])
        with pytest.raises(SecurityValidationError):
            validate_authorized_output_dir(f"{media_root}/bad\x00dir", media_root, [media_root])
        with pytest.raises(SecurityValidationError):
            validate_authorized_output_dir(str(regular_file), media_root, [media_root])

        # 4. FD-backed stream_audio supports 200 & 206 Range requests, and batch analyze rejects out-of-root paths
        with Session(eng) as s:
            t_ok = UnifiedTrack(title="Stream OK", artist="QA", local_path=str(wav_sub))
            t_bad = UnifiedTrack(title="Batch Bad", artist="QA", local_path=str(wav_out))
            s.add_all([t_ok, t_bad])
            s.commit()
            s.refresh(t_ok)
            s.refresh(t_bad)
            ok_id = t_ok.id

        with TestClient(fastapi_app) as client:
            hdrs = {"X-Admin-Token": admin_token}
            full_res = client.get(f"/api/audio/stream/{ok_id}", headers=hdrs)
            assert full_res.status_code == 200
            assert "audio/wav" in full_res.headers.get("content-type", "")
            assert full_res.content[:4] == b"RIFF"

            part_res = client.get(f"/api/audio/stream/{ok_id}", headers={**hdrs, "Range": "bytes=0-15"})
            assert part_res.status_code == 206
            assert len(part_res.content) == 16
            assert part_res.headers.get("content-range", "").startswith("bytes 0-15/")

            # Restore pre-v5 backup runs init_db so revokedsession is recreated on v4 snapshots
            bk = BackupEngine(backup_dir=tmp_path / "backups", db_path=db_file)
            monkeypatch.setattr(api_routes, "backup_engine", bk)
            monkeypatch.setattr(api_routes, "engine", eng)
            conn_drop = sqlite3.connect(str(db_file))
            try:
                conn_drop.execute("DROP TABLE revokedsession")
                conn_drop.execute("DELETE FROM schema_migrations WHERE version >= 5")
                conn_drop.execute("PRAGMA user_version = 4")
                conn_drop.commit()
            finally:
                conn_drop.close()

            with Session(eng) as s:
                rec = bk.create_backup(s, label="pre-v5-sim")
                rec_id = rec.id
            init_db(eng)

            r_restore = client.post(f"/api/admin/backups/{rec_id}/restore", headers=hdrs)
            assert r_restore.status_code == 200 and r_restore.json()["restored"] is True
            conn_chk = sqlite3.connect(str(db_file))
            try:
                tbls = {r[0] for r in conn_chk.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            finally:
                conn_chk.close()
            assert "revokedsession" in tbls

        # Batch technical analysis with allowed_dirs rejects out-of-root track without crashing
        tech_stats = await TechnicalAnalysisEngine().analyze_library(
            session_factory=lambda: Session(eng),
            force=True,
            allowed_dirs=[media_root],
        )
        assert tech_stats["errors"] >= 1
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()
