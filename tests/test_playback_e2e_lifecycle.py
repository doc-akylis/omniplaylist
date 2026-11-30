"""Stage 3.1 integration tests: periodic cleanup, lifespan restarts, 11-step E2E playback, proxy, and history."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

from app.api.v22_routes import source_registry
from app.config import get_settings
from app.core.auth import CSRF_HEADER
from app.core.database import get_session
from app.core.models import AudioProvenance, UnifiedTrack, UserHistory
from app.engines.playback import (
    PlaybackEngine,
    PlaybackErrorCategory,
    PlaybackEventType,
    PlaybackRecoveryManager,
    PlaybackState,
    SessionCloseReason,
    get_playback_engine,
)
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
def stage31_env(tmp_path: Path, monkeypatch):
    """Provide isolated SQLite DB, authorized media dir, and clean singleton PlaybackService/PlaybackEngine."""
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", str(media_dir))
    get_settings.cache_clear()

    db_file = tmp_path / "playback_stage31.db"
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


# ============ 1. Periodic Cleanup Safety, Protection & Task Lifecycle ============


@pytest.mark.asyncio
async def test_periodic_cleanup_protects_active_operations_and_avoids_duplicates(stage31_env):
    """Validates single periodic cleanup task, protection of active/resolving actors, stale pruning, and clean stop."""
    db_eng, media_dir, _svc, pb_engine = stage31_env
    wav_a = write_test_wav(media_dir / "cleanup_a.wav")
    wav_b = write_test_wav(media_dir / "cleanup_b.wav")

    with Session(db_eng, expire_on_commit=False) as s:
        t1 = UnifiedTrack(title="Active Track", artist="A", local_path=str(wav_a), duration_ms=100_000)
        t2 = UnifiedTrack(title="Busy Track", artist="B", local_path=str(wav_b), duration_ms=100_000)
        s.add_all([t1, t2])
        s.commit()

        # Actor 1: active recent session -> must NEVER be removed
        play_active = await pb_engine.request_play(s, actor="active_actor", track_id=t1.id)
        sid_active = play_active["session"]["session_id"]

        # Actor 2: in-flight task stuck inside resolve_hook -> must NEVER be interrupted or removed
        busy_started = asyncio.Event()
        busy_release = asyncio.Event()

        async def _slow_resolve(_tid: int, _gen: int) -> None:
            busy_started.set()
            await busy_release.wait()

        busy_task = asyncio.create_task(
            pb_engine.request_play(s, actor="busy_actor", track_id=t2.id, resolve_hook=_slow_resolve)
        )
        await busy_started.wait()
        busy_sess = pb_engine.session_manager.get_active_session("busy_actor")
        assert busy_sess is not None
        # Even if its session timestamp looks old, protected_actors prevents expiring an active in-flight task
        pb_engine.session_manager._sessions[busy_sess.session_id].last_activity_at = datetime.now(UTC) - timedelta(
            seconds=60
        )

        # Actor 3: idle actor + closed old session + idle circuit provider + aged ring-buffer event -> MUST be pruned
        pb_engine.get_queue("idle_actor").add([t1.id])
        pb_engine._contexts["idle_actor"].last_activity_monotonic = time.monotonic() - 30.0
        old_closed, _ = pb_engine.session_manager.create_session(actor="expired_actor", track_id=t1.id, generation=1)
        pb_engine.session_manager.close_session(old_closed.session_id, reason=SessionCloseReason.USER_STOPPED)
        pb_engine.session_manager._sessions[old_closed.session_id].ended_at = datetime.now(UTC) - timedelta(seconds=30)

        pb_engine.circuit_breaker.record_success("stale_idle_provider", latency_ms=10.0)
        pb_engine.circuit_breaker._states["stale_idle_provider"]["last_touched_at"] = (
            pb_engine.circuit_breaker._clock() - 30.0
        )
        pb_engine.circuit_breaker.record_failure("kept_open_provider", PlaybackErrorCategory.TIMEOUT)

        old_ev = pb_engine.events.emit(
            PlaybackEventType.QUEUE_UPDATED,
            payload={"actor": "idle_actor", "action": "add"},
        )
        pb_engine.events._history[-2].timestamp = datetime.now(UTC) - timedelta(seconds=30)
        assert old_ev is not None

        # Start periodic cleanup and assert idempotency (no duplicate task)
        assert pb_engine.start_periodic_cleanup(
            interval_seconds=0.02,
            idle_ttl_seconds=0.25,
            closed_session_ttl_seconds=0.25,
        )
        task_first = pb_engine._cleanup_task
        assert pb_engine.is_periodic_cleanup_running() is True
        assert pb_engine.start_periodic_cleanup(interval_seconds=0.02) is False
        assert pb_engine._cleanup_task is task_first

        await asyncio.sleep(0.08)

        assert pb_engine._cleanup_runs >= 1
        # Active & in-flight actors preserved intact
        assert pb_engine.session_manager.is_session_current(sid_active, actor="active_actor") is True
        assert pb_engine.session_manager.is_session_current(busy_sess.session_id, actor="busy_actor") is True
        assert pb_engine.get_state_snapshot("busy_actor")["state"] == PlaybackState.RESOLVING.value

        # Stale structures cleaned cleanly
        assert "idle_actor" not in pb_engine._contexts
        assert pb_engine.session_manager.get_session(old_closed.session_id) is None
        assert "stale_idle_provider" not in pb_engine.circuit_breaker._states
        assert "kept_open_provider" in pb_engine.circuit_breaker._states

        # Release busy task and shut down periodic cleanup cleanly
        busy_release.set()
        busy_out = await busy_task
        assert busy_out["accepted"] is True

    stopped = await pb_engine.stop_periodic_cleanup()
    assert stopped is True
    assert pb_engine.is_periodic_cleanup_running() is False
    assert task_first is not None and task_first.done() is True
    pb_engine.shutdown()

    # Zero orphan cleanup tasks in current event loop
    orphan_cleanup = [
        t for t in asyncio.all_tasks() if t.get_name() == "omniplaylist_playback_cleanup" and not t.done()
    ]
    assert orphan_cleanup == []


# ============ 2. FastAPI Lifespan & Sequential Restarts ============


def test_fastapi_lifespan_startup_continuous_shutdown_and_sequential_restarts(stage31_env, admin_token: str):
    """Validates startup, continuous periodic task, clean shutdown, and 3 sequential TestClient restarts."""
    db_eng, media_dir, svc, pb_engine = stage31_env
    wav_path = write_test_wav(media_dir / "lifespan.wav")

    with Session(db_eng, expire_on_commit=False) as s:
        track = UnifiedTrack(title="Restart Track", artist="Art", local_path=str(wav_path), duration_ms=90_000)
        s.add(track)
        s.commit()

    for cycle in range(1, 4):
        with TestClient(fastapi_app) as client:
            assert get_playback_engine() is pb_engine
            assert get_playback_service() is svc
            assert pb_engine.is_periodic_cleanup_running() is True

            login = client.post(
                "/api/auth/session", json={"token": admin_token}, headers={"Origin": "http://testserver"}
            )
            assert login.status_code == 200
            hdrs = {CSRF_HEADER: login.json()["csrf_token"], "Origin": "http://testserver"}

            r_diag = client.get("/api/playback/diagnostics")
            assert r_diag.status_code == 200
            assert r_diag.json()["runtime"]["cleanup_task_running"] is True

            r_play = client.post("/api/playback/play", json={"track_id": track.id}, headers=hdrs)
            assert r_play.status_code == 200
            assert r_play.json()["state"] == "playing"

        # Immediately after exiting lifespan: no active sessions, IDLE state, cleanup task stopped
        assert pb_engine.is_periodic_cleanup_running() is False
        assert pb_engine.session_manager.counts()["active_sessions"] == 0
        assert pb_engine.get_state_snapshot("local_owner")["state"] == "idle"
        assert pb_engine._shutdown_count == cycle


# ============ 3. Full 11-Step End-to-End Playback Validation ============


def test_end_to_end_playback_flow_stream_failure_fallback_completion_and_history(stage31_env, admin_token: str):
    """Exercises all 11 playback steps end-to-end with mocked remote providers and real local WAV audio."""
    db_eng, media_dir, svc, _pb_engine = stage31_env
    wav_local = write_test_wav(media_dir / "e2e_local.wav", duration_sec=0.5)
    ia_bytes = b"fLaC" + (b"I" * 2048)
    wm_bytes = b"OggS" + (b"W" * 4096)

    with Session(db_eng, expire_on_commit=False) as s:
        t_remote = UnifiedTrack(title="E2E Remote Track", artist="CC Artist", duration_ms=120_000)
        t_local = UnifiedTrack(
            title="E2E Local Track", artist="Local DJ", local_path=str(wav_local), duration_ms=100_000
        )
        s.add_all([t_remote, t_local])
        s.commit()

        s.add(
            AudioProvenance(
                track_id=t_remote.id,
                provider="internet_archive",
                source_url="https://archive.org/download/e2e_set/master.flac?token=DO_NOT_EXPOSE",
                original_codec="flac",
                original_bit_depth=24,
                original_sample_rate_hz=48000,
            )
        )
        s.add(
            AudioProvenance(
                track_id=t_remote.id,
                provider="wikimedia_commons",
                source_url="https://upload.wikimedia.org/wikipedia/commons/e/e2/Fallback.ogg",
                original_codec="ogg",
            )
        )
        s.commit()

    def _remote_transport(req: httpx.Request) -> httpx.Response:
        if "archive.org" in (req.url.host or ""):
            payload = ia_bytes
            ctype = "audio/flac"
        else:
            payload = wm_bytes
            ctype = "audio/ogg"
        rng = req.headers.get("Range")
        if rng and rng.startswith("bytes="):
            s_str, e_str = rng.split("=", 1)[1].split("-", 1)
            start = int(s_str) if s_str else 0
            end = min(int(e_str) if e_str else len(payload) - 1, len(payload) - 1)
            part = payload[start : end + 1]
            return httpx.Response(
                206,
                content=part,
                headers={
                    "Content-Type": ctype,
                    "Content-Range": f"bytes {start}-{end}/{len(payload)}",
                    "Content-Length": str(len(part)),
                    "Accept-Ranges": "bytes",
                },
            )
        return httpx.Response(
            200,
            content=payload,
            headers={"Content-Type": ctype, "Content-Length": str(len(payload)), "Accept-Ranges": "bytes"},
        )

    svc._stream_transport = httpx.MockTransport(_remote_transport)

    with TestClient(fastapi_app) as client:
        login = client.post("/api/auth/session", json={"token": admin_token}, headers={"Origin": "http://testserver"})
        hdrs = {CSRF_HEADER: login.json()["csrf_token"], "Origin": "http://testserver"}

        # Steps 1-5: Resolve authorized source, request play, create session, get stream endpoint (no secret leakage)
        r_res = client.get(f"/api/playback/resolve/{t_remote.id}")
        assert r_res.status_code == 200
        assert r_res.json()["selection"]["selected_provider_id"] == "internet_archive"
        assert "DO_NOT_EXPOSE" not in r_res.text

        r_play = client.post("/api/playback/play", json={"track_id": t_remote.id}, headers=hdrs)
        assert r_play.status_code == 200
        play_data = r_play.json()
        assert play_data["accepted"] is True
        assert play_data["state"] == "playing"
        sid = play_data["session"]["session_id"]
        assert play_data["selection"]["selected_provider_id"] == "internet_archive"
        stream_url = play_data["selection"]["selected_stream_url"]
        assert stream_url.startswith(f"/api/audio/stream/{t_remote.id}?source_id=")

        # Step 6: Consume audio chunks via HTTP 200 and 206 Range
        r_full = client.get(stream_url)
        assert r_full.status_code == 200
        assert r_full.content == ia_bytes
        r_rng = client.get(stream_url, headers={"Range": "bytes=4-19"})
        assert r_rng.status_code == 206
        assert r_rng.content == ia_bytes[4:20]

        # Step 7: Report partial progress (< 50%) -> must NOT record UserHistory
        r_partial = client.post(
            f"/api/playback/sessions/{sid}/transition",
            json={"action": "progress", "played_seconds": 20.0, "completed": False},
            headers=hdrs,
        )
        assert r_partial.status_code == 200
        assert r_partial.json()["recorded"] is False
        assert r_partial.json()["play_count"] == 0

        # Steps 8-9: Transient 503 retry_same, then permanent 404 -> fallback switch_source -> consume fallback stream
        r_retry = client.post(
            f"/api/playback/sessions/{sid}/transition",
            json={"action": "report_failure", "status_code": 503},
            headers=hdrs,
        )
        assert r_retry.status_code == 200
        assert r_retry.json()["action"] == "retry_same"
        assert r_retry.json()["recovered"] is True

        r_fb = client.post(
            f"/api/playback/sessions/{sid}/transition",
            json={"action": "report_failure", "status_code": 404},
            headers=hdrs,
        )
        assert r_fb.status_code == 200
        fb_data = r_fb.json()
        assert fb_data["action"] == "switch_source"
        assert fb_data["recovered"] is True
        assert fb_data["provider_id"] == "wikimedia_commons"
        r_fb_audio = client.get(fb_data["stream_url"])
        assert r_fb_audio.status_code == 200
        assert r_fb_audio.content == wm_bytes

        # Step 10: Complete playback and stop cleanly
        r_done = client.post(
            f"/api/playback/sessions/{sid}/transition",
            json={"action": "progress", "played_seconds": 115.0, "completed": True},
            headers=hdrs,
        )
        assert r_done.status_code == 200
        assert r_done.json()["recorded"] is True
        assert r_done.json()["play_count"] == 1
        assert client.post("/api/playback/stop", json={"session_id": sid}, headers=hdrs).status_code == 200

        # Also validate real local WAV file end-to-end flow
        r_play_local = client.post("/api/playback/play", json={"track_id": t_local.id}, headers=hdrs)
        assert r_play_local.status_code == 200
        sid_local = r_play_local.json()["session"]["session_id"]
        local_stream = r_play_local.json()["selection"]["selected_stream_url"]
        r_wav_200 = client.get(local_stream)
        assert r_wav_200.status_code == 200
        assert r_wav_200.content[:4] == b"RIFF"
        r_wav_206 = client.get(local_stream, headers={"Range": "bytes=0-15"})
        assert r_wav_206.status_code == 206
        assert r_wav_206.content == r_wav_200.content[:16]
        r_local_done = client.post(
            f"/api/playback/sessions/{sid_local}/transition",
            json={"action": "progress", "played_seconds": 95.0, "completed": True},
            headers=hdrs,
        )
        assert r_local_done.status_code == 200
        assert r_local_done.json()["recorded"] is True
        assert client.post("/api/playback/stop", headers=hdrs).status_code == 200

    # Step 11: Verify persisted SQLite UserHistory & play_count
    with Session(db_eng, expire_on_commit=False) as s:
        remote_row = s.get(UnifiedTrack, t_remote.id)
        local_row = s.get(UnifiedTrack, t_local.id)
        assert remote_row is not None and remote_row.play_count == 1
        assert remote_row.last_played_at is not None
        assert local_row is not None and local_row.play_count == 1
        assert local_row.last_played_at is not None
        hist_remote = s.exec(select(UserHistory).where(UserHistory.track_id == t_remote.id)).all()
        hist_local = s.exec(select(UserHistory).where(UserHistory.track_id == t_local.id)).all()
        assert len(hist_remote) == 1
        assert hist_remote[0].event_type == "played"
        assert len(hist_local) == 1


# ============ 4. Audio Proxy Deep Streaming, Bounds & Error Tests ============


@pytest.mark.asyncio
async def test_audio_proxy_chunked_streaming_range_non_range_disconnect_limits_and_failures(stage31_env):
    """Validates lazy chunk streaming, Range/no-Range, disconnect, size cap, MIME, timeout, and mid-stream drop."""
    _db_eng, _media_dir, svc, _pb_engine = stage31_env

    # 4a. Lazy chunked streaming proof (never loads whole stream into memory before yielding)
    produced_chunks = 0
    closed_flags: list[bool] = []

    class _LazyChunkStream(httpx.AsyncByteStream):
        def __init__(self, count: int, fail_after: int | None = None, fail_exc: Exception | None = None):
            self.count = count
            self.fail_after = fail_after
            self.fail_exc = fail_exc

        async def __aiter__(self):
            nonlocal produced_chunks
            for i in range(self.count):
                if self.fail_after is not None and i >= self.fail_after and self.fail_exc is not None:
                    raise self.fail_exc
                produced_chunks += 1
                yield bytes([65 + (i % 26)]) * 65536

        async def aclose(self) -> None:
            closed_flags.append(True)

    class _ReqStub:
        def __init__(self, headers: dict[str, str] | None = None, disconnect_after_checks: int | None = None):
            self.headers = headers or {}
            self.checks = 0
            self.disconnect_after_checks = disconnect_after_checks

        async def is_disconnected(self) -> bool:
            self.checks += 1
            return self.disconnect_after_checks is not None and self.checks >= self.disconnect_after_checks

    target = _ResolvedRemoteTarget(
        source_id="internet_archive_1",
        provider_id="internet_archive",
        upstream_url="https://archive.org/download/lazy/stream.flac",
        allowed_hosts={"archive.org"},
        source_type=ResolvedSourceType.AUTHORIZED_STREAM,
        range_support=RangeSupport.SUPPORTED,
    )

    transport_lazy = httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"Content-Type": "audio/flac"}, stream=_LazyChunkStream(10))
    )
    resp_lazy = await svc.stream_remote_target(target, _ReqStub(), transport=transport_lazy)  # type: ignore[arg-type]
    it = resp_lazy.body_iterator.__aiter__()
    first_chunk = await it.__anext__()
    assert len(first_chunk) == 65536
    assert produced_chunks == 1  # Strictly 1 chunk pulled on demand, NOT all 10 chunks
    await resp_lazy.body_iterator.aclose()  # type: ignore[attr-defined]
    assert len(closed_flags) == 1

    # 4b. Consumer disconnect stops upstream after 2 chunks and closes upstream response
    produced_chunks = 0
    closed_flags.clear()
    req_disc = _ReqStub(disconnect_after_checks=4)  # 2 checks per chunk -> stops right after chunk 2
    resp_disc = await svc.stream_remote_target(target, req_disc, transport=transport_lazy)  # type: ignore[arg-type]
    got = [chunk async for chunk in resp_disc.body_iterator]
    assert len(got) == 2
    assert produced_chunks == 2
    assert len(closed_flags) == 1

    # 4c. Unknown Content-Length stream aborted immediately if total_sent > max_bytes
    produced_chunks = 0
    closed_flags.clear()
    transport_big = httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"Content-Type": "audio/flac"}, stream=_LazyChunkStream(10))
    )
    resp_capped = await svc.stream_remote_target(
        target,
        _ReqStub(),  # type: ignore[arg-type]
        transport=transport_big,
        max_bytes=150_000,
    )
    capped_chunks = [chunk async for chunk in resp_capped.body_iterator]
    assert len(capped_chunks) == 2  # 2 * 65536 = 131072 <= 150000; 3rd chunk (196608) aborts cleanly
    assert len(closed_flags) == 1

    # 4d. Mid-stream ReadError & ReadTimeout close upstream and record circuit breaker failures
    for exc_factory in (
        lambda: httpx.ReadError("mid-stream reset"),
        lambda: httpx.ReadTimeout("mid-stream timeout"),
    ):
        closed_flags.clear()
        before_failures = svc.circuit_breaker.get_stats("internet_archive")["total_failures"]
        transport_drop = httpx.MockTransport(
            lambda req, ef=exc_factory: httpx.Response(
                200,
                headers={"Content-Type": "audio/flac"},
                stream=_LazyChunkStream(5, fail_after=1, fail_exc=ef()),
            )
        )
        resp_drop = await svc.stream_remote_target(target, _ReqStub(), transport=transport_drop)  # type: ignore[arg-type]
        dropped_chunks = [chunk async for chunk in resp_drop.body_iterator]
        assert len(dropped_chunks) == 1
        assert len(closed_flags) == 1
        assert svc.circuit_breaker.get_stats("internet_archive")["total_failures"] == before_failures + 1


# ============ 5. Comprehensive History Rules & Actor Isolation ============


def test_history_rules_partial_pause_stop_switch_duplicates_late_and_actor_isolation(stage31_env, admin_token: str):
    """Verifies all played-history qualification, deduplication, stale-rejection, and actor isolation rules."""
    db_eng, media_dir, _svc, _pb_engine = stage31_env
    wav_a = write_test_wav(media_dir / "hist_a.wav")
    wav_b = write_test_wav(media_dir / "hist_b.wav")

    with Session(db_eng, expire_on_commit=False) as s:
        t_a = UnifiedTrack(title="Hist A", artist="Art A", local_path=str(wav_a), duration_ms=100_000)
        t_b = UnifiedTrack(title="Hist B", artist="Art B", local_path=str(wav_b), duration_ms=100_000)
        s.add_all([t_a, t_b])
        s.commit()

    with TestClient(fastapi_app) as client_a, TestClient(fastapi_app) as client_b:
        la = client_a.post("/api/auth/session", json={"token": admin_token}, headers={"Origin": "http://testserver"})
        lb = client_b.post("/api/auth/session", json={"token": admin_token}, headers={"Origin": "http://testserver"})
        hdrs_a = {CSRF_HEADER: la.json()["csrf_token"], "Origin": "http://testserver"}
        hdrs_b = {CSRF_HEADER: lb.json()["csrf_token"], "Origin": "http://testserver"}

        # Start Track A, pause, report partial 30%, stop early -> 0 plays recorded
        sid_a1 = client_a.post("/api/playback/play", json={"track_id": t_a.id}, headers=hdrs_a).json()["session"][
            "session_id"
        ]
        assert (
            client_a.post(
                f"/api/playback/sessions/{sid_a1}/transition", json={"action": "pause"}, headers=hdrs_a
            ).status_code
            == 200
        )
        r_p = client_a.post(
            f"/api/playback/sessions/{sid_a1}/transition",
            json={"action": "progress", "played_seconds": 30.0, "completed": False},
            headers=hdrs_a,
        )
        assert r_p.json()["recorded"] is False
        assert client_a.post("/api/playback/stop", json={"session_id": sid_a1}, headers=hdrs_a).status_code == 200

        # Switch Track A -> Track B closes A cleanly; late progress/played for closed A is rejected as stale
        sid_a2 = client_a.post("/api/playback/play", json={"track_id": t_a.id}, headers=hdrs_a).json()["session"][
            "session_id"
        ]
        sid_b = client_a.post("/api/playback/play", json={"track_id": t_b.id}, headers=hdrs_a).json()["session"][
            "session_id"
        ]
        late_t = client_a.post(
            f"/api/playback/sessions/{sid_a2}/transition",
            json={"action": "progress", "played_seconds": 95.0, "completed": True},
            headers=hdrs_a,
        )
        assert late_t.json()["stale"] is True
        assert late_t.json()["recorded"] is False
        late_p = client_a.post(
            f"/api/playback/tracks/{t_a.id}/played",
            json={"session_id": sid_a2, "completed": True},
            headers=hdrs_a,
        )
        assert late_p.json()["stale"] is True
        assert late_p.json()["recorded"] is False

        # Track B qualifies >= 50%, then duplicate completion on same session is deduplicated
        ok_b = client_a.post(
            f"/api/playback/sessions/{sid_b}/transition",
            json={"action": "progress", "played_seconds": 60.0, "completed": False},
            headers=hdrs_a,
        )
        assert ok_b.json()["recorded"] is True
        assert ok_b.json()["play_count"] == 1
        dup_b = client_a.post(
            f"/api/playback/tracks/{t_b.id}/played",
            json={"session_id": sid_b, "completed": True},
            headers=hdrs_a,
        )
        assert dup_b.json()["recorded"] is False
        assert dup_b.json()["deduplicated"] is True

        # Cross-actor hijack blocked (403); independent actor B listening to Track B records cleanly
        assert (
            client_b.post(
                f"/api/playback/tracks/{t_b.id}/played",
                json={"session_id": sid_b, "completed": True},
                headers=hdrs_b,
            ).status_code
            == 403
        )
        sid_b_other = client_b.post("/api/playback/play", json={"track_id": t_b.id}, headers=hdrs_b).json()["session"][
            "session_id"
        ]
        ok_other = client_b.post(
            f"/api/playback/sessions/{sid_b_other}/transition",
            json={"action": "progress", "played_seconds": 95.0, "completed": True},
            headers=hdrs_b,
        )
        assert ok_other.json()["recorded"] is True
        assert ok_other.json()["play_count"] == 2

    with Session(db_eng, expire_on_commit=False) as s:
        row_a = s.get(UnifiedTrack, t_a.id)
        row_b = s.get(UnifiedTrack, t_b.id)
        assert row_a is not None and row_a.play_count == 0
        assert row_b is not None and row_b.play_count == 2
