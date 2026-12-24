"""安装测试页：把已下载的 EXE/MSI/APK 安装到指定测试设备，记录安装、启动、卸载结果。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.services import Services
from app.testing.windows_install import detect_file_type, file_sha256, file_version
from app.ui.async_task import AsyncRunner
from app.ui.widgets import Card, LogView, PageHeader, make_item
from app.utils.helpers import format_bytes, now_iso

FILE_TYPE_LABELS = {"exe": "EXE", "msi": "MSI", "apk": "APK", "other": "其它"}


class InstallTestPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.installs = services.installs
        self._active_record: int | None = None
        self._tasks: list[dict] = []
        self.runner = AsyncRunner(self)
        self.runner.succeeded.connect(self._on_action_done)
        self.runner.failed.connect(self._on_action_failed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(12)
        layout.addWidget(PageHeader(
            "安装测试",
            "安装操作必须由你确认后才会执行；软件不会自动安装、不会绕过系统安全提示，"
            "也不会伪造安装或启动结果。",
        ))

        setup = Card()
        title = QLabel("选择下载任务与测试设备")
        title.setObjectName("sectionTitle")
        setup.body.addWidget(title)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("下载任务"))
        self.task_combo = QComboBox()
        self.task_combo.setMinimumWidth(360)
        self.task_combo.currentIndexChanged.connect(self._on_task_changed)
        row1.addWidget(self.task_combo, 1)
        row1.addWidget(QLabel("测试设备"))
        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(260)
        row1.addWidget(self.device_combo, 1)
        setup.body.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("安装文件"))
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("下载完成后会自动填入；也可手动选择本地 EXE / MSI / APK")
        row2.addWidget(self.path_edit, 1)
        btn_browse = QPushButton("浏览…")
        btn_browse.clicked.connect(self._browse)
        row2.addWidget(btn_browse)
        setup.body.addLayout(row2)

        self.file_info = QLabel("尚未选择文件。")
        self.file_info.setObjectName("muted")
        self.file_info.setWordWrap(True)
        setup.body.addWidget(self.file_info)

        row3 = QHBoxLayout()
        row3.addWidget(QLabel("安装参数"))
        self.args_edit = QLineEdit()
        self.args_edit.setPlaceholderText("可选，例如 MSI 的 /qn（会原样传给安装程序，请自行确认含义）")
        row3.addWidget(self.args_edit, 1)
        row3.addWidget(QLabel("APK 包名"))
        self.package_edit = QLineEdit()
        self.package_edit.setPlaceholderText("留空则安装后自动对比包列表")
        self.package_edit.setMaximumWidth(240)
        row3.addWidget(self.package_edit)
        setup.body.addLayout(row3)

        row4 = QHBoxLayout()
        self.btn_install = QPushButton("安装到设备")
        self.btn_install.setObjectName("primary")
        self.btn_install.clicked.connect(self._install)
        self.btn_launch = QPushButton("启动检测")
        self.btn_launch.clicked.connect(self._launch)
        self.btn_uninstall = QPushButton("卸载测试")
        self.btn_uninstall.clicked.connect(self._uninstall)
        for b in (self.btn_install, self.btn_launch, self.btn_uninstall):
            row4.addWidget(b)
        row4.addStretch(1)
        setup.body.addLayout(row4)

        row5 = QHBoxLayout()
        row5.addWidget(QLabel("已安装程序/卸载程序路径"))
        self.launch_path = QLineEdit()
        self.launch_path.setPlaceholderText("启动检测与卸载测试使用（Windows 必填）")
        row5.addWidget(self.launch_path, 1)
        btn_launch_path = QPushButton("选择…")
        btn_launch_path.clicked.connect(self._browse_launch_path)
        row5.addWidget(btn_launch_path)
        setup.body.addLayout(row5)
        layout.addWidget(setup)

        log_card = Card()
        log_title = QLabel("执行输出")
        log_title.setObjectName("sectionTitle")
        log_card.body.addWidget(log_title)
        self.log = LogView()
        self.log.setMaximumHeight(130)
        log_card.body.addWidget(self.log)
        layout.addWidget(log_card)

        table_card = Card()
        table_title = QLabel("安装测试记录")
        table_title.setObjectName("sectionTitle")
        table_card.body.addWidget(table_title)
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(
            ["时间", "软件", "设备", "类型", "安装", "启动", "卸载", "文件 SHA-256", "消息"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.itemSelectionChanged.connect(self._on_record_selected)
        for i, width in enumerate((140, 180, 160, 58, 150, 150, 150, 210, 260)):
            self.table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Interactive)
            self.table.setColumnWidth(i, width)
        table_card.body.addWidget(self.table, 1)
        layout.addWidget(table_card, 1)

        self.refresh_tasks()
        self.refresh_devices()
        self.refresh_records()

    # ------------------------------------------------------------ 数据刷新
    def refresh_tasks(self) -> None:
        self._tasks = [t for t in self.repo.list_tasks() if t["state"] == "completed"]
        self.task_combo.blockSignals(True)
        self.task_combo.clear()
        for task in self._tasks:
            label = f"#{task['id']} {task.get('software_name') or task['filename']} · {task['filename']}"
            self.task_combo.addItem(label, task["id"])
        self.task_combo.blockSignals(False)
        if self._tasks:
            self._on_task_changed()
        else:
            self.file_info.setText("还没有已完成的下载任务；请先在「下载管理」完成一次下载。")

    def refresh_devices(self) -> None:
        self.device_combo.clear()
        for device in self.repo.list_devices():
            label = f"{device['name']} · {device['platform']} · {device['status']}"
            self.device_combo.addItem(label, device["id"])

    def refresh_records(self) -> None:
        rows = self.repo.list_installs(limit=100)
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            self.table.setItem(index, 0, make_item(row.get("created_at") or "-"))
            self.table.setItem(index, 1, make_item(row.get("software_name") or "-"))
            self.table.setItem(index, 2, make_item(row.get("device_name") or "-"))
            self.table.setItem(index, 3, make_item(FILE_TYPE_LABELS.get(row.get("file_type"), row.get("file_type"))))
            self.table.setItem(index, 4, make_item(
                "成功" if row.get("install_ok") else "失败",
                color="#4ADE80" if row.get("install_ok") else "#F87171",
                tooltip=row.get("install_message"),
            ))
            launch = "-" if row.get("launch_ok") is None else ("成功" if row.get("launch_ok") else "失败")
            self.table.setItem(index, 5, make_item(
                launch, tooltip=row.get("launch_message"),
                color=("#4ADE80" if row.get("launch_ok") else "#F87171") if row.get("launch_ok") is not None else None,
            ))
            uninstall = "-" if row.get("uninstall_ok") is None else ("成功" if row.get("uninstall_ok") else "失败")
            self.table.setItem(index, 6, make_item(
                uninstall, tooltip=row.get("uninstall_message"),
                color=("#4ADE80" if row.get("uninstall_ok") else "#F87171") if row.get("uninstall_ok") is not None else None,
            ))
            self.table.setItem(index, 7, make_item((row.get("file_sha256") or "-")[:16] + "…"
                                                   if row.get("file_sha256") else "-"))
            self.table.setItem(index, 8, make_item(row.get("install_message") or "-"))
            self.table.item(index, 0).setData(Qt.UserRole, row["id"])

    # ------------------------------------------------------------ 选择
    def _current_task(self) -> dict | None:
        task_id = self.task_combo.currentData()
        return next((t for t in self._tasks if t["id"] == task_id), None)

    def _on_task_changed(self) -> None:
        task = self._current_task()
        if not task:
            return
        path = Path(task["save_dir"]) / task["filename"]
        self.path_edit.setText(str(path))
        self.package_edit.clear()
        self._set_file_info(path)

    def _set_file_info(self, path: Path) -> None:
        if not path.exists():
            self.file_info.setText(f"文件尚不存在：{path}")
            return
        try:
            sha = file_sha256(path)
        except OSError as exc:
            self.file_info.setText(f"读取文件失败：{exc}")
            return
        ftype = detect_file_type(path)
        size = path.stat().st_size
        version = file_version(path) or "未读取到"
        self.file_info.setText(
            f"软件 {path.stem} · 版本 {version} · 类型 {FILE_TYPE_LABELS.get(ftype, ftype)} · "
            f"大小 {format_bytes(size)} · SHA-256 {sha} · 路径 {path}"
        )

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择安装文件", str(self.path_edit.text() or ""), "安装包 (*.exe *.msi *.apk);;所有文件 (*)"
        )
        if path:
            self.path_edit.setText(path)
            self._set_file_info(Path(path))

    def _browse_launch_path(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择已安装的程序或卸载程序", "", "程序 (*.exe);;所有文件 (*)")
        if path:
            self.launch_path.setText(path)

    def _on_record_selected(self) -> None:
        items = self.table.selectedItems()
        if not items:
            return
        row = items[0].row()
        self._active_record = self.table.item(row, 0).data(Qt.UserRole)

    # ------------------------------------------------------------ 动作
    def _device(self) -> dict | None:
        device_id = self.device_combo.currentData()
        return self.repo.get_device(device_id) if device_id else None

    def _install(self) -> None:
        if self.runner.busy:
            return
        task = self._current_task()
        device = self._device()
        path = Path(self.path_edit.text().strip())
        if not task:
            QMessageBox.warning(self, "缺少任务", "请先在「下载管理」完成一个下载任务。")
            return
        if not device:
            QMessageBox.warning(self, "缺少设备", "请选择测试设备；Windows 本机会自动登记，Android 需先扫描连接。")
            return
        if not path.exists():
            QMessageBox.warning(self, "文件不存在", f"找不到安装文件：{path}\n请确认下载已完成。")
            return
        ftype = detect_file_type(path)
        if ftype in ("exe", "msi") and device["platform"] != "Windows":
            QMessageBox.warning(self, "设备不匹配", "EXE/MSI 只能安装到 Windows 测试设备。")
            return
        if ftype == "apk" and device["platform"] != "Android":
            QMessageBox.warning(self, "设备不匹配", "APK 只能安装到 Android 测试设备。")
            return
        if ftype not in ("exe", "msi", "apk"):
            QMessageBox.warning(self, "不支持", "只支持 EXE / MSI / APK 安装测试。")
            return
        if ftype == "apk" and device.get("status") != "online":
            QMessageBox.warning(self, "设备不在线", "Android 设备当前不在线，请先在「Android 测试设备」扫描或连接。")
            return
        answer = QMessageBox.question(
            self, "确认安装",
            f"即将在「{device['name']}」上安装：\n{path.name}\n\n"
            "这是你下载的文件，安装过程可能弹出系统安装向导或安全提示。是否继续？",
        )
        if answer != QMessageBox.Yes:
            self.log.append_line("用户取消了安装", "warning")
            return
        self._set_busy(True, "正在安装，请按安装向导操作…")
        self.log.append_line(f"开始安装 {path.name} → {device['name']}")
        task_id, device_id = task["id"], device["id"]
        extra = self.args_edit.text().strip()
        package = self.package_edit.text().strip()

        def action():
            if ftype == "apk":
                return ("apk_install", self.installs.install_apk(task_id, device_id, str(path), package))
            return ("win_install", self.installs.install_windows(task_id, device_id, str(path), extra))

        self.runner.start(action)

    def _launch(self) -> None:
        if self.runner.busy:
            return
        record = self._active_record or (self.repo.list_installs(1) or [{}])[0].get("id")
        if not record:
            QMessageBox.information(self, "没有记录", "请先完成一次安装，或在下方记录中选择一条。")
            return
        device = self._device()
        package = self.package_edit.text().strip()
        launch_path = self.launch_path.text().strip()

        def action():
            row = self._record(record)
            if row["file_type"] == "apk":
                pkg = package or (row.get("package_name") or "")
                if not pkg:
                    raise ValueError("缺少 APK 包名：请填写包名（安装成功时也会自动识别）。")
                return ("apk_launch", self.installs.launch_apk(record, pkg))
            if not launch_path:
                raise ValueError("请先选择已安装程序的路径，再进行启动检测。")
            return ("win_launch", self.installs.launch_windows(record, launch_path))

        self._set_busy(True, "正在启动并观察进程…")
        self.runner.start(action)

    def _uninstall(self) -> None:
        if self.runner.busy:
            return
        record = self._active_record
        if not record:
            QMessageBox.information(self, "没有记录", "请先在下方记录中选择一条安装记录。")
            return
        row = self._record(record)
        if QMessageBox.question(self, "确认卸载", f"即将执行卸载：{row.get('software_name')}。继续？") != QMessageBox.Yes:
            return
        launch_path = self.launch_path.text().strip()
        package = self.package_edit.text().strip()

        def action():
            if row["file_type"] == "apk":
                pkg = package or (row.get("package_name") or "")
                if not pkg:
                    raise ValueError("缺少包名，无法卸载。")
                return ("apk_uninstall", self.installs.uninstall_apk(record, pkg))
            if not launch_path:
                raise ValueError("请先选择卸载程序路径（Windows 卸载测试需要）。")
            return ("win_uninstall", self.installs.uninstall_windows(record, launch_path))

        self._set_busy(True, "正在执行卸载…")
        self.runner.start(action)

    # ------------------------------------------------------------ 结果
    def _on_action_done(self, payload) -> None:
        self._set_busy(False)
        kind, result = payload
        outcome = result.get("outcome")
        message = getattr(outcome, "message", str(outcome))
        level = "success" if getattr(outcome, "ok", False) else "error"
        self.log.append_line(f"{kind}：{message}", level)
        self.log.append_line(f"记录时间 {now_iso()}", "info")
        if kind == "apk_install" and getattr(outcome, "package", None):
            self.package_edit.setText(outcome.package)
        if result.get("record_id"):
            self._active_record = result["record_id"]
        self.refresh_records()
        stats = "成功" if getattr(outcome, "ok", False) else "失败"
        QMessageBox.information(self, "执行结果", f"{stats}：{message}")

    def _on_action_failed(self, message: str) -> None:
        self._set_busy(False)
        self.log.append_line(f"执行失败：{message}", "error")
        QMessageBox.warning(self, "执行失败", message)

    def _set_busy(self, busy: bool, hint: str = "") -> None:
        for b in (self.btn_install, self.btn_launch, self.btn_uninstall):
            b.setEnabled(not busy)
        if hint:
            self.file_info.setText(hint)

    def _record(self, record_id: int) -> dict:
        row = self.repo.db.query_one("SELECT * FROM install_records WHERE id=?", (record_id,))
        return dict(row) if row else {}

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_tasks()
        self.refresh_devices()
        self.refresh_records()
