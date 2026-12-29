"""Services, actions, interface definitions, QoS settings and findings."""

import unittest

from test_static_map import CPP, NODE, builder, extract_sources


def endpoints(graph):
    return {(e["kind"], e["role"], e["name"], e["node"].split("/")[1]) for e in graph["endpoints"]}


def links(graph):
    by_id = {e["id"]: e for e in graph["endpoints"]}
    return [(c["kind"], c["name"], by_id[c["source"]]["role"], by_id[c["target"]]["role"]) for c in graph["connections"]]


class ServiceAndActionTests(unittest.TestCase):
    def test_service_connection_goes_from_client_to_server(self):
        graph = extract_sources({
            "server.cpp": "class S : public rclcpp::Node {\n"
                          '  S() : Node("s") { srv_ = create_service<example_interfaces::srv::AddTwoInts>("add", cb); }\n};',
            "client.py": NODE + "from example_interfaces.srv import AddTwoInts\n"
                                "class C(Node):\n  def f(self): self.create_client(AddTwoInts, '/add')\n",
        })
        self.assertEqual(endpoints(graph), {("service", "server", "add", "S"), ("service", "client", "/add", "C")})
        self.assertEqual(links(graph), [("service", "/add", "client", "server")])

    def test_action_connection_goes_from_client_to_server(self):
        graph = extract_sources({
            "server.cpp": CPP % """A() {
    a_ = rclcpp_action::create_server<my_pkg::action::Move>(this, "move", goal, cancel, accepted);
    b_ = rclcpp_action::create_server<my_pkg::action::Move>(
      this->get_node_base_interface(), get_node_clock_interface(), get_node_logging_interface(),
      get_node_waitables_interface(), "dock", goal, cancel, accepted);
  }""",
            "client.py": NODE + "import rclpy.action\nfrom rclpy.action import ActionClient as Client\n"
                                "class C(Node):\n  def f(self): Client(self, Move, 'move'); "
                                "rclpy.action.ActionClient(node=self, action_type=Move, action_name='dock')\n",
        })
        self.assertEqual(endpoints(graph), {
            ("action", "server", "move", "A"), ("action", "server", "dock", "A"),
            ("action", "client", "move", "C"), ("action", "client", "dock", "C")})
        self.assertEqual(links(graph), [("action", "/dock", "client", "server"), ("action", "/move", "client", "server")])

    def test_kinds_with_one_name_do_not_connect(self):
        graph = extract_sources({"n.py": NODE + """
from rclpy.action import ActionServer
class A(Node):
  def f(self): self.create_client(S, 'x'); self.create_publisher(M, 'x', 10)
class B(Node):
  def f(self): ActionServer(self, S, 'x', run)
"""})
        self.assertEqual(len(graph["endpoints"]), 3)
        self.assertEqual(graph["connections"], [])

    def test_services_and_actions_follow_helpers_constants_and_node_variables(self):
        graph = extract_sources({
            "a.cpp": """const char kReset[] = "/reset";
void offer(rclcpp::Node * node, const std::string & name) { node->create_service<S>(name, cb); }
class A : public rclcpp::Node {
  A() { offer(this, kReset); dial("/go"); create_client<S>(name_); }
  void dial(const std::string & name) { rclcpp_action::create_client<G>(this, name); }
};
int main() { auto n = rclcpp::Node::make_shared("tool"); n->create_client<S>("/reset"); }
class Plugin { void f() { node_->create_client<S>("/plugin"); } };""",
            "b.py": """import rclpy
from rclpy.action import ActionServer
GO = '/go'
def main():
  node = rclpy.create_node('py')
  ActionServer(node, G, GO, run)
def offer(node, name): node.create_service(S, name, cb)
def other(node): offer(node, '/x')
session.create_client('s3', 'eu')
""",
        })
        self.assertEqual(endpoints(graph), {
            ("service", "server", "/reset", "A"), ("action", "client", "/go", "A"), ("service", "client", None, "A"),
            ("service", "client", "/reset", "tool"), ("action", "server", "/go", "py")})
        self.assertEqual({(e["kind"], e["role"], e["name"]) for e in graph["unattributed"]},
                         {("service", "client", "/plugin"), ("service", "server", "/x")})

    def test_page_names_the_kind_of_each_connection(self):
        page = builder.render(extract_sources({"n.py": NODE + """
class A(Node):
  def f(self): self.create_client(S, 'x')
class B(Node):
  def f(self): self.create_service(S, 'x', cb)
"""}))
        self.assertRegex(page, r'aria-label="Service /x: \S+/A to \S+/B')


def package(name):
    return f"<package><name>{name}</name></package>"


def interface_types(graph):
    return {e["name"]: e["interface_type"] for e in graph["endpoints"]}


