# 交易执行关键路径生产发布回执

2026-12-23，时间 UTC。**生产发布完成，代码已同步 origin/main。** 代码提交为 `72ab805a38203cf5600bdfbae70fb05645f2c39b`；发布前将已经部署的退出保护依赖单独收敛为 `dcb4b4739`，没有引入新策略配置。其他前端界面、回测及大批文件删除不属于本轮提交。

沿用现有发布 Owner，从各组件实际在跑镜像构建窄覆盖；三组件统一交易执行/退出策略包及共享交付代码。现有 Compose 环境、账户和风控配置保留，仅更新既有构建版本字段。无数据库迁移，无人工真实订单或 LIVE WhatIf。

| 组件 | 生产镜像 | 启动时间 |
|---|---|---|
| scheduler | `ee9b04f457e2` | 17:37:08 |
| delivery | `e1022b3d0184` | 17:37:41 |
| executor | `ea0f430144e3` | 17:38:16 |

三角色 OCI revision 均指向同一完整代码提交，发布 Owner 状态与实际镜像一致，**39×3=117 个源码哈希全部匹配**；原版本镜像均作为 Owner 的 previous 保留、可用。公共发布 Owner 未修改；公共辅助脚本已恢复为发布前的原始哈希，任务使用独立发布入口副本。

候选镜像在断网环境回归 **384 项通过**；main 合约及配置检查 **11 项通过**。Windows 预检遇到稀疏工作树缺少旧账本夹具和 TypeScript 的 CRLF 原始哈希差异，补齐夹具并按 Git 中 LF 字节验证后通过；产品代码无额外变更。见[候选回归](evidence/execution-critical-release-20261223/candidate-regression.txt)。

截至 **18:14:39**：三组件运行、重启次数均为 0，启动以来 ERROR/Traceback/CRITICAL 计数均为 0；executor/delivery 心跳年龄约 **5.6/9.6秒**，无积压旧 ENTRY、无逾期 EXIT。LIVE 连接为 CONNECTED，持仓仍为 **4 个**，退出监测为 **OK**，未结策略订单为 **0**。未修改历史 PAPER 恢复记录。

上线观察窗口没有新的 execution/attempt 自然样本，因此**尚不能确认生产 P1/P0 已达到毫秒级目标**。原模拟中位数 50ms 预算未满足、压力长尾及自然单验收缺口继续保留，详见[开发与性能验收](execution-critical-path-development-acceptance-20261223.md)，不以版本/健康检查替代延时验收。

完整公共回执：[版本与回滚](evidence/execution-critical-release-20261223/release-receipt.json)、[源码及启动校验](evidence/execution-critical-release-20261223/post-deploy-first.json)、[最终健康](evidence/execution-critical-release-20261223/post-deploy-final.json)、[自然样本](evidence/execution-critical-release-20261223/post-deploy-natural-samples.json)。私有 Compose/环境回滚文件保留在服务器发布目录，不进入 Git。
