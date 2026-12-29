"""Read the graph in a system map page, and look up names and paths in one of its views."""

from __future__ import annotations

import heapq
import json
import re
from collections import deque
from pathlib import Path
from typing import Iterable


OUT = {"publisher", "client"}
NO_MATCH = 9
MAX_STEPS = 20000  # partial paths; a graph where every node talks to every other one has too many


class QueryError(Exception):
    """The question cannot be answered; the text says why and what to ask instead."""


def read_graph(page: Path) -> dict:
    try:
        text = page.read_text(encoding="utf-8")
    except (OSError, ValueError) as error:
        raise QueryError(f"cannot read {page}: {error}") from error
    found = re.search(r'<script id="graph-data" type="application/json">(.*?)</script>', text, re.DOTALL)
    try:
        graph = json.loads(found.group(1)) if found else None
    except (ValueError, RecursionError):
        graph = None
    if not isinstance(graph, dict) or graph.get("schema_version") != 3 or "launch_views" not in graph:
        raise QueryError(f"{page} is not a system map page of this version; generate it again")
    return graph


def topic_name(name: str) -> str:
    return name if name.startswith(("/", "~")) else f"/{name}"


def best_matches(query: str, items: Iterable[tuple[list, dict]]) -> tuple[int, list[dict]]:
    """Return (how loose the match is, the items) for the closest kind of match; 0 is an exact name."""
    def last(text: str) -> str:
        return re.split(r"::|[/.]", text.partition("@")[0])[-1]

    def plain(text: str) -> str:
        return re.sub(r"[\W_]", "", text).lower()

    tests = [lambda key: key == query or topic_name(key) == topic_name(query),
             lambda key: last(key) == query or key.endswith(("/" + query, "::" + query, "." + query)),
             lambda key: bool(plain(query)) and plain(last(key)) == plain(query),
             lambda key: bool(plain(query)) and plain(query) in plain(key)]
    items = list(items)
    for level, test in enumerate(tests):
        if found := [item for keys, item in items if any(test(str(key)) for key in keys if key)]:
            return level, found
    return NO_MATCH, []


class View:
    """The source view, or one launch view, with the same form for both."""

    def __init__(self, graph: dict, record: dict | None) -> None:
        self.is_source, self.id = record is None, "source" if record is None else str(record["id"])
        sources = {item["id"]: item for item in graph["endpoints"]}
        if record is None:
            self.nodes = {item["id"]: {**item, "label": item["id"], "implementation": item["id"], "starts": True} for item in graph["nodes"]}
            self.endpoints = {item["id"]: item for item in graph["endpoints"]}
            self.unattributed = graph["unattributed"]
            self.connections = graph["connections"]
        else:
            self.nodes = {item["id"]: {**item, "label": item["name"] or f"{item['expression']}"} for item in record["nodes"]}
            self.endpoints = {item["id"]: {**sources[item["source"]], **item, "name_expression": item["expression"]}
                              for item in record["endpoints"]}
            self.unattributed = []
            self.connections = record["connections"]
        self.of_node: dict[str, list[dict]] = {}
        for item in self.endpoints.values():
            self.of_node.setdefault(item["node"], []).append(item)
        self.links: dict[str, list[dict]] = {}
        for item in self.connections:
            self.links.setdefault(item["source"], []).append(item)
            self.links.setdefault(item["target"], []).append(item)

    def active(self, node: str) -> bool:
        return self.nodes[node]["starts"] is not False

    def find_nodes(self, query: str) -> tuple[int, list[dict]]:
        found = [item for item in self.nodes.values() if item["id"] == query]
        return (0, found) if found else best_matches(query, (
            ([item["name"] if not self.is_source else None, item["label"], item["implementation"]], item) for item in self.nodes.values()))

    def find_topics(self, query: str) -> tuple[int, list[str]]:
        names = sorted({topic_name(item["name"]) for item in [*self.endpoints.values(), *self.unattributed] if item["name"]})
        level, found = best_matches(query, (([name], {"name": name}) for name in names))
        return level, [item["name"] for item in found]

    def users(self, name: str) -> list[dict]:
        """Return the endpoints with a name, without the nodes that do not start."""
        return [item for item in [*self.endpoints.values(), *self.unattributed] if item["name"] and topic_name(item["name"]) == name
                and ("node" not in item or self.active(item["node"]))]


