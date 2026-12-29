"""Services, actions, interface definitions, QoS settings and findings."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_viewer_browser as viewer
from test_static_map import CPP, NODE, SKILL_ROOT, builder, extract_sources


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

    def test_helper_with_two_services_keeps_both(self):
        graph = extract_sources({
            "a.cpp": CPP % """A() { add("/start", "/stop"); }
  void add(const std::string & one, const std::string & two) { create_service<S>(one, cb); create_service<S>(two, cb); }""",
            "b.py": NODE + """
class B(Node):
  def f(self): self.add('/start', '/stop')
  def add(self, one, two): self.create_client(S, one); self.create_client(S, two)
"""})
        self.assertEqual(endpoints(graph), {("service", role, name, node) for role, node in (("server", "A"), ("client", "B"))
                                            for name in ("/start", "/stop")})

    def test_service_helper_that_is_also_called_on_another_object_stays_visible(self):
        graph = extract_sources({"a.cpp": CPP % """A() { add("/a"); other->add("/b"); }
  void add(const std::string & name) { create_service<S>(name, cb); }"""})
        self.assertEqual({e["name"] for e in graph["endpoints"]}, {"/a", None})

    def test_page_names_the_kind_of_each_connection(self):
        page = builder.render(extract_sources({"n.py": NODE + """
class A(Node):
  def f(self): self.create_client(S, 'x')
class B(Node):
  def f(self): self.create_service(S, 'x', cb)
"""}))
        self.assertRegex(page, r'aria-label="Service /x"')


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


def qos(graph, name=None):
    """Return {setting: (value, provenance)} for the one endpoint with this name."""
    found = [e for e in graph["endpoints"] if name in (None, e["name"])]
    assert len(found) == 1, found
    return {key: (item["value"], item["provenance"]) for key, item in found[0]["qos"]["settings"].items()}


def cpp_qos(expression, before=""):
    return qos(extract_sources({"a.cpp": CPP % f'A() {{ {before} create_publisher<M>("x", {expression}); }}'}))


def python_qos(expression, before="pass", module=""):
    return qos(extract_sources({"n.py": NODE + f"""
from rclpy.qos import QoSProfile, QoSReliabilityPolicy, DurabilityPolicy, LivelinessPolicy, HistoryPolicy
from rclpy.qos import qos_profile_sensor_data, QoSPresetProfiles
from rclpy.duration import Duration
{module}
class A(Node):
  def f(self, given):
    {before}
    self.create_publisher(M, 'x', {expression})
