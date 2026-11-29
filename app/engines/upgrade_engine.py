import re
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel
from rapidfuzz import fuzz

from app.core.matcher import TrackMatcher
from app.core.models import AudioProvenance, UnifiedTrack
from app.engines.audio_quality_intelligence import LOSSLESS_CODECS
from app.engines.conversion_engine import ConversionEngine

UPGRADE_DECISIONS = {
    "NO_UPGRADE_NEEDED",
    "UPGRADE_AVAILABLE",
    "POSSIBLE_UPGRADE",
    "NO_QUALITY_IMPROVEMENT",
    "DIFFERENT_VERSION",
    "SOURCE_UNVERIFIED",
    "REVIEW_REQUIRED",
}


class CandidateSource(BaseModel):
    """Metadata and technical descriptor of a candidate audio source for acquisition or upgrade."""

    provider: str = "authorized_url"
    source_url: str | None = None
    local_source_path: str | None = None
    title: str
    artist: str
    isrc: str | None = None
    acoustid_id: str | None = None
    duration_ms: int | None = None
    codec: str | None = None
    bitrate_kbps: int | None = None
    sample_rate_hz: int | None = None
    bit_depth: int | None = None
    is_preview: bool = False
    version_type: str | None = None
    suspected_transcode: bool = False
    origin_classification: str = "UNKNOWN_SOURCE"
    verified_source: bool = True


@dataclass
class UpgradeEvaluation:
    """Explainable decision from comparing an existing track against a candidate source."""

    decision: str
    is_justified: bool
    reason: str
    warnings: list[str] = field(default_factory=list)
    existing_rank: int = 0
    candidate_rank: int = 0


