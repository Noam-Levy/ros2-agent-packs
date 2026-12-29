"""Read ROS nodes and endpoints from Python syntax trees."""

from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from ros_source import ClassGraph, Endpoint, Expression, ROLES, SELF, written_by


PY_NODE_BASES = {"rclpy.Node", "rclpy.LifecycleNode"}
PY_ACTIONS = {"rclpy.action.ActionServer": "server", "rclpy.action.server.ActionServer": "server",
              "rclpy.action.ActionClient": "client", "rclpy.action.client.ActionClient": "client"}


def dotted(expression: ast.expr) -> str:
    """Return the source text of a name such as `self.node` or `super()`, or `?` for anything else."""
    parts = []
    while isinstance(expression, ast.Attribute):
        parts.append(expression.attr)
        expression = expression.value
    if isinstance(expression, ast.Name):
        parts.append(expression.id)
    elif isinstance(expression, ast.Call) and isinstance(expression.func, ast.Name) and expression.func.id == "super":
        parts.append("super()")
    else:
        parts.append("?")
    return ".".join(reversed(parts))


@dataclass
class PyFile:
    path: Path
    package: str
    tree: ast.Module
    imports: dict[str, str] = field(default_factory=dict)  # local name -> full name
    ambiguous: set[str] = field(default_factory=set)  # names that two imports give a different meaning
    unread: set[Path] = field(default_factory=set)  # imported files of test code

    def __post_init__(self) -> None:
        for item in ast.walk(self.tree):
            if isinstance(item, ast.ImportFrom):
                for alias in item.names:
                    if alias.name == "*" and item.module == "rclpy.node":
                        self.imports["Node"] = "rclpy.node.Node"
                    self.add_import(alias.asname or alias.name, f"{item.module}.{alias.name}")
            elif isinstance(item, ast.Import):
                for alias in item.names:
                    self.add_import(alias.asname or alias.name.split(".")[0], alias.name if alias.asname else alias.name.split(".")[0])

    def sees(self, other: PyFile, text: str) -> bool:
        """Tell whether `module.Class` in this file can name something in the other file."""
        return self.is_module(other.path, text.rpartition(".")[0])

    def imports_from(self, path: Path, name: str) -> bool:
        """Tell whether an imported name is a Python file or something in it."""
        return path.suffix == ".py" and (self.is_module(path, name) or self.is_module(path, name.rpartition(".")[0]))

    def is_module(self, path: Path, module: str) -> bool:
        # `from . import base` gives the name `None.base`.
        module = module.removeprefix("None.")
        return bool(module) and path.with_suffix("").as_posix().removesuffix("/__init__").endswith(
            "/" + module.replace(".", "/")) and ("." in module or path.parent == self.path.parent)

    def add_import(self, name: str, full_name: str) -> None:
        if self.imports.get(name, full_name) != full_name:
            self.ambiguous.add(name)
        self.imports[name] = full_name

    def full_name(self, expression: ast.expr) -> str:
        """Return the imported name an expression refers to; rclpy node classes become `rclpy.<class>`."""
        first, dot, rest = dotted(expression).partition(".")
        name = self.imports.get(first, first) + dot + rest
        last = name.split(".")[-1]
        return f"rclpy.{last}" if name.startswith("rclpy.") and f"rclpy.{last}" in PY_NODE_BASES else name


def python_bases(file: PyFile) -> list[tuple[PyFile, str, list[str], str]]:
    """Return (file, class, bases, scope) for each class."""
    # A class of the module replaces an import with its name, except the import that the class itself extends.
    own = {item.name for item in file.tree.body if isinstance(item, ast.ClassDef)}
    return [(file, item.name, [base.id if isinstance(base, ast.Name) and base.id in own - {item.name} else file.full_name(base)
                               for base in item.bases], "") for item in ast.walk(file.tree) if isinstance(item, ast.ClassDef)]


@dataclass
class PyCall:
    file: PyFile
    call: ast.Call
    cls: str | None
    function: ast.FunctionDef | ast.AsyncFunctionDef | None
    variables: dict[str, str | None]


def own_statements(item: ast.AST):
    """Yield the nodes of one scope, without entering nested functions or classes."""
    for child in ast.iter_child_nodes(item):
        yield child
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            yield from own_statements(child)


def created_node(file: PyFile, call: ast.Call) -> str | None:
    """Return the literal name of the node that a call creates."""
    name = python_argument(call, 0, "node_name")
    if file.full_name(call.func) in {"rclpy.create_node", "rclpy.Node"} and isinstance(name, ast.Constant):
        return name.value if isinstance(name.value, str) else None
    return None


