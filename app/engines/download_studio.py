import asyncio
import hashlib
import json
import os
import re
import shutil
import stat
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from sqlmodel import Session, select

from app.config import get_settings
from app.core.models import AcquisitionRecord, AudioProvenance, DownloadJob, UnifiedTrack
from app.core.security import (
    ALLOWED_AUDIO_EXTENSIONS,
    MAX_DOWNLOAD_BYTES,
    SecurityValidationError,
    build_safe_async_client,
    compute_sha256,
    has_traversal_segment,
    is_symlink_or_junction,
    open_authorized_audio_fd,
    safe_join_path,
    validate_audio_magic_bytes,
    validate_authorized_audio_path_with_identity,
    validate_external_url,
)
from app.engines.audio_quality_intelligence import AudioQualityIntelligenceEngine
from app.engines.conversion_engine import ConversionEngine
from app.engines.tagging_engine import TaggingEngine
from app.engines.technical_analysis import TechnicalAnalysisEngine
from app.engines.upgrade_engine import CandidateSource, UpgradeEngine

VALID_JOB_TRANSITIONS: dict[str, set[str]] = {
    "AWAITING_APPROVAL": {"QUEUED", "CANCELLED", "FAILED"},
    "QUEUED": {"DOWNLOADING", "VALIDATING", "PAUSED", "CANCELLED", "FAILED"},
    "DOWNLOADING": {"VALIDATING", "CONVERTING", "PAUSED", "QUEUED", "CANCELLED", "FAILED"},
    "PAUSED": {"DOWNLOADING", "QUEUED", "CANCELLED", "FAILED"},
    "VALIDATING": {"CONVERTING", "TAGGING", "ANALYZING", "QUEUED", "CANCELLED", "FAILED"},
    "CONVERTING": {"TAGGING", "ANALYZING", "QUEUED", "CANCELLED", "FAILED"},
    "TAGGING": {"ANALYZING", "QUEUED", "CANCELLED", "FAILED"},
    "ANALYZING": {"COMPLETED", "QUEUED", "CANCELLED", "FAILED"},
    "FAILED": {"QUEUED", "CANCELLED"},
    "CANCELLED": {"QUEUED"},
    "COMPLETED": set(),
}


class InvalidStateTransitionError(ValueError):
    """Raised when a DownloadJob state transition violates the formal state machine."""


def transition_job_state(job: DownloadJob, target_status: str, stage: str | None = None) -> None:
    """Validate and apply a formal DownloadJob state machine transition."""
    current = (job.status or "QUEUED").upper()
    target = target_status.upper()
    if current != target:
        allowed = VALID_JOB_TRANSITIONS.get(current, set())
        if target not in allowed:
            raise InvalidStateTransitionError(f"Transição inválida de DownloadJob #{job.id}: {current} -> {target}")
    job.status = target
    job.current_stage = stage or target
    job.updated_at = datetime.now(UTC)


