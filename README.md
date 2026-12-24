# MultiRegionDownloader · 多地区下载与安装测试平台

Windows 11 x64 桌面程序。用于把**真实公网出口 IP、独立下载任务、Windows/Android 测试设备、安装测试、统计记录**绑定在一起，做可追溯的下载与安装测试。

> 本软件不会伪造出口 IP、地区归属、下载记录、安装记录或独立用户数量。找不到指定地区的真实代理时，会直接说明没有，不会用其他地区或本机直连冒充。

## 一、功能概览

左侧共 12 个页面：

1. **首页**：本机出口 IP、当前代理、可用节点与地区组合、下载任务、速度、测试设备、安装成功数、最近下载/测试记录，以及地区可用性速查。
2. **下载管理**：新建下载任务，逐任务绑定代理与测试设备，支持开始、暂停、继续、取消、删除、重试、进度/速度/剩余时间、断点续传、SHA-256 校验。
3. **IP 节点管理**：HTTP / HTTPS / SOCKS5 节点增删改、批量导入、批量检测、按地区/延迟/状态筛选、导出。
4. **自动获取代理**：从多个公开来源采集，自动去重、检测连通性、真实出口 IP、归属地与透明代理特征，结果写库并记录来源。
5. **手动导入代理**：支持 `IP:端口`、`IP:端口:用户名:密码`、标准代理 URL，可预览后入库。
6. **地区管理**：国家 → 省 → 市 → 区县四级筛选，显示该地区节点数量、精度与检测时间；零结果时明确提示没有符合要求的出口 IP。
7. **Windows 测试设备**：自动登记本机；可登记其他 Windows 测试环境（需用户确认授权）。
8. **Android 测试设备**：通过 ADB 扫描 USB/无线设备，识别模拟器、未授权设备，支持无线连接、手工登记模拟器、删除。
9. **安装测试**：对已下载的 EXE/MSI 做安装（需二次确认）、启动检测、卸载测试；对 APK 通过 ADB 安装、启动、卸载。全过程写安装记录。
10. **数据统计**：下载请求/成功/失败、文件数去重、安装/启动/卸载、设备、独立测试环境、地区/出口/设备分布，CSV 导出。
11. **历史记录**：按时间、地区、IP、结果筛选，查看代理/出口/归属地/设备/安装状态，导出 CSV。
12. **软件设置**：下载目录、并发、线程、重试、检测间隔、采集间隔、开机启动、托盘、日志级别、**深浅主题**、ADB 路径/超时、**手机屏幕开关**、**软件更新**、数据库备份/恢复、操作日志。

### 手机屏幕界面

首页右上角的「手机屏幕」按钮（托盘菜单也有）会打开一个手机预览窗口：自绘机身、刘海、侧键、状态栏、桌面图标、Dock 与「关于手机」页。

- **每次打开都随机一台设备**：品牌、型号、系统、分辨率、DPI、芯片、内存、存储、序列号、Android ID、电池电量都重新生成，点「换一台设备」立即换一台。
- 这些参数**只用于界面预览**：不参与代理下载与安装测试，不写数据库，也不发给任何服务器。真实设备信息请看「Android 测试设备」（走 ADB 读取）。
- 不需要时可在「软件设置 → 界面与系统」关闭「启动时打开手机屏幕窗口」。

### 软件更新

内置基于 GitHub Releases 的远程更新：启动时后台检查一次，「软件设置 → 软件更新」和托盘菜单也能手动检查。

- 发现新版本会弹出说明，点「立即更新」自动下载、校验 SHA256、解压，然后由新版本进程在旧进程退出后完成文件替换并重新启动。
- 下载任务会在重启后自动恢复（依赖「启动时自动恢复未完成任务」设置）。
- 安装包托管在 `NotSeeChangAn/MultiRegionDownloader` 的 Release 里；网络访问不了 GitHub 时可在「软件设置 → 软件更新」填写代理地址，程序也会自动尝试本机常见代理端口（10808/10809/7890/1080）。

