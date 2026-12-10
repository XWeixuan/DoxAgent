# Fast Lane 开发与验收进度

2026-12-10，工作树 `codex/fast-lane-upgrade-20261210`。本阶段开发、隔离模型验证、两轮生产影子发布及性能测量已完成；详细范围、失败和指标限制见 [正式验收报告](fast-lane-upgrade-release-and-acceptance-20261210.md)。

已接入真实 Runtime 的双分支增量续接、独立 Root/Thread、首个 LONG/SHORT 原子提交、败支继续执行、Sol Thread 的 Luna/max/default Operations。Fast 意图仅进入 `fast_lane_shadow_intents`；普通 `trade_intents`、执行 claims 和交易执行入口没有接入 Fast。

现有普通全局 6 READY 的目标不变，Fast 预留 Sol/DeepSeek 各 1。DeepSeek 没有 Research MCP 或 Code Mode 依赖，保留 Web Search；使用每 Thread 的模型能力目录及命名 Provider 的局部 Native 请求兼容补丁，共享现有 SDK 宿主。Fast 分支不读写普通 Codex 配额暂停状态。

准入配置文件 `deploy/fast-lane-shadow.env` 已填写 CGEM、GPCR、PRAX、RGNX、XENE、ABSI、IVA、KOD；来源为 corporate_ir_press_releases、sec_edgar、synoptic_prnewswire、ibkr_broadtape_press。只适用 REALTIME/LIGHTWEIGHT，截止线默认关闭。没有增加来源开发或发行主体识别。

早期回归组合 151 项通过，1 项已证实的原基线失败明确排除；最新 Fast、READY、原单模型、IBKR 工具权限和 Worker receipt 组合 87 项通过，其中 Fast 专属 33 项。Native 已在本机完成固定 upstream 的配对编译；服务器候选镜像的零付费真实 Native/SDK 契约测试通过，已证明 DeepSeek Root/Fork/Turn 身份、BaseTen 路由、hosted Web 工具，以及后续 Sol priority/Luna default 请求隔离。

首轮通过现有发布Owner发布两个角色并启用影子流，代码2df52501d107；二次调试版本12f59313cff3仅更新Worker的Fast库存补货，普通补货不变。线上实际READY为普通6+fast_sol1+fast_deepseek1，安全等级NORMAL，普通Sol Trade及Luna Operations仍有正常运行事实。启用后一次Worker PSS约1233 MiB，早期原版本一次约1142 MiB，两次快照不构成严格成本对照。

已使用完 15 次实际上游推理请求：隔离代理记录 14 次（含一次 429），生产 DeepSeek Root 成功 1 次。真实 Web probe、完整异构赛马和 Luna Operations 成功；补充 Trade-only 赛马两支均 SHORT，真实发送偏差约 247ms，原阶段登记至新影子意图约 7.710s。补充脚本曾把旧 Case 的影子输出误作首结果，其 25ms 控制台值无效，按当前 Case 的原阶段/输出时间核算；统计脚本已修复。禁止继续付费测试。

完成首轮100次、最终版本50次实际Native/Capsule/READY完整本地路径测量。最终50次非模型callback→影子P50 848ms、P95 966ms；正文→请求P95 772ms；首有效结果→提交P95 83ms，100次分支认领全HIT。实际wire发送偏差P95 137ms，尚未达到100ms工程目标。

普通路径完成320次对照及4次穿插赛马。早期对照发现补货争用，已取消Fast组即时投机补货，复用原30秒维护循环在realtime空闲时补齐；私有冷认领不受阻。最终同墙钟、相同5秒模拟模型等待的40/40对照：普通6与6+1+1/race的非模型P95为1940/1624ms，吞吐差约0.095%，该受控负载无退化。补货修正的38项Fast+14项原READY回归合计52项通过。

未接真实执行，未注入生产测试Case或测试订单；不报告Publish→实际下单20秒通过。自然来源捕获/标题→正文下载、长期质量与提供方长尾仍按报告中的证据边界解释，不增加业务门禁或资源机制补足统计空白。
