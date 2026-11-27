"""AVISO+ 凭据解析、内存会话与 TDS 校验（与 Earthdata 完全隔离）。"""

from __future__ import annotations

import getpass
import netrc
import os
import threading
import urllib.error
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..auth import persist_netrc_entry
from . import http as aviso_http
from . import tds as aviso_tds

ENV_USER = "AVISO_USERNAME"
ENV_PASS = "AVISO_PASSWORD"
NETRC_HOST = "tds-odatis.aviso.altimetry.fr"
AVISO_REGISTER_URL = "https://www.aviso.altimetry.fr/en/data/data-access/registration-form.html"
DEFAULT_PROBE_URL = (
    "https://tds-odatis.aviso.altimetry.fr/thredds/fileServer/"
    "dataset-l3-swot-karin-nadir-validated/l3_lr_ssh/v3_0/Basic/reproc/"
    "cycle_001/SWOT_L3_LR_SSH_Basic_001_149_20230726T122756_20230726T131923_v3.0.nc"
)

KIND_CREDENTIAL = "credential"
KIND_SUBSCRIPTION = "subscription"
KIND_NETWORK = "network"
KIND_SERVICE = "service"
KIND_NOCREDS = "nocreds"
KIND_UNKNOWN = "unknown"

_CREDS_LOCK = threading.Lock()
_SESSION_CREDS: tuple[str, str] | None = None


@dataclass
class AvisoAuthResult:
    """一次 AVISO+ 登录或校验尝试的结果。"""

    ok: bool
    strategy: str = ""
    username: str = ""
    message: str = ""
    kind: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "strategy": self.strategy,
            "username": self.username,
            "message": self.message,
            "kind": self.kind,
        }


def set_session_credentials(username: str, password: str) -> None:
    global _SESSION_CREDS
    with _CREDS_LOCK:
        _SESSION_CREDS = (username, password) if (username and password) else None


def clear_session_credentials() -> None:
    global _SESSION_CREDS
    with _CREDS_LOCK:
        _SESSION_CREDS = None


def session_credentials() -> tuple[str, str] | None:
    with _CREDS_LOCK:
        return _SESSION_CREDS


def env_credentials() -> tuple[str, str] | None:
    user = os.environ.get(ENV_USER)
    pwd = os.environ.get(ENV_PASS)
    if user and pwd:
        return user, pwd
    return None


def _netrc_candidates() -> list[Path]:
    home = Path.home()
    out = [home / ".netrc", home / "_netrc"]
    userprofile = os.environ.get("USERPROFILE")
    if userprofile:
        out.append(Path(userprofile) / "_netrc")
        out.append(Path(userprofile) / ".netrc")
    seen: set[str] = set()
    uniq: list[Path] = []
    for p in out:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    return uniq


def _read_netrc_entry(path: Path) -> tuple[str, str] | None:
    if not path.exists():
        return None
    try:
        parsed = netrc.netrc(str(path))
    except (OSError, netrc.NetrcParseError):
        return None
    entry = parsed.authenticators(NETRC_HOST)
    if entry and entry[0]:
        return entry[0], entry[2] or ""
    return None


def netrc_credentials() -> tuple[str, str] | None:
    for path in _netrc_candidates():
        found = _read_netrc_entry(path)
        if found:
            return found
    return None


def get_credentials() -> tuple[str, str, str] | None:
    """按 内存会话 → 环境变量 → netrc 顺序返回 ``(username, password, strategy)``。"""
    sess = session_credentials()
    if sess:
        return sess[0], sess[1], "session"
    env = env_credentials()
    if env:
        return env[0], env[1], "environment"
    nrc = netrc_credentials()
    if nrc:
        return nrc[0], nrc[1], "netrc"
    return None


