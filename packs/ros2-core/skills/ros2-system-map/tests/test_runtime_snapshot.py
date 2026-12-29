"""Compare recorded runtime snapshots with the launch views. No test needs ROS.

`same.json` was captured from `fixtures/runtime_ws` as it is. For `changed.json` the running system had another remapping
of `/r1/drive`, a best-effort `cmd_vel` publisher in each `plan` node, and `/renamed_plan` in place of `/real_plan`.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(SKILL_ROOT / "scripts"), str(Path(__file__).parent)]

from test_launch_views import SOURCES  # noqa: E402


FIXTURE = SKILL_ROOT / "fixtures" / "runtime_ws"
TOP = "bot/launch/top.launch.py"


def recorded(name):
    return json.loads((FIXTURE / "snapshots" / f"{name}.json").read_text())


def endpoint(role, name, kind="topic", interface="std_msgs/msg/String", **qos):
    known = {"history": None, "depth": None, "reliability": "reliable", "durability": "volatile", "deadline": "infinite",
             "lifespan": "infinite", "liveliness": "automatic", "liveliness_lease_duration": "infinite"}
    return {"kind": kind, "role": role, "name": name, "interface_type": interface, "qos": {**known, **qos} if kind == "topic" else None}


def snapshot(*nodes, unattributed=()):
    return {**recorded("same"), "unattributed": list(unattributed),
            "nodes": [{"name": name, "count": count, "endpoints": endpoints} for name, count, endpoints in nodes]}


def run(content, source=FIXTURE / "src", options=()):
    """Run the map command with a snapshot; return the process and the graph in the page."""
    with tempfile.TemporaryDirectory() as directory:
        file, page = Path(directory) / "snapshot.json", Path(directory) / "map.html"
        file.write_text(content if isinstance(content, str) else json.dumps(content))
        done = subprocess.run([sys.executable, str(SKILL_ROOT / "scripts" / "build_static_map.py"), str(source), str(page),
                               "--runtime-snapshot", str(file), *options], capture_output=True, text=True,
                              env={**os.environ, "SOURCE_DATE_EPOCH": "1700000000"})
        text = page.read_text(encoding="utf-8") if page.exists() else ""
    found = re.search(r'<script id="graph-data" type="application/json">(.*?)</script>', text, re.S)
    return done, json.loads(found.group(1)) if found else None, text


def build(sources, content):
    with tempfile.TemporaryDirectory() as directory:
        for name, text in sources.items():
            path = Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return run(content, directory)[1]


def compared(graph, view=TOP):
    """Return {node name: (state, [(state, role, name, differing settings)])} of a launch view, without equal endpoints."""
    names = {item["id"]: item["name"] or item["expression"] for item in next(v for v in graph["launch_views"] if v["id"] == view)["nodes"]}
    return {names[item["node"]]: (item["state"], [(e["state"], e["role"], e["name"], [d["setting"] for d in e["differences"]])
                                                  for e in item["endpoints"] if e["state"] != "same"])
            for item in graph["runtime"]["comparisons"][view]["nodes"]}


def alone(graph, view=TOP):
    """Return the names and states of the observed nodes without a node in the launch view."""
    names = {item["id"]: item["name"] for item in graph["runtime"]["nodes"]}
    return {names[item["id"]]: item["state"] for item in graph["runtime"]["comparisons"][view]["alone"]}


class RecordedSystemTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.same, cls.changed = run(recorded("same"))[1], run(recorded("changed"))[1]

    def test_the_system_that_the_source_describes_has_no_difference(self):
        self.assertEqual(compared(self.same), {
            **{name: ("matched", []) for name in ("/r1/drive", "/r1/planner", "/fleet/r2/base", "/abs/abs", "/fleet/s/sub_plan", "/real_plan")},
            "/sim_plan": ("off", [])})
        self.assertEqual(alone(self.same), {})
        states = {item["state"] for item in self.same["runtime"]["comparisons"][TOP]["connections"]}
        self.assertEqual(states, {"both"})

    def test_each_true_difference_is_found_and_nothing_else(self):
        self.assertEqual(compared(self.changed), {
            "/r1/drive": ("matched", [("source", "subscriber", "/r1/cmd_vel", []), ("runtime", "subscriber", "/r1/other_cmd", [])]),
            "/r1/planner": ("matched", [("different", "publisher", "/r1/cmd_vel", ["reliability"])]),
            "/fleet/s/sub_plan": ("matched", [("different", "publisher", "/fleet/s/cmd_vel", ["reliability"])]),
            "/fleet/r2/base": ("matched", []), "/abs/abs": ("matched", []), "/sim_plan": ("off", []),
            "/real_plan": ("source", [])})
        self.assertEqual(alone(self.changed), {"/renamed_plan": "runtime"})

    def test_a_difference_keeps_both_sides(self):
        node = next(item for item in self.changed["runtime"]["comparisons"][TOP]["nodes"]
                    for e in item["endpoints"] if e["name"] == "/r1/cmd_vel" and e["state"] == "different")
        entry = next(e for e in node["endpoints"] if e["state"] == "different")
        self.assertEqual(entry["differences"], [{"setting": "reliability", "source": ["reliable"], "observed": ["best_effort"]}])
        written = next(e for v in self.changed["launch_views"] for e in v["endpoints"] if e["id"] == entry["source"][0])
        self.assertTrue(written["source"].startswith("bot/Plan:publisher:cmd_vel"))
        seen = next(e for e in self.changed["runtime"]["endpoints"] if e["id"] == entry["observed"][0])
        self.assertEqual(seen["qos"]["settings"]["reliability"], {"value": "best_effort", "provenance": "observed"})
        self.assertIn("history", entry["not_compared"])

    def test_static_facts_do_not_change(self):
        self.assertEqual({k: v for k, v in self.same.items() if k != "runtime"}, {k: v for k, v in self.changed.items() if k != "runtime"})

    def test_page_has_no_field_that_the_map_does_not_know(self):
        content = recorded("same")
        for item in (content, content["environment"], content["nodes"][0], content["nodes"][0]["endpoints"][0]):
            item["hostname"] = "secret-host"
        done, graph, page = run(content)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("secret-host", page)
        self.assertEqual(graph["runtime"]["environment"], {"ros_distro": "humble", "rmw": "rmw_fastrtps_cpp", "domain_id": 88})
        self.assertEqual(graph["runtime"]["captured_at"], content["captured_at"])

    def test_same_input_gives_the_same_page(self):
        self.assertEqual(run(recorded("changed"))[2], run(recorded("changed"))[2])


VIEW = "p/launch/robot.launch.xml"


def robot(launch, content):
    return build({**SOURCES, "p/launch/robot.launch.xml": f"<launch>{launch}</launch>"}, content)


class MatchingTests(unittest.TestCase):
    def test_only_the_equal_full_name_matches(self):
        graph = robot('<node pkg="p" exec="talk" namespace="r1"/>', snapshot(("/talk", 1, []), ("/r1/Talk", 1, []), ("/r1/talker", 1, [])))
        self.assertEqual(compared(graph, VIEW), {"/r1/talk": ("source", [])})
        self.assertEqual(alone(graph, VIEW), {"/talk": "runtime", "/r1/Talk": "runtime", "/r1/talker": "runtime"})

    def test_unresolved_names_are_not_compared(self):
        graph = robot('<arg name="ns"/><node pkg="p" exec="talk" namespace="$(var ns)"/><node pkg="p" exec="listen"><remap from="chatter" to="$(var ns)"/></node>',
                      snapshot(("/r1/talk", 1, []), ("/listen", 1, [endpoint("subscriber", "/news", durability="transient_local")])))
        found = compared(graph, VIEW)
        self.assertEqual([state for name, (state, _) in found.items() if name != "/listen"], ["unknown"])
        self.assertEqual(found["/listen"], ("matched", [("unknown", "subscriber", None, []), ("runtime", "subscriber", "/news", [])]))
        self.assertEqual(alone(graph, VIEW), {"/r1/talk": "runtime"})
        notes = [e["note"] for item in graph["runtime"]["comparisons"][VIEW]["nodes"] for e in item["endpoints"]]
        self.assertIn("it can be one of the 1 with an unresolved name in source", notes)

    def test_equal_names_in_the_launch_view_are_not_told_apart(self):
        node = '<node pkg="p" exec="{}" name="same" {}/>'
        observed = snapshot(("/same", 1, [endpoint("publisher", "/x")]))
        graph = robot('<arg name="sim"/>' + node.format("talk", 'if="$(var sim)"') + node.format("listen", 'unless="$(var sim)"'), observed)
        states = [item["state"] for item in graph["runtime"]["comparisons"][VIEW]["nodes"]]
        self.assertEqual((states, alone(graph, VIEW)), (["unknown", "unknown"], {"/same": "unknown"}))
        graph = robot('<arg name="sim" default="false"/>' + node.format("talk", 'if="$(var sim)"') + node.format("listen", 'unless="$(var sim)"'), observed)
        states = [item["state"] for item in graph["runtime"]["comparisons"][VIEW]["nodes"]]
        self.assertEqual((states, alone(graph, VIEW)), (["off", "matched"], {}))
        notes = [item["note"] for item in graph["runtime"]["comparisons"][VIEW]["nodes"]]
        self.assertIn("another node with this name starts by default", notes[0])
        self.assertIn("1 more in this launch view with this name", notes[1])

    def test_node_that_should_not_start_by_default_still_matches(self):
        graph = robot('<node pkg="p" exec="talk" if="false"/><node pkg="p" exec="listen" if="false"/>', snapshot(("/talk", 1, [])))
        self.assertEqual({name: state for name, (state, _) in compared(graph, VIEW).items()}, {"/talk": "matched", "/listen": "off"})

    def test_two_running_nodes_with_one_name(self):
        own = [endpoint("publisher", "/chatter"), endpoint("publisher", "/abs"), endpoint("publisher", "/talk/state")]
        graph = robot('<node pkg="p" exec="talk"/>', snapshot(("/talk", 2, own + own)))
        self.assertEqual(compared(graph, VIEW), {"/talk": ("matched", [])})
        self.assertEqual(graph["runtime"]["nodes"][0]["count"], 2)
        content = recorded("same")
        drive = next(node for node in content["nodes"] if node["name"] == "/r1/drive")
        drive["count"], drive["endpoints"] = 2, [e for e in drive["endpoints"] if e["name"] != "/r1/reset"]
        self.assertEqual(compared(run(content)[1])["/r1/drive"], ("matched", [("unknown", "server", "/r1/reset", [])]))

    def test_infrastructure_is_counted_but_is_no_difference(self):
        own = [endpoint("publisher", "/chatter"), endpoint("publisher", "/abs"), endpoint("publisher", "/talk/state")]
        added = [endpoint("publisher", "/rosout"), endpoint("publisher", "/parameter_events"), endpoint("subscriber", "/clock"),
                 endpoint("server", "/talk/get_parameters", "service", "rcl_interfaces/srv/GetParameters"),
                 endpoint("server", "/talk/get_state", "service", "lifecycle_msgs/srv/GetState"),
                 endpoint("publisher", "/go/_action/status")]
        graph = robot('<node pkg="p" exec="talk"/>', snapshot(("/talk", 1, own + added), ("/_ros2cli_daemon_0", 1, []), ("/launch_ros_123", 1, [])))
        self.assertEqual((compared(graph, VIEW), alone(graph, VIEW)), ({"/talk": ("matched", [])}, {}))
        self.assertEqual([bool(item["infrastructure"]) for item in graph["runtime"]["endpoints"]], [False] * 3 + [True] * 6)
        self.assertEqual([item["infrastructure"] for item in graph["runtime"]["nodes"]], [None, "hidden name", "launch process"])

    def test_infrastructure_that_another_node_uses_is_connected(self):
        interface = "rcl_interfaces/srv/GetParameters"
        own = [endpoint("publisher", "/chatter"), endpoint("publisher", "/abs"), endpoint("publisher", "/talk/state")]
        graph = robot('<node pkg="p" exec="talk"/>', snapshot(
            ("/talk", 1, [*own, endpoint("server", "/talk/get_parameters", "service", interface)]),
            ("/tool", 1, [endpoint("client", "/talk/get_parameters", "service", interface)])))
        self.assertEqual([item["name"] for item in graph["runtime"]["connections"]], ["/talk/get_parameters"])
        self.assertEqual(compared(graph, VIEW), {"/talk": ("matched", [])})
        self.assertEqual([item["state"] for item in graph["runtime"]["comparisons"][VIEW]["connections"]], ["runtime"])

    def test_endpoint_in_source_is_compared_when_ros_can_also_add_it(self):
        graph = robot('<node pkg="p" exec="listen"><remap from="chatter" to="/clock"/></node>',
                      snapshot(("/listen", 1, [endpoint("subscriber", "/clock", durability="transient_local")])))
        self.assertEqual(compared(graph, VIEW), {"/listen": ("matched", [])})

    def test_one_call_in_source_can_give_several_endpoints(self):
        own = [endpoint("publisher", "/chatter"), endpoint("publisher", "/abs"), endpoint("publisher", "/talk/state")]
        graph = robot('<node pkg="p" exec="talk"/>', snapshot(("/talk", 1, [*own, own[0]])))
        self.assertEqual(compared(graph, VIEW), {"/talk": ("matched", [])})

    def test_two_nodes_with_one_name_keep_their_qos_difference(self):
        own = [endpoint("publisher", "/chatter"), endpoint("publisher", "/abs"), endpoint("publisher", "/talk/state")]
        graph = robot('<node pkg="p" exec="talk"/>', snapshot(("/talk", 2, [*own, *own[1:], endpoint("publisher", "/chatter", reliability="best_effort")])))
        self.assertEqual(compared(graph, VIEW), {"/talk": ("matched", [("different", "publisher", "/chatter", ["reliability"])])})

    def test_endpoint_without_a_known_node_is_not_called_missing(self):
        own = [endpoint("publisher", "/abs"), endpoint("publisher", "/talk/state")]
        graph = robot('<node pkg="p" exec="talk"/>', snapshot(("/talk", 1, own), unattributed=[endpoint("publisher", "/chatter")]))
        self.assertEqual(compared(graph, VIEW), {"/talk": ("matched", [("unknown", "publisher", "/chatter", [])])})

    def test_interface_type_differs(self):
        own = [endpoint("publisher", "/chatter", interface="std_msgs/msg/Int32"), endpoint("publisher", "/abs"), endpoint("publisher", "/talk/state")]
        graph = robot('<node pkg="p" exec="talk"/>', snapshot(("/talk", 1, own)))
        self.assertEqual(compared(graph, VIEW), {"/talk": ("matched", [("different", "publisher", "/chatter", ["interface type"])])})

    def test_node_without_known_source_is_not_different(self):
        graph = robot('<node pkg="other" exec="tool" name="box"/>', snapshot(("/box", 1, [endpoint("publisher", "/x")])))
        self.assertEqual(compared(graph, VIEW), {"/box": ("matched", [("unknown", "publisher", "/x", [])])})

    def test_observed_qos_that_cannot_communicate_is_an_error(self):
        graph = robot("", snapshot(("/a", 1, [endpoint("publisher", "/x", reliability="best_effort")]), ("/b", 1, [endpoint("subscriber", "/x")]),
                                   ("/c", 1, [endpoint("publisher", "/y")]), ("/d", 1, [endpoint("subscriber", "/y")])))
        self.assertEqual([[item["level"] for item in link["findings"]] for link in graph["runtime"]["connections"]], [["error"], []])

    def test_snapshot_without_launch_files_is_only_the_observed_graph(self):
        graph = build(SOURCES, snapshot(("/talk", 1, [])))
        self.assertEqual((graph["runtime"]["comparisons"], len(graph["runtime"]["nodes"])), ({}, 1))


class InvalidSnapshotTests(unittest.TestCase):
    def refused(self, content, reason):
        done, _, page = run(content)
        self.assertEqual((done.returncode, page), (2, ""), reason)
        self.assertIn(reason, done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_bad_input_gives_the_reason(self):
        self.refused("{", "cannot read")
        self.refused("[]", "was not written by capture_runtime.py")
        self.refused({"nodes": []}, "was not written by capture_runtime.py")
        for change, reason in (
                (lambda c: c.update(version=2), "version must be 1, not 2"),
                (lambda c: c.update(captured_at="yesterday"), "captured_at must be a UTC time"),
                (lambda c: c.pop("nodes"), "snapshot.nodes must be a list"),
                (lambda c: c["environment"].update(domain_id="8"), "environment.domain_id must be a number"),
                (lambda c: c["discovery"].pop("settled"), "discovery must have"),
                (lambda c: c["nodes"].append(c["nodes"][0]), "nodes[6] repeats the name /abs/abs"),
                (lambda c: c["nodes"][1].update(name="base"), "nodes[1].name must be a full name"),
                (lambda c: c["nodes"].append(3), "nodes[6] must be an object"),
                (lambda c: c["nodes"][0].update(count=0), "nodes[0].count must be a positive number"),
                (lambda c: c["nodes"][0]["endpoints"][0].update(role="talker"), "unknown kind and role 'topic', 'talker'"),
                (lambda c: c["nodes"][0]["endpoints"][0].update(qos=None), "nodes[0].endpoints[0].qos must be an object"),
                (lambda c: c["nodes"][0]["endpoints"][0]["qos"].update(deadline=[1]), "qos.deadline has the invalid value [1]"),
                (lambda c: c["nodes"][0]["endpoints"][0]["qos"].update(deadline=10 ** 400), "qos.deadline has the invalid value 1000"),
                (lambda c: c["nodes"][0]["endpoints"][0]["qos"].update(reliability="RELIABLE"), "qos.reliability has the invalid value 'RELIABLE'"),
                (lambda c: c["nodes"][0]["endpoints"][0]["qos"].update(deadline=float("nan")), "NaN is not a JSON number")):
            content = recorded("same")
            # A topic endpoint, which has QoS, comes first.
            content["nodes"][0]["endpoints"].reverse()
            change(content)
            with self.subTest(reason):
                self.refused(content, reason)
        self.refused(json.dumps(recorded("same")).replace('"deadline": "infinite"', '"deadline": 1e999'), "invalid value inf")


if __name__ == "__main__":
    unittest.main()
