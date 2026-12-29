"""Cases in which the launch file or the code looks clear, but ROS 2 Humble gives another name."""

import sys
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(SKILL_ROOT / "scripts"), str(Path(__file__).parent)]

from test_launch_views import CMAKE, DRIVE, TALK, linked, names, python_view, topics, xml_view  # noqa: E402


INLINE = '<node pkg="p" exec="drive"><param name="command_topic" value="inline"/></node>'
READ = 'std::string topic = get_parameter("command_topic").as_string();'
DECLARE = 'declare_parameter("command_topic", "cmd_vel");'


def drive(old, new):
    assert old in DRIVE
    return {"p/drive.cpp": DRIVE.replace(old, new)}


def tool(body, base='super().__init__("tool")', init="rclpy.init()"):
    lines = "".join(f"        {line}\n" for line in [base, *body.split("\n"), "self.create_subscription(String, topic, print, 10)"])
    return {"p/setup.py": "setup(entry_points={'console_scripts': ['tool = p.tool:main']})", "p/p/tool.py":
            "import rclpy\nfrom rclpy.node import Node\nfrom rclpy.parameter import Parameter\nfrom std_msgs.msg import String\n"
            f"class Tool(Node):\n    def __init__(self):\n{lines}def main():\n    {init}\n    rclpy.spin(Tool())\n"}


