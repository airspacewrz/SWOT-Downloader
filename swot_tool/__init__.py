"""SWOT 控制台 —— NASA Earthdata 上的 SWOT 数据检索与下载。

模块划分::

    catalog   PO.DAAC 集合目录（Version D 现行 + Version C 遗留）
    granule   granule 文件名解析、21 天周期计算
    auth      凭据解析（环境变量 / netrc / 交互）
    search    检索引擎
    download  下载队列（earthaccess 并发与断点续传）
    server    本地 HTTP API + 静态资源
    cli       命令行入口
"""

__version__ = "1.0.0"
__all__ = ["catalog", "granule", "auth", "search", "download", "server", "cli"]
