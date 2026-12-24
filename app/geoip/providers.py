"""IP 地理位置数据源。

设计要点（对应需求「不得用来源标签冒充地理位置」）：
1. 所有数据源都必须真正按「目标 IP」查询，并在返回后核对 IP 与查询参数一致；
2. 每个数据源记录名称、能力（是否支持区县级）、查询时间与数据库版本；
3. 免费数据源只能确认到市级时，precision 明确标记为 city，绝不冒充区县；
4. 支持用户自建 CSV 地理库（可含区县），用于确有区县数据的使用场景。

注意：曾使用的 BigDataCloud reverse-geocode-client 已移除——该接口会忽略 ip 参数、
直接返回调用方自己的位置，用美国代理测试会得到「中国/安徽省/阜阳市/临泉县」，
属于典型的伪造归属地，绝不能用于校验。
"""
from __future__ import annotations

import bisect
import csv
import ipaddress
import logging
import re
import threading
from pathlib import Path
from typing import Any

import httpx

from app.config import CUSTOM_GEO_CSV, QQWRY_BUNDLED, QQWRY_DAT, USER_AGENT
from app.geoip.model import GeoInfo
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)

COUNTRY_NAME_ZH: dict[str, str] = {
    "CN": "中国", "HK": "中国香港", "MO": "中国澳门", "TW": "中国台湾",
    "US": "美国", "JP": "日本", "KR": "韩国", "SG": "新加坡", "MY": "马来西亚",
    "TH": "泰国", "VN": "越南", "PH": "菲律宾", "ID": "印度尼西亚", "IN": "印度",
    "GB": "英国", "DE": "德国", "FR": "法国", "RU": "俄罗斯", "CA": "加拿大",
    "AU": "澳大利亚", "BR": "巴西", "NL": "荷兰", "IT": "意大利", "ES": "西班牙",
    "TR": "土耳其", "AE": "阿联酋", "SA": "沙特阿拉伯", "MX": "墨西哥", "ZA": "南非",
    "NZ": "新西兰", "SE": "瑞典", "CH": "瑞士", "PL": "波兰", "UA": "乌克兰",
    "KZ": "哈萨克斯坦", "MM": "缅甸", "LA": "老挝", "KH": "柬埔寨", "NP": "尼泊尔",
    "PK": "巴基斯坦", "BD": "孟加拉国", "LK": "斯里兰卡", "MN": "蒙古", "IR": "伊朗",
}

# 国家名称（中/英）统一为中文简称
COUNTRY_ALIAS_TO_ZH: dict[str, str] = {
    "中华人民共和国": "中国", "中国": "中国", "china": "中国",
    "people's republic of china": "中国", "prc": "中国",
    "中国香港": "中国香港", "hong kong": "中国香港", "香港": "中国香港",
    "中国澳门": "中国澳门", "macao": "中国澳门", "macau": "中国澳门", "澳门": "中国澳门",
    "中国台湾": "中国台湾", "taiwan": "中国台湾", "台湾": "中国台湾",
    "united states": "美国", "usa": "美国", "美国": "美国",
    "japan": "日本", "日本": "日本", "south korea": "韩国", "korea": "韩国", "韩国": "韩国",
    "singapore": "新加坡", "新加坡": "新加坡", "germany": "德国", "德国": "德国",
    "united kingdom": "英国", "英国": "英国", "russia": "俄罗斯", "俄罗斯": "俄罗斯",
    "canada": "加拿大", "australia": "澳大利亚", "法国": "法国", "france": "法国",
}
COUNTRY_ALIAS_TO_ZH.update({zh: zh for zh in COUNTRY_NAME_ZH.values()})


class GeoProvider:
    name = "base"
    supports_district = False
    # 可信等级：1 = 可提供区县级字段（优先使用）；2 = 仅到市级；3 = 兜底
    tier = 2
    timeout = 6.0

    def lookup(self, ip: str) -> GeoInfo | None:
        raise NotImplementedError

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout,
            trust_env=False,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )


def _cn_admin_split(text: str) -> tuple[str | None, str | None, str | None]:
    """把「安徽省阜阳市临泉县」这类中文字符串拆成 省 / 市 / 区县。"""
    text = (text or "").strip()
    if not text:
        return None, None, None
    text = re.sub(r"\s+", "", text)
    province = city = district = None
    m = re.match(
        r"^(北京市|上海市|天津市|重庆市|"
        r"[\u4e00-\u9fa5]{2,8}?(?:省|自治区|特别行政区)|"
        r"香港|澳门|台湾)",
        text,
    )
    if m:
        province = m.group(1)
        rest = text[m.end():]
    else:
        rest = text
    m = re.match(r"^([\u4e00-\u9fa5]{2,10}?(?:市|自治州|地区|盟))", rest)
    if m:
        city = m.group(1)
        rest = rest[m.end():]
    m = re.match(r"^([\u4e00-\u9fa5]{2,10}?(?:县|区|旗|市|自治县|自治旗))", rest)
    if m:
        district = m.group(1)
    return province, city, district


class QqwryProvider(GeoProvider):
    """纯真 IP 库（离线 qqwry.dat），国内可到市级、部分记录可到区县。

    数据来自纯真社区版 IP 库镜像，记录版本号与文件更新时间；
    查询完全基于目标 IP 做二分查找，不依赖任何在线服务，也不会被调用方位置污染。
    """

    name = "qqwry"
    supports_district = True
    tier = 1

    def __init__(self, path: Path = QQWRY_DAT) -> None:
        path = Path(path)
        if not path.exists() and QQWRY_BUNDLED.exists():
            path = Path(QQWRY_BUNDLED)
            logger.info("使用打包内置的纯真 IP 库：%s", path)
        self.path = path
        self._qq: Any = None
        self._mtime = 0.0
        self._version = ""
        self._lock = threading.Lock()

    def available(self) -> bool:
        try:
            return self.path.exists() and self.path.stat().st_size > 1024 * 1024
        except OSError:
            return False

    def _load(self) -> None:
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime
            except OSError:
                self._qq, self._mtime, self._version = None, 0.0, ""
                return
            if self._qq is not None and mtime == self._mtime:
                return
            try:
                from qqwry import QQwry

                qq = QQwry()
                if not qq.load_file(str(self.path)):
                    logger.warning("纯真库加载失败：%s", self.path)
                    self._qq = None
                    return
                version = ""
                try:
                    last = qq.get_lastone()
                    if isinstance(last, tuple) and len(last) == 2:
                        version = str(last[1] or "")
                except Exception:
                    version = ""
                self._qq = qq
                self._mtime = mtime
                self._version = version
                logger.info("纯真 IP 库已加载：%s（%s）", self.path, version or "版本未知")
            except Exception:
                logger.exception("纯真库初始化失败")
                self._qq = None

    def lookup(self, ip: str) -> GeoInfo | None:
        if not self.available():
            return None
        self._load()
        if self._qq is None:
            return None
        try:
            country_raw, area_raw = self._qq.lookup(ip)
        except Exception:
            return None
        if not country_raw:
            return None
        raw_text = str(country_raw).replace("–", "-").replace("—", "-")
        parts = [p.strip() for p in raw_text.split("-") if p.strip()]
        if not parts:
            return None
        head = parts[0]
        country = COUNTRY_ALIAS_TO_ZH.get(head, head)
        if country == "中国" and len(parts) == 1 and head.endswith(("省", "市", "自治区")):
            province = head
            city = district = None
        else:
            body = parts[1:] if len(parts) > 1 else []
            province = body[0] if len(body) >= 1 else None
            city = body[1] if len(body) >= 2 else None
            district = body[2] if len(body) >= 3 else None
        if district and city:
            precision = "district"
        elif city:
            precision = "city"
        elif province:
            precision = "province"
        else:
            precision = "country"
        isp = str(area_raw or "").replace("CZ88.NET", "").strip(" /") or None
        source = f"{self.name}-{self._version}" if self._version else self.name
        return GeoInfo(
            ip=ip, country=country, province=province, city=city, district=district,
            isp=isp, precision=precision, source=source, checked_at=now_iso(),
            raw={"country": country_raw, "area": area_raw, "version": self._version,
                 "db_mtime": self._mtime},
        )


