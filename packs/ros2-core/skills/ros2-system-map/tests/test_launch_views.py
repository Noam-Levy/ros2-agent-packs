"""Final names and connections of the nodes that a launch file starts."""

import json
import sys
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(SKILL_ROOT / "scripts"), str(Path(__file__).parent)]

from test_launch_exploration import IMPORTS, PACKAGE, extract_sources  # noqa: E402


CMAKE = """project(p)
add_executable(talk talk.cpp)
add_executable(listen listen.cpp)
add_executable(drive drive.cpp)
"""
TALK = """
class Talk : public rclcpp::Node {
public:
  Talk() : Node("talk") {
    pub_ = create_publisher<std_msgs::msg::String>("chatter", 10);
    abs_ = create_publisher<std_msgs::msg::String>("/abs", 10);
    own_ = create_publisher<std_msgs::msg::String>("~/state", 10);
  }
};
int main() { rclcpp::spin(std::make_shared<Talk>()); }
"""
LISTEN = """
class Listen : public rclcpp::Node {
public:
  Listen() : Node("listen") {
    sub_ = create_subscription<std_msgs::msg::String>("chatter", rclcpp::QoS(10).transient_local(), cb);
  }
};
int main() { rclcpp::spin(std::make_shared<Listen>()); }
"""
DRIVE = """
class Drive : public rclcpp::Node {
public:
  Drive() : Node("drive") {
    declare_parameter("command_topic", "cmd_vel");
    std::string topic = get_parameter("command_topic").as_string();
    sub_ = create_subscription<std_msgs::msg::String>(topic, 10, cb);
  }
};
int main() { rclcpp::spin(std::make_shared<Drive>()); }
"""
SOURCES = {**PACKAGE, "p/CMakeLists.txt": CMAKE, "p/talk.cpp": TALK, "p/listen.cpp": LISTEN, "p/drive.cpp": DRIVE}
FOUND = "from ament_index_python.packages import get_package_share_directory\nimport os\nfrom launch.conditions import *\n" \
        "from launch.launch_description_sources import *\n"


def views(files):
    graph = extract_sources({**SOURCES, **files})
    return {view["id"].rsplit("/", 1)[1]: view for view in graph["launch_views"]}


def python_view(body, **more):
    """Return the view of a Python launch file with these actions."""
    text = f"{IMPORTS}{FOUND}def generate_launch_description():\n    return LaunchDescription([{body}])\n"
    return views({"p/launch/a.launch.py": text, **more})["a.launch.py"]


def xml_view(body, **more):
    return views({"p/launch/a.launch.xml": f"<launch>{body}</launch>", **more})["a.launch.xml"]


def names(view):
    return [node["name"] for node in view["nodes"]]


def topics(view, node=0):
    """Return the final names of the endpoints of a node."""
    return [item["name"] for item in view["endpoints"] if item["node"] == view["nodes"][node]["id"]]


def linked(view):
    """Return (source node, target node, name) of each connection."""
    nodes = {node["id"]: node["name"] for node in view["nodes"]}
    ends = {item["id"]: nodes[item["node"]] for item in view["endpoints"]}
    return [(ends[item["source"]], ends[item["target"]], item["name"]) for item in view["connections"]]


