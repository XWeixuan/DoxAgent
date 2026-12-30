"""SEC Latest Filings discovery. Issuer identity is CIK, never keyword matching."""

from __future__ import annotations

import re
import time
import asyncio
from collections import OrderedDict
from datetime import UTC, datetime
from urllib.parse import parse_qs, urljoin, urlsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from lxml import html
from lxml.etree import ParserError

SOURCE_ID = "sec_latest_filings"
LATEST_URL = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&owner=exclude&count=100"
ATOM = "{http://www.w3.org/2005/Atom}"


class RecoveryOffsetRejected(ValueError):
    """The valid head is readable but SEC rejects this catch-up offset."""


def rejected_recovery_page(raw):
    try:
        root = html.fromstring(raw)
    except (ValueError, ParserError):
        return False
    return bool(root.xpath("//title[normalize-space()='Latest EDGAR Filings']")
                and root.xpath("//*[not(*) and normalize-space()='Invalid parameter']")
                and not root.xpath("//table[.//th[normalize-space()='Accepted']]"))


def entry(form, company, cik, link, accepted, role="Filer"):
    cik = str(int(cik)).zfill(10)
    url = urljoin("https://www.sec.gov", link)
    parsed = urlsplit(url)
    match = re.fullmatch(
        r"/Archives/edgar/data/(\d+)/(\d{18})/(\d{10}-\d{2}-\d{6})-index\.html?", parsed.path
    )
    if parsed.scheme != "https" or parsed.hostname != "www.sec.gov" or not match or parsed.query:
        raise ValueError("sec_latest_invalid_filing_link")
    if int(match[1]) != int(cik) or match[2] != match[3].replace("-", ""):
        raise ValueError("sec_latest_inconsistent_cik_accession")
    stamp = datetime.fromisoformat(accepted)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=ZoneInfo("America/New_York"))
    return dict(
        cik=cik,
        accession=match[3],
        form=form.upper().strip(),
        company=company.strip(),
        index_url=url,
        acceptance_at=stamp.astimezone(UTC).isoformat(),
        role=role,
    )


def parse_atom(raw):
    root = ET.fromstring(raw)
    if root.tag != ATOM + "feed":
        raise ValueError("sec_latest_not_atom_feed")
    result = []
    for node in root.findall(ATOM + "entry"):
        title = node.findtext(ATOM + "title") or ""
        label = re.fullmatch(r"(.+?) - (.+) \((\d{1,10})\) \(([^)]+)\)", title)
        link = node.find(ATOM + "link[@rel='alternate']")
        category = node.find(ATOM + "category")
        if not label or link is None or category is None:
            raise ValueError("sec_latest_invalid_atom_entry")
        form = category.get("term", "")
        if label[1].upper() != form.upper():
            raise ValueError("sec_latest_atom_form_mismatch")
        result.append(
            entry(
                form,
                label[2],
                label[3],
                link.get("href", ""),
                node.findtext(ATOM + "updated") or "",
                label[4],
            )
        )
    return result


def parse_html(raw):
    root = html.fromstring(raw)
    tables = root.xpath("//table[.//th[normalize-space()='Accepted']]")
    if not tables and root.xpath("//title[normalize-space()='Latest EDGAR Filings']") and root.xpath("//*[not(*) and not(self::script or self::style) and normalize-space()='No matching filings.']"):
        # SEC's terminal pagination page has no table. Accept only its explicit
        # empty-list contract, never an access-denied or changed response.
        return []
    if len(tables) != 1:
        raise ValueError("sec_latest_html_table_missing")
    result = []
    issuer = None
    for row in tables[0].xpath("./tr | ./tbody/tr"):
        cells = row.xpath("./td")
        companies = row.xpath(
            ".//a[contains(@href,'action=getcompany') and contains(@href,'CIK=')]"
        )
        if companies:
            company = companies[0]
            cik = parse_qs(urlsplit(company.get("href")).query).get("CIK", [""])[0]
            label = " ".join(company.text_content().split())
            suffix = re.search(r"\s*\(\d+\)\s*\(([^)]+)\)\s*$", label)
            if not cik.isdigit() or not suffix:
                raise ValueError("sec_latest_html_issuer_missing")
            issuer = (label[: suffix.start()], cik, suffix[1])
        if len(cells) < 6:
            continue
        links = cells[1].xpath(".//a[contains(@href,'-index.')]/@href")
        if not links:
            continue
        if issuer is None:
            raise ValueError("sec_latest_html_entry_without_issuer")
        accepted = " ".join(cells[3].itertext()).strip()
        accepted = re.sub(r"\s+", " ", accepted)
        result.append(
            entry(cells[0].text_content(), issuer[0], issuer[1], links[0], accepted, issuer[2])
        )
    if not result and "No matching" not in root.text_content():
        raise ValueError("sec_latest_empty_or_changed_html")
    return result


