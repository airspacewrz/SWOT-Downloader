#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""环境自检。

检查的不只是「库在不在」，还包括真正决定能不能下载的几件事：
earthaccess 版本、CMR 连通性、Earthdata 凭据。
"""

from __future__ import annotations

import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OK = "✓"
BAD = "✗"
WARN = "!"


def line(mark: str, title: str, detail: str = "") -> None:
    print(f"  {mark} {title}" + (f" — {detail}" if detail else ""), flush=True)


def check_python() -> None:
    print("1. Python 运行环境")
    line(OK, f"Python {sys.version.split()[0]}", sys.executable)
    if sys.version_info < (3, 12):
        line(WARN, "earthaccess 0.18+ 要求 Python >= 3.12")


def check_packages() -> None:
    print("\n2. 依赖库")
    try:
        import earthaccess

        line(OK, "earthaccess", earthaccess.__version__)
    except ImportError:
        line(BAD, "earthaccess", "未安装 · pip install earthaccess")

    for pkg, desc in (("requests", "HTTP"), ("numpy", "数值")):
        try:
            mod = __import__(pkg)
            line(OK, f"{pkg} {desc}", getattr(mod, "__version__", ""))
        except ImportError:
            line(WARN, f"{pkg} {desc}", "未安装")


def check_cmr() -> None:
    print("\n3. NASA CMR 连通性")
    url = "https://cmr.earthdata.nasa.gov/search/collections.json?short_name=SWOT_L2_HR_PIXC_D&page_size=1"
    t0 = time.time()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "swot-console/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            hits = r.headers.get("CMR-Hits")
        line(OK, "CMR 可达", f"{time.time() - t0:.1f}s · 命中 {hits} 个 PIXC 集合")
    except Exception as exc:  # noqa: BLE001
        line(BAD, "CMR 不可达", str(exc))


def check_credentials() -> None:
    print("\n4. Earthdata 凭据")
    from swot_tool import auth as auth_mod

    sources = auth_mod.credential_sources()
    available = [s for s in sources if s["available"]]
    for s in sources:
        line(OK if s["available"] else WARN, s["label"], s["detail"])

    if not available:
        line(BAD, "没有可用凭据",
             "设置 EARTHDATA_USERNAME / EARTHDATA_PASSWORD，或在 netrc 写入 urs.earthdata.nasa.gov")
        return

    result = auth_mod.login()
    if result.ok:
        line(OK, "登录成功", f"{result.strategy} · {result.username}")
    else:
        line(BAD, "登录失败", result.message)


def check_catalog() -> None:
    print("\n5. 数据集目录")
    from swot_tool import catalog as catalog_mod

    collections = catalog_mod.load_catalog()
    summary = catalog_mod.summarize(collections)
    line(OK, "本地快照",
         f"{summary['total']} 个集合（现行 {summary['current']} · 遗留 {summary['legacy']}）")
    for group, items in catalog_mod.group_collections(collections).items():
        line(OK, group, f"{len(items)} 个")


def check_aviso() -> None:
    from swot_tool import aviso as aviso_mod

    if not aviso_mod.is_enabled():
        return
    from swot_tool.aviso import auth as aviso_auth, registry as aviso_registry, tds as aviso_tds

    print("\n6. AVISO+ L3 海洋产品")
    url = f"{aviso_tds.CATALOG_BASE}/catalog.xml"
    t0 = time.time()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "swot-console/1.0", "Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=20) as r:
            _ = r.read()
        line(OK, "AVISO+ TDS 可达", f"{time.time() - t0:.1f}s")
    except Exception as exc:  # noqa: BLE001
        line(BAD, "AVISO+ TDS 不可达", str(exc))

    products = aviso_registry.load_products()
    line(OK, "L3_LR_SSH 子产品", f"{len(products)} 个（{', '.join(p.subproduct for p in products)}）")

    sources = aviso_auth.credential_sources()
    for s in sources:
        line(OK if s["available"] else WARN, s["label"], s["detail"])
    if not any(s["available"] for s in sources):
        line(WARN, "未配置 AVISO+ 凭据",
             "检索无需账号；下载前可设置 AVISO_USERNAME / AVISO_PASSWORD 或在界面登录")


def main() -> int:
    print("=" * 66)
    print("SWOT 控制台 — 环境自检")
    print("=" * 66)
    check_python()
    check_packages()
    check_cmr()
    check_credentials()
    check_catalog()
    check_aviso()
    print("\n" + "=" * 66)
    print("下一步：python run.py 启动图形界面")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