class NodeNameTests(unittest.TestCase):
    def test_launch_name_namespace_and_pushed_namespaces_give_the_name(self):
        view = xml_view("""<node pkg="p" exec="talk"/>
          <node pkg="p" exec="talk" name="left" namespace="arm"/>
          <group><push-ros-namespace namespace="robot"/>
            <node pkg="p" exec="talk"/>
            <node pkg="p" exec="talk" namespace="arm"/>
            <node pkg="p" exec="talk" namespace="/arm"/>
            <group><push-ros-namespace namespace="base"/><node pkg="p" exec="talk" name="deep"/></group>
            <node pkg="p" exec="talk" name="after"/>
          </group><node pkg="p" exec="talk" name="last"/>""")
        self.assertEqual(names(view), ["/talk", "/arm/left", "/robot/talk", "/robot/arm/talk", "/arm/talk", "/robot/base/deep",
                                       "/robot/after", "/last"])
        self.assertEqual([node["origin"] for node in view["nodes"][:2]], ["code", "launch file"])

    def test_undecided_part_keeps_the_name_unresolved(self):
        view = xml_view("""<arg name="robot"/><arg name="side" default="left"/>
          <node pkg="p" exec="talk" namespace="$(var robot)"/><node pkg="p" exec="talk" namespace="$(var side)"/>
          <node pkg="p" exec="talk" name="cam_$(var robot)"/>""")
        self.assertEqual(names(view), [None, "/left/talk", None])
        self.assertEqual([node["expression"] for node in view["nodes"]], ["$(var robot)/talk", "/left/talk", "/cam_$(var robot)"])
        self.assertEqual([item["name"] for item in view["endpoints"][:3]], [None, "/abs", None])
        self.assertEqual([(item["name"], item["default"]) for item in view["arguments"]],
                         [("robot", None), ("side", {"value": "left", "expression": "left"})])

    def test_ros_arguments_of_a_node_win(self):
        view = xml_view("""<node pkg="p" exec="talk" name="given" namespace="ns" args="--ros-args -r __node:=other -r chatter:=words"/>
          <node pkg="p" exec="talk" ros_args="-r __ns:=/far"/>""")
        self.assertEqual(names(view), ["/ns/other", "/far/talk"])
        self.assertEqual(topics(view)[0], "/ns/words")

    def test_name_in_the_code_follows_constructors(self):
        view = views({"p/launch/a.launch.xml": '<launch><node pkg="p" exec="talk"/><node pkg="p" exec="tool"/></launch>',
                      "p/talk.cpp": """class Base : public rclcpp::Node { public:
                          Base(const std::string & name, const std::string & ns = "") : rclcpp::Node(name, ns) {} };
                        class Talk : public Base { public: explicit Talk(std::string name) : Base(name, "base") {} ~Talk() {} };
                        int main() { auto node = std::make_shared<Talk>("made"); }""",
                      "p/setup.py": "setup(entry_points={'console_scripts': ['tool = p.tool:main']})",
                      "p/p/tool.py": """from rclpy.node import Node
class Tool(Node):
    def __init__(self, name='tool'):
        super().__init__(name, namespace='inner')
def main():
    Tool('named')
"""})["a.launch.xml"]
        self.assertEqual(names(view), ["/base/made", "/inner/named"])

    def test_node_with_arguments_of_its_own_stays_unresolved(self):
        view = xml_view('<node pkg="p" exec="talk" name="given"/>', **{
            "p/talk.cpp": TALK.replace('Node("talk")', 'Node("talk", rclcpp::NodeOptions().use_global_arguments(false))')})
        self.assertEqual(names(view), [None])
        self.assertIn("its own ROS arguments", view["nodes"][0]["reason"])


class EndpointNameTests(unittest.TestCase):
    def test_names_are_expanded_and_then_remapped(self):
        view = xml_view("""<node pkg="p" exec="talk" name="a" namespace="r"/>
          <node pkg="p" exec="talk" name="b" namespace="r"><remap from="chatter" to="words"/><remap from="/abs" to="~/abs"/>
            <remap from="~/state" to="/state"/></node>
          <node pkg="p" exec="talk" name="c" namespace="r"><remap from="/chatter" to="wrong"/><remap from="abs" to="wrong"/></node>
          <node pkg="p" exec="talk" name="d"><remap from="chatter" to="first"/><remap from="chatter" to="second"/>
            <remap from="first" to="third"/></node>""")
        self.assertEqual(topics(view, 0), ["/r/chatter", "/abs", "/r/a/state"])
        self.assertEqual(topics(view, 1), ["/r/words", "/r/b/abs", "/state"])
        self.assertEqual(topics(view, 2), ["/r/chatter", "/abs", "/r/c/state"])
        self.assertEqual(topics(view, 3), ["/first", "/abs", "/d/state"])
        step, = view["endpoints"][3]["steps"]
        self.assertEqual((step["kind"], step["applies"], step["evidence"]["path"]), ("remapping", True, "p/launch/a.launch.xml"))

    def test_remapping_that_is_not_decided_keeps_the_name_unresolved(self):
        view = xml_view("""<arg name="x"/><node pkg="p" exec="talk"><remap from="$(var x)" to="words"/></node>
          <node pkg="p" exec="talk"><remap from="chatter" to="$(var x)"/></node>""")
        self.assertEqual((topics(view, 0), topics(view, 1)), ([None] * 3, [None, "/abs", "/talk/state"]))
        self.assertIn("whether a remapping applies", view["endpoints"][0]["reason"])

    def test_pushed_remapping_wins_over_the_own_one(self):
        view = xml_view("""<group><set_remap from="chatter" to="pushed"/>
          <node pkg="p" exec="talk"><remap from="chatter" to="own"/></node></group><node pkg="p" exec="talk"/>""")
        self.assertEqual([topics(view, 0)[0], topics(view, 1)[0]], ["/pushed", "/chatter"])

    def test_action_moves_only_with_all_its_topics_and_services(self):
        action = TALK.replace("own_ =", 'act_ = rclcpp_action::create_client<p::action::Go>(this, "go"); own_ =')
        parts = "".join(f'<remap from="go/_action/{part}" to="run/_action/{part}"/>'
                        for part in ("send_goal", "cancel_goal", "get_result", "feedback", "status"))
        view = xml_view(f"""<node pkg="p" exec="talk"><remap from="go" to="run"/></node><node pkg="p" exec="talk">{parts}</node>
          <node pkg="p" exec="talk"><remap from="go/_action/status" to="run/_action/status"/></node>""", **{"p/talk.cpp": action})
        self.assertEqual([[name for name in topics(view, node) if name in {"/go", "/run", None}] for node in range(3)],
                         [["/go"], ["/run"], [None]])
        step, = next(item for item in view["endpoints"] if item["name"] == "/go")["steps"]
        self.assertIsNone(step["applies"])


