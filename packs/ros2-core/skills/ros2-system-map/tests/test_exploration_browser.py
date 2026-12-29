"""Explore launch configuration and code in the generated page with a headless browser."""

import re
import sys
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(SKILL_ROOT / "scripts"), str(Path(__file__).parent)]

import build_static_map as builder  # noqa: E402
import test_viewer_browser as viewer  # noqa: E402


FIXTURE = SKILL_ROOT / "fixtures" / "launch_ws"
WINDOW = "src/viewer/viewer/window.py::Window"
HOSTILE = "Shows <b>images</b></script><img src=x onerror=alert(1)>"


def described():
    graph = builder.extract(FIXTURE)
    for symbol in graph["symbols"]:
        if symbol["id"] == WINDOW:
            symbol["description"] = {"text": HOSTILE, "provenance": "model inferred"}
    return graph


@unittest.skipUnless(viewer.BROWSER, "no Chrome or Chromium is installed")
class ExplorationTests(unittest.TestCase):
    drive = viewer.BrowserTests.drive

    def test_node_leads_to_its_instances_and_code(self):
        result = self.drive("""const link = (kind, name) => [...document.querySelectorAll(`#details [data-select=${kind}]`)]
              .find(e => e.textContent.includes(name));
            click(item('node', 'viewer/Window')); const node = text('#details');
            click(link('instance', 'window')); const instance = text('#details'), on1 = on();
            click(link('launch-file', 'viewer.launch.yaml')); const file = text('#details');
            click(link('launch-file', 'camera.launch.xml')); const included = text('#details');
            click(item('node', 'viewer/Window')); click(link('symbol', 'Window.show')); const method = text('#details'), on2 = on();
            return {node, instance, on1, file, included, method, on2, images: document.querySelectorAll('#details img, #details b').length};
            """, described())
        self.assertLess(result["node"].index("Shows <b>images</b>"), result["node"].index("Endpoints"))
        self.assertIn("(model inferred)", result["node"])
        self.assertIn("Node instances 2", result["node"])
        for part in ("image_raw → /front/image_raw", "unresolved $(var scale), default 2", "viewer/Window", "setup.py:8"):
            self.assertIn(part, result["instance"])
        self.assertEqual((result["on1"], result["on2"]), (["viewer/Window"], ["viewer/Window"]))
        self.assertIn("Not interpreted 1", result["file"])
        self.assertIn("Included by 2", result["included"])
        self.assertIn("No description", result["method"])
        self.assertIn("Window.scale", result["method"])
        self.assertEqual(result["images"], 0)

    def test_search_and_keyboard_reach_instances_files_and_symbols(self):
        result = self.drive("""const found = {};
            for (const [query, kind] of [['late_camera', 'instance'], ['robot.launch', 'launch-file'], ['clamp_rate', 'symbol']]) {
              type(query); const button = one(`#results [data-select=${kind}]`);
              press(one('#search'), 'ArrowDown');
              while (document.activeElement !== button) {
                const before = document.activeElement; press(before, 'ArrowDown');
                if (before === document.activeElement) throw Error('not reachable: ' + query);
              }
              button.click(); found[kind] = [text('#details h2'), document.activeElement.id];
            }
            const views = [...document.querySelectorAll('nav button')].map(e => e.textContent);
            click(one('nav [data-select=code]')); found.code = text('#details');
            click(one('nav [data-select=launch]')); found.launch = text('#details');
            return {...found, views};""", described())
        self.assertEqual(result["instance"], ["late_camera", "details"])
        self.assertEqual(result["launch-file"], ["src/bringup/launch/robot.launch.py", "details"])
        self.assertEqual(result["symbol"], ["camera::clamp_rate", "details"])
        self.assertEqual(result["views"][:3], ["Overview", "Launch files", "Code"])
        self.assertIn("12 without a description", result["code"])
        self.assertIn("Launch files 3", result["launch"])

    def test_search_for_an_instance_highlights_its_implementation(self):
        self.assertEqual(self.drive("type('late_camera'); return on();", described()), ["camera/Camera"])

    def test_small_landscape_screen_keeps_room_for_canvas_and_details(self):
        sizes = self.drive("""return ['#stage', '#details'].map(selector => {
            const box = one(selector).getBoundingClientRect(); return [box.width, box.height]; })
            .concat([[innerHeight, one("main").getBoundingClientRect().bottom]]);""", described(), size="568,460")
        (_, stage), (_, details), (window, page) = sizes
        self.assertLess(window, 400)
        self.assertGreater(min(stage, details), 150)
        self.assertLessEqual(page, window)

    def test_every_view_of_the_fixture_opens(self):
        result = self.drive("""const seen = {}; let opened = 0;
            for (const [kind, keys] of [['instance', graph.instances.map(i => i.id)], ['launch-file', graph.launch_files.map(f => f.id)],
                ['symbol', graph.symbols.map(s => s.id)]]) for (const key of keys) {
              choose(kind, key); opened++;
              if (/undefined|\\[object/.test(text('#details'))) throw Error(key);
            }
            return {opened};""", described())
        self.assertEqual(result["opened"], 8 + 3 + len(described()["symbols"]))


class DrawingTests(unittest.TestCase):
    def test_launch_and_code_do_not_change_the_drawing(self):
        graph = described()
        plain = {**graph, "launch_files": [], "launch_views": [], "instances": [], "symbols": []}
        drawings = [re.search(r'<svg id="canvas".*?</svg>', builder.render(item), re.DOTALL).group() for item in (graph, plain)]
        self.assertEqual(*drawings)
        self.assertNotIn(HOSTILE, builder.render(graph))


if __name__ == "__main__":
    unittest.main()
