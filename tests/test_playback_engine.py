import asyncio
import logging
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import get_settings
from app.core.auth import CSRF_HEADER
from app.core.database import get_session
from app.core.models import AudioProvenance, Playlist, PlaylistTrackLink, UnifiedTrack, UserHistory
from app.engines.playback import (
    CircuitState,
    DuplicatePolicy,
    InvalidStateTransitionError,
    PlaybackEngine,
    PlaybackErrorCategory,
    PlaybackEvent,
    PlaybackEventType,
    PlaybackQueue,
    PlaybackRecoveryManager,
    PlaybackState,
    PlaybackStateMachine,
    ProviderCircuitBreaker,
    QualityPreference,
    RepeatMode,
    SessionCloseReason,
    StaleOperationError,
    classify_failure,
    is_signed_url_expired,
)
from app.engines.playback_service import PlaybackService
from main import fastapi_app
from tests.conftest import write_test_wav


@pytest.fixture
def engine_env(tmp_path: Path, monkeypatch):
    """Isolated SQLite DB, authorized media dir, and fresh PlaybackEngine per test."""
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", str(media_dir))
    get_settings.cache_clear()

    db_file = tmp_path / "playback_stage2.db"
    db_eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(db_eng)

    svc = PlaybackService()
    pb_engine = PlaybackEngine(
        playback_service=svc,
        recovery_manager=PlaybackRecoveryManager(base_backoff_seconds=0.01, max_backoff_seconds=0.1),
    )

    fastapi_app.dependency_overrides[get_session] = lambda: Session(db_eng)
    import app.api.playback_routes as pb_routes
    import app.engines.playback.engine as pb_eng_mod
    import app.engines.playback_service as pb_svc_mod

    orig_svc = pb_svc_mod._DEFAULT_PLAYBACK_SERVICE
    orig_eng = pb_eng_mod._DEFAULT_PLAYBACK_ENGINE
    pb_svc_mod._DEFAULT_PLAYBACK_SERVICE = svc
    pb_eng_mod._DEFAULT_PLAYBACK_ENGINE = pb_engine
    assert pb_routes is not None

    try:
        yield db_eng, media_dir, svc, pb_engine
    finally:
        pb_svc_mod._DEFAULT_PLAYBACK_SERVICE = orig_svc
        pb_eng_mod._DEFAULT_PLAYBACK_ENGINE = orig_eng
        fastapi_app.dependency_overrides.clear()
        db_eng.dispose()
        get_settings.cache_clear()


# ============ 1. State Machine Tests ============


def test_state_machine_valid_invalid_error_recovery_and_generation():
    """Tests all valid transitions, invalid rejection, error/recovery, stopping->idle, and stale generation guard."""
    sm = PlaybackStateMachine()
    assert sm.state == PlaybackState.IDLE

    # Invalid initial transitions
    for bad in (PlaybackState.PLAYING, PlaybackState.PAUSED, PlaybackState.READY, PlaybackState.STOPPING):
        with pytest.raises(InvalidStateTransitionError):
            sm.transition(bad)

    gen1 = sm.bump_generation()
    sm.transition(PlaybackState.RESOLVING, session_id="s1", request_id="r1", expected_generation=gen1)
    sm.transition(PlaybackState.READY, session_id="s1", expected_generation=gen1)
    sm.transition(PlaybackState.PLAYING, session_id="s1", expected_generation=gen1)
    sm.transition(PlaybackState.PAUSED, session_id="s1", expected_generation=gen1)
    sm.transition(PlaybackState.PLAYING, session_id="s1", expected_generation=gen1)
    sm.transition(PlaybackState.BUFFERING, session_id="s1", expected_generation=gen1)
    sm.transition(PlaybackState.PLAYING, session_id="s1", expected_generation=gen1)
    sm.transition(PlaybackState.STOPPING, session_id="s1", expected_generation=gen1)

    with pytest.raises(InvalidStateTransitionError):
        sm.transition(PlaybackState.PLAYING, session_id="s1", expected_generation=gen1)

    sm.transition(PlaybackState.IDLE, session_id="s1", expected_generation=gen1)
    assert sm.state == PlaybackState.IDLE

    # Error and recovery path
    gen2 = sm.bump_generation()
    sm.transition(PlaybackState.RESOLVING, session_id="s2", expected_generation=gen2)
    sm.transition(PlaybackState.ERROR, session_id="s2", expected_generation=gen2)
    sm.transition(PlaybackState.RESOLVING, session_id="s2", expected_generation=gen2)
    sm.transition(PlaybackState.READY, session_id="s2", expected_generation=gen2)

    # Old generation rejected by StaleOperationError
    with pytest.raises(StaleOperationError):
        sm.transition(PlaybackState.PLAYING, session_id="s1", expected_generation=gen1)

    assert len(sm.recent_transitions(20)) >= 12


