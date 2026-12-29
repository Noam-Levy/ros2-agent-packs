import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
SCRIPT = SKILL_ROOT / "scripts" / "build_static_map.py"
FIXTURE = SKILL_ROOT / "fixtures" / "tiny_ws"
spec = importlib.util.spec_from_file_location("build_static_map", SCRIPT)
builder = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules[spec.name] = builder
spec.loader.exec_module(builder)


class StaticMapTests(unittest.TestCase):
    def test_cpp_and_python_fixture_builds_expected_topic_graph(self):
        graph = builder.extract(FIXTURE)

        self.assertEqual(graph["packages"], ["listener", "talker"])
        self.assertEqual([node["id"] for node in graph["nodes"]],
                         ["listener/Listener", "talker/Counter", "talker/Talker"])
        self.assertEqual({endpoint["node"] for endpoint in graph["endpoints"]},
                         {"listener/Listener", "talker/Counter", "talker/Talker"})
        self.assertEqual(len(graph["endpoints"]), 3)
        self.assertEqual(graph["connections"][0]["topic"], "/chatter")
        self.assertEqual(graph["endpoints"][0]["evidence"]["line"], 6)
        self.assertEqual(graph["renderer_version"], builder.RENDERER_VERSION)

    def test_html_embeds_graph_and_is_deterministic(self):
        graph = builder.extract(FIXTURE)

        first = builder.render(graph)
        second = builder.render(builder.extract(FIXTURE))
        self.assertEqual(first, second)
        self.assertIn('id="graph-data" type="application/json"', first)
        self.assertNotIn("https://", first)
        self.assertNotIn("http://", first)
        self.assertIn('role="button" tabindex="0" aria-label="Topic /chatter:', first)
        self.assertIn("event.key==='Enter'||event.key===' '", first)
        self.assertIn('d="M 304 148 C 374.0 148, 374.0 52, 444 52"', first)
        embedded = first.split('<script id="graph-data" type="application/json">', 1)[1].split("</script>", 1)[0]
        self.assertEqual(json.loads(embedded), graph)


def extract_sources(files):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return builder.extract(root)


def summary(graph):
    return {(e["node"].split("/", 1)[1], e["role"], e["topic"]) for e in graph["endpoints"]}


