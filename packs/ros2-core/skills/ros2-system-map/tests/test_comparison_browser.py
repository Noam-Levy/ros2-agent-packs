"""Browse the changes since an earlier map in the generated page with a headless browser."""

import json
import sys
import tempfile
import unittest
from pathlib import Path


sys.path[:0] = [str(Path(__file__).parents[1] / "scripts"), str(Path(__file__).parent)]

import test_viewer_browser as viewer  # noqa: E402
from test_comparison import FILES  # noqa: E402
from test_symbol_index import embedded, run  # noqa: E402


@unittest.skipUnless(viewer.BROWSER, "no Chrome or Chromium is installed")
class ChangesTests(unittest.TestCase):
    drive = viewer.BrowserTests.drive

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            root, pages = Path(directory) / "ws", [Path(directory) / name for name in ("a.html", "b.html")]
            for name, text in FILES.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            run(root, pages[0])
            (root / "robot/src/talker.cpp").write_text(FILES["robot/src/talker.cpp"].replace('"chat", 10', '"chat", rclcpp::QoS(10).best_effort()'))
            (root / "view/view/listener.py").write_text(FILES["view/view/listener.py"].replace("message.x", "message.x + 1"))
            (root / "view/view/extra.py").write_text(FILES["view/view/listener.py"].replace("Listener", "Extra"))
            (root / "robot_msgs/msg/Point.msg").write_text("float32 y  # <img src=x onerror=alert(1)>\n")
            (root / "robot/launch/all.launch.xml").unlink()
            result = run(root, pages[1], "--earlier", pages[0])
            assert result.returncode == 0, result.stderr
            cls.graph = embedded(pages[1])

    def test_the_overview_leads_to_the_changes_and_their_steps(self):
        result = self.drive("""openView(''); const overview = text('#details');
            one('#details [data-select=changes]').click(); const list = text('#details'), focus = document.activeElement.id;
            [...document.querySelectorAll('#details [data-select=change]')].find(e => e.textContent.endsWith('listener.py::helper')).click();
            const direct = text('#impact'); one('[data-steps]').click();
            const further = text('#impact'), at = document.activeElement.textContent;
            while (document.querySelector('[data-steps]')) one('[data-steps]').click();
            return {overview, list, focus, direct, further, at, all: text('#impact'), on: on()};""", self.graph)
        self.assertIn("Target environment", result["overview"])
        self.assertIn("Changes since the earlier map", result["overview"])
        self.assertEqual(result["focus"], "details")
        self.assertLess(result["list"].index("New errors"), result["list"].index("Interface definitions"))
        self.assertIn("− removed robot/launch/all.launch.xml", result["list"])
        self.assertIn("Direct effects 1", result["direct"])
        self.assertIn("calls helper", result["direct"])
        self.assertIn("view/view/listener.py:7", result["direct"])
        self.assertNotIn("2 steps away", result["direct"])
        self.assertIn("contains Listener.heard, which calls helper", result["further"])
        self.assertIn("2 steps away", result["at"])
        self.assertIn("no further steps", result["all"])
        self.assertEqual(result["on"], ["view/Listener"])

    def test_nodes_do_not_affect_each_other_through_their_launch_file(self):
        script = """const reached = name => impactLevels(graph.comparison.changes.find(c => c.name === name).part, 99).flat()
              .map(item => thingName(thing(item.dependent)));
            return {talker: reached('robot/src/talker.cpp::Talker')};"""
        with tempfile.TemporaryDirectory() as directory:
            root, pages = Path(directory) / "ws", [Path(directory) / name for name in ("a.html", "b.html")]
            files = {**FILES, "robot/src/other.cpp": FILES["robot/src/talker.cpp"].replace("Talker", "Other").replace("chat", "far"),
                     "robot/CMakeLists.txt": FILES["robot/CMakeLists.txt"] + "add_executable(other src/other.cpp)\ninstall(TARGETS other DESTINATION lib/robot)\n"}
            for page, factor in zip(pages, "23"):
                for name, text in files.items():
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / name).write_text(text.replace("x * 2", f"x * {factor}") if name.endswith("talker.cpp") else text)
                run(root, page, *(["--earlier", pages[0]] if page == pages[1] else []))
            found = self.drive(script, embedded(pages[1]))["talker"]
        self.assertIn("robot/launch/all.launch.xml", found)
        self.assertIn("view/Listener", found)
        self.assertFalse([name for name in found if "Other" in name or name == "other"])

    def test_a_location_cannot_add_markup_and_an_earlier_one_is_no_link(self):
        graph = json.loads(json.dumps(self.graph))
        hostile = "9<img src=x onerror=alert(1)>"
        comparison = graph["comparison"]
        number = next(i for i, change in enumerate(comparison["changes"]) if change["name"].endswith("listener.py::helper"))
        relation = next(item for item in comparison["relations"] if item[2] == comparison["changes"][number]["part"])
        relation[3:] = ["view/view/listener.py:7" + hostile]
        graph["nodes"][0]["evidence"]["line"] = hostile
        graph["nodes"][1]["evidence"].update(line=hostile, url="https://example.com/x")
        result = self.drive(f"""openView(''); const count = () => document.querySelectorAll('#details img').length;
            choose('change', {number}); const impact = text('#impact'), links = document.querySelectorAll('#impact a').length, images = [count()];
            for (const node of graph.nodes.slice(0, 2)) {{ choose('node', node.id); images.push(count()); }}
            return {{impact, links, images}};""", graph)
        self.assertEqual((result["images"], result["links"]), ([0, 0, 0], 0))
        self.assertIn("view/view/listener.py:7", result["impact"])
        self.assertIn("in the earlier source", result["impact"])

    def test_marks_have_a_sign_and_a_label(self):
        result = self.drive("""openView('');
            const sign = key => { const e = item('node', key); return [e.querySelector('.mark text')?.textContent, e.getAttribute('aria-label')]; };
            const source = [sign('robot/Talker'), sign('view/Extra')];
            openView('robot/launch/robot.launch.xml'); openView(''); openView('robot/launch/robot.launch.xml');
            return {source, launched: [...document.querySelectorAll('#canvas .mark')].map(e => e.parentNode.getAttribute('aria-label'))};""", self.graph)
        (changed, label), (added, other) = result["source"]
        self.assertEqual((changed, added), ("±", "+"))
        self.assertIn("changed since the earlier map", label)
        self.assertIn("added since the earlier map", other)
        self.assertEqual(len(result["launched"]), 1)

    def test_every_change_opens_in_every_view_and_fits_a_narrow_screen(self):
        result = self.drive("""let opened = 0;
            for (const id of ['', 'robot/launch/robot.launch.xml']) {
              openView(id);
              for (const [index] of graph.comparison.changes.entries()) {
                choose('change', index); opened++;
                if (/undefined|\\[object/.test(text('#details'))) throw Error(text('#details'));
                if (one('#details').scrollWidth > one('#details').clientWidth) throw Error('too wide: ' + text('#details'));
              }
            }
            return {opened, images: document.querySelectorAll('#details img').length};""", self.graph, size="500,900")
        self.assertEqual(result, {"opened": 2 * len(self.graph["comparison"]["changes"]), "images": 0})


if __name__ == "__main__":
    unittest.main()
