"""本地 HTTP 服务：给界面提供 JSON API，并托管前端静态资源。

只用标准库 ``http.server``，不引入 Web 框架，保证 ``pip install earthaccess``
之后就能直接跑起来。
"""

from __future__ import annotations

import json
import mimetypes
import os
import queue
import socket
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import auth as auth_mod
from . import aviso as aviso_mod
from . import catalog as catalog_mod
from . import ota as ota_mod
from . import regions as regions_mod
from . import search as search_mod
from .aviso import auth as aviso_auth
from .aviso import registry as aviso_registry
from .aviso import tds as aviso_tds
from .ota.manager import OtaManager
from .ota.manifest import OtaError
from .download import (
    DownloadManager,
    disk_free,
    earthaccess_available,
    reveal_in_file_manager,
    runtime_warnings,
    sanitize_collection_name,
)

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
MAX_JSON_BODY_BYTES = 20 * 1024 * 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_WILDCARD_BIND_HOSTS = frozenset({"", "0.0.0.0", "::", "[::]"})


class _RequestError(Exception):
    """客户端请求校验失败（返回明确 4xx 状态码）。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _parse_host_header(raw_host: str) -> str:
    """从 HTTP Host 头中提取小写主机名（去掉端口与 IPv6 方括号）。"""
    host = (raw_host or "").strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return ""
        return host[1:end]
    if ":" in host:
        return host.split(":", 1)[0]
    return host


def _existing_disk_root(path: Path) -> Path:
    """沿目录树向上定位用于查询剩余磁盘空间的已存在路径。"""
    resolved = path.expanduser().resolve()
    for candidate in (resolved, *resolved.parents):
        if candidate.exists():
            return candidate
    return ROOT

# 空间范围不在代码里：内置区域是 regions/ 目录下的 KML 文件，
# 人工上传的 KML / GeoJSON 也落在同一个目录。
# 文件是唯一事实源——改范围就改文件，不用动源码、不用重启。

# 雅鲁藏布江—雅鲁藏布大峡谷一带的预设区域
# （旧写法：六个 bbox 硬编码在源码里。已改为 regions/ 目录下的 KML 文件，
#   见 swot_tool/regions.py。代码里不再另存一份，文件是唯一事实源。）


# 客户端提前断开（关页面、刷新、代理超时）是常态：写响应/读请求行时都会撞上，
# 统一静默处理，别让控制台刷满 traceback（M33）。
CLIENT_GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class EventBus:
    """把后台事件广播给所有 SSE 订阅者。"""

    def __init__(self) -> None:
        self._subscribers: list[queue.Queue] = []
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=512)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def publish(self, event: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subscribers)
        for q in targets:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass


class AppState:
    """服务端共享状态。"""

    def __init__(self, data_root: str | Path = "./SWOT_data") -> None:
        self.bus = EventBus()
        self.downloads = DownloadManager(data_root, workers=6, on_event=self.bus.publish)
        aviso_tds.set_default_cache_dir(self.downloads.root / ".cache" / "aviso")
        self.ota = OtaManager(self.downloads.root, on_event=self.bus.publish)
        self.ota.set_downloads(self.downloads)
        self._catalog: list[catalog_mod.Collection] = []
        self._catalog_lock = threading.Lock()
        self._aviso_catalog: list[aviso_registry.AvisoProduct] = []
        self._aviso_catalog_lock = threading.Lock()

    # ------------------------------------------------------------ 目录

    def catalog(self, refresh: bool = False) -> list[catalog_mod.Collection]:
        # M8：网络 fetch 移到锁外——refresh 时 load_catalog 最长阻塞 45s，
        # 锁内做会把刷新期间的全部 API（state/search/…）排队拖住
        with self._catalog_lock:
            if not refresh and self._catalog:
                return self._catalog
        collections = catalog_mod.load_catalog(refresh=refresh)
        with self._catalog_lock:
            self._catalog = collections
        return self._catalog

    # ------------------------------------------------------------ 登录

    def auth_status(self, interactive: bool = False) -> dict[str, Any]:
        result = auth_mod.login(interactive=interactive)
        return {
            "auth": result.to_dict(),
            "sources": auth_mod.credential_sources(),
        }

    def aviso_catalog(self, refresh: bool = False) -> list[aviso_registry.AvisoProduct]:
        if refresh:
            aviso_tds.TdsClient().clear_cache()
        with self._aviso_catalog_lock:
            if not refresh and self._aviso_catalog:
                return self._aviso_catalog
        products = aviso_registry.load_products(refresh=refresh, live_versions=refresh)
        with self._aviso_catalog_lock:
            self._aviso_catalog = products
            return self._aviso_catalog

    def aviso_auth_status(self) -> dict[str, Any]:
        creds = aviso_auth.get_credentials()
        if creds is None:
            return {
                "auth": aviso_auth.AvisoAuthResult(
                    ok=False,
                    kind=aviso_auth.KIND_NOCREDS,
                    message="未配置 AVISO+ 凭据（可先匿名检索，下载前再登录）",
                ).to_dict(),
                "sources": aviso_auth.credential_sources(),
            }
        result = aviso_auth.login(interactive=False)
        return {
            "auth": result.to_dict(),
            "sources": aviso_auth.credential_sources(),
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "SWOTConsole/1.0"
    state: AppState  # 由 create_server 注入

    # ---------------------------------------------------------- 工具

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        if self.server.verbose:  # type: ignore[attr-defined]
            print(f"[http] {fmt % args}")

    def _send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
        """一次性回包。客户端提前断开是常态（关页面/刷新），不该刷 traceback。"""
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except CLIENT_GONE:
            pass

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status)

    def _bound_host(self) -> str:
        raw = getattr(self.server, "bind_host", None)
        if raw is None:
            raw = self.server.server_address[0]
        return _parse_host_header(str(raw or ""))

    def _allowed_hosts(self) -> set[str] | None:
        bound = self._bound_host()
        if bound in _WILDCARD_BIND_HOSTS:
            return None
        return set(_LOOPBACK_HOSTS) | {bound}

    def _check_host(self) -> str:
        req_host = _parse_host_header(self.headers.get("Host") or "")
        if not req_host:
            raise _RequestError(403, "拒绝非法 Host 请求")
        allowed = self._allowed_hosts()
        if allowed is not None and req_host not in allowed:
            raise _RequestError(403, "拒绝非法 Host 请求")
        return req_host

    def _check_post_security(self) -> None:
        req_host = self._check_host()
        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site and sec_fetch_site not in {"same-origin", "none"}:
            raise _RequestError(403, "拒绝跨站请求")

        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            if origin.lower() == "null":
                raise _RequestError(403, "拒绝跨站请求")
            parsed_origin = urlparse(origin)
            scheme = parsed_origin.scheme.lower()
            orig_host = (parsed_origin.hostname or "").lower()
            try:
                orig_port = parsed_origin.port
            except ValueError as exc:
                raise _RequestError(403, "拒绝跨站请求") from exc
            if orig_port is None:
                orig_port = 443 if scheme == "https" else (80 if scheme == "http" else -1)
            server_port = int(self.server.server_address[1])
            allowed = self._allowed_hosts()
            host_ok = (orig_host == req_host) if allowed is None else (orig_host in allowed)
            if scheme not in {"http", "https"} or not host_ok or orig_port != server_port:
                raise _RequestError(403, "拒绝跨站请求")

        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            raise _RequestError(415, "仅接受 application/json 请求")

    def _read_json(self) -> dict[str, Any]:
        raw_len = (self.headers.get("Content-Length") or "").strip()
        if not raw_len:
            return {}
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise _RequestError(400, "无效的 Content-Length") from exc
        if length < 0:
            raise _RequestError(400, "无效的 Content-Length")
        if length > MAX_JSON_BODY_BYTES:
            raise _RequestError(413, "请求体过大")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _RequestError(400, f"无效的 JSON 请求体：{exc}") from exc
        if not isinstance(data, dict):
            raise _RequestError(400, "JSON 请求体必须是对象")
        return data

    def _serve_static(self, rel_path: str) -> None:
        target = (WEB_DIR / rel_path).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError:
            self._send_json({"error": "非法路径"}, 403)
            return
        if not target.exists() or not target.is_file():
            self._send_json({"error": "未找到"}, 404)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if ctype and ctype.startswith("text/"):
            ctype = f"{ctype}; charset=utf-8"
        self._send_bytes(target.read_bytes(), ctype or "application/octet-stream")

    # ---------------------------------------------------------- 路由

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        route = parsed.path
        try:
            self._check_host()
            if route in ("/", "/index.html"):
                self._serve_static("index.html")
            elif route.startswith("/static/"):
                self._serve_static(route[len("/static/"):])
            elif route == "/api/state":
                self._send_json(self._build_state())
            elif route == "/api/catalog":
                self._handle_catalog(parsed)
            elif route == "/api/auth":
                self._send_json(self.state.auth_status())
            elif route == "/api/queue":
                self._send_json(self.state.downloads.snapshot())
            elif route == "/api/events":
                self._handle_events()
            elif route == "/api/regions":
                self._send_json({"regions": regions_mod.list_regions()})
            elif route == "/api/aviso/catalog":
                if not aviso_mod.is_enabled():
                    self._send_json({"error": "未找到该接口"}, 404)
                else:
                    self._handle_aviso_catalog(parsed)
            elif route == "/api/aviso/auth":
                if not aviso_mod.is_enabled():
                    self._send_json({"error": "未找到该接口"}, 404)
                else:
                    self._send_json(self.state.aviso_auth_status())
            elif route == "/api/ota/status":
                if not ota_mod.is_enabled():
                    self._send_json({"error": "未找到该接口"}, 404)
                else:
                    self._send_json(self.state.ota.status())
            else:
                self._send_json({"error": "未找到该接口"}, 404)
        except _RequestError as exc:
            self._send_json({"error": exc.message}, exc.status)
        except CLIENT_GONE:
            pass
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send_json({"error": str(exc)}, 500)

    def do_POST(self) -> None:  # noqa: N802
        route = urlparse(self.path).path
        try:
            self._check_post_security()
            payload = self._read_json()
            if route == "/api/search":
                self._handle_search(payload)
            elif route == "/api/download":
                self._handle_download(payload)
            elif route == "/api/queue/clear":
                if payload.get("all"):
                    removed = self.state.downloads.clear_all()
                else:
                    removed = self.state.downloads.clear_finished()
                self._send_json({"ok": True, "removed": removed})
            elif route == "/api/queue/delete":
                ids = payload.get("ids")
                if isinstance(ids, list):
                    clean_ids = [str(x) for x in ids if x]
                    if not clean_ids:
                        self._send_json({"error": "缺少任务 id"}, 400)
                        return
                    removed = self.state.downloads.delete_tasks(clean_ids)
                    self._send_json({"ok": removed > 0, "removed": removed}, 200 if removed else 404)
                    return
                task_id = str(payload.get("id") or "")
                if not task_id:
                    self._send_json({"error": "缺少任务 id"}, 400)
                    return
                ok = self.state.downloads.delete_task(task_id)
                self._send_json({"ok": ok, "id": task_id}, 200 if ok else 404)
            elif route == "/api/queue/reveal":
                task_id = str(payload.get("id") or "")
                task = self.state.downloads.get_task(task_id) if task_id else None
                if task is None:
                    self._send_json({"error": "任务不存在"}, 404)
                    return
                if not task.path:
                    self._send_json({"error": "该任务还没有文件落盘，无法定位"}, 400)
                    return
                ok, message = reveal_in_file_manager(task.path)
                self._send_json({"ok": ok, "path": task.path, "message": message},
                                 200 if ok else 400)
            elif route == "/api/queue/cancel":
                task_id = str(payload.get("id") or "")
                if task_id:
                    done = self.state.downloads.cancel_task(task_id)
                    self._send_json({"ok": done, "id": task_id})
                else:
                    self.state.downloads.cancel_all()
                    self._send_json({"ok": True})
            elif route == "/api/queue/pause-all":
                raw_ids = payload.get("ids")
                ids = [str(x) for x in raw_ids if x] if isinstance(raw_ids, list) else None
                count = self.state.downloads.pause_all(ids)
                self._send_json({"ok": True, "count": count}, 200)
            elif route == "/api/queue/resume-all":
                raw_ids = payload.get("ids")
                ids = [str(x) for x in raw_ids if x] if isinstance(raw_ids, list) else None
                result = self.state.downloads.resume_all(ids)
                self._send_json({"ok": True, **result}, 200)
            elif route == "/api/queue/pause":
                task_id = str(payload.get("id") or "")
                if not task_id:
                    self._send_json({"error": "缺少任务 id"}, 400)
                    return
                result = self.state.downloads.pause_task(task_id)
                if result.get("ok"):
                    self._send_json(result, 200)
                elif result.get("code") == "not_found":
                    self._send_json(result, 404)
                else:
                    self._send_json(result, 400)
            elif route == "/api/queue/resume":
                task_id = str(payload.get("id") or "")
                if not task_id:
                    self._send_json({"error": "缺少任务 id"}, 400)
                    return
                result = self.state.downloads.resume_task(task_id)
                if result.get("ok"):
                    self._send_json(result, 200)
                elif result.get("code") == "not_found":
                    self._send_json(result, 404)
                else:
                    self._send_json(result, 400)
            elif route == "/api/queue/retry":
                task_id = str(payload.get("id") or "")
                if not task_id:
                    self._send_json({"error": "缺少任务 id"}, 400)
                    return
                result = self.state.downloads.retry_task(task_id)
                # 「已经在队列中」不是错误：重复点一次不该弹红色报错（幂等命中 → 200）。
                # 真正找不到条目是 404；状态不允许重试是 400。
                if result.get("ok") or result.get("noop"):
                    self._send_json(result, 200)
                elif result.get("code") == "not_found":
                    self._send_json(result, 404)
                else:
                    self._send_json(result, 400)
            elif route == "/api/auth/login":
                self._handle_auth_login(payload)
            elif route == "/api/aviso/auth/login":
                if not aviso_mod.is_enabled():
                    self._send_json({"error": "未找到该接口"}, 404)
                else:
                    self._handle_aviso_auth_login(payload)
            elif route == "/api/aviso/cache/clear":
                if not aviso_mod.is_enabled():
                    self._send_json({"error": "未找到该接口"}, 404)
                else:
                    removed = aviso_tds.TdsClient().clear_cache()
                    self._send_json({"ok": True, "removed": removed})
            elif route == "/api/regions/upload":
                self._handle_region_upload(payload)
            elif route == "/api/regions/delete":
                self._handle_region_delete(payload)
            elif route.startswith("/api/ota/"):
                self._handle_ota_post(route, payload)
            else:
                self._send_json({"error": "未找到该接口"}, 404)
        except _RequestError as exc:
            self._send_json({"error": exc.message}, exc.status)
        except CLIENT_GONE:
            pass
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send_json({"error": str(exc)}, 500)

    # ---------------------------------------------------------- 处理

    def _build_state(self) -> dict[str, Any]:
        collections = self.state.catalog()
        snapshot = self.state.downloads.snapshot()
        state: dict[str, Any] = {
            "catalog": catalog_mod.summarize(collections),
            "regions": regions_mod.list_regions(),
            "patterns": search_mod.GRANULE_PATTERNS,
            "queue": snapshot,
            "disk_free_gb": round(disk_free(_existing_disk_root(self.state.downloads.root)), 1),
            "backends": {
                "earthaccess": _earthaccess_available(),
            },
            "auth_sources": auth_mod.credential_sources(),
            "download_root": str(self.state.downloads.root.resolve()),
        }
        if aviso_mod.is_enabled():
            state["aviso_enabled"] = True
            state["providers"] = ["podaac", "aviso"]
            state["backends"]["aviso"] = True
            state["aviso_auth_sources"] = aviso_auth.credential_sources()
        return state

    def _handle_catalog(self, parsed: Any) -> None:
        from urllib.parse import parse_qs

        refresh = parse_qs(parsed.query).get("refresh", ["0"])[0] in ("1", "true", "yes")
        collections = self.state.catalog(refresh=refresh)
        groups = catalog_mod.group_collections(collections)
        self._send_json(
            {
                "summary": catalog_mod.summarize(collections),
                "groups": {name: [c.to_dict() for c in items] for name, items in groups.items()},
                "refreshed": refresh,
            }
        )

    def _handle_search(self, payload: dict[str, Any]) -> None:
        raw_bbox = payload.get("bbox")
        if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
            try:
                bbox = [float(v) for v in raw_bbox]
            except (TypeError, ValueError) as exc:
                raise _RequestError(400, "空间范围坐标必须是数字") from exc
            if bbox[1] > bbox[3]:
                bbox[1], bbox[3] = bbox[3], bbox[1]
        else:
            bbox = None

        try:
            limit_val = int(payload.get("limit") or 200)
        except (TypeError, ValueError) as exc:
            raise _RequestError(400, "单周期上限必须是整数") from exc

        query = search_mod.SearchQuery(
            collection=str(payload.get("collection") or ""),
            bbox=bbox,
            start=str(payload.get("start") or ""),
            end=str(payload.get("end") or ""),
            granule_pattern=str(payload.get("granule_pattern") or ""),
            limit=limit_val,
            include_legacy=bool(payload.get("include_legacy")),
            full=bool(payload.get("full")),
            provider=str(payload.get("provider") or "podaac"),
            version=str(payload.get("version") or ""),
            use_geometry=bool(payload.get("use_geometry", True)),
        )
        if not query.collection:
            self._send_json({"error": "请先选择数据集"}, 400)
            return
        result = search_mod.search(query, self.state.catalog())
        self._send_json(result.to_dict())

    def _handle_download(self, payload: dict[str, Any]) -> None:
        granules = payload.get("granules") or []
        raw_collection = str(payload.get("collection") or "")
        force = bool(payload.get("force"))
        backend = str(payload.get("backend") or "earthaccess")
        allowed = ("earthaccess", "aviso") if aviso_mod.is_enabled() else ("earthaccess",)
        if backend not in allowed:
            msg = "不支持的下载后端" if aviso_mod.is_enabled() else "队列下载仅支持 earthaccess 后端"
            self._send_json({"error": msg}, 400)
            return
        if not isinstance(granules, list) or not granules:
            self._send_json({"error": "没有选中文件"}, 400)
            return
        try:
            collection = sanitize_collection_name(raw_collection)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, 400)
            return
        ids = self.state.downloads.enqueue(granules, collection, backend=backend, force=force)
        # 去重跳过的条数（M29）：同一 url/granule 已在队列或已下完时不再排一遍，
        # 界面据此提示「跳过 N 个」，而不是假装全部加入成功。
        skipped = max(0, len(granules) - len(ids))
        queued_mb = 0.0
        for tid in ids:
            t = self.state.downloads.get_task(tid)
            if t is not None:
                queued_mb += float(t.size_mb or 0.0)
        self._send_json({
            "ok": True,
            "ids": ids,
            "count": len(ids),
            "skipped": skipped,
            "queued_mb": round(queued_mb, 2),
        })

    def _handle_aviso_catalog(self, parsed: Any) -> None:
        from urllib.parse import parse_qs

        refresh = parse_qs(parsed.query).get("refresh", ["0"])[0] in ("1", "true", "yes")
        products = self.state.aviso_catalog(refresh=refresh)
        groups = aviso_registry.group_products(products)
        versions = sorted(
            {v for p in products for v in p.available_versions},
            key=aviso_registry.parse_version_tuple,
            reverse=True,
        )
        self._send_json(
            {
                "provider": "aviso",
                "summary": aviso_registry.summarize(products),
                "groups": {name: [p.to_dict() for p in items] for name, items in groups.items()},
                "versions": versions,
                "refreshed": refresh,
            }
        )

    def _handle_aviso_auth_login(self, payload: dict[str, Any]) -> None:
        username = str(payload.get("username") or "").strip()
        password = str(payload.get("password") or "")
        if username and password:
            persist = bool(payload.get("persist"))
            result = aviso_auth.login_with_credentials(username, password, persist=persist)
            self._send_json({"auth": result.to_dict(), "sources": aviso_auth.credential_sources()})
        else:
            self._send_json(self.state.aviso_auth_status())

    def _handle_auth_login(self, payload: dict[str, Any]) -> None:
        """界面登录（M5）：接受 JSON {username, password} 直接登录。

        不再触发 auth.login(interactive=True)——那会读服务器 stdin（无头启动时
        永久阻塞线程）。凭据只在内存中完成一次登录，不打印、不落盘。
        """
        username = str(payload.get("username") or "")
        password = str(payload.get("password") or "")
        if username and password:
            # M26：persist=true 时把凭据写进本机 netrc（两份都写）。
            # **默认不写**——改用户磁盘上的凭据文件是他自己的决定，
            # 不该由一次登录顺手做掉（回落成功时更是绝不写）。
            # M26b 更正：早先这里写的理由是「URS 有有效令牌时根本不校验密码」，
            # 那个理由是**错的**（真机证明 URS 每次都校验）——
            # 现在显式登录用的是全新会话，成功即意味着 NASA 认了这组口令。
            persist = bool(payload.get("persist"))
            result = auth_mod.login_with_credentials(username, password, persist=persist)
            if result.ok:
                self.state.downloads.invalidate_auth()
            self._send_json({"auth": result.to_dict(), "sources": auth_mod.credential_sources()})
        else:
            self._send_json(self.state.auth_status())

    def _handle_region_upload(self, payload: dict[str, Any]) -> None:
        """上传一份区域文件（KML / GeoJSON）。

        走**文本**而不是 multipart：浏览器端用 FileReader 读成文本再 POST，
        服务端就不用处理分片与边界，解析失败也能把原因原样带回界面。

        解析失败一律不落盘——坏文件进了目录，下次启动就会静悄悄地少一个区域。
        """
        filename = str(payload.get("filename") or "")
        content = payload.get("content")
        if not isinstance(content, str):
            self._send_json({"error": "缺少文件内容"}, 400)
            return
        try:
            region = regions_mod.save_upload(filename, content)
        except regions_mod.RegionError as exc:
            self._send_json({"error": str(exc)}, 400)
            return
        self._send_json({"ok": True, "region": region, "regions": regions_mod.list_regions()})

    def _handle_region_delete(self, payload: dict[str, Any]) -> None:
        """删除一份人工上传的区域文件（内置区域不删）。"""
        region_id = str(payload.get("id") or "")
        if not region_id:
            self._send_json({"error": "缺少区域 id"}, 400)
            return
        if not regions_mod.delete_region(region_id):
            self._send_json({"error": "区域不存在，或属于内置区域（不可删除）"}, 400)
            return
        self._send_json({"ok": True, "regions": regions_mod.list_regions()})

    def _handle_events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        q = self.state.bus.subscribe()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    event = q.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                data = json.dumps(event, ensure_ascii=False, default=str)
                self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                self.wfile.flush()
        except CLIENT_GONE:
            pass
        finally:
            self.state.bus.unsubscribe(q)

    def _handle_ota_post(self, route: str, payload: dict[str, Any]) -> None:
        if not ota_mod.is_enabled():
            self._send_json({"error": "未找到该接口"}, 404)
            return
        try:
            if route == "/api/ota/config":
                self._send_json(self.state.ota.update_config(payload))
            elif route == "/api/ota/check":
                self._send_json(self.state.ota.check_for_updates(force=True))
            elif route == "/api/ota/prepare":
                if payload.get("async"):
                    self._send_json(self.state.ota.start_prepare_async(), 202)
                else:
                    self._send_json(
                        self.state.ota.download_and_prepare(force_check=bool(payload.get("force_check")))
                    )
            elif route == "/api/ota/apply":
                res = self.state.ota.apply_staged_update(
                    pause_downloads=bool(payload.get("pause_downloads"))
                )
                self._send_json(res, 202)
            elif route == "/api/ota/rollback":
                bid = str(payload.get("backup_id") or "").strip() or None
                res = self.state.ota.rollback_to_backup(
                    backup_id=bid,
                    pause_downloads=bool(payload.get("pause_downloads")),
                )
                self._send_json(res, 202)
            elif route == "/api/ota/ack":
                self._send_json(self.state.ota.acknowledge_last_result())
            else:
                self._send_json({"error": "未找到该接口"}, 404)
        except OtaError as exc:
            if exc.code == "downloads_active":
                self._send_json(
                    {
                        "error": str(exc),
                        "code": exc.code,
                        "active_downloads": self.state.ota.status().get("active_downloads", 0),
                    },
                    409,
                )
            elif exc.code == "ota_busy":
                self._send_json({"error": str(exc), "code": exc.code}, 409)
            elif exc.code == "ota_disabled":
                self._send_json({"error": str(exc), "code": exc.code}, 404)
            elif exc.code in {
                "not_found",
                "rate_limited",
                "network_error",
                "http_error",
                "download_failed",
                "unauthorized",
            }:
                self._send_json({"error": str(exc), "code": exc.code}, 502)
            else:
                self._send_json({"error": str(exc), "code": exc.code}, 400)
        except ValueError as exc:
            self._send_json({"error": str(exc), "code": "invalid_input"}, 400)


def _earthaccess_available() -> bool:
    return earthaccess_available()


def _port_in_use(host: str, port: int) -> bool:
    """目标端口是不是已经有人在监听。

    Windows 上 ``HTTPServer.allow_reuse_address = 1``（SO_REUSEADDR）会让
    **第二个实例照样 bind 成功**——「bind 抛 10048」这条路在 Windows 上走不通
    （run.py 那句「端口已被占用」因此从未触发）。只能靠主动连接来判断：
    连得上 = 有人在监听。

    注意不能反过来把 ``allow_reuse_address`` 关掉：那会让服务重启撞上
    TIME_WAIT 假报占用。探测 + 保留复用，两个问题各自解决。
    """
    target = (host or "").strip()
    if target in ("", "0.0.0.0", "::", "[::]"):
        target = "127.0.0.1"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            return s.connect_ex((target, int(port))) == 0
    except OSError:
        return False


class _QuietHTTPServer(ThreadingHTTPServer):
    """连接被浏览器提前关闭时，http.server 默认会打印整段 traceback。

    这类错误没有排查价值（关页面就会发生），只静默它们；真正的处理异常照常打印。
    """

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], CLIENT_GONE):
            return
        super().handle_error(request, client_address)


def create_server(host: str = "127.0.0.1", port: int = 8730, data_root: str | Path = "./SWOT_data", verbose: bool = False) -> ThreadingHTTPServer:
    if _port_in_use(host, port):
        raise OSError(10048, f"端口 {port} 已被占用（可能已有一个控制台实例在运行）")
    state = AppState(data_root)
    handler = type("BoundHandler", (Handler,), {"state": state})
    httpd = _QuietHTTPServer((host, port), handler)
    httpd.verbose = verbose  # type: ignore[attr-defined]
    httpd.bind_host = host  # type: ignore[attr-defined]
    httpd.state = state  # type: ignore[attr-defined]
    state.ota.set_runtime_context(host=host, port=port, shutdown_cb=httpd.shutdown)
    return httpd


def serve(
    host: str = "127.0.0.1",
    port: int = 8730,
    data_root: str | Path = "./SWOT_data",
    open_browser: bool = True,
    verbose: bool = False,
) -> None:
    httpd = create_server(host, port, data_root, verbose)
    data_dir = Path(data_root).expanduser().resolve()
    lock_path = data_dir / ".server.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_tmp = lock_path.with_suffix(".lock.tmp")
    lock_tmp.write_text(
        json.dumps({"pid": os.getpid(), "host": host, "port": port}, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(lock_tmp, lock_path)

    url = f"http://{host}:{port}/"
    # flush=True：stdout 被重定向时是块缓冲的，不 flush 的话
    # 横幅与自检提示要等到缓冲区攒满才出现（用户看不到「缺依赖」的提醒）。
    print(f"SWOT 控制台已启动：{url}", flush=True)
    print(f"数据目录：{data_dir}", flush=True)
    # 启动自检：缺依赖这类问题别等用户点下载才炸
    for warning in runtime_warnings():
        print(f"⚠ {warning}", flush=True)
    print("按 Ctrl+C 停止。", flush=True)
    httpd.state.ota.start_background_check()  # type: ignore[attr-defined]
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止…")
    finally:
        httpd.state.ota.stop_background_check()  # type: ignore[attr-defined]
        httpd.state.downloads.shutdown()  # type: ignore[attr-defined]
        httpd.shutdown()
        httpd.server_close()
        try:
            if lock_path.is_file():
                lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
                if lock_data.get("pid") == os.getpid():
                    lock_path.unlink(missing_ok=True)
        except (OSError, json.JSONDecodeError):
            lock_path.unlink(missing_ok=True)
