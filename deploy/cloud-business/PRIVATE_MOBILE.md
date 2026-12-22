# 用手机打开 Railway 验证任务

手机和云端使用同一 Tailscale 私网。Windows 入口是同目录的 `private_mobile.cmd`。双击后选 **1**，在自己的终端完成 Railway SSH 和 Tailscale 登录。终端显示一次性配对码和 Serve 的 HTTPS 地址。保持窗口打开，在手机浏览器打开这个地址的 `/mobile`，输入配对码并点击确认已读。再次打开页面可以核对任务和原回执。配对码有效期为 10 分钟，过期可重新打开启动器选 **3**。聊天中只需反馈是否读到任务和收到确认。

## 首次连接

开始首次登录前，在 Tailscale 管理台的 **Access controls → Definitions → Tags** 创建 `ceo-mobile-validation`，将登录账号选为 Tag owner。在 **Network → DNS** 确认 MagicDNS 已开启，并启用 HTTPS Certificates。启用 HTTPS 的确认框说明，申请证书的设备完整域名将进入不可删除的公开证书透明度日志，须由机主明确同意。本项目机主已于 2026-11-23 同意并启用。

若登录网页提示 `requested tags … are invalid or not permitted`，检查上述标签及拥有者。如果输入 `2H` 后出现 `the time-limited private HTTPS session did not start`，先核对 HTTPS Certificates；此前的实测失败发生在该功能未启用时。修正配置后重新启动选项 **6** 并完成新链接的登录。只有终端返回 `Active for up to two hours`、访问地址和配对码，才开始手机访问验证。

需要核对云端调度结果时，启动器选 **5**。这次配对授权读取指定任务及此刻该项目最新的一份已完成简报。手机已有配对时，点 **重新配对**，输入新配对码，然后点 **查看云端简报**。页面显示截止时间、任务和待决策计数；展开 **核对报告** 可以核对 SHA-256。原先仅配对任务的设备需取新码才有这份报告的访问权。

