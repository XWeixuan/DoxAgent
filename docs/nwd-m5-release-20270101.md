# NWD W3 M5 开发、验收与生产发布

北京时间 2027-01-01 23:32 验收。

已发布 M5 原版，Scheduler 运行正常，重启计数为 0。发布提交为 `84d1cfea3739c9ee05e0f10ec9208c98c2c99cd2`，本地发布工作树、远端服务器的 `origin/main` 与 GitHub `origin/main` 已核对一致。

## 改动

新增 `prompts/persistent_runtime_v2/nwd_w3_trade.md`，逐字节复制本轮回测的 M5 原版。NWD 的 Models 初始化直接读该文件。原稿已包含能力说明，加载时无需再拼接。以 Git attributes 固定文件字节，避免 Windows 换行转换破坏一致性。

SHA-256 为 `380093192ada30d96baf730f7e7fac4225433f69bfb5bfff3ccb78acd68a3b7b`。回测源为 `D:/DoxAgentResearch/m5_cross_20270101/prompt/trade.md`。

初始化仍使用已有确认指令。四字段契约、请求参数、根线程缓存键、Fork、上下游处理沿用已有实现。改动保持初始化阶段一次文件读取，业务阶段没有新增处理步骤。

## 验收

- 55 项 NWD 针对性测试通过，覆盖精确稿件哈希、初始化提示词、独立根线程、缓存复用、输出 schema、路由、时效边界、Bus、状态转换、去重及下游实验意图隔离。有一条既有 Yahoo 文档字符串转义警告。
- 在当前生产 Scheduler 镜像上叠加两个运行文件构建候选，构建时校验代码基线及提示词哈希。
- 候选通过真实 Worker 初始化、Fork 与控制消息判断。SDK 耗时 3.618 秒。验收脚本在成功后误读 WorkerJob 的模型字段，取回同一任务回执后确认成功。
- 发布后再次使用真实 Scheduler 创建的 M5 根线程进行 Fork，合法输出四字段 NO_TRADE。SDK 耗时 3.703 秒，墙钟 6.164 秒，工具、命令和子代理调用均为零。该控制消息没有经济增量，仅用于验证真实链路。
- 发布前后 129 个既有提示词文件哈希一致，环境配置哈希和请求参数一致。仅 Scheduler 组件镜像变化。
- NWD 控制配置逐项相同，enabled=true、test_mode=true、service_tier=default、revision=1、epoch=1。模型仍为 gpt-6.2-sol/high，W3 timeout=120 秒，测试入场时效为 90 秒。
- 生产新根线程为 `01a2d1dd-c327-7c72-9b98-33207e0d53a6`。发布后验收任务为 `2281a3389dd4221327cda3c955ab4e62af8e92253220739928e7a70b229f0c9d`。
- 发布后约 2.5 分钟检查，Scheduler running、restart=0，窗口日志未见 ERROR、NWD_ROOT_FAILED、NWD_TRADE_ 或 Traceback。

控制消息只覆盖初始化、Fork、实际模型输出和契约解析。自然新闻中的检索质量、交易时效分布及长期业务性能仍需后续观测。本次代码仅替换初始化读取的文本，控制消息的速度不能代表真实新闻平均耗时。

## 发布与回退

使用已有 Release Owner 的组件级不可变覆盖，只发布 Scheduler 的 NWD Models 和独立提示词。

当前镜像为 `sha256:9b90529f22e69ca432dd1594e860ed11b764fff62794017252a2d91f3b0f0901`。前一镜像为 `sha256:3c8ffea4fe02a9c5ec1d6d99a90c2eb8b0c7008027bf3bd762a0ffd58db0ad9d`。Release Owner 保留组件回退记录，发布清单位于服务器 `/var/lib/doxagent/releases/dynamic-ownership-84d1cfea3739/`。

本地主工作树已有大量他人未提交改动，本次通过独立工作树交付。可复核文件位于 `D:/DoxAgentResearch/nwd_m5_release/`，含 before.json、after.json、postcheck.json 和测试代码。

## 验收工具记录

首次验收脚本异常处理曾将包含容器环境变量的命令行写入会话工具输出。已清理本地日志并修正异常输出方式，后续证据使用不含环境变量的回执。会话历史输出仍然存在，凭据尚未轮换。