"""}))


DEFAULTS = {
    "history": ("keep_last", "default"), "depth": (10, "default"), "reliability": ("reliable", "default"),
    "durability": ("volatile", "default"), "deadline": ("infinite", "default"), "lifespan": ("infinite", "default"),
    "liveliness": ("system_default", "default"), "liveliness_lease_duration": ("infinite", "default")}
UNKNOWN = {key: (None, "unknown") for key in DEFAULTS}


class CppQosTests(unittest.TestCase):
    def test_depth_number_uses_ros_defaults_for_the_rest(self):
        self.assertEqual(cpp_qos("7"), {**DEFAULTS, "depth": (7, "explicit")})
        self.assertEqual(cpp_qos("rclcpp::QoS(7)"), {**DEFAULTS, "depth": (7, "explicit")})

    def test_chained_calls_are_explicit(self):
        self.assertEqual(cpp_qos("rclcpp::QoS(rclcpp::KeepLast{1}).transient_local().best_effort().deadline(100ms)"
                                 ".liveliness(rclcpp::LivelinessPolicy::ManualByTopic)"
                                 ".liveliness_lease_duration(rclcpp::Duration(1, 500000000))"
                                 ".lifespan(std::chrono::seconds(2))"),
                         {"history": ("keep_last", "explicit"), "depth": (1, "explicit"),
                          "durability": ("transient_local", "explicit"), "reliability": ("best_effort", "explicit"),
                          "deadline": (0.1, "explicit"), "liveliness": ("manual_by_topic", "explicit"),
                          "liveliness_lease_duration": (1.5, "explicit"), "lifespan": (2.0, "explicit")})
        self.assertEqual(cpp_qos("rclcpp::QoS(5).keep_all().reliability(RMW_QOS_POLICY_RELIABILITY_RELIABLE)"),
                         {**DEFAULTS, "history": ("keep_all", "explicit"), "depth": (None, "not used"),
                          "reliability": ("reliable", "explicit")})

    def test_predefined_profiles(self):
        # Values printed by rclcpp 16 (Humble).
        for expression, depth, reliability, durability, lifespan in (
                ("rclcpp::SensorDataQoS()", 5, "best_effort", "volatile", "infinite"),
                ("rmw_qos_profile_sensor_data", 5, "best_effort", "volatile", "infinite"),
                ("rclcpp::ClockQoS()", 1, "best_effort", "volatile", "infinite"),
                ("rclcpp::ParametersQoS()", 1000, "reliable", "volatile", "infinite"),
                ("rclcpp::ServicesQoS().get_rmw_qos_profile()", 10, "reliable", "volatile", "infinite"),
                ("rclcpp::ParameterEventsQoS()", 1000, "reliable", "volatile", "infinite"),
                ("rclcpp::RosoutQoS()", 1000, "reliable", "transient_local", 10.0),
                ("rclcpp::SystemDefaultsQoS()", "system_default", "system_default", "system_default", "infinite")):
            with self.subTest(expression):
                found = cpp_qos(expression)
                self.assertEqual([found[key][0] for key in ("depth", "reliability", "durability", "lifespan")],
                                 [depth, reliability, durability, lifespan])
                self.assertEqual({item[1] for item in found.values()}, {"profile"})
        self.assertEqual(cpp_qos("rclcpp::SensorDataQoS(rclcpp::KeepLast(3)).reliable()")["depth"], (3, "explicit"))
        self.assertEqual(cpp_qos("rclcpp::QoS(rclcpp::QoSInitialization::from_rmw(rmw_qos_profile_sensor_data))"),
                         {**DEFAULTS, "history": ("keep_last", "profile"), "depth": (5, "profile")})

    def test_variables_follow_later_changes(self):
        found = cpp_qos("qos", "rclcpp::QoS qos(rclcpp::KeepLast(7)); qos.transient_local().reliable(); auto n = qos.depth();")
        self.assertEqual((found["depth"], found["durability"]), ((7, "explicit"), ("transient_local", "explicit")))
        found = cpp_qos("qos", "rmw_qos_profile_t qos = rmw_qos_profile_sensor_data; qos.depth = 3;")
        self.assertEqual((found["depth"], found["reliability"]), ((3, "explicit"), ("best_effort", "profile")))
        found = cpp_qos("rclcpp::QoS(rclcpp::KeepLast(depth))", "const int depth = 4;")
        self.assertEqual(found["depth"], (4, "explicit"))

    def test_conditional_changes_leave_only_agreed_settings_known(self):
        found = cpp_qos("qos", "rclcpp::QoS qos(10); if (fast) { qos.best_effort(); } if (late) qos.transient_local();")
        self.assertEqual(found, {**DEFAULTS, "depth": (10, "explicit"), "reliability": (None, "unknown"),
                                 "durability": (None, "unknown")})
        found = cpp_qos("qos", "rclcpp::QoS qos = rclcpp::SensorDataQoS(); if (x) { qos = rclcpp::SystemDefaultsQoS(); }")
        self.assertEqual((found["reliability"], found["deadline"]), ((None, "unknown"), ("infinite", "profile")))

    def test_what_source_does_not_establish_is_unknown(self):
        for expression, before in (("qos_", ""), ("makeQos()", ""), ("rclcpp::QoS(10).something()", ""),
                                   ("fast ? rclcpp::QoS(1) : rclcpp::SensorDataQoS()", "")):
            with self.subTest(expression):
                self.assertEqual(cpp_qos(expression, before), UNKNOWN)
        self.assertEqual(cpp_qos("depth", 'int depth = 10; get_parameter("depth", depth);'),
                         {**DEFAULTS, "depth": (None, "unknown")})

    def test_project_constants_and_helper_arguments(self):
        graph = extract_sources({
            "p/package.xml": package("p"),
            "p/qos.hpp": "static const rclcpp::QoS kLatched = rclcpp::QoS(1).transient_local(); constexpr int kDepth = 3;",
            "p/a.cpp": CPP % """
  A() { create_publisher<M>("/constant", kLatched); add("/helper", kDepth, rclcpp::SensorDataQoS()); more("/default"); }
  void add(const std::string & topic, int depth, const rclcpp::QoS & qos) {
    create_publisher<M>(topic, qos);
    create_subscription<M>(topic, rclcpp::QoS(rclcpp::KeepLast(depth)).best_effort(), cb);
  }
  void more(const std::string & topic, const rclcpp::QoS & qos = rclcpp::QoS(2)) { add(topic, 9, qos); }""",
        })
        found = {(e["role"], e["name"]): e["qos"]["settings"] for e in graph["endpoints"]}
        self.assertEqual(found["publisher", "/constant"]["durability"]["value"], "transient_local")
        self.assertEqual(found["publisher", "/constant"]["durability"]["evidence"], {"path": "p/qos.hpp", "line": 1})
        self.assertEqual(found["publisher", "/helper"]["reliability"]["value"], "best_effort")
        self.assertEqual(found["subscriber", "/helper"]["depth"]["value"], 3)
        self.assertEqual(found["publisher", "/default"]["depth"]["value"], 2)
        self.assertEqual(found["subscriber", "/default"]["depth"]["value"], 9)

    def test_a_helper_can_change_the_qos_it_receives(self):
        graph = extract_sources({
            "a.cpp": CPP % """
  A() { add("/x", rclcpp::QoS(5)); }
  void add(const std::string & topic, rclcpp::QoS qos) { qos.best_effort(); create_publisher<M>(topic, qos); }""",
            "b.py": NODE + """