def credential_sources() -> list[dict[str, Any]]:
    """列出 AVISO+ 凭据来源状态（绝不回传密码）。"""
    sources: list[dict[str, Any]] = []
    sess = session_credentials()
    if sess:
        sources.append(
            {
                "id": "session",
                "label": "当前界面会话（内存）",
                "available": True,
                "detail": f"已登录用户 {sess[0]}",
            }
        )
    env = env_credentials()
    sources.append(
        {
            "id": "environment",
            "label": f"环境变量 {ENV_USER} / {ENV_PASS}",
            "available": env is not None,
            "detail": (f"已找到用户 {env[0]}" if env else "未设置"),
        }
    )
    for path in _netrc_candidates():
        exists = path.exists()
        entry = _read_netrc_entry(path) if exists else None
        sources.append(
            {
                "id": f"netrc:{path.name}",
                "label": f"netrc · {path}",
                "available": entry is not None,
                "detail": (
                    f"含 {NETRC_HOST} 条目（{entry[0]}）"
                    if entry is not None
                    else (f"文件存在但无 {NETRC_HOST} 条目" if exists else "文件不存在")
                ),
            }
        )
    return sources


def _persist_netrc(username: str, password: str) -> list[Path]:
    """把 AVISO+ 凭据写入本机 netrc，保留既有 Earthdata、default 与宏条目。"""
    return persist_netrc_entry(NETRC_HOST, username, password)


