"""Interface names and definitions: messages, services and actions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from cpp_source import CppFile
from python_source import PyCall, dotted
from ros_source import ClassGraph, Expression


INTERFACE_SUFFIXES = {".msg", ".srv", ".action"}
CPP_ALIAS = re.compile(
    r"\busing\s+(\w+)\s*=\s*([\w:]+)\s*;|\busing\s+((?:::)?(?:\w+::)+(\w+))\s*;|\btypedef\s+([\w:]+)\s+(\w+)\s*;")


def canonical(full_name: str) -> str | None:
    """Turn `std_msgs::msg::String` or `std_msgs.msg.String` into `std_msgs/msg/String`."""
    match = re.fullmatch(r"(?:::)?(\w+)(?:::|\.)(msg|srv|action)(?:::|\.)(?:_\w+\.)?(\w+)", full_name)
    return "/".join(match.groups()) if match else None


@dataclass
class Alias:
    target: str
    file: CppFile
    position: int
    scope: tuple[int, int] | None  # None at namespace level
    owner: str | None  # class that declares it


def cpp_aliases(files: list[CppFile]) -> dict[str, list[Alias]]:
    found: dict[str, list[Alias]] = {}
    for file in files:
        for match in CPP_ALIAS.finditer(file.code):
            name, target = next((name, target) for name, target in (
                match.group(1, 2), match.group(4, 3), match.group(6, 5)) if name)
            scope, owner = file.scope(match.start())
            found.setdefault(name, []).append(Alias(target, file, match.start(), scope, owner))
    return found


def cpp_interface(expression: Expression, aliases: dict[str, list[Alias]], graph: ClassGraph) -> str | None:
    """Return the interface that a C++ type names, through aliases with one meaning at that place."""
    text, file, position = str(expression.text), expression.file, expression.position
    for _ in range(8):
        if found := canonical(text):
            return found
        if not re.fullmatch(r"\w+", text) or file.is_template_parameter(text, position):
            return None
        known = aliases.get(text, [])
        cls = file.at(file.classes, position)
        owner = graph.key(file, cls)
        local = [item for item in known if item.file is file and item.scope and item.scope[0] <= position < item.scope[1]]
        smallest = min((item.scope[1] - item.scope[0] for item in local), default=0)
        same_package = [item for item in known if item.file.package == file.package
                        and (item.file is file or item.file.path.suffix in {".h", ".hpp"})]
        for level in ([item for item in local if item.scope[1] - item.scope[0] == smallest],
                      [item for item in same_package if cls and item.owner == cls and graph.key(item.file, cls) == owner],
                      [item for item in known if cls and item.owner
                       and graph.descends(owner, graph.key(item.file, item.owner))],
                      [item for item in same_package if item.file is file and not item.scope],
                      [item for item in same_package if not item.scope]):
            if level:
                break
        if len({item.target for item in level}) != 1 or file.unread and level[0].file is not file:
            return None
        text, file, position = level[0].target, level[0].file, level[0].position
    return None


def python_interface(expression: Expression) -> str | None:
    use = expression.position
    assert isinstance(use, PyCall)
    first = dotted(expression.text).split(".")[0]
    if use.function and first in {arg.arg for arg in [*use.function.args.posonlyargs, *use.function.args.args,
                                                      *use.function.args.kwonlyargs]}:
        return None
    if first in use.file.ambiguous:
        return None
    return canonical(use.file.full_name(expression.text))


def interface_name(path: Path, package: str) -> str:
    return f"{package}/{path.suffix[1:]}/{path.stem}"


def interface_finding(source: dict, target: dict) -> dict[str, object] | None:
    """Return a finding unless both endpoints are known to use one interface."""
    types = [endpoint["interface_type"] for endpoint in (source, target)]
    if types[0] and types[0] == types[1]:
        return None
    shown = ", ".join(f"{endpoint['role']} uses {endpoint['interface_type'] or endpoint['interface'] or 'an unknown type'}"
                      for endpoint in (source, target))
    known = all(types)
    return {"type": "interface", "level": "error" if known else "incomplete", "compatible": False if known else None,
            "message": f"{'Different interface types cannot communicate' if known else 'The interface type is not established'}: "
                       f"{shown}"}
