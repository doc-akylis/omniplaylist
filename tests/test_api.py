from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine

from app.core.database import get_session, init_db
from main import fastapi_app


@pytest.fixture(name="client")
def isolated_api_client(tmp_path: Path):
    """Provide isolated TestClient with an initialized temporary SQLite DB."""
    db_file = tmp_path / "test_api.db"
    test_engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    init_db(test_engine)

    def _override_get_session():
        with Session(test_engine) as session:
            yield session

    fastapi_app.dependency_overrides[get_session] = _override_get_session
    try:
        with TestClient(fastapi_app) as test_client:
            yield test_client
    finally:
        fastapi_app.dependency_overrides.clear()
        test_engine.dispose()


def test_api_tracks_endpoint(client: TestClient):
    response = client.get("/api/tracks")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_api_playlists_endpoint(client: TestClient):
    response = client.get("/api/playlists")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_api_playlist_details_404(client: TestClient):
    response = client.get("/api/playlists/999999")
    assert response.status_code == 404


def test_all_ui_pages_render_successfully(client: TestClient):
    pages = [
        "/",
        "/library",
        "/search",
        "/smart-dj",
        "/dj-mode",
        "/discovery",
        "/download-studio",
        "/audio-inspector",
        "/genres",
        "/playlist-health",
        "/metadata-editor",
        "/smart-sync",
        "/export",
        "/stats",
        "/backup",
        "/settings",
    ]
    for page in pages:
        res = client.get(page)
        assert res.status_code == 200, f"Page {page} returned status {res.status_code}"
