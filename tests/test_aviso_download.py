"""Unit tests for swot_tool.aviso.http, swot_tool.aviso.auth, and DownloadManager AVISO backend."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from swot_tool.aviso import auth as aviso_auth
from swot_tool.aviso import http as aviso_http
from swot_tool.download import DownloadManager, STATUS_DONE, STATUS_ERROR


class _MockAvisoHandler(BaseHTTPRequestHandler):
    payload: bytes = b"SWOT-AVISO-NETCDF-DATA-" * 4096  # ~94 KB
    expected_user: str = "ocean@example.com"
    expected_pass: str = "secret123"
    allow_range: bool = True
    delay_sec: float = 0.0
    force_status: int | None = None
    active_lock = threading.Lock()
    active_reqs: int = 0
    peak_reqs: int = 0

    def log_message(self, fmt, *args):  # noqa: A002
        pass

    def _check_auth(self) -> bool:
        hdr = self.headers.get("Authorization") or ""
        if not hdr.startswith("Basic "):
            return False
        raw = base64.b64decode(hdr[6:]).decode("utf-8")
        return raw == f"{self.expected_user}:{self.expected_pass}"

    def _serve(self, head_only: bool) -> None:
        with self.active_lock:
            _MockAvisoHandler.active_reqs += 1
            _MockAvisoHandler.peak_reqs = max(_MockAvisoHandler.peak_reqs, _MockAvisoHandler.active_reqs)
        try:
            if self.delay_sec > 0:
                time.sleep(self.delay_sec)

            if self.force_status is not None:
                self.send_response(self.force_status)
                self.end_headers()
                return

            if not self._check_auth():
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="Ldap Authentification"')
                self.end_headers()
                return

            if self.path.endswith("/forbidden.nc"):
                self.send_response(403)
                self.end_headers()
                return
            if self.path.endswith("/missing.nc"):
                self.send_response(404)
                self.end_headers()
                return

            data = self.payload
            total = len(data)
            rng = self.headers.get("Range")
            if rng and self.allow_range and rng.startswith("bytes="):
                start_str = rng[6:].split("-")[0]
                start = int(start_str or 0)
                if start >= total:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.end_headers()
                    return
                chunk = data[start:]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                if not head_only:
                    self.wfile.write(chunk)
                return

            self.send_response(200)
            self.send_header("Content-Length", str(total))
            self.end_headers()
            if not head_only:
                self.wfile.write(data)
        finally:
            with self.active_lock:
                _MockAvisoHandler.active_reqs -= 1

    def do_HEAD(self) -> None:  # noqa: N802
        self._serve(head_only=True)

    def do_GET(self) -> None:  # noqa: N802
        self._serve(head_only=False)


class TestAvisoDownload(unittest.TestCase):
    def setUp(self) -> None:
        aviso_auth.clear_session_credentials()
        _MockAvisoHandler.allow_range = True
        _MockAvisoHandler.delay_sec = 0.0
        _MockAvisoHandler.force_status = None
        _MockAvisoHandler.active_reqs = 0
        _MockAvisoHandler.peak_reqs = 0
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockAvisoHandler)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        aviso_auth.clear_session_credentials()
        self.srv.shutdown()
        self.srv.server_close()

    def _wait_done(self, dm: DownloadManager, timeout: float = 10.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            snap = dm.snapshot()
            counts = snap["counts"]
            if not counts.get("queued") and not counts.get("running"):
                return snap
            time.sleep(0.05)
        return dm.snapshot()

    def test_auth_verify_and_netrc_preservation(self) -> None:
        probe = f"{self.base}/file.nc"
        ok_res = aviso_auth.verify_credentials("ocean@example.com", "secret123", probe_url=probe)
        self.assertTrue(ok_res.ok)

        bad_res = aviso_auth.verify_credentials("ocean@example.com", "wrong", probe_url=probe)
        self.assertFalse(bad_res.ok)
        self.assertEqual(bad_res.kind, aviso_auth.KIND_CREDENTIAL)

        sub_res = aviso_auth.verify_credentials(
            "ocean@example.com", "secret123", probe_url=f"{self.base}/forbidden.nc"
        )
        self.assertFalse(sub_res.ok)
        self.assertEqual(sub_res.kind, aviso_auth.KIND_SUBSCRIPTION)

        with tempfile.TemporaryDirectory() as tmp_home:
            home = Path(tmp_home)
            (home / ".netrc").write_text(
                "machine urs.earthdata.nasa.gov\n\tlogin nasa_u\n\tpassword nasa_p\n",
                encoding="utf-8",
            )
            with (
                mock.patch("pathlib.Path.home", return_value=home),
                mock.patch.dict(os.environ, {"USERPROFILE": str(home), "HOME": str(home)}),
            ):
                # Failed login must NOT touch netrc or session memory
                fail = aviso_auth.login_with_credentials(
                    "ocean@example.com", "wrong", persist=True, probe_url=probe
                )
                self.assertFalse(fail.ok)
                self.assertIsNone(aviso_auth.session_credentials())
                self.assertNotIn(aviso_auth.NETRC_HOST, (home / ".netrc").read_text(encoding="utf-8"))

                # Successful login with persist=True preserves Earthdata host and adds AVISO host
                good = aviso_auth.login_with_credentials(
                    "ocean@example.com", "secret123", persist=True, probe_url=probe
                )
                self.assertTrue(good.ok)
                txt = (home / ".netrc").read_text(encoding="utf-8")
                self.assertIn("urs.earthdata.nasa.gov", txt)
                self.assertIn(aviso_auth.NETRC_HOST, txt)

    def test_download_full_range_resume_200_fallback_and_416(self) -> None:
        aviso_auth.set_session_credentials("ocean@example.com", "secret123")
        expected_sha = hashlib.sha256(_MockAvisoHandler.payload).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            dm = DownloadManager(tmp)
            try:
                # 1) Full download + manifest SHA-256
                url1 = f"{self.base}/SWOT_L3_LR_SSH_Basic_010_001_20240101T000000_20240101T005100_v3.0.nc"
                dm.enqueue(
                    [{"granule_ur": "u1", "title": "f1.nc", "url": url1, "size_mb": 0.1}],
                    "SWOT_L3_LR_SSH_Basic",
                    backend="aviso",
                )
                snap = self._wait_done(dm)
                t1 = snap["tasks"][0]
                self.assertEqual(t1["status"], STATUS_DONE)
                self.assertTrue(t1["verified"])
                self.assertIn("长度校验", t1["message"])
                dest1 = Path(t1["path"])
                self.assertEqual(dest1.read_bytes(), _MockAvisoHandler.payload)
                self.assertFalse(dest1.with_suffix(".nc.part").exists())

                manifest = json.loads((Path(tmp) / "aviso_manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["files"][dest1.name]["sha256"], expected_sha)

                # 2) Partial .part -> 206 resume
                part2 = Path(tmp) / "SWOT_L3_LR_SSH_Basic" / "SWOT_L3_LR_SSH_Basic_010_002.nc.part"
                part2.parent.mkdir(parents=True, exist_ok=True)
                part2.write_bytes(_MockAvisoHandler.payload[:20000])
                url2 = f"{self.base}/SWOT_L3_LR_SSH_Basic_010_002.nc"
                dm.enqueue(
                    [{"granule_ur": "u2", "title": "f2.nc", "url": url2, "size_mb": 0.1}],
                    "SWOT_L3_LR_SSH_Basic",
                    backend="aviso",
                )
                snap = self._wait_done(dm)
                t2 = [t for t in snap["tasks"] if t["granule_ur"] == "u2"][0]
                self.assertEqual(t2["status"], STATUS_DONE)
                self.assertIn("断点续传", t2["message"])
                self.assertEqual(Path(t2["path"]).read_bytes(), _MockAvisoHandler.payload)

                # 3) Server ignores Range (returns 200) -> clean rewrite
                _MockAvisoHandler.allow_range = False
                part3 = Path(tmp) / "SWOT_L3_LR_SSH_Basic" / "SWOT_L3_LR_SSH_Basic_010_003.nc.part"
                part3.write_bytes(b"CORRUPT-PREFIX")
                url3 = f"{self.base}/SWOT_L3_LR_SSH_Basic_010_003.nc"
                dm.enqueue(
                    [{"granule_ur": "u3", "title": "f3.nc", "url": url3, "size_mb": 0.1}],
                    "SWOT_L3_LR_SSH_Basic",
                    backend="aviso",
                )
                snap = self._wait_done(dm)
                t3 = [t for t in snap["tasks"] if t["granule_ur"] == "u3"][0]
                self.assertEqual(t3["status"], STATUS_DONE)
                self.assertEqual(Path(t3["path"]).read_bytes(), _MockAvisoHandler.payload)

                # 4) 416 when .part already complete
                _MockAvisoHandler.allow_range = True
                part4 = Path(tmp) / "SWOT_L3_LR_SSH_Basic" / "SWOT_L3_LR_SSH_Basic_010_004.nc.part"
                part4.write_bytes(_MockAvisoHandler.payload)
                url4 = f"{self.base}/SWOT_L3_LR_SSH_Basic_010_004.nc"
                dm.enqueue(
                    [{"granule_ur": "u4", "title": "f4.nc", "url": url4, "size_mb": 0.1}],
                    "SWOT_L3_LR_SSH_Basic",
                    backend="aviso",
                )
                snap = self._wait_done(dm)
                t4 = [t for t in snap["tasks"] if t["granule_ur"] == "u4"][0]
                self.assertEqual(t4["status"], STATUS_DONE)
                self.assertEqual(Path(t4["path"]).read_bytes(), _MockAvisoHandler.payload)
            finally:
                dm.shutdown()

    def test_concurrency_capped_at_2_and_http_error_messages(self) -> None:
        aviso_auth.set_session_credentials("ocean@example.com", "secret123")
        _MockAvisoHandler.delay_sec = 0.15

        with tempfile.TemporaryDirectory() as tmp:
            dm = DownloadManager(tmp)
            try:
                granules = [
                    {"granule_ur": f"c{i}", "title": f"c{i}.nc", "url": f"{self.base}/c{i}.nc", "size_mb": 0.1}
                    for i in range(5)
                ]
                dm.enqueue(granules, "SWOT_L3_LR_SSH_Basic", backend="aviso")
                snap = self._wait_done(dm, timeout=15.0)
                self.assertEqual(snap["counts"].get(STATUS_DONE), 5)
                self.assertLessEqual(_MockAvisoHandler.peak_reqs, 2)

                _MockAvisoHandler.delay_sec = 0.0
                dm.enqueue(
                    [{"granule_ur": "sub", "title": "sub.nc", "url": f"{self.base}/forbidden.nc", "size_mb": 0.1}],
                    "SWOT_L3_LR_SSH_Basic",
                    backend="aviso",
                )
                snap = self._wait_done(dm)
                tsub = [t for t in snap["tasks"] if t["granule_ur"] == "sub"][0]
                self.assertEqual(tsub["status"], STATUS_ERROR)
                self.assertIn("未订阅", tsub["message"])
            finally:
                dm.shutdown()

    def test_restore_state_preserves_legacy_and_aviso_backends(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "queue-state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "saved_at": time.time(),
                        "tasks": [
                            {
                                "id": "t0001",
                                "granule_ur": "legacy_g",
                                "title": "legacy.nc",
                                "collection": "SWOT_L2_HR_PIXC_D",
                                "status": "paused",
                                "url": "https://example.com/legacy.nc",
                            },
                            {
                                "id": "t0002",
                                "granule_ur": "aviso_g",
                                "title": "aviso.nc",
                                "collection": "SWOT_L3_LR_SSH_Basic",
                                "status": "paused",
                                "backend": "aviso",
                                "url": "https://example.com/aviso.nc",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            dm = DownloadManager(tmp)
            try:
                t1 = dm.get_task("t0001")
                t2 = dm.get_task("t0002")
                self.assertIsNotNone(t1)
                self.assertIsNotNone(t2)
                assert t1 is not None and t2 is not None
                self.assertEqual(t1.backend, "earthaccess")
                self.assertEqual(t2.backend, "aviso")
            finally:
                dm.shutdown()

    def test_redirect_strips_authorization_cross_domain(self) -> None:
        sess = aviso_http.AvisoSession("user", "pass")
        self.assertNotIn("pass", repr(sess))
        handler = aviso_http._SameDomainAuthRedirectHandler()
        import urllib.request

        orig = urllib.request.Request(
            "https://tds-odatis.aviso.altimetry.fr/a.nc",
            headers={"Authorization": "Basic dXNlcjpwYXNz"},
        )
        same = handler.redirect_request(orig, None, 302, "Found", {}, "https://aviso.altimetry.fr/b.nc")
        self.assertIsNotNone(same)
        assert same is not None
        self.assertTrue(same.has_header("Authorization"))

        external = handler.redirect_request(orig, None, 302, "Found", {}, "https://evil.example.org/c.nc")
        self.assertIsNotNone(external)
        assert external is not None
        self.assertFalse(external.has_header("Authorization"))


if __name__ == "__main__":
    unittest.main()