## 二、真实性与安全边界

- **出口 IP 必须实测**：每次下载前通过任务绑定的代理访问 IP 检测服务，比较实际出口 IP 与用户指定地区；不匹配或检测失败则暂停，绝不回退本机直连。
- **地区精度分级**：`区县级` / `市级` / `国家级` / `未知`。只有 IP 库明确给出区县时才标为区县级；不会把市级结果当区县。
- **代理密码保护**：数据库中使用 Windows DPAPI 加密保存（绑定当前用户，密文只能在本机本用户解密）；列表与日志只显示掩码，日志不写账号密码。
- **不自动执行下载文件**：下载完成后仅做哈希校验，不自动运行；安装测试必须由用户在界面中再次确认。
- **SSRF 防护**：下载 URL 默认拒绝私网/环回/链路本地地址（可在设置中显式放开，默认关闭）。
- **独立用户统计**：软件只统计本机真实发生的下载、安装、设备与测试会话；第三方独立用户必须由开发者授权后台接口返回，未接入时明确显示“未接入/未验证”，不会估算。

## 三、运行环境

- Windows 11 64 位（开发与测试环境：Windows 11 专业版 10.0.26200，Python 3.14.10，PySide6 6.12.1）。
- Python 3.12 及以上（源码运行）。
- Android 功能需要 Android platform-tools 的 `adb`；没有 adb 或没有设备时，页面会如实提示不可用。

## 四、源码运行

