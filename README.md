# portfwd

基于 iptables NAT 的端口转发脚本，把中转机（NAT）上的端口转发到落地机，支持 TCP/UDP、幂等执行与开机持久化。

> **适用范围**：本项目只负责中转机（线路机）侧的端口转发。落地机需提前部署并运行节点服务，
> 不涉及节点搭建、协议配置与落地机运维。

## 特性

- **幂等**：写入前经 `iptables -C` 校验，重复执行不产生重复规则
- **可回收**：规则携带 `portfwd:` 标记，重放前清除历史规则，切换落地机无残留
- **自动放行 FORWARD**：同时写入转发放行规则，ufw 默认 `routed: deny` 时也能正常转发
- **线路预检**：配置前统计延迟与丢包，按阈值输出可用性结论
- **持久化**：systemd 服务或 OpenRC 钩子，重启自动恢复
- **IPv4 域名目标**：配置保留裸域名，新增、重放与开机时解析；整批预检失败保留旧转发规则
- **多发行版**：Alpine、Debian、Ubuntu 及同类系统
- **精简系统适配**：自动补齐依赖、加载内核模块、回退 iptables 后端
- **纯 POSIX sh**：兼容 dash 与 busybox ash，不依赖 bash 扩展

## 环境要求

- Linux 主机，root 权限（脚本在非 root 时会自动用 `sudo` 或 `su` 提权）
- Alpine（OpenRC）、Debian 12+、Ubuntu 22.04+（systemd）
- 无需预装依赖：iptables、ping、基础命令缺失时按 `apk` / `apt` / `dnf` / `yum` / `microdnf` / `opkg` 自动安装
- 内核需支持 nat 表；容器另需 `NET_ADMIN` / `NET_RAW` 能力
- 使用域名另需 `timeout` 与 `getent` 或 `nslookup`（常见系统由 coreutils/libc 或 BusyBox 提供）。缺失时明确报错，不删除旧规则；纯 IPv4 不依赖这些解析工具。

## 快速开始

同一组命令适用于 Alpine、Debian、Ubuntu 及同类系统：

```sh
(command -v curl >/dev/null 2>&1 && curl -fsSL -o /tmp/portfwd.sh https://raw.githubusercontent.com/louwailou777/alpine-portfwd/main/portfwd.sh) ||
  wget -qO /tmp/portfwd.sh https://raw.githubusercontent.com/louwailou777/alpine-portfwd/main/portfwd.sh
head -n 1 /tmp/portfwd.sh
sh /tmp/portfwd.sh
```

- 无需 `sudo` 前缀：脚本检测到非 root 时会自行提权（优先 `sudo`，没有则用 `su`）
- 无需预装 iptables、ping 等依赖：脚本按系统包管理器自动安装
- `head -n 1` 应输出 `#!/bin/sh`

完成配置并成功安装后，命令名为 **`portfwd`**，安装位置是
`/usr/local/sbin/portfwd`，不会自动生成 `portfwd.sh` 命令。若当前 PATH 不含
`/usr/local/sbin`，请使用绝对路径。容器、安装自启失败或只有下载文件时，
可继续使用 `sh /tmp/portfwd.sh <命令> [参数]`；卸载无需先运行配置向导。

网络无法访问 `raw.githubusercontent.com` 时，在原始地址前拼接镜像前缀：

```sh
(command -v curl >/dev/null 2>&1 && curl -fsSL -o /tmp/portfwd.sh https://ghproxy.net/https://raw.githubusercontent.com/louwailou777/alpine-portfwd/main/portfwd.sh) ||
  wget -qO /tmp/portfwd.sh https://ghproxy.net/https://raw.githubusercontent.com/louwailou777/alpine-portfwd/main/portfwd.sh
```

可用前缀：`https://ghproxy.net/`、`https://gh-proxy.com/`。

执行后进入配置流程：

1. 落地机 IP 与端口
2. 线路质量检测（ping ×10）与继续确认
3. 环境与依赖检查
4. 本机 NAT 端口（默认随机 5 位，回车即用）
5. 确认写入并持久化

## 客户端配置

| 项目 | 修改为 |
| --- | --- |
| 地址（URL / Host） | 中转机公网 IP 或域名 |
| 端口（Port） | 中转机的外部映射端口 |

