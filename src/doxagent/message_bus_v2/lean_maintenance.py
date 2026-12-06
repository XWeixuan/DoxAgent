"""Explicit low-load SQLite maintenance; never called by a business hot path."""

from __future__ import annotations

from contextlib import closing
import argparse
import json
import os
import shutil
import sqlite3
import time
from pathlib import Path


def _sync_directory(path):
    if os.name == "posix":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _receipt(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    _sync_directory(path.parent)


def verify_vacuum_rowids():
    """Verify this SQLite build's INTO path, distinct from ordinary VACUUM.

    INTO preserves implicit rowids in both deployed 3.40.1 and development
    3.50.4. Check the running engine before trusting rowid-based backfill cursors.
    """
    import uuid

    name = "file:lean-copy-" + uuid.uuid4().hex + "?mode=memory&cache=shared"
    with (
        closing(sqlite3.connect(":memory:", isolation_level=None, uri=True)) as source,
        closing(sqlite3.connect(name, uri=True)) as target,
    ):
        source.executescript(
            "CREATE TABLE keyed(k TEXT PRIMARY KEY);CREATE TABLE plain(k TEXT);"
            "INSERT INTO keyed VALUES('a'),('b'),('c');INSERT INTO plain VALUES('a'),('b'),('c');"
            "DELETE FROM keyed WHERE k='b';DELETE FROM plain WHERE k='b';"
        )
        source.execute("VACUUM INTO ?", (name,))
        for table in ("keyed", "plain"):
            if (
                source.execute("SELECT rowid,* FROM " + table).fetchall()
                != target.execute("SELECT rowid,* FROM " + table).fetchall()
            ):
                raise RuntimeError(
                    "This SQLite INTO build changes rowids; use a frozen row-preserving copy"
                )
    return sqlite3.sqlite_version


def _copy_acquisition_live(source, target, stop):
    """Frozen schema-3 authority only; skip obsolete proof, not retained facts."""
    import hashlib
    from .collection_plane.lean_store import SCHEMA

    with closing(sqlite3.connect(target)) as copied:
        copied.executescript(SCHEMA)
        copied.set_progress_handler(stop, 10000)
        tables = [r[0] for r in copied.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        for table in tables:
            # Names come exclusively from the installed schema, never user input.
            columns = [r[1] for r in copied.execute('PRAGMA table_info("'+table+'")')]
            source_columns = [r[1] for r in source.execute('PRAGMA table_info("'+table+'")')]
            if columns != source_columns:
                raise ValueError('Acquisition live schema mismatch: '+table)
            projection = 'rowid,' + ','.join('"'+c+'"' for c in columns)
            expected = hashlib.sha256()
            cursor = None
            while True:
                if stop():
                    raise TimeoutError('Acquisition copy window or space exhausted')
                where = ' WHERE rowid>?' if cursor is not None else ''
                rows = source.execute('SELECT '+projection+' FROM "'+table+'"'+where+' ORDER BY rowid LIMIT 128', (cursor,) if cursor is not None else ()).fetchall()
                if not rows:
                    break
                for row in rows:
                    expected.update(repr(tuple(row)).encode('utf-8'))
                copied.executemany('INSERT INTO "'+table+'"('+projection+') VALUES('+','.join('?' for _ in rows[0])+')', rows)
                cursor = rows[-1][0]
            actual = hashlib.sha256()
            for row in copied.execute('SELECT '+projection+' FROM "'+table+'" ORDER BY rowid'):
                actual.update(repr(tuple(row)).encode('utf-8'))
            if actual.digest() != expected.digest():
                raise RuntimeError('Acquisition retained row/rowid mismatch: '+table)
            copied.commit()  # The disposable target needs no per-page fsync ledger.
        version = source.execute('PRAGMA user_version').fetchone()[0]
        copied.execute('PRAGMA user_version='+str(version))
        copied.commit()


def compact(path, *, seconds, reserve_bytes, writers_stopped=False):
    """All writers/Read token writers remain stopped until return, including swap.

    Use the resolved file, so active.json and the legacy Read symlink still point
    at the same generation/inode. No logical filtering or metadata tail is lost.
    An interrupted VACUUM target is discarded, never advertised as resumable.
    """
    if not writers_stopped:
        raise ValueError("Actual owners/handles must exit before physical maintenance")
    if seconds <= 0 or reserve_bytes < 0:
        raise ValueError("A measured window and free-space reserve are required")
    path = Path(path).resolve(strict=True)
    target = path.with_name(path.name + ".lean-staging")
    old = path.with_name(path.name + ".lean-previous")
    receipt = path.with_name(path.name + ".lean-maintenance.json")
    if old.exists():
        raise RuntimeError("Finish or recover the preceding file handoff first")
    prior = json.loads(receipt.read_text(encoding="utf-8")) if receipt.exists() else None
    if target.exists():
        if (
            not prior
            or prior.get("target") != str(target)
            or prior.get("stage") not in {"COPYING", "ABORTED"}
        ):
            raise RuntimeError("Unowned staging file")
        target.unlink()
    engine = verify_vacuum_rowids()
    started = time.monotonic()
    state = dict(
        source=str(path),
        target=str(target),
        old=str(old),
        stage="COPYING",
        sqlite=engine,
        rowid_probe=True,
    )
    _receipt(receipt, state)
    try:
        with closing(sqlite3.connect(path, isolation_level=None, timeout=0.2)) as db:
            db.execute("PRAGMA locking_mode=EXCLUSIVE")
            db.execute("BEGIN EXCLUSIVE")
            db.commit()
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise RuntimeError("Live WAL owner prevents maintenance")
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            free = db.execute("PRAGMA freelist_count").fetchone()[0]
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            journal_mode = db.execute('PRAGMA journal_mode').fetchone()[0]
            state['journal_mode'] = journal_mode
            acquisition = db.execute("SELECT 1 FROM sqlite_master WHERE name='collector_work'").fetchone()
            if acquisition:
                schema = db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
                acquisition = bool(schema and json.loads(schema[0]).get('version') == 3 and
                    db.execute("SELECT 1 FROM meta WHERE key='lean_writer_activated'").fetchone())
            estimate = 0 if acquisition else (pages - free) * page_size
            if shutil.disk_usage(path.parent).free < estimate + reserve_bytes:
                raise RuntimeError(
                    "Insufficient authority-volume space for live pages plus reserve"
                )
            last_space_check = [0.0]

            def stop():
                now = time.monotonic()
                if now - started >= seconds:
                    return 1
                if now - last_space_check[0] >= 0.5:
                    last_space_check[0] = now
                    if shutil.disk_usage(path.parent).free < reserve_bytes:
                        return 1
                return 0

            db.set_progress_handler(stop, 10000)
            if acquisition:
                _copy_acquisition_live(db, target, stop)
                state['copy_policy'] = 'FROZEN_SCHEMA3_LIVE_TABLES'
            else:
                db.execute("VACUUM INTO ?", (str(target),))
            state['copy_seconds'] = time.monotonic() - started
            state['target_bytes'] = target.stat().st_size
            db.set_progress_handler(None, 0)
            source_schema = db.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type,name"
            ).fetchall()
            source_version = db.execute("PRAGMA user_version").fetchone()[0]
            with closing(sqlite3.connect(target)) as copied:
                copied.set_progress_handler(stop, 10000)
                if journal_mode not in {'wal','delete','truncate','persist','memory','off'}:
                    raise RuntimeError('Unsupported source journal mode')
                if copied.execute('PRAGMA journal_mode='+journal_mode).fetchone()[0] != journal_mode:
                    raise RuntimeError('Target journal mode changed')
                if copied.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("Target quick_check failed")
                if not acquisition and (
                    copied.execute(
                        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type,name"
                    ).fetchall()
                    != source_schema
                ):
                    raise RuntimeError("Schema changed during compact copy")
                if copied.execute("PRAGMA user_version").fetchone()[0] != source_version:
                    raise RuntimeError("User version changed")
            if time.monotonic() - started >= seconds:
                raise TimeoutError("Maintenance window exhausted before file handoff")
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(path) + suffix)
            if suffix == "-wal" and sidecar.exists() and sidecar.stat().st_size:
                raise RuntimeError("WAL changed after maintenance fence")
            sidecar.unlink(missing_ok=True)
        # VACUUM INTO with a frozen source is a complete SQLite snapshot, including
        # all View/Cursor/Pin changes committed before the fence, not an online tail.
        with target.open("rb+") as stream:
            os.fsync(stream.fileno())
        state["stage"] = "PREPARED"
        _receipt(receipt, state)
        os.replace(path, old)
        state["stage"] = "OLD_MOVED"
        _receipt(receipt, state)
        os.replace(target, path)
        _sync_directory(path.parent)
        state["stage"] = "INSTALLED"
        _receipt(receipt, state)
        # Validation finishes while all Owners remain stopped. Once they resume,
        # the old copy is never a rollback source for newer business writes.
        with closing(sqlite3.connect(path)) as db:
            db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
        before, after = old.stat().st_size, path.stat().st_size
        old.unlink()
        _sync_directory(path.parent)
        state.update(
            stage="COMPLETE",
            before_bytes=before,
            after_bytes=after,
            elapsed_seconds=time.monotonic() - started,
        )
        _receipt(receipt, state)
        return state
    except BaseException as exc:
        if state["stage"] == "COPYING":
            target.unlink(missing_ok=True)
            state["stage"] = "ABORTED"
            state['elapsed_seconds'] = time.monotonic() - started
            state['error'] = str(exc)
            _receipt(receipt, state)
        raise


