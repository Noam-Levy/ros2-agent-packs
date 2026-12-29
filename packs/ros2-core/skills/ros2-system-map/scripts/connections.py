"""Connect endpoints that have the same name."""

from __future__ import annotations

from interface_source import interface_finding
from qos import compare


DIRECTIONS = {"topic": ("publisher", "subscriber"), "service": ("client", "server"), "action": ("client", "server")}


def connection_findings(source: dict, target: dict) -> list[dict[str, object]]:
    findings = [interface_finding(source, target)]
    if source["kind"] == "topic":
        findings.append(compare(source["qos"]["settings"], target["qos"]["settings"]))
    return [finding for finding in findings if finding]


def connect(endpoints: list[dict[str, object]]) -> list[dict[str, object]]:
    groups: dict[tuple[str, str], list[dict[str, object]]] = {}
    for endpoint in endpoints:
        # A private name depends on the runtime node name, which is not known here.
        if endpoint["name"] and not str(endpoint["name"]).startswith("~"):
            groups.setdefault((str(endpoint["kind"]), "/" + str(endpoint["name"]).lstrip("/")), []).append(endpoint)
    connections = []
    for (kind, name), group in sorted(groups.items()):
        source_role, target_role = DIRECTIONS[kind]
        for source in (e for e in group if e["role"] == source_role):
            for target in (e for e in group if e["role"] == target_role):
                if source["node"] != target["node"]:
                    connections.append({"id": f"{source['id']}->{target['id']}", "kind": kind, "name": name,
                                        "source": source["id"], "target": target["id"],
                                        "findings": connection_findings(source, target)})
    return connections
