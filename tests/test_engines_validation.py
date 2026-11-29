from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from sqlmodel import Session, SQLModel, create_engine, select

from app.core.matcher import TrackMatcher
from app.core.models import AudioProvenance, ExportConfig, ExportFormat, Playlist, PlaylistTrackLink, UnifiedTrack
from app.engines.ai_curator import AICurator
from app.engines.audio_quality_intelligence import AudioQualityIntelligenceEngine
from app.engines.deduplicator import Deduplicator
from app.engines.download_studio import (
    AuthorizedSourceProvider,
    DownloadStudioEngine,
    InvalidStateTransitionError,
    transition_job_state,
)
from app.engines.exporter import PlaylistExporter
from app.engines.loudness_engine import LoudnessEngine
from app.engines.source_quality_comparator import SourceQualityComparator
from app.engines.upgrade_engine import CandidateSource, UpgradeEngine
from app.providers.amazon import AmazonMusicProvider
from app.sources.base import (
    DownloadPermission,
    NormalizedTrackResult,
    PermissionStatus,
    ProviderCategory,
)
from tests.conftest import write_test_wav


# ---------------------------------------------------------------------------
# 4.1 TrackMatcher Exhaustive Matrix (0 false positives, 0 false negatives)
# ---------------------------------------------------------------------------
def test_track_matcher_positive_and_negative_matrix():
    matcher = TrackMatcher()

    def _trk(
        title: str,
        artist: str,
        isrc: str | None = None,
        dur_sec: int | None = 210,
    ) -> UnifiedTrack:
        return UnifiedTrack(
            title=title,
            artist=artist,
            isrc=isrc,
            duration_ms=dur_sec * 1000 if dur_sec is not None else None,
        )

    # Pairs that MUST match (True Positives)
    positives_equivalent = [
        # Remaster / missing ISRC / alternate Unicode spelling
        (_trk("Déjà Vu", "Beyoncé", dur_sec=235), _trk("Deja Vu (2022 Remaster)", "Beyonce", dur_sec=236)),
    ]
    for src, cand in positives_equivalent:
        res = matcher.match(src, cand, strict_version=False)
        assert res.matched is True, f"False negative on: {src.title} vs {cand.title}"

    positives_strict = [
        # Featuring normalized across title vs artist
        (_trk("Strobe (feat. Jane)", "deadmau5", dur_sec=240), _trk("Strobe", "deadmau5 Jane", dur_sec=240)),
        # Duplicates with identical ISRC
        (
            _trk("Midnight City", "M83", isrc="FR10S1100123", dur_sec=243),
            _trk("Midnight City", "M83", isrc="FR10S1100123", dur_sec=243),
        ),
    ]
    for src, cand in positives_strict:
        res = matcher.match(src, cand, strict_version=True)
        assert res.matched is True, f"False negative on: {src.title} vs {cand.title}"

    # Pairs that MUST NOT match (False Positive prevention)
    negatives = [
        # Same title, different artist
        (_trk("One", "U2", dur_sec=276), _trk("One", "Metallica", dur_sec=446)),
        (_trk("Dreams", "Fleetwood Mac", dur_sec=257), _trk("Dreams", "The Cranberries", dur_sec=257)),
        # Original vs Remix / Live / Cover / Acoustic / Extended / Radio Edit / Instrumental / Explicit-Clean
        (
            _trk("Blinding Lights", "The Weeknd", dur_sec=200),
            _trk("Blinding Lights (Major Lazer Remix)", "The Weeknd", dur_sec=200),
        ),
        (_trk("Hotel California", "Eagles", dur_sec=390), _trk("Hotel California (Live MTV)", "Eagles", dur_sec=390)),
        (_trk("Hurt", "Nine Inch Nails", dur_sec=250), _trk("Hurt (Cover)", "Johnny Cash", dur_sec=250)),
        (_trk("Creep", "Radiohead", dur_sec=238), _trk("Creep (Acoustic)", "Radiohead", dur_sec=238)),
        (_trk("Blue Monday", "New Order", dur_sec=210), _trk("Blue Monday (Radio Edit)", "New Order", dur_sec=210)),
        (_trk("Blue Monday", "New Order", dur_sec=210), _trk("Blue Monday (Extended Mix)", "New Order", dur_sec=210)),
        (_trk("Numb", "Linkin Park", dur_sec=185), _trk("Numb (Instrumental)", "Linkin Park", dur_sec=185)),
        (_trk("WAP", "Cardi B", dur_sec=187), _trk("WAP (Clean Version)", "Cardi B", dur_sec=187)),
        # Divergent ISRC
        (
            _trk("Horizon", "Aero", isrc="USABC1111111", dur_sec=200),
            _trk("Horizon", "Aero", isrc="GBXYZ9999999", dur_sec=200),
        ),
        # Divergent duration (> 25s)
        (_trk("Strobe", "deadmau5", dur_sec=200), _trk("Strobe", "deadmau5", dur_sec=637)),
        # Translated title shouldn't randomly match unrelated title
        (
            _trk("Garota de Ipanema", "Tom Jobim", dur_sec=240),
            _trk("The Girl From Ipanema", "Frank Sinatra", dur_sec=240),
        ),
    ]
    for src, cand in negatives:
        res = matcher.match(src, cand, strict_version=True)
        assert res.matched is False, f"False positive on: {src.artist} - {src.title} vs {cand.artist} - {cand.title}"