# ============ 2. Session Isolation & Lifecycle Tests ============


@pytest.mark.asyncio
async def test_sessions_lifecycle_isolation_idempotency_pause_and_late_events(engine_env):
    """Verifies unique IDs, track swap closing, pause without false play, idempotency, isolation, and late events."""
    db_eng, media_dir, _svc, pb_engine = engine_env
    wav_a = write_test_wav(media_dir / "a.wav")
    wav_b = write_test_wav(media_dir / "b.wav")

    with Session(db_eng, expire_on_commit=False) as s:
        t1 = UnifiedTrack(title="Track A", artist="Art A", local_path=str(wav_a), duration_ms=180_000)
        t2 = UnifiedTrack(title="Track B", artist="Art B", local_path=str(wav_b), duration_ms=180_000)
        s.add_all([t1, t2])
        s.commit()

        # Idempotent request returns exact same active session
        res_a1 = await pb_engine.request_play(s, actor="user_alpha", track_id=t1.id, idempotency_key="req-a-1")
        res_a2 = await pb_engine.request_play(s, actor="user_alpha", track_id=t1.id, idempotency_key="req-a-1")
        assert res_a1["accepted"] is True
        assert res_a2["deduplicated"] is True
        sid_a = res_a1["session"]["session_id"]
        assert res_a2["session"]["session_id"] == sid_a

        # Simultaneous isolated session for another actor
        res_other = await pb_engine.request_play(s, actor="user_beta", track_id=t2.id)
        sid_other = res_other["session"]["session_id"]
        assert sid_other != sid_a

        with pytest.raises(PermissionError):
            pb_engine.session_manager.require_session_access(sid_a, "user_beta")

        # Pausing must NOT record false 'played' history
        p_res = pb_engine.pause(actor="user_alpha", session_id=sid_a)
        assert p_res["applied"] is True
        assert p_res["state"] == "paused"
        assert s.exec(select(UserHistory).where(UserHistory.track_id == t1.id)).all() == []
        s.refresh(t1)
        assert t1.play_count == 0

        # Switching to Track B cleanly closes Track A session
        res_b = await pb_engine.request_play(s, actor="user_alpha", track_id=t2.id)
        sid_b = res_b["session"]["session_id"]
        assert sid_b != sid_a
        closed_a = pb_engine.session_manager.get_session(sid_a, actor="user_alpha")
        assert closed_a is not None
        assert closed_a.active is False
        assert closed_a.close_reason == SessionCloseReason.TRACK_CHANGED

        # Late events targeting old closed session A are ignored without corrupting B
        late_pause = pb_engine.pause(actor="user_alpha", session_id=sid_a)
        assert late_pause["applied"] is False
        assert late_pause["stale"] is True
        late_prog = pb_engine.report_progress(
            s, actor="user_alpha", session_id=sid_a, played_seconds=150.0, completed=True
        )
        assert late_prog["stale"] is True
        assert late_prog["recorded"] is False
        assert pb_engine.get_state_snapshot("user_alpha")["active_session"]["session_id"] == sid_b
        assert pb_engine.get_state_snapshot("user_alpha")["state"] == "playing"


# ============ 3. Sources, Expiry, Recovery & Circuit Breaker Tests ============


