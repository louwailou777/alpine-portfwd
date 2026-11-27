# 卸载修复与审查记录

日期：2026-11-26。基线 HEAD：`307080a68cd3d796d421f6a85a3dcf126f0e2d2a`。
本次工作未 commit、push、创建 PR 或改动远程，也未修改全局 Git/权限/运行时配置。

## 已确认根因与完成的修改

行号对应本轮工作区，后续编辑可能移动。

| 位置 | 确认的问题与处理 |
| --- | --- |
| `portfwd.sh:573`、`:1473`；`README.md` | 安装名是 `/usr/local/sbin/portfwd`，原文档却要求 `portfwd.sh`。统一帮助及提示为 `portfwd`，给出绝对路径和 `sh /tmp/portfwd.sh` 退路；未添加会覆盖用户文件的兼容别名。 |
| `portfwd.sh:1435`、`:1563` | main 原先没有转发卸载参数，卸载函数也不解析参数。现在 shift 后转发，支持 `uninstall -y`、`remove --yes`，拒绝未知参数。 |
| `portfwd.sh:115` | 全局 `-y` 在 sudo 前被消费。现在显式以参数重新传递，未使用 eval。 |
| `portfwd.sh:1444` | 原先确认前会安装依赖、加载模块、创建 probe 链。现在参数校验及确认先行，卸载路径不调用 ensure_iptables/probe_comment。拒绝和 EOF 不进行修改。 |
| `portfwd.sh:1351` | 原清理管道掩盖读链和删除失败。卸载使用独立逐链处理，检查返回值、继续其他链及本地清理，汇总非零状态并提示残留；未改 apply_all/del_tagged。 |
| `portfwd.sh:1301` | 整行包含 portfwd: 不代表所有权。新增无 eval 的参数边界解析，仅接受真实 --comment 值以 portfwd: 开头，支持有/无引号，忽略他人引号内部的 --comment。 |
| `portfwd.sh:1396` | 原卸载没有刷新安装时涉及的 OpenRC/netfilter 持久化。专用保存函数在规则清理成功后调用现有保存后端，不调用 persist()，不重新安装脚本、自启或禁用共享服务。 |
| `portfwd.sh:1403` | 直接重定向会在 producer 失败时截断旧快照。现在同目录 mktemp，iptables-save 成功后才 mv；不使用可预测文件名回退，失败清理临时文件并保留旧快照。直接快照失败时跳过 OpenRC 保存，避免再次覆盖该旧快照。 |
| `portfwd.sh:1435` | systemd、本地文件、规则和保存错误汇总为卸载未完成；失败路径不打印已卸载。规则清理失败时不保存残留运行规则。 |
| `.gitattributes` | 仓库 shell 文件固定 LF。管理者确认旧 checkout 的 1408 个 CRLF 来自 core.autocrlf=true，HEAD blob 原本为 LF；这不是上游 dash 语法错误。未改全局 Git 配置。 |

卸载不全表 flush，不关闭共享 ip_forward，不卸载 iptables 包，不禁用共享
OpenRC local/iptables 服务。无标记旧规则无法仅凭端口/目标证明所有权，保留并
在 README 说明人工审查限制。固定项目路径被另作他用时的文件所有权风险见下文。

## 真实 TDD 记录

以下 CLI 结果均由管理者使用现有 Windows Git Bash 的真实 sh/dash 执行；
防火墙、文件和服务等操作均落在 fixture/mock 中，不是 Linux 实机测试。

| 阶段 | 实际 RED | 后续已观察到的结果 |
| --- | --- | --- |
| uninstall -y | sh 在 EOF 下仍提示确认并取消，返回 1 | 修复参数转发/解析后，管理者确认 sh/dash 均 GREEN |
| 全局 -y 经 mock sudo | 两个 shell 均模拟 sudo 一次后再次确认，EOF 返回 1 | 显式转发 -y 后均 GREEN |
| 取消/EOF | discover Ran14、FAILED4：两个 shell 均记录模块加载及 PFWD_PROBE 修改 | 移除卸载预检查后均 GREEN；未知参数及原有测试也 GREEN |
| 缺失 iptables / nat 读失败 | discover Ran18、FAILED4：文件已删除但仍返回 0/已卸载 | 独立错误汇总后，这些用例在后续 Ran28 中 GREEN |
| 严格所有权、OpenRC 保存、netfilter 保存、旧快照保护 | 管理者 discover **Ran28 in 79.882s、FAILED8**：四个行为各在两个 shell 下失败 | 对应修复后管理者重跑 **Ran30 in 82.708s，OK**；四项行为在 sh/dash 下均 GREEN |

管理者最近一次 Ran28 还确认：原参数流程、取消/EOF/未知参数、缺失工具、
nat 失败、删除失败的部分清理状态、重复 remove --yes 均 GREEN。

初期遇到的原生 Python 路径转换和 mock 输出 CRLF 是 harness 错误，已分别
修为原生 C:/ 路径及 LF 输出；没有把它们当作产品 RED。管理者确认相关
sh/dash 可在其环境执行，我方沙箱拒绝访问这些工具，因此采用 manager-runner，
未安装替代运行时、搜寻其他 profile 或绕过沙箱。

本轮仅本地执行纯 Python harness：

