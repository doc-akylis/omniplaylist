import sqlite3
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

from app.core.database import get_session
from app.core.models import UnifiedTrack
from app.engines.backup_engine import BackupEngine
from main import fastapi_app


def test_backup_excludes_secrets_and_rejects_tampered_secret_zip(tmp_path: Path):
    """Default backup must include ONLY DB + manifest and reject secret/traversal entries."""
    db_file = tmp_path / "library.db"
    eng = create_engine(f"sqlite:///{db_file}")
    SQLModel.metadata.create_all(eng)
    try:
        (tmp_path / ".env").write_text("SPOTIFY_CLIENT_SECRET=supersecret\n", encoding="utf-8")
        (tmp_path / ".omniplaylist_admin_token").write_text("admin-secret-token\n", encoding="utf-8")
        (tmp_path / "amazon_cookies.json").write_text('{"cookie":"secret"}', encoding="utf-8")

        backup_dir = tmp_path / "backups"
        bk = BackupEngine(backup_dir=backup_dir, db_path=db_file)
        with Session(eng) as session:
            session.add(UnifiedTrack(title="Backup Song", artist="Tester"))
            session.commit()
            rec = bk.create_backup(session, label="sec")

        with zipfile.ZipFile(rec.file_path, "r") as zf:
            names = set(zf.namelist())
            assert names == {"omniplaylist.db", "manifest.json"}
            manifest_raw = zf.read("manifest.json").decode("utf-8")
            assert "supersecret" not in manifest_raw
            assert "admin-secret-token" not in manifest_raw

        ok, _ = bk.verify_backup_integrity(Path(rec.file_path), expected_sha256=rec.checksum_sha256)
        assert ok is True

        # Craft malicious ZIP containing .env
        bad_secret_zip = tmp_path / "bad_secret.zip"
        with zipfile.ZipFile(bad_secret_zip, "w") as zf:
            zf.writestr("omniplaylist.db", b"SQLite format 3\x00")
            zf.writestr(".env", "SECRET=leaked")
        ok_bad, msg_bad = bk.verify_backup_integrity(bad_secret_zip)
        assert ok_bad is False
        assert "proibido" in msg_bad.lower() or "sensível" in msg_bad.lower()

        # Craft ZIP with path traversal
        slip_zip = tmp_path / "zip_slip.zip"
        with zipfile.ZipFile(slip_zip, "w") as zf:
            zf.writestr("../escape.txt", "evil")
        ok_slip, msg_slip = bk.verify_backup_integrity(slip_zip)
        assert ok_slip is False
        assert "traversal" in msg_slip.lower()
    finally:
        eng.dispose()


def test_backup_snapshot_works_with_busy_wal_db_and_detects_corruption(tmp_path: Path):
    """Online SQLite backup succeeds while another writer holds a WAL connection and catches tampering."""
    db_file = tmp_path / "busy.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    bk = BackupEngine(backup_dir=tmp_path / "backups", db_path=db_file)

    with Session(eng) as session:
        session.add(UnifiedTrack(title="Seed Track", artist="Artist"))
        session.commit()

    writer = sqlite3.connect(str(db_file), timeout=5.0)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE unifiedtrack SET title = 'Live WAL Track' WHERE id = 1")

        # Online SQLite snapshot succeeds cleanly even while another writer holds an uncommitted WAL transaction
        snap_copy = tmp_path / "online_wal_snap.db"
        bk._sqlite_online_snapshot(db_file, snap_copy)
        ok_snap, _ = bk._check_sqlite_integrity(snap_copy, check_core_tables=True)
        assert ok_snap is True
        writer.commit()

        with Session(eng) as session:
            rec = bk.create_backup(session, label="wal")

        ok, _ = bk.verify_backup_integrity(Path(rec.file_path), expected_sha256=rec.checksum_sha256)
        assert ok is True

        # Tamper ZIP checksum expectation -> must reject
        ok_wrong_sha, _ = bk.verify_backup_integrity(Path(rec.file_path), expected_sha256="0" * 64)
        assert ok_wrong_sha is False

        # Corrupt ZIP file -> must reject
        corrupt_zip = tmp_path / "corrupt.zip"
        corrupt_zip.write_bytes(b"NOT A VALID ZIP")
        ok_corrupt, _ = bk.verify_backup_integrity(corrupt_zip)
        assert ok_corrupt is False
    finally:
        writer.close()
        eng.dispose()


