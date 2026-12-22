# NWD 页面改进与轻量读取验收

日期：2026-12-23。展示改动，仅发布 API/Web；不变更 NWD 的 90 秒测试模式、Sol High 普通档、实验意图隔离或模型编排。

## 页面

- 复用 V2 `MetricStrip`，新增六项**累计** KPI：总准入（进入 W4N 的 Case）、W4N PASS/DROP 与通过率、已生成交易意图、处理中、过期、失败。统计读取完整 NWD 作用域，不从最近 50 条列表推算；没有完成的 W4N 判定时通过率显示「—」。
- 最近 50 条 Case 支持点击行／标题，打开与正常运行状态相同的 `DetailPanel` 侧栏。展示来源、准入／公开时间与精度、冻结的时效模式、候选与目标标的、W4N、W3 研判及原文。W4N DROP 明确显示未进入 W3，不伪造 W1/W2/Policy/Operations 节点。
- 使用独立、明确的 NWD 展示 DTO，详情按 V2 `Response<Resource<NwdCase>>` 返回。兼容 Native 大正文和长研判结果，保留加载、失败、只读状态；Esc／关闭后焦点回到原 Case 按钮。
- 原页本来就没有自动轮询。本轮继续保留手动刷新，同时修复详情首次读取后长期停留旧缓存的问题。刷新只读取指标／列表和打开的详情；配置写入只使状态查询失效，不重读所有历史详情。NWD 客户端缓存改为 30 秒新鲜期、非活动查询 60 秒清理，不影响其他页面的缓存策略。

## 读取与资源

新增 `api_v2/nwd_view.py`，展示代码不耦合业务 Worker。列表只投影标题、状态、来源、时间、目标和决策方向，去掉内部线程、job、回执、telemetry、正文及完整研判。详情只有打开时按 Case 主键读取需要的字段，不展开 Worker 回执。

统计和配置在一个只读事务中取数，只查 `nwd_cases`、`nwd_intents`、`nwd_control` 三个 namespace，沿用现有主键／索引；无 DDL、统计表、计数器写入、定时任务、SSE、模型调用或额外常驻服务。少见的长 W4N 结果可能为 Native 引用，统计时仅解析该结果，且在只读事务结束后进行；不为统计读取新闻正文或 Worker telemetry 文件。

使用候选 API 镜像，生产卷**只读挂载、断网、0.5 CPU／512 MiB**验证，读取到 47 个真实 Case，PASS 2、DROP 45、交易意图 0。实际列表和详情均通过生成的 V2 Wire Schema：

| 对照 | 旧展示读取 | 新展示读取 |
|---|---:|---:|
| 相同 JSON 序列化方式的体积 | 102,962 B | 21,485 B |
| 三次读取耗时 | 54.558／2.875／2.700 ms | 1.352／1.133／1.253 ms |
| 新详情读取 | — | 2.206 ms |

序列化体积减少约 **79%**。这是少量顺序试读，包含操作系统缓存和首读差异，不将其宣传为生产 HTTP 延时倍数或容量压测。没有用真实模型调用验证展示功能。

## 验证

- 后端 4 项测试通过，覆盖鉴权／CAS、全部记录计数与列表上限、空数据、Native 大内容、真实返回值的生成 Schema，以及普通 API 控制接口。SQL trace 验证展示读取没有写事务／DDL，且不读取其他 Runtime 历史；大 W4N 统计测试只读一个必要的 Native 结果文件。
- 前端构建、类型检查与定向 ESLint 通过。保留既有大 chunk 构建提示。
- Playwright 5 项通过：1262／1559 两种桌面宽度、完整侧栏、键盘焦点恢复、只读／失败处理、配置操作、手动刷新；模拟推进两分钟无新增请求，打开详情前不预取，详情刷新不触发配置写入。
- 使用真实浏览器截图检查布局。初版元信息区受到通用 `dl` 样式影响，已做 NWD 作用域修复并重新验收。截图使用固定测试数据，未把它当作已登录生产页面验收。

[1262px 页面](evidence/nwd-ui-20261223/page-1262.png) · [1559px 侧栏](evidence/nwd-ui-20261223/drawer-1559.png) · [只读生产数据验证](evidence/nwd-ui-20261223/read-probe.json) · [后端测试](evidence/nwd-ui-20261223/api-tests.xml)

## 发布与保留

API 改动提交 `8391a357eb6affb241f8ba86f1f4260cace60f36`；Web 后续补充 NWD 专属通过率解释，避免继承普通 W4 的 W1 OLD 文案，提交 `69abdd97bad1fd8b2fd5a1ad0dafb15e4c7be235`。其他页面的默认解释保持原样。

使用安装中的 Release Owner、锁及实际角色镜像作窄覆盖，继承同期来源稳定性修复。只替换 API 两个文件和 Web 静态产物；无 Runtime/Scheduler/Worker/Bus 重启，无模型／订阅／资源限额改动。

03:33 核验：API、Web 均 healthy、重启计数 0，**45 项文件哈希匹配**。其他角色 Compose 未变，Scheduler／Worker／Bus 的镜像与启动时间保持原样。NWD active／applied 仍一致：enabled=true、test_mode=true、service_tier=default、revision=1、epoch=1。API／Web 内存快照约 683.3／11.8 MiB、CPU 0.32%／0.01%；这是单点观察，不作为全机容量压测。见 [生产发布回执](evidence/nwd-ui-20261223/deployment.json)。

代码与报告同步 `origin/main`，原主工作树的既有改动和未跟踪资料保留。浏览器需刷新页面加载新版静态资源；本轮没有为页面引入版本检测或定时刷新。
