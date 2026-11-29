import asyncio
import re
from pathlib import Path

import httpx
from mutagen.id3 import ID3, TXXX, ID3NoHeaderError

from app.core.models import UnifiedTrack
from app.core.security import MAX_JSON_HTML_BYTES, build_safe_async_client, safe_async_get
from app.engines.technical_analysis import _resolve_ffmpeg_binary


class MetadataEngine:
    """HD artwork fetcher and ReplayGain / EBU R128 volume normalizer."""

    ITUNES_API = "https://itunes.apple.com/search"

    def __init__(
        self,
        target_lufs: float = -14.0,
        timeout: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.target_lufs = target_lufs
        self.timeout = timeout
        self._transport = transport

    async def fetch_hd_artwork(self, track: UnifiedTrack) -> str | None:
        """Fetch ultra high-resolution artwork (1400x1400+) via iTunes Public Search API."""
        term = f"{track.artist} {track.title}".strip()
        params = {"term": term, "entity": "song", "limit": 1}

        async with build_safe_async_client(
            timeout=self.timeout,
            allowed_hosts={"itunes.apple.com"},
            transport=self._transport,
        ) as client:
            try:
                resp = await safe_async_get(
                    client,
                    self.ITUNES_API,
                    params=params,
                    max_redirects=2,
                    max_bytes=MAX_JSON_HTML_BYTES,
                    allowed_hosts={"itunes.apple.com"},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    results = data.get("results", [])
                    if results:
                        art_100 = results[0].get("artworkUrl100")
                        if art_100:
                            return art_100.replace("100x100bb.jpg", "1400x1400bb.jpg")
            except Exception as e:
                print(f"[MetadataEngine] Error fetching HD cover for '{track.title}': {e}")

        return None

    async def calculate_replay_gain(self, file_path: Path) -> float | None:
        """Measure integrated loudness (LUFS) of audio file via FFmpeg EBU R128 filter."""
        if not file_path.exists():
            return None

        cmd = [
            _resolve_ffmpeg_binary("ffmpeg"),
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

            # Extract Integrated loudness: e.g. "I: -16.2 LUFS"
            match = re.search(r"Integrated loudness:\s+I:\s+([-\d.]+)\s+LUFS", output)
            if match:
                measured_lufs = float(match.group(1))
                # Suggested gain in dB = Target LUFS - Measured LUFS
                gain_db = round(self.target_lufs - measured_lufs, 2)
                return gain_db
        except Exception as e:
            print(f"[MetadataEngine] FFmpeg ReplayGain error for {file_path}: {e}")

        return None

    def apply_replay_gain(self, file_path: Path, gain_db: float) -> bool:
        """Write standard REPLAYGAIN_TRACK_GAIN ID3 tags using Mutagen."""
        if not file_path.exists():
            return False

        try:
            try:
                tags = ID3(file_path)
            except ID3NoHeaderError:
                tags = ID3()

            tags.delall("TXXX:replaygain_track_gain")
            tags.add(
                TXXX(
                    encoding=3,
                    desc="replaygain_track_gain",
                    text=f"{gain_db:+.2f} dB",
                )
            )
            tags.save(file_path)
            return True
        except Exception as e:
            print(f"[MetadataEngine] Error saving ReplayGain to {file_path}: {e}")
            return False
