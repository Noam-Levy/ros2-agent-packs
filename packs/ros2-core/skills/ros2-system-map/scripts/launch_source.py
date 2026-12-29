"""Settings, file locations and instance records shared by the launch file readers."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from launch_values import Known, Tree, evaluate, markup_tree, unresolved_argument
from ros_source import evidence


SHARE = "$(find-pkg-share "
DIRNAME = "$(dirname)"


# Keys that hold what the launch views need to work out a file again. `without_trees` takes them out of the graph.
INTERNAL = {"tree", "function", "step", "effects", "tokens", "own", "location"}


def setting(value: object, default: object, expression: str, tree: Tree) -> dict[str, object]:
    """Describe one configured value. `value` is None when source does not prove it.

    `default` is the value that applies when nobody overrides the launch arguments in the expression.
    """
    return {"value": value, "default": default if value is None else None, "expression": expression, "tree": tree}


def without_trees(item: object) -> object:
    if isinstance(item, list):
        return [without_trees(value) for value in item]
    if not isinstance(item, dict):
        return item
    return {key: without_trees(value) for key, value in item.items() if key not in INTERNAL}


@dataclass(frozen=True)
class Guard:
    """A condition of a launch action. A launch view works out each object once, where the launch first reaches it."""
    text: str
    tree: Tree
    is_negated: bool = False


@dataclass(frozen=True)
class Group:
    """A group action, which can undo the changes that its actions make to later ones."""
    position: tuple[int, ...]
    scoped: bool | None  # None when source does not decide it
    forwarding: bool = True


@dataclass(frozen=True)
class Step:
    """When a launch action runs: its place in the order of the file, and what is around it."""
    position: tuple[int, ...]
    groups: tuple[Group, ...] = ()
    guards: tuple[Guard, ...] = ()
    is_delayed: bool = False  # a timer or an event starts it, after the rest of the launch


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
            "arguments": [], "includes": [], "unresolved": [], "effects": [], "location": str(path)}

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

    def unknown(self, expression: str) -> dict[str, object]:
        """Return a setting of which only the source text is known."""
        return setting(None, None, expression, ("unknown", expression, str(self.record["id"])))

    def markup_setting(self, source: str, defaults: dict[str, str | None]) -> dict[str, object]:
        tree = markup_tree(source, str(self.record["id"]))
        return setting(evaluate(tree, lambda name, _: unresolved_argument(name)).value,
                       evaluate(tree, lambda name, _: Known(defaults.get(name), name)).value, source, tree)

    def effect(self, kind: str, step: Step, content: dict[str, object]) -> None:
        """Record an action that changes what later actions get."""
        self.record["effects"].append({"kind": kind, "step": step, "content": content})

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

    def include(self, path: dict[str, object], arguments: list, conditions, loops, scoped: Scoped, line: int, step: Step) -> None:
        self.record["includes"].append({
            "path": path, "file": self.locate(path), "arguments": arguments, "conditions": conditions, "loops": loops,
            "pushed_namespaces": scoped.namespaces, "remappings": scoped.remappings, "parameters": scoped.parameters,
            "evidence": self.at(line), "step": step})

    def instance(self, kind: str, line: int, scoped: Scoped, step: Step, *, package=None, executable=None, plugin=None, name=None,
                 namespace=None, remappings=(), parameters=(), conditions=(), loops=(), container=None,
                 arguments=None, ros_arguments=None, unpacked_arguments=None, traced=True,
                 tokens: tuple[list[Tree], list[Tree]] = ((), ())) -> None:
        target = plugin or executable
        self.instances.append({
            "id": f"{self.record['id']}:{kind}:{target['expression'] if target else '?'}:{line}", "kind": kind,
            "launch_file": self.record["id"], "package": package, "executable": executable, "plugin": plugin,
            "name": name, "namespace": namespace, "pushed_namespaces": scoped.namespaces,
            "remappings": [*scoped.remappings, *remappings], "parameters": [*scoped.parameters, *parameters],
            "conditions": list(conditions), "loops": list(loops), "container": container, "arguments": arguments,
            "ros_arguments": ros_arguments, "unpacked_arguments": unpacked_arguments, "traced": traced, "evidence": self.at(line),
            "step": step, "tokens": tokens, "own": {"remappings": list(remappings), "parameters": list(parameters)}})
