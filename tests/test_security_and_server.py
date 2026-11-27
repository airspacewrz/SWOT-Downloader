"""HTTP 服务器安全加固与接口边界测试（CSRF / DNS Rebinding / JSON 限额 / 路径遍历 / Antimeridian）。"""

from __future__ import annotations

import http.client
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from swot_tool import auth as auth_mod
from swot_tool.search import SearchQuery, SearchResult
from swot_tool.server import (
    MAX_JSON_BODY_BYTES,
    _existing_disk_root,
    _port_in_use,
    create_server,
)


class ServerSecurityAndRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.srv = create_server("127.0.0.1", 0, data_root=self.root)
        self.port = int(self.srv.server_address[1])
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.srv.state.downloads.shutdown()
        self.srv.shutdown()
        self.srv.server_close()
        self._tmp.cleanup()

    def _raw_request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10.0)
        try:
            hdrs = dict(headers or {})
            conn.putrequest(method, path, skip_host="Host" in hdrs)
            if "Host" not in hdrs:
                conn.putheader("Host", f"127.0.0.1:{self.port}")
            for k, v in hdrs.items():
                conn.putheader(k, v)
            if body is not None and "Content-Length" not in hdrs:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip().startswith("{") else {"raw": raw}
        finally:
            conn.close()

    def test_dns_rebinding_host_rejected_on_get_and_post(self) -> None:
        code_get, _ = self._raw_request("GET", "/api/state", headers={"Host": "evil.com"})
        self.assertEqual(code_get, 403)

        code_post, _ = self._raw_request(
            "POST",
            "/api/search",
            body=b"{}",
            headers={"Host": "evil.com", "Content-Type": "application/json"},
        )
        self.assertEqual(code_post, 403)

    def test_csrf_headers_and_content_type_enforced(self) -> None:
        # 非 application/json -> 415
        code_ct, _ = self._raw_request(
            "POST",
            "/api/queue/clear",
            body=b"{}",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(code_ct, 415)

        # 恶意 Origin -> 403
        code_orig, _ = self._raw_request(
            "POST",
            "/api/queue/clear",
            body=b"{}",
            headers={"Content-Type": "application/json", "Origin": "http://evil.example"},
        )
        self.assertEqual(code_orig, 403)

        # Origin: null -> 403
        code_null, _ = self._raw_request(
            "POST",
            "/api/queue/clear",
            body=b"{}",
            headers={"Content-Type": "application/json", "Origin": "null"},
        )
        self.assertEqual(code_null, 403)

        # Sec-Fetch-Site: cross-site -> 403
        code_sfs, _ = self._raw_request(
            "POST",
            "/api/queue/clear",
            body=b"{}",
            headers={"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(code_sfs, 403)

        # 同源 Origin + Sec-Fetch-Site: same-origin -> 200
        code_ok, data_ok = self._raw_request(
            "POST",
            "/api/queue/clear",
            body=b"{}",
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{self.port}",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        self.assertEqual(code_ok, 200)
        self.assertTrue(data_ok["ok"])

    def test_json_body_validation_and_size_limit(self) -> None:
        # 畸形 JSON -> 400
        code_bad, _ = self._raw_request(
            "POST",
            "/api/queue/clear",
            body=b"{bad",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code_bad, 400)

        # 非对象 JSON -> 400
        code_arr, _ = self._raw_request(
            "POST",
            "/api/queue/clear",
            body=b"[1, 2]",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code_arr, 400)

        # Content-Length 超限 -> 413（在读取流之前直接拒绝）
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        try:
            conn.putrequest("POST", "/api/queue/clear")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(MAX_JSON_BODY_BYTES + 1))
            conn.endheaders()
            resp = conn.getresponse()
            self.assertEqual(resp.status, 413)
        finally:
            conn.close()

    def test_download_rejects_collection_traversal_and_computes_queued_mb(self) -> None:
        sample_g = {"granule_ur": "G1", "title": "SWOT_L2_A.nc", "size_mb": 12.5, "url": "https://example.com/a.nc"}
        for bad_coll in ("../../evil", "a/b", "a\\b", ":bad"):
            code, err = self._raw_request(
                "POST",
                "/api/download",
                body=json.dumps({"collection": bad_coll, "granules": [sample_g]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(code, 400)
            self.assertIn("error", err)

        with mock.patch.object(self.srv.state.downloads, "_spawn"):
            code1, d1 = self._raw_request(
                "POST",
                "/api/download",
                body=json.dumps({"collection": "SWOT_L2_HR_PIXC_D", "granules": [sample_g]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(code1, 200)
            self.assertEqual(d1["count"], 1)
            self.assertEqual(d1["queued_mb"], 12.5)

            # 重复入队同一条 -> 跳过，queued_mb == 0.0
            code2, d2 = self._raw_request(
                "POST",
                "/api/download",
                body=json.dumps({"collection": "SWOT_L2_HR_PIXC_D", "granules": [sample_g]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(code2, 200)
            self.assertEqual(d2["count"], 0)
            self.assertEqual(d2["skipped"], 1)
            self.assertEqual(d2["queued_mb"], 0.0)

    def test_search_preserves_antimeridian_and_validates_inputs(self) -> None:
        fake_res = SearchResult(query=SearchQuery(collection="SWOT_L2_HR_PIXC_D"))
        with mock.patch("swot_tool.search.search", return_value=fake_res) as m_search:
            code, _ = self._raw_request(
                "POST",
                "/api/search",
                body=json.dumps({
                    "collection": "SWOT_L2_HR_PIXC_D",
                    "bbox": [170, 30, -170, 10],
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(code, 200)
            called_q = m_search.call_args[0][0]
            # 经度 170 > -170 必须保留跨日界线顺序；纬度 30, 10 自动归位 [10, 30]
            self.assertEqual(called_q.bbox, [170.0, 10.0, -170.0, 30.0])

        code_bad, _ = self._raw_request(
            "POST",
            "/api/search",
            body=json.dumps({"collection": "SWOT_L2_HR_PIXC_D", "bbox": ["x", 0, 1, 2]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code_bad, 400)

    def test_disk_root_port_probe_and_auth_invalidation(self) -> None:
        non_existent = self.root / "missing" / "nested" / "SWOT_data"
        self.assertEqual(_existing_disk_root(non_existent), self.root.resolve())

        with mock.patch("swot_tool.server.disk_free", return_value=42.7) as m_df:
            code_st, st = self._raw_request("GET", "/api/state")
            self.assertEqual(code_st, 200)
            self.assertEqual(st["disk_free_gb"], 42.7)
            self.assertEqual(m_df.call_args[0][0], _existing_disk_root(self.srv.state.downloads.root))

        # _port_in_use("0.0.0.0", port) 对本机监听端口应返回 True，释放后返回 False
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            probe_port = int(s.getsockname()[1])
            self.assertTrue(_port_in_use("0.0.0.0", probe_port))
        self.assertFalse(_port_in_use("0.0.0.0", probe_port))

        ok_res = auth_mod.AuthResult(ok=True, strategy="password", username="u1", message="ok")
        with mock.patch("swot_tool.auth.login_with_credentials", return_value=ok_res), mock.patch.object(
            self.srv.state.downloads, "invalidate_auth"
        ) as m_inv:
            code_login, body_login = self._raw_request(
                "POST",
                "/api/auth/login",
                body=json.dumps({"username": "u1", "password": "pw", "persist": False}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(code_login, 200)
            self.assertTrue(body_login["auth"]["ok"])
            m_inv.assert_called_once()


if __name__ == "__main__":
    unittest.main()
