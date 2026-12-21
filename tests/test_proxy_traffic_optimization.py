import asyncio
import gzip
from dataclasses import replace
from pathlib import Path

import pytest

from doxagent.message_bus_v2.corporate_ir.http import Capture as WireCapture, PublicHttp
from doxagent.message_bus_v2.rss_http_race import execute, poll, RECIPES
from doxagent.message_bus_v2.schema import PollResult
from doxagent.message_bus_v2.technology_sources import SOURCES, TechnologyHttp, parse_listing
from tests.test_rss_http_race import context, response


def register_context(**kwargs):
    ctx = context(**kwargs)
    return ctx.model_copy(update={"source": ctx.source.model_copy(update={
        "source_id": "register_software_cloud_security"})})


def wire(raw, encoding="gzip"):
    return WireCapture(200, SOURCES["quantum_zeitgeist"].urls[0], "", {
        "content-encoding": encoding, "content-type": "application/rss+xml; charset=utf-8"
    }, len(raw), raw)


async def test_qz_post_keeps_parser_identity_dates_and_uses_one_compressed_request(monkeypatch):
    raw = (Path(__file__).parent / "fixtures/technology_sources/quantum_zeitgeist.xml").read_bytes()
    calls = []

    def read(url, headers, proxy, **kwargs):
        calls.append((url, headers, proxy, kwargs))
        return wire(gzip.compress(raw))

    monkeypatch.setattr(PublicHttp, "_stdlib_read", read)
    spec = SOURCES["quantum_zeitgeist"]
    capture = await TechnologyHttp().fetch(spec.urls[0], spec, method="POST")
    assert len(calls) == 1
    assert calls[0][1]["Accept-Encoding"] == "gzip"
    assert calls[0][3] == {"method": "POST", "binary": True}
    assert capture.text.encode() == raw
    before = parse_listing(spec, raw.decode(), spec.urls[0], context().requested_at)
    after = parse_listing(spec, capture.text, spec.urls[0], context().requested_at)
    assert [(m.url, m.published_at, m.raw_payload) for m in before] == [
        (m.url, m.published_at, m.raw_payload) for m in after]


@pytest.mark.parametrize("encoded", [False, True])
def test_gzip_decoder_handles_identity_fallback_and_binary(encoded):
    raw = b"\x00\xffpublic-bytes"
    capture = wire(gzip.compress(raw) if encoded else raw, "gzip" if encoded else "identity")
    assert TechnologyHttp._decode_public_gzip(capture, binary=True).raw_bytes == raw


def test_gzip_decoder_rejects_expansion_beyond_existing_limit_and_corruption():
    with pytest.raises(ValueError, match="exceeds_4mib"):
        TechnologyHttp._decode_public_gzip(wire(gzip.compress(b"x" * (4 * 1024 * 1024 + 1))))
    with pytest.raises((OSError, EOFError)):
        TechnologyHttp._decode_public_gzip(wire(b"invalid-gzip"))


@pytest.mark.parametrize("source_id,method", [("other_source", "POST"), ("quantum_zeitgeist", "GET")])
async def test_other_urllib_source_preserves_original_encoding_behavior(monkeypatch, source_id, method):
    calls = []

    def read(url, headers, proxy, **kwargs):
        calls.append((headers, kwargs))
        return WireCapture(200, url, "unchanged", {}, 9)

    monkeypatch.setattr(PublicHttp, "_stdlib_read", read)
    spec = replace(SOURCES["quantum_zeitgeist"], source_id=source_id)
    capture = await TechnologyHttp().fetch(spec.urls[0], spec, method=method)
    assert capture.text == "unchanged"
    assert "Accept-Encoding" not in calls[0][0]
    assert calls[0][1] == ({"method": "POST"} if method == "POST" else {})


