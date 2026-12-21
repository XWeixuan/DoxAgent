# 新加坡远程桌面延迟修复（2026-12-21）

最终首选路线复用服务器已有的认证 HTTPS/WebSocket 桌面入口，经新加坡高级 3
代理传输，保留原快捷方式和本机 14389 端点。12 次 WebSocket Ping/Pong 往返
中位数 106.19 ms，RDP 握手正常；用户对实际新窗口确认“明显改善，已能正常操作”。
这不是屏幕端到端计时或长期稳定性测试。

第一轮仅移除 Ncat/SOCKS 的额外本地开销，SSH 回声中位数从 368.92 ms 降至
241.83 ms；用户明确反馈仍普遍慢半拍，因此没有将该轮网络改善当作问题解决。

## 排查证据

- 初始未发现 mstsc 或 14389 桌面隧道。WLAN 网关 8 次 ping 为 1–3 ms、无丢包；
  服务器 8 次 ping 为 237–311 ms、无丢包。
- 原有桌面启动器优先使用 `doxagent-sg`，其 ProxyCommand 经 Ncat/SOCKS 7897
  后命中 Clash DIRECT。12 次预检中位数 378.50 ms；随后同机比较的 20 次为
  368.92 ms。仅以进程级 `ProxyCommand=none` 去掉该转发后，20 次为
  241.83 ms，范围 236.42–260.03 ms；首个含握手样本不计入往返统计。
- `DoxAgent-RDP` 实际选中的是新加坡高级 3，但候选列表混入其他地区和流量标签。
  全局扩展脚本确实存在香港、日本优先项，与用户的新加坡限制冲突。
- 本地订阅元数据的 upload + download 为 865932439523 bytes，total 为
  865920352256 bytes，显示已超额度；实验 1、高级 1/2/3、标准 1/2 共 6 个
  新加坡节点均无法在 5 秒内取得 SSH banner。补测剩余标准 3–8 同样超时，
  共 12 个节点。重要纠正：同一代理访问 HTTPS 返回 204，已有桌面 HTTPS 入口
  正常；因此不能根据过额标签认定整个订阅停用，目标 22 端口路径的问题更符合
  当前证据。提供方元数据查询返回错误，未获得实时额度核实。
- 远端身份 `ubuntu@VM-0-15-ubuntu` 已确认。xrdp 和 xrdp-sesman 均 active；
  可用内存约 11.6 GiB，5 次 vmstat 采样 CPU 空闲 41–45%、I/O wait 0–1%，
  未观察到持续换页。该窗口不支持将卡顿归因为服务器资源枯竭。

## 已实施

1. `deploy/start-sg-desktop.ps1` 与 `deploy/connect-sg-desktop.ps1` 的首选连接
   加上进程级 `-o ProxyCommand=none`，继续复用原主机、密钥和主机指纹检查。
   失败才尝试专用新加坡代理，并修正原先颠倒的 fallback 提示。
2. 本机 Clash `profiles/Script.js` 仅允许新加坡候选，无候选时使用 DIRECT。
   运行配置仅修改同一桌面组的候选列表；主 Proxies 仍是新加坡高级 3。
   使用核心配置校验及官方支持的 payload 重载接口，重载前 51 条连接全部保留。
   API 说明：[mihomo 官方文档](https://wiki.metacubex.one/api/)。
3. 实际运行桌面启动器，创建原生 SSH 进程和 `127.0.0.1:14389` 监听；原生 SSH
   连接源端口 34539 的 Clash 记录确认目标 22、AND 精确规则、链路 DIRECT。
   X.224 返回有效 19 字节 Connection Confirm，mstsc 连接窗口已打开。
   此轮未确认登录后的屏幕和输入体验，随后用户反馈仍有明显延迟。
4. 发现服务器既有 `doxagent-surface-rdp.service`，通过受认证 Nginx HTTPS 入口
   将 WebSocket 二进制流转给回环 3389。未修改远端配置、认证或服务。复用
   既有 Bearer，使用当前用户的 Windows DPAPI 加密保存在本机
   `~/.doxagent-desktop/bridge.json`；ACL 仅当前用户、SYSTEM、Administrators。
   不在源码、日志或命令行持久化明文 Bearer。
5. 新增 `deploy/desktop-websocket-bridge.py`，使用已有 websocket-client/pywin32
   库，TLS 默认验证、带认证握手、仅回环监听、TCP_NODELAY、二进制双向转发。
   两个启动器均优先该入口，之后保留原生 SSH 和专用代理 SSH 回退。
   Store Python 对 AppData 的文件重定向导致首次配置探测不一致，已将用户配置
   移到 USERPROFILE 下并实测 Windows PowerShell 可见。
6. 12 次 WebSocket Ping/Pong 中位数 106.19 ms，范围 105.05–115.18 ms；
   已建立 WebSocket 的 X.224 约 110.10 ms。本地桥连续两次新连接握手成功，
   第二次含新的代理/TLS/WebSocket 建连。实际 14389 监听归属 Python bridge，
   活跃连接确认经过 `DoxAgent-RDP -> 新加坡高级 3`，用户实际操作验收通过。

PowerShell 两个脚本语法检查、Python 编译检查、JavaScript 语法检查、mihomo 配置检查通过。
新加坡筛选和无候选 DIRECT 回退检查通过。未修改服务器服务、资源限额或业务部署。

## 证据与回滚

原始配置和脚本备份位于工作区外：
`C:/Users/WEIXUANXIE/Desktop/DoxAgent-local-backups/rdp-latency-20261221/`。
其中代理配置包含原有敏感字段，留在本机，不提交到仓库。

脱敏实测记录位于 `artifacts/audits/rdp-latency-20261221/`：
`route-comparison.json`、`direct-comparison.json`、`config-receipt.json`、
`rdp-handshake.json`。`probe_routes.py` 的对比入口会临时切换桌面组后恢复，
应只在没有活跃桌面隧道时使用。

最终阶段另见 `remaining-sg-routes.json`、`websocket-probe.json`、
`local-websocket-handshake.json`、`active-websocket-route.json`。

如只需停用 HTTPS 首选入口，关闭本次桌面连接，重命名本机
`~/.doxagent-desktop/bridge.json`，再次启动即使用原生 SSH 回退。
如需完全回滚，关闭本次桌面连接，将备份的两个启动脚本恢复至 deploy，将备份的
Script.js 和 clash-verge.yaml 恢复至 Clash 对应位置，然后用 Clash 自身重载
配置并重新打开桌面连接。恢复旧 Script.js 会恢复非新加坡候选，仅在明确接受
该行为时进行；通常只回滚两个启动脚本即可。