class UpgradeEngine:
    """Evaluates whether acquiring/converting a candidate source produces a genuine audio quality upgrade."""

    @staticmethod
    def _is_lossless(codec: str | None) -> bool:
        if not codec:
            return False
        c = codec.strip().lower()
        return c in LOSSLESS_CODECS or c.startswith("pcm_")

    @staticmethod
    def _clean_text(val: str | None) -> str:
        return " ".join(re.sub(r"[^\w\s]", " ", (val or "").lower()).split())

    @classmethod
    def quality_tier_rank(
        cls,
        codec: str | None,
        bitrate_kbps: int | None,
        sample_rate_hz: int | None,
        bit_depth: int | None,
        is_preview: bool,
        origin_classification: str | None,
        is_fake_upscale: bool = False,
    ) -> int:
        """Compute comparable technical tier rank without trusting fake lossless containers."""
        if is_preview:
            return 10
        if is_fake_upscale or origin_classification in (
            "LOSSY_SOURCE",
            "SUSPECTED_TRANSCODE",
            "FAKE_LOSSLESS",
        ):
            if bitrate_kbps and bitrate_kbps < 192:
                return 25
            return 45
        if cls._is_lossless(codec):
            base = 80
            if bit_depth and bit_depth >= 24:
                base += 8
            if sample_rate_hz and sample_rate_hz >= 48000:
                base += 5
            return base
        br = bitrate_kbps or 0
        if br >= 300:
            return 55
        if br >= 220:
            return 45
        if br >= 160:
            return 35
        if br > 0:
            return 22
        return 30

    def evaluate_upgrade(
        self,
        existing_track: UnifiedTrack | None,
        candidate: CandidateSource,
        requested_profile: str = "ORIGINAL",
        existing_provenance: AudioProvenance | None = None,
    ) -> UpgradeEvaluation:
        """Compare existing track & provenance against candidate source and requested profile."""
        profile = ConversionEngine.get_profile(requested_profile)
        warnings: list[str] = []

        if candidate.is_preview:
            return UpgradeEvaluation(
                decision="NO_QUALITY_IMPROVEMENT",
                is_justified=False,
                reason="A fonte candidata é apenas uma prévia (preview) e não um arquivo completo.",
                warnings=[
                    "Fontes de catálogo (ex.: iTunes/Deezer) fornecem apenas prévias de 30s "
                    "sem áudio completo autorizado."
                ],
            )

        if candidate.suspected_transcode or candidate.origin_classification in (
            "SUSPECTED_TRANSCODE",
            "FAKE_LOSSLESS",
        ):
            return UpgradeEvaluation(
                decision="NO_QUALITY_IMPROVEMENT",
                is_justified=False,
                reason="Fonte candidata sinalizada como possível transcode/fake lossless; upgrade bloqueado.",
                warnings=["Recodificações lossy para lossless não trazem ganho acústico real."],
            )

        if not candidate.verified_source and candidate.origin_classification == "UNKNOWN_SOURCE":
            return UpgradeEvaluation(
                decision="SOURCE_UNVERIFIED",
                is_justified=False,
                reason="Origem da fonte candidata não verificada; não é possível comprovar melhoria real.",
            )

        # 1. Strict recording identity & version equivalence (never associate/replace a different recording!)
        if existing_track is not None:
            ex_isrc = TrackMatcher._normalize_isrc(existing_track.isrc)
            cand_isrc = TrackMatcher._normalize_isrc(candidate.isrc)
            if ex_isrc and cand_isrc and ex_isrc != cand_isrc:
                return UpgradeEvaluation(
                    decision="DIFFERENT_VERSION",
                    is_justified=False,
                    reason=f"ISRC divergente entre faixa atual ({ex_isrc}) e fonte candidata ({cand_isrc}).",
                )

            ex_ver = TrackMatcher.detect_version_type(existing_track.title, existing_track.album)
            cand_ver = candidate.version_type or TrackMatcher.detect_version_type(candidate.title)
            if ex_ver != cand_ver:
                return UpgradeEvaluation(
                    decision="DIFFERENT_VERSION",
                    is_justified=False,
                    reason=f"Versão musical incompatível ({ex_ver} vs {cand_ver}); substituição bloqueada.",
                )

            same_isrc = bool(ex_isrc and cand_isrc and ex_isrc == cand_isrc)
            same_acoustid = bool(
                existing_track.acoustid_id
                and candidate.acoustid_id
                and existing_track.acoustid_id == candidate.acoustid_id
            )
            if not same_isrc and not same_acoustid:
                title_sim = fuzz.token_sort_ratio(
                    TrackMatcher._clean_core_title(existing_track.title),
                    TrackMatcher._clean_core_title(candidate.title),
                )
                artist_sim = fuzz.token_sort_ratio(
                    TrackMatcher.clean_text(existing_track.artist),
                    TrackMatcher.clean_text(candidate.artist),
                )
                if title_sim < 80 or artist_sim < 75:
                    return UpgradeEvaluation(
                        decision="DIFFERENT_VERSION",
                        is_justified=False,
                        reason=(
                            "Título/artista da fonte candidata divergem do arquivo atual "
                            f"(sim: título {title_sim}%, artista {artist_sim}%)."
                        ),
                    )

            if existing_track.duration_ms and candidate.duration_ms and not candidate.is_preview:
                delta_sec = abs(existing_track.duration_ms - candidate.duration_ms) / 1000.0
                if delta_sec > 15.0 and not existing_track.is_preview:
                    return UpgradeEvaluation(
                        decision="DIFFERENT_VERSION",
                        is_justified=False,
                        reason=(
                            f"Duração diverge em {delta_sec:.1f}s; "
                            "provável versão diferente (ex.: edit vs extended/live)."
                        ),
                    )

        # Fresh acquisition when no local track exists yet
        if existing_track is None or not existing_track.local_path or not Path(existing_track.local_path).exists():
            if (
                not candidate.codec
                and not candidate.bitrate_kbps
                and candidate.origin_classification == "UNKNOWN_SOURCE"
            ):
                return UpgradeEvaluation(
                    decision="POSSIBLE_UPGRADE",
                    is_justified=True,
                    reason=(
                        "Nenhum arquivo local completo encontrado; aquisição inicial recomendada "
                        "(metadados técnicos da origem pendentes)."
                    ),
                )
            return UpgradeEvaluation(
                decision="UPGRADE_AVAILABLE",
                is_justified=True,
                reason="Faixa ainda não possui arquivo local completo; fonte disponível para aquisição.",
            )

        # 2. Rank comparison
        existing_origin = (
            existing_provenance.origin_classification
            if existing_provenance
            else (existing_track.source_classification or "UNKNOWN_SOURCE")
        )
        existing_rank = self.quality_tier_rank(
            codec=existing_track.codec,
            bitrate_kbps=existing_track.bitrate_kbps,
            sample_rate_hz=existing_track.sample_rate_hz,
            bit_depth=existing_track.bit_depth,
            is_preview=existing_track.is_preview,
            origin_classification=existing_origin,
            is_fake_upscale=existing_track.is_fake_upscale,
        )
        candidate_rank = self.quality_tier_rank(
            codec=candidate.codec,
            bitrate_kbps=candidate.bitrate_kbps,
            sample_rate_hz=candidate.sample_rate_hz,
            bit_depth=candidate.bit_depth,
            is_preview=candidate.is_preview,
            origin_classification=candidate.origin_classification,
            is_fake_upscale=candidate.suspected_transcode,
        )

        cand_lossless = self._is_lossless(candidate.codec)
        if not cand_lossless and profile["id"] in ("MP3_320", "FLAC_ARCHIVE", "WAV_16", "WAV_24"):
            if candidate.bitrate_kbps and candidate.bitrate_kbps <= 192:
                codec_lbl = candidate.codec or "lossy"
                warnings.append(
                    f"A fonte candidata ({codec_lbl} {candidate.bitrate_kbps} kbps) não oferece melhoria real; "
                    f"converter para {profile['name']} não recupera informações perdidas."
                )

        if existing_track.is_preview and not candidate.is_preview:
            return UpgradeEvaluation(
                decision="UPGRADE_AVAILABLE",
                is_justified=True,
                reason="Substitui prévia por arquivo completo de fonte verificável.",
                warnings=warnings,
                existing_rank=existing_rank,
                candidate_rank=candidate_rank,
            )

        if existing_track.is_corrupted:
            return UpgradeEvaluation(
                decision="UPGRADE_AVAILABLE",
                is_justified=True,
                reason="Arquivo atual está corrompido; substituição recomendada.",
                warnings=warnings,
                existing_rank=existing_rank,
                candidate_rank=candidate_rank,
            )

        if candidate_rank > existing_rank + 5:
            ex_codec = existing_track.codec or "?"
            ex_kbps = existing_track.bitrate_kbps or "?"
            return UpgradeEvaluation(
                decision="UPGRADE_AVAILABLE",
                is_justified=True,
                reason=(
                    f"Upgrade real disponível: {ex_codec} ({ex_kbps} kbps) "
                    f"→ {candidate.codec or '?'} ({candidate.bitrate_kbps or 'lossless'})."
                ),
                warnings=warnings,
                existing_rank=existing_rank,
                candidate_rank=candidate_rank,
            )

        if candidate_rank == existing_rank and existing_rank >= 80:
            return UpgradeEvaluation(
                decision="NO_UPGRADE_NEEDED",
                is_justified=False,
                reason="Arquivo atual já está em qualidade equivalente ou lossless verificada.",
                warnings=warnings,
                existing_rank=existing_rank,
                candidate_rank=candidate_rank,
            )

        if candidate_rank <= existing_rank:
            ex_codec = existing_track.codec or "?"
            ex_kbps = existing_track.bitrate_kbps or "?"
            return UpgradeEvaluation(
                decision="NO_QUALITY_IMPROVEMENT",
                is_justified=False,
                reason=(
                    f"Fonte candidata ({candidate.codec or '?'} {candidate.bitrate_kbps or '?'} kbps) "
                    f"não supera o arquivo atual ({ex_codec} {ex_kbps} kbps)."
                ),
                warnings=warnings,
                existing_rank=existing_rank,
                candidate_rank=candidate_rank,
            )

        return UpgradeEvaluation(
            decision="REVIEW_REQUIRED",
            is_justified=False,
            reason="Diferença marginal ou metadados técnicos incompletos; revisão manual recomendada.",
            warnings=warnings,
            existing_rank=existing_rank,
            candidate_rank=candidate_rank,
        )
