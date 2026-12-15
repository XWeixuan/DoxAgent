# W1 恢复 Luna 首选

2026-12-15，用户授权将 W1 三轮首选与 fallback 对调，发布生产并同步 origin/main。

## 变更

生产 API/Scheduler 将 `DOXAGENT_PERSISTENT_RUNTIME_V2_W1_HAIKU_PRIMARY` 从 `true` 改为 `false`；仓库 `deploy/docker-compose.server.yml` 对这两个角色显式保留同一设置。继续使用现有 `openai_luna_all_high` profile 和已验收镜像，无需修改模型调用代码或构建镜像。

| 节点 | 首选 | 首选推理强度 / service_tier | fallback |
| --- | --- | --- | --- |
| W1R1 | gpt-6-luna / OpenAI Platform | high / default | anthropic/claude-haiku-5.5 / OpenRouter / google-vertex/global / high |
| W1R2 | gpt-6-luna / OpenAI Platform | high / fast | anthropic/claude-haiku-5.5 / OpenRouter / google-vertex/global / high |
| W1R3 | gpt-6-luna / OpenAI Platform | medium / default | anthropic/claude-haiku-5.5 / OpenRouter / google-vertex/global / high |

完整交换原主备配置，包括缓存、超时及传输契约。W2、W4、W3、Fast Lane 名单、资源限额和其他环境字段保持原值；既有 Case 保留冻结配置，不重放历史模型请求。

## 验证与发布

本地独立 worktree 运行现有 `test_w1_haiku_primary.py`、`test_openai_luna_recall.py`、`test_openai_luna_r3.py`、`test_openai_luna_rounds.py`：85 passed、2 skipped。覆盖主备交换、OpenAI 请求参数、失败回退和原父上下文/缓存契约。首次测试因隔离 worktree 缺少 src 导入路径收集失败；显式设置 PYTHONPATH 后完成上述结果。

发布使用 canonical Release Owner，仅切换 API/Scheduler 的一个环境字段；Scheduler 通过原 `stop_if_idle` 合作退出。一次性操作脚本保留在专项 worktree `.tmp/w1_luna_primary_20261215/release.py`。

前两次切换因验收脚本对 Docker inspect 原始结构做逐字段比较而触发自动回滚：第一次是未设置 DNS 的 `[]` / `null` 等价表示，第二次是两个完全相同的挂载项顺序变化。均已核实没有实际配置差异，两轮回滚后恢复原模型 bundle。随后仅对这两种等价表示归一化；其他 HostConfig、环境、镜像、未选角色和 bundle 内容仍严格比较。首两轮私有备份与回滚回执分别保留在 `/var/lib/doxagent/releases/w1-luna-primary-20261215/` 和同级 `w1-luna-primary-20261215-retry1/`；最终发布使用 `w1-luna-primary-20261215-retry2/`，不覆盖此前留痕。

## 生产验收

2026-12-15 21:18:05（北京时间）最终发布验收通过，配置发布提交为 `7c4a3d463feafe51d9a5dafe61b85e539d92d0d7`。活动 bundle 从 `b065602063a6b5ef2315e3714087a52d358742350945c90b8270f83716018bd7` 变为 `e8587bd416a0b7f88492d7bfdd4ee85d7ce9748365be7ec2f3c034dc14cce7ae`。

- 实际活动 models 与旧 models 比较，恰好只有 W1R1/R2/R3 的完整主备配置交换。非模型 bundle 内容摘要不变，W4 配置不变。
- 两角色容器环境差异恰为一个开关，运行镜像保持原值。规范化上述等价表示后 HostConfig 完全相同；未选角色容器 ID、镜像和 HostConfig 均不变。
- Owner state、当前 Compose 与运行配置一致。API 健康，API/Scheduler running，RestartCount 均为 0。
- 21:24 自然流量抽查两个绑定新 bundle 的 Case：`case_3685135af9d143dc99617e8ef50b72ae`、`case_73e90d2be84848968cfe04d09400a03a`。两者 W1R1/R2 都在 attempt 1 直接调用 OpenAI，返回 `gpt-6-luna`、R1 default / R2 fast，均成功；不再先请求 Haiku。W4 样本仍为 Luna xhigh/fast。未人工制造 Case、重放历史请求或发起付费验收调用。
- 本次自然样本未走 W1R3；其 Luna medium/default 首选及 Haiku high 备用由活动 bundle 与离线回归确认。Haiku 备用的实时余额可用性未重新测试。

脱敏证据：[生产发布核验](evidence/w1-luna-primary-20261215/production-verification.json)、[自然调用样本](evidence/w1-luna-primary-20261215/natural-cases.json)。完整敏感环境与回滚数据只保留在服务器私有目录。
