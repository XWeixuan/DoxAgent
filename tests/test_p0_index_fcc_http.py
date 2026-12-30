"""P0 recovery: real publisher-client generations and unchanged collection scope."""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2 import index_changes
from doxagent.message_bus_v2.space_http import fetch_listing
from doxagent.message_bus_v2.space_sources import FCC_QUERIES, endpoint_recipes, initial_sources
from doxagent.message_bus_v2.technology_sources import TechnologyHttp, TechnologySource


def test_nasdaq_keeps_two_independent_routes_and_body_uses_verified_exit():
    recipes = index_changes.listing_recipes()[index_changes.ID]
    ir, gnw = recipes[1:]
    assert ir.method == "POST" and ir.route == "nl-standard-2"
    assert gnw.url == index_changes.GNW_HTTP and gnw.route == "direct"
    assert index_changes.body_spec("https://ir.nasdaq.com/news-releases/news-release-details/test").route == ir.route
    assert index_changes.initial_source().default_polling_config.target_interval_seconds == 20


class Session:
    def __init__(self, statuses, requests):
        self.statuses, self.requests, self.closed = statuses, requests, False
        self.broken = False

    async def request(self, method, url, **kwargs):
        self.requests.append((method, url))
        kwargs["content_callback"](b'{"filing": []}')
        return SimpleNamespace(status_code=self.statuses.pop(0), headers={}, elapsed=timedelta(milliseconds=1))

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_ecfs_denial_stays_visible_and_next_scheduled_poll_gets_new_generation():
    source = next(s for s in initial_sources() if s.source_id == "fcc_space_filings")
    recipe = next(r for r in endpoint_recipes(source, SimpleNamespace(source_parameters=FCC_QUERIES["ASTS"])) if r.parser == "space_fcc_ecfs")
    spec = TechnologySource(source.source_id, "FCC", "ecfsapi.fcc.gov", (recipe.url,), (), route=recipe.route)
    http = TechnologyHttp()
    sessions, requests, statuses = [], [], [403, 200, 403, 403]
    def factory():
        session = Session(statuses, requests)
        sessions.append(session)
        return session
    http.clients.factory = factory
    adapter = SimpleNamespace(http=http, _fetch=http.fetch)
    try:
        denied = await fetch_listing(adapter, recipe, spec, {}, None)
        assert denied.status == 403 and len(requests) == 1  # No immediate retry/masked success.
        recovered = await fetch_listing(adapter, recipe, spec, {}, None)
        assert recovered.status == 200 and len(requests) == 2 and len(sessions) == 2
        # A real deny is not permission for session churn every normal 20s poll.
        for _ in range(2):
            assert (await fetch_listing(adapter, recipe, spec, {}, None)).status == 403
        assert len(sessions) == 2 and len(requests) == 4
    finally:
        await http.close()


def test_fcc_query_scope_cadence_and_other_entry_routes_are_preserved():
    source = next(s for s in initial_sources() if s.source_id == "fcc_space_filings")
    assert source.default_polling_config.target_interval_seconds == 20
    for ticker in ("ASTS", "RKLB"):
        recipes = endpoint_recipes(source, SimpleNamespace(source_parameters=FCC_QUERIES[ticker]))
        assert len(recipes) == 6
        assert [(r.parser, r.route, r.transport) for r in recipes] == [
            ("space_fcc_edocs", "sg-standard-1", "curl"),
            ("space_fcc_edocs", "sg-standard-1", "curl"),
            ("space_fcc_ecfs", "us-standard-5", "curl"),
            ("space_fcc_ecfs", "us-standard-5", "curl"),
            ("space_fcc_icfs", "us-standard-5", "curl"),
            ("space_fcc_icfs", "us-standard-5", "curl"),
        ]
