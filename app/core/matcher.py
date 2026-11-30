from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Any

from rapidfuzz import fuzz

from app.core.models import MatchResult, UnifiedTrack

if TYPE_CHECKING:
    from app.sources.base import GroupedRecording, NormalizedTrackResult


VERSION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("cover", re.compile(r"\b(cover|tribute|in the style of|performed by)\b", re.IGNORECASE)),
    ("live", re.compile(r"\b(live|ao vivo|unplugged|in concert|session)\b", re.IGNORECASE)),
    ("remix", re.compile(r"\b(remix|rework|bootleg|vip mix|dub mix|club mix)\b", re.IGNORECASE)),
    ("extended", re.compile(r"\b(extended|ext\.? mix|12[\"\s]?mix|full length)\b", re.IGNORECASE)),
    (
        "radio_edit",
        re.compile(r"\b(radio edit|single edit|edit version|short edit)\b", re.IGNORECASE),
    ),
    ("remaster", re.compile(r"\b(remaster(?:ed)?(?:\s*\d{4})?)\b", re.IGNORECASE)),
    ("acoustic", re.compile(r"\b(acoustic|ac[uú]stico|stripped)\b", re.IGNORECASE)),
    ("instrumental", re.compile(r"\b(instrumental|karaoke|backing track)\b", re.IGNORECASE)),
    ("demo", re.compile(r"\b(demo|rough mix|worktape)\b", re.IGNORECASE)),
    ("rerecording", re.compile(r"\b(re-?record(?:ed|ing)|taylor'?s version)\b", re.IGNORECASE)),
    ("clean", re.compile(r"\b(clean version|clean edit|censored)\b", re.IGNORECASE)),
    ("explicit", re.compile(r"\b(explicit)\b", re.IGNORECASE)),
]

# Recording versions that represent distinct musical performances/edits
STRICTLY_INCOMPATIBLE_VERSIONS: frozenset[str] = frozenset(
    {
        "cover",
        "live",
        "remix",
        "extended",
        "acoustic",
        "instrumental",
        "demo",
        "rerecording",
        "clean",
        "explicit",
    }
)

_FEAT_IN_TITLE_RE = re.compile(
    r"[\(\[\{]?\s*(?:feat\.?|ft\.?|featuring)\s+([^)\]}]+)[\)\]\}]?",
    re.IGNORECASE,
)


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


