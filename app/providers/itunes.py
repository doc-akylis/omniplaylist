import logging
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.security import build_safe_async_client
from app.providers.errors import (
    ProviderError,
    ProviderRateLimitError,
    ProviderUpstreamError,
    check_http_status,
    safe_parse_json,
    sanitize_provider_error,
)

logger = logging.getLogger("omniplaylist.providers.itunes")


@dataclass
class ITunesMatch:
    """Metadata and media links returned by iTunes Search API."""

    track_id: str | None = None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_ms: int | None = None
    hd_cover_url: str | None = None
    preview_url: str | None = None
    release_year: int | None = None
    genre: str | None = None


class ITunesProvider:
    """Async iTunes Public Search API client (no API key required)."""

    BASE_URL = "https://itunes.apple.com/search"

    def __init__(
        self,
        timeout: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.timeout = timeout
        self._transport = transport

    def _build_client(self) -> Any:
        return build_safe_async_client(timeout=self.timeout, transport=self._transport)

    async def search_tracks(
        self,
        query: str,
        limit: int = 10,
        *,
        offset: int = 0,
        raise_on_error: bool = False,
    ) -> list[ITunesMatch]:
        """Search iTunes for multiple tracks and return HD covers, previews, and release years."""
        term = (query or "").strip()
        if not term:
            return []

        params = {"term": term, "entity": "song", "limit": limit, "offset": max(0, int(offset))}
        async with self._build_client() as client:
            try:
                resp = await client.get(self.BASE_URL, params=params)
                check_http_status(resp, "itunes")
                data = safe_parse_json(resp, "itunes")
                results = data.get("results") or [] if isinstance(data, dict) else []
                matches: list[ITunesMatch] = []
                for item in results:
                    if not isinstance(item, dict):
                        continue
                    art_100 = item.get("artworkUrl100")
                    hd_cover = art_100.replace("100x100bb", "1400x1400bb") if art_100 else None
                    release_date = item.get("releaseDate")
                    release_year = None
                    if release_date and len(release_date) >= 4:
                        try:
                            release_year = int(release_date[:4])
                        except ValueError:
                            pass
                    dur_ms = None
                    if item.get("trackTimeMillis"):
                        try:
                            dur_ms = int(item["trackTimeMillis"])
                        except (ValueError, TypeError):
                            pass
                    raw_tid = item.get("trackId")
                    matches.append(
                        ITunesMatch(
                            track_id=str(raw_tid) if raw_tid is not None else None,
                            title=item.get("trackName"),
                            artist=item.get("artistName"),
                            album=item.get("collectionName"),
                            duration_ms=dur_ms,
                            hd_cover_url=hd_cover,
                            preview_url=item.get("previewUrl"),
                            release_year=release_year,
                            genre=item.get("primaryGenreName"),
                        )
                    )
                return matches
            except ProviderError:
                if raise_on_error:
                    raise
            except Exception as exc:
                logger.warning("iTunes search error for term=%r: %s", term, sanitize_provider_error(exc))
                if raise_on_error:
                    raise ProviderUpstreamError(str(exc), provider_id="itunes") from exc
        return []

    async def search_albums(
        self,
        query: str,
        limit: int = 10,
        *,
        offset: int = 0,
        raise_on_error: bool = False,
    ) -> list[dict[str, Any]]:
        """Search albums via iTunes Search API."""
        term = (query or "").strip()
        if not term:
            return []
        params = {"term": term, "entity": "album", "limit": limit, "offset": max(0, int(offset))}
        async with self._build_client() as client:
            try:
                resp = await client.get(self.BASE_URL, params=params)
                check_http_status(resp, "itunes")
                data = safe_parse_json(resp, "itunes")
                results = data.get("results") or [] if isinstance(data, dict) else []
                return [
                    {
                        "id": str(it.get("collectionId") or ""),
                        "title": it.get("collectionName"),
                        "artist": it.get("artistName"),
                        "track_count": it.get("trackCount"),
                        "cover_url": it.get("artworkUrl100"),
                    }
                    for it in results[:limit]
                    if isinstance(it, dict)
                ]
            except ProviderError:
                if raise_on_error:
                    raise
            except Exception as exc:
                logger.warning("iTunes album search error: %s", sanitize_provider_error(exc))
                if raise_on_error:
                    raise ProviderUpstreamError(str(exc), provider_id="itunes") from exc
        return []

    async def health_probe(self) -> dict[str, Any]:
        """Run a lightweight live probe against iTunes Search API."""
        try:
            async with self._build_client() as client:
                r = await client.get(self.BASE_URL, params={"term": "music", "entity": "song", "limit": 1})
                check_http_status(r, "itunes")
                safe_parse_json(r, "itunes")
                return {"ok": True, "status": "active", "detail": "iTunes Search API pública acessível (prévia 30s)"}
        except ProviderRateLimitError as exc:
            return {"ok": False, "status": "rate_limited", "detail": str(exc)}
        except Exception as exc:
            return {"ok": False, "status": "unreachable", "detail": sanitize_provider_error(exc)}

    async def search_track(self, artist: str, title: str) -> ITunesMatch | None:
        """Search iTunes for a single best-matching track."""
        term = f"{artist} {title}".strip()
        matches = await self.search_tracks(term, limit=3)
        return matches[0] if matches else None
