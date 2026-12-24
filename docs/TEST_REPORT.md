- 报告日期：2026-12-12
- 测试环境：Windows 11 专业版 64 位（10.0.26200），Python 3.14.10，PySide6 6.12.1，SQLite 3，HTTPX 0.29.0
- 项目路径：`D:\IP下载工具`
- 交付版本：v1.0（源码 + onedir EXE + 单文件 EXE）

> 原则：只记录真实执行过的测试。受外部资源限制无法完成的项（区县级代理、Android 真机/模拟器、真实商业安装包）在本报告中明确标注为“未完成/受限”，不计为通过。

## 一、结论摘要

| 类别 | 结果 | 说明 |
|---|---|---|
| 12 个页面启动与切换 | 通过 | `tests/smoke_v2_pages.py` 全部实例化无异常 |
| 数据库 v2 与旧库迁移 | 通过 | 10 张业务表 + `sqlite_sequence`，`user_version=2`，旧库补列成功 |
| SOCKS5 真实代理 + 出口 IP | 通过 | 节点 40 `socks5://198.8.94.170:4145`，实测出口 198.8.94.170 / 美国 / 华盛顿州 / 西雅图 |
| 单任务真实下载 | 通过 | nginx 1.24.0 zip，1,759,722 字节，4 线程，约 10 秒完成 |
| 三任务不同代理并发 | 通过 | 三个出口 198.8.94.170 / 184.178.172.18 / 174.64.199.79 |
| 代理失效禁止直连 | 通过 | 故障注入测试：暂停、无最终文件、保留断点 |
| 断点续传 | 通过 | 停止后继续，最终大小与 SHA-256 一致 |
| SHA-256 校验 | 通过 | 与官方值 `69a36bfd…670eb9` 一致 |
| 区县地理拦截 | 通过 | 临泉/颍上/颍州可用节点均为 0，界面明确提示，不冒充 |
| 关闭重开数据恢复 | 通过 | 连续两次启动：60 节点 / 6 任务 / 6 历史 / 1 设备一致 |
| Windows 安装→启动→卸载链路 | 通过（测试替身） | 自建无害安装器，真实进程监测；未用商业安装包 |
| Android ADB/APK 链路 | 通过（测试替身） | 3 台模拟设备、未授权识别、安装/启动/卸载；无真机 |
| 统计、CSV、备份/恢复 | 通过 | 空库不伪造用户；备份校验、恢复成功 |
| SSRF / 恶意 URL | 通过 | 私网、file://、URL 内嵌账号密码均被拦截 |
| 深浅主题 | 通过 | 12 页深色 + 首页/节点/设置浅色截图检查 |
| 打包后 EXE 实测 | 部分通过 | onedir 启动/建库/节点复测/三任务真实下载/重启恢复通过；安装测试 GUI 未在打包版复测；单文件仅首启 |
| 单文件 EXE | 通过（首启） | 63.3 MB，全新目录启动建库；未复测下载 |

## 二、环境与数据基线

- 真实数据库 `data/app.db`：节点 60 个，可用 12 个，地区组合 5 个（均为美国城市/区县精度），任务 6 个，历史 6 条，设备 1 台（本机）。
- 本机直连出口：112.32.207.116（中国 / 安徽 / 阜阳），仅用于首页展示，不参与代理任务。
- 下载样本：`http://nginx.org/download/nginx-1.24.0.zip`，1,759,722 字节，官方 SHA-256 `69a36bfd2a61d7a736fafd392708bd0fb6cf15d741f8028fe6d8bb5ebd670eb9`。

## 三、功能测试明细

### 3.1 界面与页面（12 页）

执行 `tests/smoke_v2_pages.py`：12 个页面依次实例化并刷新，输出：

```
pages: 12 ['HomePage', 'DownloadsPage', 'NodesPage', 'CollectorPage', 'ImportPage', 'RegionPage',
 'WindowsDevicesPage', 'AndroidDevicesPage', 'InstallTestPage', 'StatsPage', 'HistoryPage', 'SettingsPage']
page 0..11 ok
errors: []
```

