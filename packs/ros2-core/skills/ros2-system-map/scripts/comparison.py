"""Compare a map with an earlier one, and find what the changes can affect."""

from __future__ import annotations

import json
import re
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from impact import FLOWS, LISTS, Part, Relation, dependents
from qos import SETTINGS
from ros_source import map_evidence


# In the order in which a reader needs them.
GROUPS = ("New errors", "Solved errors", "Connections", "Interface definitions", "Endpoints and QoS", "Nodes",
          "Launch configuration", "Launched nodes and names", "Packages and dependencies", "Code")
Parts = dict  # name of a property -> its values, as a list of texts


def full_name(name: str) -> str:
    return name if name.startswith("~") else "/" + name.lstrip("/")


def shown(setting: object) -> str:
    """Return the text of a launch setting: its value, or the expression that source does not decide."""
    if setting is None:
        return "not set"
    if setting["value"] is not None:
        return setting["value"] if isinstance(setting["value"], str) else json.dumps(setting["value"])
    fallback = setting.get("default")
    return f"unresolved {setting['expression']}" + ("" if fallback is None else f", default {json.dumps(fallback)}")


def identity(setting: dict | None) -> str:
    """Return what a launch setting is, without a default: another file can replace that."""
    return shown(without_defaults(setting))


def place_text(place: dict) -> str:
    return f"{place['path']}:{place['line']}"


def configured(item: dict) -> str:
    """Return the text of a remapping, a parameter or a namespace of a group, with its conditions."""
    if item.get("from") and item.get("to"):
        text = f"{shown(item['from'])} → {shown(item['to'])}"
    elif item.get("kind") == "value":
        text = f"{item['name']} = {shown(item['value'])}"
    elif item.get("kind") == "file":
        text = f"file {shown(item['path'])}"
    else:
        text = shown(item) if "value" in item else str(item["expression"])
    return text + "".join(f", only {condition}" for condition in item.get("conditions", ()))


def without_defaults(item: object) -> object:
    """Return a part of a launch file with each default of a setting left out."""
    if isinstance(item, list):
        return [without_defaults(value) for value in item]
    if not isinstance(item, dict):
        return item
    return {key: None if key == "default" else without_defaults(value) for key, value in item.items()}


def included(item: dict) -> str:
    given = ", ".join(f"{entry['name'] or '?'} = {shown(entry['value'])}" for entry in item["arguments"])
    loops = "".join(f", repeated {text}" for text in item["loops"])
    settings = [configured(entry) for key in ("pushed_namespaces", "remappings", "parameters") for entry in item.get(key, ())]
    return configured({"value": item["path"]["value"], "default": item["path"].get("default"), "expression": item["path"]["expression"],
                       "conditions": item.get("conditions", ())}) + (f" with {given}" if given else "") + loops \
        + (f" ({'; '.join(settings)})" if settings else "")


def endpoint_parts(item: dict) -> Parts:
    settings = item["qos"]["settings"] if "qos" in item else {}
    qos = {f"QoS {key.replace('_', ' ')}": [str(entry["value"]) if entry["value"] is not None else entry["provenance"]
                                         + (f": {entry['source'] or 'no QoS argument'}" if entry["provenance"] == "unknown" else "")]
           for key, entry in ((key, settings[key]) for key in SETTINGS if key in settings)}
    return {"interface": [item["interface_type"] or f"unresolved {item['interface'] or 'type'}"], **qos}


def instance_parts(item: dict) -> Parts:
    return {**{key: [shown(item[key])] for key in ("package", "executable", "plugin", "name")},
            "namespace": [shown(item["namespace"])], "namespaces from groups": [*map(configured, item["pushed_namespaces"])],
            "remappings": [*map(configured, item["remappings"])], "parameters": [*map(configured, item["parameters"])],
            "conditions": item["conditions"], "loops": item["loops"], "container": [shown(item["container"])],
            "implementation": item["implementations"] or ["not known"],
            **{key.replace("_", " "): [item[key] or "not set"] for key in ("arguments", "ros_arguments", "unpacked_arguments")}}


def launch_parts(item: dict) -> Parts:
    return {"launch arguments": [f"{entry['name'] or entry['name_expression']}, default {shown(entry['default'])}" for entry in item["arguments"]],
            "includes": [*map(included, item["includes"])],
            "not interpreted": [f"{entry['expression']} ({entry['reason']})" for entry in item["unresolved"]]}


def without_comment(line: str) -> str:
    # A constant can hold `#` in its text.
    return line.strip() if "=" in line.split("#")[0] else re.sub(r"\s*#.*", "", line).strip()


