"""OmniPlaylist 2.2 API routes: Multi-source Discovery, Provider Config/Health, Comparison, and Acquisition."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, select

from app.api.playback_routes import router as playback_router
from app.api.v21_routes import download_studio
from app.core.auth import require_admin, require_read_access
from app.core.credentials import (
    ALLOWED_ENV_CREDENTIAL_KEYS,
    CredentialValidationError,
    persist_env_credentials,
)
from app.core.database import engine, get_session
from app.core.matcher import TrackMatcher
from app.core.models import AcquisitionRecord
from app.engines.acquisition_engine import AcquisitionEngine
from app.engines.download_studio import InvalidStateTransitionError
from app.engines.music_search_engine import MusicSearchEngine
from app.engines.playback_service import get_playback_service
from app.engines.source_quality_comparator import SourceQualityComparator
from app.sources.registry import MusicSourceRegistry

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def _session_factory() -> Session:
    return Session(engine)


router = APIRouter(prefix="/api", tags=["OmniPlaylist 2.2 Discovery & Acquisition"])

source_registry = MusicSourceRegistry()
get_playback_service().capabilities_registry.source_registry = source_registry
source_comparator = SourceQualityComparator()
source_matcher = TrackMatcher()
music_search_engine = MusicSearchEngine(
    registry=source_registry,
    matcher=source_matcher,
    comparator=source_comparator,
)
acquisition_engine = AcquisitionEngine(
    search_engine=music_search_engine,
    comparator=source_comparator,
    download_studio=download_studio,
)


class SourceToggleRequest(BaseModel):
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=1, le=500)


class CredentialsSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    credentials: dict[str, str]


class ApproveJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_fingerprint: str | None = None


class DiscoverySearchRequest(BaseModel):
    query: str = ""
    search_type: str = "track"
    artist: str | None = None
    title: str | None = None
    album: str | None = None
    isrc: str | None = None
    provider_ids: list[str] | None = None
    limit_per_provider: int = Field(default=10, ge=1, le=30)
    only_downloadable: bool = False
    use_cache: bool = True


class BatchDiscoveryRequest(BaseModel):
    queries: list[str]
    search_type: str = "track"
    only_downloadable: bool = False
    limit_per_provider: int = Field(default=6, ge=1, le=20)


class AutoAcquisitionRequest(BaseModel):
    query: str = ""
    artist: str | None = None
    title: str | None = None
    album: str | None = None
    isrc: str | None = None
    search_type: str = "track"
    provider_ids: list[str] | None = None
    mode: str = "ASK_BEFORE_PAID"
    profile: str = "ORIGINAL"
    target_sample_rate_hz: int | None = None
    track_id: int | None = None
    preferred_provider_id: str | None = None
    preferred_source_item_id: str | None = None
    group_payload: dict[str, Any] | None = None
    allow_downgrade_or_same: bool = False


class BatchAcquisitionRequest(BaseModel):
    items: list[dict[str, Any]]
    mode: str = "ASK_BEFORE_PAID"
    profile: str = "ORIGINAL"


@router.get("/sources", dependencies=[Depends(require_read_access)])
async def list_sources(session: Session = Depends(get_session)) -> dict[str, Any]:
    """List all registered discovery, preview, authorized, and commercial adapters with safe auth flags."""
    providers = source_registry.list_providers(session)
    return {
        "total": len(providers),
        "providers": providers,
        "credential_keys": sorted(ALLOWED_ENV_CREDENTIAL_KEYS),
    }


@router.patch("/sources/{provider_id}", dependencies=[Depends(require_admin)])
async def update_source_config(
    provider_id: str,
    body: SourceToggleRequest,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Enable/disable or adjust priority of a registered provider."""
    if not source_registry.get_adapter(provider_id):
        raise HTTPException(status_code=404, detail=f"Provedor não encontrado: '{provider_id}'.")
    try:
        cfg = source_registry.set_provider_config(
            session=session,
            provider_id=provider_id,
            enabled=body.enabled,
            priority=body.priority,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "provider_id": cfg.provider_id,
        "enabled": cfg.enabled,
        "priority": cfg.priority,
    }


