from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from app import APP_VERSION
from app.core.database import get_session
from app.core.models import DownloadJob
from main import fastapi_app


def test_security_status_sources_retry_and_query_contracts(tmp_path: Path, admin_headers: dict[str, str]):
    db_file = tmp_path / "contracts.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    fastapi_app.dependency_overrides[get_session] = lambda: Session(eng)

    try:
        with Session(eng) as s:
            j_awaiting = DownloadJob(
                provider="qobuz",
                source_label="Commercial",
                requires_approval=True,
                approved_by_user=False,
                status="AWAITING_APPROVAL",
            )
            j_done = DownloadJob(provider="archive", source_label="Done", status="COMPLETED")
            s.add_all([j_awaiting, j_done])
            s.commit()
            s.refresh(j_awaiting)
            s.refresh(j_done)

        with TestClient(fastapi_app) as client:
            # 1. /api/system/security contract
            sec = client.get("/api/system/security")
            assert sec.status_code == 200
            sec_data = sec.json()
            assert sec_data["version"] == APP_VERSION
            assert sec_data["bind_host"] == "127.0.0.1"
            assert sec_data["exposure_mode"] == "LOCAL_ONLY"
            assert (
                "token" not in str(sec_data.get("recovery_command", "")).lower()
                or "rotate-token" in sec_data["recovery_command"]
            )

            # 2. /api/sources uses aligned field name last_health_check_at & 404 on unknown provider
            r_src = client.get("/api/sources")
            assert r_src.status_code == 200
            first_prov = r_src.json()["providers"][0]
            assert "last_health_check_at" in first_prov
            assert "last_health_checked_at" not in first_prov

            assert (
                client.patch(
                    "/api/sources/unknown_provider_xyz",
                    json={"enabled": False},
                    headers=admin_headers,
                ).status_code
                == 404
            )
            assert (
                client.post(
                    "/api/sources/unknown_provider_xyz/health-check",
                    headers=admin_headers,
                ).status_code
                == 404
            )

            # 3. Retry blocked on AWAITING_APPROVAL and COMPLETED jobs (409)
            assert client.post(f"/api/downloads/jobs/{j_awaiting.id}/retry", headers=admin_headers).status_code == 409
            assert client.post(f"/api/downloads/jobs/{j_done.id}/retry", headers=admin_headers).status_code == 409

            # 4. Query bounds validation
            assert client.get("/api/tracks?offset=-1").status_code == 422
            assert client.get("/api/tracks?limit=50000").status_code == 422
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()
