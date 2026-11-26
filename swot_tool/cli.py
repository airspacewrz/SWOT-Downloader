"""命令行入口。

    python -m swot_tool catalog                       # 列出数据集目录
    python -m swot_tool search -c SWOT_L2_HR_PIXC_D --bbox 91 27.5 96.5 30.5
    python -m swot_tool download -c SWOT_L2_HR_PIXC_D --bbox ... --start ... --end ...
    python -m swot_tool serve                         # 启动图形界面
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import auth as auth_mod
from . import catalog as catalog_mod
from . import search as search_mod
from .download import DownloadManager


class _BBoxAction(argparse.Action):
    """收集 bbox 的 4 个数。

    argparse 的 ``type`` 会对 ``nargs="+"`` 的每一项单独调用，拿不到整个列表，
    所以这里自己解析。同时兼容两种写法：

      --bbox 91 27.5 96.5 30.5        （四个独立数字）
      --bbox 91,27.5,96.5,30.5        （逗号串）
    """

    def __call__(self, parser, namespace, values, option_string=None):  # noqa: D102
        parts = [v for v in values] if isinstance(values, list) else [values]
        flat: list[str] = []
        for p in parts:
            flat.extend(str(p).replace(",", " ").split())
        if len(flat) != 4:
            parser.error("argument --bbox: 需要 4 个数字：西经 南纬 东经 北纬")
        try:
            setattr(namespace, self.dest, [float(p) for p in flat])
        except ValueError as exc:
            parser.error(f"argument --bbox: 含非数字（{exc}）")


def cmd_catalog(args: argparse.Namespace) -> int:
    collections = catalog_mod.load_catalog(refresh=args.refresh)
    if args.json:
        print(json.dumps(
            {"summary": catalog_mod.summarize(collections),
             "collections": [c.to_dict() for c in collections]},
            ensure_ascii=False, indent=2))
        return 0

    summary = catalog_mod.summarize(collections)
    print(f"PO.DAAC 在线 SWOT 集合：{summary['total']} 个"
          f"（现行 {summary['current']} · 遗留 {summary['legacy']}）")
    print()
    for group, items in catalog_mod.group_collections(collections).items():
        print(f"── {group} ({len(items)}) ──")
        for c in items:
            flag = "遗留" if c.legacy else "现行"
            print(f"  {c.short_name:<42} {flag:<4} {c.name_cn}")
            if c.summary and c.has_curated:
                print(f"      {c.summary}")
        print()
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    collections = catalog_mod.load_catalog()
    query = search_mod.SearchQuery(
        collection=args.collection,
        bbox=args.bbox,
        start=args.start or "",
        end=args.end or "",
        granule_pattern=args.pattern or "",
        limit=args.limit,
        include_legacy=args.legacy,
    )
    result = search_mod.search(query, collections)
    if result.error:
        print(f"✗ {result.error}", file=sys.stderr)
        return 1
    if result.message:
        print(f"· {result.message}")
    print(f"命中 {result.total_matched} 条，用时 {result.took_seconds:.1f}s")
    print(f"轨道：{', '.join(result.orbits) or '—'}")
    axis = result.axis_cycles or result.cycles
    cycle_line = f"周期：{', '.join(str(c) for c in result.cycles) or '—'}"
    if axis and len(axis) > len(result.cycles):
        # 时间窗里有还没出数据的周期（例如刚开始的当前周期），一并说明
        cycle_line += f"（时间窗周期轴 {axis[0]}–{axis[-1]}，{len(axis) - len(result.cycles)} 个尚无覆盖）"
    print(cycle_line)
    if result.scope_note:
        print(f"· {result.scope_note}")
    print()
    for g in result.granules[: args.show]:
        size = g.size_mb / 1024 if g.size_mb >= 1024 else g.size_mb
        unit = "GB" if g.size_mb >= 1024 else "MB"
        print(f"  {g.title}")
        print(f"    pass {g.pass_ or '—'} · 瓦片 {g.tile or '—'} · 周期 {g.cycle or '—'}"
              f" · {size:.1f} {unit} · {g.start}")

    if args.csv:
        path = Path(args.csv)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as f:
            import csv
            w = csv.writer(f)
            w.writerow(["title", "granule_ur", "pass", "tile", "cycle", "start", "end", "size_mb"])
            for g in result.granules:
                w.writerow([g.title, g.granule_ur, g.pass_ or g.orbit, g.tile, g.cycle, g.start, g.end, f"{g.size_mb:.2f}"])
        print(f"\n已导出 CSV：{path}")
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    collections = catalog_mod.load_catalog()
    query = search_mod.SearchQuery(
        collection=args.collection,
        bbox=args.bbox,
        start=args.start or "",
        end=args.end or "",
        granule_pattern=args.pattern or "",
        limit=args.limit,
    )
    result = search_mod.search(query, collections)
    if result.error:
        print(f"✗ {result.error}", file=sys.stderr)
        return 1
    if not result.granules:
        print("没有命中数据。")
        return 1

    chosen = result.granules[: args.limit] if args.limit > 0 else result.granules
    print(f"准备下载 {len(chosen)} 个文件 → {Path(args.output).absolute()}")

    manager = DownloadManager(args.output, workers=args.workers)
    manager.enqueue([g.to_dict() for g in chosen], result.resolved_collection)
    total = sum(g.size_mb for g in chosen)
    print(f"已入队 {len(chosen)} 个文件，合计约 {total / 1024:.2f} GB")
    print("按 Ctrl+C 停止。")
    try:
        import time
        while True:
            time.sleep(1)
            snap = manager.snapshot()
            counts = snap["counts"]
            if not (counts.get("queued") or counts.get("running")):
                break
            print(f"  排队 {counts.get('queued', 0)} · 下载中 {counts.get('running', 0)}"
                  f" · 完成 {counts.get('done', 0)} · 失败 {counts.get('error', 0)}", flush=True)
    except KeyboardInterrupt:
        print("\n已停止。")
        manager.cancel_all()
    manager.shutdown()
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve

    serve(host=args.host, port=args.port, data_root=args.output, open_browser=not args.no_browser)
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    result = auth_mod.login(interactive=True)
    print(("✓ " if result.ok else "✗ ") + (result.message or ""))
    print("\n凭据来源：")
    for s in auth_mod.credential_sources():
        mark = "✓" if s["available"] else "·"
        print(f"  {mark} {s['label']} — {s['detail']}")
    return 0 if result.ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="swot_tool",
        description="SWOT 数据集检索与下载工具（NASA PO.DAAC）",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("catalog", help="列出 PO.DAAC 上的 SWOT 数据集")
    c.add_argument("--refresh", action="store_true", help="从 CMR 实时刷新目录")
    c.add_argument("--json", action="store_true", help="以 JSON 输出")
    c.set_defaults(func=cmd_catalog)

    s = sub.add_parser("search", help="检索 granule")
    s.add_argument("-c", "--collection", required=True, help="集合短名")
    s.add_argument("--bbox", action=_BBoxAction, nargs="+", metavar="W S E N",
                   help="西经 南纬 东经 北纬（也接受逗号串）")
    s.add_argument("--start", help="开始日期 YYYY-MM-DD")
    s.add_argument("--end", help="结束日期 YYYY-MM-DD")
    s.add_argument("--pattern", help="granule 名通配符，如 '*Reach*_013_*'")
    s.add_argument("--limit", type=int, default=2000, help="返回上限")
    s.add_argument("--show", type=int, default=20, help="终端显示条数")
    s.add_argument("--csv", help="把结果导出到 CSV")
    s.add_argument("--legacy", action="store_true", help="允许使用遗留版本")
    s.set_defaults(func=cmd_search)

    d = sub.add_parser("download", help="检索并下载")
    d.add_argument("-c", "--collection", required=True)
    d.add_argument("--bbox", action=_BBoxAction, nargs="+", metavar="W S E N",
                   help="西经 南纬 东经 北纬（也接受逗号串）")
    d.add_argument("--start")
    d.add_argument("--end")
    d.add_argument("--pattern")
    d.add_argument("--limit", type=int, default=0, help="最多下载多少个（0=全部）")
    d.add_argument("-o", "--output", default="./SWOT_data")
    d.add_argument("--workers", type=int, default=6)
    d.set_defaults(func=cmd_download)

    v = sub.add_parser("serve", help="启动图形界面")
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--port", type=int, default=8730)
    v.add_argument("-o", "--output", default="./SWOT_data")
    v.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    v.set_defaults(func=cmd_serve)

    a = sub.add_parser("auth", help="检查 Earthdata 登录状态")
    a.set_defaults(func=cmd_auth)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
