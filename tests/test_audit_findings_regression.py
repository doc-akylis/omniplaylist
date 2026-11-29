"""Regression tests for audit Achado 3 (local source_path staging) and Achado 4 (centralized commercial policy)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import get_settings
from app.core.database import get_session
from app.core.models import DownloadJob
from app.engines.download_studio import (
    AuthorizedSourceProvider,
    DownloadStudioEngine,
    InvalidStateTransitionError,
    classify_acquisition_policy,
    compute_approval_fingerprint,
    verify_job_approval_integrity,
)
from app.engines.upgrade_engine import CandidateSource
from main import fastapi_app
from tests.conftest import write_test_wav


@pytest.mark.asyncio
async def test_local_source_path_validation_strict_matrix(tmp_path: Path, monkeypatch):
    """Verify all mandatory security checks on AuthorizedSourceProvider.acquire() for local source_path."""
    media_root = tmp_path / "media"
    media_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()

    valid_wav = write_test_wav(media_root / "valid.wav", duration_sec=0.5)
    outside_wav = write_test_wav(outside_dir / "secret.wav", duration_sec=0.5)
    subdir = media_root / "folder.wav"
    subdir.mkdir()
    disguised_mp3 = media_root / "fake.mp3"
    disguised_mp3.write_bytes(b"<!DOCTYPE html><html>not audio</html>")

    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", str(media_root))
    get_settings.cache_clear()

    provider = AuthorizedSourceProvider(max_local_bytes=1024 * 1024)
    cancel_ev = asyncio.Event()
    pause_ev = asyncio.Event()

    # 1. Valid local file inside authorized dir -> staged successfully
    job_ok = DownloadJob(id=1, provider="local_conversion", source_path=str(valid_wav))
    staged, err = await provider.acquire(job_ok, staging_dir, lambda *_: None, cancel_ev, pause_ev)
    assert err is None and staged is not None and staged.exists()

    # 2. File outside authorized dirs -> blocked
    job_out = DownloadJob(id=2, provider="local_conversion", source_path=str(outside_wav))
    staged_out, err_out = await provider.acquire(job_out, staging_dir, lambda *_: None, cancel_ev, pause_ev)
    assert staged_out is None and err_out is not None and "rejeitado" in err_out.lower()

    # 3. Path traversal ('../' and '..\') -> blocked
    for trav in (str(media_root / ".." / "outside" / "secret.wav"), f"{media_root}\\..\\outside\\secret.wav"):
        job_trav = DownloadJob(id=3, provider="local_conversion", source_path=trav)
        st_t, err_t = await provider.acquire(job_trav, staging_dir, lambda *_: None, cancel_ev, pause_ev)
        assert st_t is None and err_t is not None and ("traversal" in err_t.lower() or "rejeitado" in err_t.lower())

    # 4. Symlink inside authorized dir -> blocked
    symlink_path = media_root / "symlink_track.wav"
    created_symlink = False
    try:
        os.symlink(outside_wav, symlink_path)
        created_symlink = True
    except OSError:
        created_symlink = False

    if created_symlink:
        job_sym = DownloadJob(id=4, provider="local_conversion", source_path=str(symlink_path))
        st_s, err_s = await provider.acquire(job_sym, staging_dir, lambda *_: None, cancel_ev, pause_ev)
        assert st_s is None and err_s is not None and "symlink" in err_s.lower()
    else:
        symlink_path.write_bytes(valid_wav.read_bytes())
        orig_resolve = Path.resolve
        with monkeypatch.context() as mp:
            mp.setattr(Path, "is_symlink", lambda self: self.name == "symlink_track.wav")
            mp.setattr(
                Path,
                "resolve",
                lambda self, strict=False: (
                    outside_wav if self.name == "symlink_track.wav" else orig_resolve(self, strict=strict)
                ),
            )
            job_sym = DownloadJob(id=4, provider="local_conversion", source_path=str(symlink_path))
            st_s, err_s = await provider.acquire(job_sym, staging_dir, lambda *_: None, cancel_ev, pause_ev)
            assert st_s is None and err_s is not None and "symlink" in err_s.lower()

    # 5. Directory instead of regular file -> blocked
    job_dir = DownloadJob(id=5, provider="local_conversion", source_path=str(subdir))
    st_d, err_d = await provider.acquire(job_dir, staging_dir, lambda *_: None, cancel_ev, pause_ev)
    assert st_d is None and err_d is not None

    # 6. Non-existent file -> clear not found error
    job_missing = DownloadJob(id=6, provider="local_conversion", source_path=str(media_root / "missing.wav"))
    st_m, err_m = await provider.acquire(job_missing, staging_dir, lambda *_: None, cancel_ev, pause_ev)
    assert st_m is None and err_m is not None and "não encontrado" in err_m.lower()

    # 7. Exceeding max size limit -> blocked
    small_provider = AuthorizedSourceProvider(max_local_bytes=1024)
    job_big = DownloadJob(id=7, provider="local_conversion", source_path=str(valid_wav))
    st_b, err_b = await small_provider.acquire(job_big, staging_dir, lambda *_: None, cancel_ev, pause_ev)
    assert st_b is None and err_b is not None and "limite" in err_b.lower()

    # 8. Audio extension with HTML non-audio payload -> blocked
    job_fake = DownloadJob(id=8, provider="local_conversion", source_path=str(disguised_mp3))
    st_f, err_f = await provider.acquire(job_fake, staging_dir, lambda *_: None, cancel_ev, pause_ev)
    assert st_f is None and err_f is not None and "rejeitado" in err_f.lower()

    # 9. UNC network share path -> blocked
    job_unc = DownloadJob(id=9, provider="local_conversion", source_path=r"\\evil-host\share\track.wav")
    st_u, err_u = await provider.acquire(job_unc, staging_dir, lambda *_: None, cancel_ev, pause_ev)
    assert st_u is None and err_u is not None and "rejeitado" in err_u.lower()


def test_centralized_commercial_authorization_policy_across_all_endpoints(
    tmp_path: Path, monkeypatch, admin_headers: dict[str, str]
):
    """Verify commercial & unclassified gating is enforced uniformly across legacy, v2.2, retry, resume & run_job."""
    db_file = tmp_path / "commercial_policy.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)

    studio = DownloadStudioEngine(
        output_dir=tmp_path / "downloads",
        backup_dir=tmp_path / "backups",
        temp_dir=tmp_path / "tmp",
    )
    started_bg_ids: list[int] = []
    monkeypatch.setattr(studio, "start_job_background", lambda job_id, sf: started_bg_ids.append(job_id))

    import app.api.v21_routes as v21_routes
    import app.api.v22_routes as v22_routes

    monkeypatch.setattr(v21_routes, "download_studio", studio)
    monkeypatch.setattr(v22_routes, "download_studio", studio)
    monkeypatch.setattr(v22_routes.acquisition_engine, "download_studio", studio)

    def _override_session():
        with Session(eng) as s:
            yield s

    fastapi_app.dependency_overrides[get_session] = _override_session

    try:
        with TestClient(fastapi_app) as client:
            # 1. Authorized free source via legacy POST /api/downloads/jobs -> QUEUED & background started
            r_free = client.post(
                "/api/downloads/jobs",
                json={
                    "candidate": {
                        "provider": "internet_archive",
                        "source_url": "https://archive.org/download/demo/free.flac",
                        "title": "Open Song",
                        "artist": "CC Artist",
                        "codec": "flac",
                        "origin_classification": "LOSSLESS_SOURCE",
                    },
                    "profile": "ORIGINAL",
                },
                headers=admin_headers,
            )
            assert r_free.status_code == 200
            free_job = r_free.json()
            assert free_job["status"] == "QUEUED"
            assert free_job["requires_approval"] is False
            assert free_job["id"] in started_bg_ids

            # 2. Commercial source via legacy POST /api/downloads/jobs -> forced AWAITING_APPROVAL
            r_comm = client.post(
                "/api/downloads/jobs",
                json={
                    "candidate": {
                        "provider": "qobuz",
                        "source_url": "https://partner.qobuz.com/tracks/42.flac",
                        "title": "Paid Track",
                        "artist": "Qobuz Artist",
                        "codec": "flac",
                        "origin_classification": "LOSSLESS_SOURCE",
                    },
                    "estimated_cost_label": "$2.49",
                    "profile": "ORIGINAL",
                },
                headers=admin_headers,
            )
            assert r_comm.status_code == 200
            comm_job = r_comm.json()
            assert comm_job["status"] == "AWAITING_APPROVAL"
            assert comm_job["requires_approval"] is True
            assert comm_job["approved_by_user"] is False
            assert comm_job["id"] not in started_bg_ids

            # 3. Retry & Resume on unapproved commercial job -> 409 blocked
            assert client.post(f"/api/downloads/jobs/{comm_job['id']}/retry", headers=admin_headers).status_code == 409
            assert client.post(f"/api/downloads/jobs/{comm_job['id']}/resume", headers=admin_headers).status_code == 409

            # 4. Defense in depth: tampered DB row status to FAILED/PAUSED while unapproved still blocks retry/resume
            with Session(eng) as s:
                tampered_comm = s.get(DownloadJob, comm_job["id"])
                assert tampered_comm is not None
                tampered_comm.status = "FAILED"
                s.add(tampered_comm)
                s.commit()
            assert client.post(f"/api/downloads/jobs/{comm_job['id']}/retry", headers=admin_headers).status_code == 409

            with Session(eng) as s:
                paused_comm = DownloadJob(
                    provider="sevendigital",
                    source_url="https://dl.7digital.com/track/99.flac",
                    source_label="Commercial - Paused",
                    status="PAUSED",
                    requires_approval=False,  # Deliberately omitted flag; provider still triggers centralized policy
                    approved_by_user=False,
                )
                queued_comm = DownloadJob(
                    provider="sevendigital",
                    source_url="https://dl.7digital.com/track/100.flac",
                    source_label="Commercial - Queued",
                    status="QUEUED",
                    requires_approval=False,  # Deliberately omitted flag; run_job still enforces policy
                    approved_by_user=False,
                )
                s.add_all([paused_comm, queued_comm])
                s.commit()
                s.refresh(paused_comm)
                s.refresh(queued_comm)
                paused_comm_id = paused_comm.id
                queued_comm_id = queued_comm.id
            assert client.post(f"/api/downloads/jobs/{paused_comm_id}/resume", headers=admin_headers).status_code == 409

            # Direct run_job call on QUEUED unapproved commercial job must hold at AWAITING_APPROVAL
            res_run = asyncio.run(studio.run_job(queued_comm_id, lambda: Session(eng)))
            assert res_run is not None and res_run.status == "AWAITING_APPROVAL"

            # 5. Unclassified unknown provider via legacy endpoint -> safe REVIEW_REQUIRED, never auto-run
            r_unclass = client.post(
                "/api/downloads/jobs",
                json={
                    "candidate": {
                        "provider": "unknown_vendor_portal",
                        "source_url": "https://unknown-vendor.example.org/audio.wav",
                        "title": "Mystery Source",
                        "artist": "Unknown",
                        "codec": "wav",
                        "origin_classification": "LOSSLESS_SOURCE",
                    },
                    "profile": "ORIGINAL",
                },
                headers=admin_headers,
            )
            assert r_unclass.status_code == 200
            unclass_job = r_unclass.json()
            assert unclass_job["status"] == "AWAITING_APPROVAL"
            assert unclass_job["current_stage"] == "REVIEW_REQUIRED"
            assert unclass_job["requires_approval"] is True
            assert unclass_job["id"] not in started_bg_ids

            # 6. Tampered fingerprint blocks both explicit approval (400) and prepare_retry
            with Session(eng) as s:
                row = s.exec(select(DownloadJob).where(DownloadJob.id == comm_job["id"])).first()
                assert row is not None
                row.status = "AWAITING_APPROVAL"
                row.estimated_cost_label = "$99.99"  # Mutated terms after fingerprint calculation!
                s.add(row)
                s.commit()

            r_bad_approve = client.post(
                f"/api/acquisition/jobs/{comm_job['id']}/approve",
                json={"expected_fingerprint": comm_job["approval_fingerprint"]},
                headers=admin_headers,
            )
            assert r_bad_approve.status_code == 400

            with Session(eng) as s:
                row = s.get(DownloadJob, comm_job["id"])
                assert row is not None
                row.estimated_cost_label = "$2.49"  # Restore exact terms matching fingerprint
                s.add(row)
                s.commit()

            # 7. Explicit approval with matching fingerprint transitions to QUEUED & schedules execution
            r_ok_approve = client.post(
                f"/api/acquisition/jobs/{comm_job['id']}/approve",
                json={"expected_fingerprint": comm_job["approval_fingerprint"]},
                headers=admin_headers,
            )
            assert r_ok_approve.status_code == 200
            assert r_ok_approve.json()["approved"] is True
            assert r_ok_approve.json()["job"]["status"] == "QUEUED"
            assert comm_job["id"] in started_bg_ids

            # Direct prepare_retry check on tampered pre-approved job also raises InvalidStateTransitionError
            with Session(eng) as s:
                j_tamper_approved = DownloadJob(
                    provider="qobuz",
                    source_url="https://partner.qobuz.com/tracks/77.flac",
                    source_label="Tampered",
                    status="FAILED",
                    requires_approval=True,
                    approved_by_user=True,
                    estimated_cost_label="$19.99",
                    approval_fingerprint="0" * 64,
                    approved_conditions_json='{"declared_codec": "flac", "declared_bitrate_kbps": null}',
                )
                s.add(j_tamper_approved)
                s.commit()
                s.refresh(j_tamper_approved)
                with pytest.raises(InvalidStateTransitionError):
                    studio.prepare_retry(j_tamper_approved.id, s)
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()


@pytest.mark.asyncio
async def test_download_studio_lifecycle_and_policy_edge_cases(tmp_path: Path, monkeypatch):
    """Verify commercial URL edge cases, fail-closed approval, cancel->retry, pause->resume & terminal guards."""
    # 1. Policy edge cases
    p_local = classify_acquisition_policy(provider="local_conversion", local_source_path=str(tmp_path / "song.wav"))
    assert p_local.classification == "LOCAL_CONVERSION" and p_local.requires_approval is False

    p_unverified = classify_acquisition_policy(
        provider="internet_archive",
        source_url="https://archive.org/download/demo/free.flac",
        verified_source=False,
    )
    assert p_unverified.classification == "UNCLASSIFIED_REVIEW_REQUIRED" and p_unverified.requires_approval is True

    p_dot = classify_acquisition_policy(
        provider="custom_gateway",
        source_url="https://partner.qobuz.com./tracks/1.flac",
    )
    assert p_dot.classification == "COMMERCIAL_REQUIRES_APPROVAL" and p_dot.requires_approval is True

    # 2. Fail-closed verify_job_approval_integrity on missing or non-dict approved_conditions_json
    base_fp = compute_approval_fingerprint(
        provider="qobuz",
        source_item_id="q1",
        source_url="https://partner.qobuz.com/tracks/1.flac",
        estimated_cost_label="$1.99",
        declared_codec="flac",
        declared_bitrate_kbps=1411,
        track_id=None,
    )
    ok_missing, _ = verify_job_approval_integrity(
        DownloadJob(
            provider="qobuz",
            source_item_id="q1",
            source_url="https://partner.qobuz.com/tracks/1.flac",
            estimated_cost_label="$1.99",
            requires_approval=True,
            approved_by_user=True,
            approval_fingerprint=base_fp,
            approved_conditions_json=None,
        )
    )
    assert ok_missing is False

    ok_list, _ = verify_job_approval_integrity(
        DownloadJob(
            provider="qobuz",
            source_item_id="q1",
            source_url="https://partner.qobuz.com/tracks/1.flac",
            estimated_cost_label="$1.99",
            requires_approval=True,
            approved_by_user=True,
            approval_fingerprint=base_fp,
            approved_conditions_json='["unexpected"]',
        )
    )
    assert ok_list is False

    # 3. Lifecycle state machine guards & retry/pause/resume recovery
    media_root = tmp_path / "media"
    media_root.mkdir()
    src_wav = write_test_wav(media_root / "lifecycle.wav", duration_sec=0.8)
    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", str(media_root))
    get_settings.cache_clear()

    db_file = tmp_path / "lifecycle.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    studio = DownloadStudioEngine(
        output_dir=tmp_path / "downloads",
        backup_dir=tmp_path / "backups",
        temp_dir=tmp_path / "tmp",
    )

    try:
        with Session(eng) as s:
            # Terminal COMPLETED & BLOCKED_BY_UPGRADE_POLICY unapproved jobs must NEVER mutate into AWAITING_APPROVAL
            completed_job = DownloadJob(
                provider="qobuz",
                source_url="https://partner.qobuz.com/tracks/done.flac",
                status="COMPLETED",
                current_stage="COMPLETED",
                requires_approval=True,
                approved_by_user=False,
            )
            blocked_job = DownloadJob(
                provider="qobuz",
                source_url="https://partner.qobuz.com/tracks/blocked.flac",
                status="FAILED",
                current_stage="BLOCKED_BY_UPGRADE_POLICY",
                requires_approval=True,
                approved_by_user=False,
            )
            s.add_all([completed_job, blocked_job])
            s.commit()
            s.refresh(completed_job)
            s.refresh(blocked_job)

            for term_id, expected_status, expected_stage in (
                (completed_job.id, "COMPLETED", "COMPLETED"),
                (blocked_job.id, "FAILED", "BLOCKED_BY_UPGRADE_POLICY"),
            ):
                with pytest.raises(InvalidStateTransitionError):
                    studio.resume_job(term_id, s)
                with pytest.raises(InvalidStateTransitionError):
                    studio.prepare_retry(term_id, s)
                reloaded = s.get(DownloadJob, term_id)
                assert reloaded is not None
                assert reloaded.status == expected_status
                assert reloaded.current_stage == expected_stage

            # Cancel -> prepare_retry -> run_job clears stale cancel event and completes cleanly
            cand = CandidateSource(
                provider="local_conversion",
                local_source_path=str(src_wav),
                title="Lifecycle Song",
                artist="QA",
                codec="wav",
                bitrate_kbps=1411,
                sample_rate_hz=44100,
                origin_classification="LOSSLESS_SOURCE",
                verified_source=True,
            )
            j_cancel = studio.enqueue_job(s, track_id=None, candidate=cand, profile="ORIGINAL")
            studio.cancel_job(j_cancel.id, s)
            studio.prepare_retry(j_cancel.id, s)
            res_retry = await studio.run_job(j_cancel.id, lambda: Session(eng))
            assert res_retry is not None and res_retry.status == "COMPLETED"

            # Pause queued -> resume (no live task -> QUEUED) -> run_job completes cleanly
            j_pause = studio.enqueue_job(s, track_id=None, candidate=cand, profile="ORIGINAL")
            paused = studio.pause_job(j_pause.id, s)
            assert paused is not None and paused.status == "PAUSED"
            resumed = studio.resume_job(j_pause.id, s)
            assert resumed is not None and resumed.status == "QUEUED"
            res_resumed = await studio.run_job(j_pause.id, lambda: Session(eng))
            assert res_resumed is not None and res_resumed.status == "COMPLETED"
    finally:
        eng.dispose()