def compute_approval_fingerprint(
    provider: str,
    source_item_id: str | None,
    source_url: str | None,
    estimated_cost_label: str | None,
    declared_codec: str | None,
    declared_bitrate_kbps: int | None,
    track_id: int | None,
    source_path: str | None = None,
    license_info: str | None = None,
    profile: str | None = None,
    target_sample_rate_hz: int | None = None,
) -> str:
    """Compute a stable SHA-256 fingerprint binding commercial approval to exact terms."""
    payload = {
        "provider": (provider or "").strip().lower(),
        "source_item_id": source_item_id or "",
        "source_url": source_url or "",
        "source_path": source_path or "",
        "estimated_cost_label": estimated_cost_label or "",
        "license_info": license_info or "",
        "profile": (profile or "").strip().upper(),
        "target_sample_rate_hz": target_sample_rate_hz,
        "declared_codec": (declared_codec or "").strip().lower(),
        "declared_bitrate_kbps": declared_bitrate_kbps,
        "track_id": track_id,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


_COMMERCIAL_PROVIDER_ALIASES: frozenset[str] = frozenset(
    {
        "qobuz",
        "qobuz_partner",
        "sevendigital",
        "7digital",
        "rights_foundry",
        "tidal",
        "commercial",
        "beatport",
    }
)
_COMMERCIAL_URL_DOMAINS: tuple[str, ...] = (
    "qobuz.com",
    "7digital.com",
    "tidal.com",
    "beatport.com",
    "rightsfoundry.com",
    "junodownload.com",
)
_LOCAL_PROVIDER_IDS: frozenset[str] = frozenset({"local_conversion", "local_file", "local"})
_PROVIDER_CATEGORY_CACHE: dict[str, str] | None = None


def _get_provider_category_map() -> dict[str, str]:
    """Lazily resolve registered adapter categories without introducing circular imports."""
    global _PROVIDER_CATEGORY_CACHE
    if _PROVIDER_CATEGORY_CACHE is not None:
        return _PROVIDER_CATEGORY_CACHE
    try:
        from app.sources.registry import MusicSourceRegistry

        reg = MusicSourceRegistry()
        _PROVIDER_CATEGORY_CACHE = {
            ad.provider_id.lower(): ad.capabilities().category.value for ad in reg.all_adapters()
        }
    except Exception:
        _PROVIDER_CATEGORY_CACHE = {}
    return _PROVIDER_CATEGORY_CACHE


@dataclass(frozen=True)
class CommercialPolicyDecision:
    """Centralized authorization classification for download/conversion jobs."""

    classification: (
        str  # FREE_AUTHORIZED | LOCAL_CONVERSION | COMMERCIAL_REQUIRES_APPROVAL | UNCLASSIFIED_REVIEW_REQUIRED
    )
    requires_approval: bool
    reason: str


def classify_acquisition_policy(
    provider: str | None,
    source_url: str | None = None,
    local_source_path: str | None = None,
    estimated_cost_label: str | None = None,
    explicit_requires_approval: bool = False,
    verified_source: bool = True,
) -> CommercialPolicyDecision:
    """Centralize commercial and review-gating classification across all acquisition paths."""
    prov_norm = (provider or "").strip().lower()
    has_cost = bool((estimated_cost_label or "").strip())
    url_host = (urlparse((source_url or "").strip()).hostname or "").strip().lower().rstrip(".") if source_url else ""
    is_commercial_domain = any(url_host == dom or url_host.endswith(f".{dom}") for dom in _COMMERCIAL_URL_DOMAINS)

    cat_map = _get_provider_category_map()
    reg_category = cat_map.get(prov_norm)

    if (
        explicit_requires_approval
        or has_cost
        or prov_norm in _COMMERCIAL_PROVIDER_ALIASES
        or is_commercial_domain
        or reg_category == "COMMERCIAL_DELIVERY"
    ):
        cost_detail = f" ({estimated_cost_label})" if has_cost else ""
        return CommercialPolicyDecision(
            classification="COMMERCIAL_REQUIRES_APPROVAL",
            requires_approval=True,
            reason=f"Fonte comercial '{prov_norm or 'unknown'}'{cost_detail} exige aprovação explícita do usuário.",
        )

    if local_source_path and not source_url and prov_norm in (*_LOCAL_PROVIDER_IDS, "authorized_url", ""):
        return CommercialPolicyDecision(
            classification="LOCAL_CONVERSION",
            requires_approval=False,
            reason="Conversão/processamento de arquivo local autorizado.",
        )

    if reg_category == "AUTHORIZED_DOWNLOAD" and verified_source:
        return CommercialPolicyDecision(
            classification="FREE_AUTHORIZED",
            requires_approval=False,
            reason=f"Provedor autorizado gratuito registrado ('{prov_norm}').",
        )

    if prov_norm == "authorized_url" and source_url and verified_source:
        return CommercialPolicyDecision(
            classification="FREE_AUTHORIZED",
            requires_approval=False,
            reason="URL direta explicitamente submetida como fonte autorizada.",
        )

    return CommercialPolicyDecision(
        classification="UNCLASSIFIED_REVIEW_REQUIRED",
        requires_approval=True,
        reason=(
            f"Origem '{prov_norm or 'desconhecida'}' sem classificação comercial/gratuita confiável; "
            "execução automática bloqueada para revisão explícita."
        ),
    )


def verify_job_approval_integrity(job: DownloadJob) -> tuple[bool, str]:
    """Verify commercial approval fingerprint matches current DownloadJob terms (fail-closed)."""
    if not job.approval_fingerprint or not job.approved_conditions_json:
        return False, f"Fingerprint ou condições comerciais ausentes no job #{job.id}; aprovação bloqueada."
    try:
        conds = json.loads(job.approved_conditions_json)
    except Exception:
        return False, f"Condições comerciais corrompidas no job #{job.id}."
    if not isinstance(conds, dict):
        return False, f"Formato inválido de condições comerciais no job #{job.id}."

    live_fp = compute_approval_fingerprint(
        provider=job.provider,
        source_item_id=job.source_item_id,
        source_url=job.source_url,
        estimated_cost_label=job.estimated_cost_label,
        declared_codec=conds.get("declared_codec"),
        declared_bitrate_kbps=conds.get("declared_bitrate_kbps"),
        track_id=job.track_id,
        source_path=job.source_path,
        license_info=job.license_info,
        profile=job.profile,
        target_sample_rate_hz=job.target_sample_rate_hz,
    )
    if live_fp != job.approval_fingerprint:
        return False, f"Condições comerciais do job #{job.id} foram alteradas após criação; aprovação bloqueada."
    return True, "ok"


def _copy_local_audio_safely(
    resolved_src: Path,
    dest: Path,
    max_bytes: int,
    cancel_event: asyncio.Event,
    allowed_dirs: list[Path] | None = None,
    expected_identity: tuple[int, int] | None = None,
) -> int:
    """Copy a validated regular local audio file safely while limiting size and preventing TOCTOU swaps."""
    effective_dirs = allowed_dirs if allowed_dirs is not None else get_settings().authorized_media_dirs()
    fd = open_authorized_audio_fd(resolved_src, effective_dirs, expected_identity=expected_identity)
    copied = 0
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SecurityValidationError("O caminho informado não é um arquivo regular.")
        if st.st_size <= 0:
            raise SecurityValidationError("Arquivo de origem local está vazio.")
        if st.st_size > max_bytes:
            max_mb = max(1, max_bytes // (1024 * 1024))
            raise SecurityValidationError(f"Arquivo de origem local excede o limite de segurança ({max_mb} MB).")

        with os.fdopen(fd, "rb") as src_fh:
            fd = -1  # Ownership transferred to FileIO
            with open(dest, "wb") as dst_fh:
                while True:
                    if cancel_event.is_set():
                        raise RuntimeError("Job cancelado pelo usuário.")
                    chunk = src_fh.read(65536)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > max_bytes:
                        max_mb = max(1, max_bytes // (1024 * 1024))
                        raise SecurityValidationError(
                            f"Arquivo de origem local excedeu o limite máximo durante cópia ({max_mb} MB)."
                        )
                    dst_fh.write(chunk)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    finally:
        if fd >= 0:
            os.close(fd)

    ok_magic, detail = validate_audio_magic_bytes(dest)
    if not ok_magic:
        dest.unlink(missing_ok=True)
        raise SecurityValidationError(f"Conteúdo do arquivo copiado falhou na validação de áudio: {detail}")
    return copied


class BaseAcquisitionProvider(ABC):
    """Pluggable interface for authorized audio source acquisition (no DRM/paywall bypass)."""

    provider_name: str = "base"

    @abstractmethod
    async def acquire(
        self,
        job: DownloadJob,
        temp_dir: Path,
        progress_cb: Callable[[float, float | None, float | None, int | None], None],
        cancel_event: asyncio.Event,
        pause_event: asyncio.Event,
    ) -> tuple[Path | None, str | None]:
        """Download or stage source audio into temp_dir. Returns (staged_path, error_message)."""
        pass


class AuthorizedSourceProvider(BaseAcquisitionProvider):
    """Acquires audio from authorized HTTP/HTTPS direct URLs or local files without DRM bypass."""

    provider_name: str = "authorized_url"

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 60.0,
        max_local_bytes: int = MAX_DOWNLOAD_BYTES,
        allowed_media_dirs: list[Path] | None = None,
    ):
        self._transport = transport
        self.timeout = timeout
        self.max_local_bytes = max_local_bytes
        self._allowed_media_dirs = allowed_media_dirs

    async def acquire(
        self,
        job: DownloadJob,
        temp_dir: Path,
        progress_cb: Callable[[float, float | None, float | None, int | None], None],
        cancel_event: asyncio.Event,
        pause_event: asyncio.Event,
    ) -> tuple[Path | None, str | None]:
        temp_dir.mkdir(parents=True, exist_ok=True)

        # Enforce approval gate universally before either local staging or HTTP download
        if job.requires_approval and not job.approved_by_user:
            return (
                None,
                "Aquisição comercial bloqueada: aprovação explícita do usuário obrigatória antes do download.",
            )

        # 1. Local file source staging (strict media path containment, symlink, size, and magic-byte validation)
        if job.source_path:
            allowed_dirs = (
                self._allowed_media_dirs
                if self._allowed_media_dirs is not None
                else get_settings().authorized_media_dirs()
            )
            try:
                resolved_src, _, expected_identity = validate_authorized_audio_path_with_identity(
                    job.source_path,
                    allowed_dirs,
                    check_magic_bytes=True,
                )
            except FileNotFoundError:
                return None, f"Arquivo de origem local não encontrado: {job.source_path}"
            except SecurityValidationError as sec_err:
                return None, f"Arquivo de origem local rejeitado pela política de segurança: {sec_err}"
            except OSError as os_err:
                return None, f"Falha ao inspecionar arquivo de origem local: {os_err}"

            try:
                dest = safe_join_path(temp_dir, f"job_{job.id}_src{resolved_src.suffix.lower()}")
                copied = await asyncio.to_thread(
                    _copy_local_audio_safely,
                    resolved_src,
                    dest,
                    self.max_local_bytes,
                    cancel_event,
                    allowed_dirs,
                    expected_identity,
                )
            except SecurityValidationError as sec_err:
                return None, f"Arquivo de origem local rejeitado pela política de segurança: {sec_err}"
            except Exception as exc:
                return None, f"Falha no staging local seguro: {exc}"

            progress_cb(0.45, None, 0.0, copied)
            return dest, None

        # 2. Authorized HTTP/HTTPS source URL

        url = (job.source_url or "").strip()
        if not url:
            return (
                None,
                "Nenhuma URL autorizada ou arquivo local fornecido; "
                "APIs de catálogo sem áudio completo não podem ser baixadas.",
            )

        try:
            current_url = validate_external_url(url)
        except SecurityValidationError as sec_err:
            return None, f"URL rejeitada pela política de segurança: {sec_err}"

        raw_ext = Path(current_url.split("?")[0]).suffix.lower()
        ext = raw_ext if raw_ext in ALLOWED_AUDIO_EXTENSIONS else ".audio"
        try:
            dest = safe_join_path(temp_dir, f"job_{job.id}_dl{ext}")
        except SecurityValidationError as sec_err:
            return None, f"Caminho de destino inseguro: {sec_err}"

        try:
            async with build_safe_async_client(
                timeout=self.timeout,
                transport=self._transport,
            ) as client:
                max_hops = 5
                hops = 0
                while True:
                    async with client.stream("GET", current_url) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308):
                            if hops >= max_hops:
                                return None, "Número máximo de redirecionamentos HTTP excedido."
                            loc = resp.headers.get("Location")
                            if not loc:
                                return None, "Redirecionamento HTTP sem cabeçalho Location."
                            next_url = urljoin(current_url, loc)
                            try:
                                current_url = validate_external_url(next_url)
                            except SecurityValidationError as sec_err:
                                return (
                                    None,
                                    f"Redirecionamento bloqueado pela política anti-SSRF: {sec_err}",
                                )
                            hops += 1
                            continue

                        if resp.status_code != 200:
                            return None, f"Fonte retornou HTTP {resp.status_code}."

                        content_type = resp.headers.get("Content-Type")
                        total_bytes = int(resp.headers.get("Content-Length") or 0) or None
                        if total_bytes and total_bytes > MAX_DOWNLOAD_BYTES:
                            return (
                                None,
                                f"Arquivo excede o limite de segurança ({MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB).",
                            )

                        downloaded = 0
                        started = time.monotonic()
                        early_abort_msg: str | None = None

                        with open(dest, "wb") as f:
                            async for chunk in resp.aiter_bytes(chunk_size=32768):
                                while pause_event.is_set():
                                    if cancel_event.is_set():
                                        break
                                    await asyncio.sleep(0.15)
                                if cancel_event.is_set():
                                    early_abort_msg = "Download cancelado pelo usuário."
                                    break
                                if not chunk:
                                    continue
                                downloaded += len(chunk)
                                if downloaded > MAX_DOWNLOAD_BYTES:
                                    max_mb = MAX_DOWNLOAD_BYTES // (1024 * 1024)
                                    early_abort_msg = f"Download abortado: excedeu limite máximo de {max_mb} MB."
                                    break
                                f.write(chunk)
                                elapsed = max(0.001, time.monotonic() - started)
                                speed = downloaded / elapsed
                                eta = ((total_bytes - downloaded) / speed) if (total_bytes and speed > 0) else None
                                pct = min(0.55, (downloaded / total_bytes) * 0.55) if total_bytes else 0.30
                                progress_cb(pct, speed, eta, total_bytes)
                        if early_abort_msg is not None:
                            dest.unlink(missing_ok=True)
                            return None, early_abort_msg
                        break

            if not dest.exists() or dest.stat().st_size == 0:
                return None, "Arquivo baixado está vazio."

            valid_audio, magic_detail = validate_audio_magic_bytes(dest, content_type=content_type)
            if not valid_audio:
                dest.unlink(missing_ok=True)
                return None, f"Validação de assinatura binária falhou: {magic_detail}"

            return dest, None
        except Exception as e:
            if dest.exists():
                dest.unlink(missing_ok=True)
            return None, f"Falha na aquisição HTTP: {e}"


class DownloadStudioEngine:
    """Persistent, concurrent, non-blocking Download, Conversion, Validation, and Atomic Upgrade orchestrator."""

    SAFE_NAME_RE = re.compile(r'[\\/:*?"<>|]')

    def __init__(
        self,
        output_dir: Path | None = None,
        backup_dir: Path | None = None,
        temp_dir: Path | None = None,
        max_concurrent: int = 2,
        provider: BaseAcquisitionProvider | None = None,
        conversion_engine: ConversionEngine | None = None,
        tagging_engine: TaggingEngine | None = None,
        tech_engine: TechnicalAnalysisEngine | None = None,
        quality_engine: AudioQualityIntelligenceEngine | None = None,
        upgrade_engine: UpgradeEngine | None = None,
        ws_broadcast: Callable[[dict[str, Any]], Any] | None = None,
    ):
        settings = get_settings()
        self.output_dir = Path(output_dir or settings.DOWNLOAD_DIR)
        self.temp_dir = Path(temp_dir) if temp_dir else (self.output_dir / ".tmp")
        self.backup_dir = Path(backup_dir or Path("./backups/replaced_audio"))
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)

        self._semaphore = asyncio.Semaphore(max_concurrent)
        self.provider = provider or AuthorizedSourceProvider()
        self.conversion_engine = conversion_engine or ConversionEngine()
        self.tagging_engine = tagging_engine or TaggingEngine()
        self.tech_engine = tech_engine or TechnicalAnalysisEngine()
        self.quality_engine = quality_engine or AudioQualityIntelligenceEngine(tech_engine=self.tech_engine)
        self.upgrade_engine = upgrade_engine or UpgradeEngine()
        self.ws_broadcast = ws_broadcast

        self._cancel_events: dict[int, asyncio.Event] = {}
        self._pause_events: dict[int, asyncio.Event] = {}
        self._running_tasks: dict[int, asyncio.Task[Any]] = {}

    @classmethod
    def _sanitize_filename(cls, raw: str) -> str:
        clean = cls.SAFE_NAME_RE.sub("_", raw).strip()
        return clean[:120] or "track"

    def _append_log(self, job: DownloadJob, message: str) -> None:
        try:
            logs = json.loads(job.logs_json or "[]")
        except Exception:
            logs = []
        ts = datetime.now(UTC).strftime("%H:%M:%S")
        logs.append(f"[{ts}] {message}")
        job.logs_json = json.dumps(logs[-100:], ensure_ascii=False)

    async def _emit_progress(self, job: DownloadJob) -> None:
        if self.ws_broadcast:
            try:
                res = self.ws_broadcast(
                    {
                        "type": "download_job_update",
                        "job": job.model_dump(mode="json"),
                    }
                )
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                pass

    def recover_interrupted_jobs(self, session: Session) -> int:
        """Mark jobs left mid-flight from a prior crash/restart as FAILED so they can be retried cleanly."""
        active_states = (
            "SEARCHING",
            "QUEUED",
            "DOWNLOADING",
            "CONVERTING",
            "TAGGING",
            "ANALYZING",
            "VALIDATING",
        )
        jobs = session.exec(select(DownloadJob).where(DownloadJob.status.in_(active_states))).all()
        count = 0
        for job in jobs:
            job.status = "FAILED"
            job.current_stage = "INTERRUPTED"
            job.error_message = "Aplicação reiniciada durante a execução; pronto para retry."
            self._append_log(job, "Job interrompido no restart anterior; marcado para retry.")
            job.updated_at = datetime.now(UTC)
            session.add(job)
            count += 1
        if count:
            session.commit()
        return count

    def enqueue_job(
        self,
        session: Session,
        track_id: int | None,
        candidate: CandidateSource,
        profile: str = "ORIGINAL",
        target_sample_rate_hz: int | None = None,
        max_attempts: int = 3,
        allow_downgrade_or_same: bool = False,
        source_item_id: str | None = None,
        acquisition_mode: str = "manual",
        requires_approval: bool = False,
        approved_by_user: bool = False,
        estimated_cost_label: str | None = None,
        license_info: str | None = None,
    ) -> DownloadJob:
        """Validate upgrade decision and persist a new DownloadJob in SQLite."""
        track = session.get(UnifiedTrack, track_id) if track_id else None
        prov = (
            session.exec(select(AudioProvenance).where(AudioProvenance.track_id == track_id)).first()
            if track_id
            else None
        )
        eval_res = self.upgrade_engine.evaluate_upgrade(
            existing_track=track,
            candidate=candidate,
            requested_profile=profile,
            existing_provenance=prov,
        )

        policy = classify_acquisition_policy(
            provider=candidate.provider,
            source_url=candidate.source_url,
            local_source_path=candidate.local_source_path,
            estimated_cost_label=estimated_cost_label,
            explicit_requires_approval=requires_approval,
            verified_source=candidate.verified_source,
        )
        effective_requires_approval = bool(requires_approval or policy.requires_approval)
        if effective_requires_approval and not approved_by_user:
            initial_status = "AWAITING_APPROVAL"
            initial_stage = (
                "REVIEW_REQUIRED" if policy.classification == "UNCLASSIFIED_REVIEW_REQUIRED" else "AWAITING_APPROVAL"
            )
        else:
            initial_status = "QUEUED"
            initial_stage = "QUEUED"

        approval_fp = compute_approval_fingerprint(
            provider=candidate.provider,
            source_item_id=source_item_id,
            source_url=candidate.source_url,
            source_path=candidate.local_source_path,
            estimated_cost_label=estimated_cost_label,
            license_info=license_info,
            declared_codec=candidate.codec,
            declared_bitrate_kbps=candidate.bitrate_kbps,
            profile=profile.upper(),
            target_sample_rate_hz=target_sample_rate_hz,
            track_id=track_id,
        )
        approved_conditions = json.dumps(
            {
                "provider": candidate.provider,
                "source_item_id": source_item_id,
                "source_url": candidate.source_url,
                "source_path": candidate.local_source_path,
                "estimated_cost_label": estimated_cost_label,
                "license_info": license_info,
                "declared_codec": candidate.codec,
                "declared_bitrate_kbps": candidate.bitrate_kbps,
                "profile": profile.upper(),
                "target_sample_rate_hz": target_sample_rate_hz,
                "track_id": track_id,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        job = DownloadJob(
            track_id=track_id,
            provider=candidate.provider,
            source_url=candidate.source_url,
            source_path=candidate.local_source_path,
            source_label=f"{candidate.artist} - {candidate.title}",
            source_item_id=source_item_id,
            acquisition_mode=acquisition_mode,
            requires_approval=effective_requires_approval,
            approved_by_user=approved_by_user,
            approved_at=datetime.now(UTC) if approved_by_user else None,
            approval_fingerprint=approval_fp,
            approved_conditions_json=approved_conditions,
            estimated_cost_label=estimated_cost_label,
            license_info=license_info,
            status=initial_status,
            profile=profile.upper(),
            target_sample_rate_hz=target_sample_rate_hz,
            current_stage=initial_stage,
            max_attempts=max_attempts,
            upgrade_decision=eval_res.decision,
            upgrade_reason=eval_res.reason,
        )
        self._append_log(job, f"UpgradeEngine: {eval_res.decision} — {eval_res.reason}")
        if initial_status == "AWAITING_APPROVAL":
            self._append_log(job, f"Política de autorização ({policy.classification}): {policy.reason}")
        for w in eval_res.warnings:
            self._append_log(job, f"Aviso: {w}")

        if not eval_res.is_justified and not allow_downgrade_or_same:
            job.status = "FAILED"
            job.current_stage = "BLOCKED_BY_UPGRADE_POLICY"
            job.error_message = eval_res.reason
            job.finished_at = datetime.now(UTC)

        session.add(job)
        session.commit()
        session.refresh(job)
        return job

    def start_job_background(self, job_id: int, session_factory: Callable[[], Session]) -> asyncio.Task[Any]:
        """Schedule job execution as a background asyncio.Task (single-flight per job)."""
        existing = self._running_tasks.get(job_id)
        if existing and not existing.done():
            return existing
        if cancel_ev := self._cancel_events.get(job_id):
            cancel_ev.clear()
        if pause_ev := self._pause_events.get(job_id):
            pause_ev.clear()
        task = asyncio.create_task(self.run_job(job_id, session_factory))
        self._running_tasks[job_id] = task
        return task

    def cancel_job(self, job_id: int, session: Session) -> DownloadJob | None:
        """Signal cancellation for a queued/running job and persist CANCELLED status."""
        ev = self._cancel_events.get(job_id)
        if ev:
            ev.set()
        job = session.get(DownloadJob, job_id)
        if job and job.status not in ("COMPLETED", "CANCELLED"):
            transition_job_state(job, "CANCELLED", "CANCELLED")
            job.finished_at = datetime.now(UTC)
            self._append_log(job, "Cancelamento solicitado pelo usuário.")
            session.add(job)
            rec = session.exec(select(AcquisitionRecord).where(AcquisitionRecord.download_job_id == job_id)).first()
            if rec:
                rec.status = "CANCELLED"
                rec.updated_at = datetime.now(UTC)
                session.add(rec)
            session.commit()
            session.refresh(job)
        return job

    def pause_job(self, job_id: int, session: Session) -> DownloadJob | None:
        job = session.get(DownloadJob, job_id)
        if job and job.status in ("QUEUED", "DOWNLOADING"):
            self._pause_events.setdefault(job_id, asyncio.Event()).set()
            transition_job_state(job, "PAUSED", "PAUSED")
            self._append_log(job, "Job pausado.")
            session.add(job)
            session.commit()
            session.refresh(job)
        return job

    def _enforce_job_approval_policy(self, job: DownloadJob) -> tuple[bool, str]:
        """Re-evaluate centralized commercial/review policy and approval fingerprint for an existing job."""
        policy = classify_acquisition_policy(
            provider=job.provider,
            source_url=job.source_url,
            local_source_path=job.source_path,
            estimated_cost_label=job.estimated_cost_label,
            explicit_requires_approval=job.requires_approval,
            verified_source=True,
        )
        must_approve = bool(job.requires_approval or policy.requires_approval)
        if not must_approve:
            return True, "ok"

        job.requires_approval = True
        if not job.approved_by_user:
            return False, policy.reason
        ok_fp, fp_reason = verify_job_approval_integrity(job)
        if not ok_fp:
            job.approved_by_user = False
            return False, fp_reason
        return True, "ok"

    def resume_job(self, job_id: int, session: Session) -> DownloadJob | None:
        job = session.get(DownloadJob, job_id)
        if not job:
            return None

        if job.current_stage == "BLOCKED_BY_UPGRADE_POLICY":
            raise InvalidStateTransitionError(
                f"Resume não permitido para DownloadJob #{job_id}: bloqueado pela política de upgrade."
            )
        if job.status in ("COMPLETED", "CANCELLED"):
            raise InvalidStateTransitionError(
                f"Resume não permitido no estado terminal '{job.status}' para DownloadJob #{job_id}."
            )
        if (job.status or "").upper() == "AWAITING_APPROVAL":
            raise InvalidStateTransitionError(
                f"Resume não permitido para DownloadJob #{job_id}: aguardando aprovação explícita."
            )
        if job.status != "PAUSED":
            raise InvalidStateTransitionError(
                f"Resume não permitido no estado '{job.status}' para DownloadJob #{job_id}."
            )

        ok_auth, reason = self._enforce_job_approval_policy(job)
        if not ok_auth:
            job.status = "AWAITING_APPROVAL"
            job.current_stage = "AWAITING_APPROVAL"
            self._append_log(job, f"Resume bloqueado pela política de autorização: {reason}")
            session.add(job)
            session.commit()
            raise InvalidStateTransitionError(f"Resume não permitido para DownloadJob #{job_id}: {reason}")

        ev = self._pause_events.get(job_id)
        if ev:
            ev.clear()
        existing_task = self._running_tasks.get(job_id)
        has_live_task = bool(existing_task and not existing_task.done())
        if has_live_task:
            transition_job_state(job, "DOWNLOADING", "RESUMED")
        else:
            transition_job_state(job, "QUEUED", "RESUME_QUEUED")
        self._append_log(job, "Job retomado.")
        session.add(job)
        session.commit()
        session.refresh(job)
        return job

    def prepare_retry(self, job_id: int, session: Session) -> DownloadJob | None:
        """Validate centralized authorization & state transitions before re-queuing a job."""
        job = session.get(DownloadJob, job_id)
        if not job:
            return None
        if job.current_stage == "BLOCKED_BY_UPGRADE_POLICY":
            raise InvalidStateTransitionError("Retry não permitido para job bloqueado pela política de upgrade.")
        if job.status not in ("FAILED", "CANCELLED"):
            raise InvalidStateTransitionError(f"Retry não permitido no estado '{job.status}'.")
        existing = self._running_tasks.get(job_id)
        if existing and not existing.done():
            raise InvalidStateTransitionError(
                f"Retry não permitido enquanto DownloadJob #{job_id} ainda está em execução."
            )

        ok_auth, reason = self._enforce_job_approval_policy(job)
        if not ok_auth:
            job.status = "AWAITING_APPROVAL"
            job.current_stage = "AWAITING_APPROVAL"
            self._append_log(job, f"Retry bloqueado pela política comercial/revisão: {reason}")
            session.add(job)
            session.commit()
            raise InvalidStateTransitionError(f"Retry bloqueado sem aprovação válida: {reason}")

        if cancel_ev := self._cancel_events.get(job_id):
            cancel_ev.clear()
        if pause_ev := self._pause_events.get(job_id):
            pause_ev.clear()
        transition_job_state(job, "QUEUED", "RETRY_QUEUED")
        job.error_message = None
        job.attempts = 0
        job.progress = 0.0
        session.add(job)
        session.commit()
        session.refresh(job)
        return job

    async def run_job(self, job_id: int, session_factory: Callable[[], Session]) -> DownloadJob | None:
        """Execute full acquisition, validation, conversion, tagging, analysis, and atomic replacement pipeline."""
        current_task = asyncio.current_task()
        try:
            return await self._run_job_locked(job_id, session_factory)
        finally:
            if current_task is not None and self._running_tasks.get(job_id) is current_task:
                self._running_tasks.pop(job_id, None)
                self._cancel_events.pop(job_id, None)
                self._pause_events.pop(job_id, None)
            elif job_id not in self._running_tasks:
                self._cancel_events.pop(job_id, None)
                self._pause_events.pop(job_id, None)

    async def _run_job_locked(self, job_id: int, session_factory: Callable[[], Session]) -> DownloadJob | None:
        cancel_ev = self._cancel_events.setdefault(job_id, asyncio.Event())
        pause_ev = self._pause_events.setdefault(job_id, asyncio.Event())

        async with self._semaphore:
            with session_factory() as session:
                job = session.get(DownloadJob, job_id)
                if not job or job.status in ("CANCELLED", "COMPLETED", "AWAITING_APPROVAL", "PAUSED"):
                    return job
                if job.status == "FAILED" and job.current_stage == "BLOCKED_BY_UPGRADE_POLICY":
                    return job
                ok_auth, auth_reason = self._enforce_job_approval_policy(job)
                if not ok_auth:
                    job.status = "AWAITING_APPROVAL"
                    job.current_stage = "AWAITING_APPROVAL"
                    self._append_log(job, f"Execução bloqueada antes da etapa de aquisição: {auth_reason}")
                    session.add(job)
                    session.commit()
                    session.refresh(job)
                    return job

                job.started_at = datetime.now(UTC)
                job.error_message = None

                attempt = job.attempts
                while attempt < max(1, job.max_attempts):
                    attempt += 1
                    job.attempts = attempt
                    staged_path: Path | None = None
                    converted_path: Path | None = None
                    replaced_dest: Path | None = None
                    backup_path_str: str | None = None
                    old_local: Path | None = None
                    prev_track_local_path: str | None = None
                    track: UnifiedTrack | None = None
                    initial_track_id: int | None = job.track_id

                    try:
                        if cancel_ev.is_set():
                            raise RuntimeError("Job cancelado.")

                        # Stage 1: Acquire into temp
                        job.status = "DOWNLOADING"
                        job.current_stage = "DOWNLOADING"
                        self._append_log(
                            job,
                            f"Tentativa {attempt}/{job.max_attempts}: adquirindo arquivo para staging temporário.",
                        )
                        session.add(job)
                        session.commit()
                        await self._emit_progress(job)

                        def _on_dl_prog(
                            pct: float,
                            speed: float | None,
                            eta: float | None,
                            total_b: int | None,
                            current_job: DownloadJob = job,
                        ) -> None:
                            current_job.progress = round(pct, 3)
                            current_job.speed_bps = speed
                            current_job.eta_sec = eta
                            if total_b:
                                current_job.estimated_bytes = total_b

                        staged_path, acq_err = await self.provider.acquire(
                            job, self.temp_dir, _on_dl_prog, cancel_ev, pause_ev
                        )
                        if acq_err or not staged_path or not staged_path.exists():
                            raise RuntimeError(acq_err or "Falha na aquisição do arquivo.")

                        # Stage 2: Validate integrity via ffprobe
                        job.status = "VALIDATING"
                        job.current_stage = "PROBE_VALIDATION"
                        job.progress = 0.60
                        session.add(job)
                        session.commit()
                        await self._emit_progress(job)

                        probe_src = await self.tech_engine.probe_file(staged_path)
                        if not probe_src or probe_src.duration_sec <= 0.2:
                            raise RuntimeError("Validação ffprobe falhou: arquivo inválido ou corrompido.")

                        # Stage 3: Convert according to profile
                        job.status = "CONVERTING"
                        job.current_stage = f"CONVERTING_{job.profile}"
                        job.progress = 0.68
                        self._append_log(job, f"Convertendo para perfil {job.profile}...")
                        session.add(job)
                        session.commit()
                        await self._emit_progress(job)

                        track = session.get(UnifiedTrack, job.track_id) if job.track_id else None
                        stem_base = (
                            f"{track.artist} - {track.title}" if track else (job.source_label or f"track_{job.id}")
                        )
                        safe_stem = self._sanitize_filename(stem_base)
                        conv_dir = self.temp_dir / f"conv_{job.id}"

                        conv_res = await self.conversion_engine.convert_file(
                            src_path=staged_path,
                            dest_dir=conv_dir,
                            profile_id=job.profile,
                            output_stem=safe_stem,
                            target_sample_rate_hz=job.target_sample_rate_hz,
                            source_bitrate_kbps=probe_src.bitrate_kbps,
                            cancel_event=cancel_ev,
                        )
                        if not conv_res.success or not conv_res.output_path:
                            raise RuntimeError(conv_res.error or "Falha na conversão FFmpeg.")
                        converted_path = conv_res.output_path
                        for w in conv_res.warnings:
                            self._append_log(job, w)

                        # Validate converted output
                        probe_out = await self.tech_engine.probe_file(converted_path)
                        if not probe_out or probe_out.duration_sec <= 0.2:
                            raise RuntimeError("Arquivo convertido falhou na validação final de integridade.")

                        # Stage 4: Apply metadata tags
                        job.status = "TAGGING"
                        job.current_stage = "TAGGING"
                        job.progress = 0.78
                        session.add(job)
                        session.commit()
                        await self._emit_progress(job)

                        if track:
                            tagged_ok, tag_warns = self.tagging_engine.apply_tags(
                                converted_path, track, preserve_existing=True
                            )
                            for w in tag_warns:
                                self._append_log(job, w)
                            if not tagged_ok:
                                self._append_log(
                                    job,
                                    "Aviso: nem todas as tags puderam ser gravadas no container.",
                                )

                        # Stage 5: Backup old file (if replacing) & Atomic Move to destination
                        final_dest = safe_join_path(self.output_dir, converted_path.name)
                        backup_path_str = None
                        old_local = Path(track.local_path) if (track and track.local_path) else None
                        if old_local and (has_traversal_segment(str(old_local)) or is_symlink_or_junction(old_local)):
                            self._append_log(
                                job,
                                "Aviso de segurança: local_path anterior inválido (symlink/traversal); "
                                "backup/remoção ignorada.",
                            )
                            old_local = None
                        if old_local and old_local.is_file():
                            ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
                            bkp = safe_join_path(self.backup_dir, f"{old_local.stem}_{ts}{old_local.suffix}")
                            await asyncio.to_thread(shutil.copy2, old_local, bkp)
                            backup_path_str = str(bkp)
                            job.backup_path = backup_path_str
                            self._append_log(job, f"Backup da versão anterior criado em {bkp.name}")

                        temp_final = safe_join_path(self.output_dir, f".atomic_{job.id}_{converted_path.name}")
                        await asyncio.to_thread(shutil.move, str(converted_path), str(temp_final))
                        os.replace(temp_final, final_dest)
                        replaced_dest = final_dest

                        file_sha256 = await asyncio.to_thread(compute_sha256, final_dest)
                        job.file_sha256 = file_sha256

                        # Stage 6: Analyze technical + Audio Quality Intelligence & Provenance
                        transition_job_state(job, "ANALYZING", "QUALITY_ANALYSIS")
                        job.progress = 0.88
                        session.add(job)
                        session.commit()
                        await self._emit_progress(job)

                        prev_track_local_path = str(old_local) if old_local else None
                        if track is None:
                            parsed_artist = "Unknown Artist"
                            parsed_title = job.source_label or safe_stem
                            if job.source_label and " - " in job.source_label:
                                parsed_artist, parsed_title = [p.strip() for p in job.source_label.split(" - ", 1)]
                            track = UnifiedTrack(
                                title=parsed_title or safe_stem,
                                artist=parsed_artist or "Unknown Artist",
                                local_path=str(final_dest),
                            )
                            session.add(track)
                            session.commit()
                            session.refresh(track)
                            job.track_id = track.id
                        else:
                            track.local_path = str(final_dest)
                            track.is_preview = False
                            track.is_corrupted = False
                            session.add(track)
                            session.commit()

                        # Record original acquisition provenance BEFORE running quality intelligence
                        src_lossy = probe_src.codec_name.lower() in {
                            "mp3",
                            "aac",
                            "opus",
                            "vorbis",
                            "ogg",
                            "m4a",
                        }
                        prior_prov = session.exec(
                            select(AudioProvenance).where(AudioProvenance.track_id == track.id)
                        ).first()
                        origin_cls = (
                            "LOSSY_SOURCE"
                            if (src_lossy or (prior_prov and prior_prov.origin_classification == "LOSSY_SOURCE"))
                            else "UNKNOWN_SOURCE"
                        )
                        declared_meta = {
                            "provider": job.provider,
                            "source_item_id": job.source_item_id,
                            "license_info": job.license_info,
                            "acquisition_mode": job.acquisition_mode,
                        }
                        extracted_meta = {
                            "source_codec": probe_src.codec_name,
                            "source_bitrate_kbps": probe_src.bitrate_kbps,
                            "source_sample_rate_hz": probe_src.sample_rate_hz,
                            "source_bit_depth": probe_src.bit_depth,
                            "output_codec": probe_out.codec_name,
                            "output_bitrate_kbps": probe_out.bitrate_kbps,
                            "file_sha256": file_sha256,
                        }
                        prov = self.quality_engine.record_provenance(
                            session=session,
                            track=track,
                            acquisition_source="download_studio",
                            provider=job.provider,
                            source_url=job.source_url,
                            requested_profile=job.profile,
                            origin_classification=origin_cls,
                            evidence=[
                                (
                                    f"Adquirido via {job.provider}; origem probe: {probe_src.codec_name} "
                                    f"{probe_src.bitrate_kbps} kbps; SHA-256: {file_sha256[:16]}..."
                                )
                            ],
                        )
                        if prov.original_codec is None:
                            prov.original_codec = probe_src.codec_name
                            prov.original_bitrate_kbps = probe_src.bitrate_kbps
                            prov.original_sample_rate_hz = probe_src.sample_rate_hz
                            prov.original_bit_depth = probe_src.bit_depth
                        prov.source_item_id = job.source_item_id or prov.source_item_id
                        prov.file_sha256 = file_sha256
                        prov.license_info = job.license_info or prov.license_info
                        prov.declared_metadata_json = json.dumps(declared_meta, ensure_ascii=False)
                        prov.extracted_metadata_json = json.dumps(extracted_meta, ensure_ascii=False)
                        prov.verification_status = "VERIFIED"
                        prov.authorization_status = "APPROVED" if job.approved_by_user else "AUTHORIZED"
                        prov.verified_at = datetime.now(UTC)
                        prov.acquisition_method = job.acquisition_mode
                        prov.decision_history_json = json.dumps(
                            [
                                {
                                    "decision": job.upgrade_decision,
                                    "reason": job.upgrade_reason,
                                    "timestamp": datetime.now(UTC).isoformat(),
                                }
                            ],
                            ensure_ascii=False,
                        )
                        session.add(prov)
                        session.commit()

                        await self.quality_engine.analyze_track_quality(track, session, force=True)
                        # Record engine inference separation after full quality run
                        session.refresh(prov)
                        prov.inferences_json = json.dumps(
                            {
                                "origin_classification": prov.origin_classification,
                                "upscale_status": track.upscale_status,
                                "car_audio_score": track.car_audio_score,
                                "car_audio_ready": track.car_audio_ready,
                            },
                            ensure_ascii=False,
                        )
                        session.add(prov)
                        session.commit()
                        self.quality_engine.record_processing_event(
                            session=session,
                            track_id=track.id or 0,
                            operation="upgrade_replace" if backup_path_str else "acquire",
                            provenance_id=prov.id,
                            from_codec=probe_src.codec_name,
                            to_codec=probe_out.codec_name,
                            from_bitrate_kbps=probe_src.bitrate_kbps,
                            to_bitrate_kbps=probe_out.bitrate_kbps,
                            profile=job.profile,
                            source_path=job.source_url or job.source_path,
                            dest_path=str(final_dest),
                            backup_path=backup_path_str,
                            was_lossy_to_lossless=conv_res.was_lossy_to_lossless,
                            warnings=conv_res.warnings,
                            engine_name="DownloadStudioEngine",
                        )

                        # Complete!
                        job.dest_path = str(final_dest)
                        job.final_bytes = final_dest.stat().st_size if final_dest.exists() else None
                        transition_job_state(job, "COMPLETED", "COMPLETED")
                        job.progress = 1.0
                        job.eta_sec = 0.0
                        job.finished_at = datetime.now(UTC)
                        self._append_log(job, f"Concluído com sucesso: {final_dest.name}")
                        session.add(job)
                        acq_rec = session.exec(
                            select(AcquisitionRecord).where(AcquisitionRecord.download_job_id == job.id)
                        ).first()
                        if acq_rec:
                            acq_rec.status = "COMPLETED"
                            acq_rec.file_sha256 = file_sha256
                            acq_rec.updated_at = datetime.now(UTC)
                            session.add(acq_rec)
                        session.commit()

                        # Only unlink superseded local file AFTER atomic DB commit succeeds
                        if old_local and old_local.exists() and old_local.resolve() != final_dest.resolve():
                            old_local.unlink(missing_ok=True)

                        session.refresh(job)
                        await self._emit_progress(job)
                        return job

                    except Exception as exc:
                        err_text = str(exc)
                        session.rollback()
                        job = session.get(DownloadJob, job_id) or job
                        job.attempts = attempt
                        if initial_track_id is None and job.track_id is not None:
                            job.track_id = None
                        self._append_log(job, f"Erro na tentativa {attempt}: {err_text}")
                        # Rollback destination file if Stage 6 failed after os.replace
                        if replaced_dest is not None:
                            if backup_path_str and Path(backup_path_str).exists():
                                restore_target = old_local if old_local is not None else replaced_dest
                                await asyncio.to_thread(shutil.copy2, backup_path_str, restore_target)
                                if replaced_dest.exists() and replaced_dest.resolve() != restore_target.resolve():
                                    replaced_dest.unlink(missing_ok=True)
                                if track is not None and prev_track_local_path is not None:
                                    track.local_path = prev_track_local_path
                                    session.add(track)
                                self._append_log(
                                    job,
                                    "Rollback automático executado a partir do backup pré-substituição.",
                                )
                            elif replaced_dest.exists():
                                replaced_dest.unlink(missing_ok=True)

                        if staged_path and staged_path.exists():
                            staged_path.unlink(missing_ok=True)
                        if converted_path and converted_path.exists():
                            converted_path.unlink(missing_ok=True)
                        conv_dir = self.temp_dir / f"conv_{job.id}"
                        if conv_dir.exists():
                            shutil.rmtree(conv_dir, ignore_errors=True)

                        if cancel_ev.is_set():
                            transition_job_state(job, "CANCELLED", "CANCELLED")
                            job.error_message = "Cancelado pelo usuário."
                            job.finished_at = datetime.now(UTC)
                            session.add(job)
                            acq_rec = session.exec(
                                select(AcquisitionRecord).where(AcquisitionRecord.download_job_id == job.id)
                            ).first()
                            if acq_rec:
                                acq_rec.status = "CANCELLED"
                                acq_rec.error_message = job.error_message
                                acq_rec.updated_at = datetime.now(UTC)
                                session.add(acq_rec)
                            session.commit()
                            await self._emit_progress(job)
                            return job

                        if attempt >= max(1, job.max_attempts):
                            transition_job_state(job, "FAILED", "FAILED")
                            job.error_message = err_text
                            job.finished_at = datetime.now(UTC)
                            session.add(job)
                            acq_rec = session.exec(
                                select(AcquisitionRecord).where(AcquisitionRecord.download_job_id == job.id)
                            ).first()
                            if acq_rec:
                                acq_rec.status = "FAILED"
                                acq_rec.error_message = err_text
                                acq_rec.updated_at = datetime.now(UTC)
                                session.add(acq_rec)
                            session.commit()
                            await self._emit_progress(job)
                            return job

                        # Exponential backoff before retry
                        backoff = min(4.0, 0.25 * (2 ** (attempt - 1)))
                        transition_job_state(job, "QUEUED", f"RETRY_BACKOFF_{attempt}")
                        job.error_message = err_text
                        session.add(job)
                        session.commit()
                        await asyncio.sleep(backoff)
                    finally:
                        if staged_path and staged_path.exists():
                            staged_path.unlink(missing_ok=True)
                        conv_dir = self.temp_dir / f"conv_{job.id}"
                        if conv_dir.exists():
                            shutil.rmtree(conv_dir, ignore_errors=True)

        return None