class TrackMatcher:
    """Equivalence engine for matching songs across platforms using ISRC, version awareness, and RapidFuzz."""

    def __init__(self, fuzzy_threshold: float = 0.82, duration_tolerance_sec: int = 8):
        self.fuzzy_threshold = fuzzy_threshold
        self.duration_tolerance_ms = duration_tolerance_sec * 1000

    @staticmethod
    def clean_text(text: str) -> str:
        """Sanitize title or artist string by normalizing Unicode accents and removing noise tags."""
        if not text:
            return ""
        cleaned = _strip_accents(text.lower())
        cleaned = re.sub(
            r"[\(\[\{].*?(official|video|audio|remastered|remaster|radio edit|edit|"
            r"deluxe|version|feat|ft\.|featuring|explicit|clean).*?[\)\]\}]",
            " ",
            cleaned,
        )
        cleaned = re.sub(r"\b(?:feat\.?|ft\.?|featuring)\b", " ", cleaned)
        cleaned = re.sub(r"[^\w\s]", " ", cleaned)
        return " ".join(cleaned.split())

    @staticmethod
    def _extract_featured_artists(title: str) -> str:
        if not title:
            return ""
        matches = _FEAT_IN_TITLE_RE.findall(_strip_accents(title.lower()))
        if not matches:
            return ""
        joined = " ".join(matches)
        return " ".join(re.sub(r"[^\w\s]", " ", joined).split())

    @staticmethod
    def _normalize_isrc(isrc: str | None) -> str:
        return re.sub(r"[^A-Z0-9]", "", (isrc or "").upper())

    def match(
        self,
        source: UnifiedTrack,
        candidate: UnifiedTrack,
        strict_version: bool = False,
    ) -> MatchResult:
        """Compute matching confidence between a source track and a candidate track."""
        src_isrc = self._normalize_isrc(source.isrc)
        cand_isrc = self._normalize_isrc(candidate.isrc)

        # 1. Exact ISRC match / explicit divergent ISRC rejection
        if src_isrc and cand_isrc:
            if src_isrc == cand_isrc:
                return MatchResult(
                    source_track=source,
                    target_track=candidate,
                    confidence_score=1.0,
                    match_strategy="isrc_exact",
                    matched=True,
                )
            return MatchResult(
                source_track=source,
                target_track=candidate,
                confidence_score=0.0,
                match_strategy="isrc_divergent",
                matched=False,
            )

        # 2. Version compatibility check (never conflate live/remix/cover/acoustic/etc. with original)
        src_ver = self.detect_version_type(source.title, source.album)
        cand_ver = self.detect_version_type(candidate.title, candidate.album)
        if src_ver != cand_ver:
            if strict_version:
                return MatchResult(
                    source_track=source,
                    target_track=candidate,
                    confidence_score=0.0,
                    match_strategy="version_mismatch",
                    matched=False,
                )
            if src_ver in STRICTLY_INCOMPATIBLE_VERSIONS or cand_ver in STRICTLY_INCOMPATIBLE_VERSIONS:
                return MatchResult(
                    source_track=source,
                    target_track=candidate,
                    confidence_score=0.0,
                    match_strategy="version_mismatch",
                    matched=False,
                )
            if (
                ("radio_edit" in (src_ver, cand_ver))
                and source.duration_ms
                and candidate.duration_ms
                and abs(source.duration_ms - candidate.duration_ms) > self.duration_tolerance_ms
            ):
                return MatchResult(
                    source_track=source,
                    target_track=candidate,
                    confidence_score=0.0,
                    match_strategy="version_mismatch",
                    matched=False,
                )

        # 3. Duration check if both durations are available
        duration_penalty = 1.0
        duration_mismatch_hard = False
        if source.duration_ms and candidate.duration_ms:
            delta = abs(source.duration_ms - candidate.duration_ms)
            if delta > max(self.duration_tolerance_ms, 15000):
                duration_mismatch_hard = True
                duration_penalty = max(0.35, 1.0 - (delta / (self.duration_tolerance_ms * 3)))
            elif delta > self.duration_tolerance_ms:
                duration_penalty = max(0.6, 1.0 - (delta / (self.duration_tolerance_ms * 3)))

        # 4. Fuzzy string matching on title and artist (incorporating featured artists cleanly)
        clean_src_title = self._clean_core_title(source.title)
        clean_cand_title = self._clean_core_title(candidate.title)

        src_feat = self._extract_featured_artists(source.title)
        cand_feat = self._extract_featured_artists(candidate.title)
        clean_src_artist = self.clean_text(f"{source.artist} {src_feat}".strip())
        clean_cand_artist = self.clean_text(f"{candidate.artist} {cand_feat}".strip())

        t_sort = fuzz.token_sort_ratio(clean_src_title, clean_cand_title) / 100.0
        t_set = fuzz.token_set_ratio(clean_src_title, clean_cand_title) / 100.0
        title_score = (0.55 * t_sort) + (0.45 * t_set)

        a_sort = fuzz.token_sort_ratio(clean_src_artist, clean_cand_artist) / 100.0
        a_set = fuzz.token_set_ratio(clean_src_artist, clean_cand_artist) / 100.0
        artist_score = (0.60 * a_sort) + (0.40 * a_set)

        composite_score = ((0.55 * title_score) + (0.45 * artist_score)) * duration_penalty

        # Enforce individual title/artist floors so identical titles by different artists NEVER match
        is_match = (
            not duration_mismatch_hard
            and title_score >= 0.72
            and artist_score >= 0.65
            and composite_score >= self.fuzzy_threshold
        )

        return MatchResult(
            source_track=source,
            target_track=candidate,
            confidence_score=round(composite_score, 3),
            match_strategy="fuzzy_rapidfuzz",
            matched=is_match,
        )

    def find_best_match(
        self,
        source: UnifiedTrack,
        candidates: list[UnifiedTrack],
        strict_version: bool = False,
    ) -> MatchResult | None:
        """Find candidate with highest confidence above threshold."""
        best_result: MatchResult | None = None
        best_score = -1.0

        for candidate in candidates:
            res = self.match(source, candidate, strict_version=strict_version)
            if res.matched and res.confidence_score > best_score:
                best_score = res.confidence_score
                best_result = res

        return best_result

    @staticmethod
    def detect_version_type(title: str, album: str | None = None) -> str:
        """Classify version label (original, remaster, live, remix, cover, extended, radio_edit, etc.)."""
        title_str = _strip_accents(title or "")
        album_str = _strip_accents(album or "")
        for label, pattern in VERSION_PATTERNS:
            if pattern.search(title_str):
                return label
        for label, pattern in VERSION_PATTERNS:
            if label in (
                "cover",
                "live",
                "remaster",
                "acoustic",
                "instrumental",
                "demo",
            ) and pattern.search(album_str):
                return label
        return "original"

    @staticmethod
    def _clean_core_title(title: str) -> str:
        """Clean title while removing version tags only after version_type has already been classified."""
        cleaned = TrackMatcher.clean_text(title)
        for _, pattern in VERSION_PATTERNS:
            cleaned = pattern.sub(" ", cleaned)
        return " ".join(cleaned.split()) or TrackMatcher.clean_text(title)

    def group_recordings(self, results: list[NormalizedTrackResult]) -> list[GroupedRecording]:
        """Group multi-source results by ISRC, MBID, or fuzzy title/artist + duration + version_type."""
        from app.sources.base import GroupedRecording, PermissionStatus

        if not results:
            return []

        clusters: list[dict[str, Any]] = []
        for item in results:
            v_type = item.version_type or self.detect_version_type(item.title, item.album)
            norm_isrc = self._normalize_isrc(item.isrc)
            norm_mbid = (item.mbid or "").strip().lower()
            core_title = self._clean_core_title(item.title)
            feat_art = self._extract_featured_artists(item.title)
            clean_artist = self.clean_text(f"{item.artist} {feat_art}".strip())

            matched_cluster: dict[str, Any] | None = None
            matched_score = 0.0

            for cluster in clusters:
                if cluster["version_type"] != v_type:
                    continue

                if norm_isrc and cluster["isrc"]:
                    if norm_isrc == cluster["isrc"]:
                        matched_cluster = cluster
                        matched_score = 1.0
                        break
                    continue

                if norm_mbid and cluster["mbid"]:
                    if norm_mbid == cluster["mbid"]:
                        matched_cluster = cluster
                        matched_score = 0.99
                        break
                    continue

                title_sim = fuzz.token_sort_ratio(core_title, cluster["core_title"]) / 100.0
                a_sort = fuzz.token_sort_ratio(clean_artist, cluster["clean_artist"]) / 100.0
                a_set = fuzz.token_set_ratio(clean_artist, cluster["clean_artist"]) / 100.0
                artist_sim = (0.60 * a_sort) + (0.40 * a_set)
                combined = (title_sim * 0.6) + (artist_sim * 0.4)

                if combined >= self.fuzzy_threshold and title_sim >= 0.72 and artist_sim >= 0.70 and a_sort >= 0.55:
                    c_dur = cluster["duration_ms"]
                    both_full = not item.is_preview_only and not all(c.is_preview_only for c in cluster["candidates"])
                    if both_full and item.duration_ms and c_dur:
                        if abs(item.duration_ms - c_dur) > self.duration_tolerance_ms:
                            continue
                    if combined > matched_score:
                        matched_cluster = cluster
                        matched_score = combined

            if matched_cluster is not None:
                # Deduplicate identical (provider_id, source_item_id) inside the same cluster
                if any(
                    c.provider_id == item.provider_id and c.source_item_id == item.source_item_id
                    for c in matched_cluster["candidates"]
                ):
                    continue
                prev_all_preview = all(c.is_preview_only for c in matched_cluster["candidates"])
                matched_cluster["candidates"].append(item)
                if norm_isrc and not matched_cluster["isrc"]:
                    matched_cluster["isrc"] = norm_isrc
                if norm_mbid and not matched_cluster["mbid"]:
                    matched_cluster["mbid"] = norm_mbid
                if not matched_cluster["cover_url"] and item.cover_url:
                    matched_cluster["cover_url"] = item.cover_url
                if not matched_cluster["album"] and item.album:
                    matched_cluster["album"] = item.album
                if not matched_cluster["duration_ms"] and item.duration_ms:
                    matched_cluster["duration_ms"] = item.duration_ms
                elif not item.is_preview_only and item.duration_ms and prev_all_preview:
                    matched_cluster["duration_ms"] = item.duration_ms
                matched_cluster["confidence"] = min(matched_cluster["confidence"], round(matched_score, 3))
            else:
                clusters.append(
                    {
                        "isrc": norm_isrc or None,
                        "mbid": norm_mbid or None,
                        "title": item.title,
                        "artist": item.artist,
                        "album": item.album,
                        "duration_ms": item.duration_ms,
                        "cover_url": item.cover_url,
                        "version_type": v_type,
                        "core_title": core_title,
                        "clean_artist": clean_artist,
                        "confidence": 1.0,
                        "strategy": "isrc" if norm_isrc else ("mbid" if norm_mbid else "fuzzy_versioned"),
                        "candidates": [item],
                    }
                )

        grouped: list[GroupedRecording] = []
        for idx, cl in enumerate(clusters):
            cands: list[NormalizedTrackResult] = cl["candidates"]
            has_free = any(
                c.permission.downloadable and c.permission.status == PermissionStatus.ALLOWED_FREE for c in cands
            )
            has_comm = any(
                c.permission.downloadable
                and c.permission.status == PermissionStatus.ALLOWED_COMMERCIAL_REQUIRES_APPROVAL
                for c in cands
            )
            key_seed = cl["isrc"] or cl["mbid"] or f"{cl['clean_artist']}:{cl['core_title']}:{cl['version_type']}:{idx}"
            grouped.append(
                GroupedRecording(
                    group_key=re.sub(r"[^a-zA-Z0-9:_-]", "_", key_seed)[:120],
                    title=cl["title"],
                    artist=cl["artist"],
                    album=cl["album"],
                    duration_ms=cl["duration_ms"],
                    isrc=cl["isrc"],
                    mbid=cl["mbid"],
                    version_type=cl["version_type"],
                    cover_url=cl["cover_url"],
                    match_confidence=cl["confidence"],
                    match_strategy=cl["strategy"],
                    has_downloadable_source=has_free or has_comm,
                    has_free_download=has_free,
                    has_commercial_download=has_comm,
                    candidates=cands,
                )
            )
        return grouped
