"""Read a snapshot of a running ROS graph, and compare it with the launch views by final name."""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from pathlib import Path

from connections import DIRECTIONS, connect
from qos import DURATIONS, POLICIES, SETTINGS, UNDECIDED


FORMAT, VERSION = "ros2-system-map-snapshot", 1
PARAMETER_SERVICES = {f"rcl_interfaces/srv/{name}" for name in (
    "DescribeParameters", "GetParameterTypes", "GetParameters", "ListParameters", "SetParameters", "SetParametersAtomically")} | {"type_description_interfaces/srv/GetTypeDescription"}
# The names that the capture command writes for a policy.
CHOICES = {key: {*values, "system_default", "best_available"} for key, values in {**POLICIES, "history": ["keep_last", "keep_all"]}.items()}
LIFECYCLE = {"lifecycle_msgs/msg/TransitionEvent"} | {f"lifecycle_msgs/srv/{name}" for name in (
    "ChangeState", "GetState", "GetAvailableStates", "GetAvailableTransitions")}


class SnapshotError(ValueError):
    pass


def refuse_constant(text: str) -> None:
    raise ValueError(f"{text} is not a JSON number")


def need(holds: object, place: str, text: str) -> None:
    if not holds:
        raise SnapshotError(f"{place} {text}")


def is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 1e18


def is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def part(item: object, key: str, kind: type, place: str) -> object:
    need(isinstance(item, dict), place, "must be an object")
    need(isinstance(item.get(key), kind), f"{place}.{key}", f"must be {'an object' if kind is dict else 'a list' if kind is list else 'a text'}")
    return item[key]


def full_name(item: object, place: str) -> str:
    name = part(item, "name", str, place)
    need(re.fullmatch(r"(/[^/\s]+)+", name), f"{place}.name", f"must be a full name that starts with /, not {name!r}")
    return name


def read_qos(qos: object, place: str) -> dict[str, object]:
    need(isinstance(qos, dict), place, "must be an object")
    settings = {}
    for key in SETTINGS:
        value = qos.get(key)
        valid = is_count(value) if key == "depth" else value == "infinite" or is_number(value) if key in DURATIONS else isinstance(value, str) and value in CHOICES[key]
        need(value is None or valid, f"{place}.{key}", f"has the invalid value {value!r}")
        settings[key] = {"value": value, "provenance": "observed"}
    return {"settings": settings}


def read_endpoint(item: object, place: str) -> dict[str, object]:
    kind, role = (part(item, key, str, place) for key in ("kind", "role"))
    need(role in DIRECTIONS.get(kind, ()), place, f"has the unknown kind and role {kind!r}, {role!r}")
    interface = part(item, "interface_type", str, place)
    found = {"kind": kind, "role": role, "name": full_name(item, place), "interface": interface, "interface_type": interface}
    if kind == "topic":
        found["qos"] = read_qos(item.get("qos"), f"{place}.qos")
    return {**found, "infrastructure": endpoint_infrastructure(found)}


def endpoint_infrastructure(item: dict[str, object]) -> str | None:
    """Say what adds this endpoint to nodes without a line in their code."""
    name, role, interface = item["name"], item["role"], item["interface_type"]
    if "/_action/" in name:
        return "part of an action"
    if (name, role) == ("/rosout", "publisher") or name == "/parameter_events" or role == "server" and interface in PARAMETER_SERVICES:
        return "logging and parameters"
    if (name, role) == ("/clock", "subscriber"):
        return "simulated time"
    if role in {"server", "publisher"} and interface in LIFECYCLE:
        return "lifecycle"
    return "hidden name" if "/_" in name else None


def node_infrastructure(name: str) -> str | None:
    last = name.rsplit("/", 1)[-1]
    return "hidden name" if last.startswith("_") else "launch process" if re.fullmatch(r"launch_ros_\d+", last) else None


