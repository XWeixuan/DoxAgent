# HIMS ENTRY_BOOK_TIMEOUT 实际根因与执行过程调查

事发日期：2026-12-11；调查跨至2026-12-12凌晨，北京时间。本文时间线及“今日/当日”均指事发日12月11日，次日计划退出明确标注12月12日；UTC 时间另行标注。源码基线：`1e6203c896b3e651ba99589bdc42c8272408528e`。

目标 Case：`case_1f5cb1a40d5a4189ad0aebbe739ccc8e`。

消息：**Truist reiterates Hims & Hers stock Hold on weak GLP-1 trends**。W3 决策 SHORT；计划主仓 SELL HIMS，对冲 BUY TQQQ。

## 结论

**直接根因已由事发 Gateway 原始日志确认：LIVE 行情连接在 API 初始化阶段因 clientId=190101 已被旧连接占用而被拒绝，尚未进入 HIMS 合约查询或实时报价订阅。随后 PAPER 备用通道的目标 4002 端口明确拒绝连接，两条行情源均失败。程序将这些连接异常转换成空报价，并在 60 秒行情源冷却期间持续等待，最终耗尽 30 秒盘口窗口，记录 ENTRY_BOOK_TIMEOUT。**

核心代码问题是：`close()` 返回、本地线程退出，并不保证 Gateway 已经释放旧 clientId；当前 `connect()` 紧接着复用相同 ID 建立新连接。本次 Gateway 先拒绝新 190101，约 0.35 秒后才删除旧 190101，形成了真实的服务端身份释放竞态。326 错误又被上层包装成普通握手超时，随后被盘口观察吞成空值，妨碍了第一轮定位。

本轮纠正上一轮尚未证实的推断：现在可确认是 **LIVE 先因重复 ID 失败，再切 PAPER 遇到端口拒绝**，而非仅凭两次五秒耗时推测两源失败。

另外两项结论：

- 未发现最近几次提交新引入该竞态。立即复用连接 ID、固定行情 clientId、60 秒源冷却、30 秒盘口观察及异常吞并均是既有实现；近期 5% 门槛修改反而放宽了准入。此前成功不构成这些异常分支已被覆盖的证明。
- 今天手动卖出 LAES、保留 TQQQ 空头，与 HIMS 此次连接失败没有直接因果关系。但今日 LAES 交易组尚未做数量和财务结算，策略账本仍认为持有 LAES 426 股，存在独立的自动重复卖出风险，详见第三部分。

## 一、IBKR / Gateway 原始日志与明确失败过程

### 1. 证据取得方式与完整性

