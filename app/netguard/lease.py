"""租约管理：把「代理节点」变成「有主、有出口、可回收的独占租约」。

设计要点（与规格书第 9 章一致）
- 独占默认按**实际出口 IP** 去重：两个不同节点若出口相同，也不会同时被分配。
- 失败节点进入冷却（默认 10 分钟），避免反复撞死节点。
- 预取池：预热 / 可用 / 已分配 / 已释放 / 失败 / 过期 六种状态，取用 O(1)。
- 任何异常路径都不会退化为直连：拿不到租约就抛 ``LeaseUnavailable``。
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from app.core.region import RegionQuery, match_geo, node_matches
from app.geoip.model import GeoInfo
from app.proxy.model import ProxyNode
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)

SUPPORTED_PROTOCOLS = ("http", "https", "socks5")


class LeaseUnavailable(RuntimeError):
    """无法分配租约（无可用节点 / 全部被占用 / 验证失败）。"""


@dataclass
class Lease:
    id: str
    owner_type: str
    owner_id: str
    bind_key: str | None
    node_id: int | None
    proxy_url: str
    exit_ip: str | None = None
    ip_version: int | None = None
    geo: GeoInfo | None = None
    state: str = "pending"
    exclusive: bool = True
    warning: str | None = None
    created_at: str = now_iso()
    node_name: str = ""

    def geo_text(self) -> str:
        return self.geo.text() if self.geo else "未知"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "owner_type": self.owner_type, "owner_id": self.owner_id,
            "bind_key": self.bind_key, "node_id": self.node_id, "node_name": self.node_name,
            "exit_ip": self.exit_ip, "ip_version": self.ip_version, "state": self.state,
            "geo": self.geo_text(), "warning": self.warning, "created_at": self.created_at,
        }


def _signature(query: RegionQuery | None, protocols: Sequence[str] | None) -> str:
    q = query or RegionQuery()
    return "|".join([
        q.country or "", q.province or "", q.city or "", q.district or "",
        ",".join(sorted(protocols or SUPPORTED_PROTOCOLS)),
    ])


class LeaseManager:
    def __init__(self, repo, verifier, *, audit=None) -> None:
        self.repo = repo
        self.verifier = verifier
        self.audit = audit
        self._lock = threading.RLock()
        self._cooldown: dict[int, tuple[float, str]] = {}
        self._pool: dict[str, list[Lease]] = {}
        self._wanted: dict[str, tuple[RegionQuery, tuple[str, ...]]] = {}
        self._prefetch_stop = threading.Event()
        self._prefetch_thread: threading.Thread | None = None
        self._stats = {"acquired": 0, "released": 0, "failed": 0, "pool_hits": 0}

    # ------------------------------------------------------------ 参数
    def _setting_int(self, key: str, default: int) -> int:
        try:
            return int(self.repo.get_int(key, default))
        except Exception:
            return default

    def _setting_bool(self, key: str, default: bool) -> bool:
        try:
            return self.repo.get_bool(key, default)
        except Exception:
            return default

    @property
    def exclusive(self) -> bool:
        return self._setting_bool("lease_exclusive", True)

    @property
    def dedupe_exit_ip(self) -> bool:
        return self._setting_bool("lease_dedupe_exit_ip", True)

    # ------------------------------------------------------------ 冷却
    def _in_cooldown(self, node_id: int) -> bool:
        with self._lock:
            item = self._cooldown.get(node_id)
            if not item:
                return False
            until, _ = item
            if until <= time.time():
                self._cooldown.pop(node_id, None)
                return False
            return True

    def mark_failed(self, node_id: int, reason: str = "") -> None:
        minutes = max(1, self._setting_int("lease_fail_cooldown_min", 10))
        with self._lock:
            self._cooldown[node_id] = (time.time() + minutes * 60, reason)
            self._stats["failed"] += 1
        logger.info("节点 %s 进入冷却 %s 分钟：%s", node_id, minutes, reason)

    def cooldown_snapshot(self) -> dict[int, str]:
        now = time.time()
        with self._lock:
            return {nid: reason for nid, (until, reason) in self._cooldown.items() if until > now}

    def clear_cooldown(self, node_id: int | None = None) -> int:
        """解除冷却（手动“重试该节点”）。不传 node_id 则全部解除。"""
        with self._lock:
            if node_id is None:
                n = len(self._cooldown)
                self._cooldown.clear()
                return n
            return 1 if self._cooldown.pop(int(node_id), None) else 0

    # ------------------------------------------------------------ 取用
    def acquire(
        self,
        owner_type: str,
        owner_id: str,
        *,
        bind_key: str | None = None,
        query: RegionQuery | None = None,
        protocols: Sequence[str] | None = None,
        exclude_exit_ips: Iterable[str] = (),
        exclude_node_ids: Iterable[int] = (),
        wait_ms: int = 1500,
        verify: bool = True,
        prefer_node_id: int | None = None,
        only_node_id: int | None = None,
    ) -> Lease:
        signature = _signature(query, protocols)
        banned_ips = {ip for ip in exclude_exit_ips if ip}
        banned_nodes = {int(n) for n in exclude_node_ids}

        # 1) 预取池命中（池内对象已验过出口）
        lease = self._pop_pool(signature, banned_ips, banned_nodes)
        if lease is not None:
            return self._bind(lease, owner_type, owner_id, bind_key)

        deadline = time.time() + max(0, wait_ms) / 1000.0
        attempt = 0
        tries = max(1, self._setting_int("lease_acquire_max_tries", 4))
        timeout = float(self._setting_int("lease_probe_timeout_sec", 8))
        active_by_node = self.repo.active_leases_by_node() if self.exclusive else {}
        active_ips = self._active_exit_ips() if self.dedupe_exit_ip else set()

        candidates = self._candidates(query, protocols, banned_nodes, only_node_id=only_node_id)
        if prefer_node_id:
            candidates.sort(key=lambda n: (n.id != prefer_node_id, n.latency_ms or 99999))
        for node in candidates:
            if attempt >= tries:
                break
            if self.exclusive and active_by_node.get(node.id, 0) > 0:
                continue
            if self._in_cooldown(node.id):
                continue
            if node.exit_ip and node.exit_ip in banned_ips:
                continue
            if self.dedupe_exit_ip and node.exit_ip and node.exit_ip in active_ips:
                continue
            attempt += 1
            try:
                lease = self._make_lease(node, owner_type, owner_id, bind_key, query,
                                         verify=verify, timeout=timeout)
            except Exception as exc:
                logger.info("节点 %s 获取租约失败：%s", node.id, exc)
                continue
            if lease.exit_ip:
                active_ips.add(lease.exit_ip)
            return self._bind(lease, owner_type, owner_id, bind_key, already_active=True)

        # 2) 池空且候选耗尽 → 短等一次预取
        while time.time() < deadline:
            time.sleep(0.1)
            lease = self._pop_pool(signature, banned_ips, banned_nodes)
            if lease is not None:
                return self._bind(lease, owner_type, owner_id, bind_key)
        raise LeaseUnavailable(
            "没有可用的代理出口：候选节点均不可用、处于冷却或已被其他会话独占"
        )

    def _candidates(self, query: RegionQuery | None, protocols: Sequence[str] | None,
                    banned_nodes: set[int], only_node_id: int | None = None) -> list[ProxyNode]:
        nodes = self.repo.list_nodes(available_only=True)
        allowed = {p.lower() for p in (protocols or SUPPORTED_PROTOCOLS)}
        out: list[ProxyNode] = []
        for node in nodes:
            if only_node_id is not None and node.id != only_node_id:
                continue
            if node.id in banned_nodes:
                continue
            if (node.protocol or "http").lower() not in allowed:
                continue
            if node.transparent:
                continue
            if query and not query.is_empty:
                if not node_matches(node, query).matched:
                    continue
            out.append(node)
        out.sort(key=lambda n: (n.latency_ms if n.latency_ms is not None else 99999))
        return out

    def _make_lease(self, node: ProxyNode, owner_type: str, owner_id: str,
                    bind_key: str | None, query: RegionQuery | None, *, verify: bool,
                    timeout: float) -> Lease:
        exit_ip = node.exit_ip
        ip_version = None
        geo: GeoInfo | None = None
        warning = None
        if node.exit_ip and node.geo_country:
            geo = GeoInfo(
                ip=node.exit_ip, country=node.geo_country, province=node.geo_province,
                city=node.geo_city, district=node.geo_district,
                precision=node.geo_precision, source=node.geo_source or "",
                checked_at=node.geo_checked_at,
            )
        fresh = bool(node.exit_ip) and bool(node.last_checked_at)
        if verify or not fresh:
            result = self.verifier.verify_node(node, query, timeout=timeout)
            if not result.ok:
                self.mark_failed(node.id or 0, result.error or "验证失败")
                raise LeaseUnavailable(result.error or "节点验证失败")
            exit_ip = result.exit_ip
            ip_version = result.ip_version
            geo = result.geo
            warning = result.warning
            if query and not query.is_empty and result.region and not result.region.matched:
                raise LeaseUnavailable(f"出口不符合要求：{result.region.reason}")
        if query and not query.is_empty and geo is not None:
            matched = match_geo(query, geo)
            if not matched.matched:
                raise LeaseUnavailable(f"出口不符合要求：{matched.reason}")

        lease = Lease(
            id="", owner_type=owner_type, owner_id=str(owner_id), bind_key=bind_key,
            node_id=node.id, proxy_url=node.proxy_url(), exit_ip=exit_ip,
            ip_version=ip_version, geo=geo, state="pending", exclusive=self.exclusive,
            warning=warning, node_name=node.name,
        )
        lease.id = self.repo.create_lease({
            "owner_type": owner_type, "owner_id": str(owner_id), "bind_key": bind_key,
            "node_id": node.id, "exit_ip": exit_ip, "exit_ip_version": ip_version,
            "geo": ({"country": geo.country, "province": geo.province, "city": geo.city,
                     "district": geo.district, "precision": geo.precision} if geo else {}),
            "state": "pending", "exclusive": int(self.exclusive),
            "verified_via": "node" if verify else "cached",
        })
        return lease

    def _bind(self, lease: Lease, owner_type: str, owner_id: str,
              bind_key: str | None, already_active: bool = False) -> Lease:
        lease.owner_type = owner_type
        lease.owner_id = str(owner_id)
        lease.bind_key = bind_key
        self.repo.update_lease(lease.id, state="active", owner_type=owner_type,
                               owner_id=str(owner_id), bind_key=bind_key,
                               activated_at=now_iso())
        lease.state = "active"
        with self._lock:
            self._stats["acquired"] += 1
        logger.info("租约 %s 已激活（%s/%s，出口 %s）", lease.id, owner_type, owner_id, lease.exit_ip)
        return lease

    def mark_verified(self, lease: Lease, exit_ip: str | None, via: str,
                      ip_version: int | None = None, geo: GeoInfo | None = None) -> None:
        if exit_ip:
            lease.exit_ip = exit_ip
        if ip_version:
            lease.ip_version = ip_version
        if geo:
            lease.geo = geo
        self.repo.update_lease(lease.id, exit_ip=lease.exit_ip, exit_ip_version=lease.ip_version,
                               verified_via=via, verified_at=now_iso())

    # ------------------------------------------------------------ 释放
    def release(self, lease_id: str, state: str = "released") -> None:
        try:
            self.repo.update_lease(lease_id, state=state, released_at=now_iso())
            with self._lock:
                self._stats["released"] += 1
        except Exception:
            logger.exception("释放租约失败：%s", lease_id)

    def release_owner(self, owner_type: str, owner_id: str, state: str = "released") -> int:
        rows = self.repo.list_leases(state="active", owner_type=owner_type)
        n = 0
        for row in rows:
            if str(row.get("owner_id")) == str(owner_id):
                self.release(row["id"], state)
                n += 1
        return n

    def release_all(self, state: str = "released") -> int:
        rows = self.repo.list_leases(state="active")
        for row in rows:
            self.release(row["id"], state)
        return len(rows)

    def sweep(self) -> int:
        ttl = max(5, self._setting_int("lease_ttl_min", 120))
        n = self.repo.release_stale_leases(ttl)
        if n:
            logger.info("回收过期租约 %d 条", n)
        return n

    def _active_exit_ips(self) -> set[str]:
        return {row["exit_ip"] for row in self.repo.list_leases(state="active")
                if row.get("exit_ip")}

    # ------------------------------------------------------------ 预取池
    def warm(self, query: RegionQuery | None = None,
             protocols: Sequence[str] | None = None) -> None:
        """登记一个需要预热的组合，由后台线程填充。"""
        sig = _signature(query, protocols)
        with self._lock:
            self._wanted[sig] = (query or RegionQuery(), tuple(protocols or SUPPORTED_PROTOCOLS))

    def pool_size(self, query: RegionQuery | None = None,
                  protocols: Sequence[str] | None = None) -> int:
        with self._lock:
            return len(self._pool.get(_signature(query, protocols), []))

    def _pop_pool(self, signature: str, banned_ips: set[str],
                  banned_nodes: set[int]) -> Lease | None:
        with self._lock:
            items = self._pool.get(signature)
            if not items:
                return None
            keep: list[Lease] = []
            picked: Lease | None = None
            for lease in items:
                if picked is None and (lease.exit_ip or "") not in banned_ips \
                        and (lease.node_id or 0) not in banned_nodes:
                    picked = lease
                else:
                    keep.append(lease)
            self._pool[signature] = keep
        if picked is not None:
            with self._lock:
                self._stats["pool_hits"] += 1
        return picked

    def _fill_once(self) -> None:
        target = max(0, self._setting_int("lease_warm_pool", 2))
        if target <= 0:
            return
        with self._lock:
            wanted = list(self._wanted.items())
        for signature, (query, protocols) in wanted:
            while self.pool_size(query, protocols) < target:
                node = self._pick_unleased(query, protocols)
                if node is None:
                    break
                try:
                    lease = self._make_lease(node, "pool", "warm", None, query, verify=True,
                                             timeout=float(self._setting_int("lease_probe_timeout_sec", 8)))
                except Exception as exc:
                    logger.info("预热失败（节点 %s）：%s", node.id, exc)
                    continue
                lease.state = "ready"
                self.repo.update_lease(lease.id, state="ready")
                with self._lock:
                    self._pool.setdefault(signature, []).append(lease)

    def _pick_unleased(self, query: RegionQuery | None,
                       protocols: Sequence[str] | None) -> ProxyNode | None:
        active_nodes = self.repo.active_leases_by_node()
        active_ips = self._active_exit_ips()
        pool_ips = {l.exit_ip for items in self._pool.values() for l in items if l.exit_ip}
        pool_nodes = {l.node_id for items in self._pool.values() for l in items}
        for node in self._candidates(query, protocols, set()):
            if node.id in active_nodes or node.id in pool_nodes:
                continue
            if self.dedupe_exit_ip and node.exit_ip in active_ips | pool_ips:
                continue
            if self._in_cooldown(node.id or 0):
                continue
            return node
        return None

    def start_prefetch(self, interval_sec: int = 45) -> None:
        if self._prefetch_thread and self._prefetch_thread.is_alive():
            return
        self._prefetch_stop.clear()

        def loop() -> None:
            while not self._prefetch_stop.wait(interval_sec):
                try:
                    self._fill_once()
                    self.sweep()
                except Exception:
                    logger.exception("预取线程异常")

        self._prefetch_thread = threading.Thread(target=loop, name="lease-prefetch", daemon=True)
        self._prefetch_thread.start()
        logger.info("租约预取线程已启动（间隔 %ss）", interval_sec)

    def stop_prefetch(self) -> None:
        self._prefetch_stop.set()
        self._prefetch_thread = None

    # ------------------------------------------------------------ 观测
    def stats(self) -> dict[str, Any]:
        with self._lock:
            snapshot = dict(self._stats)
        snapshot.update({
            "active": len(self.repo.list_leases(state="active")),
            "ready": len(self.repo.list_leases(state="ready")),
            "cooldown": self.cooldown_snapshot(),
            "pool": {sig: len(items) for sig, items in self._pool.items()},
        })
        return snapshot
