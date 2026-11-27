"""前端 JS 语法、Toast 样式一致性、地理格式化与检索表达式逻辑测试（Node VM）。"""

from __future__ import annotations

import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "web" / "app.js"

_NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const src = fs.readFileSync(process.argv[1], "utf8");

function sliceBetween(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  if (s === -1) throw new Error("missing start marker: " + startMarker);
  const e = src.indexOf(endMarker, s);
  if (e === -1) throw new Error("missing end marker: " + endMarker);
  return src.slice(s, e);
}

const helpersCode = sliceBetween("const CYCLE_EPOCH_MS =", "function sizeParts(");
const buildPatternCode = sliceBetween("function buildPattern(", "function readQuery(");

const inputs = {
  "#patternSelect": { value: "" },
  "#patternInput": { value: "" },
  "#cycleInput": { value: "" },
  "#passInput": { value: "" },
};

const ctx = {
  Date,
  Math,
  String,
  Boolean,
  Number,
  state: { provider: "podaac" },
  $: (sel) => inputs[sel] || null,
};

vm.createContext(ctx);
vm.runInContext(helpersCode + "\n" + buildPatternCode, ctx);

const out = {};
out.preEpochExcluded = ctx.cycleWindow("2023-06-01", "2023-07-11");
out.crossEpochClamped = ctx.cycleWindow("2023-06-01", "2023-08-05");
out.normalWindow = ctx.cycleWindow("2024-01-01", "2024-02-01");
out.fmt = {
  west: ctx.fmtLon(-122.5),
  east: ctx.fmtLon(95.125),
  south: ctx.fmtLat(-33.4),
  north: ctx.fmtLat(29.0),
  lonSameW: ctx.fmtLonSpan(-120, -100),
  lonAntimeridian: ctx.fmtLonSpan(170, -170),
  latCross: ctx.fmtLatSpan(-10, 20),
};

// buildPattern cases
inputs["#patternSelect"].value = "*Reach*";
inputs["#patternInput"].value = "*Reach*";
inputs["#cycleInput"].value = "7";
inputs["#passInput"].value = "12";
out.patReachCycPass = ctx.buildPattern();

inputs["#patternSelect"].value = "*_AS_*";
inputs["#patternInput"].value = "";
inputs["#cycleInput"].value = "7";
inputs["#passInput"].value = "";
out.patSuffixCycOnly = ctx.buildPattern();

inputs["#cycleInput"].value = "";
inputs["#passInput"].value = "5";
out.patSuffixPassOnly = ctx.buildPattern();

inputs["#patternSelect"].value = "";
inputs["#patternInput"].value = "CUSTOM_*";
inputs["#cycleInput"].value = "7";
inputs["#passInput"].value = "12";
out.patTypedOverride = ctx.buildPattern();

ctx.state.provider = "aviso";
inputs["#patternSelect"].value = "";
inputs["#patternInput"].value = "";
inputs["#cycleInput"].value = "10";
inputs["#passInput"].value = "5";
out.patAviso = ctx.buildPattern();

process.stdout.write(JSON.stringify(out));
"""


class FrontendJsTests(unittest.TestCase):
    def test_node_syntax_check_and_static_guards(self) -> None:
        proc = subprocess.run(["node", "--check", str(APP_JS)], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

        js_text = APP_JS.read_text(encoding="utf-8")
        # 禁止出现遗留的非规范 toast 类型 "error" / "ok"（应为 "is-error" / "is-ok"）
        bad_toasts = re.findall(r'toast\([^)]*,\s*["\'](?:error|ok)["\']\s*\)', js_text)
        self.assertEqual(bad_toasts, [], msg=f"发现不规范的 toast 类型: {bad_toasts}")

        # 框选 bbox 必须归一化最小/最大经纬度（避免南>北翻转）
        self.assertIn("Math.min(ll.lat, ur.lat)", js_text)
        self.assertIn("Math.max(ll.lat, ur.lat)", js_text)

    def test_frontend_pure_helpers_in_node_vm(self) -> None:
        proc = subprocess.run(
            ["node", "-e", _NODE_HARNESS, str(APP_JS)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        data = json.loads(proc.stdout)

        self.assertIsNone(data["preEpochExcluded"])
        self.assertEqual(data["crossEpochClamped"], {"first": 1, "last": 2, "count": 2})
        self.assertGreaterEqual(data["normalWindow"]["first"], 1)

        self.assertEqual(data["fmt"]["west"], "122.50°W")
        self.assertEqual(data["fmt"]["east"], "95.13°E")
        self.assertEqual(data["fmt"]["south"], "33.40°S")
        self.assertEqual(data["fmt"]["north"], "29.00°N")
        self.assertEqual(data["fmt"]["lonSameW"], "120.00–100.00°W")
        self.assertEqual(data["fmt"]["lonAntimeridian"], "170.00°E–170.00°W")
        self.assertEqual(data["fmt"]["latCross"], "10.00°S–20.00°N")

        self.assertEqual(data["patReachCycPass"], "*Reach_007_012_*")
        self.assertEqual(data["patSuffixCycOnly"], "*_007_*_AS_*")
        self.assertEqual(data["patSuffixPassOnly"], "*_???_005_AS_*")
        self.assertEqual(data["patTypedOverride"], "CUSTOM_*")
        self.assertEqual(data["patAviso"], "*_010_005_*")


if __name__ == "__main__":
    unittest.main()
