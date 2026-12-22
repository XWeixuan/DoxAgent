export interface NwdConfig {
  enabled: boolean;
  revision: number;
  epoch: number;
  service_tier: "default" | "fast";
  test_mode: boolean;
  horizon: string;
}
export interface NwdCase {
  case_id: string;
  strategy_id: string;
  status: string;
  created_at: string;
  source_id: string;
  target_ticker: string | null;
  title?: string | null;
  publication?: {
    lower: string;
    upper: string;
    precision: string;
    evidence: string;
  };
  w4n_result?: {
    decision: string;
    reason: string;
    target_ticker: string | null;
  };
  w3_result?: {
    decision: string;
    reason: string;
    prior_expectation: string | null;
    expectation_delta: string | null;
  };
  error?: string;
  message?: {
    title: string | null;
    body: string;
    url: string;
    published_at: string;
  };
  [key: string]: unknown;
}
export interface NwdStatus {
  strategy_id: "NWD";
  mode: "INTENTS_ONLY";
  installed: boolean;
  config: NwdConfig;
  effective: NwdConfig | null;
  cases: NwdCase[];
}
