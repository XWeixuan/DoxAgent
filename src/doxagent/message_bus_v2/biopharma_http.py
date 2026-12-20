"""Native public form/search requests, using the shared HTTP pool and permits."""

import base64
import asyncio
import json
import math
import time
import re
from dataclasses import replace
from datetime import timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlencode, urlsplit

from lxml import html

from .biopharma_sources import AES_EMBED, AES_PAGE
from .schema import PollResult


def hidden_fields(raw):
    doc = html.fromstring(raw)
    return {n.get("name"): n.get("value", "") for n in doc.xpath('//input[@type="hidden"][@name]')}


async def fetch_listing(adapter, recipe, spec, headers, context):
    if recipe.parser == "bio_dart":
        from .biopharma_fifth import fetch_dart
        return await fetch_dart(adapter, recipe, spec, headers, context)
    if recipe.parser == "bio_tdnet":
        from .biopharma_disclosures import fetch_tdnet
        return await fetch_tdnet(adapter, recipe, spec, headers, context)
    if recipe.parser == "bio_fierce":
        public_header = await fierce_headers(adapter, adapter._fetch, spec, context.requested_at)
        native_headers = {**headers, **public_header}
        c = await adapter._fetch(recipe.url, spec, headers=native_headers)
        if c.status != 200:
            return c
        data = json.loads(c.text)
        if not isinstance(data.get("articles"), list) or not data.get("pager"):
            raise ValueError("fierce_native_fronts_changed")
        slots = asyncio.Semaphore(2)

        async def node(item):
            async with slots:
                cache = getattr(adapter.http, "_fierce_listing_metadata", {})
                adapter.http._fierce_listing_metadata = cache
                key = (spec.domain, item["uuid"], str(item["nid"]))
                now = time.monotonic()
                if key in cache and now - cache[key][0] < 60:
                    return None, cache[key][1]
                result = await adapter._fetch(
                    "https://" + urlsplit(recipe.url).netloc + "/jsonapi/node/article/" + item["uuid"],
                    spec,
                    headers=public_header,
                )
                if result.status != 200:
                    raise ValueError("fierce_native_node_http_" + str(result.status))
                value = json.loads(result.text)["data"]
                if str(value["attributes"]["drupal_internal__nid"]) != str(item["nid"]):
                    raise ValueError("fierce_node_identity_mismatch")
                # Cache only immutable-id listing metadata, never the list or BODY.
                # Every poll fetches the front; a newly listed UUID always reads immediately.
                attrs = value["attributes"]
                value = {"id": value["id"], "attributes": {k: attrs[k] for k in (
                    "drupal_internal__nid", "title", "path", "field_date_published", "changed", "status", "is_sponsored"
                ) if k in attrs}}
                cache[key] = (now, value)
                if len(cache) > 256:
                    for old in sorted(cache, key=lambda k: cache[k][0])[:len(cache)-256]:
                        del cache[old]
                return result, value

        # Keep one role-wide slot for this short, serial same-publisher sequence.
        # Each node retains source pacing and identity validation; no child can
        # inherit the outer slot and exceed the physical concurrency budget.
        nodes = [await node(item) for item in data["articles"]]
        result = replace(c, text=json.dumps({"data": [v for _, v in nodes]}))
        result.listing_captures = [c, *[r for r, _ in nodes if r is not None]]
        return result
    if recipe.parser == "bio_hkex":
        today = context.requested_at.astimezone(ZoneInfo("Asia/Hong_Kong")).date()
        return await adapter._fetch(
            recipe.url,
            spec,
            method="POST",
            headers=headers,
            form_body={
                "lang": "EN",
                "category": "0",
                "market": "SEHK",
                "searchType": "1",
                "documentType": "-1",
                "t1code": "10000",
                "t2Gcode": "-2",
                "t2code": "-2",
                "stockId": "1000035461",
                "from": (today - timedelta(days=30)).strftime("%Y%m%d"),
                "to": today.strftime("%Y%m%d"),
            },
        )
    if recipe.parser == "bio_ash":
        # Cache only bootstrap form state, never search results or news HTML.
        form = getattr(adapter, "_ash_search_form", None)
        if form is None:
            c = await adapter._fetch(recipe.url, spec)
            if c.status != 200:
                raise ValueError("ash_bootstrap_http_" + str(c.status))
            form = hidden_fields(c.text)
            form.update(__EVENTTARGET="ctl00$ashcontent$btnSearch", __EVENTARGUMENT="")
            c = await adapter._fetch(recipe.url, spec, method="POST", form_body=form)
            if c.status != 200 or "ashcontent_tbKeyword" not in c.text:
                raise ValueError("ash_search_form_missing")
            form = hidden_fields(c.text)
            adapter._ash_search_form = form
        data = {
            **form,
            "__EVENTTARGET": "ctl00$ashcontent$btnSubmit",
            "__EVENTARGUMENT": "",
            "ctl00$ashcontent$tbKeyword": "Cullinan",
            "ctl00$ashcontent$ddlOptions": "Any",
        }
        c = await adapter._fetch(recipe.url, spec, method="POST", form_body=data)
        if "paper-details.aspx?pid=" not in c.text and not re.search(
            r"no (?:results|abstracts)|0 results", c.text, re.I
        ):
            adapter._ash_search_form = None
            raise ValueError("ash_search_session_expired_or_changed")
        return c
    if recipe.parser == "bio_aes":
        auth = getattr(adapter, "_aes_public_embed_auth", None)
        if auth is None or (context.requested_at - auth[0]).total_seconds() > 3600:
            c = await adapter._fetch(AES_EMBED, spec, headers={"Referer": AES_PAGE})
            user = re.search(r'user:\s*"([^"]+)"', c.text)
            key = re.search(r'api_key:\s*"([^"]+)"', c.text)
            if c.status != 200 or not user or not key:
                raise ValueError("aes_public_embed_unavailable")
            # Public read-only embed credential; never persist in URLs/receipts.
            auth = (
                context.requested_at,
                base64.b64encode((user[1] + ":" + key[1]).encode()).decode(),
            )
            adapter._aes_public_embed_auth = auth
        c = await adapter._fetch(
            recipe.url,
            spec,
            headers={**headers, "Referer": AES_PAGE, "Authorization": "Basic " + auth[1]},
        )
        if c.status == 200:
            c.listing_total = json.loads(c.text).get("total")
        return c
    return await adapter._fetch(recipe.url, spec, headers=headers, method=recipe.method)


