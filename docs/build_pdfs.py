"""用 Qt 的 QTextDocument 渲染中文 PDF（使用说明、测试报告）。

用法：python docs/build_pdfs.py
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QMarginsF, QRect, QRectF, QSizeF, Qt, QUrl
from PySide6.QtGui import (
    QColor, QFont, QPageLayout, QPageSize, QPainter, QPdfWriter, QPixmap,
    QTextCursor, QTextDocument,
)
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
SHOTS = DOCS / "screenshots"

COVER = """
<h1 style="font-size:30pt; color:#1D4ED8;">{title}</h1>
<p style="font-size:13pt; color:#334155;">MultiRegionDownloader v1.1.1</p>
<p style="font-size:11pt; color:#475569;">
真实公网出口 IP · 独立代理绑定 · Windows / Android 安装测试 · 可追溯统计
</p>
<hr>
<p style="font-size:10.5pt; color:#475569;">
文档版本：v1.1.1　生成日期：2026-12-24<br>
适用系统：Windows 11 64 位<br>
说明：本文档中的测试结论均来自实际运行；受外部资源限制的项已明确标注。
</p>
<p><img src="{hero}" width="480"></p>
<p style="page-break-before:always;"></p>
"""

STYLE = """
body { font-family: 'Microsoft YaHei UI', 'Microsoft YaHei', sans-serif; font-size: 10.5pt; color: #1F2937; }
h1 { font-size: 20pt; color: #1D4ED8; }
h2 { font-size: 15pt; color: #1E3A8A; margin-top: 14pt; }
h3 { font-size: 12pt; color: #2563EB; }
p { line-height: 1.45; }
li { line-height: 1.4; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0; }
th { background: #E8EEFB; color: #1E3A8A; border: 1px solid #C7D2FE; padding: 5pt; }
td { border: 1px solid #DBE3F0; padding: 5pt; }
code, pre { font-family: 'Consolas', monospace; font-size: 9pt; background: #F3F5F9; }
blockquote { color: #475569; }
"""


def build(markdown_path: Path, title: str, subtitle: str, output: Path, extra_images: list[tuple[str, Path]] | None = None) -> None:
    writer = QPdfWriter(str(output))
    writer.setPageSize(QPageSize(QPageSize.A4))
    layout = QPageLayout(
        QPageSize(QPageSize.A4), QPageLayout.Portrait,
        QMarginsF(14, 14, 14, 14), QPageLayout.Millimeter,
    )
    writer.setPageLayout(layout)
    writer.setResolution(300)
    writer.setTitle(title)

    page_w, page_h = writer.width(), writer.height()
    margin = int(14 / 25.4 * 300)
    scale = 300 / 72  # QTextDocument 以 72dpi 点为单位排版
    content_w_pt = (page_w - margin * 2) / scale
    content_h_pt = (page_h - margin * 2) / scale

    document = QTextDocument()
    document.setDefaultFont(QFont("Microsoft YaHei UI", 10))
    document.setBaseUrl(QUrl.fromLocalFile(str(DOCS)))
    document.setDefaultStyleSheet(STYLE)
    document.setMarkdown(
        markdown_path.read_text(encoding="utf-8"),
        QTextDocument.MarkdownDialectGitHub,
    )
    document.setPageSize(QSizeF(content_w_pt, content_h_pt))

    cursor = QTextCursor(document)
    cursor.movePosition(QTextCursor.Start)
    cursor.insertHtml(COVER.format(title=title, hero=(SHOTS / "v2_00_home.png").as_uri()))
    document.setPageSize(QSizeF(content_w_pt, content_h_pt))

    painter = QPainter(writer)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)

    page_count = document.pageCount()
    for page in range(page_count):
        if page:
            writer.newPage()
        painter.save()
        painter.translate(margin, margin)
        painter.scale(scale, scale)
        painter.translate(0, -page * content_h_pt)
        document.drawContents(
            painter, QRectF(0, page * content_h_pt, content_w_pt, content_h_pt)
        )
        painter.restore()

    if extra_images:
        content_w = page_w - margin * 2
        title_font = QFont("Microsoft YaHei UI", 9)
        for caption, image in extra_images:
            if not image.exists():
                continue
            writer.newPage()
            painter.setPen(QColor("#1E3A8A"))
            title_font.setPointSize(12)
            title_font.setBold(True)
            painter.setFont(title_font)
            painter.drawText(
                QRect(margin, margin, content_w, 60), Qt.AlignLeft | Qt.AlignVCenter, subtitle
            )
            painter.setPen(QColor("#475569"))
            title_font.setPointSize(9)
            title_font.setBold(False)
            painter.setFont(title_font)
            painter.drawText(
                QRect(margin, margin + 60, content_w, 50), Qt.AlignLeft | Qt.AlignVCenter, caption
            )
            pixmap = QPixmap(str(image))
            scaled = pixmap.scaledToWidth(content_w, Qt.SmoothTransformation)
            painter.drawPixmap(margin, margin + 130, scaled)

    painter.end()
    print(f"{output.name}: {output.stat().st_size // 1024} KB")


def main() -> int:
    app = QApplication(sys.argv)
    shots = [
        ("首页：8 张指标卡、真实出口检测、地区速查、最近下载/测试记录", SHOTS / "v2_00_home.png"),
        ("下载管理：任务与独立代理、出口 IP、测试设备、安装状态", SHOTS / "v2_01_downloads.png"),
        ("IP 节点管理：真实归属地、精度、延迟与可用状态", SHOTS / "v2_02_nodes.png"),
        ("地区管理：四级筛选、地区分布与零结果提示", SHOTS / "v2_05_region.png"),
        ("Windows / Android 测试设备", SHOTS / "v2_06_windows.png"),
        ("Android 测试设备：ADB 状态与设备列表", SHOTS / "v2_07_android.png"),
        ("安装测试：文件信息、二次确认、安装/启动/卸载记录", SHOTS / "v2_08_install.png"),
        ("数据统计：区分请求、文件、安装、设备、独立测试环境", SHOTS / "v2_09_stats.png"),
        ("软件设置：主题、ADB、备份恢复、操作日志", SHOTS / "v2_11_settings.png"),
        ("浅色主题抽查", SHOTS / "v2_light_home.png"),
        ("手机屏幕：左侧设备信息、右侧手机桌面，每次打开随机一台机型", SHOTS / "phone_home.png"),
        ("手机屏幕「关于手机」：17 项机型与硬件参数", SHOTS / "phone_settings.png"),
        ("换一台设备：机型、壁纸与硬件参数一起变化", SHOTS / "phone_roll.png"),
        ("软件设置：启动时打开手机屏幕、软件更新分组与检查更新", SHOTS / "v2_12_settings_update.png"),
    ]

    build(DOCS / "USER_GUIDE.md", "使用说明", "界面与操作示例", ROOT / "使用说明.pdf", shots)
    exe_shots = [
        ("打包版首页：真实库恢复为 60 节点 / 12 可用", SHOTS / "exe_running.png"),
        ("打包版节点页：真实出口 IP、归属地与延迟复测", SHOTS / "exe_node_test.png"),
        ("打包版单任务：代理验证通过并完成下载", SHOTS / "exe_download_start.png"),
        ("打包版三任务：三个不同出口 IP 均完成", SHOTS / "exe_three_tasks.png"),
        ("打包版强制关闭后重开：9 任务 / 9 历史恢复", SHOTS / "exe_reopen.png"),
        ("单文件 EXE 首启：全新库 0 节点 / 0 任务", SHOTS / "single_first_run.png"),
        ("v1.1 打包版启动：手机屏幕窗口自动弹出（iQOO 12）", SHOTS / "v111_exe.png"),
        ("更新对话框：新版本说明、安装包大小、稍后 / 立即更新", SHOTS / "update_dialog.png"),
        ("更新下载完成：进度条 100%、校验通过、等待确认重启", SHOTS / "update_progress.png"),
        ("打包版 v1.1.0 启动后自动发现 v1.1.1 并弹出更新窗口", SHOTS / "e2e_update_prompt.png"),
    ]
    build(DOCS / "TEST_REPORT.md", "测试报告", "测试证据截图",
          ROOT / "测试报告.pdf", shots[:8] + exe_shots)
    print("PDF 生成完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
