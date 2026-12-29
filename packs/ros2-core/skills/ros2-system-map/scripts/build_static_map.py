#!/usr/bin/env python3
"""Build a small, deterministic, offline ROS 2 map from source files."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shlex
import sys
import warnings
from collections import Counter
from pathlib import Path
from typing import NoReturn
from xml.parsers.expat import ExpatError

from comparison import compare
from connections import connect
from cpp_names import CppNames
from cpp_qos import CppQos
from cpp_source import CPP_CLASS, CPP_COMMENT_OR_LITERAL, CPP_DIRECTIVE, CPP_NODE_BASES, CppFile, blank, cpp_bases, cpp_endpoints, disabled_code, find_line, link_includes
from endpoint_code import EndpointCode
from executables import Implementations
from external_source import ExternalPackages, ExternalSourceError, Tree, read_sources
from launch_markup import parse_xml, parse_yaml, read_markup
from launch_python import PythonLaunch, is_launch_file
from launch_source import LaunchFile, without_trees
from launch_values import literal
from launch_views import launch_views
from map_revision import is_revision, map_revision
from interface_source import INTERFACE_SUFFIXES, cpp_aliases, cpp_interface, interface_name, python_interface
from python_names import PyNames
from python_qos import python_qos
from python_source import PY_NODE_BASES, PyCall, PyFile, python_bases, python_endpoints, python_scan
from qos import SETTINGS, unknown
from renderer import RENDERER_VERSION, render
from ros_source import ClassGraph, check_places, evidence, map_evidence, printable, read_source, say
from runtime_snapshot import compare_runtime, read_snapshot
from source_boundary import CPP_SUFFIXES, package_folder, package_name, source_files
from symbol_index import SymbolIndex, describe, reusable, undescribed


SOURCE_SUFFIXES = CPP_SUFFIXES | {".py"}
MARKUP_SUFFIXES = {".xml", ".launch", ".yaml", ".yml"}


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
            say(f"warning: skipped {path}: {error}", file=sys.stderr)
            add_unreadable(path, error)
    return sorted(found, key=lambda file: str(file.record["id"]))


def extract(root: Path, external: Path | None = None) -> dict[str, object]:
    """Return the graph of the selected source, with the external packages whose files are in `external`."""
    sources = read_sources(external, root.resolve()) if external else []
    selected = read_tree(root)
    trees = ExternalPackages(selected, [(source, read_tree(source.folder)) for source in sources]).trees
    graph = selected.graph
    graph["connections"] = connect(graph["endpoints"])
    graph["launch_views"] = launch_views(trees)
    graph.update({key: without_trees(graph[key]) for key in ("launch_files", "instances", "endpoints", "unattributed")})
    graph["nodes"].sort(key=lambda n: str(n["id"]))
    graph["endpoints"].sort(key=lambda e: str(e["id"]))
    graph["unattributed"].sort(key=lambda e: (e["evidence"]["path"], e["evidence"]["line"]))
    return graph


def read_tree(root: Path) -> Tree:
    packages: set[str] = set()
    python: list[PyFile] = []
    cpp: list[CppFile] = []
    unreadable: list[tuple[Path, Exception]] = []
    interfaces: dict[str, list[dict[str, object]]] = {}
    files, tests = source_files(root, SOURCE_SUFFIXES | INTERFACE_SUFFIXES | MARKUP_SUFFIXES)
    markup = [path for path in files if path.suffix in MARKUP_SUFFIXES]
    for path in (path for path in files if path.suffix not in MARKUP_SUFFIXES):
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
                say(f"warning: skipped {path}: {error}", file=sys.stderr)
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

    link_includes(cpp, {path: package_for(path, root) for path in tests})
    for file in python:
        file.unread = {path for path in tests if any(file.imports_from(path, name) for name in file.imports.values())}
    for file in [*python, *cpp]:
        for path in sorted(file.unread):
            say(f"warning: {file.path} can use {path}, which is test code and is not read", file=sys.stderr)
    # Node class or literal node name, by the file that declares it.
    declared: dict[tuple, tuple[CppFile | PyFile, int]] = {}
    python_graph = ClassGraph([item for file in python for item in python_bases(file)])
    keys = python_graph.nodes(PY_NODE_BASES)
    calls: list[PyCall] = []
    for file in python:
        found, used = python_scan(file, {name for path, name in keys if path == file.path})
        calls.extend(used)
        declared.update({(file.path, name): (file, line) for name, line in found})

    classes = [(file, start + match.start(), match.group(1), cpp_bases(match.group(2) or ""), file.scope_names(start)) for file in cpp
               for header, start, _, _ in file.blocks if (match := CPP_CLASS.search(header.rstrip()))]
    graph = ClassGraph([(file, name, bases, scope) for file, _, name, bases, scope in classes])
    keys = graph.nodes(CPP_NODE_BASES)
    for file, position, name, *_ in classes:
        if (file.path, name) in keys:
            declared[file.path, name] = file, find_line(file.source, position)
    for file in cpp:
        for name, position in file.created:
            declared[file.path, name] = file, find_line(file.source, position)
    nodes = node_records(declared, root)
    node_ids = {key: str(node["id"]) for key, node in nodes.items()}
    endpoints_found = python_endpoints(calls, node_ids, python_graph) + cpp_endpoints(cpp, node_ids, graph)

    folders: dict[str, list[Path]] = {}
    for path in markup:
        if path.name == "package.xml" and (name := package_name(path)):
            folders.setdefault(name, []).append(path.parent)
    launch = read_launch_files(root, python, folders, markup, unreadable)
    instances = [instance for file in launch for instance in file.instances]
    symbols = SymbolIndex(root, python, cpp)
    aliases, cpp_qos = cpp_aliases(cpp), CppQos(cpp)
    cpp_names, python_names = CppNames(cpp, graph, cpp_qos, root), PyNames(python, python_graph, root)
    implementations = Implementations(root, folders, python, cpp, symbols, node_ids, cpp_names, python_names)
    instance_ids: Counter[str] = Counter()
    for instance in instances:
        implementations.link(instance)
        instance_ids[instance["id"]] += 1
        if instance_ids[instance["id"]] > 1:
            instance["id"] += f"#{instance_ids[instance['id']]}"

    endpoint_code = EndpointCode(symbols, graph)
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
                    "tree": literal(item.name) if item.name is not None else python_names.topic(*item.call) if item.call
                    else cpp_names.topic(item),
                    "function": getattr(item.call[0].function if item.call else item.file.at(item.file.functions, item.position), "name", None),
                    "interface_type": interface_type, "evidence": evidence(item.file.path, root, line),
                    **endpoint_code.of(item)}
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

    graph = {"schema_version": 3, "renderer_version": RENDERER_VERSION,
             "packages": sorted(packages), "nodes": list(nodes.values()), "endpoints": endpoints,
             "interfaces": [{"name": name, "external": not definitions, "definitions": definitions}
                            for name, definitions in sorted(interfaces.items())],
             "launch_files": [file.record for file in launch], "instances": instances,
             "symbols": endpoint_code.add_deferred_calls(symbols.records(node_ids)), "unattributed": unattributed}
    known = {*folders, *(name for path in tests if path.name == "package.xml" and (name := package_name(path)))}
    return Tree(root, graph, implementations, python, cpp, known)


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


def read_earlier(path: Path) -> dict[str, object]:
    """Return the graph of a page that this command wrote before."""
    try:
        page = path.read_text(encoding="utf-8")
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read {path}: {error}") from error
    found = re.search(r'<script id="graph-data" type="application/json">(.*?)</script>', page, re.DOTALL)
    try:
        graph = json.loads(found.group(1)) if found else None
    except (ValueError, RecursionError):
        graph = None
    symbols = graph.get("symbols", []) if isinstance(graph, dict) and "schema_version" in graph else None
    if not isinstance(symbols, list) or not all(isinstance(item, dict) and isinstance(item.get("id"), str) and (
            item.get("description") is None or isinstance(item["description"], dict)
            and isinstance(item["description"].get("text"), str)) for item in symbols):
        raise ValueError(f"{path} is not a system map page")
    if "symbols" not in graph or not all("code" in item and "description" in item for item in symbols):
        raise ValueError(f"{path} was made by an older version, which did not record the code of each symbol; "
                         "its descriptions cannot be reused, so run the command without --earlier")
    return graph


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        super().error(printable(message))


def relative_to_page(item: object, root: Path, folder: Path) -> object:
    """Return the graph with every evidence path made relative to the folder of the page."""
    return map_evidence(item, lambda place: {
        **place, "path": Path(os.path.relpath(root / str(place["path"]), folder)).as_posix()})


def write_json(path: Path, content: object) -> None:
    path.write_text(json.dumps(content, indent=1, ensure_ascii=False), encoding="utf-8", errors="backslashreplace")


def main() -> None:
    parser = Parser(description=__doc__)
    parser.add_argument("source", type=Path, help="source tree to analyze")
    parser.add_argument("output", type=Path, help="HTML file to write")
    parser.add_argument("--descriptions", type=Path, nargs="+", default=[], metavar="JSON",
                        help="files that map symbol ids to model-written descriptions")
    parser.add_argument("--earlier", type=Path, metavar="HTML",
                        help="earlier page of this source tree; the map shows the changes since then, and reuses the descriptions of "
                             "unchanged symbols")
    parser.add_argument("--environment", metavar="NAME",
                        help="target ROS environment, such as humble; the default is that of the sourced ROS environment")
    parser.add_argument("--undescribed", type=Path, metavar="JSON",
                        help="write the symbols that still need a description to this file")
    parser.add_argument("--require-descriptions", action="store_true",
                        help="write no page and exit with status 3 when a symbol has no description")
    parser.add_argument("--external-uses", type=Path, metavar="JSON",
                        help="write the external packages that the source uses, with version candidates, to this file")
    parser.add_argument("--external-sources", type=Path, metavar="DIR",
                        help="fetched files of external packages, one folder for each package, with their sources.json")
    parser.add_argument("--runtime-snapshot", type=Path, metavar="JSON",
                        help="file from capture_runtime.py; the observed nodes are compared with the launch views")
    args = parser.parse_args()
    # Python quotes the analyzed source in these, with its control characters.
    warnings.simplefilter("ignore", SyntaxWarning)
    root = args.source.resolve()
    if not root.is_dir():
        parser.error(f"source directory does not exist: {root}")
    try:
        descriptions = read_descriptions(args.descriptions)
        earlier = read_earlier(args.earlier) if args.earlier else None
        revision = map_revision(root, args.output.parent.resolve(), args.environment)
        observed = read_snapshot(args.runtime_snapshot) if args.runtime_snapshot else None
    except ValueError as error:
        parser.error(str(error))
    for item in revision["repositories"]:
        if item["commit"] is None:
            folder = root / item["folder"]
            say(f"warning: git gives no commit for {folder}, so the map shows none; `git -C {shlex.quote(str(folder))} status` "
                  "can tell why", file=sys.stderr)
    try:
        graph = extract(root, args.external_sources)
    except ExternalSourceError as error:
        parser.error(str(error))
    symbols, instances = graph["symbols"], graph["instances"]
    reused = {key: text for key, text in reusable(symbols, earlier["symbols"] if earlier else []).items() if key not in descriptions}
    for symbol_id in describe(symbols, {**reused, **descriptions}):
        say(f"warning: a description names no symbol in this source: {symbol_id}", file=sys.stderr)
    missing = undescribed(symbols)
    graph["revision"] = revision
    if earlier and "revision" in earlier:
        try:
            if not is_revision(earlier["revision"]):
                raise ValueError("its revision is not valid")
            check_places(earlier)
            graph["comparison"] = compare(graph, earlier, root)
        except (AttributeError, LookupError, OSError, RecursionError, TypeError, ValueError) as error:
            parser.error(f"{args.earlier} is damaged or from a version that this one cannot compare: {type(error).__name__}: {error}")
    elif earlier:
        say(f"warning: {args.earlier} was made by an older version, which did not record its source revision; its descriptions are "
              "reused, but the map does not show the changes since then", file=sys.stderr)
    if observed:
        graph["runtime"] = compare_runtime(graph, observed)
    packages = graph["external_packages"]
    if args.external_uses:
        write_json(args.external_uses, {"packages": packages, "unresolved": graph["external_unresolved"],
                                        "repositories": graph["dependency_repositories"]})
    if args.undescribed:
        write_json(args.undescribed, missing)
    if args.require_descriptions and missing:
        where = f"{args.undescribed} lists them" if args.undescribed else "add --undescribed <file> to list them"
        say(f"error: {len(missing)} of {len(symbols)} symbols have no description; {where}. No page was written.", file=sys.stderr)
        parser.exit(3)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    same_file = args.earlier is not None and args.output.exists() and args.output.samefile(args.earlier)
    # File names and Python strings can hold a lone surrogate; as `\\udce9` it is valid in the embedded JSON.
    args.output.write_text(render(relative_to_page(graph, root, args.output.parent.resolve())), encoding="utf-8",
                           errors="backslashreplace")
    say(f"Wrote {args.output} ({len(graph['nodes'])} nodes, {len(graph['connections'])} connections)")
    say(f"{sum(not item['implementations'] for item in instances)} of {len(instances)} node instances from launch files "
          "have no known implementation")
    say(f"{sum(not item['source'] for item in packages)} of {len(packages)} external packages were not read")
    if observed:
        say(f"{sum(not node['infrastructure'] for node in observed['nodes'])} observed nodes read from {args.runtime_snapshot}")
    if args.earlier:
        say(f"{len(reused)} descriptions reused from {args.earlier}")
    if "comparison" in graph:
        changes = graph["comparison"]["changes"]
        say(f"{len(changes)} changes since the earlier map")
        for note in graph["comparison"]["notes"]:
            say(f"note: {note}")
        if changes and same_file:
            say(f"warning: the new page replaced {args.earlier}; to see these changes in the next map too, run the command with a copy of "
                  "the earlier page", file=sys.stderr)
    say(f"{len(missing)} of {len(symbols)} symbols have no description")


if __name__ == "__main__":
    main()
