"""AVISO+ SWOT 轨道 pass 足迹表加载与精确多边形-矩形相交过滤。"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "aviso"

_TABLES_LOCK = threading.Lock()
_TABLES: dict[str, dict[str, list[dict[str, Any]]]] = {}


def _table_path(phase: str) -> Path:
    norm = "calval" if (phase or "").lower() == "calval" else "science"
    return DATA_DIR / f"passes_{norm}.json"


def load_pass_table(phase: str) -> dict[str, list[dict[str, Any]]]:
    """懒加载并缓存指定任务阶段（``science`` / ``calval``）的 pass 足迹表。"""
    norm = "calval" if (phase or "").lower() == "calval" else "science"
    with _TABLES_LOCK:
        if norm in _TABLES:
            return _TABLES[norm]
    path = _table_path(norm)
    table: dict[str, list[dict[str, Any]]] = {}
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            raw_passes = payload.get("passes") if isinstance(payload, dict) else None
            if isinstance(raw_passes, dict):
                for pass_key, rings in raw_passes.items():
                    if not isinstance(rings, list):
                        continue
                    parsed_rings: list[dict[str, Any]] = []
                    for r in rings:
                        if isinstance(r, dict) and r.get("ring") and r.get("bbox"):
                            parsed_rings.append(
                                {
                                    "bbox": [float(v) for v in r["bbox"]],
                                    "ring": [[float(pt[0]), float(pt[1])] for pt in r["ring"]],
                                }
                            )
                    if parsed_rings:
                        table[str(pass_key).zfill(3)] = parsed_rings
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            table = {}
    with _TABLES_LOCK:
        _TABLES[norm] = table
        return _TABLES[norm]


def clear_pass_table_cache() -> None:
    with _TABLES_LOCK:
        _TABLES.clear()


def bbox_intersects(a: list[float], b: list[float]) -> bool:
    """判断两个 [west, south, east, north] 矩形是否相交（支持跨 180° 经线）。"""
    if len(a) != 4 or len(b) != 4:
        return False
    # 若高度不重叠则直接不相交
    if a[3] < b[1] or b[3] < a[1]:
        return False
    for aw, ae in _split_lon_span(a[0], a[2]):
        for bw, be in _split_lon_span(b[0], b[2]):
            if not (ae < bw or be < aw):
                return True
    return False


def _split_lon_span(w: float, e: float) -> list[tuple[float, float]]:
    if w <= e:
        return [(w, e)]
    return [(w, 180.0), (-180.0, e)]


def _split_bbox_antimeridian(bbox: list[float]) -> list[list[float]]:
    w, s, e, n = bbox
    if w <= e:
        return [[w, s, e, n]]
    return [[w, s, 180.0, n], [-180.0, s, e, n]]


def _point_in_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    """射线法判断点是否在闭合多边形环内。"""
    n = len(ring)
    if n < 3:
        return False
    inside = False
    x1, y1 = ring[-1]
    for x2, y2 in ring:
        if ((y1 > lat) != (y2 > lat)) and (
            lon < (x2 - x1) * (lat - y1) / ((y2 - y1) or 1e-12) + x1
        ):
            inside = not inside
        x1, y1 = x2, y2
    return inside


def _orient(p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]) -> float:
    return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])


def _on_segment(p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]) -> bool:
    return (
        min(p[0], r[0]) - 1e-9 <= q[0] <= max(p[0], r[0]) + 1e-9
        and min(p[1], r[1]) - 1e-9 <= q[1] <= max(p[1], r[1]) + 1e-9
    )


def _segments_intersect(
    p1: tuple[float, float],
    p2: tuple[float, float],
    q1: tuple[float, float],
    q2: tuple[float, float],
) -> bool:
    if max(p1[0], p2[0]) < min(q1[0], q2[0]) - 1e-9 or max(q1[0], q2[0]) < min(p1[0], p2[0]) - 1e-9:
        return False
    if max(p1[1], p2[1]) < min(q1[1], q2[1]) - 1e-9 or max(q1[1], q2[1]) < min(p1[1], p2[1]) - 1e-9:
        return False
    o1 = _orient(p1, p2, q1)
    o2 = _orient(p1, p2, q2)
    o3 = _orient(q1, q2, p1)
    o4 = _orient(q1, q2, p2)
    if (o1 > 0 and o2 < 0 or o1 < 0 and o2 > 0) and (o3 > 0 and o4 < 0 or o3 < 0 and o4 > 0):
        return True
    if abs(o1) <= 1e-9 and _on_segment(p1, q1, p2):
        return True
    if abs(o2) <= 1e-9 and _on_segment(p1, q2, p2):
        return True
    if abs(o3) <= 1e-9 and _on_segment(q1, p1, q2):
        return True
    if abs(o4) <= 1e-9 and _on_segment(q1, p2, q2):
        return True
    return False


def ring_intersects_bbox(ring: list[list[float]], bbox: list[float], ring_bbox: list[float] | None = None) -> bool:
    """精确判定 2D 多边形环是否与轴对齐矩形相交。"""
    if len(ring) < 3 or len(bbox) != 4:
        return False
    if ring_bbox is not None and not bbox_intersects(ring_bbox, bbox):
        return False

    w, s, e, n = bbox
    # 1) 任意环顶点落入 bbox
    for x, y in ring:
        if w <= x <= e and s <= y <= n:
            return True
    # 2) 任意 bbox 四角落入环内（应对 bbox 较小且完全位于条带内部的情况）
    for cx, cy in ((w, s), (w, n), (e, s), (e, n)):
        if _point_in_ring(cx, cy, ring):
            return True
    # 3) 环边与 bbox 四边相交
    box_edges = (
        ((w, s), (e, s)),
        ((e, s), (e, n)),
        ((e, n), (w, n)),
        ((w, n), (w, s)),
    )
    prev = (ring[-1][0], ring[-1][1])
    for pt in ring:
        cur = (pt[0], pt[1])
        for b1, b2 in box_edges:
            if _segments_intersect(prev, cur, b1, b2):
                return True
        prev = cur
    return False


def pass_intersects_bbox(pass_no: str, phase: str, bbox: list[float] | None) -> bool:
    """判断指定 pass 轨迹是否与查询 bbox 相交。

    当足迹表缺失或 pass 未收录时安全降级返回 ``True``，不误删结果。
    """
    if not bbox or len(bbox) != 4:
        return True
    table = load_pass_table(phase)
    if not table:
        return True
    rings = table.get(str(pass_no).zfill(3))
    if not rings:
        return True

    for qbox in _split_bbox_antimeridian(bbox):
        for item in rings:
            if ring_intersects_bbox(item["ring"], qbox, item.get("bbox")):
                return True
    return False


def pass_footprint_bbox(
    pass_no: str,
    phase: str,
    query_bbox: list[float] | None = None,
) -> list[float]:
    """返回用于前端轨道覆盖板绘制的紧凑包围盒 [w, s, e, n]。

    当提供了 ``query_bbox`` 时，按查询纬度带对条带顶点裁剪，使地图上的覆盖框
    紧凑贴合研究区附近的条带宽度，而不是占满整个半球的巨大矩形。
    """
    table = load_pass_table(phase)
    rings = table.get(str(pass_no).zfill(3)) if table else None
    if not rings:
        return []

    if query_bbox and len(query_bbox) == 4:
        qboxes = _split_bbox_antimeridian(query_bbox)
        matched_rings: list[dict[str, Any]] = []
        for item in rings:
            for qb in qboxes:
                if ring_intersects_bbox(item["ring"], qb, item.get("bbox")):
                    matched_rings.append(item)
                    break
        target_rings = matched_rings or rings
        _, qs, _, qn = query_bbox
        lat_lo, lat_hi = qs - 3.0, qn + 3.0
        xs: list[float] = []
        ys: list[float] = []
        for item in target_rings:
            for lon, lat in item["ring"]:
                if lat_lo <= lat <= lat_hi:
                    xs.append(lon)
                    ys.append(lat)
        if xs and ys:
            return [
                round(min(xs), 3),
                round(max(-90.0, min(ys)), 3),
                round(max(xs), 3),
                round(min(90.0, max(ys)), 3),
            ]
        # 顶点稀疏未落在纬度带内时，对命中环做与查询扩展框的交集
        b = target_rings[0]["bbox"]
        qw, _, qe, _ = query_bbox
        return [
            round(max(b[0], qw - 5.0) if qw <= qe else b[0], 3),
            round(max(b[1], lat_lo), 3),
            round(min(b[2], qe + 5.0) if qw <= qe else b[2], 3),
            round(min(b[3], lat_hi), 3),
        ]

    # 无查询框时取面积最大的多边形环的 bbox
    best = max(
        (item["bbox"] for item in rings),
        key=lambda b: (b[2] - b[0]) * (b[3] - b[1]),
    )
    return [round(v, 3) for v in best]