class Code:
    """What happens between a callback and the places that send."""

    def __init__(self, graph: dict) -> None:
        self.symbols = {item["id"]: item for item in graph["symbols"]}

    def link(self, received: dict, sent: dict) -> tuple[list[dict] | None, str]:
        """Return the functions from a callback to a place that sends and that place, or None with the reason."""
        callbacks, places = received.get("callbacks") or [], sent.get("sent_at") or []
        if not callbacks:
            return None, "the source does not show which function receives the data"
        if not places:
            return None, "the source does not show which function sends the data"
        targets = {item["symbol"]: item for item in reversed(places)}
        for callback in callbacks:
            first = {"symbol": callback["symbol"], "evidence": callback["evidence"]}
            pending, seen = deque([[first]]), {callback["symbol"]}
            while pending:
                chain = pending.popleft()
                current = chain[-1]["symbol"]
                if current in targets:
                    return [*chain, targets[current]], ""
                symbol = self.symbols.get(current, callback)  # a lambda is no symbol; only the callback itself can be one here
                calls = [name for name in symbol["calls"] if name not in symbol.get("deferred_calls", ())]
                for name in calls:
                    if name not in seen:
                        seen.add(name)
                        pending.append([*chain, {"symbol": name, "evidence": self.symbols[name]["evidence"]}])
        return None, "no chain of calls was found from the callback to a place that sends"


class Paths:
    """Search for paths that follow the data: publisher to subscriber, client to server."""

    def __init__(self, view: View, code: Code, with_broken: bool) -> None:
        """Broken connections are left out when `with_broken` is false."""
        self.view, self.code = view, code
        self.edges: dict[str, dict[tuple, list[dict]]] = {}
        self.known: dict[tuple, tuple] = {}
        for item in view.connections:
            if is_broken(item) and not with_broken:
                continue
            source, target = view.endpoints[item["source"]]["node"], view.endpoints[item["target"]]["node"]
            self.edges.setdefault(source, {}).setdefault((target, item["kind"], item["name"]), []).append(item)

    def ends(self, item: str, is_node: bool, roles: set[str]) -> dict[str, list[dict]]:
        """Return the nodes where a path can start or end, each with its endpoints on the topic."""
        if is_node:
            return {item: []}
        found: dict[str, list[dict]] = {}
        for endpoint in self.view.users(item):
            if endpoint["role"] in roles and "node" in endpoint:
                found.setdefault(endpoint["node"], []).append(endpoint)
        return found

    def reach(self, start: Iterable[str], backward: bool = False) -> dict[str, int]:
        """Return the number of connections from (or to) the nearest start for each node that can be reached."""
        edges: dict[str, set[str]] = {}
        for source, targets in self.edges.items():
            for target, *_ in targets:
                edges.setdefault(target if backward else source, set()).add(source if backward else target)
        found = {item: 0 for item in start}
        pending = deque(found)
        while pending:
            current = pending.popleft()
            for item in sorted(edges.get(current, ())):
                if item not in found:
                    found[item] = found[current] + 1
                    pending.append(item)
        return found

    def inside(self, received: list[dict], sent: list[dict]) -> tuple[dict, dict, list[dict] | None, str]:
        """Return the pair of endpoints of one node that is best linked, with the link."""
        key = tuple(item["id"] for item in received), tuple(item["id"] for item in sent)
        if key not in self.known:
            links = [(first, second, *self.code.link(first, second)) for first in received for second in sent]
            self.known[key] = next((item for item in links if item[2]), links[0])
        return self.known[key]

    def endpoints_at(self, links: list[dict], end: str) -> list[dict]:
        return list({item[end]: self.view.endpoints[item[end]] for item in links}.values())

    def search(self, start: dict[str, list[dict]], end: dict[str, list[dict]], limit: int) -> tuple[list[tuple], bool]:
        """Return the best paths, and whether there can be more. No path visits a node twice, but it can return to its start.

        A path is (nodes, [links between them]). Short paths are first, then paths with few assumed steps.
        """
        distance, found, steps = self.reach(end, True), [], 0
        is_loop = any(node in end and not start[node] and not end[node] for node in start)
        heap = [(distance[node], 0, (node,), ()) for node in start if node in distance]
        heapq.heapify(heap)
        while heap:
            _, assumed, nodes, keys = heapq.heappop(heap)
            node, steps = nodes[-1], steps + 1
            if steps > MAX_STEPS:
                return found, True
            if keys and keys[-1] is None:
                if len(found) == limit:
                    return found, True
                found.append((nodes, [self.edges[nodes[i]][key] for i, key in enumerate(keys[:-1])]))
                continue
            received = self.endpoints_at(self.edges[nodes[-2]][keys[-1]], "target") if keys else start[node]
            if node in end and (keys or not is_loop):
                last = received and end[node] and self.inside(received, end[node])[2] is None
                heapq.heappush(heap, (len(keys), assumed + bool(last), nodes, (*keys, None)))
                if not end[node]:
                    continue
            for key, links in sorted(self.edges.get(node, {}).items()):
                target = key[0]
                if target not in distance or target in nodes and not (is_loop and target == nodes[0]):
                    continue
                guess = bool(received) and self.inside(received, self.endpoints_at(links, "source"))[2] is None
                heapq.heappush(heap, (len(keys) + 1 + distance[target], assumed + guess, (*nodes, target), (*keys, key)))
        return found, False


def is_broken(connection: dict) -> bool:
    return any(item["level"] == "error" for item in connection.get("findings", ()))
