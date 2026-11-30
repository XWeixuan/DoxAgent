"""Apply the requested materials portfolio without creating or changing monitoring terms."""

import argparse, json, os
from pathlib import Path
from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.schema import UpdateActor, utc_now
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
from doxagent.message_bus_v2.massive_relevance import massive_configured
from doxagent.message_bus_v2.materials_sources import initial_sources, subscription_ids, TICKERS
from doxagent.message_bus_v2.energy_catalog import initial_sources as energy_sources
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.polling_cadence import source_defaults


def configure(bus):
    r = bus.repository
    tickers = (*TICKERS, "IONQ")
    states = {t: r.get_ticker_state(t) for t in tickers}
    terms = {t: MonitoringTermsService(r).get(t) for t in tickers}
    report = {}
    with r.atomic_intake():
        for source in [
            *initial_sources(),
            source_defaults(next(s for s in energy_sources() if s.source_id == "nist_news")),
        ]:
            old = r.get_source(source.source_id)
            if old is None:
                bus.register_source(source)
            elif source.source_id == "nist_news":
                fields = [
                    "display_name",
                    "kind",
                    "acquisition_mode",
                    "entry_url",
                    "distribution_policy",
                    "default_polling_config",
                ]
                changes = {
                    k: source.model_dump(mode="json")[k]
                    for k in fields
                    if source.model_dump(mode="json")[k] != old.model_dump(mode="json")[k]
                }
                if changes:
                    bus.update_source(
                        source.source_id,
                        changes,
                        actor=UpdateActor.USER,
                        reason="Upgrade existing NIST News with CHIPS, retain IONQ and add USAR",
                    )
            elif (
                old.adapter_ref != source.adapter_ref
                or old.default_parameters != source.default_parameters
            ):
                raise ValueError("Existing materials recipe differs: " + source.source_id)
        aggregate = bus.require_source("corporate_ir_press_releases")
        entries = list(aggregate.default_parameters["endpoints"])
        new = [s.model_dump(mode="json") for s in initial_endpoints() if s.owner_ticker in TICKERS]
        existing = {e["endpoint_id"]: e for e in entries}
        for e in new:
            prior = existing.get(e["endpoint_id"])
            if prior and prior["owner_ticker"] != e["owner_ticker"]:
                raise ValueError("IR endpoint owner changed")
            compare = lambda value: {k: v for k, v in value.items() if k != "revision"}
            if prior and compare(prior) == compare(e):
                continue
            if prior:
                e = {**e, "revision": prior["revision"] + 1}
                entries = [e if v["endpoint_id"] == e["endpoint_id"] else v for v in entries]
            else:
                entries.append(e)
        if entries != aggregate.default_parameters["endpoints"]:
            bus.update_source(
                aggregate.source_id,
                {"default_parameters": {**aggregate.default_parameters, "endpoints": entries}},
                actor=UpdateActor.USER,
                reason="Add or migrate ticker-owned USAR UAMY ALM official HTTP channels",
            )
        for t in TICKERS:
            approved = subscription_ids(r.list_sources(), t)
            deferred = []
            for sid in sorted(approved):
                source = bus.require_source(sid)
                current = r.get_binding(t + ":" + sid)
                params = (
                    {"endpoint_ids": [t.lower() + ".press"]}
                    if sid == "corporate_ir_press_releases"
                    else None
                )
                enabled = not (
                    source.acquisition_mode.value == "massive_distribution"
                    and states[t] is not None
                    and not massive_configured(
                        terms[t][1] if terms[t] else None, source.content_language or "en"
                    )
                )
                if not enabled:
                    deferred.append(sid)
                if current is None:
                    bus.configure_binding(
                        ticker=t,
                        source_id=sid,
                        source_parameters=params,
                        enabled=enabled,
                        actor=UpdateActor.SYSTEM,
                        reason="User-approved materials source subscription; terms unchanged",
                        **({"polling": {"target_interval_seconds": 20}} if params else {}),
                    )
                else:
                    changes = {}
                    if current.enabled != enabled:
                        changes["enabled"] = enabled
                    if current.polling.enabled != enabled:
                        changes["polling"] = {
                            **current.polling.model_dump(mode="json"),
                            "enabled": enabled,
                        }
                    if params is not None and current.source_parameters != params:
                        changes["source_parameters"] = params
                    if params is not None and current.polling.target_interval_seconds != 20:
                        changes["polling"] = {
                            **changes.get("polling", current.polling.model_dump(mode="json")),
                            "target_interval_seconds": 20,
                        }
                    if changes:
                        bus.update_binding(
                            current.binding_id,
                            changes,
                            actor=UpdateActor.USER,
                            reason="Select ticker-owned materials IR endpoint",
                        )
            # No Reuters subscription for UAMY, including any accidentally inherited default.
            if t == "UAMY" and r.get_binding(t + ":reuters_site_search"):
                bus.delete_binding(
                    t + ":reuters_site_search",
                    actor=UpdateActor.USER,
                    reason="User explicitly excludes Reuters for UAMY",
                )
            extra = {b.source_id for b in r.list_bindings(ticker=t)} - approved
            if extra:
                raise ValueError(
                    "Unexpected existing industry subscriptions: " + ",".join(sorted(extra))
                )
            report[t] = {
                "approved": sorted(approved),
                "binding_count": len(r.list_bindings(ticker=t)),
                "deferred_missing_massive_terms": deferred,
                "state": states[t].status.value if states[t] else "NOT_STARTED",
                "terms_revision": terms[t][0] if terms[t] else 0,
            }
        if r.get_binding("IONQ:nist_news") is None:
            bus.configure_binding(
                ticker="IONQ",
                source_id="nist_news",
                actor=UpdateActor.SYSTEM,
                reason="Retain requested NIST News and CHIPS subscription",
            )
        for t in tickers:
            assert r.get_ticker_state(t) == states[t]
            assert MonitoringTermsService(r).get(t) == terms[t]
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--receipt", type=Path, required=True)
    a = p.parse_args()
    r = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    if not a.apply:
        print(
            json.dumps(
                {
                    t: sorted(subscription_ids([*r.list_sources(), *initial_sources()], t))
                    for t in TICKERS
                }
            )
        )
        return
    os.umask(0o077)
    a.receipt.parent.mkdir(parents=True, exist_ok=True)
    backup = a.receipt.with_name("before.private.json")
    if not backup.exists():
        backup.write_text(
            json.dumps(
                {
                    "sources": [s.model_dump(mode="json") for s in r.list_sources()],
                    "bindings": [
                        b.model_dump(mode="json")
                        for t in (*TICKERS, "IONQ")
                        for b in r.list_bindings(ticker=t)
                    ],
                }
            )
        )
    result = {"at": utc_now().isoformat(), "configuration": configure(MessageBusV2Service(r))}
    a.receipt.write_text(json.dumps(result, indent=2))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
