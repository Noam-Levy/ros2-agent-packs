#!/usr/bin/env python3
"""Build a small, deterministic, offline ROS 2 topic map from source files."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
from pathlib import Path


CPP_NODE = re.compile(r"class\s+(\w+)\s*:\s*public\s+(?:rclcpp::)?Node\b")
PY_NODE = re.compile(r"class\s+(\w+)\s*\([^\n)]*(?:Node|rclpy\.node\.Node)")
CPP_ENDPOINT = re.compile(
    r"(?:create_publisher|create_subscription)\s*<\s*([^>]+)\s*>\s*\(\s*[\"']([^\"']+)[\"']",
    re.DOTALL,
)
PY_ENDPOINT = re.compile(
    r"create_(publisher|subscription)\s*\(\s*([\w.]+)\s*,\s*[\"']([^\"']+)[\"']",
    re.DOTALL,
)


def package_for(path: Path, root: Path) -> str:
    for parent in (path.parent, *path.parents):
        manifest = parent / "package.xml"
        if manifest.is_file():
            match = re.search(r"<name>\s*([^<]+)\s*</name>", manifest.read_text(errors="replace"))
            if match:
                return match.group(1).strip()
        if parent == root:
            break
    return "(unpackaged)"


def evidence(path: Path, root: Path, line: int) -> dict[str, object]:
    return {"path": path.relative_to(root).as_posix(), "line": line}


def find_line(source: str, offset: int) -> int:
    return source.count("\n", 0, offset) + 1


def extract(root: Path) -> dict[str, object]:
    nodes: dict[str, dict[str, object]] = {}
    endpoints: list[dict[str, object]] = []
    packages: set[str] = set()
    files = sorted(
        (p for p in root.rglob("*") if p.is_file() and p.suffix in {".cpp", ".cc", ".cxx", ".hpp", ".h", ".py"}),
        key=lambda p: p.relative_to(root).as_posix(),
    )
    for path in files:
        source = path.read_text(errors="replace")
        relative = path.relative_to(root).as_posix()
        package = package_for(path, root)
        packages.add(package)
        classes = list(CPP_NODE.finditer(source)) if path.suffix != ".py" else list(PY_NODE.finditer(source))
        if not classes:
            continue
        for match in classes:
            name = match.group(1)
            node_id = f"{package}/{name}"
            nodes[node_id] = {"id": node_id, "name": name, "package": package,
                              "evidence": evidence(path, root, find_line(source, match.start()))}
        default_node = classes[0].group(1)
        patterns = []
        if path.suffix == ".py":
            patterns = [(PY_ENDPOINT, "python")]
        else:
            patterns = [(CPP_ENDPOINT, "cpp")]
        for pattern, language in patterns:
            for match in pattern.finditer(source):
                if language == "python":
                    role, interface, topic = match.groups()
                    role = "publisher" if role == "publisher" else "subscriber"
                else:
                    interface, topic = match.groups()
                    role = "publisher" if "create_publisher" in match.group(0) else "subscriber"
                endpoints.append({"id": f"{package}/{default_node}:{role}:{topic}:{find_line(source, match.start())}",
                                  "node": f"{package}/{default_node}", "role": role, "topic": topic,
                                  "interface": interface.strip(),
                                  "evidence": evidence(path, root, find_line(source, match.start()))})

    topics: dict[str, list[dict[str, object]]] = {}
    for endpoint in endpoints:
        topics.setdefault(str(endpoint["topic"]), []).append(endpoint)
    connections = []
    for topic, topic_endpoints in sorted(topics.items()):
        pubs = [e for e in topic_endpoints if e["role"] == "publisher"]
        subs = [e for e in topic_endpoints if e["role"] == "subscriber"]
        for pub in pubs:
            for sub in subs:
                if pub["node"] != sub["node"]:
                    connections.append({"id": f"{pub['id']}->{sub['id']}", "topic": topic,
                                        "publisher": pub["id"], "subscriber": sub["id"]})
    return {"schema_version": 1, "packages": sorted(packages), "nodes": sorted(nodes.values(), key=lambda n: str(n["id"])),
            "endpoints": sorted(endpoints, key=lambda e: str(e["id"])), "connections": connections}


def render(graph: dict[str, object]) -> str:
    nodes = graph["nodes"]
    endpoints = graph["endpoints"]
    connections = graph["connections"]
    assert isinstance(nodes, list) and isinstance(endpoints, list) and isinstance(connections, list)
    ordered = sorted(nodes, key=lambda n: str(n["id"]))
    width, row = 760, 96
    boxes = {str(node["id"]): (24, 24 + i * row) for i, node in enumerate(ordered)}
    height = max(180, 48 + len(ordered) * row)
    node_svg = []
    for node in ordered:
        x, y = boxes[str(node["id"])]
        node_svg.append(f'<g class="node" data-node="{html.escape(str(node["id"]), quote=True)}"><rect x="{x}" y="{y}" width="280" height="56" rx="9"/><text x="{x+14}" y="{y+24}">{html.escape(str(node["name"]))}</text><text class="sub" x="{x+14}" y="{y+43}">{html.escape(str(node["package"]))}</text></g>')
    endpoint_index = {str(e["id"]): e for e in endpoints}
    edge_svg = []
    for i, edge in enumerate(connections):
        pub, sub = endpoint_index[str(edge["publisher"])], endpoint_index[str(edge["subscriber"])]
        x1, y1 = boxes[str(pub["node"])]
        x2, y2 = boxes[str(sub["node"])]
        start_x, end_x = x1 + 280, x2 + 280
        y1 += 28 + (i % 3) * 5
        y2 += 28 + (i % 3) * 5
        d = f"M {start_x} {y1} C {start_x+110} {y1}, {end_x+110} {y2}, {end_x} {y2}"
        edge_svg.append(f'<path class="edge" data-edge="{i}" d="{d}" marker-end="url(#arrow)"/>')
    graph_json = json.dumps(graph, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return f'''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ROS 2 static graph map</title>
<style>
body{{margin:0;font:15px system-ui,sans-serif;color:#17212b;background:#f3f6f8}}header{{padding:18px 24px;background:#102a43;color:white}}main{{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:16px;padding:16px}}section,.details{{background:white;border:1px solid #d8e0e7;border-radius:10px;overflow:auto}}svg{{width:100%;min-width:760px}}.node rect{{fill:#e3f2fd;stroke:#1479a8;stroke-width:2}}.node text{{font-weight:650;fill:#132f40}}.node .sub{{font-size:12px;font-weight:400;fill:#49616f}}.edge{{fill:none;stroke:#587789;stroke-width:2}}.details{{padding:16px;min-height:180px}}button{{font:inherit;color:inherit}}.node{{cursor:pointer}}.node:focus rect,.edge.selected{{stroke:#e87900;stroke-width:4}}code{{overflow-wrap:anywhere}}a{{color:#075e8b}}@media(max-width:850px){{main{{grid-template-columns:1fr}}}}
</style>
<header><strong>ROS 2 static graph map</strong><div>Source-derived nodes and topic connections</div></header>
<main><section><svg role="img" aria-label="ROS 2 node and topic graph" viewBox="0 0 {width} {height}"><defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L0,6 L8,3 z" fill="#587789"/></marker></defs>{''.join(edge_svg)}{''.join(node_svg)}</svg></section><aside class="details" id="details" aria-live="polite">Select a node or connection to inspect details.</aside></main>
<script id="graph-data" type="application/json">{graph_json}</script>
<script>
const graph=JSON.parse(document.getElementById('graph-data').textContent), details=document.getElementById('details');
function esc(s){{return String(s).replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]))}}
function source(e){{const path=e.path.split('/').map(encodeURIComponent).join('/');return `<a href="${{path}}#L${{e.line}}">${{esc(e.path)}}:${{e.line}}</a>`}}
document.querySelectorAll('.node').forEach(el=>el.addEventListener('click',()=>{{const n=graph.nodes.find(x=>x.id===el.dataset.node), eps=graph.endpoints.filter(x=>x.node===n.id);details.innerHTML=`<h2>${{esc(n.name)}}</h2><p>Package: <code>${{esc(n.package)}}</code></p><p>Implementation: ${{source(n.evidence)}}</p><h3>Topic endpoints</h3>${{eps.length?eps.map(e=>`<p>${{esc(e.role)}} <code>${{esc(e.topic)}}</code> (${{esc(e.interface)}})<br>${{source(e.evidence)}}</p>`).join(''):'<p>No statically recognized topic endpoints.</p>'}}`}}));
document.querySelectorAll('.edge').forEach(el=>el.addEventListener('click',()=>{{const c=graph.connections[Number(el.dataset.edge)],p=graph.endpoints.find(x=>x.id===c.publisher),s=graph.endpoints.find(x=>x.id===c.subscriber);document.querySelectorAll('.edge').forEach(x=>x.classList.remove('selected'));el.classList.add('selected');details.innerHTML=`<h2>Topic <code>${{esc(c.topic)}}</code></h2><p>Publisher: <code>${{esc(p.node)}}</code>, type <code>${{esc(p.interface)}}</code><br>${{source(p.evidence)}}</p><p>Subscriber: <code>${{esc(s.node)}}</code>, type <code>${{esc(s.interface)}}</code><br>${{source(s.evidence)}}</p>`}}));
</script></html>'''


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="source tree to analyze")
    parser.add_argument("output", type=Path, help="HTML file to write")
    args = parser.parse_args()
    root = args.source.resolve()
    if not root.is_dir():
        parser.error(f"source directory does not exist: {root}")
    graph = extract(root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    output_parent = args.output.parent.resolve()
    for item in [*graph["nodes"], *graph["endpoints"]]:
        source_file = root / str(item["evidence"]["path"])
        item["evidence"]["path"] = Path(os.path.relpath(source_file, output_parent)).as_posix()
    args.output.write_text(render(graph), encoding="utf-8")
    print(f"Wrote {args.output} ({len(graph['nodes'])} nodes, {len(graph['connections'])} topic connections)")


if __name__ == "__main__":
    main()
