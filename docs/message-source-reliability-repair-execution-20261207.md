# 消息源精益修复执行记录

日期：2026-12-07；时间使用北京时间。本文为执行中记录，未完成项目不计为验收通过。

## 已执行与当前边界

- S&P Global Energy / Metals & Mining 保持禁用，ALM/UAMY/USAR 绑定已解除；未重新启用或删除历史。
- 第一批 Barron’s 已发布并通过超过 30 分钟生产观察。三个新闻频道及 20 秒周期均保留。
- MarketWatch 正文存在订阅访问阻塞；用户已回复暂时无法完成登录，保留既有 Profile/页面，不计为恢复。
- 第二批行业源和第三批 FCC/CTEE 等，在前一批验证后推进；尚未发布的部分不描述为已修复。

## 第一批：Barron’s

### 正式修改

1. ticker 路由顺序采用确定性散列，新增/暂停其他 ticker 不再改变既有 ticker 的候选顺序。
2. 三个独立频道在现有三个出口上分摊，三个出口均可用时，每个出口承担约 `19/20=0.95` 次请求/秒。总请求预算仍为 `19×3/20=2.85` 次/秒，不增加同轮跨出口重试。
3. 403 按 ticker 记录 60 秒短期退避；429 至少 300 秒，遵守更长 Retry-After。健康频道正常交付，失败频道准确标记，后续计划轮询再使用可用出口，不把局部拒绝扩大成全部 ticker 冷却。
4. 将反复拒绝的 JP 替换为既有 TR 出口。源版本由 8 升至 9，当前为 SG/DE/TR 三出口；TR 实测 IP 为 185.40.106.84，独立于另两个出口。NL 实测与 JP 同 IP，未当作独立容量重复使用。
5. 复用现有 `SchedulerGroupLimiter / joint admission`，对每个出口设置至少 1 秒的请求间隔，同时保留原源 4 槽、普通 HTTP 24 槽约束。等待出口时不占用共享 HTTP 槽，不新增常驻服务或探测请求。

### 生产观察中的纠偏与业务取舍

首版按 ticker 散列的分配偏斜，且共享出口冷却扩大了局部失败影响；观察发现后，在同一批内改为 ticker 独立冷却。随后，整组 ticker 追随备用出口的方式仍会形成集中负载并伴随 403 复发。因此最终利用原来就独立请求的三个频道进行分摊，再约束单出口请求节奏。新建客户端在同出口也返回 CloudFront 403，未把问题误归于旧 Cookie 或长驻连接池。站点具体拒绝阈值仍未获证实，不能把所有 403 直接等同于 429。

19:58:25–20:03:27 进行了唯一一次约 5 分钟的列表静默窗口，用既有控制面暂停并在一次性脚本的 finally 中按版本检查恢复。源版本 9→10→11，原绑定和长期 20 秒配置保留；其他源继续运行。该窗口单独记录，不计入正常负载验收。

此前出现过 19/19 短时成功，但后续又复发，均未算作最终稳定性验收。需按最终发布后的正常负载窗口判断。

最终验收窗口 **20:05:32–20:36:06，共 30 分 34 秒**：1,754 个完整轮询、5,262 次频道请求，新增失败/延后均为 0；19 个 ticker 三频道全部成功，三个出口各承担一个频道。按小时计数差额计算，聚合实际轮询间隔约 **19.9 秒**。单轮平均总耗时约 10.0 秒，包含出口节奏与等待；各频道仍通过原 on_page 立即交付，不等待全轮结束。该指标不是单篇首发端到端延迟；无自然新稿样本时不宣称新稿时效验收。

### 验证与发布记录

- 加入出口节奏约束后，相关 Collector、频道、分页及新增恢复回归：62 项通过。
- 小样本对照保留全部三个频道：CEG 37/11/9 条，GPCR 14/13/4 条。
- 通过既有组件发布 Owner 覆盖 Collector 的 `barrons_listing.py`、`collection_plane/worker.py`，保留当前生产镜像其他内容；其他服务未随批次重启。
- 当前代码发布提交：`a6f878717cf887202632a2db6956b40162661bb5`。
- 当前 Collector 镜像：`sha256:462e2700ff8c29df078234367d40c2c2ff107c6b3f2859d7bebdf534f79accd9`。
- 路由配置私有备份：服务器 `/var/lib/doxagent/releases/source-reliability-20261207/barrons-source-before-tr.private.json`。

### MarketWatch 正文

原错误 `no_authenticated_profile_available` 对应最终发布域 MarketWatch，不是 Barron’s Press Release 全部正文失败。现有专属 `marketwatch-main` 在维护探测中曾取得 3,468 字符 FULL，并经既有接口认证；但是随后使用正常 BODY 请求、保留原始 Barron’s 来源路由时仍明确返回 `subscription_required`。备用身份探测也为 PARTIAL/subscription_required。

因此没有把维护探测的短暂 FULL 当成业务恢复，没有复制 Barron’s Cookie、降低正文认证要求或新增 Profile。已请用户在既有 MarketWatch Profile 完成订阅登录；用户暂时无法处理，此项保留阻塞，不影响其他源继续修复。

另以正常 BODY 请求验证了既有 `dowjones-main`：Barron’s 原站付费稿返回 200 / FULL、6,096 字符，保持 `source:barrons_ticker_news` 范围。未把 MarketWatch 的独立订阅问题扩大为 Barron’s 全站正文失效。

## 后续批次的已核实执行条件

| 项目 | 执行前核验 | 状态 |
|---|---|---|
| TechNews | SG 下两个 API 列表及原分类补充页面均有效，结果分别为 44/40 条，补充完成；保留原覆盖 | 待第一批验证后发布 |
| Via Satellite | SG 下三个原分类均取得 30 条；原 US 正文同样 403，SG 正文 FULL、16,169 字符。没有因 Age 较大就判为失败或推断首发延迟 | 列表和正文同时切 SG，待发布 |
| Nautilus RSS | 沿真实 NewswireRSSAdapter、现有 `http_routes` 能力，经 SG 得到 10 条；正式 body_v2.2 正文 FULL、11,983 字符 | 仅修 RSS 配置，保留正常正文路径 |
| FCC EDOCS | 真正快速搜索是 `/edocs` 的 `search` 字段，表单 303 生成 GET 结果地址。Rocket Lab/Iridium 分别命中 26/919 条；`keys` 是全站搜索字段，已排除 | 待修复查询和解析器 |
| FCC BODY | 现有 US 路由能取得真实公告页面及 DA-26-985A1.pdf；不预设正文也必须切出口 | 保留原正文路径，后续验收 |
| CTEE | 主、备触发 URL 包括 API 第 1、2 页；恢复代码已使用实际触发 URL。SG/TR HTTP 对照仍 403。后续稳定窗口内自然恢复，未新增失败 | 保留原身份与挑战页，不为历史失败改写采集方式 |
| NIST | 同一公共入口存在多个 ticker 工作单元与不同实际响应时间；2 秒复用不能保证整轮只请求一次。Barron’s 稳定观察同期仍持续产生新失败 | 局部合并相同公共入口的物理工作，保留各 ticker 订阅与独立下游判断；不臆断连接池失活 |

证据及后续观察数据存于 `artifacts/audits/source-reliability-execution-20261207/` 和服务器 `/var/lib/doxagent/releases/source-reliability-20261207/`。当前 schema 3 小时计数中，refreshes 可包含部分成功，不能与 failures 简单相加当作周期总数；验收使用独立 cycles 计数，并同时检查三个频道状态。