class SourceLayoutTests(unittest.TestCase):
    def test_cpp_members_defined_outside_the_class(self):
        graph = extract_sources({
            "p/package.xml": "<package><name>p</name></package>",
            "p/include/a.hpp": "namespace n { class A : public rclcpp::Node { public: A(); void setup(); int x_; }; }",
            "p/src/a.cpp": """#include "a.hpp"
namespace n {
A::A() : Node("a", [this] { tick(); }), x_{1'000} {
  pub_ = create_publisher<std_msgs::msg::String>("/out", 10);
}
void A::setup() { sub_ = create_subscription<std_msgs::msg::String>("/in", 10, cb); }
void Other::setup() { create_publisher<std_msgs::msg::String>("/not_a_node", 10); }
}
""",
        })
        self.assertEqual(summary(graph), {("A", "publisher", "/out"), ("A", "subscriber", "/in")})
        self.assertEqual({e["evidence"]["path"] for e in graph["endpoints"]}, {"p/src/a.cpp"})

    def test_cpp_lifecycle_node(self):
        graph = extract_sources({"l.cpp": "class L : public rclcpp_lifecycle::LifecycleNode {};"})
        self.assertEqual([n["name"] for n in graph["nodes"]], ["L"])

    def test_cpp_node_through_a_workspace_base_class(self):
        graph = extract_sources({
            "app/a.cpp": """class App final : public common::BaseNode {
  void setup() {
    create_publisher<std_msgs::msg::String>("out", 10);
    createMonitoredSubscription<std_msgs::msg::String>("in", 10, cb, policy);
  }
};
class Config : public YAML::Node {};
""",
            "common/base.hpp": """class BaseNode : public rclcpp::Node {
  template <typename MessageT, typename CallbackT>
  typename rclcpp::Subscription<MessageT>::SharedPtr createMonitoredSubscription(
      const std::string& topic, const rclcpp::QoS& qos, CallbackT&& callback, Policy policy) {
    auto wrapped = [state, callback](typename MessageT::ConstSharedPtr message) mutable { callback(message); };
    return create_subscription<MessageT>(topic, qos, std::move(wrapped));
  }
};""",
        })
        self.assertEqual([n["name"] for n in graph["nodes"]], ["App", "BaseNode"])
        self.assertEqual(summary(graph), {("App", "publisher", "out"), ("App", "subscriber", "in")})
        self.assertEqual({e["interface"] for e in graph["endpoints"]}, {"std_msgs::msg::String"})

    def test_commented_out_cpp_endpoint_is_ignored(self):
        graph = extract_sources({"a.cpp": """class A : public rclcpp::Node {
  // create_publisher<std_msgs::msg::String>("/old", 10);
};"""})
        self.assertEqual(graph["endpoints"], [])

    def test_python_node_through_a_workspace_base_class(self):
        graph = extract_sources({
            "app.py": "class App(Base):\n  def f(self):\n    self.create_publisher(String, 'out', 10)\n",
            "base.py": "class Base(rclpy.lifecycle.LifecycleNode):\n  pass\n",
        })
        self.assertEqual(summary(graph), {("App", "publisher", "out")})

    def test_python_create_node(self):
        graph = extract_sources({"imu.py": """
node = rclpy.create_node("imu"); pub = node.create_publisher(Imu, "sensors/imu", QOS)
rate = 1 if fast else 2
def start(): node.create_subscription(Clock, "clock", cb, QOS)
def other(node): node.create_subscription(Clock, "unknown_owner", cb, QOS)
"""})
        self.assertEqual(summary(graph), {("imu", "publisher", "sensors/imu"), ("imu", "subscriber", "clock")})

    def test_relative_topic_connects_in_the_root_namespace(self):
        graph = extract_sources({"n.py": """
class P(Node):
  def f(self): self.create_publisher(String, 'chat', 10)
class S(Node):
  def f(self): self.create_subscription(String, '/chat', cb, 10)
"""})
        self.assertEqual([c["topic"] for c in graph["connections"]], ["/chat"])

    def test_private_topics_do_not_connect(self):
        graph = extract_sources({"n.py": """
class P(Node):
  def f(self): self.create_publisher(String, '~/status', 10)
class S(Node):
  def f(self): self.create_subscription(String, '~/status', cb, 10)
"""})
        self.assertEqual(len(graph["endpoints"]), 2)
        self.assertEqual(graph["connections"], [])

    def test_colcon_output_is_ignored(self):
        source = "class A(Node):\n  def f(self): self.create_publisher(String, '/a', 10)\n"
        graph = extract_sources({"src/a.py": source, "build/COLCON_IGNORE": "", "build/p/a.py": source})
        self.assertEqual([e["evidence"]["path"] for e in graph["endpoints"]], ["src/a.py"])


