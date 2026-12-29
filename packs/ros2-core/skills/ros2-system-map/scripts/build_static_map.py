#!/usr/bin/env python3
"""Build a small, deterministic, offline ROS 2 map from source files."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree
from xml.parsers.expat import ExpatError

from cpp_qos import CppQos
from cpp_source import CPP_CLASS, CPP_COMMENT_OR_LITERAL, CPP_DIRECTIVE, CPP_NODE_BASES, CPP_NODE_VARIABLE, CppFile, blank, cpp_bases, cpp_endpoints, disabled_code, find_line, link_includes
from executables import Implementations
from launch_markup import parse_xml, parse_yaml, read_markup
from launch_python import PythonLaunch, is_launch_file
from launch_source import LaunchFile
from interface_source import INTERFACE_SUFFIXES, cpp_aliases, cpp_interface, interface_finding, interface_name, python_interface
from python_qos import python_qos
from python_source import PY_NODE_BASES, PyCall, PyFile, python_endpoints, python_scan
from qos import SETTINGS, compare, unknown
from renderer import RENDERER_VERSION, render
from ros_source import ClassGraph, evidence, read_source
from symbol_index import SymbolIndex, describe, undescribed


SOURCE_SUFFIXES = {".cpp", ".cc", ".cxx", ".hpp", ".h", ".py"}
MARKUP_SUFFIXES = {".xml", ".launch", ".yaml", ".yml"}
DIRECTIONS = {"topic": ("publisher", "subscriber"), "service": ("client", "server"), "action": ("client", "server")}


@lru_cache(maxsize=None)
def package_name(manifest: Path) -> str | None:
    try:
        # The parser cannot decode every encoding that a manifest can declare; it ignores the declaration of a string.
        text = read_source(manifest)
        return None if text is None else (ElementTree.fromstring(text).findtext("name") or "").strip() or None
    except ElementTree.ParseError as error:
        print(f"warning: cannot read {manifest}: {error}", file=sys.stderr)
        return None


def package_folder(path: Path, root: Path) -> tuple[str, Path]:
    for parent in path.parents:
        manifest = parent / "package.xml"
        if manifest.is_file() and (name := package_name(manifest)):
            return name, parent
        if parent == root:
            break
    return "(unpackaged)", root


def package_for(path: Path, root: Path) -> str:
    return package_folder(path, root)[0]


def node_records(declared: dict[tuple, tuple[CppFile | PyFile, int]], root: Path) -> dict[tuple, dict[str, object]]:
    """Return the nodes. The id of a node names its file only when the package has more nodes with that name."""
    alike: dict[tuple[str, str], list[CppFile | PyFile]] = {}
    for (_, name), (file, _) in declared.items():
        alike.setdefault((file.package, name), []).append(file)
    records = {}
    for (path, name), (file, line) in declared.items():
        files, label = alike[file.package, name], None
        if len(files) > 1:
            labels = {item.path: item.path.relative_to(package_folder(item.path, root)[1]).as_posix() for item in files}
            # Two packages can have the same name and the same layout.
            label = labels[path] if len(set(labels.values())) == len(files) else path.relative_to(root).as_posix()
        records[path, name] = {"id": f"{file.package}/{name}" + (f"@{label}" if label else ""), "name": name,
                               "package": file.package, "file": label, "evidence": evidence(path, root, line)}
    return records


def source_files(root: Path, suffixes: set[str] = SOURCE_SUFFIXES | INTERFACE_SUFFIXES) -> list[Path]:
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
        files.extend(Path(directory, name) for name in names if Path(name).suffix in suffixes)
    return sorted((p for p in files if p.is_file()), key=lambda p: p.relative_to(root).as_posix())


def read_launch_files(root: Path, python: list[PyFile], packages: dict[str, list[Path]], markup: list[Path],
                      unreadable: list[tuple[Path, Exception]]) -> list[LaunchFile]:
    """Read each file that describes a launch, whatever its name is."""
    found = []

    def launch_file(path: Path) -> LaunchFile:
        return LaunchFile(path, root, packages, package_for(path, root))

    def add_unreadable(path: Path, error: Exception) -> None:
        file = launch_file(path)
        file.unresolved("this file cannot be parsed", str(error), getattr(error, "lineno", None) or 1)
        found.append(file)

    def read_python(source: PyFile) -> None:
        file = launch_file(source.path)
        try:
            PythonLaunch(source, file).read()
        except RecursionError as error:
            add_unreadable(source.path, error)
            return
        if file.instances or any(file.record[key] for key in ("arguments", "includes", "unresolved")) \
                or any(isinstance(item, ast.FunctionDef) and item.name == "generate_launch_description"
                       for item in source.tree.body):
            found.append(file)

    for path, error in unreadable:
        add_unreadable(path, error)
    for source in python:
        if is_launch_file(source):
            read_python(source)
    for path in markup:
        if (text := read_source(path)) is None:
            continue
        try:
            if path.suffix == ".launch" and not text.lstrip().startswith("<"):
                read_python(PyFile(path, package_for(path, root), ast.parse(text)))
                continue
            if path.suffix in {".yaml", ".yml"}:
                file = launch_file(path)
                element = parse_yaml(text, file)
            else:
                element = parse_xml(text) if "<launch" in text else None
                file = launch_file(path)
            if element and element.tag == "launch":
                read_markup(file, element)
                found.append(file)
        except (ExpatError, SyntaxError, ValueError, RecursionError) as error:
            print(f"warning: skipped {path}: {error}", file=sys.stderr)
            add_unreadable(path, error)
    return sorted(found, key=lambda file: str(file.record["id"]))


def connection_findings(source: dict, target: dict) -> list[dict[str, object]]:
    findings = [interface_finding(source, target)]
    if source["kind"] == "topic":
        findings.append(compare(source["qos"]["settings"], target["qos"]["settings"]))
    return [finding for finding in findings if finding]


def extract(root: Path) -> dict[str, object]:
    packages: set[str] = set()
    python: list[PyFile] = []
    cpp: list[CppFile] = []
    unreadable: list[tuple[Path, Exception]] = []
    interfaces: dict[str, list[dict[str, object]]] = {}
    for path in source_files(root):
        if (source := read_source(path)) is None:
            continue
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
                if re.search(r"^\s*(?:from|import)\s+launch", source, re.MULTILINE):
                    unreadable.append((path, error))
        else:
            uncommented = CPP_COMMENT_OR_LITERAL.sub(
                lambda m: blank(m.group()) if m.group().startswith("/") else m.group(), source)
            code = CPP_COMMENT_OR_LITERAL.sub(lambda m: blank(m.group()), source)
            for start, end in disabled_code(code):
                uncommented = uncommented[:start] + blank(uncommented[start:end]) + uncommented[end:]
                code = code[:start] + blank(code[start:end]) + code[end:]
            cpp.append(CppFile(path, package, uncommented, CPP_DIRECTIVE.sub(lambda m: blank(m.group()), code)))

    link_includes(cpp)
    # Node class or literal node name, by the file that declares it.
    declared: dict[tuple, tuple[CppFile | PyFile, int]] = {}
    python_graph = ClassGraph([(file, item.name, [file.full_name(base) for base in item.bases]) for file in python
                               for item in ast.walk(file.tree) if isinstance(item, ast.ClassDef)])
    keys = python_graph.nodes(PY_NODE_BASES)
    calls: list[PyCall] = []
    for file in python:
        found, used = python_scan(file, {name for path, name in keys if path == file.path})
        calls.extend(used)
        declared.update({(file.path, name): (file, line) for name, line in found})

    classes = [(file, start + match.start(), match.group(1), cpp_bases(match.group(2) or "")) for file in cpp
               for header, start, _, _ in file.blocks if (match := CPP_CLASS.search(header.rstrip()))]
    graph = ClassGraph([(file, name, bases) for file, _, name, bases in classes])
    keys = graph.nodes(CPP_NODE_BASES)
    for file, position, name, _ in classes:
        if (file.path, name) in keys:
            declared[file.path, name] = file, find_line(file.source, position)
    for file in cpp:
        for match in CPP_NODE_VARIABLE.finditer(file.source):
            declared[file.path, match.group(4)] = file, find_line(file.source, match.start())
    nodes = node_records(declared, root)
    node_ids = {key: str(node["id"]) for key, node in nodes.items()}
    endpoints_found = python_endpoints(calls, node_ids, python_graph) + cpp_endpoints(cpp, node_ids, graph)

    markup = source_files(root, MARKUP_SUFFIXES)
    folders: dict[str, list[Path]] = {}
    for path in markup:
        if path.name == "package.xml" and (name := package_name(path)):
            folders.setdefault(name, []).append(path.parent)
    launch = read_launch_files(root, python, folders, markup, unreadable)
    instances = [instance for file in launch for instance in file.instances]
    symbols = SymbolIndex(root, python, cpp)
    implementations = Implementations(root, folders, python, cpp, symbols, node_ids)
    instance_ids: Counter[str] = Counter()
    for instance in instances:
        implementations.link(instance)
        instance_ids[instance["id"]] += 1
        if instance_ids[instance["id"]] > 1:
            instance["id"] += f"#{instance_ids[instance['id']]}"


    aliases, cpp_qos = cpp_aliases(cpp), CppQos(cpp)
    endpoints: list[dict[str, object]] = []
    unattributed: list[dict[str, object]] = []
    used_ids: Counter[str] = Counter()
    for item in endpoints_found:
        line = item.position if isinstance(item.file, PyFile) else find_line(item.file.source, item.position)
        interface = item.interface
        interface_type = interface and (python_interface(interface) if isinstance(item.file, PyFile)
                                        else cpp_interface(interface, aliases, graph))
        if interface_type:
            interfaces.setdefault(interface_type, [])
        endpoint = {"kind": item.kind, "role": item.role, "name": item.name, "name_expression": item.expression,
                    "interface": interface and interface.source,
                    "interface_type": interface_type, "evidence": evidence(item.file.path, root, line)}
        if item.kind == "topic":
            read = python_qos if isinstance(item.file, PyFile) else cpp_qos.read
            settings = read(item.qos) if item.qos else unknown("qos", "", item.file, line)
            endpoint["qos"] = {"expression": item.qos.source or None if item.qos else None, "settings": {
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
            "launch_files": [file.record for file in launch], "instances": instances,
            "symbols": symbols.records(node_ids),
            "unattributed": sorted(unattributed, key=lambda e: (e["evidence"]["path"], e["evidence"]["line"]))}


def read_descriptions(paths: list[Path]) -> dict[str, str]:
    found: dict[str, str] = {}
    for path in paths:
        try:
            content = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"cannot read {path}: {error}") from error
        if not isinstance(content, dict) or not all(isinstance(text, str) and text.strip() for text in content.values()):
            raise ValueError(f"{path} must be a JSON object of symbol ids and description texts")
        found.update({key: " ".join(text.split()) for key, text in content.items()})
    return found


def relative_to_page(item: object, root: Path, folder: Path) -> object:
    """Return the graph with every evidence path made relative to the folder of the page."""
    if isinstance(item, list):
        return [relative_to_page(value, root, folder) for value in item]
    if not isinstance(item, dict):
        return item
    if item.keys() == {"path", "line"}:
        return {"path": Path(os.path.relpath(root / str(item["path"]), folder)).as_posix(), "line": item["line"]}
    return {key: relative_to_page(value, root, folder) for key, value in item.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="source tree to analyze")
    parser.add_argument("output", type=Path, help="HTML file to write")
    parser.add_argument("--descriptions", type=Path, nargs="+", default=[], metavar="JSON",
                        help="files that map symbol ids to model-written descriptions")
    parser.add_argument("--undescribed", type=Path, metavar="JSON",
                        help="write the symbols that still need a description to this file")
    args = parser.parse_args()
    root = args.source.resolve()
    if not root.is_dir():
        parser.error(f"source directory does not exist: {root}")
    try:
        descriptions = read_descriptions(args.descriptions)
    except ValueError as error:
        parser.error(str(error))
    graph = extract(root)
    symbols, instances = graph["symbols"], graph["instances"]
    for symbol_id in describe(symbols, descriptions):
        print(f"warning: a description names no symbol in this source: {symbol_id}", file=sys.stderr)
    missing = undescribed(symbols)
    if args.undescribed:
        args.undescribed.write_text(json.dumps(missing, indent=1, ensure_ascii=False), encoding="utf-8",
                                    errors="backslashreplace")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # File names and Python strings can hold a lone surrogate; as `\\udce9` it is valid in the embedded JSON.
    args.output.write_text(render(relative_to_page(graph, root, args.output.parent.resolve())), encoding="utf-8",
                           errors="backslashreplace")
    print(f"Wrote {args.output} ({len(graph['nodes'])} nodes, {len(graph['connections'])} connections)")
    print(f"{sum(not item['implementations'] for item in instances)} of {len(instances)} node instances from launch files "
          "have no known implementation")
    print(f"{len(missing)} of {len(symbols)} symbols have no description")


if __name__ == "__main__":
    main()