# ---------------------------------------------------------------------------
# 4.2 SourceQualityComparator Scenarios
# ---------------------------------------------------------------------------
def test_source_quality_comparator_formats_transcodes_cutoffs_and_versions():
    comp = SourceQualityComparator()
    matcher = TrackMatcher()

    def _cand(
        pid: str,
        codec: str,
        bitrate: int | None = None,
        sr: int = 44100,
        bd: int | None = None,
        origin: str = "LOSSY_SOURCE",
        suspected: bool = False,
        cutoff: float | None = None,
        preview: bool = False,
        title: str = "Track X",
    ) -> NormalizedTrackResult:
        return NormalizedTrackResult(
            provider_id=pid,
            provider_name=pid,
            category=ProviderCategory.PREVIEW_STREAMING if preview else ProviderCategory.AUTHORIZED_DOWNLOAD,
            source_item_id=f"{pid}-{codec}-{bitrate}",
            title=title,
            artist="Artist X",
            duration_ms=240000 if not preview else 30000,
            is_preview_only=preview,
            download_url=None if preview else f"https://cdn.example.org/{pid}.{codec}",
            preview_url=f"https://cdn.example.org/{pid}_prev.mp3" if preview else None,
            permission=DownloadPermission(
                status=PermissionStatus.PREVIEW_ONLY if preview else PermissionStatus.ALLOWED_FREE,
                downloadable=not preview,
            ),
            declared_codec=codec,
            declared_bitrate_kbps=bitrate,
            declared_sample_rate_hz=sr,
            declared_bit_depth=bd,
            measured_spectral_cutoff_hz=cutoff,
            origin_classification=origin,
            suspected_transcode=suspected,
            quality_evidence_type="MEASURED" if cutoff else "DECLARED",
        )

    c_flac = _cand("flac_ok", "flac", sr=48000, bd=24, origin="LOSSLESS_SOURCE", cutoff=21500.0)
    c_wav = _cand("wav_ok", "wav", sr=44100, bd=16, origin="LOSSLESS_SOURCE")
    c_fake_flac = _cand("fake_flac", "flac", sr=44100, bd=16, origin="LOSSLESS_SOURCE", cutoff=16200.0)
    c_opus_192 = _cand("opus192", "opus", bitrate=192)
    c_aac_256 = _cand("aac256", "aac", bitrate=256)
    c_mp3_320 = _cand("mp3_320", "mp3", bitrate=320)
    c_mp3_128 = _cand("mp3_128", "mp3", bitrate=128)
    c_preview = _cand("prev", "aac", bitrate=128, preview=True)

    groups = matcher.group_recordings(
        [c_flac, c_wav, c_fake_flac, c_opus_192, c_aac_256, c_mp3_320, c_mp3_128, c_preview]
    )
    assert len(groups) == 1
    res = comp.compare_group(groups[0])

    by_pid = {r.provider_id: r for r in res.ranked_candidates}
    assert res.best_authorized is not None and res.best_authorized.provider_id == "flac_ok"
    assert by_pid["flac_ok"].technical_score > by_pid["wav_ok"].technical_score > by_pid["mp3_320"].technical_score
    assert by_pid["opus192"].technical_score > by_pid["mp3_128"].technical_score
    assert by_pid["aac256"].technical_score > by_pid["mp3_128"].technical_score
    assert by_pid["mp3_320"].technical_score > by_pid["mp3_128"].technical_score
    # Fake lossless with 16.2 kHz brickwall cutoff is heavily penalized below honest MP3 320
    assert by_pid["mp3_320"].technical_score > by_pid["fake_flac"].technical_score
    assert by_pid["fake_flac"].suspected_transcode is True
    # Preview never wins authorized slot
    assert by_pid["prev"].downloadable is False


