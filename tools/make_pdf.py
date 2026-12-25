"""把 docs 下的 Markdown 转成 PDF（用 Qt 自带的 Markdown 渲染 + QPrinter）。

用法：
    .venv\\Scripts\\python.exe tools\\make_pdf.py                 # 转换默认几份文档
    .venv\\Scripts\\python.exe tools\\make_pdf.py docs\\x.md ...   # 指定文件
输出：与源文件同目录、同名的 .pdf
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# PDF 需要系统字体（offscreen 平台在部分环境拿不到字体，会渲染成方框）
os.environ.setdefault("QT_QPA_PLATFORM", "windows")
ROOT = Path(__file__).resolve().parents[1]

DEFAULT_DOCS = [
    ROOT / "docs" / "最终开发完成报告.md",
    ROOT / "docs" / "完整测试报告.md",
    ROOT / "docs" / "功能验收清单.md",
    ROOT / "docs" / "已知问题与限制.md",
    ROOT / "docs" / "版本更新说明.md",
]


def convert(md_path: Path) -> Path:
    from PySide6.QtGui import QFont, QTextDocument
    from PySide6.QtPrintSupport import QPrinter

    text = md_path.read_text(encoding="utf-8")
    doc = QTextDocument()
    doc.setDefaultFont(QFont("Microsoft YaHei", 10))
    doc.setMarkdown(text)
    doc.setDefaultStyleSheet(
        "body{font-family:'Microsoft YaHei';font-size:10.5pt;line-height:150%;}"
        "h1{font-size:18pt;}h2{font-size:14pt;}h3{font-size:12pt;}"
        "code{font-family:Consolas;}table{border-collapse:collapse;}")
    out = md_path.with_suffix(".pdf")
    printer = QPrinter(QPrinter.HighResolution)
    printer.setOutputFormat(QPrinter.PdfFormat)
    printer.setOutputFileName(str(out))
    printer.setPageSize(printer.pageLayout().pageSize())
    doc.print_(printer)
    print(f"[PDF] {out.name}  {out.stat().st_size / 1024:.0f} KB")
    return out


def main() -> int:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    targets = [Path(p) for p in sys.argv[1:]] or DEFAULT_DOCS
    made = []
    for path in targets:
        if not path.exists():
            print(f"[跳过] 不存在：{path}")
            continue
        made.append(convert(path))
    app.quit()
    print(f"完成 {len(made)} 份")
    return 0 if made else 1


if __name__ == "__main__":
    sys.exit(main())
