# 医药第五轮：BHVN、TARA、TGTX、IGC、OCS（2026-12-21）

## 实现与范围

两个新外部By Ticker源仅绑定BHVN，其余医药行业源及EMA给五家绑定：

- `dart_skbp`：官方Open DART API，固定公司码`00878696`，已用官方公司目录证券代码`326030`/SK Biopharmaceuticals核验，排除SK Bioscience。B重大事项、C证券发行、I交易所披露三个独立20秒单元；保留更正`last_reprt_at=N`、最近14天、每页100条并遍历后续分页。官方XML ZIP作为正文，无浏览器/RSS。只查B会遗漏该公司的实际交易所披露，故纳入C/I；不混入全市场或其他公司。
- `bhvn_partner_news`：SKBP韩国Media全部公告＋Ono日文News，一个外部身份、两个独立20秒HTTP单元；消息分别保留ko/ja，不把日文标成韩文。SKBP沿用前端`boardSeq`文档选择器，Ono读取完整新闻列表。
- 原企业IR聚合源增加`bhvn.press`、`tara.press`、`tgtx.press`、`igc.press`、`ocs.press`，各20秒、归属隔离。四家NIR固定现有美国出口POST，新增TG表格和Oculis div卡片识别；IGC固定美国出口原生WordPress API，只接纳Press Releases分类23，按已验证post ID获取全文，保留GMT发布时间及修改时间证据。
- EMA CHMP在原源上移除ANNX独占描述并扩展订阅，不新建同站碎片源。当前任务按用户实际列出的5家处理；“BHVN专用”仅绑定BHVN。

共用现有Publisher HTTP池、物理请求见证、独立FEED/IR单元、正文缓存、去重与发布语义，无新服务、队列、浏览器或调度层。BHVN全部正式可用全局源；其他四家排除Reuters/Investing/InvestorsHub/Barron's。BHVN的Investing和InvestorsHub已核实为当前NYSE BHVN页面，不误用其他公司或仅聊天板页面。缺词时只预配置规则源，保留ticker初始化、暂停状态和后续正式启用流程。

## 原站实测与正文

| 入口 | 列表结果 | HTTP方式/范围 | 正文抽样 |
|---|---:|---|---:|
| Biohaven IR | 10 | NIR POST，GET同集合 | FULL 12,417字符 |
| Protara IR | 12 | NIR POST，GET同集合 | FULL 5,805字符 |
| TG Therapeutics IR | 10 | NIR POST，GET同集合；日期在td内div | FULL 1,971字符 |
| Oculis IR | 10 | NIR POST，GET同集合；div卡片 | FULL 5,003字符 |
| IGC IR | 20 | 分类23的原生WP JSON；最新10条均在前端 | FULL 2,198字符 |
| SKBP韩国Media | 10 | HTTP无应用缓存，含全部栏目 | FULL 2,196字符 |
| Ono日文News | 42 | HTTP原站完整列表 | FULL 1,462字符 |
| DART | B/C空、I一条近期记录 | API返回013为空；000且公司码/股票码匹配才接纳 | 官方完整短表格 SHORT_FULL 209字符 |

IGC直连的栏目页和RSS均被Wordfence503限制；固定既有美国出口栏目及原生API正常，故不引入Chrome或RSS兜底。四家NIR POST为private/no-cache/must-revalidate，SKBP为no-cache/no-store；Ono为private/no-cache。API/原站当前条目相符，不能仅因缓存头、200或短执行耗时判定低延迟通过。

## 认证、身份与时效边界

DART官方只读GET有效；实测POST认证返回900，不上线该候选。密钥存放生产共享数据卷受限文件`/data/bus/.credentials/opendart_api_key`，权限600；不放进源码、SourceDefinition、消息、回执或报告。凭据查询URL仅用于官方传输，返回Capture去掉认证参数，通用Listing见证可使用原物理请求的不可逆request_key；异常只保留类型。测试覆盖见证有效且消息/结果无凭据、错误字符串不回显私有URL。

DART `rcpNo`、SKBP `boardSeq`是文章身份的一部分，不能使用通用去查询串规范化后把所有文章合并为一个。已测试不同文档仍有不同URL/去重键；更正保留独立接收编号。IGC根据公开修改时间触发正文修订，沿用ARTICLE_ONCE，不为配置本轮改动发布语义。

DART/两家合作方及四家NIR只提供日期时保留DATE，明确Seoul/Tokyo时区，不以午夜当精确发布时间；IGC使用官方date_gmt真实UTC。原始精度不因HTTP快而提升。3个DART单元20秒运行时约12,960次列表请求/天，低于官方通常20,000次的阈值，但实际账户配额可能不同；020如实失败，不无限快速重试。14天外长停服历史不保证补齐。

DART的ZIP文件名虽为.xml，实测内容是HTML且UTF-8字节配有过时euc-kr meta。初次XML恢复提取混入CSS使长度虚高，复核后改为无替换字符解码、保留表格全部文字并去掉head/style/script；该209字符短公告标SHORT_FULL，不以CSS凑FULL。

当前无足够自然新稿及正式启用样本证明published→首次发现→Bus延迟分布。当前通过的是原站范围、正文抽样、正确去重和功能回归，真实时效须在词表和正式激活后另验，不以请求速度替代。

## 测试与发布

新功能与前两轮定向27项通过，配置测试按真实正式启用的FT源修正fixture后通过；附加旧行业/IR传输及该配置测试30项通过（首轮失败项不计通过，无重复计成功项）。旧source数量断言因新增两源由11更新为13。此前已确认的旧固定订阅数量断言不属于本轮需求，附加回归中明确排除；不声称全仓套件全绿。新增文件Ruff、修改模块致命错误检查通过。

源码在隔离worktree开发，主工作区未提交文件和大量历史删除保留。四个待发布角色均Owner匹配、无源文件热改。以运行中的分角色镜像为基底，只应用本轮相对`c6b498f29`的提交增量，保留现有角色差异和线上新增目录项；不重建整仓镜像，不修改Owner/容量/凭据挂载/交易/初始化/Chrome服务。

官方说明：[Open DART查询](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DE001&apiId=AE00001)、[SKBP Media](https://www.skbp.com/kor/news/list.do)、[Ono News](https://www.ono-pharma.com/ja/news)。开发工具为`scripts/ops/configure_biopharma_fifth_sources.py`和只读验收`scripts/ops/accept_biopharma_fifth.py`。

生产回执在发布后追加。
