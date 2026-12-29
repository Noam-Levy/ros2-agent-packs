import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import build_static_map as builder  # noqa: E402


NODE = 'class %s : public rclcpp::Node { %s() { create_publisher<A>("chat", 1); } };\n'
PY_NODE = "from rclpy.node import Node\nclass %s(Node):\n    pass\n"
GTEST = '#include "gtest/gtest.h"\nTEST(A, works) { }\n'


def manifest(name):
    return f"<package><name>{name}</name></package>"


def write(root, files):
    for name, text in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def extract(files, selected="."):
    """Return the graph of the selected folder and the warnings."""
    with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()) as errors:
        write(directory, files)
        return builder.extract((Path(directory) / selected).resolve()), errors.getvalue()


def names(graph):
    return sorted(node["name"] for node in graph["nodes"])


class TestCodeTests(unittest.TestCase):
    def test_test_directories_give_nothing(self):
        launch = '<launch><node pkg="p" exec="x"/></launch>'
        kept = {"p/package.xml": manifest("p"), "p/src/a.cpp": NODE % ("A", "A"), "p/launch/a.launch.xml": launch}
        graph, errors = extract({**kept, "p/test/b.cpp": NODE % ("B", "B"), "p/tests/deep/c.py": PY_NODE % "C",
                                 "p/test/b.launch.xml": launch, "p/test/B.msg": "int32 x\n",
                                 "p/test/fixture/package.xml": manifest("fixture"), "p/test/fixture/d.py": PY_NODE % "D"})
        self.assertEqual(graph, extract(kept)[0])
        self.assertEqual((names(graph), graph["packages"], len(graph["instances"]), errors), (["A"], ["p"], 1, ""))

    def test_test_files_are_recognized_by_name_and_content(self):
        for name, text in {
                "a_test.cpp": '#include <gmock/gmock.h>\nint main() { }\n', "suite.cpp": GTEST, "a_test.py": "import pytest\n",
                "test_a.py": "def test_it():\n    assert True\n", "conftest.py": "", "b_test.cpp": '#include "fixture.hpp"\nTEST_F(A, b) { }\n',
                "test_b.py": "import os, unittest\n", "mock_arm.hpp": '#include <gmock/gmock.h>\nclass M {\n  MOCK_METHOD(int, x, ());\n};\n', "a_launch.test.py": "import launch_testing\n",
                "check.py": "def generate_test_description():\n    pass\n"}.items():
            with self.subTest(name):
                extra = NODE % ("B", "B") if name.endswith("pp") else PY_NODE % "B"
                self.assertEqual(names(extract({"p/package.xml": manifest("p"), f"p/src/{name}": text + extra})[0]), [])

    def test_production_code_with_a_similar_name_stays(self):
        files = {"src/latest.cpp": NODE % ("Latest", "Latest"), "src/test_bench_driver.cpp": NODE % ("Bench", "Bench"),
                 "src/imu_self_test.cpp": NODE % ("SelfTest", "SelfTest"), "test_bench/driver.py": PY_NODE % "Driver",
                 "test_bench/test_motor.py": PY_NODE % "Motor", "contest/a.py": PY_NODE % "Contest",
                 "x/self_test.py": PY_NODE % "Check" + "def test_motor():\n    pass\ndef main():\n    test_motor()\n",
                 "src/friend.hpp": "#include <gtest/gtest_prod.h>\n" + NODE % ("Friend", "Friend"),
                 "src/bench.cpp": '#include "gtest/gtest.h"\nBENCHMARK(x);\n' + NODE % ("Speed", "Speed")}
        graph, _ = extract({"p/package.xml": manifest("demo_nodes_cpp"), **{f"p/{name}": text for name, text in files.items()}})
        self.assertEqual(names(graph), sorted(["Latest", "Check", "Bench", "SelfTest", "Driver", "Motor", "Contest", "Friend", "Speed"]))

    def test_packages_made_for_tests(self):
        source = {"src/a.cpp": NODE % ("A", "A")}
        tested = "if(BUILD_TESTING)\n  add_executable(a src/a.cpp)\nelse()\n  message(x)\nendif()\n"
        built = "add_executable(a src/a.cpp)\nif(BUILD_TESTING)\n  add_subdirectory(test)\nendif()\n"
        python = {"setup.py": "", "x/__init__.py": "", "x/hello_test.py": "import pytest\n"}
        for name, files, expected in (
                ("robot_system_tests", source, []), ("test_robot", {**source, "CMakeLists.txt": tested}, []),
                ("test_robot", {**source, "CMakeLists.txt": built}, ["A"]), ("robot", {**source, "CMakeLists.txt": tested}, ["A"]),
                ("motor_test", {**source, "CMakeLists.txt": "project(x)\nadd_motor_node(a src/a.cpp)\n" + tested}, ["A"]),
                ("self_test", {**source, "CMakeLists.txt": built}, ["A"]), ("test_bench_driver", source, ["A"]),
                ("test_robot", {**source, "CMakeLists.txt": built.replace("BUILD_TESTING", "NOT BUILD_TESTING")}, ["A"]),
                ("launch_testing_examples", python, []), ("test_bench", {**python, "x/a.py": PY_NODE % "A"}, ["A"])):
            with self.subTest(name, files=sorted(files)):
                graph, _ = extract({"q/package.xml": manifest("q"), "p/package.xml": manifest(name),
                                    **{f"p/{path}": text for path, text in files.items()}})
                self.assertEqual((names(graph), name in graph["packages"]), (expected, bool(expected)))

    def test_a_selected_root_is_read_even_when_it_is_test_code(self):
        files = {"tests/robot_tests/package.xml": manifest("robot_tests"), "tests/robot_tests/src/a.cpp": NODE % ("A", "A") + GTEST,
                 "tests/ws/p/package.xml": manifest("p"), "tests/ws/p/b.py": PY_NODE % "B",
                 "tests/ws/p/test/fake/c.py": PY_NODE % "C"}
        for selected, expected in (("tests", ["A", "B", "C"]), ("tests/robot_tests", ["A"]), ("tests/robot_tests/src", ["A"]),
                                   ("tests/ws", ["B"]), ("tests/ws/p/test", ["C"]), ("tests/ws/p/test/fake", ["C"])):
            with self.subTest(selected):
                self.assertEqual(names(extract(files, selected)[0]), expected)