class UnresolvedEndpointTests(unittest.TestCase):
    def test_non_literal_topics_stay_visible_and_unconnected(self):
        graph = extract_sources({
            "a.cpp": """class A : public rclcpp::Node {
  A() : Node("a") {
    create_publisher<std_msgs::msg::String>(topic_, 10);
    create_publisher<std_msgs::msg::String>("/robot" + suffix, 10);
  }
};""",
            "b.py": "class B(Node):\n  def f(self): self.create_subscription(String, self.topic, cb, 10)\n",
        })
        self.assertEqual({(e["topic"], e["topic_expression"]) for e in graph["endpoints"]},
                         {(None, "topic_"), (None, '"/robot" + suffix'), (None, "self.topic")})
        self.assertEqual(graph["connections"], [])
        page = builder.render(graph)
        self.assertIn("2 unresolved", page)
        self.assertIn("1 unresolved", page)

    def test_single_value_constants_resolve(self):
        graph = extract_sources({
            "p/package.xml": "<package><name>p</name></package>",
            "p/topics.hpp": 'namespace topics { inline constexpr char kIn[] = "/in"; }',
            "p/a.cpp": """const std::string kOut{"/out"};
class A : public rclcpp::Node {
  A() { create_publisher<M>(kOut, 10); create_subscription<M>(topics::kIn, 10, cb); }
};""",
            "p/b.py": "OUT = '/py'\nclass B(Node):\n  def f(self): self.create_publisher(M, OUT, 10)\n",
        })
        self.assertEqual(summary(graph), {("A", "publisher", "/out"), ("A", "subscriber", "/in"),
                                          ("B", "publisher", "/py")})

    def test_ambiguous_constants_do_not_resolve(self):
        graph = extract_sources({
            "a.cpp": """const char * topic = "/a";
class A : public rclcpp::Node {
  void f(const std::string & topic) { if (topic.empty()) { create_publisher<M>(topic, 10); } }
};""",
            "b.py": """
T = '/a'
if fast: T = '/b'
class B(Node):
  def f(self): self.create_publisher(M, T, 10)
""",
        })
        self.assertEqual(summary(graph), {("A", "publisher", None), ("B", "publisher", None)})

    def test_endpoint_without_a_known_node_is_reported(self):
        graph = extract_sources({
            "a.cpp": 'class Plugin { void f() { node_->create_publisher<M>("/plugin", 10); } };',
            "b.py": "def f(node): node.create_subscription(M, '/helper', cb, 10)\n",
        })
        self.assertEqual(graph["endpoints"], [])
        self.assertEqual({(e["role"], e["topic"]) for e in graph["unattributed"]},
                         {("publisher", "/plugin"), ("subscriber", "/helper")})
        self.assertIn("2 endpoints", builder.render(graph))

    def test_endpoint_ids_are_unique(self):
        source = "class A(Node):\n  def f(self): self.create_publisher(M, '/a', 10)\n"
        graph = extract_sources({"one.py": source, "two.py": source})
        self.assertEqual(len({e["id"] for e in graph["endpoints"]}), 2)

    def test_call_on_another_object_is_not_given_to_the_class(self):
        graph = extract_sources({"a.cpp": """class A : public rclcpp::Node {
  void f() { other_->create_publisher<M>("/x", 10); }
};"""})
        self.assertEqual(graph["endpoints"], [])
        self.assertEqual(len(graph["unattributed"]), 1)


class HelperTests(unittest.TestCase):
    def test_cpp_helpers_of_helpers(self):
        graph = extract_sources({
            "p/base.hpp": """class Base : public rclcpp::Node {
  void addPub(int depth, const std::string & topic);
  void addDefault(const std::string & name) { addPub(10, name); }
};""",
            "p/base.cpp": """void Base::addPub(int depth, const std::string & topic) {
  pub_ = create_publisher<std_msgs::msg::String>(topic, depth);
}""",
            "p/app.cpp": """class App : public Base { App() { addDefault("/one"); this->addPub(5, "/two"); } };
class Mqtt { void f() { addPub(1, "/not_ros"); client.addPub(1, "/not_ros"); } };""",
        })
        self.assertEqual(summary(graph), {("App", "publisher", "/one"), ("App", "publisher", "/two")})
        self.assertEqual({e["interface"] for e in graph["endpoints"]}, {"std_msgs::msg::String"})
        self.assertEqual(graph["unattributed"], [])

    def test_unused_helper_stays_visible(self):
        graph = extract_sources({"a.cpp": """class A : public rclcpp::Node {
  void add(const std::string & topic) { create_publisher<M>(topic, 10); }
};"""})
        self.assertEqual(summary(graph), {("A", "publisher", None)})

    def test_cpp_free_helper(self):
        graph = extract_sources({"a.cpp": """
void add(rclcpp::Node * node, const std::string & topic) { node->create_publisher<M>(topic, 10); }
class A : public rclcpp::Node { A() { add(this, "/a"); } };"""})
        self.assertEqual(summary(graph), {("A", "publisher", "/a")})

    def test_python_helpers(self):
        graph = extract_sources({
            "base.py": """
class Base(Node):
  def add(self, msg_type, topic, qos=10): return self.create_publisher(msg_type, topic, qos)
""",
            "app.py": """
class App(Base):
  def f(self):
    self.add(String, '/one')
    self.add(topic='/two', msg_type=Image)
def listen(node, topic): node.create_subscription(Clock, topic, cb, 10)
def main():
  node = rclpy.create_node('main')
  listen(node, '/clock')
""",
        })
        self.assertEqual({(e["node"].split("/")[1], e["topic"], e["interface"]) for e in graph["endpoints"]},
                         {("App", "/one", "String"), ("App", "/two", "Image"), ("main", "/clock", "Clock")})