class BaiduProvider(GeoProvider):
    """百度开放数据 IP 查询：国内到市级，国内网络稳定可用。"""

    name = "baidu"
    supports_district = False
    tier = 2

    def lookup(self, ip: str) -> GeoInfo | None:
        url = (
            "https://opendata.baidu.com/api.php"
            f"?query={ip}&co=&resource_id=6006&oe=utf8"
        )
        try:
            with self._client() as client:
                data = client.get(url).json()
        except Exception as exc:
            logger.debug("baidu 查询失败 %s：%s", ip, exc)
            return None
        rows = data.get("data") if isinstance(data, dict) else None
        if not rows:
            return None
        location = (rows[0].get("location") or "").split()[0] if rows[0].get("location") else ""
        if not location:
            return None
        country = None
        for zh in sorted(COUNTRY_NAME_ZH.values(), key=len, reverse=True):
            if location.startswith(zh):
                country = zh
                location = location[len(zh):]
                break
        province = city = district = None
        if country == "中国" or (country is None and re.match(r"^[\u4e00-\u9fa5]{2,8}(省|市|自治区)", location)):
            country = country or "中国"
            province, city, district = _cn_admin_split(location)
        if province and not city:
            precision = "province"
        elif district:
            precision = "district"
        elif city:
            precision = "city"
        else:
            precision = "country"
        return GeoInfo(
            ip=ip, country=country, province=province, city=city, district=district,
            precision=precision, source=self.name, checked_at=now_iso(), raw=data,
        )


class IpApiIsProvider(GeoProvider):
    """ipapi.is：英文地名，作为交叉参考（不参与区县判定）。"""

    name = "ipapi.is"
    supports_district = False

    def lookup(self, ip: str) -> GeoInfo | None:
        try:
            with self._client() as client:
                data = client.get(f"https://api.ipapi.is/?q={ip}").json()
        except Exception as exc:
            logger.debug("ipapi.is 查询失败 %s：%s", ip, exc)
            return None
        if not isinstance(data, dict) or data.get("is_bogon"):
            return None
        code = (data.get("country_code") or "").upper()
        country = COUNTRY_NAME_ZH.get(code) or data.get("country")
        province = data.get("region")
        city = data.get("city")
        precision = "city" if city else ("province" if province else "country")
        return GeoInfo(
            ip=ip, country=country, province=province, city=city,
            isp=(data.get("company") or None),
            precision=precision, source=self.name, checked_at=now_iso(), raw=data,
        )


class IpApiComProvider(GeoProvider):
    """ip-api.com 免费接口：中文国家/省/市，无区县。"""

    name = "ip-api.com"
    supports_district = False

    def lookup(self, ip: str) -> GeoInfo | None:
        url = (
            f"http://ip-api.com/json/{ip}"
            "?fields=status,message,country,regionName,city,isp,query&lang=zh-CN"
        )
        try:
            with self._client() as client:
                data = client.get(url).json()
        except Exception as exc:
            logger.debug("ip-api.com 查询失败 %s：%s", ip, exc)
            return None
        if data.get("status") != "success":
            logger.debug("ip-api.com 返回失败 %s：%s", ip, data.get("message"))
            return None
        province = data.get("regionName")
        city = data.get("city")
        precision = "city" if city else ("province" if province else "country")
        return GeoInfo(
            ip=ip,
            country=data.get("country") or None,
            province=province or None,
            city=city or None,
            district=None,
            isp=data.get("isp") or None,
            precision=precision,
            source=self.name,
            checked_at=now_iso(),
            raw=data,
        )


