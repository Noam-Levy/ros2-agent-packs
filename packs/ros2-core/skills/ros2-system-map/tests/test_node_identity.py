import re
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(SKILL_ROOT / "scripts"), str(Path(__file__).parent)]

import build_static_map as builder  # noqa: E402
import test_viewer_browser as viewer  # noqa: E402


MANIFEST = {"p/package.xml": "<package><name>p</name></package>"}
PY_NODE = """from rclpy.node import Node
class Talker(Node):
    def __init__(self):
        self.make('%s')
    def make(self, name):
        self.create_publisher(String, name, 1)
"""
CPP_NODE = 'class Talker : public rclcpp::Node { Talker() { create_publisher<A>("%s", 1); } };'


def extract(files):
    with tempfile.TemporaryDirectory() as directory:
        for name, text in {**MANIFEST, **files}.items():
            path = Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return builder.extract(Path(directory))


def topics(graph):
    found = {node["id"]: set() for node in graph["nodes"]}
    for endpoint in graph["endpoints"]:
        found[endpoint["node"]].add(endpoint["name"] or endpoint["name_expression"])
    return found


class SameNameTests(unittest.TestCase):
    def test_same_name_in_two_files_gives_two_nodes_with_their_own_endpoints(self):
        for suffix, text in ((".py", PY_NODE), (".cpp", CPP_NODE)):
            with self.subTest(suffix):
                graph = extract({f"p/src/a{suffix}": text % "a", f"p/src/b{suffix}": text % "b",
                                 "p/src/other.py": PY_NODE.replace("Talker", "Other") % "c"})
                self.assertEqual(topics(graph), {f"p/Talker@src/a{suffix}": {"a"}, f"p/Talker@src/b{suffix}": {"b"},
                                                 "p/Other": {"c"}})
                self.assertEqual([(n["name"], n["file"]) for n in graph["nodes"]],
                                 [("Other", None), ("Talker", f"src/a{suffix}"), ("Talker", f"src/b{suffix}")])
                self.assertFalse(graph["unattributed"])

    def test_nodes_without_a_class_follow_the_same_rule(self):
        text = "import rclpy\ndef main():\n    node = rclpy.create_node('talker')\n    node.create_publisher(String, '%s', 1)\n"
        graph = extract({"p/a.py": text % "a", "p/b.py": text % "b"})
        self.assertEqual(topics(graph), {"p/talker@a.py": {"a"}, "p/talker@b.py": {"b"}})

    def test_a_class_that_is_not_a_node_does_not_become_one(self):
        graph = extract({"p/a.cpp": CPP_NODE % "a", "p/b.cpp": "class Talker { void go() { } };"})
        self.assertEqual(topics(graph), {"p/Talker": {"a"}})
        self.assertEqual([s["node"] for s in graph["symbols"] if s["kind"] == "class"], ["p/Talker", None])

    def test_a_class_in_a_header_and_its_implementation_are_one_node(self):
        header = "class Talker : public rclcpp::Node { Talker(); void make(std::string name); };"
        source = '#include "%s"\nTalker::Talker() { make("%s"); }\n' \
                 'void Talker::make(std::string name) { create_publisher<A>(name, 1); }'
        graph = extract({"p/include/p/talker.hpp": header, "p/src/talker.cpp": source % ("p/talker.hpp", "a")})
        self.assertEqual(topics(graph), {"p/Talker": {"a"}})

        # The include chain shows which of two headers a source file implements.
        graph = extract({"p/include/p/one/talker.hpp": header, "p/src/one.cpp": source % ("p/one/talker.hpp", "a"),
                         "p/src/two/talker.hpp": header, "p/src/two/all.hpp": '#include "talker.hpp"\n',
                         "p/src/two/two.cpp": source % ("all.hpp", "b")})
        one, two = "p/Talker@include/p/one/talker.hpp", "p/Talker@src/two/talker.hpp"
        self.assertEqual(topics(graph), {one: {"a"}, two: {"b"}})
        parents = {s["id"]: s["parent"] for s in graph["symbols"]}
        self.assertEqual(parents["p/src/two/two.cpp::Talker::make"], "p/src/two/talker.hpp::Talker")

    def test_an_implementation_that_could_belong_to_two_classes_stays_without_a_node(self):
        header = "class Talker : public rclcpp::Node { Talker(); };"
        graph = extract({"p/a.hpp": header, "p/b.hpp": header,
                         "p/c.cpp": 'Talker::Talker() { create_publisher<A>("c", 1); }'})
        self.assertEqual(topics(graph), {"p/Talker@a.hpp": set(), "p/Talker@b.hpp": set()})
        self.assertEqual([e["name"] for e in graph["unattributed"]], ["c"])

    def test_bases_with_one_name_keep_their_own_helpers(self):
        base = PY_NODE.replace("        self.make('%s')\n", "        super().__init__('x')\n").replace("Talker", "Base")
        user = "from %s import Base\nclass %s(Base):\n    def go(self):\n        self.make('%s')\n"
        graph = extract({"p/p/a/base.py": base, "p/p/b/base.py": base.replace("String", "Other"),
                         "p/p/a/user.py": user % (".base", "UserA", "a"), "p/p/b/user.py": user % ("p.b.base", "UserB", "b")})
        self.assertEqual({(e["node"], e["name"], e["interface"]) for e in graph["endpoints"] if e["name"]},
                         {("p/UserA", "a", "String"), ("p/UserB", "b", "Other")})
        self.assertEqual(len([e for e in graph["endpoints"] if e["name"]]), 2)

    def test_a_class_that_extends_a_class_with_its_own_name(self):
        graph = extract({"p/base.py": PY_NODE % "a", "p/user.py": "import p.base\nclass Talker(p.base.Talker):\n    pass\n"})
        self.assertEqual(topics(graph), {"p/Talker@base.py": {"a"}, "p/Talker@user.py": set()})

    def test_two_packages_with_one_name_do_not_share_an_id(self):
        graph = extract({"copy/package.xml": MANIFEST["p/package.xml"], "p/a.py": PY_NODE % "a", "copy/a.py": PY_NODE % "b"})
        self.assertEqual(topics(graph), {"p/Talker@p/a.py": {"a"}, "p/Talker@copy/a.py": {"b"}})


