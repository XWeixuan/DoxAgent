"""Offline checks against the exact candidate image, including a real heartbeat."""
import asyncio
import contextlib
import inspect
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from doxagent.content_enrichment.quality import choose_candidate, inspect_html

async def main():
    results = {}
    baseline = json.loads(Path(sys.argv[2]).read_text()) if len(sys.argv) > 2 else []
    for sample in baseline:
        result = sample.get("result", {})
        if sample["site"] not in {"investing", "newsfile", "prnewswire"} or not result.get("body"):
            continue
        info = inspect_html(result["body"], result.get("final_url") or sample["url"], "")
        candidate, quality, reason = choose_candidate(info, "")
        if sample["site"] == "investing":
            assert candidate is None and reason == "subscription_required"
        else:
            assert candidate and quality in {"FULL", "SHORT_FULL"}, (sample["site"], reason)
        results[sample["site"]] = dict(quality=quality, reason=reason, chars=len(candidate.text) if candidate else 0)
    if sys.argv[1] == "v2-content-enrichment":
        from doxagent.message_bus_v2.live_repository import LiveRepository
        from doxagent.content_enrichment.service import ContentEnrichmentHub
        assert "fetch_round" in inspect.signature(LiveRepository.renew).parameters
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "lease.sqlite3"
            with sqlite3.connect(database) as c:
                c.execute("create table live_articles(article_key text,claim_token text,state text,lease_until text,execution_spent_ms int,budget_checkpoint text,fetch_round int)")
                c.execute("insert into live_articles values('a','current','FETCHING',null,1000,null,1)")
            @contextlib.contextmanager
            def transaction():
                with sqlite3.connect(database) as c:
                    yield c
            async def call(operation, *args, **kwargs):
                kwargs.pop("_lane_priority", None)
                return await asyncio.to_thread(operation, *args, **kwargs)
            bus = SimpleNamespace(transaction=transaction, storage=SimpleNamespace(call=call))
            live = LiveRepository.__new__(LiveRepository)
            live.bus = bus
            hub = ContentEnrichmentHub.__new__(ContentEnrichmentHub)
            hub.bus = bus
            hub.live = SimpleNamespace(repository=live)
            job = SimpleNamespace(claim_token="current", article_id="a", owner_kind="live_article", fetch_round=1)
            budget = SimpleNamespace(spent_ms=6543, stage_checkpoint=None, fetch_round=3)
            task = asyncio.create_task(hub._renew(job, budget))
            try:
                await asyncio.sleep(21)
                assert not task.done(), repr(task.exception()) if task.done() else ""
                with sqlite3.connect(database) as c:
                    spent, rounds, deadline = c.execute("select execution_spent_ms,fetch_round,lease_until from live_articles").fetchone()
                assert spent == 6543 and rounds == 3 and deadline
                try:
                    live.renew("a", "expired", fetch_round=4)
                except RuntimeError as exc:
                    assert str(exc) == "enrichment_lease_lost"
                else:
                    raise AssertionError("stale claim accepted")
                results["lease"] = dict(heartbeat_seconds=21, spent_ms=spent, fetch_round=rounds, stale_claim_rejected=True)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    print(json.dumps(results))

if __name__ == "__main__":
    asyncio.run(main())