@pytest.mark.asyncio
async def test_source_ranking_expired_urls_fallback_backoff_and_circuit_breaker(engine_env, caplog):
    """Tests ranking, expired signed URLs, bounded retry/Retry-After, fallback, and circuit breaker."""
    db_eng, _media_dir, svc, pb_engine = engine_env
    caplog.set_level(logging.INFO)

    past_exp = int(time.time()) - 120
    future_exp = int(time.time()) + 3600
    assert is_signed_url_expired(f"https://archive.org/download/a/b.mp3?exp={past_exp}") is True
    assert is_signed_url_expired(f"https://archive.org/download/a/b.mp3?exp={future_exp}") is False

    with Session(db_eng, expire_on_commit=False) as s:
        t_multi = UnifiedTrack(
            title="Multi Source Track",
            artist="CC Artist",
            preview_url="https://cdns-preview-e.dzcdn.net/stream/preview.mp3?secret_token=DO_NOT_LOG",
            duration_ms=210_000,
        )
        t_expired = UnifiedTrack(
            title="Expired Only",
            artist="Temp Artist",
            preview_url=f"https://archive.org/download/temp/audio.flac?exp={past_exp}&token=EXP_SECRET",
        )
        s.add_all([t_multi, t_expired])
        s.commit()

        s.add(
            AudioProvenance(
                track_id=t_multi.id,
                provider="internet_archive",
                source_url=f"https://archive.org/download/set1/master.flac?exp={future_exp}",
                original_codec="flac",
                original_sample_rate_hz=48000,
                original_bit_depth=24,
            )
        )
        s.add(
            AudioProvenance(
                track_id=t_multi.id,
                provider="wikimedia_commons",
                source_url="https://upload.wikimedia.org/wikipedia/commons/a/a9/Audio.ogg",
                original_codec="ogg",
            )
        )
        s.commit()

        # Expired URL must be rejected in source resolution and selection
        exp_dec = pb_engine.source_manager.select_sources(s, t_expired)
        assert exp_dec.selected_source_id is None
        res_exp = await pb_engine.request_play(s, actor="rec_actor", track_id=t_expired.id)
        assert res_exp["accepted"] is False
        assert res_exp["state"] == "error"
        assert res_exp["session"]["errors"][0]["category"] == "expired_url"

        # Multi-source deterministic ranking: lossless Internet Archive > Wikimedia OGG > Deezer 30s preview
        dec = pb_engine.source_manager.select_sources(s, t_multi, preference=QualityPreference.LOSSLESS_FIRST)
        assert dec.selected_provider_id == "internet_archive"
        assert len(dec.fallback_source_ids) == 2

        # Request play starts on internet_archive
        play_res = await pb_engine.request_play(s, actor="rec_actor", track_id=t_multi.id)
        assert play_res["accepted"] is True
        sid = play_res["session"]["session_id"]
        ia_source = play_res["session"]["source_id"]

        # Simulate transient 429 with Retry-After header -> bounded retry with honored delay
        sleeps: list[float] = []

        async def _fake_sleep(sec: float) -> None:
            sleeps.append(sec)

        r_429_1 = await pb_engine.handle_failure(
            s,
            actor="rec_actor",
            session_id=sid,
            status_code=429,
            retry_after_header="2",
            sleep_fn=_fake_sleep,
        )
        assert r_429_1["recovered"] is True
        assert r_429_1["action"] == "retry_same"
        assert r_429_1["delay_seconds"] == 2.0
        assert sleeps == [2.0]

        # Permanent error (404) on internet_archive must NOT retry same source -> switches to Wikimedia fallback
        r_404 = await pb_engine.handle_failure(
            s,
            actor="rec_actor",
            session_id=sid,
            status_code=404,
            sleep_fn=_fake_sleep,
        )
        assert r_404["recovered"] is True
        assert r_404["action"] == "switch_source"
        assert r_404["provider_id"] == "wikimedia_commons"
        assert r_404["source_id"] != ia_source

        # Exhaust remaining fallback (wikimedia fails with 403 -> deezer preview)
        r_403_wm = await pb_engine.handle_failure(
            s,
            actor="rec_actor",
            session_id=sid,
            status_code=403,
            sleep_fn=_fake_sleep,
        )
        assert r_403_wm["recovered"] is True
        assert r_403_wm["provider_id"] == "deezer"

        # Fail deezer permanently -> no fallback left (never loops back to ia/wikimedia!) -> aborts to ERROR
        r_abort = await pb_engine.handle_failure(
            s,
            actor="rec_actor",
            session_id=sid,
            category=PlaybackErrorCategory.INVALID_CREDENTIALS,
            sleep_fn=_fake_sleep,
        )
        assert r_abort["recovered"] is False
        assert r_abort["action"] == "abort"
        assert r_abort["state"] == "error"

    # Circuit breaker lifecycle: closed -> open -> half_open -> closed
    now_clock = [100.0]
    cb = ProviderCircuitBreaker(failure_threshold=2, cooldown_seconds=10.0, clock=lambda: now_clock[0])
    assert cb.is_open("jamendo") is False
    cb.record_failure("jamendo", PlaybackErrorCategory.HTTP_5XX)
    assert cb.is_open("jamendo") is False
    cb.record_failure("jamendo", PlaybackErrorCategory.TIMEOUT)
    assert cb.is_open("jamendo") is True
    assert cb.get_stats("jamendo")["state"] == CircuitState.OPEN.value

    now_clock[0] += 11.0
    assert cb.is_open("jamendo") is False  # Transitioned to half_open for probe
    assert cb.get_stats("jamendo")["state"] == CircuitState.HALF_OPEN.value
    cb.record_success("jamendo", latency_ms=42.5)
    assert cb.get_stats("jamendo")["state"] == CircuitState.CLOSED.value

    # Classification sanity: permanent errors never retry same source
    assert classify_failure(status_code=401).retryable_same_source is False
    assert classify_failure(status_code=403).retryable_same_source is False
    assert classify_failure(status_code=503).retryable_same_source is True
    assert svc is pb_engine.playback_service
    assert "DO_NOT_LOG" not in caplog.text
    assert "EXP_SECRET" not in caplog.text


