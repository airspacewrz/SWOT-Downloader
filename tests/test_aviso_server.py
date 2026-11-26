"""HTTP server integration tests for AVISO+ endpoints and provider routing."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from swot_tool.aviso import auth as aviso_auth, tds
from swot_tool.search import SearchResult, Granule, SearchQuery
from swot_tool.server import create_server


class TestAvisoServer(unittest.TestCase):
    def setUp(self) -> None:
        aviso_auth.clear_session_credentials()
        self._env_patch = mock.patch.dict(os.environ, {"SWOT_ENABLE_AVISO": "1"})
        self._env_patch.start()
        self._tmp = tempfile.TemporaryDirectory()
        self.srv = create_server("127.0.0.1", 0, self._tmp.name)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        aviso_auth.clear_session_credentials()
        self.srv.shutdown()
        self.srv.server_close()
        self._tmp.cleanup()
        self._env_patch.stop()

    def _get(self, path: str) -> tuple[int, dict]:
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    def _post(self, path: str, body: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    def test_state_and_aviso_catalog_when_enabled(self) -> None:
        code, state = self._get("/api/state")
        self.assertEqual(code, 200)
        self.assertTrue(state.get("aviso_enabled"))
        self.assertEqual(state.get("providers"), ["podaac", "aviso"])
        self.assertTrue(state["backends"].get("aviso"))
        self.assertIsInstance(state.get("aviso_auth_sources"), list)

        code, cat = self._get("/api/aviso/catalog")
        self.assertEqual(code, 200)
        self.assertEqual(cat["provider"], "aviso")
        self.assertEqual(cat["summary"]["total"], 4)
        self.assertIn("L3 海洋 (AVISO+)", cat["groups"])
        items = cat["groups"]["L3 海洋 (AVISO+)"]
        self.assertEqual([i["subproduct"] for i in items], ["Basic", "Expert", "Technical", "Unsmoothed"])

    def test_aviso_auth_and_cache_clear(self) -> None:
        code, status = self._get("/api/aviso/auth")
        self.assertEqual(code, 200)
        self.assertFalse(status["auth"]["ok"])

        mock_ok = aviso_auth.AvisoAuthResult(ok=True, strategy="password", username="u@example.com", message="已连接 AVISO+（u@example.com）")
        with mock.patch.object(aviso_auth, "verify_credentials", return_value=mock_ok):
            code, res = self._post("/api/aviso/auth/login", {"username": "u@example.com", "password": "pw", "persist": False})
            self.assertEqual(code, 200)
            self.assertTrue(res["auth"]["ok"])
            self.assertEqual(res["auth"]["username"], "u@example.com")

        # Write dummy cache file and verify /api/aviso/cache/clear removes it
        cdir = tds.default_cache_dir()
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "dummy.json").write_text("{}", encoding="utf-8")
        code, clr = self._post("/api/aviso/cache/clear", {})
        self.assertEqual(code, 200)
        self.assertTrue(clr["ok"])
        self.assertGreaterEqual(clr["removed"], 1)

    def test_aviso_search_and_download_enqueue(self) -> None:
        fake_g = Granule(
            granule_ur="dataset/a.nc",
            title="SWOT_L3_LR_SSH_Basic_010_005_20240101T000000_20240101T005100_v3.0.nc",
            collection="SWOT_L3_LR_SSH_Basic",
            size_mb=3.5,
            start="20240101T000000",
            end="20240101T005100",
            pass_="005",
            cycle=10,
            url="https://tds-odatis.aviso.altimetry.fr/thredds/fileServer/dataset/a.nc",
            provider="aviso",
            mission_phase="science",
        )
        fake_res = SearchResult(
            query=SearchQuery(collection="SWOT_L3_LR_SSH_Basic", provider="aviso"),
            collection="SWOT_L3_LR_SSH_Basic",
            resolved_collection="SWOT_L3_LR_SSH_Basic",
            granules=[fake_g],
            total_matched=1,
            orbits=["005"],
            cycles=[10],
            axis_cycles=[10],
            matrix={"005": {10: 1}},
            cycle_totals={10: 1},
            cycle_sampled={10: 1},
            provider="aviso",
            mission_phases=["science"],
        )
        with mock.patch("swot_tool.aviso.search.search", return_value=fake_res) as m_search:
            code, payload = self._post(
                "/api/search",
                {
                    "provider": "aviso",
                    "collection": "SWOT_L3_LR_SSH_Basic",
                    "version": "v3_0",
                    "use_geometry": False,
                    "start": "2024-01-01",
                    "end": "2024-01-15",
                },
            )
            self.assertEqual(code, 200)
            self.assertEqual(payload["provider"], "aviso")
            self.assertEqual(payload["total_matched"], 1)
            called_q = m_search.call_args[0][0]
            self.assertEqual(called_q.provider, "aviso")
            self.assertEqual(called_q.version, "v3_0")
            self.assertFalse(called_q.use_geometry)

        with mock.patch.object(self.srv.state.downloads, "_spawn"):  # type: ignore[attr-defined]
            code, dl = self._post(
                "/api/download",
                {
                    "backend": "aviso",
                    "collection": "SWOT_L3_LR_SSH_Basic",
                    "granules": [fake_g.to_dict()],
                },
            )
            self.assertEqual(code, 200)
            self.assertTrue(dl["ok"])
            self.assertEqual(dl["count"], 1)

        code, qsnap = self._get("/api/queue")
        self.assertEqual(code, 200)
        self.assertEqual(qsnap["tasks"][0]["backend"], "aviso")


if __name__ == "__main__":
    unittest.main()