class InterfaceTests(unittest.TestCase):
    def test_definitions_inside_the_source_boundary_have_content_and_evidence(self):
        graph = extract_sources({
            "robot_msgs/package.xml": package("robot_msgs"),
            "robot_msgs/msg/Status.msg": "# battery\nfloat32 volts\n",
            "robot_msgs/srv/Reset.srv": "---\nbool ok\n",
            "robot_msgs/action/Dock.action": "---\n---\nfloat32 distance\n",
            "app/package.xml": package("app"),
            "app/a.cpp": CPP % """A() {
    create_publisher<robot_msgs::msg::Status>("/status", 10);
    create_publisher<std_msgs::msg::String>("/text", 10);
  }""",
        })
        interfaces = {item["name"]: item for item in graph["interfaces"]}
        self.assertEqual(sorted(interfaces), ["robot_msgs/action/Dock", "robot_msgs/msg/Status", "robot_msgs/srv/Reset",
                                              "std_msgs/msg/String"])
        status = interfaces["robot_msgs/msg/Status"]
        self.assertFalse(status["external"])
        self.assertEqual(status["definitions"], [{"content": "# battery\nfloat32 volts\n",
                                                  "evidence": {"path": "robot_msgs/msg/Status.msg", "line": 1}}])
        self.assertEqual(interfaces["std_msgs/msg/String"],
                         {"name": "std_msgs/msg/String", "external": True, "definitions": []})
        self.assertIn("robot_msgs", graph["packages"])

    def test_cpp_interface_names_are_normalised_through_aliases(self):
        graph = extract_sources({
            "p/package.xml": package("p"),
            "p/a.hpp": """using std_msgs::msg::Int32;
class A : public rclcpp::Node { using Member = nav_msgs::msg::Path; };
class B : public rclcpp::Node { using Member = nav_msgs::msg::Odometry; };""",
            "p/a.cpp": """typedef std_msgs::msg::Bool Flag;
using Text = ::std_msgs::msg::String;
using Again = Text;
A::A() {
  using Local = std_msgs::msg::Empty;
  create_publisher<Flag>("flag", 1); create_publisher<Again>("text", 1); create_publisher<Int32>("int", 1);
  create_publisher<Member>("path", 1); create_publisher<Local>("local", 1); create_publisher<Missing>("missing", 1);
}
B::B() { create_publisher<Member>("odometry", 1); create_publisher<Local>("not_here", 1); }
""",
        })
        self.assertEqual(interface_types(graph), {
            "flag": "std_msgs/msg/Bool", "text": "std_msgs/msg/String", "int": "std_msgs/msg/Int32",
            "path": "nav_msgs/msg/Path", "local": "std_msgs/msg/Empty", "missing": None,
            "odometry": "nav_msgs/msg/Odometry", "not_here": None})
        self.assertIn("Missing", {e["interface"] for e in graph["endpoints"]})

    def test_ambiguous_cpp_aliases_and_template_parameters_stay_unknown(self):
        graph = extract_sources({"a.cpp": """
#ifdef X
using T = std_msgs::msg::Bool;
#else
using T = std_msgs::msg::String;
#endif
using P = std_msgs::msg::String;
template <typename P> class A : public rclcpp::Node {
  A() { create_publisher<T>("either", 1); create_publisher<P>("parameter", 1); }
};"""})
        self.assertEqual(interface_types(graph), {"either": None, "parameter": None})

    def test_python_interface_names_are_normalised_through_imports(self):
        graph = extract_sources({"n.py": NODE + """
import std_msgs.msg
from std_msgs.msg import String as Text
from nav_msgs import msg
class A(Node):
  def f(self):
    self.create_publisher(Text, 'text', 1)
    self.create_publisher(std_msgs.msg.Bool, 'bool', 1)
    self.create_publisher(msg.Path, 'path', 1)
    self.create_publisher(String, 'missing', 1)
  def g(self, Text): self.create_publisher(Text, 'parameter', 1)
"""})
        self.assertEqual(interface_types(graph), {
            "text": "std_msgs/msg/String", "bool": "std_msgs/msg/Bool", "path": "nav_msgs/msg/Path",
            "missing": None, "parameter": None})

    def test_interface_given_to_a_helper_is_read_where_it_is_written(self):
        graph = extract_sources({
            "p/package.xml": package("p"),
            "p/base.hpp": """class Base : public rclcpp::Node {
  template <typename T> void add(const std::string & topic) { create_publisher<T>(topic, 1); }
  using Fixed = std_msgs::msg::Empty;
  void fixed(const std::string & topic) { create_publisher<Fixed>(topic, 1); }
};""",
            "p/app.cpp": """using T = std_msgs::msg::Bool;
class App : public Base { App() { add<T>("bool"); fixed("fixed"); } };""",
            "p/base.py": NODE + "class PyBase(Node):\n  def add(self, kind, topic): self.create_publisher(kind, topic, 1)\n",
            "p/app.py": "from std_msgs.msg import Int8\nclass PyApp(PyBase):\n  def f(self): self.add(Int8, 'int')\n",
        })
        self.assertEqual(interface_types(graph), {
            "bool": "std_msgs/msg/Bool", "fixed": "std_msgs/msg/Empty", "int": "std_msgs/msg/Int8"})


if __name__ == "__main__":
    unittest.main()
