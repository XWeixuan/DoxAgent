"""The public ICFS advanced-search and results-table protocol used by its guest UI."""

import asyncio
import json
import re
import time
from dataclasses import replace

from .fintech_extract import walk
from .space_fcc import public_summary, query_value
from .space_sources import ICFS

ADVANCED = "dd256c051b35ed10cc135247624bcbb3"
FIELDS = [
    "number",
    "call_sign",
    "applicant_frn",
    "applicant_name",
    "subsystem",
    "submission_date",
    "status",
    "sys_updated_on",
]


async def capture(adapter, recipe, spec):
    http = adapter.http
    if not hasattr(http, "_icfs_bootstrap_lock"):
        http._icfs_bootstrap_lock = asyncio.Lock()
        http._icfs_templates = {}
    query = query_value(recipe)
    headers = {"Accept": "application/json"}
    async with http._icfs_bootstrap_lock:
        guest = getattr(http, "_icfs_guest", None)
        if guest is None or guest[0] < time.monotonic():
            page = await adapter._fetch(ICFS + "/icfs", spec)
            token = re.search(r"window.g_ck\s*=\s*'([^']+)'", page.text)
            if page.status != 200 or not token:
                raise ValueError("fcc_icfs_guest_session_unavailable")
            meta = await adapter._fetch(
                ICFS + "/api/now/sp/page?id=ibfs_advanced_search&sysparm_type=view",
                spec,
                headers=headers,
            )
            models = [
                n for n in walk(json.loads(meta.text)) if n.get("id") == "ibfs-advanced-search"
            ]
            if len(models) != 1:
                raise ValueError("fcc_icfs_advanced_search_contract_changed")
            match = re.search(r"c\.form\s*=\s*\{(.*?)\}", models[0]["client_script"], re.S)
            defaults = (
                {a or b: v for a, b, v in re.findall(r'(?:"([^"]+)"|(\w+)):\s*"([^"]*)"', match[1])}
                if match
                else {}
            )
            if (
                not {"number", "call_sign", "applicant_name", "applicant_frn.u_frn"}
                <= defaults.keys()
            ):
                raise ValueError("fcc_icfs_form_defaults_changed")
            guest = (time.monotonic() + 1800, token[1], defaults)
            http._icfs_guest = guest
            http._icfs_templates = {}
        headers["X-UserToken"] = guest[1]
        template = http._icfs_templates.get(query)
        if template is None:
            kind, sep, value = query.partition(":")
            if not sep:
                kind, value = "company", query
            fields = {
                "callsign": "call_sign",
                "file": "number",
                "company": "applicant_name",
                "frn": "applicant_frn.u_frn",
            }
            if kind not in fields or not value.strip():
                raise ValueError("fcc_icfs_query_prefix_invalid")
            form = {**guest[2], fields[kind]: value}
            if kind == "frn":
                form["applicant_frn"] = value
            model = await adapter._fetch(
                ICFS + "/api/now/sp/widget/" + ADVANCED,
                spec,
                method="POST",
                headers=headers,
                json_body={"getResults": True, "form": form, "fields": FIELDS},
            )
            value = json.loads(model.text)["result"]
            if value.get("invalid_token"):
                http._icfs_guest = None
                raise ValueError("fcc_icfs_guest_session_expired")
            data = value.get("data", {})
            if "undefined" in json.dumps(data.get("all_queries", {})):
                raise ValueError("fcc_icfs_query_contract_changed")
            models = [
                n
                for n in walk(data.get("search_results"))
                if n.get("id") == "ibfs-public-data-table_v2" and n.get("sys_id")
            ]
            if len(models) != 1:
                raise ValueError("fcc_icfs_results_template_missing")
            template = (models[0]["sys_id"], models[0]["options"])
            http._icfs_templates[query] = template
    # Only CSRF/template metadata are cached; actual result rows are always fetched.
    rows, captures = [], []
    page = 1
    while True:
        result = await adapter._fetch(
            ICFS + "/api/now/sp/widget/" + template[0],
            spec,
            method="POST",
            headers=headers,
            json_body={**template[1], "p": page, "window_size": 100},
        )
        result.request_method = "POST"
        captures.append(result)
        value = json.loads(result.text)["result"]
        if value.get("invalid_token"):
            if getattr(http, "_icfs_guest", None) is guest:
                http._icfs_guest = None
            raise ValueError("fcc_icfs_guest_session_expired")
        data = value.get("data", {})
        if not isinstance(data.get("list"), list):
            raise ValueError("fcc_icfs_results_contract_changed")
        rows.extend(data["list"])
        if len(rows) > 1024:
            raise ValueError("fcc_icfs_query_exceeds_checkpoint_capacity_refine_query")
        if page >= int(data.get("num_pages", 1)):
            break
        page += 1
    summary = None
    kind, _, value = query.partition(":")
    if kind == "callsign":
        detail = await adapter._fetch(
            ICFS
            + "/api/now/sp/page?id=ibfs_callsign_summary&number="
            + value
            + "&sysparm_type=view",
            spec,
            headers=headers,
        )
        if detail.status != 200:
            raise ValueError("fcc_icfs_license_summary_unavailable")
        detail.request_method = "GET"
        captures.append(detail)
        summary = public_summary(json.loads(detail.text), value)
    final = replace(result, text=json.dumps({"fcc_rows": rows, "license_summary": summary}))
    final.listing_captures = captures
    final.listing_total = len(rows)
    return final