def entry_key(row):
    return row["cik"] + ":" + row["accession"]


def latest_url(channel, start=0):
    if channel not in {"html", "atom"}:
        raise ValueError("sec_latest_unknown_channel")
    return (
        LATEST_URL
        + ("&output=atom" if channel == "atom" else "")
        + (f"&start={start}" if start else "")
    )


def initial_source():
    from ..schema import (
        AcquisitionMode,
        DistributionPolicy,
        PollingConfig,
        SchedulerConstraints,
        SourceDefinition,
        SourceKind,
    )

    return SourceDefinition(
        source_id=SOURCE_ID,
        display_name="SEC Latest Filings (CIK Distribution)",
        kind=SourceKind.API,
        adapter_ref="builtin:sec_edgar@1",
        acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
        entry_url=LATEST_URL,
        parameter_schema={
            "type": "object",
            "properties": {
                "channels": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["html", "atom"]},
                    "minItems": 1,
                    "maxItems": 2,
                    "uniqueItems": True,
                }
            },
            "additionalProperties": False,
        },
        content_language="en",
        distribution_policy=DistributionPolicy(jev_enabled=False),
        default_parameters={"channels": ["html", "atom"]},
        default_polling_config=PollingConfig(target_interval_seconds=1),
        scheduler_group="sec_latest_filings",
        scheduler_constraints=SchedulerConstraints(
            max_concurrency=2, minimum_request_gap_seconds=0
        ),
    )


def index_metadata(raw, row):
    from .adapter import filing_root, item_numbers
    from .documents import archive_url

    root = html.fromstring(raw)
    base = filing_root(row["cik"], row["accession"])
    documents = root.xpath('//table[@summary="Document Format Files"]//tr')
    for tr in documents:
        cells = tr.xpath("./td")
        if len(cells) < 4 or cells[3].text_content().strip().upper() != row["form"]:
            continue
        links = cells[2].xpath(".//a/@href")
        if not links:
            continue
        primary = archive_url(links[0], base).removeprefix(base)
        if "/" in primary:
            raise ValueError("sec_latest_invalid_primary")
        item_nodes = root.xpath(
            '//*[contains(concat(" ",normalize-space(@class)," ")," infoHead ") and normalize-space()="Items"]/following-sibling::*[1]'
        )
        items = item_numbers(" ".join(x.text_content() for x in item_nodes))
        return primary, items
    raise ValueError("sec_latest_index_primary_missing")


