import csv
import json
import re
from pathlib import Path
from xml.etree import ElementTree as ET

from app.config import get_settings
from app.core.models import ExportConfig, ExportFormat, Playlist, UnifiedTrack
from app.core.security import validate_authorized_output_dir

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(value: object) -> str:
    """Neutralize CSV spreadsheet formula injection (CWE-1236)."""
    text = "" if value is None else str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _sanitize_m3u_text(value: object) -> str:
    """Strip CR/LF/NUL characters to prevent M3U directive/CRLF injection."""
    text = "" if value is None else str(value)
    return re.sub(r"[\r\n\x00]+", " ", text).strip()


class PlaylistExporter:
    """Multi-format playlist exporter supporting M3U, M3U8, CSV, JSON, and XSPF."""

    def __init__(self, default_output_dir: Path | None = None):
        self.default_output_dir = default_output_dir or Path("./exports")

    def _resolve_target_dir(self, requested_dir: str | Path | None) -> Path:
        settings = get_settings()
        allowed = [
            self.default_output_dir,
            Path("./exports"),
            *settings.authorized_media_dirs(),
        ]
        raw_str = str(requested_dir) if requested_dir is not None else None
        return validate_authorized_output_dir(raw_str, self.default_output_dir, allowed)

    @staticmethod
    def _safe_stem(name: str) -> str:
        clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", (name or "playlist").replace(" ", "_")).strip(".")
        return clean[:120] or "playlist"

    def export(self, playlist: Playlist, tracks: list[UnifiedTrack], config: ExportConfig) -> Path:
        """Export playlist according to supplied configuration."""
        target_dir = self._resolve_target_dir(config.output_directory)
        safe_name = self._safe_stem(playlist.name)

        if config.format == ExportFormat.M3U:
            return self._export_m3u8(playlist, tracks, target_dir / f"{safe_name}.m3u")
        if config.format == ExportFormat.M3U8:
            return self._export_m3u8(playlist, tracks, target_dir / f"{safe_name}.m3u8")
        if config.format == ExportFormat.CSV:
            return self._export_csv(playlist, tracks, target_dir / f"{safe_name}.csv")
        if config.format == ExportFormat.JSON:
            return self._export_json(playlist, tracks, target_dir / f"{safe_name}.json")
        if config.format == ExportFormat.XSPF:
            return self._export_xspf(playlist, tracks, target_dir / f"{safe_name}.xspf")
        raise ValueError(f"Unsupported format: {config.format}")

    def export_m3u_with_report(
        self,
        playlist: Playlist,
        tracks: list[UnifiedTrack],
        output_dir: Path | None = None,
        fmt: ExportFormat = ExportFormat.M3U8,
    ) -> dict[str, object]:
        """Export M3U/M3U8 using verified local paths and report any missing audio files."""
        target_dir = self._resolve_target_dir(output_dir)
        ext = "m3u" if fmt == ExportFormat.M3U else "m3u8"
        safe_name = self._safe_stem(playlist.name)
        out_path = target_dir / f"{safe_name}.{ext}"

        lines = ["#EXTM3U", f"#PLAYLIST:{_sanitize_m3u_text(playlist.name)}"]
        missing_files: list[dict[str, object]] = []

        for t in tracks:
            duration_sec = (t.duration_ms // 1000) if t.duration_ms else -1
            lines.append(f"#EXTINF:{duration_sec},{_sanitize_m3u_text(t.artist)} - {_sanitize_m3u_text(t.title)}")
            if t.local_path and Path(t.local_path).exists():
                lines.append(_sanitize_m3u_text(str(Path(t.local_path).resolve())))
            else:
                missing_files.append(
                    {
                        "track_id": t.id,
                        "title": t.title,
                        "artist": t.artist,
                        "reason": "Arquivo local ausente no disco" if t.local_path else "Sem arquivo local",
                    }
                )
                fallback = t.local_path or t.preview_url or f"#MISSING:{t.artist} - {t.title}"
                lines.append(_sanitize_m3u_text(fallback))

        out_path.write_text("\n".join(lines), encoding="utf-8")
        return {
            "exported_file": str(out_path),
            "format": ext,
            "total_tracks": len(tracks),
            "exported_local_count": len(tracks) - len(missing_files),
            "missing_files": missing_files,
        }

    def _export_m3u8(self, playlist: Playlist, tracks: list[UnifiedTrack], output_file: Path) -> Path:
        """Generate standard Extended M3U8 file with CRLF injection protection."""
        lines = ["#EXTM3U", f"#PLAYLIST:{_sanitize_m3u_text(playlist.name)}"]
        for t in tracks:
            duration_sec = (t.duration_ms // 1000) if t.duration_ms else -1
            lines.append(f"#EXTINF:{duration_sec},{_sanitize_m3u_text(t.artist)} - {_sanitize_m3u_text(t.title)}")
            target_loc = t.local_path or f"https://www.youtube.com/watch?v={t.ytmusic_id or ''}"
            lines.append(_sanitize_m3u_text(target_loc))

        output_file.write_text("\n".join(lines), encoding="utf-8")
        return output_file

    def _export_csv(self, playlist: Playlist, tracks: list[UnifiedTrack], output_file: Path) -> Path:
        """Export tracks as tabular CSV with formula-injection neutralization."""
        with open(output_file, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "Title",
                    "Artist",
                    "Album",
                    "Duration_MS",
                    "ISRC",
                    "Genres",
                    "Spotify_ID",
                    "YTMusic_ID",
                    "Local_Path",
                ]
            )
            for t in tracks:
                writer.writerow(
                    [
                        _sanitize_csv_cell(t.title),
                        _sanitize_csv_cell(t.artist),
                        _sanitize_csv_cell(t.album or ""),
                        t.duration_ms or "",
                        _sanitize_csv_cell(t.isrc or ""),
                        _sanitize_csv_cell(", ".join(t.genres)),
                        _sanitize_csv_cell(t.spotify_id or ""),
                        _sanitize_csv_cell(t.ytmusic_id or ""),
                        _sanitize_csv_cell(t.local_path or ""),
                    ]
                )
        return output_file

    def _export_json(self, playlist: Playlist, tracks: list[UnifiedTrack], output_file: Path) -> Path:
        """Export playlist and tracks to JSON document."""
        data = {
            "playlist": {
                "id": playlist.id,
                "name": playlist.name,
                "description": playlist.description,
                "track_count": len(tracks),
            },
            "tracks": [t.model_dump(exclude={"playlists"}) for t in tracks],
        }
        output_file.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
        return output_file

    def _export_xspf(self, playlist: Playlist, tracks: list[UnifiedTrack], output_file: Path) -> Path:
        """Export to XML Shareable Playlist Format (XSPF) using resolved file URIs."""
        playlist_el = ET.Element("playlist", version="1", xmlns="http://xspf.org/ns/0/")
        title_el = ET.SubElement(playlist_el, "title")
        title_el.text = playlist.name

        track_list_el = ET.SubElement(playlist_el, "trackList")
        for t in tracks:
            tr = ET.SubElement(track_list_el, "track")
            ET.SubElement(tr, "title").text = t.title
            ET.SubElement(tr, "creator").text = t.artist
            if t.album:
                ET.SubElement(tr, "album").text = t.album
            if t.duration_ms:
                ET.SubElement(tr, "duration").text = str(t.duration_ms)
            if t.local_path:
                ET.SubElement(tr, "location").text = Path(t.local_path).resolve().as_uri()

        tree = ET.ElementTree(playlist_el)
        tree.write(output_file, encoding="utf-8", xml_declaration=True)
        return output_file
