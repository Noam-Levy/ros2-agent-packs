"""Compare two source revisions with the command, and read the changes and their potential impact from the page."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


sys.path[:0] = [str(Path(__file__).parents[1] / "scripts"), str(Path(__file__).parent)]

from test_symbol_index import embedded, run  # noqa: E402


def manifest(name):
    return f"<package><name>{name}</name></package>"


TALKER = """#include <rclcpp/rclcpp.hpp>
class Talker : public rclcpp::Node {
public:
  Talker() : Node("talker") {
    pub_ = create_publisher<robot_msgs::msg::Pose>("chat", 10);
  }
  int rate() { return scale(2); }
  int scale(int x) { return x * 2; }
};
int main() { rclcpp::spin(std::make_shared<Talker>()); }
"""
LISTENER = """from rclpy.node import Node
from robot_msgs.msg import Pose
class Listener(Node):
    def __init__(self):
        super().__init__('listener')
        self.create_subscription(Pose, 'chat', self.heard, 10)
    def heard(self, message):
        helper(message)
def helper(message):
    return message.x
"""
LAUNCH = """<launch>
  <arg name="speed" default="1"/>
  <node pkg="robot" exec="talker" name="talker"/>
  <node pkg="robot" exec="other" name="other"><param name="speed" value="$(var speed)"/></node>
