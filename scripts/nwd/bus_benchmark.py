"""Isolated paired Bus replay. External networking must be disabled by the container."""

import asyncio
import json
import os
import resource
import statistics
import time
from pathlib import Path

from doxagent.content_enrichment.service import ContentEnrichmentHub
from doxagent.message_bus_v2.live import LiveDeliveryWorker, LiveQueue
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService, TickerMonitoringTerms
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import RawMessageInput, utc_now
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.monitoring.media_enrichment import MediaExtractionResult


async def main():
    mode = os.environ.get("NWD_BENCH_MODE", "baseline")
    repo = MessageBusV2Repository("/tmp/nwd-bench/bus.sqlite3")
    bus = MessageBusV2Service(repo, enrichment_queue_enabled=True)
    bus.bootstrap()
    bus.start_ticker("MU")
    source = bus.require_source("businesswire_massive").model_copy(
        update={"delivery_mode": "production"}
    )
    repo.save_source(source)
    from doxagent.message_bus_v2.schema import UpdateActor

    revision = MonitoringTermsService(repo).apply(
        TickerMonitoringTerms.model_validate(
            dict(
                ticker="MU",
                expected_revision=0,
                l1_concepts=[dict(concept_id="micron", expressions={"en": "Micron"})],
                l2={"en": {"groups": [{"id": "company", "any": [{"literal": "Micron"}]}]}},
                massive_l2={"en": {"groups": [{"id": "company", "any": [{"literal": "Micron"}]}]}},
                definition={"relevant": "Micron", "irrelevant": "Other topics"},
            )
        ),
        actor="benchmark",
    )
    binding = bus.configure_binding(
        ticker="MU",
        source_id=source.source_id,
        actor=UpdateActor.SYSTEM,
        streaming={"publication_mode": "immediate"},
    )
    if mode == "enabled":
        from doxagent.nwd.bus import reconcile
        from doxagent.nwd.repository import NwdRepository
        from doxagent.persistent_runtime_v2.journal import RuntimeJournal

        r = NwdRepository(RuntimeJournal("/tmp/nwd-bench/runtime.sqlite3"))
        r.configure({"enabled": True}, 0)
        reconcile(r, repo, r.config())
    bus.live_queue = LiveQueue(bus)
    # The running shared production DB has these columns from the Collector migration.
    # Its older Bus image alone cannot provision a fresh current DispatchStore schema.
    with repo.transaction() as db:
        columns = {r[1] for r in db.execute("PRAGMA table_info(live_deliveries)")}
        for name, sql_type in [
            ("processing_started_at", "TEXT"),
            ("processing_input_revision", "INTEGER"),
        ]:
            if name not in columns:
                db.execute("ALTER TABLE live_deliveries ADD COLUMN " + name + " " + sql_type)
    live = bus.live_queue.repository
    source_articles = json.loads(
        Path("/opt/nwd/docs/evidence/nwd-development-20261222/hour-articles.json").read_text(
            encoding="utf-8-sig"
        )
    )["articles"]
    if os.environ.get("NWD_BENCH_DEBUG"):
        source_articles = source_articles[:2]

    class Extractor:
        calls = 0
        body = ""

        async def extract(self, record):
            self.calls += 1
            return MediaExtractionResult(
                record=record,
                content=self.body,
                final_url=record.url,
                diagnostics={"outcome": "FULL"},
                attempts=(),
            )

    extractor = Extractor()
    hub = ContentEnrichmentHub(repo, bus, extractor=extractor)
    worker = LiveDeliveryWorker(bus)
    targets = [(binding.binding_id, "MU", revision)]
    if mode == "enabled":
        targets.append(("NWD:" + source.source_id, "NWD", 0))
    times, normal_times, last_offset = [], [], 0
    cpu = time.process_time()
    try:
        for index, article in enumerate(source_articles):
            data = article.get("result") or article["message"]
            extractor.body = "Micron Technology announces this synthetic replay. " + (
                data.get("body") or "Routine disclosure with no new commercial facts."
            )
            message = RawMessageInput(
                title="Micron: " + (data.get("title") or str(index)),
                body=extractor.body,
                url=f"https://www.businesswire.com/news/home/{index}/en/benchmark",
                source="Business Wire",
                published_at=utc_now(),
                raw_payload={},
                metadata={"publication_time_precision": "second", "language": "en"},
            )
            started = time.perf_counter()
            observed = utc_now()
            rows = live.prepare_input(
                source, targets, [message], observed_at=observed.isoformat(), unit="HEAD"
            )
            live.accept(rows)
            await hub.run_once()
            await worker.run_available()
            if os.environ.get("NWD_BENCH_DEBUG") and index == 0:
                await asyncio.sleep(5.1)
                for row in live.deliveries("PENDING"):
                    try:
                        msg, src, target, found = worker._prepare(row)
                        await worker.publish(row, src, target, msg)
                    except Exception:
                        import traceback

                        traceback.print_exc()
            times.append((time.perf_counter() - started) * 1000)
            for item in repo.read_stream("MU", after_offset=last_offset, limit=2):
                last_offset = item.item.stream_offset
                normal_times.append((item.item.published_at - observed).total_seconds() * 1000)
        # Warm-up/cold imports are reported separately.
        sample = sorted(times[1:])
        normal = sorted(normal_times[1:])
        assert len(normal_times) > 0, "benchmark did not exercise ordinary publications"
        with repo._connect() as db:
            diagnostic = {
                table: db.execute("SELECT count(*) FROM " + table).fetchone()[0]
                for table in ("raw_messages", "standard_messages", "stream_items", "buffer_entries")
            }
            diagnostic["dispatch"] = [
                tuple(row)
                for row in db.execute("SELECT targets_json FROM live_dispatch_batches LIMIT 1")
            ]
            diagnostic["negative"] = [
                tuple(row)
                for row in db.execute("SELECT targets_json FROM live_negative_facts LIMIT 1")
            ]
            diagnostic["raw"] = [
                json.loads(row[0]).get("bootstrap_suppressed")
                for row in db.execute("SELECT data_json FROM raw_messages LIMIT 1")
            ]
        print(
            json.dumps(
                dict(
                    mode=mode,
                    diagnostic=diagnostic,
                    articles=len(times),
                    extractor_calls=extractor.calls,
                    normal_publications=len(repo.read_stream("MU", limit=200)),
                    nwd_publications=len(repo.read_stream("NWD", limit=200)),
                    cpu_seconds=round(time.process_time() - cpu, 3),
                    peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    first_ms=round(times[0], 3),
                    normal_p50_ms=round(statistics.median(normal), 3),
                    normal_p95_ms=round(normal[int(0.95 * (len(normal) - 1))], 3),
                    p50_ms=round(statistics.median(sample), 3),
                    p95_ms=round(sample[int(0.95 * (len(sample) - 1))], 3),
                    storage=bus.storage.metrics,
                )
            )
        )
    finally:
        await hub.close()


if __name__ == "__main__":
    asyncio.run(main())
