"""Settings, file locations and instance records shared by the launch file readers."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from ros_source import evidence


SHARE = "$(find-pkg-share "
DIRNAME = "$(dirname)"


def setting(value: object, default: object, expression: str) -> dict[str, object]:
    """Describe one configured value. `value` is None when source does not prove it.

    `default` is the value that applies when nobody overrides the launch arguments in the expression.
    """
    return {"value": value, "default": default if value is None else None, "expression": expression}


@dataclass
class Scoped:
    """Namespaces, remappings and parameters that a launch file applies to all later actions in a group."""
    namespaces: list[dict[str, object]] = field(default_factory=list)
    remappings: list[dict[str, object]] = field(default_factory=list)
    parameters: list[dict[str, object]] = field(default_factory=list)

    def __add__(self, other: Scoped) -> Scoped:
        return Scoped(self.namespaces + other.namespaces, self.remappings + other.remappings,
                      self.parameters + other.parameters)


class LaunchFile:
    """The record of one launch file and of the node instances it configures."""

    def __init__(self, path: Path, root: Path, packages: dict[str, list[Path]], package: str) -> None:
        self.path, self.root, self.packages = path, root, packages
        self.instances: list[dict[str, object]] = []
        self.record: dict[str, object] = {
            "id": path.relative_to(root).as_posix(), "package": package, "evidence": self.at(1),
            "arguments": [], "includes": [], "unresolved": []}

    def at(self, line: int) -> dict[str, object]:
        return evidence(self.path, self.root, line)

    def locate(self, found: dict[str, object]) -> dict[str, object] | None:
        """Return the source file that a path setting names, or None when it is not in the source root."""
        text = found["value"] if found["value"] is not None else found["default"]
        if not isinstance(text, str):
            return None
        if text.startswith(SHARE):
            package, _, rest = text[len(SHARE):].partition(")")
            folders = self.packages.get(package.strip(), [])
        elif text.startswith(DIRNAME):
            folders, rest = [self.path.parent], text[len(DIRNAME):]
        else:
            return None
        files = [Path(os.path.normpath(f"{folder}/{rest}")) for folder in folders]
        files = [file for file in files if self.root in file.parents and file.is_file()]
        return evidence(files[0], self.root, 1) if len(files) == 1 else None

    def argument(self, name: dict[str, object], default: dict[str, object] | None, line: int) -> None:
        self.record["arguments"].append({"name": name["value"], "name_expression": name["expression"],
                                         "default": default, "evidence": self.at(line)})

    def unresolved(self, reason: str, expression: str, line: int) -> None:
        self.record["unresolved"].append({"reason": reason, "expression": expression, "evidence": self.at(line)})

    def remapping(self, source, target, expression: str, line: int, conditions=()) -> dict[str, object]:
        return {"from": source, "to": target, "expression": expression, "conditions": list(conditions),
                "evidence": self.at(line)}

    def parameter(self, name: str | None, value, expression: str, line: int, conditions=()) -> dict[str, object]:
        return {"kind": "value" if value else "unresolved", "name": name, "value": value, "expression": expression,
                "conditions": list(conditions), "evidence": self.at(line)}

    def parameter_file(self, path: dict[str, object], rewritten: bool, line: int, conditions=()) -> dict[str, object]:
        return {"kind": "file", "path": path, "file": self.locate(path), "rewritten": rewritten,
                "expression": path["expression"], "conditions": list(conditions), "evidence": self.at(line)}

    def include(self, path: dict[str, object], arguments: list, conditions, loops, scoped: Scoped, line: int) -> None:
        self.record["includes"].append({
            "path": path, "file": self.locate(path), "arguments": arguments, "conditions": conditions, "loops": loops,
            "pushed_namespaces": scoped.namespaces, "remappings": scoped.remappings, "parameters": scoped.parameters,
            "evidence": self.at(line)})

    def instance(self, kind: str, line: int, scoped: Scoped, *, package=None, executable=None, plugin=None, name=None,
                 namespace=None, remappings=(), parameters=(), conditions=(), loops=(), container=None,
                 arguments=None, ros_arguments=None, unpacked_arguments=None, traced=True) -> None:
        target = plugin or executable
        self.instances.append({
            "id": f"{self.record['id']}:{kind}:{target['expression'] if target else '?'}:{line}", "kind": kind,
            "launch_file": self.record["id"], "package": package, "executable": executable, "plugin": plugin,
            "name": name, "namespace": namespace, "pushed_namespaces": scoped.namespaces,
            "remappings": [*scoped.remappings, *remappings], "parameters": [*scoped.parameters, *parameters],
            "conditions": list(conditions), "loops": list(loops), "container": container, "arguments": arguments,
            "ros_arguments": ros_arguments, "unpacked_arguments": unpacked_arguments, "traced": traced, "evidence": self.at(line)})
