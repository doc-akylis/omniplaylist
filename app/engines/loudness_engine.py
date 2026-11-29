import asyncio
import re
from dataclasses import dataclass
from pathlib import Path

import mutagen
from mutagen.id3 import ID3, TXXX, ID3NoHeaderError

from app.engines.technical_analysis import _resolve_ffmpeg_binary


@dataclass
class LoudnessReport:
    """Detailed EBU R128 loudness and gain normalization metrics."""

    file_path: str
    track_title: str
    integrated_lufs: float | None
    true_peak_dbfs: float | None
    target_lufs: float
    applied_gain_db: float | None
    clipping_risk: bool
    status: str
    measurement_state: str = "MEASURED"  # MEASURED | SILENT_SIGNAL | UNAVAILABLE | ANALYSIS_FAILED
    momentary_lufs: float | None = None
    short_term_lufs: float | None = None
    loudness_range_lu: float | None = None
    error_detail: str | None = None


class LoudnessEngine:
    """Precision audio loudness analyzer and ReplayGain / EBU R128 normalizer."""

    def __init__(self, default_target_lufs: float = -14.0):
        self.default_target_lufs = default_target_lufs
        self.ffmpeg_cmd = _resolve_ffmpeg_binary("ffmpeg")

    async def analyze_file_loudness(self, file_path: Path, target_lufs: float | None = None) -> LoudnessReport | None:
        """Measure integrated LUFS and true peak using FFmpeg ebur128 filter without inventing estimates."""
        if not file_path.exists() or not file_path.is_file():
            return None

        target = target_lufs if target_lufs is not None else self.default_target_lufs

        cmd = [
            self.ffmpeg_cmd,
            "-nostats",
            "-i",
            str(file_path),
            "-filter_complex",
            "ebur128=peak=true",
            "-f",
            "null",
            "-",
        ]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            output = stderr.decode("utf-8", errors="ignore")

            if proc.returncode != 0:
                return LoudnessReport(
                    file_path=str(file_path),
                    track_title=file_path.stem,
                    integrated_lufs=None,
                    true_peak_dbfs=None,
                    target_lufs=target,
                    applied_gain_db=None,
                    clipping_risk=False,
                    status="Falha na análise",
                    measurement_state="ANALYSIS_FAILED",
                    error_detail=output[-300:].strip() or f"FFmpeg exited with code {proc.returncode}",
                )

            num_or_inf = r"(?:-?inf|-?\d+(?:\.\d+)?)"
            lufs_match = re.search(rf"Integrated loudness:\s*I:\s*({num_or_inf})\s+LUFS", output)
            peak_match = re.search(rf"(?:True peak:\s*)?Peak:\s*({num_or_inf})\s+dBFS", output)
            lra_match = re.search(rf"Loudness range:\s*LRA:\s*({num_or_inf})\s+LU", output)
            m_match = re.search(rf"Momentary loudness:\s*M:\s*({num_or_inf})\s+LUFS", output)
            s_match = re.search(rf"Short-term loudness:\s*S:\s*({num_or_inf})\s+LUFS", output)

            if not lufs_match:
                return LoudnessReport(
                    file_path=str(file_path),
                    track_title=file_path.stem,
                    integrated_lufs=None,
                    true_peak_dbfs=None,
                    target_lufs=target,
                    applied_gain_db=None,
                    clipping_risk=False,
                    status="Falha na análise",
                    measurement_state="ANALYSIS_FAILED",
                    error_detail="EBU R128 summary not present in FFmpeg output",
                )

            raw_lufs = lufs_match.group(1).strip().lower()
            raw_peak = peak_match.group(1).strip().lower() if peak_match else None

            def _to_float_or_none(raw: str | None) -> float | None:
                if raw is None or raw == "-inf":
                    return None
                return float(raw)

            measured_lufs = _to_float_or_none(raw_lufs)
            peak_db = _to_float_or_none(raw_peak)
            lra_val = _to_float_or_none(lra_match.group(1).strip().lower()) if lra_match else None
            m_val = _to_float_or_none(m_match.group(1).strip().lower()) if m_match else None
            s_val = _to_float_or_none(s_match.group(1).strip().lower()) if s_match else None

            if raw_lufs == "-inf" or (measured_lufs is not None and measured_lufs <= -70.0 and raw_peak == "-inf"):
                return LoudnessReport(
                    file_path=str(file_path),
                    track_title=file_path.stem,
                    integrated_lufs=-70.0,
                    true_peak_dbfs=-120.0,
                    target_lufs=target,
                    applied_gain_db=None,
                    clipping_risk=False,
                    status="Sinal silencioso",
                    measurement_state="SILENT_SIGNAL",
                    momentary_lufs=m_val,
                    short_term_lufs=s_val,
                    loudness_range_lu=lra_val,
                )

            assert measured_lufs is not None
            gain_db = round(target - measured_lufs, 2)
            clipping = bool(peak_db is not None and (peak_db + gain_db) > -0.1)

            return LoudnessReport(
                file_path=str(file_path),
                track_title=file_path.stem,
                integrated_lufs=measured_lufs,
                true_peak_dbfs=peak_db,
                target_lufs=target,
                applied_gain_db=gain_db,
                clipping_risk=clipping,
                status="Análise concluída",
                measurement_state="MEASURED",
                momentary_lufs=m_val,
                short_term_lufs=s_val,
                loudness_range_lu=lra_val,
            )

        except FileNotFoundError:
            return LoudnessReport(
                file_path=str(file_path),
                track_title=file_path.stem,
                integrated_lufs=None,
                true_peak_dbfs=None,
                target_lufs=target,
                applied_gain_db=None,
                clipping_risk=False,
                status="Indisponível (FFmpeg ausente)",
                measurement_state="UNAVAILABLE",
                error_detail=f"FFmpeg binary not found: {self.ffmpeg_cmd}",
            )
        except Exception as e:
            return LoudnessReport(
                file_path=str(file_path),
                track_title=file_path.stem,
                integrated_lufs=None,
                true_peak_dbfs=None,
                target_lufs=target,
                applied_gain_db=None,
                clipping_risk=False,
                status="Falha na análise",
                measurement_state="ANALYSIS_FAILED",
                error_detail=str(e),
            )

    def apply_replay_gain_tag(self, file_path: Path, gain_db: float) -> bool:
        """Write non-destructive REPLAYGAIN_TRACK_GAIN tag across ID3 (MP3) and Vorbis Comment (FLAC/OGG/Opus)."""
        if not file_path.exists() or not file_path.is_file():
            return False

        gain_str = f"{gain_db:+.2f} dB"
        suffix = file_path.suffix.lower()
        try:
            if suffix in {".flac", ".ogg", ".opus"}:
                audio = mutagen.File(file_path)
                if audio is None or audio.tags is None:
                    return False
                audio.tags["REPLAYGAIN_TRACK_GAIN"] = [gain_str]
                audio.save()
                return True

            try:
                tags = ID3(file_path)
            except ID3NoHeaderError:
                tags = ID3()

            tags.delall("TXXX:replaygain_track_gain")
            tags.add(
                TXXX(
                    encoding=3,
                    desc="replaygain_track_gain",
                    text=gain_str,
                )
            )
            tags.save(file_path)
            return True
        except Exception as e:
            print(f"[LoudnessEngine] Error writing ReplayGain tag: {e}")
            return False
