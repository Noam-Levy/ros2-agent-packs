"""Find the node implementations that package executables and components run."""

from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from cpp_names import NO_ARGUMENTS, CppNames, NodeName, no_name
from cpp_names import Place as CppPlace
from cpp_source import CppFile, arguments, find_line
from python_names import Place, PyNames
from python_source import PyFile, created_node
from python_values import PyValues
from ros_source import evidence, read_source
from symbol_index import Symbol, SymbolIndex


CMAKE_TOKEN = re.compile(r'#\[\[.*?\]\]|#[^\n]*|"(?:\\.|[^"\\])*"|[()]|[^\s()"#]+', re.DOTALL)
CPP_REGISTERED = re.compile(r"\b(?:RCLCPP_COMPONENTS_REGISTER_NODE|CLASS_LOADER_REGISTER_CLASS)\s*\(\s*([\w:]+)")
CPP_CONSTRUCTED = re.compile(
    r"\bmake_(?:shared|unique)\s*<\s*([\w:]+)\s*>|\bnew\s+([\w:]+)|\b([\w:]+)::make_(?:shared|unique)\s*\("
    r"|(?<![\w:])((?:\w+::)*\w+)\s+\w+\s*[({;]")
LIST_CHANGES = {"INSERT", "PREPEND", "FILTER", "TRANSFORM", "POP_BACK", "POP_FRONT"}
SKIPPED_SOURCES = {"WIN32", "MACOSX_BUNDLE", "EXCLUDE_FROM_ALL"}


@dataclass
class Executable:
    path: Path
    line: int
    sources: list[Path] = field(default_factory=list)
    plugin: str | None = None
    function: str | None = None


def cmake_commands(text: str) -> list[tuple[str, list[str], int]]:
    commands: list[tuple[str, list[str], int]] = []
    depth, previous = 0, None
    for match in CMAKE_TOKEN.finditer(text):
        token = match.group()
        if token.startswith("#"):
            continue
        if token == "(":
            depth += 1
            if depth == 1 and previous:
                commands.append((previous.group().lower(), [], find_line(text, previous.start())))
        elif token == ")":
            depth = max(0, depth - 1)
        elif depth and commands:
            commands[-1][1].append(token)
        previous = match
    return commands


