#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SWOT 控制台启动器。

    python run.py                 # 启动界面并打开浏览器
    python run.py --port 9000
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from swot_tool.server import serve  # noqa: E402


def _prefer_project_venv() -> None:
    """当前解释器缺 earthaccess 时，自动换成项目 .venv 的解释器重跑。

    M27 已把「earthaccess 未安装，请改用 .venv 启动」写进控制台横幅，
    但用户看的是界面、不是 stdout——横幅救不了人。这里不再「建议」，
    而是把「该用哪个解释器」变成事实。

    已身处 .venv 时不再切换（同时也防住来回 exec 成环）；venv 不存在或
    切换失败就退回当前解释器，由启动横幅说明原因。
    ``SWOT_NO_REEXEC=1`` 留给探针/排障：需要故意用缺依赖的解释器起实例时用。
    """
    if os.environ.get("SWOT_NO_REEXEC") == "1":
        return
    try:
        import importlib.util

        if importlib.util.find_spec("earthaccess") is not None:
            return
    except (ImportError, ValueError):
        pass
    venv_py = ROOT / ".venv" / ("Scripts" if os.name == "nt" else "bin") / (
        "python.exe" if os.name == "nt" else "python"
    )
    if not venv_py.exists():
        return
    try:
        if Path(sys.executable).resolve() == venv_py.resolve():
            return
    except OSError:
        return
    # flush=True：execv 不会替我们冲刷缓冲区，输出被重定向时这句会凭空消失。
    print(f"当前解释器缺少 earthaccess，自动改用项目虚拟环境：{venv_py}", flush=True)
    try:
        os.execv(str(venv_py), [str(venv_py), str(ROOT / "run.py"), *sys.argv[1:]])
    except OSError as exc:
        print(f"自动切换解释器失败（{exc}），继续用当前解释器启动。")


def main() -> int:
    parser = argparse.ArgumentParser(description="启动 SWOT 控制台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8730)
    parser.add_argument("-o", "--output", default=str(ROOT / "SWOT_data"))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    # 解释器选错是「凭据登录失败」的常见真实原因（M28）：先纠正再启动。
    _prefer_project_venv()

    try:
        serve(
            host=args.host,
            port=args.port,
            data_root=args.output,
            open_browser=not args.no_browser,
        )
    except OSError as exc:
        # 端口被占用是新手最常见的启动失败（M8）：给一句能行动的提示
        if getattr(exc, "winerror", None) in (10048, 10013) or "10048" in str(exc):
            print(f"端口 {args.port} 已被占用：可能已经有一个控制台实例在运行。")
            print(f"换一个端口：python run.py --port {args.port + 1}")
            print("或者先关掉旧实例（任务管理器里结束 run.py 进程）再启动。")
            return 1
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