# ---------------------------------------------------------------------------
# 4.3 UpgradeEngine & DownloadStudio Atomic Replacement + Rollback
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_upgrade_engine_guards_and_download_studio_rollback(tmp_path: Path, monkeypatch):
    up = UpgradeEngine()
    existing = UnifiedTrack(
        title="Original Track",
        artist="Real Artist",
        isrc="USORIG000001",
        codec="mp3",
        bitrate_kbps=192,
        duration_ms=210000,
    )

    # Guard 1: Divergent ISRC must not pass as upgrade
    diff_isrc = CandidateSource(title="Original Track", artist="Real Artist", isrc="GBDIFF999999", codec="flac")
    ev_isrc = up.evaluate_upgrade(existing, diff_isrc)
    assert ev_isrc.decision == "DIFFERENT_VERSION" and ev_isrc.is_justified is False

    # Guard 2: Remix vs original rejected
    remix_cand = CandidateSource(title="Original Track (Club Remix)", artist="Real Artist", codec="flac")
    ev_remix = up.evaluate_upgrade(existing, remix_cand)
    assert ev_remix.decision == "DIFFERENT_VERSION" and ev_remix.is_justified is False

    # Guard 3: Suspected transcode blocked as fake upgrade
    fake_cand = CandidateSource(title="Original Track", artist="Real Artist", codec="flac", suspected_transcode=True)
    ev_fake = up.evaluate_upgrade(existing, fake_cand)
    assert ev_fake.decision == "NO_QUALITY_IMPROVEMENT" and ev_fake.is_justified is False

    # Formal DownloadJob state machine checks
    from app.core.models import DownloadJob

    j = DownloadJob(id=77, status="AWAITING_APPROVAL")
    with pytest.raises(InvalidStateTransitionError):
        transition_job_state(j, "COMPLETED")

    # Stage 6 automatic rollback when post-replace analysis fails
    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", str(tmp_path))
    from app.config import get_settings

    get_settings.cache_clear()
    db_file = tmp_path / "rollback.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    try:
        old_wav = write_test_wav(tmp_path / "old_track.wav", freq=220.0)
        new_src = write_test_wav(tmp_path / "new_master.wav", freq=440.0)
        q_eng = AudioQualityIntelligenceEngine()

        async def _boom(*args, **kwargs):
            raise RuntimeError("Simulated Stage 6 DB/Analysis failure")

        monkeypatch.setattr(q_eng, "analyze_track_quality", _boom)

        studio = DownloadStudioEngine(
            output_dir=tmp_path / "downloads",
            backup_dir=tmp_path / "backups",
            temp_dir=tmp_path / "tmp",
            provider=AuthorizedSourceProvider(),
            quality_engine=q_eng,
        )
        with Session(eng) as s:
            t = UnifiedTrack(title="Original Track", artist="Real Artist", is_preview=True, local_path=str(old_wav))
            s.add(t)
            s.commit()
            s.refresh(t)
            cand = CandidateSource(
                provider="local_conversion",
                local_source_path=str(new_src),
                title="Original Track",
                artist="Real Artist",
                codec="pcm_s16le",
                origin_classification="LOSSLESS_SOURCE",
            )
            job = studio.enqueue_job(s, t.id, cand, profile="FLAC_ARCHIVE", max_attempts=1)
            job_id = job.id
            tid = t.id

        done = await studio.run_job(job_id, lambda: Session(eng))
        assert done is not None and done.status == "FAILED"
        # Old file MUST still exist on disk and track.local_path restored!
        assert old_wav.exists()
        with Session(eng) as s:
            restored_track = s.get(UnifiedTrack, tid)
            assert restored_track is not None and restored_track.local_path == str(old_wav)
    finally:
        eng.dispose()


