"""Hardened SQLite online backup, manifest integrity verification, and atomic restoration engine."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app import APP_VERSION
from app.config import get_settings
from app.core.models import BackupRecord, Playlist, UnifiedTrack

logger = logging.getLogger("omniplaylist.backup")

# Explicit allowlist: default backup includes ONLY database snapshot + manifest
ALLOWED_BACKUP_MEMBERS: frozenset[str] = frozenset({"omniplaylist.db", "manifest.json"})

# Explicit denylist: secret/auth artifacts MUST NEVER be included or accepted in backups
FORBIDDEN_SECRET_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    ".omniplaylist_admin_token",
    "*.pem",
    "*.key",
    "*token*",
    "*secret*",
    "*cookie*",
    "ytmusic_auth.json",
    "amazon_cookies.json",
)


def _is_forbidden_secret_member(name: str) -> bool:
    base = Path(name).name.lower()
    full_lower = name.strip().lower()
    return any(fnmatch.fnmatch(base, pat) or fnmatch.fnmatch(full_lower, pat) for pat in FORBIDDEN_SECRET_PATTERNS)


def _resolve_default_sqlite_path() -> Path:
    db_url = get_settings().DATABASE_URL
    if db_url.startswith("sqlite:///"):
        raw = db_url[len("sqlite:///") :]
        return Path(raw).resolve()
    return Path("./omniplaylist.db").resolve()


class BackupEngine:
    """Manages consistent SQLite online snapshots, secret-free ZIP archives, and atomic restoration."""

    def __init__(self, backup_dir: Path | None = None, db_path: Path | None = None):
        self.settings = get_settings()
        self.backup_dir = Path(backup_dir or "./backups").resolve()
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path).resolve() if db_path is not None else _resolve_default_sqlite_path()

    @staticmethod
    def _compute_sha256(file_path: Path) -> str:
        """Compute SHA-256 hex digest for archive or database integrity verification."""
        sha = hashlib.sha256()
        with open(file_path, "rb") as f:
            while chunk := f.read(65536):
                sha.update(chunk)
        return sha.hexdigest()

    @staticmethod
    def _sqlite_online_snapshot(src_db: Path, dst_db: Path) -> None:
        """Create a transactionally consistent SQLite snapshot using sqlite3.Connection.backup()."""
        if not src_db.exists():
            raise FileNotFoundError(f"Banco SQLite de origem não encontrado: {src_db}")
        src_conn = sqlite3.connect(str(src_db), timeout=15.0)
        dst_conn = sqlite3.connect(str(dst_db), timeout=15.0)
        try:
            src_conn.backup(dst_conn, pages=100, sleep=0.01)
            dst_conn.commit()
        finally:
            dst_conn.close()
            src_conn.close()

    @staticmethod
    def _check_sqlite_integrity(db_file: Path, check_core_tables: bool = True) -> tuple[bool, str]:
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(db_file), timeout=10.0)
            cur = conn.cursor()
            row = cur.execute("PRAGMA integrity_check").fetchone()
            if not row or str(row[0]).lower() != "ok":
                return False, f"PRAGMA integrity_check falhou: {row[0] if row else 'sem retorno'}"
            if check_core_tables:
                tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "unifiedtrack" not in tables or "playlist" not in tables:
                    return False, "Tabelas obrigatórias (unifiedtrack/playlist) ausentes no snapshot."
                cur.execute("SELECT count(*) FROM unifiedtrack").fetchone()
                cur.execute("SELECT count(*) FROM playlist").fetchone()
            return True, "ok"
        except Exception as exc:
            return False, f"Falha ao validar SQLite: {exc}"
        finally:
            if conn is not None:
                conn.close()

    def create_backup(self, session: Session, label: str | None = None) -> BackupRecord:
        """Create a secret-free, consistent SQLite snapshot ZIP with SHA-256 manifest."""
        if not self.db_path.exists():
            raise FileNotFoundError(f"Banco de dados não encontrado em {self.db_path}")

        session.flush()
        ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        uid = uuid.uuid4().hex[:6]
        safe_label = "".join(ch for ch in (label or "") if ch.isalnum() or ch in ("-", "_"))[:24]
        prefix = f"omniplaylist_backup_{safe_label}_" if safe_label else "omniplaylist_backup_"
        zip_filename = f"{prefix}{ts}_{uid}.zip"
        zip_path = self.backup_dir / zip_filename

        tracks_count = len(session.exec(select(UnifiedTrack)).all())
        playlists_count = len(session.exec(select(Playlist)).all())

        with tempfile.TemporaryDirectory(prefix="omni_bkp_", dir=str(self.backup_dir)) as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            snapshot_db = tmp_dir / "omniplaylist.db"
            self._sqlite_online_snapshot(self.db_path, snapshot_db)

            ok_db, msg_db = self._check_sqlite_integrity(snapshot_db, check_core_tables=True)
            if not ok_db:
                raise RuntimeError(f"Snapshot SQLite inconsistente abortado: {msg_db}")

            db_sha256 = self._compute_sha256(snapshot_db)
            schema_ver = 0
            conn = sqlite3.connect(str(snapshot_db), timeout=5.0)
            try:
                schema_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
            finally:
                conn.close()

            manifest = {
                "app_name": self.settings.APP_NAME,
                "app_version": APP_VERSION,
                "schema_version": schema_ver,
                "created_at": datetime.now(UTC).isoformat(),
                "db_sha256": db_sha256,
                "track_count": tracks_count,
                "playlist_count": playlists_count,
                "included_files": ["omniplaylist.db", "manifest.json"],
                "secrets_excluded": True,
            }
            manifest_path = tmp_dir / "manifest.json"
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

            tmp_zip = tmp_dir / f".{zip_filename}.tmp"
            with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zip_out:
                zip_out.write(snapshot_db, arcname="omniplaylist.db")
                zip_out.write(manifest_path, arcname="manifest.json")

            os.replace(tmp_zip, zip_path)

        checksum = self._compute_sha256(zip_path)
        file_size = zip_path.stat().st_size

        record = BackupRecord(
            filename=zip_filename,
            file_path=str(zip_path),
            file_size_bytes=file_size,
            track_count=tracks_count,
            playlist_count=playlists_count,
            checksum_sha256=checksum,
            status="valid",
            created_at=datetime.now(UTC),
        )
        session.add(record)
        session.commit()
        session.refresh(record)
        logger.info("Created verified backup %s (%d bytes, sha256=%s)", zip_filename, file_size, checksum[:12])
        return record

    def verify_backup_integrity(self, zip_path: Path, expected_sha256: str | None = None) -> tuple[bool, str]:
        """Verify ZIP integrity, archive/DB SHA-256, secret exclusion, and SQLite PRAGMA integrity_check."""
        if not zip_path.exists():
            return False, "Arquivo de backup não encontrado no disco."

        if expected_sha256:
            actual_zip_sha = self._compute_sha256(zip_path)
            if actual_zip_sha.lower() != expected_sha256.strip().lower():
                return False, "Checksum SHA-256 do arquivo de backup não confere (possível corrupção ou adulteração)."

        try:
            with zipfile.ZipFile(zip_path, "r") as zip_in:
                bad_member = zip_in.testzip()
                if bad_member is not None:
                    return False, f"CRC inválido no arquivo ZIP (membro corrompido: {bad_member})."

                namelist = zip_in.namelist()
                for member in namelist:
                    norm = member.replace("\\", "/")
                    if norm.startswith("/") or ".." in Path(norm).parts:
                        return False, f"Entrada ZIP insegura (path traversal): {member}"
                    if _is_forbidden_secret_member(norm):
                        return False, f"Backup rejeitado: contém arquivo sensível proibido ({member})."
                    if norm not in ALLOWED_BACKUP_MEMBERS:
                        return False, f"Membro não autorizado no backup: {member}"

                if "omniplaylist.db" not in namelist:
                    return False, "O arquivo de backup não contém 'omniplaylist.db'."

                with tempfile.TemporaryDirectory(prefix="omni_verify_", dir=str(self.backup_dir)) as tmp_dir_str:
                    tmp_dir = Path(tmp_dir_str)
                    extracted_db = tmp_dir / "omniplaylist.db"
                    with zip_in.open("omniplaylist.db", "r") as src, open(extracted_db, "wb") as dst:
                        while chunk := src.read(65536):
                            dst.write(chunk)

                    if "manifest.json" in namelist:
                        try:
                            manifest = json.loads(zip_in.read("manifest.json").decode("utf-8"))
                        except Exception as exc:
                            return False, f"Manifesto inválido no backup: {exc}"
                        expected_db_sha = manifest.get("db_sha256")
                        if expected_db_sha:
                            actual_db_sha = self._compute_sha256(extracted_db)
                            if actual_db_sha.lower() != str(expected_db_sha).lower():
                                return False, "Checksum SHA-256 interno do banco no manifesto não confere."

                    ok_db, msg_db = self._check_sqlite_integrity(extracted_db, check_core_tables=True)
                    if not ok_db:
                        return False, msg_db

            return True, "Backup verificado com sucesso. Integridade ZIP, SHA-256 e SQLite confirmada."
        except zipfile.BadZipFile as exc:
            return False, f"Arquivo ZIP inválido ou corrompido: {exc}"
        except Exception as exc:
            return False, f"Falha na verificação de integridade: {exc}"

    def restore_backup(
        self,
        zip_path: Path,
        target_engine: Any | None = None,
        expected_sha256: str | None = None,
    ) -> tuple[bool, str]:
        """Safely and atomically restore SQLite database with pre-restore backup and automatic rollback."""
        valid, msg = self.verify_backup_integrity(zip_path, expected_sha256=expected_sha256)
        if not valid:
            return False, f"Restauração abortada: {msg}"

        safety_copy: Path | None = None
        if self.db_path.exists():
            ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
            uid = uuid.uuid4().hex[:6]
            safety_copy = self.backup_dir / f"pre_restore_{self.db_path.stem}_{ts}_{uid}.db"
            try:
                self._sqlite_online_snapshot(self.db_path, safety_copy)
            except Exception as exc:
                return False, f"Restauração abortada: falha ao criar backup de segurança pré-restauração ({exc})."

        # Dispose active SQLAlchemy engine pool so Windows releases file handles before atomic replace
        if target_engine is not None:
            target_engine.dispose()
        else:
            try:
                from app.core.database import engine as default_engine

                default_db_name = getattr(default_engine.url, "database", None)
                if default_db_name and default_db_name != ":memory:":
                    if Path(default_db_name).resolve() == self.db_path.resolve():
                        default_engine.dispose()
            except Exception:
                pass

        staged_db: Path | None = None
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".restore_{self.db_path.stem}_",
                suffix=".db",
                dir=str(self.db_path.parent),
            )
            os.close(fd)
            staged_db = Path(tmp_name)

            with zipfile.ZipFile(zip_path, "r") as zip_in:
                with zip_in.open("omniplaylist.db", "r") as src, open(staged_db, "wb") as dst:
                    while chunk := src.read(65536):
                        dst.write(chunk)
                    dst.flush()
                    os.fsync(dst.fileno())

            ok_staged, msg_staged = self._check_sqlite_integrity(staged_db, check_core_tables=True)
            if not ok_staged:
                raise RuntimeError(f"Snapshot extraído falhou na validação pós-extração: {msg_staged}")

            # Clean stale WAL/SHM sidecars before swapping primary database file
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{self.db_path}{suffix}")
                if sidecar.exists():
                    sidecar.unlink(missing_ok=True)

            try:
                os.replace(staged_db, self.db_path)
                staged_db = None
            except PermissionError:
                # Windows may hold an active WAL reader/pool handle on an open SQLite file;
                # fall back to SQLite's online backup page-copy directly into the target database.
                self._sqlite_online_snapshot(staged_db, self.db_path)
                staged_db.unlink(missing_ok=True)
                staged_db = None

            ok_live, msg_live = self._check_sqlite_integrity(self.db_path, check_core_tables=True)
            if not ok_live:
                raise RuntimeError(f"Validação pós-restauração falhou: {msg_live}")

            logger.info("Database restored atomically from %s (pre-restore backup: %s)", zip_path.name, safety_copy)
            return True, "Banco de dados restaurado com sucesso de forma atômica."
        except Exception as exc:
            logger.error("Restore failed (%s); attempting rollback from %s", exc, safety_copy)
            if staged_db is not None:
                staged_db.unlink(missing_ok=True)
            if safety_copy and safety_copy.exists():
                try:
                    for suffix in ("-wal", "-shm"):
                        Path(f"{self.db_path}{suffix}").unlink(missing_ok=True)
                    tmp_rb = self.db_path.parent / f".rollback_{uuid.uuid4().hex[:6]}.db"
                    self._sqlite_online_snapshot(safety_copy, tmp_rb)
                    os.replace(tmp_rb, self.db_path)
                    return (
                        False,
                        f"Erro durante a restauração ({exc}); banco revertido automaticamente ao estado anterior.",
                    )
                except Exception as rb_exc:
                    return False, f"Erro crítico na restauração ({exc}) e falha no rollback ({rb_exc})."
            return False, f"Erro durante a restauração: {exc}"
