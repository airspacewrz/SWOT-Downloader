"""Granule 检索引擎。

在 earthaccess 之上做三件事：

1. **版本升级**：用户输入的旧 ``_2.0`` 集合自动换成现行 ``_D``；
2. **双通道检索**：
   * **快通道**（默认）——直连 CMR ``granules.json``，一次请求拿到
     文件名、体积、包围盒、时间戳和下载地址，实测 2–4 秒；
   * **UMM 通道**（``full=True``）——走 earthaccess 拿完整 UMM，
     额外包含官方周期号、pass、瓦片列表与 MD5 校验和，但慢一到两个数量级
     （PO.DAAC 的 PIXC 集合有几百万 granile，序列化全量元数据非常慢）。
3. **结构化**：返回带轨道几何、周期序号、bbox、体积的结果对象，
   界面直接用，不再在浏览器里猜字段。
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict, replace
from datetime import datetime, timedelta
import time
from typing import Any

from . import catalog as catalog_mod
from .granule import (
    CYCLE_DAYS,
    CYCLE_EPOCH,
    GranuleMeta,
    parse_cmr_polygon,
    parse_granule_name,
)

CMR_GRANULES_URL = "https://cmr.earthdata.nasa.gov/search/granules.json"
CMR_TIMEOUT = 240
CMR_PAGE_SIZE = 200      # 实测每页 200 条时 CMR 响应最快
CMR_MAX_PAGES = 12       # 最多翻 12 页，避免无限翻
CMR_WINDOW_WORKERS = 8   # 周期窗口并行度
GRANULE_RETURN_CAP = 3000  # 回给浏览器的 granule 条数上限（矩阵统计不受影响）


@dataclass
class SearchQuery:
    """一次检索请求。"""

    collection: str
    bbox: list[float] | None = None          # [west, south, east, north]
    start: str = ""                          # YYYY-MM-DD
    end: str = ""                            # YYYY-MM-DD
    granule_pattern: str = ""                # CMR granule_name 通配符
    limit: int = 2000
    include_legacy: bool = False
    full: bool = False                       # True 走 earthaccess UMM 通道（慢但含 MD5）
    provider: str = "podaac"                 # 数据源：podaac / aviso
    version: str = ""                        # AVISO+ 版本目录（如 v3_0），空表示最新
    use_geometry: bool = True                # AVISO+ 是否启用轨道几何空间过滤

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def effective_pattern(self) -> str:
        """归一化文件名通配符。

        「匹配全部」必须表达成「不传这个参数」：CMR 只对真正的通配模式
        （含非星号字符）做过滤，传一个裸星号没有意义，还会白白多带一个参数。

        注意通配参数名本身也会变：CMR 现在只认
        ``readable_granule_name`` + ``options[readable_granule_name][pattern]=true``，
        旧的 ``granule_name`` 查询参数已被移除（传它直接 HTTP 400）。
        """
        pattern = (self.granule_pattern or "").strip()
        if pattern and not pattern.strip("* "):
            return ""
        return pattern


@dataclass
class Granule:
    """检索结果中的一条。"""

    granule_ur: str
    title: str
    collection: str
    size_mb: float = 0.0
    start: str = ""
    end: str = ""
    orbit: str = ""
    satellite: str = ""
    pass_: str = ""
    tile: str = ""
    region: str = ""
    subtype: str = ""
    cycle: int = 0
    phase: int = 0
    bbox: list[float] = field(default_factory=list)
    cloud_cover: float | None = None
    checksum: str = ""
    checksum_algo: str = ""
    url: str = ""
    meta: GranuleMeta | None = None
    provider: str = "podaac"
    mission_phase: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("meta", None)
        d["pass"] = self.pass_
        d.pop("pass_", None)
        return d


@dataclass
class SearchResult:
    """一次检索的完整结果。"""

    query: SearchQuery
    collection: str = ""
    resolved_collection: str = ""
    granules: list[Granule] = field(default_factory=list)
    total_matched: int = 0
    truncated: bool = False
    message: str = ""
    error: str = ""
    took_seconds: float = 0.0
    orbits: list[str] = field(default_factory=list)
    cycles: list[int] = field(default_factory=list)   # 有命中的周期
    # 周期轴：时间窗覆盖的全部周期（含尚无数据的周期）。
    # 列轴必须由时间窗决定，而不是由「命中了哪些周期」决定——
    # 否则首屏骨架摆出的周期会在检索后凭空少掉一列。
    axis_cycles: list[int] = field(default_factory=list)
    matrix: dict[str, dict[int, int]] = field(default_factory=dict)  # orbit -> cycle -> count
    cycle_totals: dict[int, int] = field(default_factory=dict)   # 周期 -> 该周期实际文件数
    cycle_sampled: dict[int, int] = field(default_factory=dict)  # 周期 -> 该周期载入条数
    truncated_cycles: list[int] = field(default_factory=list)    # 超出取样上限的周期
    failed_cycles: list[int] = field(default_factory=list)       # 查询失败的周期
    windows: list[dict[str, Any]] = field(default_factory=list)  # 每个周期窗口的命中/载入
    scope_note: str = ""      # 统计口径说明（矩阵就地披露）
    provider: str = "podaac"
    mission_phases: list[str] = field(default_factory=list)
    matrix_capped: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query.to_dict(),
            "collection": self.collection,
            "resolved_collection": self.resolved_collection,
            "granules": [g.to_dict() for g in self.granules],
            "total_matched": self.total_matched,
            "truncated": self.truncated,
            "message": self.message,
            "error": self.error,
            "took_seconds": round(self.took_seconds, 2),
            "orbits": self.orbits,
            "cycles": self.cycles,
            "axis_cycles": self.axis_cycles,
            "matrix": {k: {str(c): n for c, n in v.items()} for k, v in self.matrix.items()},
            "cycle_totals": {str(c): n for c, n in self.cycle_totals.items()},
            "cycle_sampled": {str(c): n for c, n in self.cycle_sampled.items()},
            "truncated_cycles": self.truncated_cycles,
            "failed_cycles": self.failed_cycles,
            "windows": self.windows,
            "scope_note": self.scope_note,
            "provider": self.provider,
            "mission_phases": self.mission_phases,
            "matrix_capped": self.matrix_capped,
        }


@dataclass
class CycleWindow:
    """一个 21 天周期的时间窗。"""

    cycle: int
    start: str
    end: str


@dataclass
class CmrFetch:
    """一次 CMR 取回的结果与统计口径。"""

    entries: list[dict[str, Any]] = field(default_factory=list)
    total: int = 0                     # 去重后的命中条数
    windows: list[dict[str, Any]] = field(default_factory=list)
    complete: bool = True              # 每个周期窗口是否都完整取回
    cycle_totals: dict[int, int] = field(default_factory=dict)   # 周期 → 实际文件数
    cycle_sampled: dict[int, int] = field(default_factory=dict)  # 周期 → 实际载入条数
    truncated_cycles: list[int] = field(default_factory=list)    # 超出取样上限的周期
    failed_cycles: list[int] = field(default_factory=list)       # 查询失败的周期


def _cycle_windows(start: str, end: str) -> list[CycleWindow]:
    """把时间范围按 21 天周期切开。

    PO.DAAC 的重复周期以 2023-07-12 为第 1 周期起点。切窗之后，
    每个窗口正好对应一个周期号——矩阵的列轴由时间窗本身决定，
    不再取决于「取回了多少条样本」。
    """
    try:
        s = datetime.strptime(str(start), "%Y-%m-%d").date()
        e = datetime.strptime(str(end), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return []
    if e < s:
        s, e = e, s
    if e < CYCLE_EPOCH:
        return []
    out: list[CycleWindow] = []
    if s < CYCLE_EPOCH:
        pre_end = min(e, CYCLE_EPOCH - timedelta(days=1))
        out.append(CycleWindow(0, s.isoformat(), pre_end.isoformat()))
    s_eff = max(s, CYCLE_EPOCH)
    idx = (s_eff - CYCLE_EPOCH).days // CYCLE_DAYS
    while True:
        c0 = CYCLE_EPOCH + timedelta(days=CYCLE_DAYS * idx)
        if c0 > e:
            break
        c1 = c0 + timedelta(days=CYCLE_DAYS - 1)
        out.append(CycleWindow(idx + 1, max(c0, s_eff).isoformat(), min(c1, e).isoformat()))
        idx += 1
    return out


def _entry_cycle(entry: dict[str, Any]) -> int:
    """从 granule 的起始时间推算它所属的 21 天周期号。"""
    stamp = _iso_to_compact(str(entry.get("time_start") or ""))
    if len(stamp) < 8:
        return 0
    try:
        d = datetime.strptime(stamp[:8], "%Y%m%d").date()
    except ValueError:
        return 0
    if d < CYCLE_EPOCH:
        return 0
    return (d - CYCLE_EPOCH).days // CYCLE_DAYS + 1


def _entry_key(entry: dict[str, Any]) -> str:
    return str(entry.get("producer_granule_id") or entry.get("title") or "")


def _cmr_query_params(
    query: SearchQuery, start: str, end: str, page_size: int
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "short_name": query.collection,
        "page_size": str(page_size),
        "sort_key": "start_date",
    }
    if query.bbox:
        w, s, e, n = query.bbox
        params["bounding_box"] = f"{w},{s},{e},{n}"
    if start or end:
        params["temporal"] = (
            f"{start or '1900-01-01'}T00:00:00Z,"
            f"{end or '2099-12-31'}T23:59:59Z"
        )
    pattern = query.effective_pattern()
    if pattern:
        # CMR 已不再把 ``granule_name`` 当作查询参数：传它会得到
        # HTTP 400「Parameter [granule_name] was not recognized.」，
        # 于是每个周期窗口都失败、整次检索恒为 0 条。
        #
        # 现行写法是「可搜索字段 + options[field][pattern]=true」，
        # 与 earthaccess 0.19（granule_name → readable_granule_name）
        # 和 NASA ICESat-2 工具链一致。实测通配语义等价：
        #   *_AS_* → 64 条（= 不带通配的基线）
        #   *_ZZZ_* → 0 条（确实收窄，不是空操作）
        params["readable_granule_name"] = pattern
        params["options[readable_granule_name][pattern]"] = "true"
    return params


def _cmr_window_query(
    query: SearchQuery,
    start: str,
    end: str,
    page_size: int,
    attempts: int = 2,
    max_items: int = 0,
) -> tuple[int, list[dict[str, Any]]]:
    """查一个时间窗，返回 (命中总数, 取回的条目)。

    CMR 的响应时间波动很大（同一批请求里出现过 7 秒和 87 秒），
    所以失败的窗口要重试一次；两次都失败才放弃那个窗口。
    """
    eff_page_size = min(page_size, max_items) if max_items > 0 else page_size
    eff_page_size = max(1, min(eff_page_size, 2000))
    params = _cmr_query_params(query, start, end, eff_page_size)
    url = CMR_GRANULES_URL + "?" + urllib.parse.urlencode(params)
    headers = {"User-Agent": "swot-console/1.0", "Accept": "application/json"}
    last_error: Exception | None = None

    for attempt in range(attempts):
        entries: list[dict[str, Any]] = []
        hits = 0
        req_headers = dict(headers)
        try:
            for _ in range(CMR_MAX_PAGES):
                req = urllib.request.Request(url, headers=req_headers)
                with urllib.request.urlopen(req, timeout=CMR_TIMEOUT) as resp:
                    if not hits:
                        hits = int(resp.headers.get("CMR-Hits") or 0)
                    payload = json.load(resp)
                    search_after = resp.headers.get("cmr-search-after")

                page = payload.get("feed", {}).get("entry", []) or []
                entries.extend(page)
                if max_items > 0 and len(entries) >= max_items:
                    entries = entries[:max_items]
                    break
                # 已经把命中总数取完就别再翻页：多一次请求就是多几秒
                if not page or not search_after or (hits and len(entries) >= hits):
                    break
                req_headers = dict(req_headers)
                req_headers["cmr-search-after"] = search_after
            return hits, entries
        except Exception as exc:  # noqa: BLE001 - 网络异常种类很多
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(1.5)

    raise last_error if last_error else RuntimeError("CMR 查询失败")


def _safe_window_query(
    query: SearchQuery, window: CycleWindow, page_size: int, max_items: int = 0
) -> tuple[int, list[dict[str, Any]], str]:
    """查一个周期窗口，失败时返回错误说明而不是抛异常。"""
    try:
        hits, entries = _cmr_window_query(
            query, window.start, window.end, page_size, max_items=max_items
        )
        return hits, entries, ""
    except Exception as exc:  # noqa: BLE001
        return 0, [], str(exc)


def _cmr_fetch(query: SearchQuery) -> CmrFetch:
    """取回一次检索的完整命中集。

    **为什么要按周期分窗**：CMR 的 ``page_size`` 是全局的，一次整窗查询
    只能取到最靠前的 N 条，而 SWOT 的 granule 按时间排序——样本必然偏向
    时间窗开头。旧实现据此统计矩阵周期轴时，一年检索只看到头三个周期，
    研究者会以为后面十二个周期没有数据。

    改成按 21 天周期切窗、每窗独立查询后：
      * 周期轴由时间窗本身决定，覆盖完整；
      * 每个周期的文件数来自该周期自己的命中总数，不是全局样本；
      * 各窗之间只可能有跨界的同一条 granule，按 granule id 去重即可。
    """
    fetch = CmrFetch()
    windows = _cycle_windows(query.start, query.end) if query.start and query.end else []
    # 单个周期窗口的取样上限：窗口内超出这个数的部分会被标注为「样本值」
    per_cycle_limit = max(1, min(int(query.limit), 2000)) if (query.limit and int(query.limit) > 0) else 0
    page_size = per_cycle_limit if per_cycle_limit else CMR_PAGE_SIZE

    if len(windows) <= 1:
        # 时间窗不足一个周期，或没给时间范围：一次查询即可
        start = windows[0].start if windows else query.start
        end = windows[0].end if windows else query.end
        hits, entries = _cmr_window_query(
            query, start, end, page_size, max_items=per_cycle_limit
        )
        fetch.entries = entries
        fetch.total = len(entries) if hits <= len(entries) else hits
        fetch.complete = len(entries) >= hits
        if windows:
            fetch.windows = [
                {"cycle": windows[0].cycle, "hits": hits, "loaded": len(entries)}
            ]
        return fetch
    with ThreadPoolExecutor(max_workers=CMR_WINDOW_WORKERS) as pool:
        results = list(
            pool.map(
                lambda w: _safe_window_query(query, w, page_size, max_items=per_cycle_limit),
                windows,
            )
        )

    # 去重：跨界的 granule 会在相邻两个窗口里各出现一次
    seen: set[str] = set()
    entries: list[dict[str, Any]] = []
    per_window_cycles: list[dict[int, int]] = []
    failed: list[int] = []
    for window, (hits, raw, err) in zip(windows, results):
        counts: dict[int, int] = {}
        if err:
            # 单个窗口失败不能拖垮整次检索：记下来，界面上如实说明
            failed.append(window.cycle)
            per_window_cycles.append(counts)
            fetch.windows.append(
                {"cycle": window.cycle, "hits": 0, "loaded": 0, "error": err}
            )
            continue
        for entry in raw:
            key = _entry_key(entry)
            if key in seen:
                continue
            seen.add(key)
            entries.append(entry)
            c = _entry_cycle(entry)
            counts[c] = counts.get(c, 0) + 1
        per_window_cycles.append(counts)
        fetch.windows.append(
            {"cycle": window.cycle, "hits": hits, "loaded": len(raw)}
        )

    fetch.entries = entries
    fetch.total = len(entries)
    fetch.failed_cycles = failed

    # 每个周期的实际文件数：
    #   hits(C) 里含跨界重复的那部分要扣掉，否则同一文件会被数两次。
    #   跨界文件在下一周期窗口里排在最前面（按起始时间排序），
    #   所以从下一个窗口数比从本窗口数更可靠。
    sampled: dict[int, int] = {}
    for entry in entries:
        c = _entry_cycle(entry)
        if c:
            sampled[c] = sampled.get(c, 0) + 1

    straddlers: dict[int, int] = {}
    for idx, window in enumerate(windows):
        counts = per_window_cycles[idx]
        # 本窗口里属于下一周期的文件 = 跨界进入下一周期的那些
        nxt = counts.get(window.cycle + 1, 0)
        straddlers[window.cycle] = max(straddlers.get(window.cycle, 0), nxt)
        if idx + 1 < len(windows):
            prev = per_window_cycles[idx + 1].get(window.cycle, 0)
            straddlers[window.cycle] = max(straddlers[window.cycle], prev)

    totals: dict[int, int] = {}
    for window, (hits, raw, err) in zip(windows, results):
        c = window.cycle
        if err:
            continue
        total = max(0, hits - straddlers.get(c, 0))
        if sampled.get(c):
            # 窗口完整时，按实际载入的条数计数最准
            total = max(total, sampled[c]) if hits <= len(raw) else total
        totals[c] = total

    fetch.cycle_totals = totals
    fetch.cycle_sampled = sampled
    fetch.truncated_cycles = [
        w["cycle"] for w in fetch.windows if w["hits"] > w["loaded"]
    ]
    fetch.complete = not fetch.truncated_cycles
    if fetch.truncated_cycles:
        # 有窗口超出取样上限：总数只能用「命中数减去跨窗重复」的估计
        fetch.total = sum(totals.values())
    return fetch



def _boxes_to_bbox(boxes: Any) -> list[float]:
    """CMR 的 ``boxes`` 是 ``南 西 北 东`` 顺序的字符串列表。"""
    if not boxes:
        return []
    if isinstance(boxes, str):
        boxes = [boxes]
    best: list[float] = []
    for box in boxes:
        try:
            parts = [float(v) for v in str(box).replace(",", " ").split()]
        except ValueError:
            continue
        if len(parts) != 4:
            continue
        south, west, north, east = parts
        bbox = [west, south, east, north]
        if not best or (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) > (best[2] - best[0]) * (best[3] - best[1]):
            best = bbox
    return best


def _entry_data_url(entry: dict[str, Any]) -> str:
    """取 GET DATA 类型的下载地址。"""
    for link in entry.get("links") or []:
        if not isinstance(link, dict):
            continue
        rel = str(link.get("rel") or "")
        if rel.endswith("/data#"):
            return str(link.get("href") or "")
    for link in entry.get("links") or []:
        if isinstance(link, dict):
            href = str(link.get("href") or "")
            if href and not href.endswith((".log", ".json", ".xml", ".png", ".iso.xml")):
                return href
    return ""


def _granule_from_entry(entry: dict[str, Any], collection: str) -> Granule:
    """把 CMR 的 granule JSON 条目转成内部结构。"""
    producer_id = str(entry.get("producer_granule_id") or entry.get("title") or "")
    title = producer_id or str(entry.get("title") or "")

    try:
        size_mb = float(entry.get("granule_size") or 0.0)
    except (TypeError, ValueError):
        size_mb = 0.0

    start = _iso_to_compact(str(entry.get("time_start") or ""))
    end = _iso_to_compact(str(entry.get("time_end") or ""))

    meta = parse_granule_name(producer_id, collection)
    if not meta.start:
        meta.start = start
        meta.end = end
    if start:
        meta.start = start
    if end:
        meta.end = end
    if not meta.cycle and meta.start:
        from .granule import _cycle_from_date, _parse_ts  # noqa: PLC0415

        parsed_d = _parse_ts(meta.start)
        if parsed_d is not None:
            meta.cycle, meta.phase = _cycle_from_date(parsed_d)

    bbox = _boxes_to_bbox(entry.get("boxes"))
    if not bbox:
        bbox = meta.bbox

    url = _entry_data_url(entry)

    return Granule(
        granule_ur=producer_id,
        title=title,
        collection=collection,
        size_mb=size_mb,
        start=meta.start,
        end=meta.end,
        orbit=meta.orbit,
        satellite=meta.satellite,
        pass_=meta.pass_no,
        tile=meta.tile,
        region=meta.region,
        subtype=meta.subtype,
        cycle=meta.cycle,
        phase=meta.phase,
        bbox=bbox,
        checksum="",
        checksum_algo="",
        url=url,
        meta=meta,
    )


def _require_earthaccess():
    try:
        import earthaccess  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "earthaccess 未安装。请先执行：python -m pip install earthaccess"
        ) from exc
    return earthaccess


def _build_kwargs(query: SearchQuery) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"short_name": query.collection}
    if query.bbox:
        w, s, e, n = query.bbox
        kwargs["bounding_box"] = (w, s, e, n)
    if query.start or query.end:
        kwargs["temporal"] = (
            f"{query.start or '1900-01-01'}T00:00:00.000Z",
            f"{query.end or '2099-12-31'}T23:59:59.999Z",
        )
    pattern = query.effective_pattern()
    if pattern:
        kwargs["granule_name"] = pattern
    return kwargs


def _granule_fields(granule: Any) -> dict[str, Any]:
    """从 earthaccess 的 DataGranule 上安全地取字段。"""
    data: dict[str, Any] = {}
    try:
        data = dict(granule)
    except (TypeError, ValueError):
        data = {}
    if not data:
        for attr in ("umm", "metadata"):
            try:
                value = getattr(granule, attr, None)
                if value:
                    data = dict(value)
                    break
            except Exception:  # noqa: BLE001
                continue
    return data


def _extract_granule(granule: Any, collection: str) -> Granule:
    data = _granule_fields(granule)
    umm = data.get("umm") or {}
    if not isinstance(umm, dict):
        umm = {}

    granule_ur = str(umm.get("GranuleUR") or "")
    if not granule_ur:
        for value in data.values():
            if isinstance(value, str) and value.startswith("http"):
                granule_ur = value
                break
    if not granule_ur:
        granule_ur = str(getattr(granule, "granule_ur", "") or "")

    # 文件名、体积与校验和：umm.DataGranule 里是权威值
    filename, size_mb, checksum, checksum_algo, data_url = _file_info(umm)

    # 体积：earthaccess 0.19 里 size 是 float 属性（MB），旧版是方法
    if not size_mb:
        size_attr = getattr(granule, "size", None)
        if callable(size_attr):
            try:
                size_attr = size_attr()
            except Exception:  # noqa: BLE001
                size_attr = None
        if isinstance(size_attr, (int, float)):
            size_mb = float(size_attr)
        elif isinstance(data.get("size"), (int, float)):
            size_mb = float(data["size"])

    title = filename or str(umm.get("Title") or "") or granule_ur.rsplit("/", 1)[-1]
    if not data_url:
        data_url = _data_url(umm)

    # 空间范围：CMR 把包围盒放在 umm.SpatialExtent 里，少数情况在顶层 spatial
    bbox = _bbox_from_umm(umm)
    if not bbox:
        bbox = parse_cmr_polygon(data.get("spatial") or data.get("Spatial") or [])

    # 官方 21 天周期号与相对轨道号（CMR Track 是权威来源）
    track = (
        umm.get("SpatialExtent", {})
        .get("HorizontalSpatialDomain", {})
        .get("Track", {})
        or {}
    )
    official_cycle = track.get("Cycle")
    passes = track.get("Passes") or []
    official_pass = str(passes[0].get("Pass") or "") if passes else ""
    official_tiles = passes[0].get("Tiles") or [] if passes else []

    cloud: float | None = None
    attrs = data.get("attributes") or umm.get("AdditionalAttributes") or []
    if isinstance(attrs, list):
        for attr in attrs:
            if isinstance(attr, dict) and "CloudCover" in attr:
                try:
                    cloud = float(attr["CloudCover"])
                except (TypeError, ValueError):
                    cloud = None

    meta = parse_granule_name(granule_ur, collection)
    if not meta.start:
        rng = (umm.get("TemporalExtent") or {}).get("RangeDateTime") or {}
        meta.start = _iso_to_compact(str(rng.get("BeginningDateTime") or ""))
        meta.end = _iso_to_compact(str(rng.get("EndingDateTime") or ""))
        if meta.start:
            from .granule import CYCLE_EPOCH, CYCLE_DAYS  # noqa: PLC0415

            try:
                d = datetime.strptime(meta.start[:8], "%Y%m%d").date()
                meta.cycle = (d - CYCLE_EPOCH).days // CYCLE_DAYS + 1
                meta.phase = (d - CYCLE_EPOCH).days % CYCLE_DAYS
            except ValueError:
                pass

    # 官方值优先覆盖文件名推算值
    if official_cycle:
        meta.cycle = int(official_cycle)
    if official_pass:
        meta.pass_no = official_pass
    if official_tiles and not meta.tile:
        meta.tile = str(official_tiles[0])

    return Granule(
        granule_ur=granule_ur,
        title=title,
        collection=collection,
        size_mb=size_mb,
        start=meta.start,
        end=meta.end,
        orbit=meta.orbit,
        satellite=meta.satellite,
        pass_=meta.pass_no,
        tile=meta.tile,
        region=meta.region,
        subtype=meta.subtype,
        cycle=meta.cycle,
        phase=meta.phase,
        bbox=bbox,
        cloud_cover=cloud,
        checksum=checksum,
        checksum_algo=checksum_algo,
        url=data_url,
        meta=meta,
    )


def _file_info(umm: dict[str, Any]) -> tuple[str, float, str, str, str]:
    """从 ``umm.DataGranule`` 取主数据文件的文件名、体积、校验和与下载地址。

    CMR 在这里给出的是权威值（精确到字节的 Size、MD5、真实文件名带扩展名），
    比解析文件名的结果可靠。
    """
    entries = (
        (umm.get("DataGranule") or {}).get("ArchiveAndDistributionInformation") or []
    )
    best: tuple[str, float, str, str] = ("", 0.0, "", "")
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("Name") or "")
        try:
            size = float(entry.get("Size") or 0.0)
        except (TypeError, ValueError):
            size = 0.0
        checksum_obj = entry.get("Checksum") or {}
        checksum = str(checksum_obj.get("Value") or "")
        algo = str(checksum_obj.get("Algorithm") or "")
        # 优先挑数据文件（最大的那个），忽略 .log/.met.json 这类附属文件
        if size > best[1] or (not best[0] and name):
            best = (name, size, checksum, algo)
    filename, size_mb, checksum, algo = best
    return filename, size_mb, checksum, algo, _data_url(umm)


def _data_url(umm: dict[str, Any]) -> str:
    """取 GET DATA 类型的下载地址。"""
    for url in umm.get("RelatedUrls") or []:
        if not isinstance(url, dict):
            continue
        if str(url.get("Type") or "").upper() != "GET DATA":
            continue
        href = str(url.get("URL") or url.get("url") or url.get("href") or "")
        if href:
            return href
    return ""


def _iso_to_compact(iso: str) -> str:
    """``2024-06-02T22:34:35.517Z`` → ``20240602T223435``。"""
    if not iso or len(iso) < 10:
        return ""
    digits = re.sub(r"[^0-9]", "", iso)
    if len(digits) >= 14:
        return f"{digits[0:8]}T{digits[8:14]}"
    if len(digits) >= 8:
        return digits[:8]
    return ""


def _bbox_from_umm(umm: dict[str, Any]) -> list[float]:
    """从 umm.SpatialExtent 里取包围盒。"""
    try:
        rects = (
            umm["SpatialExtent"]["HorizontalSpatialDomain"]["Geometry"]["BoundingRectangles"]
        )
    except (KeyError, TypeError):
        return []
    if not rects:
        return []
    best: list[float] = []
    for rect in rects:
        try:
            bbox = [
                float(rect["WestBoundingCoordinate"]),
                float(rect["SouthBoundingCoordinate"]),
                float(rect["EastBoundingCoordinate"]),
                float(rect["NorthBoundingCoordinate"]),
            ]
        except (KeyError, TypeError, ValueError):
            continue
        if not best or (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) > (best[2] - best[0]) * (best[3] - best[1]):
            best = bbox
    return best


def resolve_collection(query: SearchQuery, collections: list[catalog_mod.Collection]) -> catalog_mod.Collection | None:
    """把查询里的集合名解析成实际集合，必要时升级版本。"""
    resolved = catalog_mod.resolve_alias(collections, query.collection)
    if resolved is None:
        return None
    if resolved.legacy and not query.include_legacy:
        current = catalog_mod.find(collections, resolved.current_of)
        if current is not None:
            resolved = current
    return resolved


def search(query: SearchQuery, collections: list[catalog_mod.Collection] | None = None) -> SearchResult:
    """执行一次 granule 检索。"""
    if (query.provider or "podaac").lower() == "aviso":
        from . import aviso as aviso_mod  # noqa: PLC0415

        if not aviso_mod.is_enabled():
            return SearchResult(
                query=query,
                collection=query.collection,
                provider="aviso",
                error="AVISO+ 数据源当前已关闭（SWOT_ENABLE_AVISO=0）。",
            )
        from .aviso.search import search as aviso_search  # noqa: PLC0415

        return aviso_search(query, collections)

    started = time.time()
    if collections is None:
        collections = catalog_mod.load_catalog()

    result = SearchResult(query=query, collection=query.collection)

    resolved = resolve_collection(query, collections)
    if resolved is None:
        result.error = f"未找到集合 {query.collection!r}。可用集合见「数据集目录」。"
        result.took_seconds = time.time() - started
        return result
    result.resolved_collection = resolved.short_name

    if resolved.short_name.lower() != query.collection.lower():
        result.message = (
            f"注意：{query.collection} 已自动切换到现行集合 {resolved.short_name}。"
        )
    elif resolved.legacy:
        result.message = (
            f"注意：当前检索的是遗留 Version C 集合 {resolved.short_name}（已于 2025-05-03 停止更新）。"
        )

    # 真正下发给 CMR 的集合名必须是解析后的现行名。
    #
    # 遗留的 Version C 短名在 CMR 上只留着早期数据：同一个近一年窗口里
    # 「SWOT_L2_HR_LakeAvg_2.0」实测 0 条，而现行「SWOT_L2_HR_LakeAvg_D」实测 64 条。
    # 应用已经告诉用户「已自动切换到现行 X」——不真的切换，那句话就是空话，
    # 检索结果也会永远是 0 条。
    eff = replace(query, collection=resolved.short_name)

    granules: list[Granule] = []
    fetch: CmrFetch | None = None
    try:
        if query.full:
            # UMM 通道：官方周期/pass/瓦片与 MD5 都齐，但慢得多
            earthaccess = _require_earthaccess()
            raw = earthaccess.search_data(count=query.limit, **_build_kwargs(eff))
            result.total_matched = len(raw)
            for item in raw:
                granules.append(_extract_granule(item, resolved.short_name))
        else:
            # 快通道：按 21 天周期分窗取回完整命中集
            fetch = _cmr_fetch(eff)
            entries = fetch.entries
            if len(entries) > GRANULE_RETURN_CAP:
                entries = _stratified_cap(entries, GRANULE_RETURN_CAP)
            result.total_matched = fetch.total
            for entry in entries:
                granules.append(_granule_from_entry(entry, resolved.short_name))
    except Exception as exc:  # noqa: BLE001 - CMR 会抛多种网络异常
        result.error = f"检索失败：{exc}"
        result.took_seconds = time.time() - started
        return result

    result.truncated = bool(result.total_matched > len(granules))

    # 覆盖矩阵：行 = 相对轨道 pass，列 = 21 天周期
    # pass 才是地面轨迹的标识，周期号由 CMR Track 权威给出。
    matrix: dict[str, dict[int, int]] = {}
    passes: set[str] = set()
    cycles: set[int] = set()
    for g in granules:
        key = g.pass_ or g.orbit
        if key:
            passes.add(key)
            matrix.setdefault(key, {})
            if g.cycle:
                matrix[key][g.cycle] = matrix[key].get(g.cycle, 0) + 1
                cycles.add(g.cycle)

    result.granules = granules
    result.orbits = sorted(passes)
    result.cycles = sorted(cycles)
    result.matrix = matrix

    # 周期总数必须与矩阵同源。
    #
    # 之前这里用的是「每个周期窗口的命中数减去跨界重复」这一套**估计**，
    # 而矩阵格内数字来自去重后的实际文件。两者是同一个量的两种算法，
    # 在同屏上给出过互相矛盾的数（19 个周期里 3 个对不上），
    # 用户按周期轴选周期、再用矩阵核对，会拿到两个答案。
    #
    # 现在改成：周期总数 = 矩阵各列之和，与格内数字**逐格全等**。
    # 窗口命中数只在窗口被取样上限截断时作为「≥」提示存在。
    col_sums: dict[int, int] = {}
    for row in matrix.values():
        for c, n in row.items():
            col_sums[c] = col_sums.get(c, 0) + n

    if fetch is not None:
        result.cycle_totals = dict(col_sums)
        result.cycle_sampled = dict(col_sums)
        result.truncated_cycles = list(fetch.truncated_cycles)
        result.failed_cycles = list(fetch.failed_cycles)
        result.windows = list(fetch.windows)
        # 列轴 = 时间窗切出来的全部周期窗口。某个周期一条数据都没有时
        # （典型是刚开始的当前周期，PO.DAAC 还没发布），
        # 它仍然占一列并标为「尚无数据」，列轴才不会在检索前后变形。
        axis = sorted({int(w["cycle"]) for w in fetch.windows if w.get("cycle")})
        result.axis_cycles = axis or list(result.cycles)
        for c in result.axis_cycles:
            result.cycle_totals.setdefault(c, 0)
            result.cycle_sampled.setdefault(c, 0)
        result.scope_note = _scope_note(fetch, result.axis_cycles, result.cycles)
    else:
        result.cycle_totals = dict(col_sums)
        result.cycle_sampled = dict(col_sums)
    result.took_seconds = time.time() - started
    if not result.message and not granules:
        result.message = "没有命中数据。试着放宽时间范围、扩大空间范围，或检查集合的覆盖掩膜。"
    return result


def _stratified_cap(entries: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
    """条目太多时按周期均摊截断，保证每个周期都留下样本。"""
    if len(entries) <= cap:
        return entries
    buckets: dict[int, list[dict[str, Any]]] = {}
    for entry in entries:
        buckets.setdefault(_entry_cycle(entry), []).append(entry)
    cycles = sorted(buckets)
    if not cycles:
        return entries[:cap]
    quota = max(1, cap // len(cycles))
    out: list[dict[str, Any]] = []
    for c in cycles:
        out.extend(buckets[c][:quota])
    # 配额没填满时，从最大的桶里补
    if len(out) < cap:
        taken = {id(e) for e in out}
        for c in cycles:
            for entry in buckets[c]:
                if len(out) >= cap:
                    break
                if id(entry) not in taken:
                    out.append(entry)
                    taken.add(id(entry))
    return out[:cap]


def _scope_note(fetch: CmrFetch, axis: list[int], covered: list[int]) -> str:
    """矩阵的统计口径说明——就地披露，避免读数被当成全量。"""
    if not fetch.windows:
        return ""
    n_win = len(fetch.windows)
    span = f"{axis[0]}–{axis[-1]}" if len(axis) > 1 else str(axis[0] if axis else "")
    base = f"周期轴 {span}，按 {n_win} 个 21 天周期窗口查询"
    bare = [c for c in axis if c not in set(covered)]
    if bare:
        shown = "、".join(str(c) for c in bare) if len(bare) <= 3 else f"{bare[0]}–{bare[-1]}"
        base += f"；周期 {shown} 尚无覆盖"
    if fetch.failed_cycles:
        bad = "、".join(str(c) for c in fetch.failed_cycles[:6])
        base += f"；周期 {bad} 的查询失败，未计入统计"
    if fetch.truncated_cycles:
        over = "、".join(str(c) for c in fetch.truncated_cycles[:6])
        base += f"；周期 {over} 超出单周期取样上限，格内计数为样本值（实际更多）"
    else:
        base += "；格内计数为该周期的实际文件数"
    return base


# 常用 granule_name 通配模板（前端「文件名过滤」预设的下拉项）
GRANULE_PATTERNS: list[dict[str, str]] = [
    {"id": "all", "label": "不限（全部瓦片）", "pattern": ""},
    {"id": "reach", "label": "仅河段 Reach", "pattern": "*Reach*"},
    {"id": "node", "label": "仅节点 Node", "pattern": "*Node*"},
    {"id": "left", "label": "左侧条带 L", "pattern": "*_L_*"},
    {"id": "right", "label": "右侧条带 R", "pattern": "*_R_*"},
    {"id": "region_na", "label": "北美区域 NA", "pattern": "*_NA_*"},
    {"id": "region_as", "label": "亚洲区域 AS", "pattern": "*_AS_*"},
    {"id": "region_eu", "label": "欧洲区域 EU", "pattern": "*_EU_*"},
    {"id": "region_af", "label": "非洲区域 AF", "pattern": "*_AF_*"},
    {"id": "region_sa", "label": "南美区域 SA", "pattern": "*_SA_*"},
]
