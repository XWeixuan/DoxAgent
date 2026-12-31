"""Mihomo fixed-listener rendering and egress verification."""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

import httpx
import yaml

from .repository import SiteStrategyRepository
from .schema import ProxyEgress


async def probe_egress_region(repository, egress_id):
    """Record observed geography, never infer it from a historical slot/node name."""
    egress = repository.get_egress(egress_id)
    if not egress or not egress.observed_ip:
        raise ValueError("egress IP must be verified first")
    country = None
    async with httpx.AsyncClient(proxy=egress.endpoint, timeout=5) as client:
        for url, field in (
            ("https://ifconfig.co/json", "country_iso"),
            ("https://ipwho.is/", "country_code"),
        ):
            try:
                response = await client.get(url)
                response.raise_for_status()
                payload = response.json()
                observed_country = str(payload.get(field) or "").upper()
                if (
                    payload.get("success") is not False
                    and payload.get("ip") == egress.observed_ip
                    and len(observed_country) == 2
                    and observed_country.isalpha()
                ):
                    country = observed_country
                    break
            except (httpx.HTTPError, ValueError):
                continue
    if country is None:
        # Some fixed egresses can reach the business sites/ipify but reject
        # geography hosts. Lookup metadata directly only AFTER verifying the
        # current proxy exit. This is not a direct business traffic fallback.
        async with httpx.AsyncClient(proxy=egress.endpoint, timeout=5) as client:
            response = await client.get("https://api.ipify.org?format=json")
            response.raise_for_status()
            if response.json().get("ip") != egress.observed_ip:
                raise ValueError("egress IP changed before geography lookup")
        address = ip_address(egress.observed_ip)
        if not address.is_global:
            raise ValueError("geography lookup requires a public exit IP")
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            response = await client.get(f"https://ipwho.is/{address}")
            response.raise_for_status()
            payload = response.json()
        observed_country = str(payload.get("country_code") or "").upper()
        if (
            payload.get("success") is False
            or payload.get("ip") != egress.observed_ip
            or len(observed_country) != 2
            or not observed_country.isalpha()
        ):
            raise ValueError("egress geography/IP observation unverified")
        country = observed_country
    with repository.transaction() as connection:
        connection.execute(
            "insert into egress_regions values(?,?,?,?) "
            "on conflict(egress_id) do update set observed_ip=excluded.observed_ip, "
            "country_code=excluded.country_code,observed_at=excluded.observed_at",
            (egress_id, egress.observed_ip, country, datetime.now(UTC).isoformat()),
        )
    return {"egress_id": egress_id, "observed_ip": egress.observed_ip, "country_code": country}


def render_fixed_listeners(config_text: str, egresses: list[ProxyEgress]) -> str:
    """Merge deterministic, fail-closed HTTP listeners into a subscription config.

    Each managed listener uses its own sub-rule.  Keeping ``proxy`` on a listener
    would bypass that rule, so the fixed node is instead the terminal MATCH action.
    """
    config = yaml.safe_load(config_text) or {}
    if not isinstance(config, dict):
        raise ValueError("Mihomo config root must be a mapping")
    listeners = config.get("listeners") or []
    if not isinstance(listeners, list):
        raise ValueError("Mihomo listeners must be a list")
    managed_names = {f"doxagent-{item.egress_id}" for item in egresses}
    retained = [
        item
        for item in listeners
        if not isinstance(item, dict) or str(item.get("name", "")) not in managed_names
    ]
    sub_rules = config.get("sub-rules") or {}
    if not isinstance(sub_rules, dict):
        raise ValueError("Mihomo sub-rules must be a mapping")
    for name in list(sub_rules):
        if name.startswith("doxagent-egress-"):
            sub_rules.pop(name)
    managed = [
        {
            "name": f"doxagent-{item.egress_id}",
            "type": "http",
            "port": item.listener_port,
            "listen": "0.0.0.0",
            "rule": f"doxagent-egress-{item.egress_id}",
        }
        for item in sorted(egresses, key=lambda value: value.listener_port)
        if item.enabled
    ]
    for item in sorted(egresses, key=lambda value: value.listener_port):
        if item.enabled:
            sub_rules[f"doxagent-egress-{item.egress_id}"] = [
                "IP-CIDR,0.0.0.0/8,REJECT",
                "IP-CIDR,10.0.0.0/8,REJECT",
                "IP-CIDR,100.64.0.0/10,REJECT",
                "IP-CIDR,127.0.0.0/8,REJECT",
                "IP-CIDR,169.254.0.0/16,REJECT",
                "IP-CIDR,172.16.0.0/12,REJECT",
                "IP-CIDR,192.0.0.0/24,REJECT",
                "IP-CIDR,192.0.2.0/24,REJECT",
                "IP-CIDR,192.168.0.0/16,REJECT",
                "IP-CIDR,198.51.100.0/24,REJECT",
                "IP-CIDR,203.0.113.0/24,REJECT",
                "IP-CIDR,224.0.0.0/4,REJECT",
                "IP-CIDR,240.0.0.0/4,REJECT",
                "IP-CIDR6,::/128,REJECT",
                "IP-CIDR6,::1/128,REJECT",
                "IP-CIDR6,::ffff:0:0/96,REJECT",
                "IP-CIDR6,2001:db8::/32,REJECT",
                "IP-CIDR6,fc00::/7,REJECT",
                "IP-CIDR6,fe80::/10,REJECT",
                "IP-CIDR6,ff00::/8,REJECT",
                f"MATCH,{item.node_ref}",
            ]
    config["listeners"] = [*retained, *managed]
    config["sub-rules"] = sub_rules
    return yaml.safe_dump(config, allow_unicode=True, sort_keys=False)


