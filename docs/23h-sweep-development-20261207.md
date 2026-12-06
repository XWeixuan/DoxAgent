# 23h/Sweep 开发进度

2026-12-07。隔离工作区 C:/Users/WEIXUANXIE/.codex/worktrees/sweep-235，分支 codex/sweep-235，基线 origin/main f3ab31f1f。未修改并行 Message Bus 工作区，未发布生产。

## 已确认业务

D1 采用实际长休市 C→R，六小时释放、R−2h 连续接收、R−5min Selection、R Maintain/放行。D2 的候选冻结不变，绝对截止 freeze+600s，重试不续期。个别证券无 EARLY 不阻塞发布；登录过期不阻塞本地开发；独立部分独立验收发布。

## 第一批实际修改

- market_clock.py：纯市场时钟、长休市身份、动态准备/选择/截止、UTC 六小时间隔与独立 Maintain 区间；保留显式 extended_close_at，不能将 RTH 提前收盘当所有 venue 收盘。
- 新轻量 REALTIME Case 标 time_semantics_version=3 与 market_trade_date；TradeOutput 以市场窗口过期，不在02:00过期，原12分钟限制保留；历史/FULL/CLOSED 暂时仍保留原合同。交易输出事务中的日历采用只读缓存，避免嵌套 calendar 写锁。
- EARLY/SMART 分时段选择；EARLY 与 outsideRth 互斥，WhatIf 和实单用同一参数函数；实际 SDK/Gateway 升级及全组共同可执行检查尚未完成。
- Selection Worker 使用 Sol High、live Web Search、lean-v2 和独立 selection phase；trade/weekend正文不改且各注入一次；新任务 freeze_at 驱动固定600秒 deadline 与迟到结果拒绝。新周期调度生产者尚未启用，原任务保留冻结合同。

## 未完成（不能视为已实现）

- 新周期 producer、六小时 Stream 水位、提前两小时连续接收及实际来源覆盖补偿。
- CLOSED W4→串行W1→逐Case W3；Wave 退役与旧义务迁移。
- Fact 维护周期归属、跨周期 Provisional/Reference 可见性、独立 O2 调度。
- Selection 本周期集合原子冻结、截止后候选废弃、开市 intent 延迟释放与资格复核。
- 官方10.53依赖镜像/Gateway、主仓+ETF共同会话、行情/新闻/恢复测试与生产发布。
- 前端状态、自然窗口及目标 Bus 集成验收。

因此本批没有把 market_clock 强接到旧 Sweep producer，也没有更改采集 gate，避免半套新周期直接进入生产。下一步应先完成 Case/事实读写兼容，再切新 producer；IBKR 独立发布另行接入正式 release Owner。

## 验证

新增定向测试覆盖正常周末、节假日、DST、02:00跨界、EARLY参数、Selection请求装配与绝对deadline。一次综合回归发现交易输出内部 calendar 缓存嵌套写导致锁重试，已改为只读；旧 supplemental 测试改为验证真实 Fact 留在正常维护窗口且不创建补充任务。最终综合回归结果见同批提交说明/回执。

最终本地组合回归：`test_market_clock_235.py`、`test_trade_execution.py`、`test_w3_lean_harness.py`、`test_lightweight_runtime.py` 共 **71 passed（43.41s）**；新模块定向 Ruff 与 git diff --check 通过。无真实 API/订单验证；未发布。JUnit 回执 `.tmp-235-first-batch.xml`（本地未入库）。