# ============ 4. Queue Engine Tests ============


def test_playback_queue_operations_modes_edge_cases_and_playlist_isolation(engine_env):
    """Tests add/next/prev/shuffle/repeat/priority/remove/reorder/empty/duplicates without mutating DB playlists."""
    db_eng, _media_dir, _svc, _pb_engine = engine_env

    with Session(db_eng, expire_on_commit=False) as s:
        tracks = [UnifiedTrack(title=f"Song {i}", artist=f"Artist {i}") for i in range(1, 5)]
        pl = Playlist(name="Library Playlist")
        s.add_all([*tracks, pl])
        s.commit()
        for pos, tr in enumerate(tracks):
            s.add(PlaylistTrackLink(playlist_id=pl.id, track_id=tr.id, position=pos))
        s.commit()
        ids = [t.id for t in tracks]

        q = PlaybackQueue(duplicate_policy=DuplicatePolicy.DEDUPLICATE)
        # Empty queue behavior
        assert q.next_item() is None
        assert q.previous_item() is None

        # Copy from playlist without mutating library playlist
        snap = q.load_from_playlist(s, pl.id)
        assert [it.track_id for it in snap.items] == ids
        assert snap.current_index == 0

        # Deduplicate policy ignores duplicate track insertion
        snap_dup = q.add([ids[1]])
        assert len(snap_dup.items) == 4

        # Priority insert & play_next preserve current playing item
        snap_p = q.insert_priority(ids[3], duplicate_policy=DuplicatePolicy.ALLOW)
        assert snap_p.items[1].track_id == ids[3]
        assert snap_p.items[1].priority is True
        assert snap_p.current_item.track_id == ids[0]

        # Reorder preserves current item pointer by item_id
        cur_item_id = snap_p.current_item.item_id
        snap_re = q.reorder(0, 2)
        assert snap_re.current_item.item_id == cur_item_id
        assert snap_re.current_index == 2

        # Removing current item safely advances pointer without corruption
        removed, snap_rem = q.remove(item_id=cur_item_id)
        assert removed is True
        assert snap_rem.current_item is not None
        assert snap_rem.current_item.item_id != cur_item_id

        # Shuffle anchors current item first and restores base order when disabled
        q2 = PlaybackQueue()
        q2.add(ids)
        q2.select_item(q2.snapshot().items[0].item_id)
        shuf = q2.set_shuffle(True, seed=42)
        assert shuf.current_item.track_id == ids[0]
        assert set(it.track_id for it in shuf.items) == set(ids)
        unshuf = q2.set_shuffle(False)
        assert [it.track_id for it in unshuf.items] == ids

        # Repeat modes: OFF stops at end, ONE stays unless forced, ALL wraps
        q2.set_repeat_mode(RepeatMode.ONE)
        assert q2.next_item(force_advance=False).track_id == ids[0]
        assert q2.next_item(force_advance=True).track_id == ids[1]

        q2.set_repeat_mode(RepeatMode.ALL)
        q2.select_item(q2.snapshot().items[-1].item_id)
        assert q2.next_item().track_id == ids[0]
        assert q2.previous_item().track_id == ids[-1]

        q2.set_repeat_mode(RepeatMode.OFF)
        q2.select_item(q2.snapshot().items[-1].item_id)
        assert q2.next_item() is None

        # Verify persisted library PlaylistTrackLink was untouched
        links = s.exec(
            select(PlaylistTrackLink)
            .where(PlaylistTrackLink.playlist_id == pl.id)
            .order_by(PlaylistTrackLink.position.asc())
        ).all()
        assert [lnk.track_id for lnk in links] == ids


