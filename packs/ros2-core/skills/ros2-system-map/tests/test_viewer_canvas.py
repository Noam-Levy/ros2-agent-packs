"""The drawing in the generated page: boxes, connection lines, groups and legend."""

import copy
import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import build_static_map as builder  # noqa: E402


ROLES = {"topic": ("publisher", "subscriber"), "service": ("client", "server"), "action": ("client", "server")}


def graph_of(nodes, connections=(), unresolved=(), unattributed=()):
    """Build a graph from "package/Node" ids, (kind, name, source node, target node) and unresolved node ids."""
    evidence = {"path": "src/file.cpp", "line": 7}
    graph = {"schema_version": 3, "packages": sorted({node.split("/")[0] for node in nodes}),
             "nodes": [{"id": node, "name": node.split("/")[1], "package": node.split("/")[0], "evidence": evidence}
                       for node in nodes],
             "endpoints": [], "connections": [], "unattributed": list(unattributed)}

    def endpoint(node, kind, role, name, expression=None):
        item = {"id": f"{node}:{kind}:{role}:{name or expression}", "node": node, "kind": kind, "role": role,
                "name": name, "name_expression": expression or f'"{name}"', "interface": "Type", "evidence": evidence}
        if item not in graph["endpoints"]:
            graph["endpoints"].append(item)
        return item["id"]

    for kind, name, source, target in connections:
        roles = ROLES.get(kind, ("source", "target"))
        start, end = endpoint(source, kind, roles[0], name), endpoint(target, kind, roles[1], name)
        graph["connections"].append({"id": f"{start}->{end}", "kind": kind, "name": name, "source": start, "target": end})
    for node in unresolved:
        endpoint(node, "topic", "publisher", None, "topic_")
    return graph


class Canvas(HTMLParser):
    """Collect what is drawn: boxes with their position and lines with their path."""

    def __init__(self, page):
        super().__init__()
        self.boxes, self.lines, self.text = {}, [], {}
        self.view, self.current, self.legend, self.in_legend = None, None, "", False
        self.feed(page)

    def handle_starttag(self, tag, attributes):
        found = dict(attributes)
        if tag == "svg" and found.get("id") == "canvas":
            self.view = [float(value) for value in found["viewbox"].split()]
        if tag == "path" and "data-connections" in found:
            self.lines.append(found)
        elif "data-select" in found:
            self.current = (found["data-select"], found["data-key"])
        elif tag == "rect" and self.current and self.current not in self.boxes:
            self.boxes[self.current] = tuple(float(found[key]) for key in ("x", "y", "width", "height"))
        if found.get("id") == "legend":
            self.in_legend = True

    def handle_endtag(self, tag):
        if tag == "g":
            self.current = None
        if tag == "ul":
            self.in_legend = False

    def handle_data(self, data):
        if self.current:
            self.text[self.current] = self.text.get(self.current, "") + data
        if self.in_legend:
            self.legend += data


