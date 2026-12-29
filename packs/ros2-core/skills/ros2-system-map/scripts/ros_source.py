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
    """Classes by (package, name), with the names of their bases."""

    def __init__(self, classes: list[tuple[str, str, list[str]]]) -> None:
        self.bases: dict[tuple[str, str], set[str]] = {}
        self.packages: dict[str, set[str]] = {}
        for package, name, bases in classes:
            self.bases.setdefault((package, name), set()).update(bases)
            self.packages.setdefault(name, set()).add(package)

    def parents(self, key: tuple[str, str]) -> list[tuple[str, str]]:
        """Return the workspace classes a class inherits from; its own package wins over others."""
        names = [re.split(r"::|\.", base)[-1] for base in self.bases.get(key, ())]
        return [(package, name) for name in names for package in
                ([key[0]] if (key[0], name) in self.bases else self.packages.get(name, ()))]

    def nodes(self, roots: set[str]) -> set[tuple[str, str]]:
        """Return classes that reach a ROS node base, directly or through other workspace classes."""
        found = {key for key, bases in self.bases.items() if bases & roots}
        while more := {key for key in self.bases if key not in found and found.intersection(self.parents(key))}:
            found |= more
        return found

    def descends(self, key: tuple[str, str], ancestor: tuple[str, str]) -> bool:
        pending, seen = [key], set()
        while pending:
            current = pending.pop()
            if current == ancestor:
                return True
            if current not in seen:
                seen.add(current)
                pending.extend(self.parents(current))
        return False
