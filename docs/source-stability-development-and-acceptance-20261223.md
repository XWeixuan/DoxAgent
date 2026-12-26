# 消息源重复失败：开发、发布与验收

日期：2026-12-23（北京时间）。基于《source-recurring-failure-longitudinal-investigation-20261223》，按已确认根因修复，未重做全面调查。结论分为“代码缺陷已修”“生产已发布”“站点持续可用性尚未成立”，不以短暂绿灯替代后者。

## 1. 实际改动与业务取舍

| 项目 | 实施及结论 | 明确保留的边界 |
|---|---|---|
| Benzinga HTTP | 单独捕获 HTTPStatusError，保留401/403/429/5xx分类及Retry-After；429无头至少60秒，较长供应商期限不截断。错误信息不带token。 | 不新增重试，不把限流当解析失败；某分支失败不推进该分支，成功分支继续独立提交。 |
| Benzinga 重组 | 利用既有各ticker检查点，已完成初始化的所有成员均有分支水位时，取最早的共同水位，从page=0继续；不复制旧批次的page偏移。 | 有未初始化成员仍走原历史初始化。只在批次重建时使用，正常水位推进不使物理计划反复失效；无新表、IO周期或后台任务。 |
| FT RSS | 用内容家族分类识别reports、video、年度`year-in-a-word-20xx`和既有campaign入口，合法相邻文章继续交付。实取RSS确认年度入口标题及描述属于年度编辑专题。 | 未把未知别名一律跳过，也未把guid UUID当成“必为可抽取正文”的证据；避免吞掉未来合法文章。 |
| FT 身份/维护 | `ft-1`经既有Admin Owner CAS从`public_identity`改为`identity`（rev2→3），保持Profile、出口和原登录现场；FT独立BODY维护验证复用`_retain_recovery_probe`，保留实际失败页，返回对应工单及验证分类。 | 不导航原人工页，不把首页可读当订阅正文成功。恢复重新分类与业务正文恢复分别记账。 |
| Reuters 升载 | 保留300秒保护和原升载前240秒，把原末60秒改为120秒的平滑请求率过渡；兼容两份旧Profile缺少owner_scope_id的情况。 | 任一时点不比旧曲线更激进；正常1500ms身份间隔及源覆盖目标不变。代价：恢复过渡最多延长60秒。没有证明所有再次限制均由升载造成。 |
| 公共访问预算 | 外层execute超时追加既有异步ACCESS_RESULT，记录实际site、request/operation/scope、BUDGET_DEFERRED及public_execute边界。诊断失败仍返回原预算结果。 | 不扩大预算、不增加重试或同步写入；迟到内部结果可另有事件，不能将两条事件相加当作两次物理请求。 |
| 小型遗留 | 修正一个维护回归测试对既有异步worker binding的旧调用方式。 | 未借机更改正常业务路径或重构恢复架构。 |

## 2. Reuters 出口评估

使用生产订阅中的SSRDOG六个候选，临时隔离Mihomo实例，有限并行测真实HTTPS出口和一个匿名Reuters搜索请求；没有重载生产Clash或切换全局节点。测试容器限CPU 0.25核、内存128MiB，结束后已删除，无常驻成本。

| 候选 | 实测出口 | HTTPS/匿名Reuters |
|---|---|---|
| SG 01 | 188.253.121.25，SG | 200 / 401 DataDome |
| JP 01 | 185.220.239.50，JP | 200 / 401 DataDome |
| US 01 | 2602:fbf1:b001::210，US（IPv6） | 200 / 401 DataDome |
| HK 01 | 188.253.115.13，HK | 200 / 401 DataDome |
| DE 01、TR 01 | 本次未取得可验证出口 | URLError |