class ParameterTests(unittest.TestCase):
    def drive(self, body, **more):
        view = xml_view(body, **more)
        item, = view["endpoints"]
        step = item["steps"][0]
        return item["name"], step["origin"], step["evidence"]

    def test_value_comes_from_the_launch_file_its_parameter_file_or_the_code(self):
        config = {"p/config/a.yaml": "/**:\n  ros__parameters:\n    command_topic: from_file\n"}
        file = '<param from="$(find-pkg-share p)/config/a.yaml"/>'
        self.assertEqual(self.drive('<node pkg="p" exec="drive"/>'), ("/cmd_vel", "default in code", {"path": "p/drive.cpp", "line": 5}))
        self.assertEqual(self.drive(f'<node pkg="p" exec="drive">{file}</node>', **config),
                         ("/from_file", "parameter file", {"path": "p/config/a.yaml", "line": 3}))
        self.assertEqual(self.drive(f'<node pkg="p" exec="drive">{file}<param name="command_topic" value="inline"/></node>', **config),
                         ("/inline", "launch file", {"path": "p/launch/a.launch.xml", "line": 1}))

    def test_keys_of_a_parameter_file_select_the_node(self):
        config = """drive:\n  ros__parameters:\n    command_topic: root
r:\n  drive:\n    ros__parameters:\n      command_topic: inner
/**:\n  ros__parameters:\n    other: 1\n"""
        node = '<node pkg="p" exec="drive" {}><param from="$(find-pkg-share p)/a.yaml"/></node>'
        for attributes, expected in (("", "/root"), ('namespace="r"', "/r/inner"), ('namespace="q"', "/q/cmd_vel")):
            self.assertEqual(self.drive(node.format(attributes), **{"p/a.yaml": config})[0], expected)
        # Values for all nodes that come before the values for this node do not win.
        both = "/**:\n  ros__parameters:\n    command_topic: all\ndrive:\n  ros__parameters:\n    command_topic: mine\n"
        self.assertEqual(self.drive(node.format(""), **{"p/a.yaml": both})[0], "/mine")

    def test_file_that_is_not_certain_keeps_the_name_unresolved(self):
        body = """Node(package='p', executable='drive', parameters=[Rewritten(source_file=os.path.join(
            get_package_share_directory('p'), 'a.yaml'), param_rewrites={})]),
            Node(package='p', executable='drive', parameters=[LaunchConfiguration('missing')])"""
        view = python_view(body, **{"p/a.yaml": "/**:\n  ros__parameters:\n    command_topic: before\n"})
        first, second = view["endpoints"]
        self.assertEqual((first["name"], second["name"]), (None, None))
        self.assertIn("changes the values", first["reason"])
        self.assertEqual(first["steps"][0]["value"]["expression"], "before")
        self.assertIn("cannot read the parameter file", second["reason"])

    def test_value_that_the_code_can_change_stays_unresolved(self):
        changed = DRIVE.replace("sub_ =", 'if (x) { topic = "other"; }\n sub_ =')
        self.assertEqual(xml_view('<node pkg="p" exec="drive"/>', **{"p/drive.cpp": changed})["endpoints"][0]["name"], None)

    def test_python_node_reads_its_parameters(self):
        view = views({"p/launch/a.launch.xml": '<launch><node pkg="p" exec="tool"><param name="b" value="given"/></node></launch>',
                      "p/setup.py": "setup(entry_points={'console_scripts': ['tool = p.tool:main']})",
                      "p/p/tool.py": """from rclpy.node import Node
from std_msgs.msg import String
class Tool(Node):
    def __init__(self):
        super().__init__('tool')
        self.declare_parameter('a', 'first')
        self.b = self.declare_parameter('b', 'second').value
        a = self.get_parameter('a').get_parameter_value().string_value
        self.create_publisher(String, a, 1)
        self.create_publisher(String, self.b, 1)
        self.create_publisher(String, f'{self.get_name()}/x', 1)
def main():
    Tool()
"""})["a.launch.xml"]
        self.assertEqual(sorted(topics(view)), ["/first", "/given", "/tool/x"])


