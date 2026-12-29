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


if __name__ == "__main__":
    unittest.main()