def definition_lines(item: dict) -> list[str]:
    return [line.rstrip() for entry in item["definitions"] for line in entry["content"].splitlines() if line.strip()]


def pair(old: list, new: list, key: Callable, parts: Callable) -> tuple[list[tuple], list, list]:
    """Match the items with the same key, the equal ones first. Return the pairs and what is only old or only new."""
    waiting: dict[object, list] = {}
    for item in old:
        waiting.setdefault(key(item), []).append(item)
    pairs, open_items, added = [], [], []
    for item in new:
        found = waiting.get(key(item), [])
        same = next((number for number, other in enumerate(found) if parts(other) == parts(item)), None)
        if same is None:
            open_items.append(item)
        else:
            pairs.append((found.pop(same), item))
    for item in open_items:
        found = waiting.get(key(item), [])
        if found:
            pairs.append((found.pop(0), item))
        else:
            added.append(item)
    return pairs, [item for items in waiting.values() for item in items], added


def differences(before: Parts, after: Parts) -> list[dict[str, object]]:
    found = []
    for name in dict.fromkeys([*before, *after]):
        old, new = before.get(name, []), after.get(name, [])
        if old != new:
            lost, more = Counter(old) - Counter(new), Counter(new) - Counter(old)
            # Only the order differs, for example of remappings, where the first match wins.
            found.append({"name": name, "before": [*lost.elements()] if lost or more else old,
                          "after": [*more.elements()] if lost or more else new})
    return found


@dataclass
class Side:
    """One of the two graphs, with node ids that mean the same node in both."""
    graph: dict
    node_ids: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.nodes = {node["id"]: node for node in self.graph["nodes"]}
        self.endpoints = {item["id"]: item for item in self.graph["endpoints"]}
        self.instances = {item["id"]: item for item in self.graph["instances"]}

    def node(self, name: str | None) -> str | None:
        return self.node_ids.get(name, name)

    def endpoint_key(self, item: dict) -> tuple:
        name = f"name {full_name(item['name'])}" if item["name"] is not None else f"unresolved {item['name_expression']}"
        # An endpoint without a node has only its file as context.
        return self.node(item.get("node")) or item["evidence"]["path"], item["kind"], item["role"], name

    def connection_key(self, item: dict) -> tuple:
        ends = [self.endpoints[item[end]]["node"] for end in ("source", "target")]
        return item["kind"], item["name"], *map(self.node, ends)

    def instance_key(self, item: dict) -> tuple:
        return (item["launch_file"], item["kind"], *(identity(item[key]) for key in ("package", "executable", "plugin", "name")))

    def instance_parts(self, item: dict) -> Parts:
        return instance_parts({**item, "implementations": sorted(map(self.node, item["implementations"]))})


def connection_parts(item: dict) -> Parts:
    return {"findings": [f"{finding['level']}: {finding['message']}" for finding in item["findings"]],
            "starts": ["conditional" if item.get("conditional") else "always"]}


def same_nodes(old: list[dict], new: list[dict]) -> tuple[dict[str, str], list[dict], list[dict]]:
    """Return the new id of each node that is in both maps, and the removed and added nodes.

    A node keeps its identity when its id gets or loses the file, because the package then has another number of such names.
    """
    pairs, removed, added = pair(old, new, lambda node: (node["package"], node["name"], node["evidence"]["path"]), lambda node: {})
    return {before["id"]: after["id"] for before, after in pairs}, removed, added