class ParameterTests(unittest.TestCase):
    def assert_topics(self, expected, body, more):
        self.assertEqual(topics(xml_view(body, **more)), expected)

    def test_code_that_can_replace_the_launch_value_keeps_the_name_unresolved(self):
        self.assert_topics(["/inline"], INLINE, {})
        for old, new in ((DECLARE, 'declare_parameter("command_topic", "cmd_vel", rcl_interfaces::msg::ParameterDescriptor(), true);'),
                         (READ, f'set_parameter(rclcpp::Parameter("command_topic", "forced")); {READ}'),
                         (READ, f"set_parameters(all); {READ}"),
                         ('Node("drive")', 'Node("drive", rclcpp::NodeOptions().append_parameter_override("command_topic", "forced"))'),
                         ('Node("drive")', 'Node("drive", rclcpp::NodeOptions().parameter_overrides({{"command_topic", "forced"}}))'),
                         ("std::make_shared<Drive>()", 'options); options.append_parameter_override("command_topic", "x"); '
                                                       "rclcpp::spin(std::make_shared<Drive>(options)")):
            with self.subTest(new):
                self.assert_topics([None], INLINE, drive(old, new))
        for harmless in ('rclcpp::Parameter("use_sim_time", true)', 'rclcpp::Parameter(HEARTBEAT, true)', 'rclcpp::Parameter("other", text)'):
            with self.subTest(harmless):
                self.assert_topics(["/inline"], INLINE, drive(READ, f"set_parameter({harmless}); {READ}"))

    def test_parameter_that_the_code_does_not_declare_does_not_get_the_launch_value(self):
        read = 'std::string topic; get_parameter_or("command_topic", topic, std::string("dflt"));'
        self.assert_topics([None], INLINE, {"p/drive.cpp": DRIVE.replace(DECLARE, "").replace(READ, read)})
        self.assert_topics(["/inline"], INLINE, drive(READ, read))
        self.assert_topics(["/inline"], INLINE, drive(DECLARE, 'declare_parameter<std::string>("command_topic");'))

    def test_parameter_of_another_node_is_not_a_parameter_of_this_node(self):
        self.assert_topics([None], INLINE, drive("= get_parameter", "= other_->get_parameter"))
        self.assert_topics(["/inline"], INLINE, drive(READ, f'auto node = shared_from_this(); {READ.replace("= get", "= node->get")}'))

    def test_python_code_follows_the_same_rules(self):
        body = INLINE.replace("drive", "tool")
        declare, read = "self.declare_parameter('command_topic', 'cmd_vel')", "topic = self.get_parameter('command_topic').value"
        self.assert_topics(["/inline"], body, tool(f"{declare}\n{read}"))
        for more in (tool(f"self.declare_parameter('command_topic', 'cmd_vel', ignore_override=True)\n{read}"),
                     tool(f"{declare}\nself.set_parameters([Parameter('command_topic', value='forced')])\n{read}"), tool(read),
                     tool(f"{declare}\n{read.replace('self.', 'self.other.')}"),
                     tool(f"{declare}\n{read}", "super().__init__('tool', parameter_overrides=[Parameter('command_topic', value='x')])"),
                     tool(f"{declare}\n{read}", init="rclpy.init(args=[])")):
            with self.subTest(more["p/p/tool.py"]):
                self.assert_topics([None], body, more)

    def test_flow_mapping_in_a_parameter_file_is_not_a_missing_value(self):
        body = '<node pkg="p" exec="drive"><param from="$(dirname)/f.yaml"/></node>'
        more = {"p/drive.cpp": DRIVE.replace("command_topic", "topics.cmd")}
        for text, expected in (("topics: {cmd: from_file}", None), ("topics: {}", "/cmd_vel"), ("topics:\n      cmd: from_file", "/from_file")):
            with self.subTest(text):
                self.assert_topics([expected], body, {**more, "p/launch/f.yaml": f"/**:\n  ros__parameters:\n    {text}\n"})

    def test_value_that_yaml_reads_differently_is_unresolved(self):
        self.assert_topics([None], INLINE.replace('"inline"', "\"'q'\""), {})

    def test_parameter_on_the_command_line_can_name_a_node(self):
        self.assert_topics([None], '<node pkg="p" exec="drive" args="--ros-args -p drive:command_topic:=x"/>', {})

    def test_own_parameters_are_for_the_name_that_the_launch_file_gives(self):
        body = INLINE.replace("><", ' name="given" namespace="ns" args="--ros-args -r __node:=other"><', 1)
        view = xml_view(body)
        self.assertEqual((names(view), topics(view)), (["/ns/other"], ["/ns/cmd_vel"]))

    def test_own_parameters_reach_a_node_with_its_own_namespace_in_a_group(self):
        view = python_view("""GroupAction([PushRosNamespace('g'), Node(package='p', executable='drive', name='dd', namespace='own',
          parameters=[{'command_topic': 'mine'}])])""")
        self.assertEqual((names(view), topics(view)), (["/g/own/dd"], ["/g/own/mine"]))

    def test_value_that_only_one_branch_sets_is_unresolved(self):
        declare = 'declare_parameter("filtered", "scan_filtered")'
        for code, expected in ((f'std::string topic = "scan"; if (on) {{ topic = {declare}; }}', None),
                               (f'std::string topic = "scan"; if (on) topic = {declare};', None),
                               (f'std::string topic; if (on) topic = {declare}; else topic = {DECLARE[:-1]};', None),
                               (f'{DECLARE} std::string topic = "scan"; if (on) get_parameter("command_topic", topic);', None),
                               (f'{DECLARE} std::string topic = "scan"; if (on) {{ get_parameter("command_topic", topic); }}', None),
                               (f'{DECLARE} std::string topic = "scan"; if (on && get_parameter("command_topic", topic)) {{}}', None),
                               (f'{DECLARE} std::string topic = "scan"; if (!get_parameter("command_topic", topic)) {{ return; }}', "/cmd_vel"),
                               (f'{DECLARE} std::string topic = "scan"; get_parameter("command_topic", topic);', "/cmd_vel"),
                               (f'std::string topic = "scan"; topic = {declare};', "/scan_filtered")):
            with self.subTest(code):
                self.assert_topics([expected], '<node pkg="p" exec="drive"/>', {"p/drive.cpp": DRIVE.replace(DECLARE, "").replace(READ, code)})

    def test_member_that_only_one_branch_sets_is_unresolved(self):
        first, second = (f'topic_ = declare_parameter("{name}", "{name}");' for name in ("one", "two"))
        for code, initial, expected in ((f"if (on) {first} else {second}", "", None), (f"if (on) {{ {first} }}", ' = "scan"', None),
                                        (first, ' = "scan"', "/one"), (first, "", "/one")):
            with self.subTest(code + initial):
                source = DRIVE.replace(DECLARE, "").replace(READ, code).replace("(topic,", "(topic_,")
                more = {"p/drive.cpp": source.replace("  }\n};", f"  }}\n  std::string topic_{initial};\n}};")}
                self.assert_topics([expected], '<node pkg="p" exec="drive"/>', more)

    def test_python_value_that_only_one_branch_sets_is_unresolved(self):
        body, declare = '<node pkg="p" exec="tool"/>', "self.declare_parameter('filtered', 'scan_filtered').value"
        for code, expected in ((f"topic = 'scan'\nif on:\n    topic = {declare}", None),
                               (f"if on:\n    self.t = {declare}\nelse:\n    self.t = 'scan'\ntopic = self.t", None),
                               (f"topic = {declare} if on else 'scan'", None), (f"topic = 'scan'\ntopic = {declare}", "/scan_filtered")):
            with self.subTest(code):
                self.assert_topics([expected], body, tool(code))

    def test_python_attribute_that_setattr_can_change_is_unresolved(self):
        for code, expected in (("for k, v in given.items():\n    setattr(self, k, v)", None), ("setattr(self, 't', given)", None),
                               ("self.__dict__.update(given)", None), ("vars(self).update(given)", None), ("setattr(self, 'other', given)", "/a")):
            with self.subTest(code):
                self.assert_topics([expected], '<node pkg="p" exec="tool"/>', tool(f"self.t = 'a'\n{code}\ntopic = self.t"))


