"""AVISO+ HTTP Basic 会话适配器（纯标准库，兼容 download.py 的 requests 风格调用）。"""

from __future__ import annotations

import base64
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterator


class _CaseInsensitiveHeaders:
    """大小写不敏感的响应头包装器，对齐 ``requests.Response.headers``。"""

    def __init__(self, raw_headers: Any) -> None:
        self._raw = raw_headers
        self._map: dict[str, str] = {}
        if raw_headers is not None:
            for k, v in raw_headers.items():
                self._map[str(k).lower()] = str(v)

    def get(self, key: str, default: Any = None) -> Any:
        return self._map.get(str(key).lower(), default)

    def __getitem__(self, key: str) -> str:
        return self._map[str(key).lower()]

    def __contains__(self, key: object) -> bool:
        return str(key).lower() in self._map

    def items(self):
        return self._map.items()


class AvisoResponse:
    """``urllib`` 响应包装：提供 ``status_code`` / ``headers`` / ``iter_content`` 与上下文管理器。"""

    def __init__(self, raw_resp: Any) -> None:
        self._resp = raw_resp
        self.status_code: int = int(getattr(raw_resp, "status", None) or raw_resp.getcode() or 200)
        self.headers = _CaseInsensitiveHeaders(getattr(raw_resp, "headers", None))

    def iter_content(self, chunk_size: int = 256 * 1024) -> Iterator[bytes]:
        if self._resp is None:
            return
        try:
            while True:
                chunk = self._resp.read(chunk_size)
                if not chunk:
                    break
                yield chunk
        finally:
            self.close()

    def close(self) -> None:
        if self._resp is not None:
            try:
                self._resp.close()
            except Exception:  # noqa: BLE001
                pass
            self._resp = None

    def __enter__(self) -> AvisoResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class _NoRaiseHTTPErrorProcessor(urllib.request.HTTPErrorProcessor):
    """让 4xx/5xx 响应像 ``requests`` 一样直接返回给调用方处理，而不是在 open() 时抛异常。"""

    def http_response(self, request: Any, response: Any) -> Any:  # noqa: D401
        return response

    https_response = http_response


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁用自动重定向（用于 ``allow_redirects=False``）。"""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        return None


class _SameDomainAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """仅在同主机或 ``*.aviso.altimetry.fr`` 域内重定向时保留 Authorization 头。"""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        orig_host = (urllib.parse.urlparse(req.full_url).hostname or "").lower()
        next_host = (urllib.parse.urlparse(newurl).hostname or "").lower()
        same_domain = (
            next_host == orig_host
            or next_host == "aviso.altimetry.fr"
            or next_host.endswith(".aviso.altimetry.fr")
        )
        if not same_domain:
            new_req.remove_header("Authorization")
        return new_req


class AvisoSession:
    """带 HTTP Basic 认证的 AVISO+ 会话，兼容 ``_stream_fetch()`` 与 ``_remote_size()``。"""

    def __init__(
        self,
        username: str = "",
        password: str = "",
        user_agent: str = "swot-console/1.0",
    ) -> None:
        self._user_agent = user_agent
        self._auth_header = ""
        if username or password:
            token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
            self._auth_header = f"Basic {token}"
        self._opener = urllib.request.build_opener(
            _SameDomainAuthRedirectHandler(),
            _NoRaiseHTTPErrorProcessor(),
        )
        self._no_redir_opener = urllib.request.build_opener(
            _NoRedirectHandler(),
            _NoRaiseHTTPErrorProcessor(),
        )

    def __repr__(self) -> str:
        return f"AvisoSession(authenticated={bool(self._auth_header)})"

    def _request(
        self,
        method: str,
        url: str,
        timeout: float = 300,
        headers: dict[str, str] | None = None,
        allow_redirects: bool = True,
    ) -> AvisoResponse:
        req_headers: dict[str, str] = {"User-Agent": self._user_agent}
        if self._auth_header:
            req_headers["Authorization"] = self._auth_header
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, headers=req_headers, method=method)
        opener = self._opener if allow_redirects else self._no_redir_opener
        raw = opener.open(req, timeout=timeout)
        return AvisoResponse(raw)

    def get(
        self,
        url: str,
        stream: bool = True,  # noqa: ARG002 - 接口对齐 requests.Session.get
        timeout: float = 300,
        headers: dict[str, str] | None = None,
    ) -> AvisoResponse:
        return self._request("GET", url, timeout=timeout, headers=headers, allow_redirects=True)

    def head(
        self,
        url: str,
        timeout: float = 30,
        allow_redirects: bool = True,
    ) -> AvisoResponse:
        return self._request("HEAD", url, timeout=timeout, allow_redirects=allow_redirects)

    def close(self) -> None:
        pass
