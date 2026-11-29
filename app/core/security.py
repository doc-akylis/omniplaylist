"""Security validation: anti-SSRF with DNS pinning, path containment, MIME, and binary magic bytes."""

from __future__ import annotations

import errno
import hashlib
import ipaddress
import os
import re
import socket
import stat
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

if os.name == "nt":
    import ctypes
    import ctypes.wintypes as _wintypes
    import msvcrt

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


_DANGEROUS_WINDOWS_REPARSE_TAGS: frozenset[int] = frozenset(
    {
        getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
        getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
        getattr(stat, "IO_REPARSE_TAG_APPEXECLINK", 0x8000001B),
        0xA000001D,  # IO_REPARSE_TAG_LX_SYMLINK (WSL)
        0xA0000019,  # IO_REPARSE_TAG_GLOBAL_REPARSE
    }
)


def is_symlink_or_junction(path: Path) -> bool:
    """Detect POSIX/Windows symlinks as well as NTFS junctions and dangerous reparse points."""
    try:
        if path.is_symlink():
            return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    if os.name == "nt":
        try:
            st = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            return True
        attrs = getattr(st, "st_file_attributes", 0)
        if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400):
            tag = getattr(st, "st_reparse_tag", 0)
            if tag in _DANGEROUS_WINDOWS_REPARSE_TAGS or tag == 0 or bool(tag & 0x20000000):
                return True
    return False


def _has_windows_ads(raw_path: str) -> bool:
    """Reject Windows NTFS Alternate Data Streams (e.g. notes.txt:fake.wav)."""
    if os.name != "nt":
        return False
    tail = raw_path[4:] if raw_path.startswith("\\\\?\\") else raw_path
    if len(tail) >= 2 and tail[0].isalpha() and tail[1] == ":":
        tail = tail[2:]
    return ":" in tail


def _expand_windows_short_path(path: Path) -> Path:
    """Expand Windows 8.3 short path components without dereferencing NTFS junctions or symlinks."""
    abs_p = Path(os.path.abspath(path))
    if os.name != "nt":
        return abs_p
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetLongPathNameW.argtypes = [_wintypes.LPCWSTR, _wintypes.LPWSTR, _wintypes.DWORD]
    k32.GetLongPathNameW.restype = _wintypes.DWORD

    def _get_long(target: Path) -> Path | None:
        buf_len = 1024
        buf = ctypes.create_unicode_buffer(buf_len)
        n = k32.GetLongPathNameW(str(target), buf, buf_len)
        if n >= buf_len:
            buf_len = n + 1
            buf = ctypes.create_unicode_buffer(buf_len)
            n = k32.GetLongPathNameW(str(target), buf, buf_len)
        if n > 0:
            return Path(buf.value[:n])
        return None

    direct = _get_long(abs_p)
    if direct is not None:
        return direct

    missing_parts: list[str] = []
    cur = abs_p
    while len(cur.parts) > 1 and not os.path.lexists(cur):
        missing_parts.append(cur.name)
        cur = cur.parent
    expanded_base = _get_long(cur) or cur
    for part in reversed(missing_parts):
        expanded_base = expanded_base / part
    return expanded_base


def _contains_symlink_component(raw_path: Path, resolved_base: Path) -> bool:
    """Detect symlinks or NTFS junctions on the target file itself or any path component beneath base."""
    if is_symlink_or_junction(raw_path):
        return True
    try:
        rel = raw_path.resolve().relative_to(resolved_base)
    except ValueError:
        return True
    cur = resolved_base
    for part in rel.parts:
        cur = cur / part
        if is_symlink_or_junction(cur):
            return True
    return False


def _match_authorized_base(
    lexical_path: Path,
    allowed_dirs: list[Path],
) -> tuple[Path, Path, tuple[str, ...]] | None:
    """Match lexical_path against resolved or long-expanded allowed_dirs without following symlinks/junctions."""
    for base_raw in allowed_dirs:
        base_obj = Path(base_raw)
        res_base = base_obj.resolve()
        lex_base = _expand_windows_short_path(base_obj)
        for cand_base in (res_base, lex_base):
            if lexical_path.is_relative_to(cand_base):
                return res_base, cand_base, lexical_path.relative_to(cand_base).parts
    return None


