import re
from typing import Any

from rapidfuzz import fuzz
from sqlmodel import Session, select

from app.core.models import (
    AcquisitionRecord,
    AudioProcessingHistory,
    AudioProvenance,
    DownloadJob,
    PlaylistTrackLink,
    UnifiedTrack,
    UserHistory,
)


class Deduplicator:
    """Detects and merges duplicate, live, and remastered track versions in the library."""

    NOISE_PATTERN = re.compile(
        r"[\(\[\{].*?(remastered|remaster|live|radio edit|deluxe|version|mono|stereo|re\-recorded).*?[\)\]\}]",
        re.IGNORECASE,
    )

    def __init__(self, fuzzy_threshold: float = 88.0, duration_tolerance_sec: int = 5):
        self.fuzzy_threshold = fuzzy_threshold
        self.duration_tolerance_ms = duration_tolerance_sec * 1000

    def clean_title(self, title: str) -> str:
        """Strip remaster/live annotations for equivalence comparison."""
        cleaned = self.NOISE_PATTERN.sub("", title.lower())
        return " ".join(re.sub(r"[^\w\s]", " ", cleaned).split())

    def find_duplicate_groups(self, tracks: list[UnifiedTrack]) -> list[dict[str, Any]]:
        """Identify clusters of duplicate or near-duplicate songs."""
        duplicates: list[dict[str, Any]] = []
        visited_ids = set()

        for i, t1 in enumerate(tracks):
            if t1.id in visited_ids:
                continue

            group = [t1]
            c_title1 = self.clean_title(t1.title)
            c_art1 = t1.artist.lower().strip()

            for t2 in tracks[i + 1 :]:
                if t2.id in visited_ids:
                    continue

                # 1. Exact ISRC
                if t1.isrc and t2.isrc:
                    if t1.isrc.strip().upper() == t2.isrc.strip().upper():
                        group.append(t2)
                        visited_ids.add(t2.id)
                    continue

                # 2. String similarity
                c_title2 = self.clean_title(t2.title)
                c_art2 = t2.artist.lower().strip()

                artist_sim = fuzz.token_sort_ratio(c_art1, c_art2)
                title_sim = fuzz.token_sort_ratio(c_title1, c_title2)

                if artist_sim >= 85 and title_sim >= self.fuzzy_threshold:
                    if t1.duration_ms and t2.duration_ms:
                        delta = abs(t1.duration_ms - t2.duration_ms)
                        if delta <= self.duration_tolerance_ms:
                            group.append(t2)
                            visited_ids.add(t2.id)
                    else:
                        group.append(t2)
                        visited_ids.add(t2.id)

            if len(group) > 1:
                visited_ids.add(t1.id)
                duplicates.append(
                    {
                        "primary": t1,
                        "candidates": group[1:],
                        "count": len(group),
                    }
                )

        return duplicates

    def merge_tracks(self, primary_id: int, secondary_id: int, session: Session) -> UnifiedTrack:
        """Merge metadata of secondary track into primary track, reassign all FKs, and remove secondary."""
        primary = session.get(UnifiedTrack, primary_id)
        secondary = session.get(UnifiedTrack, secondary_id)

        if not primary or not secondary:
            raise ValueError("Uma ou ambas as faixas não foram encontradas.")
        if primary.id == secondary.id:
            return primary

        # Preserve the most complete metadata
        primary.album = primary.album or secondary.album
        primary.genres_raw = primary.genres_raw or secondary.genres_raw
        primary.release_year = primary.release_year or secondary.release_year
        primary.duration_ms = primary.duration_ms or secondary.duration_ms
        primary.isrc = primary.isrc or secondary.isrc
        primary.spotify_id = primary.spotify_id or secondary.spotify_id
        primary.ytmusic_id = primary.ytmusic_id or secondary.ytmusic_id
        primary.amazon_id = primary.amazon_id or secondary.amazon_id
        primary.deezer_id = primary.deezer_id or secondary.deezer_id
        primary.musicbrainz_recording_id = primary.musicbrainz_recording_id or secondary.musicbrainz_recording_id
        primary.acoustid_id = primary.acoustid_id or secondary.acoustid_id
        primary.local_path = primary.local_path or secondary.local_path
        primary.cover_url = primary.cover_url or secondary.cover_url
        primary.hd_cover_url = primary.hd_cover_url or secondary.hd_cover_url
        primary.bpm = primary.bpm or secondary.bpm
        primary.key = primary.key or secondary.key
        primary.camelot_code = primary.camelot_code or secondary.camelot_code
        primary.lyrics_synced = primary.lyrics_synced or secondary.lyrics_synced
        primary.lyrics_plain = primary.lyrics_plain or secondary.lyrics_plain

        # Reassign playlist associations
        links = session.exec(select(PlaylistTrackLink).where(PlaylistTrackLink.track_id == secondary.id)).all()
        for link in links:
            already_in = session.exec(
                select(PlaylistTrackLink).where(
                    PlaylistTrackLink.playlist_id == link.playlist_id,
                    PlaylistTrackLink.track_id == primary.id,
                )
            ).first()
            if not already_in:
                link.track_id = primary.id
                session.add(link)
            else:
                session.delete(link)

        # Reassign dependent foreign key references cleanly before deleting secondary
        primary_prov = session.exec(select(AudioProvenance).where(AudioProvenance.track_id == primary.id)).first()
        sec_provs = session.exec(select(AudioProvenance).where(AudioProvenance.track_id == secondary.id)).all()
        for sp in sec_provs:
            if primary_prov is None:
                sp.track_id = primary.id or 0
                session.add(sp)
                primary_prov = sp
            else:
                hist_rows = session.exec(
                    select(AudioProcessingHistory).where(AudioProcessingHistory.provenance_id == sp.id)
                ).all()
                for h in hist_rows:
                    h.provenance_id = primary_prov.id
                    h.track_id = primary.id or 0
                    session.add(h)
                session.delete(sp)

        for model_cls in (AudioProcessingHistory, DownloadJob, AcquisitionRecord, UserHistory):
            rows = session.exec(select(model_cls).where(model_cls.track_id == secondary.id)).all()
            for row in rows:
                row.track_id = primary.id
                session.add(row)

        session.flush()
        session.delete(secondary)
        session.add(primary)
        session.commit()
        session.refresh(primary)
        return primary

    def merge_track_group(
        self,
        primary: UnifiedTrack,
        duplicates: list[UnifiedTrack],
        session: Session,
    ) -> UnifiedTrack:
        """Merge a list of duplicate UnifiedTrack rows into the primary UnifiedTrack."""
        current = primary
        for dup in duplicates:
            if dup.id is not None and current.id is not None and dup.id != current.id:
                current = self.merge_tracks(current.id, dup.id, session)
        return current
