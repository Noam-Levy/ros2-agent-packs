"""External packages: what the selected source uses, and the files of them that the agent fetched at a fixed commit."""

from __future__ import annotations

import ast
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

from cpp_source import CppFile, blank, find_line
from dependency_versions import Candidates, is_conflict
from executables import Implementations
from interface_source import canonical
from launch_source import SHARE
from python_source import PyFile, dotted, python_argument
from python_values import SHARE_FUNCTIONS
from ros_source import evidence, map_evidence, read_source
from source_boundary import package_name


# The words of a command, in one string or in a list of strings.
GAP = r"""(?:\s+|['"]\)?\s*,\s*['"])"""
ROS2_COMMAND = re.compile(rf"\bros2{GAP}(run|launch){GAP}(\w[\w-]*){GAP}([\w./-]+)")
MANIFEST = "sources.json"
CPP_INTERFACE = re.compile(r"(?<![\w:])(?:::)?\w+::(?:msg|srv|action)::[A-Z]\w*")
CPP_HEADER = re.compile(r'^[ \t]*#[ \t]*include[ \t]*["<]((\w+)/(msg|srv|action)/(?:\w+/)*(\w+)\.\w+)[">]', re.MULTILINE)
FIELD = re.compile(r"^[ \t]*(\w+/)?(?:msg/)?([A-Z]\w*)(?:\[[^\]\n]*\])?[ \t]+[A-Za-z]\w*", re.MULTILINE)
SHARE_TEXT = re.compile(r"""(?:find-pkg-share\s+|(?:FindPackageShare|get_package_share_\w+)\(\s*(?:\w+\s*=\s*)?['"])([\w-]+)""")


class ExternalSourceError(ValueError):
    """The fetched files or their `sources.json` cannot be used."""


@dataclass
class Tree:
    """What was read from one source tree: the selected source, or one external package."""
    root: Path
    graph: dict[str, object]
    implementations: Implementations
    python: list[PyFile]
    cpp: list[CppFile]
    packages: set[str]  # also those with only test code
    pin: Callable[[dict[str, object]], dict[str, object]] = lambda found: found  # gives a location for the page


@dataclass
class ExternalSource:
    """The fetched files of one package and the revision that they come from."""
    package: str
    folder: Path
    url: str
    commit: str
    package_url: str

    @property
    def prefix(self) -> str:
        return f"external:{self.package}/"

    def pin(self, place: dict[str, object]) -> dict[str, object]:
        path = str(place["path"])
        return {**place, "path": self.prefix + path,
                "url": f"{self.package_url}/{quote(os.fsencode(path))}#L{place['line']}"}

    def record(self) -> dict[str, object]:
        version = ElementTree.fromstring(read_source(self.folder / "package.xml") or "").findtext("version")
        return {"url": self.url, "commit": self.commit, "package_url": self.package_url, "version": version and version.strip()}


def checked_url(value: object, name: str) -> str:
    """Return a URL that is safe to show and to link."""
    text = value if isinstance(value, str) else ""
    try:
        parts = urlsplit(text)
        known = parts.scheme in {"http", "https"} and parts.hostname and re.fullmatch(r"[!-~]+", text) \
            and not re.search(r"""[\\"'<>?#]""", text)
    except ValueError:
        known = False
    if not known:
        raise ExternalSourceError(f"{name} must be an http or https URL without a query")
    if "@" in parts.netloc:
        raise ExternalSourceError(f"{name} must not hold credentials")
    if any(unquote(part) in {".", ".."} for part in parts.path.split("/")):
        raise ExternalSourceError(f"{name} must not hold . or .. as a part")
    return text.rstrip("/")


def read_sources(directory: Path, root: Path) -> list[ExternalSource]:
    """Return the packages in a directory of fetched files, as its `sources.json` describes them."""
    directory = directory.resolve()
    if directory == root or root in directory.parents or directory in root.parents:
        raise ExternalSourceError(f"{directory} must be outside of the source root, and must not contain it")
    manifest = directory / MANIFEST
    try:
        content = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise ExternalSourceError(f"cannot read {manifest}: {error}") from error
    if not isinstance(content, dict) or not all(isinstance(entry, dict) for entry in content.values()):
        raise ExternalSourceError(f"{manifest} must be a JSON object that gives url, commit and package_url for each package")
    if unknown := sorted(path.name for path in directory.iterdir() if path.name not in {*content, MANIFEST}):
        raise ExternalSourceError(f"{manifest} has no entry for {', '.join(unknown)}")
    found = []
    for package, entry in sorted(content.items()):
        name = f"{manifest}: {package}"
        if not re.fullmatch(r"\w[\w-]*", package):
            raise ExternalSourceError(f"{name} is not a package name")
        url, package_url = (checked_url(entry.get(key), f"{name}: {key}") for key in ("url", "package_url"))
        commit = entry.get("commit")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
            raise ExternalSourceError(f"{name}: commit must be a full commit hash, not a branch, tag or short hash")
        if not package_url.startswith(url.removesuffix(".git") + "/") or commit not in package_url.split("/"):
            raise ExternalSourceError(f"{name}: package_url must be the page of the package folder in {url} at commit {commit}")
        check_folder(directory / package, name, package)
        found.append(ExternalSource(package, directory / package, url, commit, package_url))
    return found


