"""Names and class relationships shared by the C++ and Python extractors."""

from __future__ import annotations

import ast
import re
import sys
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, TextIO

if TYPE_CHECKING:
    from cpp_source import CppFile
    from python_source import PyCall, PyFile


# Node method -> (kind, role)
ROLES = {"create_publisher": ("topic", "publisher"), "create_subscription": ("topic", "subscriber"),
         "create_service": ("service", "server"), "create_client": ("service", "client")}
ROS_CLASSES = {"Node", "LifecycleNode"}
SELF = {"", "this", "self", "super()", "shared_from_this()"}


def printable(text: str) -> str:
    """Return text without characters that a terminal obeys or hides. A line break becomes a space."""
    return "".join(" " if char in "\r\n\t" else char for char in text if char in "\r\n\t" or unicodedata.category(char)[0] != "C")


def say(text: str, file: TextIO | None = None) -> None:
    """Print one line. File names, pages and snapshots are untrusted, so a command prints their text through here."""
    print(printable(text), file=file)


def read_source(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace").lstrip("\ufeff")
    except OSError as error:
        say(f"warning: skipped {path}: {error}", file=sys.stderr)
        return None


def evidence(path: Path, root: Path, line: int) -> dict[str, object]:
    return {"path": path.relative_to(root).as_posix(), "line": line}


def map_evidence(item: object, change: Callable[[dict[str, object]], dict[str, object]]) -> object:
    """Return a copy of a part of the graph with `change` applied to each file location."""
    if isinstance(item, list):
        return [map_evidence(value, change) for value in item]
    if type(item) is tuple:
        return tuple(map_evidence(value, change) for value in item)
    if not isinstance(item, dict):
        return item
    # A location in an external package also has a `url`; its path is not a path on this computer.
    return change(item) if item.keys() == {"path", "line"} else {key: map_evidence(value, change) for key, value in item.items()}


def check_places(item: object, is_place: bool = False) -> None:
    """Raise ValueError when a file location in a graph from outside has another form than `evidence` gives it."""
    if isinstance(item, list):
        for value in item:
            check_places(value)
    elif is_place or isinstance(item, dict) and {"path", "line"} <= item.keys() <= {"path", "line", "url"}:
        if not isinstance(item, dict) or not {"path", "line"} <= item.keys() <= {"path", "line", "url"} \
                or not isinstance(item["path"], str) or type(item["line"]) is not int or not isinstance(item.get("url", ""), str):
            raise ValueError(f"a file location is not valid: {str(item)[:200]}")
    elif isinstance(item, dict):
        for key, value in item.items():
            check_places(value, key == "evidence" and value is not None)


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
    call: tuple[PyCall, ast.expr | None] | None = None  # in Python: the call and its name argument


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
                                               and (item.is_header or file.sees(item, str(name)))])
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
                if name in ROS_CLASSES:
                    # Many projects have a class with this name, so a guess by name is often wrong.
                    declared = {path: item for path, item in declared.items() if self.can_mean(key, base, path)}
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
        return "." not in base and any((path, base) != key and self.can_mean(key, base, path) for path in self.files.get(base, ()))

    def can_mean(self, key: tuple, base: str, path: Path) -> bool:
        """Tell whether a base of a class can name the class in the file `path`, by the rules of the language."""
        file, name = self.files[key[1]][key[0]], re.split(r"::|\.", base)[-1]
        other = self.files[name][path]
        if "." in base:
            # A package can export the class of one of its modules.
            return file.sees(other, base) or base.split(".")[0] in path.with_suffix("").parts
        if path.suffix == ".py":
            return path == key[0]
        if path != key[0] and not file.sees(other, base):
            return False
        qualifier = base.rpartition("::")[0]
        for scope in self.scopes[path, name]:
            if qualifier:
                if f"::{scope}".endswith(f"::{qualifier}"):
                    return True
                continue
            last = scope.split("::")[-1]
            if scope and re.search(rf"\busing\s+(?:namespace\s+(?:\w+::)*{last}|(?:\w+::)*{last}::{name})\s*;", file.code):
                return True
            for inner in self.scopes[key]:
                around = [item for item in file.ros_names(name) if f"{inner}::".startswith(f"{item}::" if item else "")]
                if f"{inner}::".startswith(f"{scope}::" if scope else "") and not any(len(item) >= len(scope) for item in around):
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
