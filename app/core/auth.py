"""Local administrative access control, token management, and CSRF protection."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import logging
import os
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request, WebSocket
from sqlalchemy.engine.url import make_url

from app.config import Settings, get_settings

logger = logging.getLogger("omniplaylist.auth")

ADMIN_TOKEN_HEADER = "X-Admin-Token"
ADMIN_SESSION_COOKIE = "omni_admin_session"
CSRF_COOKIE = "omni_csrf_token"
CSRF_HEADER = "X-CSRF-Token"
SESSION_TTL_SECONDS = 12 * 3600
MAX_REVOKED_SESSIONS = 10000
MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

_TOKEN_LOCK = threading.Lock()
_SESSION_REVOCATION_LOCK = threading.Lock()
_REVOKED_SESSIONS: dict[str, int] = {}

_DEFAULT_PORTS = {"http": 80, "https": 443}
_ALLOWED_ORIGIN_SCHEMES = {"http", "https"}


def is_loopback_host(host: str | None) -> bool:
    """Return True if client host is a local loopback address or FastAPI TestClient."""
    if not host:
        return False
    norm = host.strip().lower().split("%")[0]
    return norm in {"127.0.0.1", "::1", "localhost", "testclient", "::ffff:127.0.0.1"}


def _has_control_or_whitespace(val: str) -> bool:
    return any(ord(c) <= 32 or ord(c) == 127 for c in val)


def _normalize_scheme(raw_scheme: str | None, *, default: str = "http") -> str | None:
    if not raw_scheme:
        return default
    s = raw_scheme.strip().lower()
    if s == "ws":
        return "http"
    if s == "wss":
        return "https"
    if s in _ALLOWED_ORIGIN_SCHEMES:
        return s
    return None


def _parse_origin_components(raw: str, *, allow_path: bool) -> tuple[str, str, int] | None:
    """Parse an Origin or Referer string into normalized (scheme, host, effective_port)."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() == "null" or _has_control_or_whitespace(cleaned):
        return None
    if "@" in cleaned.split("/", 3)[2] if "://" in cleaned and len(cleaned.split("/", 3)) >= 3 else False:
        return None
    try:
        parsed = urlparse(cleaned)
        port = parsed.port
    except ValueError:
        return None

    scheme = _normalize_scheme(parsed.scheme, default="")
    if scheme not in _ALLOWED_ORIGIN_SCHEMES:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if not allow_path and (parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment):
        return None

    host = (parsed.hostname or "").strip().lower()
    if not host or _has_control_or_whitespace(host):
        return None
    effective_port = port if port is not None else _DEFAULT_PORTS[scheme]
    if effective_port < 1 or effective_port > 65535:
        return None
    return scheme, host, effective_port


def _parse_host_header(raw_host: str, scheme: str) -> tuple[str, str, int] | None:
    cleaned = raw_host.strip()
    if not cleaned or _has_control_or_whitespace(cleaned):
        return None
    if "/" in cleaned or "@" in cleaned or "?" in cleaned or "#" in cleaned:
        return None
    try:
        parsed = urlparse(f"{scheme}://{cleaned}")
        port = parsed.port
    except ValueError:
        return None
    if parsed.username is not None or parsed.password is not None or parsed.path or parsed.query or parsed.fragment:
        return None
    host = (parsed.hostname or "").strip().lower()
    if not host or _has_control_or_whitespace(host):
        return None
    effective_port = port if port is not None else _DEFAULT_PORTS[scheme]
    if effective_port < 1 or effective_port > 65535:
        return None
    return scheme, host, effective_port


def _is_trusted_proxy(
    client_host: str | None,
    trusted_proxies: Sequence[ipaddress.IPv4Network | ipaddress.IPv6Network] | None,
) -> bool:
    if not client_host or not trusted_proxies:
        return False
    norm = client_host.strip().split("%")[0]
    try:
        ip_obj = ipaddress.ip_address(norm)
    except ValueError:
        return False
    return any(ip_obj in net for net in trusted_proxies)


def _get_header_ci(headers: object, target_name: str) -> tuple[bool, str]:
    """Return (header_present, header_value) case-insensitively, failing closed on conflicting duplicates."""
    if not hasattr(headers, "get"):
        return False, ""
    low = target_name.lower()
    if hasattr(headers, "items"):
        matches = ["" if v is None else str(v) for k, v in headers.items() if str(k).lower() == low]
        if not matches:
            return False, ""
        unique_norm = {m.strip().lower() for m in matches}
        if len(unique_norm) > 1:
            return True, ""
        return True, matches[0]
    val = headers.get(target_name)
    if val is None:
        val = headers.get(low)
    if val is None:
        return False, ""
    return True, str(val)