def check_folder(folder: Path, name: str, package: str) -> None:
    for path in [folder, *sorted(folder.rglob("*"))]:
        if path.is_symlink():
            raise ExternalSourceError(f"{name}: {path} is a link; only files of the package itself can be used")
        if path.exists() and not os.access(path, os.R_OK):
            raise ExternalSourceError(f"{name}: cannot read {path}")
    if not (folder / "package.xml").is_file():
        raise ExternalSourceError(f"{name}: {folder / 'package.xml'} does not exist; fetch it with the other files")
    if (found := package_name(folder / "package.xml")) != package:
        raise ExternalSourceError(f"{name}: package.xml names the package {found}")
    if inner := next((path for path in sorted(folder.rglob("package.xml")) if path.parent != folder), None):
        raise ExternalSourceError(f"{name}: {inner} belongs to another package; give each package its own folder")


def pin_tree(tree: Tree, source: ExternalSource) -> None:
    """Mark everything in the graph of an external package, and give it ids and links of its own."""
    graph = tree.graph = map_evidence(tree.graph, source.pin)
    prefix, tree.pin = source.prefix, source.pin
    for item in [*graph["nodes"], *graph["launch_files"], *graph["instances"], *graph["symbols"]]:
        item["external"] = True
    for file in graph["launch_files"]:
        file["id"] = prefix + file["id"]
    for instance in graph["instances"]:
        instance.update(id=prefix + instance["id"], launch_file=prefix + instance["launch_file"])
    for symbol in graph["symbols"]:
        symbol.update(id=prefix + symbol["id"], parent=symbol["parent"] and prefix + symbol["parent"],
                      calls=[prefix + called for called in symbol["calls"]],
                      bases=[{**base, "symbol": base["symbol"] and prefix + base["symbol"]} for base in symbol["bases"]])


def setting_text(item: dict[str, object] | None) -> tuple[str | None, str | None]:
    """Return the text of a setting, also a default, and a note when it is only a default."""
    if item is None:
        return None, None
    if isinstance(item["value"], str):
        return item["value"], None
    return (item["default"], "from the default of a launch argument") if isinstance(item["default"], str) else (None, None)


def shared_file(path: dict[str, object]) -> tuple[str | None, str, str | None]:
    """Return (package, path in the package, note) for a file that a launch file names."""
    text, note = setting_text(path)
    if text is not None and text.startswith(SHARE):
        package, _, rest = text[len(SHARE):].partition(")")
        return package.strip(), rest.strip("/"), note
    if text is None and (match := SHARE_TEXT.search(str(path["expression"]))):
        return match.group(1), str(path["expression"]), "the file name is not resolved"
    return None, str(path["expression"]), note


def share_lookups(path: Path):
    """Yield (package, line) for each share folder that a launch file looks up."""
    text = read_source(path) or ""
    try:
        for item in ast.walk(ast.parse(text)):
            if isinstance(item, ast.Call) and dotted(item.func).split(".")[-1] in SHARE_FUNCTIONS:
                name = python_argument(item, 0, "package") or python_argument(item, 0, "package_name")
                if isinstance(name, ast.Constant) and isinstance(name.value, str):
                    yield name.value, item.lineno
    except (SyntaxError, ValueError, RecursionError):
        text = re.sub(r"<!--.*?-->|^[ \t]*#[^\n]*", lambda m: blank(m.group()), text, flags=re.DOTALL | re.MULTILINE)
        for match in SHARE_TEXT.finditer(text):
            yield match.group(1), find_line(text, match.start())


def namespaces(file: CppFile) -> set[str]:
    """Return the last two parts of each namespace that a file declares."""
    found = set()
    for start, end, _ in file.namespaces:
        around = sorted(item for item in file.namespaces if item[0] <= start and end <= item[1])
        found.add("::".join("::".join(name for _, _, name in around).split("::")[-2:]))
    return found