# ============ 5. Concurrency & Race Condition Tests ============


@pytest.mark.asyncio
async def test_concurrency_play_a_superseded_by_play_b_and_retry_cancellation(engine_env):
    """Play A (slow) superseded by Play B (fast) never overwrites B; concurrent next/retry honor latest generation."""
    db_eng, media_dir, _svc, pb_engine = engine_env
    wav_a = write_test_wav(media_dir / "race_a.wav")
    wav_b = write_test_wav(media_dir / "race_b.wav")
    wav_c = write_test_wav(media_dir / "race_c.wav")

    with Session(db_eng, expire_on_commit=False) as s:
        t_a = UnifiedTrack(title="Slow A", artist="A", local_path=str(wav_a))
        t_b = UnifiedTrack(title="Fast B", artist="B", local_path=str(wav_b))
        t_c = UnifiedTrack(title="Next C", artist="C", local_path=str(wav_c))
        s.add_all([t_a, t_b, t_c])
        s.commit()

        gate_a_started = asyncio.Event()
        gate_a_release = asyncio.Event()

        async def _slow_hook(track_id: int, _gen: int) -> None:
            if track_id == t_a.id:
                gate_a_started.set()
                await gate_a_release.wait()

        task_a = asyncio.create_task(
            pb_engine.request_play(s, actor="race_user", track_id=t_a.id, resolve_hook=_slow_hook)
        )
        await gate_a_started.wait()

        # Request Track B while Track A is still resolving
        res_b = await pb_engine.request_play(s, actor="race_user", track_id=t_b.id)
        assert res_b["accepted"] is True
        assert res_b["state"] == "playing"

        # Now let slow resolution of A finish -> must be superseded without overwriting B
        gate_a_release.set()
        try:
            res_a = await task_a
            assert res_a["superseded"] is True
            assert res_a["accepted"] is False
        except asyncio.CancelledError:
            pass

        snap = pb_engine.get_state_snapshot("race_user")
        assert snap["state"] == "playing"
        assert snap["active_session"]["track_id"] == t_b.id

        # Concurrent retry backoff interrupted by Play C must abort retry cleanly
        sid_b = snap["active_session"]["session_id"]
        retry_sleep_started = asyncio.Event()
        retry_sleep_release = asyncio.Event()

        async def _blocking_sleep(_sec: float) -> None:
            retry_sleep_started.set()
            await retry_sleep_release.wait()

        retry_task = asyncio.create_task(
            pb_engine.handle_failure(
                s,
                actor="race_user",
                session_id=sid_b,
                status_code=503,
                sleep_fn=_blocking_sleep,
            )
        )
        await retry_sleep_started.wait()

        res_c = await pb_engine.request_play(s, actor="race_user", track_id=t_c.id)
        assert res_c["accepted"] is True
        retry_sleep_release.set()
        retry_out = await retry_task
        assert retry_out["recovered"] is False
        assert retry_out.get("superseded") is True or retry_out["stale"] is True
        assert pb_engine.get_state_snapshot("race_user")["active_session"]["track_id"] == t_c.id

        # Concurrent queue navigation ends in consistent active track
        pb_engine.get_queue("race_user").clear()
        pb_engine.get_queue("race_user").add([t_a.id, t_b.id, t_c.id])
        await asyncio.gather(
            pb_engine.next_track(s, actor="race_user"),
            pb_engine.next_track(s, actor="race_user"),
        )
        final_snap = pb_engine.get_state_snapshot("race_user")
        assert final_snap["active_session"] is not None
        assert final_snap["state"] == "playing"