def recover(path, *, writers_stopped=False):
    if not writers_stopped:
        raise ValueError("Stop actual Owners before recovering a physical handoff")
    path = Path(path).resolve()
    receipt = path.with_name(path.name + ".lean-maintenance.json")
    state = json.loads(receipt.read_text(encoding="utf-8"))
    target, old = Path(state["target"]), Path(state["old"])
    if target.parent != path.parent or old.parent != path.parent or state["source"] != str(path):
        raise ValueError("Receipt paths do not match the authority file")
    stage = state["stage"]
    if stage in {"COMPLETE", "ABORTED"}:
        return state
    if stage == "COPYING":
        # SQLite cannot resume a partially built VACUUM file.
        if not path.exists() or old.exists():
            raise RuntimeError("Unexpected files before preparation")
        target.unlink(missing_ok=True)
        state["stage"] = "ABORTED"
    elif stage == "PREPARED" and path.exists() and not old.exists():
        # No handoff occurred. Keep source authoritative and retry a later window.
        target.unlink(missing_ok=True)
        state["stage"] = "ABORTED"
    else:
        # A durable prepared target existed before OLD_MOVED. Complete forward;
        # never roll back INSTALLED to a possibly stale previous business file.
        if not path.exists():
            if not target.exists() or not old.exists():
                raise RuntimeError("Prepared file missing during handoff recovery")
            os.replace(target, path)
        with closing(sqlite3.connect(path)) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Recovered authority quick_check failed; retain both files")
        old.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        state["stage"] = "COMPLETE"
    _sync_directory(path.parent)
    _receipt(receipt, state)
    return state


