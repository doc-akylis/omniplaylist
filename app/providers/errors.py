"""Typed provider error classes, secret-safe sanitization, and HTTP status/JSON validation helpers."""

from __future__ import annotations

import re
import time
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

import httpx

MAX_PROVIDER_JSON_BYTES = 10 * 1024 * 1024

_SECRET_QUERY_PARAM_RE = re.compile(
    r"([?&](?:token|client_id|client_secret|api_key|apikey|oauth_consumer_key|secret|sig|signature|access_token)=)[^&\s]+",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer\s+|Discogs\s+token=)[^\s,;\"']+", re.IGNORECASE)
_URL_WITH_QUERY_RE = re.compile(r"https?://[^\s'\"<>]+\?[^\s'\"<>]+", re.IGNORECASE)


class ProviderError(RuntimeError):
    """Base typed exception raised by source adapters and providers for predictable handling."""

    def __init__(
        self,
        message: str,
        *,
        provider_id: str = "base",
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        error_category: str = "upstream_error",
    ):
        self.provider_id = provider_id
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.error_category = error_category
        super().__init__(sanitize_provider_error(message))


class ProviderRateLimitError(ProviderError):
    """Raised when an upstream provider enforces HTTP 429 or API quota limits."""

    def __init__(
        self,
        message: str,
        *,
        provider_id: str = "base",
        status_code: int | None = 429,
        retry_after_seconds: float | None = None,
    ):
        super().__init__(
            message,
            provider_id=provider_id,
            status_code=status_code,
            retry_after_seconds=retry_after_seconds,
            error_category="rate_limited",
        )


class ProviderAuthError(ProviderError):
    """Raised when provider credentials are missing, expired, or rejected (401/403)."""

    def __init__(
        self,
        message: str,
        *,
        provider_id: str = "base",
        status_code: int | None = 401,
    ):
        super().__init__(
            message,
            provider_id=provider_id,
            status_code=status_code,
            error_category="auth_error",
        )


class ProviderUpstreamError(ProviderError):
    """Raised when a provider returns invalid payloads, unexpected HTTP errors, or timeouts."""

    def __init__(
        self,
        message: str,
        *,
        provider_id: str = "base",
        status_code: int | None = None,
    ):
        super().__init__(
            message,
            provider_id=provider_id,
            status_code=status_code,
            error_category="upstream_error",
        )


def sanitize_provider_error(detail: Any) -> str:
    """Redact credentials, Bearer tokens, and query secrets from adapter/HTTP error strings."""
    text = str(detail or "").strip()
    if not text:
        return "Erro desconhecido do provedor."
    text = _BEARER_RE.sub(r"\1[REDACTED]", text)
    text = _SECRET_QUERY_PARAM_RE.sub(r"\1[REDACTED]", text)

    def _redact_url_match(match: re.Match[str]) -> str:
        raw_url = match.group(0)
        try:
            parsed = urlparse(raw_url)
            if parsed.scheme and parsed.hostname:
                return f"{parsed.scheme.lower()}://{parsed.hostname.lower()}{parsed.path}?[REDACTED]"
        except ValueError:
            pass
        return "[REDACTED_URL]"

    text = _URL_WITH_QUERY_RE.sub(_redact_url_match, text)
    return text[:400]


def parse_retry_after_seconds(raw: str | None, *, max_seconds: float = 120.0) -> float | None:
    """Parse numeric or HTTP-date Retry-After header safely with upper bound."""
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.isascii() and cleaned.isdigit():
        return min(max_seconds, float(max(0, int(cleaned))))
    try:
        target_dt = parsedate_to_datetime(cleaned)
        delta = target_dt.timestamp() - time.time()
        if delta > 0:
            return min(max_seconds, round(delta, 2))
    except (TypeError, ValueError):
        return None
    return None


def check_http_status(resp: httpx.Response, provider_id: str) -> None:
    """Normalize HTTP 429, 401/403, and unexpected status codes into typed ProviderError subclasses."""
    status = resp.status_code
    if status == 200:
        return
    if status == 429:
        retry_after = parse_retry_after_seconds(resp.headers.get("Retry-After"))
        raise ProviderRateLimitError(
            f"Rate limit (HTTP 429) retornado por '{provider_id}'.",
            provider_id=provider_id,
            status_code=429,
            retry_after_seconds=retry_after,
        )
    if status in (401, 403):
        raise ProviderAuthError(
            f"Autenticação/autorização rejeitada (HTTP {status}) por '{provider_id}'.",
            provider_id=provider_id,
            status_code=status,
        )
    raise ProviderUpstreamError(
        f"Resposta HTTP inesperada ({status}) de '{provider_id}'.",
        provider_id=provider_id,
        status_code=status,
    )


def safe_parse_json(resp: httpx.Response, provider_id: str, *, max_bytes: int = MAX_PROVIDER_JSON_BYTES) -> Any:
    """Safely parse bounded JSON payloads, converting HTML/malformed responses into ProviderUpstreamError."""
    content = resp.content or b""
    if len(content) > max_bytes:
        raise ProviderUpstreamError(
            f"Payload JSON de '{provider_id}' excedeu o limite de {max_bytes} bytes.",
            provider_id=provider_id,
            status_code=resp.status_code,
        )
    try:
        return resp.json()
    except (ValueError, TypeError) as exc:
        raise ProviderUpstreamError(
            f"JSON inválido retornado por '{provider_id}': {exc}",
            provider_id=provider_id,
            status_code=resp.status_code,
        ) from exc
