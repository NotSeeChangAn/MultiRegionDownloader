# DNS 与 IPv4/IPv6 泄漏测试报告

- 版本：1.4.0
- 日期：2026-12-25

## 1. 检测手段

| 泄漏面 | 检测方式 | 代码位置 |
| --- | --- | --- |
| 出口 IP 不一致 | 设备内 `curl -x 127.0.0.1:P` 取 IP 与租约出口比对 | `netlock.verify_proxy_egress` / `manager.probe_egress` |
| 直连绕过（IPv4） | 设备内 `ping -c1 -W2 8.8.8.8 / 1.1.1.1`，收到回包即泄漏 | `netlock.verify_direct_blocked` |
| 直连绕过（域名/DNS） | `ping example.com`，能解析并回包即说明 DNS 与出网未被阻断 | 同上 |
| IPv6 | `ip6tables` 规则存在且无放行（默认 REJECT） | `netlock.apply_lock` 返回 `ipv6` |
| DNS 泄漏（桌面/下载侧） | NetGuard 体检：请求头/DNS/IPv6 四类检查 | `app/netguard/checker.py` |
| 新建连接旁路 | 网关代次（generation）切换即拆旧隧道，旧连接不能继续用 | `LeaseGateway.switch_lease(kill_tunnels=True)` |

## 2. 当前结论

- **桌面侧（下载任务）**：`tests/test_netguard_policy.py` 通过，包含出口/请求头/DNS/IPv6 四类检查；不可达代理不会被判安全（WARNING）。
- **设备侧**：规则与探测逻辑由 `tests/test_android_netlock.py` 19 项断言覆盖；**真实设备内的 DNS/IPv6 结果未采集**（无 SDK/WHPX），属于 BLOCKED。
- 设备锁定模式下，未放行任何 DNS 端口，因此不存在“DNS 走本机解析器”的路径；代价是设备内 DNS 也被拒绝，只能通过网关的 HTTP(S) 域名访问。

## 3. 已知限制

1. 锁定模式依赖 root；Play 镜像无法锁定，只能 `http_proxy_only`，此时 DNS/IPv6 泄漏无法保证，界面会标红。
2. 判断“未泄漏”的依据是“REJECT 规则存在 + ping 不通”，不是抓包。若需抓包级证据，应在具备 SDK 的机器运行 `tools/android_e2e.py` 并附加 `adb shell tcpdump`。
3. IPv6 若被系统整体禁用，`ip6tables` 可能返回空规则；此时按“无 IPv6 出口”处理，而不是判通过。