使用 Gateway 自身的 **File → Gateway Logs → Export Today Logs** 解密导出当天日志。这是 IBKR 提供的本地日志导出机制，未向 IBKR 客服上传日志，也未改变 API、行情订阅或交易设置。[官方导出说明](https://www.interactivebrokers.com/docs/tws-api/doc/troubleshooting-support/log-files/exporting-logs)。

原始明文仅保存在服务器私有目录：

`/home/doxagent-desktop/.hims-diagnosis-20261211/gateway-today.txt`

目录权限 0700、文件权限 0600；原始日志未加入仓库。导出文件为 72,590,530 字节、330,820 行，SHA-256：

`e2ac7cd050c0408de56c29dcb684dca78cce47e0211d58e7f2dfe807a72897d5`

仓库只保存脱敏、定向摘录，保留原始行号，见 [Gateway 根因摘录](evidence/hims-entry-book-20261211/gateway-root-cause.txt) 和 [证据来源记录](evidence/hims-entry-book-20261211/provenance.json)。

调查期间恰逢原有 23:45 自动 restart。Gateway 随后自行恢复 LIVE API，未要求用户手动重登。本轮没有触发重启、修改重启策略或进行登录操作；重启时短暂出现的登录画面不能视为需要人工登录。

### 2. 事发完整时间线

| 北京时间 | 已确认事实 | 证据与意义 |
| --- | --- | --- |
| 04:30:06.294–.295 | Gateway 接受旧连接对象 `500513024`，线程 `JTS-EServerSocket-29980` | 原日志 L63659、L63661；事发关闭记录将此连接明确关联到 clientId 190101。 |
| 06:45:43.598–44.664 | 今日 LAES 主仓通过盘口观察 | 同一 Executor 运行期间、相同门槛实现已有盘外成功实例；其下单报价来源为 `live-data`。 |
| 13:12:58.957–13:14:05.243 | Gateway 与 IBKR 后端发生断线并重连成功 | 原日志 L183958、L183960、L184798、L184854；Executor 订单连接也记录了 1100。这是旧行情连接进入恢复状态的重要背景。 |
| 17:14:15 | 用户手动 SELL LAES 426 股，成交价 3.35 | 外部成交真实存在；不属于 HIMS，也不是自动策略退出成交。 |
| 22:23:04.618 | HIMS 交易意图正式释放 | Runtime 持久意图记录。 |
| 22:23:05.613–06.366 | 订单客户端 82 查询 open orders、executions、completed orders 正常返回 | L308334–308347；故障不在这条订单连接的完成订单查询阶段。 |
| 22:23:07.804449 | HIMS 开始 30 秒盘口观察 | `entry_book_started_at`；名义截止为 22:23:37.804449。 |
| 22:23:08.024–.027 | Gateway 收到新的 API 连接，对象 `1232816876` | L308355、L308357、L308359。 |
| **22:23:08.042** | **新连接使用 190101，Gateway 明确拒绝：ID 已被使用** | **L308364：直接失败证据，对应 IBKR 326。** |
| 22:23:08.391–.392 | Gateway 才关闭、删除旧 190101 连接 `500513024` | L308375–308376；晚于新连接被拒约 0.35 秒。 |
| 22:23:08.544–.550 | 被拒的新连接也被删除；两条连接会话均结束 | L308384–308407；并非新连接随后自动成功。 |
| **22:23:13** | **PAPER 转发器连接 127.0.0.1:4002 被拒绝** | systemd journal 中两条 `Connection refused`；确认备用通道当时不可用。 |
| 22:23:18.061 | 首次盘口观察调用结束，job 变成 WAIT_QUOTE | 距观察起点约 10.2566 秒；其后回执显示继续轮询，没有盘口通过标记。 |
| **22:23:37.846** | **MAIN 终结，原因 ENTRY_BOOK_TIMEOUT** | 变更回执；名义窗口结束后约 42 毫秒。 |
| 22:23:37.847 左右 | HEDGE 因 MAIN_NOT_FILLED 结束，组 CLOSED | 没有订单 attempt、没有成交、没有新的退出 lot。 |

执行状态的逐次持久回执见 [execution-timeline.json](evidence/hims-entry-book-20261211/execution-timeline.json)。备用通道原始记录见 [paper-relay-incident.log](evidence/hims-entry-book-20261211/paper-relay-incident.log)。

关键 Gateway 原文：

```text
22:23:08.042 [190101:...:ERR] Unable to connect as the client id is already in use. Retry with a unique client id.
22:23:08.392 ArEServer: Removing 500513024 with id 190101
22:23:08.548 Skipping request cleanup of client190101: refused as duplicate client ID, the ID belongs to another client
```

326 的含义与 Gateway 文本一致；1100 指 Gateway 与 IBKR 后端连接中断，不应直接等同于本地 API socket 已释放。[IBKR 官方错误码说明](https://www.interactivebrokers.com/docs/tws-api/doc/error/codes)。

### 3. LIVE 究竟失败在哪一步

执行器的行情链路为：

```text
_entry_book_gate
  → _observe_quote
  → ReadOnlyQuotes.watch_quote
  → _contract
  → IbkrSession.contract
  → connect
  → API 客户端初始化被 Gateway 以重复 190101 拒绝
```

`IbkrSession.contract()` 首先调用 `connect()`；只有连接成功才可能执行 `reqContractDetails`，再往后才是 `reqMktData`。本次新行情连接在客户端身份初始化处失败，所以根因不是 HIMS 合约不存在、实时行情权限被拒、保证金不足、卖空借券不足或限价单未成交。

需要区分两条连接：**client 82 是订单/对账连接，client 190101 是 LIVE 只读行情连接**。前者对账正常，不能证明后者已连接成功。

### 4. 旧 190101 与重连竞态

`ReadOnlyQuotes._session_locked()` 为源按数组位置固定设置 `190100 + index`；当前 PAPER 为 190100、LIVE 为 190101。它们是数据会话，不是账户订单写入者。

`IbkrSession.connect()` 在连接被标为不健康后，执行 `self.close()`，随后立即以同一个 clientId 调用新 `app.connect(...)`。`close()` 只关闭本地 socket、等待本地分发线程，**没有取得 Gateway 已释放这个 ID 的确认**。

本次不是抽象推演：Gateway 日志直接证明“新 ID 被拒”在前，“旧 ID 被删除”在后。旧连接从 04:30 建立、直到 HIMS 开始观察才被清理，与 Executor 长期持有的 LIVE 行情会话生命周期一致；生产同时只运行一个正式 Executor，容器自 12月10日16:54:51 起运行，RestartCount=0。

午间 13:12 的 1100 会使 `healthy=False`，而行情 socket 没有独立的持续恢复调度，后续第一次使用才进入上述重连路径；代码也没有把 1101/1102 恢复通知转换为完整的上游恢复状态机。这与本次长期保留的旧连接、晚间首次使用时重连相符。

**证据边界：** 数据会话没有持久化自己的逐条错误回调，因此无法从历史 Python 内存恢复 190101 每一条 1100/1102 的接收时刻；Gateway 日志也不提供对端容器 PID。午间断线是有证据支持的触发背景，不能把它描述成拥有完整的数据客户端回调录像。但“190101 重复导致本次 LIVE 初始化失败”及“旧 ID 晚于新连接释放”的直接根因已经由原始日志确定，不依赖这个背景推断。

### 5. 为什么没有在旧连接释放后恢复

1. 326 回调只把连接标为不健康、设置退避，并未结束 `ready.wait(timeout)` 的等待。调用者最终收到笼统的 `IBKR_HANDSHAKE_TIMEOUT`，原始 326 留在会话内存错误列表中。
2. LIVE 失败后，路由尝试 PAPER；转发器明确报 4002 拒绝连接，备用源不能提供行情。
3. `DataSourceRouter.run()` 对失败源设置默认 60 秒冷却，作用域是整个 `realtime` 能力。
4. `_observe_quote()` 捕获这些 RuntimeError/TimeoutError/ConnectionError（ConnectionError 由路由包装）后返回 `{}`，没有把源、326 或连接拒绝原因写入 job。
5. 冷却长于剩余观察窗口，后续虽继续调度，仍拿不到可检查的报价，最终统一记为 ENTRY_BOOK_TIMEOUT。

因此本案是 **连接恢复竞态 → 备用源不可用 → 长冷却放大失败 → 错误归类丢失根因**，并非正常的宽价差保护拒绝。

### 6. 历史盘口交叉验证

上一轮通过 IBKR 只读 API 获取了 1001 条历史 BID_ASK ticks，包含数量变化，覆盖 22:22:55–22:33:15，完整越过实际观察窗口终点。合约为 HIMS / SMART / NYSE / USD，conId `466188387`。

窗口内全部五条更新的 Bid/Ask 为 13.30/13.37 或 13.31/13.37，双边数量均为100，价差为 **0.449775%–0.524934%**，全部低于旧3%和新5%门槛。观察起点承接的上一条历史状态，价差约0.60015%，也低于两种门槛。

完整窗口记录见 [window-quotes.csv](evidence/hims-entry-book-20261211/window-quotes.csv)。历史数据不能恢复本地接收时刻或缓存年龄；本次原始连接拒绝证据补齐了这个缺口：程序在获取这些实时数据之前，连接就已经失败。

## 二、代码逻辑与提交历史审查

### 1. 与本案直接相关的代码缺口

| 缺口 | 对本案的作用 | 源码位置 |
| --- | --- | --- |
| 本地 close 后立即复用同一 clientId | Gateway 尚未释放旧身份，新连接收到326；本次已实际发生 | `ibkr_session.py:85–143`；`market_data.py:30–45` |
| 326 等终止性握手错误不能唤醒初始化等待并保留具体原因 | 明确拒绝仍耗费握手等待，外层只拿到 HANDSHAKE_TIMEOUT | `ibkr_session.py:115–120, 640–655` |
| 失败源默认冷却60秒，超过盘口窗口30秒 | 短暂冲突解除后，本 Case 也不能在剩余窗口再次获取该源 | `ibkr_data_sources.py:19–54` |
| 行情异常吞成空报价 | 326、PAPER拒连被统一折叠成盘口观察失败，job.errors为空 | `executor.py:72–113` |
| 数据会话未配置持久 event_sink | 订单连接错误可追溯，行情连接原始错误没有进入 te_events | `market_data.py:42–44` 与 `executor.py:124–142` 对照 |

以上指出需要修正的恢复和诊断行为，不代表应取消实时报价、新鲜度、账户身份或订单对账保护。

相关文件：[ibkr_session.py](../src/doxagent/trade_execution/ibkr_session.py)、[market_data.py](../src/doxagent/trade_execution/market_data.py)、[ibkr_data_sources.py](../src/doxagent/ibkr_data_sources.py)、[executor.py](../src/doxagent/trade_execution/executor.py)。

### 2. 隔离验证与另外发现的逻辑风险

在生产相同源码/SDK 的独立 Python 进程中，禁用网络方法，向真实 App 错误回调注入326。结果：错误列表保留326，但 `connect()` 仍等待配置时限，最终抛 `IBKR_HANDSHAKE_TIMEOUT`。使用50毫秒隔离时限，实际耗时约54.8毫秒；断言通过，网络调用与订单提交均为0。见 [handshake-error-audit.json](evidence/hims-entry-book-20261211/handshake-error-audit.json)。

另用真实 `ReadOnlyQuotes` / `DataSourceRouter` 与测试替身确认两个边界：

- `watch_quote()` 只按订单方向的一侧判断源是否可用；即使另一侧缺失，路由也可持续选中该源。首次准入却要求双边均有效，因而存在“当前源单边持续有效、备用源双边有效，但不切备用源”的路径。
- 一次特定合约的请求异常会冷却该源整个 realtime 能力，进而影响同进程其他合约。

见 [logic-audit.json](evidence/hims-entry-book-20261211/logic-audit.json)。**这两项是已验证的代码边界，不是本 Case 已实际发生的另一根因；本 Case 的 LIVE 失败已由重复 ID 日志解释。** 未重新运行全套交易回归，未以重叠测试数量充当本轮验收。

### 3. 是否由最近提交引入

| 提交 / 日期 | 审查结果 |
| --- | --- |
| `e00a3cef` / 09-07 | `close()` 后立即重新 `app.connect()`、握手事件等待已存在。 |
| `1d6234f5` / 09-29 | 连接退避及326等错误处理演进；未加入 Gateway clientId 释放确认。 |
| `b1016f36` / 10-31 | 引入当前只读行情源、固定190100+index及60秒能力冷却。 |
| `5ca798ff` / 10-31 | 引入当前30秒 ENTRY 盘口观察、`watch_quote()`、5秒新鲜度及异常转空值路径。 |
| `7f39f2c7` / 11-26 | 此文件只为订单回报增加 con_id；未改变行情连接、clientId或盘口准入。 |
| `ab39686f` / 11-27 | 把源不可用异常改为 RuntimeError 子类，并修正工具失败返回契约；未改变60秒冷却，也未改变本案连接ID生命周期。 |
| `d6c2a6b7` / 12-02 | 增加组级人工退出 MIDPOINT/OFFSET；本次尚未发单，更未进入 EXIT。 |
| `881d1688` / 12-06 | v3 主仓/对冲上限及单 ticker 活动组；本 Case 无预算计划、没有进入 reserve_attempt。 |
| `f92e4414`、`88d6ca0a`、`4616fb94` / 12-07 | EARLY路由、交易时钟和边界废弃；事发为美东09:23，实际已进入 SMART 盘前盘口观察，不是 EARLY 不可用。 |
| `4e10f307` / 12-09 | 仅把相对价差门槛从0.03改为0.05；本次历史盘口同时满足两种门槛，不能解释新失败。 |

生产 executor、strategy、ibkr_session、market_data 的源码 SHA-256 与本地统一换行后的内容一致，见 [source-hashes.json](evidence/hims-entry-book-20261211/source-hashes.json)。本轮没有因为 Windows CRLF 的原始文件哈希差异误判部署不一致。

表中日期是源码提交日期，不等同于各组件的实际上线时刻。本轮以当前运行源码、容器启动记录及同版本成功交易交叉核对，未把提交日期冒充生产部署日期。

**结论：当前证据支持“既有恢复竞态在这次后端断线后的行情重连中暴露”，不支持“近期提交把原本正常的 HIMS 盘口阈值改坏”。**

### 4. 为什么此前能正常执行

- 上一笔 HIMS 成功 Case 为 `case_b5d4753f6f014833879672554f87a85c`，12月9日23:05:53 主仓发送，`session=RTH`；MAIN/HEDGE 的 `entry_book_started_at` 均为空。该路径跳过首次非RTH双边盘口观察，不能据此断定本次盘前恢复路径无缺陷。见 [previous-hims-success.json](evidence/hims-entry-book-20261211/previous-hims-success.json)。
- 今日06:45的 LAES 是盘外成功实例，证明相同版本能够正常通过盘口并成交；它发生在午间 Gateway 后端断线之前，不包含晚间这次旧 ID 释放竞态。
- 窗口内盘口是否合格，与行情 socket 是否成功建立，是两个不同的条件。只有连接成功、取得有效实时缓存，盘口保护才有机会放行。

## 三、LAES 手动平仓、TQQQ 残仓及其与 HIMS 的关系

### 1. 今日交易组的实际状态

今日组为 `trade:case_0bfba3a8b9024932bab510fc20a6f342`。它与12月10日已经人工结算的旧组 `trade:case_c5c69aa589f347418faf21e5039cf9af` 不同，不能套用昨日完成记录。

| 项目 | 核对结果 |
| --- | --- |
| 原始主仓 | LAES LONG 426 股，策略开仓实际名义额1487美元 |
| 原始对冲 | TQQQ SHORT 19 股 |
| 今日人工平仓 | 17:14:15，SELL LAES 426 @3.35；clientId=0，orderRef为空 |
| 人工成交真实ID | `00010358.6b1b7402.01.01` |
| 生产已同步的券商持仓 | 23:45:22 完整快照：LAES=0，TQQQ=-19 |
| 策略 lot | 仍为 LAES +426、TQQQ -19；组 OPEN |
| 策略调整/人工财务归属 | 今日组没有对应数量调整记录 |
| 退出任务 | MAIN READY，HEDGE WAIT_MAIN；没有未结策略委托，没有 FAILED EXIT 保护锁 |
| 原计划退出 | **12月12日04:30**（UTC 12月11日20:30） |

脱敏记录见 [laes-state.json](evidence/hims-entry-book-20261211/laes-state.json)。

12月12日00:02:23再次只读检查，LAES/TQQQ策略lot仍为426/-19，HIMS仍为零attempt的终态失败，见 [final-status.json](evidence/hims-entry-book-20261211/final-status.json)。其中券商持仓引用的最近持久快照仍是12月11日23:45:22；这次检查不冒充一次新的独立券商查询。

这符合当前设计：外部手动成交没有匹配策略 attempt，不会被 `apply_fill()` 自动认领，也不会自动把策略 lot 清零。应通过既有人工归属、财务结算和受控结束流程处理，不能只根据账户净仓为零更改所有组。

### 2. 为什么不是本次 HIMS 的原因

- HIMS 已成功被接收，并进入自身盘口观察；没有 `TICKER_ACTIVE_GROUP`、资金不足或等待资金周期的终结原因。
- HIMS 当时检查的是自身 MAIN 合约；LAES 的持仓基线不是该 HIMS 合约的基线。HIMS 的 MAIN/HEDGE 都没有生成 attempt。
- 本次 LIVE 失败发生在数据 socket 客户端身份初始化，早于报价、配仓、WhatIf和发单；Gateway 直接给出190101重复，与 LAES 数量、TQQQ 多空方向或手工成交的clientId=0无关。
- HIMS 的资金授权、grant、plan 均为空；不能把尚未执行的资金/对冲检查解释为 ENTRY_BOOK_TIMEOUT 的直接原因。
- 共用 TQQQ 的历史归属确实会影响后续对冲和退出，但本次主仓都没有入场，对冲任务仅因 MAIN_NOT_FILLED 结束。

**因此：LAES/TQQQ 是独立的账务与退出责任问题，未导致这次 HIMS 行情连接失败。**

### 3. 必须单列的实际风险

当前账本仍安排未来 SELL LAES 426。若未完成受控结算或明确保护，执行器到期时会按策略 lot 的426股继续尝试退出；由于实际账户已为0，存在再次卖出、形成非预期空头的风险。

这不是假设行情失败会自动修复账本：`ownership.check()` 将“券商实际数量－策略归属净数量”作为外部残余基线，并不会把手动卖出解释成策略 lot 已退出。不能依赖账户 LAES=0 作为自动阻止该旧任务的保证。

本轮只做调查，**未调整LAES/TQQQ归属、未加锁/恢复任务、未补记费用、未提交退出或对冲订单**。上述日期和状态为本轮快照，不把尚未发生的退出说成已经执行。

## 四、修复方向与本轮操作边界

后续修复应围绕已确认的链路，优先处理以下事项，本轮均未实施：

1. 修正只读行情连接的 clientId 生命周期。重连时避免复用尚未由 Gateway 释放的旧身份；可评估仅数据会话使用独立连接代次ID，或对326做有界、明确的重连恢复。订单 writer 的固定账户/clientId、WriterLock和未明单对账契约应保留。
2. 握手错误应及时结束等待，向上保留326、连接拒绝、端点与阶段；不能全部改写成 HANDSHAKE_TIMEOUT。
3. 让30秒观察窗口内的短暂连接失败可以有界恢复，避免通用60秒源冷却把剩余窗口全部封死；仍遵守原意图300秒时效，不重放已经失败的旧Case。
4. 数据会话错误通过既有事件或结构化日志留痕。盘口超时应区分源不可用、缺少双边、过期、交叉和价差超限，附最小诊断摘要。
5. 单独处理今日 LAES 手动平仓的数量/财务结算和退出责任，保留仍实际存在的 TQQQ 空头；不要把排查授权视为平掉TQQQ或修账授权。

本轮未修改任何应用源码、配置、数据库业务状态或生产服务；未调用 placeOrder/cancelOrder/WhatIf，未重新执行 HIMS；保留既有 W3 未提交修改、历史删除和 skip-worktree。只新增本报告及脱敏证据，服务器另保存私有日志导出文件。

## 五、验证与证据边界

本次结论依据是 **Gateway事发日志 + PAPER转发器事发日志 + 持久job回执 + 当前源码/提交历史**，不是用模拟替代现场证据。

- 已实际确认：LIVE重复clientId拒绝、旧/新连接清理顺序、PAPER端口拒绝、30秒窗口终结、零attempt/零成交、当前LAES账实差异。
- 代码隔离验证用于确认326被掩盖、源选择和冷却边界；不当作事发原始回放。
- 原始历史盘口有秒级时间，不能还原客户端每个回调的到达时刻。
- 原始Gateway日志没有对端进程PID，数据客户端错误未持久化；午间1100到190101每个内存字段变化的完整历史无法重建。报告不将这一剩余限制扩大为“实际失败原因仍未知”。
- 没有用本轮之后、23:45自动restart后的连通性去反证22:23的故障。
