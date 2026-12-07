import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import type { Period } from "@contract";
import { createRuntime, RuntimeProvider } from "../../src/core/runtime";
import { createTestAuth } from "../fixtures/auth";
import * as wire from "../fixtures/wire";
import Overview from "../../src/pages/overview";
import "../../src/styles.css";
import "../../src/business.css";
import "../../src/refinement.css";

const runtime = createRuntime(createTestAuth());
const state = {
  revision: 0,
  requests: [] as { name: string; view: string | null }[],
};
Object.assign(window, { freshnessFixture: state });
const views = new Map<string, { revision: number; period: Period }>();
runtime.api.request = (async (name: string, path: string) => {
  const params = new URL(path, location.origin).searchParams;
  const view = params.get("view_id");
  state.requests.push({ name, view });
  if (name === "ReadContext") {
    const period = params.get("period") as Period;
    const context = wire.context(period);
    context.expires_at = new Date(Date.now() + 900_000).toISOString();
    views.set(context.view_id, { revision: state.revision, period });
    return { data: context };
  }
  if (name === "Capabilities") return { data: wire.capabilities };
  if (name === "Principal") return { data: { can_operate: false } };
  if (name === "OpenRouterBalance")
    return {
      data: wire.resource({
        status: "AVAILABLE",
        balance_usd: "5.37",
        checked_at: new Date().toISOString(),
      }),
    };
  const snapshot = views.get(view!);
  if (!snapshot) throw new Error("Missing frozen view");
  if (name === "Status")
    return {
      data: wire.resource({
        clock: wire.clock,
        normal_tickers: wire.value(3),
        blocked_tickers: wire.value(1),
        ib_gateway_live_status: "CONNECTED",
        ib_gateway_paper_status: "DISCONNECTED",
      }),
    };
  if (name === "Metrics") {
    const metrics = wire.metrics(snapshot.period);
    metrics.messages.current = wire.value(snapshot.revision ? "82" : "75");
    return { data: wire.resource(metrics) };
  }
  if (name === "Tickers") {
    const items = wire.rows();
    items[0].last_standard_message_at = wire.value(
      snapshot.revision ? "2026-12-07T09:18:33Z" : "2026-12-07T08:56:00Z",
    );
    return {
      data: wire.resource({
        items,
        has_more: false,
        next_cursor: null,
        limit: 50,
        snapshot_id: view,
      }),
    };
  }
  throw new Error(`Unexpected request: ${name}`);
}) as typeof runtime.api.request;
createRoot(document.getElementById("root")!).render(
  <RuntimeProvider runtime={runtime}>
    <BrowserRouter>
      <Overview />
    </BrowserRouter>
  </RuntimeProvider>,
);
