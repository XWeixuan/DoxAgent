# SEC、FT、Google News 与公司 IR 修复及验收

日期：2026-12-30。基于 `eb85d0442` 和生产实际文件进行窄修改；保留 Fast Lane、Collection Plane、消息提交与 BODY 架构。开发提交 `57cd52cef`、验收补充 `ae9df2ee3` 已推送 origin/main，并经既有 Release Owner 发布。仅替换 Collector 的四个文件，随后补发一个 SEC 文件；Site Access、BODY、Chrome Supervisor 未重启。

## 故障与修复

| 范围 | 实测根因 | 本轮改动与边界 |
|---|---|---|
| SEC EDGAR Latest / Material Filings | HTML 追补游标停在 5000，4900、5000 页合法，5100 页返回 HTTP200 的 `Invalid parameter`，没有表格。原代码每轮抛解析异常，不能推进检查点，35 个绑定持续 partial。页面自身仍提供下一页链接，不能仅靠分页按钮判断终点。 | 仅识别非首屏、精确标题和错误文本、无有效表格的已确认响应。记录历史不可用边界，本轮 PARTIAL，保留已处理的新列表并推进基线，后续正常轮询。首屏错误、HTTP 拒绝、其他解析错误仍失败。逐页绑定解析通过的真实请求 ID，拒绝页不作为成功证明；沿用原请求预算和每轮三页追补上限。 |
| SEC 按公司 submissions | 初始 37 个活动绑定全部成功，与上述 Latest 是不同路径。 | 保持既有 CIK、覆盖、9/s 共享预算及 BODY 优先机制，没有重建映射或改成关键词搜索。 |
| FT 公共 RSS | 24 条有效文字稿与一条合法 YouTube 视频混合。该视频被误认成非法文章入口，35 个绑定被标为 partial。与订阅登录无关。 | 新增严格的视频 URL 分类，兼容 FT 在视频参数里附加的 `?syn-…`；保留真实诊断 URL。仅略过该非文字内容，未知外站或非法视频地址继续报错，不缩减原有文字稿覆盖。 |
| 公司 IR / CEG | 唯一持续失败绑定为 CEG；旧的长驻 HTTPX 采集路径 403，但同机新 HTTPX、既有 curl/direct、TR 路径均可取得有效列表。现有证据不能进一步断言是旧连接、Cookie 或轮询频率中的哪一个因素。 | source v39→v40，仅给 `ceg.press` 设置既有 `http_route=direct`，复用 curl/direct 运输实现。原 URL、GET/JSON 方法、解析器、范围、间隔、其他入口及绑定不变。不新增重试或 403 后轮换。 |
| Google News | 初始 33 个活动查询中 14 个为真实 HTTP_RATE_LIMIT；两条旧路径都有限流。未发现词表或解析器故障。 | 按查询哈希固定分配原代理、直连、第三代理三路，分别 14、9、10 个活动查询。每次只选一路；不在 429 后即时换路。查询身份、已有冷却、Retry-After、无头至少 60 秒、正常采集节奏和总请求预算保留。 |

SEC 此次没有把历史缺口宣称为已补全：被站点拒绝的更早全站分页不可继续覆盖，其边界在结果元数据中明确记录；该次报 PARTIAL，后续新列表正常。按公司 submissions 的独立采集继续保留。没有增加额外防漏回扫或历史重放。

CEG 的改动与 12 月 28 日 15 个 IR 入口的出口修复不同：本轮没有证据表明这些入口再次整体失效，也没有将它们全部换路。CEG 旧消息已冻结的 BODY 配置不改写；新捕获沿用新入口配置。实际 BODY 容器验收 CEG 列表200、正文200/FULL、4927字符，列表及正文合计2.893秒；属于历史稿可读性检查，未向消息总线、Case 或交易链路回放消息。

第三路使用现有 `jp-standard-6`，本次实际出口为 **205.198.126.114 / DE**；原 `sg-standard-1` 实际为 **185.253.73.65 / IL**，服务器直连 **43.163.67.97 / SG**。逻辑名称不等于实际地区，三个 IP 不同也不证明网站配额独立。仅新增一个随 Collector 生命周期关闭的 HTTP 客户端池，没有新代理监听器、Chrome、服务、槽位或调度器。

## FT 重新登录后的 Challenge 专项

用户已重新登录。`ft-1` 仍为原 Profile、原 server-direct 出口、external Chrome、`execution_mode=identity`、revision3。12月23日修复的 public_identity/订阅冲突没有回退；生产 runtime、external_runtime、Supervisor、solver、Challenge 分类代码均与所查基线一致。

真实普通 BODY 路径重现 HTTP403 / `challenge_required`。同一 Chrome 内原文章标签仍可读，新标签显示 FT Security verification、`CG000 / 403`，加载 Cloudflare `orchestrate/chl_page` 和 Turnstile 脚本。这是真实站方验证，不是正文解析器把正常文章误判失败。现有分类器将该变体记为 UNKNOWN，故保留原始 DOM 证据用于归因；此处不把诊断标签当成真实触发原因。

已做有限核验：