def resolve_effective_target_origin(
    headers: object,
    *,
    request_scheme: str = "http",
    client_host: str | None = None,
    trusted_proxies: Sequence[ipaddress.IPv4Network | ipaddress.IPv6Network] | None = None,
) -> tuple[str, str, int] | None:
    """Resolve effective target (scheme, host, port), trusting X-Forwarded-* only from explicit proxies."""
    scheme = _normalize_scheme(request_scheme, default="http")
    if scheme is None:
        return None

    proxy_nets = list(trusted_proxies) if trusted_proxies is not None else get_settings().trusted_proxy_networks()
    trusted = _is_trusted_proxy(client_host, proxy_nets)

    has_host, host_val = _get_header_ci(headers, "host")
    if trusted:
        has_xfp, xfp_val = _get_header_ci(headers, "x-forwarded-proto")
        if has_xfp and xfp_val.strip():
            first_proto = xfp_val.split(",", 1)[0].strip()
            norm_proto = _normalize_scheme(first_proto, default="")
            if norm_proto is None:
                return None
            scheme = norm_proto

        has_xfh, xfh_val = _get_header_ci(headers, "x-forwarded-host")
        if has_xfh and xfh_val.strip():
            host_val = xfh_val.split(",", 1)[0].strip()
            has_host = True

    if not has_host or not host_val.strip():
        return None
    return _parse_host_header(host_val, scheme)


def is_same_origin(
    headers: object,
    *,
    request_scheme: str = "http",
    client_host: str | None = None,
    trusted_proxies: Sequence[ipaddress.IPv4Network | ipaddress.IPv6Network] | None = None,
) -> bool:
    """Verify full Origin/Referer (scheme, host, normalized port) matches the effective target origin."""
    if not hasattr(headers, "get"):
        return False

    has_origin, origin_val = _get_header_ci(headers, "origin")
    has_referer, referer_val = _get_header_ci(headers, "referer")

    if has_origin:
        source = _parse_origin_components(origin_val, allow_path=False)
        if source is None:
            return False
    elif has_referer:
        source = _parse_origin_components(referer_val, allow_path=True)
        if source is None:
            return False
    else:
        # Non-browser API callers omit Origin/Referer; cookie CSRF stays protected by X-CSRF-Token.
        return True

    target = resolve_effective_target_origin(
        headers,
        request_scheme=request_scheme,
        client_host=client_host,
        trusted_proxies=trusted_proxies,
    )
    if target is None:
        return False
    return source == target


def _atomic_write_secret_file(path: Path, token: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".omni_token_", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{token}\n")
            fh.flush()
            os.fsync(fh.fileno())
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        if os.name != "nt":
            os.chmod(path, 0o600)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _resolve_revocation_db_path(settings: Settings) -> Path | None:
    """Resolve file-backed SQLite database path for persistent session revocation, or None for in-memory/other DBs."""
    db_url = (settings.DATABASE_URL or "").strip()
    if not db_url or ":memory:" in db_url or "mode=memory" in db_url:
        return None
    try:
        parsed = make_url(db_url)
    except Exception:
        return None
    if not parsed.drivername.startswith("sqlite") or not parsed.database or parsed.database == ":memory:":
        return None
    return Path(parsed.database).resolve()


def _ensure_revocation_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS revokedsession (
            token_digest TEXT PRIMARY KEY,
            expires_at INTEGER NOT NULL,
            revoked_at INTEGER NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ix_revokedsession_expires_at ON revokedsession (expires_at)")


def _persist_revoked_digest_sqlite(
    db_path: Path,
    digest: str,
    exp_ts: int,
    now: int,
    max_entries: int = MAX_REVOKED_SESSIONS,
) -> None:
    effective_max = max(1, int(max_entries))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout = 15000")
        mode_row = conn.execute("PRAGMA journal_mode").fetchone()
        if not mode_row or str(mode_row[0]).lower() != "wal":
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            _ensure_revocation_table(conn)
            conn.execute("DELETE FROM revokedsession WHERE expires_at < ?", (now,))
            conn.execute(
                "INSERT OR REPLACE INTO revokedsession (token_digest, expires_at, revoked_at) VALUES (?, ?, ?)",
                (digest, exp_ts, now),
            )
            row = conn.execute("SELECT COUNT(*) FROM revokedsession").fetchone()
            total = int(row[0]) if row else 0
            if total > effective_max:
                excess = total - effective_max
                conn.execute(
                    "DELETE FROM revokedsession WHERE token_digest IN ("
                    "SELECT token_digest FROM revokedsession ORDER BY expires_at ASC, revoked_at ASC LIMIT ?"
                    ")",
                    (excess,),
                )
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    finally:
        conn.close()


def _is_digest_revoked_sqlite(db_path: Path, digest: str, now: int) -> bool:
    if not db_path.exists():
        return False
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=15.0)
        conn.execute("PRAGMA busy_timeout = 15000")
        row = conn.execute(
            "SELECT 1 FROM revokedsession WHERE token_digest = ? AND expires_at >= ? LIMIT 1",
            (digest, now),
        ).fetchone()
        return row is not None
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return False
        logger.error("Failed checking SQLite session revocation store (failing closed): %s", exc)
        return True
    except Exception as exc:
        logger.error("Unexpected error checking SQLite session revocation store (failing closed): %s", exc)
        return True
    finally:
        if conn is not None:
            conn.close()


def _count_revoked_sessions_sqlite(db_path: Path, now: int) -> int:
    if not db_path.exists():
        return 0
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=15.0)
        conn.execute("PRAGMA busy_timeout = 15000")
        row = conn.execute("SELECT COUNT(*) FROM revokedsession WHERE expires_at >= ?", (now,)).fetchone()
        return int(row[0]) if row else 0
    except sqlite3.OperationalError:
        return 0
    finally:
        if conn is not None:
            conn.close()


