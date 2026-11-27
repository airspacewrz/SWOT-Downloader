"""AVISO+ SWOT_L3_LR_SSH 检索引擎（基于 TDS XML 与双阶段周期裁剪）。"""

from __future__ import annotations

import fnmatch
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any

from ..search import GRANULE_RETURN_CAP, Granule, SearchQuery, SearchResult
from . import geometry, registry, tds

CALVAL_EPOCH = date(2023, 3, 29)
CALVAL_END = date(2023, 7, 11)
CALVAL_FIRST_CYCLE = 474
CALVAL_MAX_CYCLE = 578

SCIENCE_EPOCH = date(2023, 7, 12)
SCIENCE_DAYS = 21

MAX_MATRIX_CYCLES = 60
TDS_FETCH_WORKERS = 3

_FILENAME_RE = re.compile(
    r"^SWOT_L3_LR_SSH_(?P<sub>Basic|Expert|Technical|Unsmoothed)_"
    r"(?P<cycle>\d{3})_(?P<pass>\d{3})_"
    r"(?P<start>\d{8}T\d{6})_(?P<end>\d{8}T\d{6})_"
    r"v(?P<ver>[\d.]+)\.nc$"
)

_BRANCH_PRIORITY = {"reproc": 0, "": 1, "forward": 2}


