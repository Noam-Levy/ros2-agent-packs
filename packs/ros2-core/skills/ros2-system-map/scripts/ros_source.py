"""Names and class relationships shared by the C++ and Python extractors."""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cpp_source import CppFile
    from python_source import PyCall, PyFile


# Node method -> (kind, role)
ROLES = {"create_publisher": ("topic", "publisher"), "create_subscription": ("topic", "subscriber"),
         "create_service": ("service", "server"), "create_client": ("service", "client")}
SELF = {"", "this", "self", "super()", "shared_from_this()"}


def read_source(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace").lstrip("\ufeff")
    except OSError as error:
        print(f"warning: skipped {path}: {error}", file=sys.stderr)
        return None


def evidence(path: Path, root: Path, line: int) -> dict[str, object]:
    return {"path": path.relative_to(root).as_posix(), "line": line}


@dataclass(frozen=True)
class Expression:
    """An expression with the place that gives its names a meaning: an offset in C++, a call in Python."""
    text: str | ast.expr
    file: CppFile | PyFile
    position: int | PyCall
    bindings: dict[str, Expression | None] | None = None  # helper parameters, None when the call omits one

    @property
    def source(self) -> str:
        return self.text if isinstance(self.text, str) else ast.unparse(self.text)

    def bind(self, values: dict[str, Expression | None]) -> Expression:
        """Return the expression as seen by a caller that passes `values` to the function around it."""
        if self.bindings is None:
            return replace(self, bindings=values)
        return replace(self, bindings={name: item and item.bind(values) for name, item in self.bindings.items()})


def written_by(expression: Expression | None) -> frozenset[str]:
    """Return the texts that the calling context supplies to an expression."""
    if expression is None:
        return frozenset()
    if expression.bindings is None:
        return frozenset([expression.source])
    return frozenset().union(*map(written_by, expression.bindings.values()))


@dataclass
class Endpoint:
    """A call that creates a ROS endpoint. `name` is None when source does not establish it."""
    file: CppFile | PyFile
    position: int
    kind: str
    role: str
    interface: Expression | None
    expression: str
    node: str | None
    name: str | None
    qos: Expression | None = None  # empty text when the call leaves the ROS default
    is_helper: bool = False


class ClassGraph:
    """Classes by the file that declares them and their name, with the names of their bases."""

    def __init__(self, classes: list[tuple[CppFile | PyFile, str, list[str], str]]) -> None:
        self.bases: dict[tuple, set[str]] = {}
        self.files: dict[str, dict[Path, CppFile | PyFile]] = {}
        self.known: dict[tuple, list[tuple]] = {}
        self.scopes: dict[tuple, set[str]] = {}  # C++ namespaces and classes around a class
        for file, name, bases, scope in classes:
            self.scopes.setdefault((file.path, name), set()).add(scope)
            self.bases.setdefault((file.path, name), set()).update(bases)
            self.files.setdefault(name, {})[file.path] = file

    def nearest(self, file: CppFile | PyFile, text: str, files: list[CppFile | PyFile]) -> list[CppFile | PyFile]:
        """Return the files that `text` in `file` can mean: what it includes or imports wins, then its package.

        The definition can also be in a file that is not read; then no other file is a candidate.
        """
        package = [item for item in files if item.package == file.package]
        return [item for item in package if file.sees(item, text)] or [item for item in files if file.sees(item, text)] \
            or ([] if file.unread else package or files)

    def key(self, file: CppFile | PyFile, name: str | None) -> tuple:
        """Identify the class that code in `file` belongs to. A class outside the source has a key without bases."""
        declared = self.files.get(name, {})
        if file.path in declared:
            return file.path, name
        # Another file can hold the members of a class only when it includes the declaration.
        found = self.nearest(file, str(name), [item for item in declared.values() if item.package == file.package
                                               and (item.path.suffix in {".h", ".hpp"} or file.sees(item, str(name)))])
        if len(found) == 1:
            return found[0].path, name
        return (file.path if found else file.package), name

    def parents(self, key: tuple) -> list[tuple]:
        """Return the workspace classes a class inherits from."""
        if key not in self.known:
            self.known[key] = []
            for base in sorted(self.bases.get(key, ())):
                file, name = self.files[key[1]][key[0]], re.split(r"::|\.", base)[-1]
                declared = {path: item for path, item in self.files.get(name, {}).items() if (path, name) != key}
                found = [file] if file.path in declared else self.nearest(file, base, list(declared.values()))
                self.known[key] += [(item.path, name) for item in found]
        return self.known[key]

    def nodes(self, roots: set[str]) -> set[tuple]:
        """Return classes that reach a ROS node base, directly or through other workspace classes."""
        found = {key for key, bases in self.bases.items() for base in bases & roots if not self.is_own_class(key, base)}
        while more := {key for key in self.bases if key not in found and found.intersection(self.parents(key))}:
            found |= more
        return found

    def is_own_class(self, key: tuple, base: str) -> bool:
        """Tell whether a bare C++ base such as `Node` names a class of the source and not the ROS class."""
        file = self.files[key[1]][key[0]]
        for path, other in {} if re.search(r"\W", base) else self.files.get(base, {}).items():
            if (path, base) == key or path != key[0] and not file.sees(other, base):
                continue
            for scope in self.scopes[path, base]:
                opened = scope and re.search(rf"\busing\s+(?:namespace\s+(?:\w+::)*{scope.split('::')[-1]}"
                                             rf"|(?:\w+::)*{scope.split('::')[-1]}::{base})\s*;", file.code)
                if opened or any(f"{inner}::".startswith(f"{scope}::" if scope else "") for inner in self.scopes[key]):
                    return True
        return False

    def descends(self, key: tuple, ancestor: tuple) -> bool:
        pending, seen = [key], set()
        while pending:
            current = pending.pop()
            if current == ancestor:
                return True
            if current not in seen:
                seen.add(current)
                pending.extend(self.parents(current))
        return False
