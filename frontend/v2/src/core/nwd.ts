import type { Metric } from "@contract";

export interface NwdConfig {
  enabled: boolean;
  revision: number;
  epoch: number;
  service_tier: "default" | "fast";
  test_mode: boolean;
  horizon: string;
}
export interface NwdCaseSummary {
  case_id: string;
  title: string | null;
  status: string;
  created_at: string;
  updated_at: string;
  source_id: string;
  target_ticker: string | null;
  w4n_decision: string | null;
  w3_decision: string | null;
}
export interface NwdCase {
  summary: NwdCaseSummary;
  publication: {
    lower: string;
    upper: string;
    precision: string;
    evidence: string;
  } | null;
  candidates: { ticker: string; name: string | null }[];
  w4n: {
    decision: string;
    reason: string;
    target_ticker: string | null;
  } | null;
  trade: {
    decision: string;
    reason: string;
    prior_expectation: string | null;
    expectation_delta: string | null;
  } | null;
  error: string | null;
  attempts: number;
  freshness_seconds: number;
  test_mode: boolean;
  message: {
    title: string | null;
    body: string;
    url: string;
    published_at: string;
  } | null;
}
export interface NwdMetrics {
  admitted: number;
  w4n_pass: number;
  w4n_drop: number;
  intents: number;
  active: number;
  expired: number;
  failed: number;
}
export interface NwdStatus {
  strategy_id: "NWD";
  mode: "INTENTS_ONLY";
  installed: boolean;
  config: NwdConfig;
  effective: NwdConfig | null;
  metrics: NwdMetrics;
  cases: NwdCaseSummary[];
}
export const sourceNames: Record<string, string> = {
  businesswire_massive: "Business Wire",
  prnewswire_massive: "PR Newswire",
  globenewswire_massive: "GlobeNewswire",
  access_newswire_massive: "ACCESS Newswire",
  tmx_newsfile_massive: "TMX Newsfile",
  synoptic_prnewswire: "Synoptic PR Newswire",
  ibkr_broadtape_press: "IBKR BroadTape",
};
export const statusNames: Record<string, string> = {
  W4N_PENDING: "W4N 待研判",
  W4N_RUNNING: "W4N 研判中",
  W3_PENDING: "W3 待研判",
  W3_RUNNING: "W3 研判中",
  INTENT_RECORDED: "意图已记录",
  NO_TRADE: "不交易",
  DROPPED: "已筛除",
  FAILED: "失败",
  EXPIRED: "已过期",
  CANCELLED: "已取消",
};
export function nwdMetric(
  id: string,
  count: number | null,
  ratio = false,
): Metric {
  return {
    metric_id: id,
    unit: ratio ? "RATIO" : "COUNT",
    current:
      count === null
        ? { state: "NOT_PRODUCED", value: null, reason: "NOT_PRODUCED" }
        : { state: "AVAILABLE", value: String(count), reason: null },
    previous: {
      state: "NOT_APPLICABLE",
      value: null,
      reason: "NOT_APPLICABLE",
    },
    change_pct: {
      state: "NOT_APPLICABLE",
      value: null,
      reason: "NOT_APPLICABLE",
    },
    current_coverage: {
      state: "COMPLETE",
      reasons: [],
      known_count: null,
      excluded_count: 0,
      observed_through: null,
    },
    previous_coverage: null,
    provisional: false,
  };
}
