"""应用服务容器：统一装配数据库、地理查询、验证器、检测器、采集器、下载调度。"""
from __future__ import annotations

import logging

from app.config import DEFAULT_SETTINGS
from app.core.verify import ExitVerifier
from app.database.db import Database
from app.database.repository import Repository
from app.devices.manager import DeviceManager
from app.downloader.manager import DownloadManager
from app.geoip.service import GeoService
from app.proxy.collector import ProxyCollector
from app.proxy.tester import ProxyTester
from app.testing.service import InstallTestService

logger = logging.getLogger(__name__)


class Services:
    def __init__(self, db_path=None) -> None:
        self.db = Database(db_path) if db_path else Database()
        self.repo = Repository(self.db)
        self.geo = GeoService(self.repo, self.repo.get_int("geo_cache_ttl_hours", 168))
        self.verifier = ExitVerifier(self.repo, self.geo)
        self.tester = ProxyTester(self.repo, self.verifier)
        self.collector = ProxyCollector(self.repo, self.tester)
        self.downloads = DownloadManager(self.repo, self.verifier)
        self.devices = DeviceManager(self.repo)
        self.installs = InstallTestService(self.repo, self.devices)
        self.repo.reset_interrupted_tasks()
        try:
            self.devices.ensure_local_device()
        except Exception:
            logger.exception("登记本机测试设备失败")
        logger.info("服务已初始化，数据库：%s", self.db.path)

    @property
    def settings(self) -> dict[str, str]:
        return self.repo.all_settings()

    def apply_settings(self) -> None:
        self.geo.reload_settings()
        level = self.repo.get_setting("log_level", DEFAULT_SETTINGS["log_level"])
        logging.getLogger().setLevel(getattr(logging, level.upper(), logging.INFO))

    def shutdown(self, timeout: float = 5.0) -> None:
        try:
            self.downloads.shutdown(timeout)
        finally:
            self.db.close()
