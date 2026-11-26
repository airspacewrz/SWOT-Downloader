"""Unit tests for swot_tool.aviso.registry."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from swot_tool import catalog as catalog_mod
from swot_tool.aviso import registry, tds

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "aviso"


class TestAvisoRegistry(unittest.TestCase):
    def test_load_products_offline(self) -> None:
        products = registry.load_products()
        self.assertEqual(len(products), 4)
        names = [p.short_name for p in products]
        self.assertEqual(
            names,
            [
                "SWOT_L3_LR_SSH_Basic",
                "SWOT_L3_LR_SSH_Expert",
                "SWOT_L3_LR_SSH_Technical",
                "SWOT_L3_LR_SSH_Unsmoothed",
            ],
        )
        # Every key from PO.DAAC Collection.to_dict() must exist on AvisoProduct.to_dict()
        podaac_keys = set(catalog_mod.Collection(short_name="X").to_dict().keys())
        for p in products:
            d = p.to_dict()
            self.assertTrue(podaac_keys.issubset(set(d.keys())))
            self.assertEqual(d["provider"], "aviso")
            self.assertEqual(d["level"], "L3")
            self.assertTrue(d["doi"].startswith("10.24400/"))
            self.assertIn("DESMOS", d["citation"])

    def test_version_helpers_and_live_discovery(self) -> None:
        self.assertEqual(registry.parse_version_tuple("v2_0_1"), (2, 0, 1))
        self.assertEqual(registry.parse_version_tuple("3.0"), (3, 0))
        self.assertEqual(registry.normalize_version_dir("3.0"), "v3_0")
        self.assertEqual(registry.normalize_version_dir("v2.0.1"), "v2_0_1")
        self.assertEqual(registry.format_version_label("v3_0"), "3.0")
        self.assertEqual(registry.format_version_label("v2_0_1"), "2.0.1")

        xml = (FIXTURES / "versions.xml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            client = tds.TdsClient(cache_dir=tmp, fetcher=lambda url, timeout: xml)
            versions = registry.discover_versions(client=client, refresh=True)
            self.assertEqual(versions, ["v3_0", "v2_0_1"])

            products = registry.load_products(refresh=True, client=client)
            by_sub = {p.subproduct: p for p in products}
            self.assertEqual(by_sub["Basic"].version, "3.0")
            self.assertEqual(by_sub["Basic"].available_versions, ["v3_0", "v2_0_1"])
            self.assertEqual(by_sub["Technical"].available_versions, ["v3_0"])

    def test_discover_versions_fallback_on_error(self) -> None:
        def fail_fetcher(url: str, timeout: float) -> str:
            raise tds.TdsError("network", "offline")

        with tempfile.TemporaryDirectory() as tmp:
            client = tds.TdsClient(cache_dir=tmp, fetcher=fail_fetcher)
            versions = registry.discover_versions(client=client, refresh=True)
            self.assertEqual(versions, ["v3_0", "v2_0_1"])

    def test_resolve_and_unknown_product(self) -> None:
        self.assertIsNotNone(registry.resolve_product("SWOT_L3_LR_SSH_Basic"))
        self.assertIsNotNone(registry.resolve_product("swot_l3_lr_ssh_expert"))
        self.assertIsNotNone(registry.resolve_product("unsmoothed"))
        self.assertIsNone(registry.resolve_product("SWOT_L3_UNKNOWN"))


if __name__ == "__main__":
    unittest.main()