def _first_cached_file_url(client: aviso_tds.TdsClient) -> str:
    """尝试从本地 TDS 缓存中找出一个真实文件 URL（零网络请求）。"""
    cdir = client.cache_dir
    if not cdir.is_dir():
        return ""
    try:
        candidates = sorted(
            cdir.glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return ""
    for path in candidates:
        try:
            import json  # noqa: PLC0415

            payload = json.loads(path.read_text(encoding="utf-8"))
            url = str(payload.get("url") or "")
            body = str(payload.get("body") or "")
            if "/cycle_" in url and body:
                entries = aviso_tds.parse_cycle_datasets(body)
                if entries and entries[0].download_url:
                    return entries[0].download_url
        except Exception:  # noqa: BLE001
            continue
    return ""


def _resolve_probe_url(refresh: bool = False) -> str:
    """优先从 TDS 目录（先读缓存，必要时刷新远端）取真实文件 URL，失败回退 DEFAULT_PROBE_URL。"""
    client = aviso_tds.TdsClient()
    if not refresh:
        cached_url = _first_cached_file_url(client)
        return cached_url or DEFAULT_PROBE_URL

    try:
        versions = [v for v in client.list_versions(refresh=True) if v]
        for ver in sorted(versions, reverse=True):
            subs = client.list_subproducts(ver, refresh=True)
            sub = "Basic" if "Basic" in subs else (subs[0] if subs else "")
            if not sub:
                continue
            layout = client.list_subproduct_layout(ver, sub, refresh=True)
            for branch in ("reproc", "forward", ""):
                cycles = layout.get(branch) or []
                if not cycles:
                    continue
                for cyc in (cycles[-1], cycles[0]):
                    entries = client.fetch_cycle_entries(ver, sub, branch, cyc, refresh=True)
                    if entries and entries[0].download_url:
                        return entries[0].download_url
    except Exception:  # noqa: BLE001
        pass
    return DEFAULT_PROBE_URL


def _head_status(sess: Any, url: str) -> int:
    with sess.head(url, timeout=20, allow_redirects=True) as resp:
        return int(getattr(resp, "status_code", 0) or 0)


def verify_credentials(
    username: str,
    password: str,
    *,
    probe_url: str | None = None,
    session_factory: Callable[[str, str], Any] | None = None,
    strategy: str = "password",
) -> AvisoAuthResult:
    """向 AVISO+ fileServer 发带凭据的 HEAD 请求校验账号与订阅状态。"""
    factory = session_factory or aviso_http.AvisoSession
    sess = factory(username, password)
    url = probe_url or _resolve_probe_url(refresh=False)
    try:
        status = _head_status(sess, url)
        if status == 404 and probe_url is None:
            refreshed_url = _resolve_probe_url(refresh=True)
            if refreshed_url and refreshed_url != url:
                status = _head_status(sess, refreshed_url)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return AvisoAuthResult(
            ok=False,
            strategy=strategy,
            username=username,
            message=f"连不上 AVISO+ TDS，请检查网络后重试（{exc}）",
            kind=KIND_NETWORK,
        )
    except Exception as exc:  # noqa: BLE001
        return AvisoAuthResult(
            ok=False,
            strategy=strategy,
            username=username,
            message=f"AVISO+ 校验异常：{exc}",
            kind=KIND_UNKNOWN,
        )
    finally:
        try:
            sess.close()
        except Exception:  # noqa: BLE001
            pass

    if status in (200, 206):
        return AvisoAuthResult(
            ok=True,
            strategy=strategy,
            username=username,
            message=f"已连接 AVISO+（{username}）",
        )
    if status == 401:
        return AvisoAuthResult(
            ok=False,
            strategy=strategy,
            username=username,
            message="AVISO+ 凭据无效，请重新登录",
            kind=KIND_CREDENTIAL,
        )
    if status in (403, 404):
        return AvisoAuthResult(
            ok=False,
            strategy=strategy,
            username=username,
            message="当前 AVISO+ 账号未订阅 L3_LR_SSH，请到 AVISO+ 注册页勾选产品",
            kind=KIND_SUBSCRIPTION,
        )
    if status in (429, 500, 502, 503, 504):
        return AvisoAuthResult(
            ok=False,
            strategy=strategy,
            username=username,
            message=f"AVISO+ 服务暂时异常（HTTP {status}），请稍后重试",
            kind=KIND_SERVICE,
        )
    return AvisoAuthResult(
        ok=False,
        strategy=strategy,
        username=username,
        message=f"AVISO+ 校验返回 HTTP {status}",
        kind=KIND_UNKNOWN,
    )


def login(
    interactive: bool = False,
    persist: bool = False,
    *,
    probe_url: str | None = None,
    session_factory: Callable[[str, str], Any] | None = None,
) -> AvisoAuthResult:
    """按 内存会话 → 环境变量 → netrc → 交互 顺序检测并校验 AVISO+ 凭据。"""
    creds = get_credentials()
    if creds is not None:
        user, pwd, strat = creds
        return verify_credentials(
            user,
            pwd,
            probe_url=probe_url,
            session_factory=session_factory,
            strategy=strat,
        )

    if interactive:
        try:
            username = input("AVISO+ 用户名（注册邮箱）: ").strip()
        except (EOFError, KeyboardInterrupt):
            return AvisoAuthResult(False, message="已取消登录", kind=KIND_UNKNOWN)
        if not username:
            return AvisoAuthResult(False, message="未提供用户名", kind=KIND_NOCREDS)
        try:
            password = getpass.getpass("AVISO+ 密码: ").strip()
        except (EOFError, KeyboardInterrupt):
            return AvisoAuthResult(False, message="已取消登录", kind=KIND_UNKNOWN)
        return login_with_credentials(
            username,
            password,
            persist=persist,
            probe_url=probe_url,
            session_factory=session_factory,
        )

    return AvisoAuthResult(
        ok=False,
        message=(
            "未配置 AVISO+ 凭据。可先用匿名检索，下载前请设置环境变量 "
            f"{ENV_USER} / {ENV_PASS} 或在界面登录。"
        ),
        kind=KIND_NOCREDS,
    )


def login_with_credentials(
    username: str,
    password: str,
    persist: bool = False,
    *,
    probe_url: str | None = None,
    session_factory: Callable[[str, str], Any] | None = None,
) -> AvisoAuthResult:
    """显式校验 AVISO+ 账号密码；通过后存入内存会话，仅在 ``persist=True`` 时写入 netrc。"""
    res = verify_credentials(
        username,
        password,
        probe_url=probe_url,
        session_factory=session_factory,
        strategy="password",
    )
    if not res.ok:
        return res

    set_session_credentials(username, password)
    msg = f"已连接 AVISO+（{username}）"
    if persist:
        written = _persist_netrc(username, password)
        if written:
            msg += f"；凭据已写入 {written[0].name}"
        else:
            msg += "；本机凭据写入失败（目录不可写？）"
    return AvisoAuthResult(
        ok=True,
        strategy="password",
        username=username,
        message=msg,
    )
