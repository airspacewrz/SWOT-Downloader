"""OTA 配置管理、URL/仓库校验与凭据读取。

凭据仅从环境变量读取（SWOT_OTA_TOKEN / GITHUB_TOKEN / GH_TOKEN），
严禁落盘至 config.json 或暴露给前端接口。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_GITHUB_REPO = "airspacewrz/SWOT-Downloader"
VALID_SOURCE_MODES = frozenset({"github", "manifest", "disabled"})
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

_GITHUB_SEG_RE = re.compile(r"^[A-Za-z0-9._-]+$")


@dataclass
class OtaConfig:
    """持久化于 <data_root>/.ota/config.json 的 OTA 配置。"""

    source_mode: str = "github"
    github_repo: str = DEFAULT_GITHUB_REPO
    manifest_url: str = ""
    auto_check: bool = True
    allow_prerelease: bool = False
    check_interval_hours: int = 24
    last_check_at: float = 0.0

    def is_configured(self) -> bool:
        """判断当前更新源是否已具备可检查配置。"""
        if self.source_mode == "github":
            return bool(self.github_repo.strip())
        if self.source_mode == "manifest":
            return bool(self.manifest_url.strip())
        return False

    def to_dict(self) -> dict[str, Any]:
        """导出可安全返回给前端的纯字典（不包含任何凭据）。"""
        data = asdict(self)
        data["configured"] = self.is_configured()
        return data


def ota_dir(data_root: str | Path) -> Path:
    """返回 OTA 工作目录 <data_root>/.ota。"""
    return Path(data_root) / ".ota"


def config_path(data_root: str | Path) -> Path:
    """返回 OTA 配置文件路径。"""
    return ota_dir(data_root) / "config.json"


def validate_url(url: str) -> str:
    """校验更新源 URL：仅允许 HTTPS，或本地回环 HTTP（便于离线/本机测试）。"""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("URL 不能为空")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not parsed.netloc or not host:
        raise ValueError(f"无效的 URL（缺少主机名）: {cleaned}")
    if scheme == "https":
        return cleaned
    if scheme == "http" and host in LOOPBACK_HOSTS:
        return cleaned
    raise ValueError(
        f"仅支持 HTTPS 更新源（或 localhost / 127.0.0.1 回环 HTTP 测试地址），已拒绝: {cleaned}"
    )


def validate_github_repo(repo: str, *, allow_empty: bool = False) -> str:
    """校验 GitHub 仓库格式为合法的 owner/repo。"""
    cleaned = (repo or "").strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise ValueError("GitHub 仓库名不能为空，格式应为 owner/repo")
    if "://" in cleaned or cleaned.startswith("/") or cleaned.endswith("/"):
        raise ValueError(f"GitHub 仓库格式无效，应为 owner/repo: {cleaned}")
    parts = cleaned.split("/")
    if len(parts) != 2:
        raise ValueError(f"GitHub 仓库格式无效，应为 owner/repo: {cleaned}")
    for seg in parts:
        if not seg or seg in {".", ".."} or ".." in seg or not _GITHUB_SEG_RE.match(seg):
            raise ValueError(f"GitHub 仓库名包含非法字符: {cleaned}")
    return cleaned


def parse_bool(value: Any, *, field_name: str = "value") -> bool:
    """严格解析布尔值（拒绝任意非空字符串被误判为 True）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
    raise ValueError(f"{field_name} 必须是布尔值")


def _normalize_config(raw: dict[str, Any]) -> OtaConfig:
    """从原始字典安全构造并规范化 OtaConfig。"""
    mode = str(raw.get("source_mode") or "github").strip().lower()
    if mode not in VALID_SOURCE_MODES:
        mode = "github"

    raw_repo = str(raw.get("github_repo") or "").strip()
    try:
        github_repo = validate_github_repo(raw_repo, allow_empty=True)
    except ValueError:
        github_repo = ""

    raw_url = str(raw.get("manifest_url") or "").strip()
    if raw_url:
        try:
            manifest_url = validate_url(raw_url)
        except ValueError:
            manifest_url = ""
    else:
        manifest_url = ""

    try:
        interval = int(raw.get("check_interval_hours", 24))
    except (TypeError, ValueError):
        interval = 24
    interval = max(1, min(720, interval))

    try:
        last_check = float(raw.get("last_check_at", 0.0))
        if last_check < 0:
            last_check = 0.0
    except (TypeError, ValueError):
        last_check = 0.0

    try:
        auto_check = parse_bool(raw.get("auto_check", True), field_name="auto_check")
    except ValueError:
        auto_check = True
    try:
        allow_prerelease = parse_bool(raw.get("allow_prerelease", False), field_name="allow_prerelease")
    except ValueError:
        allow_prerelease = False

    return OtaConfig(
        source_mode=mode,
        github_repo=github_repo,
        manifest_url=manifest_url,
        auto_check=auto_check,
        allow_prerelease=allow_prerelease,
        check_interval_hours=interval,
        last_check_at=last_check,
    )


def load_config(data_root: str | Path) -> OtaConfig:
    """从磁盘加载 OTA 配置；文件不存在或损坏时返回默认配置。"""
    path = config_path(data_root)
    if not path.is_file():
        return OtaConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return OtaConfig()
    if not isinstance(data, dict):
        return OtaConfig()
    return _normalize_config(data)


def save_config(data_root: str | Path, cfg: OtaConfig) -> OtaConfig:
    """严格校验并原子写入 OTA 配置到磁盘，绝不持久化任何 token。"""
    mode = (cfg.source_mode or "github").strip().lower()
    if mode not in VALID_SOURCE_MODES:
        raise ValueError(f"不支持的更新源模式: {cfg.source_mode}")

    repo = validate_github_repo(cfg.github_repo, allow_empty=True)
    url = validate_url(cfg.manifest_url) if (cfg.manifest_url or "").strip() else ""
    interval = max(1, min(720, int(cfg.check_interval_hours)))
    last_check = max(0.0, float(cfg.last_check_at))

    normalized = OtaConfig(
        source_mode=mode,
        github_repo=repo,
        manifest_url=url,
        auto_check=bool(cfg.auto_check),
        allow_prerelease=bool(cfg.allow_prerelease),
        check_interval_hours=interval,
        last_check_at=last_check,
    )

    path = config_path(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    payload = {
        "source_mode": normalized.source_mode,
        "github_repo": normalized.github_repo,
        "manifest_url": normalized.manifest_url,
        "auto_check": normalized.auto_check,
        "allow_prerelease": normalized.allow_prerelease,
        "check_interval_hours": normalized.check_interval_hours,
        "last_check_at": normalized.last_check_at,
    }
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)
    return normalized


def auth_token() -> str:
    """仅从进程环境变量按需读取 GitHub/OTA 访问令牌。"""
    for name in ("SWOT_OTA_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(name, "").strip()
        if val:
            return val
    return ""


__all__ = [
    "DEFAULT_GITHUB_REPO",
    "LOOPBACK_HOSTS",
    "OtaConfig",
    "VALID_SOURCE_MODES",
    "auth_token",
    "config_path",
    "load_config",
    "ota_dir",
    "parse_bool",
    "save_config",
    "validate_github_repo",
    "validate_url",
]
