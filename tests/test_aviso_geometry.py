"""Unit tests for swot_tool.aviso.geometry."""

from __future__ import annotations

import unittest
from unittest import mock

from swot_tool.aviso import geometry


class TestAvisoGeometry(unittest.TestCase):
    def setUp(self) -> None:
        geometry.clear_pass_table_cache()

    def tearDown(self) -> None:
        geometry.clear_pass_table_cache()

    def test_bbox_and_ring_intersection(self) -> None:
        # Diagonal swath crossing South China Sea around lon 110..115, lat 10..20
        ring = [[108.0, 5.0], [110.0, 5.0], [118.0, 25.0], [116.0, 25.0], [108.0, 5.0]]
        table = {"012": [{"bbox": [108.0, 5.0, 118.0, 25.0], "ring": ring}]}

        with mock.patch.object(geometry, "load_pass_table", return_value=table):
            # Intersecting region on diagonal
            self.assertTrue(geometry.pass_intersects_bbox("012", "science", [111.0, 12.0, 114.0, 16.0]))
            # Same coarse bbox [108, 5, 118, 25], but far in upper-left corner outside diagonal swath!
            self.assertFalse(geometry.pass_intersects_bbox("012", "science", [108.0, 22.0, 110.0, 25.0]))
            # Unknown pass degrades safely to True
            self.assertTrue(geometry.pass_intersects_bbox("999", "science", [0.0, 0.0, 5.0, 5.0]))

            # Clipped footprint bbox for renderPlate()
            fp = geometry.pass_footprint_bbox("012", "science", [111.0, 12.0, 114.0, 16.0])
            self.assertEqual(len(fp), 4)
            self.assertGreaterEqual(fp[1], 5.0)
            self.assertLessEqual(fp[3], 25.0)

    def test_antimeridian_and_small_bbox_inside_swath(self) -> None:
        # Swath split into two rings across 180 / -180
        rings = [
            {"bbox": [175.0, -20.0, 180.0, 10.0], "ring": [[175.0, -20.0], [180.0, -20.0], [180.0, 10.0], [175.0, 10.0], [175.0, -20.0]]},
            {"bbox": [-180.0, -20.0, -175.0, 10.0], "ring": [[-180.0, -20.0], [-175.0, -20.0], [-175.0, 10.0], [-180.0, 10.0], [-180.0, -20.0]]},
        ]
        table = {"335": rings}
        with mock.patch.object(geometry, "load_pass_table", return_value=table):
            # Tiny bbox strictly inside polygon (no vertices inside bbox, edges don't cross)
            self.assertTrue(geometry.pass_intersects_bbox("335", "science", [177.0, -5.0, 178.0, -4.0]))
            # Antimeridian-wrapping query bbox
            self.assertTrue(geometry.pass_intersects_bbox("335", "science", [179.0, -2.0, -179.0, 2.0]))
            # Far away
            self.assertFalse(geometry.pass_intersects_bbox("335", "science", [10.0, 10.0, 20.0, 20.0]))

    def test_missing_table_degrades_gracefully(self) -> None:
        with mock.patch.object(geometry, "load_pass_table", return_value={}):
            self.assertTrue(geometry.pass_intersects_bbox("001", "science", [10.0, 10.0, 20.0, 20.0]))
            self.assertEqual(geometry.pass_footprint_bbox("001", "science"), [])

    def test_generated_pass_tables_present_and_populated(self) -> None:
        sci = geometry.load_pass_table("science")
        cal = geometry.load_pass_table("calval")
        self.assertGreater(len(sci), 500)
        self.assertGreater(len(cal), 20)


if __name__ == "__main__":
    unittest.main()
