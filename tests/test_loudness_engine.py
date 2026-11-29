from pathlib import Path

import pytest

from app.engines.loudness_engine import LoudnessEngine
from tests.conftest import write_test_wav


@pytest.mark.asyncio
async def test_loudness_engine_honest_failure_on_invalid_file(tmp_path: Path):
    """Non-audio input must return honest ANALYSIS_FAILED with None metrics (no fabricated -16 LUFS)."""
    engine = LoudnessEngine(default_target_lufs=-14.0)
    dummy_file = tmp_path / "dummy.mp3"
    dummy_file.write_text("not real audio bytes", encoding="utf-8")

    report = await engine.analyze_file_loudness(dummy_file)
    assert report is not None
    assert report.target_lufs == -14.0
    assert report.measurement_state == "ANALYSIS_FAILED"
    assert report.integrated_lufs is None
    assert report.applied_gain_db is None


@pytest.mark.asyncio
async def test_loudness_engine_real_wav_measurement(tmp_path: Path):
    """Verify real EBU R128 measurement on synthesized WAV file using FFmpeg."""
    wav_file = write_test_wav(tmp_path / "sine_440.wav", freq=440.0, duration_sec=1.0, amplitude=0.3)
    engine = LoudnessEngine(default_target_lufs=-14.0)

    report = await engine.analyze_file_loudness(wav_file)
    assert report is not None
    assert report.measurement_state == "MEASURED"
    assert report.integrated_lufs is not None and -40.0 < report.integrated_lufs < 0.0
    assert report.true_peak_dbfs is not None and report.true_peak_dbfs <= 0.0
    assert report.applied_gain_db == pytest.approx(round(-14.0 - report.integrated_lufs, 2))
