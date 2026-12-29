#!/usr/bin/env python3
"""Build a small, deterministic, offline ROS 2 map from source files."""

from __future__ import annotations

import argparse
import ast
import os
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Callable
from xml.etree import ElementTree

from cpp_qos import CppQos
from cpp_source import CPP_CLASS, CPP_COMMENT_OR_LITERAL, CPP_DIRECTIVE, CPP_NODE_BASES, CPP_NODE_VARIABLE, CppFile, blank, cpp_bases, cpp_endpoints, find_line
from interface_source import INTERFACE_SUFFIXES, cpp_aliases, cpp_interface, interface_finding, interface_name, python_interface
from python_qos import python_qos
from python_source import PY_NODE_BASES, PyCall, PyFile, python_endpoints, python_scan
from qos import SETTINGS, compare, unknown
from renderer import RENDERER_VERSION, render
from ros_source import ClassGraph, Expression


SOURCE_SUFFIXES = {".cpp", ".cc", ".cxx", ".hpp", ".h", ".py"}
DIRECTIONS = {"topic": ("publisher", "subscriber"), "service": ("client", "server"), "action": ("client", "server")}


@lru_cache(maxsize=None)
def package_name(manifest: Path) -> str | None:
    try:
        return (ElementTree.parse(manifest).getroot().findtext("name") or "").strip() or None
    except ElementTree.ParseError as error:
        print(f"warning: cannot read {manifest}: {error}", file=sys.stderr)
        return None


def package_for(path: Path, root: Path) -> str:
    for parent in path.parents:
        manifest = parent / "package.xml"
        if manifest.is_file() and (name := package_name(manifest)):
            return name
        if parent == root:
            break
    return "(unpackaged)"


def source_files(root: Path) -> list[Path]:
    """Return source files in a stable order. Directory links are followed, and each directory is read once."""
    files, seen = [], set()
    for directory, children, names in os.walk(root, followlinks=True):
        real = os.path.realpath(directory)
        # colcon marks its build, install and log directories with COLCON_IGNORE.
        if real in seen or "COLCON_IGNORE" in names and Path(directory) != root:
            children.clear()
            continue
        seen.add(real)
        children.sort()
        files.extend(Path(directory, name) for name in names if Path(name).suffix in SOURCE_SUFFIXES | INTERFACE_SUFFIXES)
    return sorted((p for p in files if p.is_file()), key=lambda p: p.relative_to(root).as_posix())


def evidence(path: Path, root: Path, line: int) -> dict[str, object]:
    return {"path": path.relative_to(root).as_posix(), "line": line}


def written(expression: Expression | None) -> str | None:
    """Return the source text of an expression."""
    if expression is None:
        return None
    return expression.text if isinstance(expression.text, str) else ast.unparse(expression.text)


def connection_findings(source: dict, target: dict) -> list[dict[str, object]]:
    findings = [interface_finding(source, target)]
    if source["kind"] == "topic":
        findings.append(compare(source["qos"]["settings"], target["qos"]["settings"]))
    return [finding for finding in findings if finding]


