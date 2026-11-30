"""Playback API routes: capabilities, source resolution, engine state, sessions, queue, and history."""

from __future__ import annotations

import hashlib
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, select

from app.core.auth import ADMIN_SESSION_COOKIE, require_admin, require_read_access
from app.core.database import get_session
from app.core.models import UnifiedTrack
from app.engines.playback import (
    DuplicatePolicy,
    InvalidStateTransitionError,
    PlaybackErrorCategory,
    QualityPreference,
    RepeatMode,
    get_playback_engine,
)
from app.engines.playback_service import (
    PlaybackEventRequest,
    QueueOptimizeRequest,
    get_playback_service,
)

router = APIRouter(prefix="/playback", tags=["OmniPlaylist 2.2 Playback Backend"])


class PlayStartRequest(BaseModel):
    """Request to start resolving and playing a track via the central PlaybackEngine."""

    model_config = ConfigDict(extra="forbid")

    track_id: int = Field(..., ge=1)
    source_id: str | None = Field(default=None, max_length=80)
    preference: QualityPreference = QualityPreference.LOSSLESS_FIRST
    auto_play: bool = True
    idempotency_key: str | None = Field(default=None, max_length=128)


class SessionTransitionRequest(BaseModel):
    """State lifecycle, progress report, or failure recovery action on an existing playback session."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["play", "pause", "resume", "buffering", "progress", "report_failure"]
    played_seconds: float | None = Field(default=None, ge=0.0)
    duration_seconds: float | None = Field(default=None, gt=0.0)
    progress_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    completed: bool = False
    error_category: PlaybackErrorCategory | None = None
    status_code: int | None = Field(default=None, ge=100, le=599)
    retry_after: str | None = Field(default=None, max_length=64)
    error_message: str | None = Field(default=None, max_length=300)


class PlaybackStopRequest(BaseModel):
    """Optional session-scoped stop request."""

    model_config = ConfigDict(extra="forbid")

    session_id: str | None = Field(default=None, max_length=64)


class QueueItemsRequest(BaseModel):
    """Insert tracks or copy a library playlist into the independent playback queue."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["add", "play_next", "insert_priority", "play_now", "load_playlist"]
    track_ids: list[int] = Field(default_factory=list, max_length=200)
    playlist_id: int | None = Field(default=None, ge=1)
    duplicate_policy: DuplicatePolicy | None = None
    replace: bool = True


class QueueReorderRequest(BaseModel):
    """Reorder items in the playback queue by index or explicit ordered track_ids."""

    model_config = ConfigDict(extra="forbid")

    from_index: int | None = Field(default=None, ge=0)
    to_index: int | None = Field(default=None, ge=0)
    ordered_track_ids: list[int] | None = Field(default=None, max_length=200)


class QueueControlRequest(BaseModel):
    """Control playback queue navigation, shuffle, repeat, and clearing."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["next", "previous", "shuffle", "repeat", "clear"]
    enabled: bool | None = None
    repeat_mode: RepeatMode | None = None
    force_advance: bool = True
    seed: int | None = None


def _resolve_actor(request: Request) -> str:
    """Derive non-secret isolated actor key from HttpOnly session cookie or local owner fallback."""
    session_cookie = request.cookies.get(ADMIN_SESSION_COOKIE)
    if session_cookie and session_cookie.strip():
        digest = hashlib.sha256(session_cookie.strip().encode("utf-8")).hexdigest()[:16]
        return f"session:{digest}"
    return "local_owner"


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
    preference: QualityPreference = Query(default=QualityPreference.LOSSLESS_FIRST),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Resolve local, preview, stream, unavailable, and metadata-only sources plus deterministic selection ranking."""
    track = session.get(UnifiedTrack, track_id)
    if not track:
        raise HTTPException(status_code=404, detail="Track not found")
    svc = get_playback_service()
    engine = get_playback_engine()
    res = svc.resolve_track_sources(session, track).model_dump(mode="json")
    selection = engine.source_manager.select_sources(session, track, preference=preference)
    res["selection"] = selection.model_dump(mode="json")
    return res


