"""OTA 服务端 API (/api/ota/*) 与 CLI `update` 子命令集成测试（全离线）。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from swot_tool import cli
from swot_tool.ota.installer import create_backup
from swot_tool.server import create_server

ROOT = Path(__file__).resolve().parents[1]


def _make_ota_zip(zip_path: Path, version: str) -> tuple[bytes, str]:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("swot_tool/__init__.py", f'__version__ = "{version}"\n')
        zf.writestr("web/index.html", f"<h1>v{version}</h1>\n")
        zf.writestr("scripts/ota_apply_helper.py", "# helper\n")
        zf.writestr("regions/sample.kml", "<kml>ok</kml>\n")
    raw = zip_path.read_bytes()
    return raw, hashlib.sha256(raw).hexdigest()


def _http_req(url: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            return exc.code, json.loads(raw)
        finally:
            exc.close()


class _FakeBusyDownloads:
    def __init__(self, queued: int = 1, running: int = 1) -> None:
        self.queued = queued
        self.running = running
        self.paused_calls = 0

    def snapshot(self) -> dict:
        return {"counts": {"queued": self.queued, "running": self.running}}

    def pause_all(self) -> int:
        self.paused_calls += 1
        total = self.queued + self.running
        self.queued = 0
        self.running = 0
        return total


class OtaServerApiTests(unittest.TestCase):
    def test_ota_endpoints_return_404_when_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"SWOT_ENABLE_OTA": "0"}):
            srv = create_server("127.0.0.1", 0, data_root=tmp)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                c1, _ = _http_req(f"http://127.0.0.1:{port}/api/ota/status")
                c2, _ = _http_req(f"http://127.0.0.1:{port}/api/ota/check", method="POST", body={})
                self.assertEqual(c1, 404)
                self.assertEqual(c2, 404)
            finally:
                srv.state.downloads.shutdown()
                srv.shutdown()
                srv.server_close()

    def test_ota_full_http_lifecycle_and_active_download_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ,
            {"SWOT_ENABLE_OTA": "1", "SWOT_OTA_TOKEN": "secret_should_never_leak"},
        ):
            tmp_path = Path(tmp)
            zip_bytes, zip_sha = _make_ota_zip(tmp_path / "swot-1.9.0.zip", "1.9.0")
            manifest = {
                "version": "1.9.0",
                "asset_url": "",
                "sha256": zip_sha,
                "size_bytes": len(zip_bytes),
                "min_python": "3.10",
                "notes": "修复若干问题\n新增 OTA 特性",
            }

            class MockReleaseHandler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:  # noqa: N802
                    if self.path == "/ota-manifest.json":
                        raw = json.dumps(manifest).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                    elif self.path == "/swot-1.9.0.zip":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(zip_bytes)))
                        self.end_headers()
                        self.wfile.write(zip_bytes)
                    else:
                        self.send_response(404)
                        self.end_headers()

                def log_message(self, format: str, *args: object) -> None:
                    return

            rel_srv = HTTPServer(("127.0.0.1", 0), MockReleaseHandler)
            rel_port = rel_srv.server_address[1]
            manifest["asset_url"] = f"http://127.0.0.1:{rel_port}/swot-1.9.0.zip"
            rel_thread = threading.Thread(target=rel_srv.serve_forever, daemon=True)
            rel_thread.start()

            app_data = tmp_path / "data"
            srv = create_server("127.0.0.1", 0, data_root=app_data)
            spawned_jobs: list[dict] = []
            srv.state.ota._spawn_fn = lambda job, _a, _d: spawned_jobs.append(job)  # noqa: SLF001
            srv.state.ota._shutdown_cb = None  # noqa: SLF001 避免测接口时关闭本测试 HTTP 服务
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()

            try:
                base = f"http://127.0.0.1:{port}"
                c, st = _http_req(f"{base}/api/ota/status")
                self.assertEqual(c, 200)
                self.assertTrue(st["enabled"])
                self.assertNotIn("secret_should_never_leak", json.dumps(st))

                # 配置更新源（并确保请求中的伪造 token 字段绝不会被持久化或回显）
                c, cfg_res = _http_req(
                    f"{base}/api/ota/config",
                    method="POST",
                    body={
                        "source_mode": "manifest",
                        "manifest_url": f"http://127.0.0.1:{rel_port}/ota-manifest.json",
                        "token": "evil_token_must_ignore",
                    },
                )
                self.assertEqual(c, 200)
                self.assertTrue(cfg_res["config"]["configured"])
                self.assertNotIn("evil_token_must_ignore", (app_data / ".ota" / "config.json").read_text(encoding="utf-8"))

                # 非法 URL 应返回 400
                c_bad, _ = _http_req(
                    f"{base}/api/ota/config",
                    method="POST",
                    body={"source_mode": "manifest", "manifest_url": "http://example.com/ota.json"},
                )
                self.assertEqual(c_bad, 400)

                # 检查更新
                c, chk = _http_req(f"{base}/api/ota/check", method="POST", body={})
                self.assertEqual(c, 200)
                self.assertTrue(chk["update_available"])
                self.assertEqual(chk["latest_release"]["version"], "1.9.0")

                # 下载校验并暂存
                c, prep = _http_req(f"{base}/api/ota/prepare", method="POST", body={})
                self.assertEqual(c, 200)
                self.assertTrue(prep["ready_to_install"])
                self.assertEqual(prep["staged_version"], "1.9.0")

                # 活跃下载存在且未确认 pause_downloads 时，/apply 必须返回 409 Conflict
                fake_dl = _FakeBusyDownloads(queued=1, running=1)
                srv.state.ota.set_downloads(fake_dl)
                c_busy, busy_body = _http_req(f"{base}/api/ota/apply", method="POST", body={})
                self.assertEqual(c_busy, 409)
                self.assertEqual(busy_body["code"], "downloads_active")
                self.assertEqual(fake_dl.paused_calls, 0)

                # 传入 pause_downloads=True 后应暂停下载并触发安装重启任务
                c_ok, ap_body = _http_req(f"{base}/api/ota/apply", method="POST", body={"pause_downloads": True})
                self.assertEqual(c_ok, 202)
                self.assertEqual(ap_body["status"], "restarting")
                self.assertEqual(fake_dl.paused_calls, 1)
                self.assertEqual(len(spawned_jobs), 1)
                self.assertEqual(spawned_jobs[0]["action"], "apply")
                self.assertEqual(spawned_jobs[0]["target_version"], "1.9.0")

                # 测试回滚接口也能识别先前创建的备份
                c_rb, rb_body = _http_req(
                    f"{base}/api/ota/rollback",
                    method="POST",
                    body={"backup_id": ap_body["backup_id"]},
                )
                self.assertEqual(c_rb, 202)
                self.assertEqual(rb_body["action"], "rollback")
                self.assertEqual(spawned_jobs[1]["action"], "rollback")
            finally:
                srv.state.downloads.shutdown()
                srv.shutdown()
                srv.server_close()
                rel_srv.shutdown()
                rel_srv.server_close()


class OtaCliSubcommandTests(unittest.TestCase):
    def test_cli_update_check_apply_and_rollback_in_isolated_sandbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            app_root = tmp_path / "sandbox_cli_app"
            data_root = app_root / "SWOT_data"
            zip_out = tmp_path / "pkg"
            zip_out.mkdir(parents=True, exist_ok=True)

            # 构建最小可运行的受管目录树供 CLI --apply / --rollback 验证
            (app_root / "swot_tool" / "ota").mkdir(parents=True, exist_ok=True)
            (app_root / "web").mkdir(parents=True, exist_ok=True)
            (app_root / "scripts").mkdir(parents=True, exist_ok=True)
            (app_root / "regions" / "uploads").mkdir(parents=True, exist_ok=True)
            (app_root / "swot_tool" / "__init__.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")
            (app_root / "web" / "index.html").write_text("<h1>1.0.0</h1>\n", encoding="utf-8")
            (app_root / "regions" / "uploads" / "keep.kml").write_text("<kml>user</kml>", encoding="utf-8")

            zip_bytes, zip_sha = _make_ota_zip(zip_out / "swot-1.5.0.zip", "1.5.0")

            # 创建一条已存在的备份验证 --list-backups 与 CLI check/rollback
            create_backup(app_root, data_root / ".ota" / "backups", current_version="0.9.0", target_version="1.0.0")

            class RelHandler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:  # noqa: N802
                    if self.path == "/ota-manifest.json":
                        raw = json.dumps({
                            "version": "1.5.0",
                            "asset_url": f"http://127.0.0.1:{self.server.server_address[1]}/swot-1.5.0.zip",
                            "sha256": zip_sha,
                            "size_bytes": len(zip_bytes),
                            "notes": "CLI 集成测试更新",
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                    elif self.path == "/swot-1.5.0.zip":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(zip_bytes)))
                        self.end_headers()
                        self.wfile.write(zip_bytes)
                    else:
                        self.send_response(404)
                        self.end_headers()

                def log_message(self, format: str, *args: object) -> None:
                    return

            srv = HTTPServer(("127.0.0.1", 0), RelHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                with mock.patch.dict(os.environ, {"SWOT_ENABLE_OTA": "0"}):
                    err_buf = io.StringIO()
                    with redirect_stderr(err_buf):
                        rc_off = cli.main(["update", "--check", "-o", str(data_root)])
                    self.assertEqual(rc_off, 1)

                with mock.patch.dict(os.environ, {"SWOT_ENABLE_OTA": "1"}):
                    out_list = io.StringIO()
                    with redirect_stdout(out_list):
                        rc_list = cli.main(["update", "--list-backups", "--json", "-o", str(data_root)])
                    self.assertEqual(rc_list, 0)
                    listed = json.loads(out_list.getvalue())
                    self.assertEqual(len(listed), 1)
                    self.assertEqual(listed[0]["version"], "0.9.0")

                    out_chk = io.StringIO()
                    with redirect_stdout(out_chk):
                        rc_chk = cli.main([
                            "update",
                            "--check",
                            "--url",
                            f"http://127.0.0.1:{port}/ota-manifest.json",
                            "-o",
                            str(data_root),
                            "--json",
                        ])
                    self.assertEqual(rc_chk, 0)
                    chk_data = json.loads(out_chk.getvalue())
                    self.assertTrue(chk_data["update_available"])

                    # 将 cli._APP_ROOT 指向隔离沙盒，实测真实的 --apply --yes 与 --rollback --yes
                    with mock.patch.object(cli, "_APP_ROOT", app_root):
                        out_apply = io.StringIO()
                        with redirect_stdout(out_apply):
                            rc_apply = cli.main([
                                "update",
                                "--apply",
                                "--yes",
                                "--url",
                                f"http://127.0.0.1:{port}/ota-manifest.json",
                                "-o",
                                str(data_root),
                            ])
                        self.assertEqual(rc_apply, 0)
                        self.assertIn("已完成升级", out_apply.getvalue())
                        self.assertIn("1.5.0", (app_root / "swot_tool" / "__init__.py").read_text(encoding="utf-8"))
                        self.assertEqual(
                            (app_root / "regions" / "uploads" / "keep.kml").read_text(encoding="utf-8"),
                            "<kml>user</kml>",
                        )

                        out_rb = io.StringIO()
                        with redirect_stdout(out_rb):
                            rc_rb = cli.main(["update", "--rollback", "--yes", "-o", str(data_root)])
                        self.assertEqual(rc_rb, 0)
                        self.assertIn("1.0.0", (app_root / "swot_tool" / "__init__.py").read_text(encoding="utf-8"))
                        self.assertEqual(
                            (app_root / "regions" / "uploads" / "keep.kml").read_text(encoding="utf-8"),
                            "<kml>user</kml>",
                        )
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