其余参数（协议、UUID、密码、路径、TLS）保持不变。
端口填外部映射端口，而非脚本生成的本机 NAT 端口：外部 `443` 映射到本机 `49372` 时，客户端填 `443`。

## 命令

| 命令 | 说明 |
| --- | --- |
| `portfwd` | 交互式配置 |
| `portfwd probe <IP>` | 仅检测线路质量，不写入规则 |
| `portfwd list` | 查看映射、公网 IP 与当前 NAT 规则 |
| `portfwd test` | 校验规则完整性、ping 与 TCP 连通性 |
| `portfwd rm <端口>` | 删除指定映射 |
| `portfwd apply` | 按配置文件全量重放规则 |
| `portfwd open-port <端口>` | 放行本机 INPUT 端口 |
| `portfwd uninstall` | 确认后清理本项目规则、配置与开机项 |
| `portfwd uninstall -y` / `portfwd remove --yes` | 无人值守卸载 |
| `portfwd help` | 显示帮助 |

## 参数

| 参数 | 说明 |
| --- | --- |
| `-l, --local-port` | 本机 NAT 端口 |
| `-r, --remote-ip` | 落地机 IPv4 或裸域名（保留原参数名以兼容旧命令） |
| `-p, --remote-port` | 落地机端口（无默认值，无人值守时必须指定） |
| `-y, --yes` | 跳过确认 |
| `-q, --quiet` | 静默模式 |
| `--no-probe` | 跳过线路质量检测 |
| `--probe-count N` | ping 次数，默认 10 |

无人值守示例：

```sh
portfwd -y -l 10888 -r 1.2.3.4 -p 8443
portfwd 10888 1.2.3.4 8443
portfwd 10888 1.2.3.4 8443 10889 1.2.3.4 8080
portfwd -y --no-probe -l 10888 -r edge.example.com -p 443
```

## 域名目标（基础版，v1.3.0）

- 填写 `edge.example.com` 这样的**裸域名**，端口单独填写。不接受 `https://...`、路径、`域名:端口`、IPv6 或仅有 AAAA 记录的目标；国际化域名请先转为 ASCII/Punycode。
- `/etc/portfwd.conf` 保留原域名，不替换成固定 IP。每次新增/覆盖映射、`portfwd apply` 和 `portfwd boot`，都会重新解析当前 IPv4；多个 A 记录取解析器返回的第一个合法 IPv4，不做轮询或负载均衡。
- **先校验并解析整批配置，再删除旧转发规则**；同一轮所有规则及写后校验复用同一份 IPv4 快照，同名目标本轮只解析一次。DNS 失败、超时、无 IPv4 或配置格式错误时非零退出，并保留当前转发规则；新增/覆盖预检失败也不保存坏配置。
- 每次解析器调用最多等待 5 秒，终止宽限 1 秒。依次尝试 `getent ahostsv4`、`getent hosts`、`nslookup` 中可用的方式；不把 DNS 服务器地址误当作目标 IP。
- **不自动追踪 DDNS**，不安装定时任务。运行中 DNS 地址变化后，执行 `portfwd apply` 或重启时更新规则；`portfwd test` 检查已安装的数值目标，不因 DNS 改变而把尚未更新的旧规则误判为缺失。已有连接可能继续使用 conntrack 中的旧目标，不强制断开连接。
- systemd 自启依赖 `network-online.target`；请确保系统相应的网络就绪等待服务及 DNS 配置正确。OpenRC 的网络和 DNS 也应先就绪；开机解析失败时修复网络后手动 `portfwd apply`。本功能不新增后台重试服务。

**仓库更新不会自动升级已安装脚本，`portfwd apply` 也不会下载新版本。** 已安装用户需要先更新 `/usr/local/sbin/portfwd`，再按新版本重放。本文示例中的 `edge.example.com` 需替换为自己的真实落地域名。

## 配置与持久化

映射保存在 `/etc/portfwd.conf`，每行一条，格式为 `<本地端口> <落地IPv4或域名> <落地端口>`：

```
# 本地端口  落地IPv4或域名  落地端口
10888 1.2.3.4 8443
10889 edge.example.com 443
```

修改后执行 `portfwd apply` 生效。`portfwd open-port` 放行的端口记录在 `/etc/portfwd.open`，
开机时一并重放。

开机自启按 init 系统分别处理：

**systemd（Debian / Ubuntu）**

