"""Unit tests for swot_tool.aviso.search and provider routing in swot_tool.search."""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from swot_tool import search as root_search
from swot_tool.aviso import geometry, search as aviso_search, tds

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "aviso"


class TestAvisoSearch(unittest.TestCase):
    def test_cycles_for_window(self) -> None:
        # Pure CalVal (5 days: Apr 1..5 -> cycles 477..481)
        cal = aviso_search.cycles_for_window(date(2023, 4, 1), date(2023, 4, 5))
        self.assertEqual(cal, [(477, "calval"), (478, "calval"), (479, "calval"), (480, "calval"), (481, "calval")])

        # Pure Science (cycle 1 starts 2023-07-12, cycle 2 starts 2023-08-02)
        sci = aviso_search.cycles_for_window(date(2023, 7, 12), date(2023, 8, 5))
        self.assertEqual(sci, [(1, "science"), (2, "science")])

        # Cross-boundary (2023-07-09..2023-07-20 -> calval 576..578 then science 1)
        cross = aviso_search.cycles_for_window(date(2023, 7, 9), date(2023, 7, 20))
        self.assertEqual(cross, [(576, "calval"), (577, "calval"), (578, "calval"), (1, "science")])

        # Reversed dates produce identical result
        self.assertEqual(aviso_search.cycles_for_window(date(2023, 7, 20), date(2023, 7, 9)), cross)

        # Before mission start -> empty
        self.assertEqual(aviso_search.cycles_for_window(date(2023, 1, 1), date(2023, 3, 27)), [])

    def test_filename_parser(self) -> None:
        ok = aviso_search.parse_aviso_filename(
            "SWOT_L3_LR_SSH_Expert_032_149_20250428T120000_20250428T125100_v3.0.nc"
        )
        self.assertIsNotNone(ok)
        assert ok is not None
        self.assertEqual(ok["subproduct"], "Expert")
        self.assertEqual(ok["cycle"], 32)
        self.assertEqual(ok["pass_no"], "149")
        self.assertEqual(ok["start"], "20250428T120000")
        self.assertIsNone(aviso_search.parse_aviso_filename("README.txt"))

    def test_reproc_wins_dedup_and_compact_timestamps(self) -> None:
        # Cycle 32: science cycle 32 starts 2023-07-12 + 31*21 = 2025-04-23
        routes = {
            f"{tds.CATALOG_BASE}/catalog.xml": (FIXTURES / "versions.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/catalog.xml": (FIXTURES / "basic_branches.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/reproc/catalog.xml": (FIXTURES / "reproc_cycles.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/forward/catalog.xml": (FIXTURES / "forward_cycles.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/reproc/cycle_032/catalog.xml": (FIXTURES / "cycle_032_reproc.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/forward/cycle_032/catalog.xml": (FIXTURES / "cycle_032_forward.xml").read_text(encoding="utf-8"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            client = tds.TdsClient(cache_dir=tmp, fetcher=lambda url, timeout: routes[url])
            q = root_search.SearchQuery(
                collection="SWOT_L3_LR_SSH_Basic",
                start="2025-04-23",
                end="2025-05-10",
                provider="aviso",
                use_geometry=False,
            )
            res = aviso_search.search(q, client=client)
            self.assertEqual(res.error, "")
            self.assertEqual(res.resolved_collection, "SWOT_L3_LR_SSH_Basic")
            # Pass 005 appears in both reproc (3.5 MB) and forward (3.4 MB); reproc wins.
            # Pass 149 (reproc) and pass 200 (forward) also included => 3 unique granules.
            self.assertEqual(res.total_matched, 3)
            by_pass = {g.pass_: g for g in res.granules}
            self.assertEqual(set(by_pass.keys()), {"005", "149", "200"})
            self.assertAlmostEqual(by_pass["005"].size_mb, 3.5, places=3)
            self.assertIn("/reproc/", by_pass["005"].url)
            for g in res.granules:
                self.assertRegex(g.start, r"^\d{8}T\d{6}$")
                self.assertRegex(g.end, r"^\d{8}T\d{6}$")
                self.assertEqual(g.provider, "aviso")
                self.assertEqual(g.mission_phase, "science")
                d = g.to_dict()
                self.assertIn("pass", d)
                self.assertEqual(d["pass"], g.pass_)

    def test_same_branch_duplicate_and_cycle_mismatch_warning(self) -> None:
        dup_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <catalog xmlns="http://www.unidata.ucar.edu/namespaces/thredds/InvCatalog/v1.0">
          <dataset name="cycle_032">
            <dataset name="SWOT_L3_LR_SSH_Basic_032_005_20250427T010000_20250427T015100_v3.0.nc" urlPath="old/005.nc">
              <dataSize units="Mbytes">3.1</dataSize>
              <date type="modified">2025-04-28T00:00:00Z</date>
            </dataset>
            <dataset name="SWOT_L3_LR_SSH_Basic_032_005_20250427T010000_20250427T015200_v3.0.nc" urlPath="new/005.nc">
              <dataSize units="Mbytes">3.6</dataSize>
              <date type="modified">2025-05-02T00:00:00Z</date>
            </dataset>
            <dataset name="SWOT_L3_LR_SSH_Basic_031_009_20250427T020000_20250427T025100_v3.0.nc" urlPath="mismatch/009.nc">
              <dataSize units="Mbytes">3.2</dataSize>
            </dataset>
          </dataset>
        </catalog>
        """
        routes = {
            f"{tds.CATALOG_BASE}/v3_0/Basic/catalog.xml": (FIXTURES / "basic_branches.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/reproc/catalog.xml": (FIXTURES / "reproc_cycles.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/forward/catalog.xml": "<catalog/>",
            f"{tds.CATALOG_BASE}/v3_0/Basic/reproc/cycle_032/catalog.xml": dup_xml,
        }
        with tempfile.TemporaryDirectory() as tmp:
            client = tds.TdsClient(cache_dir=tmp, fetcher=lambda url, timeout: routes[url])
            q = root_search.SearchQuery(
                collection="SWOT_L3_LR_SSH_Basic",
                start="2025-04-23",
                end="2025-05-10",
                provider="aviso",
                version="v3_0",
                use_geometry=False,
            )
            res = aviso_search.search(q, client=client)
            self.assertEqual(res.error, "")
            self.assertIn("去重", res.message)
            self.assertIn("不一致", res.message)
            by_pass = {g.pass_: g for g in res.granules}
            self.assertAlmostEqual(by_pass["005"].size_mb, 3.6, places=2)
            self.assertEqual(by_pass["009"].cycle, 31)

    def test_v2_flat_layout_and_technical_404(self) -> None:
        cycle_001_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <catalog xmlns="http://www.unidata.ucar.edu/namespaces/thredds/InvCatalog/v1.0">
          <dataset name="cycle_001">
            <dataset name="SWOT_L3_LR_SSH_Basic_001_149_20230726T122756_20230726T131923_v2.0.1.nc" urlPath="v2_0_1/Basic/cycle_001/a.nc">
              <dataSize units="Mbytes">3.0</dataSize>
            </dataset>
          </dataset>
        </catalog>
        """
        def fetcher(url: str, timeout: float) -> str:
            if url.endswith("/v2_0_1/Basic/catalog.xml"):
                return (FIXTURES / "v2_0_1_basic_flat.xml").read_text(encoding="utf-8")
            if url.endswith("/v2_0_1/Basic/cycle_001/catalog.xml"):
                return cycle_001_xml
            if "/Technical/" in url:
                raise tds.TdsError("not_found", "missing", status=404)
            raise KeyError(url)

        with tempfile.TemporaryDirectory() as tmp:
            client = tds.TdsClient(cache_dir=tmp, fetcher=fetcher)
            q = root_search.SearchQuery(
                collection="SWOT_L3_LR_SSH_Basic",
                start="2023-07-12",
                end="2023-08-01",
                provider="aviso",
                version="2.0.1",
                use_geometry=False,
            )
            res = aviso_search.search(q, client=client)
            self.assertEqual(res.error, "")
            self.assertEqual(res.total_matched, 1)
            self.assertEqual(res.granules[0].pass_, "149")

            q_tech = root_search.SearchQuery(
                collection="SWOT_L3_LR_SSH_Technical",
                start="2023-07-12",
                end="2023-08-01",
                provider="aviso",
                version="2.0.1",
            )
            res_tech = aviso_search.search(q_tech, client=client)
            self.assertIn("尚未发布 Technical", res_tech.error)

    def test_geometry_filter_and_pattern_and_matrix_cap(self) -> None:
        routes = {
            f"{tds.CATALOG_BASE}/v3_0/Basic/catalog.xml": (FIXTURES / "basic_branches.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/reproc/catalog.xml": (FIXTURES / "reproc_cycles.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/forward/catalog.xml": (FIXTURES / "forward_cycles.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/reproc/cycle_032/catalog.xml": (FIXTURES / "cycle_032_reproc.xml").read_text(encoding="utf-8"),
            f"{tds.CATALOG_BASE}/v3_0/Basic/forward/cycle_032/catalog.xml": (FIXTURES / "cycle_032_forward.xml").read_text(encoding="utf-8"),
        }
        fake_table = {
            "005": [{"bbox": [110.0, 10.0, 114.0, 20.0], "ring": [[110.0, 10.0], [114.0, 10.0], [114.0, 20.0], [110.0, 20.0], [110.0, 10.0]]}],
            "149": [{"bbox": [-50.0, -20.0, -40.0, -10.0], "ring": [[-50.0, -20.0], [-40.0, -20.0], [-40.0, -10.0], [-50.0, -10.0], [-50.0, -20.0]]}],
            "200": [{"bbox": [-50.0, -20.0, -40.0, -10.0], "ring": [[-50.0, -20.0], [-40.0, -20.0], [-40.0, -10.0], [-50.0, -10.0], [-50.0, -20.0]]}],
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(geometry, "load_pass_table", return_value=fake_table):
            client = tds.TdsClient(cache_dir=tmp, fetcher=lambda url, timeout: routes[url])
            # With geometry ON -> only pass 005 matches SCS bbox
            res_on = aviso_search.search(
                root_search.SearchQuery(
                    collection="SWOT_L3_LR_SSH_Basic",
                    bbox=[105.0, 5.0, 120.0, 22.0],
                    start="2025-04-23",
                    end="2025-05-10",
                    provider="aviso",
                    version="v3_0",
                    use_geometry=True,
                ),
                client=client,
            )
            self.assertEqual([g.pass_ for g in res_on.granules], ["005"])

            # With geometry OFF -> all 3 returned
            res_off = aviso_search.search(
                root_search.SearchQuery(
                    collection="SWOT_L3_LR_SSH_Basic",
                    bbox=[105.0, 5.0, 120.0, 22.0],
                    start="2025-04-23",
                    end="2025-05-10",
                    provider="aviso",
                    version="v3_0",
                    use_geometry=False,
                ),
                client=client,
            )
            self.assertEqual(res_off.total_matched, 3)

            # Wildcard pattern filter
            res_pat = aviso_search.search(
                root_search.SearchQuery(
                    collection="SWOT_L3_LR_SSH_Basic",
                    start="2025-04-23",
                    end="2025-05-10",
                    granule_pattern="*_149_*",
                    provider="aviso",
                    version="v3_0",
                    use_geometry=False,
                ),
                client=client,
            )
            self.assertEqual([g.pass_ for g in res_pat.granules], ["149"])

            # > 60 cycles triggers matrix_capped=True and trims axis_cycles to 60
            res_cap = aviso_search.search(
                root_search.SearchQuery(
                    collection="SWOT_L3_LR_SSH_Basic",
                    start="2023-03-29",
                    end="2026-11-26",
                    provider="aviso",
                    version="v3_0",
                    use_geometry=False,
                ),
                client=client,
            )
            self.assertTrue(res_cap.matrix_capped)
            self.assertEqual(len(res_cap.axis_cycles), aviso_search.MAX_MATRIX_CYCLES)

    def test_disabled_flag_blocks_root_search_routing(self) -> None:
        with mock.patch.dict(os.environ, {"SWOT_ENABLE_AVISO": "0"}):
            res = root_search.search(
                root_search.SearchQuery(collection="SWOT_L3_LR_SSH_Basic", provider="aviso")
            )
            self.assertTrue(res.error)
            self.assertIn("SWOT_ENABLE_AVISO", res.error)


if __name__ == "__main__":
    unittest.main()