class LatestFilings:
    def __init__(self, owner):
        self.owner = owner
        self.cache = OrderedDict()
        self.locks = {}
        self._http = None
        self.retries = OrderedDict()

    @property
    def http(self):
        if self._http is None:
            from .http import SecHttp

            self._http = SecHttp("latest")
        return self._http

    async def close(self):
        if self._http is not None:
            await self._http.close()

    async def resolve(self, row):
        from . import ITEMS
        from .adapter import filing_root, filing_title
        from ..schema import RawMessageInput, utc_now
        from ..poll_trace import REQUEST_ROLE

        key = entry_key(row)
        if self.retries.get(key, 0) > time.monotonic():
            raise ValueError("sec_latest_metadata_retry_deferred")
        async with self.locks.setdefault(key, asyncio.Lock()):
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
            token = REQUEST_ROLE.set("metadata")
            try:
                _, _, raw = await self.http.get(
                    row["index_url"], max_bytes=2 * 1024 * 1024, priority=True
                )
            finally:
                REQUEST_ROLE.reset(token)
            primary, items = index_metadata(raw, row)
            selected = [item for item in items if item in ITEMS]
            if row["form"].startswith("8-K") and not items:
                # Do not guess that an unknown Item is irrelevant. Keep this
                # entry pending; Submissions remains the independent backstop.
                raise ValueError("sec_latest_8k_items_not_yet_available")
            message = None
            if not row["form"].startswith("8-K") or selected:
                filing = {
                    k: row[k] for k in ["cik", "accession", "form", "company", "acceptance_at"]
                }
                filing.update(
                    items=items,
                    selected_items=selected,
                    primary_document=primary,
                    reported_primary_document=primary,
                    index_url=row["index_url"],
                )
                message = RawMessageInput(
                    external_id=row["accession"],
                    source_item_key=row["accession"],
                    title=filing_title(row["company"], row["form"], selected),
                    source="SEC EDGAR",
                    publisher_name="SEC EDGAR",
                    source_name="sec.gov",
                    url=filing_root(row["cik"], row["accession"]) + primary,
                    published_at=datetime.fromisoformat(row["acceptance_at"]),
                    raw_payload={"sec_filing": filing},
                    metadata={
                        "language": "en",
                        "publisher_domain": "sec.gov",
                        "body_access_scope": "public:sec_filing_v1",
                        "sec_filing": filing,
                        "sec_latest_index": {
                            "url": row["index_url"],
                            "html": raw.decode("utf-8-sig"),
                            "received_at": utc_now().isoformat(),
                        },
                        "identity_evidence": {
                            "id_kind": "stable_article",
                            "url_kind": "article",
                            "mutable": False,
                        },
                    },
                )
            self.cache[key] = message
            while len(self.cache) > 256:
                old, _ = self.cache.popitem(last=False)
                self.locks.pop(old, None)
            return message

    async def poll(self, context):
        from . import FORMS
        from ..schema import PollResult, utc_now
        from .http import SecHttpError

        channel = context.acquisition_unit.rsplit(":", 1)[-1]
        cik_targets = {}
        unmapped = []
        for b in context.bindings:
            try:
                cik = b.source_parameters.get("cik") or await self.owner.cik_for(b.ticker)
            except ValueError:
                unmapped.append(b.ticker)
                continue
            cik_targets.setdefault(str(cik).zfill(10), []).append(b.ticker)
        import httpx

        cp = dict(context.checkpoint)
        seen = set(cp.get("seen", []))
        anchors = set(cp.get("head_keys", []))
        retry_keys = set(cp.get("pending_keys", []))
        cold = not cp.get("initialized") and not anchors
        messages = []
        pending = []
        observations = []
        validated_requests = []
        gap = False
        boundary = None

        async def fetch_page(start):
            from ..poll_trace import REQUESTS, validate_listing
            events = REQUESTS.get()
            event_offset = len(events) if events is not None else 0
            async with context.request_permit():
                status, headers, raw = await self.http.get(
                    latest_url(channel, start), max_bytes=2 * 1024 * 1024
                )
            received = utc_now()
            try:
                rows = (parse_html if channel == "html" else parse_atom)(raw)
            except (ValueError, ET.ParseError):
                if start > 0 and rejected_recovery_page(raw):
                    observations.append(dict(start=start, status=status, count=None,
                                             recovery_offset_rejected=True))
                    raise RecoveryOffsetRejected('sec_latest_recovery_offset_rejected') from None
                raise
            if events is not None:
                validated_requests.extend(r['physical_request_id'] for r in
                                          validate_listing(events, since=event_offset))
            observations.append(
                dict(
                    start=start,
                    status=status,
                    count=len(rows),
                    headers={
                        k: v
                        for k, v in headers.items()
                        if k.lower() in {"date", "age", "cache-control", "etag", "last-modified"}
                    },
                )
            )
            return rows, received

        async def process(page, received):
            for row in page:
                key = entry_key(row)
                if key in seen or (key in anchors and key not in retry_keys):
                    continue
                if cold and datetime.fromisoformat(row["acceptance_at"]) < context.requested_at:
                    continue
                if row["cik"] not in cik_targets or row["form"] not in FORMS:
                    continue
                if (
                    row["form"] in {"SC 13D", "SC 13D/A", "SCHEDULE 13D", "SCHEDULE 13D/A"}
                    and row["role"].casefold() == "filed by"
                ):
                    continue
                try:
                    message = await self.resolve(row)
                except (ValueError, SecHttpError, TimeoutError, httpx.HTTPError) as exc:
                    if str(exc) != "sec_latest_metadata_retry_deferred":
                        self.retries[key] = time.monotonic() + 5
                        while len(self.retries) > 256:
                            self.retries.popitem(last=False)
                    pending.append({"key": key, "reason": str(exc)})
                    continue
                seen.add(key)
                if message is not None:
                    message = message.model_copy(
                        update={
                            "metadata": {
                                **message.metadata,
                                "sec_latest": {
                                    "channel": channel,
                                    "cik": row["cik"],
                                    "accession": row["accession"],
                                    "target_tickers": cik_targets[row["cik"]],
                                    "listing_received_at": received.isoformat(),
                                },
                            }
                        }
                    )
                    messages.append(message)
                    if context.on_page:
                        await context.on_page([message], observed_at=received)

        try:
            head, received = await fetch_page(0)
            head_keys = [entry_key(r) for r in head]
            # Publish the head before doing any catch-up requests.
            await process(head, received)
            offset = 0
            if anchors and not anchors.intersection(head_keys):
                gap = True
                offset = max(100, int(cp.get("recovery_offset", 100)) - 100)
                for _ in range(3):
                    try:
                        page, received = await fetch_page(offset)
                    except RecoveryOffsetRejected:
                        # Repeating an unsupported old offset cannot fill the
                        # historical gap. Rebase to the successfully processed
                        # head; expose this boundary as PARTIAL for this cycle.
                        boundary = dict(start=offset, reason='sec_latest_recovery_offset_rejected',
                                        historical_coverage='unavailable_beyond_offset')
                        gap = False
                        break
                    offset += 100
                    await process(page, received)
                    if not page or anchors.intersection(entry_key(r) for r in page):
                        gap = False
                        break
            # Only material monitored accessions are retained, never thousands
            # of unrelated global rows. Shared checkpoint does not fan out I/O.
            cp["seen"] = list(dict.fromkeys([*cp.get("seen", []), *sorted(seen)]))[-512:]
            cp["pending_keys"] = [x["key"] for x in pending]
            cp["initialized"] = True
            if not gap:
                cp.update(head_keys=head_keys, recovery_offset=0)
            else:
                cp["recovery_offset"] = offset
            return PollResult(
                messages=messages,
                next_checkpoint=cp,
                window_coverage="PARTIAL" if gap or pending or boundary else "COMPLETE",
                window_done=not (gap or pending or boundary),
                acquisition_metadata={
                    "channel": channel,
                    "pages": observations,
                    "pending_metadata": pending,
                    "recovery_pending": gap,
                    "mapped_ciks": len(cik_targets),
                    "unmapped_tickers": unmapped,
                    **({'validated_request_ids': validated_requests} if validated_requests else {}),
                    **({'recovery_boundary': boundary} if boundary else {}),
                },
            )
        except SecHttpError as exc:
            if not exc.retry_seconds:
                raise
            from datetime import timedelta

            return PollResult(
                next_checkpoint=context.checkpoint,
                site_access_deferred=True,
                site_access_deferred_reason=str(exc),
                site_access_retry_not_before=utc_now() + timedelta(seconds=exc.retry_seconds),
                window_done=False,
            )


