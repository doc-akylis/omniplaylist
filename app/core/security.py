"""Security validation: anti-SSRF with DNS pinning, path containment, MIME, and binary magic bytes."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import socket
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

MAX_DOWNLOAD_BYTES = 250 * 1024 * 1024  # 250 MB safety cap for audio files
MAX_JSON_HTML_BYTES = 10 * 1024 * 1024  # 10 MB cap for metadata/HTML fetches
DEFAULT_HTTP_TIMEOUT = 10.0

BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata",
        "metadata.aws.internal",
        "169.254.169.254",
        "100.100.100.200",
        "0.0.0.0",
    }
)

ALLOWED_AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".mp3",
        ".flac",
        ".wav",
        ".m4a",
        ".aac",
        ".ogg",
        ".opus",
        ".aiff",
        ".aif",
        ".alac",
        ".wma",
        ".webm",
    }
)

AUDIO_MIME_MAP: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".aiff": "audio/aiff",
    ".aif": "audio/aiff",
    ".alac": "audio/mp4",
    ".wma": "audio/x-ms-wma",
    ".webm": "audio/webm",
}

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_EC2_IPV6_METADATA = ipaddress.ip_address("fd00:ec2::254")
_OCTAL_OR_INT_IP_RE = re.compile(r"^(?:0x[0-9a-f]+|\d+)$", re.IGNORECASE)


class SecurityValidationError(ValueError):
    """Raised when an external URL, file path, or downloaded payload violates security policy."""


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True for any non-public, loopback, private, link-local, CGNAT, or special IP."""
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            return _is_forbidden_ip(ip_obj.ipv4_mapped)
        if ip_obj.sixtofour is not None:
            return _is_forbidden_ip(ip_obj.sixtofour)
        if ip_obj.teredo is not None:
            client, server = ip_obj.teredo
            return _is_forbidden_ip(client) or _is_forbidden_ip(server)
        if ip_obj == _EC2_IPV6_METADATA:
            return True
    else:
        if ip_obj in _CGNAT_NET:
            return True

    return bool(
        not ip_obj.is_global
        or ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _extract_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    stripped = host.strip("[]")
    try:
        return ipaddress.ip_address(stripped)
    except ValueError:
        return None


def _check_obfuscated_host(host: str) -> None:
    """Reject decimal/hex/octal and shorthand obfuscated IPv4 forms (e.g., 2130706433, 127.1, 0x7f.1)."""
    if _OCTAL_OR_INT_IP_RE.match(host):
        raise SecurityValidationError(f"Hostname numérico/ofuscado bloqueado por anti-SSRF: '{host}'.")
    parts = host.split(".")
    if 1 <= len(parts) <= 4 and all(re.match(r"^(?:0x[0-9a-f]+|0[0-7]+|\d+)$", p, re.IGNORECASE) for p in parts):
        if len(parts) < 4 or any(p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0")) for p in parts):
            raise SecurityValidationError(f"IP ofuscado/abreviado bloqueado por anti-SSRF: '{host}'.")


def resolve_and_validate_host(
    host: str,
    port: int | None = None,
    fail_closed_on_dns_error: bool = True,
) -> list[str]:
    """Resolve DNS for host, verify every returned IP is public, and return validated IP strings."""
    try:
        infos = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        if fail_closed_on_dns_error:
            raise SecurityValidationError(f"Falha na resolução DNS para '{host}': {exc}") from exc
        return []

    validated_ips: list[str] = []
    for info in infos:
        addr_str = info[4][0].split("%")[0]
        try:
            resolved_ip = ipaddress.ip_address(addr_str)
        except ValueError:
            continue
        if _is_forbidden_ip(resolved_ip):
            raise SecurityValidationError(f"Host '{host}' resolve para IP interno/reservado bloqueado ({addr_str}).")
        if addr_str not in validated_ips:
            validated_ips.append(addr_str)

    if fail_closed_on_dns_error and not validated_ips:
        raise SecurityValidationError(f"Nenhum endereço IP público válido resolvido para '{host}'.")
    return validated_ips


def validate_external_url(
    url: str,
    allowed_hosts: set[str] | None = None,
    resolve_dns: bool = True,
    fail_closed_on_dns_error: bool = False,
) -> str:
    """Validate HTTP/HTTPS URL against SSRF (blocks private/loopback/link-local/reserved/CGNAT/metadata)."""
    raw = (url or "").strip()
    if not raw:
        raise SecurityValidationError("URL vazia não permitida.")
    if any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise SecurityValidationError("URL contém caracteres de controle inválidos.")

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        raise SecurityValidationError(f"Esquema de URL não permitido: '{parsed.scheme}'.")
    if parsed.username is not None or parsed.password is not None:
        raise SecurityValidationError("Credenciais embutidas na URL (userinfo) não são permitidas.")
    if not parsed.hostname:
        raise SecurityValidationError("URL sem hostname válido.")

    host = parsed.hostname.lower().strip(".")
    if (
        host in BLOCKED_HOSTNAMES
        or host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".localhost")
        or host.endswith(".localdomain")
    ):
        raise SecurityValidationError(f"Host bloqueado por política anti-SSRF: '{host}'.")

    _check_obfuscated_host(host)

    if allowed_hosts is not None:
        normalized_allow = {h.lower().strip(".") for h in allowed_hosts}
        if not any(host == a or host.endswith(f".{a}") for a in normalized_allow):
            raise SecurityValidationError(f"Host '{host}' não está na allowlist autorizada.")

    ip_obj = _extract_ip_literal(host)
    if ip_obj is not None:
        if _is_forbidden_ip(ip_obj):
            raise SecurityValidationError(f"Endereço IP bloqueado por política anti-SSRF: '{host}'.")
        return raw

    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        resolve_and_validate_host(
            host,
            port=port,
            fail_closed_on_dns_error=fail_closed_on_dns_error,
        )

    return raw


def _pin_request_to_public_ip(
    request: httpx.Request,
    allowed_hosts: set[str] | None,
    resolve_dns: bool,
    fail_closed_on_dns_error: bool,
) -> httpx.Request:
    """Validate request URL and pin real network requests to a validated public IP (defeats DNS rebinding)."""
    raw_url = str(request.url)
    validate_external_url(
        raw_url,
        allowed_hosts=allowed_hosts,
        resolve_dns=False,
    )
    if not resolve_dns:
        return request

    parsed = urlparse(raw_url)
    hostname = (parsed.hostname or "").strip(".").lower()
    ip_obj = _extract_ip_literal(hostname)
    if ip_obj is not None:
        return request

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    ips = resolve_and_validate_host(
        hostname,
        port=port,
        fail_closed_on_dns_error=fail_closed_on_dns_error,
    )
    if not ips:
        return request

    pinned_ip = ips[0]
    host_header = parsed.netloc
    pinned_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    request.url = request.url.copy_with(host=pinned_host)
    request.headers["Host"] = host_header
    if parsed.scheme.lower() == "https":
        request.extensions["sni_hostname"] = hostname
    return request


class SSRFSafeAsyncTransport(httpx.AsyncBaseTransport):
    """Async httpx transport enforcing anti-SSRF URL validation and DNS-rebinding IP pinning per request."""

    def __init__(
        self,
        inner: httpx.AsyncBaseTransport | None = None,
        allowed_hosts: set[str] | None = None,
        resolve_dns: bool = True,
        fail_closed_on_dns_error: bool = True,
    ):
        self._owns_inner = inner is None
        self._inner = inner or httpx.AsyncHTTPTransport()
        self.allowed_hosts = allowed_hosts
        self.resolve_dns = resolve_dns
        self.fail_closed_on_dns_error = fail_closed_on_dns_error

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._owns_inner:
            _pin_request_to_public_ip(
                request,
                allowed_hosts=self.allowed_hosts,
                resolve_dns=self.resolve_dns,
                fail_closed_on_dns_error=self.fail_closed_on_dns_error,
            )
        else:
            validate_external_url(
                str(request.url),
                allowed_hosts=self.allowed_hosts,
                resolve_dns=self.resolve_dns,
                fail_closed_on_dns_error=False,
            )
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


class SSRFSafeSyncTransport(httpx.BaseTransport):
    """Sync httpx transport enforcing anti-SSRF URL validation and DNS-rebinding IP pinning per request."""

    def __init__(
        self,
        inner: httpx.BaseTransport | None = None,
        allowed_hosts: set[str] | None = None,
        resolve_dns: bool = True,
        fail_closed_on_dns_error: bool = True,
    ):
        self._owns_inner = inner is None
        self._inner = inner or httpx.HTTPTransport()
        self.allowed_hosts = allowed_hosts
        self.resolve_dns = resolve_dns
        self.fail_closed_on_dns_error = fail_closed_on_dns_error

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self._owns_inner:
            _pin_request_to_public_ip(
                request,
                allowed_hosts=self.allowed_hosts,
                resolve_dns=self.resolve_dns,
                fail_closed_on_dns_error=self.fail_closed_on_dns_error,
            )
        else:
            validate_external_url(
                str(request.url),
                allowed_hosts=self.allowed_hosts,
                resolve_dns=self.resolve_dns,
                fail_closed_on_dns_error=False,
            )
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


def build_safe_async_client(
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    headers: dict[str, str] | None = None,
    allowed_hosts: set[str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Create an httpx.AsyncClient with follow_redirects=False and SSRFSafeAsyncTransport."""
    safe_transport = SSRFSafeAsyncTransport(
        inner=transport,
        allowed_hosts=allowed_hosts,
        resolve_dns=(transport is None),
        fail_closed_on_dns_error=(transport is None),
    )
    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "follow_redirects": False,
        "transport": safe_transport,
    }
    if headers:
        kwargs["headers"] = headers
    return httpx.AsyncClient(**kwargs)


async def safe_async_get(
    client: httpx.AsyncClient,
    url: str,
    max_redirects: int = 5,
    max_bytes: int = MAX_JSON_HTML_BYTES,
    allowed_hosts: set[str] | None = None,
    **kwargs: Any,
) -> httpx.Response:
    """Perform SSRF-validated GET manually validating every redirect hop and enforcing max response bytes."""
    current_url = validate_external_url(url, allowed_hosts=allowed_hosts, resolve_dns=False)
    for _ in range(max_redirects + 1):
        async with client.stream("GET", current_url, **kwargs) as resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("Location")
                if not loc:
                    raise SecurityValidationError("Redirecionamento HTTP sem cabeçalho Location.")
                next_url = urljoin(current_url, loc)
                current_url = validate_external_url(
                    next_url,
                    allowed_hosts=allowed_hosts,
                    resolve_dns=False,
                )
                kwargs.pop("params", None)
                continue

            content_len = resp.headers.get("Content-Length")
            if content_len and content_len.isdigit() and int(content_len) > max_bytes:
                raise SecurityValidationError(f"Resposta HTTP excede o limite de {max_bytes} bytes.")

            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes(chunk_size=32768):
                total += len(chunk)
                if total > max_bytes:
                    raise SecurityValidationError(f"Resposta HTTP abortada por exceder {max_bytes} bytes.")
                chunks.append(chunk)

            body = b"".join(chunks)
            return httpx.Response(
                status_code=resp.status_code,
                headers=resp.headers,
                content=body,
                request=resp.request,
            )

    raise SecurityValidationError("Número máximo de redirecionamentos HTTP excedido.")


def has_traversal_segment(raw_path: str) -> bool:
    """Detect '..' path traversal segments across both POSIX ('/') and Windows ('\\') separators."""
    normalized = raw_path.replace("\\", "/")
    return ".." in PurePosixPath(normalized).parts or ".." in Path(raw_path).parts


def safe_join_path(base_dir: Path, filename: str) -> Path:
    """Sanitize filename and ensure resolved path stays strictly inside base_dir."""
    if not filename or has_traversal_segment(filename):
        raise SecurityValidationError(f"Caminho inválido detectado (path traversal): '{filename}'.")
    leaf_name = PurePosixPath(filename.replace("\\", "/")).name
    clean_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", leaf_name).strip()
    if not clean_name or clean_name in (".", ".."):
        raise SecurityValidationError("Nome de arquivo vazio após sanitização.")
    base_resolved = base_dir.resolve()
    candidate = (base_resolved / clean_name).resolve()
    if base_resolved != candidate and base_resolved not in candidate.parents:
        raise SecurityValidationError(f"Path traversal bloqueado fora de {base_resolved}.")
    return candidate


def _contains_symlink_component(raw_path: Path, resolved_base: Path) -> bool:
    """Detect symlinks on the target file itself or any path component beneath base."""
    if raw_path.is_symlink():
        return True
    try:
        rel = raw_path.resolve().relative_to(resolved_base)
    except ValueError:
        return True
    cur = resolved_base
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def validate_authorized_audio_path(
    raw_path: str | None,
    allowed_dirs: list[Path],
    check_magic_bytes: bool = True,
) -> tuple[Path, str]:
    """Validate that a local audio file path is inside authorized_dirs, not a symlink, and is valid audio."""
    if not raw_path or not isinstance(raw_path, str):
        raise SecurityValidationError("Caminho de arquivo de áudio ausente.")
    if any(ord(c) < 32 or ord(c) == 127 for c in raw_path) or "\x00" in raw_path:
        raise SecurityValidationError("Caminho contém caracteres inválidos.")
    if raw_path.startswith(("\\\\", "//")):
        raise SecurityValidationError("Caminhos de rede UNC não são permitidos para mídia local.")

    raw_p = Path(raw_path)
    if has_traversal_segment(raw_path):
        raise SecurityValidationError("Path traversal ('..') bloqueado.")

    lexical_path = Path(os.path.abspath(raw_p))
    lexical_bases = [Path(os.path.abspath(b)) for b in allowed_dirs]
    resolved_bases = [Path(b).resolve() for b in allowed_dirs]
    matched_lexical_base = next(
        (base for base in (*lexical_bases, *resolved_bases) if lexical_path.is_relative_to(base)),
        None,
    )
    if matched_lexical_base is None:
        raise SecurityValidationError("Acesso negado: caminho fora dos diretórios autorizados de mídia.")

    if raw_p.is_symlink() or lexical_path.is_symlink():
        raise SecurityValidationError("Symlinks não são permitidos para streaming/análise de mídia.")

    cur_lex = matched_lexical_base
    for part in lexical_path.relative_to(matched_lexical_base).parts:
        cur_lex = cur_lex / part
        if cur_lex.is_symlink():
            raise SecurityValidationError("Symlink detectado na hierarquia do arquivo de mídia.")

    if not raw_p.exists():
        raise FileNotFoundError(f"Arquivo de áudio não encontrado: {raw_path}")

    resolved = raw_p.resolve(strict=True)
    if not resolved.is_file():
        raise SecurityValidationError("O caminho informado não é um arquivo regular.")

    matched_base = next((base_res for base_res in resolved_bases if resolved.is_relative_to(base_res)), None)
    if matched_base is None:
        raise SecurityValidationError("Acesso negado: caminho fora dos diretórios autorizados de mídia.")

    if _contains_symlink_component(raw_p, matched_base):
        raise SecurityValidationError("Symlink detectado na hierarquia do arquivo de mídia.")

    ext = resolved.suffix.lower()
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise SecurityValidationError(f"Extensão de arquivo não permitida para áudio: '{ext or '(sem extensão)'}'.")

    if check_magic_bytes:
        ok_magic, detail = validate_audio_magic_bytes(resolved)
        if not ok_magic:
            raise SecurityValidationError(f"Conteúdo do arquivo não é áudio válido: {detail}")

    mime_type = AUDIO_MIME_MAP.get(ext, "application/octet-stream")
    return resolved, mime_type


def validate_authorized_output_dir(raw_dir: str | None, default_dir: Path, allowed_dirs: list[Path]) -> Path:
    """Validate export/output directory stays inside authorized directories."""
    if not raw_dir:
        out = default_dir.resolve()
        out.mkdir(parents=True, exist_ok=True)
        return out

    raw_p = Path(raw_dir)
    if has_traversal_segment(raw_dir):
        raise SecurityValidationError("Path traversal ('..') bloqueado no diretório de saída.")
    if raw_p.is_symlink():
        raise SecurityValidationError("Symlink bloqueado como diretório de saída.")
    resolved = raw_p.resolve()
    if not any(resolved.is_relative_to(Path(b).resolve()) for b in allowed_dirs):
        raise SecurityValidationError("Diretório de saída fora das pastas autorizadas.")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def validate_audio_magic_bytes(file_path: Path, content_type: str | None = None) -> tuple[bool, str]:
    """Inspect real binary header bytes to reject HTML, scripts, executables, DBs, or malformed non-audio."""
    if not file_path.exists() or file_path.stat().st_size < 12:
        return False, "Arquivo ausente ou menor que 12 bytes."

    with open(file_path, "rb") as f:
        header = f.read(64)

    lower_head = header.lstrip().lower()
    if lower_head.startswith(
        (b"<!doctype", b"<html", b"<script", b"{", b"<?xml", b"mz", b"\x7felf", b"sqlite format 3")
    ):
        return False, "Conteúdo não é áudio binário (HTML/JSON/XML/Executável/SQLite detectado)."

    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        if ct.startswith(
            (
                "text/",
                "application/javascript",
                "application/x-msdownload",
                "application/x-executable",
            )
        ):
            return False, f"MIME type não permitido para áudio: '{ct}'."

    if header.startswith(b"fLaC"):
        return True, "flac"
    if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return True, "wav"
    if header[:4] == b"FORM" and header[8:12] in (b"AIFF", b"AIFC"):
        return True, "aiff"
    if header.startswith(b"OggS"):
        return True, "ogg"
    if header.startswith(b"ID3"):
        return True, "mp3"
    if len(header) >= 2 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0:
        return True, "mp3_adts"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return True, "mp4_aac"
    if header[:4] == b"Opus":
        return True, "opus"
    if header[:4] == b"\x1a\x45\xdf\xa3":
        return True, "webm_mkv"

    return False, "Assinatura binária de áudio não reconhecida (magic bytes inválidos)."


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()