class B(Node):
  def f(self): self.add('/y', 3)
  def add(self, topic, depth):
    if depth > 1: depth = 1
    self.create_publisher(M, topic, depth)
"""})
        self.assertEqual({key: qos(graph, "/x")[key] for key in ("depth", "reliability")},
                         {"depth": (5, "explicit"), "reliability": ("best_effort", "explicit")})
        self.assertEqual(qos(graph, "/y")["depth"], (None, "unknown"))

    def test_two_settings_in_one_helper_stay_separate(self):
        graph = extract_sources({"a.cpp": CPP % """
  A() { add("/x"); }
  void add(const std::string & topic) {
    if (fast) { create_publisher<M>(topic, rclcpp::SensorDataQoS()); } else { create_publisher<M>(topic, 10); }
  }"""})
        self.assertEqual([e["qos"]["settings"]["reliability"]["value"] for e in graph["endpoints"]],
                         ["best_effort", "reliable"])

    def test_image_transport_and_message_filters(self):
        graph = extract_sources({"a.cpp": CPP % """
  A() : it_(this) {
    image_transport::create_publisher(this, "default");
    image_transport::create_subscription(this, "custom", cb, "raw", rmw_qos_profile_sensor_data);
    it_.advertise("queue", 2);
    filter_.subscribe(this, "filter", rmw_qos_profile_sensor_data);
    plain_.subscribe(this, "plain");
  }
  image_transport::ImageTransport it_;
  message_filters::Subscriber<M> filter_, plain_;"""})
        self.assertEqual(qos(graph, "default"), DEFAULTS)
        self.assertEqual(qos(graph, "custom")["reliability"], ("best_effort", "profile"))
        self.assertEqual(qos(graph, "queue"), {**DEFAULTS, "depth": (2, "explicit")})
        self.assertEqual(qos(graph, "filter")["reliability"], ("best_effort", "profile"))
        self.assertEqual(qos(graph, "plain"), DEFAULTS)

    def test_services_and_actions_have_no_qos_claim(self):
        graph = extract_sources({"a.cpp": CPP % 'A() { create_client<S>("/s"); }'})
        self.assertNotIn("qos", graph["endpoints"][0])


class PythonQosTests(unittest.TestCase):
    def test_depth_number_and_profile(self):
        self.assertEqual(python_qos("7"), {**DEFAULTS, "depth": (7, "explicit")})
        self.assertEqual(python_qos(
            "QoSProfile(depth=1, history=HistoryPolicy.KEEP_LAST, reliability=QoSReliabilityPolicy.BEST_EFFORT, "
            "durability=DurabilityPolicy.TRANSIENT_LOCAL, deadline=Duration(seconds=1, nanoseconds=500000000), "
            "liveliness=LivelinessPolicy.MANUAL_BY_TOPIC)"),
            {**DEFAULTS, "depth": (1, "explicit"), "history": ("keep_last", "explicit"),
             "reliability": ("best_effort", "explicit"), "durability": ("transient_local", "explicit"),
             "deadline": (1.5, "explicit"), "liveliness": ("manual_by_topic", "explicit")})

    def test_predefined_profiles(self):
        for expression in ("qos_profile_sensor_data", "QoSPresetProfiles.SENSOR_DATA.value"):
            found = python_qos(expression)
            self.assertEqual((found["depth"], found["reliability"]), ((5, "profile"), ("best_effort", "profile")))

    def test_variables_constants_and_attributes(self):
        found = python_qos("qos", "qos = QoSProfile(depth=2); qos.reliability = QoSReliabilityPolicy.BEST_EFFORT")
        self.assertEqual((found["depth"], found["reliability"]), ((2, "explicit"), ("best_effort", "explicit")))
        self.assertEqual(python_qos("QOS", module="DEPTH = 4\nQOS = QoSProfile(depth=DEPTH)")["depth"], (4, "explicit"))
        self.assertEqual(python_qos("self.qos", "self.qos = QoSProfile(depth=6)")["depth"], (6, "explicit"))

    def test_branches_leave_only_agreed_settings_known(self):
        found = python_qos("qos", """if given: qos = QoSProfile(depth=5, reliability=QoSReliabilityPolicy.RELIABLE)
    else: qos = qos_profile_sensor_data""")
        self.assertEqual((found["depth"][0], found["reliability"], found["durability"][0]),
                         (5, (None, "unknown"), "volatile"))

    def test_what_source_does_not_establish_is_unknown(self):
        for expression in ("given", "self.other", "make()", "QoSProfile(**options)", "missing"):
            with self.subTest(expression):
                self.assertEqual(python_qos(expression), UNKNOWN)
        self.assertEqual(python_qos("QoSProfile(depth=given)"), {**DEFAULTS, "depth": (None, "unknown")})

    def test_helper_arguments_and_defaults(self):
        graph = extract_sources({"n.py": NODE + """
