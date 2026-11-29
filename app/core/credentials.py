"""Validated, locked, atomic .env credential persistence with secret masking."""

from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from app.config import get_settings

logger = logging.getLogger("omniplaylist.credentials")

ALLOWED_ENV_CREDENTIAL_KEYS: frozenset[str] = frozenset(
    {
        "DISCOGS_TOKEN",
        "JAMENDO_CLIENT_ID",
        "SOUNDCLOUD_CLIENT_ID",
        "FREESOUND_API_KEY",
        "TIDAL_CLIENT_ID",
        "TIDAL_CLIENT_SECRET",
        "SEVENDIGITAL_API_KEY",
        "SEVENDIGITAL_API_SECRET",
        "RIGHTS_FOUNDRY_API_KEY",
        "QOBUZ_APP_ID",
        "QOBUZ_USER_TOKEN",
        "SPOTIFY_CLIENT_ID",
        "SPOTIFY_CLIENT_SECRET",
        "ACOUSTID_API_KEY",
        "LASTFM_API_KEY",
        "LISTENBRAINZ_TOKEN",
    }
)

MAX_CREDENTIAL_VALUE_LENGTH = 512
MAX_CREDENTIALS_PER_REQUEST = 20

_ENV_LOCK = threading.Lock()
_ENV_LINE_RE = re.compile(r"^([A-Z0-9_]+)\s*=")


class CredentialValidationError(ValueError):
    """Raised when credential keys or values fail security validation."""


def mask_secret(value: str | None) -> str:
    """Return a non-reversible masked summary safe for HTTP responses and audit logs."""
    clean = (value or "").strip()
    if not clean:
        return "[CLEARED]"
    return f"[REDACTED len={len(clean)}]"


def validate_credential_updates(updates: dict[str, str]) -> dict[str, str]:
    """Strictly validate credential key whitelist, count, max length, and safe character set."""
    if not isinstance(updates, dict) or not updates:
        raise CredentialValidationError("Nenhuma credencial informada para atualização.")
    if len(updates) > MAX_CREDENTIALS_PER_REQUEST:
        raise CredentialValidationError(f"Máximo de {MAX_CREDENTIALS_PER_REQUEST} credenciais por requisição excedido.")

    cleaned: dict[str, str] = {}
    for raw_key, raw_val in updates.items():
        if not isinstance(raw_key, str) or raw_key not in ALLOWED_ENV_CREDENTIAL_KEYS:
            raise CredentialValidationError(f"Chave de credencial não permitida: '{raw_key}'.")
        if not isinstance(raw_val, str):
            raise CredentialValidationError(f"Valor inválido para '{raw_key}': esperado string.")
        val = raw_val.strip()
        if len(val) > MAX_CREDENTIAL_VALUE_LENGTH:
            raise CredentialValidationError(
                f"Valor para '{raw_key}' excede o limite de {MAX_CREDENTIAL_VALUE_LENGTH} caracteres."
            )
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in val):
            raise CredentialValidationError(f"Caracteres de controle ou quebra de linha não permitidos em '{raw_key}'.")
        if any(ch in val for ch in ('"', "'", "`", "\x00")):
            raise CredentialValidationError(f"Caracteres reservados não permitidos em '{raw_key}'.")
        cleaned[raw_key] = val
    return cleaned


def _acquire_file_lock(lock_path: Path, timeout_sec: float = 5.0) -> int:
    """Acquire an exclusive lockfile across processes with bounded timeout."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_sec
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
            os.write(fd, str(os.getpid()).encode("ascii"))
            return fd
        except FileExistsError:
            # Break stale locks older than 30 seconds
            try:
                if time.time() - lock_path.stat().st_mtime > 30.0:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timeout aguardando lock de escrita em {lock_path.name}.") from None
            time.sleep(0.02)


def _release_file_lock(fd: int, lock_path: Path) -> None:
    try:
        os.close(fd)
    finally:
        lock_path.unlink(missing_ok=True)


def persist_env_credentials(env_path: Path, updates: dict[str, str]) -> list[str]:
    """Atomically persist validated credential updates to .env with concurrency safety."""
    clean_updates = validate_credential_updates(updates)
    env_path = env_path.resolve()
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = env_path.parent / f".{env_path.name}.lock"

    with _ENV_LOCK:
        lock_fd = _acquire_file_lock(lock_path)
        tmp_path: Path | None = None
        try:
            existing_lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
            out_lines: list[str] = []
            seen_keys: set[str] = set()

            for line in existing_lines:
                m = _ENV_LINE_RE.match(line.strip())
                if m and m.group(1) in clean_updates:
                    k = m.group(1)
                    if k not in seen_keys:
                        out_lines.append(f"{k}={clean_updates[k]}")
                        seen_keys.add(k)
                else:
                    out_lines.append(line)

            for k, val in clean_updates.items():
                if k not in seen_keys:
                    out_lines.append(f"{k}={val}")
                    seen_keys.add(k)

            content = "\n".join(out_lines) + "\n"
            fd, tmp_name = tempfile.mkstemp(prefix=".env_tmp_", dir=str(env_path.parent))
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            if os.name != "nt":
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, env_path)
            tmp_path = None
            if os.name != "nt":
                os.chmod(env_path, 0o600)

            for k, val in clean_updates.items():
                if val:
                    os.environ[k] = val
                else:
                    os.environ.pop(k, None)

            get_settings.cache_clear()
            masked_summary = {k: mask_secret(v) for k, v in clean_updates.items()}
            logger.info("Updated .env credentials safely: %s", masked_summary)
            return list(clean_updates.keys())
        except Exception:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise
        finally:
            _release_file_lock(lock_fd, lock_path)