class ApiTests(unittest.TestCase):
    def test_cpp_nodes_without_a_class(self):
        graph = extract_sources({"main.cpp": """
int main() {
  auto a = rclcpp::Node::make_shared("one");
  auto b = std::make_shared<rclcpp::Node>("two");
  rclcpp::Node c("three");
  a->create_publisher<M>("/a", 10);
  b->create_subscription<M>("/a", 10, [](M::SharedPtr m) { use(m); });
  c.create_publisher<M>("/c", 10);
}
int other() { auto a = rclcpp::Node::make_shared("four"); a->create_publisher<M>("/d", 10); }
"""})
        self.assertEqual(summary(graph), {("one", "publisher", "/a"), ("two", "subscriber", "/a"),
                                          ("three", "publisher", "/c"), ("four", "publisher", "/d")})

    def test_image_transport(self):
        graph = extract_sources({"cam.cpp": """class Cam : public rclcpp::Node {
  Cam() : Node("cam"), it_(this) {
    a_ = image_transport::create_publisher(this, "camera/image");
    b_ = image_transport::create_camera_subscription(this, "camera/raw", cb, "raw");
    c_ = it_.advertise("debug", 1);
    d_ = mqtt_.subscribe("not_ros", 1);
  }
  image_transport::ImageTransport it_;
};"""})
        self.assertEqual(summary(graph), {("Cam", "publisher", "camera/image"), ("Cam", "subscriber", "camera/raw"),
                                          ("Cam", "publisher", "debug")})
        self.assertEqual({e["interface"] for e in graph["endpoints"]}, {"sensor_msgs::msg::Image"})

    def test_message_filters(self):
        graph = extract_sources({
            "a.cpp": """class A : public rclcpp::Node {
  A() : Node("a"), first_(this, "/first") {
    second_.subscribe(this, "/second", qos);
    third_ = std::make_shared<message_filters::Subscriber<sensor_msgs::msg::Imu>>(this, "/third");
  }
  message_filters::Subscriber<sensor_msgs::msg::Imu> first_, second_;
  std::shared_ptr<message_filters::Subscriber<sensor_msgs::msg::Imu>> third_;
};""",
            "b.py": """
import message_filters
class B(Node):
  def f(self): self.s = message_filters.Subscriber(self, Imu, '/fourth')
""",
        })
        self.assertEqual(summary(graph), {("A", "subscriber", "/first"), ("A", "subscriber", "/second"),
                                          ("A", "subscriber", "/third"), ("B", "subscriber", "/fourth")})
        self.assertEqual({e["interface"] for e in graph["endpoints"]}, {"sensor_msgs::msg::Imu", "Imu"})

    def test_python_node_kept_on_self(self):
        graph = extract_sources({"gui.py": """
import rclpy
from rclpy.node import Node
class Gui:
  def __init__(self): self.node = rclpy.create_node('gui')
  def start(self): self.node.create_publisher(String, '/gui', 10)
def main():
  node = Node('plain')
  node.create_publisher(String, '/plain', 10)
"""})
        self.assertEqual(summary(graph), {("gui", "publisher", "/gui"), ("plain", "publisher", "/plain")})


if __name__ == "__main__":
    unittest.main()
