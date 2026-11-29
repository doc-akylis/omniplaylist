"""Local administrative access control, token management, and CSRF protection."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import logging
import os
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from fastapi import HTTPException, Request, WebSocket

from app.config import Settings, get_settings

logger = logging.getLogger("omniplaylist.auth")

ADMIN_TOKEN_HEADER = "X-Admin-Token"
ADMIN_SESSION_COOKIE = "omni_admin_session"
CSRF_COOKIE = "omni_csrf_token"
CSRF_HEADER = "X-CSRF-Token"
SESSION_TTL_SECONDS = 12 * 3600
MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

_TOKEN_LOCK = threading.Lock()


def is_loopback_host(host: str | None) -> bool:
    """Return True if client host is a local loopback address or FastAPI TestClient."""
    if not host:
        return False
    norm = host.strip().lower().split("%")[0]
    return norm in {"127.0.0.1", "::1", "localhost", "testclient", "::ffff:127.0.0.1"}


def _extract_host_header(headers: dict[str, str] | object) -> str:
    raw = headers.get("host", "") if hasattr(headers, "get") else ""
    if not raw:
        return ""
    parsed = urlparse(f"http://{raw}")
    return (parsed.hostname or "").strip().lower()


def is_same_origin(headers: object) -> bool:
    """Verify Origin/Referer matches the request Host header when browser origin headers are present."""
    if not hasattr(headers, "get"):
        return False
    target_host = _extract_host_header(headers)
    origin = headers.get("origin")
    referer = headers.get("referer")
    candidate = origin or referer
    if not candidate:
        return True
    parsed = urlparse(str(candidate))
    source_host = (parsed.hostname or "").strip().lower()
    if not source_host or not target_host:
        return False
    return source_host == target_host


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


class AdminTokenManager:
    """Manages local admin token generation, rotation, verification, and HMAC-signed sessions."""

    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()

    def get_or_create_token(self) -> str:
        """Return configured ADMIN_TOKEN or load/auto-generate local token file atomically."""
        env_tok = (self.settings.ADMIN_TOKEN or "").strip()
        if env_tok:
            return env_tok

        token_file = Path(self.settings.ADMIN_TOKEN_FILE)
        with _TOKEN_LOCK:
            if token_file.exists():
                existing = token_file.read_text(encoding="utf-8").strip()
                if len(existing) >= 16:
                    return existing
            new_token = secrets.token_urlsafe(32)
            _atomic_write_secret_file(token_file, new_token)
            logger.info("Generated local admin token file at %s", token_file)
            return new_token

    def rotate_token(self) -> str:
        """Generate and persist a brand-new admin token in ADMIN_TOKEN_FILE."""
        token_file = Path(self.settings.ADMIN_TOKEN_FILE)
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
        exp = int(time.time()) + max(60, ttl_seconds)
        nonce = secrets.token_hex(16)
        payload = f"{exp}.{nonce}"
        sig = hmac.new(secret_key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def verify_session_cookie(self, cookie_val: str | None) -> bool:
        """Verify signed admin session cookie against expiration and current admin token."""
        if not cookie_val or not isinstance(cookie_val, str):
            return False
        parts = cookie_val.strip().split(".")
        if len(parts) != 3:
            return False
        exp_str, nonce, sig = parts
        if not exp_str.isdigit() or not nonce or not sig:
            return False
        if int(exp_str) < int(time.time()):
            return False
        secret_key = self.get_or_create_token().encode("utf-8")
        expected_sig = hmac.new(secret_key, f"{exp_str}.{nonce}".encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig.encode("utf-8"), expected_sig.encode("utf-8"))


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
            if not is_same_origin(request.headers):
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
    """Enforce origin and LAN/token access policy on WebSocket handshakes."""
    if not is_same_origin(websocket.headers):
        logger.warning("Rejected WebSocket connection due to cross-origin header.")
        await websocket.close(code=1008, reason="Cross-origin WebSocket rejected")
        return False

    settings = get_settings()
    client_host = websocket.client.host if websocket.client else None
    if settings.exposure_mode() == "LOCAL_ONLY" and is_loopback_host(client_host):
        return True

    mgr = get_token_manager()
    token_param = websocket.query_params.get("token")
    header_tok = _extract_bearer_or_header_token(websocket.headers)
    session_cookie = websocket.cookies.get(ADMIN_SESSION_COOKIE)

    if (
        (token_param and mgr.verify_token(token_param))
        or (header_tok and mgr.verify_token(header_tok))
        or mgr.verify_session_cookie(session_cookie)
    ):
        return True

    logger.warning("Rejected unauthorized WebSocket connection from %s", client_host)
    await websocket.close(code=1008, reason="Unauthorized WebSocket access")
    return False


def _cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="OmniPlaylist Admin Token Utility")
    parser.add_argument("action", choices=["show-status", "rotate-token"])
    parser.add_argument(
        "--reveal",
        action="store_true",
        help="Explicitly print the local token to stdout for local recovery.",
    )
    args = parser.parse_args(argv)
    mgr = get_token_manager()
    settings = get_settings()
    if args.action == "rotate-token":
        tok = mgr.rotate_token()
        print(f"Admin token rotated at: {settings.ADMIN_TOKEN_FILE}")
        if args.reveal:
            print(f"New token: {tok}")
        return 0
    tok = mgr.get_or_create_token()
    source = "ENV(ADMIN_TOKEN)" if settings.ADMIN_TOKEN.strip() else str(settings.ADMIN_TOKEN_FILE)
    print(f"Exposure mode: {settings.exposure_mode()} | Token source: {source} | Length: {len(tok)}")
    if args.reveal:
        print(f"Token: {tok}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