截图见 `docs/screenshots/v2_00_home.png` … `v2_11_settings.png`，浅色抽查 `v2_light_home.png`、`v2_light_nodes.png`、`v2_light_settings.png`。

首页 8 张指标卡与“最近下载记录/最近测试记录”双表、地区速查均可刷新；深色与浅色两套主题下文字对比度正常。

### 3.2 数据库与迁移

- 新库由 `init_db.py` 创建，包含 `proxy_nodes`、`proxy_sources`、`ip_geo_records`、`download_tasks`、`download_history`、`test_devices`、`install_records`、`test_sessions`、`app_settings`、`operation_logs`。
- 旧库升级：`Database._migrate()` 用 `PRAGMA table_info` 检查后 `ALTER TABLE` 补列，并写入 `user_version=2`；实测旧库节点/任务/历史数量不变。
- 崩溃恢复：第二次启动时统计 60/6/6/1 与第一次完全一致。

### 3.3 代理节点与真实出口 IP

- 节点 40 使用 SOCKS5，代理检测通过，出口 IP 198.8.94.170，归属地“美国 / 华盛顿州 / 西雅图”，精度 `city`。
- 节点 6（184.178.172.18）与 29（174.64.199.79）也在批量任务中实测通过，分别落到弗吉尼亚州罗阿诺克、佛罗里达州彭萨科拉。
- 所有地区均以“实际出口 IP → IP 库”重新判定，不采信代理源标签。
- 代理密码通过 Windows DPAPI 加密，节点列表只显示掩码；日志未出现账号密码。

### 3.4 下载：单任务、断点续传、校验

真实下载（临时数据库副本，绑定本机测试设备）：

```
node 40 socks5://198.8.94.170:4145 美国/华盛顿州/西雅图
pending → verifying → running → completed
final: exit_ip=198.8.94.170 geo=美国 / 华盛顿州 / 西雅图
file: 1,759,722 bytes；zip 完整性检查 ok
history: software_name=nginx 测试包, device_name=本机, session_id=1, result=成功
session: exit_ip=198.8.94.170, geo 同步, download_state=成功
```

断点续传：任务停止后保留 `.part`，继续后大小一致；SHA-256 任务实测：

```
SHA-256 69a36bfd2a61d7a736fafd392708bd0fb6cf15d741f8028fe6d8bb5ebd670eb9
verify_result: SHA-256 校验一致
```

不支持 Range 的服务器会降级为普通下载，只有大小/哈希通过才标记成功。未通过的文件不会以“成功”写入历史。

### 3.5 三任务独立代理

历史记录中三个并发任务：

| 任务文件 | 代理节点 | 实际出口 IP | 归属地 |
|---|---|---|---|
| nginx_a.zip | 40 | 198.8.94.170 | 美国 / 华盛顿州 / 西雅图 |
| nginx_b.zip | 6 | 184.178.172.18 | 美国 / 弗吉尼亚州 / 罗阿诺克 |
| nginx_c.zip | 29 | 174.64.199.79 | 美国 / 佛罗里达州 / 彭萨科拉 |

三个任务各自完成，互不串代理；每个任务独立绑定代理、线程与重试配置。

### 3.6 代理失效不直连

`tests/fault_injection_proxy_loss.py`：下载中途杀死代理进程，输出：

```
downloaded: 1179648 / 8388608
error: peer closed connection without sending complete message body
proxy killed: True
final file exists: False
part exists: True
RESULT: PASS
```

任务进入暂停/失败状态，保留断点，没有生成本机直连的最终文件。软件不会在代理失效后自动换节点或回退直连；需要用户手动更换并重新检测。

### 3.7 地区筛选与县区拦截