1. 在手机上登录自己的 Tailscale，打开连接。Tailnet 需启用 MagicDNS 和 HTTPS 证书。由机主在访问策略中指定 `tag:ceo-mobile-validation` 的拥有者，并仅允许验收手机访问该标签的 `tcp:443`。检查已有通配授权是否同时覆盖此标签。机主应有权登记这个标签和批准临时节点。[Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) · [HTTPS 证书](https://tailscale.com/kb/1153/enabling-https)
2. Railway 账号需要对本项目有 SSH 访问权，并已登记 Windows 私钥对应的**公钥**。首次配置可从 Railway 账户的 **SSH Keys** 页面登记自己的公钥。Windows 的 SSH 客户端在机主终端使用对应私钥。密码和配对码均留在机主自己的终端。若 SSH 显示 `Permission denied (publickey)`，核对所用账号、登记的公钥和本机选择的身份。[Railway SSH](https://docs.railway.com/cli/ssh)
3. 可先在启动器选 **2** 检查目标。`mode=operator_only`、`direct_business_tcp_blocked=true` 表示该部署支持在机主操作后开启私网。这个状态读取不登录 Tailscale。正式开始时选 **1**。首次 SSH 连接时按自己的 Railway 主机身份核验流程处理 OpenSSH 提示。

The public launcher contains non-routable synthetic target identifiers. An operator must review and bind the intended isolated service instance and test task before use; do not use the placeholders for real operations.

## 退出与持续运行

按 Ctrl+C 或关闭本次 SSH 会话可结束临时私网服务。Tailscale 守护进程使用内存节点身份，临时文件位于本次进程的专属目录。重新部署后保持默认关闭。数据库中的已读回执仍会保留。云端报告调度使用业务进程，可独立运行。

### 电脑关机期间，限时保留两小时

先选 **2** 确认部署回执含 `bounded_session_limit_seconds=7200`、`bounded_session_tmpfs=true` 和 `direct_business_tcp_blocked=true`，再选 **6**。按终端提示用机主账号登录 Tailscale。登录成功后，只有亲自在交互终端输入 **2H** 才保留本次节点。在确认前断开 SSH，程序会收回临时服务。成功后终端显示此次手机 HTTPS 地址和一次性配对码，请在十分钟内到手机完成配对。当次授权可读取任务及配对时已完成的最新简报。若待验证的报告会在稍后生成，关机返回后需要按实际报告重新配对以取得该报告的读取范围。

1. 关闭 SSH 窗口后，先用手机刷新验证页，确认还能打开任务。如本次要核对关机调度，记录电脑关机、开机的时刻和时区，在两小时有效期内进行。云端定时 Run 的回执和设备关机窗口另行关联。
2. **7** 可在机主自己的终端查剩余秒数和地址。一个云实例同一时刻只允许一场限时会话。再次选择 **6** 会报告已有会话。选 **8** 提前结束，待 **7** 返回 `inactive` 即已收回。终端模式 **1**、**5** 依然随 SSH 关闭。
3. 两小时从接受 **2H** 开始计时。到时关闭手机 API、Serve 和内存节点，尝试向 Tailscale 注销。实例重启或重新部署会提前结束会话。若注销时控制面不可达，机主可在自己的 Tailscale 管理页移除残留的离线设备登记。已有手机配对仍可由机主单独撤销。

该模式不自动入网。节点使用 `--state=mem:`，其状态目录位于经核实的 Linux tmpfs。登录链接、配对码和私网地址仅显示在机主自己的终端。默认云启动只检查回环隔离。独立会话中的监督进程和子进程使用 Linux 退出信号及单调计时，无需保留 SSH 或开启临时服务的电脑。当前已在本机 Linux 以真实 SSH 连接、终端与隔离测试组件验证断线、到期、手动停止和监督进程意外退出；Railway 上的真实节点和机主真机仍需现场验证。长期持久节点另行授权。

## Android 与 Clash Meta 的连接冲突

Android 同一用户或工作配置一次只能运行一个 `VpnService`。Clash Meta for Android 的 VPN 模式与官方 Tailscale 客户端会互相替换；在 Clash 中添加域名或网段 `DIRECT` 规则不能解决两个 VPN 服务争用系统接口的问题。[Android 官方说明](https://developer.android.com/develop/connectivity/vpn) · [Tailscale 官方说明](https://tailscale.com/docs/reference/faq/other-vpns)

当前私网入口的复验步骤：

1. 在手机断开 Clash 的 VPN 连接，不能仅把 Clash 切为直连规则。如果系统为 Clash 设置了“始终开启 VPN”，先解除该设置，再连接 Tailscale。使用完私网后可断开 Tailscale，再恢复 Clash。
2. 确认云端两小时会话仍有效。重新部署或到期后需在电脑启动器重新选 **6**、完成登录并输入 **2H**；使用新终端给出的地址和配对码。手机 VPN 切换不会自动恢复已结束的云会话。
3. 手机连接 Tailscale 后再打开页面。若 Tailscale 自身无法连接，继续区分客户端占用与当前网络对控制面/中继的可达性；若已连接但网页打不开，再核对云会话和地址。不得仅凭配置变更就标记真机验收通过。


## 运维核对

- 升级或启动前，服务读取 Landlock ABI 并在独立子进程中实际尝试访问原业务 TCP 端口。内核按策略拒绝这次连接后才允许机主开启入口。Railway 本次观测为 ABI 7，其他平台以实际回执为准。
- Tailscale 使用固定的官方 Linux 静态版本 `1.104.7`。机主启动时，程序经 HTTPS 取得发行包，整包 SHA-256 与固定值相符后才取出两个可执行文件。amd64 为 `e56693ff74a64f2591b7e819c280635a100aae1ddfb0ef058fcd052b7cd8d16c`，arm64 为 `d6bed2720310b328b861f943d7b4016c5358a9bad60575eb51e8143b79068484`。[官方发行包](https://pkgs.tailscale.com/stable/)
- Serve 使用 Tailnet HTTPS 443，转发到 `127.0.0.1:19477` 的手机应用。该应用只挂载手机页面、静态资产和手机 API。PWA 使用的 `/`、`/briefing` 只返回到 `/mobile` 的跳转。业务进程使用独立回环端口，PostgreSQL 使用 Unix socket。
- 机主如需撤销已配对手机，可在自己的 Railway 交互式终端执行 `python -B /tmp/ceo-release-*/private_mobile.py revoke <手机设备UUID>`。释放或撤销本次临时 Tailnet 节点后，关闭对应 SSH 会话。

云端能力及自动回归结果未经人工抽验。记录本次手机的真实打开、配对、确认和再次读取后，方可勾选真机验收。


The historical private deployment and handset verification records are not distributed. A fresh, scoped real-device acceptance is required.