class CMakePackage:
    """The executables and components that one CMake package declares."""

    def __init__(self, folder: Path, add_executable, add_component) -> None:
        self.add_executable, self.add_component = add_executable, add_component
        self.functions: dict[str, tuple[list[str], list]] = {}
        self.targets: dict[str, list[tuple[Path, int, list[Path]]]] = {}
        self.renamed: dict[str, str] = {}
        self.branches = 0
        self.reading: set[Path] = set()
        self.read(folder, {})
        for target, declarations in self.targets.items():
            for path, line, sources in declarations:
                add_executable(self.renamed.get(target, target), Executable(path, line, sources))

    def read(self, folder: Path, variables: dict[str, str | None], parent=None) -> None:
        """Run the file of a folder; `parent` holds the variables that PARENT_SCOPE changes."""
        folder = Path(os.path.normpath(folder))
        file = folder / "CMakeLists.txt"
        if file.is_file() and folder not in self.reading and (source := read_source(file)) is not None:
            self.reading.add(folder)
            for name in ("CMAKE_CURRENT_SOURCE_DIR", "CMAKE_CURRENT_LIST_DIR"):
                variables[name] = str(folder)
            self.run(cmake_commands(source), variables, file, 0, parent)
            self.reading.discard(folder)

    def expand(self, arguments: list[str], variables: dict[str, str | None]) -> list[str]:
        found = []
        for argument in arguments:
            text = argument[1:-1] if argument.startswith('"') else argument
            for _ in range(5):
                text = re.sub(r"\$\{(\w+)\}", lambda m: m.group() if variables.get(m.group(1)) is None
                              else str(variables[m.group(1)]), text)
            found.extend([text] if argument.startswith('"') else filter(None, text.split(";")))
        return found

    def run(self, commands: list, variables: dict[str, str | None], file: Path, depth: int, parent=None) -> None:
        i = 0
        while i < len(commands):
            name, raw, line = commands[i]
            i += 1
            args = self.expand(raw, variables)
            if name in {"function", "macro", "foreach"}:
                start, nested = i, 1
                while i < len(commands) and nested:
                    nested += {name: 1, "end" + name: -1}.get(commands[i][0], 0)
                    i += 1
                body = commands[start:i - 1]
                if name != "foreach" and args:
                    self.functions[args[0].lower()] = (name, args[1:], body)
                elif args and depth < 20:
                    items = args[1:]
                    if items[:1] == ["IN"]:
                        items = [value for item in items[1:] if item not in {"LISTS", "ITEMS"}
                                 for value in ((variables.get(item) or "").split(";") if "LISTS" in items else [item])]
                    outer = variables.get(args[0])
                    for item in [None] if "RANGE" in items else filter(None, items):
                        variables[args[0]] = item
                        self.run(body, variables, file, depth + 1, parent)
                    variables[args[0]] = outer
            elif name == "if":
                self.branches += 1
            elif name == "endif":
                self.branches -= 1
            elif name == "project" and args:
                variables.update({"PROJECT_NAME": args[0], "CMAKE_PROJECT_NAME": args[0],
                                  "PROJECT_SOURCE_DIR": str(file.parent), "CMAKE_SOURCE_DIR": str(file.parent)})
            elif name == "set" and args:
                stop = next((n for n, item in enumerate(args) if item in {"CACHE", "PARENT_SCOPE"}), len(args))
                value = ";".join(args[1:stop])
                # Every branch is read, so a value that depends on the branch is not known.
                target = variables if parent is None or "PARENT_SCOPE" not in args else parent
                same = not self.branches or target.get(args[0], value) == value
                target[args[0]] = value if same else None
            elif name == "list" and len(args) > 2 and args[0] == "APPEND":
                known = variables.get(args[1], "")
                variables[args[1]] = None if known is None or self.branches else ";".join(filter(None, [known, *args[2:]]))
            elif name == "list" and len(args) > 2 and args[0] == "REMOVE_ITEM":
                known = variables.get(args[1])
                variables[args[1]] = None if known is None or self.branches else ";".join(
                    item for item in known.split(";") if item not in args[2:])
            elif name == "list" and len(args) > 1 and args[0] in LIST_CHANGES:
                variables[args[1]] = None
            elif name == "add_subdirectory" and args and depth < 20:
                self.read(file.parent / args[0], dict(variables), variables)
            elif name in {"add_executable", "ament_auto_add_executable"} and args and not {"ALIAS", "IMPORTED"} & set(args):
                folder = Path(variables["CMAKE_CURRENT_SOURCE_DIR"] or file.parent)
                found = file, line, [folder / item for item in args[1:] if item not in SKIPPED_SOURCES]
                if found not in self.targets.setdefault(args[0], []):
                    self.targets[args[0]].append(found)
            elif name == "set_target_properties" and "OUTPUT_NAME" in args[:-1]:
                self.renamed[args[0]] = args[args.index("OUTPUT_NAME") + 1]
            elif name == "rclcpp_components_register_node" and "PLUGIN" in args[:-1]:
                plugin = args[args.index("PLUGIN") + 1]
                self.add_component(plugin, file, line)
                if "EXECUTABLE" in args[:-1]:
                    self.add_executable(args[args.index("EXECUTABLE") + 1], Executable(file, line, plugin=plugin))
            elif name == "rclcpp_components_register_nodes":
                for plugin in args[1:]:
                    self.add_component(plugin, file, line)
            elif name == "install" and args[:1] in (["PROGRAMS"], ["FILES"]) and "DESTINATION" in args[:-1]:
                end = args.index("DESTINATION")
                if args[end + 1].startswith("lib/"):
                    renamed = args[args.index("RENAME") + 1] if "RENAME" in args[:-1] else None
                    for script in args[1:end]:
                        self.add_executable(renamed or Path(script).name, Executable(file, line, [file.parent / script]))
            elif name in self.functions and depth < 20:
                kind, parameters, body = self.functions[name]
                given = {**dict(zip(parameters, args)), "ARGN": ";".join(args[len(parameters):])}
                if kind == "function":
                    self.run(body, {**variables, **given}, file, depth + 1, variables)
                    continue
                # A macro runs in the scope of its caller; only its parameters are its own.
                outer = {key: variables.get(key) for key in given}
                variables.update(given)
                self.run(body, variables, file, depth + 1, parent)
                variables.update(outer)


