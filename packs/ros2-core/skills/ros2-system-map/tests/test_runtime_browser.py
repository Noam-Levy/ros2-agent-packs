"""Switch between the static layer, the runtime layer and both in the generated page with a headless browser."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(SKILL_ROOT / "scripts"), str(Path(__file__).parent)]

import test_viewer_browser as viewer  # noqa: E402
from test_launch_views import SOURCES  # noqa: E402
from test_runtime_snapshot import FIXTURE, build, endpoint, recorded, run, snapshot  # noqa: E402


LAYER = """const layer = name => one(`[name=layer][value=${name}]`).click();
  const at = name => { const e = [...document.querySelectorAll('#canvas .node')].find(e => e.textContent.includes(name)); if (!e) throw Error('no box ' + name); return e; };
  const boxes = () => [...document.querySelectorAll('#canvas .node')].map(e => e.getAttribute('aria-label')).sort();
"""


@unittest.skipUnless(viewer.BROWSER, "no Chrome or Chromium is installed")
class RuntimeLayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.changed = run(recorded("changed"))[1]

    def drive(self, script, graph=None, **options):
        return viewer.BrowserTests.drive(self, LAYER + script, graph or self.changed, **options)

    def test_each_layer_is_shown_alone_and_both_together(self):
        result = self.drive("""const first = one('[name=layer]:checked').value, still = boxes(); layer('runtime'); const seen = boxes(), off = one('#view').disabled;
            const facts = text('#details'); layer('both'); const both = boxes(); layer('static');
            return {first, still, seen, off, facts, both, back: boxes()};""")
        self.assertEqual((result["first"], result["still"]), ("static", result["back"]))
        self.assertNotIn("observed", " ".join(result["still"]))
        self.assertEqual([label.split(",")[0] for label in result["seen"]], [f"Node {name}" for name in (
            "/abs/abs", "/fleet/r2/base", "/fleet/s/sub_plan", "/r1/drive", "/r1/planner", "/renamed_plan")])
        self.assertTrue(result["off"])
        for part in ("2026-12-29T19:33:12Z", "humble", "rmw_fastrtps_cpp", "88", "No change for 4 s"):
            self.assertIn(part, result["facts"])
        self.assertEqual(result["both"], [
            "Node /abs/abs, bot/Drive · observed", "Node /fleet/r2/base, bot/Drive · observed",
            "Node /fleet/s/sub_plan, bot/Plan · observed, 1 difference", "Node /r1/drive, bot/Drive · observed, 2 differences",
            "Node /r1/planner, bot/Plan · observed, 1 difference", "Node /real_plan, bot/Plan, not observed",
            "Node /renamed_plan, 3 endpoints, runtime only", "Node /sim_plan, bot/Plan, not started by default"])

    def test_overlay_lists_the_groups_and_shows_both_sides_of_a_difference(self):
        result = self.drive("""layer('both'); const overview = text('#details'); click(at('/r1/planner')); const planner = text('#details');
            click(at('/r1/drive')); const drive = text('#details'); click(at('/renamed_plan')); const renamed = text('#details'), on1 = on();
            click(one('#canvas [data-key="topic /r1/cmd_vel"]')); const topic = text('#details'); click(one('#details [data-select=connection]'));
            return {overview, planner, drive, renamed, on1, topic, connection: text('#details')};""")
        for part in ("Observed, with differences 3", "Expected but not observed 1/real_plan", "Runtime only 1/renamed_plan",
                     "Not started by default, not observed 1/sim_plan", "endpoints that ROS adds"):
            self.assertIn(part, result["overview"])
        self.assertIn("SettingIn sourceAt runtimereliability reliablebest_effort", result["planner"].replace("reliability ", "reliability").replace("reliability", "reliability "))
        self.assertIn("plan.py:8", result["planner"])
        self.assertIn("At runtime: observed 2026-12-29T19:33:12Z", result["planner"])
        self.assertIn("Only in source, not observed 1topic subscriber /r1/cmd_vel", result["drive"])
        self.assertIn("Only at runtime, not found in source 1topic subscriber /r1/other_cmd", result["drive"])
        self.assertIn("no node of this launch view has this full name", result["renamed"])
        self.assertEqual(result["on1"], ["o6"])
        self.assertIn("/r1/drive not observed", result["topic"])
        self.assertIn("Only in source: at least one endpoint was not observed", result["connection"])
        self.assertIn("The publisher is different at runtime", result["connection"])

    def test_connection_in_both_layers_shows_the_finding_of_each_layer(self):
        launch = '<launch><node pkg="p" exec="talk"/><node pkg="p" exec="drive"><param name="command_topic" value="chatter"/></node></launch>'
        graph = build({**SOURCES, "p/launch/robot.launch.xml": launch}, snapshot(
            ("/talk", 1, [endpoint("publisher", "/chatter", reliability="best_effort")]), ("/drive", 1, [endpoint("subscriber", "/chatter")])))
        result = self.drive("""const count = () => document.querySelectorAll('#details .finding.error').length;
            click(one('#canvas .channel')); click(one('#details [data-select=connection]')); const before = count(); layer('both');
            click(one('#canvas .channel')); click(one('#details [data-select=connection]'));
            return {before, after: count(), text: text('#details'), label: one('#canvas .channel').getAttribute('aria-label')};""", graph)
        self.assertEqual((result["before"], result["after"]), (0, 1))
        self.assertIn("Error at runtime", result["text"])
        self.assertIn("In both layers", result["text"])
        self.assertIn("ROS does not give this value", result["text"])
        self.assertIn("1 error", result["label"])

    def test_state_does_not_depend_on_colour(self):
        result = self.drive("""layer('both'); const style = (name, part) => getComputedStyle(one(`#canvas .${name} ${part}`));
            return {runtime: style('layer-runtime.node', 'rect').strokeWidth, source: style('layer-source.node', 'rect').strokeDasharray,
                    line: style('layer-source.line', '.edge').strokeDasharray, legend: text('#legend')};""")
        self.assertEqual((result["runtime"], result["source"], result["line"]), ("3.5px", "2px, 4px", "2px, 5px"))
        for part in ("not observed", "runtime only", "cannot be compared"):
            self.assertIn(part, result["legend"])

    def test_source_view_has_no_overlay_and_leads_to_the_launch_views(self):
        result = self.drive("""openView(''); const both = one('[value=both]').disabled, words = text('#details');
            click(one('#details [data-layer=both]'));
            return {both, words, view: one('#view').value, layer: one('[name=layer]:checked').value, enabled: !one('[value=both]').disabled};""")
        self.assertTrue(result["both"])
        self.assertIn("5 of 6 nodes observed", result["words"])
        self.assertEqual((result["view"], result["layer"], result["enabled"]), ("bot/launch/top.launch.py", "both", True))

    def test_leaving_the_overlay_for_the_source_view_shows_the_static_layer(self):
        result = self.drive("layer('both'); openView(''); return {layer: one('[name=layer]:checked').value, boxes: boxes().length};")
        self.assertEqual(result, {"layer": "static", "boxes": 2})

    def test_search_and_focus_work_in_the_runtime_layer(self):
        result = self.drive("""layer('runtime'); type('renamed'); const found = text('#results'); press(one('#search'), 'Enter');
            const title = text('#details h2'), on1 = on(); click(one('#focus')); await settle();
            const near = inside(one('#canvas .selected')); type('bot/Drive'); const source = text('#results'); press(one('#search'), 'Enter');
            return {found, title, on1, near, source, dimmed: one('#canvas').classList.contains('dimmed')};""")
        self.assertIn("Observed nodes 1/renamed_plan", result["found"])
        self.assertEqual((result["title"], result["on1"], result["near"]), ("/renamed_plan", ["o6"], True))
        self.assertIn("Node implementations", result["source"])
        self.assertFalse(result["dimmed"])

    def test_changes_since_an_earlier_map_work_in_each_layer(self):
        with tempfile.TemporaryDirectory() as directory:
            root, page = Path(directory) / "src", Path(directory) / "earlier.html"
            shutil.copytree(FIXTURE / "src", root)
            page.write_text(run(recorded("changed"), root)[2], encoding="utf-8")
            file = root / "bot" / "bot" / "plan.py"
            file.write_text(file.read_text().replace("String, 'cmd_vel', 10", "String, 'cmd_vel', 5"))
            done, graph, _ = run(recorded("changed"), root, ["--earlier", str(page)])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse([item for item in graph["comparison"]["changes"] if "runtime" in item["entity"]])
        result = self.drive("""const marks = () => document.querySelectorAll('#canvas .mark').length, found = {};
            for (const name of ['static', 'runtime', 'both', 'static']) {
              layer(name); const overview = text('#details'), count = marks();
              click(one('nav [data-select=changes], #details [data-select=changes]'));
              click([...document.querySelectorAll('#details [data-select=change]')].find(e => e.textContent.includes('bot/Plan')) ?? one('#details [data-select=change]'));
              found[name] = {overview, count, title: text('#details h2'), on: on().length, dimmed: one('#canvas').classList.contains('dimmed')};
              press(document.body, 'Escape');
            }
            return found;""", graph)
        self.assertGreater(result["static"]["count"], 0)
        self.assertEqual(result["both"]["count"], result["static"]["count"])
        self.assertEqual((result["runtime"]["count"], result["runtime"]["dimmed"]), (0, False))
        self.assertGreater(result["both"]["on"], 0)
        for found in result.values():
            self.assertIn("Changes since the earlier map", found["overview"])
            self.assertIn("Runtime snapshot", found["overview"])

    def test_page_without_a_snapshot_has_no_layer_control(self):
        graph = {key: value for key, value in self.changed.items() if key != "runtime"}
        result = self.drive("return {inputs: document.querySelectorAll('[name=layer]').length, legend: text('#legend')};", graph)
        self.assertEqual(result["inputs"], 0)
        self.assertNotIn("runtime only", result["legend"])

    def test_topic_of_a_hidden_node_can_be_selected(self):
        graph = build(SOURCES, snapshot(("/talk", 1, [endpoint("publisher", "/chatter", depth=5, history="keep_last")]), ("/_tool", 1, [endpoint("subscriber", "/chatter")]),
                                        ("/listen", 1, [endpoint("subscriber", "/chatter")])))
        result = self.drive("layer('runtime'); click(one('#canvas .channel')); return {title: text('#details h2'), text: text('#details')};", graph)
        self.assertEqual(result["title"], "/chatter")
        self.assertIn("/listen", result["text"])

    def test_names_from_the_snapshot_are_text(self):
        graph = build(SOURCES, snapshot(("/<img/src=x/onerror=alert(1)>", 1, [endpoint("publisher", "/<b>x", interface="<i>y")])))
        result = self.drive("layer('runtime'); click(one('#canvas .node')); return {n: document.querySelectorAll('img, #details b, #details i').length, text: text('#details')};", graph)
        self.assertEqual(result["n"], 0)
        self.assertIn("<b>x", result["text"])

    def test_control_fits_a_narrow_screen(self):
        result = self.drive("""const box = one('.layers').getBoundingClientRect(), skip = one('.skip').getBoundingClientRect();
            layer('both'); return {left: box.left, right: box.right, width: innerWidth, scroll: document.documentElement.scrollWidth, skip: skip.bottom,
                    heights: [...document.querySelectorAll('.layers label')].map(e => e.getBoundingClientRect().height)};""", size="500,800")
        self.assertGreaterEqual(result["left"], 0)
        self.assertLessEqual(max(result["right"], result["scroll"]), result["width"])
        self.assertLessEqual(result["skip"], 0)
        self.assertGreaterEqual(min(result["heights"]), 36)


if __name__ == "__main__":
    unittest.main()