class LeftOutDefinitionTests(unittest.TestCase):
    """Production code that uses a definition from test code does not get a different definition."""

    def test_cpp(self):
        used = """#include "names.hpp"
class A : public rclcpp::Node { A() { create_publisher<Text>(kTopic, kQos); } };
class C : public Base { C() { create_publisher<std_msgs::msg::String>("c", 1); } };"""
        other = """constexpr char kTopic[] = "wrong"; const rclcpp::QoS kQos(7); using Text = std_msgs::msg::String;
class Base : public rclcpp::Node { };"""
        files = {"p/package.xml": manifest("p"), "p/src/a.cpp": used, "p/test/names.hpp": other.replace("wrong", "right"),
                 "p/include/p/other.hpp": other}
        graph, errors = extract(files)
        self.assertEqual(names(graph), ["A", "Base"])
        endpoint, = graph["endpoints"]
        self.assertEqual((endpoint["name"], endpoint["name_expression"], endpoint["interface_type"], endpoint["interface"]),
                         (None, "kTopic", None, "Text"))
        self.assertEqual(endpoint["qos"]["settings"]["depth"]["provenance"], "unknown")
        self.assertEqual([item["name"] for item in graph["unattributed"]], ["c"])
        self.assertEqual([s["bases"] for s in graph["symbols"] if s["name"] == "C"], [[{"name": "Base", "symbol": None}]])
        self.assertIn("a.cpp can use", errors)
        self.assertIn("names.hpp, which is test code", errors)
        dotted = {**files, "p/src/a.cpp": used.replace("names.hpp", "./test/names.hpp"), "p/src/test/names.hpp": files["p/test/names.hpp"]}
        self.assertEqual(extract(dotted)[0]["endpoints"][0]["name"], None)
        # An include that can also mean a file of the boundary.
        self.assertEqual(extract({**files, "p/src/tools/names.hpp": ""})[0]["endpoints"][0]["name"], None)
        # Through a header, and with the file in the boundary.
        chain = {**files, "p/src/a.cpp": used.replace("names.hpp", "all.hpp"), "p/src/all.hpp": '#include "names.hpp"\n'}
        self.assertEqual(extract(chain)[0]["endpoints"][0]["name"], None)
        chain["p/src/names.hpp"] = chain.pop("p/test/names.hpp").replace("right", "wrong")
        self.assertEqual([e["name"] for e in extract(chain)[0]["endpoints"]], ["wrong", "c"])

    def test_python(self):
        user = "from p.test.base import Base\nclass A(Base):\n    def go(self):\n        self.create_publisher(X, 'a', 1)\n"
        graph, errors = extract({"p/package.xml": manifest("p"), "p/p/a.py": user, "p/p/test/base.py": PY_NODE % "Base",
                                 "p/p/base.py": PY_NODE % "Base"})
        self.assertEqual((names(graph), [e["name"] for e in graph["unattributed"]]), (["Base"], ["a"]))
        self.assertIn("base.py, which is test code", errors)

    def test_an_interface_from_test_code_is_external(self):
        text = "from p.msg import B\n" + PY_NODE.replace("pass", "def go(self): self.create_publisher(B, 'b', 1)") % "A"
        graph, _ = extract({"p/package.xml": manifest("p"), "p/a.py": text, "p/test/msg/B.msg": "int32 x\n"})
        self.assertEqual(graph["interfaces"], [{"name": "p/msg/B", "external": True, "definitions": []}])


if __name__ == "__main__":
    unittest.main()
