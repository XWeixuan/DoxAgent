import importlib.util
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir
from doxagent.message_bus_v2.energy_catalog import SOURCES as ENERGY
from doxagent.message_bus_v2.materials_parsers import parse_nist
from doxagent.message_bus_v2.public_listing import RECIPES as HTTP_RECIPES
from doxagent.message_bus_v2.public_listing import parse_listing
from doxagent.message_bus_v2.quantum_sources import (
    CATALOG,
    SOURCES,
    initial_sources,
    subscription_ids,
)
from doxagent.message_bus_v2.rss_http_race import RECIPES as RACE_RECIPES
from doxagent.message_bus_v2.technology_sources import source_specs

RECIPES = {**HTTP_RECIPES, "quantum_insider": RACE_RECIPES["quantum_insider"]}

FIX = Path(__file__).parent / "fixtures/quantum"
NOW = datetime(2026, 12, 5, 23, tzinfo=UTC)


@pytest.mark.asyncio
async def test_qci_dynamic_html_does_not_repeat_old_articles_but_real_updates_do():
    from lxml import html

    from doxagent.message_bus_v2.collection_plane.worker import Collector
    from doxagent.message_bus_v2.corporate_ir.http import Capture
    from doxagent.message_bus_v2.fintech_extract import rsc_data, walk

    spec = next(s for s in initial_endpoints() if s.endpoint_id == "qubt.press")
    raw = (FIX / "qubt-year.html").read_text(encoding="utf8")
    first = next(
        r
        for r in walk(rsc_data(html.fromstring(raw)))
        if isinstance(r.get("updatedAt"), int) and "/2026/" in r.get("url", "")
    )
    changed = raw.replace(str(first["updatedAt"]), str(first["updatedAt"] + 60000))
    captures = [
        Capture(200, spec.entry_url, body, {}, len(body))
        for body in [raw, raw + "\n<!-- dynamic shell -->", changed]
    ]

    @asynccontextmanager
    async def lock(*args):
        yield

    adapter = SimpleNamespace(
        endpoint_lock=lock, http=SimpleNamespace(fetch=AsyncMock(side_effect=captures))
    )
    collector = object.__new__(Collector)
    binding = SimpleNamespace(binding_id="QUBT:corporate_ir_press_releases")
    first = await collector.ir(adapter, spec, binding, {})
    second = await collector.ir(adapter, spec, binding, first.next_checkpoint)
    third = await collector.ir(adapter, spec, binding, second.next_checkpoint)
    assert len(first.messages) == 28
    assert not second.messages
    assert len(third.messages) == 1
    assert third.messages[0].publication_time_basis == "UNKNOWN_FIRST_SEEN"
    assert third.messages[0].raw_payload["updated_at"]


def test_ir_fingerprint_preserves_existing_dated_release_contract():
    from doxagent.message_bus_v2.corporate_ir.parsers import listing_fingerprint
    from doxagent.message_bus_v2.schema import canonical_json, sha256_text

    spec = next(s for s in initial_endpoints() if s.endpoint_id == "laes.press")
    rows, _ = parse_ir(spec, (FIX / "laes.html").read_text(encoding="utf8"))
    m = rows[0]
    assert listing_fingerprint(m) == sha256_text(
        canonical_json({"title": m.title, "published": m.published_at, "raw": m.raw_payload})
    )