def read_snapshot(path: Path) -> dict[str, object]:
    """Return the observed graph. Only known fields are kept, so nothing else in the file can reach the page."""
    try:
        content = json.loads(path.read_text(encoding="utf-8"), parse_constant=refuse_constant)
    except (OSError, ValueError, RecursionError) as error:
        raise SnapshotError(f"cannot read {path}: {error}") from error
    try:
        return observed_graph(content)
    except SnapshotError as error:
        raise SnapshotError(f"{path} is not a usable runtime snapshot: {error}") from error


def observed_graph(content: object) -> dict[str, object]:
    need(isinstance(content, dict) and content.get("format") == FORMAT, "the file", "was not written by capture_runtime.py")
    need(content.get("version") == VERSION, "version", f"must be {VERSION}, not {content.get('version')!r}; capture the snapshot again")
    captured = part(content, "captured_at", str, "snapshot")
    try:
        datetime.strptime(captured, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise SnapshotError(f"captured_at must be a UTC time such as 2026-01-31T12:00:00Z, not {captured!r}") from None
    environment, discovery = (part(content, key, dict, "snapshot") for key in ("environment", "discovery"))
    for key in ("ros_distro", "rmw"):
        need(environment.get(key) is None or isinstance(environment[key], str), f"environment.{key}", "must be a text or null")
    need(is_count(environment.get("domain_id")), "environment.domain_id", "must be a number")
    need(is_number(discovery.get("waited")) and is_number(discovery.get("quiet")) and isinstance(discovery.get("settled"), bool),
         "discovery", "must have waited, quiet and settled")
    nodes, endpoints, names = [], [], set()
    for i, item in enumerate(part(content, "nodes", list, "snapshot")):
        place, number = f"nodes[{i}]", f"o{i + 1}"
        name = full_name(item, place)
        need(name not in names, place, f"repeats the name {name}")
        names.add(name)
        need(is_count(item.get("count")) and item["count"], f"{place}.count", "must be a positive number")
        nodes.append({"id": number, "name": name, "count": item["count"], "infrastructure": node_infrastructure(name)})
        for j, entry in enumerate(part(item, "endpoints", list, place)):
            endpoints.append({"id": f"{number}.{j + 1}", "node": number, **read_endpoint(entry, f"{place}.endpoints[{j}]")})
    unattributed = [read_endpoint(item, f"unattributed[{i}]") for i, item in enumerate(part(content, "unattributed", list, "snapshot"))]
    hidden = {node["id"] for node in nodes if node["infrastructure"]}
    used = {(item["kind"], item["name"]) for item in endpoints if not item["infrastructure"] and item["node"] not in hidden}
    for item in endpoints:
        # What ROS adds is drawn only when a project node uses the same name, such as a client of a lifecycle service.
        item["drawn"] = item["node"] not in hidden and (item["kind"], item["name"]) in used
    connections = connect([item for item in endpoints if item["drawn"]])
    for connection in connections:
        # The graph of ROS does not give the history of any endpoint, so this would mark every connection.
        connection["findings"] = [item for item in connection["findings"] if item["level"] != "incomplete" or item["compatible"] is None]
    return {"captured_at": captured, "environment": {key: environment.get(key) for key in ("ros_distro", "rmw", "domain_id")},
            "discovery": {key: discovery[key] for key in ("waited", "quiet", "settled")},
            "nodes": nodes, "endpoints": endpoints, "connections": connections, "unattributed": unattributed}


def by_node(endpoints: list[dict[str, object]]) -> dict[str, list[dict[str, object]]]:
    found: dict[str, list[dict[str, object]]] = {}
    for item in endpoints:
        found.setdefault(item["node"], []).append(item)
    return found


def values(item: dict[str, object]) -> dict[str, object]:
    """Return what is compared of an endpoint. None: this side does not give the value."""
    settings = item["qos"]["settings"] if item["kind"] == "topic" else {}
    return {"interface type": item["interface_type"],
            **{key: None if setting["value"] in UNDECIDED else setting["value"] for key, setting in settings.items()}}


def is_equal(first: object, second: object) -> bool:
    # The middleware keeps durations as binary fractions.
    if is_number(first) and is_number(second):
        return math.isclose(first, second, rel_tol=1e-6, abs_tol=1e-6)
    return first == second


def agree(first: dict[str, object], second: dict[str, object]) -> bool:
    own, others = values(first), values(second)
    return all(None in (own[key], others[key]) or is_equal(own[key], others[key]) for key in own)


class Comparison:
    """Compare one launch view with the observed nodes."""

    def __init__(self, view: dict[str, object], source: dict[str, dict], runtime: dict[str, object]) -> None:
        self.view = view
        self.runtime = runtime
        self.expected = by_node([{**source[item["source"]], **item} for item in view["endpoints"]])
        self.observed = by_node(runtime["endpoints"])
        self.states: dict[str, str] = {}
        self.same_as: dict[str, str] = {}

    def record(self) -> dict[str, object]:
        by_name = {node["name"]: node for node in self.runtime["nodes"]}
        named: dict[str, list[dict[str, object]]] = {}
        for node in self.view["nodes"]:
            if node["name"] is not None:
                named.setdefault(node["name"], []).append(node)
        nodes, taken = [], {}
        for node in self.view["nodes"]:
            seen = by_name.get(node["name"])
            # With the default arguments, a node that does not start is not the one that is running, if another one can be.
            alike = named.get(node["name"], [])
            alike = [item for item in alike if item["starts"] is not False] or alike
            entries, note = [], None
            if node["name"] is None:
                state, seen, note = "unknown", None, "its final name is unresolved"
            elif node not in alike or seen is None:
                state = "off" if node["starts"] is False else "source"
                if seen:
                    note = "another node with this name starts by default, and the observed node was compared with that one"
                seen = None
            elif len(alike) > 1:
                state, note = "unknown", f"{len(alike)} nodes in this launch view have this name"
                taken[seen["id"]] = "unknown"
            else:
                state = "matched"
                if others := len(named[node["name"]]) - 1:
                    note = f"{others} more in this launch view with this name, not started by default; with other arguments, the observed node can be one of them"
                taken[seen["id"]] = "matched"
                entries = self.endpoints(node, seen)
            for item in self.expected.get(node["id"], ()):
                self.states.setdefault(item["id"], state if state in {"source", "off"} else "unknown")
            nodes.append({"node": node["id"], "observed": seen and seen["id"], "state": state, "note": note, "endpoints": entries})
        alone = []
        for node in self.runtime["nodes"]:
            state = taken.get(node["id"], "runtime")
            if state != "matched" and (state == "unknown" or not node["infrastructure"]):
                alone.append({"id": node["id"], "state": state})
                self.states.update({item["id"]: state for item in self.observed.get(node["id"], ()) if item["drawn"]})
        return {"nodes": nodes, "alone": alone, "states": self.states, "connections": self.connections()}

    def endpoints(self, node: dict[str, object], seen: dict[str, object]) -> list[dict[str, object]]:
        groups: dict[tuple, tuple[list, list]] = {}
        unresolved = [item for item in self.expected.get(node["id"], ()) if item["name"] is None]
        for side, items in enumerate((self.expected.get(node["id"], ()), self.observed.get(seen["id"], ()))):
            for item in items:
                if item["name"] is not None:
                    groups.setdefault((item["kind"], item["role"], item["name"]), ([], []))[side].append(item)
        entries = [self.entry("unknown", [item], [], note="its name is unresolved in source") for item in unresolved]
        for key in sorted(groups):
            entries += self.group(*groups[key], node, seen, unresolved)
        return entries

    def group(self, wanted: list, found: list, node: dict, seen: dict, unresolved: list) -> list[dict[str, object]]:
        """Compare the endpoints of a node with one kind, role and name."""
        pairs, all_wanted = [], wanted
        # An endpoint with fewer known values fits more partners, so it chooses last.
        for item in sorted(wanted, key=lambda item: list(values(item).values()).count(None)):
            if partner := next((other for other in found if agree(item, other)), None):
                pairs.append((item, [partner]))
                wanted = [other for other in wanted if other is not item]
                found = [other for other in found if other is not partner]
        # One call in source can run many times, in a loop or in another node with the same name.
        for item, partners in pairs:
            more = [other for other in found if agree(item, other)]
            partners += more
            found = [other for other in found if other not in more]
        entries = [self.entry("same", [item], partners) for item, partners in pairs]
        if not wanted:
            self.states.update({item["id"]: "runtime" for item in found if item["infrastructure"] and item["drawn"]})
            found = [item for item in found if not item["infrastructure"]]
        if found and not wanted and seen["count"] > 1:
            wanted = all_wanted
        if wanted and found:
            several = len(all_wanted) > 1 or seen["count"] > 1 or len(wanted) > 1 or len(found) > 1
            entries.append(self.entry("different", wanted, found,
                                      note="ROS does not tell which of these endpoints belong together" if several else None))
        elif wanted and seen["count"] > 1 and wanted[0]["kind"] != "topic":
            note = f"{seen['count']} running nodes have this name, and ROS gives the services and actions of only one"
            entries += [self.entry("unknown", [item], [], note=note) for item in wanted]
        elif wanted and any(all(item[key] == wanted[0][key] for key in ("kind", "role", "name")) for item in self.runtime["unattributed"]):
            entries += [self.entry("unknown", [item], [], note="an endpoint with this name was observed, but its node is not known") for item in wanted]
        elif wanted:
            entries += [self.entry("source", [item], []) for item in wanted]
        elif node["implementation"] is None:
            entries += [self.entry("unknown", [], [item], note="the source of this node is not known") for item in found]
        else:
            hidden = sum((item["kind"], item["role"]) == (found[0]["kind"], found[0]["role"]) for item in unresolved) if found else 0
            note = f"it can be one of the {hidden} with an unresolved name in source" if hidden else \
                "another observed endpoint with this name is the same as in source" if all_wanted else None
            entries += [self.entry("runtime", [], [item], note=note) for item in found]
        return entries

    def entry(self, state: str, wanted: list, found: list, note: str | None = None) -> dict[str, object]:
        first = (wanted or found)[0]
        differences, not_compared = [], []
        if wanted and found:
            for key in values(first):
                sides = [list(dict.fromkeys(values(item)[key] for item in side)) for side in (wanted, found)]
                if None in sides[0] + sides[1]:
                    not_compared.append(key)
                elif not all(is_equal(own, other) for own in sides[0] for other in sides[1]):
                    differences.append({"setting": key, "source": sides[0], "observed": sides[1]})
        for item in wanted:
            self.states[item["id"]] = "both" if found else state
        for item in found:
            self.states[item["id"]] = "both" if wanted else state
            if wanted:
                self.same_as[item["id"]] = wanted[0]["id"]
        return {"state": state, "kind": first["kind"], "role": first["role"], "name": first["name"],
                "source": [item["id"] for item in wanted], "observed": [item["id"] for item in found],
                "differences": differences, "not_compared": not_compared, "note": note}

    def connections(self) -> list[dict[str, object]]:
        """Return the connections of both layers. One that both layers have refers to both."""
        found = {(item["source"], item["target"]): {"kind": item["kind"], "name": item["name"], "source": item["source"],
                                                    "target": item["target"], "static": number, "observed": []}
                 for number, item in enumerate(self.view["connections"])}
        for number, item in enumerate(self.runtime["connections"]):
            ends = tuple(self.same_as.get(item[key], item[key]) for key in ("source", "target"))
            found.setdefault(ends, {"kind": item["kind"], "name": item["name"], "source": ends[0], "target": ends[1],
                                    "static": None, "observed": []})["observed"].append(number)
        for item in found.values():
            ends = {self.states[item[key]] for key in ("source", "target")}
            item["state"] = next((state for state in ("source", "runtime", "unknown") if state in ends),
                                 "runtime" if item["static"] is None else "both")
        return list(found.values())


def compare_runtime(graph: dict[str, object], runtime: dict[str, object]) -> dict[str, object]:
    """Return the runtime layer of the page: the observed graph, and its comparison with each launch view."""
    source = {item["id"]: item for item in graph["endpoints"]}
    return {**runtime, "comparisons": {view["id"]: Comparison(view, source, runtime).record() for view in graph["launch_views"]}}
