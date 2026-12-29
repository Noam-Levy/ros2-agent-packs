"""Follow each launch file, and connect the nodes that it starts by their final names."""

from __future__ import annotations

import ast
import itertools
import os
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path

from connections import connect
from cpp_names import NodeName
from external_source import Tree
from launch_source import DIRNAME, SHARE, Guard, Step
from launch_values import TRUTH, Known, evaluate, hidden, joined, unresolved_argument
from node_names import ROOT, NodeIdentity, Parameters, Rule, Setting, inside, nested
from parameter_file import scalar
from ros_source import evidence


OPTION_VALUES = {"--log-level", "-e", "--enclave", "--log-config-file", "--log-file-name"}
MAX_DEPTH = 30


@dataclass(frozen=True)
class Condition:
    text: str
    key: tuple[str, bool]
    holds: bool | None

    def excludes(self, other: Condition) -> bool:
        """Tell whether the two conditions can never hold together."""
        if self.key == (other.key[0], not other.key[1]):
            return True
        own, others = self.comparison(), other.comparison()
        if not own or not others or own[0] != others[0]:
            return False
        return own[2] is not others[2] if own[1] == others[1] else not own[2] and not others[2]

    def comparison(self) -> tuple[str, str, bool] | None:
        """Return (left side, text, is not equal) when the condition compares something with a text."""
        if match := re.fullmatch(r"\$\(equals (.+) ([^\s$()\0]+)\)", self.key[0]):
            return match.group(1), match.group(2), self.key[1]
        match = re.fullmatch(r"\0python\0\s*(['\"]?)([^'\"=!<>]+)\1\s*([=!])=\s*(['\"])([^'\"\0$]*)\4\s*", self.key[0])
        return match and (match.group(2), match.group(5), self.key[1] is not (match.group(3) == "!"))


@dataclass
class Fact:
    """What a launch action changed for later actions."""
    number: int
    kind: str
    name: str | None = None
    content: object = None
    conditions: tuple[Condition, ...] = ()


@dataclass
class Visit:
    """One reading of a launch file. A file that is included twice is read twice."""
    file: dict[str, object]
    conditions: tuple[Condition, ...]
    loops: tuple[str, ...]
    path: tuple[str, ...]
    known: dict[int, Condition] = field(default_factory=dict)


@dataclass
class Unit:
    """What a node instance starts with, before the name in the code is known."""
    instance: dict[str, object]
    name: Known | None
    namespace: Known | None
    rules: list[Rule]
    parameters: Parameters
    uncertain: str | None = None
    has_own_parameters: bool = False  # the code can replace the parameter values


def repeats(loop: str) -> bool:
    """Tell whether source proves that a loop runs."""
    try:
        items = ast.parse(f"[0 {loop}]", mode="eval").body.generators[0].iter
    except (SyntaxError, AttributeError):
        return False
    return isinstance(items, (ast.List, ast.Tuple)) and bool(items.elts) or \
        isinstance(items, ast.Call) and bool(re.fullmatch(r"range\([1-9]\d*\)", ast.unparse(items)))


