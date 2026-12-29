"""Render a system map graph as one self-contained HTML page."""

from __future__ import annotations

import html
import json
from collections import Counter


RENDERER_VERSION = "1.3.0"
LEVELS = ["error", "warning", "incomplete"]
CONTRACT_CSS = """.edge.error{stroke:#c62828;stroke-dasharray:8 4}.edge.warning{stroke:#b7791f}.edge.incomplete{stroke-dasharray:2 4}
.finding{border-left:4px solid #587789;padding:4px 8px}.finding.error{border-color:#c62828}.finding.warning{border-color:#b7791f}
.qos{border-collapse:collapse;font-size:13px}.qos th,.qos td{text-align:left;padding:2px 6px 2px 0;vertical-align:top}pre{overflow:auto}"""
CONTRACT_JS = r"""
const provenance={explicit:'explicit',profile:'from profile',default:'ROS default',unknown:'not established','not used':'not used with keep_all'};
function qosTable(e){if(!e.qos)return '';const rows=Object.entries(e.qos.settings).map(([k,s])=>`<tr><th scope="row">${esc(k)}</th><td>${s.value===null?'unknown':esc(s.value)+(typeof s.value==='number'&&k!=='depth'?' s':'')}</td><td>${esc(provenance[s.provenance]??s.provenance)}<br><code>${esc(s.source)}</code> ${source(s.evidence)}</td></tr>`).join('');
return `<details open><summary>${esc(e.role)} QoS: <code>${esc(e.qos.expression??'not written')}</code></summary><table class="qos">${rows}</table></details>`}
function findingList(c){return (c.findings??[]).map(f=>`<p class="finding ${esc(f.level)}"><strong>${esc(f.level)}</strong> ${esc(f.message)}</p>`).join('')}
function definition(e){if(!e.interface_type)return `<p><code>${esc(e.interface??'unknown')}</code>: interface type not established.</p>`;
const i=(graph.interfaces??[]).find(x=>x.name===e.interface_type);
if(!i||i.external)return `<p><code>${esc(e.interface_type)}</code>: external. Its definition is not in the source boundary.</p>`;
return i.definitions.map(d=>`<details open><summary><code>${esc(i.name)}</code></summary><pre>${esc(d.content)}</pre>${source(d.evidence)}</details>`).join('')}
function contract(a,b){return '<h3>Interface</h3>'+definition(a)+(a.interface_type!==b.interface_type||!a.interface_type?definition(b):'')+qosTable(a)+qosTable(b)}
"""


def worst(edge: dict[str, object]) -> str:
    """Return the most serious finding level of a connection, or empty text."""
    return min((str(finding["level"]) for finding in edge.get("findings", [])), key=LEVELS.index, default="")


def finding_summary(connections: list[dict[str, object]]) -> str:
    counts = Counter(finding["level"] for edge in connections for finding in edge.get("findings", []))
    parts = [f"{counts[level]} {level}{'s' if counts[level] > 1 and level != 'incomplete' else ''}" for level in LEVELS if counts[level]]
    return f"<p>Findings: {', '.join(parts)}.</p>" if parts else ""