class ViewTests(unittest.TestCase):
    def test_instances_of_one_implementation_have_their_own_connections(self):
        view = xml_view("""<node pkg="p" exec="talk" namespace="a"/><node pkg="p" exec="talk" namespace="b"/>
          <node pkg="p" exec="listen" namespace="b"/>""")
        self.assertEqual(linked(view), [("/b/talk", "/b/listen", "/b/chatter")])
        finding, = view["connections"][0]["findings"]
        self.assertEqual(finding["level"], "error")
        self.assertEqual([node["implementation"] for node in view["nodes"]], ["p/Talk", "p/Talk", "p/Listen"])

    def test_includes_receive_arguments_and_each_file_has_a_view(self):
        robot = """<launch><arg name="ns" default="unused"/><arg name="topic" default="chatter"/>
          <group><push-ros-namespace namespace="$(var ns)"/><node pkg="p" exec="talk"><remap from="chatter" to="$(var topic)"/></node></group></launch>"""
        found = views({"p/launch/robot.launch.xml": robot, "p/launch/top.launch.xml": """<launch>
          <include file="$(find-pkg-share p)/launch/robot.launch.xml"><arg name="ns" value="one"/></include>
          <include file="$(dirname)/robot.launch.xml"><arg name="ns" value="two"/><arg name="topic" value="/words"/></include>
          <include file="$(find-pkg-share other)/x.launch.xml"/></launch>"""})
        self.assertEqual([(name, view["is_included"]) for name, view in found.items()],
                         [("robot.launch.xml", True), ("top.launch.xml", False)])
        self.assertEqual((names(found["robot.launch.xml"]), topics(found["robot.launch.xml"])[0]), (["/unused/talk"], "/unused/chatter"))
        view = found["top.launch.xml"]
        self.assertEqual(names(view), ["/one/talk", "/two/talk"])
        self.assertEqual([topics(view, 0)[0], topics(view, 1)[0]], ["/one/chatter", "/words"])
        self.assertEqual(view["files"], ["p/launch/top.launch.xml", "p/launch/robot.launch.xml"])
        self.assertEqual([item["reason"] for item in view["includes"]], [None, None, "no launch file with this name was read"])
        self.assertEqual([(item["name"], item["value"]["value"]) for item in view["includes"][1]["arguments"]],
                         [("ns", "two"), ("topic", "/words")])

    def test_include_changes_what_comes_after_it_and_a_group_undoes_that(self):
        # ROS 2 Humble started these names.
        inner = f"""{IMPORTS}def generate_launch_description():
    return LaunchDescription([DeclareLaunchArgument('v', default_value='inc'), PushRosNamespace('leak'),
        Node(package='p', executable='talk', name=['in_', LaunchConfiguration('v')])])"""
        include = "IncludeLaunchDescription(PythonLaunchDescriptionSource(os.path.join(get_package_share_directory('p'), 'inc.launch.py')))"
        after = "Node(package='p', executable='talk', name=['after_', LaunchConfiguration('v', default='none')])"
        more = {"p/inc.launch.py": inner}
        self.assertEqual(names(python_view(f"{include}, {after}", **more)), ["/leak/in_inc", "/leak/after_inc"])
        self.assertEqual(names(python_view(f"GroupAction([{include}]), {after}", **more)), ["/leak/in_inc", "/after_none"])
        late = f"TimerAction(period=1.0, actions=[{after}]), {include}"
        self.assertEqual(names(python_view(late, **more)), ["/leak/in_inc", "/leak/after_inc"])

    def test_conditions_mark_nodes_and_never_connect_opposites(self):
        view = xml_view("""<arg name="sim"/><arg name="debug" default="false"/>
          <node pkg="p" exec="talk" name="real" unless="$(var sim)"/><node pkg="p" exec="listen" name="fake" if="$(var sim)"/>
          <node pkg="p" exec="listen" name="always"/><node pkg="p" exec="listen" name="debug" if="$(var debug)"/>""")
        self.assertEqual([node["starts"] for node in view["nodes"]], [None, None, True, False])
        self.assertEqual(linked(view), [("/real", "/always", "/chatter")])
        self.assertTrue(view["connections"][0]["conditional"])
        self.assertEqual(view["nodes"][3]["conditions"], [{"text": "if $(var debug)", "holds": False}])
        self.assertEqual(topics(view, 3), ["/chatter"])

    def test_node_without_known_implementation_has_the_reason(self):
        view = xml_view('<node pkg="other" exec="tool" name="box"/><node pkg="other" exec="tool"/>')
        self.assertEqual((names(view), view["endpoints"]), (["/box", None], []))
        self.assertIn("not in the source", view["nodes"][0]["note"])

    def test_component_gets_only_what_the_launch_gives_it(self):
        # ROS 2 Humble started these names: the name and remappings of the container do not count for its components.
        body = """GroupAction([PushRosNamespace('g'), SetRemap('chatter', 'pushed'), ComposableNodeContainer(
            name='box', namespace='cn', package='rclcpp_components', executable='component_container', remappings=[('/abs', 'no')],
            composable_node_descriptions=[ComposableNode(package='p', plugin='Talk'),
                ComposableNode(package='p', plugin='Talk', name='l2', namespace='/far')])])"""
        view = python_view(body, **{"p/CMakeLists.txt": CMAKE + 'rclcpp_components_register_nodes(lib "Talk")',
                                    "p/talk.cpp": TALK.replace("Talk() : Node(\"talk\")", "explicit Talk(const rclcpp::NodeOptions & options) : Node(\"talk\", options)")})
        self.assertEqual(sorted(names(view)), ["/far/l2", "/g/cn/box", "/g/talk"])
        by_name = {node["name"]: i for i, node in enumerate(view["nodes"])}
        self.assertEqual(topics(view, by_name["/g/talk"]), ["/g/pushed", "/abs", "/g/talk/state"])

    def test_included_file_does_not_know_the_arguments_of_the_file_around_it(self):
        found = views({"p/top.launch.xml": '<launch><include file="$(dirname)/in.launch.xml"><arg name="ns" value="r1"/></include></launch>',
                       "p/in.launch.xml": '<launch><arg name="ns"/><node pkg="p" exec="talk" namespace="$(var ns)"/></launch>',
                       "p/empty.launch.xml": '<launch><arg name="ns"/></launch>'})
        self.assertEqual({name: names(view) for name, view in found.items()}, {"in.launch.xml": [None], "top.launch.xml": ["/r1/talk"]})

    def test_files_that_include_each_other_still_have_a_view(self):
        text = '<launch><node pkg="p" exec="talk"/><include file="$(dirname)/{}.launch.xml"/></launch>'
        found = views({"p/a.launch.xml": text.format("b"), "p/b.launch.xml": text.format("a")})
        self.assertEqual([(name, view["is_included"]) for name, view in found.items()], [("a.launch.xml", False), ("b.launch.xml", True)])
        self.assertEqual(found["a.launch.xml"]["includes"][-1]["reason"], "this file includes itself")

    def test_views_do_not_change_the_source_view_and_are_deterministic(self):
        files = {"p/launch/a.launch.xml": '<launch><node pkg="p" exec="talk"/><node pkg="p" exec="listen"/></launch>'}
        first, second = (json.dumps(extract_sources({**SOURCES, **files})) for _ in range(2))
        self.assertEqual(first, second)
        self.assertNotIn("effects", first)
        without = extract_sources(SOURCES)
        self.assertEqual([json.loads(first)[key] for key in ("nodes", "endpoints", "connections")],
                         [without[key] for key in ("nodes", "endpoints", "connections")])

    def test_view_does_not_hold_the_place_of_the_source_on_this_computer(self):
        view = xml_view("""<arg name="file" default="$(dirname)/talk.yaml"/>
          <include file="$(dirname)/b.launch.xml"><arg name="other" value="$(var file)"/></include><node pkg="p" exec="talk"/>""",
                        **{"p/launch/b.launch.xml": "<launch/>"})
        self.assertEqual(view["arguments"][0]["default"]["value"], "$(dirname p/launch)/talk.yaml")
        self.assertEqual(view["includes"][0]["file"], "p/launch/b.launch.xml")
        self.assertEqual(view["includes"][0]["arguments"][0]["value"]["value"], "$(dirname p/launch)/talk.yaml")


if __name__ == "__main__":
    unittest.main()
