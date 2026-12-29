"""Run the capture command with a stand-in for rclpy, so that no test needs ROS."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(SKILL_ROOT / "scripts"), str(Path(__file__).parent)]

from runtime_snapshot import read_snapshot  # noqa: E402


# The stand-in has only calls that read the graph, so any other call of the command fails.
RCLPY = '''
import json, os, sys, types
from types import SimpleNamespace as Record
STATE = json.loads(os.environ["FAKE_GRAPH"])
class NodeNameNonExistentError(Exception): pass
class Context:
    def get_domain_id(self): return 7
def init(args=None, context=None): assert args == []
def shutdown(context=None): pass
class Node:
    def __init__(self, name): self.name, self.reads = name, 0
    def get_fully_qualified_name(self): return "/" + self.name
    def get_node_names_and_namespaces(self):
        self.reads += 1
        late = STATE["late"] if self.reads > 3 else []
        moving = [["n%d" % self.reads, "/"]] if STATE["moving"] else []
        return [[self.name, "/"], *STATE["nodes"], *late, *moving]
    def get_service_names_and_types_by_node(self, name, namespace):
        if self.reads == 2: raise NodeNameNonExistentError()
        return [("/srv", ["std_srvs/srv/Trigger"])] if name == "talk" else []
    def get_client_names_and_types_by_node(self, name, namespace): return []
    def get_topic_names_and_types(self): return [("/chatter", ["std_msgs/msg/String"])]
    def get_publishers_info_by_topic(self, topic):
        policy = lambda value: Record(name=value)
        time = lambda value: Record(nanoseconds=value)
        qos = Record(history=policy("UNKNOWN"), depth=0, reliability=policy("RELIABLE"), durability=policy("VOLATILE"), liveliness=policy("AUTOMATIC"),
                     deadline=time(99999999), lifespan=time(2**63 - 1), liveliness_lease_duration=time(0))
        return [Record(node_name=n, node_namespace=ns, topic_type="std_msgs/msg/String", qos_profile=qos)
                for n, ns in ((self.name, "/"), ("talk", "/r1"), ("_NODE_NAME_UNKNOWN_", "_NODE_NAMESPACE_UNKNOWN_"))]
    def get_subscriptions_info_by_topic(self, topic): return []
    def destroy_node(self): pass
def create_node(name, context=None, use_global_arguments=True, enable_rosout=True, start_parameter_services=True):
    assert not (use_global_arguments or enable_rosout or start_parameter_services)
    return Node(name)
def module(name, **content):
    sys.modules[name] = types.ModuleType(name)
    vars(sys.modules[name]).update(content)
module("rclpy.node", NodeNameNonExistentError=NodeNameNonExistentError)
module("rclpy.utilities", get_rmw_implementation_identifier=lambda: "rmw_fake")
module("rclpy.action", get_action_client_names_and_types_by_node=lambda *a: [], get_action_server_names_and_types_by_node=lambda *a: [])
'''


class CaptureTests(unittest.TestCase):
    def capture(self, *options, nodes=(("talk", "/r1"),), late=(), moving=False, ros=True):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "rclpy" / "__init__.py"
            package.parent.mkdir()
            package.write_text(RCLPY if ros else "raise ImportError('no ROS here')")
            output = Path(directory) / "snapshot.json"
            done = subprocess.run(
                [sys.executable, str(SKILL_ROOT / "scripts" / "capture_runtime.py"), str(output), *options], capture_output=True, text=True,
                env={**os.environ, "PYTHONPATH": directory, "ROS_DISTRO": "humble", "SECRET": "not-for-the-file",
                     "FAKE_GRAPH": json.dumps({"nodes": nodes, "late": late, "moving": moving})})
            return done, output.read_text() if output.exists() else "", read_snapshot(output) if output.exists() else None

    def test_snapshot_holds_the_graph_without_the_node_of_the_command(self):
        done, text, graph = self.capture("--quiet", "0.6")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([node["name"] for node in graph["nodes"]], ["/r1/talk"])
        self.assertEqual([(e["kind"], e["role"], e["name"]) for e in graph["endpoints"]],
                         [("service", "server", "/srv"), ("topic", "publisher", "/chatter")])
        self.assertEqual({key: item["value"] for key, item in graph["endpoints"][1]["qos"]["settings"].items()}, {
            "history": None, "depth": None, "reliability": "reliable", "durability": "volatile", "deadline": 0.1, "lifespan": "infinite",
            "liveliness": "automatic", "liveliness_lease_duration": "infinite"})
        self.assertEqual(len(graph["unattributed"]), 1)
        self.assertEqual(graph["environment"], {"ros_distro": "humble", "rmw": "rmw_fake", "domain_id": 7})
        self.assertNotIn("not-for-the-file", text)

    def test_command_waits_until_the_graph_is_quiet(self):
        _, _, graph = self.capture("--quiet", "0.6", late=[["late", "/"], ["late", "/"]])
        self.assertEqual([(node["name"], node["count"]) for node in graph["nodes"]], [("/late", 2), ("/r1/talk", 1)])
        self.assertTrue(graph["discovery"]["settled"])
        self.assertGreater(graph["discovery"]["waited"], 1.2)

    def test_graph_that_does_not_settle_is_marked(self):
        done, _, graph = self.capture("--quiet", "0.6", "--timeout", "1.5", moving=True)
        self.assertFalse(graph["discovery"]["settled"])
        self.assertIn("can be incomplete", done.stderr)

    def test_host_in_an_anonymous_name_is_hidden(self):
        host = socket.gethostname()
        for sign in ".-:":
            host = host.replace(sign, "_")
        _, text, graph = self.capture("--quiet", "0.1", nodes=[[f"view_{host}_123_456", "/"], [f"arm_{host}", "/"]])
        self.assertEqual([node["name"] for node in graph["nodes"]], [f"/arm_{host}", "/view_HOST_123_456"])

    def test_without_ros_the_command_says_what_to_do(self):
        done, text, _ = self.capture(ros=False)
        self.assertEqual((done.returncode, text), (1, ""))
        self.assertIn("source ROS 2 in this shell first", done.stderr)
        self.assertNotIn("Traceback", done.stderr)


if __name__ == "__main__":
    unittest.main()