def without_not(symbol: str) -> tuple[str, bool]:
    """Return the symbol of a Python expression in one form, without `not` around it, and whether there was one."""
    mark, is_opposite = hidden("python"), False
    if not symbol.startswith(mark):
        return symbol, False
    try:
        item = ast.parse(symbol[len(mark):].replace("\0", "\1").strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return symbol, False
    while isinstance(item, ast.UnaryOp) and isinstance(item.op, ast.Not):
        item, is_opposite = item.operand, not is_opposite
    return mark + ast.unparse(item), is_opposite


def shown(known: Known | None) -> dict[str, object] | None:
    return known and {"value": known.value if isinstance(known.value, str) else None, "expression": known.shown}


def plain(value: Known) -> Known:
    """Return the value of a parameter, which ROS reads as YAML."""
    return value if not isinstance(value.value, str) or scalar(value.value) == value.value else Known(None, value.symbol)


class Workspace:
    """The source trees, with what the launch views look up in them."""

    def __init__(self, trees: list[Tree]) -> None:
        self.trees = trees
        graph = trees[0].graph  # it also holds what was read from external packages
        self.files = {file["location"]: file for file in graph["launch_files"]}
        self.folders = {posixpath.dirname(file["id"]): [Path(file["location"]).parent] for file in graph["launch_files"]}
        self.instances: dict[str, list[dict[str, object]]] = {}
        self.endpoints: dict[str, list[dict[str, object]]] = {}
        for item in graph["instances"]:
            self.instances.setdefault(item["launch_file"], []).append(item)
        for item in graph["endpoints"]:
            self.endpoints.setdefault(item["node"], []).append(item)
        self.source = {item["id"]: item for item in graph["endpoints"]}
        self.names: dict[tuple, NodeName] = {}

    def tree(self, package: object) -> Tree | None:
        return next((tree for tree in self.trees if package in tree.implementations.packages), None)

    def locate(self, name: object) -> Path | None:
        """Return the source file that a path names, when there is exactly one."""
        if not isinstance(name, str):
            return None
        if name.startswith(SHARE):
            package, _, rest = name[len(SHARE):].partition(")")
            tree = self.tree(package.strip())
            folders = tree.implementations.packages[package.strip()] if tree else []
        elif match := re.match(r"\$\(dirname (.*?)\)", name):
            folders, rest = self.folders.get(match.group(1), []), name[match.end():]
        else:
            return None
        files = {Path(os.path.normpath(f"{folder}/{rest}")) for folder in folders}
        files = {file for file in files if any(tree.root in file.parents for tree in self.trees) and file.is_file()}
        return files.pop() if len(files) == 1 else None

    def at(self, path: Path, line: int) -> dict[str, object]:
        tree = next(tree for tree in self.trees if tree.root in path.parents)
        return tree.pin(evidence(path, tree.root, line))

    def implementations(self, package: Known | None, target: Known | None, is_plugin: bool) -> tuple[list[str], str | None]:
        values = [item.value if item else None for item in (package, target)]
        tree = self.tree(values[0]) or self.trees[0]
        nodes, _, note = tree.implementations.find(*values, is_plugin)
        return nodes, note

    def endpoints_of(self, node: str | None) -> list[dict[str, object]]:
        """Return the endpoints of a node, also those that its base classes create."""
        tree = next((tree for tree in self.trees if node in tree.implementations.node_ids.values()), None)
        return self.endpoints.get(node, []) + [item for base, replaced in (tree.implementations.bases(node) if tree else ())
                                               for item in self.endpoints.get(base, []) if item["function"] not in replaced]

    def node_name(self, package: str, target: str, is_plugin: bool, node: str) -> NodeName:
        key = package, target, is_plugin, node
        if key not in self.names:
            self.names[key] = self.tree(package).implementations.node_name(*key)
        return self.names[key]


class LaunchView:
    """Runs one launch file by itself with the defaults of its arguments."""

    def __init__(self, workspace: Workspace, file: dict[str, object]) -> None:
        self.workspace, self.file = workspace, file
        self.log: list[Fact] = []
        self.numbers = itertools.count(1)
        self.visit = Visit(file, (), (), (str(file["location"]),))
        self.conditions: tuple[Condition, ...] = ()  # those of the action that runs now
        self.delayed: list[tuple[Visit, list]] = []
        self.arguments: dict[str, dict[str, object]] = {}
        self.includes: list[dict[str, object]] = []
        self.nodes: list[dict[str, object]] = []
        self.endpoints: list[dict[str, object]] = []
        self.starts: dict[str, tuple[bool | None, tuple[Condition, ...], bool]] = {}
        self.read(self.visit)
        while self.delayed:
            self.run(*self.delayed.pop(0))

    def applies(self, conditions: tuple[Condition, ...]) -> bool | None:
        """Tell whether an earlier action, with these conditions, ran when the action that runs now does."""
        open_conditions = [item for item in conditions if item not in self.conditions and item.holds is not True]
        if any(item.holds is False or any(item.excludes(own) for own in self.conditions) for item in open_conditions):
            return False
        return None if open_conditions else True

    def add(self, kind: str, name: str | None = None, content: object = None, extra: tuple[Condition, ...] = ()) -> None:
        self.log.append(Fact(next(self.numbers), kind, name, content, self.conditions + extra))
        if name == "ros_namespace":
            # ROS keeps the pushed namespace in the launch argument with this name.
            self.add("namespace", content=Known(None, hidden(next(self.numbers)) + "$(var ros_namespace)"), extra=extra)

    def look_up(self, name: str, own: Known | None) -> Known:
        found = self.configured(name)
        return found or own or unresolved_argument(name)

    def configured(self, name: str) -> Known | None:
        """Return the value of a launch argument, or None when nothing has set it."""
        for fact in reversed(self.log):
            if fact.kind == "clear":
                return None
            if fact.kind not in {"set", "unset"} or fact.name not in {name, None}:
                continue
            applies = self.applies(fact.conditions)
            if applies is None or applies and fact.name is None:
                return Known(None, hidden(fact.number) + f"$(var {name})")
            if applies:
                return fact.content if fact.kind == "set" else None
        return None

    def value(self, tree: tuple | None) -> Known:
        found = evaluate(tree, self.look_up) if tree else Known(None, "?")
        if DIRNAME not in found.symbol:
            return found
        folder = f"$(dirname {posixpath.dirname(str(self.visit.file['id']))})"
        return Known(found.value.replace(DIRNAME, folder) if isinstance(found.value, str) else None,
                     found.symbol.replace(DIRNAME, folder), found.tail)

    def setting(self, item: dict[str, object] | None) -> Known | None:
        return item and self.value(item["tree"])

    def condition(self, guard: Guard) -> Condition:
        if id(guard) not in self.visit.known:
            found = self.value(guard.tree)
            holds = TRUTH.get(str(found.value).strip().lower()) if found.value is not None else None
            symbol, negated = found.symbol, guard.is_negated
            while symbol.startswith("not "):
                symbol, negated = symbol[4:], not negated
            symbol, is_opposite = without_not(symbol)
            negated = negated is not is_opposite
            self.visit.known[id(guard)] = Condition(guard.text, (symbol, negated), None if holds is None else holds is not guard.is_negated)
        return self.visit.known[id(guard)]

    def read(self, visit: Visit) -> None:
        file = visit.file
        steps = [(item["step"], "effect", item) for item in file["effects"]]
        steps += [(item["step"], "include", item) for item in file["includes"]]
        steps += [(item["step"], "instance", item) for item in self.workspace.instances.get(file["id"], [])]
        steps.sort(key=lambda item: item[0].position)
        if later := [item for item in steps if item[0].is_delayed]:
            self.delayed.append((visit, later))
        self.run(visit, [item for item in steps if not item[0].is_delayed])

    def run(self, visit: Visit, steps: list[tuple[Step, str, dict[str, object]]]) -> None:
        outer, self.visit = (self.visit, self.conditions), visit
        groups: list[tuple] = []
        for step, kind, item in steps:
            self.leave(groups, sum(1 for (group, _), other in zip(groups, step.groups) if group == other))
            self.conditions = visit.conditions
            for group in step.groups[len(groups):]:
                groups.append((group, len(self.log)))
                if group.scoped is not False and not group.forwarding:
                    self.add("clear")
            for guard in step.guards:
                self.conditions += (self.condition(guard),)
            getattr(self, kind)(item)
        self.leave(groups, 0)
        self.visit, self.conditions = outer

    def leave(self, groups: list[tuple], count: int) -> None:
        """Undo what the actions of the groups that ended have changed."""
        while len(groups) > count:
            group, start = groups.pop()
            if group.scoped is True:
                del self.log[start:]
            elif group.scoped is None:
                unknown = Condition("the scope of a group", (hidden(next(self.numbers)), False), None)
                for fact in self.log[start:]:
                    fact.conditions += (unknown,)

    def effect(self, item: dict[str, object]) -> None:
        kind, content = item["kind"], item["content"]
        if kind in {"argument", "set", "unset"}:
            name = self.value(content["name"])
            self.configure(kind, name.value if isinstance(name.value, str) else None, content)
        elif kind == "namespace":
            self.add("namespace", content=self.setting(content))
        elif kind == "remapping":
            self.add("remapping", content=self.rule(content))
        else:
            # The path and the value depend on the arguments at this place.
            self.add("parameter", content=self.parameter(content))

    def configure(self, kind: str, name: str | None, content: dict[str, object]) -> None:
        if kind != "argument":
            self.add(kind, name, self.value(content["value"]) if content["value"] else None)
        elif name is not None and self.configured(name) is None:
            default = self.value(content["value"]) if content["value"] else None
            self.add("set", name, default or unresolved_argument(name))
            self.arguments.setdefault(name, {"name": name, "default": shown(default), "evidence": content["evidence"]})

    def include(self, item: dict[str, object]) -> None:
        path, visit = self.setting(item["path"]), self.visit
        found = self.workspace.locate(path.value)
        file = self.workspace.files.get(str(found))
        given = []
        for argument in item["arguments"]:
            name = self.value(argument["tree"]) if argument["tree"] else None
            value = self.setting(argument["value"]) or Known(None, "?")
            self.add("set", name.value if name and isinstance(name.value, str) else None, value)
            given.append({"name": name.shown if name else None, "value": shown(value), "evidence": argument["evidence"]})
        reason = "the file name is not resolved" if path.value is None else \
            "no launch file with this name was read" if file is None else \
            "this file includes itself" if file["location"] in visit.path or len(visit.path) > MAX_DEPTH else None
        self.includes.append({"file": file["id"] if file else None, "path": path.shown, "arguments": given,
                              "reason": reason, "starts": self.state(visit.loops + tuple(item["loops"])), "conditions": self.described(),
                              "evidence": item["evidence"]})
        if reason is None:
            self.read(Visit(file, self.conditions, visit.loops + tuple(item["loops"]), (*visit.path, str(file["location"]))))

    def state(self, loops: tuple[str, ...], traced: bool = True) -> bool | None:
        """Tell whether the launch starts what runs now; None when the source does not decide it."""
        holds = {item.holds for item in self.conditions}
        return False if False in holds else None if None in holds or not traced or not all(map(repeats, loops)) else True

    def described(self) -> list[dict[str, object]]:
        return [{"text": item.text, "holds": item.holds} for item in dict.fromkeys(self.conditions)]

    def rule(self, item: dict[str, object]) -> Rule:
        return Rule(self.setting(item["from"]), self.setting(item["to"]), str(item["expression"]), item["evidence"])

    def parameter(self, item: dict[str, object]) -> tuple:
        if item["kind"] == "file":
            path = self.setting(item["path"])
            found = self.workspace.locate(path.value)
            return "file", found, path.shown, item["rewritten"], item["evidence"]
        value = self.setting(item["value"]) or Known(None, str(item["expression"]))
        return "value", item["name"], plain(value), item["evidence"]

    def current(self, kind: str) -> list[tuple[object, bool | None, int]]:
        """Return the content of each earlier action of a kind that can apply now, oldest first."""
        start = next((i for i in range(len(self.log), 0, -1) if self.log[i - 1].kind == "clear"), 0)
        found = [(fact.content, self.applies(fact.conditions), fact.number) for fact in self.log[start:] if fact.kind == kind]
        return [item for item in found if item[1] is not False]

    def unit(self, item: dict[str, object]) -> Unit:
        """Collect what the launch gives to a node instance."""
        own = item["own"]
        rules, parameters = [], Parameters(item["kind"] == "component")
        name, namespace = self.setting(item["name"]), self.setting(item["namespace"])
        unit = Unit(item, name, namespace, rules, parameters)
        if item["unpacked_arguments"]:
            unit.uncertain = f"the arguments in {item['unpacked_arguments']} are not known"
        self.read_words(unit, [self.value(tree) for tree in item["tokens"][0]], [self.value(tree) for tree in item["tokens"][1]])
        for key, words in zip(("arguments", "ros_arguments"), item["tokens"]):
            if item[key] and not words and not re.fullmatch(r"[\[(\])\s]*", item[key]):
                unit.uncertain = unit.uncertain or f"the arguments in {item[key]} are not known"
        if item["kind"] == "process":
            # ROS does not give a plain process the namespaces, remappings and parameters around it.
            return unit
        pushed = None
        for content, applies, number in self.current("namespace"):
            around = nested(pushed, content)
            pushed = around if applies else Known(None, hidden(number) + around.symbol)
        unit.namespace, namespace = nested(pushed, unit.namespace), nested(pushed, namespace)
        given = [(content, applies) for content, applies, _ in self.current("parameter")] + [
            (self.parameter(entry), True) for entry in own["parameters"]]
        for number, ((kind, *content), applies) in enumerate(given):
            is_own = number >= len(given) - len(own["parameters"])
            if kind == "file":
                path, text, rewritten, place = content
                if parameters.is_component and unit.name is None:
                    continue
                parameters.add_file(path, text, lambda line, path=path: self.workspace.at(path, line), place, rewritten, applies)
            else:
                key, value, place = content
                # The launch writes these for the name in the launch file, also when an argument of the node gives another name.
                exact = is_own and name is not None and namespace is not None and not parameters.is_component
                full = inside(namespace, name).value if exact else None
                parameters.add(full or "/**", key, value, place, applies)
        rules += [Rule(rule.source, rule.target, rule.expression, rule.evidence, applies) for rule, applies, _ in self.current("remapping")]
        rules += [self.rule(entry) for entry in own["remappings"]]
        return unit

    def read_words(self, unit: Unit, words: list[Known], ros_words: list[Known]) -> None:
        """Read the ROS arguments on the command line of a node."""
        place, is_ros, names = unit.instance["evidence"], False, {}
        words = [*words, *([Known("--ros-args", "--ros-args"), *ros_words] if ros_words else [])]
        for i, word in enumerate(words):
            if word.value == "--ros-args" or word.value == "--":
                is_ros = word.value == "--ros-args"
            previous = words[i - 1].value if i else None
            if not is_ros or previous in OPTION_VALUES:
                continue
            if previous == "--params-file":
                found = self.workspace.locate(word.value)
                unit.parameters.add_file(found, word.shown, lambda line, path=found: self.workspace.at(path, line), place, False, True)
            elif previous in {"-r", "--remap", "-p", "--param"}:
                source, sign, target = word.symbol.partition(":=")
                if not sign:
                    unit.uncertain = unit.uncertain or f"the ROS argument {word.shown} is not resolved"
                    continue
                is_known = word.value is not None
                pair = [Known(part if is_known or "$(" not in part and "\0" not in part else None, part) for part in (source, target)]
                if previous in {"-p", "--param"}:
                    # `node:parameter` is for the nodes with that name only.
                    unit.parameters.add("/**", None if ":" in source else pair[0].value, plain(pair[1]), place)
                elif special := re.fullmatch(r"(?:\w+:)?(__node|__name|__ns)", source):
                    names.setdefault("namespace" if special.group(1) == "__ns" else "name", pair[1])
                else:
                    unit.rules.append(Rule(*pair, word.shown, place))
        for key, value in names.items():
            setattr(unit, key, value)

    def instance(self, item: dict[str, object]) -> None:
        loops = self.visit.loops + tuple(item["loops"])
        unit, starts = self.unit(item), self.state(loops, item["traced"])
        is_plugin = bool(item["plugin"])
        package, target = self.setting(item["package"]), self.setting(item["plugin"] or item["executable"])
        nodes, note = self.workspace.implementations(package, target, is_plugin)
        number = len(self.nodes)
        for node in nodes or [None]:
            number += 1
            code = self.workspace.node_name(package.value, target.value, is_plugin, node) if node else None
            identity, record, doubt = self.identify(unit, code, target.shown if target else "this node")
            record = {"id": f"n{number}", "instance": item["id"], "implementation": node, "package": shown(package), "target": shown(target),
                      **record, "note": note, "starts": starts, "conditions": self.described(), "loops": list(loops)}
            self.nodes.append(record)
            self.starts[record["id"]] = starts, self.conditions, bool(loops)
            unit.has_own_parameters = bool(code and code.has_own_parameters)
            for index, endpoint in enumerate(self.workspace.endpoints_of(node), 1):
                self.endpoints.append({"id": f"n{number}.{index}", "node": record["id"], "source": endpoint["id"],
                                       **self.final_name(endpoint, identity, unit, doubt)})

    def identify(self, unit: Unit, code: NodeName | None, label: str) -> tuple[NodeIdentity, dict[str, object], str | None]:
        """Return the final name of a node, and how it comes about."""
        doubt, reason, origin = unit.uncertain, None, "launch file"
        if code and code.has_own_arguments:
            doubt = doubt or "the code gives this node its own ROS arguments"
        if code and code.drops_options and unit.instance["kind"] == "component":
            doubt = doubt or code.note or "the code does not pass the options of the component to the node"
        name, namespace = unit.name, unit.namespace
        if name is None:
            origin = "code"
            name = self.in_code(code.name, None, None) if code else None
            reason = code.note if code else "the launch file gives no name, and the code of the node is not known"
        if reason:
            name = Known(None, hidden(unit.instance["id"]) + f"<name of {label}>")
        if namespace is None and code and code.namespace:
            namespace = self.in_code(code.namespace, None, None)
        if name.value is not None and not re.fullmatch(r"[A-Za-z_]\w*", str(name.value)):
            name, reason = Known(None, str(name.value)), "this is not a valid node name"
        namespace = nested(None, namespace) or ROOT
        if doubt:
            name, namespace = (Known(None, hidden(unit.instance["id"]) + item.symbol) for item in (name, namespace))
        identity = NodeIdentity(name, namespace)
        full = identity.full
        if full.value is None and not doubt and not reason:
            reason = f"the source does not decide {'the name' if name.value is None else 'the namespace'}"
        return identity, {"name": full.value, "expression": full.shown, "origin": origin, "reason": doubt or reason}, doubt

    def in_code(self, tree: tuple, unit: Unit | None, identity: NodeIdentity | None, steps: list | None = None) -> Known:
        """Work out a name in the code of a node; `steps` gets the parameters that it uses."""
        if tree[0] == "join":
            return joined(*(self.in_code(part, unit, identity, steps) for part in tree[1:]))
        if tree[0] == "node name" and identity:
            return identity.name
        if tree[0] == "parameter" and unit:
            _, name, default, declared = tree
            found = unit.parameters.find(name, identity)
            if found is None:
                value = self.in_code(default, unit, identity, steps) if default else Known(None, hidden(unit.instance["id"]) + f"parameter {name}")
                found = Setting(value, "default in code" if default else "not set", declared, None if default else "no source gives this parameter a value")
            if unit.has_own_parameters:
                found = Setting(Known(None, found.value.symbol), found.origin, found.evidence, "the code gives this node its own parameter values")
            elif found.value.value is not None and not isinstance(found.value.value, str):
                found = Setting(Known(None, found.value.symbol), found.origin, found.evidence, "this value is not a text")
            steps.append({"kind": "parameter", "parameter": name, "origin": found.origin, "value": shown(found.value), "note": found.note,
                          "evidence": found.evidence})
            return found.value if found.value.value is not None else Known(
                None, hidden((unit.instance["id"], name)) + (found.value.symbol if found.note is None else f"parameter {name}"))
        return evaluate(tree, self.look_up) if tree[0] in {"text", "unknown"} else Known(None, hidden(tree[0]) + tree[0])

    def final_name(self, endpoint: dict[str, object], identity: NodeIdentity, unit: Unit, doubt: str | None) -> dict[str, object]:
        """Return the final name of an endpoint, and the steps that lead to it."""
        steps: list[dict[str, object]] = []
        written = self.in_code(endpoint["tree"], unit, identity, steps)
        name = identity.expand(written)
        kind = str(endpoint["kind"])
        final, rule = identity.remap_action(name, unit.rules) if kind == "action" else identity.remap(name, kind, unit.rules)
        if rule and (final.value is not None or name.value is not None):
            steps.append({"kind": "remapping", "expression": rule.expression, "applies": final.value is not None, "evidence": rule.evidence})
        elif kind == "action" and (unused := identity.remap(name, kind, unit.rules)[1]):
            steps.append({"kind": "remapping", "expression": unused.expression, "applies": None, "evidence": unused.evidence})
        reason = None
        if doubt:
            final, reason = Known(None, final.symbol), doubt
        elif final.value is None:
            reason = "the source does not decide whether a remapping applies" if rule and name.value is not None else \
                next((step["note"] for step in steps if step.get("note")), None) or "the source does not decide this name"
        return {"name": final.value, "expression": final.shown, "steps": steps, "reason": reason}

    def record(self) -> dict[str, object]:
        """Return the view for the page."""
        active = [{**self.workspace.source[item["source"]], **item} for item in self.endpoints if self.starts[item["node"]][0] is not False]
        nodes = {item["id"]: item["node"] for item in self.endpoints}
        connections = []
        for item in connect(active):
            ends = [self.starts[nodes[item[key]]] for key in ("source", "target")]
            # Each round of a loop can take another branch.
            if not any(loops for _, _, loops in ends) and any(first.excludes(second) for first in ends[0][1] for second in ends[1][1]):
                continue
            connections.append({**item, "conditional": any(starts is None for starts, _, _ in ends)})
        files = [str(self.file["id"]), *(item["file"] for item in self.includes if item["reason"] is None)]
        return {"id": self.file["id"], "files": list(dict.fromkeys(files)), "arguments": list(self.arguments.values()),
                "includes": self.includes, "nodes": self.nodes, "endpoints": self.endpoints, "connections": connections}


def launch_views(trees: list[Tree]) -> list[dict[str, object]]:
    """Return a view for each launch file of the selected source that has nodes, as if it is run by itself."""
    workspace = Workspace(trees)
    views = {file["id"]: LaunchView(workspace, file).record() for file in workspace.files.values() if not file.get("external")}
    top = views.keys() - {name for view in views.values() for name in view["files"][1:]}
    # Files that include each other have no first file.
    while left := sorted(views.keys() - {name for item in top for name in views[item]["files"]}):
        top.add(left[0])
    return [{**view, "is_included": name not in top} for name, view in sorted(views.items()) if view["nodes"]]