def interface_mentions(tree: Tree):
    """Yield (package, kind, name, file, line) for each interface that code or a definition names."""
    for file in tree.python:
        for item in ast.walk(file.tree):
            if isinstance(item, ast.ImportFrom) and item.module and not item.level:
                for alias in item.names:
                    if name := canonical(f"{item.module}.{alias.name}"):
                        yield name.split("/")[0], "interface", name, file.path, item.lineno
                    elif alias.name == "*" and (match := re.fullmatch(r"(\w+)\.(msg|srv|action)", item.module)):
                        yield match.group(1), "interface module", "/".join(match.groups()), file.path, item.lineno
            elif isinstance(item, ast.Attribute) and (name := canonical(file.full_name(item))):
                if name.split("/")[2][:1].isupper():
                    yield name.split("/")[0], "interface", name, file.path, item.lineno
    named: dict[str, str] = {}
    # A project can have a namespace such as `robot::action` that holds no interfaces.
    own = {scope for file in tree.cpp for scope in namespaces(file)}
    own -= {f"{match.group(2)}::{match.group(3)}" for file in tree.cpp for match in CPP_HEADER.finditer(file.source)}
    for file in tree.cpp:
        for match in CPP_INTERFACE.finditer(file.code):
            name = str(canonical(match.group()))
            if "::".join(name.split("/")[:2]) in own:
                continue
            named[name.replace("_", "").lower()] = name
            yield name.split("/")[0], "interface", name, file.path, find_line(file.code, match.start())
    for file in tree.cpp:
        for match in CPP_HEADER.finditer(file.source):
            header, package, kind, stem = match.groups()
            if name := named.get(f"{package}/{kind}/{stem.split('__')[0]}".replace("_", "").lower()):
                yield package, "interface", name, file.path, find_line(file.source, match.start())
            else:
                yield package, "interface header", header, file.path, find_line(file.source, match.start())
    for interface in tree.graph["interfaces"]:
        for definition in interface["definitions"]:
            text = re.sub(r"#.*", "", definition["content"])
            for match in FIELD.finditer(text):
                package = (match.group(1) or interface["name"]).split("/")[0]
                yield (package, "interface", f"{package}/msg/{match.group(2)}", tree.root / definition["evidence"]["path"],
                       find_line(text, match.start(2)))


class Uses:
    """The uses of external packages, collected from all source trees."""

    def __init__(self, selected: set[str]) -> None:
        self.selected = selected
        self.packages: dict[str, dict[tuple[str, str], dict[str, object]]] = {}
        self.unresolved: list[dict[str, object]] = []

    def add(self, package: str, kind: str, name: str, place: dict[str, object], read: bool, note: str | None = None) -> None:
        if package in self.selected:
            return
        use = self.packages.setdefault(package, {}).setdefault(
            (kind, name), {"kind": kind, "name": name, "read": read, "note": note, "places": []})
        if place not in use["places"]:
            use["places"].append(place)

    def add_unresolved(self, kind: str, item: dict[str, object], place: dict[str, object]) -> None:
        self.unresolved.append({"kind": kind, "expression": item["expression"], "evidence": place})