def retire_acquisition(path, *, rows=256, seconds=0.05):
    """Retire obsolete proof tables in short batches after schema 3 is authoritative."""
    deadline = time.monotonic() + seconds
    result = {}
    with closing(sqlite3.connect(path, timeout=0.05)) as db, db:
        schema = db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        if not schema or json.loads(schema[0]).get("version") != 3:
            raise ValueError("Collector schema 3 is not active")
        if not db.execute("SELECT 1 FROM meta WHERE key='lean_writer_activated'").fetchone():
            raise ValueError("Verified Collector writer handoff is required before raw retirement")
        for table in (
            "cycles",
            "physical_cycles",
            "unit_hours",
            "captures",
            "physical_checkpoints",
            "units",
        ):
            if time.monotonic() >= deadline:
                break
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
                continue
            # All PENDING were copied with the same IDs before activation. No
            # live reader/writer owns these old tables after the release fence.
            result[table] = db.execute(
                "DELETE FROM " + table + " WHERE rowid IN "
                "(SELECT rowid FROM " + table + " LIMIT ?)",
                (rows,),
            ).rowcount
            db.commit()
    return result


def retire_read_negatives(store, *, projector_stopped=False, rows=128):
    """Close technical negative heads using normal MVCC; old pinned views survive.

    This does not delete history or skip a SourceOutbox sequence. Normal Read GC
    releases closed versions after its existing View/Cursor/Pin boundary.
    """
    if not projector_stopped:
        raise ValueError("Stop Read projector before retiring obsolete negative heads")
    from .schema import sha256_text, canonical_json

    with store.connect() as db:
        selected = db.execute(
            "SELECT ticker,id,valid_from FROM object_current "
            "WHERE kind='native:live_deliveries' AND json_extract(payload,'$.standard_id') IS NULL "
            "ORDER BY kind,ticker,id LIMIT ?",
            (max(1, min(500, rows)),),
        ).fetchall()
    if not selected:
        return {"closed_heads": 0}
    records = [
        dict(kind="native:live_deliveries", ticker=r["ticker"], id=r["id"], data=None)
        for r in selected
    ]
    identity = sha256_text(canonical_json([tuple(r) for r in selected]))
    store.ingest("bus_lean_retirement", identity, records)
    return {"closed_heads": len(records), "physical_exit": "existing_pin_aware_read_gc"}


def inspect(path):
    path = Path(path).resolve()
    result = {"path": str(path), "volume_free_bytes": shutil.disk_usage(path.parent).free}
    receipt = path.with_name(path.name + ".lean-maintenance.json")
    if receipt.exists():
        result["handoff"] = json.loads(receipt.read_text(encoding="utf-8"))
    if path.exists():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            result.update(
                {
                    name: db.execute("PRAGMA " + name).fetchone()[0]
                    for name in ("page_count", "freelist_count", "page_size", "user_version")
                }
            )
        result["main_bytes"] = path.stat().st_size
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--reserve-bytes", type=int)
    parser.add_argument("--rows", type=int, default=128)
    parser.add_argument("--writers-stopped", action="store_true")
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--check", action="store_true")
    commands.add_argument("--recover", action="store_true")
    commands.add_argument("--retire-acquisition", action="store_true")
    commands.add_argument("--retire-read-negatives", action="store_true")
    args = parser.parse_args()
    if args.check:
        result = inspect(args.path)
    elif args.recover:
        result = recover(args.path, writers_stopped=args.writers_stopped)
    elif args.retire_acquisition:
        result = retire_acquisition(args.path, rows=max(1, min(512, args.rows)))
    elif args.retire_read_negatives:
        from doxagent.v2_read.repository import ReadStore

        result = retire_read_negatives(
            ReadStore(args.path), projector_stopped=args.writers_stopped, rows=args.rows
        )
    else:
        if args.seconds is None or args.reserve_bytes is None:
            parser.error("Physical compact requires measured --seconds and --reserve-bytes")
        result = compact(
            args.path,
            seconds=args.seconds,
            reserve_bytes=args.reserve_bytes,
            writers_stopped=args.writers_stopped,
        )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