- 可用地区组合 5 个，均为美国（西雅图、罗阿诺克、彭萨科拉、亚特兰大、富尔顿/亚特兰大区县级）。
- `count_by_region('中国','安徽省','阜阳市','临泉县'/…颍上县/…颍州区')` 结果均为 0。
- 地区页选择上述区县时显示“当前没有找到符合该地区要求的可用公网出口 IP。”，不会自动替换为其他地区。
- 精度分级：只有 IP 库返回区县才标 `district`；仅到城市标 `city`，无法确认标“未知”。

### 3.8 Windows 安装测试

`tests/test_install_windows.py` 使用 `tests/fixtures` 下自建无害 EXE（安装器复制被测程序、被测程序运行 8 秒、卸载器删除文件）：

```
install: True exit_code=0
launch: True PID=6496（3 秒后仍存活）
uninstall: True exit_code=0，文件已删除
record: install_ok=1 launch_ok=1 uninstall_ok=1 type=exe SHA-256 64 位
session.install_state=uninstalled
stats.installs={'total':1,'ok':1,'launched':1,'uninstalled':1}
拒绝：安装文件不存在 / 非 EXE-MSI 文件
RESULT: PASS
```

界面层“安装到设备”前有二次确认对话框，安装器通过 `subprocess.Popen(shell=False)` 启动并轮询退出码，超时 900 秒；不会静默安装、不会绕过 Windows 安全提示。

**限制**：没有在本机安装真实第三方商业 EXE/MSI，避免改动系统；因此“真实厂商安装包兼容性”未验证。

### 3.9 Android ADB 与 APK 安装

本机 `Get-Command adb` 为空，未安装 Android SDK，也没有真机/模拟器。为验证解析与编排，新增测试替身 `tests/fake_adb.py/.bat`，`tests/test_devices_android.py` 结果：

```
Windows 本机登记：online/authorized=1
ADB 扫描 3 台：R58M12345(online,SM G9730,Android 13)、emulator-5554(emulator,Android 13)、ABCDEF(unauthorized)
APK install: True com.example.demo
launch: True pid=4321
uninstall: True
install_records: 1/1/1，package_name=com.example.demo，SHA-256 前 12 位 86c5aee1bd5f
未在线设备安装被拒绝：“该 Android 设备当前不在线，请先扫描/连接并授权”
RESULT: PASS
```

该测试只证明：ADB 命令解析、设备状态识别、APK 安装/启动/卸载编排、记录写入正确。**不代表真机或模拟器验收通过**。

### 3.10 统计、CSV、备份恢复

`tests/test_stats_backup.py`：

- 空库：下载 0、安装 0，不生成任何独立用户数字；`stats_api_independent_users` 为空。
- 构造 2 次下载（1 成功 1 失败）、1 次安装、1 台设备：统计成功/失败、安装/启动、地区与出口分布正确；同一保存路径只计 1 个文件。
- CSV 含“指标口径”段，并明确“第三方独立用户 = 未接入/未验证”。
- `backup_database` 备份成功；修改设置后 `restore_database` 恢复，历史 2 条仍在；非 SQLite 文件被 `validate_backup` 拒绝。

### 3.11 安全

- `tests/test_parser_guard.py`：`127.0.0.1`、`file://`、URL 内嵌 `user:pass@` 均被拒绝；正常 http/https 通过。
- 下载 URL 默认拒绝私网/环回/链路本地地址；设置项 `allow_private_targets` 默认 0。
- 代理认证信息不入日志；密码 DPAPI 加密。
- 下载完成不自动执行；安装必须用户确认。
- 操作日志记录节点增删改、导入、采集、地区重测、设备增删/扫描、安装/启动/卸载、备份、统计同步等关键动作。

## 四、原始任务书测试 1–8 对照

| 编号 | 要求 | 结果 |
|---|---|---|
| 1 | 导入可用 SOCKS5，检测真实出口 IP | 通过（198.8.94.170） |
| 2 | 指定代理完成下载 | 通过（1,759,722 字节） |
| 3 | 三任务不同代理 | 通过 |
| 4 | 三个任务出口 IP 不同 | 通过（198.8.94.170 / 184.178.172.18 / 174.64.199.79） |
| 5 | 代理失效不直连 | 通过（故障注入，无最终文件） |
| 6 | 不存在的县区代理必须提示 | 通过（临泉/颍上/颍州均为 0） |
| 7 | 关闭重开恢复历史、节点、任务 | 通过（两次启动计数一致） |
| 8 | 下载后校验完整性 | 通过（SHA-256 一致、zip 可读） |

