"""Render a system map graph as one self-contained HTML page."""

from __future__ import annotations

import html
import json
import math
from collections import Counter
from pathlib import Path

from layout import CHANNEL, NODE, Box, Item, groups, layered, page_width, shelves
from runtime_page import STATES, layer_legend, layer_switch, observed_drawing, overlay_drawing


RENDERER_VERSION = "2.6.0"
# The kinds with their own style in viewer.css, and the roles at the two ends of a connection.
KINDS = {"topic": "publisher → subscriber", "service": "client → server", "action": "client → server"}
MARGIN, HEADING, FRAME_PADDING = 32, 44, 14
NODE_HEIGHT, CHANNEL_HEIGHT = 52, 30
MAX_CHARACTERS = 38


def quote(value: object) -> str:
    return html.escape(str(value), quote=True)


def shorten(text: str) -> str:
    """Keep the start and the end, because long names in one package often start alike."""
    half = (MAX_CHARACTERS - 1) // 2
    return text if len(text) <= MAX_CHARACTERS else f"{text[:half]}…{text[-half:]}"


def counted(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def title(kind: str) -> str:
    return kind[:1].upper() + kind[1:]


def style(kind: str) -> str:
    return kind if kind in KINDS else "other"


def control(kind: str, key: object, label: str, classes: str, content: str) -> str:
    return (f'<g class="{classes}" role="button" tabindex="0" data-select="{kind}" data-key="{quote(key)}" '
            f'aria-label="{quote(label)}"><title>{quote(label)}</title>{content}</g>')


def launched(view: dict[str, object], graph: dict[str, object]) -> dict[str, object]:
    """Return a launch view as a graph to draw: a box for each node that the launch file starts."""
    known = {node["id"]: node for node in graph["nodes"]}
    nodes = []
    for item in view["nodes"]:
        implementation = known.get(item["implementation"])
        texts = [str((item[key] or {}).get("expression", "?")) for key in ("package", "target")]
        package = implementation["package"] if implementation else texts[0]
        state = {True: "", False: "not started by default", None: "conditional"}[item["starts"]]
        nodes.append({"id": item["id"], "name": item["name"] or item["expression"], "package": package, "kind": "launched",
                      "runs": item["implementation"] or "/".join(texts), "starts": item["starts"],
                      "external": implementation.get("external") if implementation else package not in graph["packages"],
                      "notes": list(filter(None, [state, "" if item["name"] else "name unresolved",
                                                  "" if implementation else "no known implementation"]))})
    return {"nodes": sorted(nodes, key=lambda node: (node["name"], node["id"])), "endpoints": view["endpoints"],
            "connections": view["connections"]}


def rectangle(box: Box, radius: float) -> str:
    return f'<rect x="{box.x:g}" y="{box.y:g}" width="{box.width:g}" height="{box.height:g}" rx="{radius:g}"/>'


def path_data(points: list[tuple[float, float]]) -> str:
    """Return curves between columns, and straight parts where the line goes through a column."""
    (x, y), *rest = points
    parts = [f"M {x:g} {y:g}"]
    for next_x, next_y in rest:
        if y == next_y:
            parts.append(f"L {next_x:g} {next_y:g}")
        else:
            middle = (x + next_x) / 2
            parts.append(f"C {middle:g} {y:g}, {middle:g} {next_y:g}, {next_x:g} {next_y:g}")
        x, y = next_x, next_y
    return " ".join(parts)


class Canvas:
    """Collect the drawing of one graph."""

    def __init__(self, graph: dict[str, object]) -> None:
        self.nodes = {str(node["id"]): node for node in graph["nodes"]}
        self.conditional = [bool(connection.get("conditional")) for connection in graph["connections"]]
        self.unresolved = Counter(str(e["node"]) for e in graph["endpoints"] if e["name"] is None)
        self.endpoints = Counter(str(e["node"]) for e in graph["endpoints"])
        owner = {str(e["id"]): str(e["node"]) for e in graph["endpoints"]}
        states = {str(e["id"]): e.get("state", "both") for e in graph["endpoints"]}
        self.links: dict[tuple[Item, Item], list[int]] = {}
        # Whether the endpoints at the node end of a line are in both layers of an overlay.
        self.layers: dict[tuple, set[str]] = {}
        for number, connection in enumerate(graph["connections"]):
            channel = (CHANNEL, str(connection["kind"]), str(connection["name"]))
            source, target = ((NODE, owner[str(connection[end])]) for end in ("source", "target"))
            self.links.setdefault((source, channel), []).append(number)
            self.links.setdefault((channel, target), []).append(number)
            for link, end in (((source, channel), "source"), ((channel, target), "target")):
                for key in (link, channel):
                    self.layers.setdefault(key, set()).add(states[str(connection[end])])
        self.kinds = sorted({channel[1] for link in self.links for channel in link if channel[0] == CHANNEL},
                            key=lambda kind: (list(KINDS).index(kind) if kind in KINDS else len(KINDS), kind))
        self.findings: dict[Item, Counter[str]] = {}
        for connection in graph["connections"]:
            channel = (CHANNEL, str(connection["kind"]), str(connection["name"]))
            self.findings.setdefault(channel, Counter()).update(str(item["level"]) for item in connection.get("findings", []))
        self.lines: list[str] = []
        self.items: list[str] = []
        self.width = self.height = 0.0
        self.draw()

    def note(self, node_id: str) -> str:
        missing = self.unresolved[node_id]
        return ", ".join([*self.nodes[node_id].get("notes", ()), *([f"{missing} unresolved"] if missing else [])])

    def finding_note(self, channel: Item) -> str:
        counts = self.findings[channel]
        layers = self.layers[channel]
        layer = [STATES[state] for state in layers if len(layers) == 1 and state in STATES]
        return ", ".join([*layer, *(counted(counts[level], level) for level in ("error", "warning") if counts[level])])

    def subtitle(self, node_id: str, connected: bool) -> str:
        node = self.nodes[node_id]
        if "runs" in node:
            return str(node["runs"])
        text = str(node["package"]) if connected else counted(self.endpoints[node_id], "endpoint")
        return " · ".join([text, *(["external"] if node.get("external") else []), *([str(node["file"])] if node.get("file") else [])])

    def size(self, item: Item, connected: bool = True) -> tuple[float, float]:
        if item[0] == CHANNEL:
            note = self.finding_note(item)
            return max(120, 58 + 7.3 * len(shorten(item[2]) + (f" · {note}" if note else ""))), CHANNEL_HEIGHT
        subtitle = shorten(self.subtitle(item[1], connected)) + self.note(item[1])
        return max(170, 30 + 8 * len(shorten(str(self.nodes[item[1]]["name"]))), 48 + 6.7 * len(subtitle)), NODE_HEIGHT

    def node(self, node_id: str, box: Box, connected: bool) -> str:
        node, note = self.nodes[node_id], self.note(node_id)
        warning = f'<tspan class="warn"> · {quote(note)}</tspan>' if note else ""
        label = ", ".join(filter(None, (f"Node {node['name']}", node.get("file"), node.get("runs") or f"package {node['package']}",
                                        "external" if node.get("external") else "", note)))
        classes = ["node", *(["external"] if node.get("external") else []), *{None: ["conditional"], False: ["off"]}.get(node.get("starts", True), []),
                   *([f"layer-{node['state']}"] if node.get("state") in STATES else [])]
        return control(node.get("kind", "node"), node_id, label, " ".join(classes), rectangle(box, 8)
                       + f'<text x="{box.x + 14:g}" y="{box.y + 22:g}">{quote(shorten(str(node["name"])))}</text>'
                       f'<text class="sub" x="{box.x + 14:g}" y="{box.y + 40:g}">'
                       f'{quote(shorten(self.subtitle(node_id, connected)))}{warning}</text>')

    def channel(self, kind: str, name: str, box: Box) -> str:
        middle = box.y + box.height / 2
        note = self.finding_note((CHANNEL, kind, name))
        warning = f'<tspan class="{"error" if "error" in note else "warn"}"> · {quote(note)}</tspan>' if note else ""
        radius = {"topic": box.height / 2, "service": 3}.get(kind, 9)
        return control("channel", f"{kind} {name}", f"{title(kind)} {name}" + (f", {note}" if note else ""), f"channel kind-{style(kind)}",
                       rectangle(box, radius)
                       + f'<text class="tag" x="{box.x + 13:g}" y="{middle + 4:g}">{quote(kind[:1].upper())}</text>'
                       f'<text x="{box.x + 30:g}" y="{middle + 4:g}">{quote(shorten(name))}{warning}</text>')

    def line(self, link: tuple[Item, Item], points: list[tuple[float, float]]) -> str:
        numbers = self.links[link]
        kind, name = next(item for item in link if item[0] == CHANNEL)[1:]
        # A line that several connections share selects their topic, service or action.
        select, key = ("connection", numbers[0]) if len(numbers) == 1 else ("channel", f"{kind} {name}")
        data = path_data(points)
        classes = f"line kind-{style(kind)}" + (" conditional" if all(self.conditional[number] for number in numbers) else "")
        if "both" not in (layers := self.layers[link]):
            classes += f" layer-{min(layers)}"
        return (f'<g class="{classes}"><path class="hit" d="{data}" data-select="{select}" '
                f'data-key="{quote(key)}"/><path class="edge" data-connections="{" ".join(map(str, numbers))}" d="{data}" '
                f'marker-end="url(#arrow-{style(kind)})"/></g>')

    def heading(self, text: str, y: float) -> None:
        self.items.append(f'<text class="heading" x="{MARGIN}" y="{y + 18:g}">{quote(text)}</text>')

    def draw(self) -> None:
        drawings = [layered(group, {item: self.size(item) for link in group for item in link})
                    for group in groups(list(self.links))]
        connected = {item[1] for link in self.links for item in link if item[0] == NODE}
        alone = [node_id for node_id in self.nodes if node_id not in connected]
        off = [node_id for node_id in alone if self.nodes[node_id].get("starts") is False]
        sections = [("Nodes without connections", self.frames([node_id for node_id in alone if node_id not in off])),
                    ("Nodes that the default arguments do not start", self.frames(off))]
        sizes = [(drawing.width, drawing.height) for drawing in drawings]
        width = page_width([*sizes, *(size for _, frames in sections for _, size, _ in frames)])
        y = float(MARGIN)
        if drawings:
            self.heading(f"Connected nodes ({len(connected)})", y)
            y += HEADING
            for drawing, position in zip(drawings, shelves(sizes, width, 72)):
                self.add(drawing, position[0] + MARGIN, position[1] + y)
            y = self.height + 40
        for text, frames in sections:
            if not frames:
                continue
            self.heading(f"{text} ({sum(len(boxes) for *_, boxes in frames)}), by package", y)
            y += HEADING
            for (package, size, boxes), position in zip(frames, shelves([size for _, size, _ in frames], width, 20)):
                self.add_frame(package, Box(position[0] + MARGIN, position[1] + y, *size), boxes)
            y = self.height + 40
        self.width, self.height = max(self.width, 480) + MARGIN, max(self.height, 160) + MARGIN

    def grow(self, box: Box) -> None:
        self.width, self.height = max(self.width, box.x + box.width), max(self.height, box.y + box.height)

    def add(self, drawing, x: float, y: float) -> None:
        for link, points in drawing.lines.items():
            self.lines.append(self.line(link, [(px + x, py + y) for px, py in points]))
        for item, box in drawing.boxes.items():
            box = box.moved(x, y)
            self.items.append(self.node(item[1], box, True) if item[0] == NODE else self.channel(*item[1:], box))
            self.grow(box)

    def frames(self, node_ids: list[str]) -> list[tuple[str, tuple[float, float], dict[str, Box]]]:
        members: dict[str, list[str]] = {}
        for node_id in node_ids:
            members.setdefault(str(self.nodes[node_id]["package"]), []).append(node_id)
        return sorted((self.frame(package, ids) for package, ids in members.items()), key=lambda frame: (-frame[1][1], frame[0]))

    def frame(self, package: str, ids: list[str]) -> tuple[str, tuple[float, float], dict[str, Box]]:
        """Place the nodes of one package in a grid that is not much higher than wide."""
        columns = math.ceil(len(ids) / 8)
        width = max(self.size((NODE, node_id), False)[0] for node_id in ids)
        width = max(width, (30 + 7.9 * len(shorten(package)) - FRAME_PADDING) / columns)
        boxes = {node_id: Box(FRAME_PADDING + i % columns * (width + 10), 36 + i // columns * (NODE_HEIGHT + 8),
                              width, NODE_HEIGHT) for i, node_id in enumerate(ids)}
        last = list(boxes.values())
        return package, (max(box.x for box in last) + width + FRAME_PADDING, last[-1].y + NODE_HEIGHT + FRAME_PADDING), boxes

    def add_frame(self, package: str, frame: Box, boxes: dict[str, Box]) -> None:
        content = (rectangle(frame, 12)
                   + f'<text x="{frame.x + FRAME_PADDING:g}" y="{frame.y + 24:g}">{quote(shorten(package))}</text>')
        # Observed nodes have no package to select.
        self.items.append(f'<g class="package">{content}</g>' if self.nodes[next(iter(boxes))].get("kind") == "observed" else
                          control("package", package, f"Package {package}", "package", content))
        self.items.extend(self.node(node_id, box.moved(frame.x, frame.y), False) for node_id, box in boxes.items())
        self.grow(frame)

    def svg(self, attributes: str) -> str:
        return (f'<svg {attributes} viewBox="0 0 {math.ceil(self.width)} {math.ceil(self.height)}">'
                f'{"".join(self.lines)}{"".join(self.items)}</svg>')


def arrows(kinds: list[str]) -> str:
    """Return the arrow ends that the legend and every drawing use."""
    markers = "".join(f'<marker id="arrow-{name}" class="kind-{name}" markerUnits="userSpaceOnUse" markerWidth="9" '
                      'markerHeight="8" refX="9" refY="4" orient="auto"><path d="M0,0 L9,4 L0,8 z"/></marker>'
                      for name in dict.fromkeys(map(style, kinds)))
    return f'<svg class="arrows" aria-hidden="true"><defs>{markers}</defs></svg>'


def legend(canvases: list[Canvas], kinds: list[str]) -> str:
    rows = ['<li><svg viewBox="0 0 44 16" aria-hidden="true"><g class="node"><rect x="8" y="1" width="28" height="14" '
            'rx="4"/></g></svg>Node</li>']
    rows += [f'<li><svg viewBox="0 0 44 16" aria-hidden="true"><g class="line kind-{style(kind)}"><path class="edge" '
             f'd="M 0 8 L 44 8" marker-end="url(#arrow-{style(kind)})"/></g></svg>{quote(title(kind))}: '
             f'{KINDS.get(kind, "source → target")}</li>' for kind in kinds]
    if any(canvas.unresolved for canvas in canvases):
        rows.append('<li><span class="warn">unresolved</span>name not known from source</li>')
    return "".join(rows)


def view_switch(graph: dict[str, object]) -> str:
    """Return the control that switches between the source view and the launch views."""
    if not graph.get("launch_views"):
        return ""
    names = Counter(str(view["id"]).rsplit("/", 1)[-1] for view in graph["launch_views"])
    grouped = ""
    for label, is_included in (("Not included by another launch file", False), ("Included by another launch file", True)):
        options = []
        for view in graph["launch_views"]:
            name = str(view["id"]).rsplit("/", 1)[-1]
            count = sum(node["starts"] is not False for node in view["nodes"])
            if view["is_included"] is is_included:
                options.append(f'<option value="{quote(view["id"])}">{quote(name if names[name] == 1 else view["id"])} ({counted(count, "node")})</option>')
        grouped += f'<optgroup label="{label}">{"".join(options)}</optgroup>' if options else ""
    return ('<label class="view">View <select id="view"><option value="">Source: all node implementations</option>'
            f'{grouped}</select></label>\n')


def render(graph: dict[str, object]) -> str:
    canvas = Canvas({**graph, "nodes": sorted(graph["nodes"], key=lambda node: str(node["id"]))})
    views = {str(view["id"]): Canvas(launched(view, graph)) for view in graph.get("launch_views", ())}
    if runtime := graph.get("runtime"):
        views["runtime:"] = Canvas(observed_drawing(runtime))
        views.update({f"both:{view['id']}": Canvas(overlay_drawing(launched(view, graph), view, runtime)) for view in graph["launch_views"]})
    canvases = [canvas, *views.values()]
    kinds = sorted({kind for item in canvases for kind in item.kinds},
                   key=lambda kind: (list(KINDS).index(kind) if kind in KINDS else len(KINDS), kind))
    drawings = "".join(item.svg(f'data-view="{quote(name)}"') for name, item in views.items())
    assets = Path(__file__).parent
    css, changes, script, runtime_script = (
        (assets / name).read_text(encoding="utf-8") for name in ("viewer.css", "changes.js", "viewer.js", "runtime.js"))
    missing = len(graph["unattributed"])
    unattributed = (f'<button type="button" data-select="unattributed" data-key="">{counted(missing, "endpoint")} '
                    'without a known node</button>') if missing else ""
    tabs = "".join(f'<button type="button" data-select="{view}" data-key="">{label}</button>'
                    for view, key, label in (("changes", "comparison", "Changes"), ("launch", "launch_files", "Launch files"), ("code", "symbols", "Code"),
                                             ("external", "external_packages", "External packages"))
                    if graph.get(key))
    marks = ('<li><span class="sign">+ added</span><span class="sign">± changed</span>since the earlier map</li>'
             if graph.get("comparison") else "")
    graph_json = json.dumps(graph, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ROS 2 system map</title>
<style>
{css}</style></head>
<body>
<header>
<h1>ROS 2 system map</h1>
{view_switch(graph)}{layer_switch(runtime)}<div class="search" role="search">
<input id="search" type="search" placeholder="Search nodes, topics, launch files, code" aria-label="Search nodes, packages, topics, services, actions, launch files, functions and classes" autocomplete="off" spellcheck="false" aria-controls="results">
<div id="results" hidden></div>
</div>
<a class="skip" href="#details">Skip to details</a>
</header>
<main>
<section aria-label="Graph canvas">
<div id="stage">{canvas.svg('id="canvas" tabindex="0" role="group" aria-label="ROS 2 graph, arrow keys pan"')}</div>
<div class="bar">
<div class="controls" role="group" aria-label="View">
<button type="button" id="zoom-out" aria-label="Zoom out" title="Zoom out (−)">−</button>
<button type="button" id="zoom-in" aria-label="Zoom in" title="Zoom in (+)">+</button>
<button type="button" id="fit" title="Show the whole graph (0)">Fit</button>
<button type="button" id="focus" title="Show the selection (F)" disabled>Focus</button>
</div>
{arrows(kinds)}<ul id="legend" aria-label="Legend">{legend(canvases, kinds)}{marks}{layer_legend(runtime)}</ul>
<details id="help"><summary>Help</summary><div><p>Drag to pan. Scroll or pinch to zoom.</p>
<p>On the canvas: <kbd>Tab</kbd> next box, <kbd>Enter</kbd> select, arrows pan, <kbd>+</kbd> <kbd>−</kbd> zoom, <kbd>0</kbd> fit, <kbd>F</kbd> focus on the selection, <kbd>D</kbd> details, <kbd>Esc</kbd> clear.</p></div></details>
</div>
</section>
<aside aria-label="Details">
<nav aria-label="Details views"><button type="button" data-select="overview" data-key="">Overview</button>{tabs}{unattributed}</nav>
<div id="details" tabindex="-1"></div>
</aside>
</main>
<p id="status" role="status"></p>
<template id="drawings">{drawings}</template>
<script id="graph-data" type="application/json">{graph_json}</script>
<script>
{changes}</script>
<script>
{script}{runtime_script}</script>
</body></html>
'''