@router.post("/tracks/{track_id}/played", dependencies=[Depends(require_admin)])
def record_track_played(
    track_id: int,
    payload: PlaybackEventRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Record a validated real playback event into UserHistory without duplicate inflation."""
    actor = _resolve_actor(request)
    svc = get_playback_service()
    engine = get_playback_engine()
    managed = None
    clean_sid = (payload.session_id or "").strip() or None
    if clean_sid is not None:
        try:
            managed = engine.session_manager.get_session(clean_sid, actor=actor)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if managed is not None:
            if managed.track_id != track_id:
                raise HTTPException(status_code=409, detail="Sessão de reprodução pertence a outra faixa.")
            if not managed.active:
                engine.metrics.inc("stale_events_ignored")
                return {
                    "recorded": False,
                    "qualified": False,
                    "deduplicated": False,
                    "stale": True,
                    "track_id": track_id,
                    "reason": "Evento atrasado ignorado para sessão já encerrada.",
                }
    try:
        res = svc.record_playback_event(session, track_id, payload, actor=actor)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if managed is not None and res.get("recorded"):
        engine.session_manager.mark_history_recorded(managed.session_id)
        engine.metrics.inc("history_events_recorded")
    return res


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


@router.get("/state", dependencies=[Depends(require_read_access)])
def get_playback_state(request: Request) -> dict[str, Any]:
    """Return current PlaybackEngine state, active session, independent queue, and recent transitions."""
    actor = _resolve_actor(request)
    return get_playback_engine().get_state_snapshot(actor)


@router.get("/diagnostics", dependencies=[Depends(require_read_access)])
def get_playback_diagnostics(request: Request) -> dict[str, Any]:
    """Return secret-free PlaybackEngine metrics, provider circuit-breaker stats, and actor-isolated events."""
    actor = _resolve_actor(request)
    return get_playback_engine().get_diagnostics_snapshot(actor)


@router.get("/sessions/{session_id}", dependencies=[Depends(require_read_access)])
def get_playback_session(
    request: Request,
    session_id: str = Path(..., min_length=1, max_length=64),
) -> dict[str, Any]:
    """Return isolated playback session metadata and diagnostic errors for the owning actor."""
    actor = _resolve_actor(request)
    try:
        sess = get_playback_engine().session_manager.require_session_access(session_id, actor)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"session": sess.model_dump(mode="json")}


@router.post("/play", dependencies=[Depends(require_admin)])
async def start_playback(
    payload: PlayStartRequest,
    request: Request,
    db_session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Start or switch playback for track_id through the central state machine and source manager."""
    actor = _resolve_actor(request)
    engine = get_playback_engine()
    try:
        return await engine.request_play(
            db_session,
            actor=actor,
            track_id=payload.track_id,
            source_id=payload.source_id,
            preference=payload.preference,
            auto_play=payload.auto_play,
            request_origin="api",
            idempotency_key=payload.idempotency_key,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/sessions/{session_id}/transition", dependencies=[Depends(require_admin)])
async def transition_playback_session(
    payload: SessionTransitionRequest,
    request: Request,
    session_id: str = Path(..., min_length=1, max_length=64),
    db_session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Execute a validated state transition, progress report, or failure recovery on an active session."""
    actor = _resolve_actor(request)
    engine = get_playback_engine()
    try:
        if payload.action == "play":
            return engine.mark_playing(actor=actor, session_id=session_id)
        if payload.action == "pause":
            return engine.pause(actor=actor, session_id=session_id)
        if payload.action == "resume":
            return engine.resume(actor=actor, session_id=session_id)
        if payload.action == "buffering":
            return engine.mark_buffering(actor=actor, session_id=session_id)
        if payload.action == "progress":
            return engine.report_progress(
                db_session,
                actor=actor,
                session_id=session_id,
                played_seconds=payload.played_seconds or 0.0,
                duration_seconds=payload.duration_seconds,
                progress_ratio=payload.progress_ratio,
                completed=payload.completed,
            )
        return await engine.handle_failure(
            db_session,
            actor=actor,
            session_id=session_id,
            category=payload.error_category,
            status_code=payload.status_code,
            retry_after_header=payload.retry_after,
            message=payload.error_message,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/stop", dependencies=[Depends(require_admin)])
def stop_playback(
    request: Request,
    payload: PlaybackStopRequest | None = None,
) -> dict[str, Any]:
    """Stop active playback cleanly and close the active session."""
    actor = _resolve_actor(request)
    engine = get_playback_engine()
    try:
        return engine.stop(actor=actor, session_id=payload.session_id if payload else None)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/queue", dependencies=[Depends(require_read_access)])
def get_playback_queue(request: Request) -> dict[str, Any]:
    """Return the independent in-memory playback queue for the current actor."""
    actor = _resolve_actor(request)
    snap = get_playback_engine().get_queue(actor).snapshot()
    return snap.model_dump(mode="json")


@router.post("/queue/items", dependencies=[Depends(require_admin)])
async def modify_playback_queue_items(
    payload: QueueItemsRequest,
    request: Request,
    db_session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Add, prioritize, play next, play now, or copy a library playlist into the playback queue."""
    actor = _resolve_actor(request)
    engine = get_playback_engine()

    if payload.action == "load_playlist":
        if payload.playlist_id is None:
            raise HTTPException(status_code=400, detail="playlist_id é obrigatório para action='load_playlist'.")
        try:
            snap = engine.queue_load_playlist(
                db_session,
                actor=actor,
                playlist_id=payload.playlist_id,
                replace=payload.replace,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return snap.model_dump(mode="json")

    if not payload.track_ids:
        raise HTTPException(status_code=400, detail="Informe ao menos um track_id válido.")

    existing = set(db_session.exec(select(UnifiedTrack.id).where(UnifiedTrack.id.in_(payload.track_ids))).all())
    missing = [tid for tid in payload.track_ids if tid not in existing]
    if missing:
        raise HTTPException(status_code=404, detail=f"Faixa(s) não encontrada(s): {missing}")

    if payload.action == "add":
        snap = engine.queue_add(actor=actor, track_ids=payload.track_ids, duplicate_policy=payload.duplicate_policy)
        return snap.model_dump(mode="json")
    if payload.action == "play_next":
        snap = engine.queue_play_next(
            actor=actor,
            track_id=payload.track_ids[0],
            duplicate_policy=payload.duplicate_policy,
        )
        return snap.model_dump(mode="json")
    if payload.action == "insert_priority":
        snap = engine.queue_insert_priority(
            actor=actor,
            track_id=payload.track_ids[0],
            duplicate_policy=payload.duplicate_policy,
        )
        return snap.model_dump(mode="json")

    # action == "play_now"
    try:
        return await engine.queue_play_now(db_session, actor=actor, track_id=payload.track_ids[0])
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/queue/items/{item_id}", dependencies=[Depends(require_admin)])
def remove_playback_queue_item(
    request: Request,
    item_id: str = Path(..., min_length=1, max_length=64),
) -> dict[str, Any]:
    """Remove an item by item_id from the actor's playback queue."""
    actor = _resolve_actor(request)
    removed, snap = get_playback_engine().queue_remove_item(actor=actor, item_id=item_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"Item '{item_id}' não encontrado na fila.")
    return snap.model_dump(mode="json")


@router.put("/queue/reorder", dependencies=[Depends(require_admin)])
def reorder_playback_queue(payload: QueueReorderRequest, request: Request) -> dict[str, Any]:
    """Reorder items in the playback queue without modifying any persisted playlist."""
    actor = _resolve_actor(request)
    try:
        snap = get_playback_engine().queue_reorder(
            actor=actor,
            from_index=payload.from_index,
            to_index=payload.to_index,
            ordered_track_ids=payload.ordered_track_ids,
        )
    except (IndexError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return snap.model_dump(mode="json")


@router.post("/queue/control", dependencies=[Depends(require_admin)])
async def control_playback_queue(
    payload: QueueControlRequest,
    request: Request,
    db_session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Control next, previous, shuffle, repeat mode, and clearing on the actor's queue."""
    actor = _resolve_actor(request)
    engine = get_playback_engine()

    if payload.action == "next":
        return await engine.next_track(db_session, actor=actor, force_advance=payload.force_advance)
    if payload.action == "previous":
        return await engine.previous_track(db_session, actor=actor, force_retreat=payload.force_advance)
    if payload.action == "shuffle":
        if payload.enabled is None:
            raise HTTPException(status_code=400, detail="enabled é obrigatório para action='shuffle'.")
        snap = engine.queue_set_shuffle(actor=actor, enabled=payload.enabled, seed=payload.seed)
        return snap.model_dump(mode="json")
    if payload.action == "repeat":
        if payload.repeat_mode is None:
            raise HTTPException(status_code=400, detail="repeat_mode é obrigatório para action='repeat'.")
        snap = engine.queue_set_repeat_mode(actor=actor, repeat_mode=payload.repeat_mode)
        return snap.model_dump(mode="json")

    snap = engine.queue_clear(actor=actor, stop_playback=False)
    return snap.model_dump(mode="json")
