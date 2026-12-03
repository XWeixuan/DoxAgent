# W1 主路由切换及生产验收

2026-12-04（北京时间）完成生产 API/Scheduler 发布，代码提交 `30e4d732b`。

| 节点 | 新主路由 | 新 fallback（原主路由参数不变） |
|---|---|---|
| W1R1 | Haiku 5.5 high / OpenRouter / google-vertex/global / 1h 缓存 | GPT-6 Luna high / OpenAI / default / 12h 缓存 |
| W1R2 | Haiku 5.5 high / OpenRouter / google-vertex/global / 1h 缓存 | GPT-6 Luna high / OpenAI / fast / 30m 缓存 |
| W1R3 | Haiku 5.5 high / OpenRouter / google-vertex/global / 1h 缓存 | GPT-6 Luna medium / OpenAI / default / 30m 缓存 |

通过 `DOXAGENT_PERSISTENT_RUNTIME_V2_W1_HAIKU_PRIMARY=true` 显式开启，配置完整对调，不将 OpenAI 的 service tier 或缓存参数带到 Haiku。沿用现有逐次请求回执、重试及 fallback 逻辑，不新增模型调用阶段。W2、提示词、业务 Schema 和既有 Case 的冻结配置不变。

该设置已写入生产 Compose 角色配置及主机 `.env`、`.env.v2`。API/Scheduler 基于各自已验收镜像仅叠加本次三个源文件，构建与发布均核验 SHA-256；其他角色未重启。生产活动执行版本从 `0e32f80390f5dabc28146687badf50537933c95a6787554e94371f62af455900` 更新为 `10fcc1d888f1a6bc520ff5419c0623223da5f00b0b8776860c5edb4cd98a3aa6`，实际冻结模型配置与原配置逐字段对比，恰好仅发生三轮主备交换。

回归结果：132 通过、2 跳过，包含三轮 Haiku 额度/限流失败后回退 Luna、父上下文回放、历史配置不变和重复消费。最小真实 W1R1 调用：Haiku high、Google 端点成功返回空事件数组，耗时 2780 ms，输入 449 token、输出 12 token，费用 $0.0000509。该短请求无缓存命中，不作为缓存命中率评估。API 健康、Scheduler 运行；发布后首轮抽查尚无新 Case 回执，不声称已经完成三轮自然业务验收。

发布留痕位于远端 `/var/lib/doxagent/releases/w1-haiku-30e4d732b/`，包含构建哈希、原镜像、部署记录和受限访问的回滚配置。原环境文件备份同目录，仅修改本次开关。
