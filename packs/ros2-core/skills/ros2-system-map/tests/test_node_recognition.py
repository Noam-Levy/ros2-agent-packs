import sys
import unittest
from pathlib import Path


sys.path[:0] = [str(Path(__file__).parents[1] / "scripts"), str(Path(__file__).parent)]

from test_node_identity import extract, topics  # noqa: E402


class OwnNodeClassTests(unittest.TestCase):
    def nodes(self, files):
        return sorted(topics(extract(files)))

    def test_cpp_class_with_the_name_of_a_ros_base(self):
        for name in ("Node", "LifecycleNode"):
            own = f"namespace planner {{ class {name} {{}}; class SearchNode : public {name} {{}}; }}"
            ros = f"namespace rover {{ class Talker : public {name} {{}}; }}"
            with self.subTest(name):
                self.assertEqual(self.nodes({"p/a.cpp": own}), [])
                self.assertEqual(self.nodes({"p/a.hpp": f"namespace planner {{ class {name} {{}}; }}", "p/b.cpp":
                                 f'#include "a.hpp"\nnamespace planner::fast {{ class SearchNode : public {name} {{}}; }}'}), [])
                self.assertEqual(self.nodes({"p/a.hpp": f"namespace planner {{ class {name} {{}}; }}", "p/b.cpp":
                                 f'#include "a.hpp"\nusing planner::{name};\nclass SearchNode : public {name} {{}};'}), [])
                # A class in a namespace that the file does not open cannot be the base.
                self.assertEqual(self.nodes({"p/a.cpp": f"using rclcpp::{name};\n{own}\n{ros}"}), ["p/Talker"])
                self.assertEqual(self.nodes({"p/a.cpp": own, "p/b.cpp": f"using namespace rclcpp;\n{ros}"}), ["p/Talker"])
                self.assertEqual(self.nodes({"p/a.cpp": f"using rclcpp::{name};\nclass Talker : public {name} {{}};"}), ["p/Talker"])
                self.assertEqual(self.nodes({"p/a.cpp": f"namespace x {{ class {name} : public rclcpp::Node {{}};"
                                                        f" class Talker : public {name} {{}}; }}"}), [f"p/{name}", "p/Talker"])

    def test_python_class_with_the_name_of_a_ros_base(self):
        use = "class Search(Node):\n    pass\n"
        for text in ("class Node:\n    pass\n", "from rclpy.node import *\nclass Node:\n    pass\n",
                     "from rclpy.node import Node\nclass Node:\n    pass\n", "from p.tree import Node\n", "from .tree import Node\n"):
            with self.subTest(text):
                self.assertEqual(self.nodes({"p/p/a.py": text + use, "p/p/tree.py": "class Node:\n    pass\n"}), [])
        self.assertEqual(self.nodes({"p/a.py": "from rclpy.node import Node\nclass Node(Node):\n    pass\n" + use}), ["p/Node", "p/Search"])
        optional = "try:\n    from rclpy.node import Node\nexcept ImportError:\n    class Node:\n        pass\n"
        self.assertEqual(self.nodes({"p/a.py": optional + use}), ["p/Search"])


class LiteralNodeTests(unittest.TestCase):
    def test_python_nodes_that_are_not_assigned(self):
        graph = extract({"p/a.py": """import rclpy
def main():
    with rclpy.create_node('w1') as node:
        node.create_publisher(String, 'one', 1)
    ex.add_node(rclpy.create_node('w2'))
    third = rclpy.create_node(node_name='w3')
    third.create_publisher(String, 'three', 1)
    ex.create_publisher(String, 'unknown', 1)
def make():
    return rclpy.create_node('w4')
class A:
    nodes = [rclpy.create_node('w5')]
"""})
        self.assertEqual(topics(graph), {"p/w1": {"one"}, "p/w2": set(), "p/w3": {"three"}, "p/w4": set(), "p/w5": set()})
        self.assertEqual([e["name"] for e in graph["unattributed"]], ["unknown"])

    def test_cpp_nodes_that_are_not_assigned(self):
        graph = extract({"p/a.cpp": """int main() {
  exec.add_node(std::make_shared<rclcpp::Node>("c1"));
  exec->create_publisher<A>("unknown", 1);
  std::shared_ptr<rclcpp::Node> n2(new rclcpp::Node("c2"));
  n2->create_publisher<A>("two", 1);
  rclcpp::Node::SharedPtr n3{std::make_shared<rclcpp::Node>("c3", "/ns")};
  n3->create_publisher<A>("three", 1);
  auto n4 = rclcpp::Node("c4");
  n4.create_publisher<A>("four", 1);
  Wrapper wrapper(std::make_shared<rclcpp::Node>("c5"));
  wrapper.create_publisher<A>("wrapped", 1);
}
rclcpp::Node::SharedPtr make() { return std::make_shared<rclcpp::Node>("c6"); }
"""})
        self.assertEqual(topics(graph), {"p/c1": set(), "p/c2": {"two"}, "p/c3": {"three"}, "p/c4": {"four"}, "p/c5": set(), "p/c6": set()})
        self.assertEqual(sorted(e["name"] for e in graph["unattributed"]), ["unknown", "wrapped"])

    def test_cpp_member_initializer(self):
        graph = extract({"p/a.cpp": """class Holder { public:
  Holder() : size_{1}, node_(std::make_shared<rclcpp::Node>("held")), helper_(std::make_shared<rclcpp::Node>("given")) {
    node_->create_publisher<A>("one", 1); helper_.create_publisher<A>("helped", 1); }
  rclcpp::Node::SharedPtr node_; Helper helper_; };
class Other { void go() { node_->create_publisher<A>("other", 1); } rclcpp::Node::SharedPtr node_; };
class Base : public rclcpp::Node { Base() : rclcpp::Node("not_a_second_node") { } };
""", "p/far.hpp": "class Far { Far(); std::shared_ptr<rclcpp::Node> node_; Helper helper_; NodeWrapper wrapper_; };",
                         "p/c.cpp": """#include "far.hpp"
Far::Far(int) : helper_(std::make_shared<rclcpp::Node>("h")), wrapper_(std::make_shared<rclcpp::Node>("w")),
  hidden_(std::make_shared<rclcpp::Node>("u")) {
  helper_.create_publisher<A>("on_helper", 1); wrapper_.create_publisher<A>("on_wrapper", 1);
  hidden_->create_publisher<A>("on_hidden", 1); }""",
                         "p/b.cpp": '#include "far.hpp"\nFar::Far() : node_{std::make_shared<rclcpp::Node>("far")} { }\nvoid Far::go() { node_->create_publisher<A>("far_topic", 1); }'})
        self.assertEqual(topics(graph), {"p/held": {"one"}, "p/given": set(), "p/Base": set(), "p/far": {"far_topic"},
                                         "p/h": set(), "p/w": set(), "p/u": set()})
        self.assertEqual(sorted(e["name"] for e in graph["unattributed"]), ["helped", "on_helper", "on_hidden", "on_wrapper", "other"])


if __name__ == "__main__":
    unittest.main()
