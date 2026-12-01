# 三方源码及生产镜像基线收敛（2026-12-02）

本次仅整合既有开发成果，不调整交易、模型路由、维护架构或性能目标。集成基线origin/main 085c4d547，本地消息源分支08d58ba09；两者历史都由合并提交保留。原始手工文件、未提交业务代码、分支引用与生产镜像均在切换前保全。

## 保留的业务取舍

- 材料/SECZ源完整注册、IR materials/PDF及documents_body(capture=...)与本地消息源修复并存。
- 商务部按用户后续批准固定直连；UAMY保留现有绑定；Benzinga双查询/独立游标；Barron’s三频道固定分流HTTP优先。
- 保留额外相关性及初始化install/rollback防退役源复活/规则丢失；保留暂停状态和Google七域名共享策略。
- 保留Sol SEC/IR single、普通Luna dual、Operations default与SDK/Native0.172；补齐Worker行情关闭及两份提示词，保留READY收尾。
- 正常O2/精确历史引用及ALM成功结果拒收恢复保持。评测数据删除、旧救援分支和候选提示词不混入发布。

## 可重建方式

服务器使用正式scripts/ops/storage_release.py build --reuse-dependencies，构建backend/site/web。该选项只接受发布state记录、带dependencies标签且没有/app/src/doxagent的依赖镜像；拒绝当前应用镜像作为基底。完整源码/提示词来自固定commit的git archive，CDECR不变catalog复用依赖层，Native从已验证的0.172双bin/manifest输入复制并核对提交内补丁SHA。

source-release只对齐SDK/CLI精确版本及项目元数据，不重装其它依赖、不重新编译Native。最终镜像继承依赖层，重新一次性COPY完整应用，不继承历史应用Overlay。构建receipt保存source archive SHA、依赖digest、Native manifest和输出镜像。Web沿正式frontend/v2/Dockerfile构建。

部署沿既有release owner、锁及当前compose状态，保留角色环境、命令、挂载和私有凭据。Worker/Executor需空闲或订单安全窗口；未完成研究自然结束后切换。旧镜像保留回滚，资源清理延后。Chrome Supervisor、MCP Tunnel、代理等独立基础设施有效入口无差异，保持原容器。

## 验收和回执

针对性测试、Schema/typecheck/build及源码比对记录位于仓库外DoxAgent-sync-execution-20261202；生产私有备份与state在/var/lib/doxagent/releases/sync-baseline-20261202。部署后需再次核对三处Git HEAD、应用镜像来源/层前缀、运行src/prompts全树SHA、SDK/Native、健康与自然回执。此文件为可重建基线说明，实际测试和切换结果以最终执行回执为准。
