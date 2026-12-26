import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useRuntime } from "@/core/runtime";
import { sourceNames, statusNames } from "@/core/nwd";
import { formatInstant } from "@/core/format";
import { DetailPanel } from "@/components/page-kit";
import { Module, Notice } from "@/components/state";
import { Document } from "@/components/document";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";

export default function NwdCaseDetails({
  identity,
  close,
}: {
  identity: string;
  close: () => void;
}) {
  const { api, scope } = useRuntime();
  const detail = useQuery({
    queryKey: [scope, "nwd-case", identity],
    queryFn: ({ signal }) =>
      api.request(
        "NwdCase",
        `/strategies/nwd/cases/${encodeURIComponent(identity)}`,
        { signal },
      ),
    staleTime: 30_000,
    gcTime: 60_000,
    refetchOnMount: true,
  });
  return (
    <DetailPanel
      label="NWD 研判明细"
      className="case-drawer nwd-drawer"
      close={close}
    >
      <header>
        <h2>研判明细</h2>
        <div className="nwd-detail-actions">
          <Button
            variant="outline"
            disabled={detail.isFetching}
            onClick={() => void detail.refetch()}
          >
            <RefreshCw data-icon="inline-start" />
            刷新
          </Button>
          <Button variant="outline" onClick={close}>
            关闭
          </Button>
        </div>
      </header>
      <Module query={detail} label="NWD Case 详情">
        {(d) => (
          <div className="case-details">
            <h2>{d.summary.title ?? "无标题消息"}</h2>
            <div className="case-results">
              <Badge variant="outline">
                {statusNames[d.summary.status] ?? d.summary.status}
              </Badge>
              <Badge variant="secondary">
                {d.summary.target_ticker ?? "待选标的"}
              </Badge>
            </div>
            <dl className="nwd-facts">
              <div>
                <dt>来源</dt>
                <dd>
                  {sourceNames[d.summary.source_id] ?? d.summary.source_id}
                </dd>
              </div>
              <div>
                <dt>准入时间</dt>
                <dd>{formatInstant(d.summary.created_at)}</dd>
              </div>
              <div>
                <dt>
                  {d.publication?.evidence === "provider_clock"
                    ? "供应商时间"
                    : "公开时间"}
                </dt>
                <dd>
                  {d.publication
                    ? `${formatInstant(d.publication.lower)} · ${d.publication.precision === "minute" ? "分钟" : "秒"}精度`
                    : "未记录"}
                </dd>
              </div>
              <div>
                <dt>时效模式</dt>
                <dd>
                  {d.test_mode ? "测试" : "正式"} · {d.freshness_seconds} 秒
                </dd>
              </div>
              <div>
                <dt>候选标的</dt>
                <dd>
                  {d.candidates.map((c) => (
                    <Badge
                      variant="outline"
                      title={c.name ?? undefined}
                      key={c.ticker}
                    >
                      {c.ticker}
                    </Badge>
                  ))}
                </dd>
              </div>
            </dl>
            {d.error && (
              <Notice danger>
                {d.error}
                {d.attempts > 0 && ` · 重试 ${d.attempts} 次`}
              </Notice>
            )}
            <section className="nwd-stage">
              <header>
                <h3>W4N · 价值初筛</h3>
                {d.w4n && <Badge variant="outline">{d.w4n.decision}</Badge>}
              </header>
              {d.w4n ? (
                <Document markdown={d.w4n.reason} />
              ) : (
                <p>
                  {d.summary.status === "W4N_RUNNING"
                    ? "研判中"
                    : "尚无研判结果"}
                </p>
              )}
            </section>
            <section className="nwd-stage">
              <header>
                <h3>W3 · 交易研判</h3>
                {d.trade && <Badge variant="outline">{d.trade.decision}</Badge>}
              </header>
              {d.trade ? (
                <>
                  <Document markdown={d.trade.reason} />
                  {d.trade.prior_expectation && (
                    <>
                      <h4>原有认识</h4>
                      <Document markdown={d.trade.prior_expectation} />
                    </>
                  )}
                  {d.trade.expectation_delta && (
                    <>
                      <h4>本次修订</h4>
                      <Document markdown={d.trade.expectation_delta} />
                    </>
                  )}
                </>
              ) : (
                <p>
                  {d.w4n?.decision === "DROP"
                    ? "W4N 已筛除，未进入 W3"
                    : "尚无交易研判结果"}
                </p>
              )}
            </section>
            {d.message && (
              <section className="nwd-stage">
                <header>
                  <h3>原始消息</h3>
                  {/^https?:\/\//.test(d.message.url) && (
                    <a
                      href={d.message.url}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      查看来源
                    </a>
                  )}
                </header>
                <p className="nwd-body">{d.message.body}</p>
              </section>
            )}
          </div>
        )}
      </Module>
    </DetailPanel>
  );
}
