"""导出工具：下载记录 CSV（UI 与测试共用同一份实现）。"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Iterable

HISTORY_COLUMNS = [
    "软件名称", "文件名", "下载URL", "文件大小(字节)", "开始时间", "结束时间",
    "代理节点", "出口IP", "归属地", "测试设备", "安装状态", "平均速度(KB/s)",
    "结果", "校验结果", "SHA-256", "保存路径", "要求地区",
]


def history_rows(records: Iterable[dict[str, Any]]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for record in records:
        rows.append([
            record.get("software_name") or "",
            record.get("filename") or "",
            record.get("url") or "",
            record.get("file_size") or 0,
            record.get("start_time") or "",
            record.get("end_time") or "",
            record.get("proxy_label") or "",
            record.get("exit_ip") or "",
            record.get("geo_summary") or "",
            record.get("device_name") or "",
            record.get("install_state") or "none",
            round(float(record.get("avg_speed_bps") or 0) / 1024, 1),
            record.get("result") or "",
            record.get("verify_result") or "",
            record.get("sha256") or "",
            record.get("save_path") or "",
            record.get("req_region") or "",
        ])
    return rows


def export_history_csv(records: Iterable[dict[str, Any]], path: str | Path) -> int:
    rows = history_rows(records)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(HISTORY_COLUMNS)
        writer.writerows(rows)
    return len(rows)


STATS_SECTIONS = ("指标口径", "下载统计", "安装统计", "设备统计", "地区分布", "出口分布", "设备安装分布")


def export_stats_csv(repo, path: str | Path) -> int:
    """导出数据统计（多段 CSV，便于人工核对每类指标的口径）。"""
    summary = repo.statistics_summary()
    rows: list[list[Any]] = []

    rows.append(["指标口径"])
    rows.append(["指标", "定义", "当前值"])
    rows.append(["下载请求", "每个下载任务产生的一条下载历史", summary["downloads"]["total"]])
    rows.append(["下载成功", "结果为 成功/completed 的下载历史", summary["downloads"]["completed"]])
    rows.append(["下载失败", "结果为 失败/failed 的下载历史", summary["downloads"]["failed"]])
    rows.append(["下载文件数", "按保存路径去重的文件数量", len({
        h.get("save_path") for h in repo.list_history(limit=100000) if h.get("save_path")
    })])
    rows.append(["安装事件", "install_records 记录数", summary["installs"]["total"]])
    rows.append(["安装成功", "install_ok=1", summary["installs"]["ok"]])
    rows.append(["安装失败", "install_ok=0", summary["installs"]["failed"]])
    rows.append(["启动成功", "launch_ok=1", summary["installs"]["launched"]])
    rows.append(["测试设备", "test_devices 记录数（Windows+Android）",
                 summary["devices"]["windows"] + summary["devices"]["android"]])
    rows.append(["独立测试环境", "test_sessions 记录数（任务+设备+出口的绑定）", summary["sessions"]["total"]])
    rows.append(["第三方独立用户", "必须由开发者授权后台接口返回；本软件不会估算",
                 repo.get_setting("stats_api_independent_users") or "未接入/未验证"])
    rows.append([])

    rows.append(["地区分布", "地区", "下载次数"])
    for item in summary["by_region"]:
        rows.append(["", item.get("region"), item.get("cnt")])
    rows.append([])

    rows.append(["出口 IP 分布", "出口 IP", "下载次数"])
    for item in summary["by_exit"]:
        rows.append(["", item.get("exit_ip"), item.get("cnt")])
    rows.append([])

    rows.append(["设备安装分布", "设备", "安装记录数"])
    for item in summary["by_device"]:
        rows.append(["", item.get("device"), item.get("cnt")])

    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        csv.writer(fh).writerows(rows)
    return len(rows)
