import logging
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from app.config import PROJECT_ROOT, Settings, get_settings
from app.core.auth import (
    _REVOKED_SESSIONS,
    ADMIN_SESSION_COOKIE,
    CSRF_COOKIE,
    CSRF_HEADER,
    AdminTokenManager,
)
from app.core.database import get_session
from main import fastapi_app

REPO_ROOT = str(Path(__file__).resolve().parents[1])


def test_valid_token_authenticates_and_allows_saving_settings(tmp_path: Path, monkeypatch, admin_token: str):
    """Valid admin token authenticates via /api/auth/session and allows saving provider settings and playlists."""
    env_file = tmp_path / ".env"
    monkeypatch.setattr(Settings, "resolved_env_file", lambda self: env_file)

    db_file = tmp_path / "valid_auth.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    fastapi_app.dependency_overrides[get_session] = lambda: Session(eng)

    try:
        with TestClient(fastapi_app) as client:
            r_login = client.post(
                "/api/auth/session",
                json={"token": admin_token},
                headers={"Origin": "http://testserver"},
            )
            assert r_login.status_code == 200
            data = r_login.json()
            assert data["authenticated"] is True
            csrf_tok = data["csrf_token"]
            assert csrf_tok
            assert ADMIN_SESSION_COOKIE in r_login.cookies
            assert CSRF_COOKIE in r_login.cookies
            set_cookie_headers = [v for k, v in r_login.headers.multi_items() if k.lower() == "set-cookie"]
            assert any(ADMIN_SESSION_COOKIE in h and "httponly" in h.lower() for h in set_cookie_headers)

            r_save = client.post(
                "/api/settings/providers",
                json={
                    "LISTENBRAINZ_TOKEN": "lb-test-token-123",
                    "LASTFM_API_KEY": "lfm-test-key-456",
                    "ACOUSTID_API_KEY": "",
                },
                headers={CSRF_HEADER: csrf_tok, "Origin": "http://testserver"},
            )
            assert r_save.status_code == 200
            assert r_save.json()["status"] == "saved"
            assert env_file.exists()
            env_text = env_file.read_text(encoding="utf-8")
            assert "LISTENBRAINZ_TOKEN=lb-test-token-123" in env_text
            assert "LASTFM_API_KEY=lfm-test-key-456" in env_text

            r_pl = client.post(
                "/api/playlists",
                json={"name": "Admin Authenticated Flow"},
                headers={CSRF_HEADER: csrf_tok, "Origin": "http://testserver"},
            )
            assert r_pl.status_code == 200
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()
        for key in ("LISTENBRAINZ_TOKEN", "LASTFM_API_KEY", "ACOUSTID_API_KEY"):
            os.environ.pop(key, None)
        get_settings.cache_clear()


def test_invalid_token_is_rejected_and_leaves_unauthenticated(tmp_path: Path, monkeypatch, admin_token: str):
    """Invalid admin token is rejected with 401 without issuing cookies or granting settings access."""
    env_file = tmp_path / ".env"
    monkeypatch.setattr(Settings, "resolved_env_file", lambda self: env_file)

    with TestClient(fastapi_app) as client:
        r_bad = client.post(
            "/api/auth/session",
            json={"token": f"invalid-{admin_token}"},
            headers={"Origin": "http://testserver"},
        )
        assert r_bad.status_code == 401
        assert ADMIN_SESSION_COOKIE not in r_bad.cookies

        sec = client.get("/api/system/security")
        assert sec.status_code == 200
        assert sec.json()["admin_authenticated"] is False

        r_save = client.post(
            "/api/settings/providers",
            json={"LISTENBRAINZ_TOKEN": "should-fail", "LASTFM_API_KEY": "", "ACOUSTID_API_KEY": ""},
            headers={"Origin": "http://testserver"},
        )
        assert r_save.status_code == 401
        assert not env_file.exists()