def test_atomic_restore_creates_pre_restore_snapshot_and_rolls_back_on_failure(tmp_path: Path, monkeypatch):
    """Restore restores earlier DB state with safety snapshot, and rolls back if replacement fails."""
    db_file = tmp_path / "restore.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    backup_dir = tmp_path / "backups"
    bk = BackupEngine(backup_dir=backup_dir, db_path=db_file)

    try:
        with Session(eng) as s:
            s.add(UnifiedTrack(title="Original State", artist="A1"))
            s.commit()
            snap = bk.create_backup(s, label="v1")

        # Mutate DB after snapshot
        with Session(eng) as s:
            s.add(UnifiedTrack(title="Post Backup Track", artist="A2"))
            s.commit()
            assert len(s.exec(select(UnifiedTrack)).all()) == 2

        # Restore snapshot -> back to 1 track + pre-restore safety snapshot created
        ok_res, _ = bk.restore_backup(Path(snap.file_path), target_engine=eng, expected_sha256=snap.checksum_sha256)
        assert ok_res is True
        pre_restore_files = list(backup_dir.glob("*pre_restore*"))
        assert len(pre_restore_files) >= 1

        with Session(eng) as s:
            rows = s.exec(select(UnifiedTrack)).all()
            assert len(rows) == 1
            assert rows[0].title == "Original State"

        # Simulate failure during os.replace -> automatic rollback keeps DB intact
        import app.engines.backup_engine as bk_mod

        def broken_replace(src, dst):
            raise OSError("Simulated disk replace failure")

        monkeypatch.setattr(bk_mod.os, "replace", broken_replace)
        ok_fail, msg_fail = bk.restore_backup(Path(snap.file_path), target_engine=eng)
        assert ok_fail is False
        assert "falhou" in msg_fail.lower() or "rollback" in msg_fail.lower()
        with Session(eng) as s:
            assert len(s.exec(select(UnifiedTrack)).all()) == 1
    finally:
        eng.dispose()


def test_admin_backup_endpoints_require_auth_and_work_with_token(tmp_path: Path, monkeypatch, admin_headers):
    db_file = tmp_path / "api_bk.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    bk = BackupEngine(backup_dir=tmp_path / "backups", db_path=db_file)

    import app.api.routes as api_routes

    monkeypatch.setattr(api_routes, "backup_engine", bk)
    monkeypatch.setattr(api_routes, "engine", eng)

    def _yield_session():
        with Session(eng) as s:
            yield s

    fastapi_app.dependency_overrides[get_session] = _yield_session

    try:
        with Session(eng) as s:
            s.add(UnifiedTrack(title="API Track", artist="API Artist"))
            s.commit()

        with TestClient(fastapi_app) as client:
            assert client.get("/api/admin/backups").status_code == 401
            assert client.post("/api/admin/backups").status_code == 401

            r_create = client.post("/api/admin/backups?label=apitest", headers=admin_headers)
            assert r_create.status_code == 200
            bk_id = r_create.json()["backup"]["id"]

            r_list = client.get("/api/admin/backups", headers=admin_headers)
            assert r_list.status_code == 200 and r_list.json()["total"] == 1

            r_verify = client.post(f"/api/admin/backups/{bk_id}/verify", headers=admin_headers)
            assert r_verify.status_code == 200 and r_verify.json()["ok"] is True

            r_restore = client.post(f"/api/admin/backups/{bk_id}/restore", headers=admin_headers)
            assert r_restore.status_code == 200 and r_restore.json()["restored"] is True
    finally:
        fastapi_app.dependency_overrides.clear()
        eng.dispose()
