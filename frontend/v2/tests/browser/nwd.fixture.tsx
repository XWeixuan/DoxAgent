import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { createRuntime, RuntimeProvider } from "../../src/core/runtime";
import { createTestAuth } from "../fixtures/auth";
import { App } from "../../src/app";
import { ApiClient } from "../../src/core/api";
import type { NwdConfig, NwdCase, NwdCaseSummary } from "../../src/core/nwd";
import "../../src/styles.css";
import "../../src/business.css";
import "../../src/refinement.css";

const params = new URLSearchParams(location.search);
const readonly = params.has("readonly");
const counts = { status: 0, detail: 0, writes: 0 };
Object.assign(window, { nwdReads: counts });
const config: NwdConfig = {
  enabled: false,
  revision: 0,
  epoch: 0,
  service_tier: "default",
  test_mode: false,
  horizon: "intraday",
};
const summary: NwdCaseSummary = {
  case_id: "nwd:fixture",
  title: "Micron announces new supply agreement",
  status: "INTENT_RECORDED",
  created_at: "2026-12-22T10:00:00Z",
  updated_at: "2026-12-22T10:00:10Z",
  source_id: "businesswire_massive",
  target_ticker: "MU",
  w4n_decision: "PASS",
  w3_decision: "LONG",
};
const item: NwdCase = {
  summary,
  publication: {
    lower: "2026-12-22T10:00:00Z",
    upper: "2026-12-22T10:00:01Z",
    precision: "second",
    evidence: "publisher_feed",
  },
  candidates: [{ ticker: "MU", name: "Micron Technology" }],
  test_mode: true,
  freshness_seconds: 90,
  attempts: 0,
  error: null,
  w4n: { decision: "PASS", reason: "产能变化值得关注", target_ticker: "MU" },
  trade: {
    decision: "LONG",
    reason: "实验判断，未下单",
    prior_expectation: "old",
    expectation_delta: "new",
  },
  message: {
    title: summary.title,
    body: "Synthetic full article. ".repeat(100),
    url: "https://example.invalid",
    published_at: "2026-12-22T10:00:00Z",
  },
};
const dropped: NwdCase = {
  ...item,
  publication: {
    lower: "2026-12-22T10:00:00Z",
    upper: "2026-12-22T10:01:00Z",
    precision: "minute",
    evidence: "provider_clock",
  },
  summary: {
    ...summary,
    source_id: "ibkr_broadtape_press",
    case_id: "nwd:drop",
    title: "Micron announces conference appearance",
    status: "DROPPED",
    target_ticker: null,
    w4n_decision: "DROP",
    w3_decision: null,
  },
  trade: null,
  w4n: {
    decision: "DROP",
    reason: "日常会议通知，无新增经济影响",
    target_ticker: null,
  },
};
const coverage = {
  state: "COMPLETE",
  reasons: [],
  known_count: 1,
  excluded_count: 0,
  observed_through: null,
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
    counts.writes++;
    Object.assign(config, JSON.parse(String(init.body)));
    config.revision++;
    data = config;
  } else if (String(url).includes("/cases/")) {
    counts.detail++;
    if (params.has("detail-error"))
      return new Response(
        JSON.stringify({
          error: {
            code: "STORE_BUSY",
            message: "busy",
            retryable: false,
            request_id: "fixture",
            fields: [],
            content_id: null,
          },
        }),
        { status: 503 },
      );
    const record = String(url).includes("nwd%3Adrop") ? dropped : item;
    data = { state: "AVAILABLE", data: record, reason: null, coverage };
  } else {
    counts.status++;
    data = {
      strategy_id: "NWD",
      mode: "INTENTS_ONLY",
      installed: true,
      config,
      effective: config,
      metrics: {
        admitted: 127,
        w4n_pass: 25,
        w4n_drop: 99,
        intents: 8,
        active: 1,
        expired: 1,
        failed: 1,
      },
      cases: params.has("empty") ? [] : [summary, dropped.summary],
    };
  }
  return new Response(
    JSON.stringify({
      data,
      meta: {
        contract_version: "2.0.0-draft.2",
        workflow_generation: "V2",
        request_id: "fixture",
        view_id: null,
        scope_key: "strategy:NWD",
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