class Comparison:
    def __init__(self, graph: dict, earlier: dict, root: Path) -> None:
        # The path in an earlier page starts at the folder of that page.
        prefix = f"{earlier['revision']['root']}/"
        earlier = map_evidence(earlier, lambda place: {**place, "path": place["path"][len(prefix):] if place["path"].startswith(prefix)
                                                       else place["path"]})
        self.notes: list[str] = []
        self.changes: list[dict[str, object]] = []
        self.things: list[list[object]] = []
        self.numbers: dict[object, int] = {}
        self.marks: dict[str, dict[str, dict[str, str]]] = {}
        self.same: dict[Part, Part] = {}  # part of the earlier graph -> the same part of this graph
        self.lost: dict[Part, tuple[str, str]] = {}  # removed part of the earlier graph -> its name and place
        self.graph, self.earlier = graph, earlier
        self.warn_about_sources(root)
        self.compare_packages()
        self.old, self.new = Side(earlier), Side(graph)
        self.compare_nodes()
        self.compare_endpoints()
        self.compare_connections()
        self.compare_interfaces()
        self.compare_launch_files()
        self.compare_launch_views()
        self.compare_symbols()

    # Shared steps

    def items(self, side: dict, name: str) -> list[dict]:
        """Return a list of a graph without the parts of external packages whose files only one of the maps read."""
        def package(item: dict) -> str:
            return item["package"] if isinstance(item.get("package"), str) else str(item.get("name", "")).split("/")[0]
        return [item for item in side[name] if package(item) not in self.unequal]

    def add(self, group: str, entity: str, change: str, name: str, *, part: Part | None = None, place: str | None = None,
            parts: list | None = None, note: str | None = None, view: str | None = None) -> dict[str, object]:
        record = {"group": group, "entity": entity, "change": change, "name": name, "part": part, "place": place,
                  "parts": parts or [], "note": note, "views": [view] if view else []}
        if view:
            # One edit often changes many launch views in the same way.
            for other in self.changes:
                if other["views"] and all(other[key] == record[key] for key in ("group", "entity", "change", "name", "parts")):
                    if view not in other["views"]:
                        other["views"].append(view)
                    return other
        self.changes.append(record)
        return record

    def compare(self, kind: str, group: str, entity: str, key: Callable, old_parts: Callable, new_parts: Callable, label: Callable,
                skip: Callable = lambda item, side: False, items: tuple[list, list] | None = None) -> tuple[list[tuple], list, list]:
        """Compare one list of the graphs, remember which parts are the same, and add the changes."""
        name = LISTS[kind]
        old, new = items or (self.items(self.earlier, name), self.items(self.graph, name))
        index = [{id(item): (kind, number) for number, item in enumerate(side[name])} for side in (self.earlier, self.graph)]
        keyed = {id(item): (key(item, side), parts(item)) for list_, side, parts in ((old, self.old, old_parts), (new, self.new, new_parts))
                 for item in list_}
        pairs, removed, added = pair(old, new, lambda item: keyed[id(item)][0], lambda item: keyed[id(item)][1])
        for before, after in pairs:
            self.same[index[0][id(before)]] = index[1][id(after)]
            if parts := differences(keyed[id(before)][1], keyed[id(after)][1]):
                self.add(group, entity, "changed", label(after, self.new), part=index[1][id(after)], parts=parts)
        for item in removed:
            place = item.get("evidence") or (item["definitions"][0]["evidence"] if item.get("definitions") else None)
            self.lost[index[0][id(item)]] = label(item, self.old), place_text(place) if place else ""
            if not skip(item, self.old):
                self.add(group, entity, "removed", label(item, self.old), part=("lost", index[0][id(item)]),
                         place=self.lost[index[0][id(item)]][1], parts=self.last_state(keyed[id(item)][1]))
        for item in added:
            if not skip(item, self.new):
                self.add(group, entity, "added", label(item, self.new), part=index[1][id(item)])
        return pairs, removed, added

    def last_state(self, parts: Parts) -> list[dict[str, object]]:
        return [{"name": name, "before": values, "after": []} for name, values in parts.items() if values and values != ["not set"]]

    def mark(self, view: str, kind: str, key: str, sign: str) -> None:
        self.marks.setdefault(view, {}).setdefault(kind, {}).setdefault(key, sign)

    # Sources and packages

    def warn_about_sources(self, root: Path) -> None:
        def files(graph: dict) -> set[str]:
            places = [item["evidence"] for name in ("nodes", "symbols", "launch_files") for item in graph[name]]
            places += [entry["evidence"] for item in graph["interfaces"] for entry in item["definitions"]]
            return {place["path"] for place in places if "url" not in place}

        old, new = files(self.earlier), files(self.graph)
        smaller = min(len(old), len(new))
        if smaller and 2 * len(old & new) < smaller:
            self.notes.append(f"The earlier map can be of a different source tree or source root: only {len(old & new)} of its {len(old)} "
                              "files are also in this map.")
        first, second = (graph["revision"]["environment"]["name"] or "unknown" for graph in (self.earlier, self.graph))
        if first != second:
            self.notes.append(f"The target environments differ: {first} before, {second} now.")
        if self.earlier["renderer_version"] != self.graph["renderer_version"]:
            self.notes.append(f"Version {self.earlier['renderer_version']} of this tool made the earlier map, and version "
                              f"{self.graph['renderer_version']} made this one. Some differences can come from the tool.")
        silent = sorted(path for path in old - new if (root / path).is_file())
        if silent:
            more = f" and {len(silent) - 5} more" if len(silent) > 5 else ""
            self.notes.append("These files are still in the source, but the map has nothing from them now. A file can be empty, test code, or not "
                              f"possible to parse: {', '.join(silent[:5])}{more}.")

    def compare_packages(self) -> None:
        group = "Packages and dependencies"
        old, new = ({item["name"]: item for item in side["external_packages"]} for side in (self.earlier, self.graph))

        def commit(item: dict | None) -> str | None:
            return item["source"]["commit"] if item and item["source"] else None

        # Files that were only read for one of the maps are not a change of the system.
        self.unequal = {name for name in {*old, *new} if bool(commit(old.get(name))) != bool(commit(new.get(name)))}
        packages = [set(side["packages"]) - {"(unpackaged)"} for side in (self.earlier, self.graph)]
        for name in sorted(packages[0] ^ packages[1]):
            added = name in packages[1]
            self.add(group, "package", "added" if added else "removed", name)
            if added:
                self.mark("", "package", name, "+")

        def parts(item: dict) -> Parts:
            return {"files": [f"read at commit {commit(item)}" if commit(item) else "not read"],
                    "declared versions": sorted({f"{entry['version'] or 'no version'} ({entry['kind']}): {entry['expression']}"
                                                 for entry in item["versions"]})}
        for name in sorted({*old, *new}):
            if name in old and name in new:
                if changed := differences(parts(old[name]), parts(new[name])):
                    self.add(group, "external package", "changed", name, parts=changed, note="Only one of the maps read its files, so its "
                             "content is not compared." if name in self.unequal else None)
            elif name not in packages[0] | packages[1]:
                self.add(group, "external package", "added" if name in new else "removed", name)

        def version(item: dict) -> Parts:
            return {"version": [str(item["version"])], "declaration": [str(item["expression"])]}
        pairs, removed, added = pair(self.earlier["dependency_repositories"], self.graph["dependency_repositories"],
                                     lambda item: (item["kind"], item["name"], item["evidence"]["path"]), version)

        def label(item: dict) -> str:
            return f"{item['name'] or item['expression']} in {item['evidence']['path']}"
        for before, after in pairs:
            if changed := differences(version(before), version(after)):
                self.add(group, "dependency declaration", "changed", label(after), parts=changed)
        for change, items in (("removed", removed), ("added", added)):
            for item in items:
                self.add(group, "dependency declaration", change, label(item))

    # ROS entities

    def compare_nodes(self) -> None:
        old, new = (self.items(side, "nodes") for side in (self.earlier, self.graph))
        self.old.node_ids, removed, added = same_nodes(old, new)
        for before, after in self.old.node_ids.items():
            if before != after:
                self.notes.append(f"The node {before} is now {after}. It is the same node: the id names the file only while the package has "
                                  "more nodes with this name.")
        # The endpoints of a node that moved to another file are still those of the node with this id.
        moved = {node["id"] for node in removed} & {node["id"] for node in added}
        self.gone, self.fresh = ({node["id"] for node in nodes} - moved for nodes in (removed, added))
        index = [{node["id"]: ("node", number) for number, node in enumerate(side["nodes"])} for side in (self.earlier, self.graph)]
        for before, after in [*self.old.node_ids.items(), *((name, name) for name in moved)]:
            self.same[index[0][before]] = index[1][after]
        for change, nodes, side in (("removed", removed, self.earlier), ("added", added, self.graph)):
            for node in nodes:
                own = [f"{item['kind']} {item['role']} {item['name'] or item['name_expression']}" for item in side["endpoints"]
                       if item["node"] == node["id"] and node["id"] not in moved]
                place = place_text(node["evidence"])
                if change == "removed" and node["id"] not in moved:
                    self.lost[index[0][node["id"]]] = node["id"], place
                part = index[1][node["id"]] if change == "added" or node["id"] in moved else ("lost", index[0][node["id"]])
                self.add("Nodes", "node", change, node["id"], part=part, place=place if change == "removed" else None,
                         parts=[{"name": "endpoints", "before": own if change == "removed" else [], "after": own if change == "added" else []}]
                         if own else [], note="A node with the same name is in another file now. Its endpoints are compared with those of this node."
                         if node["id"] in moved else None)
                if change == "added":
                    self.mark("", "node", node["id"], "±" if node["id"] in moved else "+")

    def compare_endpoints(self) -> None:
        def label(item: dict, side: Side) -> str:
            return f"{item['kind']} {item['role']} {item['name'] or item['name_expression']} of {item.get('node') or 'no known node'}"
        for kind in ("endpoint", "unattributed"):
            pairs, removed, added = self.compare(kind, "Endpoints and QoS", "endpoint", lambda item, side: side.endpoint_key(item), endpoint_parts,
                                                 endpoint_parts, label, lambda item, side: item.get("node") in (self.gone if side is self.old else self.fresh))
            if kind == "endpoint":
                changed = [after for before, after in pairs if endpoint_parts(before) != endpoint_parts(after)]
                for item in [*changed, *added, *({"node": self.old.node(item["node"])} for item in removed)]:
                    if item["node"] in self.new.nodes:
                        self.mark("", "node", item["node"], "±")

    def findings_first(self, change: dict[str, object], after: dict | None) -> None:
        """Move a connection with a new or a solved error to its own group."""
        errors = [[text for part in change["parts"] if part["name"] == "findings" for text in part[key] if text.startswith("error")]
                  for key in ("before", "after")]
        if change["change"] == "added" and after:
            change["parts"] = [part for part in [{"name": "findings", "before": [], "after": connection_parts(after)["findings"]}] if part["after"]]
            errors = [[], [text for text in connection_parts(after)["findings"] if text.startswith("error")]]
        if change["change"] == "removed" and errors[0]:
            change["group"], change["note"] = "Solved errors", "The connection does not exist now, so its error is gone too."
        elif change["change"] != "removed":
            change["group"] = "New errors" if errors[1] else "Solved errors" if errors[0] else change["group"]

    def compare_connections(self) -> None:
        def label(item: dict, side: Side) -> str:
            ends = [side.endpoints[item[end]]["node"] for end in ("source", "target")]
            return f"{item['kind']} {item['name']}: {ends[0]} → {ends[1]}"

        items = tuple([item for item in side.graph["connections"] if not {side.nodes[side.endpoints[item[end]]["node"]]["package"]
                       for end in ("source", "target")} & self.unequal] for side in (self.old, self.new))
        start = len(self.changes)
        self.compare("connection", "Connections", "connection", lambda item, side: side.connection_key(item), connection_parts,
                     connection_parts, label, items=items)
        self.finish_connections(self.changes[start:], "", self.earlier["connections"], self.graph["connections"])

    def finish_connections(self, changes: list[dict], view: str, old: list[dict], new: list[dict]) -> None:
        before = {(item["kind"], item["name"]) for item in old}
        for change in changes:
            lost = change["part"][0] == "lost"
            item = old[change["part"][1][1]] if lost else new[change["part"][1]]
            self.findings_first(change, None if lost else item)
            change["parts"] = [part for part in change["parts"] if part["name"] != "starts" or change["change"] == "changed"]
            known = (item["kind"], item["name"]) in before
            self.mark(view, "channel", f"{item['kind']} {full_name(item['name'])}", "±" if known else "+")

    def compare_interfaces(self) -> None:
        def parts(item: dict) -> Parts:
            return {"definition": definition_lines(item)}
        # A name without a definition is only a use, and its endpoint shows that.
        items = tuple([item for item in self.items(side, "interfaces") if item["definitions"]] for side in (self.earlier, self.graph))
        names = [{item["name"]: ("interface", number) for number, item in enumerate(side["interfaces"])} for side in (self.earlier, self.graph)]
        self.same.update({names[0][name]: names[1][name] for name in names[0].keys() & names[1].keys()})
        pairs, _, _ = self.compare("interface", "Interface definitions", "interface", lambda item, side: item["name"], parts, parts,
                                   lambda item, side: item["name"], items=items)
        for before, after in pairs:
            code = [[text for text in map(without_comment, definition_lines(item)) if text] for item in (before, after)]
            if code[0] == code[1]:
                for change in self.changes:
                    if change["entity"] == "interface" and change["name"] == after["name"]:
                        change["note"] = "Only comments changed."

    # Launch configuration

    def compare_launch_files(self) -> None:
        _, removed, added = self.compare("launch-file", "Launch configuration", "launch file", lambda item, side: item["id"], launch_parts,
                                             launch_parts, lambda item, side: item["id"])
        files = {item["id"] for item in [*removed, *added]}
        for change in self.changes:
            if change["entity"] == "launch file" and change["name"] in files:
                side = self.earlier if change["change"] == "removed" else self.graph
                own = [self.instance_label(item) for item in side["instances"] if item["launch_file"] == change["name"]]
                key = "before" if change["change"] == "removed" else "after"
                change["parts"] += [{"name": "node instances", "before": [], "after": [], key: own}] if own else []
        pairs, _, _ = self.compare("instance", "Launch configuration", "node instance", lambda item, side: side.instance_key(item),
                                   self.old.instance_parts, self.new.instance_parts,
                                   lambda item, side: f"{self.instance_label(item)} in {item['launch_file']}",
                                   lambda item, side: item["launch_file"] in files,
                                   tuple([item for item in side["instances"] if shown(item["package"]) not in self.unequal]
                                         for side in (self.earlier, self.graph)))
        self.changed_instances = {after["id"] for before, after in pairs
                                  if self.old.instance_parts(before) != self.new.instance_parts(after)}
        self.default_only = {after["id"] for before, after in pairs
                             if self.old.instance_parts(without_defaults(before)) == self.new.instance_parts(without_defaults(after))}

    @staticmethod
    def instance_label(item: dict) -> str:
        return shown(item["name"] or item["plugin"] or item["executable"])

    def compare_launch_views(self) -> None:
        old = {view["id"]: view for view in self.items(self.earlier, "launch_views")}
        for view in self.items(self.graph, "launch_views"):
            # The nodes of an added or removed launch file are in the entry of that file.
            if view["id"] in old:
                self.compare_view(old[view["id"]], view)

    def uses_default(self, view: dict, file: str) -> bool:
        """Tell whether a changed default of a launch file can apply in a view: the view passes no value for it."""
        old, new = ({entry["name"]: shown(entry["default"]) for item in side["launch_files"] if item["id"] == file for entry in item["arguments"]}
                    for side in (self.earlier, self.graph))
        changed = {name for name in {*old, *new} if old.get(name) != new.get(name)}
        return view["id"] == file or any(item["file"] == file and changed - {entry["name"] for entry in item["arguments"]}
                                         for item in view["includes"])

    def compare_view(self, before: dict, after: dict) -> None:
        group, view = "Launched nodes and names", after["id"]
        sides = ((before, self.old), (after, self.new))
        node_keys, keys, labels = {}, {}, {}
        for graph, side in sides:
            for node in graph["nodes"]:
                node_keys[id(graph), node["id"]] = (node["name"] or f"unresolved {node['expression']}", side.instance_key(side.instances[node["instance"]]))
                labels[id(graph), node["id"]] = node["name"] or f"{node['expression']} (unresolved)"

        def hidden(node: dict, side: Side) -> bool:
            package = shown(side.instances[node["instance"]]["package"])
            return package in self.unequal

        nodes = [[node for node in graph["nodes"] if not hidden(node, side)] for graph, side in sides]
        kept = [{node["id"] for node in items} for items in nodes]

        def node_parts(side: Side) -> Callable:
            return lambda node: {"implementation": [side.node(node["implementation"]) or "not known"],
                                 "starts": [{True: "yes", False: "no, with the default arguments", None: "conditional"}[node["starts"]]]}
        owner = {id(node): id(graph) for (graph, _), items in zip(sides, nodes) for node in items}
        parts = {id(node): node_parts(side)(node) for (_, side), items in zip(sides, nodes) for node in items}
        pairs, removed, added = pair(*nodes, lambda node: node_keys[owner[id(node)], node["id"]], lambda node: parts[id(node)])
        for old, new in pairs:
            if changed := differences(parts[id(old)], parts[id(new)]):
                self.add(group, "launched node", "changed", labels[id(after), new["id"]], parts=changed, view=view)
                self.mark(view, "launched", new["id"], "±")
            if new["instance"] in self.changed_instances and (
                    new["instance"] not in self.default_only or self.uses_default(after, self.new.instances[new["instance"]]["launch_file"])):
                self.mark(view, "launched", new["id"], "±")
        for change, items, graph in (("removed", removed, before), ("added", added, after)):
            for node in items:
                self.add(group, "launched node", change, labels[id(graph), node["id"]], view=view)
                if change == "added":
                    self.mark(view, "launched", node["id"], "+")
        skipped = [{node["id"] for node in items} for items in (removed, added)]

        def endpoint_key(graph: dict, side: Side, item: dict) -> tuple:
            source = side.endpoints[item["source"]]
            return (node_keys[id(graph), item["node"]], source["kind"], source["role"],
                    item["name"] or f"unresolved {item['expression']}")
        endpoints = []
        for number, (graph, side) in enumerate(sides):
            own = [item for item in graph["endpoints"] if item["node"] in kept[number]]
            keys.update({id(item): endpoint_key(graph, side, item) for item in own})
            endpoints.append([item for item in own if item["node"] not in skipped[number]])
        _, removed, added = pair(*endpoints, lambda item: keys[id(item)], lambda item: {})
        for change, items in (("removed", removed), ("added", added)):
            for item in items:
                (name, _), kind, role, own = keys[id(item)]
                self.add(group, "launched endpoint", change, f"{kind} {role} {own} of {name}", view=view)
                if change == "added":
                    self.mark(view, "launched", item["node"], "±")

        lines = []
        for number, (graph, side) in enumerate(sides):
            ends = {item["id"]: item["node"] for item in graph["endpoints"]}
            own = [item for item in graph["connections"] if {ends[item["source"]], ends[item["target"]]} <= kept[number]]
            keys.update({id(item): (item["kind"], item["name"], *(node_keys[id(graph), ends[item[end]]] for end in ("source", "target")))
                                  for item in own})
            lines.append(own)
        pairs, removed, added = pair(*lines, lambda item: keys[id(item)], connection_parts)

        def label(item: dict) -> str:
            kind, name, source, target = keys[id(item)]
            return f"{kind} {name}: {source[0]} → {target[0]}"
        changed = [(old, new, differences(connection_parts(old), connection_parts(new))) for old, new in pairs]
        for change, item, found_parts in [*(("changed", new, found_parts) for _, new, found_parts in changed if found_parts),
                                     *(("removed", item, self.last_state(connection_parts(item))) for item in removed),
                                     *(("added", item, []) for item in added)]:
            lost = change == "removed"
            number = next(number for number, other in enumerate((before if lost else after)["connections"]) if other is item)
            part = ("connection", number, view)
            if lost:
                source = self.old.endpoints[next(entry["source"] for entry in before["endpoints"] if entry["id"] == item["source"])]
                self.lost[part] = label(item), place_text(source["evidence"])
            draft = {"group": "Connections", "change": change, "parts": found_parts, "part": ("lost", part) if lost else part}
            self.finish_connections([draft], view, before["connections"], after["connections"])
            self.add(draft["group"], "launched connection", change, label(item), part=draft["part"],
                     place=self.lost[part][1] if lost else None, parts=draft["parts"], note=draft.get("note"), view=view)

    # Code

    def compare_symbols(self) -> None:
        def parts(item: dict) -> Parts:
            return {"kind": [item["kind"]], "code": [item["code"] or "not known"]}

        start = len(self.changes)
        self.compare("symbol", "Code", "symbol", lambda item, side: re.sub(r"#\d+$", "", item["id"]), parts, parts,
                     lambda item, side: item["id"])
        changes = {change["name"]: change for change in self.changes[start:]}
        inside: dict[str, list[str]] = {}
        for side in (self.earlier, self.graph):
            for symbol in side["symbols"]:
                if symbol["id"] in changes and symbol["parent"] in changes and symbol["id"] not in inside.get(symbol["parent"], ()):
                    inside.setdefault(symbol["parent"], []).append(symbol["id"])
        for name, change in changes.items():
            # A hash has no meaning for a reader.
            change["parts"] = [part for part in change["parts"] if part["name"] == "kind" and change["change"] == "changed"]
            if change["change"] == "changed" and name in inside:
                change["note"] = "A part of it changed: " + ", ".join(item.split("::", 1)[-1] for item in inside[name][:5]) \
                    + (f" and {len(inside[name]) - 5} more." if len(inside[name]) > 5 else ".")
        if unknown := sum(not symbol["code"] for symbol in self.graph["symbols"]):
            self.notes.append(f"The code of {unknown} symbols is too deep to compare. A change in it is not shown.")
        by_id = {symbol["id"]: symbol for symbol in self.graph["symbols"]}
        parents = {symbol["id"]: symbol["parent"] for symbol in self.earlier["symbols"]}
        for name, change in changes.items():
            # The class of a removed method is often still there.
            symbol = by_id.get(name) or by_id.get(parents.get(name))
            while symbol and not symbol["node"]:
                symbol = by_id.get(symbol["parent"])
            if symbol:
                self.mark("", "node", symbol["node"], "±")
        marked = self.marks.get("", {}).get("node", {})
        for view in self.graph["launch_views"]:
            for node in view["nodes"]:
                if node["implementation"] in marked:
                    self.mark(view["id"], "launched", node["id"], "±")

    # Impact

    def number(self, part: Part) -> int:
        """Return the place of a part in `things`. A removed part has its name and place there, because the graph does not have it."""
        if part not in self.numbers:
            self.numbers[part] = len(self.things)
            self.things.append([part[1][0], None, *self.lost[part[1]]] if part[0] == "lost" else list(part))
        return self.numbers[part]

    def relations(self) -> tuple[list[str], list[list[object]]]:
        """Return each relation that leads from a change to a part that depends on it, directly or in more steps."""
        def current(part: Part) -> Part:
            return self.same.get(part, part if part[0] == "lost" else ("lost", part))

        on = dependents(self.graph)
        for part, items in dependents(self.earlier).items():
            for item in items:
                dependent, base = current(item.dependent), current(part)
                # A relation between parts that are still there is current, or it ended with a change of the dependent part.
                if "lost" in (dependent[0], base[0]) and all(end[0] != "lost" or end[1] in self.lost for end in (dependent, base)):
                    on.setdefault(base, []).append(Relation(dependent, item.name, base, item.evidence and place_text(item.evidence), item.view))
        names: dict[str, int] = {}
        found = []
        pending = deque(dict.fromkeys((change["part"], None) for change in self.changes if change["part"]))
        seen, walked = set(pending), set()
        while pending:
            part, flow = pending.popleft()
            for item in on.get(part, ()):
                own = FLOWS.get(item.name)
                if flow and own and own != flow:
                    continue
                if (reached := (item.dependent, own or flow)) not in seen:
                    seen.add(reached)
                    pending.append(reached)
                if (key := (item.dependent, item.name, part)) in walked:
                    continue
                walked.add(key)
                record = [self.number(item.dependent), names.setdefault(item.name, len(names)), self.number(part)]
                found.append(record + ([item.evidence or 0] if item.evidence or item.view else []) + ([item.view] if item.view else []))
        return list(names), found

    def hidden(self, change: dict[str, object], calls: Counter[str]) -> str | None:
        """Say how many relations that source does not decide could lead to more parts."""
        def text(number: int, what: str) -> str | None:
            return f"{what}: {number}." if number else None

        part = change["part"]
        kind = part and (part[1][0] if part[0] == "lost" else part[0])
        if kind == "symbol":
            name = re.split(r"::|\.", re.sub(r"#\d+$", "", str(change["name"])))[-1]
            return text(calls[name], f"calls to a name {name} that source does not resolve, and that can mean this one")
        if kind == "interface":
            return text(sum(not item["interface_type"] for name in ("endpoints", "unattributed") for item in self.graph[name]),
                        "endpoints whose interface source does not decide, and that can use this one")
        if kind in ("endpoint", "unattributed", "connection"):
            topic = str(change["name"]).split(" ", 1)[0]
            return text(sum(item["name"] is None and item["kind"] == topic for name in ("endpoints", "unattributed") for item in self.graph[name]),
                        f"{topic} endpoints whose name source does not decide, and that can be connected here")
        if kind in ("node", "instance", "launch-file"):
            return text(sum(not item["implementations"] for item in self.graph["instances"]),
                        "node instances from launch files without a known implementation, which can be related to this")
        return None

    def unresolved(self) -> dict[str, int]:
        """Count what source does not decide in the whole map. Each can hide a further step."""
        endpoints = [*self.graph["endpoints"], *self.graph["unattributed"]]
        return {"calls": sum(len(symbol["unresolved_calls"]) for symbol in self.graph["symbols"]),
                "endpoint names": sum(item["name"] is None for item in endpoints),
                "interface types": sum(not item["interface_type"] for item in endpoints),
                "endpoints without a known node": len(self.graph["unattributed"]),
                "node instances without a known implementation": sum(not item["implementations"] for item in self.graph["instances"])}

    def record(self) -> dict[str, object]:
        calls = Counter(call["name"] for symbol in self.graph["symbols"] for call in symbol["unresolved_calls"])
        self.changes.sort(key=lambda item: (GROUPS.index(item["group"]), item["entity"].startswith("launched"), item["entity"], item["name"], item["change"]))
        for change in self.changes:
            change["hidden"] = self.hidden(change, calls)
        names, relations = self.relations()
        for change in self.changes:
            change["part"] = self.number(change["part"]) if change["part"] else None
        return {"earlier": self.earlier["revision"], "notes": self.notes, "changes": self.changes, "marks": self.marks,
                "things": self.things, "relation_names": names, "relations": relations,
                "flows": {name: FLOWS[name] for name in names if name in FLOWS}, "unresolved": self.unresolved()}


def compare(graph: dict, earlier: dict, root: Path) -> dict[str, object]:
    """Return what changed since an earlier graph of this source, and what depends on the changed parts."""
    return Comparison(graph, earlier, root).record()