```bat
cd MultiRegionDownloader\SourceCode
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

首次启动会在可写目录创建 `data\app.db` 与 `logs\app.log`；打包版优先使用 EXE 同目录的 `data\`，不可写时退回 `%LOCALAPPDATA%\MultiRegionDownloader\data`。

数据库可单独初始化/检查：

```bat
.venv\Scripts\python.exe init_db.py
```

## 五、使用流程

1. **准备代理**：在“手动导入代理”或“自动获取代理”获得节点，到“IP 节点管理”批量检测，确认实际出口 IP 与归属地。
2. **确认地区**：在“地区管理”选择目标地区，查看可用节点数量与精度。没有可用节点时，软件不会替你换地区。
3. **建下载任务**：“下载管理”→“新建任务”，填 URL、文件名、保存目录，选择代理节点/地区/线程/重试/校验方式；如需安装测试，再绑定测试设备。
4. **下载**：任务会先验证出口 IP，通过后才下载；代理中途失效会暂停并提示。
5. **安装测试**：下载完成后到“安装测试”，选任务与设备，确认文件与版本，点“安装到设备”。Windows 需填写已安装程序路径用于启动/卸载；Android 需设备在线且已授权 USB 调试。
6. **查看结果**：在“历史记录”“数据统计”查看并导出 CSV。

## 六、代理与地区说明（重要）

- 公开免费代理质量不稳定，且**绝大多数只能定位到国家/城市**。本项目实测中没有找到可验证的中国安徽省阜阳市临泉县/颍上县/颍州区的真实出口代理，因此这三个县区的验收只能如实标注“无可用资源”，不能伪造。
- 如需区县级验收，请导入你自有的、合法的商业代理，并在“IP 节点管理”重新检测；软件会按实际出口 IP 重新判定精度。
- 自动采集只使用公开、允许访问的代理列表来源，不采集被盗用或未授权资源。

## 七、Android 说明

- 真机：开启开发者选项与 USB 调试，USB 连接后在手机上确认授权；页面“扫描 ADB 设备”应显示 `device`，`unauthorized` 会提示先在手机上确认。
- 模拟器：常见模拟器开启 ADB 后可用 `adb connect 127.0.0.1:端口` 连接；也可手工登记。
- 安装 APK 使用 `adb install -r`，启动使用 monkey，运行状态用 `pidof` 检查，卸载使用 `adb uninstall`。
- 本机交付环境没有安装 adb，也没有连接任何 Android 真机/模拟器，因此交付报告中的 Android 链路是用“测试替身 adb”验证解析与流程编排，**不代表已完成真机验收**。

## 八、Windows 安装测试说明

- 仅支持 EXE / MSI。EXE 直接启动并等待退出码；MSI 通过 `msiexec /i` 启动。安装超时 900 秒，卸载超时 300 秒。
- 启动检测：启动目标程序后观察 3 秒，仍在运行才记“启动成功”；若程序本身是单次工具会如实记录“启动后已退出”。
- 卸载需要用户选择卸载程序（或已安装程序）路径，软件不会猜测注册表卸载项、不会静默卸载。
- 交付测试使用自建的无害测试安装器验证“安装→启动→卸载→记录”链路，未在本机安装真实第三方商业软件，报告中已如实说明。

## 九、打包与发布

```bat
build.bat
```

产物：`dist\MultiRegionDownloader\MultiRegionDownloader.exe`（onedir，必须连同同目录 `_internal\` 一起分发）。`build_onefile.bat` 可生成单文件 EXE（体积更大、启动稍慢）。

发布新版本（把 onedir 打成 Release 资产并上传）：

```bat
.venv\Scripts\python.exe tools\package_release.py 1.2.0
.venv\Scripts\python.exe tools\publish_release.py 1.2.0 "更新说明"
```

`package_release.py` 在 `release\` 下生成 `MultiRegionDownloader_v<版本>.zip`（含 exe 与 `_internal`，供自动更新使用）、`MultiRegionDownloader_Source_v<版本>.zip`，并在 `release\` 里还留着上一版安装包时顺带生成增量补丁 `MultiRegionDownloader_Patch_v<新版本>_from_<旧版本>.zip`（只含改动文件）；`publish_release.py` 用 GitHub 令牌创建/更新 Release 并上传这些包。

## 十、测试

自动化脚本位于 `tests\`，每个脚本都可直接用 venv 运行，退出码 0 表示通过：

```bat
.venv\Scripts\python.exe tests\smoke_v2_pages.py
.venv\Scripts\python.exe tests\test_devices_android.py
.venv\Scripts\python.exe tests\test_install_windows.py
.venv\Scripts\python.exe tests\test_stats_backup.py
.venv\Scripts\python.exe tests\test_parser_guard.py
.venv\Scripts\python.exe tests\test_export_csv.py
.venv\Scripts\python.exe tests\fault_injection_proxy_loss.py
.venv\Scripts\python.exe tests\test_real_download_device.py
```

详细结果、环境与未完成项见 `docs\TEST_REPORT.md` 与交付包中的 `测试报告.pdf`。

## 十一、目录结构

```
MultiRegionDownloader/
├── main.py / init_db.py / requirements.txt / build.bat / build_onefile.bat
├── app/
│   ├── ui/          页面、对话框、主题、事件桥
│   ├── core/        出口验证、任务模型
│   ├── proxy/       解析、检测、采集、导入
│   ├── downloader/  下载引擎与调度
│   ├── geoip/       IP 归属地查询与地区库
│   ├── devices/     ADB 与设备管理
│   ├── testing/     Windows/Android 安装测试
│   ├── database/    schema、迁移、仓储、备份
│   ├── security/    密码加密、URL 校验
│   └── utils/       日志、导出、通用工具
├── resources/       图标与样式
├── tests/           自动化测试与测试替身
├── data/            运行数据库（首次启动生成）
├── logs/            运行日志
└── docs/            测试报告、截图
```

## 十二、已知限制

1. 公开代理无法保证区县级覆盖；临泉/颍上/颍州暂无真实可验证节点。
2. 本机无 adb、无 Android 设备，Android 真机/模拟器验收未完成。
3. Windows 安装测试未用真实商业安装包验证，使用自建无害安装器验证链路。
4. IP 归属地库以市级为主，区县级结果取决于所用 IP 库；软件只按实际返回精度标注。
5. 第三方独立用户统计需要你提供授权后台接口，否则不显示数字。
