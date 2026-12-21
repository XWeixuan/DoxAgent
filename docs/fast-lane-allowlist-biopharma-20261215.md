# Fast Lane 生产 ticker 白名单扩展

北京时间 2026-12-15。用户授权将 ANNX、ORKA、MNOV、BIOA 加入生产 Fast Lane ticker 白名单。

## 配置结果

`DOXAGENT_FAST_LANE_TICKERS` 从 8 个扩展为 12 个：

```text
CGEM,GPCR,PRAX,RGNX,XENE,ABSI,IVA,KOD,ANNX,ORKA,MNOV,BIOA
```

原有 8 个全部保留。`enabled=true`、`shadow_only=false` 与原有四来源名单保持不变：`corporate_ir_press_releases,sec_edgar,synoptic_prnewswire,ibkr_broadtape_press`。

## 实施与验证

通过生产 canonical Release Owner，仅修改 Scheduler override 中的上述环境字段，使用原 `stop_if_idle` 合作退出机制切换。继续使用当前运行镜像 `sha256:3eb420ee464b862a18d349d75d11b8ffd5ecf8fa8fb4db7a833fe67ce53eaa05`，无镜像构建、代码部署或历史 Case 重放。

- 生产实际 Settings 构造 `FastLaneConfig`，确认包含全部新增 ticker。
- 新增四 ticker × 原四来源的 REALTIME/LIGHTWEIGHT 准入全部通过；FULL 和 CLOSED 不准入的断言通过。
- 容器环境前后差异恰为 `DOXAGENT_FAST_LANE_TICKERS` 一项；四来源、正式输出开关及其他环境保持一致。
- Owner state、Compose 当前 override、运行镜像与加载白名单相符。
- Scheduler running、RestartCount=0；镜像和内存/swap 设置未变。其他容器 ID、镜像及资源设置逐项一致。
- 白名单只影响随后创建、满足原准入条件的新 Case。未生成测试 Case、未调用付费模型、未制造订单。交易配置（包括各 ticker 的对冲开关）不属于本次改动。

生产私有备份、发布日志和回执目录：`/var/lib/doxagent/releases/fast-lane-allowlist-20261215/`。含修改前 Owner/Compose 文件、manifest、`before-containers.json`、`verification.json`；环境和凭据仅留在服务器私有文件，不复制到本报告。

本地专项操作留痕：`.tmp/fast_lane_allowlist_20261215/apply.py`。根目录 changelog 已追加变更。脚本为本次一次性操作留痕，重复运行前须核对既有回执。

一次诊断输出误包含 Owner 私有环境字段，后续已收窄为白名单、镜像和校验状态；报告及新增仓库文件未包含凭据。
