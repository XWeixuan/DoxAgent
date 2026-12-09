"""Live acquisition telemetry is independent of the business MVCC watermark."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .store import consumer_store, path_for

RETIRED_TABLES = {"poll_states", "poll_runs", "poll_captures", "ir_endpoint_states"}


def enabled():
    return os.getenv("DOXAGENT_MESSAGE_BUS_V2_COLLECTION_PLANE_ENABLED", "").lower() in {
        "true",
        "1",
    }


def store_from_environment():
    if not enabled():
        return None
    path = path_for(os.getenv("DOXAGENT_MESSAGE_BUS_V2_SQLITE_PATH", "/data/bus/bus.sqlite3"))
    return consumer_store(path) if Path(path).is_file() else None


def binding_states(tickers=None):
    store = store_from_environment()
    if store is None:
        return None
    rows = [r for r in store.head_rows(tickers=tickers) if r['required'] != 0]
    result = states_from_heads(rows, store.get_meta("configuration", {}).get("at"))
    from datetime import datetime, timedelta
    from ..schema import utc_now
    for sid in ("ibkr_broadtape_press", "synoptic_prnewswire"):
        health = store.get_meta(sid + ":stream", {})
        fresh = bool(health.get("at") and utc_now() - datetime.fromisoformat(health["at"]) < timedelta(seconds=180))
        for bid in health.get("bindings", []):
            if tickers and bid.split(":", 1)[0] not in tickers:
                continue
            active = bid in health.get("active_bindings", [])
            result[bid] = dict(collection_active=active, status="disabled" if not active else "succeeded" if fresh and health.get("state") == "CONNECTED" else "failed",
                collection_observed_at=health.get("at"), last_capture_at=health.get("last_capture_at"),
                last_success_at=health.get("at") if fresh and health.get("state") == "CONNECTED" else None,
                last_latency_ms=None, last_error_code=health.get("state") if health.get("state") != "CONNECTED" else None,
                checkpoint={"stream": health}, observation_basis="PUSH_CONNECTION")
    return result


def states_from_heads(rows, observed):
    """Pure logical-state reducer shared by ticker views and the directory."""
    grouped = {}
    for row in rows:
        if row['unit'].startswith('TAIL:') and not row['unit'].startswith('TAIL:IR:'):
            continue
        grouped.setdefault(row["binding_id"], []).append((row['required'],json.loads(row["head_json"])))
    result = {}
    for binding, heads in grouped.items():
        active = [s for required,s in heads if required == 1]
        disabled = max((s.get('disabled_at','') for _,s in heads),default='')
        states = active or [s for _,s in heads if not disabled or s.get('disabled_at') == disabled]
        captures = [s.get("last_capture_at") for s in states]
        healthy = all(s.get("status") == "succeeded" for s in states)
        ir_binding = any(s.get("ir_endpoint") for s in states)
        ir_failed = ir_binding and any(s.get("status") in {"failed", "partial", "deferred"} for s in states)
        control_stop = any((s.get("last_error_code") or "").startswith("COLLECTION_") for s in states)
        errors = [s.get("last_error_code") for s in states if s.get("last_error_code")
                  and not s["last_error_code"].startswith("COLLECTION_")] if active else []
        fallback_failed = bool({"HTTP_LISTING_FAILED_RSS_FALLBACK", "HTTP_LISTING_FAILED", "HTTP_RSS_BOTH_FAILED"}.intersection(errors))
        result[binding] = {
            'collection_active': bool(active),
            "collection_observed_at": observed,
            "status": (
                "disabled" if not active or control_stop else "failed" if fallback_failed or ir_failed else "succeeded" if healthy
                else "partial" if any(captures) else "failed"
            ),
            "last_capture_at": min(captures) if all(captures) else None,
            "last_success_at": min(s["last_success_at"] for s in states)
            if all(s.get("last_success_at") for s in states)
            else None,
            "last_dispatch_at": max((s.get("last_attempt_at") or "" for s in states), default=None),
            "last_latency_ms": round(
                sum(s.get("last_latency_ms") or 0 for s in states) / len(states)
            ),
            "last_error_code": errors[0] if errors else None,
            "last_error_message": next(
                (s.get("last_error_message") for s in states
                 if s.get("last_error_code") and (ir_binding or s.get("last_error_code") in {"HTTP_LISTING_FAILED_RSS_FALLBACK", "HTTP_LISTING_FAILED", "HTTP_RSS_BOTH_FAILED"})), None
            ),
            "target_due_at": min((s.get("next_dispatch_at") for s in states if s.get('next_dispatch_at')),default=None) if active else None,
            "next_dispatch_at": min((s.get("next_dispatch_at") for s in states if s.get('next_dispatch_at')),default=None) if active else None,
            "last_window_coverage": "COMPLETE" if healthy else "PARTIAL",
            "checkpoint": {
                "race_channels": [s["race_observation"] for s in states if s.get("race_observation")],
                "ir_endpoints": [s["ir_endpoint"] for s in states if s.get("ir_endpoint")]
            },
        }
    return result


def window(ticker, since, until, binding_id=None, *, by_binding=False):
    store = store_from_environment()
    if store is None:
        return None
    # Exact raw cadence has retired. Keep its old envelope with an explicit new basis.
    rows = [r for (bid, _), r in store.states().items() if r['ticker'] == ticker
            and (binding_id is None or bid == binding_id)]
    def empty():
        return dict(expected_cycles=None, fresh_cycles=None, missing_cycles=None,
            pending_cycles=None, settled_cycles=None, coverage=None, all_cycle_coverage=None,
            units=[], basis='HOURLY_CURRENT_V3', coverage_basis='RAW_CADENCE_RETIRED',
            request_basis='PHYSICAL_ATTEMPTS', fresh_gap_seconds=None, eligibility_unknown=0,
            metric_version=3, incomplete=True)
    if by_binding:
        return {r['binding_id']: (empty(), []) for r in rows}
    return empty(), []


def _include_archives(result, archives):
    """Counts combine exactly; hourly percentiles are not a global percentile."""
    units={(r['binding_id'],r['unit']):r for r in result['units']}
    counters=('dispatched_cycles','request_cycles','fresh_cycles','late_recovered_cycles')
    for archive in archives:
        for prior in json.loads(archive['data_json'])['units']:
            current=units.get((prior['binding_id'],prior['unit']))
            if current is None:continue
            for field in counters:current[field]+=prior[field]
            current['missing_cycles']=max(0,current['missing_cycles']-prior['dispatched_cycles'])
            for status,count in prior['statuses'].items():
                current['statuses'][status]=current['statuses'].get(status,0)+count
            for field in ('fresh_gap_seconds','request_late_seconds','dispatch_late_seconds'):
                current[field]={'samples':0,'mean':None,'p95':None,'max':None}
            current['all_cycle_coverage']=current['fresh_cycles']/current['expected_cycles'] if current['expected_cycles'] else None
            current['coverage']=current['fresh_cycles']/current['settled_cycles'] if current['settled_cycles'] else None
    if archives:
        result.update(archive_basis='HOURLY_COUNTS_NO_MERGED_PERCENTILES',archived_hours=len(archives),
            fresh_cycles=sum(r['fresh_cycles'] for r in units.values()),
            missing_cycles=sum(r['missing_cycles'] for r in units.values()),
            fresh_gap_seconds={'samples':0,'mean':None,'p95':None,'max':None})
        result['all_cycle_coverage']=result['fresh_cycles']/result['expected_cycles'] if result['expected_cycles'] else None
        result['coverage']=result['fresh_cycles']/result['settled_cycles'] if result['settled_cycles'] else None
    return result