</launch>
"""
FILES = {
    "robot/package.xml": manifest("robot"), "robot/src/talker.cpp": TALKER, "robot/launch/robot.launch.xml": LAUNCH,
    "robot/CMakeLists.txt": "add_executable(talker src/talker.cpp)\ninstall(TARGETS talker DESTINATION lib/robot)\n",
    "robot/launch/all.launch.xml": '<launch><include file="$(find-pkg-share robot)/launch/robot.launch.xml"/></launch>\n',
    "view/package.xml": manifest("view"), "view/view/listener.py": LISTENER,
    "robot_msgs/package.xml": manifest("robot_msgs"), "robot_msgs/msg/Pose.msg": "Point at\nfloat64 x  # metres\n",
    "robot_msgs/msg/Point.msg": "float64 y\n",
}


HOSTILE = "<img src=x onerror=alert(1)>"


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.root = self.folder / "ws"
        for name, text in FILES.items():
            self.write(name, text)
        self.earlier, self.page = self.folder / "old" / "earlier.html", self.folder / "map.html"
        self.build(self.earlier)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def edit(self, name, old, new):
        text = (self.root / name).read_text()
        self.assertIn(old, text)
        self.write(name, text.replace(old, new))

    def build(self, page, *arguments):
        result = run(self.root, page, *arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def compare(self, *arguments):
        self.build(self.page, "--earlier", self.earlier, *arguments)
        return embedded(self.page)["comparison"]

    def changes(self, *entities):
        """Return (entity, change, name) of the changes, only of the given entities when there are any."""
        return [(c["entity"], c["change"], c["name"]) for c in self.compare()["changes"] if not entities or c["entity"] in entities]

    def one(self, comparison, entity, change="changed"):
        found = [item for item in comparison["changes"] if (item["entity"], item["change"]) == (entity, change)]
        self.assertEqual(len(found), 1, comparison["changes"])
        return found[0]

    def effects(self, comparison, change):
        """Return the direct effects of a change: the relation and the kind of the dependent part."""
        return {(comparison["relation_names"][item[1]], comparison["things"][item[0]][0])
                for item in comparison["relations"] if item[2] == change["part"]}

    # What is a change

    def test_the_same_source_has_no_changes_wherever_the_page_is(self):
        comparison = self.compare()
        self.assertEqual((comparison["changes"], comparison["notes"], comparison["marks"]), ([], [], {}))

    def test_moved_lines_and_comments_in_code_are_not_a_change(self):
        self.edit("robot/src/talker.cpp", "#include", "// Text.\n\n#include")
        self.edit("view/view/listener.py", "from rclpy", "# Text.\n\nfrom rclpy")
        self.edit("robot/launch/robot.launch.xml", "<launch>", "<launch>\n<!-- Text. -->\n")
        self.assertEqual(self.changes(), [])

    def test_a_renamed_topic(self):
        self.edit("robot/src/talker.cpp", '"chat"', '"talk"')
        self.assertEqual(self.changes("connection", "endpoint", "node", "package", "interface"), [
            ("connection", "removed", "topic /chat: robot/Talker → view/Listener"),
            ("endpoint", "removed", "topic publisher chat of robot/Talker"),
            ("endpoint", "added", "topic publisher talk of robot/Talker")])
        comparison = self.compare()
        self.assertEqual(comparison["changes"][0]["group"], "Connections")
        removed = self.one(comparison, "endpoint", "removed")
        self.assertEqual(removed["place"], "robot/src/talker.cpp:5")
        self.assertIn(("receives from", "endpoint"), self.effects(comparison, removed))
        views = self.one(comparison, "launched endpoint", "added")
        self.assertEqual(views["name"], "topic publisher /talk of /talker")

    def test_new_and_solved_qos_errors_are_first(self):
        self.edit("robot/src/talker.cpp", '"chat", 10', '"chat", rclcpp::QoS(10).best_effort()')
        comparison = self.compare()
        first = comparison["changes"][0]
        self.assertEqual((first["group"], first["entity"]), ("New errors", "connection"))
        self.assertIn("reliability: offered best_effort, requested reliable", first["parts"][0]["after"][0])
        endpoint = self.one(comparison, "endpoint")
        self.assertEqual(endpoint["parts"], [{"name": "QoS reliability", "before": ["reliable"], "after": ["best_effort"]}])
        self.build(self.earlier)
        self.write("robot/src/talker.cpp", TALKER)
        self.assertEqual(self.compare()["changes"][0]["group"], "Solved errors")

    def test_a_different_type_is_a_new_error(self):
        self.edit("view/view/listener.py", "Pose", "Point")
        comparison = self.compare()
        self.assertEqual(comparison["changes"][0]["group"], "New errors")
        self.assertEqual(self.one(comparison, "endpoint")["parts"], [
            {"name": "interface", "before": ["robot_msgs/msg/Pose"], "after": ["robot_msgs/msg/Point"]}])

    def test_a_changed_interface_and_what_uses_it(self):
        self.edit("robot_msgs/msg/Point.msg", "float64 y", "float32 y")
        comparison = self.compare()
        self.assertEqual([item["entity"] for item in comparison["changes"]], ["interface"])
        change = comparison["changes"][0]
        self.assertEqual(change["parts"], [{"name": "definition", "before": ["float64 y"], "after": ["float32 y"]}])
        self.assertEqual(self.effects(comparison, change), {("has a field of the type", "interface")})
        # The endpoints use the message that contains it, so they are one step further.
        kinds = {comparison["relation_names"][item[1]] for item in comparison["relations"]}
        self.assertIn("uses the interface", kinds)

    def test_a_comment_in_an_interface_is_named_as_such(self):
        self.edit("robot_msgs/msg/Pose.msg", "# metres", "# in metres")
        self.assertEqual(self.one(self.compare(), "interface")["note"], "Only comments changed.")

    def test_a_changed_function_and_its_callers(self):
        self.edit("view/view/listener.py", "message.x", "message.x + 1")
        comparison = self.compare()
        self.assertEqual([(item["entity"], item["name"]) for item in comparison["changes"]], [("symbol", "view/view/listener.py::helper")])
        self.assertEqual(self.effects(comparison, comparison["changes"][0]), {("calls", "symbol")})
        names = [comparison["relation_names"][item[1]] for item in comparison["relations"]]
        self.assertIn("is implemented by", names)
        self.assertEqual(comparison["marks"], {})

    def test_a_changed_method_marks_the_class_as_its_container(self):
        self.edit("robot/src/talker.cpp", "x * 2", "x * 3")
        comparison = self.compare()
        notes = {item["name"].split("::", 1)[1]: item["note"] for item in comparison["changes"]}
        self.assertEqual(notes, {"Talker": "A part of it changed: Talker::scale.", "Talker::scale": None})
        self.assertEqual(comparison["marks"][""], {"node": {"robot/Talker": "±"}})

    def test_a_removed_function_keeps_its_place_and_its_earlier_callers(self):
        self.edit("view/view/listener.py", "def helper(message):\n    return message.x\n", "")
        comparison = self.compare()
        removed = self.one(comparison, "symbol", "removed")
        self.assertEqual(removed["place"], "view/view/listener.py:9")
        self.assertIsNone(comparison["things"][removed["part"]][1])
        self.assertEqual(self.effects(comparison, removed), {("calls", "symbol")})

    def test_a_removed_node(self):
        (self.root / "view/view/listener.py").unlink()
        comparison = self.compare()
        self.assertEqual([c["name"] for c in comparison["changes"] if c["entity"] in ("node", "connection", "endpoint")],
                         ["topic /chat: robot/Talker → view/Listener", "view/Listener"])
        self.assertEqual(self.one(comparison, "node", "removed")["parts"],
                         [{"name": "endpoints", "before": ["topic subscriber chat"], "after": []}])

    def test_a_moved_file_is_removed_and_added_without_a_change_of_the_connections(self):
        os.rename(self.root / "view/view/listener.py", self.root / "view/view/hearing.py")
        found = self.changes()
        self.assertEqual({(entity, change) for entity, change, _ in found},
                         {("node", "removed"), ("node", "added"), ("symbol", "removed"), ("symbol", "added")})
        self.assertNotIn("rename", json.dumps(self.compare()))

    def test_another_node_with_the_same_name_does_not_replace_the_first(self):
        self.write("view/view/second.py", LISTENER.replace("'chat'", "'second'"))
        comparison = self.compare()
        self.assertEqual([c["name"] for c in comparison["changes"] if c["entity"] in ("node", "connection", "endpoint")],
                         ["view/Listener@view/second.py"])
        self.assertIn("The node view/Listener is now view/Listener@view/listener.py. It is the same node", comparison["notes"][0])

    def test_launch_configuration(self):
        self.edit("robot/launch/robot.launch.xml", 'exec="talker" name="talker"/>', 'exec="talker" name="talker"><remap from="chat" to="loud"/></node>')
        self.edit("robot/launch/robot.launch.xml", 'default="1"', 'default="2"')
        comparison = self.compare()
        self.assertEqual(self.one(comparison, "launch file")["parts"], [
            {"name": "launch arguments", "before": ["speed, default 1"], "after": ["speed, default 2"]}])
        instance, other = sorted((c for c in comparison["changes"] if c["entity"] == "node instance"), key=lambda c: c["name"], reverse=True)
        self.assertEqual(other["parts"], [{"name": "parameters", "before": ['speed = unresolved $(var speed), default "1"'],
                                           "after": ['speed = unresolved $(var speed), default "2"']}])
        self.assertEqual(instance["parts"], [{"name": "remappings", "before": [], "after": ["chat → loud"]}])
        self.assertIn(("is started by", "node"), self.effects(comparison, instance))
        self.assertIn(("includes", "launch-file"), self.effects(comparison, self.one(comparison, "launch file")))
        self.assertEqual(self.one(comparison, "launched endpoint", "added")["name"], "topic publisher /loud of /talker")
        self.assertFalse([c for c in comparison["changes"] if c["entity"] in ("node", "endpoint", "connection")])

    def test_a_default_that_the_including_file_replaces_is_no_change_there(self):
        self.write("robot/CMakeLists.txt", FILES["robot/CMakeLists.txt"] + "add_executable(ear src/ear.cpp)\ninstall(TARGETS ear DESTINATION lib/robot)\n")
        self.write("robot/src/ear.cpp", TALKER.replace("Talker", "Ear").replace("create_publisher<robot_msgs::msg::Pose>(", "create_subscription<robot_msgs::msg::Pose>("))
        self.write("robot/launch/robot.launch.xml", """<launch>
  <arg name="name" default="one"/>
  <node pkg="robot" exec="talker" name="$(var name)"/>
  <node pkg="robot" exec="ear" name="ear"/>