def validate_authorized_audio_path(
    raw_path: str | None,
    allowed_dirs: list[Path],
    check_magic_bytes: bool = True,
) -> tuple[Path, str]:
    """Validate that a local audio file path is inside authorized_dirs, not a symlink/junction, and is valid audio."""
    if not raw_path or not isinstance(raw_path, str):
        raise SecurityValidationError("Caminho de arquivo de áudio ausente.")
    if any(ord(c) < 32 or ord(c) == 127 for c in raw_path) or "\x00" in raw_path:
        raise SecurityValidationError("Caminho contém caracteres inválidos.")
    if raw_path.startswith(("\\\\", "//")):
        raise SecurityValidationError("Caminhos de rede UNC não são permitidos para mídia local.")
    if _has_windows_ads(raw_path):
        raise SecurityValidationError("Caminhos Alternate Data Stream (:) não são permitidos para mídia local.")

    raw_p = Path(raw_path)
    if has_traversal_segment(raw_path):
        raise SecurityValidationError("Path traversal ('..') bloqueado.")

    lexical_path = _expand_windows_short_path(raw_p)
    matched = _match_authorized_base(lexical_path, allowed_dirs)
    if matched is None:
        raise SecurityValidationError("Acesso negado: caminho fora dos diretórios autorizados de mídia.")
    _matched_res_base, matched_lex_base, rel_parts = matched

    if is_symlink_or_junction(raw_p) or is_symlink_or_junction(lexical_path):
        raise SecurityValidationError("Symlinks ou junctions não são permitidos para streaming/análise de mídia.")

    cur_lex = matched_lex_base
    for part in rel_parts:
        cur_lex = cur_lex / part
        if is_symlink_or_junction(cur_lex):
            raise SecurityValidationError("Symlink ou junction detectado na hierarquia do arquivo de mídia.")

    if not raw_p.exists():
        raise FileNotFoundError(f"Arquivo de áudio não encontrado: {raw_path}")

    resolved = raw_p.resolve(strict=True)
    if not resolved.is_file():
        raise SecurityValidationError("O caminho informado não é um arquivo regular.")

    resolved_bases = [Path(b).resolve() for b in allowed_dirs]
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


def validate_authorized_audio_path_with_identity(
    raw_path: str | None,
    allowed_dirs: list[Path],
    check_magic_bytes: bool = True,
) -> tuple[Path, str, tuple[int, int]]:
    """Validate local audio path, verify magic bytes on an OS-safe FD, and return (resolved, mime, (dev, ino))."""
    resolved, mime_type = validate_authorized_audio_path(raw_path, allowed_dirs, check_magic_bytes=False)
    fd = open_authorized_audio_fd(resolved, allowed_dirs, expected_identity=None)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SecurityValidationError("O caminho informado não é um arquivo regular.")
        if check_magic_bytes:
            ok_magic, detail = validate_audio_magic_bytes_fd(fd)
            if not ok_magic:
                raise SecurityValidationError(f"Conteúdo do arquivo não é áudio válido: {detail}")
        return resolved, mime_type, (st.st_dev, st.st_ino)
    finally:
        os.close(fd)


def _is_dangerous_win32_attrs(attrs: int, reparse_tag: int) -> bool:
    if attrs & (getattr(stat, "FILE_ATTRIBUTE_DIRECTORY", 0x10) | getattr(stat, "FILE_ATTRIBUTE_DEVICE", 0x40)):
        return True
    if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        return reparse_tag in _DANGEROUS_WINDOWS_REPARSE_TAGS or reparse_tag == 0 or bool(reparse_tag & 0x20000000)
    return False


