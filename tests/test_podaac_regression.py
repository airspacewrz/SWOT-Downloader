"""PO.DAAC regression tests verifying zero behavior change when AVISO is disabled."""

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

from swot_tool import catalog as catalog_mod
from swot_tool.download import earthaccess_available
from swot_tool.server import create_server

BASELINE_PATH = Path(__file__).resolve().parent / "fixtures" / "baseline" / "podaac_api_baseline.json"


def _normalize_state(d: dict) -> dict:
    out = dict(d)
    out["disk_free_gb"] = "<FLOAT>"
    out["download_root"] = "<DATA_ROOT>"
    if isinstance(out.get("queue"), dict):
        q = dict(out["queue"])
        q["root"] = "<DATA_ROOT>"
        out["queue"] = q
    if isinstance(out.get("auth_sources"), list):
        out["auth_sources"] = [
            {"id": s.get("id"), "keys": sorted(s.keys())}
            for s in out["auth_sources"]
        ]
    return out


def _normalize_queue(d: dict) -> dict:
    out = dict(d)
    out["root"] = "<DATA_ROOT>"
    return out


class TestPodaacRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))

    def setUp(self) -> None:
        self._env_patch = mock.patch.dict(os.environ, {"SWOT_ENABLE_AVISO": "0"})
        self._env_patch.start()
        self._tmp = tempfile.TemporaryDirectory()
        self.srv = create_server("127.0.0.1", 0, self._tmp.name)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self._tmp.cleanup()
        self._env_patch.stop()

    def _get_json(self, path: str) -> tuple[int, dict]:
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    def _post_json(self, path: str, body: dict) -> tuple[int, dict]:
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

    def test_catalog_count_unchanged(self) -> None:
        collections = catalog_mod.load_catalog()
        self.assertEqual(len(collections), 117)
        summary = catalog_mod.summarize(collections)
        self.assertEqual(summary["total"], 117)

    def test_api_endpoints_match_baseline_when_aviso_disabled(self) -> None:
        status, state = self._get_json("/api/state")
        self.assertEqual(status, 200)
        norm_state = _normalize_state(state)
        expected_state = dict(self.baseline["/api/state"])
        # Normalize interpreter-specific earthaccess availability while asserting exact keys & value
        self.assertEqual(set(norm_state["backends"].keys()), set(expected_state["backends"].keys()))
        self.assertEqual(norm_state["backends"]["earthaccess"], earthaccess_available())
        norm_state["backends"] = expected_state["backends"]
        self.assertEqual(norm_state, expected_state)

        for ep in ("/api/catalog", "/api/queue", "/api/regions"):
            code, payload = self._get_json(ep)
            self.assertEqual(code, 200)
            if ep == "/api/queue":
                payload = _normalize_queue(payload)
            self.assertEqual(payload, self.baseline[ep], msg=f"Mismatch on {ep}")

    def test_aviso_routes_and_backend_rejected_when_disabled(self) -> None:
        code, payload = self._get_json("/api/aviso/catalog")
        self.assertEqual(code, 404)
        self.assertIn("error", payload)

        code, payload = self._post_json(
            "/api/download",
            {
                "backend": "aviso",
                "collection": "SWOT_L3_LR_SSH_Basic",
                "granules": [{"granule_ur": "x", "url": "https://example.com/a.nc"}],
            },
        )
        self.assertEqual(code, 400)
        self.assertIn("earthaccess", payload.get("error", ""))


if __name__ == "__main__":
    unittest.main()
