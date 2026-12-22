import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { MetricStrip } from "@/components/business-metrics";
import { sourceNames, statusNames, nwdMetric } from "@/core/nwd";
import { formatInstant } from "@/core/format";
import NwdCaseDetails from "./nwd-case";
import { useRuntime } from "@/core/runtime";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Notice } from "@/components/state";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import "./nwd.css";

export default function Nwd() {
  const runtime = useRuntime(),
    cache = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const opener = useRef<HTMLButtonElement | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const open = (identity: string, button: HTMLButtonElement | null) => {
    opener.current = button;
    setSelected(identity);
  };
  const close = () => {
    setSelected(null);
    requestAnimationFrame(() => opener.current?.focus());
  };
  const key = [runtime.scope, "nwd"];
  const status = useQuery({
    queryKey: key,
    queryFn: ({ signal }) =>
      runtime.api.request("NwdStatus", "/strategies/nwd", { signal }),
    staleTime: 30_000,
    gcTime: 60_000,
    refetchOnMount: true,
  });
  const principal = useQuery({
    queryKey: [runtime.scope, "principal"],
    queryFn: ({ signal }) =>
      runtime.api.request("Principal", "/auth/me", { signal }),
  });
  const write = useMutation({
    mutationFn: (values: {
      enabled: boolean;
      service_tier: "default" | "fast";
      test_mode?: boolean;
    }) =>
      runtime.api.request("NwdConfig", "/strategies/nwd", {
        method: "POST",
        body: { revision: status.data!.data.config.revision, ...values },
      }),
    onSuccess: () => cache.invalidateQueries({ queryKey: key, exact: true }),
  });
  const data = status.data?.data,
    cfg = data?.config;
  const canOperate =
    !!principal.data?.data.can_operate && !!data?.installed && !write.isPending;
  return (
    <main id="main" className="ticker-workspace global-workspace nwd-page">
      <div className="nwd-toolbar">
        <h1>NWD</h1>
        {cfg && (
          <Badge variant="outline">{cfg.enabled ? "已启用" : "已暂停"}</Badge>
        )}
        <span>实验交易意图</span>
        <div className="nwd-controls">
          {cfg && (
            <Select
              value={cfg.test_mode ? "test" : "production"}
              disabled={!canOperate}
              onValueChange={(v) =>
                write.mutate({
                  enabled: cfg.enabled,
                  service_tier: cfg.service_tier,
                  test_mode: v === "test",
                })
              }
            >
              <SelectTrigger aria-label="时效模式">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectGroup>
                  <SelectItem value="test">测试 · 90 秒</SelectItem>
                  <SelectItem value="production">正式 · 60 秒</SelectItem>
                </SelectGroup>
              </SelectContent>
            </Select>
          )}
          {cfg && (
            <Select
              value={cfg.service_tier}
              disabled={!canOperate}
              onValueChange={(v) =>
                write.mutate({
                  enabled: cfg.enabled,
                  service_tier: v as "default" | "fast",
                })
              }
            >
              <SelectTrigger aria-label="W3 服务档位">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectGroup>
                  <SelectItem value="default">Sol High 普通</SelectItem>
                  <SelectItem value="fast">Sol High Fast</SelectItem>
                </SelectGroup>
              </SelectContent>
            </Select>
          )}
          {cfg && (
            <Button
              disabled={!canOperate}
              variant="outline"
              onClick={() =>
                write.mutate({
                  enabled: !cfg.enabled,
                  service_tier: cfg.service_tier,
                })
              }
            >
              {cfg.enabled ? "暂停" : "启用"}
            </Button>
          )}
          <Button
            variant="outline"
            disabled={status.isFetching || refreshing}
            onClick={async () => {
              setRefreshing(true);
              try {
                await Promise.all([
                  status.refetch(),
                  selected &&
                    cache.refetchQueries({
                      queryKey: [runtime.scope, "nwd-case", selected],
                      exact: true,
                      type: "active",
                    }),
                ]);
              } finally {
                setRefreshing(false);
              }
            }}
          >
            <RefreshCw data-icon="inline-start" />
            刷新
          </Button>
        </div>
      </div>
      {status.error && <Notice danger>{status.error.message}</Notice>}
      {write.error && <Notice danger>{write.error.message}</Notice>}
      {data && !data.installed && (
        <Notice>服务端尚未安装 NWD，启用操作不可用。</Notice>
      )}
      {data?.installed && cfg && data.effective?.revision !== cfg.revision && (
        <Notice>配置等待生效。</Notice>
      )}
      {data && (
        <section aria-label="NWD 累计指标">
          <div className="nwd-section-heading">
            <h2>累计指标</h2>
            <span>截至 {formatInstant(status.data!.meta.as_of)}</span>
          </div>
          <MetricStrip
            period="ALL"
            items={[
              {
                label: "总准入 · W4N",
                metric: nwdMetric("admitted", data.metrics.admitted),
              },
              {
                label: "W4N PASS / DROP",
                passRatioTitle:
                  "W4N PASS ÷ (PASS + DROP)；不含尚未产生 W4N 判定的 Case。",
                metric: nwdMetric("pass", data.metrics.w4n_pass),
                secondary: nwdMetric("drop", data.metrics.w4n_drop),
                passRatio: nwdMetric(
                  "pass_ratio",
                  data.metrics.w4n_pass + data.metrics.w4n_drop
                    ? data.metrics.w4n_pass /
                        (data.metrics.w4n_pass + data.metrics.w4n_drop)
                    : null,
                  true,
                ),
              },
              {
                label: "交易意图",
                metric: nwdMetric("intents", data.metrics.intents),
              },
              {
                label: "处理中",
                metric: nwdMetric("active", data.metrics.active),
              },
              {
                label: "过期",
                metric: nwdMetric("expired", data.metrics.expired),
              },
              {
                label: "失败",
                metric: nwdMetric("failed", data.metrics.failed),
              },
            ]}
          />
        </section>
      )}
      <div className="nwd-section-heading">
        <h2>最近 Case</h2>
        <span>
          {data
            ? `最近 ${data.cases.length} 条`
            : status.isPending
              ? "读取中"
              : "未加载"}
        </span>
      </div>
      <div className="nwd-results">
        <section className="nwd-cases" aria-label="NWD Cases">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>时间</TableHead>
                <TableHead>来源</TableHead>
                <TableHead>消息</TableHead>
                <TableHead>目标</TableHead>
                <TableHead>状态</TableHead>
                <TableHead>研判</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data?.cases.map((c) => (
                <TableRow
                  key={c.case_id}
                  data-state={selected === c.case_id ? "selected" : undefined}
                  onClick={(e) => {
                    if (!(e.target as Element).closest("button,a"))
                      open(c.case_id, e.currentTarget.querySelector("button"));
                  }}
                >
                  <TableCell>{formatInstant(c.created_at)}</TableCell>
                  <TableCell>
                    {sourceNames[c.source_id] ?? c.source_id}
                  </TableCell>
                  <TableCell>
                    <Button
                      variant="link"
                      className="nwd-case-link"
                      title={c.title ?? undefined}
                      onClick={(e) => open(c.case_id, e.currentTarget)}
                    >
                      {c.title ?? "—"}
                    </Button>
                  </TableCell>
                  <TableCell>{c.target_ticker ?? "—"}</TableCell>
                  <TableCell>{statusNames[c.status] ?? c.status}</TableCell>
                  <TableCell>
                    {c.w3_decision ?? c.w4n_decision ?? "—"}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          {data?.cases.length === 0 && (
            <Empty>
              <EmptyHeader>
                <EmptyTitle>暂无 Case</EmptyTitle>
              </EmptyHeader>
            </Empty>
          )}
        </section>
      </div>
      {selected && <NwdCaseDetails identity={selected} close={close} />}
    </main>
  );
}