def render(graph: dict[str, object]) -> str:
    nodes = graph["nodes"]
    endpoints = graph["endpoints"]
    connections = graph["connections"]
    assert isinstance(nodes, list) and isinstance(endpoints, list) and isinstance(connections, list)
    ordered = sorted(nodes, key=lambda n: str(n["id"]))
    endpoint_index = {str(e["id"]): e for e in endpoints}
    node_ids = {str(node["id"]) for node in ordered}
    adjacency = {node_id: set() for node_id in node_ids}
    indegree = {node_id: 0 for node_id in node_ids}
    for edge in connections:
        source_node = str(endpoint_index[str(edge["source"])]["node"])
        target_node = str(endpoint_index[str(edge["target"])]["node"])
        if source_node in node_ids and target_node in node_ids and target_node not in adjacency[source_node]:
            adjacency[source_node].add(target_node)
            indegree[target_node] += 1
    ready = sorted(node_id for node_id, degree in indegree.items() if degree == 0)
    ranks = {node_id: 0 for node_id in ready}
    visited = set()
    while ready:
        current = ready.pop(0)
        visited.add(current)
        for target in sorted(adjacency[current]):
            ranks[target] = max(ranks.get(target, 0), ranks[current] + 1)
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
                ready.sort()
    max_rank = max(ranks.values(), default=0)
    for node_id in sorted(node_ids - visited):
        ranks[node_id] = max_rank + 1
    columns: dict[int, list[dict[str, object]]] = {}
    for node in ordered:
        columns.setdefault(ranks[str(node["id"])], []).append(node)
    width, row, box_width = max(760, 48 + (max(columns, default=0) + 1) * 420), 96, 280
    boxes = {}
    for rank, column in sorted(columns.items()):
        for i, node in enumerate(column):
            boxes[str(node["id"])] = (24 + rank * 420, 24 + i * row)
    height = max(180, 48 + max((len(column) for column in columns.values()), default=0) * row)
    unresolved = Counter(str(e["node"]) for e in endpoints if e["name"] is None)
    unattributed = graph["unattributed"]
    node_svg = []
    for node in ordered:
        x, y = boxes[str(node["id"])]
        missing = unresolved[str(node["id"])]
        note = f'<tspan class="warn"> · {missing} unresolved</tspan>' if missing else ""
        node_svg.append(f'<g class="node" role="button" tabindex="0" aria-label="Node {html.escape(str(node["name"]), quote=True)}" data-node="{html.escape(str(node["id"]), quote=True)}"><rect x="{x}" y="{y}" width="{box_width}" height="56" rx="9"/><text x="{x+14}" y="{y+24}">{html.escape(str(node["name"]))}</text><text class="sub" x="{x+14}" y="{y+43}">{html.escape(str(node["package"]))}{note}</text></g>')
    pairs = [frozenset((str(endpoint_index[str(e["source"])]["node"]), str(endpoint_index[str(e["target"])]["node"])))
             for e in connections]
    pair_sizes, pair_used = Counter(pairs), Counter()
    edge_svg = []
    for i, edge in enumerate(connections):
        pub, sub = endpoint_index[str(edge["source"])], endpoint_index[str(edge["target"])]
        x1, y1 = boxes[str(pub["node"])]
        x2, y2 = boxes[str(sub["node"])]
        # Connections between the same two nodes are spread over the box height so that each can be selected.
        size = pair_sizes[pairs[i]]
        shift = (pair_used[pairs[i]] - (size - 1) / 2) * min(8, 48 / size)
        pair_used[pairs[i]] += 1
        y1, y2 = f"{y1 + 28 + shift:g}", f"{y2 + 28 + shift:g}"
        if x2 > x1:
            start_x, end_x = x1 + box_width, x2
            bend = (start_x + end_x) / 2
            d = f"M {start_x} {y1} C {bend} {y1}, {bend} {y2}, {end_x} {y2}"
        elif x2 < x1:
            start_x, end_x = x1, x2 + box_width
            bend = min(x1, x2) - 70
            d = f"M {start_x} {y1} C {bend} {y1}, {bend} {y2}, {end_x} {y2}"
        else:
            start_x, end_x = x1 + box_width, x2 + box_width
            bend = start_x + 70
            d = f"M {start_x} {y1} C {bend} {y1}, {bend} {y2}, {end_x} {y2}"
        label = f"{str(edge['kind']).capitalize()} {edge['name']}: {pub['node']} to {sub['node']}" + (f" ({worst(edge)})" if worst(edge) else "")
        edge_svg.append(f'<path class="{f"edge {worst(edge)}".strip()}" role="button" tabindex="0" aria-label="{html.escape(label, quote=True)}" data-edge="{i}" d="{d}" marker-end="url(#arrow)"/>')
    summary = finding_summary(connections)
    if unattributed:
        plural = "endpoint" if len(unattributed) == 1 else "endpoints"
        summary += (f'<details><summary>{len(unattributed)} {plural} without a known node</summary>'
                   '<div id="unattributed"></div></details>')
    graph_json = json.dumps(graph, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return f'''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ROS 2 static graph map</title>
<style>
{CONTRACT_CSS}
body{{margin:0;font:15px system-ui,sans-serif;color:#17212b;background:#f3f6f8}}header{{padding:18px 24px;background:#102a43;color:white}}main{{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:16px;padding:16px}}section,.details{{background:white;border:1px solid #d8e0e7;border-radius:10px;overflow:auto}}svg{{width:100%;min-width:760px}}.node rect{{fill:#e3f2fd;stroke:#1479a8;stroke-width:2}}.node text{{font-weight:650;fill:#132f40}}.node .sub{{font-size:12px;font-weight:400;fill:#49616f}}.node .warn{{fill:#9a4b00;font-weight:650}}.edge{{fill:none;stroke:#587789;stroke-width:2}}.details{{padding:16px;min-height:180px}}button{{font:inherit;color:inherit}}.node,.edge{{cursor:pointer}}.node:focus rect,.edge:focus,.edge.selected{{stroke:#e87900;stroke-width:4}}code{{overflow-wrap:anywhere}}a{{color:#075e8b}}@media(max-width:850px){{main{{grid-template-columns:1fr}}}}
</style>
<header><strong>ROS 2 static graph map</strong><div>Source-derived nodes and communication connections</div></header>
<main><section><svg role="img" aria-label="ROS 2 node and communication graph" viewBox="0 0 {width} {height}"><defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L0,6 L8,3 z" fill="#587789"/></marker></defs>{''.join(edge_svg)}{''.join(node_svg)}</svg></section><aside class="details" id="details" aria-live="polite">Select a node or connection to inspect details.{summary}</aside></main>
<script id="graph-data" type="application/json">{graph_json}</script>
<script>
const graph=JSON.parse(document.getElementById('graph-data').textContent), details=document.getElementById('details');
function esc(s){{return String(s).replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]))}}
function source(e){{const path=e.path.split('/').map(encodeURIComponent).join('/');return `<a href="${{path}}#L${{e.line}}">${{esc(e.path)}}:${{e.line}}</a>`}}
{CONTRACT_JS}
function name(e){{return e.name===null?`unresolved: <code>${{esc(e.name_expression)}}</code>`:`<code>${{esc(e.name)}}</code>`}}
function endpoint(e){{return `<p>${{esc(e.kind)}} ${{esc(e.role)}} ${{name(e)}} (${{esc(e.interface??'unknown type')}})<br>${{source(e.evidence)}}</p>`}}
const unattributed=document.getElementById('unattributed');if(unattributed)unattributed.innerHTML=graph.unattributed.map(endpoint).join('');
function activate(el,action){{el.addEventListener('click',action);el.addEventListener('keydown',event=>{{if(event.key==='Enter'||event.key===' '){{event.preventDefault();action()}}}})}}
document.querySelectorAll('.node').forEach(el=>activate(el,()=>{{const n=graph.nodes.find(x=>x.id===el.dataset.node), eps=graph.endpoints.filter(x=>x.node===n.id);details.innerHTML=`<h2>${{esc(n.name)}}</h2><p>Package: <code>${{esc(n.package)}}</code></p><p>Implementation: ${{source(n.evidence)}}</p><h3>Endpoints</h3>${{eps.length?eps.map(endpoint).join(''):'<p>No statically recognized endpoints.</p>'}}`}}));
document.querySelectorAll('.edge').forEach(el=>activate(el,()=>{{const c=graph.connections[Number(el.dataset.edge)],p=graph.endpoints.find(x=>x.id===c.source),s=graph.endpoints.find(x=>x.id===c.target);document.querySelectorAll('.edge').forEach(x=>x.classList.remove('selected'));el.classList.add('selected');details.innerHTML=`<h2>${{esc(c.kind)}} <code>${{esc(c.name)}}</code></h2>${{findingList(c)}}<p>${{esc(p.role)}}: <code>${{esc(p.node)}}</code>, type <code>${{esc(p.interface??'unknown')}}</code><br>${{source(p.evidence)}}</p><p>${{esc(s.role)}}: <code>${{esc(s.node)}}</code>, type <code>${{esc(s.interface??'unknown')}}</code><br>${{source(s.evidence)}}</p>${{contract(p,s)}}`}}));
</script></html>'''