async def fierce_headers(owner, fetch, spec, now):
    cache = getattr(owner, "_fierce_public_headers", {})
    key = cache.get(spec.domain)
    if key is None or (now - key[0]).total_seconds() > 3600:
        c = await fetch(
            "https://www."+spec.domain.removeprefix("www.")+"/modules/custom/quartz_apifirst/compiled/quartz-app.js",
            spec,
        )
        match = re.search(r'headers\["Quartz-Request-Key"\]="([^"]+)"', c.text)
        if c.status != 200 or not match:
            raise ValueError("fierce_public_request_header_missing")
        key = (now, match[1])
        cache[spec.domain] = key
        owner._fierce_public_headers = cache
    return {"Quartz-Request-Key": key[1]}


async def poll_aes(adapter, context):
    from .biopharma_sources import listing_recipes

    plan = context.query_plan or {}
    queries = plan.get("queries", [])
    if not queries:
        raise ValueError("CONFIG_INCOMPLETE: AES requires the XENE unified L1 query plan")
    messages = {}
    results = []
    base = listing_recipes()["aes_abstract_search"][0]
    for query in queries:
        page = 1
        while True:
            params = {
                "query": "sid:aes doc_type=Abstracts set=vector1536 (" + query["query"] + ")",
                "per_page": 100,
                "page": page,
                "fields": "description,link,doc_date,custom_doc_date,itemdefaulturl",
                "sort": "custom_doc_date desc",
            }
            recipe = replace(
                base, url="https://fuse.fusesearch.app/api/1/series?" + urlencode(params)
            )
            result = await adapter._one(context, recipe, shared=False)
            results.append(result)
            messages.update({m.url: m for m in result.messages})
            if result.failures:
                break
            total = result.acquisition_metadata.get("listing_total")
            if total is None or page >= math.ceil(total / 100):
                break
            page += 1
    checkpoint = {
        "listings": {
            k: v for r in results for k, v in r.next_checkpoint.get("listings", {}).items()
        }
    }
    return PollResult(
        messages=list(messages.values()),
        failures=[f for r in results for f in r.failures],
        next_checkpoint=checkpoint,
        recovery_delta=checkpoint,
        window_done=all(r.window_done for r in results),
        window_coverage="PARTIAL" if any(r.failures for r in results) else "UNKNOWN",
        acquisition_metadata={
            "discovery_method": "http_listing",
            "validated_request_ids": [
                i for r in results for i in r.acquisition_metadata.get("validated_request_ids", [])
            ],
        },
    )
