# 医药第六轮消息源开发、配置与生产验收

日期：2027-01-02；范围：TNGX、TVRD、JSPR、PHAR、PRQR、PEPG、DRTS、ORKA、ALT、AUTL。

## 交付结果

- 已同步 origin/main 并发布生产。新增9家企业的10个内部IR任务，ORKA复用已有任务，均为20秒目标周期的HTTP任务。外部仍是同一个`corporate_ir_press_releases`。
- 新增PHAR专用`euronext_pharming`，FDA原源增加Recalls原生数据通道；后者仅PHAR、AUTL加入采集成员，其他ticker仍是原9个FDA入口。
- 10个ticker合计255条绑定全部开启，无缺失订阅，无Reuters、Investing.com、InvestorsHub、Barron’s绑定。EMA只新增PHAR/AUTL，CMS两源只新增AUTL。
- 用户zip内10份词表已应用，ORKA更新至revision 4，其余为revision 1。当前4个初始化候选配置也同步了绑定和词表。
- Fast Lane名单44→53；ORKA原已在名单，另外9个追加。全部10个均在名单，保留现行匹配凭证、来源排除与运行模式准入。
- ORKA原本处于running，19个真实采集任务均成功。交付前复核TVRD已由正式初始化流程放行为running，25条订阅和词表revision 1完整保留；其余8个已配置并开启订阅，仍待正式初始化流程放行。本轮没有直接启动这些ticker。

**验收边界：入口稳定性、筛选、正文提取、配置和白名单已验证。观察窗口没有自然新增文章，尚未通过“官方发布时间→首次发现→入Bus”的自然首发时效验收。HTTP耗时不作为该指标的替代。**

## 实际入口与实现

| Ticker/通道 | 实际采集方式 | 范围、正文与时间处理 |
|---|---|---|
| TNGX新闻 | 官方NIR列表HTTP POST | 正常新闻详情全文，正文元数据补精确发布时间 |
| TNGX Events & Presentations | 官方事件列表HTTP POST | 提取事件详情，读取已声明的静态PDF资料；会议日期不作发布时间，保留UNKNOWN_FIRST_SEEN/unknown；卡片资料变化进入既有修订识别 |
| TVRD、JSPR、PEPG、ALT、AUTL | 官方NIR列表HTTP POST | AUTL直接使用autolus.gcs-web.com；按需读取完整新闻详情，不读取首页摘要作为全文 |
| PEPG日期修正 | 显示日期优先 | 实测列表`datetime`错误停留2023年，显示日期为2026年；改用显示日期并标记DATE，正文再补准确时间 |
| PHAR官网 | our-news页面原生Next.js RSC JSON | 只取`mediaTypeRef.value=pressRelease`，不限制子分类，Corporate News保留；正文优先官方英文PDF的全部页面，避免官网富文本摘要或通用提取遗漏；不读取荷兰文PDF混入英文正文 |
| PRQR | 官方Drupal列表HTTP | 从官方卡片读取UTC发布时间，完整详情正文；不使用导航/相关文章摘要 |
| DRTS | WordPress原生REST API | 固定Press Releases分类24，排除Blog分类1；详情使用`content.rendered`而非excerpt，核验文章ID、URL、分类及protected标记 |
| ORKA | 复用已有NIR任务 | 现有出口实测403，改到既有固定`nl-standard-2` HTTP POST，列表及正文均恢复 |
| PHAR Euronext | 074086公司列表HTTP POST，原生ajax详情HTTP | 严格核验PHARMING GROUP；分钟时间使用Europe/Paris，保留分钟精度；只绑定PHAR |
| FDA Recalls | 页面实际使用的Drupal DataTables API | 首批50条，按日期倒序；FDA该数据为日期精度，不能将ET午夜转换值当精确发布时间；正文复用现有FDA阅读能力 |

NIR新入口及ORKA使用既有固定HTTP出口，不轮换身份或创建Chrome。Pharming、ProQR、Alpha Tau、FDA API使用可用的直接HTTP路径。Euronext使用已验证的既有HTTP出口。各入口继续使用现有独立采集单元、正文队列、缓存、去重、ARTICLE_ONCE修订和分发链路。