class Implementations:
    """Links a package executable or component to the node implementations it runs, with the evidence."""

    def __init__(self, root: Path, packages: dict[str, list[Path]], python: list[PyFile], cpp: list[CppFile],
                 symbols: SymbolIndex, node_ids: dict[tuple, str], cpp_names: CppNames, python_names: PyNames) -> None:
        self.cpp_names, self.python_names = cpp_names, python_names
        self.root, self.packages, self.symbols, self.node_ids = root, packages, symbols, node_ids
        self.sources: dict[Path, PyFile | CppFile] = {file.path: file for file in [*python, *cpp]}
        self.executables: dict[tuple[str, str], list[Executable]] = {}
        self.components: dict[tuple[str, str], list[tuple[Path, int]]] = {}
        for package, folders in packages.items():
            for folder in folders:
                self.read_package(package, folder)
        for file in cpp:
            for match in CPP_REGISTERED.finditer(file.code):
                registered = self.components.setdefault((file.package, match.group(1).removeprefix("::")), [])
                # The registration in C++ is closer to the class than the one in CMakeLists.txt.
                registered[:] = [item for item in registered if item[0] in self.sources]
                registered.append((file.path, find_line(file.code, match.start())))

    def read_package(self, package: str, folder: Path) -> None:
        def executable(name: str, item: Executable) -> None:
            self.executables.setdefault((package, name), []).append(item)

        def component(plugin: str, path: Path, line: int) -> None:
            self.components[package, plugin] = [(path, line)]

        CMakePackage(folder, executable, component)
        setup = self.sources.get(folder / "setup.py")
        for item in ast.walk(setup.tree) if setup else ():
            if not isinstance(item, ast.Dict):
                continue
            for key, value in zip(item.keys, item.values):
                if isinstance(key, ast.Constant) and key.value == "console_scripts":
                    values = PyValues(setup)
                    for entry in values.items(value):
                        text = values.resolve(entry)[0]
                        match = re.fullmatch(r"\s*(\S+)\s*=\s*([\w.]+)\s*:\s*(\w+).*", text) if isinstance(text, str) else None
                        if match:
                            module = folder / match.group(2).replace(".", "/")
                            executable(match.group(1), Executable(
                                setup.path, entry.lineno, [module.with_name(module.name + ".py"), module / "__init__.py"],
                                function=match.group(3)))

    def class_node(self, symbol: Symbol | None) -> str | None:
        return self.node_ids.get((symbol.file.path, symbol.name)) if symbol and symbol.kind == "class" else None

    def component(self, package: str, plugin: str) -> tuple[list[str], list, str | None]:
        plugin = plugin.removeprefix("::")
        registered = self.components.get((package, plugin))
        if not registered:
            return [], [], f"no registration of component {plugin} was found in package {package}"
        chain = [evidence(path, self.root, line) for path, line in registered]
        named = [symbol for symbol in self.symbols.named.get(plugin.split("::")[-1], ()) if symbol.kind == "class"
                 and isinstance(symbol.file, CppFile) and symbol.qualified == plugin and symbol.file.package == package]
        classes = {}
        for path, _ in registered:
            only = self.symbols.only(named, self.sources[path], True) if path in self.sources else None
            classes.update({symbol.id: symbol for symbol in ([only] if only else named)})
        nodes = {self.class_node(symbol) for symbol in classes.values()} - {None}
        if len(nodes) > 1:
            return [], chain, f"package {package} has more than one class {plugin}"
        return (sorted(nodes), chain, None) if nodes else ([], chain, f"the class of component {plugin} is not a recognized node")

    def constructed(self, item: Executable) -> list[tuple[str, PyFile | CppFile, str, ast.Call | int, bool]]:
        """Return (node, file, name, call or position, is a class) for each node that an executable constructs."""
        found = []
        for file in self.read_sources(item):
            is_python = isinstance(file, PyFile)
            for name, place, is_class in python_constructed(file, item.function) if is_python else cpp_constructed(file):
                if is_class:
                    node = self.class_node(self.symbols.python_name(file, name) if is_python else self.symbols.cpp_class(file, name))
                else:
                    node = self.node_ids.get((file.path, name))
                if node:
                    found.append((node, file, name, place, is_class))
        return found

    def read_sources(self, item: Executable) -> list[PyFile | CppFile]:
        return [self.sources[path] for path in (Path(os.path.normpath(path)) for path in item.sources) if path in self.sources]

    def node_name(self, package: str, target: str, is_plugin: bool, node: str) -> NodeName:
        """Return the name that the code gives to a node which an executable or component runs."""
        key = next(key for key, value in self.node_ids.items() if value == node)
        found = self.executables.get((package, target), [])
        if is_plugin or found and found[0].plugin:
            return self.cpp_names.node_name(key, None)
        names = []
        for other, file, name, place, is_class in self.constructed(found[0]) if found else ():
            if other != node:
                continue
            if isinstance(file, PyFile):
                here = Place(file, None)
                names.append(self.python_names.node_name(key, place, here) if is_class else self.python_names.called(place, 0, here))
            elif is_class:
                opening = re.compile(r"[^(){};]*(?=[({])").match(file.code, place)
                given = arguments(file.code, file.source, opening.end()) if opening else None
                texts = given[0] if given else []
                called = self.cpp_names.node_name(key, [self.cpp_names.tree(text, CppPlace(file, place, None)) for text in texts])
                names.append(self.cpp_names.with_options(called, file, texts))
            else:
                names.append(self.cpp_names.created(file, place, name))
            if not isinstance(file, PyFile) and NO_ARGUMENTS.search(file.code):
                names[-1] = replace(names[-1], has_own_arguments=True)
        same = names and all(name == names[0] for name in names)
        return names[0] if same else no_name("the executable gives this node different names", node)

    def bases(self, node: str) -> list[tuple[str, set[str]]]:
        """Return the base classes of a node that are nodes, with the functions that the node replaces in each of them."""
        key = next(key for key, value in self.node_ids.items() if value == node)
        names = self.python_names if key[0].suffix == ".py" else self.cpp_names
        found, pending = [], [(key, set())]
        for current, replaced in pending:
            replaced = replaced | names.methods(current)
            for parent in names.graph.parents(current):
                if parent in self.node_ids and parent not in [item for item, _ in pending]:
                    pending.append((parent, replaced))
                    found.append((self.node_ids[parent], replaced))
        return found

    def started(self, item: Executable) -> tuple[dict[str, dict[str, object]], str | None]:
        """Return the nodes that an executable constructs, with the place, or the reason why none is known."""
        variable = next((path.name for path in item.sources if "${" in path.name), None)
        if not self.read_sources(item):
            if variable:
                return {}, f"the source files of this executable depend on {variable}, which the map does not know"
            return {}, "no source file of this executable was read"
        nodes: dict[str, dict[str, object]] = {}
        for node, file, _, place, _ in self.constructed(item):
            nodes.setdefault(node, evidence(file.path, self.root, place.lineno if isinstance(file, PyFile) else find_line(file.code, place)))
        return nodes, None if nodes else "no recognized node is constructed where this executable starts"

    def executable(self, package: str, name: str) -> tuple[list[str], list, str | None]:
        found = self.executables.get((package, name), [])
        if not found:
            return [], [], f"no executable {name} was found in the build files of package {package}"
        chain = [evidence(item.path, self.root, item.line) for item in found]
        if len(found) > 1:
            return [], chain, f"package {package} declares executable {name} more than once"
        if found[0].plugin:
            nodes, more, note = self.component(package, found[0].plugin)
            return nodes, chain + [entry for entry in more if entry not in chain], note
        started, note = self.started(found[0])
        return sorted(started), chain + [started[node] for node in sorted(started)], note

    def link(self, instance: dict[str, object]) -> None:
        """Add the implementations of a node instance, or the reason why none is known."""
        found = self.find((instance["package"] or {}).get("value"), (instance["plugin"] or instance["executable"] or {}).get("value"),
                          bool(instance["plugin"]))
        instance.update(zip(("implementations", "implementation_evidence", "implementation_note"), found))

    def find(self, package: object, target: object, is_plugin: bool) -> tuple[list[str], list, str | None]:
        """Return the nodes that an executable or component runs, the evidence, and the reason when none is known."""
        if not isinstance(package, str) or not isinstance(target, str):
            return [], [], "the package or executable name is not resolved"
        if package not in self.packages:
            return [], [], f"package {package} is not in the source boundary"
        return self.component(package, target) if is_plugin else self.executable(package, target)


