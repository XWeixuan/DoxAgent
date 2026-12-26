import { LoadMore } from "@/components/load-more";
import { Network, X, ArrowUpRight, Search } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useParams, useSearchParams } from "react-router-dom";
import type {
  Period,
  GraphBaseline,
  GraphDelta,
  GraphEdge,
  NodeId,
  CaseSummary,
  RuntimeMetrics,
  Metric,
  Response,
  Resource,
  Page,
} from "@contract";
import { useRuntime } from "@/core/runtime";
import { usePageContext, useRead, tickerPath, id } from "@/core/page-query";
import { usePages } from "@/core/paged-query";
import { useLive, useMinuteReads } from "@/core/live-query";
import { validateGraphRevision } from "@/core/updates";
import { queryString } from "@/core/api";
import { formatInstant, valueText, duration } from "@/core/format";
import { PageTitle, DetailPanel } from "@/components/page-kit";
import {
  PeriodPicker,
  MetricStrip,
  periods,
} from "@/components/business-metrics";
import { Module, Notice } from "@/components/state";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import CaseDetails from "./runtime-case";
import {
  collectRuntimeCases,
  downloadRuntimeCases,
} from "@/core/runtime-case-export";
export const nodeNames: Record<NodeId, string> = {
  SOURCE: "接收消息",
  W1: "W1 · 新旧判定",
  W2: "W2 · Policy 匹配",
  W3: "W3 · 二轮研判",
  W4: "W4 · 关注价值筛选",
  ARCHIVE: "归档",
  EVENT_DISCOVERY: "事件发现",
  FIRST_ROUND_TRADE: "一轮判定交易",
  POLICY_RELATED_EVENT: "policy相关事件",
  TRADE_INTENT: "交易意图产生",
  TRADE_EXECUTION: "交易执行",
  TRADE_NOT_EXECUTED: "交易未执行",
  FAILURE: "失败",
};
const resultNames = {
  ...nodeNames,
  BADCASE: "历史 Badcase",
  W4_DROP: "W4 DROP",
  LONG_W3_DECISION: "长研判耗时",
  SUSPECTED_DUPLICATE_HIT: "疑似重复命中",
};
function w4MetricItem(metrics: RuntimeMetrics) {
  const empty: Metric = {
    ...metrics.hit_cases,
    current: { state: "NOT_RECORDED", value: null, reason: "NOT_RECORDED" },
  };
  return {
    label: "W4 PASS / DROP",
    metric: metrics.w4_pass_cases ?? empty,
    secondary: metrics.w4_drop_cases ?? empty,
    passRatio: metrics.w4_pass_ratio ?? empty,
  };
}
export default function RuntimePage() {
  const { ticker = "" } = useParams();
  const [p, setP] = useSearchParams();
  const period = (periods.find((x) => x[0] === p.get("period"))?.[0] ??
    "CURRENT_TRADING_DAY") as Period;
  const c = usePageContext(ticker, "RUNTIME", period, { refreshReads: false });
  return (
    <>
      <PageTitle
        title={`${ticker} 运行状态`}
        refresh={c.refetch}
        readContext={c.data}
      >
        <PeriodPicker
          value={period}
          options={c.data?.data.period_options}
          onChange={(v) => {
            const n = new URLSearchParams(p);
            n.set("period", v);
            setP(n);
          }}
        />
      </PageTitle>
      {c.error && <Notice danger>{c.error.message}</Notice>}
      {c.data && (
        <RuntimeBody
          ticker={ticker}
          context={c.data}
          period={period}
          reset={() => void c.refetch()}
        />
      )}
    </>
  );
}
function RuntimeBody({
  ticker,
  context,
  period,
  reset,
}: {
  ticker: string;
  context: Response<import("@contract").ReadContext>;
  period: Period;
  reset: () => void;
}) {
  const { api, scope, query } = useRuntime();
  const view = context.data.view_id;
  const minuteKey = [scope, "runtime-minute-view", view];
  const minute = useQuery({
    queryKey: minuteKey,
    queryFn: async () => context,
    initialData: context,
  });
  const readView = minute.data.data.view_id;
  const [p, setP] = useSearchParams(),
    [node, setNode] = useState<NodeId>(),
    [selected, setSelected] = useState<{ id: string; view: string }>();
  const [exportSession, setExportSession] = useState<{
    viewId: string;
    period: Period;
    result: string | null;
    source: string | null;
    selectedIds: Set<string>;
  } | null>(null);
  const searchQuery = p.get("q") ?? "";
  const [search, setSearch] = useState(searchQuery);
  const [searchOpen, setSearchOpen] = useState(!!searchQuery);
  useEffect(() => {
    setSearch(searchQuery);
    if (searchQuery) setSearchOpen(true);
  }, [searchQuery]);
  const [exportBusy, setExportBusy] = useState(false);
  const [exportProgress, setExportProgress] = useState(0);
  const [exportError, setExportError] = useState("");
  const exportAbort = useRef<AbortController | null>(null);
  const completedExportCases = useRef(new Map<string, unknown>());
  const stopExport = () => {
    exportAbort.current?.abort();
    exportAbort.current = null;
    completedExportCases.current.clear();
    setExportBusy(false);
    setExportError("");
    setExportSession(null);
  };
  useEffect(() => () => exportAbort.current?.abort(), []);
  useEffect(() => {
    exportAbort.current?.abort();
    exportAbort.current = null;
    completedExportCases.current.clear();
    setExportBusy(false);
    setExportSession(null);
  }, [ticker, period, scope, view, searchQuery]);
  const listView = exportSession?.viewId ?? readView;
  const selectCase = (id: string) => setSelected({ id, view: readView });
  const openedFromLink = useRef<string | null>(null);
  const linkedCase = p.get("case");
  useEffect(() => {
    if (linkedCase && openedFromLink.current !== linkedCase) {
      openedFromLink.current = linkedCase;
      setSelected({ id: linkedCase, view: readView });
    }
  }, [linkedCase, readView]);
  const selectListedCase = (id: string) => setSelected({ id, view: listView });
  const metrics = useRead(
    "RuntimeMetrics",
    tickerPath(ticker) +
      "/runtime/metrics" +
      queryString({ view_id: readView }),
    readView,
  );
  const graphPath =
    tickerPath(ticker) +
    "/runtime/graph" +
    queryString({ view_id: view, limit: "20" });
  const graph = useRead("Graph", graphPath, view);
  const result = p.get("result") ?? undefined,
    source = p.get("source") ?? undefined;
  const cases = usePages<CaseSummary, "Cases">(
    "Cases",
    tickerPath(ticker) +
      "/runtime/cases" +
      queryString({
        view_id: listView,
        result,
        source_id: source,
        q: searchQuery || undefined,
        limit: "20",
      }),
    (r) => r.data,
    listView,
  );
  const detail = useRead(
    "Node",
    node
      ? tickerPath(ticker) +
          `/runtime/nodes/${id(node)}` +
          queryString({ view_id: readView, limit: "20" })
      : null,
    readView,
  );
  // A minute refresh updates only small current summaries. Graph and case bodies keep their own lifecycle.
  const minuteError = useMinuteReads(context, async () => {
    const next = await api.request(
      "ReadContext",
      "/read-context" +
        queryString({ ticker, page: "RUNTIME", period, refresh: "MINUTE" }),
    );
    const v = next.data.view_id;
    const metricPath =
      tickerPath(ticker) + "/runtime/metrics" + queryString({ view_id: v });
    const casePath =
      tickerPath(ticker) +
      "/runtime/cases" +
      queryString({
        view_id: v,
        result,
        source_id: source,
        q: searchQuery || undefined,
        limit: "20",
      });
    const m = await api.request("RuntimeMetrics", metricPath, { view: v });
    const c = exportSession
      ? null
      : await api.request("Cases", casePath, { view: v });
    if (node) {
      const path =
        tickerPath(ticker) +
        `/runtime/nodes/${id(node)}` +
        queryString({ view_id: v, limit: "20" });
      const n = await api.request("Node", path, { view: v });
      query.setQueryData([scope, "read", "Node", path, v], n);
    }
    query.setQueryData([scope, "read", "RuntimeMetrics", metricPath, v], m);
    if (c)
      query.setQueryData([scope, "pages", "Cases", casePath, v], {
        pages: [c],
        pageParams: [undefined],
      });
    query.setQueryData(minuteKey, next);
  });
  const streamError = useLive<GraphDelta>(
    tickerPath(ticker) +
      "/runtime/graph/events" +
      queryString({ view_id: view }),
    view,
    graph.data?.data.data?.stream_cursor,
    (d) => {
      query.setQueryData<Response<Resource<GraphBaseline>>>(
        [scope, "read", "Graph", graphPath, view],
        (old) => {
          const g = old?.data.data;
          if (!old || !g) return old;
          validateGraphRevision(g.graph_revision, d);
          const items = g.cases.items.filter(
            (c) => !d.remove_case_ids.includes(c.case_id),
          );
          for (const c of d.upsert_cases) {
            const at = items.findIndex((x) => x.case_id === c.case_id);
            if (at >= 0) items[at] = c;
            else items.unshift(c);
          }
          return {
            ...old,
            data: {
              ...old.data,
              data: {
                ...g,
                graph_revision: d.graph_revision,
                nodes: g.nodes.map(
                  (n) =>
                    d.replace_nodes.find((x) => x.node_id === n.node_id) ?? n,
                ),
                edges: d.replace_edges,
                cases: { ...g.cases, items: items.slice(0, g.cases.limit) },
              },
            },
          };
        },
      );
    },
    reset,
  );
  const set = (key: string, v: string) => {
    stopExport();
    const n = new URLSearchParams(p);
    if (v) n.set(key, v);
    else n.delete(key);
    setP(n);
  };
  const loadedCases = cases.data?.data.data?.items ?? [];
  const [caseSources, setCaseSources] = useState<{
    ticker: string;
    names: Map<string, string>;
  }>({ ticker, names: new Map() });
  useEffect(() => {
    const rows = cases.data?.data.data?.items;
    if (!rows) return;
    setCaseSources((current) => {
      const names = new Map(current.ticker === ticker ? current.names : []);
      for (const row of rows) names.set(row.source.source_id, row.source.name);
      if (source && !names.has(source)) names.set(source, source);
      if (
        current.ticker === ticker &&
        names.size === current.names.size &&
        [...names].every(([key, name]) => current.names.get(key) === name)
      )
        return current;
      return { ticker, names };
    });
  }, [cases.data, ticker, source]);
  const selectedCount = exportSession?.selectedIds.size ?? 0;
  const toggleSelected = (caseId: string) =>
    setExportSession((current) => {
      if (!current) return current;
      const ids = new Set(current.selectedIds);
      if (ids.has(caseId)) ids.delete(caseId);
      else ids.add(caseId);
      return { ...current, selectedIds: ids };
    });
  const toggleAll = () =>
    setExportSession((current) => {
      if (!current) return current;
      const ids = new Set(current.selectedIds);
      const all = loadedCases.every((row) => ids.has(row.case_id));
      for (const row of loadedCases) {
        if (all) ids.delete(row.case_id);
        else ids.add(row.case_id);
      }
      return { ...current, selectedIds: ids };
    });
  const confirmExport = async () => {
    if (!exportSession || exportBusy || !selectedCount) return;
    const controller = new AbortController();
    exportAbort.current = controller;
    setExportBusy(true);
    setExportProgress(0);
    setExportError("");
    try {
      const selectedIds = loadedCases
        .filter((row) => exportSession.selectedIds.has(row.case_id))
        .map((row) => row.case_id);
      if (selectedIds.length !== selectedCount)
        throw new Error("所选记录不在当前快照中，请重新选择。");
      const result = await collectRuntimeCases(
        api,
        {
          ticker,
          viewId: exportSession.viewId,
          period: exportSession.period,
          tradingDays:
            period === "ALL"
              ? null
              : (context.data.period?.current.trading_days ?? null),
          result: exportSession.result,
          sourceId: exportSession.source,
          caseIds: selectedIds,
        },
        controller.signal,
        (count) => setExportProgress(count),
        completedExportCases.current,
      );
      if (controller.signal.aborted) return;
      downloadRuntimeCases(result);
      completedExportCases.current.clear();
      setExportSession(null);
    } catch (error) {
      if (!controller.signal.aborted)
        setExportError(
          ["VIEW_EXPIRED", "CURSOR_EXPIRED"].includes(
            (error as { code?: string }).code ?? "",
          )
            ? "快照已过期，请取消并重新进入导出模式。"
            : (error as Error).message,
        );
    } finally {
      if (exportAbort.current === controller) {
        exportAbort.current = null;
        setExportBusy(false);
      }
    }
  };
  return (
    <>
      <Module query={metrics} label="运行指标">
        {(m) => (
          <MetricStrip
            period={period}
            items={[
              { label: "周期处理", metric: m.processed_cases },
              { label: "一轮判定延时 · s", metric: m.hot_path_mean_seconds },
              { label: "二轮研判延时 · s", metric: m.w3_mean_seconds },
              {
                label: "NEW / OLD",
                metric: m.new_cases,
                secondary: m.old_cases,
              },
              context.data.activation.data?.running_mode === "LIGHTWEIGHT"
                ? w4MetricItem(m)
                : {
                    label: "Policy 命中 / 相关（数量）",
                    metric: m.hit_cases,
                    secondary: m.related_cases,
                  },
              ...(m.long_w3_cases
                ? [{ label: "长研判耗时", metric: m.long_w3_cases }]
                : []),
              ...(m.non_model_mean_seconds
                ? [
                    {
                      label: "非模型调用延时 · s",
                      metric: m.non_model_mean_seconds,
                    },
                  ]
                : []),
              { label: "交易执行", metric: m.executed_cases },
            ]}
          />
        )}
      </Module>
      {streamError && <Notice danger>{streamError}</Notice>}
      {minuteError && <Notice danger>{minuteError}</Notice>}
      <div className={"runtime-flow-layout" + (node ? " has-node" : "")}>
        <Module query={graph} label="运行链路图">
          {(g) => (
            <FlowGraph
              graph={g}
              lightweight={
                context.data.activation.data?.running_mode === "LIGHTWEIGHT"
              }
              selected={node}
              pathEdges={detail.data?.data.data?.path_edges ?? []}
              select={setNode}
            />
          )}
        </Module>
        {node && (
          <section className="node-detail" id="runtime-node-detail">
            <header>
              <h2>
                <Network aria-hidden="true" />
                {nodeNames[node]}
                <span>节点详情</span>
              </h2>
              <Button variant="outline" onClick={() => setNode(undefined)}>
                关闭
              </Button>
            </header>
            <Module query={detail} label="节点详情">
              {(d) => (
                <>
                  <div className="node-statistics">
                    <span>
                      处理 <strong>{d.summary.case_count}</strong>
                    </span>
                    <span>
                      失败 <strong>{d.summary.failed_case_count}</strong>
                    </span>
                    <span>
                      平均延时{" "}
                      <strong>
                        {valueText(
                          d.summary.average_seconds,
                          (v) => v.toFixed(2) + "s",
                        )}
                      </strong>
                    </span>
                    {d.summary.low_confidence_case_count !== null && (
                      <span>
                        低置信度{" "}
                        <strong>{d.summary.low_confidence_case_count}</strong>
                      </span>
                    )}
                    <span className="node-latest">
                      最近处理{" "}
                      {valueText(d.summary.latest_processed_at, formatInstant)}
                    </span>
                    {d.summary.result_counts.map((r) => (
                      <span key={r.result}>
                        {resultNames[r.result]} {r.case_count}
                      </span>
                    ))}
                  </div>
                  <NodeCases
                    key={`${readView}:${node}`}
                    ticker={ticker}
                    node={node}
                    view={readView}
                    first={d.recent_cases}
                    select={selectCase}
                  />
                </>
              )}
            </Module>
          </section>
        )}
      </div>
      <section className="case-list">
        <div className="filter-bar">
          <h2>最近处理记录</h2>
          <div className="business-filters">
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="搜索处理记录"
              aria-expanded={searchOpen}
              aria-controls="runtime-case-search"
              onClick={() => setSearchOpen(!searchOpen)}
            >
              <Search />
            </Button>
            <label>
              结果
              <select
                value={result ?? ""}
                onChange={(e) => set("result", e.target.value)}
              >
                <option value="">全部结果</option>
                <option value="POLICY_HIT">Policy 命中</option>
                <option value="POLICY_RECALLED">Policy 召回</option>
                {(
                  [
                    "ARCHIVE",
                    "W4_DROP",
                    "EVENT_DISCOVERY",
                    "FIRST_ROUND_TRADE",
                    "POLICY_RELATED_EVENT",
                    "SUSPECTED_DUPLICATE_HIT",
                    "LONG_W3_DECISION",
                    "TRADE_INTENT",
                    "TRADE_EXECUTION",
                    "TRADE_NOT_EXECUTED",
                    "FAILURE",
                  ] as const
                ).map((r) => (
                  <option key={r} value={r}>
                    {resultNames[r]}
                  </option>
                ))}
              </select>
            </label>
            <label>
              来源
              <select
                value={source ?? ""}
                onChange={(e) => set("source", e.target.value)}
              >
                <option value="">全部消息源</option>
                {Array.from(
                  caseSources.ticker === ticker ? caseSources.names : [],
                ).map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </select>
            </label>
            {!exportSession ? (
              <Button
                variant="outline"
                disabled={!loadedCases.length}
                onClick={() => {
                  setExportError("");
                  setExportSession({
                    viewId: readView,
                    period,
                    result: result ?? null,
                    source: source ?? null,
                    selectedIds: new Set(),
                  });
                }}
              >
                导出
              </Button>
            ) : (
              <>
                <Button variant="ghost" onClick={stopExport}>
                  取消
                </Button>
                <Button
                  variant="ghost"
                  disabled={exportBusy || !loadedCases.length}
                  onClick={toggleAll}
                >
                  全选已加载 {loadedCases.length} 条
                </Button>
                <Button
                  variant="outline"
                  disabled={exportBusy || !selectedCount}
                  onClick={() => void confirmExport()}
                >
                  {exportBusy
                    ? `正在导出 ${exportProgress}/${selectedCount}`
                    : `确认导出（${selectedCount}）`}
                </Button>
              </>
            )}
          </div>
        </div>
        {searchOpen && (
          <form
            id="runtime-case-search"
            className="runtime-case-search"
            onSubmit={(e) => {
              e.preventDefault();
              set("q", search.trim());
            }}
          >
            <Input
              aria-label="搜索消息标题"
              placeholder="搜索消息标题"
              value={search}
              maxLength={200}
              onChange={(e) => setSearch(e.target.value)}
              autoFocus
            />
            <Button
              variant="ghost"
              type="submit"
              size="icon-sm"
              aria-label="执行搜索"
            >
              <Search />
            </Button>
            {searchQuery && (
              <Button
                variant="ghost"
                type="button"
                onClick={() => set("q", "")}
              >
                清除
              </Button>
            )}
          </form>
        )}
        {exportError && <Notice danger>{exportError}</Notice>}
        <Module query={cases} label="最近处理记录">
          {(d) => (
            <CaseRows
              rows={d.items}
              select={selectListedCase}
              selectedIds={exportSession?.selectedIds}
              toggleSelected={toggleSelected}
              toggleAll={toggleAll}
            />
          )}
        </Module>
        {cases.hasNextPage && (
          <LoadMore
            variant="outline"
            onClick={() => void cases.fetchNextPage()}
          >
            更早记录
          </LoadMore>
        )}
      </section>
      {selected && (
        <DetailPanel
          label="研判明细"
          className="case-drawer"
          close={() => setSelected(undefined)}
        >
          <header>
            <h2>研判明细</h2>
            <Button variant="outline" onClick={() => setSelected(undefined)}>
              关闭
            </Button>
          </header>
          <CaseDetails
            ticker={ticker}
            caseId={selected.id}
            view={selected.view}
          />
        </DetailPanel>
      )}
    </>
  );
}
const positions: Record<NodeId, [number, number]> = {
  SOURCE: [18, 172],
  W1: [234, 78],
  W2: [234, 256],
  W3: [464, 172],
  W4: [234, 256],
  ARCHIVE: [702, 24],
  EVENT_DISCOVERY: [702, 92],
  FIRST_ROUND_TRADE: [464, 78],
  POLICY_RELATED_EVENT: [464, 270],
  TRADE_INTENT: [702, 228],
  FAILURE: [702, 296],
  TRADE_EXECUTION: [918, 190],
  TRADE_NOT_EXECUTED: [918, 270],
};
const nodeColors: Record<NodeId, string> = {
  SOURCE: "#68616f",
  W1: "#42668b",
  W2: "#42668b",
  W3: "#a14066",
  W4: "var(--primary)",
  ARCHIVE: "#68616f",
  EVENT_DISCOVERY: "#42668b",
  FIRST_ROUND_TRADE: "var(--primary)",
  POLICY_RELATED_EVENT: "var(--muted-foreground)",
  TRADE_INTENT: "#8d4e79",
  TRADE_EXECUTION: "#317357",
  TRADE_NOT_EXECUTED: "#8a6572",
  FAILURE: "#b13a35",
};
export function FlowGraph({
  graph,
  selected,
  pathEdges,
  select,
  lightweight = false,
}: {
  graph: GraphBaseline;
  lightweight?: boolean;
  selected?: NodeId;
  pathEdges: GraphEdge[];
  select: (n?: NodeId) => void;
}) {
  const hidden = new Set<NodeId>(
    lightweight ? ["W2", "FIRST_ROUND_TRADE", "POLICY_RELATED_EVENT"] : ["W4"],
  );
  const edges = graph.edges.filter(
    (e) => !hidden.has(e.from) && !hidden.has(e.to),
  );
  const visiblePathEdges = pathEdges.filter(
    (e) => !hidden.has(e.from) && !hidden.has(e.to),
  );
  const layout = positions;
  const closed235 = lightweight && graph.edges.some(
    (edge) => edge.from === "W4" && edge.to === "W1" && edge.case_count > 0,
  );
  const mixed235 = closed235 && graph.edges.some(
    (edge) => edge.from === "SOURCE" && edge.to === "W1" && edge.case_count > 0,
  );
  const keep = new Set<NodeId>(selected ? [selected] : []);
  const paths = new Map(visiblePathEdges.map((e) => [e.edge_id, e]));
  visiblePathEdges.forEach((e) => {
    keep.add(e.from);
    keep.add(e.to);
  });
  return (
    <section className="flow-panel">
      <header className="flow-heading">
        <h2>
          <Network aria-hidden="true" />
          运行链路
        </h2>
        {selected && (
          <div>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="恢复完整链路"
              onClick={() => select(undefined)}
            >
              <X />
            </Button>
          </div>
        )}
      </header>
      <div className="runtime-graph-scroll">
        <svg
          className="runtime-graph"
          viewBox="0 0 1090 400"
          role="group"
          aria-label="Runtime Case 流向"
          onClick={() => select(undefined)}
        >
          <defs>
            <marker
              id="flow-arrow-v2"
              viewBox="0 0 10 10"
              refX="9"
              refY="5"
              markerWidth="5"
              markerHeight="5"
              orient="auto"
            >
              <path d="M0 0L10 5L0 10z" fill="context-stroke" />
            </marker>
          </defs>
          <g className="stage-labels">
            <text x="18" y="16">
              接收
            </text>
            <text x="234" y="16">
              {closed235 ? (mixed235 ? "W1 / W4 消息判定" : "W4 → W1 休市判定")
                : lightweight ? "W1 / W4 并行判定" : "一轮并行判定"}
            </text>
            <text x="464" y="16">
              二轮研判
            </text>
            <text x="702" y="16">
              研判结果
            </text>
            <text x="918" y="16">
              交易执行
            </text>
          </g>
          {edges.map((e) => {
            const [ax, ay] = layout[e.from],
              [bx, by] = layout[e.to];
            const sx = ax + 156,
              sy = ay + 27,
              ty = by + 27;
            const bypass = bx === layout.TRADE_INTENT[0] && e.from !== "W3";
            let d: string, lx: number, ly: number;
            if (ax === bx) {
              const start = ay + (ay < by ? 54 : 0);
              const end = by + (ay < by ? 0 : 54);
              const center = ax + 78;
              d = `M${center} ${start} V${end}`;
              lx = center + 18;
              ly = (start + end) / 2;
            } else if (bypass) {
              const upper = by < 172;
              const lane = upper ? 38 : 389;
              const junction = sx + 22,
                arrival = 666;
              d = `M${sx} ${sy} H${junction - 8} Q${junction} ${sy} ${junction} ${sy + (upper ? -8 : 8)} V${lane + (upper ? 8 : -8)} Q${junction} ${lane} ${junction + 8} ${lane} H${arrival - 8} Q${arrival} ${lane} ${arrival} ${lane + (upper ? 8 : -8)} V${ty + (upper ? -8 : 8)} Q${arrival} ${ty} ${arrival + 8} ${ty} H${bx}`;
              const peers = edges.filter(
                (edge) =>
                  layout[edge.to][0] === layout.TRADE_INTENT[0] &&
                  edge.from !== "W3" &&
                  layout[edge.to][1] < 172 === upper,
              );
              lx =
                430 +
                ((peers.findIndex((edge) => edge.edge_id === e.edge_id) + 0.5) *
                  180) /
                  peers.length;
              ly = lane;
            } else {
              const bend = (bx - sx) / 2;
              d = `M${sx} ${sy} C${sx + bend} ${sy},${bx - bend} ${ty},${bx} ${ty}`;
              lx = (sx + bx) / 2;
              ly = (sy + ty) / 2;
            }
            const count =
              selected && paths.has(e.edge_id)
                ? paths.get(e.edge_id)!.case_count
                : e.case_count;
            const visible = !selected || paths.has(e.edge_id);
            return (
              <g key={e.edge_id} opacity={visible ? 1 : 0} pointerEvents="none">
                <path
                  d={d}
                  fill="none"
                  stroke={selected ? nodeColors[selected] : "#ad98aa"}
                  strokeWidth={1.5 + Math.min(1.5, Math.log2(count + 1) / 4)}
                  markerEnd="url(#flow-arrow-v2)"
                />
                <g
                  className="edge-counter"
                  transform={`translate(${lx},${ly})`}
                >
                  <rect x="-16" y="-11" width="32" height="22" rx="7" />
                  <text textAnchor="middle" y="4">
                    {count}
                  </text>
                </g>
              </g>
            );
          })}
          {graph.nodes
            .filter((n) => !hidden.has(n.node_id))
            .map((n) => {
              const [x, y] = layout[n.node_id];
              const color = nodeColors[n.node_id];
              return (
                <g
                  key={n.node_id}
                  className="graph-node"
                  role="button"
                  tabIndex={0}
                  aria-label={nodeNames[n.node_id]}
                  aria-pressed={selected === n.node_id}
                  transform={`translate(${x},${y})`}
                  opacity={!selected || keep.has(n.node_id) ? 1 : 0.25}
                  style={{ "--node-color": color } as React.CSSProperties}
                  onClick={(e) => {
                    e.stopPropagation();
                    select(n.node_id);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      select(n.node_id);
                    }
                  }}
                >
                  <rect
                    className="node-surface"
                    width="156"
                    height="54"
                    rx="7"
                  />
                  <rect
                    className="node-accent"
                    width="3"
                    height="30"
                    y="12"
                    rx="1.5"
                  />
                  <text className="node-title" x="15" y="21">
                    {nodeNames[n.node_id]}
                  </text>
                  <text className="node-count" x="15" y="45">
                    {n.case_count}
                  </text>
                  <text className="node-open" x="132" y="43">
                    ↗
                  </text>
                </g>
              );
            })}
        </svg>
      </div>
    </section>
  );
}
function NodeCases({
  ticker,
  node,
  view,
  first,
  select,
}: {
  ticker: string;
  node: NodeId;
  view: string;
  first: Page<CaseSummary>;
  select: (id: string) => void;
}) {
  const [more, setMore] = useState(false);
  const q = usePages<CaseSummary, "Cases">(
    "Cases",
    more
      ? tickerPath(ticker) +
          `/runtime/nodes/${id(node)}/cases` +
          queryString({ view_id: view, limit: "20" })
      : null,
    (r) => r.data,
    view,
    first,
  );
  return (
    <>
      <CaseRows
        compact
        rows={q.data?.data.data?.items ?? first.items}
        select={select}
      />
      {(q.hasNextPage || (!more && first.has_more)) && (
        <LoadMore
          variant="outline"
          disabled={q.isFetchingNextPage}
          onClick={() => (more ? void q.fetchNextPage() : setMore(true))}
        >
          更多节点记录
        </LoadMore>
      )}
      {q.error && <Notice danger>{q.error.message}</Notice>}
    </>
  );
}
function CaseState({ row: c }: { row: CaseSummary }) {
  return (
    <span className="case-state">
      {(
        {
          COMPLETED: "已完成",
          SUCCEEDED: "已完成",
          FAILED: "失败",
          RUNNING: "处理中",
          CREATED: "待处理",
          PENDING_RETRY: "等待重试",
          RETRY_PENDING: "等待重试",
          ADJUDICATED: "已判定",
          PENDING_W3: "等待二轮研判",
          UNAVAILABLE: "不可用",
        } as Record<string, string>
      )[c.status] ?? c.status}
    </span>
  );
}
function CaseResults({ row: c }: { row: CaseSummary }) {
  const judgements = c.results.filter(
    (r) => r !== "TRADE_EXECUTION" && r !== "TRADE_NOT_EXECUTED",
  );
  return (
    <div className="case-results">
      {c.w3_decision?.value && (
        <span className="domain-tag">
          {c.w3_decision.value === "NO_TRADE" ? "不交易" : c.w3_decision.value}
        </span>
      )}
      {c.w3_decision?.value && c.w3_operations_status === "FAILED" && (
        <span className="domain-tag result-FAILURE">后置处理失败</span>
      )}
      {c.w3_decision?.value &&
        c.w3_operations_status &&
        !["COMMITTED", "FAILED"].includes(c.w3_operations_status) && (
          <span className="case-source">后置处理中</span>
        )}
      {!judgements.length && !c.w3_decision?.value && (
        <span className="case-source">
          {c.result_settled ? "结果未记录" : "尚未形成结果"}
        </span>
      )}
      {c.w4_decision === "DROP" && <span className="domain-tag result-W4_DROP">W4 DROP</span>}
      {[...(c.first_round_tags ?? []), ...(c.runtime_tags ?? [])].map((tag) => (
        <span className="domain-tag" key={tag}>
          {resultNames[tag]}
        </span>
      ))}
      {judgements.map((r) => (
        <span className={"domain-tag result-" + r} key={r}>
          {resultNames[r]}
        </span>
      ))}
    </div>
  );
}
function CaseTrade({ row: c }: { row: CaseSummary }) {
  const label = c.trade.reason_codes.includes("DELIVERY_FAILED")
    ? "意图投递失败"
    : c.trade.reason_codes.includes("DELIVERY_FAILED_EXECUTION_UNKNOWN")
      ? "投递失败，执行待核对"
      : {
          EXECUTED: "交易执行",
          EXIT_SIGNAL: "反向退出信号",
          NOT_EXECUTED: c.trade.reason_codes.includes("OPPOSITE_EXIT_CYCLE_LOCKED")
            ? "本周期已锁定" : "交易未执行",
          PENDING: "等待执行",
          UNKNOWN: "执行结果未知",
          NOT_APPLICABLE: "—",
        }[c.trade.state];
  return (
    <span
      className={"case-trade state-" + c.trade.state}
      title={c.trade.reason_codes.join("、")}
    >
      {label}
    </span>
  );
}
export function CaseRows({
  rows,
  select,
  compact = false,
  selectedIds,
  toggleSelected,
  toggleAll,
}: {
  rows: CaseSummary[];
  select: (id: string) => void;
  compact?: boolean;
  selectedIds?: Set<string>;
  toggleSelected?: (id: string) => void;
  toggleAll?: () => void;
}) {
  if (!rows.length) return <Notice>当前范围没有处理记录</Notice>;
  if (compact)
    return (
      <div className="node-case-rows">
        {rows.map((c) => (
          <button key={c.case_id} onClick={() => select(c.case_id)}>
            <strong>{valueText(c.title)}</strong>
            <div className="node-case-meta">
              <span>{c.source_name ?? c.source.name}</span>
              <span>{valueText(c.duration_seconds, duration)}</span>
            </div>
            <CaseResults row={c} />
            <CaseTrade row={c} />
            <CaseState row={c} />
            <div className="node-case-times">
              <span>接收 {formatInstant(c.received_at)}</span>
              <span>完成 {valueText(c.completed_at, formatInstant)}</span>
            </div>
          </button>
        ))}
      </div>
    );
  return (
    <div className="case-table-wrap">
      <table className="case-table">
        <colgroup>
          {selectedIds && <col className="case-check-col" />}
          <col className="case-title-col" />
          <col className="case-result-col" />
          <col className="case-trade-col" />
          <col className="case-status-col" />
          <col />
          <col />
          <col className="case-time-col" />
          <col className="case-action-col" />
        </colgroup>
        <thead>
          <tr>
            {selectedIds && (
              <th scope="col">
                <input
                  type="checkbox"
                  aria-label="全选已加载记录"
                  checked={rows.every((c) => selectedIds.has(c.case_id))}
                  ref={(input) => {
                    if (input)
                      input.indeterminate =
                        rows.some((c) => selectedIds.has(c.case_id)) &&
                        !rows.every((c) => selectedIds.has(c.case_id));
                  }}
                  onChange={toggleAll}
                />
              </th>
            )}
            <th scope="col">消息 / 来源</th>
            <th scope="col">研判结果</th>
            <th scope="col">交易执行</th>
            <th scope="col">状态</th>
            <th scope="col">接收时间</th>
            <th scope="col">完成时间</th>
            <th scope="col">耗时</th>
            <th scope="col">
              <span className="sr-only">详情</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((c) => (
            <tr key={c.case_id} onClick={() => select(c.case_id)}>
              {selectedIds && (
                <td>
                  <input
                    type="checkbox"
                    aria-label={`选择${valueText(c.title)}`}
                    checked={selectedIds.has(c.case_id)}
                    onClick={(e) => e.stopPropagation()}
                    onChange={() => toggleSelected?.(c.case_id)}
                  />
                </td>
              )}
              <td>
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    select(c.case_id);
                  }}
                  className="case-title-button"
                >
                  {valueText(c.title)}
                </button>
                <span className="case-source">
                  {c.source_name ?? c.source.name}
                </span>
              </td>
              <td>
                <CaseResults row={c} />
              </td>
              <td>
                <CaseTrade row={c} />
              </td>
              <td>
                <CaseState row={c} />
              </td>
              <td>{formatInstant(c.received_at)}</td>
              <td>{valueText(c.completed_at, formatInstant)}</td>
              <td className="numeric">
                {valueText(c.duration_seconds, duration)}
              </td>
              <td>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={"查看研判明细：" + valueText(c.title)}
                  onClick={(e) => {
                    e.stopPropagation();
                    select(c.case_id);
                  }}
                >
                  <ArrowUpRight />
                </Button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
