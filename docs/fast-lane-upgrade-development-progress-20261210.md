# Fast Lane 开发进度（未完成，未发布）

2026-12-10。独立工作树：`codex/fast-lane-upgrade-20261210`，基线934a378ac。

## 已完成的本地基础改动

- 修订执行方案，Operations维持Luna/max/default，只允许REALTIME与LIGHTWEIGHT。
- 默认关闭的新Ticker/来源配置；合成NEW并绕过W1/W4，覆盖ALL和W4任务入口。
- Fast结果强制写入独立`fast_lane_shadow_intents`，不写普通`trade_intents`、不参与事件交易claims；截止线不改变模型判断。
- 原READY机制按ordinary/fast_sol/fast_deepseek分组；原有普通目标不变，Fast每组目标1，配置不互退，准备/恢复允许禁用Research。
- 独立异步分支完成通知原语；一支初始化失败或一直等待不会阻塞另一支结果通知；该原语尚未接入真实W3赛马。
- 所有重要代码修改已追加changelog。

## 验证范围与限制

准入、影子输出、直接路由、READY分组、分支独立通知以及现有快单/共识测试已有通过结果。新增41项组合通过；更广的READY/轻量组此前57通过、1失败。失败项`test_light_o2_maintenance_reuses_receipt_and_never_dispatches_o3`在未修改桌面基线同样复现KeyError revision_id，未修改相关维护代码。最终组合回归：91通过，1项上述基线失败测试明确排除，1条warning；未执行真实API测试。

差异空白检查、修改模块编译检查通过。新模块和新增测试的F/I检查通过。

## 尚未完成，禁止作为发布验收

- 异构Root/Template/Provider/READY初始化及真实W3逐分支owner续接；首个有效交易的原子赢家提交与败支完整收尾。
- DeepSeek SDK模型能力Profile、禁用Research后的提示词投影、真实Web能力验证。
- Sol分支Thread承接现有Luna Operations；赢家不等败支及Sol资源不被提前释放。
- 专属READY实际创建/接入、物理资源占用和普通工作流性能实测。
- 生产发布、最多15次真实上游请求、全链路性能验收、实测后二次调试。

目前Fast开关保持默认关闭，开发代码尚不构成完整Fast Lane能力，不应启用或部署。真实模型请求次数为0。仅只读检查生产容器状态，未修改生产代码、配置、来源、账户、意图或订单。