from rclpy.qos import qos_profile_sensor_data
class A(Node):
  def f(self): self.add('/given', qos_profile_sensor_data); self.add('/default')
  def add(self, topic, qos=3): self.create_subscription(M, topic, cb, qos)
"""})
        self.assertEqual(qos(graph, "/given")["reliability"], ("best_effort", "profile"))
        self.assertEqual(qos(graph, "/default")["depth"], (3, "explicit"))


def pair(publisher, subscriber, published="std_msgs::msg::String", subscribed="std_msgs::msg::String"):
    """Return the findings of one connection between two C++ nodes."""
    graph = extract_sources({"a.cpp": f"""
class P : public rclcpp::Node {{ P() {{ create_publisher<{published}>("/t", {publisher}); }} }};
class S : public rclcpp::Node {{ S() {{ create_subscription<{subscribed}>("/t", {subscriber}, cb); }} }};"""})
    assert len(graph["connections"]) == 1
    return graph["connections"][0]["findings"]


class FindingTests(unittest.TestCase):
    def test_equal_and_known_settings_give_no_finding(self):
        self.assertEqual(pair("10", "rclcpp::QoS(10)"), [])

    def test_incompatible_settings_are_errors(self):
        # The same pairs give QoSCompatibility.ERROR in rclpy.qos.qos_check_compatible (Humble).
        for setting, offered, requested in (
                ("reliability", "best_effort()", "reliable()"),
                ("durability", "durability_volatile()", "transient_local()"),
                ("deadline", "deadline(2s)", "deadline(1s)"), ("deadline", "keep_last(5)", "deadline(1s)"),
                ("liveliness", "liveliness(RMW_QOS_POLICY_LIVELINESS_AUTOMATIC)",
                 "liveliness(RMW_QOS_POLICY_LIVELINESS_MANUAL_BY_TOPIC)"),
                ("liveliness_lease_duration", "liveliness_lease_duration(2s)", "liveliness_lease_duration(1s)")):
            with self.subTest(setting, offered=offered):
                finding, = pair(f"rclcpp::QoS(5).{offered}", f"rclcpp::QoS(5).{requested}")
                self.assertEqual((finding["type"], finding["level"], finding["compatible"], finding["settings"]),
                                 ("qos", "error", False, [setting]))

    def test_queue_depth_alone_gives_no_finding(self):
        self.assertEqual(pair("rclcpp::QoS(1)", "rclcpp::QoS(9)"), [])
        self.assertEqual(pair("rclcpp::QoS(5).keep_last(depth_)", "rclcpp::QoS(9)"), [])

    def test_compatible_but_unequal_settings_are_warnings(self):
        for settings, offered, requested in (
                (["reliability"], "reliable()", "best_effort()"), (["durability"], "transient_local()", "durability_volatile()"),
                (["deadline"], "deadline(1s)", "deadline(2s)"), (["deadline"], "deadline(1s)", "reliable()"),
                (["history"], "keep_all()", "keep_last(5)"),
                (["lifespan"], "lifespan(1s)", "reliable()")):
            with self.subTest(settings, offered=offered):
                finding, = pair(f"rclcpp::QoS(5).{offered}", f"rclcpp::QoS(5).{requested}")
                self.assertEqual((finding["level"], finding["compatible"], finding["settings"]), ("warning", True, settings))

    def test_an_unknown_setting_that_decides_the_result_is_incomplete(self):
        finding, = pair("rclcpp::QoS(5).reliability(chosen_)", "rclcpp::QoS(5).reliable()")
        self.assertEqual((finding["level"], finding["compatible"], finding["settings"]), ("incomplete", None, ["reliability"]))
        finding, = pair("qos_", "10")
        self.assertEqual((finding["level"], finding["compatible"]), ("incomplete", None))
        finding, = pair("rclcpp::SystemDefaultsQoS()", "10")
        self.assertEqual((finding["level"], finding["settings"]), ("incomplete", ["reliability"]))

    def test_an_unknown_setting_does_not_hide_a_certain_result(self):
        finding, = pair("rclcpp::QoS(depth_).best_effort()", "rclcpp::QoS(5).reliable().deadline(period_)")
        self.assertEqual((finding["level"], finding["settings"]), ("error", ["reliability"]))

    def test_an_unknown_setting_that_cannot_break_the_connection(self):
        finding, = pair("rclcpp::QoS(5).reliable()", "rclcpp::QoS(5).reliability(chosen_)")
        self.assertEqual((finding["level"], finding["compatible"]), ("incomplete", True))

    def test_different_interface_types_cannot_communicate(self):
        finding, = pair("10", "10", subscribed="std_msgs::msg::Bool")
        self.assertEqual((finding["type"], finding["level"], finding["compatible"]), ("interface", "error", False))
        self.assertIn("std_msgs/msg/String", finding["message"])
        self.assertIn("std_msgs/msg/Bool", finding["message"])

    def test_unknown_interface_types_are_not_called_equal(self):
        finding, = pair("10", "10", subscribed="Text")
        self.assertEqual((finding["type"], finding["level"], finding["compatible"]), ("interface", "incomplete", None))

    def test_services_are_checked_for_their_interface(self):
        graph = extract_sources({"n.py": NODE + """