@router.post("/sources/{provider_id}/health-check", dependencies=[Depends(require_admin)])
async def health_check_source(
    provider_id: str,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Run live health check against a single source adapter."""
    if not source_registry.get_adapter(provider_id):
        raise HTTPException(status_code=404, detail=f"Provedor não encontrado: '{provider_id}'.")
    try:
        return await source_registry.run_health_check(session, provider_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/sources/credentials", dependencies=[Depends(require_admin)])
async def save_source_credentials(
    body: CredentialsSaveRequest,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Validate and atomically persist API keys to .env (never returned in plaintext or written to SQLite)."""
    try:
        updated_keys = persist_env_credentials(Path(BASE_DIR) / ".env", body.credentials)
    except CredentialValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    source_registry.refresh_defaults()
    return {
        "updated_keys": updated_keys,
        "providers": source_registry.list_providers(session),
    }


@router.post("/discovery/search", dependencies=[Depends(require_admin)])
async def discovery_search(
    body: DiscoverySearchRequest,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Search simultaneously across all enabled providers, group by version, and compare audio quality."""
    return await music_search_engine.search(
        query=body.query,
        session=session,
        search_type=body.search_type,
        artist=body.artist,
        title=body.title,
        album=body.album,
        isrc=body.isrc,
        provider_ids=body.provider_ids,
        limit_per_provider=body.limit_per_provider,
        only_downloadable=body.only_downloadable,
        use_cache=body.use_cache,
    )


@router.post("/discovery/search/batch", dependencies=[Depends(require_admin)])
async def discovery_batch_search(
    body: BatchDiscoveryRequest,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Execute concurrent discovery across multiple track queries."""
    results = await music_search_engine.batch_search(
        queries=body.queries[:25],
        session=session,
        search_type=body.search_type,
        only_downloadable=body.only_downloadable,
        limit_per_provider=body.limit_per_provider,
    )
    return {"total": len(results), "results": results}


@router.post("/acquisition/auto", dependencies=[Depends(require_admin)])
async def acquire_track_auto(
    body: AutoAcquisitionRequest,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Automatically select best authorized source (or hold commercial for approval) and queue DownloadJob."""
    result = await acquisition_engine.acquire_track(
        session=session,
        query=body.query,
        artist=body.artist,
        title=body.title,
        album=body.album,
        isrc=body.isrc,
        search_type=body.search_type,
        provider_ids=body.provider_ids,
        mode=body.mode,
        profile=body.profile,
        target_sample_rate_hz=body.target_sample_rate_hz,
        track_id=body.track_id,
        preferred_provider_id=body.preferred_provider_id,
        preferred_source_item_id=body.preferred_source_item_id,
        group_payload=body.group_payload,
        allow_downgrade_or_same=body.allow_downgrade_or_same,
        execute_now=False,
    )
    job = result.get("job")
    if job and job.get("status") == "QUEUED":
        download_studio.start_job_background(job["id"], _session_factory)
    return result


@router.post("/acquisition/batch", dependencies=[Depends(require_admin)])
async def acquire_tracks_batch(
    body: BatchAcquisitionRequest,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Batch discover and acquire multiple tracks; starts QUEUED free jobs in background."""
    summary = await acquisition_engine.acquire_batch(
        items=body.items[:30],
        session=session,
        mode=body.mode,
        profile=body.profile,
        execute_now=False,
    )
    for item in summary["items"]:
        job = item.get("job")
        if job and job.get("status") == "QUEUED":
            download_studio.start_job_background(job["id"], _session_factory)
    return summary


@router.post("/acquisition/jobs/{job_id}/approve", dependencies=[Depends(require_admin)])
async def approve_commercial_job(
    job_id: int,
    body: ApproveJobRequest | None = None,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Approve an AWAITING_APPROVAL commercial acquisition job and launch it."""
    try:
        res = await acquisition_engine.approve_and_start_job(
            job_id=job_id,
            session=session,
            execute_now=False,
            expected_fingerprint=body.expected_fingerprint if body else None,
        )
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job = res.get("job")
    if job and job.get("status") == "QUEUED":
        download_studio.start_job_background(job["id"], _session_factory)
    return res


@router.get("/acquisition/records", dependencies=[Depends(require_read_access)])
async def list_acquisition_records(
    limit: int = Query(50, ge=1, le=500),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """List multi-source acquisition decision & provenance audit records."""
    rows = session.exec(select(AcquisitionRecord).order_by(AcquisitionRecord.created_at.desc()).limit(limit)).all()
    return {
        "total": len(rows),
        "records": [r.model_dump(mode="json") for r in rows],
    }


router.include_router(playback_router)