def _open_authorized_audio_fd_windows(
    lexical_src: Path,
    expected_final_path: Path,
    resolved_bases: list[Path],
    expected_identity: tuple[int, int] | None,
) -> int:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _FILE_ATTRIBUTE_TAG_INFO(ctypes.Structure):
        _fields_ = [("FileAttributes", _wintypes.DWORD), ("ReparseTag", _wintypes.DWORD)]

    k32.CreateFileW.argtypes = [
        _wintypes.LPCWSTR,
        _wintypes.DWORD,
        _wintypes.DWORD,
        _wintypes.LPVOID,
        _wintypes.DWORD,
        _wintypes.DWORD,
        _wintypes.HANDLE,
    ]
    k32.CreateFileW.restype = _wintypes.HANDLE
    k32.GetFileInformationByHandleEx.argtypes = [
        _wintypes.HANDLE,
        ctypes.c_int,
        _wintypes.LPVOID,
        _wintypes.DWORD,
    ]
    k32.GetFileInformationByHandleEx.restype = _wintypes.BOOL
    k32.GetFinalPathNameByHandleW.argtypes = [
        _wintypes.HANDLE,
        _wintypes.LPWSTR,
        _wintypes.DWORD,
        _wintypes.DWORD,
    ]
    k32.GetFinalPathNameByHandleW.restype = _wintypes.DWORD
    k32.CloseHandle.argtypes = [_wintypes.HANDLE]
    k32.CloseHandle.restype = _wintypes.BOOL

    generic_read = 0x80000000
    share_all = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    flag_open_reparse_point = 0x00200000
    invalid_handle = _wintypes.HANDLE(-1).value

    handle = k32.CreateFileW(
        str(lexical_src),
        generic_read,
        share_all,
        None,
        open_existing,
        flag_open_reparse_point,
        None,
    )
    if handle == invalid_handle:
        err = ctypes.get_last_error()
        if err in (2, 3):  # ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND
            raise FileNotFoundError(f"Arquivo de áudio não encontrado: {lexical_src}")
        raise SecurityValidationError(f"Falha ao abrir arquivo de origem com segurança (Win32 err={err}).")

    fd = -1
    try:
        tag_info = _FILE_ATTRIBUTE_TAG_INFO()
        if not k32.GetFileInformationByHandleEx(handle, 9, ctypes.byref(tag_info), ctypes.sizeof(tag_info)):
            raise SecurityValidationError("Não foi possível inspecionar atributos Win32 do handle aberto.")
        if _is_dangerous_win32_attrs(int(tag_info.FileAttributes), int(tag_info.ReparseTag)):
            raise SecurityValidationError("Symlink, junction ou arquivo inválido detectado na abertura segura.")

        buf_len = 1024
        buf = ctypes.create_unicode_buffer(buf_len)
        final_len = k32.GetFinalPathNameByHandleW(handle, buf, buf_len, 0)
        if final_len >= buf_len:
            buf_len = final_len + 1
            buf = ctypes.create_unicode_buffer(buf_len)
            final_len = k32.GetFinalPathNameByHandleW(handle, buf, buf_len, 0)
        if final_len == 0:
            raise SecurityValidationError("Não foi possível verificar caminho final do handle Win32.")

        raw_final = buf.value[:final_len]
        if raw_final.startswith("\\\\?\\UNC\\"):
            raise SecurityValidationError("Redirecionamento para caminho de rede UNC rejeitado.")
        if raw_final.startswith("\\\\?\\"):
            raw_final = raw_final[4:]
        final_path = Path(raw_final)

        if not any(final_path.is_relative_to(base) for base in resolved_bases):
            raise SecurityValidationError("Caminho final do handle escapou dos diretórios autorizados de mídia.")
        if os.path.normcase(str(final_path)) != os.path.normcase(str(expected_final_path)):
            raise SecurityValidationError(
                "Caminho final do handle divergiu do caminho validado (symlink/junction ou swap detectado)."
            )

        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        handle = None  # Ownership transferred to CRT fd
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SecurityValidationError("O caminho informado não é um arquivo regular.")
        if expected_identity is not None and (st.st_dev, st.st_ino) != expected_identity:
            raise SecurityValidationError(
                "Arquivo local foi substituído entre a validação e a abertura (TOCTOU detectado)."
            )
        return fd
    except Exception:
        if fd >= 0:
            os.close(fd)
        elif handle is not None:
            k32.CloseHandle(handle)
        raise


