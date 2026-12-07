# 消息源精益修复执行记录

日期：2026-12-07；时间使用北京时间。本文为执行中记录，未完成项目不计为验收通过。

## 已执行与当前边界

- S&P Global Energy / Metals & Mining 保持禁用，ALM/UAMY/USAR 绑定已解除；未重新启用或删除历史。
- 第一批 Barron’s 已发布 Collector 局部修改，正在验证。三个新闻频道及 20 秒周期均保留。
- MarketWatch 正文存在订阅访问阻塞；用户已回复暂时无法完成登录，保留既有 Profile/页面，不计为恢复。
- 第二批行业源和第三批 FCC/CTEE 等，在前一批验证后推进；尚未发布的部分不描述为已修复。

## 第一批：Barron’s

### 正式修改

1. ticker 路由顺序采用确定性散列，新增/暂停其他 ticker 不再改变既有 ticker 的候选顺序。
2. 三个独立频道在现有三个出口上分摊，三个出口均可用时，每个出口承担约 `19/20=0.95` 次请求/秒。总请求预算仍为 `19×3/20=2.85` 次/秒，不增加同轮跨出口重试。
3. 403 按 ticker 记录 60 秒短期退避；429 至少 300 秒，遵守更长 Retry-After。健康频道正常交付，失败频道准确标记，后续计划轮询再使用可用出口，不把局部拒绝扩大成全部 ticker 冷却。
4. 将反复拒绝的 JP 替换为既有 TR 出口。源版本由 8 升至 9，当前为 SG/DE/TR 三出口；TR 实测 IP 为 185.40.106.84，独立于另两个出口。NL 实测与 JP 同 IP，未当作独立容量重复使用。

### 生产观察中的纠偏与业务取舍

首版按 ticker 散列的分配偏斜，且共享出口冷却扩大了局部失败影响；观察发现后，在同一批内改为 ticker 独立冷却。随后，整组 ticker 追随备用出口的方式仍会形成集中负载，不能仅靠不断换 IP 解决。因此最终利用原来就独立请求的三个频道进行分摊，未新增调度服务、Chrome 身份或共享 HTTP 槽。

此前出现过 19/19 短时成功，但后续又复发，均未算作最终稳定性验收。需按最终发布后的正常负载窗口判断。

### 验证与发布记录

- 相关 Collector、频道、分页及新增恢复回归：61 项通过；随后调整 403 退避和错误信息后，24 项定向回归通过。
- 小样本对照保留全部三个频道：CEG 37/11/9 条，GPCR 14/13/4 条。
- 通过既有组件发布 Owner 覆盖 Collector 的 `barrons_listing.py`、`collection_plane/worker.py`，保留当前生产镜像其他内容；其他服务未随批次重启。
- 当前代码发布提交：`eb44150de000ecd0526cb50b4ce14e70153e2e74`。
- 当前 Collector 镜像：`sha256:48f8e7d335a8ce95d9a7a1c2a083443d9cdb3a01ba7f5f9910e6f8d6489471cb`。
- 路由配置私有备份：服务器 `/var/lib/doxagent/releases/source-reliability-20261207/barrons-source-before-tr.private.json`。

### MarketWatch 正文

原错误 `no_authenticated_profile_available` 对应最终发布域 MarketWatch，不是 Barron’s Press Release 全部正文失败。现有专属 `marketwatch-main` 在维护探测中曾取得 3,468 字符 FULL，并经既有接口认证；但是随后使用正常 BODY 请求、保留原始 Barron’s 来源路由时仍明确返回 `subscription_required`。备用身份探测也为 PARTIAL/subscription_required。

因此没有把维护探测的短暂 FULL 当成业务恢复，没有复制 Barron’s Cookie、降低正文认证要求或新增 Profile。已请用户在既有 MarketWatch Profile 完成订阅登录；用户暂时无法处理，此项保留阻塞，不影响其他源继续修复。

## 后续批次的已核实执行条件

| 项目 | 执行前核验 | 状态 |
|---|---|---|
| TechNews | SG 下两个 API 列表及原分类补充页面均有效，结果分别为 44/40 条，补充完成；保留原覆盖 | 待第一批验证后发布 |
| Via Satellite | SG 下三个原分类均取得 30 条；没有因 Age 较大就判为失败或推断新闻首发延迟 | 待发布 |
| Nautilus RSS | 沿真实 NewswireRSSAdapter、现有 `http_routes` 能力，经 SG 得到 10 条；不能错配为另一适配器的 `feed_http_routes` | 待发布 |
| FCC EDOCS | 真正快速搜索是 `/edocs` 的 `search` 字段，表单 303 生成 GET 结果地址。Rocket Lab/Iridium 分别命中 26/919 条；`keys` 是全站搜索字段，已排除 | 待修复查询和解析器 |
| FCC BODY | 现有 US 路由能取得真实公告页面及 DA-26-985A1.pdf；不预设正文也必须切出口 | 保留原正文路径，后续验收 |
| CTEE | 主、备实际触发 URL 包括 API 第 1、2 页；有限 HTTP 对照在 SG/TR 仍为 403，不能用未经证实的 HTTP fallback 替换浏览器 | 继续核实既有恢复与正常采集差异，保留挑战页面 |
| NIST | 同一公共入口存在多个 ticker 工作单元与不同实际响应时间；2 秒结果复用不能保证整轮只请求一次。尚未将其武断归为连接池失活 | 继续限定核验重复请求与恢复问题 |

证据及后续观察数据存于 `artifacts/audits/source-reliability-execution-20261207/` 和服务器 `/var/lib/doxagent/releases/source-reliability-20261207/`。当前 schema 3 小时计数中，refreshes 可包含部分成功，不能与 failures 简单相加当作周期总数；验收使用独立 cycles 计数，并同时检查三个频道状态。
