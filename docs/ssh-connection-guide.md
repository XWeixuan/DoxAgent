# DoxAgent 云服务器 SSH 连接指南

本文记录 Windows 工作站连接 DoxAgent 云服务器的固定入口。所有连接均通过
Clash Verge 的本地 SOCKS5/mixed 端口转发；文档不保存服务器密码、私钥内容或
其他凭据。

## 前置条件

- Clash Verge/mihomo 正在运行，并监听 `127.0.0.1:7897`。
- Ncat 位于 `C:/Program Files (x86)/Nmap/ncat.exe`。
- OpenSSH 配置位于 `C:/Users/WEIXUANXIE/.ssh/config`。
- 私钥只保存在本机 `.ssh` 目录，不提交到仓库。

## 已配置的服务器

| SSH alias | 地区 | 目标 | 用户 | 本地私钥 | 已验证能力 |
| --- | --- | --- | --- | --- | --- |
| `doxagent-hk` | 香港 | `43.135.22.202:22` | `root` | `~/.ssh/id_ed25519_doxagent_hk` | 密钥 SSH；既有 DoxAgent/DoxAtlas 部署 |
| `doxagent-sg` | 新加坡 | `43.163.67.97:22` | `ubuntu` | `~/.ssh/id_ed25519_doxagent_sg` | 密钥 SSH；免密码 `sudo` |

新加坡服务器于 2026-09-10 验证时的主机名是 `VM-0-15-ubuntu`，SSH 主机密钥
指纹是：

```text
SHA256:WM49QSeLUspJjbehtg268fCs/1qeUsswljsmbJkUkSM
```

如果服务器重装或主机指纹发生变化，必须先通过腾讯云控制台核对新指纹，不能
直接删除 `known_hosts` 记录并跳过校验。

## 日常连接

```powershell
ssh doxagent-sg
```

执行单条远端命令：

```powershell
ssh doxagent-sg 'whoami && hostname && uname -srmo'
```

以管理员权限执行命令：

```powershell
ssh doxagent-sg 'sudo systemctl status ssh --no-pager'
```

复制文件：

```powershell
scp <local-file> doxagent-sg:/home/ubuntu/
scp doxagent-sg:/home/ubuntu/<remote-file> .
```

新加坡服务器目前只确认了连接、身份和 `sudo` 能力。执行部署操作前，应先检查
实际目录、磁盘、服务和工作树状态；不要套用香港服务器的 `/root/doxagent` 路径
或 Compose 服务名。

## SSH 配置结构

新加坡别名的有效配置如下：

```sshconfig
Host doxagent-sg
    HostName 43.163.67.97
    User ubuntu
    Port 22

    IdentityFile ~/.ssh/id_ed25519_doxagent_sg
    ProxyCommand "C:/Program Files (x86)/Nmap/ncat.exe" --proxy-type socks5 --proxy 127.0.0.1:7897 %h %p
    ServerAliveInterval 30
    ServerAliveCountMax 3
    TCPKeepAlive yes
    PubkeyAuthentication yes
    PasswordAuthentication yes
    StrictHostKeyChecking accept-new
```

`PasswordAuthentication yes` 只允许 SSH 客户端在密钥不可用时回退，不代表密码
被写入配置。日常自动化应使用密钥，并用下面的命令确认没有发生密码回退：

```powershell
ssh -o BatchMode=yes -o PasswordAuthentication=no doxagent-sg `
  'printf "SSH_KEY_OK\n"; whoami; hostname; sudo -n true && printf "SUDO_OK\n"'
```

预期输出包含：

```text
SSH_KEY_OK
ubuntu
VM-0-15-ubuntu
SUDO_OK
```

## 代理与连接排查

### 新加坡节点下的 SSH 路由

2026-09-29 实测当前订阅中的多个新加坡节点到腾讯云 `43.163.67.97:22`
均无法收到 SSH banner。当前 Clash Verge 配置在规则模式下，为这一个目标地址和
端口添加了前置规则：

```text
AND,((IP-CIDR,43.163.67.97/32),(DST-PORT,22)),DIRECT
```

因此 SSH 仍通过本机 `127.0.0.1:7897` 进入 Clash，但由 Clash 对该目标直连；
其他端口及其他目标仍按原有规则和所选节点处理。2026-10-14 因更换订阅后原
订阅规则扩展丢失，已将该规则迁入 Clash Verge 全局扩展脚本：
`C:/Users/WEIXUANXIE/AppData/Roaming/io.github.clash-verge-rev.clash-verge-rev/profiles/Script.js`。
脚本在生成各订阅配置时前置规则并去重，运行时配置也已加载。规则模式下，切换
`Proxies` 节点无需修改 SSH 别名；全局模式会跳过规则，应保持规则模式使用。

这条规则只解决当前工作站到新加坡服务器的 SSH 连接；它不会改变代理服务商
的新加坡节点对 TCP 22 的支持情况。2026-09-29 已在“新加坡高级 3”“新加坡高级 1”
和“新加坡标准 1”三个节点选择下完成密钥登录验证，并在 Clash 活动连接中确认
`43.163.67.97:22` 命中 `AND` 规则且链路为 `DIRECT`。

先查看别名展开后的有效配置：

```powershell
ssh -G doxagent-sg | Select-String `
  -Pattern '^(hostname|user|port|identityfile|proxycommand|stricthostkeychecking) '
```