def python_scan(file: PyFile, class_names: set[str]) -> tuple[list[tuple[str, int]], list[PyCall]]:
    """Return (node name, line) declarations and every call with its class, function and node variables."""
    declared: list[tuple[str, int]] = []
    calls: list[PyCall] = []

    def created(items) -> dict[str, str | None]:
        """Return the node that each variable holds, or None when it can also hold something else."""
        nodes: dict[str, set[str]] = {}
        known, stored = Counter(), Counter()
        for item in items:
            if isinstance(item, (ast.Name, ast.Attribute)) and not isinstance(item.ctx, ast.Load):
                stored[ast.unparse(item)] += 1
            elif isinstance(item, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                node = created_node(file, item.value) if isinstance(item.value, ast.Call) else None
                empty = item.value is None or isinstance(item.value, ast.Constant) and item.value.value is None
                for target in item.targets if isinstance(item, ast.Assign) else [item.target]:
                    known[ast.unparse(target)] += bool(node or empty)
                    if node:
                        nodes.setdefault(ast.unparse(target), set()).add(node)
        return {name: min(nodes[name]) if len(nodes.get(name, ())) == 1 and known[name] == count else None
                for name, count in stored.items() if name in nodes or known[name] != count}

    def visit(item: ast.AST, cls: str | None, function, variables: dict[str, str | None]) -> None:
        if isinstance(item, ast.ClassDef):
            cls, function = item.name, None
            if cls in class_names:
                declared.append((cls, item.lineno))
            members = created(ast.walk(item))
            variables = {**variables, **{name: node for name, node in members.items() if name.startswith("self.")}}
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            names = {arg.arg for arg in ast.walk(item.args) if isinstance(arg, ast.arg)}
            variables = {name: node for name, node in variables.items() if name not in names}
            if not isinstance(item, ast.Lambda):
                function = item
        if isinstance(item, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            variables = {**variables, **created(own_statements(item))}
        if isinstance(item, (ast.With, ast.AsyncWith)):
            variables = {**variables, **{ast.unparse(each.optional_vars): created_node(file, each.context_expr) for each in item.items
                                         if each.optional_vars and isinstance(each.context_expr, ast.Call)}}
        if isinstance(item, ast.Call):
            calls.append(PyCall(file, item, cls, function, variables))
            if name := created_node(file, item):
                declared.append((name, item.lineno))
        for child in ast.iter_child_nodes(item):
            visit(child, cls, function, variables)

    visit(file.tree, None, None, {})
    return declared, calls


KEYWORD_ONLY = 99  # the position of an argument that has no position


def python_argument(call: ast.Call, index: int, keyword: str) -> ast.expr | None:
    if index < len(call.args) and not any(isinstance(arg, ast.Starred) for arg in call.args[:index + 1]):
        return call.args[index]
    return next((item.value for item in call.keywords if item.arg == keyword), None)


def unpacked_arguments(call: ast.Call) -> str | None:
    """Return the source of the first `*args` or `**kwargs` in a call."""
    for arg in call.args:
        if isinstance(arg, ast.Starred):
            return ast.unparse(arg)
    return next((f"**{ast.unparse(item.value)}" for item in call.keywords if item.arg is None), None)


def python_endpoints(calls: list[PyCall], node_ids: dict[tuple, str], graph: ClassGraph) -> list[Endpoint]:
    found: list[tuple[Endpoint, PyCall, ast.expr | None]] = []
    constants: dict[Path, dict[str, str]] = {}

    def literal_name(file: PyFile, topic: ast.expr | None) -> str | None:
        if isinstance(topic, ast.Constant) and isinstance(topic.value, str):
            return topic.value
        if not isinstance(topic, ast.Name):
            return None
        if file.path not in constants:
            bound = Counter(item.id for item in ast.walk(file.tree)
                            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store))
            bound.update(item.arg for item in ast.walk(file.tree) if isinstance(item, ast.arg))
            bound.update(file.imports.keys())
            constants[file.path] = {
                target.id: item.value.value for item in ast.walk(file.tree)
                if isinstance(item, (ast.Assign, ast.AnnAssign)) and isinstance(item.value, ast.Constant)
                and isinstance(item.value.value, str)
                for target in (item.targets if isinstance(item, ast.Assign) else [item.target])
                if isinstance(target, ast.Name) and bound[target.id] == 1}
        return constants[file.path].get(topic.id)

    def owner(use: PyCall, reference: str) -> str | None:
        name = use.cls if reference in SELF else use.variables.get(reference)
        return node_ids.get((use.file.path, name))

    def add(use: PyCall, kind: str, role: str, interface: Expression | None, topic: ast.expr | None,
            node: str | None, qos: Expression | None = None) -> None:
        found.append((Endpoint(use.file, use.call.lineno, kind, role, interface,
                               ast.unparse(topic) if topic else unpacked_arguments(use.call) or "<default argument>", node,
                               literal_name(use.file, topic), qos, call=(use, topic)), use, topic))

    def expression_at(use: PyCall, expression: ast.expr | None) -> Expression | None:
        return Expression(expression, use.file, use) if expression else None

    for use in calls:
        call = use.call
        if isinstance(call.func, ast.Attribute) and call.func.attr in ROLES:
            kind, role = ROLES[call.func.attr]
            interface = python_argument(call, 0, "msg_type" if kind == "topic" else "srv_type")
            topic = python_argument(call, 1, "topic" if kind == "topic" else "srv_name")
            # Other libraries have a create_client that takes text, for example boto3.
            if (topic or unpacked_arguments(call)) and not isinstance(interface, ast.Constant):
                add(use, kind, role, expression_at(use, interface), topic, owner(use, dotted(call.func.value)),
                    expression_at(use, python_argument(call, 2 if role == "publisher" else 3, "qos_profile")) if kind == "topic" else None)
        elif use.file.full_name(call.func) == "message_filters.Subscriber":
            node, topic = python_argument(call, 0, "node"), python_argument(call, 2, "topic")
            if topic or unpacked_arguments(call):
                add(use, "topic", "subscriber", expression_at(use, python_argument(call, 1, "msg_type")), topic,
                    owner(use, dotted(node) if node else "?"),
                    expression_at(use, python_argument(call, 3, "qos_profile")) or Expression("", use.file, use))
        elif role := PY_ACTIONS.get(use.file.full_name(call.func)):
            node, name = python_argument(call, 0, "node"), python_argument(call, 2, "action_name")
            if name or unpacked_arguments(call):
                add(use, "action", role, expression_at(use, python_argument(call, 1, "action_type")), name,
                    owner(use, dotted(node) if node else "?"))

    seen: set[tuple] = set()
    direct_calls = list(found)
    for endpoint, use, topic in found:
        function = use.function
        if not function or function.name == "__init__" or not isinstance(topic, ast.Name):
            continue
        parameters = [arg.arg for arg in [*function.args.posonlyargs, *function.args.args]]
        keywords = [arg.arg for arg in function.args.kwonlyargs]
        if use.cls and parameters[:1] in (["self"], ["cls"]):
            parameters = parameters[1:]
        changed = any(isinstance(item, ast.Name) and item.id == topic.id and isinstance(item.ctx, ast.Store)
                      for item in ast.walk(function))
        if topic.id not in parameters + keywords or changed:
            continue
        key = (use.file.path if use.cls else use.file.package, use.cls, function.name, topic.id, endpoint.kind, endpoint.role,
               endpoint.interface and endpoint.interface.source, written_by(endpoint.qos),
               # One variable can have different settings at two places.
               endpoint.position if endpoint.qos and isinstance(endpoint.qos.text, ast.Name) else None)
        if key in seen:
            endpoint.is_helper = True
            continue
        seen.add(key)
        followed = missed = False

        def passed(call: ast.Call, name: str) -> ast.expr | None:
            return python_argument(call, parameters.index(name) if name in parameters else len(call.args), name)

        defaults = {**dict(zip(reversed(parameters), reversed(function.args.defaults))),
                    **{name: item for name, item in zip(keywords, function.args.kw_defaults) if item}}

        def value(other: PyCall, name: str) -> Expression | None:
            if given := passed(other.call, name):
                return expression_at(other, given)
            if name not in defaults or unpacked_arguments(other.call):
                return None
            return expression_at(replace(use, call=defaults[name], cls=None, function=None), defaults[name])

        for other in calls:
            target = other.call.func
            if other.function is function:
                continue
            if use.cls:
                if not (isinstance(target, ast.Attribute) and target.attr == function.name
                        and dotted(target.value) in SELF
                        and graph.descends((other.file.path, other.cls), (use.file.path, use.cls))):
                    missed = missed or (isinstance(target, ast.Attribute) and target.attr == function.name
                                        and dotted(target.value) not in SELF)
                    continue
                references = ["self"]
            else:
                imported = isinstance(target, ast.Name) or dotted(target).split(".")[0] in other.file.imports
                module, _, name = other.file.full_name(target).rpartition(".")
                if not (imported and name == function.name
                        and (other.file.package == use.file.package or module.split(".")[-1] == use.file.path.stem)):
                    continue
                references = [dotted(arg) for arg in [*other.call.args, *(k.value for k in other.call.keywords)]]
            given = endpoint.interface
            if given and isinstance(given.text, ast.Name) and given.text.id in parameters + keywords:
                given = expression_at(other, passed(other.call, given.text.id))
            node = next(filter(None, (owner(other, item) for item in references)), None)
            # A wrapper with the same name as the ROS method replaces the direct reading of this call.
            for direct, direct_use, _ in direct_calls:
                if direct_use is other and (direct.kind, direct.role) == (endpoint.kind, endpoint.role):
                    direct.is_helper = True
            add(other, endpoint.kind, endpoint.role, given, passed(other.call, topic.id), node,
                endpoint.qos and endpoint.qos.bind({name: value(other, name) for name in parameters + keywords}))
            followed = True
        # A call on another object can pass a topic that is not known here, so the helper stays visible.
        endpoint.is_helper = followed and not missed
    return [endpoint for endpoint, *_ in found if not endpoint.is_helper]