def test_session_persists_across_page_reload_simulation_and_logout_clears_it(
    tmp_path: Path, monkeypatch, admin_token: str
):
    """Browser reload keeps HttpOnly session + CSRF working; logout revokes session and blocks replay."""
    env_file = tmp_path / ".env"
    monkeypatch.setattr(Settings, "resolved_env_file", lambda self: env_file)
    db_file = tmp_path / "reload_logout.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    fastapi_app.dependency_overrides[get_session] = lambda: Session(eng)

    try:
        with TestClient(fastapi_app) as login_client:
            r_login = login_client.post(
                "/api/auth/session",
                json={"token": admin_token},
                headers={"Origin": "http://testserver"},
            )
            assert r_login.status_code == 200
            session_cookie = login_client.cookies.get(ADMIN_SESSION_COOKIE)
            csrf_cookie = login_client.cookies.get(CSRF_COOKIE)
            assert session_cookie
            assert csrf_cookie

        # Simulate full page refresh (F5): fresh client carrying only browser cookies, no X-Admin-Token
        with TestClient(fastapi_app) as reloaded_client:
            reloaded_client.cookies.set(ADMIN_SESSION_COOKIE, session_cookie)
            reloaded_client.cookies.set(CSRF_COOKIE, csrf_cookie)

            sec_after_reload = reloaded_client.get("/api/system/security")
            assert sec_after_reload.status_code == 200
            assert sec_after_reload.headers.get("cache-control") == "no-store"
            sec_json = sec_after_reload.json()
            assert sec_json["admin_authenticated"] is True
            assert sec_json["admin_token_ready"] is True
            assert "show-status --reveal" in sec_json["first_access_command"]

            r_save = reloaded_client.post(
                "/api/settings/providers",
                json={"LISTENBRAINZ_TOKEN": "persisted-reload", "LASTFM_API_KEY": "", "ACOUSTID_API_KEY": ""},
                headers={CSRF_HEADER: csrf_cookie, "Origin": "http://testserver"},
            )
            assert r_save.status_code == 200

            r_logout = reloaded_client.post(
                "/api/auth/logout",
                headers={"Origin": "http://testserver"},
            )
            assert r_logout.status_code == 200
            assert r_logout.json() == {"authenticated": False}
            assert reloaded_client.get("/api/system/security").json()["admin_authenticated"] is False

        # Replaying old cookies after logout must fail with 401
        with TestClient(fastapi_app) as replay_client:
            replay_client.cookies.set(ADMIN_SESSION_COOKIE, session_cookie)
            replay_client.cookies.set(CSRF_COOKIE, csrf_cookie)
            assert replay_client.get("/api/system/security").json()["admin_authenticated"] is False
            r_replay = replay_client.post(
                "/api/settings/providers",
                json={"LISTENBRAINZ_TOKEN": "replay-fail", "LASTFM_API_KEY": "", "ACOUSTID_API_KEY": ""},
                headers={CSRF_HEADER: csrf_cookie, "Origin": "http://testserver"},
            )
            assert r_replay.status_code == 401
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()
        os.environ.pop("LISTENBRAINZ_TOKEN", None)
        get_settings.cache_clear()


def test_token_remains_identical_across_restarts_and_different_cwds(tmp_path: Path, monkeypatch):
    """Bootstrap generates token once and keeps the exact same token across restarts and different CWDs."""
    token_file = tmp_path / "isolated" / ".omniplaylist_admin_token"
    other_cwd = tmp_path / "different_cwd"
    other_cwd.mkdir()

    monkeypatch.setenv("ADMIN_TOKEN", "")
    monkeypatch.setenv("ADMIN_TOKEN_FILE", str(token_file))
    get_settings.cache_clear()

    # Relative path anchoring check without writing to workspace root
    rel_settings = Settings(ADMIN_TOKEN="", ADMIN_TOKEN_FILE=Path("./.custom_local_token"))
    assert rel_settings.resolved_admin_token_file() == (PROJECT_ROOT / ".custom_local_token").resolve()
    assert rel_settings.resolved_env_file() == (PROJECT_ROOT / ".env").resolve()

    tok1, created1, kind1, _ = AdminTokenManager(get_settings()).ensure_token()
    assert created1 is True
    assert kind1 == "local_file"
    assert len(tok1) >= 32

    # Simulated restart: clear caches, instantiate fresh manager
    get_settings.cache_clear()
    _REVOKED_SESSIONS.clear()
    tok2, created2, kind2, _ = AdminTokenManager(get_settings()).ensure_token()
    assert created2 is False
    assert kind2 == "local_file"
    assert tok2 == tok1

    # Fresh Python subprocess starting from another CWD reads exact same token
    sub_env = os.environ.copy()
    sub_env["ADMIN_TOKEN"] = ""
    sub_env["ADMIN_TOKEN_FILE"] = str(token_file)
    proc = subprocess.run(
        [sys.executable, "-m", "app.core.auth", "show-status", "--reveal"],
        env=sub_env,
        cwd=str(other_cwd),
        timeout=30,
        capture_output=True,
        text=True,
        check=True,
    )
    assert f"Token: {tok1}" in proc.stdout


