import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
FIXTURE = SKILL_ROOT / "fixtures" / "tiny_ws"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import build_static_map as builder  # noqa: E402


class StaticMapTests(unittest.TestCase):
    def test_cpp_and_python_fixture_builds_expected_topic_graph(self):
        graph = builder.extract(FIXTURE)

        self.assertEqual(graph["packages"], ["listener", "talker"])
        self.assertEqual([node["id"] for node in graph["nodes"]],
                         ["listener/Listener", "talker/Counter", "talker/Talker"])
        self.assertEqual({endpoint["node"] for endpoint in graph["endpoints"]},
                         {"listener/Listener", "talker/Counter", "talker/Talker"})
        self.assertEqual(len(graph["endpoints"]), 3)
        self.assertEqual(graph["connections"][0]["name"], "/chatter")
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

NODE = "from rclpy.node import Node\n"
CPP = "class A : public rclcpp::Node {\n%s\n};"


def extract_sources(files):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return builder.extract(root)


def summary(graph):
    return {(e["node"].split("/", 1)[1], e["role"], e["name"]) for e in graph["endpoints"]}


class CommandTests(unittest.TestCase):
    def test_command_writes_a_page_with_links_relative_to_it(self):
        with tempfile.TemporaryDirectory() as directory:
            page = Path(directory) / "out" / "map.html"
            subprocess.run([sys.executable, str(SKILL_ROOT / "scripts" / "build_static_map.py"), str(FIXTURE), str(page)],
                           check=True, capture_output=True)
            embedded = page.read_text().split('type="application/json">', 1)[1].split("</script>", 1)[0]
            for node in json.loads(embedded)["nodes"]:
                self.assertTrue((page.parent / node["evidence"]["path"]).resolve().is_file())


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
        graph = extract_sources({"n.py": NODE + """
class P(Node):
  def f(self): self.create_publisher(String, 'chat', 10)
class S(Node):
  def f(self): self.create_subscription(String, '/chat', cb, 10)
"""})
        self.assertEqual([c["name"] for c in graph["connections"]], ["/chat"])

    def test_private_topics_do_not_connect(self):
        graph = extract_sources({"n.py": NODE + """
class P(Node):
  def f(self): self.create_publisher(String, '~/status', 10)
class S(Node):
  def f(self): self.create_subscription(String, '~/status', cb, 10)
"""})
        self.assertEqual(len(graph["endpoints"]), 2)
        self.assertEqual(graph["connections"], [])

    def test_colcon_output_is_ignored(self):
        source = NODE + "class A(Node):\n  def f(self): self.create_publisher(String, '/a', 10)\n"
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
            "b.py": NODE + "class B(Node):\n  def f(self): self.create_subscription(String, self.topic, cb, 10)\n",
        })
        self.assertEqual({(e["name"], e["name_expression"]) for e in graph["endpoints"]},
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
            "p/b.py": NODE + "OUT = '/py'\nclass B(Node):\n  def f(self): self.create_publisher(M, OUT, 10)\n",
        })
        self.assertEqual(summary(graph), {("A", "publisher", "/out"), ("A", "subscriber", "/in"),
                                          ("B", "publisher", "/py")})

    def test_ambiguous_constants_do_not_resolve(self):
        graph = extract_sources({
            "a.cpp": """const char * topic = "/a";
class A : public rclcpp::Node {
  void f(const std::string & topic) { if (topic.empty()) { create_publisher<M>(topic, 10); } }
};""",
            "b.py": NODE + """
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
        self.assertEqual({(e["role"], e["name"]) for e in graph["unattributed"]},
                         {("publisher", "/plugin"), ("subscriber", "/helper")})
        self.assertIn("2 endpoints", builder.render(graph))

    def test_endpoint_ids_are_unique(self):
        source = NODE + "class A(Node):\n  def f(self): self.create_publisher(M, '/a', 10)\n"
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
class Mqtt { void f() { addPub(1, "/not_ros"); } };""",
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
            "base.py": NODE + """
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
        self.assertEqual({(e["node"].split("/")[1], e["name"], e["interface"]) for e in graph["endpoints"]},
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
            "b.py": NODE + """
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




class HelperEdgeCaseTests(unittest.TestCase):
    def names(self, files):
        graph = extract_sources(files)
        return sorted(str(e["name"]) for e in graph["endpoints"]), sorted(str(e["name"]) for e in graph["unattributed"])

    def test_helper_with_two_topics_gives_both(self):
        self.assertEqual(self.names({"a.cpp": CPP % """
  A() { sync("left", "right"); }
  void sync(std::string l, std::string r) { create_subscription<M>(l, 10, cb); create_subscription<M>(r, 10, cb); }"""}),
                         (["left", "right"], []))
        self.assertEqual(self.names({"a.py": NODE + """
class A(Node):
  def f(self): self.sync('left', 'right')
  def sync(self, l, r): self.create_subscription(M, l, cb, 1); self.create_subscription(M, r, cb, 1)
"""}), (["left", "right"], []))

    def test_helper_called_on_an_unknown_object_stays_visible(self):
        self.assertEqual(self.names({"a.cpp": CPP % """
  A() { add("a"); }
  void add(std::string topic) { create_publisher<M>(topic, 10); }""" + 'int main() { a->add("b"); }'}), (["None", "a"], []))
        self.assertEqual(self.names({"a.py": NODE + """
class A(Node):
  def f(self): self.add('a')
  def add(self, topic): self.create_publisher(M, topic, 1)
def main(): A().add('b')
"""}), (["None", "a"], []))

    def test_free_helper_from_another_package(self):
        self.assertEqual(self.names({
            "p/package.xml": "<package><name>p</name></package>", "q/package.xml": "<package><name>q</name></package>",
            "p/h.hpp": "inline void add(rclcpp::Node * n, std::string topic) { n->create_publisher<M>(topic, 1); }",
            "p/util.py": "def add_py(node, topic): node.create_publisher(M, topic, 1)\n",
            "q/a.cpp": CPP % 'A() { p::add(this, "chat"); }',
            "q/b.py": NODE + "from p.util import add_py\nclass B(Node):\n  def f(self): add_py(self, 'py')\n",
        }), (["chat", "py"], []))

    def test_helper_that_changes_its_topic_is_not_followed(self):
        self.assertEqual(self.names({"a.cpp": CPP % """
  A() { add("chat"); }
  void add(std::string t) { t = "robot/" + t; create_publisher<M>(t, 10); }"""}), (["None"], []))
        self.assertEqual(self.names({"a.py": NODE + """
class A(Node):
  def f(self): self.add('chat')
  def add(self, t):
    t = 'robot/' + t
    self.create_publisher(M, t, 1)
"""}), (["None"], []))

    def test_member_defaults_of_other_classes_do_not_resolve(self):
        self.assertEqual(self.names({
            "a.hpp": 'class Other { const std::string topic_ = "chat"; };',
            "b.hpp": "class B : public rclcpp::Node { void f(); std::string topic_; };",
            "b.cpp": 'void B::f() { get_parameter("topic", topic_); create_publisher<M>(topic_, 1); }'}), (["None"], []))
        self.assertEqual(self.names({"a.cpp": CPP % """
  A(std::string t) : Node("a"), topic_(t) { create_publisher<M>(topic_, 1); }
  const std::string topic_ = "chat";"""}), (["None"], []))

    def test_filter_type_comes_from_the_included_header(self):
        files = {f"{name}.hpp": f"class {name} : public rclcpp::Node {{ {name}(); message_filters::Subscriber<{kind}> sub_; }};"
                 for name, kind in (("A", "Image"), ("B", "Cloud"))}
        files.update({f"{name}.cpp": f'#include "{name}.hpp"\n{name}::{name}() {{ sub_.subscribe(this, "/{name}"); }}' for name in "AB"})
        graph = extract_sources(files)
        self.assertEqual([(e["name"], e["interface"]) for e in graph["endpoints"]], [("/A", "Image"), ("/B", "Cloud")])
        files["B.cpp"] = files["B.cpp"].replace('#include "B.hpp"', "")
        self.assertEqual([e["interface"] for e in extract_sources(files)["endpoints"]], ["Image", None])

    def test_local_and_temporary_image_transport(self):
        self.assertEqual(self.names({"a.cpp": CPP % """A() {
    auto it = std::make_shared<image_transport::ImageTransport>(shared_from_this()); it->advertise("one", 1);
    image_transport::ImageTransport(shared_from_this()).advertise("two", 1);
  }"""}), (["one", "two"], []))

    def test_large_data_table_is_read_in_linear_time(self):
        rows = ", ".join(["{1234, 5678}"] * 4000)
        start = time.monotonic()
        extract_sources({"table.hpp": f"const int T[][2] = {{ {rows} }};"})
        self.assertLess(time.monotonic() - start, 3)


class ReviewRegressionTests(unittest.TestCase):
    def topics(self, name, text):
        return summary(extract_sources({name: text}))

    def test_nodes_in_a_cycle_stay_inside_the_drawing(self):
        page = builder.render(extract_sources({"n.py": NODE + """
class A(Node):
  def f(self): self.create_publisher(M, '/a', 1)
class B(Node):
  def f(self): self.create_subscription(M, '/a', c, 1); self.create_publisher(M, '/b', 1); self.create_subscription(M, '/c', c, 1)
class C(Node):
  def f(self): self.create_subscription(M, '/b', c, 1); self.create_publisher(M, '/c', 1)
"""}))
        width = int(re.search(r'viewBox="0 0 (\d+)', page).group(1))
        self.assertLessEqual(max(int(x) + 280 for x in re.findall(r'<rect x="(\d+)"', page)), width)

    def test_parallel_connections_do_not_overlap(self):
        page = builder.render(extract_sources({"n.py": NODE + """
class A(Node):
  def f(self): self.create_publisher(M, '/a', 1); self.create_publisher(M, '/b', 1)
class B(Node):
  def f(self): self.create_subscription(M, '/a', c, 1); self.create_subscription(M, '/b', c, 1)
"""}))
        paths = re.findall(r'data-edge="\d+" d="([^"]+)"', page)
        self.assertEqual(len(set(paths)), 2)

    def test_symlinked_package_is_read_once(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "elsewhere" / "p"
            package.mkdir(parents=True)
            (package / "a.py").write_text(NODE + "class A(Node): pass\n")
            (package / "loop").symlink_to(package)
            root = Path(directory) / "ws"
            root.mkdir()
            (root / "p").symlink_to(package)
            graph = builder.extract(root)
        self.assertEqual([n["evidence"]["path"] for n in graph["nodes"]], ["p/a.py"])

    def test_selected_root_with_colcon_ignore_is_read(self):
        graph = extract_sources({"COLCON_IGNORE": "", "a.py": NODE + "class A(Node): pass\n"})
        self.assertEqual(len(graph["nodes"]), 1)

    def test_wrapper_with_the_ros_name_gives_one_endpoint(self):
        graph = extract_sources({
            "a.py": NODE + """
class Base(Node):
  def create_publisher(self, topic, kind): return super().create_publisher(kind, topic, 10)
class App(Base):
  def f(self): self.create_publisher('/py', M)
""",
            "b.cpp": """class Base : public rclcpp::Node {
  template <typename T> auto create_publisher(const std::string & topic) { return Node::create_publisher<T>(topic, 10); }
};
class App2 : public Base { App2() { create_publisher<M>("/cpp"); } };""",
        })
        self.assertEqual(sorted((e["node"].split("/")[1], e["name"], e["interface"]) for e in graph["endpoints"]),
                         [("App", "/py", "M"), ("App2", "/cpp", "M")])

    def test_loop_variables_do_not_take_a_constant_value(self):
        self.assertEqual(self.topics("a.cpp", CPP % """
  void f() { const std::string topic = "/a"; }
  void g() { for (const auto & topic : topics_) { create_publisher<M>(topic, 1); } }"""),
                         {("A", "publisher", None)})
        self.assertEqual(self.topics("a.cpp", CPP % """
  void f() { const std::string topic = "/a"; }
  void g() { for (const auto & [key, topic] : topics_) { create_publisher<M>(topic, 1); } }"""),
                         {("A", "publisher", None)})
        self.assertEqual(self.topics("a.py", NODE + """
from topics import T
class A(Node):
  def f(self): self.create_publisher(M, T, 1)
def other(): T = '/a'
"""), {("A", "publisher", None)})

    def test_partial_cpp_initializers_do_not_resolve(self):
        self.assertEqual(self.topics("a.cpp", 'const std::string kT = "/robot"\n  "/cmd";\nconst std::string kU = "/robot"\n + ns;\n'
                                     + CPP % "A() { create_publisher<M>(kT, 1); create_subscription<M>(kU, 1, c); }"),
                         {("A", "publisher", None), ("A", "subscriber", None)})

    def test_default_arguments_do_not_resolve(self):
        for source in ('A(const std::string & topic = "/default") : Node("a") { create_publisher<M>(topic, 10); }',
                       'void f(const std::string & topic = "/default");\nvoid g() { create_publisher<M>(topic, 10); }'):
            self.assertEqual(self.topics("a.cpp", CPP % source), {("A", "publisher", None)})

    def test_python_imports_decide_what_a_name_means(self):
        graph = extract_sources({
            "ros.py": """
import message_filters as mf
from message_filters import Subscriber
from rclpy.node import Node as RosNode
class A(RosNode):
  def f(self): Subscriber(self, M, '/one'); mf.Subscriber(self, M, '/two'); self.create_publisher(M, '/three', 1)
""",
            "tree.py": "from anytree import Node\nclass Tree(Node): pass\nn = graph.create_node('call_function')\n",
        })
        self.assertEqual([n["name"] for n in graph["nodes"]], ["A"])
        self.assertEqual({e["name"] for e in graph["endpoints"]}, {"/one", "/two", "/three"})

    def test_same_class_and_helper_names_in_two_packages(self):
        graph = extract_sources({
            "p/package.xml": "<package><name>p</name></package>",
            "q/package.xml": "<package><name>q</name></package>",
            "p/a.cpp": CPP % 'A() { add("/a"); } void add(const std::string & topic) { create_publisher<M>(topic, 1); }',
            "q/a.cpp": CPP % 'A() { add(1, "/b"); } void add(int q, const std::string & topic) { create_publisher<M>(topic, q); }',
            "q/plain.cpp": "class B : public Other {};",
            "p/plain.cpp": "class B : public rclcpp::Node {};",
        })
        self.assertEqual([(e["node"], e["name"]) for e in graph["endpoints"]], [("p/A", "/a"), ("q/A", "/b")])
        self.assertEqual([n["id"] for n in graph["nodes"]], ["p/A", "p/B", "q/A"])

    def test_deeply_nested_python_file_does_not_stop_the_run(self):
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            graph = extract_sources({"deep.py": "x = " + " + ".join(["'a'"] * 3000), "a.py": NODE + "class A(Node): pass\n"})
        self.assertEqual(len(graph["nodes"]), 1)
        self.assertIn("deep.py", errors.getvalue())

    def test_preprocessor_lines_and_macros_before_cpp_code(self):
        self.assertEqual(self.topics("a.cpp", """
RCLCPP_COMPONENTS_REGISTER_NODE(ns::A)
#if defined(FOO)
#endif
__attribute__((noinline)) void add(rclcpp::Node * node, const std::string & topic) { node->create_publisher<M>(topic, 1); }
""" + CPP % """A() {
#ifdef X
  add(this, "/one");
#else
  add(this, "/two");
#endif
  add(this, "/three");
}"""), {("A", "publisher", "/one"), ("A", "publisher", "/two"), ("A", "publisher", "/three")})

    def test_python_node_from_annotated_and_inline_assignment(self):
        self.assertEqual(self.topics("a.py", """
import rclpy
a: Node = rclpy.create_node('a')
a.create_publisher(M, '/a', 1)
if (b := rclpy.create_node('b')): b.create_publisher(M, '/b', 1)
"""), {("a", "publisher", "/a"), ("b", "publisher", "/b")})

    def test_other_spellings_of_cpp_node_bases(self):
        graph = extract_sources({"a.cpp": "class A : public ::rclcpp::Node {}; class B : public nav2::LifecycleNode {};"})
        self.assertEqual([n["name"] for n in graph["nodes"]], ["A", "B"])

    def test_filter_created_with_new(self):
        self.assertEqual(self.topics("a.cpp", CPP % 'A() { s_.reset(new message_filters::Subscriber<I>(this, "/x")); }'),
                         {("A", "subscriber", "/x")})

    def test_image_transports(self):
        graph = extract_sources({"a.cpp": CPP % """
  A(rclcpp::Node::SharedPtr other) : it_(this), jt_(other) {
    it_.advertise("mine", 1); jt_.advertise("theirs", 1);
    kt_ = std::make_shared<image_transport::ImageTransport>(other); kt_->advertise("theirs_too", 1);
  }
  image_transport::ImageTransport it_, jt_;
  std::shared_ptr<image_transport::ImageTransport> kt_;"""})
        self.assertEqual({e["name"] for e in graph["endpoints"]}, {"mine"})
        self.assertEqual({e["name"] for e in graph["unattributed"]}, {"theirs", "theirs_too"})

    def test_unpacked_python_arguments_stay_visible(self):
        graph = extract_sources({"a.py": NODE + """
class A(Node):
  def f(self): self.create_publisher(*spec); self.create_publisher(M, **options)
"""})
        self.assertEqual({(e["name"], e["name_expression"]) for e in graph["endpoints"]},
                         {(None, "*spec"), (None, "**options")})

    def test_commented_package_name_is_ignored(self):
        graph = extract_sources({"package.xml": "<package><!-- <name>old</name> --><name>p</name></package>",
                                 "a.cpp": CPP % ""})
        self.assertEqual(graph["packages"], ["p"])


if __name__ == "__main__":
    unittest.main()