def overlap(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def points(path):
    """Sample a path of M, L and C commands."""
    numbers = [float(value) for value in re.findall(r"-?\d+(?:\.\d+)?", path)]
    commands = re.findall("[MLC]", path)
    x, y = numbers[:2]
    rest = numbers[2:]
    yield x, y
    for command in commands[1:]:
        size = 6 if command == "C" else 2
        part, rest = rest[:size], rest[size:]
        a, b, c = (part[:2], part[2:4], part[4:]) if command == "C" else ((x, y), part, part)
        for step in range(1, 21):
            t = step / 20
            yield tuple((1 - t) ** 3 * p + 3 * (1 - t) ** 2 * t * q + 3 * (1 - t) * t * t * r + t ** 3 * s
                        for p, q, r, s in zip((x, y), a, b, c))
        x, y = c


class CanvasTests(unittest.TestCase):
    def assert_readable(self, canvas):
        nodes = {key: box for key, box in canvas.boxes.items() if key[0] in ("node", "channel")}
        for key, (x, y, width, height) in canvas.boxes.items():
            self.assertTrue(x >= 0 and y >= 0 and x + width <= canvas.view[2] and y + height <= canvas.view[3], key)
        items = sorted(nodes.items())
        for i, (key, box) in enumerate(items):
            for other, second in items[i + 1:]:
                self.assertFalse(overlap(box, second), (key, other))
        for line in canvas.lines:
            for key, (x, y, width, height) in items:
                self.assertFalse(any(x + 1 < px < x + width - 1 and y < py < y + height
                                     for px, py in points(line["d"])), (line, key))

    def test_lines_do_not_cross_boxes(self):
        canvas = Canvas(builder.render(graph_of(
            ["p/A", "p/B", "p/C", "p/D", "p/E", "q/Alone"],
            [("topic", "/ab", "p/A", "p/B"), ("topic", "/bc", "p/B", "p/C"), ("topic", "/cd", "p/C", "p/D"),
             ("topic", "/ad", "p/A", "p/D"), ("topic", "/da", "p/D", "p/A"), ("topic", "/ea", "p/E", "p/A"),
             ("topic", "/ed", "p/E", "p/D")])))
        self.assertEqual(len([key for key in canvas.boxes if key[0] == "node"]), 6)
        self.assertEqual(len(canvas.lines), 14)
        self.assert_readable(canvas)

    def test_shared_topic_is_drawn_once(self):
        nodes = [f"p/{name}" for name in ("P1", "P2", "P3", "S1", "S2", "S3")]
        canvas = Canvas(builder.render(graph_of(
            nodes, [("topic", "/scan", p, s) for p in nodes[:3] for s in nodes[3:]])))
        self.assertEqual([key for key in canvas.boxes if key[0] == "channel"], [("channel", "topic /scan")])
        self.assertEqual(len(canvas.lines), 6)
        self.assert_readable(canvas)

    def test_a_node_that_publishes_and_subscribes_has_two_separate_lines(self):
        canvas = Canvas(builder.render(graph_of(
            ["p/A", "p/B"], [("topic", "/sync", "p/A", "p/B"), ("topic", "/sync", "p/B", "p/A")])))
        self.assertEqual(len({line["d"] for line in canvas.lines}), 4)
        self.assert_readable(canvas)

    def test_nodes_without_connections_are_grouped_by_package(self):
        many = [f"big/N{i:02}" for i in range(60)]
        canvas = Canvas(builder.render(graph_of([*many, "small/One", "small/Pub", "small/Sub"],
                                                [("topic", "/t", "small/Pub", "small/Sub")])))
        self.assert_readable(canvas)
        frame = canvas.boxes[("package", "big")]
        for node in many:
            x, y, width, height = canvas.boxes[("node", node)]
            self.assertTrue(frame[0] < x and frame[1] < y and x + width < frame[0] + frame[2]
                            and y + height < frame[1] + frame[3])
        self.assertFalse(overlap(frame, canvas.boxes[("package", "small")]))
        self.assertFalse(overlap(canvas.boxes[("package", "small")], canvas.boxes[("node", "small/Pub")]))
        self.assertLess(canvas.view[3], canvas.view[2] * 2)

    def test_unresolved_count_is_on_the_node(self):
        canvas = Canvas(builder.render(graph_of(["p/A", "p/B"], unresolved=["p/A"])))
        self.assertIn("1 unresolved", canvas.text[("node", "p/A")])
        self.assertNotIn("unresolved", canvas.text[("node", "p/B")])

    def test_legend_lists_only_the_kinds_that_are_present(self):
        nodes = ["p/A", "p/B"]
        topic = Canvas(builder.render(graph_of(nodes, [("topic", "/t", *nodes)]))).legend
        self.assertIn("publisher → subscriber", topic)
        self.assertNotIn("client → server", topic)
        mixed = Canvas(builder.render(graph_of(nodes, [("service", "/s", *nodes), ("action", "/a", *nodes),
                                                       ("new<kind>", "/n", *nodes)]))).legend
        self.assertNotIn("Topic", mixed)
        for text in ("Service", "Action", "client → server", "New<kind>"):
            self.assertIn(text, mixed)

    def test_drawing_does_not_depend_on_descriptions_or_input_order(self):
        graph = graph_of(["p/A", "p/B", "q/C"], [("topic", "/t", "p/A", "p/B"), ("topic", "/u", "p/B", "q/C")])
        described = copy.deepcopy(graph)
        for item in [*described["nodes"], *described["endpoints"], *described["connections"]]:
            item["description"] = "A long model-generated text. " * 20
        described["nodes"].reverse()
        described["endpoints"].reverse()
        first, second = Canvas(builder.render(graph)), Canvas(builder.render(described))
        self.assertEqual((first.view, first.boxes, first.lines), (second.view, second.boxes, second.lines))

    def test_empty_graph_renders(self):
        self.assertIsNotNone(Canvas(builder.render(graph_of([]))).view)

    def test_names_from_source_are_escaped(self):
        page = builder.render(graph_of(["p/A", "p/B"], [("topic", '/<img src=x onerror="x">', "p/A", "p/B")]))
        self.assertNotIn("<img", page)

    def test_page_makes_no_request(self):
        page = builder.render(graph_of(["p/A"]))
        self.assertIsNone(re.search(r"https?://|<link|<script[^>]+src|@import|url\((?!#)|\bfetch\(", page))


if __name__ == "__main__":
    unittest.main()
