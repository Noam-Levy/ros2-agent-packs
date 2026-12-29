"""Switch between the source view and the launch views in the generated page with a headless browser."""

import sys
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(SKILL_ROOT / "scripts"), str(Path(__file__).parent)]

import test_viewer_browser as viewer  # noqa: E402
from test_launch_exploration import extract_sources  # noqa: E402
from test_launch_views import SOURCES  # noqa: E402


ROBOT = """<launch><arg name="ns" default="r1"/><arg name="sim"/><arg name="debug" default="false"/>
  <group><push-ros-namespace namespace="$(var ns)"/><node pkg="p" exec="talk"/><node pkg="p" exec="listen"/></group>
  <node pkg="p" exec="talk" namespace="r2"/><node pkg="p" exec="listen" name="twin" namespace="r2" if="$(var sim)"/>
  <node pkg="p" exec="drive"><param name="command_topic" value="chatter"/></node>
  <node pkg="p" exec="drive" name="spare" if="$(var debug)"/><node pkg="other" exec="tool" name="box"/></launch>"""
OTHER = '<launch><node pkg="p" exec="talk" name="alone"/></launch>'


def graph(*files):
    return extract_sources({**SOURCES, **{f"p/launch/{name}.launch.xml": text for name, text in files}})


@unittest.skipUnless(viewer.BROWSER, "no Chrome or Chromium is installed")
class LaunchViewTests(unittest.TestCase):
    drive = viewer.BrowserTests.drive

    @classmethod
    def setUpClass(cls):
        cls.one = graph(("robot", ROBOT))
        cls.two = graph(("robot", ROBOT), ("other", OTHER))

    def test_page_opens_in_the_only_launch_view_and_else_in_the_source_view(self):
        script = "return {view: one('#view').value, details: text('#details'), boxes: document.querySelectorAll('#canvas .node').length};"
        single, several = self.drive(script, self.one), self.drive(script, self.two)
        self.assertEqual((single["view"], single["boxes"]), ("p/launch/robot.launch.xml", 7))
        self.assertIn("default of each launch argument", single["details"])
        self.assertIn("sim = no default", single["details"])
        self.assertEqual((several["view"], several["boxes"]), ("", 3))
        self.assertIn("Choose a launch file", several["details"])

    def test_included_files_are_in_their_own_group_and_do_not_change_the_first_view(self):
        include = '<include file="$(dirname)/{}.launch.xml"/>'
        script = """return {view: one('#view').value, groups: [...document.querySelectorAll('#view optgroup')].map(group =>
            [group.label, ...[...group.children].map(option => option.textContent)])};"""
        nested = graph(("top", f"<launch>{include.format('robot')}{include.format('sub/robot')}</launch>"), ("robot", OTHER), ("sub/robot", OTHER))
        self.assertEqual(self.drive(script, nested), {"view": "p/launch/top.launch.xml", "groups": [
            ["Not included by another launch file", "top.launch.xml (2 nodes)"],
            ["Included by another launch file", "p/launch/robot.launch.xml (1 node)", "p/launch/sub/robot.launch.xml (1 node)"]]})

    def test_view_changes_with_the_control_and_from_a_launch_file(self):
        result = self.drive("""openView('p/launch/other.launch.xml'); const other = text('#canvas');
            openView(''); const source = text('#canvas');
            click(one('nav [data-select=launch]')); click([...document.querySelectorAll('#details [data-select=launch-file]')]
              .find(e => e.textContent.includes('robot')));
            click(one('#details [data-view]'));
            return {other, source, robot: text('#canvas'), view: one('#view').value, focus: document.activeElement.id,
                    tag: one('#view').tagName, title: text('#details h2')};""", self.two)
        self.assertIn("/alone", result["other"])
        self.assertNotIn("/alone", result["source"])
        self.assertIn("/r1/talk", result["robot"])
        self.assertEqual((result["view"], result["focus"], result["tag"]), ("p/launch/robot.launch.xml", "view", "SELECT"))
        self.assertEqual(result["title"], "p/launch/robot.launch.xml")

    def test_boxes_show_state_and_details_explain_each_name(self):
        result = self.drive("""const at = name => [...document.querySelectorAll('#canvas .node')].find(e => e.textContent.includes(name));
            const label = name => at(name).getAttribute('aria-label');
            click(at('/r1/talk')); const talk = text('#details'), on1 = [...document.querySelectorAll('#canvas .on.node')].map(e => e.dataset.key);
            click(at('/drive')); const drive = text('#details'); click(at('/box')); const box = text('#details');
            click(at('/spare')); const spare = text('#details');
            return {talk, on1, drive, box, spare, twin: label('/r2/twin'), off: label('/spare'), key: at('/r1/talk').dataset.key};""", self.one)
        for part in ("Launched node", "/r1/talk", "Name fromcode", "Startsp talk", "/r1/chatter", "In source: chatter", "/r1/talk/state"):
            self.assertIn(part, result["talk"])
        self.assertEqual(len(result["on1"]), 2)
        self.assertIn("Parameter command_topic = chatter, set in the launch file", result["drive"])
        self.assertIn("not in the source", result["box"])
        self.assertNotIn("Endpoints", result["box"])
        self.assertIn("false with the default arguments", result["spare"])
        self.assertIn("conditional", result["twin"])
        self.assertIn("not started by default", result["off"])

    def test_search_focus_findings_and_conditions_work_in_the_view(self):
        result = self.drive("""type('/r2/chatter'); const found = text('#results'); press(one('#search'), 'Enter');
            const topic = text('#details'), on1 = on().length;
            click([...document.querySelectorAll('#details [data-select=connection]')][0]); const connection = text('#details');
            click(one('#focus')); await settle(); const near = inside(one('#canvas .selected, #canvas .node.on'));
            type('twin'); const twin = text('#results'); press(one('#search'), 'Escape');
            click(one('nav [data-select=launch]')); type('p/Talk'); press(one('#search'), 'Enter');
            return {found, topic, on1, connection, near, twin, on2: on().length};""", self.one)
        self.assertIn("/r2/chatter", result["found"])
        self.assertNotIn("/r1/chatter", result["found"])
        self.assertIn("/r2/twin", result["topic"])
        self.assertEqual(result["on1"], 3)
        self.assertIn("Conditional: the source does not decide", result["connection"])
        self.assertIn("Incompatible QoS", result["connection"])
        self.assertTrue(result["near"])
        self.assertIn("/r2/twin conditional", result["twin"])
        self.assertGreater(result["on2"], 1)

    def test_selection_stays_when_the_other_view_has_it(self):
        result = self.drive("""click(item('node', 'p/Talk')); openView('p/launch/robot.launch.xml');
            const kept = text('#details h2'), on1 = on().length;
            click(one('#canvas .node')); openView(''); return {kept, on1, after: text('#details h2')};""", self.two)
        self.assertEqual((result["kept"], result["after"]), ("Talk", "Overview"))
        self.assertGreater(result["on1"], 1)

    def test_control_fits_a_narrow_screen(self):
        result = self.drive("""const box = one('#view').getBoundingClientRect();
            return {left: box.left, right: box.right, height: box.height, width: innerWidth, scroll: document.documentElement.scrollWidth};""",
                            self.two, size="500,800")
        self.assertGreaterEqual(result["left"], 0)
        self.assertLessEqual(result["right"], result["width"])
        self.assertLessEqual(result["scroll"], result["width"])
        self.assertGreaterEqual(result["height"], 36)


if __name__ == "__main__":
    unittest.main()
