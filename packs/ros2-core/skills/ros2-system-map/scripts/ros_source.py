"""Names and class relationships shared by the C++ and Python extractors."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cpp_source import CppFile
    from python_source import PyFile


ROLES = {"create_publisher": "publisher", "create_subscription": "subscriber"}
SELF = {"", "this", "self", "super()", "shared_from_this()"}


def evidence(path: Path, root: Path, line: int) -> dict[str, object]:
    return {"path": path.relative_to(root).as_posix(), "line": line}


@dataclass
class Endpoint:
    """A publisher or subscriber call. `topic` is None when source does not establish its name."""
    file: CppFile | PyFile
    position: int
    role: str
    interface: str | None
    expression: str
    node: str | None
    topic: str | None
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
