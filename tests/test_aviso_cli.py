"""Unit tests for AVISO+ CLI flags and auto-detection."""

from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

from swot_tool import cli
from swot_tool.search import SearchResult


class TestAvisoCli(unittest.TestCase):
    def test_catalog_aviso_and_disabled_guard(self) -> None:
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"SWOT_ENABLE_AVISO": "1"}), redirect_stdout(buf):
            rc = cli.main(["catalog", "--provider", "aviso", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["provider"], "aviso")
        self.assertEqual(data["summary"]["total"], 4)

        with mock.patch.dict(os.environ, {"SWOT_ENABLE_AVISO": "0"}):
            rc_off = cli.main(["catalog", "--provider", "aviso"])
        self.assertEqual(rc_off, 1)

    def test_search_autodetects_aviso_and_honors_flags(self) -> None:
        fake_res = SearchResult(
            query=None,  # type: ignore[arg-type]
            collection="SWOT_L3_LR_SSH_Basic",
            resolved_collection="SWOT_L3_LR_SSH_Basic",
            total_matched=0,
        )
        with (
            mock.patch.dict(os.environ, {"SWOT_ENABLE_AVISO": "1"}),
            mock.patch("swot_tool.search.search", return_value=fake_res) as m_search,
        ):
            rc = cli.main(
                [
                    "search",
                    "-c",
                    "SWOT_L3_LR_SSH_Basic",
                    "--version",
                    "v3_0",
                    "--no-geometry",
                    "--start",
                    "2024-01-01",
                    "--end",
                    "2024-01-10",
                ]
            )
        self.assertEqual(rc, 0)
        q = m_search.call_args[0][0]
        self.assertEqual(q.provider, "aviso")
        self.assertEqual(q.version, "v3_0")
        self.assertFalse(q.use_geometry)


if __name__ == "__main__":
    unittest.main()
