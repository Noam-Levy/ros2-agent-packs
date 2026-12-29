"""External packages: what the source uses, the version candidates, and the files that were read at a fixed commit."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(SKILL_ROOT / "scripts"), str(Path(__file__).parent)]

import build_static_map as builder  # noqa: E402
import test_viewer_browser as viewer  # noqa: E402


FIXTURE = SKILL_ROOT / "fixtures" / "external_ws"
SOURCE, FETCHED = FIXTURE / "src", FIXTURE / "fetched"
LIDAR = "https://github.com/acme/acme_lidar/blob/" + "2" * 40
GEOMETRY = "https://github.com/ros2/common_interfaces/blob/" + "1" * 40 + "/geometry_msgs"
PACKAGE = "<package><name>p</name>{}</package>"


def by_name(graph):
    return {package["name"]: package for package in graph["external_packages"]}


def uses(package, **only):
    return {(use["kind"], use["name"]): [(e["path"], e["line"]) for e in use["places"]] for use in package["uses"]
            if all(use[key] == value for key, value in only.items())}


def extract_sources(files):
    with tempfile.TemporaryDirectory() as directory:
        for name, text in files.items():
            path = Path(directory, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return builder.extract(Path(directory))


class UsesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = builder.extract(SOURCE)
        cls.packages = by_name(cls.graph)

    def test_every_external_package_is_listed_with_the_evidence_of_each_use(self):
        self.assertEqual(sorted(self.packages), ["acme_lidar", "geometry_msgs", "nav2_bringup", "robot_state_publisher",
                                                 "sensor_msgs", "std_srvs", "teleop_twist_joy"])
        launch = "patrol/launch/patrol.launch.py"
        self.assertEqual(uses(self.packages["geometry_msgs"]), {
            ("interface", "geometry_msgs/msg/Point32"): [("patrol_msgs/msg/Route.msg", 4)],
            ("interface", "geometry_msgs/msg/Twist"): [("patrol/src/patrol.cpp", 11)]})
        self.assertEqual(uses(self.packages["acme_lidar"]), {
            ("executable", "lidar_node"): [(launch, 16)], ("launch file", "launch/lidar.launch.py"): [(launch, 19)]})
        self.assertEqual(uses(self.packages["nav2_bringup"]),
                         {("launch file", "launch/navigation_launch.py"): [(launch, 21)]})
        self.assertTrue(all(package["source"] is None for package in self.packages.values()))
        self.assertFalse(any(use["read"] for package in self.packages.values() for use in package["uses"]))

    def test_an_include_without_a_type_name_is_still_a_use(self):
        self.assertEqual(uses(self.packages["std_srvs"]),
                         {("interface header", "std_srvs/srv/trigger.hpp"): [("patrol/src/patrol.cpp", 4)]})

    def test_a_package_name_from_a_launch_default_says_so(self):
        use, = self.packages["teleop_twist_joy"]["uses"]
        self.assertIn("default", use["note"])

    def test_an_include_of_an_unknown_package_is_listed(self):
        self.assertEqual([(item["kind"], item["expression"], item["evidence"]["line"]) for item in
                          self.graph["external_unresolved"]], [("launch file", "LaunchConfiguration('extra')", 23)])

    def test_a_share_folder_that_only_a_process_uses_is_listed(self):
        graph = extract_sources({
            "p/package.xml": PACKAGE.format(""),
            "p/a.launch.py": "from launch import LaunchDescription\nfrom launch.actions import ExecuteProcess\n"
                             "from launch_ros.substitutions import FindPackageShare\n"
                             "# FindPackageShare('unused')\n"
                             "def generate_launch_description():\n    return LaunchDescription([ExecuteProcess(\n"
                             "        cmd=['sim', FindPackageShare('worlds')])])\n",
            "p/b.launch.xml": '<launch>\n<!-- $(find-pkg-share unused) -->\n'
                              '<executable cmd="sim $(find-pkg-share maps)"/></launch>'})
        self.assertEqual({name: uses(package) for name, package in by_name(graph).items()}, {
            "maps": {("package folder", "maps"): [("p/b.launch.xml", 3)]},
            "worlds": {("package folder", "worlds"): [("p/a.launch.py", 7)]}})

    def test_packages_in_ros2_commands_are_uses(self):
        graph = extract_sources({
            "p/package.xml": PACKAGE.format(""),
            "p/a.launch.py": "from launch import LaunchDescription\nfrom launch.actions import ExecuteProcess\n"
                             "from launch.substitutions import FindExecutable\n"
                             "def generate_launch_description():\n    pkg = f()\n    return LaunchDescription([\n"
                             "        ExecuteProcess(cmd=['ros2', 'launch', 'a', 'x.launch.py']),\n"
                             "        ExecuteProcess(cmd=['ros2 run b tool'], shell=True),\n"
                             "        ExecuteProcess(cmd=[FindExecutable(name='ros2'), 'run', 'c', 'tool']),\n"
                             "        ExecuteProcess(cmd=['ros2', 'launch', pkg, 'x.launch.py'])])\n",
            "p/b.launch.xml": '<launch>\n<executable cmd="ros2 run d tool"/></launch>'})
        self.assertEqual({name: uses(package) for name, package in by_name(graph).items()}, {
            "a": {("launch file", "x.launch.py"): [("p/a.launch.py", 7)]}, "b": {("executable", "tool"): [("p/a.launch.py", 8)]},
            "c": {("executable", "tool"): [("p/a.launch.py", 9)]}, "d": {("executable", "tool"): [("p/b.launch.xml", 2)]}})

    def test_a_namespace_of_the_source_is_not_an_external_package(self):
        graph = extract_sources({"p/package.xml": PACKAGE.format(""), "p/a.cpp":
                                 "namespace lib { namespace action { struct Move {}; } }\nlib::action::Move move;\nq::action::Go go;\n"})
        self.assertEqual(list(by_name(graph)), ["q"])

    def test_python_imports_are_uses(self):
        graph = extract_sources({"p/package.xml": PACKAGE.format(""), "p/a.py": (
            "from geometry_msgs.msg import Point, Pose as P\nimport nav_msgs.srv as s\nfrom std_msgs import msg\n"
            "from tf2_msgs.msg import *\nfrom rclpy.action import ActionClient\n"
            "def f():\n    return s.GetPlan.Request(), msg.String()\n")})
        found = {name: list(uses(package)) for name, package in by_name(graph).items()}
        self.assertEqual(found, {
            "geometry_msgs": [("interface", "geometry_msgs/msg/Point"), ("interface", "geometry_msgs/msg/Pose")],
            "nav_msgs": [("interface", "nav_msgs/srv/GetPlan")], "std_msgs": [("interface", "std_msgs/msg/String")],
            "tf2_msgs": [("interface module", "tf2_msgs/msg")]})


class VersionTests(unittest.TestCase):
    def versions(self, package):
        return [(item["kind"], item["version"], item["evidence"]["path"], item["evidence"]["line"]) for item in package["versions"]]

    def test_candidates_keep_their_declaration_and_conflict(self):
        packages = by_name(builder.extract(SOURCE))
        self.assertEqual(self.versions(packages["acme_lidar"]), [
            ("repos", "2.1.0", "deps.repos", 2), ("package.xml", "= 2.0.0", "patrol/package.xml", 7)])
        self.assertTrue(packages["acme_lidar"]["conflict"])
        self.assertEqual(self.versions(packages["geometry_msgs"]), [
            ("find_package", ">= 4.0", "patrol/CMakeLists.txt", 4), ("package.xml", ">= 4.2.0", "patrol/package.xml", 5)])
        self.assertFalse(packages["geometry_msgs"]["conflict"])
        self.assertEqual(self.versions(packages["sensor_msgs"]), [])

    def test_each_repository_of_a_dependency_file_is_listed(self):
        graph = extract_sources({
            "p/package.xml": PACKAGE.format(""),
            "a.repos": "repositories:\n  x: {type: git, url: https://e.org/x.git, version: main}\n",
            ".gitmodules": '[submodule "lib/y"]\n\tpath = lib/y\n\turl = https://bob:secret@e.org/y.git\n\tbranch = dev\n'
                           '[submodule "z"]\n\tpath = z\n\turl = ../z.git\n',
            "p/CMakeLists.txt": "include(FetchContent)\nFetchContent_Declare(w GIT_REPOSITORY https://e.org/w.git GIT_TAG ${TAG})\n"})
        found = [(r["kind"], r["name"], r["url"], r["version"]) for r in graph["dependency_repositories"]]
        self.assertEqual(found, [
            ("submodule", "lib/y", "https://e.org/y.git", "dev"), ("submodule", "z", "../z.git", None),
            ("repos", None, None, None), ("fetchcontent_declare", "w", "https://e.org/w.git", None)])
        self.assertNotIn("secret", json.dumps(graph))
        self.assertIn("${TAG}", graph["dependency_repositories"][3]["expression"])
        for url in ("HTTPS://bob:secret@e.org/y", "ssh://bob:secret@e.org/y", "https://bob:se@secret@e.org/y"):
            graph = extract_sources({"a.repos": f"repositories:\n  y:\n    type: git\n    url: {url}\n"})
            self.assertTrue(graph["dependency_repositories"][0]["url"].endswith("://e.org/y"))
            self.assertNotIn("secret", json.dumps(graph))

    def conflict(self, *attributes, repos=()):
        files = {f"p{i}/package.xml": f"<package><name>p{i}</name><depend {a}>driver</depend></package>"
                 for i, a in enumerate(attributes)}
        files.update({f"r{i}.repos": f"repositories:\n  driver:\n    type: git\n    url: {url}\n    version: {version}\n"
                      for i, (url, version) in enumerate(repos)})
        files["p0/a.launch.xml"] = '<launch><node pkg="driver" exec="x"/></launch>'
        files.setdefault("p0/package.xml", PACKAGE.format(""))
        return by_name(extract_sources(files))["driver"]["conflict"]

    def test_only_declarations_that_cannot_hold_together_conflict(self):
        url = "https://e.org/driver"
        self.assertTrue(self.conflict('version_lt="2.0"', 'version_gte="2.0.0"'))
        self.assertFalse(self.conflict('version_lte="2.0"', 'version_gte="2.0.0"'))
        self.assertTrue(self.conflict('version_gt="1.9" version_lt="3"', repos=[(url, "v3.0.1")]))
        self.assertFalse(self.conflict('version_gt="1.9"', repos=[(url, "main")]))
        self.assertTrue(self.conflict(repos=[(url, "main"), (url, "humble")]))
        self.assertTrue(self.conflict(repos=[(url, "main"), ("https://e.org/fork/driver", "main")]))
        self.assertFalse(self.conflict(repos=[(url, "main"), (url + ".git", "main")]))
        self.assertFalse(self.conflict(repos=[("https://e.org/a/driver", "main"), ("git@e.org:a/driver.git", "main"),
                                              ("ssh://git@e.org/a/driver", "main")]))
        limits = ('version_lt="2" condition="$ROS_DISTRO == humble"', 'version_gte="2" condition="$ROS_DISTRO == jazzy"')
        self.assertFalse(self.conflict(*limits))
        self.assertTrue(self.conflict(limits[0], 'version_gte="2"'))


def fetched(files, entries, root_files=None, **options):
    """Extract a small source tree with fetched files. `entries` is the content of sources.json."""
    with tempfile.TemporaryDirectory() as directory:
        for folder, content in (("src", root_files or {"p/package.xml": PACKAGE.format("")}), ("fetched", files)):
            for name, text in content.items():
                path = Path(directory, folder, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        text = entries if isinstance(entries, str) else json.dumps(entries)
        Path(directory, "fetched").mkdir(exist_ok=True)
        Path(directory, "fetched", "sources.json").write_text(text)
        if "link" in options:
            os.symlink(*options["link"](Path(directory)))
        return builder.extract(Path(directory, "src"), Path(directory, options.get("folder", "fetched")))


COMMIT = "a" * 40
ENTRY = {"url": "https://e.org/x", "commit": COMMIT, "package_url": f"https://e.org/x/tree/{COMMIT}/d"}
FILES = {"d/package.xml": "<package><name>d</name></package>"}


class ReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph, cls.alone = builder.extract(SOURCE, FETCHED), builder.extract(SOURCE)
        cls.packages = by_name(cls.graph)

    def test_a_read_interface_has_its_definition_with_a_pinned_link_and_stays_external(self):
        twist = next(item for item in self.graph["interfaces"] if item["name"] == "geometry_msgs/msg/Twist")
        self.assertTrue(twist["external"])
        self.assertIn("Vector3  linear", twist["definitions"][0]["content"])
        self.assertEqual(twist["definitions"][0]["evidence"], {
            "path": "external:geometry_msgs/msg/Twist.msg", "line": 1, "url": GEOMETRY + "/msg/Twist.msg#L1"})

    def test_what_was_not_read_stays_listed_as_not_read(self):
        self.assertIsNone(self.packages["sensor_msgs"]["source"])
        geometry = self.packages["geometry_msgs"]
        self.assertEqual(geometry["source"], {"url": "https://github.com/ros2/common_interfaces.git", "commit": "1" * 40,
                                              "package_url": GEOMETRY, "version": "4.2.3"})
        self.assertEqual(list(uses(geometry, read=True)), [("interface", "geometry_msgs/msg/Twist")])
        self.assertEqual(uses(geometry, read=False), {
            ("interface", "geometry_msgs/msg/Point32"): [("patrol_msgs/msg/Route.msg", 4)],
            ("interface", "geometry_msgs/msg/Vector3"): [("external:geometry_msgs/msg/Twist.msg", 3)]})

    def test_a_launched_node_links_to_its_external_implementation_and_connects(self):
        node = next(node for node in self.graph["nodes"] if node["id"] == "acme_lidar/LidarNode")
        self.assertTrue(node["external"])
        self.assertEqual(node["evidence"]["url"], LIDAR + "/src/lidar_node.cpp#L6")
        front = next(item for item in self.graph["instances"] if item["name"] and item["name"]["value"] == "front_lidar")
        self.assertEqual((front["implementations"], front["implementation_note"]), (["acme_lidar/LidarNode"], None))
        self.assertEqual([item["url"] for item in front["implementation_evidence"]],
                         [LIDAR + "/CMakeLists.txt#L3", LIDAR + "/src/lidar_node.cpp#L22"])
        self.assertNotIn("external", front)
        self.assertEqual([(link["name"], link["source"].split(":")[0], link["target"].split(":")[0])
                          for link in self.graph["connections"]], [("/scan", "acme_lidar/LidarNode", "patrol/Patrol")])

    def test_an_included_launch_file_is_found_in_the_external_package(self):
        files = {file["id"]: file for file in self.graph["launch_files"]}
        lidar, navigation, extra = files["patrol/launch/patrol.launch.py"]["includes"]
        self.assertEqual(lidar["file"], files["external:acme_lidar/launch/lidar.launch.py"]["evidence"])
        self.assertEqual(lidar["file"]["url"], LIDAR + "/launch/lidar.launch.py#L1")
        self.assertEqual((navigation["file"], navigation["external_package"]), (None, "nav2_bringup"))
        self.assertNotIn("external_package", extra)

    def test_external_files_do_not_change_what_the_selected_source_gives(self):
        for key in ("nodes", "endpoints", "symbols", "launch_files", "unattributed"):
            own = [item for item in self.graph[key] if not item.get("external") and "url" not in item["evidence"]]
            if key == "launch_files":
                own = [{**item, "includes": None} for item in own]
            self.assertEqual(own, [{**item, "includes": None} if key == "launch_files" else item for item in self.alone[key]])
        self.assertEqual(self.graph["packages"], self.alone["packages"])
        self.assertTrue(all(symbol["external"] and symbol["evidence"]["url"].startswith(LIDAR)
                            for symbol in self.graph["symbols"] if symbol["id"].startswith("external:")))

    def test_an_external_launch_file_can_use_the_selected_source(self):
        graph = fetched({**FILES, "d/a.launch.xml": '<launch><node pkg="p" exec="run"/>'
                         '<include file="$(find-pkg-share p)/b.launch.xml"/></launch>'}, {"d": ENTRY}, {
            "p/package.xml": PACKAGE.format(""), "p/b.launch.xml": "<launch/>", "p/run.py":
            "import rclpy\nfrom rclpy.node import Node\nclass Run(Node):\n    pass\ndef main():\n    Run('x')\n",
            "p/CMakeLists.txt": "install(PROGRAMS run.py DESTINATION lib/p RENAME run)"})
        self.assertEqual(graph["instances"][0]["implementations"], [])
        self.assertIn("no recognized node", graph["instances"][0]["implementation_note"])
        self.assertEqual(graph["launch_files"][1]["includes"][0]["file"], {"path": "p/b.launch.xml", "line": 1})

    def test_a_default_package_is_read_but_gives_no_proven_link(self):
        graph = fetched({**FILES, "d/CMakeLists.txt": "install(PROGRAMS run.py DESTINATION lib/d RENAME run)", "d/run.py":
                         "from rclpy.node import Node\nclass Run(Node):\n    pass\nRun('x')\n"}, {"d": ENTRY}, {
            "p/package.xml": PACKAGE.format(""),
            "p/a.launch.xml": '<launch><arg name="q" default="d"/><node pkg="$(var q)" exec="run"/></launch>'})
        self.assertEqual(list(uses(by_name(graph)["d"], read=True)), [("executable", "run")])
        self.assertEqual(graph["instances"][0]["implementations"], [])

    def test_bad_input_is_refused_with_its_reason(self):
        def refused(reason, entries, files=FILES, **options):
            with self.subTest(reason=reason, entries=entries), self.assertRaisesRegex(ValueError, reason):
                fetched(files, entries, **options)

        for commit in ("main", "a" * 39, "A" * 40, "a" * 40 + "\n", 7, None):
            refused("full commit hash", {"d": {**ENTRY, "commit": commit}})
        for url in ("javascript:alert(1)", "file:///etc", "git@e.org:x", "https://", "https://e.org/x\n", "https://e.org/\"x",
                    "https://e.org/x?token=1", "https://[x", None):
            refused("http or https URL", {"d": {**ENTRY, "url": url}})
            refused("http or https URL", {"d": {**ENTRY, "package_url": url}})
        refused("credentials", {"d": {**ENTRY, "url": "https://bob:secret@e.org/x"}})
        refused("page of the package folder", {"d": {**ENTRY, "package_url": "https://e.org/x/tree/main/d"}})
        refused("page of the package folder", {"d": {**ENTRY, "package_url": f"https://evil.org/x/{COMMIT}"}})
        refused("page of the package folder", {"d": {**ENTRY, "package_url": f"https://e.org/x-evil/{COMMIT}"}})
        for part in ("..", "%2e%2E"):
            refused("must not hold", {"d": {**ENTRY, "package_url": f"https://e.org/x/{part}/y/{COMMIT}"}})
        refused("not a package name", {"../d": ENTRY}, {})
        refused("JSON object", [ENTRY])
        refused("JSON object", {"d": "x"})
        refused("cannot read", "{")
        refused("cannot read", "[" * 100000)
        refused("no entry for e", {"d": ENTRY}, {**FILES, "e/package.xml": PACKAGE.format("")})
        refused("no entry for stray.msg", {"d": ENTRY}, {**FILES, "stray.msg": "int8 a"})
        refused("does not exist", {"d": ENTRY}, {})
        refused("names the package q", {"d": ENTRY}, {"d/package.xml": "<package><name>q</name></package>"})
        refused("another package", {"d": ENTRY}, {**FILES, "d/sub/package.xml": PACKAGE.format("")})
        refused("is a link", {"d": ENTRY}, link=lambda root: (root / "src/p/package.xml", root / "fetched/d/a.xml"))
        refused("in the selected source", {"p": ENTRY}, {"p/package.xml": PACKAGE.format("")})
        refused("outside of the source root", {"d": ENTRY}, folder="src")
        refused("must not contain it", {"d": ENTRY}, folder=".")

    def test_a_link_to_an_unusual_file_name_is_encoded(self):
        graph = fetched({**FILES, 'd/a"<b> #1.py': "def f():\n    pass\n"}, {"d": ENTRY})
        self.assertEqual(graph["symbols"][0]["evidence"]["url"], f"https://e.org/x/tree/{COMMIT}/d/a%22%3Cb%3E%20%231.py#L1")


class CommandTests(unittest.TestCase):
    def run_command(self, *arguments):
        return subprocess.run([sys.executable, str(SKILL_ROOT / "scripts" / "build_static_map.py"), str(SOURCE), *map(str, arguments)],
                              capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})

    def test_the_command_reports_reads_and_leaves_the_fetched_files_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            page, report, todo, copy = (Path(directory, name) for name in ("map.html", "uses.json", "todo.json", "copy"))
            done = self.run_command(page, "--external-uses", report)
            self.assertIn("7 of 7 external packages were not read", done.stdout)
            content = json.loads(report.read_text())
            self.assertEqual(sorted(content), ["packages", "repositories", "unresolved"])
            self.assertEqual([item["name"] for item in content["repositories"]], ["drivers/acme_lidar", "common_interfaces"])
            shutil.copytree(FETCHED, copy)
            before = {path: path.stat().st_mtime_ns for path in copy.rglob("*")}
            done = self.run_command(page, "--external-sources", copy, "--undescribed", todo)
            self.assertIn("5 of 7 external packages were not read", done.stdout)
            self.assertEqual(before, {path: path.stat().st_mtime_ns for path in copy.rglob("*")})
            self.assertIn("external:acme_lidar/src/lidar_node.cpp", [item["path"] for item in json.loads(todo.read_text())])
            graph = json.loads(page.read_text().split('type="application/json">')[1].split("</script>")[0])
            self.assertIn(GEOMETRY + "/msg/Twist.msg#L1", json.dumps(graph["interfaces"]))
            self.assertNotIn(str(copy), page.read_text())

    def test_bad_input_gives_a_message_and_no_page(self):
        with tempfile.TemporaryDirectory() as directory:
            page = Path(directory, "map.html")
            done = self.run_command(page, "--external-sources", Path(directory, "missing"))
            self.assertEqual((done.returncode, page.exists()), (2, False))
            self.assertIn("cannot read", done.stderr)
            self.assertNotIn("Traceback", done.stderr)


class LaunchViewTests(unittest.TestCase):
    def test_view_joins_the_nodes_of_external_launch_files(self):
        view, = builder.extract(SOURCE, FETCHED)["launch_views"]
        self.assertEqual(view["files"], ["patrol/launch/patrol.launch.py", "external:acme_lidar/launch/lidar.launch.py"])
        names = {node["id"]: node["name"] for node in view["nodes"]}
        ends = [(names[item["node"]], item["name"]) for item in view["endpoints"] if item["source"].startswith("acme_lidar")]
        self.assertEqual(ends, [("/front_lidar", "/scan"), ("/lidar", "/scan")])
        self.assertEqual([item["name"] for item in view["connections"]], ["/scan", "/scan"])


@unittest.skipUnless(viewer.BROWSER, "no Chrome or Chromium is installed")
class PageTests(unittest.TestCase):
    drive = viewer.BrowserTests.drive

    def test_external_parts_are_marked_and_link_to_the_pinned_revision(self):
        result = self.drive("""const link = (kind, name) => [...document.querySelectorAll(`#details [data-select=${kind}]`)]
              .find(e => e.textContent.includes(name));
            openView(''); const node = item('node', 'acme_lidar/LidarNode');
            const box = node.textContent, label = node.getAttribute('aria-label');
            click(node); const details = text('#details'), hrefs = [...document.querySelectorAll('#details a')].map(e => [e.href, e.rel]);
            click(one('nav [data-select=external]')); const index = text('#details');
            click(link('package', 'acme_lidar')); const lidar = text('#details');
            click(one('nav [data-select=external]')); click(link('package', 'geometry_msgs')); const geometry = text('#details');
            click(one('nav [data-select=external]')); click(link('package', 'nav2_bringup')); const unread = text('#details');
            const dimmed = one('#canvas').classList.contains('dimmed');
            type('msg/Twist'); const search = text('#results');
            type('LidarNode'); const nodes = text('#results');
            return {box, label, details, hrefs, index, lidar, geometry, unread, dimmed, search, nodes};""", builder.extract(SOURCE, FETCHED))
        self.assertIn("acme_lidar · external", result["box"])
        self.assertIn("external", result["label"])
        self.assertIn("Node external", result["details"])
        self.assertIn([LIDAR + "/src/lidar_node.cpp#L6", "noopener noreferrer"], result["hrefs"])
        self.assertIn("nav2_bringup external, not read", result["index"])
        self.assertIn("versions conflict", result["index"])
        self.assertIn("LaunchConfiguration('extra')", result["index"])
        self.assertIn("common_interfaces", result["index"])
        for part in ("These declarations do not agree", "= 2.0.0", "2.1.0", "deps.repos:2", "2" * 40, "patrol/launch/patrol.launch.py:16"):
            self.assertIn(part, result["lidar"])
        self.assertIn("Vector3 linear", result["geometry"])
        self.assertIn("geometry_msgs/msg/Point32 interface not found in the files that were read", result["geometry"])
        self.assertIn("External, not read", result["unread"])
        self.assertFalse(result["dimmed"])
        self.assertIn("geometry_msgs external", result["search"])
        self.assertIn("LidarNode acme_lidar external", result["nodes"])

    def test_launch_files_and_connections_lead_to_the_external_package(self):
        result = self.drive("""const link = (kind, name) => [...document.querySelectorAll(`#details [data-select=${kind}]`)]
              .find(e => e.textContent.includes(name));
            openView(''); click(one('nav [data-select=launch]')); click(link('launch-file', 'patrol.launch.py')); const file = text('#details');
            click(link('instance', 'front_lidar')); const instance = text('#details');
            click(item('channel', 'topic /scan')); click(link('connection', 'acme')); const connection = text('#details');
            return {file, instance, connection};""", builder.extract(SOURCE, FETCHED))
        self.assertIn("nav2_bringup external, not read", result["file"])
        self.assertIn("external:acme_lidar/launch/lidar.launch.py", result["file"])
        self.assertIn("External packageacme_lidar external", re.sub(r"\s+", " ", result["instance"]).replace("package acme", "packageacme"))
        self.assertIn("sensor_msgs external, not read", result["connection"])

    def test_hostile_text_stays_text_and_only_web_links_are_links(self):
        hostile = "</script><img src=x onerror=alert(1)>"
        graph = builder.extract(SOURCE, FETCHED)
        lidar = next(package for package in graph["external_packages"] if package["name"] == "acme_lidar")
        lidar["source"].update(url="javascript:alert(1)", package_url='https://e.org/"onclick="alert(1)', version=hostile)
        lidar["uses"][0].update(name=hostile, note=hostile, kind=hostile)
        lidar["uses"][0]["places"][0]["url"] = "javascript:alert(1)"
        lidar["versions"][0].update(url="data:text/html,x", version=hostile, expression=hostile, kind=hostile)
        graph["external_unresolved"][0].update(kind=hostile, expression=hostile)
        graph["dependency_repositories"][0].update(name=hostile)
        result = self.drive("""const bad = [];
            for (const [kind, key] of [['external', ''], ['package', 'acme_lidar']]) {
              choose(kind, key);
              bad.push(...[...document.querySelectorAll('#details a')].filter(e => !/^(https?|file):/.test(e.href)).map(e => e.href));
              bad.push(...[...document.querySelectorAll('#details img, #details [onclick]')].map(e => e.outerHTML));
            }
            return {bad, text: text('#details')};""", graph)
        self.assertEqual(result["bad"], [])
        self.assertIn("<img src=x", result["text"])


if __name__ == "__main__":
    unittest.main()
