"""Read node instances, includes and launch arguments from Python launch files."""

from __future__ import annotations

import ast
import re

from launch_source import LaunchFile, Scoped, setting
from python_source import KEYWORD_ONLY, PyFile, python_argument, unpacked_arguments
from python_values import FUNCTIONS, PyValues


# Action name -> the argument that lists the actions or components inside it.
CONTAINERS = {"LaunchDescription": (0, "initial_entities"), "GroupAction": (0, "actions"),
              "TimerAction": (KEYWORD_ONLY, "actions"), "RosTimer": (KEYWORD_ONLY, "actions"), "LoadComposableNodes": (KEYWORD_ONLY, "composable_node_descriptions"),
              "ComposableNodeContainer": (KEYWORD_ONLY, "composable_node_descriptions")}
INSTANCES = {"Node": "node", "LifecycleNode": "node", "ComposableNodeContainer": "container",
             "ComposableNode": "component", "ComposableLifecycleNode": "component"}
NAMESPACES = {"PushRosNamespace", "PushROSNamespace"}
SCOPED = {*NAMESPACES, "SetRemap", "SetParameter", "SetParametersFromFile", "SetUseSimTime"}
PROCESSES = {"ExecuteProcess", "ExecuteLocal"}
# Launch calls that can start the actions in their arguments. Other launch calls only refer to an action.
STARTERS = re.compile(r"RegisterEventHandler|OpaqueFunction|On[A-Z]\w*")
# The launch_ros names before ROS 2 Foxy.
OLD_KEYWORDS = {name: f"node_{name}" for name in ("executable", "name", "namespace", "plugin")}
EXITS = (ast.Return, ast.Continue, ast.Break, ast.Raise)
KNOWN = {*CONTAINERS, *INSTANCES, *SCOPED, *PROCESSES, "IncludeLaunchDescription"}


def is_launch_file(file: PyFile) -> bool:
    return any(map(from_launch, file.imports.values()))


def from_launch(name: str) -> bool:
    return name.split(".")[0] in {"launch", "launch_ros"}


def earlier_exits(item: ast.AST, parent: ast.AST) -> list[str]:
    """Return the conditions under which the statements before an item let the program reach it, last one first."""
    block = next((block for name in ("body", "orelse", "finalbody")
                  if isinstance(block := getattr(parent, name, None), list) and item in block), [])
    found = []
    for statement in block[:block.index(item)] if block else ():
        if isinstance(statement, ast.If):
            test = ast.unparse(statement.test)
            if isinstance(statement.body[-1], EXITS):
                found.append(f"if not ({test})")
            elif statement.orelse and isinstance(statement.orelse[-1], EXITS):
                found.append(f"if {test}")
            elif any(isinstance(inner, ast.Return) for inner in ast.walk(statement)):
                found.append(f"if no earlier return under if {test}")
    return found[::-1]