# ============ 6. Internal Events & History Consistency Tests ============


@pytest.mark.asyncio
async def test_internal_events_subscriber_isolation_and_history_thresholds(engine_env):
    """Verifies internal events, broken-subscriber isolation, partial vs completed history, and stop."""
    db_eng, media_dir, _svc, pb_engine = engine_env
    wav_path = write_test_wav(media_dir / "hist.wav")

    seen_events: list[PlaybackEvent] = []

    def _good_sub(ev: PlaybackEvent) -> None:
        seen_events.append(ev)

    def _broken_sub(_ev: PlaybackEvent) -> None:
        raise RuntimeError("Subscriber crash must not break PlaybackEngine")

    pb_engine.events.subscribe(_good_sub)
    pb_engine.events.subscribe(_broken_sub)

    with Session(db_eng, expire_on_commit=False) as s:
        t1 = UnifiedTrack(title="History Track", artist="DJ Hist", local_path=str(wav_path), duration_ms=100_000)
        s.add(t1)
        s.commit()

        play_res = await pb_engine.request_play(s, actor="hist_actor", track_id=t1.id)
        sid = play_res["session"]["session_id"]

        # Partial listen (<50%) must NOT record played
        r_part = pb_engine.report_progress(s, actor="hist_actor", session_id=sid, played_seconds=25.0)
        assert r_part["recorded"] is False
        assert r_part["qualified"] is False

        # Completed listen records UserHistory once and deduplicates repeated completion
        r_comp = pb_engine.report_progress(s, actor="hist_actor", session_id=sid, played_seconds=98.0, completed=True)
        r_dup = pb_engine.report_progress(s, actor="hist_actor", session_id=sid, played_seconds=100.0, completed=True)
        assert r_comp["recorded"] is True
        assert r_dup["recorded"] is False
        assert r_dup["deduplicated"] is True

        # Interrupted session (stop) closes cleanly without issuing completed
        stop_res = pb_engine.stop(actor="hist_actor", session_id=sid)
        assert stop_res["stopped"] is True
        assert stop_res["session"]["close_reason"] == "user_stopped"

        ev_types = [ev.event_type for ev in seen_events if ev.session_id == sid]
        assert PlaybackEventType.SESSION_CREATED in ev_types
        assert PlaybackEventType.PLAYBACK_REQUESTED in ev_types
        assert PlaybackEventType.SOURCE_RESOLVED in ev_types
        assert PlaybackEventType.PLAYBACK_STARTED in ev_types
        assert PlaybackEventType.PLAYBACK_COMPLETED in ev_types
        assert PlaybackEventType.PLAYBACK_STOPPED in ev_types
        assert PlaybackEventType.SESSION_CLOSED in ev_types


# ============ 7. API Contracts, Cross-Actor Auth & Security Regression ============


