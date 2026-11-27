"""OTA 版本比较、Manifest 解析与双源（GitHub Releases / 自定义 HTTPS Manifest）拉取。"""

from __future__ import annotations

import gzip
import json
import re
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any, Callable
from urllib.parse import urlparse

from .config import OtaConfig, auth_token, validate_github_repo, validate_url

GITHUB_API_BASE = "https://api.github.com"
_USER_AGENT = "SWOT-Console-OTA/1.0"

_SEMVER_RE = re.compile(
    r"^[vV]?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
_SHA256_EXACT_RE = re.compile(r"^[0-9a-f]{64}$")
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})(?:\s+\*?(.+))?$")


class OtaError(RuntimeError):
    """OTA 流程中向调用方报告的可预期业务或网络错误。"""

    def __init__(self, message: str, *, code: str = "ota_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SemVer:
    """遵循 SemVer 2.0.0 核心规则的结构化版本。"""

    major: int
    minor: int
    patch: int
    prerelease: tuple[int | str, ...] = ()

    @property
    def normalized(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            return f"{base}-{'.'.join(str(x) for x in self.prerelease)}"
        return base


def parse_semver(version_str: str) -> SemVer:
    """解析类似 '1.2.3'、'v1.2.3-rc.1+build.5' 的语义化版本号。"""
    cleaned = (version_str or "").strip()
    m = _SEMVER_RE.match(cleaned)
    if not m:
        raise OtaError(f"无效的语义化版本号: {version_str!r}", code="invalid_version")
    pre_raw = m.group("pre")
    pre_parts: list[int | str] = []
    if pre_raw:
        for seg in pre_raw.split("."):
            if seg.isdigit():
                if len(seg) > 1 and seg.startswith("0"):
                    raise OtaError(
                        f"预发布数字段不能含前导零: {version_str!r}",
                        code="invalid_version",
                    )
                pre_parts.append(int(seg))
            else:
                pre_parts.append(seg)
    return SemVer(
        major=int(m.group("major")),
        minor=int(m.group("minor")),
        patch=int(m.group("patch")),
        prerelease=tuple(pre_parts),
    )


def compare_semver(a: str, b: str) -> int:
    """比较两个语义化版本：a < b 返回 -1，a == b 返回 0，a > b 返回 1。"""
    va = parse_semver(a)
    vb = parse_semver(b)
    core_a = (va.major, va.minor, va.patch)
    core_b = (vb.major, vb.minor, vb.patch)
    if core_a != core_b:
        return -1 if core_a < core_b else 1

    # 无 pre-release 高于同主次修订号的 pre-release
    if not va.prerelease and not vb.prerelease:
        return 0
    if not va.prerelease:
        return 1
    if not vb.prerelease:
        return -1

    for seg_a, seg_b in zip(va.prerelease, vb.prerelease):
        if seg_a == seg_b:
            continue
        is_int_a = isinstance(seg_a, int)
        is_int_b = isinstance(seg_b, int)
        if is_int_a and is_int_b:
            return -1 if seg_a < seg_b else 1
        if is_int_a != is_int_b:
            # SemVer 2.0.0: 数字标识优先级低于字母数字标识
            return -1 if is_int_a else 1
        return -1 if str(seg_a) < str(seg_b) else 1

    if len(va.prerelease) == len(vb.prerelease):
        return 0
    return -1 if len(va.prerelease) < len(vb.prerelease) else 1


def is_newer_version(remote: str, local: str) -> bool:
    """当远端版本严格高于本地版本时返回 True。"""
    return compare_semver(remote, local) > 0


def check_min_python(
    min_python: str | None,
    current: tuple[int, int, int] | None = None,
) -> tuple[bool, str]:
    """检查当前 Python 解释器是否满足发行版要求的最低版本。"""
    req_raw = (min_python or "").strip()
    if not req_raw:
        return True, ""
    parts_str = req_raw.split(".")
    if not (1 <= len(parts_str) <= 3) or not all(p.isdigit() for p in parts_str):
        return False, f"发行版声明了无法解析的 min_python={req_raw!r}"
    req = tuple(int(p) for p in parts_str)
    cur = current or (sys.version_info.major, sys.version_info.minor, sys.version_info.micro)
    cur_cmp = cur[: len(req)]
    if cur_cmp < req:
        cur_txt = ".".join(str(x) for x in cur)
        return False, f"目标版本需要 Python >= {req_raw}，当前运行环境为 Python {cur_txt}"
    return True, ""


@dataclass(frozen=True)
class ReleaseInfo:
    """经过校验的 OTA 远端发行版元数据。"""

    version: str
    tag_name: str
    asset_url: str
    sha256: str
    size_bytes: int = 0
    min_python: str = ""
    notes: str = ""
    published_at: str = ""
    prerelease: bool = False
    source: str = ""
    html_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_manifest_dict(
    data: dict[str, Any],
    *,
    allow_prerelease: bool = False,
    source: str = "manifest",
) -> ReleaseInfo:
    """校验并解析标准 ota-manifest.json 字典。"""
    if not isinstance(data, dict):
        raise OtaError("Manifest 内容必须是 JSON 对象", code="invalid_manifest")

    raw_version = str(data.get("version") or data.get("tag_name") or "").strip()
    if not raw_version:
        raise OtaError("Manifest 缺少 version 字段", code="invalid_manifest")
    sv = parse_semver(raw_version)

    is_pre = bool(data.get("prerelease", False)) or bool(sv.prerelease)
    if is_pre and not allow_prerelease:
        raise OtaError(
            f"检测到预发布版本 {sv.normalized}，但当前未启用预发布接收",
            code="prerelease_disallowed",
        )

    raw_url = str(data.get("asset_url") or data.get("url") or "").strip()
    try:
        asset_url = validate_url(raw_url)
    except ValueError as exc:
        raise OtaError(f"Manifest 资产地址不合法: {exc}", code="invalid_manifest") from exc

    sha256 = str(data.get("sha256") or "").strip().lower()
    if not _SHA256_EXACT_RE.match(sha256):
        raise OtaError(
            "Manifest 缺少合法的 64 位十六进制 sha256 校验值",
            code="missing_sha256",
        )

    raw_size = data.get("size_bytes", 0)
    try:
        size_bytes = max(0, int(raw_size or 0))
    except (TypeError, ValueError) as exc:
        raise OtaError("Manifest size_bytes 必须是整数", code="invalid_manifest") from exc

    html_url_raw = str(data.get("html_url") or "").strip()
    html_url = ""
    if html_url_raw:
        try:
            html_url = validate_url(html_url_raw)
        except ValueError:
            html_url = ""

    tag_name = str(data.get("tag_name") or f"v{sv.normalized}").strip()
    min_python = str(data.get("min_python") or "").strip()
    notes = str(data.get("notes") or data.get("release_notes") or "").strip()
    published_at = str(data.get("published_at") or "").strip()

    return ReleaseInfo(
        version=sv.normalized,
        tag_name=tag_name,
        asset_url=asset_url,
        sha256=sha256,
        size_bytes=size_bytes,
        min_python=min_python,
        notes=notes,
        published_at=published_at,
        prerelease=is_pre,
        source=source,
        html_url=html_url,
    )


HttpFetcher = Callable[[str, dict[str, str], float], bytes]


class _SafeAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跨主机重定向时剥离 Authorization 与 GitHub API Accept 头。"""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> Any:
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        orig_host = (urlparse(req.full_url).hostname or "").lower()
        next_host = (urlparse(newurl).hostname or "").lower()
        if next_host != orig_host:
            new_req.remove_header("Authorization")
            if orig_host == "api.github.com":
                new_req.remove_header("Accept")
        return new_req


_HTTP_OPENER = urllib.request.build_opener(_SafeAuthRedirectHandler())


def default_http_get(url: str, headers: dict[str, str], timeout: float = 20.0) -> bytes:
    """使用标准库发起 HTTPS（或本机测试回环 HTTP）GET 请求并自动解压 gzip。"""
    checked_url = validate_url(url)
    req_headers = {
        "User-Agent": _USER_AGENT,
        "Accept-Encoding": "gzip",
        **headers,
    }
    req = urllib.request.Request(checked_url, headers=req_headers, method="GET")
    try:
        with _HTTP_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read()
            encoding = (resp.headers.get("Content-Encoding") or "").strip().lower()
            if encoding == "gzip":
                return gzip.decompress(raw)
            return raw
    except urllib.error.HTTPError as exc:
        try:
            status = exc.code
            rem = (exc.headers.get("X-RateLimit-Remaining") or "").strip() if exc.headers else ""
            if status == 404:
                raise OtaError(
                    "远端未找到更新源或尚无已发布的 Release（HTTP 404）",
                    code="not_found",
                ) from exc
            if status in {403, 429} and rem == "0":
                raise OtaError(
                    "GitHub API 请求频率受限，请稍后重试或设置环境变量 SWOT_OTA_TOKEN",
                    code="rate_limited",
                ) from exc
            if status in {401, 403}:
                raise OtaError(
                    f"访问更新源被拒绝（HTTP {status}），若为私有仓库请检查 SWOT_OTA_TOKEN",
                    code="unauthorized",
                ) from exc
            raise OtaError(f"获取更新信息失败（HTTP {status}）", code="http_error") from exc
        finally:
            exc.close()
    except urllib.error.URLError as exc:
        raise OtaError(f"无法连接更新服务器: {exc.reason}", code="network_error") from exc
    except OSError as exc:
        raise OtaError(f"读取更新响应失败: {exc}", code="network_error") from exc


def _fetch_json(url: str, headers: dict[str, str], fetcher: HttpFetcher, timeout: float) -> Any:
    raw = fetcher(url, headers, timeout)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OtaError(f"更新元数据不是合法的 UTF-8 JSON: {exc}", code="invalid_manifest") from exc


def _parse_sha256_text(text: str, zip_name: str) -> str:
    """从 .sha256 文件或 SHA256SUMS 文本中提取目标压缩包的 64 位 SHA-256。"""
    target_lower = zip_name.lower()
    fallback_hash = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = _SHA256_LINE_RE.match(stripped)
        if not m:
            continue
        digest = m.group(1).lower()
        fname = (m.group(2) or "").strip()
        if fname:
            fname_base = fname.split("/")[-1].split("\\")[-1].lower()
            if fname_base == target_lower:
                return digest
        elif not fallback_hash:
            fallback_hash = digest
    return fallback_hash


def _github_headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    token = auth_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _github_asset_request(asset: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """为 GitHub Release 资产构建请求 URL 与请求头（私有仓库优先走 API 资产 URL）。"""
    token = auth_token()
    api_url = str(asset.get("url") or "").strip()
    if token and api_url:
        return validate_url(api_url), {
            "Accept": "application/octet-stream",
            "Authorization": f"Bearer {token}",
        }
    dl_url = str(asset.get("browser_download_url") or "").strip()
    return validate_url(dl_url), _github_headers()


def _matching_private_zip_url(assets: list[Any], asset_url: str) -> str:
    """私有仓库场景下把 Manifest 中的 browser_download_url 映射为带鉴权的 API 资产 URL。"""
    if not auth_token() or not asset_url:
        return asset_url
    target_name = asset_url.split("?")[0].rsplit("/", 1)[-1].lower()
    if not target_name:
        return asset_url
    for item in assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip().lower()
        api_url = str(item.get("url") or "").strip()
        if name == target_name and api_url:
            try:
                return validate_url(api_url)
            except ValueError:
                return asset_url
    return asset_url


def _resolve_github_release(
    release: dict[str, Any],
    *,
    allow_prerelease: bool,
    fetcher: HttpFetcher,
    timeout: float,
) -> ReleaseInfo:
    """从单个 GitHub Release 对象提取经过 SHA-256 校验的 ReleaseInfo。"""
    tag_name = str(release.get("tag_name") or "").strip()
    if not tag_name:
        raise OtaError("GitHub Release 缺少 tag_name", code="invalid_manifest")
    sv = parse_semver(tag_name)
    is_pre = bool(release.get("prerelease", False)) or bool(sv.prerelease)
    if is_pre and not allow_prerelease:
        raise OtaError(
            f"最新 Release {tag_name} 为预发布版本，当前未启用预发布接收",
            code="prerelease_disallowed",
        )

    assets = release.get("assets")
    if not isinstance(assets, list):
        assets = []

    release_notes = str(release.get("body") or "").strip()
    published_at = str(release.get("published_at") or "").strip()
    html_url_raw = str(release.get("html_url") or "").strip()
    html_url = ""
    if html_url_raw:
        try:
            html_url = validate_url(html_url_raw)
        except ValueError:
            html_url = ""

    # 策略 A：优先查找专用 ota-manifest.json 资产
    manifest_asset = next(
        (
            a
            for a in assets
            if isinstance(a, dict) and str(a.get("name") or "").strip().lower() == "ota-manifest.json"
        ),
        None,
    )
    if manifest_asset is not None:
        m_url, m_headers = _github_asset_request(manifest_asset)
        m_data = _fetch_json(m_url, m_headers, fetcher, timeout)
        if isinstance(m_data, dict):
            if not m_data.get("notes") and release_notes:
                m_data = {**m_data, "notes": release_notes}
            if not m_data.get("published_at") and published_at:
                m_data = {**m_data, "published_at": published_at}
            if not m_data.get("html_url") and html_url:
                m_data = {**m_data, "html_url": html_url}
            if not m_data.get("tag_name"):
                m_data = {**m_data, "tag_name": tag_name}
            raw_asset_url = str(m_data.get("asset_url") or m_data.get("url") or "").strip()
            priv_url = _matching_private_zip_url(assets, raw_asset_url)
            if priv_url and priv_url != raw_asset_url:
                m_data = {**m_data, "asset_url": priv_url}
        return parse_manifest_dict(m_data, allow_prerelease=allow_prerelease, source="github")

    # 策略 B：回退查找成对的 *.zip + *.sha256 资产（拒绝无校验和资产）
    zip_assets = [
        a
        for a in assets
        if isinstance(a, dict) and str(a.get("name") or "").strip().lower().endswith(".zip")
    ]
    sha_assets = [
        a
        for a in assets
        if isinstance(a, dict)
        and (
            str(a.get("name") or "").strip().lower().endswith(".sha256")
            or str(a.get("name") or "").strip().upper() == "SHA256SUMS"
        )
    ]
    if not zip_assets or not sha_assets:
        raise OtaError(
            "GitHub Release 缺少 ota-manifest.json 或成对的 .zip / .sha256 校验资产，已拒绝无校验包",
            code="missing_sha256",
        )

    zip_asset = zip_assets[0]
    zip_name = str(zip_asset.get("name") or "").strip()
    exact_sha_name = f"{zip_name}.sha256".lower()
    sha_asset = next(
        (a for a in sha_assets if str(a.get("name") or "").strip().lower() == exact_sha_name),
        sha_assets[0],
    )

    zip_url, _ = _github_asset_request(zip_asset)
    sha_url, sha_headers = _github_asset_request(sha_asset)
    sha_text = fetcher(sha_url, sha_headers, timeout).decode("utf-8", errors="replace")
    digest = _parse_sha256_text(sha_text, zip_name)
    if not _SHA256_EXACT_RE.match(digest):
        raise OtaError(
            f"资产 {sha_asset.get('name')} 中未找到有效的 64 位 SHA-256 校验值",
            code="missing_sha256",
        )

    try:
        size_bytes = max(0, int(zip_asset.get("size") or 0))
    except (TypeError, ValueError):
        size_bytes = 0

    return ReleaseInfo(
        version=sv.normalized,
        tag_name=tag_name,
        asset_url=zip_url,
        sha256=digest,
        size_bytes=size_bytes,
        min_python="",
        notes=release_notes,
        published_at=published_at,
        prerelease=is_pre,
        source="github",
        html_url=html_url,
    )


def fetch_latest_release(
    cfg: OtaConfig,
    *,
    fetcher: HttpFetcher | None = None,
    timeout: float = 20.0,
    github_api_base: str = GITHUB_API_BASE,
) -> ReleaseInfo:
    """按配置从 GitHub Releases 或自定义 HTTPS Manifest 拉取最新发布信息。"""
    http_get = fetcher or default_http_get
    mode = (cfg.source_mode or "").strip().lower()

    if mode == "disabled":
        raise OtaError("OTA 检查更新当前已禁用", code="ota_disabled")

    if mode == "manifest":
        if not cfg.manifest_url.strip():
            raise OtaError("尚未配置自定义 Manifest HTTPS 地址", code="not_configured")
        url = validate_url(cfg.manifest_url)
        data = _fetch_json(url, {"Accept": "application/json"}, http_get, timeout)
        return parse_manifest_dict(
            data,
            allow_prerelease=cfg.allow_prerelease,
            source="manifest",
        )

    if mode == "github":
        repo = validate_github_repo(cfg.github_repo)
        api_base = validate_url(github_api_base).rstrip("/")
        headers = _github_headers()
        if cfg.allow_prerelease:
            url = f"{api_base}/repos/{repo}/releases?per_page=10"
            items = _fetch_json(url, headers, http_get, timeout)
            if not isinstance(items, list):
                raise OtaError("GitHub Releases 列表响应格式无效", code="invalid_manifest")
            valid_candidates: list[tuple[str, dict[str, Any]]] = []
            for r in items:
                if not isinstance(r, dict) or r.get("draft"):
                    continue
                tag = str(r.get("tag_name") or "").strip()
                if not tag:
                    continue
                try:
                    sv = parse_semver(tag)
                except OtaError:
                    continue
                valid_candidates.append((sv.normalized, r))
            if not valid_candidates:
                raise OtaError(f"仓库 {repo} 尚无可用 Release", code="not_found")
            best_ver, release = valid_candidates[0]
            for cand_ver, cand_rel in valid_candidates[1:]:
                if compare_semver(cand_ver, best_ver) > 0:
                    best_ver, release = cand_ver, cand_rel
        else:
            url = f"{api_base}/repos/{repo}/releases/latest"
            release = _fetch_json(url, headers, http_get, timeout)
            if not isinstance(release, dict) or release.get("draft"):
                raise OtaError(f"仓库 {repo} 尚无正式 Release", code="not_found")
        return _resolve_github_release(
            release,
            allow_prerelease=cfg.allow_prerelease,
            fetcher=http_get,
            timeout=timeout,
        )

    raise OtaError(f"不支持的 OTA 更新源模式: {cfg.source_mode}", code="invalid_config")


__all__ = [
    "GITHUB_API_BASE",
    "HttpFetcher",
    "OtaError",
    "ReleaseInfo",
    "SemVer",
    "check_min_python",
    "compare_semver",
    "default_http_get",
    "fetch_latest_release",
    "is_newer_version",
    "parse_manifest_dict",
    "parse_semver",
]
