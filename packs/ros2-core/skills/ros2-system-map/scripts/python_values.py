"""Work out values in a Python launch file or setup file without running it."""

from __future__ import annotations

import ast
import posixpath

from python_source import PyFile, own_statements, python_argument


FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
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
        self.changed: dict[ast.AST, set[str]] = {}
        self.defaults: dict[str, list[ast.expr | None]] = {}
        self.active: set[str] = set()
        for call in (item for item in ast.walk(file.tree) if isinstance(item, ast.Call)):
            name = self.name(call)
            if name in {"DeclareLaunchArgument", "SetLaunchConfiguration"}:
                key = self.resolve(python_argument(call, 0, "name"))[0]
                default = python_argument(call, 1, "default_value") if name == "DeclareLaunchArgument" else None
                self.defaults.setdefault(str(key), []).append(default)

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
        changed = self.changed[scope] = set()
        for item in ast.walk(scope.args) if isinstance(scope, FUNCTIONS) else ():
            if isinstance(item, ast.arg):
                found.setdefault(item.arg, []).append((scope, None))
        for item in own_statements(scope):
            if isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
                statement = self.parent[item]
                if isinstance(statement, ast.AugAssign):
                    changed.add(item.id)
                    continue
                plain = isinstance(statement, ast.Assign) and item in statement.targets \
                    or isinstance(statement, (ast.AnnAssign, ast.NamedExpr))
                found.setdefault(item.id, []).append((statement, statement.value if plain else None))
            elif isinstance(item, (*FUNCTIONS[:2], ast.ClassDef)):
                found.setdefault(item.name, []).append((item, None))
            elif isinstance(item, ast.Subscript) and not isinstance(item.ctx, ast.Load) and isinstance(item.value, ast.Name):
                changed.add(item.value.id)
            elif isinstance(item, ast.Attribute) and item.attr in MUTATORS and isinstance(item.value, ast.Name):
                changed.add(item.value.id)
        return found

    def binding(self, use: ast.Name) -> tuple[ast.AST, ast.expr | None] | None:
        """Return the only assignment of a name that can reach its use."""
        scope = home = self.scope(use)
        while use.id not in self.bindings(scope):
            if isinstance(scope, ast.Module):
                return None
            scope = self.scope(scope)
        found = self.bindings(scope)[use.id]
        if scope is home and not isinstance(scope, ast.Lambda):
            if len(found) > 1 and any(item is not scope and self.parent[item] is not scope for item, _ in found):
                return None
            position = (use.lineno, use.col_offset)
            # A loop binds its variable for the statements inside it, so its start counts and not its end.
            before = [entry for entry in found if entry[0] is scope or isinstance(entry[0], ast.comprehension)
                      or (entry[0].lineno, entry[0].col_offset) < position and isinstance(entry[0], ast.For)
                      or (entry[0].end_lineno, entry[0].end_col_offset) <= position]
            return before[-1] if before else None
        return found[0] if len(found) == 1 else None

    def is_changed(self, use: ast.Name) -> bool:
        scope = self.scope(use)
        while True:
            self.bindings(scope)
            if use.id in self.changed[scope]:
                return True
            if isinstance(scope, ast.Module):
                return False
            scope = self.scope(scope)

    def follow(self, item: ast.expr | None) -> ast.expr | None:
        """Replace a name by the expression assigned to it, as far as that is certain."""
        while isinstance(item, ast.Name) and not self.is_changed(item) \
                and (found := self.binding(item)) and found[1] is not None:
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
