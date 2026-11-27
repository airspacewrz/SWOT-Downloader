"""核心模块单元测试：PO.DAAC 检索、Earthdata 认证/netrc、下载管理器、CLI、区域解析与 AVISO+ 收尾。"""

from __future__ import annotations

import hashlib
import io
import json
import netrc
import os
import sys
import tempfile
import threading
import types
import unittest
import zipfile
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from swot_tool import auth as auth_mod
from swot_tool import cli
from swot_tool import download as download_mod
from swot_tool import regions as regions_mod
from swot_tool import search as search_mod
from swot_tool.aviso import auth as aviso_auth
from swot_tool.aviso import tds as aviso_tds


class SearchCoreTests(unittest.TestCase):
    def test_cycle_windows_boundaries_and_pre_epoch(self) -> None:
        # Cycle 1: 2023-07-12 .. 2023-08-01; Cycle 2: 2023-08-02 .. 2023-08-22
        wins = search_mod._cycle_windows("2023-07-12", "2023-08-22")
        self.assertEqual([(w.cycle, w.start, w.end) for w in wins], [
            (1, "2023-07-12", "2023-08-01"),
            (2, "2023-08-02", "2023-08-22"),
        ])

        # 跨越 2023-07-12 之前，只生成 0 号预备窗 + 正周期，不产生负周期
        pre_wins = search_mod._cycle_windows("2023-06-01", "2023-07-20")
        self.assertEqual([(w.cycle, w.start, w.end) for w in pre_wins], [
            (0, "2023-06-01", "2023-07-11"),
            (1, "2023-07-12", "2023-07-20"),
        ])

        # 起止全早于 2023-07-12 -> 空
        self.assertEqual(search_mod._cycle_windows("2023-05-01", "2023-07-11"), [])

    def test_cmr_window_query_and_cmr_fetch_respect_max_items(self) -> None:
        page1 = {"feed": {"entry": [{"producer_granule_id": f"G{i}", "title": f"T{i}"} for i in range(4)]}}
        page2 = {"feed": {"entry": [{"producer_granule_id": f"G{i}", "title": f"T{i}"} for i in range(4, 8)]}}

        def make_resp(payload: dict, hits: int, cursor: str | None) -> mock.MagicMock:
            resp = mock.MagicMock()
            resp.headers = {"CMR-Hits": str(hits)}
            if cursor:
                resp.headers["cmr-search-after"] = cursor
            raw = json.dumps(payload).encode("utf-8")
            resp.read = mock.MagicMock(return_value=raw)
            resp.__enter__ = mock.MagicMock(return_value=resp)
            resp.__exit__ = mock.MagicMock(return_value=False)
            return resp

        responses = [make_resp(page1, 10, "c2"), make_resp(page2, 10, None)]

        with mock.patch("urllib.request.urlopen", side_effect=responses):
            with mock.patch("json.load", side_effect=[page1, page2]):
                hits, entries = search_mod._cmr_window_query(
                    search_mod.SearchQuery(collection="SWOT_L2_HR_PIXC_D"),
                    "2024-01-01",
                    "2024-01-10",
                    page_size=200,
                    attempts=1,
                    max_items=5,
                )
        self.assertEqual(hits, 10)
        self.assertEqual(len(entries), 5)