@pytest.mark.parametrize(
    "sid,index,file,count",
    [
        ("nsa_press_releases", 0, "nsa.html", 10),
        ("doe_genesis_news", 0, "doe-post.html", 10),
        ("frontier_ai_labs", 0, "anthropic.html", 36),
        ("frontier_ai_labs", 1, "openai-post.html", 9),
        ("frontier_ai_labs", 2, "quantum-google-api.json", 2),
        ("cyberscoop_news", 0, "cyber-api.json", 2),
        ("sett_actualidad", 0, "sett-small.json", 2),
        ("wisekey_press_releases", 0, "wisekey-post.html", 10),
        ("poet_ciena_press_releases", 0, "poet.html", 8),
        ("poet_ciena_press_releases", 1, "ciena.html", 59),
        ("photonics_news", 0, "quantum-photonics-feed.xml", 2),
        ("quantum_insider", 0, "tqi-post.json", 2),
        ("quantum_insider", 3, "tqi-security-api.json", 2),
    ],
)
def test_real_publisher_contracts(sid, index, file, count):
    rows = parse_listing(
        RECIPES[sid][index], source_specs()[sid], (FIX / file).read_text(encoding="utf8"), NOW
    )
    assert len(rows) == count
    assert len({m.url for m in rows}) == count
    assert all(source_specs()[sid].accepts(m.url) for m in rows)


def test_civil_dates_and_native_exact_clocks():
    for sid, index, file in [
        ("nsa_press_releases", 0, "nsa.html"),
        ("frontier_ai_labs", 1, "openai-post.html"),
    ]:
        rows = parse_listing(
            RECIPES[sid][index], source_specs()[sid], (FIX / file).read_text(), NOW
        )
        assert {m.publication_time_basis for m in rows} == {"DATE"}
    rows = parse_listing(
        RECIPES["frontier_ai_labs"][2],
        SOURCES["frontier_ai_labs"],
        (FIX / "quantum-google-api.json").read_text(encoding="utf8"),
        NOW,
    )
    assert rows[0].publication_time_basis == "EXACT"
    assert rows[0].raw_payload["native_html"]


def test_qci_complete_year_and_modification_not_publication():
    spec = next(s for s in initial_endpoints() if s.endpoint_id == "qubt.press")
    rows, _ = parse_ir(spec, (FIX / "qubt-year.html").read_text(encoding="utf8"))
    assert len(rows) == 28  # The root page exposes only three per year.
    assert {m.publication_time_basis for m in rows} == {"UNKNOWN_FIRST_SEEN"}
    assert all(m.metadata["publication_time_precision"] == "unknown" for m in rows)
    assert all("/news/press-releases/2026/" in m.url for m in rows)


def test_sealsq_and_nist_pqc_dates():
    spec = next(s for s in initial_endpoints() if s.endpoint_id == "laes.press")
    rows, _ = parse_ir(spec, (FIX / "laes.html").read_text(encoding="utf8"))
    assert len(rows) == 12
    assert rows[0].publication_time_basis == "DATE"
    rows = parse_nist(
        ENERGY["nist_news"], (FIX / "nist-us.html").read_text(encoding="utf8"), ENERGY["nist_news"].urls[-1], NOW
    )
    assert rows and rows[0].publication_time_basis == "DATE"
    assert "/News/2026/" in rows[0].url


def test_one_collection_independent_entries_and_no_browser():
    assert len(CATALOG) == 8
    assert len(RECIPES["frontier_ai_labs"]) == 3
    assert len(RECIPES["poet_ciena_press_releases"]) == 2
    assert len(RECIPES["quantum_insider"]) == 4
    assert all(s.adapter_ref == "builtin:technology_public@1" for s in initial_sources())
    assert all(s.default_polling_config.target_interval_seconds == 20 for s in initial_sources())
    assert all(
        not r.fresh_query and r.max_age_seconds is None and r.cache_diagnostic_only
        for s in CATALOG
        for r in RECIPES[s.source_id]
    )
    assert SOURCES["sett_actualidad"].language == "es"
    assert SOURCES["poet_ciena_press_releases"].accepts("https://www.blueplanet.com/news/release")
    assert not SOURCES["frontier_ai_labs"].accepts("https://openai.com.attacker.example/x")