再查看详细握手过程：

```powershell
ssh -vv -o BatchMode=yes doxagent-sg true
```

日志中应出现执行 Ncat `ProxyCommand` 和使用 `publickey` 认证。如果出现
`Connection timed out during banner exchange`，先确认 Clash 的 `7897` 监听和
当前代理节点，再判断服务器 SSH 服务；已知某些 Clash 节点可能只对特定目标路径
失败。

如果代理正常但主机指纹异常，应停止连接并在腾讯云控制台核验。不要使用
`StrictHostKeyChecking=no` 作为长期解决方案。

## 远程桌面专用代理（2026-10-19）

Windows 远程桌面连接本机 `127.0.0.1:14389`，由 SSH 转发到新加坡服务器回环
地址的 `3389` 端口。原隧道复用 `doxagent-sg`，因此也命中上述 `DIRECT` 规则。

现在两个桌面启动脚本使用独立别名 `doxagent-sg-rdp`，连接路径是：

```text
mstsc -> 127.0.0.1:14389 -> SSH doxagent-sg-rdp
      -> Clash 127.0.0.1:17897 -> DoxAgent-RDP 代理组
      -> 43.163.67.97:22 -> 服务器 127.0.0.1:3389
```

Clash 全局 `profiles/Script.js` 创建回环专用入口和 `DoxAgent-RDP` 选择组；
该入口直接使用代理组，普通 `doxagent-sg` 的直连规则不会覆盖它。
桌面代理组只允许选择新加坡节点，不能主动切换到其他地区；新节点必须能够连接服务器 TCP 22。

2026-10-30：新加坡高级 2、3 的桌面 SSH 握手均超时，普通 `doxagent-sg` 正常，
远端 xrdp 与 xrdp-sesman 均 active。订阅显示 `150.01 GB | 150 GB`，疑似额度耗尽。
两个启动脚本现在优先尝试专用代理，建立隧道失败则回退 `doxagent-sg`，通过现有
Clash DIRECT 规则连接同一新加坡服务器。不会自动选择其他地区节点。

继续使用 `deploy/start-sg-desktop.ps1` 或 `deploy/connect-sg-desktop.ps1` 打开桌面。
已有的旧隧道需要重建才能使用新别名；仅切换规则不会迁移已经建立的 TCP 连接。

本次 12 次已建立 SSH 回声测试，直连中位数约 186 ms、代理约 175 ms；这只是
短时间往返测试，不代表持续带宽或桌面操作延迟。同期服务器为 4 核，负载约 20，
连续采样 CPU 空闲为 0%，桌面卡顿还需要结合服务器繁忙情况判断。

## 桌面延迟修复（2026-12-21）

桌面启动器现在优先通过新加坡专用代理访问服务器已有的带认证 HTTPS/WebSocket
桌面入口，使用 `deploy/desktop-websocket-bridge.py` 在回环 14389 转发 RDP。
配置在本机 `~/.doxagent-desktop/bridge.json`，Bearer 使用当前 Windows 用户
DPAPI 加密，未写入仓库或命令行。服务端既有入口、认证、TLS 校验均保留。

HTTPS 入口不可用时，启动器依次尝试原生 SSH
`ssh -o ProxyCommand=none ... doxagent-sg` 和 `doxagent-sg-rdp` 专用代理。
普通 SSH 别名与其他应用的代理选择保持原样。

原来的直连经过 Ncat、本地 SOCKS 和 Clash DIRECT，20 次已建立 SSH 回声中位数
为 368.92 ms；原生 SSH 为 241.83 ms，减少约 34.5%。这是交互网络往返实测，
不等于屏幕渲染或用户感知延迟。用户测试原生 SSH 后仍反馈普遍慢半拍，因此继续
使用已有 HTTPS 入口，12 次 WebSocket Ping/Pong 中位数 106.19 ms，RDP/X.224
通过。实际新窗口确认流量经过新加坡高级 3 / DoxAgent-RDP；用户随后确认
“明显改善，已能正常操作”。SSH 回声与 WebSocket Ping 是不同传输的往返样本，
不能把它们直接当作屏幕操作延迟。

Clash 全局扩展和运行中的 `DoxAgent-RDP` 组均已限制为新加坡节点；无新加坡
节点时只回退 DIRECT，不选其他地区。12 个新加坡节点均在 5 秒 SSH banner
测试中超时，但同一代理访问 HTTPS 返回 204，既有桌面 HTTPS 入口也可用。
本地订阅显示超额度不能据此判定整个代理停用；当前证据支持目标 TCP/22 路径
有问题，具体提供方限制尚未核实。本次不购买、更换订阅或切换地区。

证据与回滚说明见 `docs/rdp-latency-repair-20261221.md`。

## 安全边界

- 不在仓库、文档、命令历史或聊天总结中保存服务器密码及私钥内容。
- 密钥登录已经可用，服务器密码应在泄露或共享后及时轮换。
- 禁用服务端密码登录、修改防火墙或调整 SSH 端口属于独立加固操作，实施前需确认
  控制台救援路径和现有密钥登录均可用。
- 任何远端写操作前先用 `whoami`、`hostname` 和工作目录检查确认目标，避免误操作
  香港与新加坡服务器。
