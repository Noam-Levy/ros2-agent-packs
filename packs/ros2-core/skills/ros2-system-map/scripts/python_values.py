"""Work out values in a Python launch file or setup file without running it."""

from __future__ import annotations

import ast
import posixpath

from python_source import KEYWORD_ONLY, PyFile, own_statements, python_argument


FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
CONTAINER_VALUES = (ast.List, ast.Dict, ast.BinOp, ast.ListComp, ast.DictComp)
READERS = {"len", "print", "str", "list", "dict", "tuple", "set", "sorted", "enumerate", "zip", "any", "all"}
LAUNCH_METHODS = {"add_action", "add_entity"}
MUTATORS = {"append", "extend", "insert", "remove", "pop", "clear", "update", "setdefault", "sort", "reverse"}
SHARE_FUNCTIONS = {"FindPackageShare", "get_package_share_directory", "get_package_share_path"}
JOIN_FUNCTIONS = {"os.path.join", "PathJoinSubstitution"}
FILE_PATHS = {"__file__", "os.path.abspath(__file__)", "os.path.realpath(__file__)"}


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
            elif isinstance(item, ast.Assign) and isinstance(item.value, ast.Name):
                self.aliases.setdefault(key(item.value), []).extend(filter(None, map(key, item.targets)))
            elif isinstance(item, ast.Call):
                method = item.func.attr if isinstance(item.func, ast.Attribute) else ""
                if method in MUTATORS:
                    changed = key(item.func.value)
                if method not in MUTATORS | LAUNCH_METHODS and self.name(item) not in READERS \
                        and not self.file.full_name(item.func).startswith("launch"):
                    given = [*item.args, *(argument.value for argument in item.keywords if argument.arg)]
                    self.passed.update(key(value) for value in given if isinstance(value, ast.Name))
            if changed:
                self.changed.add(changed)

    def name(self, call: ast.Call) -> str:
        """Return the name of a launch, launch_ros or ament class or function, or the full name of anything else."""
        full = self.file.full_name(call.func)
        first, last = full.split(".")[0], full.split(".")[-1]
        return last if first in {"launch", "launch_ros", "ament_index_python", "launch_xml", "launch_yaml"} else full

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
                if isinstance(statement, ast.AugAssign):
                    continue
                plain = isinstance(statement, ast.Assign) and item in statement.targets \
                    or isinstance(statement, (ast.AnnAssign, ast.NamedExpr))
                found.setdefault(item.id, []).append((statement, statement.value if plain else None))
            elif isinstance(item, (*FUNCTIONS[:2], ast.ClassDef)):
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
            # A loop binds its variable for the statements inside it, so its start counts and not its end.
            before = [entry for entry in found if entry[0] is scope or isinstance(entry[0], ast.comprehension)
                      or (entry[0].lineno, entry[0].col_offset) < position and isinstance(entry[0], ast.For)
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
        while isinstance(item, ast.Name) and (found := self.binding(item)) and found[1] is not None \
                and not self.is_changed(item, found[1]):
            item = found[1]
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
        item = self.follow(item)
        if isinstance(item, ast.Constant):
            known = item.value if isinstance(item.value, (str, int, float)) else None
            return known, known
        if isinstance(item, (ast.List, ast.Tuple)):
            return self.combine(item.elts, "".join)
        if isinstance(item, ast.BinOp) and isinstance(item.op, (ast.Add, ast.Div)):
            join = "".join if isinstance(item.op, ast.Add) else lambda parts: posixpath.join(*parts)
            return self.combine([item.left, item.right], join)
        if isinstance(item, ast.JoinedStr):
            if any(isinstance(part, ast.FormattedValue) and (part.conversion != -1 or part.format_spec)
                   for part in item.values):
                return None, None
            parts = [part.value if isinstance(part, ast.FormattedValue) else part for part in item.values]
            # Formatting a substitution object does not give its value, so a default does not apply.
            value = self.combine(parts, "".join)[0]
            return value, value
        if not isinstance(item, ast.Call):
            return None, None
        name = self.name(item)
        if name in {"LaunchConfiguration", "TextSubstitution"}:
            value = self.resolve(python_argument(item, 0, "variable_name" if name == "LaunchConfiguration" else "text"))
            return (None, self.launch_default(item, value[0])) if name == "LaunchConfiguration" else value
        if name in SHARE_FUNCTIONS:
            package = python_argument(item, 0, "package" if name == "FindPackageShare" else "package_name")
            return self.combine([package], lambda parts: f"$(find-pkg-share {parts[0]})")
        if name in JOIN_FUNCTIONS and item.args:
            parts = self.items(item.args[0]) if name == "PathJoinSubstitution" else item.args
            return self.combine(parts, lambda texts: posixpath.join(*texts))
        if name == "ThisLaunchFileDir" or name == "os.path.dirname" and ast.unparse(self.follow(item.args[0])) in FILE_PATHS:
            return "$(dirname)", "$(dirname)"
        if name in {"str", "pathlib.Path"} and len(item.args) == 1:
            value = self.resolve(item.args[0])[0]
            return (str(value),) * 2 if isinstance(value, (str, int)) else (None, None)
        return None, None

    def combine(self, parts: list[ast.expr], join) -> tuple[object, object]:
        found = [self.resolve(part) for part in parts]
        value, default = (join(texts) if texts and all(isinstance(text, str) for text in texts) else None
                          for texts in zip(*found)) if found else (None, None)
        return value, default

    def launch_default(self, call: ast.Call, name: object) -> object:
        declared = self.defaults.get(str(name), [])
        default = declared[0] if len(declared) == 1 else None if declared else python_argument(call, 1, "default")
        if name is None or default is None or name in self.active:
            return None
        self.active.add(str(name))
        try:
            return self.resolve(default)[1]
        finally:
            self.active.discard(str(name))