from a.srv import One, Two
class A(Node):
  def f(self): self.create_client(One, 'x')
class B(Node):
  def f(self): self.create_service(Two, 'x', cb)
"""})
        self.assertEqual([f["type"] for f in graph["connections"][0]["findings"]], ["interface"])


class UncertainSourceTests(unittest.TestCase):
    """Source that can change a value in a way that the reader does not follow must not give a certain value."""

    def assert_unknown(self, found, *settings):
        for setting in settings:
            self.assertEqual(found[setting], (None, "unknown"), setting)

    def test_cpp_variables_that_a_call_or_an_alias_can_change(self):
        for before in ("configure(qos);", "tune(qos);", "auto & q = qos; q.best_effort();", "auto & q{qos}; q.best_effort();",
                       "rclcpp::QoS * q = &qos; q->best_effort();", "a && change() && (qos.best_effort(), true);", "stream >> qos;",
                       'config_->get("reliability", qos);', 'get_parameter(std::string(get_name()) + ".qos", qos);',
                       "for (auto & qos : list) { use(qos); }", "for (auto & [t, qos] : list) { use(t); }"):
            with self.subTest(before):
                graph = extract_sources({"a.cpp": "void configure(rclcpp::QoS & q) { q.best_effort(); }\n" + CPP % (
                    'A() { rclcpp::QoS qos(1); %s create_publisher<M>("x", qos); }' % before)})
                self.assert_unknown(qos(graph), "reliability")

    def test_cpp_calls_that_only_read_keep_the_value(self):
        for before in ("show(qos);", 'RCLCPP_INFO(get_logger(), "%zu", qos.depth());', "auto copy = qos;", 'create_publisher<M>(t, qos);'):
            with self.subTest(before):
                graph = extract_sources({"a.cpp": "void show(const rclcpp::QoS & q) { print(q); }\n" + CPP % (
                    'A() { rclcpp::QoS qos(1); %s create_publisher<M>("x", qos); }' % before)})
                self.assertEqual(qos(graph, "x")["reliability"], ("reliable", "default"))

    def test_cpp_lambda_parameters_and_loops(self):
        self.assert_unknown(cpp_qos("qos", "rclcpp::QoS qos(1); auto f = [this](rclcpp::QoS qos) { g(qos); };"), "reliability")
        graph = extract_sources({"a.cpp": CPP % """A() {
    rclcpp::QoS qos(1); for (int i = 0; i < 2; ++i) { create_publisher<M>("x", qos); qos.best_effort(); } }"""})
        self.assert_unknown(qos(graph), "reliability")
        self.assertEqual(qos(graph)["depth"], (1, "explicit"))

    def test_cpp_preprocessor_branches_and_conditional_expressions(self):
        found = cpp_qos("qos", "rclcpp::QoS qos(1);\n#ifdef X\nqos.best_effort();\n#else\nqos.transient_local();\n#endif\n")
        self.assert_unknown(found, "reliability", "durability")
        found = cpp_qos("qos", "\n#ifdef X\nrclcpp::QoS qos(1);\n#else\nrclcpp::QoS qos(2);\n#endif\n")
        self.assert_unknown(found, "depth")
        self.assertEqual(found["reliability"], ("reliable", "default"))
        self.assert_unknown(cpp_qos("qos", "rclcpp::QoS qos(1); sim ? qos.reliable() : qos.best_effort();"), "reliability")

    def test_cpp_constants_belong_to_their_class(self):
        for body in ('A() : qos_(rclcpp::SensorDataQoS()) { create_publisher<M>("x", qos_); } const rclcpp::QoS qos_ = rclcpp::QoS(1);',
                     'A() { for (auto & [t, qos] : list) { create_publisher<M>("x", qos); } }\n'
                     "void f(const rclcpp::QoS & qos = rclcpp::QoS(5));"):
            with self.subTest(body):
                self.assert_unknown(qos(extract_sources({"a.cpp": CPP % body})), "reliability", "depth")
        graph = extract_sources({"a.cpp": 'class B { const int depth_ = 1; };\n'
                                          + CPP % 'A() { create_publisher<M>("x", depth_); } int depth_;'})
        self.assert_unknown(qos(graph), "depth")
        graph = extract_sources({"a.cpp": CPP % 'A() { create_publisher<M>("x", kDepth); } static constexpr int kDepth = 4;'})
        self.assertEqual(qos(graph)["depth"], (4, "explicit"))

    def test_many_reassignments_finish(self):
        found = cpp_qos("rclcpp::QoS(depth)", "int depth = 1; " + "depth = depth * 2; " * 40)
        self.assert_unknown(found, "depth")

    def test_action_status_profile(self):
        self.assertEqual(cpp_qos("rcl_action_qos_profile_status_default")["durability"], ("transient_local", "profile"))

    def test_one_helper_with_a_changed_variable_in_each_branch_keeps_both(self):
        graph = extract_sources({
            "a.cpp": CPP % """A() { add("/x"); }
  void add(const std::string & t) {
    rclcpp::QoS qos(10);
    if (be) { qos.best_effort(); create_publisher<M>(t, qos); } else { create_publisher<M>(t, qos); } }""",
            "b.py": NODE + """
