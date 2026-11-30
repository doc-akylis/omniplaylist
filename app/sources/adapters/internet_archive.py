from typing import Any
from urllib.parse import quote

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


class InternetArchiveAdapter(ProviderAdapter):
    """Internet Archive (archive.org) audio adapter — public, keyless, FLAC/WAV/MP3/OGG."""

    provider_id = "internet_archive"
    SEARCH_URL = "https://archive.org/advancedsearch.php"
    META_URL = "https://archive.org/metadata"
    DOWNLOAD_BASE = "https://archive.org/download"

    def __init__(
        self,
        timeout: float = 8.0,
        rate_limiter: AsyncRateLimiter | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.timeout = timeout
        self._rate_limiter = rate_limiter or AsyncRateLimiter(min_interval_sec=0.3)
        self._transport = transport

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="Internet Archive Audio",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            requires_auth=False,
            auth_configured=True,
            supports_search_tracks=True,
            supports_search_artists=True,
            supports_search_albums=True,
            supports_streaming=True,
            supports_download=True,
            formats=["FLAC", "WAV", "MP3 (VBR)", "OGG"],
            rate_limit_info="Público sem chave; rate limit suave recomendado (0.3s).",
            cost_info="Gratuito (Acervo público / Creative Commons / Live Music Archive)",
            restrictions=(
                "Respeitar licença individual do item (licenseurl); derivativos MP3 marcados como is_derivative=True."
            ),
        )

    def _build_client(self) -> httpx.AsyncClient:
        return build_safe_async_client(timeout=self.timeout, transport=self._transport)

    @staticmethod
    def _parse_audio_formats(identifier: str, files: list[dict[str, Any]]) -> list[FormatOption]:
        formats: list[FormatOption] = []
        for f in files:
            name = str(f.get("name") or "")
            fmt = str(f.get("format") or "").lower()
            source = str(f.get("source") or "original").lower()
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if ext not in ("flac", "wav", "mp3", "ogg", "m4a"):
                continue
            is_lossless = ext in ("flac", "wav") or "flac" in fmt
            is_deriv = source == "derivative"
            size_bytes = None
            try:
                size_bytes = int(f["size"]) if f.get("size") else None
            except (ValueError, TypeError):
                pass
            bitrate = None
            try:
                bitrate = int(float(f["bitrate"])) if f.get("bitrate") else None
            except (ValueError, TypeError):
                pass
            dl_url = f"{InternetArchiveAdapter.DOWNLOAD_BASE}/{quote(identifier)}/{quote(name)}"
            formats.append(
                FormatOption(
                    codec="pcm_s16le" if ext == "wav" else ext,
                    container=ext,
                    bitrate_kbps=bitrate,
                    file_size_bytes=size_bytes,
                    is_lossless=is_lossless and not is_deriv,
                    is_derivative=is_deriv,
                    download_url=dl_url,
                )
            )
        # Prefer original lossless first, then original lossy, then derivative
        formats.sort(key=lambda o: (o.is_lossless, not o.is_derivative, o.bitrate_kbps or 0), reverse=True)
        return formats

    async def search_tracks(
        self, query: str, limit: int = 8, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        clean = query.strip()
        if not clean:
            return []

        await self._rate_limiter.acquire()
        q_expr = f"mediatype:audio AND ({clean})"
        if search_type == "live":
            q_expr = f"mediatype:audio AND collection:etree AND ({clean})"
        elif search_type == "album":
            q_expr = f"mediatype:audio AND title:({clean})"
        elif search_type == "artist":
            q_expr = f"mediatype:audio AND creator:({clean})"

        rows = min(max(1, int(limit)), 10)
        page = (max(0, int(offset)) // rows) + 1
        results: list[NormalizedTrackResult] = []
        async with self._build_client() as client:
            resp = await client.get(
                self.SEARCH_URL,
                params={
                    "q": q_expr,
                    "fl[]": ["identifier", "title", "creator", "date", "licenseurl"],
                    "rows": rows,
                    "page": page,
                    "output": "json",
                },
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            docs = ((data.get("response") or {}).get("docs")) or [] if isinstance(data, dict) else []
            for doc in docs[: min(limit, 5)]:
                if not isinstance(doc, dict):
                    continue
                ident = doc.get("identifier")
                if not ident:
                    continue
                detail = await self._fetch_item(client, str(ident), doc)
                if detail:
                    results.append(detail)
        return results

    async def _fetch_item(
        self, client: httpx.AsyncClient, identifier: str, summary_doc: dict[str, Any] | None = None
    ) -> NormalizedTrackResult | None:
        await self._rate_limiter.acquire()
        resp = await client.get(f"{self.META_URL}/{identifier}")
        if resp.status_code == 404:
            return None
        check_http_status(resp, self.provider_id)
        payload = safe_parse_json(resp, self.provider_id)
        if not isinstance(payload, dict):
            return None
        meta = {**(summary_doc or {}), **(payload.get("metadata") or {})}
        files = payload.get("files") or []
        formats = self._parse_audio_formats(identifier, files)
        if not formats:
            return None

        best = formats[0]
        raw_title = meta.get("title") or identifier
        if isinstance(raw_title, list):
            raw_title = raw_title[0]
        raw_creator = meta.get("creator") or meta.get("artist") or "Internet Archive Artist"
        if isinstance(raw_creator, list):
            raw_creator = raw_creator[0]
        license_url = meta.get("licenseurl")
        if isinstance(license_url, list):
            license_url = license_url[0]

        year = None
        date_val = str(meta.get("date") or meta.get("year") or "")
        if len(date_val) >= 4 and date_val[:4].isdigit():
            year = int(date_val[:4])

        # Compute duration and sample rate from file metadata only if explicitly present
        dur_ms = None
        sr_hz = None
        for f in files:
            if dur_ms is None and f.get("length"):
                try:
                    dur_ms = int(float(f["length"]) * 1000)
                except (ValueError, TypeError):
                    pass
            if sr_hz is None and f.get("sample_rate"):
                try:
                    sr_hz = int(float(f["sample_rate"]))
                except (ValueError, TypeError):
                    pass
            if dur_ms is not None and sr_hz is not None:
                break

        origin_cls = "LOSSLESS_SOURCE" if (best.is_lossless and not best.is_derivative) else "LOSSY_SOURCE"
        return NormalizedTrackResult(
            provider_id=self.provider_id,
            provider_name="Internet Archive Audio",
            category=ProviderCategory.AUTHORIZED_DOWNLOAD,
            source_item_id=identifier,
            title=str(raw_title),
            artist=str(raw_creator),
            album=str(meta.get("album")) if meta.get("album") else None,
            duration_ms=dur_ms,
            release_year=year,
            version_type=TrackMatcher.detect_version_type(str(raw_title)),
            cover_url=f"https://archive.org/services/img/{identifier}",
            preview_url=best.download_url,
            download_url=best.download_url,
            is_preview_only=False,
            permission=DownloadPermission(
                status=PermissionStatus.ALLOWED_FREE,
                downloadable=True,
                requires_payment=False,
                license_name="Internet Archive Public/CC",
                license_url=str(license_url) if license_url else None,
                reason="Download autorizado disponível via Internet Archive.",
            ),
            formats=formats,
            declared_codec=best.codec,
            declared_bitrate_kbps=best.bitrate_kbps,
            declared_sample_rate_hz=sr_hz,
            origin_classification=origin_cls,
            suspected_transcode=False,
            license_info=str(license_url) if license_url else "Internet Archive Public Audio",
            raw_metadata={"identifier": identifier, "file_count": len(formats)},
        )

    async def search_artists(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        clean = query.strip()
        if not clean:
            return []
        await self._rate_limiter.acquire()
        async with self._build_client() as client:
            resp = await client.get(
                self.SEARCH_URL,
                params={
                    "q": f"mediatype:audio AND creator:({clean})",
                    "fl[]": ["creator"],
                    "rows": limit,
                    "output": "json",
                },
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            docs = ((data.get("response") or {}).get("docs")) or [] if isinstance(data, dict) else []
            seen: set[str] = set()
            artists: list[dict[str, Any]] = []
            for d in docs:
                cr = d.get("creator")
                if isinstance(cr, list) and cr:
                    cr = cr[0]
                name = str(cr or "").strip()
                if name and name not in seen:
                    seen.add(name)
                    artists.append({"id": name, "name": name})
            return artists[:limit]

    async def search_albums(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        items = await self.search_tracks(query, limit=limit, search_type="album")
        return [{"id": it.source_item_id, "title": it.title, "artist": it.artist} for it in items]

    async def get_track_details(self, item_id: str) -> NormalizedTrackResult | None:
        async with self._build_client() as client:
            return await self._fetch_item(client, item_id)

    async def health_check(self) -> dict[str, Any]:
        try:
            async with self._build_client() as client:
                r = await client.get(self.SEARCH_URL, params={"q": "mediatype:audio", "rows": 1, "output": "json"})
                check_http_status(r, self.provider_id)
                safe_parse_json(r, self.provider_id)
                return {"ok": True, "status": "active", "detail": "Archive.org API acessível"}
        except ProviderRateLimitError as exc:
            return {"ok": False, "status": "rate_limited", "detail": str(exc)}
        except ProviderError as exc:
            return {"ok": False, "status": exc.error_category, "detail": str(exc)}
        except Exception as e:
            return {"ok": False, "status": "unreachable", "detail": sanitize_provider_error(e)}
