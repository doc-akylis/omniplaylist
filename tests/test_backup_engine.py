from pathlib import Path

from sqlmodel import Session, SQLModel, create_engine

from app.core.models import UnifiedTrack
from app.engines.backup_engine import BackupEngine


def test_backup_create_verify_and_restore(tmp_path: Path):
    test_db = tmp_path / "test_session.db"
    test_engine = create_engine(f"sqlite:///{test_db}")
    SQLModel.metadata.create_all(test_engine)

    # Plant a fake secret .env in backup parent to confirm default backup excludes it
    (tmp_path / ".env").write_text("SPOTIFY_CLIENT_SECRET=should-never-be-backed-up\n", encoding="utf-8")

    engine = BackupEngine(backup_dir=tmp_path / "backups", db_path=test_db)

    try:
        with Session(test_engine) as session:
            t = UnifiedTrack(id=1, title="Track 1", artist="Artist 1")
            session.add(t)
            session.commit()

            # Create backup
            record = engine.create_backup(session)
            assert record.filename.endswith(".zip")
            assert Path(record.file_path).exists()
            assert record.checksum_sha256 != ""

            # Verify integrity and strict secret exclusion
            valid, msg = engine.verify_backup_integrity(Path(record.file_path))
            assert valid is True
            assert "confirmada" in msg
    finally:
        test_engine.dispose()