class AuthAndNetrcTests(unittest.TestCase):
    def test_credential_sources_and_persist_netrc_preserves_macros_and_other_hosts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            netrc_path = fake_home / "_netrc"
            netrc_path.write_text(
                "machine data.aviso.altimetry.fr\n"
                "\tlogin aviso_u\n"
                "\tpassword aviso_p\n\n",
                encoding="utf-8",
            )
            with mock.patch.object(Path, "home", return_value=fake_home), mock.patch.dict(
                os.environ, {"USERPROFILE": str(fake_home), "HOME": str(fake_home)}
            ):
                # 仅含 AVISO 时 Earthdata 源必须报 False
                srcs = auth_mod.credential_sources()
                netrc_entries = [s for s in srcs if s["id"].startswith("netrc:")]
                self.assertTrue(all(not s["available"] for s in netrc_entries))

                netrc_path.write_text(
                    "machine data.aviso.altimetry.fr\n"
                    "\tlogin aviso_u\n"
                    "\tpassword aviso_p\n\n"
                    "default\n"
                    "\tlogin def_u\n"
                    "\tpassword def_p\n\n"
                    "macdef init\n"
                    "echo hi\n\n",
                    encoding="utf-8",
                )
                written = auth_mod.persist_netrc_entry(auth_mod.NETRC_HOST, "nasa_u", "nasa_p")
                self.assertTrue(written)

                text = netrc_path.read_text(encoding="utf-8")
                self.assertIn("default", text)
                self.assertNotIn("machine default", text)
                self.assertIn("macdef init", text)

                parsed = netrc.netrc(str(netrc_path))
                self.assertEqual(parsed.authenticators("data.aviso.altimetry.fr")[0], "aviso_u")
                self.assertEqual(parsed.authenticators(auth_mod.NETRC_HOST)[0], "nasa_u")
                self.assertEqual(parsed.authenticators(auth_mod.NETRC_HOST)[2], "nasa_p")
                self.assertIn("init", parsed.macros)

    def test_is_auth_valid_and_concurrent_try_login(self) -> None:
        self.assertFalse(auth_mod.is_auth_valid(None))
        self.assertFalse(auth_mod.is_auth_valid(SimpleNamespace(authenticated=False)))
        self.assertFalse(
            auth_mod.is_auth_valid(
                SimpleNamespace(authenticated=True, token={"expiration_date": "2020-01-01T00:00:00Z"})
            )
        )
        self.assertTrue(
            auth_mod.is_auth_valid(
                SimpleNamespace(authenticated=True, token={"expiration_date": "2099-01-01T00:00:00Z"})
            )
        )

        # 并发 _try_login 应串行操作环境变量而不污染他人凭据
        class FakeAuth:
            def __init__(self) -> None:
                self.authenticated = False
                self.username = ""

            def login(self, strategy: str = "environment") -> FakeAuth:
                self.username = os.environ.get(auth_mod.ENV_USER, "")
                self.authenticated = self.username == os.environ.get(auth_mod.ENV_PASS, "").replace("pw_", "")
                return self

        fake_ea = types.SimpleNamespace(Auth=FakeAuth, login=lambda **kw: None, _auth=None)
        results: list[auth_mod.AuthResult] = []
        errs: list[Exception] = []

        def worker(i: int) -> None:
            try:
                results.append(auth_mod._try_login(fake_ea, "password", f"user{i}", f"pw_user{i}"))
            except Exception as exc:  # pragma: no cover
                errs.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertFalse(errs)
        self.assertEqual(len(results), 6)
        self.assertTrue(all(r.ok for r in results))