这些结果证明四个候选基础网络及出口独立，**不能证明已登录Chrome业务同样失败，也不能证明长期稳定**。现有active-3、backup2仍有原生DataDome拒绝现场；没有为实验关闭这些原页，也没有并排新增第四个Chrome。未取得足以替换生产身份的稳定业务证据，按用户允许的回退口径保留三个活动身份架构及现有出口。本轮没有完成新出口Chrome的长期替代验收；这不是“SSRDOG全部不可达”的结论。

验收窗口Reuters成功流量实际由backup承担，其他两份身份仍受恢复门禁影响。24/24查询头成功不代表三个身份均恢复分担，更不代表出口瓶颈已根治。

## 3. Investing：三活动身份是否启用

更新：用户随后明确要求启用，现已按3活动＋1冷备发布。以下保留前轮评估记录；当前配置和实测结果以[启用补充报告](investing-three-active-enable-and-acceptance-20261223.md)为准。

负载已为26个ticker，30秒目标对应约52次列表启动/分钟，另有BODY。理想均分时，2→3活动身份可把每身份列表负载从26降至17.3次/分钟，约下降33%；总请求预算不应上升。现有JointBudget按可用成员分配，支持三成员，不需要新调度服务。

已开发显式`active_identity_count=3`及一冷备的配置格式，默认仍为2；测试覆盖三成员均分、模拟429先关后开、最多三实例和共享站点时钟不重置。**生产仍为2 main + 2 cold，未启用第三个常驻Chrome，也未宣称完成三活动身份真实负载验收。**

暂不启用的依据是本轮资源审计，而不是“没等到429”：

- 主机8 vCPU / 31GiB；审计时负载约9–12，不能由此直接推算新增身份CPU成本。Supervisor限额12GiB，cgroup峰值已触顶，累计`oom_kill=55`；计数是进程，不是55次容器重启。
- 12月22日07:57:40 UTC内核日志确认global OOM，Chrome及一个约7.6GiB匿名RSS的Python进程被杀。尚未将该Python归属到具体业务，不能把全机OOM都归因于Investing。
- 审计轻载时两个Investing Profile PSS约250/282MiB，但全体Chrome样本约95–1453MiB/身份，不能用空闲瞬时值估计正文高峰；新增第三份实例的增量CPU与真实峰值未实测，OOM风险未排除。
- 当前四身份均有真实http_429及各自至少15分钟冷却。三活动身份减少单身份瞬时负担，同时只留一份冷备，并非自动增加站点可持续总容量。

后续启用条件：在既有全站并发/频率预算不变的前提下完成受控三实例峰值验收，并通过Owner同步scope与持久活动成员；记录冷却与BODY叠加时的余量。本轮没有通过加大内存限额、清冷却或扩站点预算制造绿灯。

## 4. Google News：维持现状

用当前33个实际查询计划还原固定路由，并映射近24小时既有物理工作账：

| 路由 | 查询数 | 轮次 | 失败 | 失败/轮次 |
|---|---:|---:|---:|---:|
| 现有SG代理 | 18 | 73,665 | 1,919 | 2.605% |
| 服务器直连 | 15 | 61,132 | 1,671 | 2.733% |

差约0.128个百分点，且查询集合不同，不能作严格因果比较；没有证据支持把直连换成第二代理。保留现有固定分摊、20秒目标及真实429冷却，不新增路由轮换或探测。查询级冷却可能与出口聚合限制不匹配，但站点实际限流维度仍未证实，未添加推测性的出口熔断。这里的轮次/失败是采集工作账，不等于全是网站返回的HTTP请求。

## 5. 发布、测试与生产验收

代码提交：`a85177a4b`、`055f6d14c`、`7c68e02e3`，已推送origin/main。隔离工作树开发，原桌面工作树的大量既有未提交改动未覆盖。Collector于18:43:15 UTC发布；Site最终补丁于19:09:10 UTC发布。仅重建Collector/Site角色；复用未改动的Release Owner，核对实际角色基底及文件哈希，未重启Chrome Supervisor、Executor、BODY服务或Clash。

