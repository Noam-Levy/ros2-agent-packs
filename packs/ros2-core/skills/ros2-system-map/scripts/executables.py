"""Find the node implementations that package executables and components run."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from cpp_source import CPP_NODE_VARIABLE, CppFile, find_line
from python_source import PyFile
from python_values import PyValues
from ros_source import evidence


CMAKE_TOKEN = re.compile(r'#\[\[.*?\]\]|#[^\n]*|"(?:\\.|[^"\\])*"|[()]|[^\s()"#]+', re.DOTALL)
CPP_REGISTERED = re.compile(r"\b(?:RCLCPP_COMPONENTS_REGISTER_NODE|CLASS_LOADER_REGISTER_CLASS)\s*\(\s*([\w:]+)")
CPP_CONSTRUCTED = re.compile(
    r"\bmake_(?:shared|unique)\s*<\s*([\w:]+)\s*>|\bnew\s+([\w:]+)|\b([\w:]+)::make_(?:shared|unique)\s*\("
    r"|(?<![\w:])((?:\w+::)*\w+)\s+\w+\s*[({;]")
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
        self.targets: dict[str, tuple[Path, int, list[Path]]] = {}
        self.renamed: dict[str, str] = {}
        self.read(folder, {})
        for target, (path, line, sources) in self.targets.items():
            add_executable(self.renamed.get(target, target), Executable(path, line, sources))

    def read(self, folder: Path, variables: dict[str, str | None]) -> None:
        file = folder / "CMakeLists.txt"
        if file.is_file():
            for name in ("CMAKE_CURRENT_SOURCE_DIR", "CMAKE_CURRENT_LIST_DIR"):
                variables[name] = str(folder)
            self.run(cmake_commands(file.read_text(errors="replace")), variables, file, 0)

    def expand(self, arguments: list[str], variables: dict[str, str | None]) -> list[str]:
        found = []
        for argument in arguments:
            text = argument[1:-1] if argument.startswith('"') else argument
            for _ in range(5):
                text = re.sub(r"\$\{(\w+)\}", lambda m: m.group() if variables.get(m.group(1)) is None
                              else str(variables[m.group(1)]), text)
            found.extend([text] if argument.startswith('"') else filter(None, text.split(";")))
        return found

    def run(self, commands: list, variables: dict[str, str | None], file: Path, depth: int) -> None:
        i, branches = 0, 0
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
                    self.functions[args[0].lower()] = (args[1:], body)
                elif args and depth < 20:
                    items = args[1:]
                    if items[:1] == ["IN"]:
                        items = [value for item in items[1:] if item not in {"LISTS", "ITEMS"}
                                 for value in ((variables.get(item) or "").split(";") if "LISTS" in items else [item])]
                    for item in [None] if "RANGE" in items else filter(None, items):
                        self.run(body, {**variables, args[0]: item}, file, depth + 1)
            elif name == "if":
                branches += 1
            elif name == "endif":
                branches -= 1
            elif name == "project" and args:
                variables.update({"PROJECT_NAME": args[0], "CMAKE_PROJECT_NAME": args[0],
                                  "PROJECT_SOURCE_DIR": str(file.parent), "CMAKE_SOURCE_DIR": str(file.parent)})
            elif name == "set" and args:
                stop = next((n for n, item in enumerate(args) if item in {"CACHE", "PARENT_SCOPE"}), len(args))
                value = ";".join(args[1:stop])
                # Every branch is read, so a value that depends on the branch is not known.
                same = not branches or variables.get(args[0], value) == value
                variables[args[0]] = value if same else None
            elif name == "list" and len(args) > 2 and args[0] == "APPEND":
                known = variables.get(args[1], "")
                variables[args[1]] = None if known is None else ";".join(filter(None, [known, *args[2:]]))
            elif name == "add_subdirectory" and args and depth < 20:
                self.read(file.parent / args[0], dict(variables))
            elif name in {"add_executable", "ament_auto_add_executable"} and args and not {"ALIAS", "IMPORTED"} & set(args):
                folder = Path(variables["CMAKE_CURRENT_SOURCE_DIR"] or file.parent)
                self.targets[args[0]] = (file, line, [folder / item for item in args[1:] if item not in SKIPPED_SOURCES])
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
                parameters, body = self.functions[name]
                values = {**variables, **dict(zip(parameters, args)), "ARGN": ";".join(args[len(parameters):])}
                self.run(body, values, file, depth + 1)


class Implementations:
    """Links a package executable or component to the node implementations it runs, with the evidence."""

    def __init__(self, root: Path, packages: dict[str, list[Path]], python: list[PyFile], cpp: list[CppFile],
                 node_ids: set[str]) -> None:
        self.root, self.packages, self.node_ids = root, packages, node_ids
        self.sources: dict[Path, PyFile | CppFile] = {file.path: file for file in [*python, *cpp]}
        self.executables: dict[tuple[str, str], list[Executable]] = {}
        self.components: dict[tuple[str, str], tuple[Path, int]] = {}
        for package, folders in packages.items():
            for folder in folders:
                self.read_package(package, folder)
        for file in cpp:
            for match in CPP_REGISTERED.finditer(file.code):
                self.components[file.package, match.group(1).removeprefix("::")] = file.path, find_line(file.code, match.start())

    def read_package(self, package: str, folder: Path) -> None:
        def executable(name: str, item: Executable) -> None:
            self.executables.setdefault((package, name), []).append(item)

        def component(plugin: str, path: Path, line: int) -> None:
            self.components[package, plugin] = path, line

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

    def node(self, package: str, name: str) -> str | None:
        """Return the node implementation with a class name; the package itself wins over other packages."""
        name = re.split(r"::|\.", name)[-1]
        if f"{package}/{name}" in self.node_ids:
            return f"{package}/{name}"
        others = [item for item in self.node_ids if item.split("/", 1)[1] == name]
        return others[0] if len(others) == 1 else None

    def component(self, package: str, plugin: str) -> tuple[list[str], list, str | None]:
        registered = self.components.get((package, plugin.removeprefix("::")))
        if not registered:
            return [], [], f"no registration of component {plugin} was found in package {package}"
        chain = [evidence(registered[0], self.root, registered[1])]
        node = self.node(package, plugin)
        return ([node], chain, None) if node else ([], chain, f"the class of component {plugin} is not a recognized node")

    def executable(self, package: str, name: str) -> tuple[list[str], list, str | None]:
        found = self.executables.get((package, name), [])
        if not found:
            return [], [], f"no executable {name} was found in the build files of package {package}"
        chain = [evidence(item.path, self.root, item.line) for item in found]
        if len(found) > 1:
            return [], chain, f"package {package} declares executable {name} more than once"
        item = found[0]
        if item.plugin:
            nodes, more, note = self.component(package, item.plugin)
            return nodes, chain + [entry for entry in more if entry not in chain], note
        sources = [self.sources[path] for path in map(resolved, item.sources) if path in self.sources]
        if not sources:
            return [], chain, "no source file of this executable was read"
        nodes: dict[str, dict[str, object]] = {}
        for file in sources:
            used = python_constructed(file, item.function) if isinstance(file, PyFile) else cpp_constructed(file)
            for class_name, line in used:
                if (node := self.node(package, class_name)) and node not in nodes:
                    nodes[node] = evidence(file.path, self.root, line)
        if not nodes:
            return [], chain, "no recognized node is constructed where this executable starts"
        return sorted(nodes), chain + [nodes[node] for node in sorted(nodes)], None

    def link(self, instance: dict[str, object]) -> None:
        """Add the implementations of a launch instance, or the reason why none is known."""
        package = (instance["package"] or {}).get("value")
        target = (instance["plugin"] or instance["executable"] or {}).get("value")
        if not isinstance(package, str) or not isinstance(target, str):
            found = [], [], "the package or executable name is not resolved"
        elif package not in self.packages:
            found = [], [], f"package {package} is not in the source boundary"
        else:
            found = self.component(package, target) if instance["plugin"] else self.executable(package, target)
        instance.update(zip(("implementations", "implementation_evidence", "implementation_note"), found))


def resolved(path: Path) -> Path:
    # CMake paths can hold `..`; symbolic links stay, because source paths keep them as well.
    parts: list[str] = []
    for part in path.parts:
        parts = parts[:-1] if part == ".." else [*parts, part]
    return Path(*parts)


def cpp_constructed(file: CppFile) -> list[tuple[str, int]]:
    """Return the classes and node names constructed in a file that defines main()."""
    if not re.search(r"\bmain\s*\(", file.code):
        return []
    found = [(next(filter(None, match.groups())), match.start()) for match in CPP_CONSTRUCTED.finditer(file.code)]
    found += [(match.group(4), match.start()) for match in CPP_NODE_VARIABLE.finditer(file.source)]
    return [(name, find_line(file.code, start)) for name, start in found]


def python_constructed(file: PyFile, function: str | None) -> list[tuple[str, int]]:
    """Return the calls that run when a function, or the module itself, starts."""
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
            elif name in {"rclpy.create_node", "rclpy.Node"} and item.args and isinstance(item.args[0], ast.Constant):
                found.append((str(item.args[0].value), item.lineno))
            else:
                found.append((name, item.lineno))
    return found
