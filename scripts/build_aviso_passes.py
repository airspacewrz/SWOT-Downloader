#!/usr/bin/env python
"""一次性生成 AVISO+ SWOT 轨道 pass 足迹表（passes_science.json / passes_calval.json）。

数据源为 NASA CMR 公开的 SWOT_L2_LR_SSH_BASIC_D 元数据（无需 Earthdata/AVISO 账号）。
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

CMR_GRANULES_URL = "https://cmr.earthdata.nasa.gov/search/granules.json"
OUT_DIR = Path(__file__).resolve().parents[1] / "swot_tool" / "data" / "aviso"

_PASS_RE = re.compile(r"SWOT_L2_LR_SSH_[^_]+_(\d{3})_(\d{3})_")


def _extract_raw_rings(entry: dict[str, Any]) -> list[list[list[float]]]:
    """解析 CMR entry['polygons']（lat lon 序列）为 [[lon, lat], ...] 环列表。"""
    polys = entry.get("polygons") or []
    rings: list[list[list[float]]] = []
    for item in polys:
        if isinstance(item, dict):
            seq = item.get("value") or []
        elif isinstance(item, (list, tuple)):
            seq = item
        elif isinstance(item, str):
            seq = [item]
        else:
            continue
        for poly_str in seq:
            if not isinstance(poly_str, str):
                continue
            nums = []
            for tok in poly_str.split():
                try:
                    nums.append(float(tok))
                except ValueError:
                    continue
            if len(nums) < 6:
                continue
            # CMR polygons 顺序为 lat lon lat lon ...
            pts = [[round(nums[i + 1], 2), round(nums[i], 2)] for i in range(0, len(nums) - 1, 2)]
            if pts[0] != pts[-1]:
                pts.append(list(pts[0]))
            rings.append(pts)
    return rings


def _simplify_ring(pts: list[list[float]], max_vertices: int = 28) -> list[list[float]]:
    if len(pts) <= max_vertices:
        return pts
    step = (len(pts) - 1) / (max_vertices - 1)
    out = [pts[int(round(i * step))] for i in range(max_vertices - 1)]
    out.append(list(out[0]))
    return out


def _ring_entry(pts: list[list[float]]) -> dict[str, Any]:
    simp = _simplify_ring(pts)
    xs = [p[0] for p in simp]
    ys = [p[1] for p in simp]
    return {
        "bbox": [round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)],
        "ring": simp,
    }


def _fetch_cmr_window(start_iso: str, end_iso: str) -> list[dict[str, Any]]:
    params = {
        "short_name": "SWOT_L2_LR_SSH_BASIC_D",
        "temporal": f"{start_iso},{end_iso}",
        "page_size": "200",
        "sort_key": "start_date",
    }
    url = CMR_GRANULES_URL + "?" + urllib.parse.urlencode(params)
    headers = {"User-Agent": "swot-console/1.0", "Accept": "application/json"}
    entries: list[dict[str, Any]] = []
    for _ in range(20):
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.load(resp)
            search_after = resp.headers.get("cmr-search-after")
        batch = payload.get("feed", {}).get("entry", []) or []
        entries.extend(batch)
        if not batch or not search_after:
            break
        headers = dict(headers)
        headers["cmr-search-after"] = search_after
    return entries


def _collect_passes(windows: list[tuple[str, str]], phase: str) -> dict[str, list[dict[str, Any]]]:
    passes: dict[str, list[dict[str, Any]]] = {}
    for start_iso, end_iso in windows:
        for entry in _fetch_cmr_window(start_iso, end_iso):
            gid = str(entry.get("producer_granule_id") or entry.get("title") or "")
            m = _PASS_RE.search(gid)
            if not m:
                continue
            cycle = int(m.group(1))
            pass_no = m.group(2)
            if phase == "calval" and cycle < 474:
                continue
            if phase == "science" and cycle >= 474:
                continue
            if pass_no in passes:
                continue
            raw_rings = _extract_raw_rings(entry)
            if not raw_rings:
                continue
            passes[pass_no] = [_ring_entry(r) for r in raw_rings]
    return dict(sorted(passes.items()))


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    science = _collect_passes(
        [
            ("2024-06-19T00:00:00Z", "2024-07-12T23:59:59Z"),
            ("2024-07-13T00:00:00Z", "2024-08-05T23:59:59Z"),
        ],
        "science",
    )
    calval = _collect_passes(
        [
            ("2023-04-04T00:00:00Z", "2023-04-12T23:59:59Z"),
        ],
        "calval",
    )

    sci_path = OUT_DIR / "passes_science.json"
    cal_path = OUT_DIR / "passes_calval.json"
    sci_path.write_text(
        json.dumps({"phase": "science", "count": len(science), "passes": science}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    cal_path.write_text(
        json.dumps({"phase": "calval", "count": len(calval), "passes": calval}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(f"Generated {sci_path}: {len(science)} passes ({sci_path.stat().st_size // 1024} KB)")
    print(f"Generated {cal_path}: {len(calval)} passes ({cal_path.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
