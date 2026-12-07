import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";
import type { Period } from "@contract";
import { useViewRenewal } from "@/core/page-query";
import { useRuntime } from "@/core/runtime";
import { queryString, type Endpoints } from "@/core/api";
import type { PendingCommand } from "@/core/operations";
import { readOverviewContext } from "./context";
export const periods = [
  ["CURRENT_TRADING_DAY", "本交易日"],
  ["PREVIOUS_TRADING_DAY", "前一交易日"],
  ["TRADING_DAYS_7", "7 天"],
  ["TRADING_DAYS_30", "30 天"],
] as const;
export const filtersSupported = true;
export function overviewSummaryKey(
  scope: string,
  kind: "status" | "gateway",
  period: Period,
  calendarDefault: boolean,
  viewId?: string,
) {
  return [
    scope,
    `overview-${kind}`,
    period,
    calendarDefault,
    viewId ?? null,
  ] as const;
}
export function overviewGatewayReady(
  requestedPeriod: Period,
  resolvedPeriod: Period | undefined,
  calendarDefault: boolean,
) {
  return (
    !!resolvedPeriod && (!calendarDefault || resolvedPeriod === requestedPeriod)
  );
}
export function useOverview(
  period: Period,
  run: string,
  health: string,
  calendarDefault = false,
) {
  const runtime = useRuntime();
  const { query, api, scope } = runtime;
  const activeScope = useRef("");
  activeScope.current = JSON.stringify([
    scope,
    period,
    run,
    health,
    calendarDefault,
  ]);
  const contextKey = [scope, "context", "OVERVIEW", period, calendarDefault];
  const readContext = async (
    refresh: "OPEN" | "MANUAL",
    signal?: AbortSignal,
  ) => readOverviewContext(api, period, refresh, signal, calendarDefault);
  const context = useQuery({
    queryKey: contextKey,
    queryFn: ({ signal }) => readContext("OPEN", signal),
  });
  const load = async <K extends "Status" | "Metrics" | "Tickers">(
    name: K,
    path: string,
    signal?: AbortSignal,
    cursor?: string,
  ) => {
    const requestedScope = activeScope.current;
    const current = query.getQueryData<Endpoints["ReadContext"]>(contextKey);
    if (!current) throw new Error("请先重试页面读取范围。");
    const view = current.data.view_id;
    const response = await api.request(
      name,
      path +
        queryString({
          view_id: view,
          ...(name === "Tickers"
            ? {
                limit: "50",
                cursor,
                run_state: filtersSupported && run !== "ALL" ? run : undefined,
                health:
                  filtersSupported && health !== "ALL" ? health : undefined,
              }
            : {}),
        }),
      { signal, view },
    );
    if (
      activeScope.current !== requestedScope ||
      query.getQueryData<Endpoints["ReadContext"]>(contextKey)?.data.view_id !==
        view
    )
      throw new DOMException("View changed", "AbortError");
    if (response.data.state === "ERROR")
      throw new Error("该模块暂时无法读取，请重试。");
    return response;
  };
  const status = useQuery({
    queryKey: overviewSummaryKey(
      scope,
      "status",
      period,
      calendarDefault,
      context.data?.data.view_id,
    ),
    staleTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
    enabled: !!context.data,
    queryFn: ({ signal }) => load("Status", "/overview/status", signal),
  });
  const gateway = useQuery({
    queryKey: overviewSummaryKey(
      scope,
      "gateway",
      period,
      calendarDefault,
      context.data?.data.view_id,
    ),
    staleTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
    enabled:
      !!context.data &&
      overviewGatewayReady(
        period,
        context.data.data.period?.selected,
        calendarDefault,
      ),
    queryFn: ({ signal }) => load("Status", "/overview/gateway-status", signal),
  });
  const balance = useQuery({
    queryKey: [scope, "openrouter-balance"],
    queryFn: ({ signal }) =>
      api.request("OpenRouterBalance", "/overview/openrouter-balance", {
        signal,
      }),
    staleTime: 300_000,
    refetchInterval: 300_000,
    refetchOnWindowFocus: false,
  });
  const metrics = useQuery({
    queryKey: [scope, "overview-metrics", period],
    enabled: !!context.data,
    queryFn: ({ signal }) => load("Metrics", "/overview/metrics", signal),
  });
  const listKey = [scope, "overview-list", period, run, health];
  const list = useQuery({
    queryKey: listKey,
    enabled: !!context.data,
    queryFn: ({ signal }) => load("Tickers", "/overview/tickers", signal),
  });
  const capabilities = useQuery({
    queryKey: [scope, "capabilities"],
    queryFn: ({ signal }) =>
      api.request("Capabilities", "/capabilities", { signal }),
  });
  const principal = useQuery({
    queryKey: [scope, "principal"],
    queryFn: ({ signal }) => api.request("Principal", "/auth/me", { signal }),
  });
  const operations = useQuery<Record<string, PendingCommand>>({
    queryKey: [scope, "operations"],
    initialData: {},
    enabled: false,
  });
  async function refresh() {
    const requestedScope = activeScope.current;
    await query.cancelQueries({ queryKey: contextKey });
    await Promise.all([
      query.cancelQueries({ queryKey: [scope, "overview-status"] }),
      query.cancelQueries({ queryKey: [scope, "overview-gateway"] }),
      query.cancelQueries({ queryKey: [scope, "overview-metrics", period] }),
      query.cancelQueries({ queryKey: listKey }),
    ]);
    const before = query.getQueryData(contextKey);
    const fresh = await readContext("MANUAL");
    if (
      activeScope.current !== requestedScope ||
      scope !== runtime.scope ||
      query.getQueryData(contextKey) !== before
    )
      return;
    query.setQueryData(contextKey, fresh);
    await Promise.allSettled([
      status.refetch(),
      gateway.refetch(),
      balance.refetch(),
      metrics.refetch(),
      list.refetch(),
    ]);
  }
  async function nextPage() {
    const old = list.data;
    const page = old?.data.data;
    if (!page?.next_cursor) return;
    const result = await load(
      "Tickers",
      "/overview/tickers",
      undefined,
      page.next_cursor,
    );
    const next = result.data.data;
    if (!next || next.snapshot_id !== page.snapshot_id)
      throw new Error("列表快照已变化，请刷新后继续。");
    if (query.getQueryData(listKey) !== old) return;
    query.setQueryData(listKey, {
      ...result,
      data: {
        ...result.data,
        data: {
          ...next,
          items: [
            ...page.items,
            ...next.items.filter(
              (row) =>
                !page.items.some(
                  (item) => item.state.ticker === row.state.ticker,
                ),
            ),
          ],
        },
      },
    });
  }
  useViewRenewal(context.data?.data, refresh, 60_000);
  const contextBlocked = !context.data && context.isError;
  return {
    context,
    status: {
      ...status,
      isPending: status.isPending && !contextBlocked,
      error: contextBlocked ? context.error : status.error,
    },
    gateway,
    balance,
    metrics: {
      ...metrics,
      isPending: metrics.isPending && !contextBlocked,
      error: contextBlocked ? context.error : metrics.error,
    },
    list: {
      ...list,
      isPending: list.isPending && !contextBlocked,
      error: contextBlocked ? context.error : list.error,
    },
    capabilities,
    principal,
    operations,
    refresh,
    nextPage,
  };
}