async def test_register_primary_avoids_the_rss_network_call_and_preserves_checkpoint():
    async def http(cp):
        return response("http", checkpoint={"etag": "new"})

    async def rss(cp):
        raise AssertionError("a healthy primary must avoid this physical request")

    ctx = register_context(checkpoint={"race_lanes": {"rss": {"etag": "old"}}})
    result = await execute(ctx, {"http": http, "rss": rss}, primary="http")
    assert not result.failures
    assert result.next_checkpoint["race_lanes"]["rss"] == {"etag": "old"}
    assert result.acquisition_metadata["race"]["channels"]["rss"] == {
        "enabled": False, "reason": "validated_http_primary"}


@pytest.mark.parametrize("failure", ["timeout", "unproven"])
async def test_register_primary_falls_back_on_failure_or_missing_transport_proof(failure):
    calls = []

    async def http(cp):
        calls.append("http")
        if failure == "timeout":
            raise TimeoutError()
        return PollResult()

    async def rss(cp):
        calls.append("rss")
        return response("rss")

    result = await execute(register_context(), {"http": http, "rss": rss}, primary="http")
    assert calls == ["http", "rss"]
    assert not result.failures and result.acquisition_metadata["race"]["winner"] == "rss"


async def test_primary_cooling_uses_rss_without_sending_http():
    from datetime import timedelta
    from doxagent.message_bus_v2.schema import utc_now

    async def http(cp):
        raise AssertionError("cooling primary must not send")

    async def rss(cp):
        return response("rss")

    ctx = register_context(checkpoint={"race_lanes": {
        "http": {"retry_at": (utc_now() + timedelta(seconds=60)).isoformat()}}})
    result = await execute(ctx, {"http": http, "rss": rss}, primary="http")
    assert not result.failures and result.acquisition_metadata["race"]["winner"] == "rss"


