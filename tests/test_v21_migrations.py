import shutil
import sqlite3
from pathlib import Path

from sqlmodel import Session, create_engine, select

from app.core.database import init_db, migrate_db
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
    """Test idempotent v2.1+ migrations on a copy of local omniplaylist.db or a seeded v2.0 DB in CI."""
    prod_db = Path(__file__).resolve().parents[1] / "omniplaylist.db"
    copy_db = tmp_path / "omniplaylist_v20_copy.db"
    if prod_db.exists():
        shutil.copy2(prod_db, copy_db)
    else:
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

        assert {"audioprovenance", "audioprocessinghistory", "downloadjob"}.issubset(tables)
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