def cycles_for_window(start: date, end: date) -> list[tuple[int, str]]:
    """把时间窗映射到 SWOT CalVal（1 天重复，474 起）与 Science（21 天重复，1 起）周期列表。

    按真实时间先后排序（CalVal 在前、Science 在后）。
    """
    if end < start:
        start, end = end, start
    out: list[tuple[int, str]] = []

    # CalVal cycle 474 首条轨道从 2023-03-28 23:44 UTC 起
    if end >= date(2023, 3, 28) and start <= CALVAL_END:
        if start == date(2023, 3, 28) and end == date(2023, 3, 28):
            out.append((CALVAL_FIRST_CYCLE, "calval"))
        else:
            d = max(start, CALVAL_EPOCH)
            stop = min(end, CALVAL_END)
            while d <= stop:
                c = CALVAL_FIRST_CYCLE + (d - CALVAL_EPOCH).days
                if CALVAL_FIRST_CYCLE <= c <= CALVAL_MAX_CYCLE:
                    out.append((c, "calval"))
                d += timedelta(days=1)

    if end >= SCIENCE_EPOCH:
        s0 = max(start, SCIENCE_EPOCH)
        n0 = max(1, (s0 - SCIENCE_EPOCH).days // SCIENCE_DAYS + 1)
        n1 = (end - SCIENCE_EPOCH).days // SCIENCE_DAYS + 1
        for n in range(n0, n1 + 1):
            out.append((n, "science"))

    return out


def parse_aviso_filename(name: str) -> dict[str, Any] | None:
    """解析 AVISO L3_LR_SSH 文件名，时间戳保持紧凑 ``YYYYMMDDTHHMMSS`` 格式。"""
    stem = (name or "").rsplit("/", 1)[-1]
    m = _FILENAME_RE.match(stem)
    if not m:
        return None
    return {
        "subproduct": m.group("sub"),
        "cycle": int(m.group("cycle")),
        "pass_no": m.group("pass"),
        "start": m.group("start"),
        "end": m.group("end"),
        "version": m.group("ver"),
    }


def _parse_iso_date(text: str) -> date | None:
    s = (text or "").strip()[:10]
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def _cycle_chrono_key(cycle: int) -> tuple[int, int]:
    """CalVal (474–578) 早于 Science (1–...) 排列。"""
    return (0 if cycle >= CALVAL_FIRST_CYCLE else 1, cycle)


def _stratified_cap_granules(items: list[Granule], cap: int) -> list[Granule]:
    if len(items) <= cap:
        return items
    buckets: dict[int, list[Granule]] = {}
    for g in items:
        buckets.setdefault(g.cycle, []).append(g)
    cycles = sorted(buckets, key=_cycle_chrono_key)
    if not cycles:
        return items[:cap]
    quota = max(1, cap // len(cycles))
    out: list[Granule] = []
    taken: set[int] = set()
    for c in cycles:
        for g in buckets[c][:quota]:
            out.append(g)
            taken.add(id(g))
    if len(out) < cap:
        for c in cycles:
            for g in buckets[c]:
                if len(out) >= cap:
                    break
                if id(g) not in taken:
                    out.append(g)
                    taken.add(id(g))
    return out[:cap]


def _build_scope_note(
    version_dir: str,
    mission_phases: list[str],
    axis_cycles: list[int],
    covered_cycles: list[int],
    failed_cycles: list[int],
    truncated_cycles: list[int],
    matrix_capped: bool,
    use_geometry: bool,
    has_bbox: bool,
) -> str:
    ver_label = registry.format_version_label(version_dir)
    phase_labels = []
    if "calval" in mission_phases:
        phase_labels.append("CalVal 1天校准轨")
    if "science" in mission_phases:
        phase_labels.append("Science 21天科学轨")
    phase_text = " + ".join(phase_labels) if phase_labels else "21天科学轨"

    parts = [f"AVISO+ v{ver_label} · {phase_text}"]
    if axis_cycles:
        span = f"{axis_cycles[0]}–{axis_cycles[-1]}" if len(axis_cycles) > 1 else str(axis_cycles[0])
        parts.append(f"周期轴 {span}（共 {len(axis_cycles)} 列）")
    if matrix_capped:
        parts.append(f"超过 {MAX_MATRIX_CYCLES} 个周期，已裁剪为最近 {MAX_MATRIX_CYCLES} 个")
    bare = [c for c in axis_cycles if c not in set(covered_cycles)]
    if bare:
        shown = "、".join(str(c) for c in bare[:3]) if len(bare) <= 3 else f"{bare[0]}–{bare[-1]}"
        parts.append(f"周期 {shown} 尚无覆盖")
    if failed_cycles:
        bad = "、".join(str(c) for c in failed_cycles[:6])
        parts.append(f"周期 {bad} 获取失败，未计入统计")
    if truncated_cycles:
        over = "、".join(str(c) for c in truncated_cycles[:6])
        parts.append(f"周期 {over} 超出单周期上限，格内计数为样本值")
    if has_bbox:
        parts.append("空间过滤基于轨道几何近似" if use_geometry else "已关闭空间几何过滤")
    return "；".join(parts)


def search(
    query: SearchQuery,
    collections: list[Any] | None = None,  # noqa: ARG001 - 保留签名与 search.py 一致
    *,
    client: tds.TdsClient | None = None,
) -> SearchResult:
    """检索 AVISO+ SWOT_L3_LR_SSH 产品并组装与 CMR 同构的 ``SearchResult``。"""
    started = time.time()
    result = SearchResult(
        query=query,
        collection=query.collection,
        provider="aviso",
    )

    product = registry.resolve_product(query.collection)
    if product is None:
        result.error = f"未找到 AVISO+ 产品 {query.collection!r}。可选 Basic / Expert / Technical / Unsmoothed。"
        result.took_seconds = time.time() - started
        return result
    result.resolved_collection = product.short_name

    tds_client = client or tds.TdsClient()

    # 解析版本
    req_ver = (getattr(query, "version", "") or "").strip()
    if req_ver:
        version_dir = registry.normalize_version_dir(req_ver)
    else:
        versions = registry.discover_versions(client=tds_client)
        version_dir = versions[0] if versions else "v3_0"

    try:
        layout = tds_client.list_subproduct_layout(version_dir, product.subproduct)
    except tds.TdsError as exc:
        if exc.kind == "not_found":
            ver_lbl = registry.format_version_label(version_dir)
            result.error = f"版本 {ver_lbl} 尚未发布 {product.subproduct}，试试 3.0"
        else:
            result.error = exc.message
        result.took_seconds = time.time() - started
        return result
    except Exception as exc:  # noqa: BLE001
        result.error = f"AVISO+ 目录检索失败：{exc}"
        result.took_seconds = time.time() - started
        return result

    if not layout:
        result.error = "当前 AVISO+ 目录为空（可能该版本无可用周期，或账号未订阅 L3_LR_SSH）。"
        result.took_seconds = time.time() - started
        return result

    available_cycles = sorted(
        {c for cycles in layout.values() for c in cycles},
        key=_cycle_chrono_key,
    )

    # 解析时间窗
    start_d = _parse_iso_date(query.start)
    end_d = _parse_iso_date(query.end)
    if query.start and start_d is None:
        result.error = f"开始日期格式无效：{query.start!r}，应为 YYYY-MM-DD"
        result.took_seconds = time.time() - started
        return result
    if query.end and end_d is None:
        result.error = f"结束日期格式无效：{query.end!r}，应为 YYYY-MM-DD"
        result.took_seconds = time.time() - started
        return result

    if start_d is None and end_d is None:
        # 未传起止时间时默认取最新 3 个可用周期
        target_pairs = [(c, "calval" if c >= CALVAL_FIRST_CYCLE else "science") for c in available_cycles[-3:]]
    else:
        if start_d is None and end_d is not None:
            start_d = end_d - timedelta(days=365)
        elif end_d is None and start_d is not None:
            end_d = date.today()
        assert start_d is not None and end_d is not None
        if end_d < start_d:
            start_d, end_d = end_d, start_d
        target_pairs = cycles_for_window(start_d, end_d)

    if not target_pairs:
        result.took_seconds = time.time() - started
        result.message = "所选时间范围早于 SWOT 任务起始（2023-03-29），无可用周期。"
        return result

    matrix_capped = False
    if len(target_pairs) > MAX_MATRIX_CYCLES:
        target_pairs = target_pairs[-MAX_MATRIX_CYCLES:]
        matrix_capped = True
    result.matrix_capped = matrix_capped

    axis_cycles = [c for c, _ in target_pairs]
    phase_by_cycle = {c: ph for c, ph in target_pairs}
    avail_set = set(available_cycles)

    # 构建拉取清单（只请求目录里存在的周期；reproc 与 forward 同时存在时两者都抓以便 reproc 优先去重）
    fetch_jobs: list[tuple[int, str]] = []
    for c in axis_cycles:
        if c not in avail_set:
            continue
        for branch, branch_cycles in layout.items():
            if c in branch_cycles:
                fetch_jobs.append((c, branch))

    def _safe_fetch(job: tuple[int, str]) -> tuple[int, str, list[tds.TdsEntry], str]:
        c_num, branch_name = job
        try:
            entries = tds_client.fetch_cycle_entries(version_dir, product.subproduct, branch_name, c_num)
            return c_num, branch_name, entries, ""
        except tds.TdsError as exc:
            return c_num, branch_name, [], exc.message
        except Exception as exc:  # noqa: BLE001
            return c_num, branch_name, [], str(exc)

    if fetch_jobs:
        with ThreadPoolExecutor(max_workers=min(TDS_FETCH_WORKERS, len(fetch_jobs))) as pool:
            fetched = list(pool.map(_safe_fetch, fetch_jobs))
    else:
        fetched = []

    # 汇总周期失败与交叉校验告警，按 (cycle, pass) 去重（reproc 优先于 forward）
    failed_cycles_set: set[int] = set()
    primary_ok_cycles: set[int] = set()
    mismatch_warnings = 0
    same_branch_dups = 0

    # (cycle, pass_no) -> (branch_rank, sort_stamp, parsed, entry, branch_name)
    dedup: dict[tuple[int, str], tuple[int, tuple[str, str], dict[str, Any], tds.TdsEntry, str]] = {}

    for dir_cycle, branch_name, entries, err in fetched:
        if err:
            failed_cycles_set.add(dir_cycle)
            continue
        if branch_name in ("reproc", ""):
            primary_ok_cycles.add(dir_cycle)
        rank = _BRANCH_PRIORITY.get(branch_name, 9)
        for entry in entries:
            parsed = parse_aviso_filename(entry.name)
            if parsed is None:
                continue
            real_cycle = parsed["cycle"]
            if real_cycle != dir_cycle:
                mismatch_warnings += 1
            key = (real_cycle, parsed["pass_no"])
            stamp = (parsed["end"], entry.modified)
            prev = dedup.get(key)
            if prev is None:
                dedup[key] = (rank, stamp, parsed, entry, branch_name)
            else:
                prev_rank, prev_stamp, _, _, _ = prev
                if rank < prev_rank:
                    dedup[key] = (rank, stamp, parsed, entry, branch_name)
                elif rank == prev_rank:
                    same_branch_dups += 1
                    if stamp > prev_stamp:
                        dedup[key] = (rank, stamp, parsed, entry, branch_name)

    failed_cycles_set -= primary_ok_cycles

    # 过滤并转为 Granule
    pat = query.effective_pattern()
    use_geom = bool(getattr(query, "use_geometry", True))
    bbox = query.bbox if (query.bbox and len(query.bbox) == 4) else None

    per_cycle_buckets: dict[int, list[Granule]] = {}
    phases_seen: set[str] = set()

    for (c_num, pass_no), (_, _, parsed, entry, _) in sorted(
        dedup.items(),
        key=lambda item: (_cycle_chrono_key(item[0][0]), item[1][2]["start"], item[0][1]),
    ):
        g_start_d = datetime.strptime(parsed["start"][:8], "%Y%m%d").date()
        g_end_d = datetime.strptime(parsed["end"][:8], "%Y%m%d").date()

        if start_d is not None and end_d is not None:
            if g_end_d < start_d or g_start_d > end_d:
                continue
        if pat and not fnmatch.fnmatchcase(entry.name.lower(), pat.lower()):
            continue

        m_phase = phase_by_cycle.get(c_num) or ("calval" if c_num >= CALVAL_FIRST_CYCLE else "science")
        if bbox and use_geom and not geometry.pass_intersects_bbox(pass_no, m_phase, bbox):
            continue

        phases_seen.add(m_phase)
        if m_phase == "science":
            c_anchor = SCIENCE_EPOCH + timedelta(days=(c_num - 1) * SCIENCE_DAYS)
            phase_day = (g_start_d - c_anchor).days % SCIENCE_DAYS
        else:
            phase_day = 0

        fp_bbox = geometry.pass_footprint_bbox(pass_no, m_phase, bbox)
        g = Granule(
            granule_ur=entry.url_path,
            title=entry.name,
            collection=product.short_name,
            size_mb=entry.size_mb,
            start=parsed["start"],
            end=parsed["end"],
            orbit=f"{c_num:03d}",
            satellite="",
            pass_=pass_no,
            tile="",
            region="",
            subtype=product.subproduct,
            cycle=c_num,
            phase=phase_day,
            bbox=fp_bbox,
            checksum="",
            checksum_algo="",
            url=entry.download_url,
            provider="aviso",
            mission_phase=m_phase,
        )
        per_cycle_buckets.setdefault(c_num, []).append(g)

    # 若文件名与目录周期不一致导致落入相邻周期，一并纳入周期轴以保持总数与矩阵一致
    extra_cycles = [c for c in per_cycle_buckets if c not in set(axis_cycles)]
    if extra_cycles and not matrix_capped:
        axis_cycles = sorted(set(axis_cycles) | set(extra_cycles), key=_cycle_chrono_key)
        for c in extra_cycles:
            phase_by_cycle.setdefault(c, "calval" if c >= CALVAL_FIRST_CYCLE else "science")

    # 按单周期上限与全局上限截断
    per_cycle_limit = int(query.limit) if (query.limit and int(query.limit) > 0) else 0
    matched_total = sum(len(per_cycle_buckets.get(c, [])) for c in axis_cycles)
    kept_granules: list[Granule] = []
    truncated_cycles: list[int] = []
    windows: list[dict[str, Any]] = []

    for c_num in axis_cycles:
        items = per_cycle_buckets.get(c_num, [])
        full_cnt = len(items)
        if per_cycle_limit and full_cnt > per_cycle_limit:
            loaded_items = items[:per_cycle_limit]
            truncated_cycles.append(c_num)
        else:
            loaded_items = items
        kept_granules.extend(loaded_items)
        win_entry: dict[str, Any] = {
            "cycle": c_num,
            "hits": full_cnt,
            "loaded": len(loaded_items),
            "phase": phase_by_cycle.get(c_num, "science"),
        }
        if c_num in failed_cycles_set:
            win_entry["error"] = "fetch failed"
        windows.append(win_entry)

    if len(kept_granules) > GRANULE_RETURN_CAP:
        kept_granules = _stratified_cap_granules(kept_granules, GRANULE_RETURN_CAP)

    # 构建覆盖矩阵（与 PO.DAAC search.py 同构）
    matrix: dict[str, dict[int, int]] = {}
    passes_set: set[str] = set()
    covered_cycles_set: set[int] = set()
    for g in kept_granules:
        key = g.pass_ or g.orbit
        if key:
            passes_set.add(key)
            matrix.setdefault(key, {})
            if g.cycle:
                matrix[key][g.cycle] = matrix[key].get(g.cycle, 0) + 1
                covered_cycles_set.add(g.cycle)

    col_sums: dict[int, int] = {}
    for row in matrix.values():
        for c, n in row.items():
            col_sums[c] = col_sums.get(c, 0) + n
    for c in axis_cycles:
        col_sums.setdefault(c, 0)

    ordered_phases = [ph for ph in ("calval", "science") if ph in phases_seen]
    if not ordered_phases:
        ordered_phases = list(dict.fromkeys(ph for _, ph in target_pairs))

    result.granules = kept_granules
    result.total_matched = matched_total
    result.truncated = matched_total > len(kept_granules)
    result.orbits = sorted(passes_set)
    result.cycles = [c for c in axis_cycles if c in covered_cycles_set]
    result.axis_cycles = axis_cycles
    result.matrix = matrix
    result.cycle_totals = dict(col_sums)
    result.cycle_sampled = dict(col_sums)
    result.truncated_cycles = truncated_cycles
    result.failed_cycles = sorted(failed_cycles_set, key=_cycle_chrono_key)
    result.windows = windows
    result.mission_phases = ordered_phases
    result.scope_note = _build_scope_note(
        version_dir=version_dir,
        mission_phases=ordered_phases,
        axis_cycles=axis_cycles,
        covered_cycles=result.cycles,
        failed_cycles=result.failed_cycles,
        truncated_cycles=truncated_cycles,
        matrix_capped=matrix_capped,
        use_geometry=use_geom,
        has_bbox=bbox is not None,
    )

    notes: list[str] = []
    if same_branch_dups:
        notes.append(f"同分支重复条目 {same_branch_dups} 处已按最新时间戳去重")
    if mismatch_warnings:
        notes.append(f"有 {mismatch_warnings} 个文件名周期号与目录不一致，已以文件名为准")
    if "calval" in ordered_phases and "science" not in ordered_phases:
        notes.append("该时段为 CalVal 1 天重复校准轨（无 21 天相位）")
    if not kept_granules and not result.error:
        notes.append("没有命中数据。可试着扩大时间范围、放宽空间范围或切换到 v3.0。")
    result.message = "；".join(notes)
    result.took_seconds = time.time() - started
    return result
