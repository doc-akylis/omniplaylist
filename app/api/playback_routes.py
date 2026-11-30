"""Playback API routes: capabilities, source resolution, play history events, and queue optimization."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session

from app.core.auth import require_admin, require_read_access
from app.core.database import get_session
from app.core.models import UnifiedTrack
from app.engines.playback_service import (
    PlaybackEventRequest,
    QueueOptimizeRequest,
    get_playback_service,
)

router = APIRouter(prefix="/playback", tags=["OmniPlaylist 2.2 Playback Backend"])


@router.get("/capabilities", dependencies=[Depends(require_read_access)])
def get_playback_capabilities() -> dict[str, Any]:
    """Return verified playback, metadata, preview, full stream, proxy, and Range capabilities per provider."""
    svc = get_playback_service()
    caps = svc.capabilities_registry.list_capabilities()
    return {
        "total": len(caps),
        "providers": [c.model_dump(mode="json") for c in caps],
    }


@router.get("/resolve/{track_id}", dependencies=[Depends(require_read_access)])
def resolve_track_playback(
    track_id: int,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Resolve local, preview, stream, unavailable, and metadata-only sources for a track safely."""
    track = session.get(UnifiedTrack, track_id)
    if not track:
        raise HTTPException(status_code=404, detail="Track not found")
    svc = get_playback_service()
    return svc.resolve_track_sources(session, track).model_dump(mode="json")


@router.post("/tracks/{track_id}/played")
def record_track_played(
    track_id: int,
    payload: PlaybackEventRequest,
    auth_actor: str = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Record a validated real playback event into UserHistory without duplicate inflation."""
    svc = get_playback_service()
    try:
        return svc.record_playback_event(session, track_id, payload, actor=auth_actor)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/queue/optimize", dependencies=[Depends(require_read_access)])
def optimize_playback_queue(
    payload: QueueOptimizeRequest,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Suggest harmonic queue ordering for library tracks without altering saved playlists."""
    svc = get_playback_service()
    try:
        return svc.optimize_playback_queue(session, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
