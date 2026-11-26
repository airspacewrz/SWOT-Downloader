"""Granule 文件名解析与 21 天周期计算。

SWOT 的 granule 命名把轨道几何全部编码进文件名，例如::

    SWOT_L2_HR_PIXC_018_536_116R_20240729T012329_20240729T012340_PIC0_01.nc
    SWOT_L2_HR_RiverSP_Reach_033_013_NA_20250519T083655_20250519T083727_PID0_01.dbf
    SWOT_L2_LR_SSH_018_536_20230731T120000_20230731T120600_V2_1.nc

不同家族字段位置不同，这里用「家族规则 + 容错回退」两段式解析。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta
from typing import Any

# PO.DAAC 的 21 天重复周期：第 1 周期自 2023-07-12 起算
# （科学轨道开始后重新编号，而非从发射日起算）。
# CMR 的 SpatialExtent.Track.Cycle 是权威值，本常量只用于文件名兜底推算。
CYCLE_EPOCH = date(2023, 7, 12)
CYCLE_DAYS = 21

REGION_CODES = {"NA", "SA", "EU", "AS", "AF", "OC", "AN", "AR"}

_TS_RE = re.compile(r"(\d{8}T\d{6})")
_TILE_RE = re.compile(r"(?<![\dT])(\d{3}[LR])(?![\d])")
_3DIGIT_RE = re.compile(r"(?<![\d])(\d{3})(?![\d])")


@dataclass
class GranuleMeta:
    """从 granule 名里解析出来的轨道几何信息。"""

    granule_ur: str = ""
    title: str = ""
    product: str = ""
    subtype: str = ""       # Reach / Node / PIC0 …
    orbit: str = ""         # 轨道圈次，如 018
    satellite: str = ""     # 卫星编号，如 536
    pass_no: str = ""       # 相对轨道（升/降轨 pass），如 013
    tile: str = ""          # 瓦片，如 116R
    region: str = ""        # 区域码 NA/SA/EU/AS/AF
    side: str = ""          # 侧别 L / R
    start: str = ""
    end: str = ""
    cycle: int = 0          # 21 天周期序号
    phase: int = 0          # 周期内相位 0-20
    cycle_name: str = ""    # 文件名里的周期号（如 033），与日期推算互为校验
    bbox: list[float] = field(default_factory=list)  # [west, south, east, north]
    size_mb: float = 0.0
    collection: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _cycle_from_date(d: date | None) -> tuple[int, int]:
    """返回 (周期序号, 周期内相位)。"""
    if d is None:
        return 0, 0
    delta = (d - CYCLE_EPOCH).days
    if delta < 0:
        return 0, 0
    return delta // CYCLE_DAYS + 1, delta % CYCLE_DAYS


def _parse_ts(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y%m%dT%H%M%S").date()
    except ValueError:
        return None


def parse_granule_name(granule_ur: str, collection: str = "") -> GranuleMeta:
    """解析 granule 文件名。

    只依赖文件名本身，解析不出来时返回带原始名的空结构，
    调用方据此判断「这个 granule 没有几何信息」而不是静默出错。
    """
    m = GranuleMeta(granule_ur=granule_ur, collection=collection)
    if not granule_ur:
        return m

    name = granule_ur
    stem = name.rsplit("/", 1)[-1]
    m.title = stem
    if stem.lower().endswith((".zip", ".tar.gz", ".tgz")):
        stem = stem.split(".")[0]
    tokens = stem.split("_")

    # 找产品 token：第 2 个 token（SWOT_ 之后）
    product_idx = 1 if tokens and tokens[0].upper() == "SWOT" else 0
    if len(tokens) > product_idx:
        m.product = tokens[product_idx]

    # 时间戳
    stamps = _TS_RE.findall(stem)
    if stamps:
        m.start = stamps[0]
        m.end = stamps[1] if len(stamps) > 1 else stamps[0]
        d = _parse_ts(m.start)
        m.cycle, m.phase = _cycle_from_date(d)

    # 瓦片
    tile_match = _TILE_RE.search(stem)
    if tile_match:
        m.tile = tile_match.group(1)
        m.side = tile_match.group(1)[-1]

    # 子类型：Reach / Node / PIC0 / PID0 / obs …
    for tok in tokens[product_idx + 1:]:
        low = tok.lower()
        if low in {"reach", "node", "obs", "prior", "unassigned"}:
            m.subtype = tok
        elif re.fullmatch(r"(pic|pid|ext|com)\d*", low):
            m.subtype = m.subtype or tok
        elif tok.upper() in REGION_CODES:
            m.region = tok.upper()

    # 区域码：独立再找一次（可能落在其它位置）
    if not m.region:
        for tok in tokens:
            if tok.upper() in REGION_CODES:
                m.region = tok.upper()
                break

    # 三个三位数字：前两个是「周期号 / 相对轨道号」
    #   SWOT_L2_HR_PIXC_016_133_202L_…   → 周期 016、pass 133、瓦片 202L
    #   SWOT_L2_HR_RiverSP_Reach_474_001_EU_… → 周期 474、pass 001、区域 EU
    # 周期号与 pass 均可由 CMR 的 SpatialExtent.Track 权威给出，
    # 文件名解析只作兜底。
    sp_family = any(k in m.product.upper() for k in ("RIVERSP", "LAKESP"))
    digits = [t for t in tokens if re.fullmatch(r"\d{3}", t)]
    if len(digits) >= 2:
        m.orbit = digits[0]      # 文件名首位 = 周期号（与 CMR Track.Cycle 对应）
        m.pass_no = digits[1]    # 文件名次位 = 相对轨道 pass
    elif len(digits) == 1:
        m.orbit = digits[0]

    # 文件名里的周期号比日期推算更直接，但它也可能被误当成瓦片号，
    # 所以两者相差不超过一个周期时才采信文件名。
    if digits and digits[0].isdigit():
        m.cycle_name = digits[0]
        try:
            name_cycle = int(digits[0])
        except ValueError:
            name_cycle = 0
        if name_cycle > 0 and (not m.cycle or abs(m.cycle - name_cycle) <= 1):
            m.cycle = name_cycle
            anchor = CYCLE_EPOCH + timedelta(days=(name_cycle - 1) * CYCLE_DAYS)
            d = _parse_ts(m.start)
            if d is not None:
                m.phase = (d - anchor).days % CYCLE_DAYS

    if not m.subtype and sp_family:
        # RiverSP / LakeSP 的 Reach/Node/obs 可能在 product 之后紧跟
        for tok in tokens[product_idx + 1:product_idx + 3]:
            if tok.lower() in {"reach", "node"}:
                m.subtype = tok
                break

    return m


def parse_cmr_polygon(spatial: Any) -> list[float]:
    """从 CMR 的 spatial 字段提取 bbox。

    CMR 返回的是 ``"M -180.0 -90.0 180.0 -90.0 ... Z"`` 这样的多边形串，
    解析出 [west, south, east, north]。
    """
    if not spatial:
        return []
    if isinstance(spatial, str):
        spatial = [spatial]
    if isinstance(spatial, dict):
        spatial = spatial.get("points") or spatial.get("polygons") or []
    if not isinstance(spatial, (list, tuple)):
        return []

    best: list[float] = []
    for poly in spatial:
        if not isinstance(poly, str):
            continue
        nums: list[float] = []
        for part in poly.replace("M", " ").replace("Z", " ").split():
            try:
                nums.append(float(part))
            except ValueError:
                continue
        pts = list(zip(nums[0::2], nums[1::2]))
        if not pts:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        bbox = [min(xs), min(ys), max(xs), max(ys)]
        # 取面积最大的那个多边形
        if not best or (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) > (best[2] - best[0]) * (best[3] - best[1]):
            best = bbox
    return best