</launch>
""")
        include = '<launch><include file="$(find-pkg-share robot)/launch/robot.launch.xml">%s</include></launch>\n'
        self.write("robot/launch/all.launch.xml", include % '<arg name="name" value="front"/>')
        self.write("robot/launch/plain.launch.xml", include % "")
        self.build(self.earlier)
        self.edit("robot/launch/robot.launch.xml", 'default="one"', 'default="two"')
        comparison = self.compare()
        self.assertEqual({view for item in comparison["changes"] for view in item["views"]}, {"robot/launch/plain.launch.xml", "robot/launch/robot.launch.xml"})
        self.assertEqual({(c["change"], c["name"]) for c in comparison["changes"] if c["entity"] == "launched node"}, {("removed", "/one"), ("added", "/two")})
        self.assertNotIn("robot/launch/all.launch.xml", comparison["marks"])
        self.assertEqual(self.one(comparison, "node instance")["parts"], [
            {"name": "name", "before": ['unresolved $(var name), default "one"'], "after": ['unresolved $(var name), default "two"']}])

    def test_a_parameter_default_marks_only_the_views_that_use_it(self):
        self.write("robot/launch/all.launch.xml", '<launch><include file="$(find-pkg-share robot)/launch/robot.launch.xml">'
                   '<arg name="speed" value="5"/></include></launch>\n')
        self.build(self.earlier)
        self.edit("robot/launch/robot.launch.xml", 'default="1"', 'default="2"')
        marks = self.compare()["marks"]
        self.assertNotIn("robot/launch/all.launch.xml", marks)
        self.assertEqual(list(marks["robot/launch/robot.launch.xml"]["launched"].values()), ["±"])

    def test_added_and_removed_packages_and_launch_files(self):
        self.write("fresh/package.xml", manifest("fresh"))
        self.write("fresh/fresh/tool.py", "def tool():\n    pass\n")
        (self.root / "robot/launch/all.launch.xml").unlink()
        self.assertEqual(self.changes("package", "launch file"), [
            ("launch file", "removed", "robot/launch/all.launch.xml"), ("package", "added", "fresh")])

    def test_calls_that_source_does_not_resolve_are_counted(self):
        self.write("robot/src/user.cpp", "void go(Other & other) { other.scale(1); }\n")
        self.build(self.earlier)
        self.edit("robot/src/talker.cpp", "x * 2", "x * 3")
        hidden = {c["name"].rsplit("::", 1)[-1]: c["hidden"] for c in self.compare()["changes"]}
        self.assertIn("calls to a name scale that source does not resolve, and that can mean this one: 1.", hidden["scale"])

    # The two pages

    def test_a_page_of_another_source_tree_gives_a_warning(self):
        other = self.folder / "other"
        (other / "src").mkdir(parents=True)
        (other / "src" / "a.py").write_text("def a():\n    pass\n")
        result = run(other, self.page, "--earlier", self.earlier)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("different source tree", result.stdout)
        self.assertIn("different source tree", embedded(self.page)["comparison"]["notes"][0])

    def test_a_page_without_a_revision_gives_its_descriptions_only(self):
        graph = embedded(self.earlier)
        text = self.earlier.read_text()
        start = text.index('type="application/json">') + 24
        del graph["revision"]
        self.earlier.write_text(text[:start] + json.dumps(graph).replace("<", "\\u003c") + text[text.index("</script>", start):])
        result = self.build(self.page, "--earlier", self.earlier)
        self.assertIn("older version", result.stderr)
        self.assertNotIn("comparison", embedded(self.page))

    def test_a_damaged_page_gives_a_clear_message(self):
        page, graph = self.earlier.read_text(), embedded(self.earlier)
        start = page.index('type="application/json">') + 24
        end = page.index("</script>", start)
        broken = [{**graph, "revision": item} for item in ({}, None, {**graph["revision"], "time": 5}, {**graph["revision"], "repositories": [1]})]
        broken += [{key: value for key, value in graph.items() if key != "nodes"}, {**graph, "nodes": []}, {**graph, "endpoints": [1]}]
        for item in broken:
            with self.subTest(str(item)[:80]):
                self.earlier.write_text(page[:start] + json.dumps(item).replace("<", "\\u003c") + page[end:])
                result = run(self.root, self.page, "--earlier", self.earlier)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("is damaged or from a version", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def tampered(self, change):
        """Write the earlier page again after a change of its graph."""
        page, graph = self.earlier.read_text(), embedded(self.earlier)
        start = page.index('type="application/json">') + 24
        change(graph)
        self.earlier.write_text(page[:start] + json.dumps(graph).replace("<", "\\u003c") + page[page.index("</script>", start):])

    def test_a_location_in_the_earlier_page_must_be_a_path_and_a_number(self):
        places = {"line": [f"9{HOSTILE}", None, True, 1.5], "path": [5, None], "url": [{}], "other": [1]}
        for key, value in ((key, value) for key, values in places.items() for value in values):
            with self.subTest(key, value=value):
                self.build(self.earlier)
                self.tampered(lambda graph: graph["endpoints"][0]["evidence"].update({key: value}))
                result = run(self.root, self.page, "--earlier", self.earlier)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("is damaged", result.stderr)

    def test_evidence_of_the_earlier_source_is_no_location_in_this_source(self):
        self.edit("robot/src/talker.cpp", '    pub_ = create_publisher<robot_msgs::msg::Pose>("chat", 10);\n', "")
        comparison = self.compare()
        change = self.one(comparison, "connection", "removed")
        found = {(comparison["things"][item[0]][0], str(item[3])) for item in comparison["relations"] if item[2] == change["part"]}
        self.assertEqual(found, {("node", "robot/src/talker.cpp:5"), ("node", "view/view/listener.py:6")})

    def test_control_characters_of_the_earlier_page_do_not_reach_the_terminal(self):
        def change(graph):
            graph["revision"]["environment"]["name"] = "a\x1b]0;title\x07b\u202ec"
            graph["renderer_version"] = "1\x9b2J"
        self.tampered(change)
        self.assertIn("a]0;titlebc", (result := self.build(self.page, "--earlier", self.earlier)).stdout)
        self.assertNotRegex(result.stdout + result.stderr, "[\x00-\x09\x0b-\x1f\x7f-\x9f\u202e]")
        self.tampered(lambda graph: graph["endpoints"][0].update(node="\x1b[31mred"))
        result = run(self.root, self.page, "--earlier", self.earlier)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("\x1b", result.stderr)

    def test_control_characters_of_file_names_do_not_reach_the_terminal(self):
        self.write("view/view/\x1b[31mred.py", "def broken(:\n")
        self.write("view/\x1b[31m.repos", "a: {b: c}\n")
        self.write("\x1b[32m/package.xml", "<package>")
        result = self.build(self.page)
        self.assertEqual(result.stderr.count("[31m"), 2, result.stderr)
        self.assertIn("[32m/package.xml", result.stderr)
        self.assertNotIn("\x1b", result.stdout + result.stderr)
        result = run(self.root / "\x1b[33mnone", self.page)
        self.assertNotIn("\x1b", result.stderr)

    def test_an_error_that_went_with_its_connection_is_solved(self):
        self.edit("view/view/listener.py", "Pose", "Point")
        self.build(self.earlier)
        self.edit("robot/src/talker.cpp", '"chat"', '"talk"')
        first = self.compare()["changes"][0]
        self.assertEqual((first["group"], first["change"]), ("Solved errors", "removed"))

    def test_a_replaced_earlier_page_gives_a_warning(self):
        self.edit("robot/src/talker.cpp", "x * 2", "x * 3")
        self.assertIn("copy of the earlier page", self.build(self.earlier, "--earlier", self.earlier).stderr)

    def test_a_file_that_cannot_be_parsed_now_is_not_only_called_removed(self):
        self.edit("view/view/listener.py", "def helper", "def helper(")
        self.assertTrue(any("view/view/listener.py" in note for note in self.compare()["notes"]))

    def test_files_of_an_external_package_that_one_map_read_are_not_a_change(self):
        self.edit("view/view/listener.py", "robot_msgs.msg import Pose", "far_msgs.msg import Pose")
        self.build(self.earlier)
        sources = self.folder / "sources"
        (sources / "far_msgs" / "msg").mkdir(parents=True)
        (sources / "far_msgs" / "package.xml").write_text(manifest("far_msgs"))
        (sources / "far_msgs" / "msg" / "Pose.msg").write_text("float64 x\n")
        url = "https://example.com/far"
        (sources / "sources.json").write_text(json.dumps({"far_msgs": {"url": url, "commit": "a" * 40, "package_url": f"{url}/blob/{'a' * 40}/far_msgs"}}))
        changes = self.compare("--external-sources", sources)["changes"]
        self.assertEqual([(c["entity"], c["name"], c["parts"][0]["before"]) for c in changes], [("external package", "far_msgs", ["not read"])])


class RevisionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.root = self.folder / "ws"

    def repository(self, name):
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "a.py").write_text("def a():\n    pass\n")
        for arguments in (["init", "-q"], ["remote", "add", "origin", "https://user:secret@example.com/x.git"], ["add", "."],
                          ["-c", "user.name=Someone", "-c", "user.email=someone@example.com", "commit", "-q", "-m", "First"]):
            subprocess.run(["git", "-C", str(path), *arguments], check=True, capture_output=True)
        return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    def revision(self, *arguments, output="map.html", **environment):
        with mock.patch.dict(os.environ, environment):
            if "ROS_DISTRO" not in environment:
                os.environ.pop("ROS_DISTRO", None)
            result = run(self.root, self.folder / output, *arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        return embedded(self.folder / output)["revision"]

    def test_each_repository_has_its_commit_and_state(self):
        first, second = self.repository("src/one"), self.repository("src/two")
        (self.root / "src" / "two" / "a.py").write_text("def a():\n    return 1\n")
        self.assertEqual(self.revision()["repositories"], [
            {"folder": "src/one", "commit": first, "uncommitted": False}, {"folder": "src/two", "commit": second, "uncommitted": True}])
        page = (self.folder / "map.html").read_text()
        for private in ("secret", "Someone", "someone@", str(self.folder)):
            self.assertNotIn(private, page)

    def test_a_page_in_the_repository_is_not_an_uncommitted_change(self):
        commit = self.repository("")
        for _ in range(2):
            self.assertEqual(self.revision(output="ws/map.html")["repositories"], [{"folder": ".", "commit": commit, "uncommitted": False}])

    def test_a_part_of_a_repository_has_the_commit_of_the_repository(self):
        self.root = self.root / "part"
        self.repository("")
        subprocess.run(["mv", str(self.root / ".git"), str(self.root.parent)], check=True)
        subprocess.run(["git", "-C", str(self.root.parent), "add", "."], check=True)
        self.assertEqual([(item["folder"], item["uncommitted"]) for item in self.revision()["repositories"]], [(".", True)])

    def test_no_repository(self):
        self.root.mkdir()
        (self.root / "a.py").write_text("")
        self.assertEqual(self.revision()["repositories"], [])

    def test_the_target_environment_is_never_a_guess(self):
        self.root.mkdir()
        self.assertEqual(self.revision()["environment"], {"name": None, "origin": "unknown"})
        self.assertEqual(self.revision(ROS_DISTRO="jazzy")["environment"], {"name": "jazzy", "origin": "sourced environment"})
        self.assertEqual(self.revision("--environment", "humble", ROS_DISTRO="jazzy")["environment"], {"name": "humble", "origin": "option"})

    def test_a_filter_program_of_the_repository_does_not_run(self):
        commit = self.repository("")
        subprocess.run(["git", "-C", str(self.root), "config", "filter.own.clean", f"touch {self.folder}/started; cat"], check=True)
        (self.root / ".gitattributes").write_text("*.py filter=own\n")
        os.utime(self.root / "a.py", (1, 1))
        self.assertEqual(self.revision()["repositories"], [{"folder": ".", "commit": commit, "uncommitted": None}])
        self.assertFalse((self.folder / "started").exists())

    def test_a_fixed_time_gives_the_same_page(self):
        self.repository("")
        pages = []
        for _ in range(2):
            self.assertEqual(self.revision(SOURCE_DATE_EPOCH="86400")["time"], "1970-01-02T00:00:00Z")
            pages.append((self.folder / "map.html").read_bytes())
        self.assertEqual(*pages)
        self.assertEqual(self.revision()["time_origin"], "clock")
        with mock.patch.dict(os.environ, SOURCE_DATE_EPOCH="soon"):
            result = run(self.root, self.folder / "map.html")
        self.assertEqual(result.returncode, 2)
        self.assertIn("SOURCE_DATE_EPOCH", result.stderr)


if __name__ == "__main__":
    unittest.main()
