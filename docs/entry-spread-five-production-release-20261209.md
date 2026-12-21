# ENTRY 首次盘口准入门槛 5%：生产发布验收

日期：2026-12-09（北京时间）。已发布提交 `4e10f307141bf7ef1bde673e5d2f1c01d44bf4c8`，本地 main、origin/main、服务器 Git 均已同步。

- 非 RTH 首张 ENTRY 下单前，双侧有效报价且相对价差严格 `<5%`；公式仍为 `(Ask-Bid)/((Ask+Bid)/2)`，恰好5%不通过。
- 30秒观察窗口、窗口内立即放行、通过后不再重复准入、订单±0.5% LMT及三次ENTRY、撤单对账和EXIT规则未调整。
- 61项定向回归全部通过，含3%/4%通过、5%及以上拒绝、报价质量、盘前/盘后/夜盘、超时重启、重试和人工限价退出；Ruff与diff检查通过。
- 沿原 component owner，只在当前Executor镜像上替换 `strategy.py`；逐文件哈希确认其他Python源码及提示词没有变化。保留现有线上修复，执行器已恢复，运行中且重启数0。运行镜像内实测4%通过、5%拒绝。
- 下单attempt、成交、lot、执行组、资金事件及人工调整记录与发布前完全一致。没有发送测试订单或重放历史意图。IVA两条历史Case仍分别为ENTRY_BOOK_TIMEOUT/TICKER_ACTIVE_GROUP且CLOSED；当时窗口最小价差59.30%，新5%门槛同样不会通过。

生产镜像：`sha256:8a4c598e6b0ff200bc911649e749d9cf96c13990427e66a2c7984b04ff43cdfa`。

服务器构建/回滚与部署回执：`/var/lib/doxagent/releases/dynamic-ownership-4e10f307141b/`。前后源码与策略记录、验收JSON：`/var/lib/doxagent/operator-audits/entry-spread-five-20261209/`。本地精选回执：`.tmp/entry-spread-five-20261209/acceptance.json`。本地主工作区未提交修改已保留。
