"""Stage 3 operational resilience, concurrency, lifecycle, and integration test suite."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from app.api.v22_routes import source_registry
from app.config import get_settings
from app.core.auth import CSRF_HEADER
from app.core.database import get_session
from app.core.models import AudioProvenance, Playlist, PlaylistTrackLink, UnifiedTrack
from app.engines.playback import (
    CircuitState,
    PlaybackEngine,
    PlaybackErrorCategory,
    PlaybackEventType,
    PlaybackRecoveryManager,
    PlaybackSessionManager,
    PlaybackState,
    ProviderCircuitBreaker,
    SessionCloseReason,
    get_playback_engine,
)
from app.engines.playback.session import MAX_SESSION_ERRORS
from app.engines.playback_service import (
    PlaybackService,
    ResolvedSourceType,
    _ResolvedRemoteTarget,
    get_playback_service,
)
from app.sources.playback_capabilities import RangeSupport
from main import fastapi_app
from tests.conftest import write_test_wav


@pytest.fixture
def stage3_env(tmp_path: Path, monkeypatch):
    """Provide isolated DB, media dir, and clean PlaybackService/PlaybackEngine singletons."""
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", str(media_dir))
    get_settings.cache_clear()

    db_file = tmp_path / "playback_stage3.db"
    db_eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(db_eng)

    svc = PlaybackService()
    svc.capabilities_registry.source_registry = source_registry
    pb_engine = PlaybackEngine(
        playback_service=svc,
        recovery_manager=PlaybackRecoveryManager(base_backoff_seconds=0.01, max_backoff_seconds=0.05),
    )

    fastapi_app.dependency_overrides[get_session] = lambda: Session(db_eng)
    import app.engines.playback.engine as pb_eng_mod
    import app.engines.playback_service as pb_svc_mod

    orig_svc = pb_svc_mod._DEFAULT_PLAYBACK_SERVICE
    orig_eng = pb_eng_mod._DEFAULT_PLAYBACK_ENGINE
    pb_svc_mod._DEFAULT_PLAYBACK_SERVICE = svc
    pb_eng_mod._DEFAULT_PLAYBACK_ENGINE = pb_engine

    try:
        yield db_eng, media_dir, svc, pb_engine
    finally:
        pb_engine.shutdown()
        pb_svc_mod._DEFAULT_PLAYBACK_SERVICE = orig_svc
        pb_eng_mod._DEFAULT_PLAYBACK_ENGINE = orig_eng
        fastapi_app.dependency_overrides.clear()
        db_eng.dispose()
        get_settings.cache_clear()


# ============ 1. Singleton & End-to-End Engine/Route Integration ============


def test_singleton_wiring_and_end_to_end_route_orchestration(stage3_env, admin_token: str):
    """Verifies shared singletons and full API orchestration across queue, play, played, stop, and diagnostics."""
    db_eng, media_dir, svc, pb_engine = stage3_env
    assert get_playback_service() is svc
    assert get_playback_engine() is pb_engine
    assert pb_engine.playback_service is svc
    assert pb_engine.circuit_breaker is svc.circuit_breaker
    assert svc.capabilities_registry.source_registry is source_registry

    wav_1 = write_test_wav(media_dir / "s1.wav")
    wav_2 = write_test_wav(media_dir / "s2.wav")

    with Session(db_eng, expire_on_commit=False) as s:
        t1 = UnifiedTrack(title="One", artist="A", local_path=str(wav_1), duration_ms=100_000)
        t2 = UnifiedTrack(title="Two", artist="B", local_path=str(wav_2), duration_ms=100_000)
        pl = Playlist(name="Queue Source")
        s.add_all([t1, t2, pl])
        s.commit()
        s.add(PlaylistTrackLink(playlist_id=pl.id, track_id=t1.id, position=0))
        s.add(PlaylistTrackLink(playlist_id=pl.id, track_id=t2.id, position=1))
        s.commit()

    with TestClient(fastapi_app) as client:
        login = client.post("/api/auth/session", json={"token": admin_token}, headers={"Origin": "http://testserver"})
        assert login.status_code == 200
        hdrs = {CSRF_HEADER: login.json()["csrf_token"], "Origin": "http://testserver"}

        # Queue operations go cleanly through PlaybackEngine
        r_add = client.post("/api/playback/queue/items", json={"action": "add", "track_ids": [t1.id]}, headers=hdrs)
        assert r_add.status_code == 200
        r_pn = client.post(
            "/api/playback/queue/items", json={"action": "play_next", "track_ids": [t2.id]}, headers=hdrs
        )
        assert r_pn.status_code == 200
        assert [it["track_id"] for it in r_pn.json()["items"]] == [t2.id, t1.id]

        # play_now on non-existent track fails before mutating queue
        r_missing = client.post(
            "/api/playback/queue/items",
            json={"action": "play_now", "track_ids": [999999]},
            headers=hdrs,
        )
        assert r_missing.status_code == 404

        # play_now starts engine session & syncs queue
        r_now = client.post(
            "/api/playback/queue/items",
            json={"action": "play_now", "track_ids": [t1.id]},
            headers=hdrs,
        )
        assert r_now.status_code == 200
        sid = r_now.json()["playback"]["session"]["session_id"]
        assert client.get("/api/playback/state").json()["active_session"]["session_id"] == sid

        # /tracks/{id}/played links to active session and marks history_recorded
        r_played = client.post(
            f"/api/playback/tracks/{t1.id}/played",
            json={"session_id": sid, "played_seconds": 80.0, "completed": True},
            headers=hdrs,
        )
        assert r_played.status_code == 200
        assert r_played.json()["recorded"] is True
        sess_after = client.get(f"/api/playback/sessions/{sid}").json()["session"]
        assert sess_after["history_recorded"] is True

        # Remove item from queue cleanly via engine
        first_item_id = r_now.json()["queue"]["items"][0]["item_id"]
        r_del = client.delete(f"/api/playback/queue/items/{first_item_id}", headers=hdrs)
        assert r_del.status_code == 200

        r_clear = client.post("/api/playback/queue/control", json={"action": "clear"}, headers=hdrs)
        assert r_clear.status_code == 200
        assert r_clear.json()["total_items"] == 0

        r_diag = client.get("/api/playback/diagnostics")
        assert r_diag.status_code == 200
        diag = r_diag.json()
        assert diag["architecture_mode"] == "single_process_in_memory"
        assert diag["metrics"]["counters"]["play_requests"] >= 1
        assert diag["metrics"]["counters"]["history_events_recorded"] >= 1

    # Upon exiting TestClient lifespan context, shutdown closed the active session and reset state to IDLE
    assert pb_engine._shutdown_count >= 1
    assert pb_engine.get_state_snapshot("local_owner")["state"] == "idle"
    assert pb_engine.session_manager.counts()["active_sessions"] == 0


# ============ 2. Same-Actor Concurrency & Race Conditions ============


@pytest.mark.asyncio
async def test_same_actor_idempotent_race_stop_and_cancellation(stage3_env):
    """Covers concurrent duplicate play requests, recovery interrupted by stop, and resolve cancellation."""
    db_eng, media_dir, _svc, pb_engine = stage3_env
    wav_a = write_test_wav(media_dir / "conc_a.wav")
    wav_b = write_test_wav(media_dir / "conc_b.wav")

    with Session(db_eng, expire_on_commit=False) as s:
        t_a = UnifiedTrack(title="Conc A", artist="A", local_path=str(wav_a))
        t_b = UnifiedTrack(title="Conc B", artist="B", local_path=str(wav_b))
        s.add_all([t_a, t_b])
        s.commit()

        # Concurrent requests with identical idempotency_key -> strictly 1 created, 1 deduplicated
        res_1, res_2 = await asyncio.gather(
            pb_engine.request_play(s, actor="conc_actor", track_id=t_a.id, idempotency_key="dup-key-1"),
            pb_engine.request_play(s, actor="conc_actor", track_id=t_a.id, idempotency_key="dup-key-1"),
        )
        assert {res_1["deduplicated"], res_2["deduplicated"]} == {False, True}
        assert res_1["session"]["session_id"] == res_2["session"]["session_id"]

        sid_a = res_1["session"]["session_id"]

        # handle_failure sleeping in retry_same interrupted by stop() -> cancels sleep & returns superseded cleanly
        sleep_started = asyncio.Event()

        async def _cancellable_sleep(_sec: float) -> None:
            sleep_started.set()
            await asyncio.sleep(10.0)

        rec_task = asyncio.create_task(
            pb_engine.handle_failure(
                s,
                actor="conc_actor",
                session_id=sid_a,
                status_code=503,
                sleep_fn=_cancellable_sleep,
            )
        )
        await sleep_started.wait()
        stop_res = pb_engine.stop(actor="conc_actor", session_id=sid_a)
        assert stop_res["stopped"] is True
        assert stop_res["state"] == "idle"

        rec_out = await asyncio.wait_for(rec_task, timeout=1.0)
        assert rec_out["recovered"] is False
        assert rec_out["superseded"] is True
        assert rec_out["action"] == "superseded"
        assert pb_engine.get_state_snapshot("conc_actor")["state"] == "idle"

        # External task cancellation while resolving must reset state machine cleanly to IDLE (not stuck RESOLVING)
        resolve_started = asyncio.Event()

        async def _blocking_resolve(_tid: int, _gen: int) -> None:
            resolve_started.set()
            await asyncio.sleep(10.0)

        cancel_task = asyncio.create_task(
            pb_engine.request_play(s, actor="cancel_actor", track_id=t_b.id, resolve_hook=_blocking_resolve)
        )
        await resolve_started.wait()
        cancel_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancel_task

        snap_cancel = pb_engine.get_state_snapshot("cancel_actor")
        assert snap_cancel["state"] == PlaybackState.IDLE.value
        assert snap_cancel["active_session"] is None

        # stop() racing with slow request_play leaves consistent IDLE state
        slow_started = asyncio.Event()
        slow_release = asyncio.Event()

        async def _slow_resolve(_tid: int, _gen: int) -> None:
            slow_started.set()
            await slow_release.wait()

        play_task = asyncio.create_task(
            pb_engine.request_play(s, actor="stop_race", track_id=t_a.id, resolve_hook=_slow_resolve)
        )
        await slow_started.wait()
        stop_race = pb_engine.stop(actor="stop_race")
        assert stop_race["stopped"] is True
        slow_release.set()
        try:
            play_out = await play_task
            assert play_out["superseded"] is True
        except asyncio.CancelledError:
            pass
        assert pb_engine.get_state_snapshot("stop_race")["state"] == PlaybackState.IDLE.value


# ============ 3. Multi-Actor Isolation & Cross-Actor Security ============


def test_multi_actor_isolation_played_ownership_and_diagnostics_privacy(stage3_env, admin_token: str):
    """Ensures actor B cannot inspect diagnostics events or forge /played for actor A's active session."""
    db_eng, media_dir, _svc, _pb_engine = stage3_env
    wav_a = write_test_wav(media_dir / "actor_a.wav")
    wav_b = write_test_wav(media_dir / "actor_b.wav")

    with Session(db_eng, expire_on_commit=False) as s:
        t1 = UnifiedTrack(title="Alpha Song", artist="Alpha", local_path=str(wav_a), duration_ms=120_000)
        t2 = UnifiedTrack(title="Beta Song", artist="Beta", local_path=str(wav_b), duration_ms=120_000)
        s.add_all([t1, t2])
        s.commit()

    with TestClient(fastapi_app) as client_a, TestClient(fastapi_app) as client_b:
        la = client_a.post("/api/auth/session", json={"token": admin_token}, headers={"Origin": "http://testserver"})
        lb = client_b.post("/api/auth/session", json={"token": admin_token}, headers={"Origin": "http://testserver"})
        hdrs_a = {CSRF_HEADER: la.json()["csrf_token"], "Origin": "http://testserver"}
        hdrs_b = {CSRF_HEADER: lb.json()["csrf_token"], "Origin": "http://testserver"}

        play_a = client_a.post("/api/playback/play", json={"track_id": t1.id}, headers=hdrs_a).json()
        play_b = client_b.post("/api/playback/play", json={"track_id": t2.id}, headers=hdrs_b).json()
        sid_a = play_a["session"]["session_id"]
        sid_b = play_b["session"]["session_id"]
        assert sid_a != sid_b

        # Actor B attempting to record /played using Actor A's session_id is blocked (403)
        r_hijack = client_b.post(
            f"/api/playback/tracks/{t1.id}/played",
            json={"session_id": sid_a, "completed": True},
            headers=hdrs_b,
        )
        assert r_hijack.status_code == 403

        # Wrong track_id for own session_id -> 409 Conflict
        r_mismatch = client_a.post(
            f"/api/playback/tracks/{t2.id}/played",
            json={"session_id": sid_a, "completed": True},
            headers=hdrs_a,
        )
        assert r_mismatch.status_code == 409

        # Diagnostics for actor B never leak actor A's session_id
        diag_b = client_b.get("/api/playback/diagnostics").json()
        assert diag_b["actor_state"]["active_session"]["session_id"] == sid_b
        assert all(ev.get("session_id") != sid_a for ev in diag_b["recent_events"])

        # Stop actor A's session, then stale /played against closed sid_a is ignored
        assert client_a.post("/api/playback/stop", headers=hdrs_a).status_code == 200
        r_late = client_a.post(
            f"/api/playback/tracks/{t1.id}/played",
            json={"session_id": sid_a, "completed": True},
            headers=hdrs_a,
        )
        assert r_late.status_code == 200
        assert r_late.json()["stale"] is True
        assert r_late.json()["recorded"] is False

        # Oversized path IDs rejected cleanly with 422
        too_long = "x" * 65
        assert client_a.get(f"/api/playback/sessions/{too_long}").status_code == 422
        assert client_a.delete(f"/api/playback/queue/items/{too_long}", headers=hdrs_a).status_code == 422


