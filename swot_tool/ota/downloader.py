"""OTA 更新包流式下载与强制 SHA-256 校验。"""

from __future__ import annotations

import hashlib
import os
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from .config import auth_token, validate_url
from .manifest import OtaError, ReleaseInfo

_USER_AGENT = "SWOT-Console-OTA/1.0"
_GITHUB_TOKEN_HOSTS = frozenset({"github.com", "api.github.com", "uploads.github.com"})
_CHUNK_SIZE = 65536


def compute_sha256(file_path: str | Path) -> str:
    """计算本地文件的 64 位小写十六进制 SHA-256 摘要。"""
    h = hashlib.sha256()
    with Path(file_path).open("rb") as fh:
        while True:
            chunk = fh.read(_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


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


def _download_headers_for(url: str) -> dict[str, str]:
    host = (urlparse(url).hostname or "").lower()
    accept = "application/octet-stream" if host == "api.github.com" else "application/octet-stream, application/zip, */*"
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": accept,
    }
    if host in _GITHUB_TOKEN_HOSTS:
        token = auth_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
    return headers


def download_and_verify(
    release: ReleaseInfo,
    dest_dir: str | Path,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    timeout: float = 120.0,
) -> Path:
    """下载远端 ZIP 包，流式计算并强制比对 SHA-256 及 ZIP 结构完整性。"""
    try:
        url = validate_url(release.asset_url)
    except ValueError as exc:
        raise OtaError(f"下载地址不合法: {exc}", code="invalid_url") from exc

    expected_sha = (release.sha256 or "").strip().lower()
    if len(expected_sha) != 64 or any(c not in "0123456789abcdef" for c in expected_sha):
        raise OtaError("发行版缺少合法的 SHA-256 校验值，拒绝下载安装", code="missing_sha256")

    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_ver = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in release.version)
    final_path = out_dir / f"swot-{safe_ver}.zip"
    tmp_path = out_dir / f".swot-{safe_ver}.zip.tmp"

    if tmp_path.exists():
        tmp_path.unlink()

    req = urllib.request.Request(url, headers=_download_headers_for(url), method="GET")
    hasher = hashlib.sha256()
    downloaded = 0
    total_bytes = int(release.size_bytes or 0)

    try:
        with _HTTP_OPENER.open(req, timeout=timeout) as resp:
            cl_raw = resp.headers.get("Content-Length")
            if cl_raw and cl_raw.strip().isdigit():
                total_bytes = int(cl_raw.strip())
            with tmp_path.open("wb") as fh:
                while True:
                    chunk = resp.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    fh.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total_bytes)
    except urllib.error.HTTPError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
            raise OtaError(f"下载更新包失败（HTTP {exc.code}）", code="download_failed") from exc
        finally:
            exc.close()
    except urllib.error.URLError as exc:
        tmp_path.unlink(missing_ok=True)
        raise OtaError(f"下载更新包网络错误: {exc.reason}", code="network_error") from exc
    except OSError as exc:
        tmp_path.unlink(missing_ok=True)
        raise OtaError(f"写入下载更新包失败: {exc}", code="io_error") from exc

    actual_sha = hasher.hexdigest().lower()
    if actual_sha != expected_sha:
        tmp_path.unlink(missing_ok=True)
        raise OtaError(
            f"SHA-256 校验不匹配（期望 {expected_sha[:12]}...，实际 {actual_sha[:12]}...），已删除受损文件",
            code="sha256_mismatch",
        )

    try:
        with zipfile.ZipFile(tmp_path, "r") as zf:
            names = zf.namelist()
            if not names:
                raise OtaError("更新压缩包为空", code="invalid_package")
            bad = zf.testzip()
            if bad is not None:
                raise OtaError(f"更新压缩包 CRC 损坏: {bad}", code="invalid_package")
    except zipfile.BadZipFile as exc:
        tmp_path.unlink(missing_ok=True)
        raise OtaError("下载的文件不是有效的 ZIP 压缩包", code="invalid_package") from exc
    except OtaError:
        tmp_path.unlink(missing_ok=True)
        raise

    os.replace(tmp_path, final_path)
    return final_path


__all__ = [
    "compute_sha256",
    "download_and_verify",
]
