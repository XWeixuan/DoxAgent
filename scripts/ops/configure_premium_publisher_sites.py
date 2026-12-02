"""Prepare publisher identities for anonymous probes and later subscriber login."""

import json

from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.cli import AdminClient
from doxagent.site_strategy.schema import (
    AccessCombination,
    BrowserIdentityAccess,
    BrowserIdentityLifecycle,
    BrowserIdentitySpec,
    BrowserProfile,
    BrowserRuntimeKind,
)
from doxagent.site_strategy.seeds import _site
from doxagent.site_strategy.tokens import read_token

BODY_PARAMETERS = {
    "ft": {"body_xpath": ['//*[@id="article-body"]']},
    "the_information": {
        "body_xpath": [
            '//*[contains(concat(" ",normalize-space(@class)," ")," clipperable-content ")]'
        ]
    },
}


def main():
    s = DoxAgentSettings()
    c = AdminClient(
        s.site_access_url, read_token(s.site_access_admin_token, s.site_access_admin_token_file)
    )
    known = {r["spec"]["site_id"]: r["spec"] for r in c.request("GET", "/v1/sites")}
    identities = {r["spec"]["identity_id"] for r in c.request("GET", "/v1/identities")}
    for sid, domains, url, support in (
        (
            "the_information",
            ("www.theinformation.com", "theinformation.com"),
            "https://www.theinformation.com/sessions/new",
            (
                "ti-assets.theinformation.com",
                "ddwl4m2hdecbv.cloudfront.net",
                "challenges.cloudflare.com",
                "cdn.cookielaw.org",
            ),
        ),
        ("ft", ("www.ft.com", "ft.com"), "https://www.ft.com/", ("accounts.ft.com",)),
    ):
        profile_id = sid + "-1"
        profiles = {
            r["profile_id"]: r for r in c.request("GET", "/v1/profiles", params={"site_id": sid})
        }
        if profile_id not in profiles:
            profile = BrowserProfile(
                profile_id=profile_id,
                site_id=sid,
                bound_egress_id="server-direct",
                directory_key=profile_id,
                login_url=url,
            )
            c.request("PUT", "/v1/profiles/" + profile_id, json=profile.model_dump(mode="json"))
        else:
            profile = BrowserProfile.model_validate(profiles[profile_id])
        if profile.login_url != url:
            profile.login_url = url
            c.request("PUT", "/v1/profiles/" + profile_id, json=profile.model_dump(mode="json"))
        if profile_id not in identities:
            identity = BrowserIdentitySpec(
                identity_id=profile_id,
                profile_id=profile_id,
                egress_id="server-direct",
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
                    "actor": "premium-publisher-onboarding",
                },
            )
        if sid not in known:
            spec = _site(
                sid,
                domains=domains,
                body="builtin:generic@1",
                egresses=("server-direct",),
                support=support,
                auth="optional",
                login_url=url,
                access_order=["http_public", "browser"],
            )
            spec.display_name = (
                "The Information / Subscription"
                if sid == "the_information"
                else "Financial Times / Subscription"
            )
            spec.challenge.unknown_handling = "human"
            spec.access.combinations = [
                AccessCombination(id=profile_id, identity_id=profile_id, priority=10)
            ]
            c.request(
                "POST",
                "/v1/sites:apply",
                json={
                    "spec": spec.model_dump(mode="json"),
                    "expected_revision": None,
                    "actor": "premium-publisher-onboarding",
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
                        "actor": "premium-publisher-onboarding",
                    },
                )
        from doxagent.site_strategy.schema import SiteStrategySpec

        current = SiteStrategySpec.model_validate(c.request("GET", "/v1/sites/" + sid))
        wanted = current.model_copy(deep=True)
        from doxagent.site_strategy.schema import DomainRole, DomainRule

        wanted.support_hosts = [DomainRule(host=h, role=DomainRole.ASSET) for h in support]
        wanted.auth.login_url = url
        wanted.auth.verification_url = (
            "https://www.theinformation.com/articles/openai-talks-put-jalapeno-ai-chips-sb-energy-data-center"
            if sid == "the_information"
            else "https://www.ft.com/content/fbff9c7c-4346-4e30-9110-50c6d13b8534"
        )
        wanted.auth.requirement = "required"
        wanted.auth.body_requirement = "required"
        wanted.auth.crawler_requirement = "none"
        wanted.body.access_order = ["browser"]
        wanted.body.parameters = {**wanted.body.parameters, **BODY_PARAMETERS[sid]}
        wanted.challenge.unknown_handling = "human"
        if wanted != current:
            c.request(
                "POST",
                "/v1/sites:apply",
                json={
                    "spec": wanted.model_dump(mode="json"),
                    "expected_revision": current.revision,
                    "actor": "premium-publisher-login-preparation",
                },
            )
        print(
            json.dumps(
                {"site_id": sid, "identity": profile_id, "idle_seconds": 300, "registered": True}
            )
        )


if __name__ == "__main__":
    main()
