"""AVISO+ SWOT L3_LR_SSH 数据源接入包（纯标准库实现）。

通过 ``SWOT_ENABLE_AVISO`` 特性开关控制：
- M5 验收通过后默认开启（``DEFAULT_ENABLED = True``）；
- 设置 ``SWOT_ENABLE_AVISO=0`` 可随时即时回滚至纯 PO.DAAC 模式。
"""

from __future__ import annotations

import os

DEFAULT_ENABLED = True

_TRUTHY = {"1", "true", "yes", "on"}
_FALSY = {"0", "false", "no", "off"}

AVISO_COLLECTION_PREFIX = "SWOT_L3_LR_SSH"


def is_enabled() -> bool:
    """返回是否启用 AVISO+ 数据源。"""
    raw = os.environ.get("SWOT_ENABLE_AVISO")
    if raw is None or not raw.strip():
        return DEFAULT_ENABLED
    low = raw.strip().lower()
    if low in _TRUTHY:
        return True
    if low in _FALSY:
        return False
    return DEFAULT_ENABLED


def is_aviso_collection(name: str) -> bool:
    """判断集合名是否属于 AVISO+ SWOT_L3_LR_SSH 系列。"""
    up = (name or "").strip().upper()
    return up.startswith(AVISO_COLLECTION_PREFIX)
