import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
FIXTURE = SKILL_ROOT / "fixtures" / "launch_ws"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import build_static_map as builder  # noqa: E402


def extract_sources(files):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return builder.extract(root)


def values(settings):
    return [item["value"] for item in settings]


def remaps(item):
    return [(r["from"]["value"], r["to"]["value"]) for r in item["remappings"]]


PACKAGE = {"p/package.xml": "<package><name>p</name></package>"}
IMPORTS = """
from launch import LaunchDescription
from launch.actions import *
from launch.substitutions import *
from launch_ros.actions import *
from launch_ros.descriptions import ComposableNode
"""


def python_launch(body, **more):
    return extract_sources({**PACKAGE, "p/launch/a.launch.py": IMPORTS + body, **more})


class LaunchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = builder.extract(FIXTURE)
        cls.files = {item["id"].rsplit("/", 1)[1]: item for item in cls.graph["launch_files"]}

    def instances(self, launch_name):
        return [i for i in self.graph["instances"] if i["launch_file"].endswith("/" + launch_name)]

    def test_xml_instance_keeps_its_configuration_and_links_to_its_implementation(self):
        camera, calibrate, box, composed = self.instances("camera.launch.xml")
        self.assertEqual((camera["package"]["value"], camera["executable"]["value"], camera["name"]["value"]),
                         ("camera", "camera_node", "camera"))
        self.assertEqual(remaps(camera), [("image", "image_raw")])
        self.assertEqual(camera["conditions"], ["if $(var enabled)"])
        self.assertEqual(values(camera["pushed_namespaces"]), ["front"])
        self.assertEqual(camera["namespace"], {"value": None, "default": None, "expression": "$(var side)"})
        device, file = camera["parameters"]
        self.assertEqual((device["name"], device["value"]["value"], device["value"]["default"]),
                         ("device", None, "/dev/video0"))
        self.assertEqual(file["file"], {"path": "src/camera/config/camera.yaml", "line": 1})
        self.assertEqual(camera["implementations"], ["camera/Camera"])
        self.assertEqual([(e["path"], e["line"]) for e in camera["implementation_evidence"]],
                         [("src/camera/CMakeLists.txt", 8), ("src/camera/src/main.cpp", 6)])
        self.assertEqual(calibrate["implementations"], [])
        self.assertIn("no recognized node", calibrate["implementation_note"])
        self.assertIn("not in the source", box["implementation_note"])
        self.assertEqual((composed["kind"], composed["container"]["value"], composed["implementations"]),
                         ("component", "box", ["camera/Camera"]))

    def test_yaml_is_read_only_where_it_is_simple(self):
        window, = self.instances("viewer.launch.yaml")
        self.assertEqual((window["name"]["value"], window["evidence"]["line"]), ("window", 5))
        self.assertEqual(remaps(window), [("image_raw", "/front/image_raw")])
        self.assertEqual(window["parameters"][0]["value"]["default"], "2")
        self.assertEqual(window["implementations"], ["viewer/Window"])
        self.assertEqual([e["path"] for e in window["implementation_evidence"]],
                         ["src/viewer/setup.py", "src/viewer/viewer/app.py"])
        file = self.files["viewer.launch.yaml"]
        self.assertEqual([(u["expression"], u["evidence"]["line"]) for u in file["unresolved"]],
                         [("- node: {pkg: viewer, exec: viewer}", 15)])
        self.assertEqual(file["includes"][0]["file"]["path"], "src/camera/launch/camera.launch.xml")

    def test_python_launch_file(self):
        viewer, late, missing = self.instances("robot.launch.py")
        self.assertEqual((viewer["name"]["value"], viewer["name"]["default"]), (None, "r1_viewer"))
        self.assertEqual(remaps(viewer), [("/tf", "tf"), ("image_raw", "image")])
        self.assertEqual([n["default"] for n in viewer["pushed_namespaces"]], ["r1"])
        self.assertEqual(viewer["conditions"], ["IfCondition(LaunchConfiguration('enabled'))"])
        self.assertEqual(viewer["implementations"], ["viewer/Window"])
        file, scale, robot = viewer["parameters"]
        self.assertEqual((file["path"]["value"], file["file"]["path"]), (None, "src/camera/config/camera.yaml"))
        self.assertEqual((scale["name"], scale["value"]["value"]), ("scale", 2))
        self.assertEqual((robot["value"]["value"], robot["value"]["default"]), (None, "r1"))
        self.assertEqual((late["container"]["value"], late["implementations"]), ("box", ["camera/Camera"]))
        self.assertEqual(missing["implementations"], [])
        self.assertTrue(all(i["traced"] for i in (viewer, late, missing)))
        include, = self.files["robot.launch.py"]["includes"]
        self.assertEqual(include["file"]["path"], "src/camera/launch/camera.launch.xml")
        self.assertEqual([(a["name"], a["value"]["default"] or a["value"]["value"]) for a in include["arguments"]],
                         [("device", "/dev/video1"), ("side", "r1")])
        self.assertEqual([n["default"] for n in include["pushed_namespaces"]], ["r1"])

    def test_instances_are_separate_from_implementations(self):
        ids = [i["id"] for i in self.graph["instances"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertFalse(set(ids) & {n["id"] for n in self.graph["nodes"]})
        self.assertEqual(sum("camera/Camera" in i["implementations"] for i in self.graph["instances"]), 3)

    def test_python_values_that_source_does_not_prove_stay_unresolved(self):
        graph = python_launch("""
def make(name):
    return Node(package='p', executable=name)
def generate_launch_description():
    mode = 'a'
    if x:
        mode = 'b'
    maps = [('a', 'b')]
    maps.append(('c', 'd'))
    ld = LaunchDescription([make('one')])
    for robot in robots():
        ld.add_action(Node(package='p', executable=mode, name=robot.name, remappings=maps, **extra))
    unused = Node(package='p', executable='unused')
    return ld
""")
        made, looped, unused = graph["instances"]
        self.assertEqual((made["executable"]["value"], made["executable"]["expression"]), (None, "name"))
        self.assertEqual((looped["executable"]["value"], looped["name"]["expression"]), (None, "robot.name"))
        self.assertEqual(looped["remappings"][0]["expression"], "maps")
        self.assertIsNone(looped["remappings"][0]["from"])
        self.assertEqual(looped["loops"], ["for robot in robots()"])
        self.assertEqual(looped["unpacked_arguments"], "**extra")
        self.assertEqual([i["traced"] for i in (made, looped, unused)], [True, True, False])

    def test_later_assignment_replaces_the_earlier_value(self):
        graph = python_launch("""
def generate_launch_description():
    name = 'a'
    first = Node(package='p', executable='x', name=name)
    name = name + 'b'
    return LaunchDescription([first, Node(package='p', executable='x', name=name)])
""")
        self.assertEqual([i["name"]["value"] for i in graph["instances"]], ["a", "ab"])

    def test_scoped_actions_apply_to_later_actions_in_the_group(self):
        graph = python_launch("""
def generate_launch_description():
    return LaunchDescription([
        GroupAction([
            Node(package='p', executable='before'),
            PushROSNamespace('ns'), SetRemap('a', 'b'), SetParameter('use_sim_time', True),
            Node(package='p', executable='inside', remappings=[('c', 'd')]),
        ]),
        Node(package='p', executable='outside'),
    ])
""")
        before, inside, outside = graph["instances"]
        self.assertEqual((before["pushed_namespaces"], outside["pushed_namespaces"], outside["remappings"]), ([], [], []))
        self.assertEqual(values(inside["pushed_namespaces"]), ["ns"])
        self.assertEqual(sorted(remaps(inside)), [("a", "b"), ("c", "d")])
        self.assertEqual([(p["name"], p["value"]["value"]) for p in inside["parameters"]], [("use_sim_time", True)])

    def test_component_list_used_by_two_containers_gives_one_instance_for_each(self):
        graph = python_launch("""
def generate_launch_description():
    nodes = [ComposableNode(package='p', plugin='p::A', name='a')]
    return LaunchDescription([
        ComposableNodeContainer(package='rclcpp_components', executable='component_container', name='box',
                                namespace='', composable_node_descriptions=nodes, condition=IfCondition(new)),
        LoadComposableNodes(target_container='other', composable_node_descriptions=nodes),
    ])
""")
        components = [i for i in graph["instances"] if i["kind"] == "component"]
        self.assertEqual([(i["container"]["value"], i["conditions"]) for i in components],
                         [("box", ["IfCondition(new)"]), ("other", [])])

    def test_event_that_only_names_a_node_does_not_start_it_again(self):
        graph = python_launch("""
from launch.events import matches_action
def generate_launch_description():
    talker = Node(package='p', node_executable='talker')
    late = Node(package='p', executable='late')
    return LaunchDescription([
        talker, EmitEvent(event=ChangeState(matcher=matches_action(talker))),
        RegisterEventHandler(OnProcessExit(target_action=talker, on_exit=[late])),
        RegisterEventHandler(OnStateTransition(target_lifecycle_node=talker, entities=[])),
    ])
""")
        self.assertEqual([(i["executable"]["value"], i["traced"]) for i in graph["instances"]],
                         [("talker", True), ("late", True)])

    def test_processes_are_reported_and_package_executables_are_instances(self):
        graph = python_launch("""
from launch_ros.substitutions import ExecutableInPackage
def generate_launch_description():
    tool = ExecutableInPackage(package='p', executable='tool')
    return LaunchDescription([ExecuteProcess(cmd=[tool, '-v']), ExecuteProcess(cmd=['gzserver'])])
""")
        self.assertEqual([(i["kind"], i["executable"]["value"]) for i in graph["instances"]], [("process", "tool")])
        self.assertIn("gzserver", graph["launch_files"][0]["unresolved"][0]["expression"])

    def test_executables_from_cmake_helpers_scripts_and_renamed_targets(self):
        node = "from rclpy.node import Node\nclass {0}(Node):\n    pass\ndef main():\n    {0}()\n"
        graph = extract_sources({
            **PACKAGE,
            "p/CMakeLists.txt": """project(p)
macro(make name)
  add_executable(${name}_exe src/${name}.cpp)
  set_target_properties(${name}_exe PROPERTIES OUTPUT_NAME ${name})
endmacro()
foreach(item one two)
  make(${item})
endforeach()
install(PROGRAMS scripts/tool.py DESTINATION lib/${PROJECT_NAME})
""",
            "p/src/one.cpp": "class One : public rclcpp::Node {}; int main() { rclcpp::spin(std::make_shared<One>()); }",
            "p/src/two.cpp": 'int main()\n{\n  auto n = rclcpp::Node::make_shared("two");\n}',
            "p/scripts/tool.py": node.format("Tool") + "if __name__ == '__main__':\n    main()\n",
            "p/launch/a.launch": "<launch><node pkg='p' exec='one'/><node pkg='p' exec='two'/>"
                                 "<node pkg='p' exec='tool.py'/><node pkg='p' exec='one_exe'/></launch>"})
        self.assertEqual([i["implementations"] for i in graph["instances"]],
                         [["p/One"], ["p/two"], ["p/Tool"], []])
        self.assertEqual(graph["instances"][1]["implementation_evidence"][-1], {"path": "p/src/two.cpp", "line": 3})

    def test_entry_point_selects_the_node_of_its_function(self):
        graph = extract_sources({
            **PACKAGE,
            "p/setup.py": "setup(entry_points={'console_scripts': ['a = p.m:run_a', 'b=p.m:run_b']})",
            "p/p/m.py": "from rclpy.node import Node\nclass A(Node):\n    pass\nclass B(Node):\n    pass\n"
                        "def run_a():\n    start()\ndef start():\n    A()\ndef run_b():\n    B()\n",
            "p/launch/a.launch.xml": "<launch><node pkg='p' exec='a'/><node pkg='p' exec='b'/></launch>"})
        self.assertEqual([i["implementations"] for i in graph["instances"]], [["p/A"], ["p/B"]])


if __name__ == "__main__":
    unittest.main()