def cpp_constructed(file: CppFile) -> list[tuple[str, int, bool]]:
    """Return (name, position, is a class) for what main() constructs, also through functions of the same file."""
    functions = [(start, end, function.name) for _, start, end, function in file.functions
                 if not any(first <= start < last for _, first, last, _ in file.classes)]
    reached = [item for item in functions if item[2] == "main"]
    for start, end, _ in reached:
        called = set(re.findall(r"(?<![\w.])(?<!->)(\w+)\s*(?:<[^<>;]*>)?\s*\(", file.code[start:end]))
        reached.extend(item for item in functions if item[2] in called and item not in reached)
    found = [(next(filter(None, match.groups())), match.start(), True) for match in CPP_CONSTRUCTED.finditer(file.code)]
    found += [(name, position, False) for name, position in file.created]
    return [(name.removeprefix("::"), position, is_class) for name, position, is_class in found
            if any(start <= position < end for start, end, _ in reached)]


def python_constructed(file: PyFile, function: str | None) -> list[tuple[str, ast.Call, bool]]:
    """Return (name, call, is a class) for the calls that run when a function, or the module itself, starts."""
    functions = {item.name: item for item in file.tree.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))}
    pending = [functions[function]] if function in functions else [
        item for item in file.tree.body if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    found, seen = [], set()
    while pending:
        for item in ast.walk(pending.pop(0)):
            if not isinstance(item, ast.Call):
                continue
            name = file.full_name(item.func)
            if name in functions and name not in seen:
                seen.add(name)
                pending.append(functions[name])
            elif node := created_node(file, item):
                found.append((node, item, False))
            else:
                found.append((name, item, True))
    return found
