"""Parallel multi-source music discovery, rate limiting, version grouping, and TTL search cache."""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlmodel import Session

from app.core.matcher import TrackMatcher
from app.core.models import MusicSearchSession
from app.core.security import SecurityValidationError, validate_external_url
from app.engines.playback.recovery import ProviderCircuitBreaker, is_signed_url_expired
from app.engines.playback.state import PlaybackErrorCategory
from app.engines.source_quality_comparator import SourceQualityComparator
from app.sources.base import (
    GroupedRecording,
    NormalizedTrackResult,
    ProviderAdapter,
    ProviderAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderUpstreamError,
    sanitize_provider_error,
)
from app.sources.playback_capabilities import PlaybackCapabilitiesRegistry
from app.sources.registry import MusicSourceRegistry


class AsyncRateLimiter:
    """Async minimum-interval rate limiter keyed per provider."""

    def __init__(self, min_intervals_sec: dict[str, float] | None = None):
        self._intervals = min_intervals_sec or {
            "musicbrainz": 1.05,
            "discogs": 1.0,
            "freesound": 0.5,
            "internet_archive": 0.25,
            "wikimedia_commons": 0.25,
        }
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_call: dict[str, float] = {}

    async def wait(self, provider_id: str) -> None:
        interval = self._intervals.get(provider_id, 0.05)
        lock = self._locks.setdefault(provider_id, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            prev = self._last_call.get(provider_id, 0.0)
            wait_sec = interval - (now - prev)
            if wait_sec > 0:
                await asyncio.sleep(wait_sec)
            self._last_call[provider_id] = time.monotonic()


class MusicSearchEngine:
    """Orchestrates parallel discovery across all enabled adapters with isolation, grouping, and comparison."""

    SUPPORTED_SEARCH_TYPES = {
        "track",
        "artist",
        "album",
        "isrc",
        "discography",
        "live",
        "remix",
        "related",
    }

    def __init__(
        self,
        registry: MusicSourceRegistry | None = None,
        matcher: TrackMatcher | None = None,
        comparator: SourceQualityComparator | None = None,
        rate_limiter: AsyncRateLimiter | None = None,
        cache_ttl_sec: int = 300,
        per_provider_timeout_sec: float = 8.0,
        max_retries: int = 1,
        max_cache_entries: int = 200,
        circuit_breaker: ProviderCircuitBreaker | None = None,
        capabilities_registry: PlaybackCapabilitiesRegistry | None = None,
    ):
        self.registry = registry or MusicSourceRegistry()
        self.matcher = matcher or TrackMatcher()
        self.comparator = comparator or SourceQualityComparator()
        self.rate_limiter = rate_limiter or AsyncRateLimiter()
        self.cache_ttl_sec = cache_ttl_sec
        self.per_provider_timeout_sec = per_provider_timeout_sec
        self.max_retries = max_retries
        self.max_cache_entries = max(10, int(max_cache_entries))
        self.circuit_breaker = circuit_breaker
        self.capabilities_registry = capabilities_registry or PlaybackCapabilitiesRegistry(
            source_registry=self.registry
        )
        self._mem_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def _build_effective_query(
        self,
        query: str,
        search_type: str,
        artist: str | None,
        title: str | None,
        album: str | None,
        isrc: str | None,
    ) -> str:
        st = (search_type or "track").lower()
        if st == "isrc" and isrc:
            return isrc.strip()
        parts: list[str] = []
        if artist:
            parts.append(artist.strip())
        if title:
            parts.append(title.strip())
        if album and st == "album":
            parts.append(album.strip())
        base = " ".join(parts).strip() if parts else (query or "").strip()
        if st == "live" and "live" not in base.lower():
            base = f"{base} live".strip()
        elif st == "remix" and "remix" not in base.lower():
            base = f"{base} remix".strip()
        return base

    async def _query_single_adapter(
        self,
        adapter: ProviderAdapter,
        query: str,
        search_type: str,
        limit: int,
        offset: int,
        artist: str | None,
        title: str | None,
        album: str | None,
        isrc: str | None,
    ) -> tuple[list[NormalizedTrackResult], dict[str, Any]]:
        pid = adapter.provider_id
        caps = adapter.capabilities()
        started = time.monotonic()

        if caps.requires_auth and not caps.auth_configured:
            return [], {
                "provider_id": pid,
                "provider_name": caps.name,
                "category": caps.category.value,
                "status": "requires_credentials",
                "count": 0,
                "latency_ms": 0.0,
                "error": f"Credenciais pendentes: {', '.join(caps.missing_credentials)}",
            }

        if self.circuit_breaker is not None and self.circuit_breaker.is_open(pid):
            return [], {
                "provider_id": pid,
                "provider_name": caps.name,
                "category": caps.category.value,
                "status": "circuit_open",
                "count": 0,
                "latency_ms": 0.0,
                "error": f"Circuit breaker temporariamente aberto para '{pid}'.",
            }

        last_err: str | None = None
        status_label = "error"
        retry_after_sec: float | None = None
        search_sig = inspect.signature(adapter.search_tracks)
        supports_offset = "offset" in search_sig.parameters or any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in search_sig.parameters.values()
        )
        search_kwargs: dict[str, Any] = {
            "query": query,
            "limit": limit,
            "search_type": search_type,
        }
        if supports_offset:
            search_kwargs["offset"] = offset

        for attempt in range(self.max_retries + 1):
            try:
                await self.rate_limiter.wait(pid)
                results = await asyncio.wait_for(
                    adapter.search_tracks(**search_kwargs),
                    timeout=self.per_provider_timeout_sec,
                )
                elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
                if self.circuit_breaker is not None:
                    self.circuit_breaker.record_success(pid, latency_ms=elapsed_ms)
                return results, {
                    "provider_id": pid,
                    "provider_name": caps.name,
                    "category": caps.category.value,
                    "status": "ok",
                    "count": len(results),
                    "latency_ms": elapsed_ms,
                    "error": None,
                }
            except ProviderAuthError as exc:
                if self.circuit_breaker is not None:
                    self.circuit_breaker.record_failure(pid, PlaybackErrorCategory.INVALID_CREDENTIALS)
                elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
                return [], {
                    "provider_id": pid,
                    "provider_name": caps.name,
                    "category": caps.category.value,
                    "status": "auth_error",
                    "count": 0,
                    "latency_ms": elapsed_ms,
                    "error": sanitize_provider_error(exc),
                }
            except ProviderRateLimitError as exc:
                last_err = sanitize_provider_error(exc)
                status_label = "rate_limited"
                retry_after_sec = exc.retry_after_seconds
                if self.circuit_breaker is not None:
                    self.circuit_breaker.record_failure(pid, PlaybackErrorCategory.HTTP_429)
                if attempt < self.max_retries and retry_after_sec is not None and retry_after_sec <= 1.0:
                    await asyncio.sleep(retry_after_sec)
                    continue
                break
            except ProviderUpstreamError as exc:
                last_err = sanitize_provider_error(exc)
                status_label = "error"
                if self.circuit_breaker is not None:
                    cat = (
                        PlaybackErrorCategory.HTTP_5XX
                        if (exc.status_code is not None and exc.status_code >= 500)
                        else PlaybackErrorCategory.SOURCE_UNAVAILABLE
                    )
                    self.circuit_breaker.record_failure(pid, cat)
                if exc.status_code is not None and 400 <= exc.status_code < 500:
                    break
            except TimeoutError:
                last_err = f"Timeout após {self.per_provider_timeout_sec:.1f}s"
                status_label = "timeout"
                if self.circuit_breaker is not None:
                    self.circuit_breaker.record_failure(pid, PlaybackErrorCategory.TIMEOUT)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_err = f"Falha de transporte: {sanitize_provider_error(exc)}"
                status_label = "error"
                if self.circuit_breaker is not None:
                    self.circuit_breaker.record_failure(pid, PlaybackErrorCategory.CONNECTION_INTERRUPTED)
            except ProviderError as exc:
                last_err = sanitize_provider_error(exc)
                status_label = exc.error_category
                break
            except Exception as exc:
                # Non-transient / payload errors don't benefit from blind retries
                elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
                return [], {
                    "provider_id": pid,
                    "provider_name": caps.name,
                    "category": caps.category.value,
                    "status": "error",
                    "count": 0,
                    "latency_ms": elapsed_ms,
                    "error": sanitize_provider_error(exc),
                }
            if attempt < self.max_retries:
                await asyncio.sleep(0.15)

        elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
        out_status: dict[str, Any] = {
            "provider_id": pid,
            "provider_name": caps.name,
            "category": caps.category.value,
            "status": status_label,
            "count": 0,
            "latency_ms": elapsed_ms,
            "error": last_err,
        }
        if retry_after_sec is not None:
            out_status["retry_after_seconds"] = retry_after_sec
        return [], out_status

    def _cache_key(
        self,
        effective_query: str,
        search_type: str,
        provider_ids: list[str] | None,
        only_downloadable: bool,
        offset: int = 0,
    ) -> str:
        pids = ",".join(sorted(provider_ids)) if provider_ids else "ALL"
        return f"{search_type}:{effective_query.lower()}:{pids}:{only_downloadable}:{max(0, int(offset))}"

    def _prune_cache(self) -> None:
        now = time.monotonic()
        expired = [k for k, (exp_ts, _) in self._mem_cache.items() if exp_ts <= now]
        for k in expired:
            self._mem_cache.pop(k, None)
        while len(self._mem_cache) >= self.max_cache_entries:
            oldest_key = min(self._mem_cache.items(), key=lambda kv: kv[1][0])[0]
            self._mem_cache.pop(oldest_key, None)

    def _populate_group_playback_flags(self, grp: GroupedRecording) -> None:
        playable_pids: list[str] = []
        for cand in grp.candidates:
            cap = self.capabilities_registry.get_capability(cand.provider_id)
            if cap is None or not cap.provides_playable_url:
                continue
            if cap.requires_auth and not cap.auth_configured:
                continue
            raw_url = (cand.download_url or cand.preview_url or "").strip()
            if not raw_url:
                continue
            allowed = self.capabilities_registry.get_allowed_hosts(cand.provider_id)
            try:
                validated = validate_external_url(raw_url, allowed_hosts=allowed, resolve_dns=False)
            except SecurityValidationError:
                continue
            if not validated.lower().startswith("https://") or is_signed_url_expired(validated):
                continue
            if cand.provider_id not in playable_pids:
                playable_pids.append(cand.provider_id)
        grp.playable_providers = playable_pids
        grp.has_playable_source = len(playable_pids) > 0

    async def search(
        self,
        query: str = "",
        session: Session | None = None,
        search_type: str = "track",
        artist: str | None = None,
        title: str | None = None,
        album: str | None = None,
        isrc: str | None = None,
        provider_ids: list[str] | None = None,
        limit_per_provider: int = 10,
        offset: int = 0,
        only_downloadable: bool = False,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        """Run parallel multi-source discovery, group recordings by version, and compare quality."""
        st = search_type if search_type in self.SUPPORTED_SEARCH_TYPES else "track"
        eff_query = self._build_effective_query(query, st, artist, title, album, isrc)
        if not eff_query:
            return {
                "query": "",
                "search_type": st,
                "cached": False,
                "total_raw_results": 0,
                "total_groups": 0,
                "downloadable_groups": 0,
                "playable_groups": 0,
                "provider_statuses": [],
                "groups": [],
            }

        ckey = self._cache_key(eff_query, st, provider_ids, only_downloadable, offset=offset)
        if use_cache and ckey in self._mem_cache:
            exp_ts, payload = self._mem_cache[ckey]
            if time.monotonic() < exp_ts:
                return {**payload, "cached": True}

        adapters = self.registry.get_enabled_adapters(session=session, provider_ids=provider_ids)
        tasks = [
            self._query_single_adapter(
                adapter=ad,
                query=eff_query,
                search_type=st,
                limit=limit_per_provider,
                offset=offset,
                artist=artist,
                title=title,
                album=album,
                isrc=isrc,
            )
            for ad in adapters
        ]
        gathered = await asyncio.gather(*tasks, return_exceptions=False)

        raw_results: list[NormalizedTrackResult] = []
        provider_statuses: list[dict[str, Any]] = []
        for items, pstatus in gathered:
            raw_results.extend(items)
            provider_statuses.append(pstatus)

        grouped: list[GroupedRecording] = self.matcher.group_recordings(raw_results)
        enriched_groups: list[GroupedRecording] = []
        for grp in grouped:
            self._populate_group_playback_flags(grp)
            comp = self.comparator.compare_group(grp)
            grp.comparison = comp.model_dump(mode="json")
            if only_downloadable and not grp.has_downloadable_source:
                continue
            enriched_groups.append(grp)

        # Rank groups: downloadable sources first, then playable, then highest comparison score
        enriched_groups.sort(
            key=lambda g: (
                1 if g.has_free_download else 0,
                1 if g.has_downloadable_source else 0,
                1 if g.has_playable_source else 0,
                (g.comparison or {}).get("best_authorized", {}).get("total_score", 0.0)
                if (g.comparison or {}).get("best_authorized")
                else 0.0,
                len(g.candidates),
            ),
            reverse=True,
        )

        payload = {
            "query": eff_query,
            "search_type": st,
            "cached": False,
            "total_raw_results": len(raw_results),
            "total_groups": len(enriched_groups),
            "downloadable_groups": sum(1 for g in enriched_groups if g.has_downloadable_source),
            "playable_groups": sum(1 for g in enriched_groups if g.has_playable_source),
            "provider_statuses": provider_statuses,
            "groups": [g.model_dump(mode="json") for g in enriched_groups],
        }

        if use_cache:
            self._prune_cache()
            self._mem_cache[ckey] = (time.monotonic() + self.cache_ttl_sec, payload)

        if session is not None:
            now = datetime.now(UTC)
            responded = [s["provider_id"] for s in provider_statuses if s["status"] == "ok"]
            failed = {s["provider_id"]: (s["error"] or s["status"]) for s in provider_statuses if s["status"] != "ok"}
            rec = MusicSearchSession(
                query=eff_query,
                search_type=st,
                providers_queried_json=json.dumps([s["provider_id"] for s in provider_statuses]),
                providers_responded_json=json.dumps(responded),
                providers_failed_json=json.dumps(failed, ensure_ascii=False),
                downloadable_count=payload["downloadable_groups"],
                total_results=len(raw_results),
                cached_results_json=json.dumps(payload["groups"][:30], ensure_ascii=False),
                expires_at=now + timedelta(seconds=self.cache_ttl_sec),
                created_at=now,
            )
            session.add(rec)
            session.commit()

        return payload

    async def batch_search(
        self,
        queries: list[str],
        session: Session | None = None,
        concurrency: int = 3,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        """Execute multiple search queries concurrently with bounded concurrency for album/playlist acquisition."""
        sem = asyncio.Semaphore(max(1, concurrency))

        async def _run_one(q: str) -> dict[str, Any]:
            async with sem:
                return await self.search(query=q, session=session, **kwargs)

        return await asyncio.gather(*[_run_one(q) for q in queries])
