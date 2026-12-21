# DoxAgent 高保证金 SHORT 主仓降额执行方案

2026-12-16 · 本地主线 `5fa70259` · 待审查，仅方案

## 1. 决策与边界

**用本次 MAIN 的一次有效 WhatIf 判定是否降额，先定最终股数，再执行一次本地资金判定。** 默认新增初始保证金严格大于 2,000 USD 时，本组主仓授权最多 700 USD。只缩不扩，不按市值、行业或价格筛选，不为凑够保证金循环试单。

- 适用新接收的 v3 MARGIN、ENTRY、MAIN、SHORT（SELL）。是否配置对冲不影响触发。LONG、LONG 的 SELL 对冲、所有 HEDGE、CASH 替代交易、EXIT 和旧组沿用原逻辑。
- 700 是本组主仓**累计开仓名义额度**上限，按现有预算价计算。它不代表保证金上限，也不能保证按实际成交价计算的金额一定不超额。卖出获得更高成交价时按现有超额记账处理。
- 2,000 仅触发一次额度调整。调整后的估算值仍大于 2,000 时，只判原资金条件。保留 20% 安全垫、时效、盘口准入、同标的互斥及并发槽位限制。
- 建议保留账户冻结的对冲硬上限 `1.5 × 原主仓配置上限`，按缩小后的主仓金额重算组内对冲授权和股数。默认账户硬上限仍为 2,250。若机械地改成 1,050，2 倍对冲会被压到最多 1.5 倍，与沿用原倍率的目标冲突。沿用已有对冲开关、标的和方向，未启用时不创建 TQQQ 腿。
- 每个原本需要预检的 attempt 仍预检一次。缩量不增加预检或账户同步。后续独立 HEDGE 和原有重试的新订单仍各自按原规则预检，不能复用另一笔订单的结果。

[历史保证金复盘](trading-slots-and-margin-review-20261216.md)记录 ANNX 最后一次主仓预检新增初始保证金 4,288.28 USD，符合触发条件。[成交复盘](annx-multiple-intents-tick-review-20261216.md)记录第 197 号卖出 980 股。可将两者用作回归输入，重算还需当时的预算价及对冲规划价，不能用成交均价代替。KOD、PRAX 的 IBKR 201 明确拒绝不能按比例放行。优化的收益是提前减少高占用交易消耗的资金，不能承诺后续槽位必定开仓。