- 安装 `/etc/systemd/system/portfwd.service` 并 `systemctl enable portfwd.service`
- 服务执行 `/usr/local/sbin/portfwd boot`，
  按 `/etc/portfwd.conf` 与 `/etc/portfwd.open` 重放规则
- 手动重放：`systemctl reload portfwd.service` 或 `portfwd apply`

**OpenRC（Alpine）**

- 规则快照保存至 `/etc/iptables/rules-save`，`rc-update add iptables default` 开机恢复
- `/etc/local.d/portfwd.start` 重放配置，保证 `ip_forward` 与映射一致

脚本的 `boot` / `apply` 按配置重放，不直接载入整份 iptables 快照。
OpenRC iptables 服务和 netfilter-persistent 则是独立的共享持久化机制，
其恢复动作可能载入全局快照；需同时考虑 ufw、docker、fail2ban 等工具。

> `ufw reload` / `ufw enable` 会重建整张 iptables 表，本项目的规则会被清掉，
> 之后执行一次 `portfwd apply` 即可恢复。

## 线路质量判定

| 等级 | 条件 |
| --- | --- |
| 优秀 | 平均延迟 < 60 ms，丢包 ≤ 2% |
| 良好 | 平均延迟 < 120 ms，丢包 ≤ 2% |
| 一般 | 平均延迟 < 200 ms，或丢包 ≤ 10% |
| 偏高 | 平均延迟 ≥ 200 ms，或丢包 > 10% |
| 严重 | 丢包 ≥ 50% |

阈值定义在脚本首部常量 `P_GOOD_MS`、`P_OK_MS`、`P_BAD_MS`、`P_LOSS_OK`、`P_LOSS_BAD`。
等级为「一般」及以下时，确认提示的默认选项为不继续。

## 工作原理

```
客户端 → 中转机:外网端口 --DNAT--> 落地机:服务端口
              ↑                        |
              └────── MASQUERADE ──────┘
```

对应规则（TCP，UDP 同理）：

```sh
iptables -t nat -A PREROUTING  -p tcp --dport <本机端口> -j DNAT --to-destination <落地IP>:<落地端口>
iptables -t nat -A POSTROUTING -p tcp -d <落地IP> --dport <落地端口> -j MASQUERADE
sysctl -w net.ipv4.ip_forward=1
```

## 故障排查

| 现象 | 排查方向 |
| --- | --- |
| 执行后无任何输出 | 文件未下载完整，`ls -l /tmp/portfwd.sh` 确认大小后重新下载 |
| 规则写入失败 | `iptables -t nat -L -n` 是否可用；容器需 `NET_ADMIN` |
| DNAT 计数在涨但 MASQUERADE 为 0 | 包被 `FORWARD` 链拦下（ufw 默认 `routed: deny`）。确认 `iptables -S FORWARD \| grep portfwd` 有规则；修改 ufw 后需重新 `portfwd apply` |
| 客户端连不上 | `portfwd test`；确认路由或安全组已映射到本机 NAT 端口 |
| 落地机端口不通 | 落地机服务是否监听、防火墙是否放行 |
| 能 ping 通但转发失败 | `net.ipv4.ip_forward` 是否为 1；转发流量是否被 `FORWARD` 链丢弃 |
| ping 100% 丢包 | 落地机可能屏蔽 ICMP，不代表 TCP 不通 |
| Ubuntu/Debian 上端口放行无效 | 启用 ufw 时用 `ufw allow <端口>/tcp` 与 `/udp`，ufw 会覆盖手工 INPUT 规则 |
| 重启后规则消失 | `systemctl status portfwd.service`；确认 `/etc/portfwd.conf` 存在 |
| 容器内运行 | 需 `--cap-add NET_ADMIN --cap-add NET_RAW`，容器无 init，不启用开机自启 |
| Alpine diskless 模式 | 执行 `lbu commit` 保存 `/etc` 与 `/usr/local` 变更 |
| raw 地址无法访问 | 使用「快速开始」中的镜像前缀 |

## 卸载

已安装用户，手动确认：

```sh
portfwd uninstall
# PATH 找不到 portfwd 时：
/usr/local/sbin/portfwd uninstall
```

使用含本次修复的新脚本时，无人值守可任选一种：

```sh
/usr/local/sbin/portfwd uninstall -y
/usr/local/sbin/portfwd -y uninstall
/usr/local/sbin/portfwd remove --yes
```

