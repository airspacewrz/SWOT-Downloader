"""SWOT 控制台 OTA 远程自升级子包。

设计原则：
1. 纯 Python 标准库实现，不引入任何额外第三方依赖（Zero new deps）。
2. 功能开关优先：通过 SWOT_ENABLE_OTA 环境变量或 DEFAULT_ENABLED 控制启用状态。
3. 安全底线：仅允许 HTTPS（或本地回环测试 HTTP）、强制 SHA-256 校验、防 Zip-Slip、
   升级前全量备份与独立健康检查回滚。
"""

from __future__ import annotations

import os

DEFAULT_ENABLED: bool = True


def is_enabled() -> bool:
    """判断 OTA 升级能力是否处于启用状态。"""
    raw = os.environ.get("SWOT_ENABLE_OTA")
    if raw is None or not raw.strip():
        return DEFAULT_ENABLED
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return DEFAULT_ENABLED


def current_version() -> str:
    """返回当前已安装软件的语义化版本号。"""
    from .. import __version__

    return __version__


__all__ = [
    "DEFAULT_ENABLED",
    "current_version",
    "is_enabled",
]
