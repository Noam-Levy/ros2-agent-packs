"""Work out values in a Python launch file or setup file without running it."""

from __future__ import annotations

import ast
import math

from launch_values import Known, Tree, evaluate, literal, unresolved_argument
from python_source import KEYWORD_ONLY, PyFile, own_statements, python_argument


FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
BLOCKS = (ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.ExceptHandler)
CONTAINER_VALUES = (ast.List, ast.Dict, ast.BinOp, ast.ListComp, ast.DictComp)
READERS = {"len", "print", "str", "list", "dict", "tuple", "set", "sorted", "enumerate", "zip", "any", "all"}
LAUNCH_METHODS = {"add_action", "add_entity"}
MUTATORS = {"append", "extend", "insert", "remove", "pop", "clear", "update", "setdefault", "sort", "reverse"}
SHARE_FUNCTIONS = {"FindPackageShare", "get_package_share_directory", "get_package_share_path"}
JOIN_FUNCTIONS = {"os.path.join", "PathJoinSubstitution"}
FILE_PATHS = {"__file__", "os.path.abspath(__file__)", "os.path.realpath(__file__)"}

LAUNCH_MODULES = {"launch", "launch_ros", "launch_xml", "launch_yaml", "launch_testing", "launch_testing_ros",
                  "launch_testing_ament_cmake", "launch_pytest"}


def from_launch(name: str) -> bool:
    return name.split(".")[0] in LAUNCH_MODULES


def constant(value: object) -> object:
    """Return a value that the page can hold, or None."""
    if isinstance(value, str):
        # Half of a surrogate pair is a valid Python text, but not valid UTF-8.
        return value if value.encode("utf-8", "ignore").decode() == value else None
    return value if isinstance(value, (int, float)) and math.isfinite(value) else None