class NameTests(unittest.TestCase):
    def test_namespace_in_code_that_is_not_known_keeps_the_names_unresolved(self):
        node = '<node pkg="p" exec="drive"/>'
        own = DRIVE.replace("Drive()", "explicit Drive(const std::string & ns)", 1).replace('Node("drive")', 'Node("drive", ns)')
        named = """int main() { std::string ns = getenv("NS"); auto node = rclcpp::Node::make_shared("c5", ns);
          auto pub = node->create_publisher<std_msgs::msg::String>("out", 10); }"""
        for source in (own.replace("<Drive>()", '<Drive>(getenv("NS"))'), named):
            with self.subTest(source):
                view = xml_view(node, **{"p/drive.cpp": source})
                self.assertEqual((names(view), topics(view)), ([None], [None]))
                self.assertIn("namespace", view["nodes"][0]["reason"])
        for source, expected in ((own.replace("<Drive>()", '<Drive>("r1")'), "/r1/drive"),
                                 (DRIVE.replace('Node("drive")', 'Node("drive", rclcpp::NodeOptions())'), "/drive"),
                                 (named.replace("std::string ns = getenv(\"NS\")", "rclcpp::NodeOptions ns"), "/c5"),
                                 (named.replace("std::string ns = getenv(\"NS\")", "auto ns = rclcpp::NodeOptions()"), "/c5")):
            with self.subTest(source):
                self.assertEqual(names(xml_view(node, **{"p/drive.cpp": source})), [expected])
        for value, expected in (("os.getenv('NS')", None), ("'r1'", "/r1/tool")):
            view = xml_view('<node pkg="p" exec="tool"/>', **tool("topic = 't'", f"super().__init__('tool', namespace={value})"))
            self.assertEqual(names(view), [expected])

    def test_constructor_without_arguments_uses_its_defaults(self):
        source = DRIVE.replace("Drive()", 'explicit Drive(const std::string & name = "fusion")', 1).replace('Node("drive")', "Node(name)")
        self.assertEqual(names(xml_view('<node pkg="p" exec="drive"/>', **{"p/drive.cpp": source})), ["/fusion"])

    def test_component_that_does_not_pass_its_options_on_is_unresolved(self):
        body = """ComposableNodeContainer(package='rclcpp_components', executable='component_container', name='box', namespace='',
          composable_node_descriptions=[ComposableNode(package='p', plugin='Talk', name='given', namespace='cn')])"""
        for call, expected in (('Node("talk")', None), ('Node("talk", rclcpp::NodeOptions())', None), ('Node("talk", options)', "/cn/given"),
                               ('Node("talk", rclcpp::NodeOptions(options).use_intra_process_comms(true))', "/cn/given")):
            with self.subTest(call):
                view = python_view(body, **{"p/CMakeLists.txt": CMAKE + 'rclcpp_components_register_nodes(lib "Talk")', "p/talk.cpp":
                                            TALK.replace('Talk() : Node("talk")', f"explicit Talk(const rclcpp::NodeOptions & options) : {call}")})
                self.assertEqual(names(view)[1], expected)
                self.assertEqual(topics(view, 1)[0], expected and "/cn/chatter")

    def test_launch_argument_with_the_name_of_the_pushed_namespace_changes_it(self):
        self.assertEqual(names(xml_view('<arg name="ros_namespace" default="/robot"/><node pkg="p" exec="drive"/>')), [None])

    def test_changes_through_a_reference_and_a_start_without_arguments_are_seen(self):
        view = xml_view('<node pkg="p" exec="drive"/>', **drive(READ, 'std::string topic = "a"; std::string & q = topic; q = "b";'))
        self.assertEqual(topics(view), [None])
        view = xml_view('<node pkg="p" exec="drive" name="z"/>', **drive("int main() {", "int main() { rclcpp::init(0, nullptr);"))
        self.assertEqual(names(view), [None])