def prepare_ingress(repository, live, source, targets, messages, *, observed_at, unit, admission):
    """Use the existing SEC issuer Binding and identity, bypassing text decisions."""
    canonical = repository.get_source("sec_edgar")
    if canonical is None or not canonical.enabled:
        raise ValueError("sec_latest_canonical_source_disabled")
    canonical = canonical.model_copy(update={"delivery_mode": source.delivery_mode})
    rows = []
    for message in messages:
        proof = message.metadata.get("sec_latest") or {}
        filing = message.metadata.get("sec_filing") or {}
        if proof.get("cik") != filing.get("cik") or proof.get("accession") != message.external_id:
            raise ValueError("sec_latest_issuer_proof_mismatch")
        selected = []
        for target in targets:
            ticker = target["ticker"]
            if ticker not in proof.get("target_tickers", []):
                continue
            binding = repository.get_binding(ticker + ":sec_edgar")
            if not binding or not binding.enabled:
                continue
            override = binding.source_parameters.get("cik")
            if override and int(override) != int(filing["cik"]):
                continue
            selected.append((binding.binding_id, ticker, 0))
        if selected:
            rows.extend(
                live.prepare_input(
                    canonical,
                    selected,
                    [message],
                    observed_at=observed_at,
                    unit="LATEST:" + unit,
                    bootstrap=False,
                    admission=admission,
                )
            )
    return rows