_PLAIN_IP = "https://checkip.amazonaws.com"


def _public_ipv4(response, url: str) -> str | None:
    if url == _PLAIN_IP:
        raw = response.text.strip()
    else:
        payload = response.json()
        raw = payload.get("ip") if isinstance(payload, dict) else None
    if not isinstance(raw, str):
        return None
    address = ip_address(raw.strip())
    if address.version == 4 and address.is_global and not address.is_multicast:
        return str(address)
    return None


async def probe_egress(
    repository: SiteStrategyRepository,
    egress_id: str,
    *,
    ip_urls: tuple[str, ...] = (
        "https://api.ipify.org?format=json",
        _PLAIN_IP,
    ),
    timeout_seconds: float = 15,
) -> ProxyEgress:
    egress = repository.get_egress(egress_id)
    if egress is None:
        raise KeyError(egress_id)
    status = "UNAVAILABLE"
    started = time.monotonic()
    attempted_at = datetime.now(UTC)
    last_error = None
    observed_ip: str | None = None
    probe_endpoint: str | None = None
    # Prefer the last working verifier, but never trust a URL from the registry.
    if egress.probe_endpoint in ip_urls:
        ip_urls = tuple(sorted(ip_urls, key=lambda u: u != egress.probe_endpoint))
    async with httpx.AsyncClient(proxy=egress.endpoint, timeout=timeout_seconds, trust_env=False) as client:
        for ip_url in ip_urls:
            try:
                response = await client.get(ip_url)
                response.raise_for_status()
                observed_ip = _public_ipv4(response, ip_url)
                if observed_ip:
                    status = "READY"
                    probe_endpoint = ip_url
                    break
                last_error = "invalid_ip_response"
            except (httpx.HTTPError, ValueError) as exc:
                last_error = type(exc).__name__
                continue
    observed_at = datetime.now(UTC)
    probe_succeeded = status == "READY"
    failure_count = 0 if probe_succeeded else egress.consecutive_probe_failures + 1
    if not probe_succeeded:
        # One failed probe round is not proof that a previously verified proxy
        # is down. Keep routing through it and let the real request/fallback path
        # decide; only two consecutive full probe failures withdraw the egress.
        status = "READY" if egress.status == "READY" and failure_count < 2 else "UNAVAILABLE"
        observed_ip = egress.observed_ip
        probe_endpoint = egress.probe_endpoint
    updated = egress.model_copy(
        update={
            "status": status,
            "observed_ip": observed_ip,
            "observed_at": observed_at if probe_succeeded else egress.observed_at,
            "probe_endpoint": probe_endpoint,
            "consecutive_probe_failures": failure_count,
            "last_probe_error_at": None if probe_succeeded else observed_at,
            "last_probe_attempt": attempted_at,
            "next_probe_at": observed_at
            + timedelta(
                seconds=1800 if probe_succeeded else min(900, 60 * 2 ** min(failure_count, 4))
            ),
            "last_probe_error": None if probe_succeeded else last_error or "invalid_ip_response",
            "last_probe_seconds": round(time.monotonic() - started, 3),
            # A provider may rotate the observed exit IP behind the same fixed
            # listener and node. This is telemetry, not a binding/configuration
            # change: bumping generation strands an attached External Chrome.
            "generation": egress.generation,
            "node_fingerprint": hashlib.sha256(egress.node_ref.encode()).hexdigest(),
        }
    )
    repository.upsert_egress(updated)
    return updated


__all__ = ["probe_egress", "render_fixed_listeners"]
