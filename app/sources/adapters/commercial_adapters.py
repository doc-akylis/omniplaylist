from typing import Any

import httpx

from app.config import get_settings
from app.core.matcher import TrackMatcher
from app.core.security import build_safe_async_client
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


class _BaseCommercialDeliveryAdapter(ProviderAdapter):
    """Base for B2B commercial delivery adapters: never fakes availability when credentials are missing."""

    category = ProviderCategory.COMMERCIAL_DELIVERY
    default_formats: list[str] = ["FLAC", "WAV", "MP3 320"]

    def _missing_creds(self) -> list[str]:
        return []

    def is_configured(self) -> bool:
        return len(self._missing_creds()) == 0

    async def _probe_endpoint(self) -> tuple[str, dict[str, str], dict[str, Any]]:
        return "", {}, {}

    async def health_check(self) -> dict[str, Any]:
        missing = self._missing_creds()
        if missing:
            return {
                "ok": False,
                "status": "requires_credentials",
                "detail": f"Contrato B2B / credenciais pendentes: {', '.join(missing)}",
            }
        probe_url, hdrs, params = await self._probe_endpoint()
        if not probe_url:
            return {
                "ok": True,
                "status": "configured",
                "detail": "Credenciais comerciais configuradas (requer aprovação explícita antes de cobrança).",
            }
        try:
            async with build_safe_async_client(
                timeout=getattr(self, "timeout", 8.0), headers=hdrs, transport=getattr(self, "_transport", None)
            ) as client:
                resp = await client.get(probe_url, params=params)
                check_http_status(resp, self.provider_id)
                safe_parse_json(resp, self.provider_id)
                return {
                    "ok": True,
                    "status": "active",
                    "detail": "API B2B autenticada e acessível (requer aprovação explícita antes de cobrança).",
                }
        except ProviderRateLimitError as exc:
            return {"ok": False, "status": "rate_limited", "detail": str(exc)}
        except ProviderError as exc:
            return {"ok": False, "status": exc.error_category, "detail": str(exc)}
        except Exception as exc:
            return {"ok": False, "status": "unreachable", "detail": sanitize_provider_error(exc)}


