"""Temporary acceptance telemetry. Reads procfs and batch receipts, never the IB API."""

import argparse
import json
import os
import subprocess
import time
from pathlib import Path


def process(pid):
    try:
        for _ in range(3):
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0]
            children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
            if b"docker-init" not in cmd or len(children) != 1:
                break
            pid = int(children[0])
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        io = dict(line.split(":") for line in Path(f"/proc/{pid}/io").read_text().splitlines())
        item = dict(
            pid=pid,
            cpu_ticks=int(fields[11]) + int(fields[12]),
            rss_bytes=int(fields[21]) * os.sysconf("SC_PAGE_SIZE"),
            read_bytes=int(io["read_bytes"]),
            write_bytes=int(io["write_bytes"]),
        )
        group = Path(f"/proc/{pid}/cgroup").read_text().strip().split(":")[-1]
        path = Path("/sys/fs/cgroup") / group.lstrip("/")
        if (path / "memory.peak").exists():
            item["cgroup_memory_peak"] = int((path / "memory.peak").read_text())
        return item
    except (FileNotFoundError, ProcessLookupError):
        return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--output", required=True)
    p.add_argument("--hours", type=float, default=5)
    args = p.parse_args()
    end = time.monotonic() + args.hours * 3600
    previous = {}
    with Path(args.output).open("a") as f:
        while time.monotonic() < end:
            items = {}
            for name in ("v2-scheduler", "v2-executor", "nwd-liquidity-acceptance"):
                full = (
                    "doxagent-" + name if name.startswith("nwd") else "doxagent-v2-" + name + "-1"
                )
                result = subprocess.run(
                    ["docker", "inspect", full, "--format", "{{.State.Pid}}"],
                    capture_output=True,
                    text=True,
                )
                if result.returncode == 0:
                    item = process(int(result.stdout))
                    if item:
                        items[name] = item
            for proc in Path("/proc").iterdir():
                if not proc.name.isdigit():
                    continue
                try:
                    cmd = (proc / "cmdline").read_bytes().split(b"\0")
                    if cmd and b"java" in cmd[0] and any(b"ibgateway" in x for x in cmd):
                        item = process(int(proc.name))
                        if item:
                            items["gateway"] = item
                except (FileNotFoundError, PermissionError, ProcessLookupError):
                    pass
            now = time.time()
            for name, item in items.items():
                old = previous.get(name)
                if old and old[1]["pid"] == item["pid"]:
                    item["cpu_core_percent"] = (
                        (item["cpu_ticks"] - old[1]["cpu_ticks"])
                        / os.sysconf("SC_CLK_TCK")
                        / (now - old[0])
                        * 100
                    )
                previous[name] = (now, item)
            f.write(json.dumps(dict(at=now, processes=items)) + "\n")
            f.flush()
            time.sleep(60)


if __name__ == "__main__":
    main()