## 五、新任务书 18 章对照（摘要）

| 章节 | 实现情况 |
|---|---|
| 二 四个核心目标 | IP/任务/设备/地区绑定已落地；不同 IP 与不同设备不冒充不同自然人 |
| 三 架构 | UI、下载、代理、GeoIP、设备、安装测试、数据库、日志分模块 |
| 四 主界面 | 12 页导航、深浅主题、首页指标齐全 |
| 五 代理管理 | HTTP/HTTPS/SOCKS5、增删改、导入导出、筛选排序、检测、密码保护 |
| 六 自动采集 | 多来源、定时、去重、连通性/出口/归属地/透明代理检测、写库与来源记录 |
| 七 地区管理 | 四级筛选、数量、精度、检测时间、零结果提示 |
| 八 下载管理 | URL、类型、代理/地区/设备绑定、并发、重试、暂停/继续/取消、断点续传、SHA-256、代理失效暂停 |
| 九 Windows 安装 | EXE/MSI 识别、名称/版本、哈希、确认、进程监测、启动检测、卸载、记录 |
| 十 Android 安装 | ADB USB/无线、模拟器识别、型号/版本/状态、安装/启动/卸载、记录（真机受限） |
| 十一 出口与设备绑定 | 任务含代理、出口 IP、地区、设备、OS、下载/安装状态、时间；test_sessions 关联 |
| 十二 数据统计 | 请求/成功/失败、安装/启动、地区/设备/出口分布、平均速度、CSV；独立用户需授权接口 |
| 十三 数据库 | 10 张表、外键/索引、迁移、备份恢复 |
| 十四 安全 | 禁止直连回退、SSRF、密码保护、不自动执行、操作日志 |
| 十五 阶段开发 | 按七阶段推进并逐项测试 |
| 十六 交付 | 源码、ZIP、独立 EXE、使用说明 PDF、测试报告 PDF、config |
| 十七 纪律 | 无模拟数据冒充；限制如实记录 |

## 六、打包后 EXE 实测

### 6.1 产物

| 产物 | 路径与大小 |
|---|---|
| onedir 主程序 | `dist\MultiRegionDownloader\MultiRegionDownloader.exe`，4,485,552 字节 |
| onedir 依赖目录 | `dist\MultiRegionDownloader\_internal\`，约 138.9 MB |
| 单文件 EXE | `dist\MultiRegionDownloader_single.exe`，63,259,763 字节 |

两种产物均由 PyInstaller 6.22.3 构建，窗口标题为“多地区下载与安装测试平台 v1.0”。

### 6.2 onedir：启动、建库、真实库恢复

1. 在 `dist\MultiRegionDownloader\` 下首次启动，程序自动创建 `data\app.db` 与 `logs\app.log`，首页正常打开；数据库为 10 张业务表、`user_version=2`。
2. 用 SQLite backup API 把源码版真实数据库复制到 `dist\MultiRegionDownloader\data\app.db` 后重启，首页显示：本机直连出口 `112.32.207.116`（中国/安徽/阜阳）、可用节点 12、节点 60、地区组合 5、任务 6、历史 6、测试设备 1，与源库一致。
3. 截图：`docs/screenshots/exe_running.png`。

### 6.3 onedir：节点页与真实代理复测

- 通过 UI Automation 点击左侧“IP 节点管理”，页面成功切换，显示 60 个节点、12 个可用、真实出口 IP、归属地、精度与延迟（`exe_nodes.png`）。
- 选中节点 30（`192.252.209.155:14455`）后点击“测试选中”，检测完成后弹出“检测完成”对话框；节点延迟由 1299 ms 更新为 1285 ms，出口 IP 仍为 `192.252.209.155`，归属地“美国/乔治亚/亚特兰大”，结果已写回打包版数据库。
- 截图：`exe_node_test.png`。该图只抓取主窗口，弹窗本身未入镜；延迟变化与数据库写回是实际执行的证据。

### 6.4 onedir：单任务与三任务真实下载

为减少重复的界面填表操作，三个任务的记录由程序数据访问层 `Repository.create_task()` 写入打包版数据库（表、字段与界面“新建任务”完全一致），随后全部在打包版 GUI 中选中任务并点击“开始 / 继续”执行；下载引擎、代理验证、分段、校验、历史写入均为打包版进程内实际运行。

| 任务 | 代理节点 | 实际出口 IP / 归属地 | 结果 |
|---|---|---|---|
| 11 `nginx_exe_test.zip` | 40 `socks5://198.8.94.170:4145` | 198.8.94.170，美国/华盛顿州/西雅图 | 成功 |
| 12 `nginx_exe_b.zip` | 6 `socks5://184.178.172.18:15280` | 184.178.172.18，美国/弗吉尼亚州/罗阿诺克 | 成功 |
| 13 `nginx_exe_c.zip` | 29 `socks5://174.64.199.79:4145` | 174.64.199.79，美国/佛罗里达州/彭萨科拉 | 成功 |

