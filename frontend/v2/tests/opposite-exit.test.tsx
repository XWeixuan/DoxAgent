import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { CaseSummary } from "@contract";
import { CaseRows } from "../src/pages/runtime";
import { value } from "./fixtures/wire";

describe("opposite signal presentation", () => {
  function render(state: "EXIT_SIGNAL" | "NOT_EXECUTED", reasons: string[]) {
    const row = {
      case_id: "reverse-case",
      title: value("Reversal"),
      source: { name: "News", source_id: "news" },
      duration_seconds: value("1"),
      completed_at: value("2026-12-22T18:00:01Z"),
      received_at: "2026-12-22T18:00:00Z",
      status: "COMPLETED",
      results: ["TRADE_INTENT"],
      trade: { state, reason_codes: reasons, intent_count: 1 },
    } as CaseSummary;
    return renderToStaticMarkup(createElement(CaseRows, {
      rows: [row], compact: true, select: () => {},
    }));
  }

  it("labels an exit signal without claiming a new ENTRY fill or pending order", () => {
    const html = render("EXIT_SIGNAL", ["OPPOSITE_INTENT"]);
    expect(html).toContain("反向退出信号");
    expect(html).not.toContain("等待执行");
    expect(html).not.toContain("交易未执行");
  });

  it("shows the persistent cycle lock on a separately produced intent", () => {
    expect(render("NOT_EXECUTED", ["OPPOSITE_EXIT_CYCLE_LOCKED"])).toContain("本周期已锁定");
  });
});