- 登录与业务使用同一个持久默认 BrowserContext；没有重建 Profile、临时匿名 context 或 Cookie 导出。
- 当前原生 Chrome 的 `navigator.webdriver=false`，UA 的 Chrome 主版本与已配置浏览器一致；导航门仅限制跨站主文档，保留原生子资源。尚无证据指出哪项请求特征导致本次站方判断，不能归因为“已发现不安全请求头”。
- 对现有恢复页进行一次普通前台激活，并观察15秒，页面原本已 visible，激活后仍为验证页；没有据此增加全局激活或等待时间。
- 对既有 BROWSER_FETCH 路径作有限核验，完整结果见验收证据。首个调用被恢复冷却拒绝，没有实际网站请求；既有恢复结束后再作一次正常核验，真实 BROWSER_FETCH 仍返回403 / challenge_required，故未切换正式正文方案。
- 现有打码执行器明确只接纳 DATADOME、PERIMETERX；本次为 Cloudflare，不能直接提交现有任务契约。未购买不支持的任务、注入其他厂商 Token 或新建打码集成；正常文章中的广告 reCAPTCHA 也没有作为打码目标。

因此，**FT RSS 的软件故障已修复；FT 新文章正文的稳定免 Challenge 访问未解决**。保留原身份与已有恢复机制，不将旧页可读、订阅状态 VALID 或一次自然恢复当成持续正文验收。若仍持续逐页验证，后续条件是 FT 对该账号/出口的访问策略恢复，或另行提供可用的官方采集渠道；不建议反复重登、重建 Profile 来制造短时绿灯。

## 测试、发布与取舍

- 首轮49项相关回归通过；随后SEC逐页采集证明及拒绝页排除补充回归14项通过，两组存在重叠，不相加宣称独立用例数量。
- 生产发布校验既有角色镜像、文件哈希及 Release Owner 哈希，在实际镜像上叠加窄补丁。最终 Collector 镜像 `sha256:1c722497b7c9ce15b4916769d7769867d46de402a6b27ae70687d8f4252573b7`，提交 `ae9df2ee36563a520408816529616259e310630f`。
- 没有修改全局限流、正常刷新频率、浏览器身份数、HTTP槽数或提交架构。新增HTTP池有少量连接/内存开销，不能声称绝对零资源增量；资源采样和自然负载计数见下文。
- Collector冷启动期间出现过CANCELLED、ConnectTimeout及旧状态过渡，随后恢复。启动样本单列，保留对应失败计数，稳定窗口另行计算，也不因单次自然恢复重写健康入口。
- 在隔离工作树完成开发；原桌面主工作树有大量其他未提交改动且HEAD落后，未进行stash、reset、覆盖代码或强行合并。origin/main已包含已发布修复，报告另放回桌面docs供审阅。

稳定窗口指标及各查询出口结果见本报告末尾，以及[结构化验收证据](research/global-sources-repair-acceptance-20261230.json)。小时聚合差值是物理轮次/请求/有效刷新计数，存在短暂缓冲；轮次均值不是文章首发端到端延时，也不能据此编造P95或永久稳定性。

## 正式自然负载窗口

UTC **2026-12-30T12:29:51.552371+00:00—2026-12-30T12:40:10.605862+00:00**，共 **619.1 秒**。从冷启动恢复后的同一活动计划集合取差值，没有清除失败或启用停用绑定。

| 范围 | 物理单元 | 轮次 | 请求 | 有效刷新 | 失败 | 轮次均值ms | 最终状态 |
|---|---:|---:|---:|---:|---:|---:|---|
| 企业IR | 47 | 7895 | 8364 | 7894 | 1 | 643.7 | succeeded 37，disabled 7 |
| Google News | 33 | 974 | 993 | 941 | 33 | 641.1 | partial 2，disabled 6，succeeded 31 |
| FT RSS | 1 | 31 | 31 | 31 | 0 | 305.7 | succeeded 35 |
| SEC Latest | 2 | 487 | 488 | 485 | 2 | 1736.6 | succeeded 35 |
| SEC submissions | 37 | 2308 | 2308 | 2308 | 0 | 192.9 | succeeded 37，disabled 7 |

CEG 正式窗口：534轮、534次有效刷新、0失败。IR唯一失败为未改动的 `coin.blog` 一次IR_HTTP_502，末态已恢复，保留真实失败。SEC Latest 窗口中保留真实间歇 ReadTimeout，最终两路均正常，未再发生固定5100游标解析故障。FT RSS的bounded_feed_snapshot仍保留原有有界覆盖语义，不把成功刷新说成完整历史覆盖。

| Google固定路径 | 活动查询 | 轮次 | 有效刷新 | 失败 | 失败占比 |
|---|---:|---:|---:|---:|---:|
| primary | 14 | 409 | 394 | 15 | 3.67% |
| direct | 9 | 271 | 264 | 7 | 2.58% |
| third | 10 | 294 | 283 | 11 | 3.74% |

Google末态未恢复的两个查询为 **BE、NTRA**，均为HTTP_RATE_LIMIT；窗口合计33/974轮失败（3.39%）。三路均有有效列表及真实限流；固定分摊已落地，不将不同查询集合的短窗差异认定为出口因果效果，也不宣称Google已零失败。末态以本窗口末端为准，不采用期间曾出现的33/33绿灯替代。新增线路未降低其他正常源频率。

资源末端抽样（瞬时值，不是全窗口峰值或代码增量归因）：

```text
doxagent-v2-v2-message-collector-1 93.51% 963.9MiB / 4GiB
doxagent-v2-v2-content-enrichment-1 0.60% 742MiB / 4GiB
doxagent-v2-v2-site-access-1 168.61% 5.647GiB / 10GiB
               total        used        free      shared  buff/cache   available
Mem:           31706       22217        2207        1005        8733        9489
Swap:           2047        1965          82
```