class DownloadCoreTests(unittest.TestCase):
    def test_sanitize_collection_and_safe_extract_zip(self) -> None:
        self.assertEqual(download_mod.sanitize_collection_name(" SWOT_L2_HR_PIXC_D "), "SWOT_L2_HR_PIXC_D")
        for bad in ("", ".", "..", "foo..bar", "a/b", "a\\b", "C:foo", "bad\x00name"):
            with self.assertRaises(ValueError):
                download_mod.sanitize_collection_name(bad)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good_zip = root / "good.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("sub/a.shp", b"12345")
            out_dir = root / "extract_ok"
            files = download_mod._safe_extract_zip(good_zip, out_dir)
            self.assertEqual(len(files), 1)
            self.assertEqual((out_dir / "sub" / "a.shp").read_bytes(), b"12345")

            evil_zip = root / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../../outside.txt", b"pwn")
            with self.assertRaises(ValueError):
                download_mod._safe_extract_zip(evil_zip, root / "extract_bad")
            self.assertFalse((root / "outside.txt").exists())

    def test_manager_invalid_aviso_workers_invalidate_auth_and_checksum_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"AVISO_MAX_WORKERS": "not-an-int"}):
            root = Path(tmp)
            mgr = download_mod.DownloadManager(root, restore_state=False, persist_state=False)
            try:
                self.assertEqual(mgr._aviso_workers, 2)
                mgr._auth_obj = object()
                mgr._auth_ok = True
                mgr.invalidate_auth()
                self.assertIsNone(mgr._auth_obj)
                self.assertFalse(mgr._auth_ok)

                with mock.patch.object(mgr, "_spawn"):
                    ids = mgr.enqueue(
                        [
                            {
                                "granule_ur": "G_BAD_MD5",
                                "title": "bad_md5.nc",
                                "size_mb": 1.0,
                                "url": "https://example.com/bad_md5.nc",
                                "checksum": "0" * 32,
                                "checksum_algo": "MD5",
                            }
                        ],
                        "SWOT_L2_HR_PIXC_D",
                    )
                tid = ids[0]

                fake_auth = SimpleNamespace(get_session=lambda: SimpleNamespace())

                def fake_ensure_login() -> tuple[bool, str]:
                    mgr._auth_obj = fake_auth
                    mgr._auth_ok = True
                    return True, ""

                def fake_download_to_file(_sess: object, _url: str, tmp_path: Path, **_kw: object) -> tuple[int, int, int]:
                    tmp_path.parent.mkdir(parents=True, exist_ok=True)
                    tmp_path.write_bytes(b"corrupted-payload")
                    return 17, 17, 0

                with mock.patch.dict(sys.modules, {"earthaccess": SimpleNamespace()}), mock.patch.object(
                    mgr, "_ensure_login", side_effect=fake_ensure_login
                ), mock.patch.object(download_mod, "_download_to_file", side_effect=fake_download_to_file):
                    mgr._run_earthaccess(tid, force=False)

                task = mgr.get_task(tid)
                self.assertIsNotNone(task)
                self.assertEqual(task.status, download_mod.STATUS_ERROR)
                self.assertIn("校验失败", task.message)
                self.assertFalse((root / "SWOT_L2_HR_PIXC_D" / "bad_md5.nc").exists())
            finally:
                mgr.shutdown()

    def test_stream_fetch_range_mismatch_and_zero_content_length(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            part = Path(tmp) / "f.part"
            part.write_bytes(b"12345")

            class FakeResp:
                def __init__(self, status: int, headers: dict[str, str], chunks: list[bytes]) -> None:
                    self.status_code = status
                    self.headers = headers
                    self._chunks = chunks

                def iter_content(self, chunk_size: int = 65536) -> list[bytes]:
                    return self._chunks

                def __enter__(self) -> FakeResp:
                    return self

                def __exit__(self, *_a: object) -> bool:
                    return False

            # Content-Range 起点与本地 have=5 不一致 -> 必须从 0 覆盖重写而不是追加损坏文件
            sess1 = SimpleNamespace(
                get=lambda *_a, **_kw: FakeResp(
                    206,
                    {"content-range": "bytes 0-5/6", "content-length": "6"},
                    [b"abcdef"],
                )
            )
            received, total, have = download_mod._stream_fetch(sess1, "https://x/f", part, 5, None, None, 10)
            self.assertEqual((received, total, have), (6, 6, 0))
            self.assertEqual(part.read_bytes(), b"abcdef")

            # Content-Length: 0 -> total 为 0，不抛出也不算未知非零错
            part2 = Path(tmp) / "empty.part"
            sess2 = SimpleNamespace(get=lambda *_a, **_kw: FakeResp(200, {"content-length": "0"}, []))
            rec2, tot2, have2 = download_mod._stream_fetch(sess2, "https://x/e", part2, 0, None, None, 10)
            self.assertEqual((rec2, tot2, have2), (0, 0, 0))


class CliAndRegionsAndAvisoTests(unittest.TestCase):
    def test_cli_auth_persist_and_download_exit_code_and_update_lock(self) -> None:
        args_auth = SimpleNamespace(provider="podaac")
        with mock.patch("swot_tool.cli.auth_mod.login", return_value=auth_mod.AuthResult(ok=True, message="ok")) as m_login, mock.patch(
            "swot_tool.cli.auth_mod.credential_sources", return_value=[]
        ):
            rc = cli.cmd_auth(args_auth)
        self.assertEqual(rc, 0)
        self.assertTrue(m_login.call_args.kwargs.get("persist"))

        # cmd_download 在某个任务失败时必须返回 1 且不污染已有队列文件
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            queue_file = root / "queue.json"
            queue_file.write_text('{"sentinel": true}', encoding="utf-8")

            fake_g = search_mod.Granule(granule_ur="G1", title="g1.nc", collection="C1", size_mb=1.0, url="https://x/g1.nc")
            fake_search_res = search_mod.SearchResult(
                query=search_mod.SearchQuery(collection="C1"),
                collection="C1",
                resolved_collection="C1",
                granules=[fake_g],
            )
            orig_dm = download_mod.DownloadManager

            def dm_factory(out_root: str | Path, **kw: object) -> download_mod.DownloadManager:
                mgr = orig_dm(out_root, **kw)
                def fail_spawn(tid: str, _force: bool) -> None:
                    mgr._finish(tid, download_mod.STATUS_ERROR, "boom")
                mgr._spawn = fail_spawn  # type: ignore[method-assign]
                return mgr

            args_dl = SimpleNamespace(
                collection="C1",
                provider="podaac",
                bbox=None,
                start="",
                end="",
                pattern="",
                limit=10,
                version="",
                no_geometry=False,
                output=str(root),
                workers=1,
            )
            with mock.patch("swot_tool.cli.catalog_mod.load_catalog", return_value=[]), mock.patch(
                "swot_tool.cli.search_mod.search", return_value=fake_search_res
            ), mock.patch("swot_tool.cli.DownloadManager", side_effect=dm_factory):
                err = io.StringIO()
                with redirect_stderr(err):
                    rc_dl = cli.cmd_download(args_dl)
            self.assertEqual(rc_dl, 1)
            self.assertEqual(queue_file.read_text(encoding="utf-8"), '{"sentinel": true}')

            # cmd_update --rollback 在 .server.lock 存活时必须拒绝并退出 1
            (root / ".server.lock").write_text(json.dumps({"pid": os.getpid(), "port": 8730}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"SWOT_ENABLE_OTA": "1"}):
                err_upd = io.StringIO()
                with redirect_stderr(err_upd):
                    rc_rb = cli.cmd_update(SimpleNamespace(output=str(root), rollback=True, yes=True))
                self.assertEqual(rc_rb, 1)
                self.assertIn("正在运行的 SWOT Web 控制台", err_upd.getvalue())

    def test_regions_parse_upload_and_delete(self) -> None:
        kml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<kml xmlns="http://www.opengis.net/kml/2.2">'
            "<Placemark><name>Test Basin</name><description>Desc</description>"
            "<Polygon><outerBoundaryIs><LinearRing><coordinates>"
            "90.0,28.0,0 92.0,28.0,0 92.0,30.0,0 90.0,30.0,0 90.0,28.0,0"
            "</coordinates></LinearRing></outerBoundaryIs></Polygon>"
            "</Placemark></kml>"
        )
        parsed = regions_mod.parse_region(kml, "test.kml")
        self.assertEqual(parsed["label"], "Test Basin")
        self.assertEqual(parsed["bbox"], [90.0, 28.0, 92.0, 30.0])

        geojson = json.dumps({
            "type": "Feature",
            "properties": {"name": "Geo Box"},
            "geometry": {"type": "Polygon", "coordinates": [[[100, 10], [105, 10], [105, 15], [100, 15], [100, 10]]]},
        })
        self.assertEqual(regions_mod.parse_region(geojson, "box.geojson")["bbox"], [100.0, 10.0, 105.0, 15.0])

        with self.assertRaises(regions_mod.RegionError):
            regions_mod.parse_region("<kml><Placemark></Placemark></kml>", "bad.kml")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            reg_dir = tmp_root / "regions"
            up_dir = reg_dir / "uploads"
            reg_dir.mkdir(parents=True, exist_ok=True)
            (reg_dir / "builtin_demo.kml").write_text(kml, encoding="utf-8")

            with mock.patch.object(regions_mod, "ROOT", tmp_root), mock.patch.object(
                regions_mod, "REGIONS_DIR", reg_dir
            ), mock.patch.object(regions_mod, "UPLOAD_DIR", up_dir):
                rec = regions_mod.save_upload("user_area.geojson", geojson)
                all_regs = regions_mod.list_regions()
                self.assertEqual([r["id"] for r in all_regs], ["builtin_demo", rec["id"]])
                self.assertFalse(regions_mod.delete_region("builtin_demo"))
                self.assertFalse(regions_mod.delete_region("../evil"))
                self.assertTrue(regions_mod.delete_region(rec["id"]))

    def test_aviso_tmp_cache_clear_and_dynamic_probe_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cdir = Path(tmp) / "tds_cache"
            cdir.mkdir(parents=True, exist_ok=True)
            (cdir / "abc.json").write_text("{}", encoding="utf-8")
            (cdir / "abc.tmp.12345").write_text("partial", encoding="utf-8")
            client = aviso_tds.TdsClient(cache_dir=cdir)
            removed = client.clear_cache()
            self.assertEqual(removed, 2)
            self.assertEqual(list(cdir.iterdir()), [])

        statuses = [404, 200]
        probed_urls: list[str] = []

        class _FakeResp:
            def __init__(self, code: int) -> None:
                self.status_code = code

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *_a: object) -> bool:
                return False

        class FakeSess:
            def head(self, url: str, timeout: int = 20, allow_redirects: bool = True) -> _FakeResp:
                probed_urls.append(url)
                return _FakeResp(statuses.pop(0))

            def close(self) -> None:
                return None

        with mock.patch.object(
            aviso_auth,
            "_resolve_probe_url",
            side_effect=[
                "https://tds-odatis.aviso.altimetry.fr/thredds/fileServer/stale.nc",
                "https://tds-odatis.aviso.altimetry.fr/thredds/fileServer/fresh.nc",
            ],
        ) as m_probe:
            res = aviso_auth.verify_credentials(
                "user",
                "pw",
                probe_url=None,
                session_factory=lambda _u, _p: FakeSess(),
            )
        self.assertTrue(res.ok)
        self.assertEqual(m_probe.call_count, 2)
        self.assertEqual(probed_urls[-1], "https://tds-odatis.aviso.altimetry.fr/thredds/fileServer/fresh.nc")


if __name__ == "__main__":
    unittest.main()