def extract(root: Path) -> dict[str, object]:
    nodes: dict[str, dict[str, object]] = {}
    packages: set[str] = set()
    python: list[PyFile] = []
    cpp: list[CppFile] = []
    interfaces: dict[str, list[dict[str, object]]] = {}
    for path in source_files(root):
        source = path.read_text(errors="replace")
        package = package_for(path, root)
        packages.add(package)
        if path.suffix in INTERFACE_SUFFIXES:
            interfaces.setdefault(interface_name(path, package), []).append(
                {"content": source, "evidence": evidence(path, root, 1)})
        elif path.suffix == ".py":
            try:
                file = PyFile(path, package, ast.parse(source))
                python_scan(file, set())
                python.append(file)
            except (SyntaxError, ValueError, RecursionError) as error:
                print(f"warning: skipped {path}: {error}", file=sys.stderr)
        else:
            uncommented = CPP_COMMENT_OR_LITERAL.sub(
                lambda m: blank(m.group()) if m.group().startswith("/") else m.group(), source)
            code = CPP_COMMENT_OR_LITERAL.sub(lambda m: blank(m.group()), source)
            cpp.append(CppFile(path, package, uncommented, CPP_DIRECTIVE.sub(lambda m: blank(m.group()), code)))

    def add_node(file: CppFile | PyFile, name: str, line: int) -> None:
        node_id = f"{file.package}/{name}"
        nodes[node_id] = {"id": node_id, "name": name, "package": file.package,
                          "evidence": evidence(file.path, root, line)}

    graph = ClassGraph([(file.package, item.name, [file.full_name(base) for base in item.bases]) for file in python
                        for item in ast.walk(file.tree) if isinstance(item, ast.ClassDef)])
    keys = graph.nodes(PY_NODE_BASES)
    calls: list[PyCall] = []
    for file in python:
        declared, used = python_scan(file, {name for package, name in keys if package == file.package})
        calls.extend(used)
        for name, line in declared:
            add_node(file, name, line)
    found = python_endpoints(calls, set(nodes), graph)

    declarations = [(file, start + match.start(), match.group(1), cpp_bases(match.group(2) or "")) for file in cpp
                    for header, start, _, _ in file.blocks if (match := CPP_CLASS.search(header.rstrip()))]
    graph = ClassGraph([(file.package, name, bases) for file, _, name, bases in declarations])
    keys = graph.nodes(CPP_NODE_BASES)
    cpp_ids = set()
    for file, position, name, _ in declarations:
        if (file.package, name) in keys:
            add_node(file, name, find_line(file.source, position))
            cpp_ids.add(f"{file.package}/{name}")
    for file in cpp:
        for match in CPP_NODE_VARIABLE.finditer(file.source):
            add_node(file, match.group(4), find_line(file.source, match.start()))
            cpp_ids.add(f"{file.package}/{match.group(4)}")
    found.extend(cpp_endpoints(cpp, cpp_ids, graph))

    aliases, cpp_qos = cpp_aliases(cpp), CppQos(cpp)
    endpoints: list[dict[str, object]] = []
    unattributed: list[dict[str, object]] = []
    used_ids: Counter[str] = Counter()
    for item in found:
        line = item.position if isinstance(item.file, PyFile) else find_line(item.file.source, item.position)
        interface = item.interface
        interface_type = interface and (python_interface(interface) if isinstance(item.file, PyFile)
                                        else cpp_interface(interface, aliases))
        if interface_type:
            interfaces.setdefault(interface_type, [])
        endpoint = {"kind": item.kind, "role": item.role, "name": item.name, "name_expression": item.expression,
                    "interface": written(interface),
                    "interface_type": interface_type, "evidence": evidence(item.file.path, root, line)}
        if item.kind == "topic":
            read = python_qos if isinstance(item.file, PyFile) else cpp_qos.read
            settings = read(item.qos) if item.qos else unknown("qos", "", item.file, line)
            endpoint["qos"] = {"expression": written(item.qos) or None, "settings": {
                key: {"value": settings[key].value, "provenance": settings[key].provenance, "source": settings[key].source,
                      "evidence": evidence(settings[key].file.path, root, settings[key].line)} for key in SETTINGS}}
            if settings["history"].value == "keep_all":
                endpoint["qos"]["settings"]["depth"].update(value=None, provenance="not used")
        if item.node:
            endpoint_id = f"{item.node}:{item.role}:{item.name or item.expression}:{line}"
            used_ids[endpoint_id] += 1
            if used_ids[endpoint_id] > 1:
                endpoint_id += f"#{used_ids[endpoint_id]}"
            endpoints.append({"id": endpoint_id, "node": item.node, **endpoint})
        else:
            unattributed.append(endpoint)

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
    return {"schema_version": 3, "renderer_version": RENDERER_VERSION,
            "packages": sorted(packages), "nodes": sorted(nodes.values(), key=lambda n: str(n["id"])),
            "endpoints": sorted(endpoints, key=lambda e: str(e["id"])), "connections": connections,
            "interfaces": [{"name": name, "external": not definitions, "definitions": definitions}
                           for name, definitions in sorted(interfaces.items())],
            "unattributed": sorted(unattributed, key=lambda e: (e["evidence"]["path"], e["evidence"]["line"]))}


def relocate(item: object, move: Callable[[str], str]) -> None:
    """Change the path of each evidence record in the graph, at any depth."""
    children = item.items() if isinstance(item, dict) else enumerate(item) if isinstance(item, list) else ()
    for key, child in children:
        if key == "evidence":
            item[key] = {**child, "path": move(child["path"])}
        else:
            relocate(child, move)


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
    relocate(graph, lambda path: Path(os.path.relpath(root / path, output_parent)).as_posix())
    args.output.write_text(render(graph), encoding="utf-8")
    print(f"Wrote {args.output} ({len(graph['nodes'])} nodes, {len(graph['connections'])} connections)")


if __name__ == "__main__":
    main()
