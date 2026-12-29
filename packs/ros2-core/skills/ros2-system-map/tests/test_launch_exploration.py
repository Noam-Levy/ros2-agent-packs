import sys
import tempfile
import time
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

    def one(self, body, **more):
        instance, = python_launch("\ndef generate_launch_description():\n" + body, **more)["instances"]
        return instance

    def test_actions_apply_in_source_order_with_their_conditions(self):
        late = self.one("""
    ld = LaunchDescription()
    if robot:
        ld.add_action(PushRosNamespace('robot'))
    ld.add_action(Node(package='p', executable='n'))
    return ld
""")
        self.assertEqual([(n["value"], n["conditions"]) for n in late["pushed_namespaces"]], [("robot", ["if robot"])])
        early = self.one("""
    ld = LaunchDescription()
    if robot:
        ld.add_action(Node(package='p', executable='n'))
    ld.add_action(PushRosNamespace('robot'))
    return ld
""")
        self.assertEqual((early["pushed_namespaces"], early["conditions"]), ([], ["if robot"]))
        listed = self.one("""
    actions = []
    actions.append(PushRosNamespace('robot'))
    actions += [Node(package='p', executable='n')]
    return LaunchDescription([GroupAction(actions)])
""")
        self.assertEqual(values(listed["pushed_namespaces"]), ["robot"])

    def test_code_after_an_early_exit_is_conditional(self):
        graph = python_launch("""
def generate_launch_description():
    if sim:
        return LaunchDescription([Node(package='p', executable='sim')])
    ld = LaunchDescription()
    for robot in robots:
        if robot.off:
            continue
        ld.add_action(Node(package='p', executable='real'))
    return ld
""")
        self.assertEqual([i["conditions"] for i in graph["instances"]],
                         [["if sim"], ["if not (sim)", "if not (robot.off)"]])

    def test_changed_containers_are_not_proven(self):
        for change in ("params['ctl']['gain'] = 2", "alias = params; alias['a'] = 2", "tweak(params)",
                       "params['ctl'].update(x=1)", "ctl = params['ctl']; ctl['gain'] = 2",
                       "for key in params: params[key]['gain'] = 2", "for value in [params]: value['ctl'] = 2"):
            node = self.one(f"""
    params = {{'ctl': {{'gain': 1}}}}
    {change}
    return LaunchDescription([Node(package='p', executable='n', parameters=[params])])
""")
            self.assertEqual([(p["kind"], p["expression"]) for p in node["parameters"]], [("unresolved", "params")], change)
        node = self.one("""
    params = other = {'a': 1}
    other['a'] = 2
    return LaunchDescription([Node(package='p', executable='n', parameters=[params])])
""")
        self.assertEqual(node["parameters"][0]["kind"], "unresolved")
        node = self.one("""
    name = 'a'
    def change():
        nonlocal name
        name = 'b'
    change()
    return LaunchDescription([Node(package='p', executable='n', name=name)])
""")
        self.assertIsNone(node["name"]["value"])

    def test_default_that_a_group_replaces_is_not_reported(self):
        node = self.one("""
    return LaunchDescription([DeclareLaunchArgument('ns', default_value='d'), GroupAction(
        [Node(package='p', executable='n', name=LaunchConfiguration('ns'))], launch_configurations={'ns': 'other'})])
""")
        self.assertIsNone(node["name"]["default"])

    def test_actions_that_are_not_understood_are_unresolved(self):
        graph = python_launch("""
from functools import partial
from other.tools import make_node
Camera = partial(Node, package='camera')
class Special(Node):
    pass
def generate_launch_description():
    return LaunchDescription([make_node('cam'), *more_nodes(), Special(), Camera(executable='c'),
                              LogInfo(msg='hello'), GroupAction([PushRosNamespace('x')], scoped=False)])
""")
        found = "\n".join(u["expression"] for u in graph["launch_files"][0]["unresolved"])
        for text in ("make_node('cam')", "more_nodes()", "Special()", "Camera(executable='c')", "scoped=False"):
            self.assertIn(text, found)
        self.assertNotIn("LogInfo(msg='hello')", found.splitlines())
        self.assertEqual(graph["instances"], [])

    def test_file_that_cannot_be_read_stays_in_the_graph(self):
        graph = extract_sources({
            **PACKAGE, "p/a.launch.xml": "<launch><node></launch>", "p/b.launch.py": "from launch import (",
            "p/c.launch.yaml": '"launch":\n- node:\n    pkg: p\n',
            "p/d.launch.yaml": "%YAML 1.2\n---\nlaunch: [{node: {pkg: p}}]\n",
            "p/e.launch.yaml": "launch:\n- group:\n  - push_ros_namespace:\n      namespace: x\n  - node: {pkg: p}\n"
                               "  - node:\n      pkg: p\n      exec: n\n      param:\n      - name: list\n        value: [1, 2]\n"})
        records = {f["id"][2]: f for f in graph["launch_files"]}
        self.assertEqual(sorted(records), ["a", "b", "c", "d", "e"])
        self.assertTrue(all(f["unresolved"] for key, f in records.items() if key != "c"))
        node = graph["instances"][-1]
        self.assertEqual((values(node["pushed_namespaces"]), node["parameters"][0]["value"]["value"]), (["x"], "[1, 2]"))
        self.assertEqual(records["e"]["unresolved"][0]["evidence"]["line"], 5)

    def test_ros_arguments_and_names_with_substitutions(self):
        self.assertIn("a:=b", self.one("""
    return LaunchDescription([Node(package='p', executable='n', ros_arguments=['-r', 'a:=b'])])
""")["ros_arguments"])
        graph = extract_sources({**PACKAGE, "p/a.launch.xml": "<launch><node pkg='p' exec='n' args='x' ros_args='-r a:=b'>"
                                 "<param name='$(var p).gain' value='1'/></node></launch>"})
        node, = graph["instances"]
        self.assertEqual((node["arguments"], node["ros_arguments"]), ("x", "-r a:=b"))
        self.assertEqual((node["parameters"][0]["kind"], node["parameters"][0]["name"]), ("unresolved", None))
        self.assertIn("$(var p).gain", node["parameters"][0]["expression"])

    def implementations(self, **files):
        files = {name.replace("__", "/").replace("_dot_", "."): text for name, text in files.items()}
        graph = extract_sources({**PACKAGE, "p/l.launch.xml": "<launch><node pkg='p' exec='n'/></launch>", **files})
        return graph["instances"][0]["implementations"], graph["instances"][0]["implementation_note"]

    def test_executable_is_not_linked_without_certainty(self):
        node = "class {0} : public rclcpp::Node {{}}; "
        cmake = "add_executable(n main.cpp)"
        found, note = self.implementations(**{
            "p/CMakeLists.txt": "if(SIM)\nadd_executable(n sim.cpp)\nelse()\nadd_executable(n real.cpp)\nendif()",
            "p/sim.cpp": node.format("Sim") + "int main() { Sim s; }",
            "p/real.cpp": node.format("Real") + "int main() { Real r; }"})
        self.assertEqual(found, [])
        self.assertIn("more than once", note)
        other = {"q/package.xml": "<package><name>q</name></package>",
                 "q/a.hpp": "namespace q { " + node.format("Camera") + "}",
                 "q/q/cam.py": "from rclpy.node import Node\nclass Viewer(Node): pass\n"}
        for name, expected in (("vendor", []), ("q", ["q/Camera"])):
            main = f"int main() {{ rclcpp::spin(std::make_shared<{name}::Camera>()); }}"
            self.assertEqual(self.implementations(**{"p/CMakeLists.txt": cmake, "p/main.cpp": main, **other})[0], expected)
            script = f"from {name}.cam import Viewer\ndef main():\n    Viewer()\n"
            self.assertEqual(self.implementations(**{
                "p/setup.py": "setup(entry_points={'console_scripts': ['n = p.m:main']})", "p/p/m.py": script, **other})[0],
                ["q/Viewer"] if expected else [])
        self.assertEqual(self.implementations(**{
            "p/CMakeLists.txt": cmake, "p/main.cpp": node.format("Foo") + node.format("Bar")
            + "void unused() { Bar b; } void run() { Foo f; } int main() { run(); }"})[0], ["p/Foo"])

    def test_unusual_input_does_not_stop_the_map(self):
        node = self.one("""
    d = 'x'
    with tempfile.TemporaryDirectory() as d:
        return LaunchDescription([Node(package='p', executable='n', name=d, namespace=os.path.dirname(p='a'), parameters=[
            {'b': [b'a'], 'yaw': -1.5, 'far': 1e999, 'text': '\\ud83d', 'list': [-1.0, 2]}])])
""")
        self.assertIsNone(node["name"]["value"])
        self.assertEqual([p["value"]["value"] for p in node["parameters"]], [None, -1.5, None, None, [-1.0, 2]])
        deep = extract_sources({**PACKAGE, "p/a.launch.xml": "<launch>" + "<group>" * 1200 + "</group>" * 1200 + "</launch>",
                                "p/b.launch.py": "from launch import LaunchDescription\nx = " + "+".join(["'a'"] * 600)
                                + "\ndef generate_launch_description():\n    return LaunchDescription([x])\n",
                                "p/c.launch.yaml": "\ufefflaunch:\n- node:\n    pkg: p\n    exec: n\n",
                                "p/CMakeLists.txt": "add_subdirectory(. sub)"})
        self.assertEqual(len(deep["launch_files"]), 3)
        self.assertEqual(len(deep["instances"]), 1)

    def test_long_chains_of_assignments_are_fast(self):
        steps = "".join(f"    x{n} = x{n - 1} + 'b'\n    ps = ps + [{{'k{n}': 1}}]\n" for n in range(1, 40))
        start = time.monotonic()
        node = self.one(f"""
    x0, ps = '', []
    x0 = 'a'
    ps = []
{steps}
    return LaunchDescription([Node(package='p', executable='n', name=x39, parameters=ps)])
""")
        self.assertEqual((node["name"]["value"], len(node["parameters"])), ("a" + "b" * 39, 39))
        self.assertLess(time.monotonic() - start, 2)

    def test_helpers_of_other_files_are_unresolved_everywhere(self):
        graph = python_launch("""
from launch_utils import make_nodes, setup, mk
def generate_launch_description():
    late = []
    late.insert(0, mk('late'))
    ld: LaunchDescription = LaunchDescription()
    ld.add_action(PushRosNamespace('r'))
    ld.add_action(mk('typed'))
    ld.add_action(Node(package='p', executable='n'))
    ld.add_action(GroupAction([make_nodes(), *late, OpaqueFunction(function=setup),
        RegisterEventHandler(OnProcessExit(target_action=x, on_exit=mk('exit')))]))
    return ld
""")
        found = [u["expression"] for u in graph["launch_files"][0]["unresolved"]]
        self.assertEqual(sorted(found), ["make_nodes()", "mk('exit')", "mk('late')", "mk('typed')", "setup"])
        node, = graph["instances"]
        self.assertEqual((node["traced"], values(node["pushed_namespaces"])), (True, ["r"]))

    def test_every_condition_on_the_way_to_a_node_is_kept(self):
        graph = python_launch("""
def launch_robot():
    return GroupAction([Node(package='p', executable='robot')])
def setup(context):
    return [Node(package='p', executable='opaque')]
def generate_launch_description():
    ld = LaunchDescription()
    if sim:
        ld.add_action(launch_robot())
    ld.add_action(OpaqueFunction(function=setup, condition=IfCondition(q)))
    ld.add_action(RegisterEventHandler(OnProcessExit(on_exit=[Node(package='p', executable='event')]), condition=IfCondition(r)))
    try:
        pass
    except ImportError:
        ld.add_action(Node(package='p', executable='except'))
    if a:
        return LaunchDescription()
    elif b:
        return LaunchDescription()
    for x in y:
        if x:
            return LaunchDescription()
    ld.add_action(Node(package='p', executable='last'))
    return ld
""")
        found = {i["executable"]["value"]: i["conditions"] for i in graph["instances"]}
        self.assertEqual(found, {
            "robot": ["if sim"], "opaque": ["IfCondition(q)"], "event": ["IfCondition(r)"], "except": ["except ImportError"],
            "last": ["if not (a)", "if not (b)", "if no earlier exit in: for x in y:"]})

    def test_arrays_and_imports_are_not_joined_or_guessed(self):
        node = self.one("""
    try:
        from cfg import PKG
    except ImportError:
        PKG = 'fallback'
    A = 'a'
    return LaunchDescription([Node(package=PKG, executable='n', parameters=[
        {'names': [A, 'b'], 'more': ['c'] + [A], 'open': [A, other], 'joined': [A, LaunchConfiguration('x', default='y')]}])])
""")
        self.assertIsNone(node["package"]["value"])
        self.assertEqual([(p["value"]["value"], p["value"]["default"]) for p in node["parameters"]],
                         [(["a", "b"], None), (["c", "a"], None), (None, None), (None, "ay")])

    def test_star_import_does_not_change_a_parameter_list(self):
        graph = extract_sources({**PACKAGE, "p/a.launch.py": """
from launch import *
from launch_ros.actions import *
ps = [{'a': 1}]
def generate_launch_description():
    return LaunchDescription([Node(package='p', executable='n', parameters=ps)])
"""})
        self.assertEqual(graph["instances"][0]["parameters"][0]["value"]["value"], 1)

    def test_sources_that_depend_on_cmake_flow(self):
        node = "class {0} : public rclcpp::Node {{}}; int main() {{ {0} x; }}"
        sources = {"p/a.cpp": node.format("A"), "p/b.cpp": node.format("B")}
        for cmake, expected in (
                ("if(SIM)\nlist(APPEND S a.cpp)\nelse()\nlist(APPEND S b.cpp)\nendif()", []),
                ("set(S a.cpp)\nforeach(x b.cpp)\nset(S ${x})\nendforeach()", ["p/B"]),
                ("foreach(x a b)\nlist(APPEND S ${x}.cpp)\nendforeach()", ["p/A", "p/B"]),
                ("set(S a.cpp)\nmacro(m)\nset(S b.cpp)\nendmacro()\nm()", ["p/B"]),
                ("set(S a.cpp)\nfunction(m)\nset(S b.cpp)\nendfunction()\nm()", ["p/A"]),
                ("set(S a.cpp)\nfunction(m)\nset(S b.cpp PARENT_SCOPE)\nendfunction()\nm()", ["p/B"]),
                ("set(S a.cpp b.cpp)\nlist(REMOVE_ITEM S a.cpp)", ["p/B"])):
            found, note = self.implementations(**sources, **{"p/CMakeLists.txt": cmake + "\nadd_executable(n ${S})"})
            self.assertEqual(found, expected, cmake)
        note = self.implementations(**sources, **{"p/CMakeLists.txt": "add_executable(n ${S})"})[1]
        self.assertIn("${S}", note)

    def test_method_of_another_type_does_not_start_a_node(self):
        node = "class {0} : public rclcpp::Node {{}};\n"
        found, _ = self.implementations(**{"p/CMakeLists.txt": "add_executable(n main.cpp)", "p/main.cpp":
            node.format("A") + node.format("B") + "struct H { void run(); }; void H::run() { B b; }\n"
            "int main() { A a; Other x; x.run(); }"})
        self.assertEqual(found, ["p/A"])


if __name__ == "__main__":
    unittest.main()