# ============ 4. Circuit Breaker Half-Open Probe, Isolation & Mid-Stream Failure ============


@pytest.mark.asyncio
async def test_circuit_breaker_single_half_open_probe_provider_isolation_and_midstream_failure(stage3_env):
    """Tests HALF_OPEN single-probe exclusivity, provider isolation, and mid-stream error recording."""
    db_eng, media_dir, svc, pb_engine = stage3_env
    now = [500.0]
    cb = ProviderCircuitBreaker(failure_threshold=2, cooldown_seconds=10.0, clock=lambda: now[0])

    cb.record_failure("ia_prov", PlaybackErrorCategory.TIMEOUT)
    cb.record_failure("ia_prov", PlaybackErrorCategory.HTTP_5XX)
    assert cb.is_open("ia_prov") is True

    # Advance past cooldown -> only ONE probe permitted concurrently
    now[0] += 11.0
    assert cb.try_acquire_probe("ia_prov") is True
    assert cb.is_open("ia_prov") is True
    assert cb.try_acquire_probe("ia_prov") is False

    # Failed probe reopens circuit; after another cooldown, successful probe closes it
    cb.record_failure("ia_prov", PlaybackErrorCategory.TIMEOUT)
    assert cb.get_stats("ia_prov")["state"] == CircuitState.OPEN.value
    now[0] += 11.0
    assert cb.try_acquire_probe("ia_prov") is True
    cb.record_success("ia_prov", latency_ms=25.0)
    assert cb.get_stats("ia_prov")["state"] == CircuitState.CLOSED.value
    assert cb.is_open("ia_prov") is False

    # Provider isolation in source selection: open internet_archive circuit keeps wikimedia + local unaffected
    wav_ok = write_test_wav(media_dir / "ok.wav")
    with Session(db_eng, expire_on_commit=False) as s:
        t_fallback = UnifiedTrack(title="Fallback Isolation", artist="Artist")
        t_local = UnifiedTrack(title="Local Always Safe", artist="Artist", local_path=str(wav_ok))
        s.add_all([t_fallback, t_local])
        s.commit()
        s.add(
            AudioProvenance(
                track_id=t_fallback.id,
                provider="internet_archive",
                source_url="https://archive.org/download/set/one.flac",
                original_codec="flac",
            )
        )
        s.add(
            AudioProvenance(
                track_id=t_fallback.id,
                provider="wikimedia_commons",
                source_url="https://upload.wikimedia.org/wikipedia/commons/a/a9/Alt.ogg",
                original_codec="ogg",
            )
        )
        s.commit()

        for _ in range(3):
            pb_engine.circuit_breaker.record_failure("internet_archive", PlaybackErrorCategory.HTTP_5XX)
        assert pb_engine.circuit_breaker.is_open("internet_archive") is True
        dec_fb = pb_engine.source_manager.select_sources(s, t_fallback)
        assert dec_fb.selected_provider_id == "wikimedia_commons"
        dec_local = pb_engine.source_manager.select_sources(s, t_local)
        assert dec_local.selected_provider_id == "local_file"

    # Mid-stream read error closes upstream resources and increments circuit breaker failure
    closed_flag = False

    class _FailingMidStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"ID3\x04\x00" + (b"A" * 65536)
            raise httpx.ReadTimeout("mid-stream stall")

        async def aclose(self) -> None:
            nonlocal closed_flag
            closed_flag = True

    class _MidFailTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"Content-Type": "audio/mpeg"}, stream=_FailingMidStream())

    class _AliveRequest:
        headers: dict[str, str] = {}

        async def is_disconnected(self) -> bool:
            return False

    target = _ResolvedRemoteTarget(
        source_id="deezer_1",
        provider_id="deezer",
        upstream_url="https://cdns-preview-e.dzcdn.net/stream/midfail.mp3",
        allowed_hosts={"cdns-preview-e.dzcdn.net"},
        source_type=ResolvedSourceType.AUTHORIZED_PREVIEW,
        range_support=RangeSupport.SUPPORTED,
    )
    resp = await svc.stream_remote_target(target, _AliveRequest(), transport=_MidFailTransport())  # type: ignore[arg-type]
    chunks: list[bytes] = []
    async for chunk in resp.body_iterator:
        chunks.append(chunk)
    assert len(chunks) == 1
    assert closed_flag is True
    assert svc.circuit_breaker.get_stats("deezer")["total_failures"] >= 1