class InstanceTests(unittest.TestCase):
    LAUNCH = '<launch><node pkg="p" exec="a"/><node pkg="p" exec="b"/></launch>'

    def test_an_executable_leads_to_the_node_in_its_own_file(self):
        main = CPP_NODE + "\nint main() { rclcpp::spin(std::make_shared<Talker>()); }"
        graph = extract({"p/a.cpp": main % "a", "p/b.cpp": main % "b", "p/x.launch.xml": self.LAUNCH,
                         "p/CMakeLists.txt": "add_executable(a a.cpp)\nadd_executable(b b.cpp)"})
        self.assertEqual([i["implementations"] for i in graph["instances"]], [["p/Talker@a.cpp"], ["p/Talker@b.cpp"]])

    def test_a_component_leads_to_the_class_that_its_file_registers(self):
        launch = '<launch><node_container pkg="c" exec="c" name="c"><composable_node pkg="p" plugin="Talker"/></node_container></launch>'
        register = "\nRCLCPP_COMPONENTS_REGISTER_NODE(Talker)"
        files = {"p/a.cpp": CPP_NODE % "a" + register, "p/b.cpp": CPP_NODE % "b", "p/x.launch.xml": launch}

        def plugin(graph):
            return next(i for i in graph["instances"] if i["plugin"])
        self.assertEqual(plugin(extract(files))["implementations"], ["p/Talker@a.cpp"])
        both = plugin(extract({**files, "p/b.cpp": files["p/b.cpp"] + register}))
        self.assertEqual(both["implementations"], [])
        self.assertIn("more than one", both["implementation_note"])


class PageTests(unittest.TestCase):
    graph = property(lambda self: extract({"p/src/a.py": PY_NODE % "a", "p/src/b.py": PY_NODE % "b"}))

    def test_the_canvas_tells_the_nodes_apart_by_file(self):
        labels = re.findall(r'data-select="node"[^>]*aria-label="([^"]*)"', builder.render(self.graph))
        self.assertEqual(labels, ["Node Talker, src/a.py, package p", "Node Talker, src/b.py, package p"])

    @unittest.skipUnless(viewer.BROWSER, "no Chrome or Chromium is installed")
    def test_lists_search_and_details_show_the_file(self):
        result = viewer.BrowserTests.drive(self, """
            choose('package', 'p'); const list = text('#details');
            type('talker'); const found = text('#results');
            choose('node', 'p/Talker@src/b.py'); return {list, found, title: text('#details h2'), node: text('#details')};""", self.graph)
        for part in ("Talker (src/a.py)", "Talker (src/b.py)"):
            self.assertIn(part, result["list"])
            self.assertIn(part, result["found"])
        self.assertEqual(result["title"], "Talker (src/b.py)")
        self.assertNotIn("a.py", result["node"])


if __name__ == "__main__":
    unittest.main()