def test_stage2_api_contracts_cross_actor_isolation_and_proxy_security(engine_env, admin_token: str):
    """End-to-end API contract verification including CSRF, cross-actor 403, queue APIs, and proxy SSRF protection."""
    db_eng, media_dir, svc, _pb_engine = engine_env
    wav_path = write_test_wav(media_dir / "api_local.wav")

    with Session(db_eng, expire_on_commit=False) as s:
        t_local = UnifiedTrack(title="API Local", artist="Artist", local_path=str(wav_path), codec="wav")
        t_remote = UnifiedTrack(
            title="API Remote",
            artist="Deezer",
            preview_url="https://cdns-preview-e.dzcdn.net/stream/api_prev.mp3?token=API_SECRET",
        )
        t_ssrf = UnifiedTrack(
            title="API SSRF",
            artist="Evil",
            preview_url="https://127.0.0.1/internal.mp3",
        )
        pl = Playlist(name="API Playlist")
        s.add_all([t_local, t_remote, t_ssrf, pl])
        s.commit()
        s.add(PlaylistTrackLink(playlist_id=pl.id, track_id=t_local.id, position=0))
        s.add(PlaylistTrackLink(playlist_id=pl.id, track_id=t_remote.id, position=1))
        s.commit()

    # Two distinct cookie sessions -> distinct isolated actors
    with TestClient(fastapi_app) as client_a, TestClient(fastapi_app) as client_b:
        login_a = client_a.post(
            "/api/auth/session",
            json={"token": admin_token},
            headers={"Origin": "http://testserver"},
        )
        login_b = client_b.post(
            "/api/auth/session",
            json={"token": admin_token},
            headers={"Origin": "http://testserver"},
        )
        csrf_a = login_a.json()["csrf_token"]
        csrf_b = login_b.json()["csrf_token"]
        hdrs_a = {CSRF_HEADER: csrf_a, "Origin": "http://testserver"}
        hdrs_b = {CSRF_HEADER: csrf_b, "Origin": "http://testserver"}

        # Unauthenticated / missing CSRF blocked on mutating playback controls
        with TestClient(fastapi_app) as unauth:
            assert unauth.post("/api/playback/play", json={"track_id": t_local.id}).status_code == 401
        assert client_a.post("/api/playback/play", json={"track_id": t_local.id}).status_code == 403

        # Resolve with preference includes deterministic selection metadata
        r_res = client_a.get(f"/api/playback/resolve/{t_local.id}?preference=low_latency")
        assert r_res.status_code == 200
        assert r_res.json()["selection"]["selected_source_id"] == "local"

        # Start playback as actor A
        r_play = client_a.post("/api/playback/play", json={"track_id": t_local.id}, headers=hdrs_a)
        assert r_play.status_code == 200
        sid_a = r_play.json()["session"]["session_id"]
        assert client_a.get("/api/playback/state").json()["state"] == "playing"

        # Cross-actor access to actor A's session MUST return 403
        assert client_b.get(f"/api/playback/sessions/{sid_a}").status_code == 403
        assert (
            client_b.post(
                f"/api/playback/sessions/{sid_a}/transition",
                json={"action": "pause"},
                headers=hdrs_b,
            ).status_code
            == 403
        )

        # Illegal transition (READY/PLAYING -> buffering -> play; pause -> pause rejected as 409)
        assert (
            client_a.post(
                f"/api/playback/sessions/{sid_a}/transition",
                json={"action": "pause"},
                headers=hdrs_a,
            ).status_code
            == 200
        )
        assert (
            client_a.post(
                f"/api/playback/sessions/{sid_a}/transition",
                json={"action": "pause"},
                headers=hdrs_a,
            ).status_code
            == 409
        )

        # Queue management endpoints keep DB playlist intact
        assert (
            client_a.post(
                "/api/playback/queue/items",
                json={"action": "load_playlist", "playlist_id": pl.id},
                headers=hdrs_a,
            ).status_code
            == 200
        )
        q_snap = client_a.get("/api/playback/queue").json()
        assert q_snap["total_items"] == 2
        assert (
            client_a.put(
                "/api/playback/queue/reorder",
                json={"from_index": 0, "to_index": 1},
                headers=hdrs_a,
            ).status_code
            == 200
        )
        assert (
            client_a.post(
                "/api/playback/queue/control",
                json={"action": "next"},
                headers=hdrs_a,
            ).status_code
            == 200
        )
        assert client_a.post("/api/playback/stop", headers=hdrs_a).status_code == 200

        # Proxy security still strictly enforced alongside Stage 2
        assert client_a.get(f"/api/audio/stream/{t_ssrf.id}").status_code == 403
        remote_url = client_a.get(f"/api/playback/resolve/{t_remote.id}").json()["recommended_stream_url"]
        assert "API_SECRET" not in remote_url

        svc._stream_transport = httpx.MockTransport(
            lambda req: httpx.Response(302, headers={"Location": "https://10.0.0.5/evil.mp3"})
        )
        assert client_a.get(remote_url).status_code == 403

        svc._stream_transport = httpx.MockTransport(
            lambda req: httpx.Response(200, content=b"<html>no</html>", headers={"Content-Type": "text/html"})
        )
        assert client_a.get(remote_url).status_code == 502
        assert client_a.get(remote_url, headers={"Range": "bytes=20-5"}).status_code == 416