class ExternalPackages:
    """Joins the external packages that were read to the graph of the selected source, and lists what it uses."""

    def __init__(self, selected: Tree, others: list[tuple[ExternalSource, Tree]]) -> None:
        self.selected, self.others = selected, {source.package: (source, tree) for source, tree in others}
        for package in self.others:
            if package in selected.packages:
                raise ExternalSourceError(f"package {package} is in the selected source, so it cannot be external")
        self.trees = [selected, *(tree for _, tree in others)]
        self.uses = Uses(selected.packages)
        for tree in self.trees:
            self.add_interfaces(tree)
        # Pinning changes the ids of launch files, which are paths until then.
        lookups = [(package, self.place(tree, tree.root / file["id"], line))
                   for tree in self.trees for file in tree.graph["launch_files"]
                   for package, line in share_lookups(tree.root / file["id"])]
        for source, tree in others:
            pin_tree(tree, source)
        for tree in self.trees:
            self.add_launches(tree)
        # A use in the same launch file already shows why its package is looked up.
        launched = {(name, place["path"]) for name, uses in self.uses.packages.items() for use in uses.values()
                    for place in use["places"]}
        for package, place in lookups:
            if (package, place["path"]) not in launched:
                self.uses.add(package, "package folder", package, place, package in self.others)
        self.merge()

    def place(self, tree: Tree, path: Path, line: int) -> dict[str, object]:
        return self.pin(tree, evidence(path, tree.root, line))

    def pin(self, tree: Tree, found: dict[str, object]) -> dict[str, object]:
        source = next((source for source, other in self.others.values() if other is tree), None)
        return source.pin(found) if source else found

    def other_tree(self, tree: Tree, package: str) -> Tree | None:
        """Return the tree that holds a package, when it is not the tree that names it."""
        owners = [other for other in self.trees if package in other.implementations.packages]
        return owners[0] if owners and owners[0] is not tree else None

    def add_interfaces(self, tree: Tree) -> None:
        defined = {item["name"] for _, other in self.others.values() for item in other.graph["interfaces"] if item["definitions"]}
        seen = set()
        for package, kind, name, path, line in interface_mentions(tree):
            # rclpy.action holds the classes for actions, not interfaces. One place for each file is enough.
            if package != "rclpy" and (kind, name, path) not in seen:
                seen.add((kind, name, path))
                self.uses.add(package, kind, name, self.place(tree, path, line), name in defined)

    def add_launches(self, tree: Tree) -> None:
        for instance in tree.graph["instances"]:
            self.add_files("parameter file", [item for item in instance["parameters"] if item["kind"] == "file"], tree)
            if instance["package"] is None:
                continue
            package, note = setting_text(instance["package"])
            kind = "component" if instance["plugin"] else "executable"
            target = instance["plugin"] or instance["executable"]
            if package is None:
                self.uses.add_unresolved(kind, instance["package"], instance["evidence"])
                continue
            name, name_note = setting_text(target)
            read = bool(instance["implementations"])
            if other := self.other_tree(tree, package):
                nodes, places, missing = self.find(other, package, name, bool(instance["plugin"]))
                read = bool(nodes)
                # A default is not proof of what is launched, so it gives no link.
                if note is None and name_note is None and name is not None:
                    instance.update(implementations=nodes, implementation_evidence=places, implementation_note=missing)
                note = note or name_note or missing
            self.uses.add(package, kind, name or str((target or instance["package"])["expression"]), instance["evidence"],
                          read, note or name_note)
        for file in tree.graph["launch_files"]:
            self.add_files("launch file", file["includes"], tree)
            for include in file["includes"]:
                self.add_files("parameter file", [item for item in include["parameters"] if item["kind"] == "file"], tree)
            for item in file["unresolved"]:
                for command, package, name in ROS2_COMMAND.findall(str(item["expression"])):
                    self.add_command(command, package, name, item["evidence"], self.other_tree(tree, package))

    def find(self, tree: Tree, package: str, name: str | None, plugin: bool) -> tuple[list[str], list, str | None]:
        """Return the nodes that an executable or component of a package runs, the evidence, and the reason for none."""
        if name is None:
            return [], [], "the executable name is not resolved"
        nodes, places, missing = (tree.implementations.component if plugin else tree.implementations.executable)(package, name)
        return nodes, [self.pin(tree, item) for item in places], missing

    def add_command(self, command: str, package: str, name: str, place: dict[str, object], tree: Tree | None) -> None:
        if command == "run":
            nodes, _, missing = self.find(tree, package, name, False) if tree else ([], [], None)
            self.uses.add(package, "executable", name, place, bool(nodes), missing)
        else:
            read = tree is not None and any(str(file["id"]).split("/")[-1] == name for file in tree.graph["launch_files"])
            self.uses.add(package, "launch file", name, place, read)

    def add_files(self, kind: str, items: list[dict[str, object]], tree: Tree) -> None:
        for item in items:
            package, name, note = shared_file(item["path"])
            if package is None:
                if setting_text(item["path"])[0] is None:
                    self.uses.add_unresolved(kind, item["path"], item["evidence"])
                continue
            if other := self.other_tree(tree, package):
                paths = [Path(os.path.normpath(folder / name)) for folder in other.implementations.packages[package]]
                paths = [path for path in paths if other.root in path.parents and path.is_file()]
                item["file"] = self.place(other, paths[0], 1) if len(paths) == 1 else None
            if package not in self.selected.packages:
                item["external_package"] = package
            self.uses.add(package, kind, name, item["evidence"], item["file"] is not None, note)

    def merge(self) -> None:
        graph = self.selected.graph
        interfaces = {item["name"]: item for item in graph["interfaces"]}
        for _, tree in self.others.values():
            for key in ("nodes", "endpoints", "unattributed", "launch_files", "instances", "symbols"):
                graph[key].extend(tree.graph[key])
            for item in tree.graph["interfaces"]:
                joined = interfaces.setdefault(item["name"], {**item, "external": True})
                joined["definitions"] = joined["definitions"] or item["definitions"]
        graph["interfaces"] = [interfaces[name] for name in sorted(interfaces)]
        candidates = Candidates(self.selected.root)
        packages = []
        for name in sorted({*self.uses.packages, *self.others}):
            versions = candidates.of(name)
            packages.append({"name": name, "source": self.others[name][0].record() if name in self.others else None,
                             "uses": [use for _, use in sorted(self.uses.packages.get(name, {}).items())],
                             "versions": versions, "conflict": is_conflict(versions)})
        graph.update(external_packages=packages, external_unresolved=self.uses.unresolved,
                     dependency_repositories=candidates.repositories)
