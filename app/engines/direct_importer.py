import asyncio
import json
import re
from urllib.parse import urlparse

import httpx
import yt_dlp

from app.core.models import Playlist, UnifiedTrack
from app.core.security import (
    MAX_JSON_HTML_BYTES,
    build_safe_async_client,
    safe_async_get,
    validate_external_url,
)


class DirectImporter:
    """Imports public playlists from Spotify, YouTube, and Deezer via public URLs without authentication."""

    def __init__(self, timeout: float = 12.0, transport: httpx.AsyncBaseTransport | None = None):
        self.timeout = timeout
        self._transport = transport

    @staticmethod
    def _matches_domain(hostname: str, domains: tuple[str, ...]) -> bool:
        host = (hostname or "").lower().strip(".")
        return any(host == d or host.endswith(f".{d}") for d in domains)

    async def import_from_url(self, url: str) -> tuple[Playlist | None, list[UnifiedTrack]]:
        """Detect provider by validated hostname and extract playlist metadata and tracks."""
        clean_url = validate_external_url(url.strip(), resolve_dns=False)
        hostname = (urlparse(clean_url).hostname or "").lower()

        if self._matches_domain(hostname, ("spotify.com",)):
            return await self._import_spotify(clean_url)
        if self._matches_domain(hostname, ("youtube.com", "youtu.be")):
            return await self._import_youtube(clean_url)
        if self._matches_domain(hostname, ("deezer.com",)):
            return await self._import_deezer(clean_url)
        raise ValueError("URL não reconhecida. Suportados: Spotify, YouTube e Deezer.")

    async def _import_spotify(self, url: str) -> tuple[Playlist | None, list[UnifiedTrack]]:
        """Scrape Spotify public playlist through embed page using SSRF-safe HTTP client."""
        match = re.search(r"playlist[/:]([a-zA-Z0-9]+)", url)
        if not match:
            return None, []

        playlist_id = match.group(1)
        embed_url = f"https://open.spotify.com/embed/playlist/{playlist_id}"
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

        async with build_safe_async_client(
            timeout=self.timeout,
            headers=headers,
            allowed_hosts={"open.spotify.com"},
            transport=self._transport,
        ) as client:
            resp = await safe_async_get(
                client,
                embed_url,
                max_redirects=3,
                max_bytes=MAX_JSON_HTML_BYTES,
                allowed_hosts={"open.spotify.com"},
            )
            if resp.status_code != 200:
                return None, []

            html = resp.text
            next_data_match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html)
            tracks: list[UnifiedTrack] = []
            title = f"Spotify Playlist ({playlist_id})"

            if next_data_match:
                try:
                    payload = json.loads(next_data_match.group(1))
                    entity_state = (
                        payload.get("props", {}).get("pageProps", {}).get("state", {}).get("data", {}).get("entity", {})
                    )
                    title = entity_state.get("name") or title
                    track_list = entity_state.get("trackList", [])

                    for item in track_list:
                        t_title = item.get("title", "Unknown")
                        t_artist = item.get("subtitle", "Unknown")
                        t_duration = item.get("duration", 0)
                        tracks.append(
                            UnifiedTrack(
                                title=t_title,
                                artist=t_artist,
                                duration_ms=t_duration,
                                spotify_id=item.get("id"),
                            )
                        )
                except Exception as e:
                    print(f"[DirectImporter] Spotify json parsing failed: {e}")

            if not tracks:
                track_matches = re.findall(r'"name":\s*"([^"]+)",\s*"artists":\s*\[\{"name":\s*"([^"]+)"', html)
                for t_name, t_art in track_matches:
                    tracks.append(UnifiedTrack(title=t_name, artist=t_art))

            playlist = Playlist(
                name=title,
                source_provider="spotify",
                external_id=playlist_id,
            )
            return playlist, tracks

    async def _import_youtube(self, url: str) -> tuple[Playlist | None, list[UnifiedTrack]]:
        """Extract public YouTube playlist via yt-dlp flat playlist extraction."""
        validate_external_url(
            url,
            allowed_hosts={"youtube.com", "www.youtube.com", "music.youtube.com", "youtu.be"},
            resolve_dns=False,
        )

        def _extract():
            ydl_opts = {
                "extract_flat": True,
                "quiet": True,
                "no_warnings": True,
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                return ydl.extract_info(url, download=False)

        info = await asyncio.to_thread(_extract)
        if not info:
            return None, []

        title = info.get("title", "YouTube Playlist")
        entries = info.get("entries", [])
        tracks: list[UnifiedTrack] = []

        for entry in entries:
            raw_title = entry.get("title", "Unknown Title")
            if " - " in raw_title:
                parts = raw_title.split(" - ", 1)
                artist, track_name = parts[0].strip(), parts[1].strip()
            else:
                artist = entry.get("uploader") or "YouTube Artist"
                track_name = raw_title

            tracks.append(
                UnifiedTrack(
                    title=track_name,
                    artist=artist,
                    ytmusic_id=entry.get("id"),
                    duration_ms=int(entry.get("duration", 0) * 1000) if entry.get("duration") else None,
                )
            )

        playlist = Playlist(
            name=title,
            source_provider="ytmusic",
            external_id=info.get("id"),
        )
        return playlist, tracks

    async def _import_deezer(self, url: str) -> tuple[Playlist | None, list[UnifiedTrack]]:
        """Extract public Deezer playlist via public REST API using SSRF-safe HTTP client."""
        match = re.search(r"playlist[/:]([0-9]+)", url)
        if not match:
            return None, []

        playlist_id = match.group(1)
        api_url = f"https://api.deezer.com/playlist/{playlist_id}"

        async with build_safe_async_client(
            timeout=self.timeout,
            allowed_hosts={"api.deezer.com"},
            transport=self._transport,
        ) as client:
            resp = await safe_async_get(
                client,
                api_url,
                max_redirects=2,
                max_bytes=MAX_JSON_HTML_BYTES,
                allowed_hosts={"api.deezer.com"},
            )
            if resp.status_code != 200:
                return None, []

            data = resp.json()
            title = data.get("title", "Deezer Playlist")
            tracks_raw = data.get("tracks", {}).get("data", [])
            tracks: list[UnifiedTrack] = []

            for item in tracks_raw:
                artist = item.get("artist", {}).get("name", "Unknown Artist")
                album = item.get("album", {}).get("title")
                cover = item.get("album", {}).get("cover_big")
                duration = item.get("duration", 0) * 1000

                tracks.append(
                    UnifiedTrack(
                        title=item.get("title", "Unknown Title"),
                        artist=artist,
                        album=album,
                        cover_url=cover,
                        duration_ms=duration,
                        deezer_id=str(item.get("id")),
                        preview_url=item.get("preview"),
                        isrc=item.get("isrc"),
                    )
                )

            playlist = Playlist(
                name=title,
                source_provider="deezer",
                external_id=playlist_id,
            )
            return playlist, tracks