三个文件均为 1,759,722 字节，SHA-256 均为 `69a36bfd2a61d7a736fafd392708bd0fb6cf15d741f8028fe6d8bb5ebd670eb9`。

- 任务 11 日志显示：出口 IP 验证通过 → 探测支持 Range、长度 1,759,722 → 4 线程分段 → 下载完成；耗时约 4 秒。
- 任务 12、13 相隔约 1 秒先后启动，并发运行并各自完成；三个任务出口 IP 互不相同，文件哈希与官方样本一致。
- 历史表新增 3 条记录，`result=成功`、`verify_result=大小校验通过`、代理与出口/归属地/平均速度均已写入；截图 `exe_downloads.png`、`exe_download_start.png`、`exe_three_tasks.png`。

### 6.5 onedir：关闭与重开恢复

- 打包版默认“关闭窗口最小化到托盘”，点窗口关闭不会退出进程；测试中使用强制结束进程模拟异常关闭。
- 重新启动同一 EXE 后，首页恢复为 60 节点 / 12 可用 / 9 任务 / 9 历史 / 1 设备，最近下载记录包含 3 个新任务，数据未丢失（`exe_reopen.png`）。

### 6.6 单文件 EXE：首启

- 运行 `dist\MultiRegionDownloader_single.exe`，在无历史数据的 `dist\data\` 下成功启动，自动创建数据库，首页显示 0 节点 / 0 任务 / 0 历史 / 1 台本机设备，本机直连 IP 与地区正常。
- 截图：`single_first_run.png`。单文件启动需先解压到临时目录，启动等待明显长于 onedir，但功能正常。

### 6.7 最终交付 ZIP 复测

- `MultiRegionDownloader_v1.0.zip` 共 297 个条目，169.4 MB，内部为 `MultiRegionDownloader/`（onedir）、`SourceCode/`、`config/`、`README.txt`、两份 PDF、`SHA256SUMS.txt` 和单文件 EXE。
- 压缩包内不含任何真实数据库、下载文件或运行日志；`MultiRegionDownloader/data` 在交付前已排除，首次启动由程序自行建库。
- 把 ZIP 解压到临时目录后直接运行其中的 `MultiRegionDownloader.exe`，进程正常启动、窗口标题正确，并在解压目录生成 `data\app.db`；说明依赖目录 `_internal` 完整。
- 测试后删除临时解压目录，交付 ZIP 本身未被运行污染。

### 6.8 打包版未执行项

- **安装测试 GUI 未在打包版逐项复测**：安装→启动→卸载链路的真实执行证据来自源码版 `tests\test_install_windows.py`（测试替身安装器），不在本节冒充打包版通过。
- **单文件 EXE 未复测下载/安装**：只验证了首启建库与首页；下载与节点检测在 onedir 版完成。
- **Android 仍无真机/模拟器**：打包版只确认 Android 页能正常显示“未找到 adb”的提示，不构成真机验收。

## 七、v1.1 新增功能实测

| 项目 | 做法 | 结果 |
| --- | --- | --- |
| 手机屏幕窗口渲染 | `tests/ui_phone_shot.py` 真实窗口抓图 | 通过：机身、状态栏、桌面 12 图标 + Dock、关于手机 17 项参数均正常，中文不再出现方块 |
| 换机 / 重生成硬件 | 连续调用换机与重生成 | 通过：机型、壁纸、机身配色、内存/存储/序列号/Android ID 同时变化 |
| 打包版启动自动显示手机 | 运行 `dist\MultiRegionDownloader\MultiRegionDownloader.exe` | 通过：主窗口正常，约 0.4 秒后弹出手机窗口（截图见证据页），标题栏版本为 v1.1.1 |
| 打包版自动检查更新 | 启动后读取数据库 `app_settings.update_last_check` | 通过：启动约 6 秒写入检查时间，说明静默检查已执行且未报错 |
| 检查更新接口 | `tests/test_update_flow.py` 调 `check_update()` | 通过：读到 v1.1.0，资产名/大小/digest 与 Release 一致 |
| 安装包下载 | `tests/test_update_download.py` 经 `http://127.0.0.1:10808` 真实下载 | 通过：63.5 MB 用时 419 秒，SHA256 与 Release 声明完全一致 |
| 解压与结构校验 | `tests/test_update_flow.py --asset release\...zip` | 通过：解压后 `MultiRegionDownloader.exe` 与 `_internal` 齐全，exe 哈希与打包产物一致 |
| 覆盖替换 | `tests/test_update_apply.ps1`：v1.0 目录 + `--apply-update` | 通过：183 个文件替换完成、退出码 0、exe 哈希变为新版本、自动启动新程序，替换日志完整 |
| 更新窗口全流程 | `tests/ui_update_e2e.py`：本地 HTTP 源当下载地址，程序内点「立即更新」 | 通过：进度条从 0 走到 100%、状态文字同步、SHA256 校验通过、解压完成并弹出确认框（自动点「否」，未改动本机文件） |
| 打包版发现新版本 | 运行已安装的 v1.1.0，发布源为 v1.1.1 | 通过：启动 6 秒后自动弹出更新窗口，显示“发现新版本 v1.1.1 / 当前版本 v1.1.0 / 安装包 63.5 MB” |

