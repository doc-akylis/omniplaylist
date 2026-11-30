from typing import Any

import httpx

from app.config import get_settings
from app.core.matcher import TrackMatcher
from app.core.security import build_safe_async_client
from app.providers.rate_limiter import AsyncRateLimiter
from app.sources.base import (
    DownloadPermission,
    FormatOption,
    NormalizedTrackResult,
    PermissionStatus,
    ProviderAdapter,
    ProviderAuthError,
    ProviderCapabilities,
    ProviderCategory,
    ProviderError,
    ProviderRateLimitError,
    ProviderUpstreamError,
    check_http_status,
    safe_parse_json,
    sanitize_provider_error,
)


class JamendoAdapter(ProviderAdapter):
    """Jamendo API v3.0 adapter — strictly checks audiodownload_allowed === true per track."""

    provider_id = "jamendo"
    BASE_URL = "https://api.jamendo.com/v3.0"

    def __init__(
        self,
        client_id: str | None = None,
        timeout: float = 8.0,
        rate_limiter: AsyncRateLimiter | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.client_id = client_id if client_id is not None else get_settings().JAMENDO_CLIENT_ID
        self.timeout = timeout
        self._rate_limiter = rate_limiter or AsyncRateLimiter(min_interval_sec=0.25)
        self._transport = transport

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_id.strip())

    def capabilities(self) -> ProviderCapabilities:
        configured = self.is_configured()
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="Jamendo Music (v3.0)",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            requires_auth=True,
            auth_configured=configured,
            missing_credentials=[] if configured else ["JAMENDO_CLIENT_ID"],
            supports_search_tracks=True,
            supports_search_artists=True,
            supports_search_albums=True,
            supports_streaming=True,
            supports_download=True,
            formats=["MP3 (VBR/320)", "OGG", "FLAC (quando habilitado)"],
            rate_limit_info="Requer JAMENDO_CLIENT_ID gratuito (portal dev Jamendo).",
            cost_info="Gratuito para uso pessoal/CC; licenciamento comercial via Jamendo Licensing",
            restrictions=(
                "Presença de licença CC NÃO garante download; "
                "exige audiodownload_allowed=true e URL audiodownload válida."
            ),
        )

    def _build_client(self) -> httpx.AsyncClient:
        return build_safe_async_client(timeout=self.timeout, transport=self._transport)

    @staticmethod
    def _raise_if_api_error(data: dict[str, Any]) -> None:
        hdr = data.get("headers")
        if isinstance(hdr, dict) and hdr.get("status") == "failed":
            code = hdr.get("code")
            msg = str(hdr.get("error_message") or "Erro lógico retornado pela API Jamendo.")
            if code in (4, 5):
                raise ProviderAuthError(msg, provider_id="jamendo", status_code=401)
            if code == 22:
                raise ProviderRateLimitError(msg, provider_id="jamendo", status_code=429, retry_after_seconds=2.0)
            raise ProviderUpstreamError(msg, provider_id="jamendo", status_code=502)

    def _item_to_track(self, item: dict[str, Any]) -> NormalizedTrackResult:
        tid = str(item.get("id") or "")
        title = str(item.get("name") or "Unknown")
        artist = str(item.get("artist_name") or "Unknown Artist")
        allowed = item.get("audiodownload_allowed") is True
        dl_url = str(item.get("audiodownload") or "").strip() if allowed else ""
        stream_url = item.get("audio") or None
        lic_url = item.get("license_ccurl")
        dur_sec = item.get("duration")

        if allowed and dl_url:
            perm = DownloadPermission(
                status=PermissionStatus.ALLOWED_FREE,
                downloadable=True,
                requires_payment=False,
                license_name="Creative Commons (Jamendo)",
                license_url=lic_url,
                reason="audiodownload_allowed=true confirmado pela API Jamendo.",
            )
            fmts = [FormatOption(codec="mp3", container="mp3", is_lossless=False, download_url=dl_url)]
        else:
            perm = DownloadPermission(
                status=PermissionStatus.NOT_DOWNLOADABLE,
                downloadable=False,
                requires_payment=False,
                license_name="Creative Commons (Stream Only)" if lic_url else None,
                license_url=lic_url,
                reason="audiodownload_allowed=false na API Jamendo; download bloqueado pelo artista.",
            )
            fmts = []

        return NormalizedTrackResult(
            provider_id=self.provider_id,
            provider_name="Jamendo Music",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            source_item_id=tid,
            title=title,
            artist=artist,
            album=item.get("album_name"),
            duration_ms=int(float(dur_sec) * 1000) if dur_sec else None,
            version_type=TrackMatcher.detect_version_type(title),
            cover_url=item.get("album_image") or item.get("image"),
            preview_url=stream_url,
            download_url=dl_url or None,
            is_preview_only=False,
            permission=perm,
            formats=fmts,
            declared_codec="mp3" if (allowed and dl_url) else None,
            origin_classification="LOSSY_SOURCE" if (allowed and dl_url) else "UNKNOWN_SOURCE",
            license_info=lic_url or "Jamendo",
            raw_metadata={"id": tid, "audiodownload_allowed": allowed},
        )

    async def search_tracks(
        self, query: str, limit: int = 10, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        if not self.is_configured() or not query.strip():
            return []

        await self._rate_limiter.acquire()
        params: dict[str, Any] = {
            "client_id": self.client_id.strip(),
            "format": "json",
            "limit": limit,
            "offset": max(0, int(offset)),
            "include": "musicinfo+licenses",
        }
        if search_type == "artist":
            params["artist_name"] = query.strip()
        elif search_type == "album":
            params["album_name"] = query.strip()
        else:
            params["namesearch"] = query.strip()

        results: list[NormalizedTrackResult] = []
        async with self._build_client() as client:
            resp = await client.get(f"{self.BASE_URL}/tracks/", params=params)
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            if isinstance(data, dict):
                self._raise_if_api_error(data)
                rows = data.get("results") or []
                for item in rows[:limit]:
                    if isinstance(item, dict):
                        results.append(self._item_to_track(item))
        return results

    async def search_artists(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        if not self.is_configured() or not query.strip():
            return []
        await self._rate_limiter.acquire()
        async with self._build_client() as client:
            resp = await client.get(
                f"{self.BASE_URL}/artists/",
                params={
                    "client_id": self.client_id.strip(),
                    "format": "json",
                    "namesearch": query.strip(),
                    "limit": limit,
                },
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            if isinstance(data, dict):
                self._raise_if_api_error(data)
                return [
                    {"id": str(a.get("id") or ""), "name": a.get("name")}
                    for a in (data.get("results") or [])[:limit]
                    if isinstance(a, dict)
                ]
        return []

    async def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        if not self.is_configured() or not query.strip():
            return []
        await self._rate_limiter.acquire()
        async with self._build_client() as client:
            resp = await client.get(
                f"{self.BASE_URL}/albums/",
                params={
                    "client_id": self.client_id.strip(),
                    "format": "json",
                    "namesearch": query.strip(),
                    "limit": limit,
                },
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            if isinstance(data, dict):
                self._raise_if_api_error(data)
                return [
                    {"id": str(al.get("id") or ""), "title": al.get("name"), "artist": al.get("artist_name")}
                    for al in (data.get("results") or [])[:limit]
                    if isinstance(al, dict)
                ]
        return []

    async def get_track_details(self, item_id: str) -> NormalizedTrackResult | None:
        clean_id = (item_id or "").strip()
        if not self.is_configured() or not clean_id:
            return None
        await self._rate_limiter.acquire()
        async with self._build_client() as client:
            resp = await client.get(
                f"{self.BASE_URL}/tracks/",
                params={
                    "client_id": self.client_id.strip(),
                    "format": "json",
                    "id": clean_id,
                    "include": "musicinfo+licenses",
                },
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            if isinstance(data, dict):
                self._raise_if_api_error(data)
                rows = data.get("results") or []
                if rows and isinstance(rows[0], dict):
                    return self._item_to_track(rows[0])
        return None

    async def health_check(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "ok": False,
                "status": "requires_credentials",
                "detail": "Configure JAMENDO_CLIENT_ID",
            }
        try:
            async with self._build_client() as client:
                r = await client.get(
                    f"{self.BASE_URL}/tracks/",
                    params={"client_id": self.client_id.strip(), "format": "json", "limit": 1},
                )
                check_http_status(r, self.provider_id)
                data = safe_parse_json(r, self.provider_id)
                if isinstance(data, dict):
                    self._raise_if_api_error(data)
                return {"ok": True, "status": "active", "detail": "Jamendo API v3.0 conectada"}
        except ProviderRateLimitError as exc:
            return {"ok": False, "status": "rate_limited", "detail": str(exc)}
        except ProviderError as exc:
            return {"ok": False, "status": exc.error_category, "detail": str(exc)}
        except Exception as e:
            return {"ok": False, "status": "unreachable", "detail": sanitize_provider_error(e)}
