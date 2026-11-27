"""OTA 下载校验、Zip-Slip 防御、备份保留与打包器单元测试（全离线）。"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import scripts.build_ota_release as release_builder
from scripts.build_ota_release import build_release
from swot_tool.ota.config import DEFAULT_GITHUB_REPO
from swot_tool.ota.downloader import compute_sha256, download_and_verify
from swot_tool.ota.installer import (
    apply_payload_dir,
    create_backup,
    list_backups,
    restore_backup,
    safe_extract_zip,
)
from swot_tool.ota.manifest import OtaError, ReleaseInfo


def _make_sample_zip(zip_path: Path, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, content in files.items():
            zf.writestr(arcname, content)


class DownloaderAndZipSecurityTests(unittest.TestCase):
    def test_download_verifies_sha256_and_rejects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good_zip = root / "src_good.zip"
            _make_sample_zip(good_zip, {
                "swot_tool/__init__.py": b'__version__ = "1.1.0"\n',
                "web/index.html": b"<html>ok</html>",
            })
            good_bytes = good_zip.read_bytes()
            good_sha = hashlib.sha256(good_bytes).hexdigest()

            class ZipHandler(BaseHTTPRequestHandler):
                def do_GET(self) -> None:  # noqa: N802
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(good_bytes)))
                    self.end_headers()
                    self.wfile.write(good_bytes)

                def log_message(self, format: str, *args: object) -> None:
                    return

            srv = HTTPServer(("127.0.0.1", 0), ZipHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                progress_events: list[tuple[int, int]] = []
                rel = ReleaseInfo(
                    version="1.1.0",
                    tag_name="v1.1.0",
                    asset_url=f"http://127.0.0.1:{port}/swot-1.1.0.zip",
                    sha256=good_sha,
                    size_bytes=len(good_bytes),
                )
                downloaded = download_and_verify(
                    rel,
                    root / "dl_ok",
                    on_progress=lambda a, b: progress_events.append((a, b)),
                )
                self.assertTrue(downloaded.is_file())
                self.assertEqual(compute_sha256(downloaded), good_sha)
                self.assertTrue(progress_events)

                # SHA-256 不匹配必须失败并清理临时文件
                bad_rel = ReleaseInfo(
                    version="1.1.0",
                    tag_name="v1.1.0",
                    asset_url=f"http://127.0.0.1:{port}/swot-1.1.0.zip",
                    sha256="0" * 64,
                    size_bytes=len(good_bytes),
                )
                dl_bad = root / "dl_bad"
                with self.assertRaises(OtaError) as ctx:
                    download_and_verify(bad_rel, dl_bad)
                self.assertEqual(ctx.exception.code, "sha256_mismatch")
                self.assertEqual(list(dl_bad.glob("*")), [])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_safe_extract_rejects_zip_slip_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Zip-Slip 相对路径逃逸
            evil_rel = root / "evil_rel.zip"
            _make_sample_zip(evil_rel, {
                "swot_tool/__init__.py": b'__version__ = "1.1.0"\n',
                "web/index.html": b"<html></html>",
                "../../evil.txt": b"pwned",
            })
            with self.assertRaises(OtaError) as ctx1:
                safe_extract_zip(evil_rel, root / "stage1")
            self.assertEqual(ctx1.exception.code, "unsafe_zip")
            self.assertFalse((root / "evil.txt").exists())

            # 2. Windows 盘符 / 绝对路径
            evil_abs = root / "evil_abs.zip"
            _make_sample_zip(evil_abs, {
                "C:/evil.txt": b"nope",
            })
            with self.assertRaises(OtaError) as ctx2:
                safe_extract_zip(evil_abs, root / "stage2")
            self.assertEqual(ctx2.exception.code, "unsafe_zip")

            # 3. 符号链接条目
            evil_sym = root / "evil_sym.zip"
            with zipfile.ZipFile(evil_sym, "w") as zf:
                info = zipfile.ZipInfo("swot_tool/link")
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(info, "/etc/passwd")
            with self.assertRaises(OtaError) as ctx3:
                safe_extract_zip(evil_sym, root / "stage3")
            self.assertEqual(ctx3.exception.code, "unsafe_zip")

            # 4. 单层包裹目录合法解压
            wrapped = root / "wrapped.zip"
            _make_sample_zip(wrapped, {
                "SWOT-1.2.0/swot_tool/__init__.py": b'__version__ = "1.2.0"\n',
                "SWOT-1.2.0/web/index.html": b"<html>1.2.0</html>",
            })
            payload_root = safe_extract_zip(wrapped, root / "stage4")
            self.assertEqual(payload_root.name, "SWOT-1.2.0")
            self.assertTrue((payload_root / "swot_tool" / "__init__.py").is_file())


class BackupRestoreAndPackagerTests(unittest.TestCase):
    def _populate_mock_app(self, app_root: Path, version: str = "1.0.0") -> None:
        (app_root / "swot_tool" / "__pycache__").mkdir(parents=True, exist_ok=True)
        (app_root / "swot_tool" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
        (app_root / "swot_tool" / "old_only.py").write_text("# removed later\n", encoding="utf-8")
        (app_root / "swot_tool" / "__pycache__" / "x.pyc").write_bytes(b"pyc")
        (app_root / "web").mkdir(parents=True, exist_ok=True)
        (app_root / "web" / "index.html").write_text(f"<h1>{version}</h1>", encoding="utf-8")
        (app_root / "scripts").mkdir(parents=True, exist_ok=True)
        (app_root / "scripts" / "tool.py").write_text("print(1)\n", encoding="utf-8")
        (app_root / "regions" / "uploads").mkdir(parents=True, exist_ok=True)
        (app_root / "regions" / "builtin.kml").write_text("<kml>builtin</kml>", encoding="utf-8")
        (app_root / "regions" / "uploads" / "user_poly.kml").write_text("<kml>user</kml>", encoding="utf-8")
        (app_root / "run.py").write_text("# run 1.0\n", encoding="utf-8")
        (app_root / "test_environment.py").write_text("# env check\n", encoding="utf-8")
        (app_root / "SWOT_data").mkdir(parents=True, exist_ok=True)
        (app_root / "SWOT_data" / "downloads.json").write_text('{"keep": true}', encoding="utf-8")
        (app_root / ".git").mkdir(parents=True, exist_ok=True)
        (app_root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (app_root / ".venv314").mkdir(parents=True, exist_ok=True)
        (app_root / ".venv314" / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")

    def test_backup_pruning_apply_and_restore_preserve_user_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "app"
            backups_root = app_root / "SWOT_data" / ".ota" / "backups"
            self._populate_mock_app(app_root, version="1.0.0")

            # 创建 5 个备份，只应保留最近 3 个
            for i in range(5):
                create_backup(
                    app_root,
                    backups_root,
                    current_version=f"1.0.{i}",
                    target_version=f"1.1.{i}",
                    keep=3,
                )
            backups = list_backups(backups_root)
            self.assertEqual(len(backups), 3)
            # 确认备份未包含用户 SWOT_data / .git / .venv* / regions/uploads / __pycache__
            latest_payload = Path(backups[0]["path"]) / "payload"
            self.assertFalse((latest_payload / "SWOT_data").exists())
            self.assertFalse((latest_payload / ".git").exists())
            self.assertFalse((latest_payload / ".venv314").exists())
            self.assertFalse((latest_payload / "regions" / "uploads").exists())
            self.assertFalse((latest_payload / "swot_tool" / "__pycache__").exists())
            self.assertTrue((latest_payload / "regions" / "builtin.kml").is_file())

            # 准备 1.1.0 载荷并覆盖应用目录（刻意删掉 old_only.py，并测试恶意载荷携带的 uploads 被忽略）
            new_payload = root / "payload_110"
            (new_payload / "swot_tool").mkdir(parents=True, exist_ok=True)
            (new_payload / "swot_tool" / "__init__.py").write_text('__version__ = "1.1.0"\n', encoding="utf-8")
            (new_payload / "web").mkdir(parents=True, exist_ok=True)
            (new_payload / "web" / "index.html").write_text("<h1>1.1.0</h1>", encoding="utf-8")
            (new_payload / "regions" / "uploads").mkdir(parents=True, exist_ok=True)
            (new_payload / "regions" / "uploads" / "user_poly.kml").write_text("<kml>OVERWRITTEN</kml>", encoding="utf-8")
            (new_payload / "regions" / "builtin.kml").write_text("<kml>builtin-v2</kml>", encoding="utf-8")

            apply_payload_dir(new_payload, app_root)
            self.assertIn("1.1.0", (app_root / "swot_tool" / "__init__.py").read_text(encoding="utf-8"))
            self.assertFalse((app_root / "swot_tool" / "old_only.py").exists())
            self.assertEqual((app_root / "regions" / "builtin.kml").read_text(encoding="utf-8"), "<kml>builtin-v2</kml>")
            # 用户数据完好无损
            self.assertEqual((app_root / "regions" / "uploads" / "user_poly.kml").read_text(encoding="utf-8"), "<kml>user</kml>")
            self.assertEqual((app_root / "SWOT_data" / "downloads.json").read_text(encoding="utf-8"), '{"keep": true}')
            self.assertTrue((app_root / ".git" / "HEAD").is_file())
            self.assertTrue((app_root / ".venv314" / "pyvenv.cfg").is_file())

            # 回滚到备份
            restored_ver = restore_backup(backups[0]["path"], app_root)
            self.assertEqual(restored_ver, "1.0.4")
            self.assertIn("1.0.0", (app_root / "swot_tool" / "__init__.py").read_text(encoding="utf-8"))
            self.assertTrue((app_root / "swot_tool" / "old_only.py").is_file())
            self.assertEqual((app_root / "regions" / "uploads" / "user_poly.kml").read_text(encoding="utf-8"), "<kml>user</kml>")

    def test_build_ota_release_excludes_sensitive_and_user_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "repo"
            out_dir = root / "out"
            self._populate_mock_app(app_root, version="1.2.3")

            summary = build_release(
                project_root=app_root,
                output_dir=out_dir,
                repo="alice/swot-console",
                min_python="3.11",
                notes="发布 1.2.3",
            )
            zip_path = Path(str(summary["zip_path"]))
            sha_path = Path(str(summary["sha256_path"]))
            manifest_path = Path(str(summary["manifest_path"]))

            self.assertTrue(zip_path.is_file())
            self.assertTrue(sha_path.is_file())
            self.assertTrue(manifest_path.is_file())

            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["version"], "1.2.3")
            self.assertEqual(manifest["tag_name"], "v1.2.3")
            self.assertEqual(
                manifest["asset_url"],
                "https://github.com/alice/swot-console/releases/download/v1.2.3/swot-console-1.2.3.zip",
            )
            self.assertEqual(manifest["sha256"], compute_sha256(zip_path))

            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
            self.assertIn("swot_tool/__init__.py", names)
            self.assertIn("web/index.html", names)
            self.assertIn("regions/builtin.kml", names)
            self.assertIn("test_environment.py", names)
            self.assertFalse(any(n.startswith(("SWOT_data/", ".git/", ".venv", "dist/")) for n in names))
            self.assertFalse(any("uploads/" in n or "__pycache__/" in n for n in names))

    def test_build_ota_release_defaults_min_python_and_default_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "repo"
            self._populate_mock_app(app_root, version="1.0.0")

            summary = build_release(project_root=app_root, output_dir=root / "out_default")
            manifest = json.loads(Path(str(summary["manifest_path"])).read_text(encoding="utf-8"))
            self.assertEqual(manifest["min_python"], "3.12")
            self.assertEqual(
                manifest["asset_url"],
                f"https://github.com/{DEFAULT_GITHUB_REPO}/releases/download/v1.0.0/swot-console-1.0.0.zip",
            )

            with mock.patch.object(release_builder, "DEFAULT_GITHUB_REPO", ""):
                with self.assertRaises(ValueError):
                    build_release(project_root=app_root, output_dir=root / "out_missing")

    def test_apply_payload_dir_atomic_rollback_on_replace_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "app"
            self._populate_mock_app(app_root, version="1.0.0")

            new_payload = root / "payload_110"
            (new_payload / "swot_tool").mkdir(parents=True, exist_ok=True)
            (new_payload / "swot_tool" / "__init__.py").write_text('__version__ = "1.1.0"\n', encoding="utf-8")
            (new_payload / "web").mkdir(parents=True, exist_ok=True)
            (new_payload / "web" / "index.html").write_text("<h1>1.1.0</h1>", encoding="utf-8")
            (new_payload / "scripts").mkdir(parents=True, exist_ok=True)
            (new_payload / "scripts" / "tool.py").write_text("print(2)\n", encoding="utf-8")

            real_replace = os.replace

            def failing_replace(src: object, dst: object) -> None:
                if Path(str(dst)).name == ".web.ota_old":
                    raise OSError("simulated disk lock on web")
                real_replace(src, dst)

            with mock.patch("swot_tool.ota.installer.os.replace", side_effect=failing_replace):
                with self.assertRaises(OSError):
                    apply_payload_dir(new_payload, app_root)

            # swot_tool 已交换但在异常时必须自动还原回 1.0.0，且不留临时目录
            self.assertIn("1.0.0", (app_root / "swot_tool" / "__init__.py").read_text(encoding="utf-8"))
            self.assertTrue((app_root / "swot_tool" / "old_only.py").is_file())
            self.assertEqual((app_root / "web" / "index.html").read_text(encoding="utf-8"), "<h1>1.0.0</h1>")
            leftovers = [p.name for p in app_root.iterdir() if ".ota_new" in p.name or ".ota_old" in p.name]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