上述测试中唯一受外部条件影响的是下载速度（本机到 GitHub 约 1.2 Mbps），功能本身已验证。

## 七之二、v1.2 更新下载提速实测

| 项目 | 做法 | 结果 |
| --- | --- | --- |
| 单连接基线 | 经 `http://127.0.0.1:10808` 单线程直下 63.5 MB | 1.2 Mbps；实测中途还被服务端断流一次（收到 55.5 MB 后 `peer closed connection`），这正是必须做分段续传的原因 |
| 分段并发（4 线程） | `tests/probe_new_download.py --full --threads 4` | 通过：63.5 MB 用时 138.9 秒，平均 3.66 Mbps，SHA256 与 Release 一致 |
| 分段并发（8 线程） | 同上 `--threads 8` | 通过：用时 149.2 秒，平均 3.41 Mbps；个别分段断流后自动重试成功，SHA256 一致 |
| 通道择优 | `app/update/sources.py` 实测官方直连 / 国内镜像 / 本机代理 | 通过：只把实测 >0.02 Mbps 的线路排进候选、最多取 3 条、结果缓存 15 分钟；本网络直连官方几乎拿不到数据、镜像时好时坏，正好说明“按实测排序”而不是写死顺序 |
| 断点续传 | 单连接被断流后用 `Range: bytes=<已有长度>-` 续传 | 通过：补齐到 66,581,218 字节，SHA256 与 Release 声明一致 |
| 增量补丁生成 | `tools\package_release.py`（release 目录有上一版安装包时） | 通过：1.1.2→1.2.0 补丁 4.3 MB（2 个文件），完整包 63.5 MB |
| 增量补丁应用 | `tests\test_patch_apply.py`：解开 1.1.2 安装包 → 打补丁 → 与 1.2.0 产物逐文件比对 | 通过：183 个文件，缺失 0、多余 0、内容不一致 0 |
| 手工安装包入口 | 更新窗口「已有安装包…」选本地 zip，走同一校验与替换流程 | 通过：解压、指纹校验、弹出确认框均正常（未真正替换） |
| 更新窗口显示 | `tests\ui_update_e2e.py` 限速本地源截图 | 通过：显示“发现新版本 v1.2.0 / 当前版本 v1.1.2 / 63.5 MB”，下载中显示速率与剩余秒数 |