def test_existing_credentials_and_env_are_never_overwritten(tmp_path: Path, monkeypatch):
    """Pre-existing token files (including BOM/custom values), env ADMIN_TOKEN, and .env keys are preserved."""
    # 1. Existing local token file with UTF-8 BOM and shorter legacy value must be preserved verbatim
    bom_token_file = tmp_path / ".omni_bom_token"
    bom_token_file.write_bytes("\ufefflegacy-owner-key\n".encode("utf-8"))
    monkeypatch.setenv("ADMIN_TOKEN", "")
    monkeypatch.setenv("ADMIN_TOKEN_FILE", str(bom_token_file))
    get_settings.cache_clear()

    tok_bom, created_bom, kind_bom, _ = AdminTokenManager(get_settings()).ensure_token()
    assert created_bom is False
    assert kind_bom == "local_file"
    assert tok_bom == "legacy-owner-key"
    assert bom_token_file.read_text(encoding="utf-8-sig").strip() == "legacy-owner-key"

    # 2. Existing ADMIN_TOKEN in env takes precedence and never overwrites ADMIN_TOKEN_FILE
    unused_file = tmp_path / ".should_not_exist"
    monkeypatch.setenv("ADMIN_TOKEN", "configured-env-admin-secret")
    monkeypatch.setenv("ADMIN_TOKEN_FILE", str(unused_file))
    get_settings.cache_clear()

    tok_env, created_env, kind_env, _ = AdminTokenManager(get_settings()).ensure_token()
    assert created_env is False
    assert kind_env == "env"
    assert tok_env == "configured-env-admin-secret"
    assert not unused_file.exists()

    # 3. Saving provider settings preserves existing .env entries such as ADMIN_TOKEN and ALLOW_LAN
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# User config\nALLOW_LAN=false\nADMIN_TOKEN=configured-env-admin-secret\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Settings, "resolved_env_file", lambda self: env_file)
    try:
        with TestClient(fastapi_app) as client:
            r_login = client.post(
                "/api/auth/session",
                json={"token": "configured-env-admin-secret"},
                headers={"Origin": "http://testserver"},
            )
            assert r_login.status_code == 200
            csrf_tok = r_login.json()["csrf_token"]
            r_save = client.post(
                "/api/settings/providers",
                json={"LISTENBRAINZ_TOKEN": "new-lb-key", "LASTFM_API_KEY": "", "ACOUSTID_API_KEY": ""},
                headers={CSRF_HEADER: csrf_tok, "Origin": "http://testserver"},
            )
            assert r_save.status_code == 200

        updated_env = env_file.read_text(encoding="utf-8")
        assert "# User config" in updated_env
        assert "ALLOW_LAN=false" in updated_env
        assert "ADMIN_TOKEN=configured-env-admin-secret" in updated_env
        assert "LISTENBRAINZ_TOKEN=new-lb-key" in updated_env
    finally:
        for key in ("LISTENBRAINZ_TOKEN", "LASTFM_API_KEY", "ACOUSTID_API_KEY", "ADMIN_TOKEN"):
            os.environ.pop(key, None)
        get_settings.cache_clear()


def test_no_secret_exposure_in_cli_logs_or_public_endpoints(tmp_path: Path, monkeypatch, caplog, capsys):
    """Token never leaks in bootstrap, show-status (non-reveal), lifespan, logs, or /api/system/security."""
    token_file = tmp_path / ".secret_probe_token"
    monkeypatch.setenv("ADMIN_TOKEN", "")
    monkeypatch.setenv("ADMIN_TOKEN_FILE", str(token_file))
    get_settings.cache_clear()

    sub_env = os.environ.copy()
    sub_env["ADMIN_TOKEN"] = ""
    sub_env["ADMIN_TOKEN_FILE"] = str(token_file)

    # 1. bootstrap creates token silently without printing it (even if --reveal is passed)
    boot_proc = subprocess.run(
        [sys.executable, "-m", "app.core.auth", "bootstrap", "--reveal"],
        env=sub_env,
        cwd=REPO_ROOT,
        timeout=30,
        capture_output=True,
        text=True,
        check=True,
    )
    real_token = token_file.read_text(encoding="utf-8").strip()
    assert len(real_token) >= 32
    assert real_token not in boot_proc.stdout
    assert real_token not in boot_proc.stderr
    assert "created new local token" in boot_proc.stdout

    # 2. show-status without --reveal omits secret and prints reveal command
    status_proc = subprocess.run(
        [sys.executable, "-m", "app.core.auth", "show-status"],
        env=sub_env,
        cwd=REPO_ROOT,
        timeout=30,
        capture_output=True,
        text=True,
        check=True,
    )
    assert real_token not in status_proc.stdout
    assert real_token not in status_proc.stderr
    assert "show-status --reveal" in status_proc.stdout

    # 3. show-status --reveal prints the exact token for local owner access
    reveal_proc = subprocess.run(
        [sys.executable, "-m", "app.core.auth", "show-status", "--reveal"],
        env=sub_env,
        cwd=REPO_ROOT,
        timeout=30,
        capture_output=True,
        text=True,
        check=True,
    )
    assert f"Token: {real_token}" in reveal_proc.stdout

    # 4. Lifespan stdout, logs, and /api/system/security never expose the secret
    caplog.set_level(logging.INFO)
    with TestClient(fastapi_app) as client:
        sec_resp = client.get("/api/system/security")
        assert sec_resp.status_code == 200
        assert real_token not in sec_resp.text

    captured = capsys.readouterr()
    assert real_token not in captured.out
    assert real_token not in captured.err
    assert real_token not in caplog.text
