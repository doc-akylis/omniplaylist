"""Database engine configuration, SQLite PRAGMAs, versioned migrations, and schema validation."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import Callable, Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings

logger = logging.getLogger("omniplaylist.database")

LATEST_SCHEMA_VERSION = 5


class MigrationError(RuntimeError):
    """Raised when a critical database migration or post-migration validation fails."""


def configure_sqlite_engine(target_engine: Any) -> None:
    """Attach SQLite PRAGMA listener enforcing foreign keys, busy_timeout, and WAL mode."""
    if target_engine.dialect.name != "sqlite":
        return

    if getattr(target_engine, "_omni_sqlite_configured", False):
        return

    db_url = str(target_engine.url)
    is_memory = ":memory:" in db_url or "mode=memory" in db_url

    @event.listens_for(target_engine, "connect")
    def _on_sqlite_connect(dbapi_conn: Any, _connection_record: Any) -> None:
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute("PRAGMA busy_timeout = 15000")
            if not is_memory:
                cursor.execute("PRAGMA journal_mode = WAL")
                cursor.execute("PRAGMA synchronous = NORMAL")
        finally:
            cursor.close()

    target_engine._omni_sqlite_configured = True
    # Recycle any pre-existing unconfigured pooled connections so PRAGMAs apply immediately
    target_engine.dispose()


settings = get_settings()
connect_args = {"check_same_thread": False, "timeout": 15.0} if "sqlite" in settings.DATABASE_URL else {}
engine = create_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    connect_args=connect_args,
)
configure_sqlite_engine(engine)


def _sqlite_db_path_from_engine(eng: Any) -> Path | None:
    if eng.dialect.name != "sqlite":
        return None
    db_name = getattr(eng.url, "database", None)
    if not db_name or db_name == ":memory:":
        return None
    return Path(db_name).resolve()


def _create_pre_migration_backup(db_path: Path, current_version: int) -> Path | None:
    """Create consistent pre-migration backup when upgrading a non-empty existing SQLite file."""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    backup_dir = (db_path.parent / "backups" / "pre_migration").resolve()
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    bkp_path = backup_dir / f"{db_path.stem}_v{current_version}_to_v{LATEST_SCHEMA_VERSION}_{ts}.db"
    src = sqlite3.connect(str(db_path), timeout=15.0)
    dst: sqlite3.Connection | None = None
    try:
        dst = sqlite3.connect(str(bkp_path), timeout=15.0)
        src.backup(dst, pages=100, sleep=0.01)
        dst.commit()
    finally:
        if dst is not None:
            dst.close()
        src.close()
    logger.info("Pre-migration SQLite backup created at %s", bkp_path)
    return bkp_path


def _add_missing_columns(conn: Any, table_name: str, columns: dict[str, str]) -> list[str]:
    """Safely inspect PRAGMA table_info and append missing columns to an existing SQLite table."""
    cursor = conn.exec_driver_sql(f"PRAGMA table_info({table_name})")
    existing_cols = {row[1] for row in cursor.fetchall()}
    if not existing_cols:
        return []
    added: list[str] = []
    for col_name, col_type in columns.items():
        if col_name not in existing_cols:
            conn.exec_driver_sql(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}")
            added.append(f"{table_name}.{col_name}")
    return added


def _ensure_migrations_table(conn: Any) -> None:
    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            checksum TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )


def _migration_v1(conn: Any) -> list[str]:
    return _add_missing_columns(
        conn,
        "unifiedtrack",
        {
            "isrc": "TEXT",
            "album": "TEXT",
            "duration_ms": "INTEGER",
            "genres_raw": "TEXT DEFAULT ''",
            "cover_url": "TEXT",
            "spotify_id": "TEXT",
            "ytmusic_id": "TEXT",
            "amazon_id": "TEXT",
            "deezer_id": "TEXT",
            "bpm": "REAL",
            "key": "TEXT",
            "replay_gain": "REAL",
            "lyrics_synced": "TEXT",
            "lyrics_plain": "TEXT",
            "preview_url": "TEXT",
            "hd_cover_url": "TEXT",
            "release_year": "INTEGER",
            "local_path": "TEXT",
            "created_at": "TIMESTAMP",
            "updated_at": "TIMESTAMP",
            "codec": "TEXT",
            "bitrate_kbps": "INTEGER",
            "sample_rate_hz": "INTEGER",
            "bit_depth": "INTEGER",
            "channels": "INTEGER",
            "file_size_bytes": "INTEGER",
            "integrated_lufs": "REAL",
            "is_corrupted": "BOOLEAN DEFAULT 0",
            "quality_warning": "TEXT",
            "track_number": "INTEGER",
            "play_count": "INTEGER DEFAULT 0",
            "last_played_at": "TIMESTAMP",
            "energy": "REAL",
            "true_peak_dbfs": "REAL",
            "dynamic_range_db": "REAL",
            "crest_factor_db": "REAL",
            "silence_start_ms": "INTEGER",
            "silence_end_ms": "INTEGER",
            "loudness_range_lu": "REAL",
            "momentary_lufs": "REAL",
            "short_term_lufs": "REAL",
            "clipping_count": "INTEGER",
            "analysis_version": "INTEGER DEFAULT 1",
            "analyzed_at": "TIMESTAMP",
            "camelot_code": "TEXT",
            "bpm_stability": "REAL",
            "danceability": "REAL",
            "beatgrid_json": "TEXT",
            "sections_json": "TEXT",
            "musical_analysis_confidence": "REAL",
            "musical_analyzed_at": "TIMESTAMP",
            "musicbrainz_recording_id": "TEXT",
            "acoustid_id": "TEXT",
            "lastfm_tags": "TEXT",
            "metadata_enriched_at": "TIMESTAMP",
        },
    )


def _migration_v2(conn: Any) -> list[str]:
    added: list[str] = []
    added.extend(
        _add_missing_columns(
            conn,
            "unifiedtrack",
            {
                "is_preview": "BOOLEAN DEFAULT 0",
                "source_classification": "TEXT",
                "spectral_cutoff_hz": "REAL",
                "upscale_status": "TEXT",
                "upscale_confidence": "REAL",
                "is_fake_upscale": "BOOLEAN DEFAULT 0",
                "sub_bass_energy": "REAL",
                "mid_bass_energy": "REAL",
                "midrange_energy": "REAL",
                "high_freq_energy": "REAL",
                "car_audio_score": "REAL",
                "car_audio_status": "TEXT",
                "car_audio_ready": "BOOLEAN DEFAULT 0",
                "quality_intelligence_json": "TEXT",
                "quality_analyzed_at": "TIMESTAMP",
            },
        )
    )
    added.extend(
        _add_missing_columns(
            conn,
            "playlist",
            {
                "description": "TEXT",
                "cover_url": "TEXT",
                "original_order_json": "TEXT",
                "source_provider": "TEXT",
                "external_id": "TEXT",
                "created_at": "TIMESTAMP",
                "updated_at": "TIMESTAMP",
            },
        )
    )
    added.extend(_add_missing_columns(conn, "playlisttracklink", {"added_at": "TIMESTAMP"}))
    return added


def _migration_v3(conn: Any) -> list[str]:
    added: list[str] = []
    added.extend(
        _add_missing_columns(
            conn,
            "audioprovenance",
            {
                "source_item_id": "TEXT",
                "file_sha256": "TEXT",
                "license_info": "TEXT",
                "declared_metadata_json": "TEXT",
                "extracted_metadata_json": "TEXT",
                "inferences_json": "TEXT",
                "verification_status": "TEXT DEFAULT 'UNVERIFIED'",
                "authorization_status": "TEXT",
                "verified_at": "TIMESTAMP",
                "decision_history_json": "TEXT",
                "acquisition_method": "TEXT",
            },
        )
    )
    added.extend(
        _add_missing_columns(
            conn,
            "downloadjob",
            {
                "source_item_id": "TEXT",
                "acquisition_mode": "TEXT DEFAULT 'AUTO_BEST_SOURCE'",
                "requires_approval": "BOOLEAN DEFAULT 0",
                "approved_by_user": "BOOLEAN DEFAULT 0",
                "approval_fingerprint": "TEXT",
                "approved_at": "TIMESTAMP",
                "approved_conditions_json": "TEXT",
                "estimated_cost_label": "TEXT",
                "license_info": "TEXT",
                "file_sha256": "TEXT",
            },
        )
    )
    return added


def _migration_v4(conn: Any) -> list[str]:
    index_stmts = [
        ("idx_playlisttracklink_track", "playlisttracklink", "track_id"),
        ("idx_playlisttracklink_pos", "playlisttracklink", "playlist_id, position"),
        ("idx_userhistory_track", "userhistory", "track_id"),
        ("idx_prochist_track_created", "audioprocessinghistory", "track_id, created_at"),
        ("idx_downloadjob_status_created", "downloadjob", "status, created_at"),
        ("idx_acqrec_status_created", "acquisitionrecord", "status, created_at"),
        ("idx_searchsess_query_exp", "musicsearchsession", "query, expires_at"),
    ]
    existing_tables = {
        row[0] for row in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    created: list[str] = []
    for idx_name, tbl_name, cols in index_stmts:
        if tbl_name in existing_tables:
            conn.exec_driver_sql(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl_name} ({cols})")
            created.append(idx_name)
    return created


def _migration_v5(conn: Any) -> list[str]:
    existing_tables = {
        row[0] for row in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    existing_indexes = {
        row[0] for row in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
    }
    created: list[str] = []
    if "revokedsession" not in existing_tables:
        conn.exec_driver_sql(
            """
            CREATE TABLE IF NOT EXISTS revokedsession (
                token_digest TEXT PRIMARY KEY,
                expires_at INTEGER NOT NULL,
                revoked_at INTEGER NOT NULL
            )
            """
        )
        created.append("revokedsession")
    if "ix_revokedsession_expires_at" not in existing_indexes:
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_revokedsession_expires_at ON revokedsession (expires_at)")
        created.append("ix_revokedsession_expires_at")
    return created


MIGRATIONS: list[tuple[int, str, Callable[[Any], list[str]]]] = [
    (1, "v1_technical_and_musical_columns", _migration_v1),
    (2, "v2_quality_intelligence_and_playlists", _migration_v2),
    (3, "v3_provenance_and_approval_binding", _migration_v3),
    (4, "v4_indexes_and_integrity", _migration_v4),
    (5, "v5_persistent_session_revocations", _migration_v5),
]

REQUIRED_SCHEMA_COLUMNS: dict[str, set[str]] = {
    "unifiedtrack": {
        "id",
        "title",
        "artist",
        "true_peak_dbfs",
        "car_audio_score",
        "upscale_status",
        "quality_analyzed_at",
    },
    "playlist": {"id", "name", "cover_url", "original_order_json"},
    "playlisttracklink": {"playlist_id", "track_id", "position", "added_at"},
    "audioprovenance": {
        "id",
        "track_id",
        "file_sha256",
        "verification_status",
        "authorization_status",
    },
    "downloadjob": {
        "id",
        "status",
        "requires_approval",
        "approved_by_user",
        "approval_fingerprint",
    },
    "revokedsession": {"token_digest", "expires_at", "revoked_at"},
}


def get_schema_version(target_engine: Any | None = None) -> int:
    """Return current SQLite schema version from schema_migrations or PRAGMA user_version."""
    eng = target_engine or engine
    if eng.dialect.name != "sqlite":
        return LATEST_SCHEMA_VERSION
    with eng.connect() as conn:
        tables = {
            row[0] for row in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "schema_migrations" in tables:
            row = conn.exec_driver_sql("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
            if row and int(row[0]) > 0:
                return int(row[0])
        uv = conn.exec_driver_sql("PRAGMA user_version").fetchone()
        return int(uv[0]) if uv else 0


def validate_schema(target_engine: Any | None = None) -> dict[str, Any]:
    """Verify post-migration SQLite integrity, required tables/columns, and foreign-key status."""
    eng = target_engine or engine
    if eng.dialect.name != "sqlite":
        return {"ok": True, "version": LATEST_SCHEMA_VERSION}

    with eng.connect() as conn:
        integrity = conn.exec_driver_sql("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).lower() != "ok":
            raise MigrationError(f"SQLite integrity_check falhou após migração: {integrity}")

        existing_tables = {
            row[0] for row in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        for table_name, req_cols in REQUIRED_SCHEMA_COLUMNS.items():
            if table_name not in existing_tables:
                raise MigrationError(f"Tabela obrigatória ausente após migração: '{table_name}'")
            present = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table_name})").fetchall()}
            missing = req_cols - present
            if missing:
                raise MigrationError(
                    f"Colunas obrigatórias ausentes em '{table_name}' após migração: {sorted(missing)}"
                )

        fk_violations = conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
        if fk_violations:
            logger.warning(
                "Detected %d legacy foreign_key_check row(s); keeping data intact for manual review.",
                len(fk_violations),
            )

    return {
        "ok": True,
        "version": get_schema_version(eng),
        "fk_violations": len(fk_violations),
    }


def migrate_db(target_engine: Any | None = None) -> dict[str, Any]:
    """Run versioned, idempotent, fail-loud SQLite schema migrations with pre-migration backup."""
    eng = target_engine or engine
    configure_sqlite_engine(eng)
    if eng.dialect.name != "sqlite":
        return {"version": LATEST_SCHEMA_VERSION, "applied": []}

    current_ver = get_schema_version(eng)
    db_path = _sqlite_db_path_from_engine(eng)
    if db_path is not None and current_ver < LATEST_SCHEMA_VERSION:
        _create_pre_migration_backup(db_path, current_ver)

    applied_versions: list[int] = []
    with eng.connect() as conn:
        try:
            _ensure_migrations_table(conn)
            recorded = {int(r[0]) for r in conn.exec_driver_sql("SELECT version FROM schema_migrations").fetchall()}

            for version, name, fn in MIGRATIONS:
                changes = fn(conn)
                if version not in recorded or changes:
                    checksum = hashlib.sha256(f"{version}:{name}:{sorted(changes)}".encode()).hexdigest()[:16]
                    now_iso = datetime.now(UTC).isoformat()
                    conn.exec_driver_sql(
                        "INSERT OR REPLACE INTO schema_migrations (version, name, checksum, applied_at) "
                        "VALUES (:v, :n, :c, :t)",
                        {"v": version, "n": name, "c": checksum, "t": now_iso},
                    )
                    if version not in recorded:
                        applied_versions.append(version)
                    logger.info("Applied migration v%d (%s); changes=%s", version, name, changes)

            conn.exec_driver_sql(f"PRAGMA user_version = {LATEST_SCHEMA_VERSION}")
            conn.commit()
        except Exception as exc:
            conn.rollback()
            logger.exception("Critical database migration error: %s", exc)
            raise MigrationError(f"Falha crítica na migração do banco de dados: {exc}") from exc

    validation = validate_schema(eng)
    return {
        "version": validation["version"],
        "applied": applied_versions,
        "fk_violations": validation.get("fk_violations", 0),
    }


def init_db(target_engine: Any | None = None) -> dict[str, Any]:
    """Initialize SQLite PRAGMAs, create missing tables, run versioned migrations, and validate schema."""
    import app.core.models  # noqa: F401

    eng = target_engine or engine
    configure_sqlite_engine(eng)
    SQLModel.metadata.create_all(eng)
    return migrate_db(eng)


def get_session() -> Generator[Session, None, None]:
    """Dependency helper to yield database sessions."""
    with Session(engine) as session:
        yield session