# ============ 5. Memory Boundedness, TTL Cleanup & Lifecycle Shutdown ============


def test_session_and_actor_memory_bounds_ttl_cleanup_and_reusable_shutdown():
    """Proves closed session eviction leak is fixed, errors capped, actors bounded, and shutdown resets state."""
    mgr = PlaybackSessionManager(max_history=30, max_sessions=50)
    last_sid = ""
    for idx in range(260):
        sess, _prev = mgr.create_session(actor="heavy_actor", track_id=idx + 1, generation=idx + 1)
        last_sid = sess.session_id

    counts = mgr.counts()
    assert counts["total_sessions"] <= 50
    assert counts["active_sessions"] == 1
    assert counts["closed_sessions"] <= 30

    # Cap per-session errors to MAX_SESSION_ERRORS
    for idx in range(MAX_SESSION_ERRORS + 20):
        mgr.record_error(last_sid, category=PlaybackErrorCategory.TIMEOUT, message=f"err-{idx}")
    capped = mgr.get_session(last_sid)
    assert capped is not None
    assert len(capped.errors) == MAX_SESSION_ERRORS

    # TTL cleanup expires idle active sessions and purges aged closed sessions
    old_now = datetime.now(UTC) + timedelta(seconds=7200)
    cleanup_stats = mgr.cleanup_expired_sessions(idle_ttl_seconds=60.0, closed_ttl_seconds=120.0, now=old_now)
    assert cleanup_stats["expired_active"] == 1
    assert cleanup_stats["purged_closed"] >= 1
    assert mgr.counts()["active_sessions"] == 0

    # PlaybackEngine actor cap evicts idle actors without dropping active actors
    svc = PlaybackService()
    bounded_engine = PlaybackEngine(playback_service=svc, max_actors=8)
    for i in range(25):
        bounded_engine.get_queue(f"ephemeral_{i}").add([i + 1])
    assert len(bounded_engine._contexts) <= 8

    # cleanup_inactive & shutdown leave engine reusable
    bounded_engine.cleanup_inactive(idle_ttl_seconds=0.0, closed_session_ttl_seconds=0.0)
    assert len(bounded_engine._contexts) == 0
    shutdown_summary = bounded_engine.shutdown(reason=SessionCloseReason.USER_STOPPED)
    assert shutdown_summary["shutdown"] is True