### 关于先前截图里的 v9.9.9

`tests\ui_update_e2e.py` 早期为了不写死真实版本号，把模拟 Release 的版本随手写成 `9.9.9`，`docs\screenshots\update_progress.png` 因此显示“发现新版本 v9.9.9”。真实发布从未出现 9.9.9。该脚本已改为按参数传真实版本（默认新版本 1.2.0、当前 1.1.2），截图已重新生成。

## 八、未完成 / 受限项（必须如实说明）

### 本轮修掉的两个缺陷

1. 更新窗口关闭后主界面报 `AttributeError`（把 `QDialog.Rejected` 写成了实例属性），已改为类枚举访问；这是 v1.1.2 的修复内容。
2. 下载线程用 python `threading.Thread` 跑，信号默认按直连投递，界面槽函数实际在子线程里执行（从子线程弹模态框）。已改为显式 `Qt.QueuedConnection`，界面更新与确认框都在主线程执行。

## 八、未完成 / 受限项（必须如实说明）

1. **区县级代理缺失**：临泉县、颍上县、颍州区没有可验证的真实出口代理；软件按设计提示无节点，未伪造。
2. **Android 无真机**：本机无 adb、无 Android 设备/模拟器；ADB/APK 链路仅用测试替身验证。
3. **Windows 商业安装包未测**：使用自建无害安装器验证链路；未安装真实第三方软件。
4. **独立用户统计未验证**：没有开发者授权后台接口，统计页与 CSV 均显示“未接入/未验证”。
5. **IP 库精度**：默认库以市级为主，区县级结果取决于数据源；不能保证所有 IP 都有区县。
6. **单文件 EXE**：onedir 为推荐分发形态；单文件 EXE 启动更慢，首次解压可能需要数秒。
7. **手机屏幕为界面模拟**：机型与硬件参数为随机生成的预览数据，不是真机投屏；真机信息需用 ADB 在“Android 测试设备”读取。
8. **更新依赖 GitHub 可达**：本机直连 api.github.com 可用，但下载带宽约 1.2 Mbps；网络不通时需在设置里配代理。

## 九、复现方式

```bat
cd D:\IP下载工具
.venv\Scripts\python.exe tests\smoke_v2_pages.py
.venv\Scripts\python.exe tests\test_devices_android.py
.venv\Scripts\python.exe tests\test_install_windows.py
.venv\Scripts\python.exe tests\test_stats_backup.py
.venv\Scripts\python.exe tests\test_parser_guard.py
.venv\Scripts\python.exe tests\test_export_csv.py
.venv\Scripts\python.exe tests\fault_injection_proxy_loss.py
.venv\Scripts\python.exe tests\test_real_download_device.py
.venv\Scripts\python.exe tests\ui_phone_shot.py
.venv\Scripts\python.exe tests\test_update_flow.py
.venv\Scripts\python.exe tests\test_update_download.py
pwsh -File tests\test_update_apply.ps1
.venv\Scripts\python.exe tests\ui_update_shot.py
```

每个脚本退出码 0 即通过；代理类测试依赖当时公网代理可用性，若代理已失效会失败而不是伪造成功。
