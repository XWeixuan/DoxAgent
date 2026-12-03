import {
  ArrowDown,
  ArrowUp,
  Crosshair,
  ArrowLeftRight,
  MessagesSquare,
  Coins,
  CircleAlert,
  ChartNoAxesCombined,
  Info,
} from "lucide-react";
import type { Coverage, Metric, OverviewMetrics } from "@contract";
import { Badge } from "@/components/ui/badge";
import { changeText, metricText } from "@/core/format";

export function Comparison({
  metric,
  label,
}: {
  metric: Metric;
  label?: string;
}) {
  const text = changeText(metric);
  const Icon = text.startsWith("+")
    ? ArrowUp
    : text.startsWith("-")
      ? ArrowDown
      : null;
  return (
    <span
      className="comparison"
      data-direction={
        text.startsWith("+") ? "up" : text.startsWith("-") ? "down" : "flat"
      }
    >
      {label && <span>{label}</span>}
      {Icon && <Icon aria-hidden="true" />}
      {text.replace(/^[+-]/, "")}
      {metric.change_pct.state === "AVAILABLE" && (
        <span className="sr-only">
          {text.startsWith("-")
            ? "下降"
            : text.startsWith("+")
              ? "上升"
              : "持平"}
        </span>
      )}
    </span>
  );
}
export function MetricNote({
  metric,
}: {
  metric: Pick<Metric, "current" | "current_coverage" | "provisional">;
}) {
  return (
    <>
      {metric.current.state === "AVAILABLE" && (
        <CoverageNote coverage={metric.current_coverage} />
      )}
      {metric.provisional && (
        <Badge className="coverage-badge tone-warning" variant="outline">
          暂估
        </Badge>
      )}
    </>
  );
}
export function CoverageNote({ coverage }: { coverage: Coverage }) {
  if (coverage.state === "UNKNOWN")
    return (
      <span
        title="统计完整性尚未确认，当前数值可能未覆盖全部记录。"
        aria-label="统计完整性尚未确认"
      >
        <Info aria-hidden="true" size={14} />
      </span>
    );
  return coverage.state === "PARTIAL" ? (
    <Badge
      className="coverage-badge tone-warning"
      variant="outline"
      title={coverage.reasons.join(" · ")}
    >
      统计不完整
    </Badge>
  ) : null;
}
export function Metrics({
  data,
  prefix,
}: {
  data: OverviewMetrics;
  prefix: string;
}) {
  const cards: {
    title: string;
    content: React.ReactNode;
    foot: React.ReactNode;
    note?: Metric;
  }[] = [
    {
      title: `${prefix} Policy 命中`,
      content: (
        <>
          {metricText(data.policy_hits)}
          <small>条</small>
        </>
      ),
      foot: <Comparison metric={data.policy_hits} />,
      note: data.policy_hits,
    },
    {
      title: `${prefix}交易`,
      content: (
        <>
          {metricText(data.trade_executed)}
          <span className="metric-divider">/</span>
          {metricText(data.trade_triggered)}
        </>
      ),
      foot: (
        <>
          <Comparison label="执行" metric={data.trade_executed} />
          <Comparison label="触发" metric={data.trade_triggered} />
        </>
      ),
      note: data.trade_executed,
    },
    {
      title: `${prefix}消息`,
      content: (
        <>
          {metricText(data.messages)}
          <small>条</small>
        </>
      ),
      foot: (
        <>
          <span title="按 Ticker-Case 去重，含来源豁免及技术失败放行；仅统计已实际进入 W3 的消息。">
            W3 PASS {data.w3_entered ? metricText(data.w3_entered) : "未记录"}{" "}
            条
          </span>
          <Comparison metric={data.messages} />
        </>
      ),
      note: data.messages,
    },
    {
      title: `${prefix} token 成本`,
      content: metricText(data.api_token_cost, true),
      foot: <Comparison metric={data.api_token_cost} />,
      note: data.api_token_cost,
    },
    {
      title: "下游Case判定失败数",
      content: (
        <>
          {metricText(data.failed_cases)}
          <small>个</small>
        </>
      ),
      foot: <Comparison metric={data.failed_cases} />,
      note: data.failed_cases,
    },
    {
      title: `${prefix}收益变化`,
      content: (
        <div className="pnl-values">
          <div>
            <small>Paper</small>
            <span>{metricText(data.paper_realized_net_pnl, true)}</span>
            <MetricNote metric={data.paper_realized_net_pnl} />
          </div>
          <div>
            <small>Live</small>
            <span>{metricText(data.live_realized_net_pnl, true)}</span>
            <MetricNote metric={data.live_realized_net_pnl} />
          </div>
        </div>
      ),
      foot: (
        <>
          <Comparison label="P" metric={data.paper_realized_net_pnl} />
          <Comparison label="L" metric={data.live_realized_net_pnl} />
        </>
      ),
    },
  ];
  return (
    <div className="metrics-grid">
      {cards.map((card, i) => (
        <article className="metric-card" key={card.title}>
          <h3>
            {(() => {
              const Icon = [
                Crosshair,
                ArrowLeftRight,
                MessagesSquare,
                Coins,
                CircleAlert,
                ChartNoAxesCombined,
              ][i];
              return <Icon aria-hidden="true" />;
            })()}
            {card.title}
          </h3>
          <div className="metric-value">{card.content}</div>
          {card.note && <MetricNote metric={card.note} />}
          <div className="metric-foot">{card.foot}</div>
        </article>
      ))}
    </div>
  );
}