# ============ 6. Secret-Free Diagnostics & Event Sanitization ============


def test_diagnostics_and_event_bus_never_expose_secrets(stage3_env, caplog):
    """Validates recursive secret/URL redaction across events, logs, and /api/playback/diagnostics."""
    _db_eng, _media_dir, _svc, pb_engine = stage3_env
    caplog.set_level(logging.INFO)

    pb_engine.events.emit(
        PlaybackEventType.PLAYBACK_REQUESTED,
        payload={
            "actor": "local_owner",
            "api_key": "SUPER_SECRET_KEY",
            "nested": {"stream_url": "https://cdn.dzcdn.net/a.mp3?token=QUERY_SECRET_TOKEN"},
        },
    )

    with TestClient(fastapi_app) as client:
        resp = client.get("/api/playback/diagnostics")
        assert resp.status_code == 200
        text = resp.text
        assert "SUPER_SECRET_KEY" not in text
        assert "QUERY_SECRET_TOKEN" not in text
        assert "[REDACTED]" in text
        data = resp.json()
        assert "persistence_boundary" in data
        assert "transient_in_memory" in data["persistence_boundary"]
        assert "persisted_sqlite" in data["persistence_boundary"]

    assert "SUPER_SECRET_KEY" not in caplog.text
    assert "QUERY_SECRET_TOKEN" not in caplog.text
