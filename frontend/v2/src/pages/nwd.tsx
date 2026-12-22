import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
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

const sourceNames: Record<string, string> = {
  businesswire_massive: "Business Wire",
  prnewswire_massive: "PR Newswire",
  globenewswire_massive: "GlobeNewswire",
  access_newswire_massive: "ACCESS Newswire",
  tmx_newsfile_massive: "TMX Newsfile",
  synoptic_prnewswire: "Synoptic PR Newswire",
  ibkr_broadtape_press: "IBKR BroadTape",
};
const statuses: Record<string, string> = {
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
const timeLabel = (value: string) =>
  new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(new Date(value));

export default function Nwd() {
  const runtime = useRuntime(),
    cache = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const key = [runtime.scope, "nwd"];
  const status = useQuery({
    queryKey: key,
    queryFn: ({ signal }) =>
      runtime.api.request("NwdStatus", "/strategies/nwd", { signal }),
  });
  const principal = useQuery({
    queryKey: [runtime.scope, "principal"],
    queryFn: ({ signal }) =>
      runtime.api.request("Principal", "/auth/me", { signal }),
  });
  const detail = useQuery({
    queryKey: [...key, selected],
    enabled: selected !== null,
    queryFn: ({ signal }) =>
      runtime.api.request(
        "NwdCase",
        `/strategies/nwd/cases/${encodeURIComponent(selected!)}`,
        { signal },
      ),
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
    onSuccess: () => cache.invalidateQueries({ queryKey: key }),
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
            disabled={status.isFetching}
            onClick={() => void status.refetch()}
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
                >
                  <TableCell>
                    <Button
                      variant="link"
                      onClick={() => setSelected(c.case_id)}
                    >
                      {timeLabel(c.created_at)}
                    </Button>
                  </TableCell>
                  <TableCell>
                    {sourceNames[c.source_id] ?? c.source_id}
                  </TableCell>
                  <TableCell>
                    <span
                      className="block max-w-60 truncate"
                      title={c.title ?? undefined}
                    >
                      {c.title ?? "—"}
                    </span>
                  </TableCell>
                  <TableCell>{c.target_ticker ?? "—"}</TableCell>
                  <TableCell>{statuses[c.status] ?? c.status}</TableCell>
                  <TableCell>
                    {c.w3_result?.decision ?? c.w4n_result?.decision ?? "—"}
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
        {selected && (
          <section className="nwd-detail" aria-label="Case 详情">
            <Button variant="ghost" onClick={() => setSelected(null)}>
              关闭详情
            </Button>
            {detail.error && <Notice danger>{detail.error.message}</Notice>}
            {detail.data && (
              <>
                <h2>{detail.data.data.target_ticker ?? "候选筛选"}</h2>
                <p>{detail.data.data.w4n_result?.reason}</p>
                <p>{detail.data.data.w3_result?.reason}</p>
                {detail.data.data.w3_result?.prior_expectation && (
                  <p>
                    原有认识：{detail.data.data.w3_result.prior_expectation}
                  </p>
                )}
                {detail.data.data.w3_result?.expectation_delta && (
                  <p>
                    本次修订：{detail.data.data.w3_result.expectation_delta}
                  </p>
                )}
                {detail.data.data.publication && (
                  <p>
                    公开时间（
                    {detail.data.data.publication.precision === "minute"
                      ? "分钟"
                      : "秒"}
                    精度）：{detail.data.data.publication.lower}
                  </p>
                )}
                {detail.data.data.error && (
                  <Notice danger>{detail.data.data.error}</Notice>
                )}
                <h3>{detail.data.data.message?.title}</h3>
                <p className="nwd-body">{detail.data.data.message?.body}</p>
              </>
            )}
          </section>
        )}
      </div>
    </main>
  );
}
