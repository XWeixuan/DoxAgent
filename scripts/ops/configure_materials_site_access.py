"""Source-local persistent identities on the existing Site Access owner, without credentials."""

import json
from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.tokens import read_token
from doxagent.site_strategy.cli import AdminClient
from doxagent.site_strategy.seeds import _site
from doxagent.site_strategy.schema import (
    BrowserProfile,
    BrowserIdentitySpec,
    BrowserIdentityLifecycle,
    BrowserIdentityAccess,
    BrowserRuntimeKind,
    AccessCombination,
)


def main():
    s = DoxAgentSettings()
    c = AdminClient(
        s.site_access_url, read_token(s.site_access_admin_token, s.site_access_admin_token_file)
    )
    known = {r["spec"]["site_id"]: r["spec"] for r in c.request("GET", "/v1/sites")}
    identities = {r["spec"]["identity_id"] for r in c.request("GET", "/v1/identities")}
    for sid, domains, url, support in (
        (
            "smm",
            ("news.metal.com",),
            "https://news.metal.com/rare-earth",
            ("platform.metal.com", "static-new.metal.com", "imgqn.smm.cn", "static.smm.cn"),
        ),
        (
            "spglobal_energy",
            ("www.spglobal.com",),
            "https://www.spglobal.com/energy/en/news-research/latest-news",
            ("assets.adobedtm.com", "cdn.cookielaw.org"),
        ),
    ):
        profile_id = sid + "-1"
        profiles = {
            r["profile_id"]: r for r in c.request("GET", "/v1/profiles", params={"site_id": sid})
        }
        if profile_id not in profiles:
            profile = BrowserProfile(
                profile_id=profile_id,
                site_id=sid,
                bound_egress_id="us-standard-5",
                directory_key=profile_id,
                login_url=url,
            )
            c.request("PUT", "/v1/profiles/" + profile_id, json=profile.model_dump(mode="json"))
        else:
            profile = BrowserProfile.model_validate(profiles[profile_id])
        if profile_id not in identities:
            identity = BrowserIdentitySpec(
                identity_id=profile_id,
                profile_id=profile_id,
                egress_id="us-standard-5",
                runtime_kind=BrowserRuntimeKind.EXTERNAL_CHROME,
                browser_release="google-chrome-153.0.8010.52",
                environment=profile.environment,
                lifecycle=BrowserIdentityLifecycle(idle_seconds=300),
                access=BrowserIdentityAccess(max_concurrency=2, min_interval_ms=500),
            )
            c.request(
                "POST",
                "/v1/identities:apply",
                json={
                    "spec": identity.model_dump(mode="json"),
                    "expected_revision": None,
                    "actor": "materials-source-onboarding",
                },
            )
        if sid not in known:
            spec = _site(
                sid,
                domains=domains,
                body="builtin:generic@1",
                egresses=("us-standard-5",),
                support=support,
                auth="optional",
                login_url=url,
                access_order=["http_public", "browser"],
            )
            spec.display_name = (
                "SMM / Metals (Login BODY)" if sid == "smm" else "S&P Global / Metals & Mining"
            )
            spec.access.combinations = [
                AccessCombination(id=profile_id, identity_id=profile_id, priority=10)
            ]
            c.request(
                "POST",
                "/v1/sites:apply",
                json={
                    "spec": spec.model_dump(mode="json"),
                    "expected_revision": None,
                    "actor": "materials-source-onboarding",
                },
            )
        else:
            from doxagent.site_strategy.schema import SiteStrategySpec

            spec = SiteStrategySpec.model_validate(known[sid])
            if any(
                v.profile_id == profile_id and v.identity_id is None
                for v in spec.access.combinations
            ):
                spec.access.combinations = [
                    AccessCombination(id=profile_id, identity_id=profile_id, priority=10)
                ]
                c.request(
                    "POST",
                    "/v1/sites:apply",
                    json={
                        "spec": spec.model_dump(mode="json"),
                        "expected_revision": spec.revision,
                        "actor": "materials-source-onboarding",
                    },
                )
        if sid == "smm":
            from doxagent.site_strategy.schema import SiteStrategySpec

            current = SiteStrategySpec.model_validate(c.request("GET", "/v1/sites/" + sid))
            if (
                current.auth.body_requirement != "required"
                or current.auth.crawler_requirement != "none"
            ):
                current.auth.body_requirement = "required"
                current.auth.crawler_requirement = "none"
                c.request(
                    "POST",
                    "/v1/sites:apply",
                    json={
                        "spec": current.model_dump(mode="json"),
                        "expected_revision": current.revision,
                        "actor": "materials-source-licensed-body",
                    },
                )
        print(
            json.dumps(
                {"site_id": sid, "identity": profile_id, "idle_seconds": 300, "registered": True}
            )
        )


if __name__ == "__main__":
    main()
