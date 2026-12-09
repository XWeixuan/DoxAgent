# Fast Lane 开发与验收进度

2026-12-10，工作树 `codex/fast-lane-upgrade-20261210`。本文件仅记录当前进度，不代表完成验收。

已接入真实 Runtime 的双分支增量续接、独立 Root/Thread、首个 LONG/SHORT 原子提交、败支继续执行、Sol Thread 的 Luna/max/default Operations。Fast 意图仅进入 `fast_lane_shadow_intents`；普通 `trade_intents`、执行 claims 和交易执行入口没有接入 Fast。

现有普通全局 6 READY 的目标不变，Fast 预留 Sol/DeepSeek 各 1。DeepSeek 没有 Research MCP 或 Code Mode 依赖，保留 Web Search；使用每 Thread 的模型能力目录及命名 Provider 的局部 Native 请求兼容补丁，共享现有 SDK 宿主。Fast 分支不读写普通 Codex 配额暂停状态。

准入配置文件 `deploy/fast-lane-shadow.env` 已填写 CGEM、GPCR、PRAX、RGNX、XENE、ABSI、IVA、KOD；来源为 corporate_ir_press_releases、sec_edgar、synoptic_prnewswire、ibkr_broadtape_press。只适用 REALTIME/LIGHTWEIGHT，截止线默认关闭。没有增加来源开发或发行主体识别。

回归组合 151 项通过、1 项已证实的原基线失败明确排除、1 条 warning；后续缩小热路径的改动另有 26 项 Fast 测试通过。实际 0.172 SDK + 旧配对 Native 的离线探针已经证明 DeepSeek Root/Fork 身份与 direct Web 工具配置可生效。新 Native 在本机编译，待完成后验证 BaseTen 路由和 hosted Web 转换，再执行最多 15 次真实请求。

生产仅完成只读检查：普通 READY 实际 6，运行/排队 Job 为 0，安全等级 NORMAL；Worker 内相关进程 PSS 约 1142 MiB。尚未发布或启用新能力；真实模型测试请求累计 0 次。

仍需完成：新 Native 零付费契约测试、真实 Web 与完整异构赛马、完整本地工作流性能和普通路径影响验证、现有发布 Owner 下的发布切换、物理 6+1+1 及补货资源验收，以及实测问题修复。
