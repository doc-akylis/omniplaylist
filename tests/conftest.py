import wave
from pathlib import Path

import numpy as np
import pytest

from app.config import get_settings
from app.core.auth import ADMIN_TOKEN_HEADER, get_token_manager


@pytest.fixture(autouse=True)
def isolate_runtime_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate ADMIN_TOKEN_FILE per test so tests never touch workspace tokens or .env."""
    token_file = tmp_path / ".test_admin_token"
    monkeypatch.setenv("ADMIN_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("ALLOW_LAN", raising=False)
    monkeypatch.delenv("ALLOWED_MEDIA_DIRS", raising=False)
    get_settings.cache_clear()
    try:
        yield token_file
    finally:
        get_settings.cache_clear()


@pytest.fixture
def admin_token() -> str:
    """Return isolated local admin token for authenticated API tests."""
    return get_token_manager().get_or_create_token()


@pytest.fixture
def admin_headers(admin_token: str) -> dict[str, str]:
    """Return X-Admin-Token headers for authenticated mutating API requests."""
    return {ADMIN_TOKEN_HEADER: admin_token}


def write_test_wav(path: Path, freq: float = 440.0, duration_sec: float = 0.8, amplitude: float = 0.25) -> Path:
    """Create a valid stereo PCM16 WAV file for audio and security tests."""
    sr = 44100
    n = int(sr * duration_sec)
    t = np.linspace(0, duration_sec, n, endpoint=False)
    pcm = (amplitude * np.sin(2 * np.pi * freq * t) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.column_stack([pcm, pcm]).flatten().tobytes())
    return path
