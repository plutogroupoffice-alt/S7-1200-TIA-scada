"""Online WAL-Safe SQLite Backup, SHA-256 Integrity Verification & Tested Restore Service."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pluto_scada import config
from pluto_scada.db import engine as db_engine


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def create_database_backup(
    *,
    label: str = "manual",
    db_path: Path | None = None,
    backup_dir: Path | None = None,
) -> dict[str, Any]:
    """
    Perform an online atomic SQLite backup using sqlite3.Connection.backup()
    (100% consistent even while WAL writers are active) and package into a verified .zip.
    """
    src_db = db_path or config.DB_PATH
    out_dir = backup_dir or config.BACKUP_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    safe_lbl = "".join(c for c in label if c.isalnum() or c in ("-", "_")) or "backup"
    zip_name = f"pluto_backup_{ts}_{safe_lbl}.zip"
    zip_path = out_dir / zip_name

    with tempfile.TemporaryDirectory() as tmpdir:
        snap_db = Path(tmpdir) / "pluto_factory_snapshot.db"
        src_conn = sqlite3.connect(str(src_db))
        dst_conn = sqlite3.connect(str(snap_db))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        # Run PRAGMA integrity_check on the snapshot before archiving!
        chk_conn = sqlite3.connect(str(snap_db))
        try:
            integrity = chk_conn.execute("PRAGMA integrity_check;").fetchone()[0]
            tables_cnt = chk_conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table';"
            ).fetchone()[0]
        finally:
            chk_conn.close()

        if integrity != "ok":
            raise RuntimeError(f"فشل فحص سلامة النسخة الاحتياطية: {integrity}")

        digest = _sha256_file(snap_db)
        manifest = {
            "product": "PLUTO SCADA & FACTORY MANAGEMENT SYSTEM",
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "label": safe_lbl,
            "db_filename": "pluto_factory_snapshot.db",
            "sha256": digest,
            "size_bytes": snap_db.stat().st_size,
            "tables_count": tables_cnt,
            "integrity_check": integrity,
        }
        manifest_path = Path(tmpdir) / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(snap_db, arcname="pluto_factory_snapshot.db")
            zf.write(manifest_path, arcname="manifest.json")

    return {
        "ok": True,
        "filename": zip_name,
        "path": str(zip_path),
        "size_bytes": zip_path.stat().st_size,
        "sha256": digest,
        "tables_count": tables_cnt,
        "created_at": manifest["created_at_utc"],
    }


def list_backups(backup_dir: Path | None = None) -> list[dict[str, Any]]:
    out_dir = backup_dir or config.BACKUP_DIR
    items: list[dict[str, Any]] = []
    if not out_dir.exists():
        return items
    for p in sorted(out_dir.glob("pluto_backup_*.zip"), reverse=True):
        meta: dict[str, Any] = {
            "filename": p.name,
            "size_bytes": p.stat().st_size,
            "modified_at": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(),
        }
        try:
            with zipfile.ZipFile(p, "r") as zf:
                if "manifest.json" in zf.namelist():
                    m = json.loads(zf.read("manifest.json").decode("utf-8"))
                    meta.update(
                        {
                            "sha256": m.get("sha256"),
                            "label": m.get("label"),
                            "tables_count": m.get("tables_count"),
                            "created_at": m.get("created_at_utc"),
                        }
                    )
        except Exception:
            meta["corrupt"] = True
        items.append(meta)
    return items


def verify_and_restore_backup(
    zip_filename: str,
    *,
    db_path: Path | None = None,
    backup_dir: Path | None = None,
    rebind_global_engine: bool = True,
) -> dict[str, Any]:
    """
    Verify SHA-256 & SQLite PRAGMA integrity_check of backup archive before atomic restore.
    Creates a pre-restore safety backup automatically first.
    """
    out_dir = backup_dir or config.BACKUP_DIR
    target_db = db_path or config.DB_PATH
    zpath = (out_dir / Path(zip_filename).name).resolve()
    if not zpath.exists():
        raise FileNotFoundError(f"ملف النسخة الاحتياطية غير موجود: {zip_filename}")

    with tempfile.TemporaryDirectory() as tmpdir:
        with zipfile.ZipFile(zpath, "r") as zf:
            zf.extractall(tmpdir)
        snap = Path(tmpdir) / "pluto_factory_snapshot.db"
        man_file = Path(tmpdir) / "manifest.json"
        if not snap.exists() or not man_file.exists():
            raise ValueError("أرشيف النسخة الاحتياطية غير مكتمل")

        manifest = json.loads(man_file.read_text(encoding="utf-8"))
        actual_sha = _sha256_file(snap)
        if actual_sha != manifest.get("sha256"):
            raise ValueError("فشل التحقق من البصمة الرقمية SHA-256 للنسخة الاحتياطية!")

        chk = sqlite3.connect(str(snap))
        try:
            res = chk.execute("PRAGMA integrity_check;").fetchone()[0]
        finally:
            chk.close()
        if res != "ok":
            raise ValueError(f"قاعدة البيانات داخل النسخة الاحتياطية تالفة: {res}")

        # Safety backup before overwriting live DB
        if target_db.exists() and target_db.stat().st_size > 0:
            create_database_backup(label="pre_restore_safety", db_path=target_db, backup_dir=out_dir)

        if rebind_global_engine:
            db_engine.engine.dispose()

        # Remove stale WAL/SHM sidecars and copy verified DB atomically via sqlite3.backup
        for ext in ("-wal", "-shm"):
            side = Path(str(target_db) + ext)
            if side.exists():
                side.unlink()

        src_c = sqlite3.connect(str(snap))
        dst_c = sqlite3.connect(str(target_db))
        try:
            src_c.backup(dst_c)
        finally:
            dst_c.close()
            src_c.close()

        if rebind_global_engine:
            db_engine.reconfigure_engine(target_db)

    return {
        "ok": True,
        "restored_from": zpath.name,
        "sha256": actual_sha,
        "integrity_check": "ok",
    }