class PyValues:
    """The bindings of one file. A value is None unless exactly one value can reach the place of use."""

    def __init__(self, file: PyFile) -> None:
        self.file = file
        self.parent = {child: item for item in ast.walk(file.tree) for child in ast.iter_child_nodes(item)}
        self.scopes: dict[ast.AST, dict[str, list[tuple[ast.AST, ast.expr | None]]]] = {}
        # Names by the scope that binds them: changed in place, passed to unknown code, and their aliases.
        self.changed: set[tuple[ast.AST, str]] = set()
        self.passed: set[tuple[ast.AST, str]] = set()
        self.aliases: dict[tuple[ast.AST, str], list[tuple[ast.AST, str]]] = {}
        self.star = any(isinstance(item, ast.ImportFrom) and from_launch(item.module or "")
                        and any(alias.name == "*" for alias in item.names) for item in ast.walk(file.tree))
        self.followed: dict[ast.AST, ast.expr] = {}
        self.resolved: dict[ast.AST, tuple[object, object]] = {}
        self.trees: dict[ast.AST, Tree] = {}
        self.find_changes()
        self.defaults: dict[str, list[ast.expr | None]] = {}
        self.active: set[str] = set()
        for call in (item for item in ast.walk(file.tree) if isinstance(item, ast.Call)):
            name = self.name(call)
            if name in {"DeclareLaunchArgument", "SetLaunchConfiguration"}:
                key = self.resolve(python_argument(call, 0, "name"))[0]
                default = python_argument(call, 1, "default_value") if name == "DeclareLaunchArgument" else None
                self.defaults.setdefault(str(key), []).append(default)
            elif name == "GroupAction" and (given := python_argument(call, KEYWORD_ONLY, "launch_configurations")):
                for key in given.keys if isinstance(given, ast.Dict) else ():
                    self.defaults.setdefault(str(self.resolve(key)[0]), []).append(None)
        # These were worked out before all defaults were known.
        self.resolved.clear()
        self.trees.clear()

    def find_changes(self) -> None:
        def key(item: ast.AST) -> tuple[ast.AST, str] | None:
            while isinstance(item, (ast.Subscript, ast.Attribute)):
                item = item.value
            return (self.home(item), item.id) if isinstance(item, ast.Name) else None

        for item in ast.walk(self.file.tree):
            changed = None
            if isinstance(item, ast.Subscript) and not isinstance(item.ctx, ast.Load):
                changed = key(item)
            elif isinstance(item, ast.AugAssign):
                changed = key(item.target)
            elif isinstance(item, (ast.Global, ast.Nonlocal)):
                scope = self.scope(item)
                while not isinstance(scope, ast.Module):
                    scope = self.scope(scope)
                    self.changed.update((scope, name) for name in item.names)
            elif isinstance(item, (ast.Assign, ast.For, ast.comprehension)):
                # Each name that can hold the same object, or a part of it.
                targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                names = [key(part) for target in targets for part in ast.walk(target) if isinstance(part, ast.Name)]
                given = [key(item.value)] if isinstance(item, ast.Assign) else [
                    key(part) for part in ast.walk(item.iter) if isinstance(part, ast.Name)]
                for name in filter(None, [*given, *(names if len(targets) > 1 else [])]):
                    self.aliases.setdefault(name, []).extend(names)
            elif isinstance(item, ast.Call):
                method = item.func.attr if isinstance(item.func, ast.Attribute) else ""
                if method in MUTATORS:
                    changed = key(item.func.value)
                if method not in MUTATORS | LAUNCH_METHODS and self.name(item) not in READERS \
                        and not self.is_launch_call(item):
                    given = [*item.args, *(argument.value for argument in item.keywords if argument.arg)]
                    self.passed.update(key(value) for value in given if isinstance(value, ast.Name))
            if changed:
                self.changed.add(changed)

    def name(self, call: ast.Call) -> str:
        """Return the name of a launch, launch_ros or ament class or function, or the full name of anything else."""
        full = self.file.full_name(call.func)
        first, last = full.split(".")[0], full.split(".")[-1]
        return last if first in {"launch", "launch_ros", "ament_index_python", "launch_xml", "launch_yaml"} else full

    def is_launch_call(self, item: ast.AST) -> bool:
        if not isinstance(item, ast.Call):
            return False
        if from_launch(self.file.full_name(item.func)):
            return True
        # With a star import, a class that this file does not define can only come from launch.
        name = item.func
        return self.star and isinstance(name, ast.Name) and name.id[0].isupper() \
            and name.id not in self.file.imports and self.binding(name) is None

    def scope(self, item: ast.AST) -> ast.AST:
        """Return the function or module that contains an item."""
        item = self.parent[item]
        while not isinstance(item, (*FUNCTIONS, ast.Module)):
            item = self.parent[item]
        return item

    def bindings(self, scope: ast.AST) -> dict[str, list[tuple[ast.AST, ast.expr | None]]]:
        """Return (statement, value) for each name a scope binds; the value is None if it is not a plain assignment."""
        if scope in self.scopes:
            return self.scopes[scope]
        found = self.scopes[scope] = {}
        for item in ast.walk(scope.args) if isinstance(scope, FUNCTIONS) else ():
            if isinstance(item, ast.arg):
                found.setdefault(item.arg, []).append((scope, None))
        for item in own_statements(scope):
            if isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
                statement = self.parent[item]
                while not isinstance(statement, (ast.stmt, ast.comprehension, ast.NamedExpr)):
                    statement = self.parent[statement]
                if isinstance(statement, ast.AugAssign):
                    continue
                plain = isinstance(statement, ast.Assign) and item in statement.targets \
                    or isinstance(statement, (ast.AnnAssign, ast.NamedExpr))
                found.setdefault(item.id, []).append((statement, statement.value if plain else None))
            elif isinstance(item, (*FUNCTIONS[:2], ast.ClassDef)):
                found.setdefault(item.name, []).append((item, None))
            elif isinstance(item, (ast.Import, ast.ImportFrom)):
                for alias in item.names:
                    found.setdefault(alias.asname or alias.name.split(".")[0], []).append((item, None))
            elif isinstance(item, ast.ExceptHandler) and item.name:
                found.setdefault(item.name, []).append((item, None))
        return found

    def home(self, use: ast.Name) -> ast.AST:
        """Return the scope that binds a name, or the module."""
        scope = self.scope(use)
        while use.id not in self.bindings(scope) and not isinstance(scope, ast.Module):
            scope = self.scope(scope)
        return scope

    def binding(self, use: ast.Name) -> tuple[ast.AST, ast.expr | None] | None:
        """Return the only assignment of a name that can reach its use."""
        scope = self.home(use)
        found = self.bindings(scope).get(use.id, [])
        if scope is self.scope(use) and not isinstance(scope, ast.Lambda):
            if len(found) > 1 and any(item is not scope and self.parent[item] is not scope for item, _ in found):
                return None
            position = (use.lineno, use.col_offset)
            # These bind a name for the statements inside them, so the start counts and not the end.
            before = [entry for entry in found if entry[0] is scope or isinstance(entry[0], ast.comprehension)
                      or (entry[0].lineno, entry[0].col_offset) < position and isinstance(entry[0], BLOCKS)
                      or (entry[0].end_lineno, entry[0].end_col_offset) <= position]
            return before[-1] if before else None
        return found[0] if len(found) == 1 else None

    def is_changed(self, use: ast.Name, value: ast.expr) -> bool:
        """Return whether the object in a variable can differ from the expression assigned to it."""
        # An operator can also join texts, and unknown code cannot change a text.
        is_container = isinstance(value, CONTAINER_VALUES) and not isinstance(self.resolve(value)[0], str)
        pending, seen = [(self.home(use), use.id)], set()
        while pending:
            key = pending.pop()
            if key in self.changed or is_container and key in self.passed:
                return True
            if key not in seen:
                seen.add(key)
                pending.extend(self.aliases.get(key, ()))
        return False

    def follow(self, item: ast.expr | None) -> ast.expr | None:
        """Replace a name by the expression assigned to it, as far as that is certain."""
        start = item
        if start in self.followed:
            return self.followed[start]
        while isinstance(item, ast.Name) and (found := self.binding(item)) and found[1] is not None \
                and not self.is_changed(item, found[1]):
            item = found[1]
        if start is not None:
            self.followed[start] = item
        return item

    def items(self, item: ast.expr | None) -> list[ast.expr]:
        """Return the elements of a list expression. A part that is not known is returned as it is."""
        found = self.follow(item)
        if isinstance(found, (ast.List, ast.Tuple)):
            return [inner for element in found.elts for inner in
                    (self.items(element.value) if isinstance(element, ast.Starred) else [element])]
        if isinstance(found, ast.BinOp) and isinstance(found.op, ast.Add):
            return [*self.items(found.left), *self.items(found.right)]
        return [found] if found else []

    def resolve(self, item: ast.expr | None) -> tuple[object, object]:
        """Return (value, value with the default launch arguments); each is None when it is not known."""
        if item in self.resolved:
            return self.resolved[item]
        tree = self.tree(item)
        found = evaluate(tree, lambda name, _: unresolved_argument(name)).value, evaluate(tree, self.launch_default).value
        # While a default is worked out, a default that refers to itself is left out of the result.
        if item is not None and not self.active:
            self.resolved[item] = found
        return found

    def tree(self, item: ast.expr | None) -> Tree:
        """Return an expression as a tree, in which launch arguments stay open."""
        if item is None:
            return "unknown", "None", str(self.file.path)
        if item not in self.trees:
            found = self.follow(item)
            unknown = "unknown", ast.unparse(found), str(self.file.path)
            # A name can refer to itself, for example in `a = a + b`.
            self.trees[item] = unknown
            self.trees[item] = self.build(found) or unknown
        return self.trees[item]

    def build(self, item: ast.expr) -> Tree | None:
        def joined(operation: str, parts: list[ast.expr]) -> Tree | None:
            return (operation, *map(self.tree, parts)) if parts else None

        if isinstance(item, ast.Constant):
            return None if constant(item.value) is None else literal(constant(item.value))
        if isinstance(item, ast.UnaryOp) and isinstance(item.op, ast.USub) and isinstance(item.operand, ast.Constant):
            known = constant(item.operand.value)
            return None if known is None or isinstance(known, str) else literal(-known)
        if isinstance(item, (ast.List, ast.Tuple)):
            return joined("join", item.elts)
        if isinstance(item, ast.BinOp) and isinstance(item.op, (ast.Add, ast.Div)):
            return joined("join" if isinstance(item.op, ast.Add) else "path", [item.left, item.right])
        if isinstance(item, ast.JoinedStr):
            if any(isinstance(part, ast.FormattedValue) and (part.conversion != -1 or part.format_spec)
                   for part in item.values):
                return None
            # Formatting a substitution object does not give its value, so a default does not apply.
            return self.fixed([part.value if isinstance(part, ast.FormattedValue) else part for part in item.values])
        if not isinstance(item, ast.Call):
            return None
        name = self.name(item)
        if name == "LaunchConfiguration":
            default = python_argument(item, 1, "default")
            return "argument", self.tree(python_argument(item, 0, "variable_name")), self.tree(default) if default else None
        if name == "TextSubstitution":
            return self.tree(python_argument(item, 0, "text"))
        if name == "PythonExpression":
            return joined("python", self.items(python_argument(item, 0, "expression")))
        if name == "NotSubstitution":
            return joined("not", item.args)
        if name in {"EqualsSubstitution", "NotEqualsSubstitution"} and len(item.args) == 2:
            equal = joined("equals", item.args)
            return equal if name == "EqualsSubstitution" else ("not", equal)
        if name in SHARE_FUNCTIONS:
            return joined("share", [python_argument(item, 0, "package" if name == "FindPackageShare" else "package_name")])
        if name in JOIN_FUNCTIONS and item.args:
            return joined("path", self.items(item.args[0]) if name == "PathJoinSubstitution" else item.args)
        if name == "ThisLaunchFileDir" or name == "os.path.dirname" and item.args and ast.unparse(self.follow(item.args[0])) in FILE_PATHS:
            return literal("$(dirname)")
        if name in {"str", "pathlib.Path"} and len(item.args) == 1:
            value = self.resolve(item.args[0])[0]
            return literal(str(value)) if isinstance(value, (str, int)) else None
        return None

    def fixed(self, parts: list[ast.expr]) -> Tree | None:
        value = evaluate(("join", *map(self.tree, parts)), lambda name, _: unresolved_argument(name)).value
        return None if value is None else literal(value)

    def launch_default(self, name: str, own: Known | None) -> Known:
        declared = self.defaults.get(name, [])
        if name in self.active or len(declared) > 1 or declared and declared[0] is None or not declared and own is None:
            return unresolved_argument(name)
        self.active.add(name)
        try:
            return evaluate(self.tree(declared[0]), self.launch_default) if declared else own
        finally:
            self.active.discard(name)