async def test_default_still_runs_both_lanes_and_cancellation_propagates():
    calls = []

    async def run(name):
        calls.append(name)
        return response(name)

    await execute(register_context(), {"http": lambda cp: run("http"), "rss": lambda cp: run("rss")})
    assert sorted(calls) == ["http", "rss"]

    stopped = asyncio.Event()
    started = asyncio.Event()

    async def pending(cp):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    task = asyncio.create_task(execute(register_context(), {"http": pending, "rss": pending}, primary="http"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()


async def test_slow_primary_hedges_rss_after_one_second_and_keeps_both_results():
    import time

    began = time.monotonic()
    rss_started = asyncio.Event()

    async def http(cp):
        await rss_started.wait()
        await asyncio.sleep(.02)
        return response("http")

    async def rss(cp):
        assert .9 <= time.monotonic() - began < 1.6
        rss_started.set()
        return response("rss")

    result = await execute(register_context(), {"http": http, "rss": rss}, primary="http")
    assert {m.title for m in result.messages} == {"http", "rss"}
    assert result.acquisition_metadata["race"]["channels"]["rss"]["success"]


async def test_primary_policy_is_rejected_for_ir_and_unverified_sources():
    ctx = context()
    for sid in ["corporate_ir_press_releases", "power_magazine_energy"]:
        other = ctx.model_copy(update={"source": ctx.source.model_copy(update={"source_id": sid})})
        with pytest.raises(ValueError, match="unverified_primary"):
            await execute(other, {"http": None, "rss": None}, primary="http")


async def test_opt_in_uses_fifty_json_rows_before_skipping_fifty_row_rss():
    ctx = register_context()
    ctx = ctx.model_copy(update={"source": ctx.source.model_copy(update={"default_parameters": {
        "discovery_mode": "http_rss_race", "rss_http_policy": "http_primary"}}),
        "acquisition_unit": "unused"})
    from doxagent.message_bus_v2.rss_http_race import endpoint_units
    ctx = ctx.model_copy(update={"acquisition_unit": next(iter(endpoint_units(ctx.source)))})
    captured = []

    class Adapter:
        async def _one(self, context, recipe, **kwargs):
            captured.append(recipe.url)
            return response("http")

    result = await poll(Adapter(), ctx, shared=True)
    assert not result.failures
    assert len(captured) == 1 and "limit=50" in captured[0]
    assert captured[0].endswith(",modified")
    assert "limit=30" in RECIPES["register_software_cloud_security"][0].url


async def test_first_primary_activation_does_not_reemit_old_fifty_row_head():
    from datetime import timedelta
    from doxagent.message_bus_v2.rss_http_race import endpoint_units

    ctx = register_context()
    ctx = ctx.model_copy(update={"source": ctx.source.model_copy(update={"default_parameters": {
        "discovery_mode": "http_rss_race", "rss_http_policy": "http_primary"}})})
    ctx = ctx.model_copy(update={"acquisition_unit": next(iter(endpoint_units(ctx.source)))})

    class Adapter:
        async def _one(self, context, recipe, **kwargs):
            result = response("old")
            return result.model_copy(update={"messages": [result.messages[0].model_copy(update={
                "published_at": context.requested_at - timedelta(days=1)})]})

    result = await poll(Adapter(), ctx, shared=True)
    assert not result.messages and not result.failures
    assert result.acquisition_metadata["race"]["winner"] == "http"


@pytest.mark.parametrize("modified", [None, "1797594863"])
def test_register_primary_preserves_abstract_and_publisher_revision(modified):
    import json
    from datetime import UTC, datetime
    from doxagent.message_bus_v2.rss_http_race import parse_listing as parse

    spec = SOURCES["register_software_cloud_security"]
    original = RECIPES[spec.source_id][0]
    recipe = replace(original, parser="race_register_primary")
    row = {"published_url": "/2026/12/18/story/", "title": "A story",
           "published": "2026-12-18T12:00:00Z", "subtitle": "Useful &amp; unchanged abstract",
           "modified": modified}
    message = parse(recipe, spec, json.dumps({"result": [row]}), context().requested_at)[0]
    assert message.summary == "Useful & unchanged abstract"
    assert message.raw_payload["updated_at"] == (
        None if modified is None else datetime.fromtimestamp(int(modified), UTC).isoformat())
    # Original parallel parsing retains its previous behavior.
    old = parse(original, spec, json.dumps({"result": [row]}), context().requested_at)[0]
    assert old.summary is None and "updated_at" not in old.raw_payload


@pytest.mark.parametrize("change", ["missing", "invalid"])
def test_register_primary_rejects_missing_or_invalid_revision_contract(change):
    import json
    from doxagent.message_bus_v2.rss_http_race import parse_listing as parse

    spec = SOURCES["register_software_cloud_security"]
    recipe = replace(RECIPES[spec.source_id][0], parser="race_register_primary")
    row = {"published_url": "/2026/12/18/story/", "title": "A story",
           "published": "2026-12-18T12:00:00Z", "subtitle": "Abstract"}
    if change == "invalid":
        row["modified"] = "invalid"
    with pytest.raises(ValueError):
        parse(recipe, spec, json.dumps({"result": [row]}), context().requested_at)


def test_register_primary_handles_omitted_unedited_rows_with_a_valid_feed_contract():
    import json
    from doxagent.message_bus_v2.rss_http_race import parse_listing as parse

    spec = SOURCES["register_software_cloud_security"]
    recipe = replace(RECIPES[spec.source_id][0], parser="race_register_primary")
    row = {"published_url": "/2026/12/18/unedited/", "title": "Unedited",
           "published": "2026-12-18T12:00:00Z", "subtitle": "An abstract"}
    edited = {**row, "published_url": "/2026/12/18/edited/", "modified": "1797594863"}
    messages = parse(recipe, spec, json.dumps({"result": [row, edited]}), context().requested_at)
    assert len(messages) == 2
    assert messages[0].raw_payload["updated_at"] is None
    assert messages[1].raw_payload["updated_at"] is not None