[IBKR 对 WhatIf 的说明](https://www.interactivebrokers.com/docs/tws-api/doc/orders/whatif)将返回值定义为指定订单的预估。按新旧股数折算是本地近似，可能高估或低估，无法替代缩量订单的券商确认。正式拒单仍走现有回报和对账路径。

## 2. 代码勘察与改动位置

以下路径相对 [trade_execution](../src/doxagent/trade_execution/)，行号基于上述版本。

| 阶段 | 当前实现及约束 | 本轮处理 |
|---|---|---|
| 交付 | [intake.py](../src/doxagent/trade_execution/intake.py#L18) 调用 [repository.py](../src/doxagent/trade_execution/repository.py#L237) 的 admit，首次接收冻结账户上限、对冲硬上限及槽位数 | 同一次读取冻结两个参数，重复交付不覆盖 |
| 预留 | [executor.py](../src/doxagent/trade_execution/executor.py#L913) 仅首次无预算时获取对冲参考价。[reserve_attempt](../src/doxagent/trade_execution/repository.py#L501) 调用 [prepare](../src/doxagent/trade_execution/independent_budget.py#L102) 先写授权、job 和 PREPARED，随后才 WhatIf | 保留现有预留顺序、账户锁及订单号。复用原预算价、对冲参考价和已成交汇总 |
| 预检 | [ibkr_session.py](../src/doxagent/trade_execution/ibkr_session.py#L595) 发本次订单的 WhatIf，[openOrder](../src/doxagent/trade_execution/ibkr_session.py#L804) 返回行，错误也可由 _wait 直接抛出 | 不改券商接口，不根据报错文本反推保证金 |
| 资金 | [portfolio.py](../src/doxagent/trade_execution/portfolio.py#L52) 的 margin_after 同时判回执和资金。[executor.py](../src/doxagent/trade_execution/executor.py#L1117) 对原股数直接判定，失败就作废 | 拆开回执解析和数值判定，中间插入一次纯计算 |
| 发单 | [mark_submitting](../src/doxagent/trade_execution/repository.py#L826) 重读数据库中的 attempt、job 和 execution，执行 submit_allowed，返回值才交给 [submit](../src/doxagent/trade_execution/ibkr_session.py#L564) | 在既有 margin_decision 写入时原子收缩三者。只改内存 quantity 会被重读覆盖 |
| 成交及退出 | [groups.advance](../src/doxagent/trade_execution/groups.py#L149) 会据 grant_budget_usd 重建占用，MAIN 终态后按真实成交唤醒 HEDGE。EXIT 按 lot 剩余股数 | 同步缩减授权基数，保留实际成交驱动的对冲和退出 |

## 3. 开发步骤

### 3.1 配置随组冻结

在 [capital.py](../src/doxagent/trade_execution/capital.py#L51) 和 [cli.py](../src/doxagent/trade_execution/cli.py#L76) 复用账户限额的合并写入方式。建议增加 `set-short-margin-limit --profile … --threshold-usd 2000 --cap-usd 700 --reason …`。两个金额按有限正 Decimal 校验，保存字符串，与现有额度和槽位数互不覆盖。

| execution_account_limits 键 | 缺省 USD | 用法 |
|---|---:|---|
| short_margin_threshold_usd | 2000 | 严格大于才触发 |
| short_margin_cap_usd | 700 | 与已授予的 plan.main_cap 取小 |

在新 MARGIN SHORT 的 admit 中从原有 limits 对象取两值并同名写入 execution。缺省值只在新组接收时应用。无此冻结字段的历史组不补写、不重算。配置上限高于原授权时保持原授权，不能反向加仓。无新表、版本号、定时读取或配置页面。

### 3.2 解析一次预检，只判一次资金

在 portfolio.py 提取 `validated_margin_change(preview)` 和 `funds_after(funds, change, equity)`。既有 `margin_after` 可作为薄封装兼容调用与测试。执行器需要降额判断时直接调用两个子函数，避免先调用原 margin_after 再捕获不足重算。

1. 继续使用已有账户快照和 account_funds 校验。WhatIf 使用当前 PREPARED 的实际原股数 Q0、合约、价格、方向及时段。
2. 保留 VALIDATED、唯一行及现有拒绝原因和资金不足警告判断。外层 VALIDATED 仅说明请求正常返回，明确 Rejected 的行也不能放行。不要求额外的成功状态白名单，不把普通 special margin 提示当作拒绝。
3. 对缺行、多行、缺字段、空值、不可解析、非有限值或已知未设置占位值走 MARGIN_CHECK_UNAVAILABLE。有效零值及负值沿用原算法，不取绝对值。券商明确拒绝、超时、断线按原错误分类处理，不用估算替代缺失数据。
4. 仅合格 MAIN 且 ΔI > 阈值、当前授权高于降额上限时执行 3.3。其他情况保留原股数和 ΔI。始终保留原回执，不用估算值覆盖原字段。

```text
Q0 = 本次送 WhatIf 的 attempt.quantity（本次增量）
Q1 = 缩量后本次实际拟发股数，0 < Q1 ≤ Q0
Δused = ΔI × Q1 / Q0                 # 股数未变时直接沿用 ΔI
A = AvailableFunds          − Δused
L = LookAheadAvailableFunds − Δused
通过 ⇔ min(A, L) ≥ 0.20 × cycle.equity
```

全程用 Decimal，展示时才舍入。不能按 700/1500 固定比例、计划总股数或累计成交股数折算。若授权降低但整数股数不变，仍收缩预算，保证金不打折。若无可发股数，直接走未发收尾，不用零保证金伪造通过。

### 3.3 只重算受数量影响的部分

在 independent_budget.py 抽出 prepare 已有的费用、整数规划计算，首次授权和降额共用。不要再调一次 reserve_attempt、capacity、账户账本、合约资格、行情、盘口或下单前同步。

**输入复用。** reserve_attempt 已在同一事务算出 filled_qty、spent，prepare 已有计划和对冲规划价。建议仅对可降额的 MAIN 在返回的 attempt 内存副本附带必要的旧授权、已成交股数和金额等上下文，在序列化 PREPARED 后附加，计算完即丢弃。首笔有对冲时把 `hedge_plan.sizing_price` 随现有 plan 保存一个标量，供首次触发落在重试时复用。重试通常没有新的 hedge_plan。该参考价只服务整数规划，不能代替正式 HEDGE 报价。

设 G 为 min(原 plan.main_cap, 冻结降额上限)，P 为本次 attempt.sizing_price（卖出已取预算价与 bid 较大者），F、S 为本组 MAIN 已成交股数和金额，r 为冻结倍率，C 为冻结对冲硬上限。

- **尚无成交**。本次最多 `min(Q0, floor(G / P))` 股。无对冲直接向下取整。有对冲用现有 pair → increment → goal 和原规划价，从上述股数上界向下找到最大可配对股数。可给 pair 增加可选起始股数上界，保持返回的 main_cap 为 G。对冲授权 `H = min(C, (r + 0.10) × G)`，关闭对冲时 H=0。保留现有 ±10 个百分点、封顶和最近整数规则。首次授权的最小名义比例按 G 判，不能继续用 1,500 作分母。
- **首次触发时已有部分成交**。剩余可发 `min(Q0, 旧计划总股数 − F, floor(max(0, G − S) / P))`。计划总股数记为 F + Q1。不把 700 当剩余新额度，不对尾单追加首单最小比例。用 S + Q1 × P 和原对冲参考价调用 increment 更新预计股数。已有部分成交时，现行余单路径不再做首次配对准入。若旧参考价下无解，清除过时的预计股数，不能仅凭旧参考价否决余单。正式对冲仍按最新报价和最终实际成交额执行现有整数规则，无解则如实记录对冲未完成。
- **没有合法组合或余额**。不足一股、无有效整数对或未达到既有最小比例，按对应的 BELOW_ONE_SHARE、NO_VALID_INTEGER_COMBINATION 或 PORTFOLIO_CAPACITY_EXHAUSTED 收尾。按 3.4 安全作废本次 PREPARED，再用 finish 默认语义保留 PARTIAL_FILLED 或 FAILED。已有成交达到或超过 G 时不补开、不反向交易，预算按实际占用记。不能将已成交部分当成全额未成交释放。
- **已经降额**。后续 prepare 直接使用缩小后的 plan.main_cap 和计划总股数双重约束。下一次预检较低不恢复原授权，较高也不再按旧比例重复缩量。仍以新 attempt 原有预检的 ΔI 判断该次资金。

费用按现有公式用降后额度重算，不能把先前费用或对冲金额重复计入主仓池。令 `FEE = max(有对冲 ? 2 : 1, 0.001 × (G + (有对冲 ? min(r × G, C) : 0)))`。H 是组内授权，计划对冲股数按实际主仓规划金额算。正式 HEDGE 在主仓终态后按真实成交金额和当时对冲预算价重算，扣除已对冲金额，保留原有重试及封顶完成条件。

### 3.4 收缩预算、订单与事件使用同一事务

首选在 [repository.event](../src/doxagent/trade_execution/repository.py#L977) 现有 `margin_decision` 写入位置实现。抽出同连接插入事件的小函数。仅触发收缩时使用专用短事务，同时写入变化的记录和原有事件，提交后沿用 wake。普通路径沿用原事件写入。避免再加一轮 SQLite 提交，也不在数据库事务中等待 WhatIf。

1. 在事务外完成上述计算及唯一一次资金判定。事务内按主键关联读取当前 attempt、job、execution，只修改对应字段。要求目标仍为同一笔 PREPARED、job 未终止，且原股数和授权仍匹配。状态已变化则不覆盖、不发单，按现有作废或对账路径收尾。保留并发写入的退出请求等字段。
2. 成功时按下表一起写入。返回更新后的 attempt 交给原 _submit_prepared；最终由 mark_submitting 重读、校验并返回实际发单对象。保留原有 submit_allowed 对已成交数量、金额、时效的检查，拦截预检期间的迟到成交。不得用早先读出的整份 job 或 execution 回写。
3. 资金不足或整数无解时不提交。无成交且终止的组按现有 void → finish → advance 释放。**有部分成交的组**若本次已触发降额但不再发余单，同一收缩事务仍须落实较低授权、已成交计划数量和真实超额，作废余单并清零预留，再调用 finish。可提取 void 的同连接更新，避免嵌套事务。不得把未通过的候选数量记成已发数量。
4. 存储异常回滚并禁止提交。将收缩事务放在券商异常捕获范围之外，锁竞争交由已有 storage_busy 处理，不能把写锁误报为保证金不足。报价过期需要作废时，后续更新 job 要使用作废后清零预留的最新值，避免 _submit_prepared 用作废前的 current 覆盖清零结果。已提交收缩但发单前报价过期或进程退出时，现有 NOT_SENT / PREPARED 恢复按降后计划重新定价。SUBMITTING 以后只对账，不盲重发。

| 记录 | 应写入或保留的内容 |
|---|---|
| execution.plan | main_cap=G，main_quantity=F+Q1，有对冲时更新 hedge_quantity。保留首次规划价。无可发余单且有成交时主仓总股数为 F |
| execution 额度 | fee_reserve_usd=FEE，grant_budget_usd=G+FEE，budget_usd=G+FEE+max(0,S−G)，hedge_grant_usd=H，nominal_budget_usd=G+H。沿用 groups.advance 的超额口径 |
| execution 冻结项 | 保留 main_limit_usd、hedge_hard_cap_usd、交易配置与策略修订。现有 [allocation_detail](../src/doxagent/v2_read/executions.py#L19) 已区分账户上限和本组授权 |
| MAIN job | grant_usd=G，reserved_open_usd=max(0,G−S)，作废或终态清零。HEDGE 仍等 MAIN 终态 |
| PREPARED | 允许发单时 quantity=Q1。id、order_id、order_ref、client_id、价格、合约、时段及 generation 不变 |
| margin_decision | 原始 what_if、原有资金结果或拒绝原因。仅触发时补原股数、拟发股数、原/新授权、实际判定使用的 Δused 及是否估算。不得另建日志流 |

保留原账户锁、WriterLock、未确认委托拦截、订单有效期、周期边界、报价终检、交易禁令、成交修正、真实发单后强制同步。上述检查保护的是提交时状态，无需手动再调用一轮。

## 4. 可复算样例

以下为构造输入，用当前版本的 pair、increment、margin_after 做了离线算术核对。未实现或运行新策略。

| 输入或结果 | 原方案 | 降额后 |
|---|---:|---:|
| 主仓预算价 100，主仓股数 | 15 | 7 |
| 对冲预算价 50，倍率 1，计划股数 | 30 | 14 |
| 对冲授权 H | 1,650 | 770 |
| 主仓池占用含费用 | 1,503 | 702 |
| 新增初始保证金 | 2,400 原始 | 1,120 估算 |
| 当前可用 2,200，扣减后 | −200 | 1,080 |
| 前瞻可用 2,000，扣减后 | −400 | 880 |
| 策略权益 4,000，安全垫 800 | 不足 | 通过 |

若倍率为 2、主仓成交金额为 700、ETF 预算价为 50，现行规则给出 28 股。若仅成交 400，则按 400 重算。若前一单已成交 3 股共 300，本次预检余单 12 股、ΔI=2,400，降后还可发 4 股，估算用 4/12 得 800，不能用 7/15。

## 5. 实施与验收清单

| 测试位置 | 必须验证的结果 |
|---|---|
| tests/test_trade_account_quota.py | 2,000 恰好不触发，2,000.01 触发。估算后恰好等于安全垫通过，任一资金值低于安全垫拒绝。零、负、普通警告、明确拒绝、无效行、非有限数和超时分别保持正确分支 |
| tests/test_independent_budget.py | 默认、自定义、低于 700 的原授权、改配置后旧组重试、重复交付。卖出按 bid 与限价较大值。无对冲、1 倍、2 倍、封顶、整数需向下找配对、无合法组合。advance 后授权不回弹，第二 ticker 能使用释放的余额，同 ticker 仍互斥 |
| tests/test_trade_execution_shared_equity.py | 复用假券商 previews 和 sent，按腿给定不同回执。复现上表。断言 MAIN 一次预检 15 股、使用预留的订单身份模拟提交 7 股，数据库、发单参数与终态核对一致。HEDGE 仅在假券商回报成交并完成对账后按实际金额走自身一次预检。LONG、HEDGE、CASH、EXIT、旧组对照不变 |
| tests/test_v3_admission_recovery.py | 首单未成交后首次触发、部分成交后首次触发、原成交已超过 700、降后资金仍不足、旧参考价不可配但实际对冲可配、迟到成交、报价失效、退出请求、事务回滚及重启。确保不超发、不恢复大额、不遗留虚占、不提前释放未明订单，EXIT 数量等于自有剩余 lot |
| tests/test_trade_latency.py | 同一假券商和本地磁盘基线对照，统计每条路径 WhatIf、sync、行情、资格请求和 SQLite 提交次数。正常及成功降额均不增加外部请求和提交轮次。比较意图释放至模拟 submit、最终取价至 submit、预检返回至 submit 的中位数及 P95，区分计算与磁盘等待 |

建议先补失败用例，再实现配置和纯计算，随后接入事务与模拟发单，最后执行原交易执行、退出及延时回归。不得仅验证纯函数后宣称端到端通过。若降额分支出现显著回退，优先检查重复账本扫描、重复提交和持锁区间。

后续发布须同时覆盖负责 admit 的 delivery 与负责判定的 executor。先就绪兼容旧组的 executor，再启用新 delivery 冻结参数。回退先停止新策略接收，保留已降额组的持久化计划及对账能力，不批量改历史记录。生产只观察自然订单的既有事件和成交记录，不主动发测试订单或 WhatIf。无自然样本时明确标注未验证实盘效果。

**本轮仅交付本文件。** 后续实施重要代码修改时同步追加 changelog。本轮不修改配置、业务代码、数据库或生产服务。
