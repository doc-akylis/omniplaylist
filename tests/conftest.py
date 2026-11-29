import wave
from pathlib import Path

import numpy as np
import pytest
from sqlmodel import create_engine

import app.api.routes as api_routes
import app.api.v21_routes as v21_routes
import app.api.v22_routes as v22_routes
import app.core.database as db_module
import main as main_module
from app.config import get_settings
from app.core.auth import _REVOKED_SESSIONS, ADMIN_TOKEN_HEADER, get_token_manager


@pytest.fixture(scope="session", autouse=True)
def isolate_default_app_database(tmp_path_factory: pytest.TempPathFactory):
    """Redirect default FastAPI app engine away from workspace omniplaylist.db during tests."""
    db_path = tmp_path_factory.mktemp("omni_default_db") / "session_default.db"
    isolated_eng = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 15.0},
    )
    db_module.configure_sqlite_engine(isolated_eng)

    orig_engines = {
        db_module: db_module.engine,
        main_module: main_module.engine,
        api_routes: api_routes.engine,
        v21_routes: v21_routes.engine,
        v22_routes: v22_routes.engine,
    }
    for mod in orig_engines:
        mod.engine = isolated_eng

    try:
        yield isolated_eng
    finally:
        for mod, orig_eng in orig_engines.items():
            mod.engine = orig_eng
        isolated_eng.dispose()


@pytest.fixture(autouse=True)
def isolate_runtime_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate ADMIN_TOKEN_FILE, DATABASE_URL, and revocation cache per test without touching workspace state."""
    token_file = tmp_path / ".test_admin_token"
    runtime_db = tmp_path / "test_runtime.db"
    monkeypatch.setenv("ADMIN_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{runtime_db}")
    monkeypatch.setenv("ADMIN_TOKEN", "")
    monkeypatch.setenv("ALLOW_LAN", "false")
    monkeypatch.setenv("ALLOWED_MEDIA_DIRS", "")
    _REVOKED_SESSIONS.clear()
    get_settings.cache_clear()
    try:
        yield token_file
    finally:
        _REVOKED_SESSIONS.clear()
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