class AdminTokenManager:
    """Manages local admin token generation, rotation, verification, and HMAC-signed sessions."""

    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()

    def ensure_token(self) -> tuple[str, bool, str, str]:
        """Load configured ADMIN_TOKEN or load/create ADMIN_TOKEN_FILE once without overwriting credentials."""
        env_tok = (self.settings.ADMIN_TOKEN or "").strip()
        if env_tok:
            return env_tok, False, "env", "ENV(ADMIN_TOKEN)"

        token_file = self.settings.resolved_admin_token_file()
        with _TOKEN_LOCK:
            if token_file.exists():
                existing = token_file.read_text(encoding="utf-8-sig").strip()
                if existing:
                    return existing, False, "local_file", str(token_file)
            new_token = secrets.token_urlsafe(32)
            _atomic_write_secret_file(token_file, new_token)
            logger.info("Generated local admin token file at %s", token_file)
            return new_token, True, "local_file", str(token_file)

    def get_or_create_token(self) -> str:
        """Return configured ADMIN_TOKEN or load/auto-generate local token file atomically."""
        return self.ensure_token()[0]

    def has_usable_token(self) -> bool:
        """Return True if an env or non-empty local admin token already exists without generating one."""
        if (self.settings.ADMIN_TOKEN or "").strip():
            return True
        token_file = self.settings.resolved_admin_token_file()
        try:
            if token_file.exists():
                return bool(token_file.read_text(encoding="utf-8-sig").strip())
        except OSError:
            return False
        return False

    def rotate_token(self) -> str:
        """Generate and persist a brand-new admin token in ADMIN_TOKEN_FILE."""
        token_file = self.settings.resolved_admin_token_file()
        with _TOKEN_LOCK:
            new_token = secrets.token_urlsafe(32)
            _atomic_write_secret_file(token_file, new_token)
            logger.info("Rotated local admin token file at %s", token_file)
            return new_token

    def verify_token(self, candidate: str | None) -> bool:
        """Constant-time verification of a candidate admin token."""
        if not candidate or not isinstance(candidate, str):
            return False
        expected = self.get_or_create_token()
        return hmac.compare_digest(candidate.strip().encode("utf-8"), expected.encode("utf-8"))

    def sign_session(self, ttl_seconds: int = SESSION_TTL_SECONDS) -> str:
        """Create an HMAC-SHA256 signed session cookie value bound to current admin token."""
        secret_key = self.get_or_create_token().encode("utf-8")
        exp = int(time.time()) + max(1, int(ttl_seconds))
        nonce = secrets.token_hex(16)
        payload = f"{exp}.{nonce}"
        sig = hmac.new(secret_key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    @staticmethod
    def _parse_cookie_components(cookie_val: str | None) -> tuple[str, str, str, str, int, int] | None:
        if not cookie_val or not isinstance(cookie_val, str):
            return None
        cleaned = cookie_val.strip()
        parts = cleaned.split(".")
        if len(parts) != 3:
            return None
        exp_str, nonce, sig = parts
        # Enforce strict ASCII digit length cap before int() to prevent Python >4300-digit DoS
        if not exp_str.isascii() or not exp_str.isdigit() or len(exp_str) > 16 or not nonce or not sig:
            return None
        exp_ts = int(exp_str)
        now = int(time.time())
        if exp_ts < now or exp_ts > now + SESSION_TTL_SECONDS + 60:
            return None
        return cleaned, exp_str, nonce, sig, exp_ts, now

    def revoke_session_cookie(self, cookie_val: str | None, max_entries: int = MAX_REVOKED_SESSIONS) -> bool:
        """Verify HMAC signature and bounded TTL, then persist revocation until expiry."""
        parsed = self._parse_cookie_components(cookie_val)
        if parsed is None:
            return False
        cleaned, exp_str, nonce, sig, exp_ts, now = parsed
        secret_key = self.get_or_create_token().encode("utf-8")
        expected_sig = hmac.new(secret_key, f"{exp_str}.{nonce}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig.encode("utf-8"), expected_sig.encode("utf-8")):
            return False

        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
        effective_max = max(1, int(max_entries))
        with _SESSION_REVOCATION_LOCK:
            expired = [k for k, exp in _REVOKED_SESSIONS.items() if exp < now]
            for k in expired:
                _REVOKED_SESSIONS.pop(k, None)
            while len(_REVOKED_SESSIONS) >= effective_max:
                oldest_key = next(iter(_REVOKED_SESSIONS))
                _REVOKED_SESSIONS.pop(oldest_key, None)
            _REVOKED_SESSIONS[digest] = exp_ts

        db_path = _resolve_revocation_db_path(self.settings)
        if db_path is not None:
            _persist_revoked_digest_sqlite(db_path, digest, exp_ts, now, max_entries=effective_max)
        return True

    def verify_session_cookie(self, cookie_val: str | None) -> bool:
        """Verify signed admin session cookie against HMAC signature, expiration, and persistent revocation."""
        parsed = self._parse_cookie_components(cookie_val)
        if parsed is None:
            return False
        cleaned, exp_str, nonce, sig, _exp_ts, now = parsed
        secret_key = self.get_or_create_token().encode("utf-8")
        expected_sig = hmac.new(secret_key, f"{exp_str}.{nonce}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig.encode("utf-8"), expected_sig.encode("utf-8")):
            return False

        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
        with _SESSION_REVOCATION_LOCK:
            expired = [k for k, exp in _REVOKED_SESSIONS.items() if exp < now]
            for k in expired:
                _REVOKED_SESSIONS.pop(k, None)
            if digest in _REVOKED_SESSIONS:
                return False
        db_path = _resolve_revocation_db_path(self.settings)
        if db_path is not None and _is_digest_revoked_sqlite(db_path, digest, now):
            return False
        return True

    def count_revoked_sessions(self) -> int:
        """Return active non-expired revocation count across SQLite store or memory fallback."""
        now = int(time.time())
        db_path = _resolve_revocation_db_path(self.settings)
        if db_path is not None:
            return _count_revoked_sessions_sqlite(db_path, now)
        with _SESSION_REVOCATION_LOCK:
            return sum(1 for exp in _REVOKED_SESSIONS.values() if exp >= now)


def get_token_manager() -> AdminTokenManager:
    """Return an AdminTokenManager bound to current cached Settings."""
    return AdminTokenManager(get_settings())


def _extract_bearer_or_header_token(headers: object) -> str | None:
    if not hasattr(headers, "get"):
        return None
    direct = headers.get(ADMIN_TOKEN_HEADER) or headers.get(ADMIN_TOKEN_HEADER.lower())
    if direct:
        return str(direct).strip()
    auth = headers.get("authorization") or headers.get("Authorization")
    if auth and str(auth).lower().startswith("bearer "):
        return str(auth)[7:].strip()
    return None


def is_request_admin_authenticated(request: Request) -> bool:
    """Check whether a Request carries valid admin header token or valid session cookie."""
    mgr = get_token_manager()
    header_tok = _extract_bearer_or_header_token(request.headers)
    if header_tok:
        return mgr.verify_token(header_tok)
    session_cookie = request.cookies.get(ADMIN_SESSION_COOKIE)
    return mgr.verify_session_cookie(session_cookie)


def require_admin(request: Request) -> str:
    """FastAPI dependency enforcing admin token or CSRF-protected admin session cookie."""
    mgr = get_token_manager()
    header_tok = _extract_bearer_or_header_token(request.headers)
    if header_tok is not None:
        if mgr.verify_token(header_tok):
            return "token"
        raise HTTPException(status_code=401, detail="Token administrativo inválido.")

    session_cookie = request.cookies.get(ADMIN_SESSION_COOKIE)
    if session_cookie and mgr.verify_session_cookie(session_cookie):
        if request.method.upper() in MUTATING_METHODS:
            client_host = request.client.host if request.client else None
            if not is_same_origin(request.headers, request_scheme=request.url.scheme, client_host=client_host):
                raise HTTPException(
                    status_code=403,
                    detail="Origem da requisição não permitida (proteção CSRF).",
                )
            csrf_cookie = request.cookies.get(CSRF_COOKIE) or ""
            csrf_header = request.headers.get(CSRF_HEADER) or ""
            if (
                not csrf_cookie
                or not csrf_header
                or not hmac.compare_digest(csrf_cookie.encode("utf-8"), csrf_header.encode("utf-8"))
            ):
                raise HTTPException(
                    status_code=403,
                    detail="Token CSRF ausente ou inválido para sessão baseada em cookie.",
                )
        return "session"

    raise HTTPException(
        status_code=401,
        detail=(
            "Autenticação administrativa obrigatória. "
            "Envie o cabeçalho X-Admin-Token ou inicie sessão em /api/auth/session."
        ),
    )


def require_read_access(request: Request) -> None:
    """Enforce read access policy: loopback allowed in LOCAL_ONLY mode; LAN requires admin auth."""
    settings = get_settings()
    client_host = request.client.host if request.client else None
    if settings.exposure_mode() == "LOCAL_ONLY" and is_loopback_host(client_host):
        return
    if is_request_admin_authenticated(request):
        return
    raise HTTPException(
        status_code=401,
        detail="Acesso em modo LAN exige autenticação administrativa.",
    )


async def verify_websocket_access(websocket: WebSocket) -> bool:
    """Enforce origin and LAN/session access policy on WebSocket handshakes without query tokens."""
    client_host = websocket.client.host if websocket.client else None
    if not is_same_origin(
        websocket.headers,
        request_scheme=websocket.url.scheme,
        client_host=client_host,
    ):
        logger.warning("Rejected WebSocket connection due to cross-origin or malformed origin header.")
        await websocket.close(code=1008, reason="Cross-origin WebSocket rejected")
        return False

    if "token" in websocket.query_params:
        logger.warning("Rejected WebSocket connection using deprecated query string token from %s.", client_host)
        await websocket.close(code=1008, reason="Query string token authentication is disabled")
        return False

    settings = get_settings()
    if settings.exposure_mode() == "LOCAL_ONLY" and is_loopback_host(client_host):
        return True

    mgr = get_token_manager()
    header_tok = _extract_bearer_or_header_token(websocket.headers)
    session_cookie = websocket.cookies.get(ADMIN_SESSION_COOKIE)

    if (header_tok and mgr.verify_token(header_tok)) or mgr.verify_session_cookie(session_cookie):
        return True

    logger.warning("Rejected unauthorized WebSocket connection from %s", client_host)
    await websocket.close(code=1008, reason="Unauthorized WebSocket access")
    return False


def _cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="OmniPlaylist Admin Token Utility")
    parser.add_argument("action", choices=["bootstrap", "show-status", "rotate-token"])
    parser.add_argument(
        "--reveal",
        action="store_true",
        help="Explicitly print the local token to stdout for local recovery (ignored on bootstrap).",
    )
    args = parser.parse_args(argv)
    mgr = get_token_manager()
    settings = get_settings()
    reveal_cmd = (
        r".\.venv\Scripts\python.exe -m app.core.auth show-status --reveal"
        if os.name == "nt"
        else "python -m app.core.auth show-status --reveal"
    )
    if args.action == "bootstrap":
        _, created, source_kind, source_label = mgr.ensure_token()
        if created:
            print(f"Admin token bootstrap: created new local token at {source_label}")
            print(f"First access command: {reveal_cmd}")
        else:
            print(f"Admin token bootstrap: existing credential preserved ({source_kind}: {source_label})")
            print(f"Reveal command: {reveal_cmd}")
        return 0
    if args.action == "rotate-token":
        tok = mgr.rotate_token()
        token_file = settings.resolved_admin_token_file()
        print(f"Admin token rotated at: {token_file}")
        if (settings.ADMIN_TOKEN or "").strip():
            print(
                "Warning: ADMIN_TOKEN is configured in env/.env and takes precedence over "
                f"{token_file}; existing env/.env credential was not overwritten."
            )
        if args.reveal:
            print(f"New token: {tok}")
        return 0
    tok, _, _source_kind, source_label = mgr.ensure_token()
    print(f"Exposure mode: {settings.exposure_mode()} | Token source: {source_label} | Length: {len(tok)}")
    if args.reveal:
        print(f"Token: {tok}")
    else:
        print(f"To reveal token locally: {reveal_cmd}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
