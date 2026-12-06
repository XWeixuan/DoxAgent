"""PID-fenced process adoption. Unknown writers are never unlocked or killed."""

import asyncio
import os
import signal
from pathlib import Path


def process_record(pid):
    path = Path(f"/proc/{int(pid)}")
    try:
        fields = (path / "stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        return {
            "pid": int(pid),
            "start_time": fields[19],
            "parent_pid": int(fields[1]),
            "arguments": [
                part.decode(errors="replace")
                for part in (path / "cmdline").read_bytes().split(b"\0")
                if part
            ],
        }
    except (OSError, ValueError, IndexError):
        return None


class AdoptedProcess:
    def __init__(self, record):
        self.pid = record["pid"]
        self.start_time = record["start_time"]

    @property
    def returncode(self):
        current = process_record(self.pid)
        return None if current and current["start_time"] == self.start_time else 0

    def send_signal(self, signum):
        if self.returncode is None:
            os.kill(self.pid, signum)

    def terminate(self):
        self.send_signal(signal.SIGTERM)

    async def wait(self):
        while self.returncode is None:
            await asyncio.sleep(0.1)
        return self.returncode


class MissingProcess:
    pid = 0
    returncode = 0

    def terminate(self):
        pass

    async def wait(self):
        return 0


def validated_process(record, *, required_arguments):
    current = process_record(record["pid"])
    if (
        current is None
        or current["start_time"] != record["start_time"]
        or not set(required_arguments) <= set(current["arguments"])
    ):
        raise RuntimeError("instance_manifest_process_mismatch")
    return AdoptedProcess(current)


def owned_process_tree(root_pid):
    """Snapshot exact descendants before the root exits; retain PID start fences."""
    if os.name != 'posix':
        return []
    records = []
    for path in Path('/proc').iterdir():
        if path.name.isdigit():
            record = process_record(int(path.name))
            if record:
                records.append(record)
    owned = {int(root_pid)}
    changed = True
    while changed:
        changed = False
        for record in records:
            if record['parent_pid'] in owned and record['pid'] not in owned:
                owned.add(record['pid'])
                changed = True
    return [r for r in records if r['pid'] in owned and r['pid'] != root_pid]


async def finish_owned_children(records, *, force):
    """Never release a Profile while a known descendant still holds native state."""
    import time
    deadline = time.monotonic() + 2
    while True:
        live = []
        for record in records:
            current = process_record(record['pid'])
            if current and current['start_time'] == record['start_time']:
                live.append(record)
        if not live:
            return True
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(.1)
    if not force:
        return False
    for record in live:
        current = process_record(record['pid'])
        if current and current['start_time'] == record['start_time']:
            try:
                os.kill(record['pid'], signal.SIGKILL)
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if all(not (current := process_record(r['pid'])) or current['start_time'] != r['start_time'] for r in live):
            return True
        await asyncio.sleep(.1)
    return False