只有 `/tmp` 下载文件、安装命令缺失，或需要用新版修复旧版卸载时：

```sh
# 按「快速开始」重新下载包含卸载修复的新版本到 /tmp/portfwd.sh。
# 无需先运行安装或配置向导，直接选择手动或无人值守卸载：
sh /tmp/portfwd.sh uninstall
sh /tmp/portfwd.sh uninstall -y
```

**旧版已安装脚本不会因重新打开终端或重新下载而自动升级。** 旧版的
`uninstall -y` 会忽略参数；依赖齐全且 nat 可用时，可用
`/usr/local/sbin/portfwd uninstall` 并输入 `y` 手动确认作为退路，但仍有旧版
错误处理限制。建议从本仓库包含本次修复的版本，使用「快速开始」的下载地址
重新获取 `/tmp/portfwd.sh`，直接执行上面的下载文件卸载命令。不要为了卸载
先运行不带参数的配置向导，也无需覆盖 `/usr/local/sbin` 下既有文件。

新版先校验参数并确认；拒绝、EOF、未知卸载参数均不会进行清理。确认后：

- 仅删除实际 comment 值以 `portfwd:` 开头的规则，保留无标记规则、
  `owner:portfwd:fake` 等他人注释和 ufw/docker 等无关规则。
- 清理本项目固定路径的 `/etc/portfwd.conf`、`/etc/portfwd.open`、
  `/etc/systemd/system/portfwd.service`、`/etc/local.d/portfwd.start`、
  `/etc/sysctl.d/99-portfwd.conf` 和 `/usr/local/sbin/portfwd`。这些是项目专用
  路径；若手工替换成了其他用途的同名文件，请先备份并审查。
- 不补装依赖，不加载模块、不创建探测链；不关闭共享 `ip_forward`，不卸载
  iptables 包，不禁用共享 OpenRC `local` / `iptables` 服务，不 flush 整表。
- 规则清理成功后，使用现有 `iptables-save` 更新 `/etc/iptables/rules-save`，
  并调用存在的 `/etc/init.d/iptables save` 和 `netfilter-persistent save`。
  不会调用安装自启的流程。直接快照使用同目录 `mktemp`，生成成功才重命名；
  生成失败保留旧快照。外部保存服务自身的行为由对应发行版脚本负责。

缺少 iptables、nat 表不可读或规则删除失败时，仍尝试清理本地文件与自启项，
不会保存尚有规则残留的运行状态，并以非零状态报告“残留/未完成”。保存或
本地清理失败也返回非零。此时旧持久化快照可能仍含本项目规则，重启可能恢复
残留；请处理诊断后，用保留的 `/tmp/portfwd.sh` 再次运行卸载。成功卸载后
也可从下载文件重复运行。

旧版在 comment 不可用或 boot 初始化顺序异常时可能产生无标记规则。仅凭
端口和目标无法可靠证明所有权，卸载不会猜测删除；请结合自己的备份人工审查。

## 备份、恢复与验证边界

卸载前若需保留配置，可在目标 Linux 主机以 root 手动执行：

```sh
mkdir -p "$HOME/portfwd-backup"
cp /etc/portfwd.conf "$HOME/portfwd-backup/portfwd.conf"
[ ! -f /etc/portfwd.open ] || cp /etc/portfwd.open "$HOME/portfwd-backup/portfwd.open"
iptables-save >"$HOME/portfwd-backup/iptables.rules"
```

完整规则快照用于人工对照，勿未经审查直接全表恢复，以免覆盖其他服务规则。
需要恢复本项目配置时，把备份的 `portfwd.conf` 和存在的 `portfwd.open` 复制回
`/etc`，用新下载脚本执行 `sh /tmp/portfwd.sh apply` 重建当前规则；需要重新
安装自启时，再按配置流程操作。卸载会保留共享持久化文件中的无关规则，
不把这些共享文件整体删除。

测试使用 Windows 上真实 Git Bash sh/dash 执行脚本副本，系统路径重定向到
仓库 fixture，所有防火墙、服务、提权和文件操作受 mock/路径守卫限制。
当前未在真实 Alpine/Debian、BusyBox ash、Linux 内核防火墙、iptables
legacy/nft 或真实 OpenRC/systemd 服务上验证；模拟测试不能替代这些集成验收。

## License

MIT
