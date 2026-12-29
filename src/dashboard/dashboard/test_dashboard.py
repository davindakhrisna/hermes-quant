import ast
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PLUGIN_API = ROOT / "src/dashboard/dashboard/plugin_api.py"
INDEX_JS = ROOT / "src/dashboard/dashboard/dist/index.js"
STYLE_CSS = ROOT / "src/dashboard/dashboard/dist/style.css"


def extract_js_function(source: str, name: str) -> str:
    marker = f"function {name}("
    start = source.find(marker)
    if start < 0:
        raise AssertionError(f"missing JS function {name}")
    open_brace = source.find("{", start)
    depth = 0
    quote = None
    escaped = False
    i = open_brace
    while i < len(source):
        ch = source[i]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : i + 1]
        i += 1
    raise AssertionError(f"unbalanced JS function {name}")


class DashboardStaticTests(unittest.TestCase):
    def test_activate_proxy_uses_fail_closed_core_route(self):
        source = PLUGIN_API.read_text(encoding="utf-8")
        tree = ast.parse(source)
        activate = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "activate_workspace"
        )
        body = ast.get_source_segment(source, activate)
        self.assertIn("/api/workspaces/", body)
        self.assertIn("/activate", body)
        self.assertNotIn("/api/live/switch", source)

    def test_plugin_limits_and_broker_timeout(self):
        source = PLUGIN_API.read_text(encoding="utf-8")
        self.assertIn("def trades(limit: int = 200)", source)
        self.assertIn("min(int(limit), 1000)", source)
        self.assertIn('_get("/api/broker", timeout=35.0)', source)
        self.assertIn("items[:capped]", source)

    def test_mt5_instance_crud_routes_and_primary_protection_present(self):
        api_source = PLUGIN_API.read_text(encoding="utf-8")
        for needle in (
            '@router.get("/mt5/instances")',
            '@router.post("/mt5/instances")',
            '@router.patch("/mt5/instances/{slug}")',
            '@router.delete("/mt5/instances/{slug}")',
            '@router.post("/mt5/instances/{slug}/restart")',
            '@router.post("/mt5/instances/{slug}/health-check")',
            '@router.get("/mt5/executions")',
        ):
            self.assertIn(needle, api_source)
        js_source = INDEX_JS.read_text(encoding="utf-8")
        self.assertIn("function MT5InstancesPanel(", js_source)
        self.assertIn("if (inst.is_primary) return;", js_source)

    def test_mt5_health_check_proxy_forwards_optional_body(self):
        source = PLUGIN_API.read_text(encoding="utf-8")
        tree = ast.parse(source)
        handler = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "health_check_mt5_instance"
        )
        body = ast.get_source_segment(source, handler)
        self.assertIn("/api/mt5/instances/{slug}/health-check", body)
        self.assertIn("payload: dict | None = None", body)
        self.assertIn("dict(payload or {})", body)
        self.assertIn("_post(", body)

    def test_ui_never_calls_live_switch_or_injects_html(self):
        source = INDEX_JS.read_text(encoding="utf-8")
        for needle in (
            "/api/live/switch",
            "live/switch",
            "innerHTML",
            "dangerouslySetInnerHTML",
            "insertAdjacentHTML",
            "document.write",
        ):
            self.assertNotIn(needle, source)
        self.assertRegex(
            source,
            r'post\(\s*"/workspaces/"\s*\+\s*ws\.id\s*\+\s*"/activate"',
        )
        self.assertIn("confirmAction(", source)
        self.assertIn("detectedOffsetPatch(", source)
        self.assertIn("positionSide(", source)
        self.assertIn("withUnit(", source)

    def test_theme_guard_asset_present(self):
        self.assertIn(".q-chart-dot", STYLE_CSS.read_text(encoding="utf-8"))
        guard = (ROOT / "scripts/verify/check-theme.sh").read_text(encoding="utf-8")
        self.assertIn("src/dashboard/webapp/plugin.js", guard)
        self.assertIn("oklch", guard)


class DashboardPureHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        if not cls.node:
            raise unittest.SkipTest("node is required for JS helper checks")
        source = INDEX_JS.read_text(encoding="utf-8")
        names = [
            "num",
            "signed",
            "pct",
            "withUnit",
            "finiteNumber",
            "toneFor",
            "orDash",
            "linePoints",
            "offsetLabel",
            "detectedOffsetPatch",
            "positionSide",
            "positionPnl",
        ]
        defs = "\n".join(extract_js_function(source, name) for name in names)
        harness = (
            defs
            + """
const out = {
  signedNull: signed(null, 2),
  signedEmpty: signed("", 2),
  signedUndefined: signed(undefined, 2),
  signedPositive: signed(1.2345, 2),
  signedNegative: signed(-1.2, 2),
  pctNull: pct(null, 1),
  pctEmpty: pct("", 1),
  pctZero: pct(0, 1),
  unitDash: withUnit("-", "R"),
  unitValue: withUnit("+1.20", "R"),
  single: linePoints([5], 720, 190),
  flat: linePoints([2, 2, 2], 720, 190),
  empty: linePoints([], 720, 190),
  sideZero: positionSide({type: 0}),
  sideOne: positionSide({type: 1}),
  sideString: positionSide({side: "SELL"}),
  sideMissing: positionSide({}),
  pnlProfit: positionPnl({profit: -1.5}),
  pnlFallback: positionPnl({pnl: 2}),
  pnlMissing: positionPnl({}),
  dstSummer: detectedOffsetPatch({
    settings: {tz_offset_seconds: 7200, tz_dst_zone: "America/New_York"},
    effective_offset_seconds: 10800,
    detected_offset_seconds: 10800
  }, {tz_offset_hours: "2", tz_dst_zone: "America/New_York"}),
  dstWinter: detectedOffsetPatch({
    settings: {tz_offset_seconds: 7200, tz_dst_zone: "America/New_York"},
    effective_offset_seconds: 7200,
    detected_offset_seconds: 7200
  }, {tz_offset_hours: "2", tz_dst_zone: "America/New_York"}),
  dstMismatch: detectedOffsetPatch({
    settings: {tz_offset_seconds: 7200, tz_dst_zone: ""},
    effective_offset_seconds: 7200,
    detected_offset_seconds: 10800
  }, {tz_offset_hours: "2", tz_dst_zone: ""}),
  dstMissing: detectedOffsetPatch({detected_offset_seconds: null}, {}),
  offsetNull: offsetLabel(null)
};
console.log(JSON.stringify(out));
"""
        )
        proc = subprocess.run(
            [cls.node, "-e", harness],
            check=True,
            capture_output=True,
            text=True,
        )
        cls.out = json.loads(proc.stdout)

    def test_signed_and_pct_missing_values_render_dash(self):
        self.assertEqual(self.out["signedNull"], "-")
        self.assertEqual(self.out["signedEmpty"], "-")
        self.assertEqual(self.out["signedUndefined"], "-")
        self.assertEqual(self.out["signedPositive"], "+1.23")
        self.assertEqual(self.out["signedNegative"], "-1.20")
        self.assertEqual(self.out["pctNull"], "-")
        self.assertEqual(self.out["pctEmpty"], "-")
        self.assertEqual(self.out["pctZero"], "0.0%")
        self.assertEqual(self.out["unitDash"], "-")
        self.assertEqual(self.out["unitValue"], "+1.20R")

    def test_single_point_chart_has_visible_marker_geometry(self):
        single = self.out["single"]
        self.assertEqual(len(single["points"]), 1)
        self.assertEqual(single["points"][0], [360, 95])
        self.assertTrue(single["line"].startswith("M"))
        self.assertEqual(single["area"], "")
        flat = self.out["flat"]
        self.assertEqual(len(flat["points"]), 3)
        self.assertTrue(all(point[1] == 95 for point in flat["points"]))
        self.assertEqual(self.out["empty"]["points"], [])

    def test_position_fields_map_type_and_profit(self):
        self.assertEqual(self.out["sideZero"], "BUY")
        self.assertEqual(self.out["sideOne"], "SELL")
        self.assertEqual(self.out["sideString"], "SELL")
        self.assertEqual(self.out["sideMissing"], "-")
        self.assertEqual(self.out["pnlProfit"], -1.5)
        self.assertEqual(self.out["pnlFallback"], 2)
        self.assertIsNone(self.out["pnlMissing"])

    def test_detected_offset_does_not_double_count_dst(self):
        summer = self.out["dstSummer"]
        self.assertEqual(summer["tz_offset_hours"], "2")
        self.assertEqual(summer["tz_dst_zone"], "America/New_York")
        winter = self.out["dstWinter"]
        self.assertEqual(winter["tz_offset_hours"], "2")
        self.assertEqual(winter["tz_dst_zone"], "America/New_York")
        mismatch = self.out["dstMismatch"]
        self.assertEqual(mismatch["tz_offset_hours"], "3")
        self.assertEqual(mismatch["tz_dst_zone"], "")
        self.assertIn("error", self.out["dstMissing"])
        self.assertEqual(self.out["offsetNull"], "-")


if __name__ == "__main__":
    unittest.main()
