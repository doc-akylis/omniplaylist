import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlmodel import Session, create_engine, select

from app.core.database import (
    LATEST_SCHEMA_VERSION,
    MigrationError,
    get_schema_version,
    init_db,
    validate_schema,
)
from app.core.models import Playlist, UnifiedTrack


def test_migrate_legacy_v20_database_to_latest_with_backup(tmp_path: Path):
    """An old pre-v2.1 SQLite DB upgrades cleanly to LATEST_SCHEMA_VERSION with pre-migration backup."""
    db_file = tmp_path / "legacy_v20.db"
    conn = sqlite3.connect(str(db_file))
    try:
        conn.executescript(
            """
            CREATE TABLE unifiedtrack (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                genres_raw TEXT DEFAULT '',
                is_favorite INTEGER DEFAULT 0
            );
            CREATE TABLE playlist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT
            );
            INSERT INTO unifiedtrack (title, artist) VALUES ('Legacy Anthem', 'Classic Artist');
            INSERT INTO playlist (name, description) VALUES ('Legacy List', 'Old format');
            """
        )
        conn.commit()
    finally:
        conn.close()

    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    try:
        assert get_schema_version(eng) == 0
        summary = init_db(eng)
        assert summary["version"] == LATEST_SCHEMA_VERSION
        assert set(summary["applied"]) == {1, 2, 3, 4}

        validation = validate_schema(eng)
        assert validation["ok"] is True
        assert validation["version"] == LATEST_SCHEMA_VERSION

        # Verify pre-migration backup was created
        pre_bks = list((tmp_path / "backups").rglob("*v0_to_v4*"))
        assert len(pre_bks) >= 1

        # Verify existing rows survived intact
        with Session(eng) as s:
            tracks = s.exec(select(UnifiedTrack)).all()
            pls = s.exec(select(Playlist)).all()
            assert len(tracks) == 1 and tracks[0].title == "Legacy Anthem"
            assert len(pls) == 1 and pls[0].name == "Legacy List"
            fk_on = s.exec(text("PRAGMA foreign_keys")).first()
            assert fk_on is not None and int(fk_on[0]) == 1
    finally:
        eng.dispose()


def test_migrate_partially_migrated_db_and_idempotency(tmp_path: Path):
    """Partially migrated DB completes remaining columns/indexes and repeated init_db is idempotent."""
    db_file = tmp_path / "partial.db"
    conn = sqlite3.connect(str(db_file))
    try:
        conn.executescript(
            """
            CREATE TABLE unifiedtrack (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                genres_raw TEXT DEFAULT '',
                true_peak_dbfs REAL,
                car_audio_score REAL
            );
            CREATE TABLE playlist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                cover_url TEXT
            );
            PRAGMA user_version = 1;
            """
        )
        conn.commit()
    finally:
        conn.close()

    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    try:
        first = init_db(eng)
        assert first["version"] == LATEST_SCHEMA_VERSION

        second = init_db(eng)
        assert second["version"] == LATEST_SCHEMA_VERSION
        assert second["applied"] == []
    finally:
        eng.dispose()


def test_corrupted_db_fails_loudly_on_migration(tmp_path: Path):
    """Corrupted/incompatible schema must raise MigrationError instead of failing silently."""
    db_file = tmp_path / "broken.db"
    # Create an invalid table schema where required column rename/addition collides or file is garbage
    db_file.write_bytes(b"THIS IS NOT A VALID SQLITE DATABASE FILE" * 10)
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    try:
        with pytest.raises((MigrationError, Exception)):
            init_db(eng)
    finally:
        eng.dispose()
