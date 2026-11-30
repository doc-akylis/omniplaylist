import time
from typing import Any

import httpx

from app.config import get_settings
from app.core.matcher import TrackMatcher
from app.core.security import build_safe_async_client
from app.providers.deezer import DeezerProvider
from app.providers.itunes import ITunesProvider
from app.providers.musicbrainz import MusicBrainzProvider
from app.providers.rate_limiter import AsyncRateLimiter
from app.sources.base import (
    DownloadPermission,
    NormalizedTrackResult,
    PermissionStatus,
    ProviderAdapter,
    ProviderAuthError,
    ProviderCapabilities,
    ProviderCategory,
    ProviderError,
    ProviderRateLimitError,
    check_http_status,
    safe_parse_json,
    sanitize_provider_error,
)


class ITunesDiscoveryAdapter(ProviderAdapter):
    """iTunes Search API adapter — PREVIEW_STREAMING only (30s AAC preview, NEVER full file download)."""

    provider_id = "itunes"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self._provider = ITunesProvider(transport=transport)

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="iTunes Search API",
            category=ProviderCategory.PREVIEW_STREAMING,
            requires_auth=False,
            auth_configured=True,
            supports_search_tracks=True,
            supports_search_albums=True,
            supports_streaming=True,
            supports_download=False,
            formats=["AAC 256 (Prévia 30s)"],
            rate_limit_info="~20 req/min público sem chave.",
            cost_info="Gratuito (Catálogo & Prévia 30s)",
            restrictions="Fornece apenas prévia de 30s; NÃO disponibiliza arquivo completo.",
        )

    async def search_tracks(
        self, query: str, limit: int = 10, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        matches = await self._provider.search_tracks(query, limit=limit, offset=offset, raise_on_error=True)
        out: list[NormalizedTrackResult] = []
        for idx, m in enumerate(matches):
            if not m.title or not m.artist:
                continue
            out.append(
                NormalizedTrackResult(
                    provider_id=self.provider_id,
                    provider_name="iTunes Search API",
                    category=ProviderCategory.PREVIEW_STREAMING,
                    source_item_id=m.track_id or f"itunes-{idx}-{m.artist}-{m.title}",
                    title=m.title,
                    artist=m.artist,
                    album=m.album,
                    duration_ms=m.duration_ms,
                    release_year=m.release_year,
                    version_type=TrackMatcher.detect_version_type(m.title, m.album),
                    genres=[m.genre] if m.genre else [],
                    cover_url=m.hd_cover_url,
                    preview_url=m.preview_url,
                    download_url=None,
                    is_preview_only=True,
                    permission=DownloadPermission(
                        status=PermissionStatus.PREVIEW_ONLY,
                        downloadable=False,
                        requires_payment=False,
                        reason="iTunes fornece apenas prévia AAC de 30s (não permite download integral).",
                    ),
                    declared_codec="aac",
                    declared_bitrate_kbps=None,
                    origin_classification="LOSSY_SOURCE",
                )
            )
        return out

    async def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        return await self._provider.search_albums(query, limit=limit, raise_on_error=True)

    async def health_check(self) -> dict[str, Any]:
        return await self._provider.health_probe()


class DeezerDiscoveryAdapter(ProviderAdapter):
    """Deezer Public API adapter — PREVIEW_STREAMING only (30s MP3 preview + ISRC/BPM metadata)."""

    provider_id = "deezer"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self._provider = DeezerProvider(transport=transport)

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="Deezer Catalog API",
            category=ProviderCategory.PREVIEW_STREAMING,
            requires_auth=False,
            auth_configured=True,
            supports_search_tracks=True,
            supports_search_artists=True,
            supports_search_albums=True,
            supports_streaming=True,
            supports_download=False,
            formats=["MP3 128 (Prévia 30s)"],
            rate_limit_info="API pública sem chave (~50 req/5s).",
            cost_info="Gratuito (Metadados, ISRC & Prévia 30s)",
            restrictions="Termos proíbem cache offline ou download de faixas completas via API.",
        )

    @staticmethod
    def _to_normalized(t: Any) -> NormalizedTrackResult:
        return NormalizedTrackResult(
            provider_id="deezer",
            provider_name="Deezer API",
            category=ProviderCategory.PREVIEW_STREAMING,
            source_item_id=t.deezer_id or f"{t.artist}-{t.title}",
            title=t.title,
            artist=t.artist,
            album=t.album,
            duration_ms=t.duration_ms,
            isrc=t.isrc,
            release_year=t.release_year,
            version_type=TrackMatcher.detect_version_type(t.title, t.album),
            cover_url=t.hd_cover_url or t.cover_url,
            preview_url=t.preview_url,
            download_url=None,
            is_preview_only=True,
            permission=DownloadPermission(
                status=PermissionStatus.PREVIEW_ONLY,
                downloadable=False,
                requires_payment=False,
                reason="Deezer API disponibiliza apenas prévia de 30s; termos não permitem download completo.",
            ),
            declared_codec="mp3",
            declared_bitrate_kbps=128,
            origin_classification="LOSSY_SOURCE",
        )

    async def search_tracks(
        self, query: str, limit: int = 10, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        tracks = await self._provider.search_tracks(query, limit=limit, offset=offset, raise_on_error=True)
        return [self._to_normalized(t) for t in tracks]

    async def search_artists(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        return await self._provider.search_artists(query, limit=limit, raise_on_error=True)

    async def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        return await self._provider.search_albums(query, limit=limit, raise_on_error=True)

    async def get_track_details(self, item_id: str) -> NormalizedTrackResult | None:
        t = await self._provider.get_track(item_id)
        return self._to_normalized(t) if t is not None else None

    async def health_check(self) -> dict[str, Any]:
        return await self._provider.health_probe()


class MusicBrainzDiscoveryAdapter(ProviderAdapter):
    """MusicBrainz + Cover Art Archive adapter — DISCOVERY only (ISRC, MBID, release dates, HD cover)."""

    provider_id = "musicbrainz"

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_limiter: AsyncRateLimiter | None = None,
    ):
        self._provider = MusicBrainzProvider(transport=transport, rate_limiter=rate_limiter)

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="MusicBrainz + Cover Art Archive",
            category=ProviderCategory.DISCOVERY,
            requires_auth=False,
            auth_configured=True,
            supports_search_tracks=True,
            supports_search_artists=True,
            supports_search_albums=True,
            supports_streaming=False,
            supports_download=False,
            formats=[],
            rate_limit_info="Estrito 1 req/s com User-Agent obrigatório.",
            cost_info="Gratuito (CC0 / Dados abertos)",
            restrictions="Base de metadados canônicos e capas; não hospeda nem distribui áudio.",
        )

    async def search_tracks(
        self, query: str, limit: int = 8, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        q_str = f"isrc:{query.strip()}" if search_type == "isrc" else query.strip()
        matches = await self._provider.search_recordings(q_str, limit=limit, offset=offset, raise_on_error=True)
        out: list[NormalizedTrackResult] = []
        for m in matches:
            if not m.title or not m.artist:
                continue
            out.append(
                NormalizedTrackResult(
                    provider_id=self.provider_id,
                    provider_name="MusicBrainz",
                    category=ProviderCategory.DISCOVERY,
                    source_item_id=m.recording_id or f"{m.artist}-{m.title}",
                    title=m.title,
                    artist=m.artist,
                    album=m.album,
                    duration_ms=m.duration_ms,
                    isrc=m.isrc,
                    mbid=m.recording_id,
                    release_year=m.release_year,
                    version_type=TrackMatcher.detect_version_type(m.title, m.album),
                    cover_url=m.hd_cover_url,
                    download_url=None,
                    is_preview_only=False,
                    permission=DownloadPermission(
                        status=PermissionStatus.NOT_DOWNLOADABLE,
                        downloadable=False,
                        requires_payment=False,
                        reason="MusicBrainz é provedor exclusivo de metadados/ISRC (sem arquivos de áudio).",
                    ),
                )
            )
        return out

    async def search_artists(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        return await self._provider.search_artists(query, limit=limit, raise_on_error=True)

    async def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        return await self._provider.search_albums(query, limit=limit, raise_on_error=True)

    async def health_check(self) -> dict[str, Any]:
        return await self._provider.health_probe()


class DiscogsDiscoveryAdapter(ProviderAdapter):
    """Discogs Database API adapter — DISCOVERY only (physical/digital releases, matrix, labels, versions)."""

    provider_id = "discogs"
    BASE_URL = "https://api.discogs.com"
    USER_AGENT = "OmniPlaylist/2.2 (+https://github.com/doc-akylis/omniplaylist)"

    def __init__(
        self,
        token: str | None = None,
        timeout: float = 8.0,
        rate_limiter: AsyncRateLimiter | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.token = token if token is not None else get_settings().DISCOGS_TOKEN
        self.timeout = timeout
        self._rate_limiter = rate_limiter or AsyncRateLimiter(min_interval_sec=1.0)
        self._transport = transport

    def is_configured(self) -> bool:
        return bool(self.token and self.token.strip())

    def capabilities(self) -> ProviderCapabilities:
        configured = self.is_configured()
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="Discogs Database",
            category=ProviderCategory.DISCOVERY,
            requires_auth=True,
            auth_configured=configured,
            missing_credentials=[] if configured else ["DISCOGS_TOKEN"],
            supports_search_tracks=True,
            supports_search_artists=True,
            supports_search_albums=True,
            supports_streaming=False,
            supports_download=False,
            formats=[],
            rate_limit_info="60 req/min autenticado (DISCOGS_TOKEN) com User-Agent.",
            cost_info="Gratuito (Metadados de lançamentos e edições)",
            restrictions="Banco de catálogo/marketplace; não fornece streaming nem download de áudio.",
        )

    async def search_tracks(
        self, query: str, limit: int = 8, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        if not self.is_configured() or not query.strip():
            return []
        await self._rate_limiter.acquire()
        per_page = min(max(1, int(limit)), 10)
        page = (max(0, int(offset)) // per_page) + 1
        results: list[NormalizedTrackResult] = []
        async with build_safe_async_client(
            timeout=self.timeout,
            headers={
                "User-Agent": self.USER_AGENT,
                "Authorization": f"Discogs token={self.token.strip()}",
            },
            transport=self._transport,
        ) as client:
            resp = await client.get(
                f"{self.BASE_URL}/database/search",
                params={"q": query.strip(), "type": "release", "per_page": per_page, "page": page},
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            rows = (data.get("results") or []) if isinstance(data, dict) else []
            for item in rows[:limit]:
                if not isinstance(item, dict):
                    continue
                full_title = str(item.get("title") or "Unknown")
                if " - " in full_title:
                    artist, title = full_title.split(" - ", 1)
                else:
                    artist, title = "Discogs Artist", full_title
                year = None
                try:
                    year = int(item["year"]) if item.get("year") else None
                except (ValueError, TypeError):
                    pass
                results.append(
                    NormalizedTrackResult(
                        provider_id=self.provider_id,
                        provider_name="Discogs",
                        category=ProviderCategory.DISCOVERY,
                        source_item_id=str(item.get("id") or full_title),
                        title=title.strip(),
                        artist=artist.strip(),
                        release_year=year,
                        version_type=TrackMatcher.detect_version_type(title),
                        genres=[str(g) for g in (item.get("genre") or [])],
                        cover_url=item.get("cover_image") or item.get("thumb"),
                        permission=DownloadPermission(
                            status=PermissionStatus.NOT_DOWNLOADABLE,
                            downloadable=False,
                            reason="Discogs é catálogo de lançamentos; não disponibiliza arquivos de áudio.",
                        ),
                    )
                )
        return results

    async def search_artists(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        if not self.is_configured() or not query.strip():
            return []
        await self._rate_limiter.acquire()
        async with build_safe_async_client(
            timeout=self.timeout,
            headers={"User-Agent": self.USER_AGENT, "Authorization": f"Discogs token={self.token.strip()}"},
            transport=self._transport,
        ) as client:
            resp = await client.get(
                f"{self.BASE_URL}/database/search",
                params={"q": query.strip(), "type": "artist", "per_page": min(max(1, limit), 10)},
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            rows = (data.get("results") or []) if isinstance(data, dict) else []
            return [{"id": str(r.get("id") or ""), "name": r.get("title")} for r in rows[:limit] if isinstance(r, dict)]

    async def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        items = await self.search_tracks(query, limit=limit, search_type="album")
        return [{"id": it.source_item_id, "title": it.title, "artist": it.artist} for it in items]

    async def health_check(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "ok": False,
                "status": "requires_credentials",
                "detail": "Configure DISCOGS_TOKEN",
            }
        try:
            async with build_safe_async_client(
                timeout=self.timeout,
                headers={"User-Agent": self.USER_AGENT, "Authorization": f"Discogs token={self.token.strip()}"},
                transport=self._transport,
            ) as client:
                r = await client.get(f"{self.BASE_URL}/database/search", params={"q": "test", "per_page": 1})
                check_http_status(r, self.provider_id)
                safe_parse_json(r, self.provider_id)
                return {"ok": True, "status": "active", "detail": "Discogs API autenticada e acessível"}
        except ProviderRateLimitError as exc:
            return {"ok": False, "status": "rate_limited", "detail": str(exc)}
        except ProviderError as exc:
            return {"ok": False, "status": exc.error_category, "detail": str(exc)}
        except Exception as e:
            return {"ok": False, "status": "unreachable", "detail": sanitize_provider_error(e)}


class SpotifyDiscoveryAdapter(ProviderAdapter):
    """Spotify Web API adapter — DISCOVERY only (catalog/ISRC metadata; ToS strictly forbids audio download)."""

    provider_id = "spotify"
    TOKEN_URL = "https://accounts.spotify.com/api/token"
    SEARCH_URL = "https://api.spotify.com/v1/search"

    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        timeout: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        cfg = get_settings()
        self.client_id = client_id if client_id is not None else cfg.SPOTIFY_CLIENT_ID
        self.client_secret = client_secret if client_secret is not None else cfg.SPOTIFY_CLIENT_SECRET
        self.timeout = timeout
        self._transport = transport
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    def is_configured(self) -> bool:
        return bool(self.client_id.strip() and self.client_secret.strip())

    def capabilities(self) -> ProviderCapabilities:
        configured = self.is_configured()
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="Spotify Web API",
            category=ProviderCategory.DISCOVERY,
            requires_auth=True,
            auth_configured=configured,
            missing_credentials=[] if configured else ["SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET"],
            supports_search_tracks=True,
            supports_search_artists=True,
            supports_search_albums=True,
            supports_streaming=False,
            supports_download=False,
            formats=[],
            rate_limit_info="OAuth Client Credentials (ToS proíbe download/ripping).",
            cost_info="Gratuito para catálogo/playlists (App Developer)",
            restrictions="Uso restrito a descoberta, ISRC e playlists; download de áudio proibido pelos Termos.",
        )

    async def _get_access_token(self, client: httpx.AsyncClient, *, force_refresh: bool = False) -> str:
        now = time.monotonic()
        if not force_refresh and self._access_token and now < self._token_expires_at:
            return self._access_token
        tok_resp = await client.post(
            self.TOKEN_URL,
            data={"grant_type": "client_credentials"},
            auth=(self.client_id.strip(), self.client_secret.strip()),
        )
        check_http_status(tok_resp, self.provider_id)
        tok_data = safe_parse_json(tok_resp, self.provider_id)
        token = tok_data.get("access_token") if isinstance(tok_data, dict) else None
        if not token:
            raise ProviderAuthError(
                "Token OAuth Spotify ausente na resposta.", provider_id=self.provider_id, status_code=401
            )
        expires_in = float(tok_data.get("expires_in") or 3600.0) if isinstance(tok_data, dict) else 3600.0
        self._access_token = str(token)
        self._token_expires_at = now + max(1.0, expires_in - 30.0)
        return self._access_token

    async def _authorized_search_get(self, client: httpx.AsyncClient, params: dict[str, Any]) -> dict[str, Any]:
        token = await self._get_access_token(client)
        resp = await client.get(
            self.SEARCH_URL,
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )
        if resp.status_code == 401:
            self._access_token = None
            self._token_expires_at = 0.0
            token = await self._get_access_token(client, force_refresh=True)
            resp = await client.get(
                self.SEARCH_URL,
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )
        check_http_status(resp, self.provider_id)
        data = safe_parse_json(resp, self.provider_id)
        return data if isinstance(data, dict) else {}

    async def search_tracks(
        self, query: str, limit: int = 8, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        if not self.is_configured() or not query.strip():
            return []
        q_val = f"isrc:{query.strip()}" if search_type == "isrc" else query.strip()
        async with build_safe_async_client(timeout=self.timeout, transport=self._transport) as client:
            data = await self._authorized_search_get(
                client,
                {"q": q_val, "type": "track", "limit": min(limit, 10), "offset": max(0, int(offset))},
            )
            items = ((data.get("tracks") or {}).get("items")) or []
            out: list[NormalizedTrackResult] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                artists = item.get("artists") or []
                artist_name = (
                    ", ".join(a.get("name", "") for a in artists if isinstance(a, dict) and a.get("name")) or "Unknown"
                )
                album = item.get("album") or {}
                images = album.get("images") or []
                ext_ids = item.get("external_ids") or {}
                title = str(item.get("name") or "Unknown")
                out.append(
                    NormalizedTrackResult(
                        provider_id=self.provider_id,
                        provider_name="Spotify Web API",
                        category=ProviderCategory.DISCOVERY,
                        source_item_id=str(item.get("id") or title),
                        title=title,
                        artist=artist_name,
                        album=album.get("name"),
                        duration_ms=item.get("duration_ms"),
                        isrc=ext_ids.get("isrc"),
                        version_type=TrackMatcher.detect_version_type(title, album.get("name")),
                        cover_url=images[0].get("url") if images and isinstance(images[0], dict) else None,
                        preview_url=None,  # Catalog only: never promote ephemeral/unreliable Spotify preview URLs
                        download_url=None,
                        is_preview_only=False,
                        permission=DownloadPermission(
                            status=PermissionStatus.STREAMING_ONLY,
                            downloadable=False,
                            reason="Spotify Web API não permite download nem streaming direto de faixas (ToS).",
                        ),
                    )
                )
            return out

    async def search_artists(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        if not self.is_configured() or not query.strip():
            return []
        async with build_safe_async_client(timeout=self.timeout, transport=self._transport) as client:
            data = await self._authorized_search_get(
                client, {"q": query.strip(), "type": "artist", "limit": min(limit, 10)}
            )
            items = ((data.get("artists") or {}).get("items")) or []
            return [
                {"id": str(a.get("id") or ""), "name": a.get("name"), "genres": a.get("genres") or []}
                for a in items[:limit]
                if isinstance(a, dict)
            ]

    async def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        if not self.is_configured() or not query.strip():
            return []
        async with build_safe_async_client(timeout=self.timeout, transport=self._transport) as client:
            data = await self._authorized_search_get(
                client, {"q": query.strip(), "type": "album", "limit": min(limit, 10)}
            )
            items = ((data.get("albums") or {}).get("items")) or []
            return [
                {"id": str(al.get("id") or ""), "title": al.get("name"), "release_date": al.get("release_date")}
                for al in items[:limit]
                if isinstance(al, dict)
            ]

    async def health_check(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "ok": False,
                "status": "requires_credentials",
                "detail": "Configure SPOTIFY_CLIENT_ID e SPOTIFY_CLIENT_SECRET",
            }
        try:
            async with build_safe_async_client(timeout=self.timeout, transport=self._transport) as client:
                await self._get_access_token(client, force_refresh=True)
            return {
                "ok": True,
                "status": "active",
                "detail": "Spotify Web API OAuth válida (somente descoberta/catálogo)",
            }
        except ProviderRateLimitError as exc:
            return {"ok": False, "status": "rate_limited", "detail": str(exc)}
        except ProviderError as exc:
            return {"ok": False, "status": exc.error_category, "detail": str(exc)}
        except Exception as e:
            return {"ok": False, "status": "unreachable", "detail": sanitize_provider_error(e)}