from rclpy.qos import QoSProfile, ReliabilityPolicy
class B(Node):
  def f(self): self.add('/y')
  def add(self, t):
    qos = QoSProfile(depth=10)
    if be:
      qos.reliability = ReliabilityPolicy.BEST_EFFORT
      self.create_publisher(M, t, qos)
    else: self.create_publisher(M, t, qos)
"""})
        found = {name: [e["qos"]["settings"]["reliability"]["value"] for e in graph["endpoints"] if e["name"] == name]
                 for name in ("/x", "/y")}
        # The C++ reader does not compare the two branches of an `if`, so the second value is unknown.
        self.assertEqual(found, {"/x": ["best_effort", None], "/y": ["best_effort", "reliable"]})

    def test_overloaded_helpers_use_the_one_with_the_same_number_of_arguments(self):
        graph = extract_sources({"a.cpp": CPP % """A() { add("/x"); add("/y", rclcpp::QoS(1)); }
  void add(const std::string & t) { create_publisher<M>(t, 10); }
  void add(const std::string & t, const rclcpp::QoS & qos) { create_publisher<M>(t, qos); }"""})
        self.assertEqual(sorted((e["name"], e["qos"]["settings"]["depth"]["value"]) for e in graph["endpoints"]), [("/x", 10), ("/y", 1)])

    def test_python_objects_that_a_call_or_an_alias_can_change(self):
        change = "reliability = QoSReliabilityPolicy.BEST_EFFORT"
        for before in ("self.tune(qos)", f"other = qos; other.{change}", "setattr(qos, 'reliability', given)",
                       "\n    for qos in given: pass", "\n    with given as qos: pass", "\n    if (qos := given): pass",
                       f"(other := qos).{change}", f"items = [qos]; items[0].{change}", f"\n    def g(): qos.{change}\n    g()"):
            with self.subTest(before):
                self.assert_unknown(python_qos("qos", f"qos = QoSProfile(depth=1); {before}"), "reliability")
        for after in ("self.tune(self.qos)", f"other = self.qos; other.{change}"):
            self.assert_unknown(python_qos("self.qos", f"self.qos = QoSProfile(depth=1); {after}"), "reliability")
        self.assert_unknown(python_qos("QOS", module=f"QOS = QoSProfile(depth=1)\ndef g(): QOS.{change}"), "reliability")
        self.assertEqual(python_qos("qos", "qos = QoSProfile(depth=1); self.qos = qos; print(qos); "
                                    "self.get_logger().info(str(qos))")["reliability"], ("reliable", "default"))

    def test_python_names_from_an_inner_or_outer_scope(self):
        source = NODE + """
