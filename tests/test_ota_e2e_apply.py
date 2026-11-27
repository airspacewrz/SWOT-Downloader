"""OTA 真实多进程端到端测试（离线本地回环 HTTP 源 + 独立辅助进程升级、崩溃自动回滚、手动回滚）。"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import scripts.ota_apply_helper as ota_helper
from swot_tool.ota.installer import create_backup
from swot_tool.server import create_server

ROOT = Path(__file__).resolve().parents[1]

# 注入临时沙盒的轻量级 SWOT HTTP 服务入口：直接复用真实 OtaManager 与真实 ota_apply_helper.py
_SANDBOX_SERVER_PY = '''"""沙盒 SWOT 控制台服务（供多进程 OTA 端到端测试）。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from swot_tool import __version__
from swot_tool.ota.manager import OtaManager


def run_sandbox(host: str, port: int, data_root: Path) -> None:
    app_root = Path(__file__).resolve().parents[1]
    pid_file = data_root / "server.pid"
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()), encoding="utf-8")

    ota = OtaManager(data_root, app_root=app_root)

    class SandboxHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            route = urllib.parse.urlsplit(self.path).path
            if route == "/api/ota/status":
                self._send(200, ota.status())
                return
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            route = urllib.parse.urlsplit(self.path).path
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            try:
                if route == "/api/ota/config":
                    self._send(200, ota.update_config(body))
                elif route == "/api/ota/check":
                    self._send(200, ota.check_for_updates(force=True))
                elif route == "/api/ota/prepare":
                    self._send(200, ota.download_and_prepare(force_check=bool(body.get("force_check"))))
                elif route == "/api/ota/apply":
                    self._send(202, ota.apply_staged_update(pause_downloads=bool(body.get("pause_downloads"))))
                elif route == "/api/ota/rollback":
                    self._send(202, ota.rollback_to_backup(backup_id=body.get("backup_id")))
                elif route == "/_test/stop":
                    self._send(200, {"stopping": True})
                    threading.Timer(0.1, httpd.shutdown).start()
                else:
                    self._send(404, {"error": "not found"})
            except Exception as exc:
                self._send(400, {"error": str(exc), "code": getattr(exc, "code", "err")})

        def _send(self, code: int, obj: object) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: object) -> None:
            return

    httpd = ThreadingHTTPServer((host, port), SandboxHandler)
    ota.set_runtime_context(host=host, port=port, shutdown_cb=httpd.shutdown)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, required=True)
    s.add_argument("--output", required=True)
    s.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if args.cmd != "serve":
        return 1
    run_sandbox(args.host, args.port, Path(args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

_SANDBOX_CRASH_MAIN_PY = '''"""模拟启动即崩溃的坏版本 1.2.0。"""
import sys
sys.stderr.write("simulated crash on v1.2.0 boot\\n")
raise SystemExit(42)
'''

_SANDBOX_GOOD_MAIN_PY = '''from swot_tool.server import main
raise SystemExit(main())
'''


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(url: str, method: str = "GET", body: dict | None = None, timeout: float = 10.0) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            return exc.code, json.loads(raw) if raw.strip().startswith("{") else {"raw": raw}
        finally:
            exc.close()


def _wait_for_version(
    base_url: str,
    expected_version: str,
    timeout: float = 20.0,
    *,
    require_result_action: str | None = None,
) -> dict:
    deadline = time.monotonic() + timeout
    last_err = ""
    while time.monotonic() < deadline:
        try:
            code, data = _http_json(f"{base_url}/api/ota/status", timeout=1.5)
            if code == 200 and data.get("version") == expected_version:
                if require_result_action is None:
                    return data
                res = data.get("last_result")
                if isinstance(res, dict) and res.get("action") == require_result_action:
                    return data
                last_err = f"version ok, waiting last_result={require_result_action}, got={res}"
            else:
                last_err = f"code={code} version={data.get('version')}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.25)
    raise AssertionError(f"等待服务恢复为 v{expected_version} 超时（最后状态: {last_err}）")


def _build_sandbox_zip(out_zip: Path, *, version: str, crash_on_boot: bool = False) -> str:
    ota_src = ROOT / "swot_tool" / "ota"
    helper_src = ROOT / "scripts" / "ota_apply_helper.py"
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("swot_tool/__init__.py", f'__version__ = "{version}"\n')
        zf.writestr(
            "swot_tool/__main__.py",
            _SANDBOX_CRASH_MAIN_PY if crash_on_boot else _SANDBOX_GOOD_MAIN_PY,
        )
        zf.writestr("swot_tool/server.py", _SANDBOX_SERVER_PY)
        for py_file in ota_src.glob("*.py"):
            zf.write(py_file, arcname=f"swot_tool/ota/{py_file.name}")
        zf.write(helper_src, arcname="scripts/ota_apply_helper.py")
        zf.writestr("web/index.html", f"<h1>SWOT v{version}</h1>\n")
        zf.writestr("regions/builtin.kml", f"<kml>{version}</kml>\n")
    return hashlib.sha256(out_zip.read_bytes()).hexdigest()


class OtaMultiProcessE2ETests(unittest.TestCase):
    def test_full_upgrade_crash_auto_rollback_and_manual_rollback(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            app_root = tmp_path / "sandbox_app"
            data_root = app_root / "SWOT_data"
            dist_root = tmp_path / "release_host"
            dist_root.mkdir(parents=True, exist_ok=True)

            # 1. 初始化沙盒 v1.0.0 工作区 + 受保护的用户数据
            (app_root / "swot_tool" / "ota").mkdir(parents=True, exist_ok=True)
            (app_root / "scripts").mkdir(parents=True, exist_ok=True)
            (app_root / "web").mkdir(parents=True, exist_ok=True)
            (app_root / "regions" / "uploads").mkdir(parents=True, exist_ok=True)
            (data_root / "nested").mkdir(parents=True, exist_ok=True)

            (app_root / "swot_tool" / "__init__.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")
            (app_root / "swot_tool" / "__main__.py").write_text(_SANDBOX_GOOD_MAIN_PY, encoding="utf-8")
            (app_root / "swot_tool" / "server.py").write_text(_SANDBOX_SERVER_PY, encoding="utf-8")
            for py_file in (ROOT / "swot_tool" / "ota").glob("*.py"):
                shutil.copy2(py_file, app_root / "swot_tool" / "ota" / py_file.name)
            shutil.copy2(ROOT / "scripts" / "ota_apply_helper.py", app_root / "scripts" / "ota_apply_helper.py")
            (app_root / "web" / "index.html").write_text("<h1>SWOT v1.0.0</h1>\n", encoding="utf-8")
            (app_root / "regions" / "builtin.kml").write_text("<kml>1.0.0</kml>\n", encoding="utf-8")

            sentinel_db = data_root / "nested" / "user_downloads.json"
            sentinel_db.write_text('{"important": 42}', encoding="utf-8")
            sentinel_kml = app_root / "regions" / "uploads" / "custom_aois.kml"
            sentinel_kml.write_text("<kml>USER_DATA</kml>", encoding="utf-8")

            # 2. 预先构建 v1.1.0（正常）和 v1.2.0（启动即崩溃）更新包，由本地 HTTP 源托管
            zip_110 = dist_root / "swot-1.1.0.zip"
            sha_110 = _build_sandbox_zip(zip_110, version="1.1.0", crash_on_boot=False)
            zip_120 = dist_root / "swot-1.2.0.zip"
            sha_120 = _build_sandbox_zip(zip_120, version="1.2.0", crash_on_boot=True)

            active_manifest: dict[str, object] = {}

            class ReleaseServer(BaseHTTPRequestHandler):
                def do_GET(self) -> None:  # noqa: N802
                    if self.path == "/ota-manifest.json":
                        raw = json.dumps(active_manifest).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                    elif self.path == "/swot-1.1.0.zip":
                        raw = zip_110.read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                    elif self.path == "/swot-1.2.0.zip":
                        raw = zip_120.read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                    else:
                        self.send_response(404)
                        self.end_headers()

                def log_message(self, format: str, *args: object) -> None:
                    return

            rel_srv = HTTPServer(("127.0.0.1", 0), ReleaseServer)
            rel_port = rel_srv.server_address[1]
            rel_thread = threading.Thread(target=rel_srv.serve_forever, daemon=True)
            rel_thread.start()

            app_port = _free_tcp_port()
            base_url = f"http://127.0.0.1:{app_port}"
            env = {**os.environ, "SWOT_ENABLE_OTA": "1", "PYTHONPATH": str(app_root)}

            initial_proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "swot_tool",
                    "serve",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(app_port),
                    "--output",
                    str(data_root),
                    "--no-browser",
                ],
                cwd=str(app_root),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            try:
                st0 = _wait_for_version(base_url, "1.0.0", timeout=15.0)
                self.assertEqual(st0["version"], "1.0.0")

                # === 场景 A：正常升级 1.0.0 -> 1.1.0 ===
                active_manifest.clear()
                active_manifest.update({
                    "version": "1.1.0",
                    "asset_url": f"http://127.0.0.1:{rel_port}/swot-1.1.0.zip",
                    "sha256": sha_110,
                    "size_bytes": zip_110.stat().st_size,
                    "notes": "E2E 正常升级",
                })
                code, _ = _http_json(
                    f"{base_url}/api/ota/config",
                    method="POST",
                    body={
                        "source_mode": "manifest",
                        "manifest_url": f"http://127.0.0.1:{rel_port}/ota-manifest.json",
                        "auto_check": False,
                    },
                )
                self.assertEqual(code, 200)

                code, chk = _http_json(f"{base_url}/api/ota/check", method="POST", body={})
                self.assertEqual(code, 200)
                self.assertTrue(chk["update_available"])

                code, prep = _http_json(f"{base_url}/api/ota/prepare", method="POST", body={})
                self.assertEqual(code, 200)
                self.assertTrue(prep["ready_to_install"])
                self.assertEqual(prep["staged_version"], "1.1.0")

                code, ap = _http_json(f"{base_url}/api/ota/apply", method="POST", body={})
                self.assertEqual(code, 202)
                self.assertEqual(ap["target_version"], "1.1.0")
                backup_100_id = ap["backup_id"]

                st1 = _wait_for_version(base_url, "1.1.0", timeout=25.0, require_result_action="apply")
                self.assertEqual(st1["version"], "1.1.0")
                self.assertTrue(st1["last_result"]["ok"])
                self.assertFalse(st1["last_result"]["rolled_back"])
                self.assertEqual(sentinel_db.read_text(encoding="utf-8"), '{"important": 42}')
                self.assertEqual(sentinel_kml.read_text(encoding="utf-8"), "<kml>USER_DATA</kml>")

                # === 场景 B：升级坏版本 1.2.0 触发辅助进程健康检查失败与自动回滚至 1.1.0 ===
                active_manifest.clear()
                active_manifest.update({
                    "version": "1.2.0",
                    "asset_url": f"http://127.0.0.1:{rel_port}/swot-1.2.0.zip",
                    "sha256": sha_120,
                    "size_bytes": zip_120.stat().st_size,
                    "notes": "E2E 坏版本测试",
                })
                code, chk2 = _http_json(f"{base_url}/api/ota/check", method="POST", body={})
                self.assertEqual(code, 200)
                self.assertEqual(chk2["latest_release"]["version"], "1.2.0")

                code, prep2 = _http_json(f"{base_url}/api/ota/prepare", method="POST", body={})
                self.assertEqual(code, 200)
                self.assertEqual(prep2["staged_version"], "1.2.0")

                # 等待 v1.1.0 原 PID 退出后新辅助进程拉起坏版本 1.2.0 并回滚到 1.1.0
                pid_110 = int((data_root / "server.pid").read_text(encoding="utf-8"))
                code, ap2 = _http_json(f"{base_url}/api/ota/apply", method="POST", body={})
                self.assertEqual(code, 202)

                # 先等旧 1.1.0 PID 完全离开或 state.json 记录 rolled_back
                deadline = time.monotonic() + 30.0
                while time.monotonic() < deadline:
                    state_file = data_root / ".ota" / "state.json"
                    if state_file.is_file():
                        st_disk = json.loads(state_file.read_text(encoding="utf-8"))
                        if st_disk.get("last_result", {}).get("rolled_back") is True:
                            break
                    time.sleep(0.25)

                st_rb = _wait_for_version(base_url, "1.1.0", timeout=20.0, require_result_action="apply")
                self.assertEqual(st_rb["phase"], "rolled_back")
                self.assertTrue(st_rb["last_result"]["rolled_back"])
                self.assertEqual(st_rb["last_result"]["failed_version"], "1.2.0")
                self.assertNotEqual(int((data_root / "server.pid").read_text(encoding="utf-8")), pid_110)
                self.assertEqual(sentinel_db.read_text(encoding="utf-8"), '{"important": 42}')
                self.assertEqual(sentinel_kml.read_text(encoding="utf-8"), "<kml>USER_DATA</kml>")

                # === 场景 C：手动选择 v1.0.0 备份回滚 ===
                code, rb_manual = _http_json(
                    f"{base_url}/api/ota/rollback",
                    method="POST",
                    body={"backup_id": backup_100_id},
                )
                self.assertEqual(code, 202)
                self.assertEqual(rb_manual["target_version"], "1.0.0")

                st_final = _wait_for_version(base_url, "1.0.0", timeout=25.0, require_result_action="rollback")
                self.assertEqual(st_final["version"], "1.0.0")
                self.assertEqual(sentinel_db.read_text(encoding="utf-8"), '{"important": 42}')
                self.assertEqual(sentinel_kml.read_text(encoding="utf-8"), "<kml>USER_DATA</kml>")
            finally:
                # 优雅停掉最终仍在运行的沙盒服务进程，防止遗留后台进程
                try:
                    _http_json(f"{base_url}/_test/stop", method="POST", body={}, timeout=2.0)
                except Exception:
                    pass
                time.sleep(0.4)
                if initial_proc.poll() is None:
                    initial_proc.terminate()
                pid_file = data_root / "server.pid"
                if pid_file.is_file():
                    try:
                        live_pid = int(pid_file.read_text(encoding="utf-8").strip())
                        if sys.platform == "win32":
                            subprocess.run(
                                ["taskkill", "/PID", str(live_pid), "/F"],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                check=False,
                            )
                        else:
                            os.kill(live_pid, 15)
                    except Exception:
                        pass
                rel_srv.shutdown()
                rel_srv.server_close()


class OtaHelperEdgeAndServerTests(unittest.TestCase):
    def test_run_job_auto_rollbacks_when_apply_payload_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "app"
            data_root = root / "data"
            payload_dir = root / "payload_new"
            (app_root / "swot_tool").mkdir(parents=True, exist_ok=True)
            (app_root / "web").mkdir(parents=True, exist_ok=True)
            (app_root / "swot_tool" / "__init__.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")
            (app_root / "web" / "index.html").write_text("<h1>1.0.0</h1>\n", encoding="utf-8")

            backup = create_backup(
                app_root,
                data_root / ".ota" / "backups",
                current_version="1.0.0",
                target_version="1.1.0",
            )
            (payload_dir / "swot_tool").mkdir(parents=True, exist_ok=True)
            (payload_dir / "web").mkdir(parents=True, exist_ok=True)
            (payload_dir / "swot_tool" / "__init__.py").write_text('__version__ = "1.1.0"\n', encoding="utf-8")
            (payload_dir / "web" / "index.html").write_text("<h1>1.1.0</h1>\n", encoding="utf-8")

            real_apply = ota_helper._apply_payload
            calls = {"n": 0}

            def apply_side_effect(src: Path, dst: Path) -> None:
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("simulated permission error mid-apply")
                real_apply(src, dst)

            class _DummyProc:
                pid = 999999

            job = {
                "action": "apply",
                "old_pid": 0,
                "app_root": str(app_root),
                "data_root": str(data_root),
                "payload_dir": str(payload_dir),
                "backup_dir": backup["path"],
                "target_version": "1.1.0",
                "previous_version": "1.0.0",
                "python_exe": sys.executable,
                "server_cmd": [sys.executable, "-m", "swot_tool"],
                "host": "127.0.0.1",
                "port": _free_tcp_port(),
                "health_timeout_seconds": 1.0,
                "wait_exit_seconds": 0.05,
            }
            with mock.patch.object(ota_helper, "_wait_old_server_down", return_value=(False, False)), mock.patch.object(
                ota_helper, "_apply_payload", side_effect=apply_side_effect
            ), mock.patch.object(ota_helper, "_spawn_server", return_value=_DummyProc()), mock.patch.object(
                ota_helper, "_probe_health", return_value=(True, "ok")
            ):
                rc = ota_helper.run_job(job)

            self.assertEqual(rc, 1)
            self.assertEqual(calls["n"], 2)
            self.assertIn("1.0.0", (app_root / "swot_tool" / "__init__.py").read_text(encoding="utf-8"))
            state = json.loads((data_root / ".ota" / "state.json").read_text(encoding="utf-8"))
            res = state["last_result"]
            self.assertFalse(res["ok"])
            self.assertTrue(res["rolled_back"])
            self.assertTrue(res["rollback_ok"])
            self.assertFalse(res["acknowledged"])
            self.assertEqual(res["failed_version"], "1.1.0")

    def test_run_job_aborts_if_port_still_listening(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            occupied = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            occupied.bind(("127.0.0.1", 0))
            occupied.listen(8)
            port = int(occupied.getsockname()[1])
            stop_evt = threading.Event()

            def _accept_loop() -> None:
                occupied.settimeout(0.1)
                while not stop_evt.is_set():
                    try:
                        conn, _ = occupied.accept()
                        conn.close()
                    except TimeoutError:
                        continue
                    except OSError:
                        break

            acc_thread = threading.Thread(target=_accept_loop, daemon=True)
            acc_thread.start()
            try:
                root = Path(tmp)
                app_root = root / "app"
                data_root = root / "data"
                payload_dir = root / "payload"
                (app_root / "swot_tool").mkdir(parents=True, exist_ok=True)
                (app_root / "web").mkdir(parents=True, exist_ok=True)
                (app_root / "swot_tool" / "__init__.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")
                (app_root / "web" / "index.html").write_text("<h1>1.0.0</h1>\n", encoding="utf-8")
                (payload_dir / "swot_tool").mkdir(parents=True, exist_ok=True)
                (payload_dir / "web").mkdir(parents=True, exist_ok=True)
                (payload_dir / "swot_tool" / "__init__.py").write_text('__version__ = "1.1.0"\n', encoding="utf-8")
                (payload_dir / "web" / "index.html").write_text("<h1>1.1.0</h1>\n", encoding="utf-8")

                job = {
                    "action": "apply",
                    "old_pid": 0,
                    "app_root": str(app_root),
                    "data_root": str(data_root),
                    "payload_dir": str(payload_dir),
                    "backup_dir": str(root / "backup"),
                    "target_version": "1.1.0",
                    "previous_version": "1.0.0",
                    "python_exe": sys.executable,
                    "server_cmd": [sys.executable, "-m", "swot_tool"],
                    "host": "127.0.0.1",
                    "port": port,
                    "health_timeout_seconds": 1.0,
                    "wait_exit_seconds": 0.15,
                }
                rc = ota_helper.run_job(job)
                self.assertEqual(rc, 3)
                self.assertIn("1.0.0", (app_root / "swot_tool" / "__init__.py").read_text(encoding="utf-8"))
                state = json.loads((data_root / ".ota" / "state.json").read_text(encoding="utf-8"))
                self.assertFalse(state["last_result"]["ok"])
                self.assertFalse(state["last_result"]["rolled_back"])
            finally:
                stop_evt.set()
                occupied.close()
                acc_thread.join(timeout=2.0)

    def test_server_ota_ack_and_sse_ota_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"SWOT_ENABLE_OTA": "1"}):
            data_root = Path(tmp)
            ota_dir = data_root / ".ota"
            ota_dir.mkdir(parents=True, exist_ok=True)
            (ota_dir / "state.json").write_text(
                json.dumps({
                    "last_result": {
                        "ok": False,
                        "action": "apply",
                        "version": "1.0.0",
                        "failed_version": "1.1.0",
                        "rolled_back": True,
                        "rollback_ok": True,
                        "acknowledged": False,
                        "error": "模拟回滚提示",
                    }
                }),
                encoding="utf-8",
            )

            srv = create_server("127.0.0.1", 0, data_root=data_root)
            port = srv.server_address[1]
            base_url = f"http://127.0.0.1:{port}"
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()

            sse_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
            try:
                code, st0 = _http_json(f"{base_url}/api/ota/status")
                self.assertEqual(code, 200)
                self.assertEqual(st0["phase"], "rolled_back")
                self.assertFalse(st0["last_result"]["acknowledged"])

                sse_conn.request("GET", "/api/events")
                sse_resp = sse_conn.getresponse()
                self.assertEqual(sse_resp.status, 200)
                # 读取初始 ": connected\n\n"
                first_line = sse_resp.readline().decode("utf-8")
                self.assertTrue(first_line.startswith(": connected"))
                sse_resp.readline()  # 空行

                code_ack, st_ack = _http_json(f"{base_url}/api/ota/ack", method="POST", body={})
                self.assertEqual(code_ack, 200)
                self.assertTrue(st_ack["last_result"]["acknowledged"])
                self.assertEqual(st_ack["phase"], "idle")

                # /api/ota/config 会通过 EventBus 发送 type == "ota" SSE 事件
                code_cfg, _ = _http_json(
                    f"{base_url}/api/ota/config",
                    method="POST",
                    body={"source_mode": "github", "github_repo": "airspacewrz/SWOT-Downloader"},
                )
                self.assertEqual(code_cfg, 200)

                ota_evt = None
                for _ in range(10):
                    line = sse_resp.readline().decode("utf-8").strip()
                    if line.startswith("data:"):
                        payload = json.loads(line[5:].strip())
                        if payload.get("type") == "ota":
                            ota_evt = payload
                            break
                self.assertIsNotNone(ota_evt)
                self.assertEqual(ota_evt["status"]["config"]["github_repo"], "airspacewrz/SWOT-Downloader")
            finally:
                sse_conn.close()
                srv.state.bus.publish({"type": "noop"})
                srv.state.downloads.shutdown()
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
