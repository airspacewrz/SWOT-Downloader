"""AVISO+ THREDDS (TDS) catalog.xml 抓取、解析与磁盘缓存。"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

TDS_HOST = "tds-odatis.aviso.altimetry.fr"
TDS_BASE = f"https://{TDS_HOST}/thredds"
CATALOG_BASE = f"{TDS_BASE}/catalog/dataset-l3-swot-karin-nadir-validated/l3_lr_ssh"
FILESERVER_BASE = f"{TDS_BASE}/fileServer"

TTL_VERSIONS = 86400   # 24 h
TTL_REPROC = 43200     # 12 h
TTL_FORWARD = 1800     # 30 min

_CYCLE_REF_RE = re.compile(r"^cycle_(\d+)$", re.IGNORECASE)
_VERSION_REF_RE = re.compile(r"^v\d+(?:_\d+)*$", re.IGNORECASE)

_DEFAULT_CACHE_LOCK = threading.Lock()
_DEFAULT_CACHE_DIR = Path(__file__).resolve().parents[2] / "SWOT_data" / ".cache" / "aviso"


def default_cache_dir() -> Path:
    with _DEFAULT_CACHE_LOCK:
        return _DEFAULT_CACHE_DIR


def set_default_cache_dir(path: str | Path) -> Path:
    global _DEFAULT_CACHE_DIR
    resolved = Path(path).expanduser()
    with _DEFAULT_CACHE_LOCK:
        _DEFAULT_CACHE_DIR = resolved
    return resolved


class TdsError(RuntimeError):
    """AVISO+ TDS 访问或解析错误，附带可行动的分类信息。"""

    def __init__(self, kind: str, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.message = message


@dataclass(frozen=True)
class TdsEntry:
    """TDS 单周期目录中的一条数据文件记录。"""

    name: str
    url_path: str
    size_mb: float = 0.0
    modified: str = ""
    download_url: str = ""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _attr_ci(elem: ET.Element, suffix: str) -> str:
    """读取元素属性，兼容带命名空间后缀的属性（如 xlink:title / xlink:href）。"""
    if suffix in elem.attrib:
        return elem.attrib[suffix]
    target = suffix.lower()
    for k, v in elem.attrib.items():
        if _local(k).lower() == target:
            return v
    return ""


def _parse_size_mb(elem: ET.Element) -> float:
    text = (elem.text or "").strip()
    if not text:
        return 0.0
    try:
        val = float(text)
    except ValueError:
        return 0.0
    units = (_attr_ci(elem, "units") or "Mbytes").strip().lower()
    if units in ("mbytes", "mb", "megabytes", "mib"):
        return val
    if units in ("kbytes", "kb", "kilobytes", "kib"):
        return val / 1024.0
    if units in ("gbytes", "gb", "gigabytes", "gib"):
        return val * 1024.0
    if units in ("bytes", "b"):
        return val / (1024.0 * 1024.0)
    return val


def parse_catalog_refs(xml_text: str) -> list[str]:
    """从 THREDDS catalog.xml 中提取子目录引用名（忽略 XML 命名空间）。"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise TdsError("parse", f"AVISO+ 目录结构发生变化，请刷新目录或上报（{exc}）") from exc

    refs: list[str] = []
    seen: set[str] = set()
    for elem in root.iter():
        if _local(elem.tag) != "catalogRef":
            continue
        name = _attr_ci(elem, "name").strip() or _attr_ci(elem, "title").strip()
        if not name:
            href = _attr_ci(elem, "href").strip()
            if href:
                name = href.rstrip("/").rsplit("/", 2)[-2] if href.endswith("/catalog.xml") else href.rsplit("/", 1)[-1]
        if name and name not in seen:
            seen.add(name)
            refs.append(name)
    return refs