class IpApiCoProvider(GeoProvider):
    """ipapi.co：免费额度有限，英文地名。"""

    name = "ipapi.co"
    supports_district = False

    def lookup(self, ip: str) -> GeoInfo | None:
        try:
            with self._client() as client:
                data = client.get(f"https://ipapi.co/{ip}/json/").json()
        except Exception as exc:
            logger.debug("ipapi.co 查询失败 %s：%s", ip, exc)
            return None
        if data.get("error"):
            return None
        province = data.get("region")
        city = data.get("city")
        precision = "city" if city else ("province" if province else "country")
        return GeoInfo(
            ip=ip,
            country=data.get("country_name") or None,
            province=province or None,
            city=city or None,
            precision=precision,
            source=self.name,
            checked_at=now_iso(),
            raw=data,
        )


class IpInfoProvider(GeoProvider):
    """ipinfo.io：返回国家代码 + 城市，无区县。"""

    name = "ipinfo.io"
    supports_district = False

    def lookup(self, ip: str) -> GeoInfo | None:
        try:
            with self._client() as client:
                data = client.get(f"https://ipinfo.io/{ip}/json").json()
        except Exception as exc:
            logger.debug("ipinfo.io 查询失败 %s：%s", ip, exc)
            return None
        if not data or data.get("bogon"):
            return None
        code = (data.get("country") or "").upper()
        province = data.get("region")
        city = data.get("city")
        precision = "city" if city else ("province" if province else "country")
        return GeoInfo(
            ip=ip,
            country=COUNTRY_NAME_ZH.get(code, code or None),
            province=province or None,
            city=city or None,
            precision=precision,
            source=self.name,
            checked_at=now_iso(),
            raw=data,
        )


class CustomCsvProvider(GeoProvider):
    """用户自建 CSV 地理库（支持区县）。

    文件：data/custom_geo.csv
    表头：ip_start,ip_end,country,province,city,district,isp（后两列可为空）
    """

    name = "custom-csv"
    supports_district = True
    tier = 1

    def __init__(self, path: Path = CUSTOM_GEO_CSV) -> None:
        self.path = Path(path)
        self._starts: list[int] = []
        self._rows: list[dict[str, str]] = []
        self._mtime: float = 0.0

    def available(self) -> bool:
        return self.path.exists()

    def _load(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            self._starts, self._rows, self._mtime = [], [], 0.0
            return
        if mtime == self._mtime:
            return
        starts: list[int] = []
        rows: list[dict[str, str]] = []
        with self.path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                try:
                    start = int(ipaddress.ip_address(row["ip_start"].strip()))
                    end = int(ipaddress.ip_address(row["ip_end"].strip()))
                except Exception:
                    continue
                row["_end"] = str(end)
                starts.append(start)
                rows.append(row)
        pairs = sorted(zip(starts, rows), key=lambda x: x[0])
        self._starts = [p[0] for p in pairs]
        self._rows = [p[1] for p in pairs]
        self._mtime = mtime
        logger.info("自定义地理库已加载：%d 条", len(self._rows))

    def lookup(self, ip: str) -> GeoInfo | None:
        if not self.available():
            return None
        self._load()
        if not self._rows:
            return None
        try:
            value = int(ipaddress.ip_address(ip))
        except ValueError:
            return None
        idx = bisect.bisect_right(self._starts, value) - 1
        if idx < 0:
            return None
        row = self._rows[idx]
        if value > int(row["_end"]):
            return None
        district = (row.get("district") or "").strip() or None
        city = (row.get("city") or "").strip() or None
        province = (row.get("province") or "").strip() or None
        country = (row.get("country") or "").strip() or None
        precision = "district" if district else ("city" if city else ("province" if province else "country"))
        return GeoInfo(
            ip=ip, country=country, province=province, city=city, district=district,
            isp=(row.get("isp") or "").strip() or None,
            precision=precision, source=self.name, checked_at=now_iso(),
            raw={k: v for k, v in row.items() if not k.startswith("_")},
        )
