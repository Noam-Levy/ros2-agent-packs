"""Follow topic and node names in Python to node parameters, constructor arguments and variables."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field, replace
from pathlib import Path

from cpp_names import NodeName, no_name
from launch_values import Tree, literal
from python_source import KEYWORD_ONLY, PY_NODE_BASES, PyCall, PyFile, created_node, dotted, python_argument
from python_values import PyValues
from ros_source import ClassGraph, SELF, evidence


# The position of `ignore_override` in the calls that declare parameters.
DECLARATIONS = {"declare_parameter": 3, "declare_parameters": 2}


@dataclass
class Place:
    file: PyFile
    cls: str | None
    bindings: dict[str, Tree] = field(default_factory=dict)  # the arguments of the constructor around the expression


class PyNames:
    def __init__(self, files: list[PyFile], graph: ClassGraph, root: Path) -> None:
        self.graph, self.root = graph, root
        self.values: dict[Path, PyValues] = {}
        self.classes = {(file.path, item.name): (file, item) for file in files for item in ast.walk(file.tree)
                        if isinstance(item, ast.ClassDef)}
        self.following: set[ast.AST] = set()
        self.nodes = graph.nodes(PY_NODE_BASES)

    def of(self, file: PyFile) -> PyValues:
        if file.path not in self.values:
            self.values[file.path] = PyValues(file)
        return self.values[file.path]

    def topic(self, use: PyCall, name: ast.expr | None) -> Tree:
        if name is None:
            return "unknown", "<default argument>", str(use.file.path)
        return self.tree(name, Place(use.file, use.cls))

    def tree(self, item: ast.expr, place: Place) -> Tree:
        """Return the text that an expression gives, with node parameters and the node name left open."""
        unknown = "unknown", ast.unparse(item), str(place.file.path)
        if item in self.following:
            return unknown
        self.following.add(item)
        try:
            return self.build(item, place) or unknown
        finally:
            self.following.discard(item)

    def build(self, item: ast.expr, place: Place) -> Tree | None:
        if isinstance(item, ast.Constant):
            return literal(item.value) if isinstance(item.value, str) else None
        if isinstance(item, ast.BinOp) and isinstance(item.op, ast.Add):
            return "join", self.tree(item.left, place), self.tree(item.right, place)
        if isinstance(item, ast.JoinedStr):
            if any(isinstance(part, ast.FormattedValue) and (part.conversion != -1 or part.format_spec) for part in item.values):
                return None
            return ("join", *(self.tree(part.value if isinstance(part, ast.FormattedValue) else part, place) for part in item.values))
        if isinstance(item, ast.Name):
            value = self.follow(item, place)
            if value is None and item.id in place.bindings and self.is_argument(item, place):
                return place.bindings[item.id]
            return self.tree(value, place) if value is not None else None
        if isinstance(item, ast.Call):
            if dotted(item.func).rpartition(".")[2] == "get_name" and dotted(item.func).rpartition(".")[0] in SELF and not item.args:
                return ("node name",)
            if isinstance(item.func, ast.Name) and item.func.id == "str" and len(item.args) == 1:
                return self.tree(item.args[0], place)
            return None
        if isinstance(item, ast.Attribute):
            if item.attr == "value":
                return self.parameter(item.value, place)
            if item.attr == "string_value" and isinstance(item.value, ast.Call) and isinstance(item.value.func, ast.Attribute) \
                    and item.value.func.attr == "get_parameter_value":
                return self.parameter(item.value.func.value, place)
            value = self.follow(item, place)
            return self.tree(value, place) if value is not None else None
        return None

    def is_argument(self, item: ast.Name, place: Place) -> bool:
        found = self.of(place.file).binding(item)
        return found is not None and found[1] is None and getattr(found[0], "name", None) == "__init__"

    def follow(self, item: ast.Name | ast.Attribute, place: Place) -> ast.expr | None:
        """Return the only expression that a variable or an attribute of the node can hold."""
        values = self.of(place.file)
        if isinstance(item, ast.Name):
            found = values.binding(item)
            return found[1] if found and found[1] is not None and not values.is_changed(item, found[1]) else None
        if dotted(item.value) != "self" or place.cls is None:
            return None
        stored = []
        for file, cls in self.related((place.file.path, place.cls)):
            parent = self.of(file).parent
            for other in ast.walk(cls):
                if isinstance(other, ast.Attribute) and other.attr == item.attr and dotted(other.value) == "self" \
                        and not isinstance(other.ctx, ast.Load):
                    statement = parent[other]
                    is_plain = isinstance(statement, ast.Assign) and other in statement.targets or isinstance(statement, ast.AnnAssign)
                    stored.append((file, statement.value if is_plain else None))
                elif isinstance(other, ast.AnnAssign) and isinstance(other.target, ast.Name) and other.target.id == item.attr \
                        or isinstance(other, ast.Assign) and parent[other] is cls and any(
                            isinstance(target, ast.Name) and target.id == item.attr for target in other.targets):
                    stored.append((file, other.value))
                elif isinstance(other, ast.Call) and dotted(other.func) == "setattr" and dotted(other.args[0]) == "self":
                    if not isinstance(other.args[1], ast.Constant) or other.args[1].value == item.attr:
                        return None
                elif isinstance(other, ast.Attribute) and other.attr == "__dict__" and dotted(other.value) == "self" \
                        or isinstance(other, ast.Call) and ast.unparse(other) == "vars(self)":
                    return None
        # A value in another file has its own names.
        return stored[0][1] if len(stored) == 1 and stored[0][0] is place.file else None

    def related(self, key: tuple) -> list[tuple[PyFile, ast.ClassDef]]:
        return [found for other, found in self.classes.items() if self.graph.descends(other, key) or self.graph.descends(key, other)]

    def parameter(self, item: ast.expr, place: Place) -> Tree | None:
        """Return the value of the parameter that `get_parameter` or `declare_parameter` gives."""
        for _ in range(5):
            if isinstance(item, (ast.Name, ast.Attribute)) and (value := self.follow(item, place)) is not None:
                item = value
        if not isinstance(item, ast.Call) or not isinstance(item.func, ast.Attribute) \
                or item.func.attr not in {"get_parameter", "declare_parameter"} or not self.is_own(item, place):
            return None
        name = python_argument(item, 0, "name")
        known = self.tree(name, place) if name is not None else ("unknown",)
        found = self.default(known[1], place) if known[0] == "text" else None
        return found and ("parameter", known[1], *found)

    def is_own(self, call: ast.Call, place: Place) -> bool:
        """Tell whether a method is called on the node whose code is read."""
        return dotted(call.func.value) in SELF or (place.file.path, place.cls) not in self.nodes and sum(
            isinstance(item, ast.Call) and created_node(place.file, item) is not None for item in ast.walk(place.file.tree)) <= 1

    def default(self, name: str, place: Place) -> tuple[Tree | None, dict[str, object] | None] | None:
        """Return the default that the code declares for a parameter, with its location; None when a launch value may not reach it."""
        found = []
        areas = self.related((place.file.path, place.cls)) if place.cls else [(place.file, place.file.tree)]
        is_declared = any(isinstance(item, ast.keyword) and item.arg == "automatically_declare_parameters_from_overrides"
                          for _, area in areas for item in ast.walk(area))
        for file, area in areas:
            for item in ast.walk(area):
                if not isinstance(item, ast.Call) or not isinstance(item.func, ast.Attribute):
                    continue
                here = replace(place, file=file)
                if item.func.attr in {"set_parameters", "set_parameters_atomically"}:
                    texts = [part.value for part in ast.walk(item) if isinstance(part, ast.Constant) and isinstance(part.value, str)]
                    if not texts or name in texts:
                        return None
                if item.func.attr in DECLARATIONS and not self.is_own(item, here):
                    continue
                if item.func.attr == "declare_parameter":
                    pairs = [(python_argument(item, 0, "name"), python_argument(item, 1, "value"))]
                elif item.func.attr == "declare_parameters":
                    prefix = python_argument(item, 0, "namespace")
                    if not isinstance(prefix, ast.Constant) or prefix.value:
                        continue
                    entries = self.of(file).items(python_argument(item, 1, "parameters"))
                    pairs = [(entry.elts[0], entry.elts[1] if len(entry.elts) > 1 else None) for entry in entries
                             if isinstance(entry, ast.Tuple) and entry.elts]
                else:
                    continue
                for key, value in pairs:
                    if key is None or self.tree(key, here) != literal(name):
                        continue
                    ignored = python_argument(item, DECLARATIONS[item.func.attr], "ignore_override")
                    if ignored is not None and getattr(ignored, "value", None) is not False:
                        return None
                    is_declared = True
                    if value is not None:
                        found.append((self.tree(value, here), evidence(file.path, self.root, key.lineno)))
        if not found:
            return (None, None) if is_declared else None
        same = all(tree == found[0][0] for tree, _ in found)
        return (found[0][0] if same else ("unknown", "more than one default", str(place.file.path))), found[0][1]

    def node_name(self, key: tuple, call: ast.Call | None, place: Place, level: int = 0) -> NodeName:
        """Return the name that a class gives to the node that `call` constructs."""
        unknown = no_name("the constructor of this node is not read", key[0])
        if key not in self.classes or level > 8:
            return unknown
        file, cls = self.classes[key]
        constructor = next((item for item in cls.body if isinstance(item, ast.FunctionDef) and item.name == "__init__"), None)
        parents = self.graph.parents(key)
        if constructor is None:
            if parents or call is None:
                return self.node_name(parents[0], call, place, level + 1) if len(parents) == 1 else unknown
            return self.called(call, 0, place)
        here = Place(file, cls.name, self.arguments(constructor, call, place, file))
        calls = [item for item in ast.walk(constructor) if isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute)
                 and item.func.attr == "__init__"]
        for item in calls if len(calls) == 1 else ():
            # `Node.__init__(self, name)` passes the object first.
            is_super = isinstance(item.func.value, ast.Call)
            if parents:
                if len(parents) > 1:
                    return unknown
                return self.node_name(parents[0], item if is_super else ast.Call(item.func, item.args[1:], item.keywords), here, level + 1)
            return self.called(item, 0 if is_super else 1, here)
        return unknown

    def called(self, call: ast.Call, index: int, place: Place) -> NodeName:
        """Read the arguments of `Node(...)` or `create_node(...)` of rclpy."""
        name = python_argument(call, index, "node_name")
        namespace = python_argument(call, KEYWORD_ONLY, "namespace")
        own = any(python_argument(call, KEYWORD_ONLY, key) is not None for key in ("cli_args", "use_global_arguments"))
        return NodeName(self.tree(name, place) if name is not None else ("unknown", ast.unparse(call), str(place.file.path)),
                        self.tree(namespace, place) if namespace is not None else None, has_own_arguments=own or self.starts_alone(place.file),
                        has_own_parameters=python_argument(call, KEYWORD_ONLY, "parameter_overrides") is not None)

    def starts_alone(self, file: PyFile) -> bool:
        """Tell whether `rclpy.init` gets its own arguments and not those of the command line."""
        return any(isinstance(item, ast.Call) and file.full_name(item.func) == "rclpy.init"
                   and isinstance(python_argument(item, 0, "args"), (ast.List, ast.Tuple)) for item in ast.walk(file.tree))

    def methods(self, key: tuple) -> set[str]:
        """Return the functions of a class that replace those of its base class."""
        return {item.name for item in self.classes[key][1].body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and f".{item.name}(" not in ast.unparse(item)} if key in self.classes else set()

    def arguments(self, function: ast.FunctionDef, call: ast.Call | None, place: Place, file: PyFile) -> dict[str, Tree]:
        """Return the value of each parameter of a constructor."""
        names = [item.arg for item in [*function.args.posonlyargs, *function.args.args]][1:]
        keywords = [item.arg for item in function.args.kwonlyargs]
        defaults = {**dict(zip(reversed(names), reversed(function.args.defaults))),
                    **{name: item for name, item in zip(keywords, function.args.kw_defaults) if item}}
        found = {}
        for name in names + keywords:
            given = call and python_argument(call, names.index(name) if name in names else KEYWORD_ONLY, name)
            if given is not None:
                found[name] = self.tree(given, place)
            elif name in defaults and call is not None:
                found[name] = self.tree(defaults[name], Place(file, None))
        return found
