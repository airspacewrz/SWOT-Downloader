"""Unit tests for swot_tool.aviso.tds."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from swot_tool.aviso import tds

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "aviso"


class TestAvisoTds(unittest.TestCase):
    def test_parse_catalog_refs_and_datasets(self) -> None:
        versions = tds.parse_catalog_refs((FIXTURES / "versions.xml").read_text(encoding="utf-8"))
        self.assertEqual(versions, ["v2_0_1", "v3_0"])

        entries = tds.parse_cycle_datasets((FIXTURES / "cycle_032_reproc.xml").read_text(encoding="utf-8"))
        self.assertEqual(len(entries), 2)
        self.assertAlmostEqual(entries[0].size_mb, 3.5, places=3)
        self.assertEqual(entries[0].modified, "2025-11-24T10:00:00Z")
        self.assertTrue(entries[0].download_url.startswith(tds.FILESERVER_BASE + "/"))
        # Kbytes conversion + missing <date> degradation
        self.assertAlmostEqual(entries[1].size_mb, 2.0, places=3)
        self.assertEqual(entries[1].modified, "")

    def test_missing_size_and_gbytes_and_malformed_xml(self) -> None:
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <catalog xmlns="http://www.unidata.ucar.edu/namespaces/thredds/InvCatalog/v1.0">
          <dataset name="container">
            <dataset name="file_a.nc" urlPath="a/b/file_a.nc">
              <dataSize units="Gbytes">0.5</dataSize>
            </dataset>
            <dataset name="file_b.nc" urlPath="a/b/file_b.nc" />
          </dataset>
        </catalog>
        """
        entries = tds.parse_cycle_datasets(xml)
        self.assertEqual(len(entries), 2)
        self.assertAlmostEqual(entries[0].size_mb, 512.0, places=2)
        self.assertEqual(entries[1].size_mb, 0.0)

        bad_xml = (FIXTURES / "malformed.xml").read_text(encoding="utf-8")
        with self.assertRaises(tds.TdsError) as ctx:
            tds.parse_cycle_datasets(bad_xml)
        self.assertEqual(ctx.exception.kind, "parse")

    def test_branched_and_flat_layouts(self) -> None:
        routes = {
            f"{tds.CATALOG_BASE}/v3_0/Basic/catalog.xml": (FIXTURES / "basic_branches.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/reproc/catalog.xml": (FIXTURES / "reproc_cycles.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/forward/catalog.xml": (FIXTURES / "forward_cycles.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v2_0_1/Basic/catalog.xml": (FIXTURES / "v2_0_1_basic_flat.xml").read_text(encoding="utf-8"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            client = tds.TdsClient(cache_dir=tmp, fetcher=lambda url, timeout: routes[url])
            v3_layout = client.list_subproduct_layout("v3_0", "Basic")
            self.assertEqual(v3_layout, {"reproc": [1, 32, 474], "forward": [32, 33]})

            v2_layout = client.list_subproduct_layout("v2_0_1", "Basic")
            self.assertEqual(v2_layout, {"": [1, 15]})

    def test_disk_cache_hit_expiry_corrupt_heal_and_clear(self) -> None:
        calls = 0
        xml = (FIXTURES / "versions.xml").read_text(encoding="utf-8")

        def fetcher(url: str, timeout: float) -> str:
            nonlocal calls
            calls += 1
            return xml

        with tempfile.TemporaryDirectory() as tmp:
            client = tds.TdsClient(cache_dir=tmp, fetcher=fetcher)
            self.assertEqual(client.list_versions(), ["v2_0_1", "v3_0"])
            self.assertEqual(calls, 1)

            # Second call hits disk cache
            self.assertEqual(client.list_versions(), ["v2_0_1", "v3_0"])
            self.assertEqual(calls, 1)

            # Corrupt cache file self-heals
            cache_file = client._cache_path(f"{tds.CATALOG_BASE}/catalog.xml")
            cache_file.write_text("{corrupt-json", encoding="utf-8")
            self.assertEqual(client.list_versions(), ["v2_0_1", "v3_0"])
            self.assertEqual(calls, 2)

            # Expired cache triggers refetch
            payload = json.loads(cache_file.read_text(encoding="utf-8"))
            payload["fetched_at"] = time.time() - tds.TTL_VERSIONS - 10
            cache_file.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(client.list_versions(), ["v2_0_1", "v3_0"])
            self.assertEqual(calls, 3)

            removed = client.clear_cache()
            self.assertEqual(removed, 1)
            self.assertEqual(client.clear_cache(), 0)

    def test_http_error_classification(self) -> None:
        for status, expected_kind in ((401, "auth"), (403, "subscription"), (404, "not_found"), (503, "service")):
            err = tds._classify_http_error(status)
            self.assertEqual(err.kind, expected_kind)
            self.assertEqual(err.status, status)

        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timed out")):
            with self.assertRaises(tds.TdsError) as ctx:
                tds._default_fetcher("https://example.com/x.xml", 5.0)
            self.assertEqual(ctx.exception.kind, "network")


if __name__ == "__main__":
    unittest.main()