原站入口：[Pharming](https://www.pharming.com/our-news)、[Alpha Tau](https://alphatau.com/newsroom/)、[Autolus GCS](https://autolus.gcs-web.com/press-releases)、[PHAR Euronext](https://live.euronext.com/en/listview/company-press-release/074086)、[FDA Recalls](https://www.fda.gov/safety/recalls-market-withdrawals-safety-alerts)。其余原站URL登记在IR目录与消息源卡片信息中。

## 真实采集与正文验收

生产BODY组件上执行只读验收，不将历史样本写入Bus、不启动额外服务。持续窗口为UTC 13:41:51–13:46:58（北京时间21:41:51–21:46:58），13个入口各16轮，20秒目标间隔，共**208次成功列表读取及解析，0失败**。各入口首条文章未改变，观察到的自然新增文章为0。

| 入口 | 列表请求数 | HTTP耗时中位数/最大值（秒） |
|---|---:|---:|
| tngx.press | 16 | 1.056 / 4.775 |
| tngx.events | 16 | 1.126 / 1.578 |
| tvrd.press | 16 | 1.157 / 3.855 |
| jspr.press | 16 | 1.171 / 2.064 |
| pepg.press | 16 | 1.144 / 3.114 |
| alt.press | 16 | 1.228 / 1.993 |
| autl.press | 16 | 1.014 / 3.250 |
| phar.press | 16 | 0.750 / 3.201 |
| prqr.press | 16 | 1.006 / 1.723 |
| drts.press | 16 | 0.225 / 0.706 |
| orka.press | 16 | 1.235 / 2.791 |
| euronext_pharming | 16 | 1.071 / 2.375 |
| FDA Recalls | 16 | 0.932 / 1.192 |

缓存证据：NIR POST为private/no-cache/must-revalidate；Pharming为private/no-cache/must-revalidate/no-transform；ProQR为must-revalidate/no-cache/private；FDA原生API为no-cache/no-store。Euronext响应仍声明`s-maxage=300`，未观察到Age；这既不能证明过时，也不能证明实时。没有自然新稿对照，不能将其作为缓存已消除或延迟达标的依据。没有加入Age阈值失败机制或随机cache-buster。

正文选各入口最新文章，并为10家企业额外选择一篇财务、融资或临床结果文章，共23篇：**22 FULL、1 SHORT_FULL**。SHORT_FULL是Tango完整会议详情约180字符，不是被截断的新闻稿。完整正文样本长度约1,269–16,961字符；Pharming两篇官方英文PDF为8,367、12,665字符；DRTS两篇原生正文为8,911、10,498字符。

后续原生DOM逐段核对覆盖Tvardi、ProQR、Oruka各两篇，共136个长度超过12字符的段落/表格文字块，缺失0，末段均保留。Tvardi财报还包含580个原生表格单元格。其余样本经过标题、文章范围、源文档闭合与既有完整性检查；不把这6篇逐段核对扩写为所有网站都完成了逐字符审计。

Pharming PDF不是网页摘要：优先取官网明确标注English的正式附件，验证PDF格式与标题并按既有PDF提取器读取全部页面；下载、OCR或文档边界不足时不冒充FULL。DRTS只使用原生正文内容字段，Tango事件正文与已声明PDF合并，普通NIR沿用已有完整新闻稿范围和表格清洗。

## 词表、绑定与运行状态

| Ticker | 词表revision | 已开启绑定 | IR内部任务 | 当前监测状态 |
|---|---:|---:|---|---|
| TNGX | 1 | 25 | tngx.press、tngx.events | 待正式初始化放行 |
| TVRD | 1 | 25 | tvrd.press | running（交付前已完成初始化） |
| JSPR | 1 | 25 | jspr.press | 待正式初始化放行 |
| PHAR | 1 | 27 | phar.press；另有Euronext专用源 | 待正式初始化放行 |
| PRQR | 1 | 25 | prqr.press | 待正式初始化放行 |
| PEPG | 1 | 25 | pepg.press | 待正式初始化放行 |
| DRTS | 1 | 25 | drts.press | 待正式初始化放行 |
| ORKA | 4 | 25 | orka.press复用 | running |
| ALT | 1 | 25 | alt.press | 待正式初始化放行 |
| AUTL | 1 | 28 | autl.press | 待正式初始化放行 |

监测词输入为用户提供的`DoxAgent_10_tickers_monitoring_terms_en.zip`。L1/L2、相关性定义、X账号和massive_fastlane按文件加载，没有补写账号、翻译、改写药物/试验正则。输入未带`massive_l2`：沿用现有编辑契约，新ticker从Fast规则初始化普通Massive；ORKA已有普通Massive规则保留，其L1/L2、定义、X与Fast规则覆盖为新文件。每份原始输入SHA256见terms receipt。二次只读预检确认10个ticker均不再需要修改词表或开关。

EMA新增绑定仅PHAR/AUTL；CMS两源仅AUTL；FDA Recalls只分配PHAR/AUTL。ORKA的FDA、STAT、Endpoints、Fierce已开启。部署后读取Collector真实采集台账，ORKA的IR 1、FDA 9、STAT 4、Fierce 4、Endpoints 1，共19任务均succeeded、无当前错误，目标周期20秒；TVRD正式初始化完成后也实际产生19个成功采集任务，当前38个任务均无错误，验证预配置在放行后生效。未将旧兼容`poll_states`表的空记录误判为未采集。

Fast Lane白名单44→53，10个目标全部包含；Scheduler镜像仍为`8dcee176c5e0...`。旧白名单工具的无凭证验收不适配现行规则，首次尝试由Owner回滚；随后修正为带合法测试凭证的正向验收，同时保留无凭证拒绝、FULL/CLOSED拒绝、source exclusions检查，重新发布成功。测试凭证只用于检查配置函数，没有生成实际Case或放宽运行时准入。

## 测试、发布与资源

- 63项新cohort、前一cohort与正文完整性专项回归通过；来源数量/入口分组另1项通过；Fast Lane既有回归60项通过，合计124项。
- 六个最终候选镜像离线导入及契约检查均通过；实际部署源码哈希由Release Owner检查。
- 额外尝试旧IR等大套件时遇到既有快照缺失、LEU旧HTML快照与现行Q4 JSON契约不匹配，以及`last_success_at`毫秒断言失败。没有将该大套件记为通过，也没有为本轮改写那些生产机制。
- 应用代码生产版本：`0a6c5e6566d9e1c0e05aca937492a1f40aa95475`，包含API、Collector、Bus、BODY、Initialization、O4。按每个实际角色文件应用本轮增量，保留既有组件差异；较旧配置角色只补本轮所需目录、默认订阅及O4词表字段兼容。
- 白名单配置版本：`727ff799736759dad345a20f06dfa3b8d2011f34`。Scheduler仅改环境白名单，原运行镜像保留。
- 规范Owner：`/var/lib/doxagent/releases/storage_release.py`，SHA256 `dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb`，前后相同。实际生产工作目录和本地主工作树的其他未提交改动均未覆盖。
- 不新增常驻服务、浏览器、身份或调度层；所有IR与新增分发通道使用既有共享调度，测试进程已结束。资源快照见证据文件。Collector约1GiB，Bus约277MiB；BODY重启后约144MiB。前后存在重启、缓存冷暖和其他来源负载差异，不能据此宣称内存降低或10ticker满负载性能已验收。

仍需自然新稿补验首发延迟，尤其Euronext缓存更新行为、Pharming官网与Euronext谁先出现，以及新ticker正式放行后的正文→Bus时间。观察中存在存量全局决策模型404告警，本轮未改全局模型路由；不能用入口成功或这批历史正文读取代替后续真实分发成功的证据。

## 留痕与复核入口

本轮变更已追加`changelog`。生产绑定/词表原配置备份位于`/data/bus/ops/biopharma-sixth-20270102/`的private文件；不将原数据库备份或认证内容入库。

本地可复核证据：

- [汇总](evidence/biopharma-sixth-20270102/summary.json)
- [208次列表与首轮正文](evidence/biopharma-sixth-20270102/bio6-production-acceptance.jsonl)
- [23篇正文和原生范围复核](evidence/biopharma-sixth-20270102/bio6-complete-body-audit.jsonl)
- [255条绑定复核](evidence/biopharma-sixth-20270102/bio6-verify-latest.json)
- [真实Collector任务](evidence/biopharma-sixth-20270102/bio6-physical-final.jsonl)
- [词表回执](evidence/biopharma-sixth-20270102/bio6-terms-receipt.json)、[幂等预检](evidence/biopharma-sixth-20270102/bio6-terms-idempotent.json)
- [组件发布回执](evidence/biopharma-sixth-20270102/bio6-deployed.json)、[白名单发布回执](evidence/biopharma-sixth-20270102/bio6-fast-lane-accepted.json)

执行工具为`configure_biopharma_sixth_sources.py`、`apply_biopharma_sixth_terms.py`、`validate_biopharma_sixth.py`及本轮两个Release Owner包装脚本。只读验收不向Bus注入历史文章，后续复核可以直接复用。
