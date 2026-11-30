import logging
from typing import Any

import httpx

from app.core.models import UnifiedTrack
from app.core.security import build_safe_async_client
from app.providers.base import BaseMusicProvider
from app.providers.errors import (
    ProviderError,
    ProviderRateLimitError,
    ProviderUpstreamError,
    check_http_status,
    safe_parse_json,
    sanitize_provider_error,
)

logger = logging.getLogger("omniplaylist.providers.deezer")


class DeezerProvider(BaseMusicProvider):
    """Deezer integration using the open public REST API (no OAuth credentials required).

    Provides reliable ISRC, 30-second high-quality audio previews, release dates, and HD cover art.
    """

    provider_name: str = "deezer"
    BASE_URL = "https://api.deezer.com"

    def __init__(
        self,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.timeout = timeout
        self._transport = transport

    def _build_client(self) -> httpx.AsyncClient:
        return build_safe_async_client(timeout=self.timeout, transport=self._transport)

    async def authenticate(self) -> bool:
        """Deezer search and metadata retrieval does not require authentication."""
        return True

    def _to_unified_track(self, item: dict[str, Any]) -> UnifiedTrack:
        """Convert a Deezer track JSON item to a UnifiedTrack instance."""
        artist_obj = item.get("artist", {})
        artist_name = artist_obj.get("name") if isinstance(artist_obj, dict) else str(artist_obj or "Unknown Artist")

        album_obj = item.get("album", {})
        album_name = album_obj.get("title") if isinstance(album_obj, dict) else None

        # Prefer XL or Big cover art
        cover_url = None
        if isinstance(album_obj, dict):
            cover_url = album_obj.get("cover_xl") or album_obj.get("cover_big") or album_obj.get("cover_medium")

        duration_sec = item.get("duration", 0)
        duration_ms = duration_sec * 1000 if duration_sec else None

        # Parse release year if available
        release_date = item.get("release_date")
        release_year = None
        if release_date and len(release_date) >= 4:
            try:
                release_year = int(release_date[:4])
            except ValueError:
                pass

        return UnifiedTrack(
            isrc=item.get("isrc"),
            title=item.get("title") or item.get("title_short") or "Unknown Title",
            artist=artist_name,
            album=album_name,
            duration_ms=duration_ms,
            genres_raw="",
            cover_url=cover_url,
            hd_cover_url=cover_url,
            deezer_id=str(item.get("id")) if item.get("id") else None,
            preview_url=item.get("preview"),
            bpm=float(item["bpm"]) if item.get("bpm") else None,
            release_year=release_year,
        )

    @staticmethod
    def _raise_if_api_error(data: dict[str, Any]) -> None:
        err = data.get("error")
        if isinstance(err, dict):
            code = err.get("code")
            msg = str(err.get("message") or "Erro da API Deezer.")
            if code == 4:
                raise ProviderRateLimitError(msg, provider_id="deezer", status_code=429, retry_after_seconds=2.0)
            raise ProviderUpstreamError(msg, provider_id="deezer", status_code=502)

    async def search_tracks(
        self,
        query: str,
        limit: int = 20,
        *,
        offset: int = 0,
        raise_on_error: bool = False,
    ) -> list[UnifiedTrack]:
        """Search Deezer for tracks."""
        clean = (query or "").strip()
        if not clean:
            return []
        async with self._build_client() as client:
            try:
                resp = await client.get(
                    f"{self.BASE_URL}/search",
                    params={"q": clean, "limit": limit, "index": max(0, int(offset))},
                )
                check_http_status(resp, "deezer")
                data = safe_parse_json(resp, "deezer")
                if isinstance(data, dict):
                    self._raise_if_api_error(data)
                    return [self._to_unified_track(t) for t in data.get("data", []) if isinstance(t, dict)]
                return []
            except ProviderError:
                if raise_on_error:
                    raise
            except Exception as exc:
                logger.warning("Deezer search error for query=%r: %s", clean, sanitize_provider_error(exc))
                if raise_on_error:
                    raise ProviderUpstreamError(str(exc), provider_id="deezer") from exc
        return []

    async def search_artists(
        self,
        query: str,
        limit: int = 10,
        *,
        offset: int = 0,
        raise_on_error: bool = False,
    ) -> list[dict[str, Any]]:
        clean = (query or "").strip()
        if not clean:
            return []
        async with self._build_client() as client:
            try:
                resp = await client.get(
                    f"{self.BASE_URL}/search/artist",
                    params={"q": clean, "limit": limit, "index": max(0, int(offset))},
                )
                check_http_status(resp, "deezer")
                data = safe_parse_json(resp, "deezer")
                if isinstance(data, dict):
                    self._raise_if_api_error(data)
                    return [
                        {"id": str(a.get("id") or ""), "name": a.get("name"), "nb_album": a.get("nb_album")}
                        for a in (data.get("data") or [])[:limit]
                        if isinstance(a, dict)
                    ]
                return []
            except ProviderError:
                if raise_on_error:
                    raise
            except Exception as exc:
                logger.warning("Deezer artist search error: %s", sanitize_provider_error(exc))
                if raise_on_error:
                    raise ProviderUpstreamError(str(exc), provider_id="deezer") from exc
        return []

    async def search_albums(
        self,
        query: str,
        limit: int = 10,
        *,
        offset: int = 0,
        raise_on_error: bool = False,
    ) -> list[dict[str, Any]]:
        clean = (query or "").strip()
        if not clean:
            return []
        async with self._build_client() as client:
            try:
                resp = await client.get(
                    f"{self.BASE_URL}/search/album",
                    params={"q": clean, "limit": limit, "index": max(0, int(offset))},
                )
                check_http_status(resp, "deezer")
                data = safe_parse_json(resp, "deezer")
                if isinstance(data, dict):
                    self._raise_if_api_error(data)
                    return [
                        {
                            "id": str(al.get("id") or ""),
                            "title": al.get("title"),
                            "artist": (al.get("artist") or {}).get("name")
                            if isinstance(al.get("artist"), dict)
                            else None,
                            "cover_url": al.get("cover_xl") or al.get("cover_big") or al.get("cover_medium"),
                        }
                        for al in (data.get("data") or [])[:limit]
                        if isinstance(al, dict)
                    ]
                return []
            except ProviderError:
                if raise_on_error:
                    raise
            except Exception as exc:
                logger.warning("Deezer album search error: %s", sanitize_provider_error(exc))
                if raise_on_error:
                    raise ProviderUpstreamError(str(exc), provider_id="deezer") from exc
        return []

    async def get_track(self, track_id: str) -> UnifiedTrack | None:
        """Retrieve full details for a single track by Deezer ID (including ISRC & BPM)."""
        async with self._build_client() as client:
            try:
                resp = await client.get(f"{self.BASE_URL}/track/{track_id}")
                if resp.status_code == 200:
                    data = safe_parse_json(resp, "deezer")
                    if isinstance(data, dict) and "error" not in data:
                        return self._to_unified_track(data)
            except Exception as exc:
                logger.warning("Deezer get_track error (%s): %s", track_id, sanitize_provider_error(exc))
        return None

    async def health_probe(self) -> dict[str, Any]:
        """Run a lightweight live probe against Deezer public API."""
        try:
            async with self._build_client() as client:
                r = await client.get(f"{self.BASE_URL}/search", params={"q": "daft punk", "limit": 1})
                check_http_status(r, "deezer")
                data = safe_parse_json(r, "deezer")
                if isinstance(data, dict):
                    self._raise_if_api_error(data)
                return {"ok": True, "status": "active", "detail": "Deezer API pública acessível (apenas prévia 30s)"}
        except ProviderRateLimitError as exc:
            return {"ok": False, "status": "rate_limited", "detail": str(exc)}
        except Exception as exc:
            return {"ok": False, "status": "unreachable", "detail": sanitize_provider_error(exc)}

    async def get_playlist(self, playlist_id: str) -> list[UnifiedTrack]:
        """Fetch all tracks in a Deezer public playlist."""
        async with self._build_client() as client:
            try:
                resp = await client.get(f"{self.BASE_URL}/playlist/{playlist_id}")
                if resp.status_code == 200:
                    data = resp.json()
                    tracks_data = data.get("tracks", {}).get("data", [])
                    return [self._to_unified_track(t) for t in tracks_data]
            except Exception as e:
                print(f"[DeezerProvider] Get playlist error ({playlist_id}): {e}")
        return []

    async def create_playlist(self, name: str, tracks: list[UnifiedTrack], description: str = "") -> str:
        """Create playlist requires user OAuth on Deezer.

        Returns simulated/placeholder identifier when unauthenticated.
        """
        return f"deezer-playlist-{name.lower().replace(' ', '-')}"
