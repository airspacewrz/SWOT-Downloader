"""``python -m swot_tool`` 的包入口。

让包可以像普通模块一样直接执行：

    python -m swot_tool catalog
    python -m swot_tool search -c SWOT_L2_HR_PIXC_D --bbox 91 27.5 96.5 30.5
    python -m swot_tool download -c SWOT_L2_HR_PIXC_D --bbox ...
    python -m swot_tool serve
"""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