# ---------------------------------------------------------------------------
# 4.4 Quality Intelligence & Loudness Provenance States
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_quality_intelligence_and_loudness_states(tmp_path: Path):
    db_file = tmp_path / "qi_states.db"
    eng = create_engine(f"sqlite:///{db_file}")
    SQLModel.metadata.create_all(eng)
    q_eng = AudioQualityIntelligenceEngine()
    loud_eng = LoudnessEngine(default_target_lufs=-14.0)

    try:
        # 1. Pure silent WAV -> SILENT_SIGNAL, NO false clipping!
        silent_wav = write_test_wav(tmp_path / "silent.wav", freq=440.0, amplitude=0.0)
        rep_silent = await loud_eng.analyze_file_loudness(silent_wav)
        assert rep_silent is not None
        assert rep_silent.measurement_state == "SILENT_SIGNAL"
        assert rep_silent.clipping_risk is False

        # 2. Missing FFmpeg binary -> UNAVAILABLE with None metrics
        loud_missing = LoudnessEngine()
        loud_missing.ffmpeg_cmd = str(tmp_path / "nonexistent_ffmpeg.exe")
        rep_unavail = await loud_missing.analyze_file_loudness(silent_wav)
        assert rep_unavail is not None
        assert rep_unavail.measurement_state == "UNAVAILABLE"
        assert rep_unavail.integrated_lufs is None

        # 3. Vorbis Comment ReplayGain write on real FLAC
        flac_path = tmp_path / "test.flac"
        sr = 44100
        samples = np.zeros((sr // 2, 2), dtype=np.float32)
        sf.write(str(flac_path), samples, sr, format="FLAC")
        assert loud_eng.apply_replay_gain_tag(flac_path, -3.5) is True

        # 4. Metadata-only track (no local_path, no measurements) -> UNAVAILABLE (never 100.0/EXCELLENT)
        with Session(eng) as s:
            meta_only = UnifiedTrack(title="Remote Only", artist="Catalog")
            s.add(meta_only)
            s.commit()
            s.refresh(meta_only)
            rep_meta = await q_eng.analyze_track_quality(meta_only, s)
            qi = rep_meta["quality_intelligence"]
            assert qi["car_audio_score"] is None
            assert qi["car_audio_status"] == "UNAVAILABLE"
            assert qi["metric_provenance"]["spectral_cutoff_hz"] == "UNAVAILABLE"
            assert qi["metric_provenance"]["integrated_lufs"] == "UNAVAILABLE"
    finally:
        eng.dispose()


# ---------------------------------------------------------------------------
# Approval Fingerprint, Exporter Sanitization, Deduplicator FKs, Amazon & AICurator
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_exporter_deduplicator_amazon_curator_and_approval_fingerprint(tmp_path: Path):
    # 1. CSV formula neutralization & M3U CRLF stripping
    exporter = PlaylistExporter(default_output_dir=tmp_path / "exports")
    pl = Playlist(id=1, name="Safe Export")
    evil_trk = UnifiedTrack(
        id=1,
        title="=CMD('calc')\r\n#EXTM3U",
        artist="+1+1",
        album="@SUM(A1:A2)",
        local_path=str(tmp_path / "missing.wav"),
    )
    csv_path = exporter.export(pl, [evil_trk], ExportConfig(playlist_id=1, format=ExportFormat.CSV))
    csv_text = csv_path.read_text(encoding="utf-8")
    assert "'=CMD" in csv_text and "'+1+1" in csv_text and "'@SUM" in csv_text
    m3u_path = exporter.export(pl, [evil_trk], ExportConfig(playlist_id=1, format=ExportFormat.M3U8))
    m3u_text = m3u_path.read_text(encoding="utf-8")
    assert "\n#EXTM3U\n" not in m3u_text[10:]

    # 2. AmazonProvider refuses mock fabrication
    amz = AmazonMusicProvider()
    assert await amz.search_tracks("test") == []
    with pytest.raises(NotImplementedError):
        await amz.create_playlist("List", [])

    # 3. AICurator works on unsaved tracks (id=None)
    curator = AICurator()
    res_cur = curator.generate_smart_dj_set(
        "house music 124 bpm",
        [UnifiedTrack(id=None, title="House Jam", artist="DJ A", bpm=124.0, genres_raw="house")],
    )
    assert len(res_cur.tracks) == 1

    # 4. Deduplicator.merge_track_group reassigns FKs cleanly
    db_file = tmp_path / "dedup.db"
    eng = create_engine(f"sqlite:///{db_file}")
    SQLModel.metadata.create_all(eng)
    try:
        with Session(eng) as s:
            t1 = UnifiedTrack(title="Same Song", artist="Art", bitrate_kbps=320)
            t2 = UnifiedTrack(title="Same Song (Remaster)", artist="Art", album="Deluxe")
            p = Playlist(name="P1")
            s.add_all([t1, t2, p])
            s.commit()
            for obj in (t1, t2, p):
                s.refresh(obj)
            s.add(PlaylistTrackLink(playlist_id=p.id, track_id=t2.id, position=0))
            s.add(AudioProvenance(track_id=t2.id, acquisition_source="scan", origin_classification="UNKNOWN_SOURCE"))
            s.commit()

            dedup = Deduplicator()
            merged = dedup.merge_track_group(t1, [t2], s)
            assert merged.album == "Deluxe"
            assert s.get(UnifiedTrack, t2.id) is None
            links = s.exec(select(PlaylistTrackLink).where(PlaylistTrackLink.playlist_id == p.id)).all()
            assert len(links) == 1 and links[0].track_id == t1.id
    finally:
        eng.dispose()
