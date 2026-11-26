"""AVISO+ SWOT_L3_LR_SSH 产品注册表与版本发现。"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from . import tds as tds_mod

PRODUCTS_PATH = Path(__file__).resolve().parents[1] / "data" / "aviso" / "products.json"
AVISO_LANDING_FALLBACK = f"{tds_mod.CATALOG_BASE}/catalog.html"


@dataclass
class AvisoProduct:
    """AVISO+ L3 海洋产品集合元数据（字段与 PO.DAAC Collection 兼容）。"""

    short_name: str
    version: str = "3.0"
    concept_id: str = ""
    title: str = ""
    time_start: str = "2023-03-29"
    time_end: str = ""
    ongoing: bool = True
    doi: str = ""
    landing_page: str = ""
    collection_progress: str = "ONGOING"
    name_cn: str = ""
    level: str = "L3"
    group: str = "L3 海洋 (AVISO+)"
    fmt: str = "netCDF"
    coverage: str = ""
    summary: str = ""
    note: str = ""
    pdd: str = ""
    best_for: str = ""
    legacy: bool = False
    current_of: str = ""
    has_curated: bool = True
    provider: str = "aviso"
    subproduct: str = ""
    grid: str = ""
    citation: str = ""
    license: str = ""
    available_versions: list[str] = field(default_factory=list)
    branches: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        return "遗留" if self.legacy else "现行"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status
        d["search_url"] = self.landing_page or AVISO_LANDING_FALLBACK
        return d


def parse_version_tuple(version: str) -> tuple[int, ...]:
    """将 ``v3_0`` / ``v2_0_1`` / ``3.0`` 转为可排序的整数元组。"""
    cleaned = (version or "").strip().lstrip("vV")
    if not cleaned:
        return (0,)
    parts: list[int] = []
    for tok in re.split(r"[._-]+", cleaned):
        if tok.isdigit():
            parts.append(int(tok))
    return tuple(parts) if parts else (0,)


def normalize_version_dir(version: str) -> str:
    """归一化版本目录名：``3.0`` / ``v3.0`` / ``v3_0`` → ``v3_0``。"""
    raw = (version or "").strip()
    if not raw:
        return ""
    cleaned = raw.lstrip("vV")
    nums = [tok for tok in re.split(r"[._-]+", cleaned) if tok.isdigit()]
    if not nums:
        return raw if raw.startswith("v") else f"v{raw}"
    return "v" + "_".join(nums)


def format_version_label(version: str) -> str:
    """将版本目录名格式化为展示标签：``v3_0`` → ``3.0``，``v2_0_1`` → ``2.0.1``。"""
    cleaned = (version or "").strip().lstrip("vV")
    if not cleaned:
        return ""
    return cleaned.replace("_", ".")


def _read_products_payload() -> dict[str, Any]:
    if not PRODUCTS_PATH.exists():
        return {"products": []}
    return json.loads(PRODUCTS_PATH.read_text(encoding="utf-8"))


def discover_versions(
    client: tds_mod.TdsClient | None = None,
    refresh: bool = False,
) -> list[str]:
    """从 AVISO+ TDS 动态发现可用版本（由新到旧排序）；失败时回退静态快照。"""
    payload = _read_products_payload()
    fallback_set: set[str] = set()
    for item in payload.get("products", []):
        for v in item.get("available_versions") or []:
            fallback_set.add(normalize_version_dir(str(v)))
    fallback = sorted(fallback_set or {"v3_0", "v2_0_1"}, key=parse_version_tuple, reverse=True)

    tds_client = client or tds_mod.TdsClient()
    try:
        found = tds_client.list_versions(refresh=refresh)
    except Exception:  # noqa: BLE001 - 网络或解析失败安全回退静态列表
        return fallback

    normalized = [normalize_version_dir(v) for v in found if v]
    if not normalized:
        return fallback
    return sorted(dict.fromkeys(normalized), key=parse_version_tuple, reverse=True)


def load_products(
    refresh: bool = False,
    client: tds_mod.TdsClient | None = None,
    live_versions: bool = False,
) -> list[AvisoProduct]:
    """加载 4 个 AVISO+ L3_LR_SSH 子产品目录。"""
    payload = _read_products_payload()
    citation = str(payload.get("citation") or "")
    license_text = str(payload.get("license") or "")

    live_list: list[str] = []
    if refresh or live_versions:
        live_list = discover_versions(client=client, refresh=refresh)

    out: list[AvisoProduct] = []
    for raw in payload.get("products", []):
        static_versions = sorted(
            dict.fromkeys(normalize_version_dir(str(v)) for v in (raw.get("available_versions") or ["v3_0"])),
            key=parse_version_tuple,
            reverse=True,
        )
        if live_list:
            sub = str(raw.get("subproduct") or "")
            if sub.lower() == "technical":
                # Technical 自 v3.0 起发布，保留 >= 3.0 的实时版本
                versions = [v for v in live_list if parse_version_tuple(v) >= (3, 0)] or static_versions
            else:
                versions = list(live_list)
        else:
            versions = static_versions

        latest_ver = format_version_label(versions[0]) if versions else str(raw.get("version") or "3.0")
        out.append(
            AvisoProduct(
                short_name=str(raw["short_name"]),
                version=latest_ver,
                title=str(raw.get("title") or raw["short_name"]),
                time_start=str(raw.get("time_start") or "2023-03-29"),
                time_end=str(raw.get("time_end") or ""),
                ongoing=bool(raw.get("ongoing", True)),
                doi=str(raw.get("doi") or ""),
                landing_page=str(raw.get("landing_page") or AVISO_LANDING_FALLBACK),
                collection_progress=str(raw.get("collection_progress") or "ONGOING"),
                name_cn=str(raw.get("name_cn") or raw["short_name"]),
                level=str(raw.get("level") or "L3"),
                group=str(raw.get("group") or "L3 海洋 (AVISO+)"),
                fmt=str(raw.get("fmt") or "netCDF"),
                coverage=str(raw.get("coverage") or ""),
                summary=str(raw.get("summary") or ""),
                note=str(raw.get("note") or ""),
                best_for=str(raw.get("best_for") or ""),
                provider="aviso",
                subproduct=str(raw.get("subproduct") or ""),
                grid=str(raw.get("grid") or ""),
                citation=citation,
                license=license_text,
                available_versions=versions,
                branches=list(raw.get("branches") or ["reproc", "forward"]),
            )
        )
    return out


def resolve_product(name: str, products: list[AvisoProduct] | None = None) -> AvisoProduct | None:
    """按短名或子产品名（如 ``Basic``）解析 AVISO+ 产品（大小写不敏感）。"""
    key = (name or "").strip().lower()
    if not key:
        return None
    items = products if products is not None else load_products()
    for p in items:
        if p.short_name.lower() == key or p.subproduct.lower() == key:
            return p
    return None


def group_products(products: Iterable[AvisoProduct]) -> dict[str, list[AvisoProduct]]:
    groups: dict[str, list[AvisoProduct]] = {}
    for p in products:
        groups.setdefault(p.group, []).append(p)
    return groups


def summarize(products: list[AvisoProduct]) -> dict[str, Any]:
    by_level: dict[str, int] = {}
    for p in products:
        by_level[p.level] = by_level.get(p.level, 0) + 1
    return {
        "total": len(products),
        "current": sum(1 for p in products if not p.legacy),
        "legacy": sum(1 for p in products if p.legacy),
        "by_level": by_level,
        "groups": {g: len(v) for g, v in group_products(products).items()},
    }
