"""Relations that a graph proves, from a part of the system to the parts that depend on it."""

from __future__ import annotations

import re
from typing import Iterator, NamedTuple


# The list of the graph that holds each kind of part.
LISTS = {"node": "nodes", "endpoint": "endpoints", "unattributed": "unattributed", "interface": "interfaces", "symbol": "symbols",
         "launch-file": "launch_files", "instance": "instances", "connection": "connections"}
# Configuration reaches the parts that a launch file starts, and a launch file holds what it starts. A path that used both
# directions would lead to parts that only have the launch file or the implementation in common.
FLOWS = {"is included by": "down", "is configured in": "down", "is started by": "down",
         "includes": "up", "configures": "up", "runs": "up"}
Part = tuple  # (kind, index in the list of the graph), with the launch view for a connection in a view


class Relation(NamedTuple):
    dependent: Part
    name: str
    on: Part
    evidence: dict | str | None = None  # when the location of the dependent part is not the evidence; a text for the earlier source
    view: str | None = None


def field_types(definition: str, package: str) -> set[str]:
    """Return the messages that the fields of a definition can name."""
    found = set()
    for line in definition.splitlines():
        if match := re.match(r"\s*(?:(\w+)/(?:msg/)?)?([A-Z]\w*)(?:\[[^\]]*\])?\s+\w", line):
            found.add(f"{match.group(1) or package}/msg/{match.group(2)}")
    return found


def relations(graph: dict) -> Iterator[Relation]:
    at = {kind: {item.get("id", item.get("name")): (kind, index) for index, item in enumerate(graph[name])}
          for kind, name in LISTS.items() if kind != "unattributed"}
    by_file: dict[str, list[tuple[int, int, Part]]] = {}
    for symbol in graph["symbols"]:
        by_file.setdefault(symbol["evidence"]["path"], []).append((symbol["evidence"]["line"], symbol["end_line"], at["symbol"][symbol["id"]]))

    def around(place: dict) -> Part | None:
        """Return the smallest symbol that contains a line."""
        inside = [(end - start, part) for start, end, part in by_file.get(place["path"], ()) if start <= place["line"] <= end]
        return min(inside)[1] if inside else None

    implemented = {symbol["node"] for symbol in graph["symbols"]}
    for symbol in graph["symbols"]:
        own = at["symbol"][symbol["id"]]
        yield from (Relation(own, "calls", at["symbol"][name]) for name in symbol["calls"])
        yield from (Relation(own, "inherits from", at["symbol"][base["symbol"]]) for base in symbol["bases"] if base["symbol"])
        if symbol["parent"]:
            yield Relation(at["symbol"][symbol["parent"]], "contains", own)
        if symbol["node"]:
            yield Relation(at["node"][symbol["node"]], "is implemented by", own)
    for node in graph["nodes"]:
        if node["id"] not in implemented and (symbol := around(node["evidence"])):
            yield Relation(at["node"][node["id"]], "is created in", symbol)
    for kind in ("endpoint", "unattributed"):
        for index, endpoint in enumerate(graph[LISTS[kind]]):
            own = kind, index
            if symbol := around(endpoint["evidence"]):
                yield Relation(own, "is created in", symbol)
            if endpoint["interface_type"] in at["interface"]:
                yield Relation(own, "uses the interface", at["interface"][endpoint["interface_type"]])
            if kind == "endpoint":
                yield Relation(own, "is an endpoint of", at["node"][endpoint["node"]])
                yield Relation(at["node"][endpoint["node"]], "has the endpoint", own)
    for interface in graph["interfaces"]:
        for name in sorted(set().union(*(field_types(item["content"], interface["name"].split("/")[0]) for item in interface["definitions"]))):
            if name in at["interface"]:
                yield Relation(at["interface"][interface["name"]], "has a field of the type", at["interface"][name])

    for view in [None, *graph["launch_views"]]:
        written = {item["id"]: at["endpoint"][item["source"]] for item in view["endpoints"]} if view else at["endpoint"]
        for index, connection in enumerate((view or graph)["connections"]):
            source, target = written[connection["source"]], written[connection["target"]]
            view_id = view and view["id"]
            if connection["kind"] == "topic":
                yield Relation(target, "receives from", source, None, view_id)
            else:
                yield Relation(source, "sends requests to", target, None, view_id)
            line = ("connection", index, view_id) if view else ("connection", index)
            for kind, number in (source, target):
                end = graph[LISTS[kind]][number]
                yield Relation(at["node"][end["node"]], "is an end of", line, end["evidence"])

    for instance in graph["instances"]:
        own, file = at["instance"][instance["id"]], at["launch-file"][instance["launch_file"]]
        yield Relation(own, "is configured in", file)
        yield Relation(file, "configures", own)
        for node in instance["implementations"]:
            yield Relation(own, "runs", at["node"][node])
            yield Relation(at["node"][node], "is started by", own, instance["evidence"])
    files = {file["evidence"]["path"]: at["launch-file"][file["id"]] for file in graph["launch_files"]}
    for file in graph["launch_files"]:
        for include in file["includes"]:
            if include["file"] and (target := files.get(include["file"]["path"])):
                yield Relation(at["launch-file"][file["id"]], "includes", target, include["evidence"])
                yield Relation(target, "is included by", at["launch-file"][file["id"]], include["evidence"])


def dependents(graph: dict) -> dict[Part, list[Relation]]:
    """Return the relations by the part that the others depend on. A pair in several launch views is there once."""
    found: dict[Part, dict[tuple, Relation]] = {}
    for item in relations(graph):
        if item.dependent != item.on:
            found.setdefault(item.on, {}).setdefault((item.dependent, item.name), item)
    return {part: list(items.values()) for part, items in found.items()}
