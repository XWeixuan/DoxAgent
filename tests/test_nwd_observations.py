"""A rejected observation constrains freshness without occupying a delivery."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from time import time
from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2.publisher_deduplication import PublisherDeduplication
from doxagent.message_bus_v2.schema import utc_now
from doxagent.nwd.bus import capture, observations, process
from doxagent.nwd.dedup import NwdDeduplication
from doxagent.nwd.observations import Observations, proof
from tests.test_nwd import message, securities
from tests.test_nwd_dedup import PR, SLUG, source

ACCESS = "access_newswire_massive"
GLOBE = "globenewswire_massive"
IBKR = "ibkr_broadtape_press"
TITLE = (
    "Moderna and Recordati Announce Positive Results from Pivotal Study "
    "of mRNA-3927 in Propionic Acidemia"
)
BASE = datetime(2026, 12, 24, 16, tzinfo=UTC)
DATA = "Study NCT04159103 showed 54% and 52% reductions. " + "Study details. " * 60


def article(sid, stamp, body=DATA, title=TITLE, **attrs):
    md = {
        "language": "en",
        "publication_time_precision": "second",
        "v2_body_completion": {"succeeded": True},
        "media_enrichment": {"outcome": "FULL"},
    }
    if sid == IBKR:
        md.update(provider="ibkr", publication_time_precision="minute")
    return message().model_copy(
        update={
            "source": sid,
            "ticker": "NWD",
            "published_at": stamp,
            "body": body,
            "url": f"https://example.org/{sid}/article",
            "metadata": md,
            "title": title,
            **attrs,
        }
    )


def item(m, full=True, mode="production"):
    return proof(m, m.source, mode, m.published_at + timedelta(seconds=5), full=full)


@pytest.mark.parametrize("seconds", [60, 90])
@pytest.mark.parametrize("header", [False, True])
def test_mrna_publication_inherited_across_different_carriers(seconds, header):
    history = Observations()
    a = article(
        ACCESS,
        BASE,
        "CAMBRIDGE, MA AND MILAN, IT / ACCESS Newswire / December 24, 2026 / α " + DATA,
    )
    history.remember(item(a, not header))
    for sid, offset, text in [
        (IBKR, 660, "<alpha> https://www.globenewswire.com/Tracker?data=a_bc= "),
        (GLOBE, 721, "α "),
    ]:
        incoming = item(
            article(
                sid,
                BASE + timedelta(seconds=offset),
                "CAMBRIDGE, MA / MILAN, ITALY / December 24, 2026 / " + text + DATA,
            )
        )
        history.remember(incoming)
        clock = history.effective(incoming)
        assert clock.lower == BASE
        assert clock.admission(BASE + timedelta(seconds=seconds), seconds) is None
        assert clock.admission(incoming.seen, seconds) == "EXPIRED"


@pytest.mark.parametrize(
    "body",
    [
        DATA.replace("54%", "5.4%"),
        DATA.replace("showed", "did not show"),
        DATA + "The FDA has placed the program on hold.",
        DATA.replace("52%", "-52%"),
    ],
)
def test_different_version_survives_both_observation_and_published_gates(body):
    old, new = article(ACCESS, BASE), article(GLOBE, BASE + timedelta(minutes=12), body)
    history = Observations()
    history.remember(item(old, False))
    history.remember(item(old))
    assert history.effective(item(new)).lower == new.published_at
    for engine in [NwdDeduplication(), PublisherDeduplication()]:
        first, second = engine.features(old, source(ACCESS)), engine.features(new, source(GLOBE))
        engine.remember(first, "original", time())
        assert bool(engine.check(second)[0]) == (type(engine) is PublisherDeduplication)
        engine.remember(second, "changed", time())
        assert engine.check(first)[0]


def test_generic_title_header_prn_distinct_id_and_delivery_scope_do_not_poison():
    history = Observations()
    history.remember(
        item(
            article(ACCESS, BASE, url="https://example.org/news/other", title="Quarterly results"),
            False,
        )
    )
    later = article(GLOBE, BASE + timedelta(minutes=12), title="Quarterly results")
    assert history.effective(item(later)).lower == later.published_at
    first = article(ACCESS, BASE, url=PR + SLUG + "-302973861.html")
    second = article(GLOBE, later.published_at, url=PR + SLUG + "-302973862.html")
    history.remember(item(first, False))
    assert history.effective(item(second)).lower == later.published_at
    history.remember(item(first))
    assert history.effective(item(second, mode="test")).lower == later.published_at
    for field, value in [("body_access_scope", "restricted"), ("language", "fr")]:
        m = second.model_copy(update={"metadata": {**second.metadata, field: value}})
        assert history.effective(item(m)).lower == later.published_at


def test_parallel_capture_retries_and_ttl():
    now = [1.0]
    history = Observations(cap=8, ttl=12, clock=lambda: now[0])
    first = item(article(ACCESS, BASE))
    last = item(article(GLOBE, BASE + timedelta(minutes=12)))
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(history.remember, [last, first, last, first] * 32))
    assert len(history.rows) == 2
    assert history.effective(last).lower == BASE
    now[0] += 13
    assert history.effective(last).lower == last.clock.lower
    for i in range(30):
        history.remember(item(article(ACCESS, BASE + timedelta(seconds=i))))
    assert len(history.rows) == 8
    assert all(len(bucket) <= 8 for bucket in history.index.values())


def test_unknown_time_only_bounds_public_clock_and_wire_waits_for_commit():
    repo = SimpleNamespace()
    src = SimpleNamespace(source_id=IBKR, delivery_mode="production", content_language="en")
    m = article(IBKR, BASE, publication_time_basis="UNKNOWN_FIRST_SEEN")
    pending = []
    capture(repo, m, src, BASE.isoformat(), pending)
    history = observations(repo)
    assert not history.rows
    assert history.effective(pending[0][1]) is None
    history.remember(pending[0][1])
    incoming = item(article(GLOBE, BASE + timedelta(minutes=12)))
    assert history.effective(incoming).deadline(60) == BASE + timedelta(seconds=60)


async def test_regex_rejection_does_not_consume_fresh_delivery():
    import asyncio

    outputs = []

    async def decision(_, row, status, **kwargs):
        outputs.append(kwargs["error"])

    async def publish(row, src, binding, m):
        outputs.append(m.metadata["nwd"]["publication"]["lower"])

    repo = SimpleNamespace(_nwd_securities=securities())
    worker = SimpleNamespace(
        bus=SimpleNamespace(repository=repo, storage=SimpleNamespace(cpu=asyncio.to_thread)),
        _cpu_slots=asyncio.Semaphore(1),
        _decision=decision,
        publish=publish,
    )
    stamp = utc_now() - timedelta(seconds=15)
    for sid, title, age in [
        (ACCESS, "Shareholder alert Micron", 0),
        (GLOBE, "Micron announces a clinical update", 10),
        (IBKR, "Micron announces a clinical update", 11),
    ]:
        m = article(
            sid,
            stamp + timedelta(seconds=age),
            title=title,
            body="Micron announces results. " + DATA,
        )
        await process(
            worker,
            {"first_seen_at": utc_now().isoformat()},
            source(sid),
            SimpleNamespace(source_parameters={}),
            m,
            [],
        )
    assert outputs[0] == "NWD_NEGATIVE_SOLICITATION"
    assert outputs[1:] == [stamp.isoformat().replace("+00:00", "Z")] * 2
    assert not hasattr(repo, "_nwd_dedup")


def test_zero_target_and_late_observation_invalidate_only_prepared_copy(tmp_path):
    from doxagent.message_bus_v2.live import LiveQueue
    from doxagent.nwd.bus import reconcile
    from tests.test_content_enrichment_hub import _setup
    from tests.test_nwd import repository

    repo, bus, _, _ = _setup(tmp_path)
    r = repository(tmp_path)
    reconcile(r, repo, r.config())
    live = LiveQueue(bus).repository
    history = observations(repo)
    now = utc_now()
    copy = item(article(GLOBE, now))
    row = {
        "ticker": "NWD",
        "_nwd_observation": (history, copy, 90, history.stamp(copy), history.effective(copy)),
    }
    prepared = {"row": row}
    s = bus.require_source(ACCESS).model_copy(update={"delivery_mode": "production"})
    rows = live.prepare_input(
        s,
        [("NWD:" + ACCESS, "NWD", 0)],
        [article(ACCESS, now - timedelta(minutes=12), body="")],
        observed_at=now.isoformat(),
        unit="HEAD",
    )
    assert rows == []
    assert live.publish(prepared) is False
    assert history.effective(copy).admission(now, 90) == "EXPIRED"
    assert repo.read_stream("NWD") == []


def test_prn_declared_different_ids_do_not_override_material_change():
    old = article(ACCESS, BASE, url=PR + SLUG + "-302973861.html")
    changed = article(
        GLOBE,
        BASE + timedelta(minutes=5),
        DATA.replace("54%", "45%"),
        url=PR + SLUG + "-302973862.html",
    )
    changed.metadata["media_enrichment"]["publisher_release_urls"] = [old.url]
    history = Observations()
    history.remember(item(old))
    assert history.effective(item(changed)).lower == changed.published_at
    clean = changed.model_copy(update={"body": DATA})
    assert history.effective(item(clean)).lower == BASE


def test_cold_header_restores_only_the_matching_existing_body(tmp_path):
    import sqlite3

    db = sqlite3.connect(tmp_path / "test.sqlite")
    db.execute(
        "CREATE TABLE live_articles(article_key TEXT PRIMARY KEY, title, url, source_id,"
        "delivery_mode, first_seen_at, result_ref, input_ref)"
    )
    db.execute("CREATE INDEX live_article_observed ON live_articles(first_seen_at, article_key)")
    old = article(ACCESS, BASE)
    db.execute(
        "INSERT INTO live_articles VALUES(?,?,?,?,?,?,?,?)",
        ("a", old.title, old.url, ACCESS, "production", BASE.isoformat(), "body", "raw"),
    )
    reads = []

    def load(ref):
        reads.append(ref)
        return old.model_dump(mode="json")

    live = SimpleNamespace(bus=SimpleNamespace(_connect=lambda: db), load=load)
    history = Observations(clock=lambda: BASE.timestamp() + 730)
    history.warm(live)
    assert not reads
    m = item(article(GLOBE, BASE + timedelta(minutes=12)))
    history.restore(live, m)
    history.restore(live, m)
    assert reads == ["body"]
    assert history.effective(m).lower == BASE
    db.close()


def test_commit_stamp_ignores_unrelated_captures_and_changes_on_header_upgrade():
    history = Observations()
    m = article(GLOBE, BASE + timedelta(minutes=12))
    fresh = item(m)
    history.remember(fresh)
    version = history.stamp(fresh)
    history.remember(
        item(
            article(
                ACCESS,
                BASE,
                url="https://example.org/news/other",
                title="New topic",
                body="Other facts",
            )
        )
    )
    assert history.stamp(fresh) == version
    early = article(ACCESS, BASE, body=DATA + "Updated result.")
    history.remember(item(early, False))
    candidate = history.stamp(fresh)
    assert candidate != version
    history.remember(item(early))
    assert history.stamp(fresh) != candidate
    assert history.effective(fresh).lower == m.published_at
