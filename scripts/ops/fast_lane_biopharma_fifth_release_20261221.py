"""Append five biopharma tickers through the existing production Release Owner."""

import argparse
import copy
import importlib.util
import json
import os
import subprocess
from pathlib import Path

TICKERS = ("BHVN", "TARA", "TGTX", "IGC", "OCS")
KEY = "DOXAGENT_FAST_LANE_TICKERS"
RECEIPT_PREFIX = "fast-lane-biopharma-fifth-"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("/var/lib/doxagent/releases"))
    parser.add_argument("--commit", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    spec = importlib.util.spec_from_file_location("release_owner", args.root / "storage_release.py")
    owner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owner)
    role = "v2-scheduler"
    name = "doxagent-v2-v2-scheduler-1"
    with owner.lock(args.root):
        state = json.loads((args.root / "state.json").read_bytes())
        config = json.loads((args.root / "compose.current.json").read_bytes())
        baseline = copy.deepcopy(config["services"][role])
        info = json.loads(subprocess.check_output(["docker", "inspect", name]))[0]
        assert info["State"]["Running"]
        assert info["Image"] == baseline["image"] == state["components"][role]["current"]["image"]
        live = dict(v.split("=", 1) for v in info["Config"]["Env"])
        before = baseline.get("environment", {}).get(KEY, "")
        assert live.get(KEY, "") == before
        entries = [v.strip() for v in before.split(",") if v.strip()]
        after = ",".join(dict.fromkeys([*entries, *TICKERS]))
        print(
            json.dumps(dict(before=before, after=after, image=info["Image"]), sort_keys=True),
            flush=True,
        )
        if after == before:
            print("ALREADY_CONFIGURED", flush=True)
            return
        if not args.apply:
            return
        candidate = copy.deepcopy(baseline)
        candidate.setdefault("environment", {})[KEY] = after
        receipt = args.root / (RECEIPT_PREFIX + args.commit[:12])
        receipt.mkdir(mode=0o700, exist_ok=False)
        for filename in ("state.json", "compose.current.json"):
            (receipt / (filename + ".before.private")).write_bytes(
                (args.root / filename).read_bytes()
            )
        check = (
            "from doxagent.settings import DoxAgentSettings;"
            "from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig;"
            "from doxagent.fast_sources import FAST_MATCH_REQUIRED;"
            "s=DoxAgentSettings();c=FastLaneConfig.from_settings(s);"
            "assert s.fast_lane_tickers==" + repr(after) + ";"
            "assert c.enabled and not c.shadow_only and c.source_ids;"
            "proof=lambda t,x:dict(hit=True,ticker=t,source_id=x,content_revision=1,terms_revision=1);"
            "assert all(c.admits(t,x,'LIGHTWEIGHT','REALTIME',proof(t,x))==((t,x) not in c.exclusions) "
            "for t in c.tickers for x in c.source_ids);"
            "assert all(not c.admits(t,x,'LIGHTWEIGHT','REALTIME') "
            "for t in c.tickers for x in c.source_ids & FAST_MATCH_REQUIRED);"
            "assert all(not c.admits(t,x,'FULL','REALTIME') "
            "and not c.admits(t,x,'LIGHTWEIGHT','CLOSED') "
            "for t in c.tickers for x in c.source_ids);"
            "assert not c.admits('UNLISTED','corporate_ir_press_releases',"
            "'LIGHTWEIGHT','REALTIME');"
            "print('BIOPHARMA_FAST_LANE_OK')"
        )
        candidate["checks"] = [["docker", "exec", name, "python", "-c", check]]
        manifest = dict(
            commit=args.commit,
            compose_command=state["compose_base_command"],
            components={role: candidate},
        )
        owner.atomic(receipt / "manifest.private.json", manifest)
        owner.reconcile = lambda *_: {"deferred": "normal host resource timer"}
        owner.deploy(args.root, state, manifest)
        installed = json.loads((args.root / "compose.current.json").read_bytes())
        expected = copy.deepcopy(config)
        expected["services"][role]["environment"][KEY] = after
        assert installed == expected
        owner.atomic(
            receipt / "accepted.json",
            dict(
                commit=args.commit, tickers=TICKERS, image=info["Image"], before=before, after=after
            ),
        )
        print("BIOPHARMA_TICKER_RELEASE_ACCEPTED", flush=True)


if __name__ == "__main__":
    main()