def parse_cycle_datasets(xml_text: str) -> list[TdsEntry]:
    """从单周期 catalog.xml 提取文件条目，缺字段安全降级，忽略命名空间。"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise TdsError("parse", f"AVISO+ 目录结构发生变化，请刷新目录或上报（{exc}）") from exc

    entries: list[TdsEntry] = []
    for elem in root.iter():
        if _local(elem.tag) != "dataset":
            continue
        url_path = _attr_ci(elem, "urlPath").strip().lstrip("/")
        if not url_path:
            continue
        name = _attr_ci(elem, "name").strip() or url_path.rsplit("/", 1)[-1]
        size_mb = 0.0
        modified = ""
        for child in elem:
            ctag = _local(child.tag)
            if ctag == "dataSize":
                size_mb = _parse_size_mb(child)
            elif ctag == "date" and not modified:
                modified = (child.text or "").strip()
        entries.append(
            TdsEntry(
                name=name,
                url_path=url_path,
                size_mb=round(size_mb, 3),
                modified=modified,
                download_url=f"{FILESERVER_BASE}/{url_path}",
            )
        )
    return entries


def _classify_http_error(status: int, detail: str = "") -> TdsError:
    if status == 401:
        return TdsError("auth", "AVISO+ 凭据无效，请重新登录", status=401)
    if status == 403:
        return TdsError("subscription", "当前 AVISO+ 账号未订阅 L3_LR_SSH，请到 AVISO+ 注册页勾选产品", status=403)
    if status == 404:
        return TdsError("not_found", f"请求的 AVISO+ 目录或版本不存在（HTTP 404）", status=404)
    if status in (429, 500, 502, 503, 504):
        return TdsError("service", f"AVISO+ TDS 服务暂时异常（HTTP {status}），请稍后重试", status=status)
    return TdsError("http", f"AVISO+ TDS 返回 HTTP {status}" + (f"：{detail}" if detail else ""), status=status)


def _default_fetcher(url: str, timeout: float) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "swot-console/1.0",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if (resp.headers.get("Content-Encoding") or "").strip().lower() == "gzip":
                raw = gzip.decompress(raw)
            return raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            raise _classify_http_error(exc.code, exc.reason or "") from exc
        finally:
            exc.close()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TdsError("network", f"连不上 AVISO+ TDS，请稍后重试（{exc}）") from exc


class TdsClient:
    """带磁盘缓存的 AVISO+ THREDDS 目录客户端。"""

    def __init__(
        self,
        cache_dir: str | Path | None = None,
        timeout: float = 30.0,
        fetcher: Callable[[str, float], str] | None = None,
    ) -> None:
        self._explicit_cache_dir = Path(cache_dir).expanduser() if cache_dir is not None else None
        self.timeout = timeout
        self._fetcher = fetcher or _default_fetcher
        self._cache_lock = threading.Lock()

    @property
    def cache_dir(self) -> Path:
        return self._explicit_cache_dir if self._explicit_cache_dir is not None else default_cache_dir()

    def _cache_path(self, url: str) -> Path:
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{key}.json"

    def _read_cache(self, url: str, ttl: int) -> str | None:
        if ttl <= 0:
            return None
        path = self._cache_path(url)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            fetched_at = float(payload["fetched_at"])
            body = payload["body"]
            if not isinstance(body, str):
                raise ValueError("body is not str")
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            # 损坏缓存自愈：删掉坏文件，重新抓取
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        if (time.time() - fetched_at) > ttl:
            return None
        return body

    def _write_cache(self, url: str, body: str) -> None:
        path = self._cache_path(url)
        with self._cache_lock:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(f".tmp.{threading.get_ident()}")
                tmp.write_text(
                    json.dumps({"url": url, "fetched_at": time.time(), "body": body}, ensure_ascii=False),
                    encoding="utf-8",
                )
                tmp.replace(path)
            except OSError:
                pass

    def clear_cache(self) -> int:
        cdir = self.cache_dir
        if not cdir.exists():
            return 0
        removed = 0
        with self._cache_lock:
            for item in cdir.iterdir():
                if item.is_file() and (".tmp" in item.suffixes or item.suffix in (".json", ".xml", ".tmp")):
                    try:
                        item.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
        return removed

    def fetch_xml_text(self, url: str, ttl: int, refresh: bool = False) -> str:
        if not refresh:
            cached = self._read_cache(url, ttl)
            if cached is not None:
                return cached
        body = self._fetcher(url, self.timeout)
        # 校验结构合法再落盘，避免把 HTML 错误页或半截 XML 写进缓存
        try:
            ET.fromstring(body)
        except ET.ParseError as exc:
            raise TdsError("parse", f"AVISO+ 目录结构发生变化，请刷新目录或上报（{exc}）") from exc
        self._write_cache(url, body)
        return body

    def list_versions(self, refresh: bool = False) -> list[str]:
        xml_text = self.fetch_xml_text(f"{CATALOG_BASE}/catalog.xml", TTL_VERSIONS, refresh=refresh)
        refs = parse_catalog_refs(xml_text)
        return [r for r in refs if _VERSION_REF_RE.match(r)]

    def list_subproducts(self, version_dir: str, refresh: bool = False) -> list[str]:
        url = f"{CATALOG_BASE}/{version_dir}/catalog.xml"
        xml_text = self.fetch_xml_text(url, TTL_VERSIONS, refresh=refresh)
        return parse_catalog_refs(xml_text)

    def list_subproduct_layout(
        self,
        version_dir: str,
        subproduct: str,
        refresh: bool = False,
    ) -> dict[str, list[int]]:
        """探测子产品目录布局。

        v3_0 等版本包含 ``reproc`` / ``forward`` 分支；
        v2_0_1 等早期版本直接把 ``cycle_NNN`` 放在子产品目录下（返回键 ``""``）。
        """
        sub_url = f"{CATALOG_BASE}/{version_dir}/{subproduct}/catalog.xml"
        xml_text = self.fetch_xml_text(sub_url, TTL_REPROC, refresh=refresh)
        refs = parse_catalog_refs(xml_text)

        layout: dict[str, list[int]] = {}
        branches = [b for b in ("reproc", "forward") if b in refs]
        if branches:
            for branch in branches:
                b_url = f"{CATALOG_BASE}/{version_dir}/{subproduct}/{branch}/catalog.xml"
                b_ttl = TTL_FORWARD if branch == "forward" else TTL_REPROC
                b_xml = self.fetch_xml_text(b_url, b_ttl, refresh=refresh)
                b_refs = parse_catalog_refs(b_xml)
                cycles = sorted(
                    int(m.group(1))
                    for r in b_refs
                    if (m := _CYCLE_REF_RE.match(r)) is not None
                )
                layout[branch] = cycles
            return layout

        direct_cycles = sorted(
            int(m.group(1))
            for r in refs
            if (m := _CYCLE_REF_RE.match(r)) is not None
        )
        if direct_cycles:
            layout[""] = direct_cycles
        return layout

    def fetch_cycle_entries(
        self,
        version_dir: str,
        subproduct: str,
        branch: str,
        cycle: int,
        refresh: bool = False,
    ) -> list[TdsEntry]:
        branch_part = f"/{branch}" if branch else ""
        url = f"{CATALOG_BASE}/{version_dir}/{subproduct}{branch_part}/cycle_{cycle:03d}/catalog.xml"
        ttl = TTL_FORWARD if branch == "forward" else TTL_REPROC
        xml_text = self.fetch_xml_text(url, ttl, refresh=refresh)
        return parse_cycle_datasets(xml_text)