from rclpy.qos import QoSProfile
qos = QoSProfile(depth=1)
class A(Node):
  def f(self, given):
    %s
"""
        for body in ("g = lambda qos: self.create_publisher(M, 'x', qos)",
                     "[self.create_publisher(M, 'x', qos) for qos in given]",
                     "qos = given\n    def g(): self.create_publisher(M, 'x', qos)"):
            with self.subTest(body):
                self.assert_unknown(qos(extract_sources({"n.py": source % body})), "depth")

    def test_python_names_with_two_imports_are_unknown(self):
        graph = extract_sources({"n.py": NODE + """
from rclpy.qos import QoSProfile
try: from a_msgs.msg import Det
except ImportError: from b_msgs.msg import Det
try: from cfg import QOS
except ImportError: QOS = QoSProfile(depth=10)
class A(Node):
  def f(self): self.create_publisher(Det, 'x', QOS)
"""})
        self.assertIsNone(graph["endpoints"][0]["interface_type"])
        self.assert_unknown(qos(graph), "depth")

    def test_actions_without_the_full_namespace(self):
        for using, prefix in (("using namespace rclcpp_action;", ""), ("namespace ra = rclcpp_action;", "ra::"),
                              ("using rclcpp_action::create_client; using rclcpp_action::create_server;", "")):
            with self.subTest(using):
                graph = extract_sources({"a.cpp": using + CPP % f"""A() {{
    {prefix}create_client<F>(this, "f"); {prefix}create_server<F>(this, "g", a, b, c); create_client<S>("s"); }}"""})
                self.assertEqual({item[:3] for item in endpoints(graph)},
                                 {("action", "client", "f"), ("action", "server", "g"), ("service", "client", "s")})

    def test_alias_of_a_base_class_comes_before_a_global_alias(self):
        graph = extract_sources({
            "p/package.xml": package("p"), "p/other.hpp": "using Msg = std_msgs::msg::Bool;",
            "p/base.hpp": "class Base : public rclcpp::Node { protected: using Msg = std_msgs::msg::String; };",
            "p/a.cpp": 'class A : public Base { A() { create_publisher<Msg>("x", 1); } };'})
        self.assertEqual(interface_types(graph), {"x": "std_msgs/msg/String"})


class ReviewedQosTests(unittest.TestCase):
    def test_cpp_assignment_after_a_case_label_is_a_change(self):
        for label in ("case 1:", "case Mode::RELIABLE:", "default:"):
            settings = cpp_qos("q", "rclcpp::QoS q(10); switch (mode_) { " + label + " q = rclcpp::SensorDataQoS(); break; }")
            self.assertEqual(settings["reliability"], (None, "unknown"), label)

    def test_python_change_through_another_name_of_a_chained_assignment(self):
        settings = python_qos("a", "a = b = QoSProfile(depth=10); b.reliability = QoSReliabilityPolicy.BEST_EFFORT")
        self.assertEqual(settings["reliability"], (None, "unknown"))
        settings = python_qos("a", "a = b = QoSProfile(depth=10)")
        self.assertEqual(settings["reliability"][0], "reliable")


class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.path = Path(cls.directory.name) / "out" / "map.html"
        subprocess.run([sys.executable, str(SKILL_ROOT / "scripts" / "build_static_map.py"),
                        str(SKILL_ROOT / "fixtures" / "contracts_ws"), str(cls.path)], check=True, capture_output=True)
        cls.page = cls.path.read_text()
        cls.graph = json.loads(cls.page.split('type="application/json">', 1)[1].split("</script>", 1)[0])

    def test_fixture_findings(self):
        self.assertEqual({(c["kind"], c["name"]): [(f["type"], f["level"]) for f in c["findings"]]
                          for c in self.graph["connections"]},
                         {("topic", "/battery"): [("qos", "error")], ("topic", "/state"): [("qos", "warning")],
                          ("topic", "/log"): [("qos", "incomplete")], ("topic", "/mode"): [("interface", "error")],
                          ("service", "/reset"): [], ("action", "/dock"): []})

    def test_canvas_shows_errors_and_warnings_as_text(self):
        labels = re.findall(r'data-select="channel"[^>]*aria-label="([^"]+)"', self.page)
        self.assertEqual(sorted(labels), ["Action /dock", "Service /reset", "Topic /battery, 1 error", "Topic /log",
                                          "Topic /mode, 1 error", "Topic /state, 1 warning"])
        self.assertIn('<tspan class="error"> · 1 error</tspan>', self.page)

    def test_all_evidence_links_resolve_from_the_page(self):
        paths = []

        def collect(item):
            for key, child in item.items() if isinstance(item, dict) else enumerate(item) if isinstance(item, list) else ():
                if key == "evidence":
                    paths.append(child["path"])
                else:
                    collect(child)
        collect(self.graph)
        self.assertGreater(len(paths), 20)
        for path in set(paths):
            self.assertTrue((self.path.parent / path).resolve().is_file(), path)


@unittest.skipUnless(viewer.BROWSER, "no Chrome or Chromium is installed")
class ContractBrowserTests(unittest.TestCase):
    drive = viewer.BrowserTests.drive

    @classmethod
    def setUpClass(cls):
        cls.graph = builder.extract(SKILL_ROOT / "fixtures" / "contracts_ws")

    def test_overview_lists_findings_and_opens_the_connection(self):
        result = self.drive("""const overview = text('#details');
            click([...document.querySelectorAll('#details [data-select=connection]')].find(e => e.textContent === '/battery'));
            return {overview, details: text('#details'), tables: document.querySelectorAll('#details table').length};""")
        self.assertIn("Errors: these cannot communicate 2", result["overview"])
        self.assertIn("1 with a warning", result["overview"])
        self.assertIn("1 not established from source", result["overview"])
        for part in ("Incompatible QoS. reliability: offered best_effort, requested reliable", "float32 volts",
                     "robot_msgs/msg/Battery.msg:1", "Publisher QoS", "from a named Humble profile: rclcpp::SensorDataQoS",
                     "Subscriber QoS", "written in source: ReliabilityPolicy.RELIABLE", "ROS 2 Humble default"):
            self.assertIn(part, result["details"])
        self.assertEqual(result["tables"], 2)

    def test_service_and_action_connections_show_their_contract(self):
        result = self.drive("""const open = key => { click(item('channel', key)); click(one('#details [data-select=connection]')); return text('#details'); };
            return {service: open('service /reset'), action: open('action /dock'), log: open('topic /log')};""")
        for part in ("service client operator/Operator", "service server robot/Robot", "bool soft"):
            self.assertIn(part, result["service"])
        self.assertNotIn("QoS", result["service"])
        self.assertIn("string dock", result["action"])
        self.assertIn("external", result["log"])
        self.assertIn("Not established", result["log"])

    def test_source_text_is_escaped(self):
        graph = extract_sources({
            "m/package.xml": package("m"), "m/msg/X.msg": "# <img src=x onerror=boom>\n",
            "m/a.cpp": """class P : public rclcpp::Node { P() { create_publisher<m::msg::X>("/t", f("<b id='bad'>")); } };
class S : public rclcpp::Node { S() { create_subscription<m::msg::X>("/t", 1, cb); } };"""})
        result = self.drive("""click(item('channel', 'topic /t')); click(one('#details [data-select=connection]'));
            return {text: text('#details'), tags: document.querySelectorAll('#details img, #bad').length};""", graph)
        self.assertIn("<img src=x", result["text"])
        self.assertEqual(result["tags"], 0)

    def test_finding_text_fits_its_box(self):
        result = self.drive("""return {outside: [...document.querySelectorAll('#canvas .channel text')].filter(text => {
            const a = text.getBBox(), b = text.closest('g').querySelector('rect').getBBox();
            return a.x + a.width > b.x + b.width; }).map(text => text.textContent)};""")
        self.assertEqual(result["outside"], [])


if __name__ == "__main__":
    unittest.main()
