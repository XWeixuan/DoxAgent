// Component and wire-contract fixture. No production authentication or writes.
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { createRuntime, RuntimeProvider } from "../../src/core/runtime";
import { createTestAuth } from "../fixtures/auth";
import { App } from "../../src/app";
import { ApiClient } from "../../src/core/api";
import type { NwdConfig, NwdCase } from "../../src/core/nwd";
import "../../src/styles.css";
import "../../src/business.css";
import "../../src/refinement.css";

const readonly = location.search.includes("readonly");
const config: NwdConfig = {
  enabled: false,
  revision: 0,
  epoch: 0,
  service_tier: "default",
  test_mode: false,
  horizon: "intraday",
};
const item: NwdCase = {
  case_id: "nwd:fixture",
  strategy_id: "NWD",
  status: "INTENT_RECORDED",
  created_at: "2026-12-22T10:00:00Z",
  source_id: "businesswire_massive",
  target_ticker: "MU",
  w4n_result: {
    decision: "PASS",
    reason: "产能变化值得关注",
    target_ticker: "MU",
  },
  w3_result: {
    decision: "LONG",
    reason: "实验判断，未下单",
    prior_expectation: "old",
    expectation_delta: "new",
  },
  message: {
    title: "Synthetic disclosure",
    body: "Synthetic full article. ".repeat(100),
    url: "https://example.invalid",
    published_at: "2026-12-22T10:00:00Z",
  },
};
const fetcher = (async (url: RequestInfo | URL, init?: RequestInit) => {
  let data: unknown;
  if (String(url).endsWith("/auth/me"))
    data = {
      user_id: "fixture",
      tier: "DEVELOPER",
      can_read: true,
      can_operate: !readonly,
    };
  else if (init?.method === "POST") {
    Object.assign(config, JSON.parse(String(init.body)));
    config.revision++;
    data = config;
  } else if (String(url).includes("/cases/")) data = item;
  else
    data = {
      strategy_id: "NWD",
      mode: "INTENTS_ONLY",
      installed: true,
      config,
      effective: config,
      cases: [item],
    };
  return new Response(
    JSON.stringify({
      data,
      meta: {
        contract_version: "2.0.0-draft.2",
        workflow_generation: "V2",
        request_id: "fixture",
        view_id: null,
        scope_key: "NWD",
        as_of: "2026-12-22T10:00:00Z",
        representation_revision: "fixture",
        freshness: "FRESH",
        refresh_error: null,
      },
    }),
    { headers: { "Content-Type": "application/json" } },
  );
}) as typeof fetch;
const auth = createTestAuth();
const runtime = createRuntime(auth);
runtime.api = new ApiClient(auth, fetcher);
history.replaceState(null, "", "/strategies/nwd" + location.search);
createRoot(document.getElementById("root")!).render(
  <RuntimeProvider runtime={runtime}>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </RuntimeProvider>,
);