class SevenDigitalMassiveMusicAdapter(_BaseCommercialDeliveryAdapter):
    """7digital / MassiveMusic B2B commercial delivery adapter."""

    provider_id = "sevendigital"
    BASE_URL = "https://api.7digital.com/1.2"

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        timeout: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        cfg = get_settings()
        self.api_key = api_key if api_key is not None else cfg.SEVENDIGITAL_API_KEY
        self.api_secret = api_secret if api_secret is not None else cfg.SEVENDIGITAL_API_SECRET
        self.timeout = timeout
        self._transport = transport

    def _missing_creds(self) -> list[str]:
        missing = []
        if not self.api_key.strip():
            missing.append("SEVENDIGITAL_API_KEY")
        if not self.api_secret.strip():
            missing.append("SEVENDIGITAL_API_SECRET")
        return missing

    def capabilities(self) -> ProviderCapabilities:
        missing = self._missing_creds()
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="7digital / MassiveMusic B2B",
            category=ProviderCategory.COMMERCIAL_DELIVERY,
            requires_auth=True,
            auth_configured=len(missing) == 0,
            missing_credentials=missing,
            supports_search_tracks=True,
            supports_search_artists=True,
            supports_search_albums=True,
            supports_streaming=True,
            supports_download=True,
            formats=["FLAC 16/24-bit", "MP3 320", "AAC"],
            rate_limit_info="Definido por contrato comercial Songtradr/MassiveMusic.",
            cost_info="Pago / Contrato B2B (licenciamento + entrega por faixa)",
            restrictions="Exige acordo comercial ativo; aquisições pagas exigem aprovação explícita do usuário.",
        )

    async def _probe_endpoint(self) -> tuple[str, dict[str, str], dict[str, Any]]:
        return (
            f"{self.BASE_URL}/track/search",
            {"Accept": "application/json"},
            {"q": "test", "oauth_consumer_key": self.api_key.strip(), "pagesize": 1},
        )

    async def search_tracks(
        self, query: str, limit: int = 8, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        if not self.is_configured() or not query.strip():
            return []
        pagesize = max(1, int(limit))
        page = (max(0, int(offset)) // pagesize) + 1
        results: list[NormalizedTrackResult] = []
        async with build_safe_async_client(timeout=self.timeout, transport=self._transport) as client:
            resp = await client.get(
                f"{self.BASE_URL}/track/search",
                params={
                    "q": query.strip(),
                    "oauth_consumer_key": self.api_key.strip(),
                    "pagesize": pagesize,
                    "page": page,
                },
                headers={"Accept": "application/json"},
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            items = ((data.get("searchResults") or {}).get("searchResult")) or [] if isinstance(data, dict) else []
            for row in items[:limit]:
                if not isinstance(row, dict):
                    continue
                trk = row.get("track") or row
                if not isinstance(trk, dict):
                    continue
                tid = str(trk.get("id") or "")
                title = str(trk.get("title") or "Unknown")
                artist = str(((trk.get("artist") or {}).get("name")) or "Unknown Artist")
                price_info = (trk.get("price") or {}).get("formattedPrice") or "Sob contrato/compra"
                dl_url = trk.get("downloadUrl") or trk.get("download_url")
                raw_fmt = str(trk.get("format") or trk.get("codec") or "").strip().lower() or None
                if not raw_fmt and isinstance(dl_url, str) and "." in dl_url.rsplit("/", 1)[-1]:
                    ext = dl_url.rsplit(".", 1)[-1].split("?", 1)[0].lower()
                    if ext in ("flac", "wav", "mp3", "aac", "m4a"):
                        raw_fmt = ext
                is_lossless = raw_fmt in ("flac", "wav", "alac", "aiff") if raw_fmt else False
                results.append(
                    NormalizedTrackResult(
                        provider_id=self.provider_id,
                        provider_name="7digital / MassiveMusic",
                        category=ProviderCategory.COMMERCIAL_DELIVERY,
                        source_item_id=tid,
                        title=title,
                        artist=artist,
                        album=(trk.get("release") or {}).get("title"),
                        duration_ms=int(trk["duration"]) * 1000 if trk.get("duration") else None,
                        isrc=trk.get("isrc"),
                        version_type=TrackMatcher.detect_version_type(title),
                        cover_url=(trk.get("release") or {}).get("image"),
                        download_url=dl_url,
                        permission=DownloadPermission(
                            status=PermissionStatus.ALLOWED_COMMERCIAL_REQUIRES_APPROVAL,
                            downloadable=bool(dl_url),
                            requires_payment=True,
                            requires_credentials=True,
                            estimated_cost_label=str(price_info),
                            license_name="7digital Commercial Delivery",
                            reason="Entrega comercial licenciada; exige aprovação explícita antes da compra.",
                        ),
                        formats=[
                            FormatOption(
                                codec=raw_fmt,
                                container=raw_fmt,
                                is_lossless=is_lossless,
                                download_url=dl_url,
                            )
                        ]
                        if (dl_url and raw_fmt)
                        else [],
                        declared_codec=raw_fmt,
                        origin_classification=(
                            "LOSSLESS_SOURCE" if is_lossless else ("LOSSY_SOURCE" if raw_fmt else "UNKNOWN_SOURCE")
                        ),
                        requires_payment=True,
                        estimated_cost_label=str(price_info),
                    )
                )
        return results


class TheRightsFoundryAdapter(_BaseCommercialDeliveryAdapter):
    """The Rights Foundry B2B pre-cleared music licensing & master delivery adapter."""

    provider_id = "rights_foundry"
    BASE_URL = "https://api.therightsfoundry.com/v1"

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.api_key = api_key if api_key is not None else get_settings().RIGHTS_FOUNDRY_API_KEY
        self.timeout = timeout
        self._transport = transport

    def _missing_creds(self) -> list[str]:
        return [] if self.api_key.strip() else ["RIGHTS_FOUNDRY_API_KEY"]

    def capabilities(self) -> ProviderCapabilities:
        missing = self._missing_creds()
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="The Rights Foundry",
            category=ProviderCategory.COMMERCIAL_DELIVERY,
            requires_auth=True,
            auth_configured=len(missing) == 0,
            missing_credentials=missing,
            supports_search_tracks=True,
            supports_streaming=True,
            supports_download=True,
            formats=["WAV 24-bit", "FLAC", "MP3 320"],
            rate_limit_info="Gerenciado por plano de API B2B.",
            cost_info="Pago / Licença Cleared-at-Source B2B",
            restrictions="Exige RIGHTS_FOUNDRY_API_KEY contratada e aprovação explícita de aquisição.",
        )

    async def _probe_endpoint(self) -> tuple[str, dict[str, str], dict[str, Any]]:
        return (
            f"{self.BASE_URL}/tracks/search",
            {"Authorization": f"Bearer {self.api_key.strip()}"},
            {"q": "test", "limit": 1},
        )

    async def search_tracks(
        self, query: str, limit: int = 8, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        if not self.is_configured() or not query.strip():
            return []
        results: list[NormalizedTrackResult] = []
        async with build_safe_async_client(
            timeout=self.timeout,
            headers={"Authorization": f"Bearer {self.api_key.strip()}"},
            transport=self._transport,
        ) as client:
            resp = await client.get(
                f"{self.BASE_URL}/tracks/search",
                params={"q": query.strip(), "limit": limit, "offset": max(0, int(offset))},
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            tracks = (data.get("tracks") or []) if isinstance(data, dict) else []
            for item in tracks[:limit]:
                if not isinstance(item, dict):
                    continue
                tid = str(item.get("id") or "")
                dl_url = item.get("master_download_url") or item.get("download_url")
                price_label = item.get("license_fee") or "Licença B2B"
                codec = str(item.get("codec") or item.get("format") or "").strip().lower() or None
                bit_depth = int(item["bit_depth"]) if item.get("bit_depth") else None
                sample_rate_hz = int(item["sample_rate_hz"]) if item.get("sample_rate_hz") else None
                is_lossless = codec in ("wav", "flac", "aiff", "alac") if codec else False
                results.append(
                    NormalizedTrackResult(
                        provider_id=self.provider_id,
                        provider_name="The Rights Foundry",
                        category=ProviderCategory.COMMERCIAL_DELIVERY,
                        source_item_id=tid,
                        title=str(item.get("title") or "Unknown"),
                        artist=str(item.get("artist") or "Unknown"),
                        isrc=item.get("isrc"),
                        duration_ms=item.get("duration_ms"),
                        version_type=TrackMatcher.detect_version_type(str(item.get("title") or "")),
                        download_url=dl_url,
                        permission=DownloadPermission(
                            status=PermissionStatus.ALLOWED_COMMERCIAL_REQUIRES_APPROVAL,
                            downloadable=bool(dl_url),
                            requires_payment=True,
                            requires_credentials=True,
                            estimated_cost_label=str(price_label),
                            license_name="The Rights Foundry Master/Sync License",
                            reason="Entrega comercial B2B; requer aprovação explícita do usuário.",
                        ),
                        formats=[
                            FormatOption(
                                codec=codec,
                                container=codec,
                                bit_depth=bit_depth,
                                sample_rate_hz=sample_rate_hz,
                                is_lossless=is_lossless,
                                download_url=dl_url,
                            )
                        ]
                        if (dl_url and codec)
                        else [],
                        declared_codec=codec,
                        declared_bit_depth=bit_depth,
                        declared_sample_rate_hz=sample_rate_hz,
                        origin_classification=(
                            "LOSSLESS_SOURCE" if is_lossless else ("LOSSY_SOURCE" if codec else "UNKNOWN_SOURCE")
                        ),
                        requires_payment=True,
                        estimated_cost_label=str(price_label),
                    )
                )
        return results


class QobuzPartnerAdapter(_BaseCommercialDeliveryAdapter):
    """Qobuz Hi-Res partner delivery adapter (requires official Qobuz App ID + authorized token)."""

    provider_id = "qobuz"
    BASE_URL = "https://www.qobuz.com/api.json/0.2"

    def __init__(
        self,
        app_id: str | None = None,
        user_token: str | None = None,
        timeout: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        cfg = get_settings()
        self.app_id = app_id if app_id is not None else cfg.QOBUZ_APP_ID
        self.user_token = user_token if user_token is not None else cfg.QOBUZ_USER_TOKEN
        self.timeout = timeout
        self._transport = transport

    def _missing_creds(self) -> list[str]:
        missing = []
        if not self.app_id.strip():
            missing.append("QOBUZ_APP_ID")
        if not self.user_token.strip():
            missing.append("QOBUZ_USER_TOKEN")
        return missing

    def capabilities(self) -> ProviderCapabilities:
        missing = self._missing_creds()
        return ProviderCapabilities(
            provider_id=self.provider_id,
            name="Qobuz Hi-Res Partner",
            category=ProviderCategory.COMMERCIAL_DELIVERY,
            requires_auth=True,
            auth_configured=len(missing) == 0,
            missing_credentials=missing,
            supports_search_tracks=True,
            supports_search_albums=True,
            supports_streaming=True,
            supports_download=True,
            formats=["FLAC 24-bit/192kHz", "FLAC 16-bit/44.1kHz"],
            rate_limit_info="Parceria oficial Qobuz obrigatória.",
            cost_info="Pago / Compra Hi-Res ou Parceria Comercial",
            restrictions=(
                "Qobuz não possui API pública de download gratuito; exige parceria oficial e compra autorizada."
            ),
        )

    async def _probe_endpoint(self) -> tuple[str, dict[str, str], dict[str, Any]]:
        return (
            f"{self.BASE_URL}/track/search",
            {"X-App-Id": self.app_id.strip(), "X-User-Auth-Token": self.user_token.strip()},
            {"query": "test", "limit": 1},
        )

    async def search_tracks(
        self, query: str, limit: int = 8, search_type: str = "track", offset: int = 0
    ) -> list[NormalizedTrackResult]:
        if not self.is_configured() or not query.strip():
            return []
        results: list[NormalizedTrackResult] = []
        async with build_safe_async_client(
            timeout=self.timeout,
            headers={"X-App-Id": self.app_id.strip(), "X-User-Auth-Token": self.user_token.strip()},
            transport=self._transport,
        ) as client:
            resp = await client.get(
                f"{self.BASE_URL}/track/search",
                params={"query": query.strip(), "limit": limit, "offset": max(0, int(offset))},
            )
            check_http_status(resp, self.provider_id)
            data = safe_parse_json(resp, self.provider_id)
            items = ((data.get("tracks") or {}).get("items")) or [] if isinstance(data, dict) else []
            for item in items[:limit]:
                if not isinstance(item, dict):
                    continue
                tid = str(item.get("id") or "")
                title = str(item.get("title") or "Unknown")
                artist = str(((item.get("performer") or {}).get("name")) or "Unknown")
                dl_url = item.get("authorized_download_url")
                raw_bd = item.get("maximum_bit_depth")
                raw_sr = item.get("maximum_sampling_rate")
                bit_depth = int(raw_bd) if raw_bd is not None else None
                sr_hz: int | None = None
                if raw_sr is not None:
                    sr_val = float(raw_sr)
                    sr_hz = int(sr_val * 1000) if sr_val < 1000 else int(sr_val)
                declared_codec = "flac" if (bit_depth is not None or sr_hz is not None or dl_url) else None
                results.append(
                    NormalizedTrackResult(
                        provider_id=self.provider_id,
                        provider_name="Qobuz Hi-Res",
                        category=ProviderCategory.COMMERCIAL_DELIVERY,
                        source_item_id=tid,
                        title=title,
                        artist=artist,
                        album=(item.get("album") or {}).get("title"),
                        duration_ms=int(item["duration"]) * 1000 if item.get("duration") else None,
                        isrc=item.get("isrc"),
                        version_type=TrackMatcher.detect_version_type(title),
                        download_url=dl_url,
                        permission=DownloadPermission(
                            status=PermissionStatus.ALLOWED_COMMERCIAL_REQUIRES_APPROVAL,
                            downloadable=bool(dl_url),
                            requires_payment=True,
                            requires_credentials=True,
                            estimated_cost_label="Compra Hi-Res Qobuz",
                            license_name="Qobuz Commercial Purchase",
                            reason="Entrega comercial Hi-Res; requer aprovação explícita do usuário.",
                        ),
                        formats=[
                            FormatOption(
                                codec="flac",
                                container="flac",
                                bit_depth=bit_depth,
                                sample_rate_hz=sr_hz,
                                is_lossless=True,
                                download_url=dl_url,
                            )
                        ]
                        if dl_url
                        else [],
                        declared_codec=declared_codec,
                        declared_bit_depth=bit_depth,
                        declared_sample_rate_hz=sr_hz,
                        origin_classification="LOSSLESS_SOURCE" if declared_codec == "flac" else "UNKNOWN_SOURCE",
                        requires_payment=True,
                        estimated_cost_label="Compra Hi-Res Qobuz",
                    )
                )
        return results
