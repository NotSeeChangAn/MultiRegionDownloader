"""远程更新模块。"""
from __future__ import annotations

from app.update.updater import (  # noqa: F401
    ReleaseInfo,
    UpdateError,
    apply_patch,
    apply_update,
    check_update,
    download,
    extract,
    is_frozen,
    is_newer,
    launch_apply,
    launch_apply_patch,
    parse_version,
    run_apply_from_argv,
    sha256_of,
)

__all__ = [
    "ReleaseInfo",
    "UpdateError",
    "apply_patch",
    "apply_update",
    "check_update",
    "download",
    "extract",
    "is_frozen",
    "is_newer",
    "launch_apply",
    "launch_apply_patch",
    "parse_version",
    "run_apply_from_argv",
    "sha256_of",
]
