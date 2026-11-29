import sqlite3
from pathlib import Path

from sqlmodel import Session, create_engine, select

from app.core.database import LATEST_SCHEMA_VERSION, init_db, migrate_db
from app.core.models import Playlist, UnifiedTrack


def _seed_legacy_v20_database(db_path: Path) -> None:
    """Create a minimal authentic v2.0 SQLite database when no local DB file exists (e.g., clean CI checkout)."""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE unifiedtrack (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                album TEXT,
                duration_ms INTEGER,
                isrc TEXT
            );
            CREATE TABLE playlist (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT
            );
            CREATE TABLE playlisttracklink (
                playlist_id INTEGER NOT NULL,
                track_id INTEGER NOT NULL,
                position INTEGER DEFAULT 0,
                PRIMARY KEY (playlist_id, track_id)
            );
            INSERT INTO unifiedtrack (id, title, artist, album, duration_ms, isrc)
            VALUES (1, 'Legacy Seed Track', 'Seed Artist', 'Seed Album', 215000, 'USSEED2000001');
            INSERT INTO playlist (id, name, description)
            VALUES (1, 'Legacy Seed Playlist', 'v2.0 compatibility fixture');
            INSERT INTO playlisttracklink (playlist_id, track_id, position)
            VALUES (1, 1, 0);
            """
        )
        conn.commit()
    finally:
        conn.close()


def test_idempotent_migration_on_v20_db_copy(tmp_path: Path):
    """Test idempotent v2.1+ migrations on a fully isolated seeded v2.0 database."""
    copy_db = tmp_path / "omniplaylist_v20_copy.db"
    _seed_legacy_v20_database(copy_db)

    conn_before = sqlite3.connect(copy_db)
    tracks_before = conn_before.execute("SELECT id, title, artist FROM unifiedtrack ORDER BY id").fetchall()
    playlists_before = conn_before.execute("SELECT id, name FROM playlist ORDER BY id").fetchall()
    links_before = conn_before.execute(
        "SELECT playlist_id, track_id, position FROM playlisttracklink ORDER BY playlist_id, position"
    ).fetchall()
    conn_before.close()

    test_engine = create_engine(f"sqlite:///{copy_db}", connect_args={"check_same_thread": False})
    try:
        # Run twice to prove strict idempotency
        init_db(test_engine)
        migrate_db(test_engine)

        with Session(test_engine) as session:
            tracks_after = session.exec(select(UnifiedTrack).order_by(UnifiedTrack.id)).all()
            playlists_after = session.exec(select(Playlist).order_by(Playlist.id)).all()
            assert [(t.id, t.title, t.artist) for t in tracks_after] == tracks_before
            assert [(p.id, p.name) for p in playlists_after] == playlists_before

        conn_after = sqlite3.connect(copy_db)
        tables = {r[0] for r in conn_after.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        links_after = conn_after.execute(
            "SELECT playlist_id, track_id, position FROM playlisttracklink ORDER BY playlist_id, position"
        ).fetchall()
        track_cols = {r[1] for r in conn_after.execute("PRAGMA table_info(unifiedtrack)").fetchall()}
        conn_after.close()

        assert {"audioprovenance", "audioprocessinghistory", "downloadjob", "revokedsession"}.issubset(tables)
        assert links_after == links_before
        assert {
            "is_preview",
            "source_classification",
            "spectral_cutoff_hz",
            "upscale_status",
            "upscale_confidence",
            "is_fake_upscale",
            "sub_bass_energy",
            "mid_bass_energy",
            "car_audio_score",
            "car_audio_ready",
        }.issubset(track_cols)
    finally:
        test_engine.dispose()


def test_idempotent_migration_on_active_wal_v20_database(tmp_path: Path):
    """Verify migrations preserve committed WAL frames via sqlite3.backup() and direct WAL migration."""
    live_wal_db = tmp_path / "legacy_active_wal.db"
    _seed_legacy_v20_database(live_wal_db)

    writer = sqlite3.connect(str(live_wal_db), timeout=15.0)
    try:
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute(
            "INSERT INTO unifiedtrack (id, title, artist, album, duration_ms, isrc) "
            "VALUES (2, 'Uncheckpointed WAL Track', 'WAL Artist', 'WAL Album', 198000, 'USWAL2000002')"
        )
        writer.commit()

        # Keep an active WAL read transaction open so -wal stays uncheckpointed across direct migration
        reader = sqlite3.connect(str(live_wal_db), timeout=15.0)
        try:
            reader.execute("BEGIN")
            assert reader.execute("SELECT COUNT(*) FROM unifiedtrack").fetchone()[0] == 2
            assert Path(f"{live_wal_db}-wal").exists()

            # 1. Snapshot consistent online backup while WAL is active (unlike naive file copy)
            snap_db = tmp_path / "wal_snapshot_migrated.db"
            dst = sqlite3.connect(str(snap_db), timeout=15.0)
            try:
                writer.backup(dst, pages=100, sleep=0.01)
                dst.commit()
            finally:
                dst.close()

            snap_eng = create_engine(f"sqlite:///{snap_db}", connect_args={"check_same_thread": False})
            try:
                res1 = init_db(snap_eng)
                res2 = migrate_db(snap_eng)
                assert res1["version"] == LATEST_SCHEMA_VERSION
                assert res2["applied"] == []
                with Session(snap_eng) as s:
                    titles = [t.title for t in s.exec(select(UnifiedTrack).order_by(UnifiedTrack.id)).all()]
                    assert titles == ["Legacy Seed Track", "Uncheckpointed WAL Track"]
            finally:
                snap_eng.dispose()
        finally:
            writer.close()

        # 2. Direct in-place migration while reader still pins active -wal frames on disk
        assert Path(f"{live_wal_db}-wal").exists()
        live_eng = create_engine(f"sqlite:///{live_wal_db}", connect_args={"check_same_thread": False})
        try:
            init_res = init_db(live_eng)
            assert init_res["version"] == LATEST_SCHEMA_VERSION
            again_res = init_db(live_eng)
            assert again_res["applied"] == []
            with live_eng.connect() as conn:
                chk = conn.exec_driver_sql("PRAGMA integrity_check").fetchone()
                assert chk is not None and str(chk[0]).lower() == "ok"
                tables = {
                    r[0] for r in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                assert "revokedsession" in tables
            with Session(live_eng) as s:
                titles = [t.title for t in s.exec(select(UnifiedTrack).order_by(UnifiedTrack.id)).all()]
                assert titles == ["Legacy Seed Track", "Uncheckpointed WAL Track"]
        finally:
            live_eng.dispose()
    finally:
        reader.close()
