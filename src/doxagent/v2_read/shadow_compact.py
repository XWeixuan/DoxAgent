"""Frozen same-generation Read copy; no extra retention pruning or payload conversion.

Stop projector, GC, content exit and token/pin writers before this function.
The normal low-load file replacement uses message_bus_v2.lean_maintenance.
"""

from contextlib import closing
import json
import os
import shutil
import sqlite3
import time
from pathlib import Path

from .maintenance import atomic_json


def build(source, target, *, writers_stopped=False, seconds=3600, reserve_bytes=0):
    if not writers_stopped:
        raise ValueError(
            "Freeze actual Read projector/GC/content and View/Cursor/Pin writers first"
        )
    source, target = Path(source).resolve(strict=True), Path(target).resolve()
    if target.exists() or target.parent != source.parent:
        raise ValueError("A new shadow must share the authority content directory")
    from doxagent.message_bus_v2.lean_maintenance import verify_vacuum_rowids

    engine = verify_vacuum_rowids()
    deadline = time.monotonic() + seconds

    def stop():
        return int(
            time.monotonic() >= deadline or shutil.disk_usage(target.parent).free < reserve_bytes
        )

    try:
        with closing(sqlite3.connect(source, isolation_level=None, timeout=0.2)) as reader:
            reader.execute("PRAGMA locking_mode=EXCLUSIVE")
            reader.execute("BEGIN EXCLUSIVE")
            reader.commit()
            reader.set_progress_handler(stop, 10000)
            reader.execute("VACUUM INTO ?", (str(target),))
            report = dict(
                source=str(source),
                target=str(target),
                sqlite=engine,
                public_seq=reader.execute("SELECT coalesce(max(seq),0) FROM commits").fetchone()[0],
                generation=reader.execute("SELECT id FROM generation").fetchone()[0],
                positions=reader.execute("SELECT * FROM checkpoints ORDER BY source").fetchall(),
                policy="FULL_RETAINED_SAME_GENERATION",
                omitted=0,
                converted=0,
            )
        with closing(sqlite3.connect(target)) as writer:
            writer.set_progress_handler(stop, 10000)
            if writer.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Read copy quick_check failed")
        with target.open("rb+") as stream:
            os.fsync(stream.fileno())
        report.update(
            source_bytes=source.stat().st_size, target_bytes=target.stat().st_size, verified=True
        )
        atomic_json(str(target) + ".manifest.json", report)
        return report
    except BaseException:
        target.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--writers-stopped", action="store_true")
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--reserve-bytes", type=int, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            build(
                args.source,
                args.target,
                writers_stopped=args.writers_stopped,
                seconds=args.seconds,
                reserve_bytes=args.reserve_bytes,
            )
        )
    )
