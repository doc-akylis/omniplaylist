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
    ProviderCapabilities,
    ProviderCategory,
    ProviderError,
    ProviderRateLimitError,
    check_http_status,
    safe_parse_json,
    sanitize_provider_error,
)


class SoundCloudAdapter(ProviderAdapter):
    """SoundCloud API adapter — strictly checks downloadable=true & non-empty download_url."""

    provider_id = "soundcloud"
    BASE_URL = "https://api.soundcloud.com"

    def __init__(
        self,
        client_id: str | None = None,
        timeout: float = 8.0,
        rate_limiter: AsyncRateLimiter | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.client_id = client_id if client_id is not None else get_settings().SOUNDCLOUD_CLIENT_ID
        self.timeout = timeout
        self._rate_limiter = rate_limiter or AsyncRateLimiter(min_interval_sec=0.3)
        self._transport = transport

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_id.strip())

    def capabilities(self) -> ProviderCapabilities:
        configured = self.is_configured()
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="SoundCloud",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            requires_auth=True,
            auth_configured=configured,
            missing_credentials=[] if configured else ["SOUNDCLOUD_CLIENT_ID"],
            supports_search_tracks=True,
            supports_streaming=True,
            supports_download=True,
            formats=["WAV / MP3 / Original (quando downloadable=true)"],
            rate_limit_info="Requer SOUNDCLOUD_CLIENT_ID / OAuth autorizado.",
            cost_info="Gratuito (somente faixas marcadas como downloadable=true pelo criador)",
            restrictions="Nunca faz stream-ripping de HLS; exige downloadable=true e download_url válida.",
        )

    def _build_client(self) -> httpx.AsyncClient:
        return build_safe_async_client(timeout=self.timeout, transport=self._transport)

    def get_stream_auth(self) -> tuple[dict[str, str], dict[str, str]]:
        """Inject SoundCloud client_id exclusively server-side inside the audio proxy."""
        if not self.is_configured():
            return {}, {}
        return {}, {"client_id": self.client_id.strip()}

    def _item_to_track(self, item: dict[str, Any]) -> NormalizedTrackResult:
        tid = str(item.get("id") or "")
        title = str(item.get("title") or "Unknown")
        user = item.get("user") or {}
        artist = str(user.get("username") or "SoundCloud Artist")
        is_dl = item.get("downloadable") is True
        # Never embed client_id directly into stored download_url/preview_url; proxy injects server-side auth
        dl_url = str(item.get("download_url") or "").strip() if is_dl else ""
        orig_fmt = str(item.get("original_format") or "").strip().lower() or None
        is_lossless = orig_fmt in ("wav", "flac", "aiff") if orig_fmt else False

        if is_dl and dl_url:
            perm = DownloadPermission(
                status=PermissionStatus.ALLOWED_FREE,
                downloadable=True,
                requires_payment=False,
                license_name=str(item.get("license") or "SoundCloud Creator Download"),
                reason="downloadable=true e download_url confirmados.",
            )
            fmts = (
                [
                    FormatOption(
                        codec=orig_fmt,
                        container=orig_fmt,
                        is_lossless=is_lossless,
                        download_url=dl_url,
                    )
                ]
                if orig_fmt
                else []
            )
        else:
            perm = DownloadPermission(
                status=PermissionStatus.STREAMING_ONLY,
                downloadable=False,
                requires_payment=False,
                reason="Faixa SoundCloud com downloadable=false (stream-ripping bloqueado).",
            )
            fmts = []

        return NormalizedTrackResult(
            provider_id=self.provider_id,
            provider_name="SoundCloud",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            source_item_id=tid,
            title=title,
            artist=artist,
            duration_ms=int(item["duration"]) if item.get("duration") else None,
            version_type=TrackMatcher.detect_version_type(title),
            genres=[str(item["genre"])] if item.get("genre") else [],
            cover_url=item.get("artwork_url"),
            preview_url=item.get("stream_url"),
            download_url=dl_url or None,
            is_preview_only=False,
            permission=perm,
            formats=fmts,
            declared_codec=orig_fmt if (is_dl and dl_url) else None,
            origin_classification=(
                "LOSSLESS_SOURCE"
                if (is_dl and is_lossless)
                else ("LOSSY_SOURCE" if (is_dl and orig_fmt) else "UNKNOWN_SOURCE")
            ),
            license_info=str(item.get("license") or "SoundCloud"),
            raw_metadata={"id": tid, "downloadable": is_dl},
        )

    async def search_tracks(
        self, query: str, limit: int = 10, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        if not self.is_configured() or not query.strip():
            return []

        await self._rate_limiter.acquire()
        results: list[NormalizedTrackResult] = []
        async with self._build_client() as client:
            resp = await client.get(
                f"{self.BASE_URL}/tracks",
                params={
                    "q": query.strip(),
                    "limit": limit,
                    "offset": max(0, int(offset)),
                    "client_id": self.client_id.strip(),
                },
            )
            check_http_status(resp, self.provider_id)
            items = safe_parse_json(resp, self.provider_id)
            if not isinstance(items, list):
                return []
            for item in items[:limit]:
                if isinstance(item, dict):
                    results.append(self._item_to_track(item))
        return results

    async def get_track_details(self, item_id: str) -> NormalizedTrackResult | None:
        clean_id = (item_id or "").strip()
        if not self.is_configured() or not clean_id:
            return None
        await self._rate_limiter.acquire()
        async with self._build_client() as client:
            resp = await client.get(
                f"{self.BASE_URL}/tracks/{clean_id}",
                params={"client_id": self.client_id.strip()},
            )
            if resp.status_code == 404:
                return None
            check_http_status(resp, self.provider_id)
            item = safe_parse_json(resp, self.provider_id)
            if not isinstance(item, dict):
                return None
            return self._item_to_track(item)

    async def health_check(self) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "ok": False,
                "status": "requires_credentials",
                "detail": "Configure SOUNDCLOUD_CLIENT_ID",
            }
        try:
            async with self._build_client() as client:
                r = await client.get(
                    f"{self.BASE_URL}/tracks",
                    params={"q": "test", "limit": 1, "client_id": self.client_id.strip()},
                )
                check_http_status(r, self.provider_id)
                safe_parse_json(r, self.provider_id)
                return {"ok": True, "status": "active", "detail": "SoundCloud API acessível"}
        except ProviderRateLimitError as exc:
            return {"ok": False, "status": "rate_limited", "detail": str(exc)}
        except ProviderError as exc:
            return {"ok": False, "status": exc.error_category, "detail": str(exc)}
        except Exception as e:
            return {"ok": False, "status": "unreachable", "detail": sanitize_provider_error(e)}