```powershell
& 'C:/Users/Admin/AppData/Local/Programs/DeepSeek Harness/resources/runtime/primary-runtime/dependencies/python/python.exe' -B tests/test_harness.py HarnessTests.test_mktemp_creates_unique_same_directory_files HarnessTests.test_mktemp_rejects_outside_root_before_creation
# RED: Ran 2 tests, FAILED (failures=2)，mktemp 尚未实现的 mock 错误。

& 'C:/Users/Admin/AppData/Local/Programs/DeepSeek Harness/resources/runtime/primary-runtime/dependencies/python/python.exe' -B tests/test_harness.py
# 补齐受限 mktemp mock 后：Ran 18 tests in 8.388s，OK。
```

这两项 RED 只验证 harness 开发；产品修复依据上表管理者实际 CLI RED。

## 完整回归命令与覆盖

在仓库根目录由管理者执行：

```powershell
$env:PORTFWD_TEST_SHELLS = 'C:/Users/Admin/AppData/Local/hermes/tools/git-2.56.1+1-win32-x64/usr/bin/sh.exe;C:/Users/Admin/AppData/Local/hermes/tools/git-2.56.1+1-win32-x64/usr/bin/dash.exe'
& 'C:/Users/Admin/AppData/Local/hermes/tools/python-3.14.9+20261021-win32-x64/python.exe' -B -m unittest discover -s tests -v
```

当前为 18 个纯 harness 测试和 12 个 CLI 测试方法；每个 CLI 方法覆盖两个
shell，取消/EOF 等还有子场景。管理者已独立完整执行：**Ran 30 tests in
82.708s，OK**，退出码 0。最新 `sh -n portfwd.sh`、`dash -n portfwd.sh`
和 `git diff --check` 均通过，退出码均为 0。

覆盖包含参数/别名、mock sudo、确认前零修改、真实缺失 PATH 命令、nat 读失败、
逐链删除失败、无关规则及无标记规则保留、OpenRC/systemd 清理、持久化顺序、
producer 部分输出后失败的快照保护，以及重复卸载。严格所有权测试现额外包含
他人引号中的 --comment、转义引号、非 comment 的 portfwd: 字符串及单引号标记。

测试只在 `tests/.sandbox/` 建临时目录。脚本副本中的 /etc、/usr/local/sbin、
/proc、/run、/tmp 字面路径重定向至 fixture；PATH 仅含 mock。mock 的文件操作
必须通过根目录守卫，未知命令/参数会记录 mock-errors，CLI 测试会检查该记录，
不能把 mock 错误藏成正常失败或成功。mktemp 也只在守卫后的指定目录创建文件。

## 剩余优化建议（未实施）

| 位置 | 风险 | 建议 |
| --- | --- | --- |
| `portfwd.sh:1194` | cmd_boot 先调用 open_port_now，再由 cmd_apply 初始化 COMMENT_OK；可能写出无标记 INPUT 规则，卸载无法安全认领。 | 后续为 boot 写独立行为回归，再窄修初始化顺序。此次未改 boot，更不会猜测删除无标记规则。 |
| `portfwd.sh:319`、`:332`、`:396` | 非卸载的 rule_del_plain 会按参数删除无标记规则；全局 del_tagged 仍整行匹配 portfwd:，并掩盖部分错误。 | 为 apply/迁移单独设计所有权与兼容策略，逐项回归后修；本次未扩展转发引擎。 |
| `portfwd.sh:422`、`:969` | -P FORWARD DROP / -P INPUT DROP 的策略解析打印 $2（链名），实际策略是 $3，导致告警或提示错误。 | 补小型行为回归后修正字段，不混入卸载修复。 |
| `portfwd.sh:1095` | 位置参数批量添加边验证边写；后续坏参数可能留下部分配置，不足三项的尾参数也可能被忽略。 | 先验证整批参数和数量，再修改配置。 |
| `portfwd.sh:573`、`:1447`、`:1458` | copy_self 会覆盖固定安装名；卸载假定专用路径属于项目，没有验证同名文件是否被用户替换。 | 后续测试安装冲突和文件所有权标记，保守保留无法确认的文件；当前 README 已提醒备份审查这些专用路径。 |
| `portfwd.sh:1396` | 外部 OpenRC/netfilter 保存脚本可能有自己的覆盖及 IPv6 行为，其内部失败/原子性不由本脚本控制。当前直接快照失败保护已有回归，但服务失败、mv/mktemp/rm/systemctl 失败尚无完整故障注入。 | 在真实发行版沙箱验证外部契约，并为每种故障先补 RED。不要把 mock 保存成功当作发行版服务验证。 |
| `portfwd.sh:1379` | 每链 300 条的安全删除上限及反复读取可能限制大规模部署；超过上限会报告残留并非零退出。 | 保留安全上限，先测量实际规模再优化，避免引入全表 flush 或所有权放宽。 |

## 未实测边界

未在真实 Alpine/Debian/Ubuntu、BusyBox ash、Linux 内核、iptables legacy/nft、
真实 OpenRC/systemd、容器权限或重启恢复上实测。没有实际执行安装、卸载、
提权、包管理、firewall/sysctl 或宿主 /etc、/usr、/proc 修改。
完整隔离 CLI 回归已经通过，但不能据此宣称 Linux 防火墙集成、真实发行版
服务管理或重启恢复已通过。独立代码审阅结果以交付说明为准。