class ConnectionTests(unittest.TestCase):
    def test_conditions_on_different_values_of_an_argument_are_opposite(self):
        talk, listen = (f"Node(package='p', executable='{name}', condition=" for name in ("talk", "listen"))
        for first, second, count in (("LaunchConfigurationEquals('m', 'a')", "LaunchConfigurationEquals('m', 'b')", 0),
                                     ("LaunchConfigurationEquals('m', 'a')", "LaunchConfigurationEquals('m', 'a')", 1),
                                     ("LaunchConfigurationEquals('m', 'a')", "LaunchConfigurationNotEquals('m', 'b')", 1),
                                     ("LaunchConfigurationNotEquals('m', 'a')", "LaunchConfigurationNotEquals('m', 'b')", 1),
                                     ("LaunchConfigurationEquals('m', 'a')", "LaunchConfigurationEquals('n', 'b')", 1)):
            with self.subTest(first + second):
                view = python_view(f"DeclareLaunchArgument('m'), {talk}{first}), {listen}{second})")
                self.assertEqual(len(linked(view)), count)
        for second, count in (("!= 'a'", 0), ("== 'b'", 0), ("== 'a'", 1), ("!= 'b'", 1)):
            with self.subTest(second):
                view = xml_view(f"""<arg name="m"/><node pkg="p" exec="talk" if="$(eval &quot;'$(var m)' == 'a'&quot;)"/>
                  <node pkg="p" exec="listen" if="$(eval &quot;'$(var m)' {second}&quot;)"/>""")
                self.assertEqual(len(linked(view)), count)

    def test_escaped_quotes_in_an_expression_are_read(self):
        for first, second in ((r"'\'$(var m)\' == \'map\''", r"'\'$(var m)\' != \'map\''"), (r"'(\'$(var m)\' == \'map\')'", r"'not (\'$(var m)\' == \'map\')'"),
                              ("&quot;'$(var m)' == 'map'&quot;", "&quot;'$(var m)' != 'map'&quot;"), (r"&quot;\&quot;$(var m)\&quot; == 'map'&quot;", "'False'")):
            with self.subTest(first):
                view = xml_view(f"""<arg name="m" default="map"/><group if="$(eval {first})"><node pkg="p" exec="talk"/></group>
                  <group if="$(eval {second})"><node pkg="p" exec="listen"/></group>""")
                self.assertEqual([node["starts"] for node in view["nodes"]], [True, False])
                self.assertEqual(linked(view), [])
                view = xml_view(f"""<arg name="m"/><node pkg="p" exec="talk" if="$(eval {first})"/>
                  <node pkg="p" exec="listen" if="$(eval {second})"/>""")
                self.assertEqual(linked(view), [])

    def test_node_has_the_endpoints_of_its_base_class(self):
        base = """class Base : public rclcpp::Node {
public:
  Base(std::string n) : Node(n) { sub_ = create_subscription<std_msgs::msg::String>("t", 10, cb); }
  virtual void setup() { own_ = create_publisher<std_msgs::msg::String>("~/base", 10); }
};
class Drive : public Base {
public:
  Drive() : Base("drive") {}
  %s
};
int main() { rclcpp::spin(std::make_shared<Drive>()); }
"""
        body = '<node pkg="p" exec="drive"/><node pkg="p" exec="talk"><remap from="chatter" to="t"/></node>'
        for own, expected in (("", ["/t", "/drive/base"]), ("void setup() override {}", ["/t"]),
                              ("void setup() override { Base::setup(); }", ["/t", "/drive/base"])):
            with self.subTest(own):
                view = xml_view(body, **{"p/drive.cpp": base % own})
                self.assertEqual(topics(view), expected)
                self.assertEqual(linked(view), [("/talk", "/drive", "/t")])

    def test_python_node_has_the_endpoints_of_its_base_class(self):
        more = tool("topic = 't'")
        more["p/p/tool.py"] = more["p/p/tool.py"].replace("def main", "class Own(Tool):\n    pass\ndef main").replace("spin(Tool", "spin(Own")
        self.assertEqual(topics(xml_view('<node pkg="p" exec="tool"/>', **more)), ["/t"])


if __name__ == "__main__":
    unittest.main()