最终生产镜像：Collector `6bb9582c8b51`；Site `5289ebfaed2a`。服务文件和治理模型哈希分别为`b98c17df506b`、`2e939e7ca9a4`。发布清单保存在服务器`/var/lib/doxagent/releases/dynamic-ownership-<commit前12位>/`；Collector的a851清单另存`manifest.collector.private.json`。

验证：最终源稳定性/维护/Investing定向组64项通过；另有池路由、Reuters和BODY准入组29项通过，测试组有重叠，不相加。之前Benzinga/Feed/预算回归已通过。另两项既有Yahoo公共入口测试在未修改基线也复现storage_unavailable，未将其计作本轮通过或为此改变生产路径。

18:49:46–19:10:45 UTC的既有Site Access账（包含后续Site补发窗口）显示：Reuters CRAWLER 474次SUCCESS；Investing CRAWLER 81次SUCCESS、725次ACCESS_EXHAUSTED、31次切换延期、5次服务不可用，其中绝大多数失败在身份冷却门禁，不能说成725次新HTTP429。Reuters成功请求的network均值/P95约801/1758ms，queue约606/4973ms；Investing成功请求约2036/5381ms、queue约451/2658ms。**这些是访问阶段耗时，不是文章首发端到端延迟**；窗口跨发布且缺少同负载配对基线，不宣称端到端性能提升。

最终Site版本正常负载观察满10分钟（19:09:10–19:19:17 UTC），Collector则已运行36分钟。窗口内曾出现Investing 26/26 partial，结束时自然冷却恢复到18成功、8 partial；尚不是持续可用性验收通过。结束状态另为：Benzinga 36成功、HIMS按既定配置停用；IR 37/37成功；FT RSS 35/35成功；Reuters 24/24成功；Google 32成功、1个真实限流partial。Google此前也出现过33/33，不能挑选那个绿灯作为长期结论。

FT额外完成一次真实路径验收：19:10维护BODY遇到Challenge，独立页被保留并返回工单；随后既有恢复分类将其转为自动验证，工单退役但页面仍在。19:12同一target自然转为文章页，19:13:31恢复Owner取得FULL能力证据，Profile回到AVAILABLE；19:15正常SharedContentExtractor `body_v2.2`返回`succeeded=true / HTTP200 / FULL`，匿名HTTP仍403，说明成功依赖原订阅身份。该canary未向Bus、Case或交易链路写消息。保留现场后原恢复流程已能推进，因此没有再增加分类/调度规则；也没有把“工单退役”单独当作业务恢复。这是一篇正文与一次自然恢复的验收，不是FT长期不再Challenge的保证；稍后另一篇正文进入AUTO/BACKOFF，19:19其保留页已是文章，恢复账尚未完成新一轮确认。该时点native实例已更换，旧Home目标不再可达，不能承诺历史登录页永久保留；具体更换触发者本轮未归属，当前Profile未重建、当前恢复原页存在。采样脚本原始chars误取record.body，不作正文长度指标；成功属性实际要求非空result.content。

正常轮询频率、站点共享请求上限、线程/HTTP槽数均未扩大。发布前后Supervisor累计OOM计数均为55，未观察到本轮新增OOM；瞬时资源下降不能归因于代码优化。FT使用原有Chrome，保留必要Challenge目标；恢复后identity模式可能比原public_identity更长时间保留该实例，不能把“未增加实例数”写成“所有未来时点零内存增量”。最终主机available约14.0GiB，Supervisor `memory.current`约8.3GiB；docker stats另报工作集6.83GiB，两种口径不混用。

未解决项：Reuters新出口的长期业务替代、两个受限身份的正常分担；Investing真实429下的持续容量及三活动身份峰值验收；Google间歇429的站点限流维度。没有用降正常频率、清Profile、清冷却、隐去失败或缩减ticker覆盖处理这些问题。

证据：[curated JSON](research/source-stability-acceptance-20261223.json)。重要代码变更已追加changelog。
