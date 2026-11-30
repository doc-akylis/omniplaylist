from typing import Any

import httpx

from app.core.matcher import TrackMatcher
from app.core.security import build_safe_async_client
from app.providers.rate_limiter import AsyncRateLimiter
from app.sources.base import (
    DownloadPermission,
    FormatOption,
    NormalizedTrackResult,
    PermissionStatus,
    ProviderAdapter,
    ProviderCapabilities,
    ProviderCategory,
    ProviderError,
    ProviderRateLimitError,
    check_http_status,
    safe_parse_json,
    sanitize_provider_error,
)


class AudiusAdapter(ProviderAdapter):
    """Audius REST API v1 adapter — checks per-track downloadable / is_downloadable flag strictly."""

    provider_id = "audius"
    BASE_URL = "https://api.audius.co/v1"
    APP_NAME = "OmniPlaylist"

    def __init__(
        self,
        timeout: float = 8.0,
        rate_limiter: AsyncRateLimiter | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.timeout = timeout
        self._rate_limiter = rate_limiter or AsyncRateLimiter(min_interval_sec=0.25)
        self._transport = transport

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="Audius",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            requires_auth=False,
            auth_configured=True,
            supports_search_tracks=True,
            supports_search_artists=True,
            supports_streaming=True,
            supports_download=True,
            formats=["MP3 / Original (quando downloadable=true)"],
            rate_limit_info="API pública v1 sem chave obrigatória (parâmetro app_name).",
            cost_info="Gratuito (Artistas independentes / Eletrônica / Remixes)",
            restrictions=(
                "Download permitido SOMENTE quando o artista habilita is_downloadable/"
                "downloadable=true; caso contrário apenas streaming."
            ),
        )

    def _build_client(self) -> httpx.AsyncClient:
        return build_safe_async_client(timeout=self.timeout, transport=self._transport)

    def _item_to_track(self, item: dict[str, Any]) -> NormalizedTrackResult:
        tid = str(item.get("id") or "")
        title = str(item.get("title") or "Unknown Title")
        user = item.get("user") or {}
        artist = str(user.get("name") or user.get("handle") or "Unknown Artist")
        is_dl = bool(item.get("is_downloadable") or item.get("downloadable"))
        stream_url = f"{self.BASE_URL}/tracks/{tid}/stream?app_name={self.APP_NAME}" if tid else None
        dl_url = item.get("download_url") or (
            f"{self.BASE_URL}/tracks/{tid}/stream?app_name={self.APP_NAME}&download=true" if (is_dl and tid) else None
        )
        artwork = item.get("artwork") or {}
        cover_url = artwork.get("1000x1000") or artwork.get("480x480") or artwork.get("150x150")
        dur_sec = item.get("duration")

        # Never fabricate bitrate_kbps if Audius payload omits it
        raw_bitrate = item.get("bitrate")
        bitrate_kbps: int | None = None
        if raw_bitrate is not None:
            try:
                bitrate_kbps = int(raw_bitrate)
            except (ValueError, TypeError):
                bitrate_kbps = None

        if is_dl and dl_url:
            perm = DownloadPermission(
                status=PermissionStatus.ALLOWED_FREE,
                downloadable=True,
                requires_payment=False,
                license_name="Audius Creator Free Download",
                reason="Artista habilitou download gratuito na faixa Audius (downloadable=true).",
            )
            fmts = [
                FormatOption(
                    codec="mp3",
                    container="mp3",
                    bitrate_kbps=bitrate_kbps,
                    is_lossless=False,
                    download_url=dl_url,
                )
            ]
        else:
            perm = DownloadPermission(
                status=PermissionStatus.STREAMING_ONLY,
                downloadable=False,
                requires_payment=False,
                reason="Faixa Audius com downloadable=false (apenas streaming permitido).",
            )
            fmts = []

        return NormalizedTrackResult(
            provider_id=self.provider_id,
            provider_name="Audius",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            source_item_id=tid,
            title=title,
            artist=artist,
            duration_ms=int(float(dur_sec) * 1000) if dur_sec else None,
            version_type=TrackMatcher.detect_version_type(title),
            genres=[str(item["genre"])] if item.get("genre") else [],
            cover_url=cover_url,
            preview_url=stream_url,
            download_url=dl_url if is_dl else None,
            is_preview_only=False,
            permission=perm,
            formats=fmts,
            declared_codec="mp3" if (is_dl and dl_url) else None,
            declared_bitrate_kbps=bitrate_kbps,
            origin_classification="LOSSY_SOURCE" if (is_dl and dl_url) else "UNKNOWN_SOURCE",
            license_info="Audius Download Enabled" if (is_dl and dl_url) else "Audius Stream Only",
            raw_metadata={"id": tid, "downloadable": is_dl},
        )

    async def search_tracks(
        self, query: str, limit: int = 10, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        clean = query.strip()
        if not clean:
            return []

        await self._rate_limiter.acquire()
        results: list[NormalizedTrackResult] = []
        async with self._build_client() as client:
            resp = await client.get(
                f"{self.BASE_URL}/tracks/search",
                params={"query": clean, "limit": limit, "offset": max(0, int(offset)), "app_name": self.APP_NAME},
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            items = (data.get("data") or []) if isinstance(data, dict) else []
            for item in items[:limit]:
                if isinstance(item, dict):
                    results.append(self._item_to_track(item))
        return results

    async def search_artists(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        clean = query.strip()
        if not clean:
            return []
        await self._rate_limiter.acquire()
        async with self._build_client() as client:
            resp = await client.get(
                f"{self.BASE_URL}/users/search",
                params={"query": clean, "limit": limit, "app_name": self.APP_NAME},
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            users = (data.get("data") or []) if isinstance(data, dict) else []
            return [
                {"id": str(u.get("id") or ""), "name": u.get("name"), "handle": u.get("handle")}
                for u in users[:limit]
                if isinstance(u, dict)
            ]

    async def get_track_details(self, item_id: str) -> NormalizedTrackResult | None:
        clean_id = (item_id or "").strip()
        if not clean_id:
            return None
        await self._rate_limiter.acquire()
        async with self._build_client() as client:
            resp = await client.get(f"{self.BASE_URL}/tracks/{clean_id}", params={"app_name": self.APP_NAME})
            if resp.status_code == 404:
                return None
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            item = data.get("data") if isinstance(data, dict) else None
            if not isinstance(item, dict):
                return None
            return self._item_to_track(item)

    async def health_check(self) -> dict[str, Any]:
        try:
            async with self._build_client() as client:
                r = await client.get(
                    f"{self.BASE_URL}/tracks/trending",
                    params={"limit": 1, "app_name": self.APP_NAME},
                )
                check_http_status(r, self.provider_id)
                safe_parse_json(r, self.provider_id)
                return {"ok": True, "status": "active", "detail": "Audius v1 Discovery API acessível"}
        except ProviderRateLimitError as exc:
            return {"ok": False, "status": "rate_limited", "detail": str(exc)}
        except ProviderError as exc:
            return {"ok": False, "status": exc.error_category, "detail": str(exc)}
        except Exception as e:
            return {"ok": False, "status": "unreachable", "detail": sanitize_provider_error(e)}
