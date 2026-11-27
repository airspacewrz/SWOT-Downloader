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
from . import aviso as aviso_mod
from . import catalog as catalog_mod
from . import search as search_mod
from .aviso import auth as aviso_auth
from .aviso import registry as aviso_registry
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


def _resolve_cli_provider(collection: str, provider_arg: str) -> str:
    prov = (provider_arg or "auto").lower()
    if prov == "aviso":
        return "aviso"
    if prov == "podaac":
        return "podaac"
    if aviso_mod.is_enabled() and aviso_mod.is_aviso_collection(collection):
        return "aviso"
    return "podaac"


def cmd_catalog(args: argparse.Namespace) -> int:
    provider = (getattr(args, "provider", "podaac") or "podaac").lower()
    if provider in ("aviso", "all") and not aviso_mod.is_enabled():
        print("✗ AVISO+ 数据源当前已关闭（SWOT_ENABLE_AVISO=0）", file=sys.stderr)
        return 1

    if provider == "aviso":
        products = aviso_registry.load_products(refresh=args.refresh, live_versions=args.refresh)
        if args.json:
            print(json.dumps(
                {"provider": "aviso",
                 "summary": aviso_registry.summarize(products),
                 "collections": [p.to_dict() for p in products]},
                ensure_ascii=False, indent=2))
            return 0
        print(f"AVISO+ CNES SWOT_L3_LR_SSH 产品：{len(products)} 个子产品")
        print()
        for p in products:
            vers = ", ".join(aviso_registry.format_version_label(v) for v in p.available_versions)
            print(f"  {p.short_name:<30} {p.grid:<6} 版本 [{vers}]  DOI {p.doi}")
            print(f"      {p.name_cn} — {p.summary}")
        return 0

    collections = catalog_mod.load_catalog(refresh=args.refresh)
    if provider == "all":
        aviso_products = aviso_registry.load_products(refresh=args.refresh, live_versions=args.refresh)
        if args.json:
            combined = [c.to_dict() for c in collections] + [p.to_dict() for p in aviso_products]
            print(json.dumps(
                {"summary": catalog_mod.summarize(collections),
                 "aviso_summary": aviso_registry.summarize(aviso_products),
                 "collections": combined},
                ensure_ascii=False, indent=2))
            return 0
        summary = catalog_mod.summarize(collections)
        print(f"PO.DAAC 在线 SWOT 集合：{summary['total']} 个（现行 {summary['current']} · 遗留 {summary['legacy']}）")
        print(f"AVISO+ CNES 海洋 L3 产品：{len(aviso_products)} 个子产品")
        print()
        for p in aviso_products:
            print(f"  [AVISO+] {p.short_name:<30} {p.grid:<6} {p.name_cn}")
        print()
        for group, items in catalog_mod.group_collections(collections).items():
            print(f"── {group} ({len(items)}) ──")
            for c in items:
                flag = "遗留" if c.legacy else "现行"
                print(f"  {c.short_name:<42} {flag:<4} {c.name_cn}")
            print()
        return 0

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
    prov = _resolve_cli_provider(args.collection, getattr(args, "provider", "auto"))
    collections = None if prov == "aviso" else catalog_mod.load_catalog()
    query = search_mod.SearchQuery(
        collection=args.collection,
        bbox=args.bbox,
        start=args.start or "",
        end=args.end or "",
        granule_pattern=args.pattern or "",
        limit=args.limit,
        include_legacy=args.legacy,
        provider=prov,
        version=getattr(args, "version", "") or "",
        use_geometry=not bool(getattr(args, "no_geometry", False)),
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
    prov = _resolve_cli_provider(args.collection, getattr(args, "provider", "auto"))
    collections = None if prov == "aviso" else catalog_mod.load_catalog()
    query = search_mod.SearchQuery(
        collection=args.collection,
        bbox=args.bbox,
        start=args.start or "",
        end=args.end or "",
        granule_pattern=args.pattern or "",
        limit=args.limit,
        provider=prov,
        version=getattr(args, "version", "") or "",
        use_geometry=not bool(getattr(args, "no_geometry", False)),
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

    backend = "aviso" if prov == "aviso" else "earthaccess"
    manager = DownloadManager(
        args.output,
        workers=args.workers,
        restore_state=False,
        persist_state=False,
    )
    enqueued_ids = set(manager.enqueue([g.to_dict() for g in chosen], result.resolved_collection, backend=backend))
    total = sum(g.size_mb for g in chosen)
    print(f"已入队 {len(enqueued_ids)} 个文件，合计约 {total / 1024:.2f} GB")
    print("按 Ctrl+C 停止。")
    interrupted = False
    try:
        import time
        while True:
            time.sleep(1)
            snap = manager.snapshot()
            mine = [t for t in snap["tasks"] if t["id"] in enqueued_ids]
            c_queued = sum(1 for t in mine if t["status"] == "queued")
            c_running = sum(1 for t in mine if t["status"] == "running")
            c_done = sum(1 for t in mine if t["status"] == "done")
            c_error = sum(1 for t in mine if t["status"] == "error")
            if not (c_queued or c_running):
                break
            print(f"  排队 {c_queued} · 下载中 {c_running}"
                  f" · 完成 {c_done} · 失败 {c_error}", flush=True)
    except KeyboardInterrupt:
        print("\n已停止。")
        interrupted = True
        manager.cancel_all()
    final_snap = manager.snapshot()
    failed = [t for t in final_snap["tasks"] if t["id"] in enqueued_ids and t["status"] == "error"]
    manager.shutdown()
    if interrupted:
        return 1
    if failed:
        print(f"✗ {len(failed)} 个文件下载失败：", file=sys.stderr)
        for t in failed[:5]:
            print(f"  - {t['title']}: {t['message']}", file=sys.stderr)
        return 1
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve

    serve(host=args.host, port=args.port, data_root=args.output, open_browser=not args.no_browser)
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    if (getattr(args, "provider", "podaac") or "podaac").lower() == "aviso":
        if not aviso_mod.is_enabled():
            print("✗ AVISO+ 数据源当前已关闭（SWOT_ENABLE_AVISO=0）", file=sys.stderr)
            return 1
        result = aviso_auth.login(interactive=True, persist=True)
        print(("✓ " if result.ok else "✗ ") + (result.message or ""))
        print("\nAVISO+ 凭据来源：")
        for s in aviso_auth.credential_sources():
            mark = "✓" if s["available"] else "·"
            print(f"  {mark} {s['label']} — {s['detail']}")
        return 0 if result.ok else 1

    result = auth_mod.login(interactive=True, persist=True)
    print(("✓ " if result.ok else "✗ ") + (result.message or ""))
    print("\n凭据来源：")
    for s in auth_mod.credential_sources():
        mark = "✓" if s["available"] else "·"
        print(f"  {mark} {s['label']} — {s['detail']}")
    return 0 if result.ok else 1


_APP_ROOT = Path(__file__).resolve().parents[1]


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes  # noqa: PLC0415

        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        SYNCHRONIZE = 0x00100000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    import os  # noqa: PLC0415

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _running_server_lock(data_root: Path) -> dict | None:
    lock_path = data_root / ".server.lock"
    if not lock_path.is_file():
        return None
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        pid = int(data.get("pid") or 0)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    if pid > 0 and _is_pid_alive(pid):
        return data
    return None


def cmd_update(args: argparse.Namespace) -> int:
    import subprocess
    from . import ota as ota_mod
    from .ota.installer import apply_payload_dir, create_backup, list_backups, restore_backup, safe_extract_zip
    from .ota.manager import OtaManager
    from .ota.manifest import OtaError

    if not ota_mod.is_enabled():
        print("✗ OTA 更新功能当前已关闭（SWOT_ENABLE_OTA=0）", file=sys.stderr)
        return 1

    data_root = Path(getattr(args, "output", "./SWOT_data") or "./SWOT_data").expanduser().resolve()
    app_root = Path(_APP_ROOT)
    mgr = OtaManager(data_root, app_root=app_root)

    try:
        patch: dict[str, Any] = {}
        repo = (getattr(args, "repo", "") or "").strip()
        url = (getattr(args, "url", "") or "").strip()
        if repo:
            patch["source_mode"] = "github"
            patch["github_repo"] = repo
        if url:
            patch["source_mode"] = "manifest"
            patch["manifest_url"] = url
        if patch:
            mgr.update_config(patch)

        if getattr(args, "list_backups", False):
            backups = list_backups(mgr.backups_root)
            if getattr(args, "json", False):
                print(json.dumps(backups, ensure_ascii=False, indent=2))
                return 0
            if not backups:
                print("暂无本地回滚备份。")
                return 0
            for b in backups:
                print(f"{b['id']}\tv{b['version']}\t-> v{b.get('target_version') or '-'}\t{b['created_at']}")
            return 0

        if getattr(args, "rollback", False):
            lock_info = _running_server_lock(data_root)
            if lock_info is not None:
                print(
                    f"✗ 检测到正在运行的 SWOT Web 控制台 (PID {lock_info.get('pid')}，端口 {lock_info.get('port')})。"
                    "请先停止 Web 服务，或直接在网页端触发回滚。",
                    file=sys.stderr,
                )
                return 1
            backups = list_backups(mgr.backups_root)
            if not backups:
                print("✗ 未找到可用的回滚备份", file=sys.stderr)
                return 1
            bid = (getattr(args, "backup_id", "") or "").strip()
            chosen = next((b for b in backups if b["id"] == bid), backups[0]) if bid else backups[0]
            if bid and chosen["id"] != bid:
                print(f"✗ 未找到指定备份: {bid}", file=sys.stderr)
                return 1
            if not getattr(args, "yes", False):
                ans = input(f"确认回滚至备份 {chosen['id']}（v{chosen['version']}）？[y/N] ").strip().lower()
                if ans not in {"y", "yes"}:
                    print("已取消回滚。")
                    return 0
            restored = restore_backup(chosen["path"], app_root)
            print(f"✓ 已从备份 {chosen['id']} 恢复至 v{restored}")
            return 0

        status = mgr.check_for_updates(force=True)
        if getattr(args, "json", False) and not getattr(args, "apply", False):
            print(json.dumps(status, ensure_ascii=False, indent=2))
            return 0

        cur_ver = status["version"]
        rel = status.get("latest_release") or {}
        if not status.get("update_available"):
            print(f"✓ 当前版本 v{cur_ver} 已是最新。")
            return 0

        print(f"发现新版本：v{cur_ver} -> v{rel.get('version')}（来源：{rel.get('source')}）")
        if rel.get("notes"):
            print(f"更新说明：\n{rel['notes']}\n")

        if not getattr(args, "apply", False):
            return 0

        lock_info = _running_server_lock(data_root)
        if lock_info is not None:
            print(
                f"✗ 检测到正在运行的 SWOT Web 控制台 (PID {lock_info.get('pid')}，端口 {lock_info.get('port')})。"
                "请先停止 Web 服务，或直接在网页端触发更新。",
                file=sys.stderr,
            )
            return 1

        if not status.get("compatible", True):
            print(f"✗ 环境不兼容：{status.get('compat_error')}", file=sys.stderr)
            return 1

        if not getattr(args, "yes", False):
            ans = input(f"确认下载并安装 v{rel.get('version')}？[y/N] ").strip().lower()
            if ans not in {"y", "yes"}:
                print("已取消更新。")
                return 0

        prep = mgr.download_and_prepare(force_check=False)
        target_ver = prep["staged_version"]
        payload_dir = mgr.staged_payload
        if payload_dir is None or not payload_dir.is_dir():
            stage_dir = mgr.staging_root / target_ver
            zip_path = mgr.downloads_root / f"swot-{target_ver}.zip"
            payload_dir = safe_extract_zip(zip_path, stage_dir)

        backup = create_backup(app_root, mgr.backups_root, current_version=cur_ver, target_version=target_ver, keep=3)
        try:
            apply_payload_dir(payload_dir, app_root)
            probe = subprocess.run(
                [sys.executable, "-c", "import swot_tool; print(swot_tool.__version__)"],
                cwd=str(app_root),
                capture_output=True,
                text=True,
                timeout=15,
            )
            if probe.returncode != 0 or probe.stdout.strip() != target_ver:
                raise RuntimeError(f"新版本自检失败 (rc={probe.returncode}, out={probe.stdout.strip()!r})")
        except Exception as exc:
            restore_backup(backup["path"], app_root)
            print(f"✗ 安装失败并已自动回滚至 v{cur_ver}：{exc}", file=sys.stderr)
            return 1

        if getattr(args, "json", False):
            print(json.dumps({"ok": True, "from": cur_ver, "version": target_ver, "backup_id": backup["id"]}, ensure_ascii=False, indent=2))
        else:
            print(f"✓ 已完成升级：v{cur_ver} -> v{target_ver}（已保留备份 {backup['id']}）")
        return 0
    except (OtaError, ValueError) as exc:
        print(f"✗ OTA 错误：{exc}", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="swot_tool",
        description="SWOT 数据集检索与下载工具（NASA PO.DAAC / CNES AVISO+）",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("catalog", help="列出 SWOT 数据集目录")
    c.add_argument("--provider", choices=["podaac", "aviso", "all"], default="podaac",
                   help="数据源（默认 podaac）")
    c.add_argument("--refresh", action="store_true", help="实时刷新目录")
    c.add_argument("--json", action="store_true", help="以 JSON 输出")
    c.set_defaults(func=cmd_catalog)

    s = sub.add_parser("search", help="检索 granule")
    s.add_argument("-c", "--collection", required=True, help="集合短名")
    s.add_argument("--provider", choices=["auto", "podaac", "aviso"], default="auto",
                   help="数据源（auto 按 SWOT_L3_LR_SSH* 自动识别）")
    s.add_argument("--version", default="", help="AVISO+ 版本目录（如 v3_0 / v2_0_1）")
    s.add_argument("--no-geometry", action="store_true", help="AVISO+ 关闭轨道几何空间过滤")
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
    d.add_argument("--provider", choices=["auto", "podaac", "aviso"], default="auto",
                   help="数据源（auto 按 SWOT_L3_LR_SSH* 自动识别）")
    d.add_argument("--version", default="", help="AVISO+ 版本目录（如 v3_0 / v2_0_1）")
    d.add_argument("--no-geometry", action="store_true", help="AVISO+ 关闭轨道几何空间过滤")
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

    a = sub.add_parser("auth", help="检查或配置登录状态")
    a.add_argument("--provider", choices=["podaac", "aviso"], default="podaac",
                   help="凭据体系（podaac / aviso）")
    a.set_defaults(func=cmd_auth)

    u = sub.add_parser("update", help="检查、下载安装或回滚 SWOT 控制台版本")
    u.add_argument("--check", action="store_true", help="检查远端是否有新版本")
    u.add_argument("--apply", action="store_true", help="下载校验并应用更新")
    u.add_argument("--rollback", action="store_true", help="从本地备份回滚")
    u.add_argument("--list-backups", action="store_true", help="列出本地回滚备份")
    u.add_argument("--backup-id", default="", help="指定回滚备份 ID")
    u.add_argument("--repo", default="", help="指定 GitHub 仓库（owner/repo）")
    u.add_argument("--url", default="", help="指定自定义 HTTPS Manifest URL")
    u.add_argument("-o", "--output", default="./SWOT_data", help="数据目录（含 .ota 配置与备份）")
    u.add_argument("-y", "--yes", action="store_true", help="跳过交互确认直接执行")
    u.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    u.set_defaults(func=cmd_update)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