def _open_authorized_audio_fd_posix(
    lexical_src: Path,
    matched_resolved_base: Path,
    rel_parts: tuple[str, ...],
    expected_identity: tuple[int, int] | None,
) -> int:
    root_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    dir_flags = root_flags | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        cur_fd = os.open(str(matched_resolved_base), root_flags)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise FileNotFoundError(f"Diretório autorizado ausente: {matched_resolved_base}") from exc
        raise SecurityValidationError(f"Falha ao abrir diretório autorizado com segurança: {exc}") from exc

    final_fd = -1
    try:
        for part in rel_parts[:-1]:
            next_fd = os.open(part, dir_flags, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        final_fd = os.open(rel_parts[-1], file_flags, dir_fd=cur_fd)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise FileNotFoundError(f"Arquivo de áudio não encontrado: {lexical_src}") from exc
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise SecurityValidationError("Symlink ou componente inválido detectado durante abertura segura.") from exc
        raise SecurityValidationError(f"Falha na abertura segura do arquivo local: {exc}") from exc
    finally:
        if cur_fd >= 0:
            os.close(cur_fd)

    try:
        st = os.fstat(final_fd)
        if not stat.S_ISREG(st.st_mode):
            raise SecurityValidationError("O caminho informado não é um arquivo regular.")
        if expected_identity is not None and (st.st_dev, st.st_ino) != expected_identity:
            raise SecurityValidationError(
                "Arquivo local foi substituído entre a validação e a abertura (TOCTOU detectado)."
            )
        proc_link = f"/proc/self/fd/{final_fd}"
        if os.path.lexists(proc_link):
            resolved_fd_target = os.readlink(proc_link)
            if resolved_fd_target.endswith(" (deleted)"):
                raise SecurityValidationError("Arquivo removido ou substituído antes da leitura (TOCTOU detectado).")
            if not Path(resolved_fd_target).is_relative_to(matched_resolved_base):
                raise SecurityValidationError("Caminho final do descritor escapou do diretório autorizado.")
        return final_fd
    except Exception:
        os.close(final_fd)
        raise


def open_authorized_audio_fd(
    resolved_src: Path,
    allowed_dirs: list[Path],
    expected_identity: tuple[int, int] | None = None,
) -> int:
    """Open a validated regular audio file securely, blocking junctions/symlinks and TOCTOU swaps."""
    raw_str = str(resolved_src)
    if raw_str.startswith(("\\\\", "//")) or _has_windows_ads(raw_str) or has_traversal_segment(raw_str):
        raise SecurityValidationError("Caminho inválido detectado na abertura segura.")

    lexical_src = _expand_windows_short_path(resolved_src)
    matched = _match_authorized_base(lexical_src, allowed_dirs)
    if matched is None:
        raise SecurityValidationError("Acesso negado: caminho fora dos diretórios autorizados de mídia.")

    matched_res_base, matched_lex_base, rel_parts = matched
    if not rel_parts:
        raise SecurityValidationError("O caminho informado não é um arquivo regular.")

    cur_lex = matched_lex_base
    for part in rel_parts:
        cur_lex = cur_lex / part
        if is_symlink_or_junction(cur_lex):
            raise SecurityValidationError("Symlink ou junction detectado na hierarquia do arquivo de mídia.")

    expected_final_path = _expand_windows_short_path(matched_res_base.joinpath(*rel_parts))
    resolved_bases = [Path(b).resolve() for b in allowed_dirs]

    if os.name == "nt":
        return _open_authorized_audio_fd_windows(lexical_src, expected_final_path, resolved_bases, expected_identity)
    return _open_authorized_audio_fd_posix(lexical_src, matched_res_base, rel_parts, expected_identity)


def validate_authorized_output_dir(raw_dir: str | None, default_dir: Path, allowed_dirs: list[Path]) -> Path:
    """Validate export/output directory stays inside authorized directories."""
    if not raw_dir:
        out = default_dir.resolve()
        out.mkdir(parents=True, exist_ok=True)
        return out
    if any(ord(c) < 32 or ord(c) == 127 for c in raw_dir) or "\x00" in raw_dir:
        raise SecurityValidationError("Diretório de saída contém caracteres inválidos.")
    if raw_dir.startswith(("\\\\", "//")):
        raise SecurityValidationError("Caminhos de rede UNC não são permitidos como diretório de saída.")
    if _has_windows_ads(raw_dir):
        raise SecurityValidationError("Caminhos Alternate Data Stream (:) não são permitidos como diretório de saída.")
    if has_traversal_segment(raw_dir):
        raise SecurityValidationError("Path traversal ('..') bloqueado no diretório de saída.")

    raw_p = Path(raw_dir)
    lexical_dir = _expand_windows_short_path(raw_p)
    matched = _match_authorized_base(lexical_dir, allowed_dirs)
    if matched is None:
        raise SecurityValidationError("Diretório de saída fora das pastas autorizadas.")
    matched_res_base, matched_lex_base, rel_parts = matched

    if is_symlink_or_junction(raw_p) or is_symlink_or_junction(lexical_dir):
        raise SecurityValidationError("Symlink ou junction bloqueado como diretório de saída.")

    cur_lex = matched_lex_base
    for part in rel_parts:
        cur_lex = cur_lex / part
        if is_symlink_or_junction(cur_lex):
            raise SecurityValidationError("Symlink ou junction bloqueado na hierarquia do diretório de saída.")

    resolved = raw_p.resolve(strict=False)
    if not resolved.is_relative_to(matched_res_base):
        raise SecurityValidationError("Diretório de saída fora das pastas autorizadas.")
    if resolved.exists() and not resolved.is_dir():
        raise SecurityValidationError("O caminho de diretório de saída aponta para um arquivo existente.")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def _validate_audio_magic_header(header: bytes, file_size: int, content_type: str | None = None) -> tuple[bool, str]:
    if file_size < 12 or len(header) < 12:
        return False, "Arquivo ausente ou menor que 12 bytes."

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


def validate_audio_magic_bytes_fd(fd: int, content_type: str | None = None) -> tuple[bool, str]:
    """Inspect real binary header bytes directly from an open file descriptor without closing it."""
    st = os.fstat(fd)
    if st.st_size < 12:
        return False, "Arquivo ausente ou menor que 12 bytes."
    pos = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        header = os.read(fd, 64)
    finally:
        os.lseek(fd, pos, os.SEEK_SET)
    return _validate_audio_magic_header(header, st.st_size, content_type=content_type)


def validate_audio_magic_bytes(file_path: Path, content_type: str | None = None) -> tuple[bool, str]:
    """Inspect real binary header bytes to reject HTML, scripts, executables, DBs, or malformed non-audio."""
    if not file_path.exists() or file_path.stat().st_size < 12:
        return False, "Arquivo ausente ou menor que 12 bytes."

    with open(file_path, "rb") as f:
        header = f.read(64)

    return _validate_audio_magic_header(header, file_path.stat().st_size, content_type=content_type)


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()