class PythonLaunch:
    def __init__(self, source: PyFile, file: LaunchFile) -> None:
        self.file, self.values = file, PyValues(source)
        modules = [item.module or "" for item in ast.walk(source.tree)
                   if isinstance(item, ast.ImportFrom) and any(alias.name == "*" for alias in item.names)]
        self.star = any(map(from_launch, modules))
        self.imported = {local for local, full in source.imports.items() if from_launch(full)}
        self.tree = source.tree
        # Call -> the places that use it: (container, actions before it, expressions that lead to it).
        self.uses: dict[ast.AST, list[tuple[ast.Call | None, list[tuple[ast.Call, tuple]], tuple]]] = {}

    def action(self, item: ast.AST) -> str | None:
        """Return the name of the launch action that an expression constructs."""
        if not isinstance(item, ast.Call):
            return None
        name = self.values.name(item)
        first = ast.unparse(item.func).split(".")[0]
        return name if name in KNOWN | {"DeclareLaunchArgument"} and (self.star or first in self.imported) else None

    def text(self, item: ast.expr | None) -> dict[str, object] | None:
        if item is None:
            return None
        value, default = self.values.resolve(item)
        return setting(value, default, ast.unparse(self.values.follow(item)))

    def keyword(self, call: ast.Call, name: str, index: int = KEYWORD_ONLY) -> dict[str, object] | None:
        found = python_argument(call, index, name)
        if found is None and self.action(call) in INSTANCES and name in OLD_KEYWORDS:
            found = python_argument(call, index, OLD_KEYWORDS[name])
        return self.text(found)

    def reach(self, item: ast.AST | None, sites: tuple = (), seen: frozenset = frozenset()):
        """Yield (call, expressions that lead to it) for each launch action an expression can hold, in order."""
        if item is None or item in seen:
            return
        seen |= {item}
        if self.action(item):
            yield item, sites
        elif isinstance(item, ast.Name):
            sites += (item,)
            statement, value = self.values.binding(item) or (None, None)
            if isinstance(statement, (ast.For, ast.comprehension)):
                yield from self.reach(statement.iter, sites, seen)
            elif isinstance(statement, FUNCTIONS[:2]) and statement.name == item.id:
                for inner in ast.walk(statement):
                    if isinstance(inner, ast.Return):
                        yield from self.reach(inner.value, sites, seen)
            else:
                yield from self.reach(value, sites, seen)
                yield from self.added(item, sites, seen)
        elif not isinstance(item, (ast.Lambda, ast.Attribute)) and not self.refers(item):
            for child in ast.iter_child_nodes(item):
                # The target of an event handler is started somewhere else.
                if not (isinstance(child, ast.keyword) and re.match("target_|condition$", child.arg or "")):
                    yield from self.reach(child, sites, seen)

    def is_launch_call(self, item: ast.AST) -> bool:
        if not isinstance(item, ast.Call):
            return False
        if self.values.file.full_name(item.func).startswith("launch"):
            return True
        # With a star import, a class that this file does not define can only come from launch.
        name = item.func
        return self.star and isinstance(name, ast.Name) and name.id[0].isupper() \
            and name.id not in self.values.file.imports and self.values.binding(name) is None

    def refers(self, item: ast.AST) -> bool:
        return self.is_launch_call(item) and not STARTERS.fullmatch(self.values.name(item).split(".")[-1])

    def added(self, name: ast.Name, sites: tuple, seen: frozenset):
        """Yield the actions that later statements add to the list or launch description in a variable."""
        for item, arguments in self.additions(name):
            for argument in arguments:
                yield from self.reach(argument, (*sites, item), seen)

    def additions(self, name: ast.Name) -> list[tuple[ast.AST, list[ast.expr]]]:
        """Return the statements that add to a variable, in source order, with what they add."""
        scope, found = self.values.home(name), []
        for item in ast.walk(scope):
            if isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute) \
                    and item.func.attr in {"append", "extend", "add_action", "add_entity"}:
                target, added = item.func.value, item.args
            elif isinstance(item, ast.AugAssign):
                target, added = item.target, [item.value]
            else:
                continue
            if isinstance(target, ast.Name) and target.id == name.id and self.values.home(target) is scope:
                found.append((item, added))
        return sorted(found, key=lambda entry: (entry[0].lineno, entry[0].col_offset))

    def unknown(self, item: ast.AST | None, seen: frozenset = frozenset()):
        """Yield the parts of an action list that can hold actions which the map does not see."""
        if item is None or item in seen or isinstance(item, (ast.Constant, ast.Dict)) or self.is_launch_call(item):
            return
        seen |= {item}
        if isinstance(item, ast.Name) and (found := self.values.binding(item)):
            statement, value = found
            if isinstance(statement, (ast.For, ast.comprehension)):
                value = statement.iter
            yield from self.unknown(value, seen) if value else [item]
            for _, added in self.additions(item):
                for argument in added:
                    yield from self.unknown(argument, seen)
        elif isinstance(item, (ast.List, ast.Tuple, ast.BinOp, ast.Starred, ast.IfExp, ast.ListComp)):
            parts = [item.body, item.orelse] if isinstance(item, ast.IfExp) else [item.elt] \
                if isinstance(item, ast.ListComp) else ast.iter_child_nodes(item)
            for part in parts:
                if isinstance(part, ast.expr):
                    yield from self.unknown(part, seen)
        elif not any(self.reach(item)):
            yield item

    def find_uses(self) -> None:
        def use(container: ast.Call | None, found) -> None:
            before: list[tuple[ast.Call, tuple]] = []
            for call, sites in found:
                self.uses.setdefault(call, []).append((container, list(before), sites))
                if self.action(call) in SCOPED:
                    before.append((call, sites))

        reported = set()
        for item in ast.walk(self.tree):
            name, unknown = self.action(item), []
            if name in CONTAINERS:
                content = python_argument(item, *CONTAINERS[name])
                found, unknown = list(self.reach(content)), list(self.unknown(content))
                scoped = python_argument(item, KEYWORD_ONLY, "scoped")
                if name == "GroupAction" and scoped and self.values.resolve(scoped)[0] is not True:
                    self.file.unresolved("this group can also change later actions, which the map does not follow",
                                         ast.unparse(item), item.lineno)
                assigned = self.values.parent[item]
                if name == "LaunchDescription" and isinstance(assigned, ast.Assign) and isinstance(assigned.targets[0], ast.Name):
                    found.extend(self.added(assigned.targets[0], (), frozenset()))
                    unknown += [part for _, added in self.additions(assigned.targets[0])
                                for argument in added for part in self.unknown(argument)]
                use(item, found)
            elif isinstance(item, ast.Return) and isinstance(self.values.follow(item.value), ast.List):
                use(None, self.reach(item.value))
                unknown = list(self.unknown(item.value))
            for part in unknown:
                if part not in reported:
                    reported.add(part)
                    self.file.unresolved("the map does not know which actions this adds", ast.unparse(part), part.lineno)

    def contexts(self, call: ast.Call, seen: frozenset = frozenset()) -> list[tuple[list, list, list]]:
        """Return (scoped actions, containers, expressions that lead here) for each way a call is used."""
        found = []
        uses = self.uses.get(call, [])
        # A list that a function returns is only the root when nothing else uses it.
        for container, before, sites in [item for item in uses if item[0]] or uses:
            outer = [([], [], [])] if container is None or container in seen else self.contexts(container, seen | {call})
            for scoped, containers, path in outer:
                entry = (scoped + before, [*containers, container] if container else containers, [*path, *sites])
                if entry not in found:
                    found.append(entry)
        return found or [([], [], [])]

    def guards(self, items: list[ast.AST]) -> tuple[list[str], list[str]]:
        """Return the conditions and loops of the source around each item."""
        conditions, loops = [], []
        for item in items:
            outer_conditions, outer_loops = [], []
            bound = self.values.binding(item) if isinstance(item, ast.Name) else None
            child, parent = item, self.values.parent[item]
            while not isinstance(child, (*FUNCTIONS, ast.Module)):
                outer_conditions.extend(earlier_exits(child, parent))
                if isinstance(parent, (ast.If, ast.IfExp)) and child is not parent.test:
                    inside = child is parent.body if isinstance(parent, ast.IfExp) else child in parent.body
                    test = ast.unparse(parent.test)
                    outer_conditions.append(f"if {test}" if inside else f"if not ({test})")
                elif isinstance(parent, ast.While):
                    outer_loops.append(f"while {ast.unparse(parent.test)}")
                elif isinstance(parent, ast.For) and not (bound and bound[0] is parent):
                    outer_loops.append(f"for {ast.unparse(parent.target)} in {ast.unparse(parent.iter)}")
                elif isinstance(parent, (ast.ListComp, ast.GeneratorExp, ast.SetComp)):
                    for part in parent.generators:
                        outer_loops.append(f"for {ast.unparse(part.target)} in {ast.unparse(part.iter)}")
                        outer_conditions.extend(f"if {ast.unparse(test)}" for test in part.ifs)
                child, parent = parent, self.values.parent.get(parent)
                if parent is None:
                    break
            conditions += [text for text in reversed(outer_conditions) if text not in conditions]
            loops += [text for text in reversed(outer_loops) if text not in loops]
        return conditions, loops

    def circumstances(self, call: ast.Call, containers: list, path) -> tuple[list[str], list[str]]:
        conditions, loops = self.guards([*containers, *path, call])
        for item in [*containers, call]:
            condition = python_argument(item, KEYWORD_ONLY, "condition")
            if condition and (text := ast.unparse(self.values.follow(condition))) not in conditions:
                conditions.append(text)
        return conditions, loops

    def remappings(self, item: ast.expr | None) -> list[dict[str, object]]:
        found = []
        for element in self.values.items(item):
            pair = self.values.follow(element)
            source = target = None
            if isinstance(pair, ast.Tuple) and len(pair.elts) == 2:
                source, target = map(self.text, pair.elts)
            found.append(self.file.remapping(source, target, ast.unparse(pair), element.lineno))
        return found

    def parameter_value(self, item: ast.expr) -> dict[str, object]:
        found = self.values.follow(item)
        if isinstance(found, (ast.List, ast.Tuple)) and found.elts and all(isinstance(e, ast.Constant) for e in found.elts):
            return setting([e.value for e in found.elts], None, ast.unparse(found))
        return self.text(item)

    def parameters(self, item: ast.expr | None) -> list[dict[str, object]]:
        found = []
        for element in self.values.items(item):
            entry = self.values.follow(element)
            if isinstance(entry, ast.Dict):
                found.extend(self.parameter_dict(entry, ""))
                continue
            rewritten, path = False, entry
            while isinstance(path, ast.Call):
                # Project helpers that rewrite a parameter file name their input `source_file`.
                is_plain = self.values.name(path) == "ParameterFile"
                inner = python_argument(path, 0, "param_file") if is_plain \
                    else python_argument(path, KEYWORD_ONLY, "source_file")
                if inner is None:
                    break
                rewritten, path = rewritten or not is_plain, self.values.follow(inner)
            text = self.text(path)
            if text and (isinstance(text["value"], str) or isinstance(text["default"], str) or path is not entry
                         or isinstance(path, ast.Call) and self.values.name(path) == "LaunchConfiguration"):
                found.append(self.file.parameter_file(text, rewritten, element.lineno))
            else:
                found.append(self.file.parameter(None, None, ast.unparse(entry), element.lineno))
        return found

    def parameter_dict(self, item: ast.Dict, prefix: str) -> list[dict[str, object]]:
        found = []
        for key, value in zip(item.keys, item.values):
            name = self.values.resolve(key)[0] if key else None
            nested = self.values.follow(value)
            if not isinstance(name, str):
                text = f"{ast.unparse(key) if key else '**'}: {ast.unparse(value)}"
                found.append(self.file.parameter(None, None, text, value.lineno))
            elif isinstance(nested, ast.Dict):
                found.extend(self.parameter_dict(nested, f"{prefix}{name}."))
            else:
                known = self.parameter_value(value)
                found.append(self.file.parameter(prefix + name, known, str(known["expression"]), value.lineno))
        return found

    def scoped(self, calls: list[tuple[ast.Call, tuple]]) -> Scoped:
        """Collect what the actions before a node in its group apply to that node."""
        found = Scoped()
        for call, sites in calls:
            name = self.action(call)
            conditions, _ = self.circumstances(call, [], sites)
            if name in NAMESPACES:
                namespace = self.keyword(call, "namespace", 0) or setting(None, None, ast.unparse(call))
                found.namespaces.append({**namespace, "conditions": conditions, "evidence": self.file.at(call.lineno)})
            elif name == "SetRemap":
                source, target = self.keyword(call, "src", 0), self.keyword(call, "dst", 1)
                found.remappings.append(self.file.remapping(source, target, ast.unparse(call), call.lineno, conditions))
            elif name == "SetParametersFromFile":
                path = self.keyword(call, "filename", 0) or setting(None, None, ast.unparse(call))
                found.parameters.append(self.file.parameter_file(path, False, call.lineno, conditions))
            else:
                item = python_argument(call, 0 if name == "SetUseSimTime" else 1, "value")
                key = "use_sim_time" if name == "SetUseSimTime" else (self.keyword(call, "name", 0) or {}).get("value")
                found.parameters.append(self.file.parameter(
                    key, self.parameter_value(item) if key and item else None, ast.unparse(call), call.lineno, conditions))
        return found

    def include(self, call: ast.Call, scoped: Scoped, conditions, loops) -> None:
        source = self.values.follow(python_argument(call, 0, "launch_description_source"))
        if isinstance(source, ast.Call) and self.values.name(source).endswith("LaunchDescriptionSource") and source.args:
            source = source.args[0]
        given = self.values.follow(python_argument(call, KEYWORD_ONLY, "launch_arguments"))
        if isinstance(given, ast.Call) and isinstance(given.func, ast.Attribute) and given.func.attr == "items":
            given = self.values.follow(given.func.value)
        if isinstance(given, ast.Dict):
            pairs = [(key, value, value) for key, value in zip(given.keys, given.values)]
        else:
            pairs = [(*pair.elts, pair) if isinstance(pair, ast.Tuple) and len(pair.elts) == 2 else (None, pair, pair)
                     for pair in map(self.values.follow, self.values.items(given))]
        arguments = [{"name": self.values.resolve(key)[0] if key else None, "value": self.text(value),
                      "evidence": self.file.at(item.lineno)} for key, value, item in pairs]
        self.file.include(self.text(source) or setting(None, None, ast.unparse(call)), arguments, conditions, loops,
                          scoped, call.lineno)

    def process(self, call: ast.Call) -> tuple[ast.expr | None, ast.expr | None]:
        """Return the package and executable of a process that starts a package executable."""
        command = self.values.items(python_argument(call, KEYWORD_ONLY, "cmd"))
        program = self.values.follow(command[0]) if command else None
        if isinstance(program, ast.Call) and self.values.name(program) == "ExecutableInPackage":
            return python_argument(program, 1, "package"), python_argument(program, 0, "executable")
        if len(command) > 3 and [self.values.resolve(item)[0] for item in command[:2]] == ["ros2", "run"]:
            return command[2], command[3]
        return None, None

    def read(self) -> None:
        self.find_uses()
        calls = sorted((item for item in ast.walk(self.tree) if self.action(item)),
                       key=lambda item: (item.lineno, item.col_offset))
        for call in calls:
            name = self.action(call)
            if name == "DeclareLaunchArgument":
                self.file.argument(self.keyword(call, "name", 0) or setting(None, None, ast.unparse(call)),
                                   self.keyword(call, "default_value", 1), call.lineno)
                continue
            package, executable = self.keyword(call, "package"), self.keyword(call, "executable")
            if name in PROCESSES:
                package, executable = map(self.text, self.process(call))
                if not executable:
                    self.file.unresolved("the map cannot tell if this process is a node", ast.unparse(call), call.lineno)
                    continue
            elif name not in INSTANCES and name != "IncludeLaunchDescription":
                continue
            for before, containers, path in self.contexts(call):
                scoped = self.scoped(before)
                conditions, loops = self.circumstances(call, containers, path)
                if name == "IncludeLaunchDescription":
                    self.include(call, scoped, conditions, loops)
                    continue
                arguments, ros_arguments = (
                    ast.unparse(self.values.follow(found)) if (found := python_argument(call, KEYWORD_ONLY, key)) else None
                    for key in ("arguments", "ros_arguments"))
                self.file.instance(
                    INSTANCES.get(name, "process"), call.lineno, scoped, package=package,
                    executable=executable, plugin=self.keyword(call, "plugin"),
                    name=self.keyword(call, "name"), namespace=self.keyword(call, "namespace"),
                    remappings=self.remappings(python_argument(call, KEYWORD_ONLY, "remappings")),
                    parameters=self.parameters(python_argument(call, KEYWORD_ONLY, "parameters")),
                    conditions=conditions, loops=loops, container=self.container(containers),
                    arguments=arguments, ros_arguments=ros_arguments,
                    unpacked_arguments=unpacked_arguments(call), traced=call in self.uses)

    def container(self, containers: list[ast.Call]) -> dict[str, object] | None:
        """Return the name of the component container that loads a component."""
        owner = containers[-1] if containers else None
        if owner is None or self.action(owner) not in {"LoadComposableNodes", "ComposableNodeContainer"}:
            return None
        if self.action(owner) == "ComposableNodeContainer":
            return self.keyword(owner, "name")
        target = self.values.follow(python_argument(owner, KEYWORD_ONLY, "target_container"))
        return self.keyword(target, "name") if self.action(target) in INSTANCES else self.text(target)
