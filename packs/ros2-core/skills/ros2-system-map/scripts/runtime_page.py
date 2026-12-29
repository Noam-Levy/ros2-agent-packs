"""Prepare the runtime layer and the overlay for the canvas, with the control that switches between the layers."""

from __future__ import annotations


# What the canvas says about an endpoint or a node that is not the same in both layers.
STATES = {"source": "not observed", "runtime": "runtime only", "unknown": "cannot be compared"}


def observed_box(node: dict[str, object], count: int, state: str) -> dict[str, object]:
    notes = [f"{node['count']} running nodes have this name" if node["count"] > 1 else "", STATES.get(state, "")]
    return {"id": node["id"], "name": node["name"], "package": "Runtime only" if state == "runtime" else "Observed nodes", "kind": "observed", "state": state,
            "runs": f"{count} endpoint{'' if count == 1 else 's'}", "notes": list(filter(None, notes))}


def shown_endpoints(runtime: dict[str, object]) -> list[dict[str, object]]:
    return [item for item in runtime["endpoints"] if not item["infrastructure"]]


def counts(endpoints: list[dict[str, object]]) -> dict[str, int]:
    found: dict[str, int] = {}
    for item in endpoints:
        found[item["node"]] = found.get(item["node"], 0) + 1
    return found


def observed_drawing(runtime: dict[str, object]) -> dict[str, object]:
    """Return the observed graph as a graph to draw."""
    endpoints = shown_endpoints(runtime)
    number = counts(endpoints)
    return {"nodes": [observed_box(node, number.get(node["id"], 0), "both") for node in runtime["nodes"] if not node["infrastructure"]],
            "endpoints": endpoints, "connections": runtime["connections"]}


def overlay_drawing(static: dict[str, object], view: dict[str, object], runtime: dict[str, object]) -> dict[str, object]:
    """Return a launch view together with the observed graph as one graph to draw."""
    comparison = runtime["comparisons"][view["id"]]
    compared = {item["node"]: item for item in comparison["nodes"]}
    number = counts(shown_endpoints(runtime))
    observed = {node["id"]: node for node in runtime["nodes"]}
    boxes = [observed_box(observed[item["id"]], number.get(item["id"], 0), item["state"]) for item in comparison["alone"]]
    for node in static["nodes"]:
        item = compared[node["id"]]
        different = sum(entry["state"] in {"source", "runtime", "different"} for entry in item["endpoints"])
        notes, runs = [STATES.get(item["state"], "")], node["runs"]
        if item["state"] == "matched":
            many = observed[item["observed"]]["count"]
            notes = [f"{many} running nodes have this name" if many > 1 else "", f"{different} difference{'' if different == 1 else 's'}" if different else ""]
            runs = f"{runs} · observed"
        boxes.append({**node, "state": item["state"], "runs": runs, "notes": [*filter(None, notes), *node["notes"]]})
    # An observed endpoint that belongs to one in source is drawn there.
    states = comparison["states"]
    owner = {item["observed"]: item["node"] for item in comparison["nodes"] if item["state"] == "matched"}
    endpoints = [{**item, "state": states[item["id"]]} for item in static["endpoints"]] + [
        {**item, "state": states[item["id"]], "node": owner.get(item["node"], item["node"])}
        for item in runtime["endpoints"] if states.get(item["id"], "both") != "both"]
    connections = []
    for item in comparison["connections"]:
        found = [*([] if item["static"] is None else view["connections"][item["static"]]["findings"]),
                 *(finding for i in item["observed"] for finding in runtime["connections"][i]["findings"])]
        # The two layers can report the same problem.
        connections.append({**item, "findings": list({(finding["type"], finding["level"]): finding for finding in found}.values()),
                            "conditional": item["static"] is not None and view["connections"][item["static"]]["conditional"]})
    return {"nodes": sorted(boxes, key=lambda node: (node["name"], node["id"])), "endpoints": endpoints, "connections": connections}


def layer_switch(runtime: dict[str, object] | None) -> str:
    if not runtime:
        return ""
    options = "".join(f'<label><input type="radio" name="layer" value="{value}"{" checked" if value == "static" else ""}> {label}</label>'
                      for value, label in (("static", "Static"), ("runtime", "Runtime"), ("both", "Both")))
    return f'<fieldset class="layers"><legend>Layer</legend>{options}</fieldset>\n'


def layer_legend(runtime: dict[str, object] | None) -> str:
    if not runtime:
        return ""
    row = ('<li class="overlay" hidden><svg viewBox="0 0 44 16" aria-hidden="true"><g class="line kind-topic layer-{0}">'
           '<path class="edge" d="M 0 8 L 44 8"/></g></svg>{1}</li>')
    return "".join(row.format(state, label) for state, label in STATES.items())
