"""The ROS 2 rules for names: how namespaces, remappings and parameters make the final names of a node."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from launch_markup import UnsupportedYaml
from launch_values import Known, hidden, joined
from parameter_file import read_parameters
from ros_source import read_source


ROOT = Known("/", "/")
# ROS remaps these names of an action, and not the name of the action itself.
ACTION_NAMES = {"send_goal": "service", "cancel_goal": "service", "get_result": "service", "feedback": "topic", "status": "topic"}


def text(value: str) -> Known:
    return Known(value, value)


def absolute(value: str) -> Known:
    return text("/" + "/".join(filter(None, value.split("/"))))


def inside(namespace: Known, name: Known) -> Known:
    """Return a name in a namespace."""
    if namespace.value == "/":
        namespace = text("")
    return joined(namespace, ROOT, name)


def nested(outer: Known | None, own: Known | None) -> Known | None:
    """Add a namespace to the one around it. None means that nothing gives a namespace."""
    if own is None:
        return outer
    if own.value is not None:
        if own.value.startswith("/") or outer is None:
            return absolute(own.value)
        return inside(outer, text(own.value.strip("/"))) if own.value.strip("/") else outer
    if own.is_open:
        return own._replace(symbol=hidden((outer or ROOT).symbol) + own.symbol)
    return own if own.symbol.startswith("/") else inside(outer or ROOT, own)


def last_part(name: Known) -> str | None:
    known = name.value if name.value is not None else name.tail
    return known.rsplit("/", 1)[1] if "/" in known else None


def is_same(first: Known, second: Known) -> bool | None:
    """Compare two names; None when the source does not decide it."""
    if first.symbol == second.symbol:
        return True
    if first.value is not None and second.value is not None:
        return False
    ends = last_part(first), last_part(second)
    return False if None not in ends and ends[0] != ends[1] else None


@dataclass
class Rule:
    """A remapping rule: `kind:node:source:=target`, where the first two parts are optional."""
    source: Known | None
    target: Known | None
    expression: str
    evidence: dict[str, object]
    applies: bool | None = True


@dataclass
class NodeIdentity:
    """The final name and namespace of one node; the names of its endpoints depend on them."""
    name: Known
    namespace: Known

    @property
    def full(self) -> Known:
        return inside(self.namespace, self.name)

    def expand(self, name: Known) -> Known:
        """Make a relative or private name absolute."""
        if name.value is not None:
            if "{" in name.value:
                return Known(None, name.value)
            if name.value.startswith("~"):
                rest = name.value[1:].strip("/")
                return inside(self.full, text(rest)) if rest else self.full
            return absolute(name.value) if name.value.startswith("/") else inside(self.namespace, name)
        if name.is_open:
            return name._replace(symbol=hidden(self.full.symbol) + name.symbol)
        if name.symbol.startswith("~/"):
            return inside(self.full, name._replace(symbol=name.symbol[2:]))
        return name if name.symbol.startswith("/") else inside(self.namespace, name)

    def matches(self, rule: Rule, name: Known, kind: str) -> bool | None:
        """Tell whether a rule applies to a final name."""
        if rule.source is None or rule.target is None:
            return None
        source = rule.source
        if source.value is not None:
            if scheme := re.match(r"(rostopic|rosservice)://", source.value):
                if scheme.group(1) != f"ros{kind}":
                    return False
                source = text(source.value[scheme.end():])
            if named := re.match(r"(\w+):(?!=)", source.value):
                same = is_same(self.name, text(named.group(1)))
                found = is_same(name, self.expand(text(source.value[named.end():])))
                return False if False in (same, found) else None if None in (same, found) else True
        return is_same(name, self.expand(source))

    def remap(self, name: Known, kind: str, rules: list[Rule]) -> tuple[Known, Rule | None]:
        """Apply the first rule that matches, as ROS does. The rule is also returned when it only can match."""
        for rule in rules:
            found = self.matches(rule, name, kind)
            if found is False or rule.applies is False:
                continue
            if found is None or rule.applies is None:
                return Known(None, hidden(rule.expression) + name.symbol), rule
            return self.expand(rule.target), rule
        return name, None

    def remap_action(self, name: Known, rules: list[Rule]) -> tuple[Known, Rule | None]:
        """ROS remaps each topic and service of an action, so the action moves only when all of them move together."""
        found = {part: self.remap(joined(name, text(f"/_action/{part}")), kind, rules) for part, kind in ACTION_NAMES.items()}
        used = next((rule for _, rule in found.values() if rule), None)
        if used is None:
            return name, None
        moved = {new.value[:-len(f"/_action/{part}")] if new.value and new.value.endswith(f"/_action/{part}") else None
                 for part, (new, _) in found.items()}
        only = moved.pop() if len(moved) == 1 else None
        return (text(only) if only else Known(None, hidden(used.expression) + name.symbol)), used


@dataclass
class Setting:
    """The value of a node parameter and where it comes from. `note` tells why the value is not certain."""
    value: Known
    origin: str
    evidence: dict[str, object] | None
    note: str | None = None


@dataclass
class Parameters:
    """The parameters that a launch gives to one node, in the order in which ROS applies them."""
    is_component: bool = False  # the launch itself reads the parameters of a component, and then the last value wins
    slots: dict[tuple[str, int], dict[str, Setting]] = field(default_factory=dict)
    sources: int = 0
    unread: Setting | None = None  # a file whose values are not certain, which can hold every parameter
    hints: dict[str, Setting] = field(default_factory=dict)
    later: set[str] = field(default_factory=set)  # the parameters set after that file

    def put(self, key: str, name: str, setting: Setting) -> None:
        # ROS joins the values with an equal key, at the place of the first one.
        self.slots.setdefault((key, self.sources if self.is_component else 0), {})[name] = setting
        self.later.add(name)

    def add_unread(self, setting: Setting) -> None:
        self.unread = setting
        self.later.clear()

    def add(self, key: str, name: str | None, value: Known, evidence: dict[str, object], applies: bool | None = True) -> None:
        self.sources += 1
        if name is None:
            self.add_unread(Setting(value, "launch file", evidence, "the launch file sets a parameter whose name is not resolved"))
            return
        note = None if applies else "the source does not decide whether the launch sets this parameter"
        self.put(key, name, Setting(value if applies else Known(None, value.symbol), "launch file", evidence, note))

    def add_file(self, path: Path | None, shown: str, at: Callable[[int], dict[str, object]], evidence: dict[str, object],
                 rewritten: bool, applies: bool | None) -> None:
        """Add the values of a file. `at` gives the location of a line in it."""
        self.sources += 1
        source, found = read_source(path) if path else None, None
        try:
            found = read_parameters(source) if source is not None else None
        except UnsupportedYaml:
            pass
        note = "the launch file changes the values of this file" if rewritten else \
            "the source does not decide whether the launch uses this file" if not applies else \
            f"the map cannot read the parameter file {shown}" if found is None else None
        # For a component, the launch applies the exact name of the node last.
        for key, values in sorted((found or {}).items(), key=lambda item: self.is_component and "*" not in item[0]):
            for name, item in values.items():
                setting = Setting(Known(item.value, item.written if item.value is None else item.value), "parameter file",
                                  at(item.line), note)
                if note:
                    self.hints[name] = setting
                else:
                    self.put(key, name, setting)
        if note:
            self.add_unread(Setting(Known(None, shown), "parameter file", evidence, note))

    def find(self, name: str, node: NodeIdentity) -> Setting | None:
        """Return the setting of a parameter, or None when the launch does not give it a value."""
        result = None
        for (key, _), values in self.slots.items():
            if name not in values:
                continue
            found = self.matches(key, node)
            if found is None:
                return Setting(Known(None, values[name].value.symbol), values[name].origin, values[name].evidence,
                               "the source does not decide whether these parameters are for this node")
            result = values[name] if found else result
        if self.unread and not (self.is_component and name in self.later):
            hint = self.hints.get(name) or result or self.unread
            return Setting(Known(None, hint.value.symbol), hint.origin, hint.evidence, self.unread.note)
        return result

    def matches(self, key: str, node: NodeIdentity) -> bool | None:
        if key == "/**":
            return True
        if node.full.value is None:
            return None if "*" in key else is_same(text(key), node.full)
        pattern = re.escape(key).replace(r"/\*\*", r"(?:/\w+)*").replace(r"/\*", r"/\w+")
        return bool(re.fullmatch(pattern, node.full.value))
