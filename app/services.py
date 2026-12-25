"""应用服务容器：统一装配数据库、地理查询、验证器、检测器、采集器、下载调度。"""
from __future__ import annotations

import logging

from app.config import BASE_DIR, DEFAULT_SETTINGS
from app.core.verify import ExitVerifier
from app.database.db import Database
from app.database.repository import Repository
from app.devices.manager import DeviceManager
from app.downloader.manager import DownloadManager
from app.geoip.service import GeoService
from app.netguard.audit import AuditWriter
from app.netguard.lease import LeaseManager
from app.netguard.providers import ProviderRegistry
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
        self.audit = AuditWriter(self.repo)
        self.audit.start()
        from app.netguard.policy import NetGuard

        self.netguard = NetGuard(self.repo, self.verifier, audit=self.audit.submit)
        self.leases = LeaseManager(self.repo, self.verifier, audit=self.audit.submit)
        self.providers = ProviderRegistry(self.repo)
        self.tester = ProxyTester(self.repo, self.verifier)
        self.collector = ProxyCollector(self.repo, self.tester)
        self.downloads = DownloadManager(self.repo, self.verifier, leases=self.leases)
        self.devices = DeviceManager(self.repo)
        self.installs = InstallTestService(self.repo, self.devices)
        self.project_root = str(BASE_DIR)
        self.browser = None
        self._init_browser()
        self.virtual_devices = None
        self.resources = None
        self._init_virtual_devices()
        self.repo.reset_interrupted_tasks()
        try:
            self.devices.ensure_local_device()
        except Exception:
            logger.exception("登记本机测试设备失败")
        try:
            self.leases.sweep()
            if self.repo.get_bool("lease_prefetch_enabled", True):
                self.leases.start_prefetch()
        except Exception:
            logger.exception("启动租约预取失败")
        logger.info("服务已初始化，数据库：%s", self.db.path)

    def _init_browser(self) -> None:
        """浏览器依赖 Qt WebEngine，按需导入，避免无 GUI 场景也被拖进来。"""
        try:
            from app.browser.session import BrowserManager

            self.browser = BrowserManager(self.repo, self.leases, self.verifier, self.geo,
                                          audit=self.audit.submit)
        except Exception:
            logger.exception("初始化内置浏览器失败（浏览器功能将不可用）")
            self.browser = None

    def _init_virtual_devices(self) -> None:
        """Android 虚拟设备管理器与资源中心（不依赖 Qt，可在无界面环境装配）。"""
        try:
            from app.android.manager import VirtualDeviceManager
            from app.resources.center import ResourceCenter

            self.resources = ResourceCenter(self.repo, self.project_root)
            self.virtual_devices = VirtualDeviceManager(
                self.repo, self.leases, self.project_root, audit=self.audit.submit)
            self.virtual_devices.reconcile()
            self.resources.start_sampler(running_devices=self.virtual_devices.running_count)
        except Exception:
            logger.exception("初始化虚拟设备管理器失败（虚拟手机功能将不可用）")
            self.virtual_devices = None

    @property
    def settings(self) -> dict[str, str]:
        return self.repo.all_settings()

    def apply_settings(self) -> None:
        self.geo.reload_settings()
        level = self.repo.get_setting("log_level", DEFAULT_SETTINGS["log_level"])
        logging.getLogger().setLevel(getattr(logging, level.upper(), logging.INFO))

    def shutdown(self, timeout: float = 5.0) -> None:
        try:
            if self.resources is not None:
                try:
                    self.resources.stop_sampler()
                except Exception:
                    pass
            if self.virtual_devices is not None:
                try:
                    self.virtual_devices.shutdown()
                except Exception:
                    logger.exception("关闭虚拟设备失败")
            if self.browser is not None:
                try:
                    self.browser.close_all()
                except Exception:
                    logger.exception("关闭浏览器会话失败")
            self.downloads.shutdown(timeout)
        finally:
            try:
                self.leases.stop_prefetch()
            except Exception:
                logger.exception("停止租约预取失败")
            try:
                self.leases.release_all(state="released")
            except Exception:
                logger.exception("释放剩余租约失败")
            try:
                self.audit.stop()
            except Exception:
                logger.exception("停止网络审计失败")
            self.db.close()
