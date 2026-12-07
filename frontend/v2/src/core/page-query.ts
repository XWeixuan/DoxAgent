import { useEffect, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import type {
  PageKind,
  Period,
  Resource,
  Response,
  ReadContext,
} from "@contract";
import { useRuntime } from "./runtime";
import { ApiFailure, queryString, type Endpoints } from "./api";

export function usePageContext(
  ticker: string,
  page: PageKind,
  period?: Period,
  options: { renew?: boolean; refreshReads?: boolean } = {},
) {
  const { api, scope, query: cache } = useRuntime();
  const key = [scope, ticker, page, "context", period];
  const result = useQuery({
    queryKey: key,
    queryFn: ({ signal }) =>
      api.request(
        "ReadContext",
        "/read-context" +
          queryString({ ticker: ticker || undefined, page, period }),
        { signal },
      ),
  });
  const refetch = async () => {
    const before = cache.getQueryData(key);
    const next = await api.request(
      "ReadContext",
      "/read-context" +
        queryString({
          ticker: ticker || undefined,
          page,
          period,
          refresh: "MANUAL",
        }),
    );
    if (options.refreshReads === false) {
      // Minute reads may hold a different, expired view. Let each module load
      // the new context instead of requiring old-view reads to succeed first.
      if (cache.getQueryData(key) === before) cache.setQueryData(key, next);
      return next;
    }
    const old = result.data?.data.view_id,
      view = next.data.view_id;
    const otherContexts = cache
      .getQueryCache()
      .findAll()
      .filter(
        (q) =>
          q.isActive() &&
          q.queryKey[0] === scope &&
          q.queryKey[1] === ticker &&
          q.queryKey[2] === page &&
          q.queryKey[3] === "context" &&
          q.queryKey[4] !== period,
      );
    const contextUpdates = await Promise.all(
      otherContexts.map(async (q) => ({
        key: q.queryKey,
        old: (q.state.data as Response<ReadContext>).data.view_id,
        data: await api.request(
          "ReadContext",
          "/read-context" +
            queryString({
              ticker,
              page,
              period: q.queryKey[4] as Period | undefined,
              refresh: "MANUAL",
            }),
        ),
      })),
    );
    const views = new Map<string, string>(old ? [[old, view]] : []);
    for (const c of contextUpdates) views.set(c.old, c.data.data.view_id);
    const active = cache
      .getQueryCache()
      .findAll()
      .filter(
        (q) =>
          q.isActive() &&
          q.queryKey[0] === scope &&
          ["read", "pages"].includes(String(q.queryKey[1])) &&
          !(
            q.queryKey[1] === "pages" &&
            (q.state.data as { pageParams?: unknown[] } | undefined)
              ?.pageParams?.[0]
          ) &&
          (ticker
            ? String(q.queryKey[3]).startsWith(tickerPath(ticker) + "/")
            : String(q.queryKey[3]).startsWith("/audit/cost/")),
      );
    const reads = await Promise.all(
      active.map(async (q) => {
        const name = q.queryKey[2] as keyof Endpoints,
          path = String(q.queryKey[3]);
        const priorView = q.queryKey[4] as string | undefined;
        const expected = priorView
          ? (views.get(priorView) ?? priorView)
          : undefined;
        const updated =
          priorView && expected !== priorView
            ? path.replace(
                `view_id=${encodeURIComponent(priorView)}`,
                `view_id=${encodeURIComponent(expected!)}`,
              )
            : path;
        if (q.queryKey[1] === "pages") {
          const pages = [],
            pageParams = [];
          // A new view starts at the first page, without old-view cursors.
          const response = await api.request(name, updated, { view: expected });
          pages.push(response);
          pageParams.push(undefined);
          return {
            key: [scope, "pages", name, updated, expected],
            data: { pages, pageParams },
          };
        }
        const data = await api.request(name, updated, { view: expected });
        return { key: [scope, "read", name, updated, expected], data };
      }),
    );
    if (cache.getQueryData(key) !== before) return next;
    if (
      contextUpdates.some(
        (c) =>
          cache.getQueryData<Response<ReadContext>>(c.key)?.data.view_id !==
          c.old,
      )
    )
      return next;
    for (const item of reads) cache.setQueryData(item.key, item.data);
    cache.setQueryData(key, next);
    for (const c of contextUpdates) cache.setQueryData(c.key, c.data);
    await cache.refetchQueries({
      predicate: (q) =>
        q.isActive() &&
        q.queryKey[0] === scope &&
        q.queryKey[1] === "bus-minute" &&
        q.queryKey[2] === ticker,
    });
    return next;
  };
  useViewRenewal(
    options.renew === false ? undefined : result.data?.data,
    refetch,
  );
  return { ...result, refetch };
}
export function useRead<K extends keyof Endpoints>(
  name: K,
  path: string | null,
  view?: string,
  options: { refetchOnWindowFocus?: boolean | "always" } = {},
) {
  const { api, scope } = useRuntime();
  return useQuery({
    queryKey: [scope, "read", name, path, view],
    enabled: !!path,
    ...options,
    queryFn: async ({ signal }) => {
      const result = await api.request(name, path!, { signal, view });
      const data = result.data as unknown as Resource<unknown>;
      if (data?.state === "ERROR")
        throw new ApiFailure("READ_FAILED", "读取失败，已保留原有内容。");
      return result;
    },
  });
}
export function unwrap<T>(response?: Response<Resource<T>>) {
  return response?.data.data;
}
export const tickerPath = (ticker: string) =>
  `/tickers/${encodeURIComponent(ticker)}`;
export const id = encodeURIComponent;

export function useViewRenewal(
  context: ReadContext | undefined,
  renewView: () => Promise<unknown>,
  refreshIntervalMs?: number,
) {
  const renewing = useRef(false);
  const renewal = useRef(renewView);
  renewal.current = renewView;
  const expiry = context?.expires_at;
  const viewId = context?.view_id;
  useEffect(() => {
    if (!expiry) return;
    let timer: ReturnType<typeof setTimeout>;
    let disposed = false;
    const refreshAt =
      refreshIntervalMs === undefined
        ? Infinity
        : Date.now() + refreshIntervalMs;
    const renew = async () => {
      if (disposed || document.visibilityState === "hidden") return;
      if (renewing.current) {
        clearTimeout(timer);
        timer = setTimeout(renew, 1000);
        return;
      }
      clearTimeout(timer);
      renewing.current = true;
      try {
        await renewal.current();
      } catch {
        // Keep the last usable view when the refresh fails.
      } finally {
        renewing.current = false;
        // A replacement view normally disposes this effect. Retry if it did not,
        // including a refresh discarded by the existing concurrent-view guard.
        if (!disposed) timer = setTimeout(renew, 30_000);
      }
    };
    const remaining = () =>
      Math.min(Date.parse(expiry) - 60_000, refreshAt) - Date.now();
    timer = setTimeout(renew, Math.max(1000, remaining()));
    const visible = () => {
      if (remaining() <= 0) void renew();
    };
    document.addEventListener("visibilitychange", visible);
    return () => {
      disposed = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [expiry, viewId, refreshIntervalMs]);
}