def test_approved_portfolios_exclusions_and_specific_owners():
    from doxagent.message_bus_v2.manifests import initial_sources as manifests

    sources = manifests()
    q = subscription_ids(sources, "QUBT")
    laes = subscription_ids(sources, "LAES")
    assert "barrons_ticker_news" in q and "barrons_ticker_news" not in laes
    for ids in [q, laes]:
        assert not ids & {
            "reuters_site_search",
            "investing_ticker_news",
            "investorshub_ticker_news",
        }
        assert {"yahoo_finance_news", "nsa_press_releases", "corporate_ir_press_releases"} <= ids
    assert {"sett_actualidad", "wisekey_press_releases"} <= laes
    assert not {"sett_actualidad", "wisekey_press_releases"} & q
    assert {"photonics_news", "poet_ciena_press_releases"} <= q
    assert not {"photonics_news", "poet_ciena_press_releases"} & laes


def test_configuration_preserves_terms_states_and_is_idempotent(tmp_path):
    from doxagent.message_bus_v2.manifests import initial_sources as manifests
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service

    p = Path(__file__).parents[1] / "scripts/ops/configure_quantum_expansion.py"
    spec = importlib.util.spec_from_file_location("quantum_config", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    repo = MessageBusV2Repository(tmp_path / "bus.db")
    bus = MessageBusV2Service(repo)
    try:
        for s in manifests():
            bus.register_source(s)
        first = mod.configure(bus)
        sources = [s.model_dump(mode="json") for s in repo.list_sources()]
        bindings = [
            b.model_dump(mode="json")
            for t in ["LAES", "QUBT", "IONQ"]
            for b in repo.list_bindings(ticker=t)
        ]
        assert mod.configure(bus) == first
        assert sources == [s.model_dump(mode="json") for s in repo.list_sources()]
        assert bindings == [
            b.model_dump(mode="json")
            for t in ["LAES", "QUBT", "IONQ"]
            for b in repo.list_bindings(ticker=t)
        ]
        assert first["LAES"]["waiting_for_terms"]
        assert not repo.get_binding("LAES:frontier_ai_labs").enabled
        assert repo.get_binding("LAES:corporate_ir_press_releases").source_parameters[
            "endpoint_ids"
        ] == ["laes.press"]
        assert repo.get_ticker_state("LAES") is None
    finally:
        repo.close()


async def test_qci_new_year_uses_landing_page_until_first_release(monkeypatch):
    from doxagent.message_bus_v2.collection_plane.worker import Collector
    from doxagent.message_bus_v2.corporate_ir.http import Capture

    spec = next(s for s in initial_endpoints() if s.endpoint_id == "qubt.press")
    old = (FIX / "qubt-year.html").read_text(encoding="utf8")
    current = old.replace("/2026/", "/2027/")
    now = [NOW]
    monkeypatch.setattr("doxagent.message_bus_v2.collection_plane.worker.utc_now", lambda: now[0])
    calls = []
    pages = iter([old, old, old, current, current])

    async def fetch(source, headers=None, url=None):
        calls.append((source.entry_url, headers))
        text = next(pages)
        return Capture(200, source.entry_url + ("/2026" if url else ""), text, {"etag": "old"}, len(text))

    @asynccontextmanager
    async def lock(*args):
        yield

    adapter = SimpleNamespace(endpoint_lock=lock, http=SimpleNamespace(fetch=fetch))
    collector = object.__new__(Collector)
    binding = SimpleNamespace(binding_id="QUBT:corporate_ir_press_releases")
    cp = {}
    for year, expected in [(2026, 28), (2026, 0), (2027, 0), (2027, 28), (2027, 0)]:
        now[0] = NOW.replace(year=year)
        result = await collector.ir(adapter, spec, binding, cp)
        assert len(result.messages) == expected
        cp = result.next_checkpoint
    assert [url.removeprefix(spec.entry_url) for url, _ in calls] == ["", "/2026", "", "", "/2027"]
    assert calls[1][1] and all(not calls[i][1] for i in (2, 4))
