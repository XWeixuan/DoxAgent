# W3 Trade 单文件提示词实施与发布记录

日期：2026-12-04（北京时间）。代码提交：`51f2d67e80788e131aa3e6f853596874a33dcfa6`。

## 实现结果

Trade 的业务提示词改为仅继承 `prompts/persistent_runtime_v2/w3/trade.md`。本轮开始时，本地统一提示词实际保存在该目录的 `AGENTS.md`；将其完整内容逐字节复制为 `trade.md`，没有改写提示词。SHA256 为 `41d4a2b7d78ca02cf8fce5258f1444d3d6b1742f6fdd7cde36589aef00c5d62b`。

新的冻结布局为 `trade-operations.v1`。公共 Template 初始化时注入完整 Trade 文本一次，Case 私有线程继承该模板，Trade 任务继续提供 Case JSON。新模板工作区只使用 `trade.md`；关闭该专用模板 Client 的项目 AGENTS 自动发现，避免隐式加载上层旧规则。模型、单双任务、Fast Mode、工具权限、Schema 和交易规则未调整。

Operations 仍在同一 Case 线程中执行，仅到 Operations 阶段再注入根目录 `operations.md`。Weekend Sweep 从根目录 `weekend_sweep.md` 获取其附加规则，执行方式不变。新布局读取采用明确文件集合，即使部署底层镜像残留旧 AGENTS/skills 文件也不会将其加载进新冻结包。

历史冻结包仍按原 AGENTS/skill 布局读取；已经受理的 Case 和任务恢复保持原冻结版本、线程身份与幂等规则，不将历史 Case 静默迁移到新提示词。回测入口同步兼容新文件路径，未修改其他对话正在开发的回测上下文逻辑。

## 验证

- 相关回归批次分别为 **69 passed**、**103 passed**、补充 **11 passed / 3 deselected**；批次有交集，不相加当作独立测试数量。
- 覆盖新旧冻结布局、统一文本只注入一次、忽略残留旧文件、SDK 项目文档自动发现关闭、v6、READY、单双任务和回测快照。
- 另有三项既有 curated 回测失败：测试 Case 的 `SimpleNamespace` 缺少 `source`，在 `w3_backtest/context.py` 调用模型路由时触发 `AttributeError`。上述上下文和模型路由文件本轮未修改；其中一项已用基线 `484195425` 的 runner 复现同样失败。未将相关测试宣称为全绿，也未混入其他对话对此问题的未提交修改。

## 生产发布与自然流量核验

使用现有正式发布 Owner，先核对在运行容器中相关源码与基线一致，再按各角色现用镜像构建最小覆盖镜像。Scheduler 优雅停止并等待在途付费 Job 收尾，随后替换 Worker/Scheduler，没有强杀或取消 W3 任务。北京时间 **2026-12-04 01:58:02** 完成发布。

| 角色 | 发布镜像 |
| --- | --- |
| Worker | `sha256:b9cc2a7fc20786e583808f97d3fadbe9f3716c7042369153a72c28a9f16207b0` |
| Scheduler | `sha256:682eb7cc29260607ac38a1c76a9776d96fa058f4d322dab9f19398340fc75f95` |

正式发布回执：`/var/lib/doxagent/releases/dynamic-ownership-51f2d67e8078/deployed.json`。发布镜像源文件哈希检查通过，两个容器均运行且重启计数为 0。

新公共模板 Job `80e42a22e6459ae55b523fe7b4d7d95a168d0b6ea03857e223786c41b4afb574` 已成功。实际 Worker 模板工作区存在 `trade.md`，不存在 `AGENTS.md`、`skills/skill.md`；请求文本以完整统一提示词开头，内容哈希与本地一致。

新激活冻结包：`0e32f80390f5dabc28146687badf50537933c95a6787554e94371f62af455900`，业务指令键为且仅为 `w3/trade.md`。20 个已登记 ticker 入口中，19 个已切换；SMMT 当前 `analysis_allowed=false`、`admission_allowed=false`，保留原入口，不绕过其控制状态。该条目不代表已恢复准入，后续正常恢复时应由既有激活流程处理。

北京时间 **02:04** 的有界只读抽样：最新 25 个 Case 均冻结新 Trade 内容；其中已运行 W3 的 Case 有 **13 个 Trade COMMITTED、12 个 Operations COMMITTED、1 个 Operations PENDING**，该待完成项当时仍在途，无阶段错误。实际线程记录显示各 Case 使用独立子线程，Trade→Operations 延续各自同一线程，父模板为 `01a23d0e-59bd-7593-ad0f-72ef2ffce752`。READY 库存为 **6**。

上述属于发布正确性及短窗口自然流量验证，不等同于长期提示词业务效果验收。原始只读核验输出保存在实施工作树 `artifacts/audits/w3_trade_only_20261204/verify-01.json`、`verify-02.json`、`verify-final.json`。

## 仓库与本地工作区

实施使用独立工作树 `D:/DoxW3TradePrompt20261204`，代码已提交并推送 `origin/main`；本报告以独立文档提交补充，生产无需为纯文档提交再次构建。本地原始工作区其他对话的未提交开发、评估文件删除和提示词源文件均予保留，没有 reset、stash 或整体覆盖。另将完全相同的 `trade.md` 放入原工作区 W3 提示词目录，供后续提示词维护使用。
