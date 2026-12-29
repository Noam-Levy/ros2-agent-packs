"""Read node instances, includes and launch arguments from Python launch files."""

from __future__ import annotations

import ast
import re
from dataclasses import replace

from launch_source import Group, Guard, LaunchFile, Scoped, Step, setting
from launch_values import Tree
from python_source import KEYWORD_ONLY, PyFile, python_argument, unpacked_arguments
from python_values import FUNCTIONS, PyValues, from_launch


# Action name -> the argument that lists the actions or components inside it.
CONTAINERS = {"LaunchDescription": (0, "initial_entities"), "GroupAction": (0, "actions"),
              "TimerAction": (KEYWORD_ONLY, "actions"), "RosTimer": (KEYWORD_ONLY, "actions"),
              "LoadComposableNodes": (KEYWORD_ONLY, "composable_node_descriptions"),
              "ComposableNodeContainer": (KEYWORD_ONLY, "composable_node_descriptions")}
INSTANCES = {"Node": "node", "LifecycleNode": "node", "ComposableNodeContainer": "container",
             "ComposableNode": "component", "ComposableLifecycleNode": "component"}
NAMESPACES = {"PushRosNamespace", "PushROSNamespace"}
SCOPED = {*NAMESPACES, "SetRemap", "SetParameter", "SetParametersFromFile", "SetUseSimTime"}
CONFIGURATIONS = {"DeclareLaunchArgument", "SetLaunchConfiguration", "UnsetLaunchConfiguration"}
TIMERS = {"TimerAction", "RosTimer"}
PROCESSES = {"ExecuteProcess", "ExecuteLocal"}
# Launch calls that can start the actions in their arguments. Other launch calls only refer to an action.
STARTERS = re.compile(r"RegisterEventHandler|OpaqueFunction|On[A-Z]\w*")
STARTED = re.compile(r"event_handler|function|entities|on_\w+")  # their arguments that hold or return actions
# The launch_ros names before ROS 2 Foxy.
OLD_KEYWORDS = {name: f"node_{name}" for name in ("executable", "name", "namespace", "plugin")}
EXITS = (ast.Return, ast.Continue, ast.Break, ast.Raise)
KNOWN = {*CONTAINERS, *INSTANCES, *SCOPED, *PROCESSES, *CONFIGURATIONS, "IncludeLaunchDescription"}


def is_launch_file(file: PyFile) -> bool:
    return any(map(from_launch, file.imports.values()))


def can_exit(item: ast.AST, in_loop: bool = False) -> bool:
    """Return whether a statement can end the function, or the loop around the statement."""
    if isinstance(item, (*FUNCTIONS, ast.ClassDef)):
        return False
    if isinstance(item, ast.Return) or isinstance(item, (ast.Continue, ast.Break)) and not in_loop:
        return True
    in_loop = in_loop or isinstance(item, (ast.For, ast.AsyncFor, ast.While))
    return any(can_exit(child, in_loop) for child in ast.iter_child_nodes(item))


def passed(statement: ast.stmt) -> list[str]:
    """Return the conditions under which the program continues after a statement."""
    if isinstance(statement, ast.If):
        test = ast.unparse(statement.test)
        if isinstance(statement.body[-1], EXITS):
            return [f"if not ({test})", *(text for inner in statement.orelse for text in passed(inner))]
        if statement.orelse and isinstance(statement.orelse[-1], EXITS):
            return [f"if {test}", *(text for inner in statement.body for text in passed(inner))]
    if isinstance(statement, EXITS) or not can_exit(statement):
        return []
    return [f"if no earlier exit in: {ast.unparse(statement).splitlines()[0]}"]


def earlier_exits(item: ast.AST, parent: ast.AST) -> list[str]:
    """Return the conditions under which the statements before an item let the program reach it, last one first."""
    block = next((block for name in ("body", "orelse", "finalbody")
                  if isinstance(block := getattr(parent, name, None), list) and item in block), [])
    return [text for statement in block[:block.index(item)] for text in passed(statement)][::-1] if block else []


class PythonLaunch:
    def __init__(self, source: PyFile, file: LaunchFile) -> None:
        self.file, self.values = file, PyValues(source)
        self.imported = {local for local, full in source.imports.items() if from_launch(full)}
        self.tree = source.tree
        # Call -> the places that use it: (container, actions before it, expressions that lead to it, position there).
        self.uses: dict[ast.AST, list[tuple[ast.Call | None, list[tuple[ast.Call, tuple]], tuple, int]]] = {}
        self.conditions: dict[ast.AST, Guard] = {}

    def action(self, item: ast.AST) -> str | None:
        """Return the name of the launch action that an expression constructs."""
        if not isinstance(item, ast.Call):
            return None
        name = self.values.name(item)
        first = ast.unparse(item.func).split(".")[0]
        return name if name in KNOWN and (self.values.star or first in self.imported) else None

    def text(self, item: ast.expr | None) -> dict[str, object] | None:
        if item is None:
            return None
        value, default = self.values.resolve(item)
        return setting(value, default, ast.unparse(self.values.follow(item)), self.values.tree(item))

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
            if self.starts(item):
                sites += (item,)
            for child in ast.iter_child_nodes(item):
                # The target of an event handler is started somewhere else.
                if not (isinstance(child, ast.keyword) and re.match("target_|condition$", child.arg or "")):
                    yield from self.reach(child, sites, seen)

    def refers(self, item: ast.AST) -> bool:
        return self.values.is_launch_call(item) and not self.starts(item)

    def starts(self, item: ast.AST) -> bool:
        return self.values.is_launch_call(item) and bool(STARTERS.fullmatch(self.values.name(item).split(".")[-1]))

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
            elif isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute) and item.func.attr == "insert":
                target, added = item.func.value, item.args[1:]
            elif isinstance(item, ast.AugAssign):
                target, added = item.target, [item.value]
            else:
                continue
            if isinstance(target, ast.Name) and target.id == name.id and self.values.home(target) is scope:
                found.append((item, added))
        return sorted(found, key=lambda entry: (entry[0].lineno, entry[0].col_offset))

    def unknown(self, item: ast.AST | None, seen: frozenset = frozenset()):
        """Yield the parts of an action list that can hold actions which the map does not see."""
        if item is None or item in seen or isinstance(item, (ast.Constant, ast.Dict)):
            return
        seen |= {item}
        if self.values.is_launch_call(item):
            if self.starts(item):
                for part in [*item.args[:1], *(part.value for part in item.keywords if STARTED.fullmatch(part.arg or ""))]:
                    yield from self.unknown(part, seen)
            return
        if isinstance(item, ast.Name) and (found := self.values.binding(item)):
            statement, value = found
            if isinstance(statement, (ast.For, ast.comprehension)):
                value = statement.iter
            if isinstance(statement, FUNCTIONS[:2]) and statement.name == item.id:
                for inner in ast.walk(statement):
                    if isinstance(inner, ast.Return):
                        yield from self.unknown(inner.value, seen)
                return
            yield from self.unknown(value, seen) if value else [item]
            yield from self.unknown_additions(item, seen)
        elif isinstance(item, ast.Lambda):
            yield from self.unknown(item.body, seen)
        elif isinstance(item, (ast.List, ast.Tuple, ast.BinOp, ast.Starred, ast.IfExp, ast.ListComp)):
            parts = [item.body, item.orelse] if isinstance(item, ast.IfExp) else [item.elt] \
                if isinstance(item, ast.ListComp) else ast.iter_child_nodes(item)
            for part in parts:
                if isinstance(part, ast.expr):
                    yield from self.unknown(part, seen)
        elif not any(self.reach(item)):
            yield item

    def unknown_additions(self, name: ast.Name, seen: frozenset = frozenset()):
        for item, added in self.additions(name):
            for argument in added:
                yield from self.unknown(argument, seen)
                # An inserted scoped action applies to entries that come before it in the source.
                if isinstance(item, ast.Call) and item.func.attr == "insert" \
                        and any(self.action(call) in SCOPED for call, _ in self.reach(argument)):
                    yield item

    def find_uses(self) -> None:
        def use(container: ast.Call | None, found) -> None:
            before: list[tuple[ast.Call, tuple]] = []
            for index, (call, sites) in enumerate(found):
                self.uses.setdefault(call, []).append((container, list(before), sites, index))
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
                    self.file.unresolved("this group can also change later actions, which only the launch views apply",
                                         ast.unparse(item), item.lineno)
                assigned = self.values.parent[item]
                target = assigned.targets[0] if isinstance(assigned, ast.Assign) else getattr(assigned, "target", None)
                if name == "LaunchDescription" and isinstance(target, ast.Name):
                    found.extend(self.added(target, (), frozenset()))
                    unknown.extend(self.unknown_additions(target))
                use(item, found)
            elif isinstance(item, ast.Return) and isinstance(self.values.follow(item.value), ast.List):
                use(None, self.reach(item.value))
                unknown = list(self.unknown(item.value))
            for part in unknown:
                if part not in reported:
                    reported.add(part)
                    self.file.unresolved("the map does not know which actions this adds", ast.unparse(part), part.lineno)

    def contexts(self, call: ast.Call, seen: frozenset = frozenset()) -> list[tuple[list, list, list, Step]]:
        """Return (scoped actions, containers, expressions that lead here, order) for each way a call is used."""
        found = []
        uses = self.uses.get(call, [])
        # A list that a function returns is only the root when nothing else uses it.
        for container, before, sites, index in [item for item in uses if item[0]] or uses:
            start = container or call
            outer = [([], [], [], Step((start.lineno, start.col_offset)))] if container is None or container in seen \
                else self.contexts(container, seen | {call})
            for scoped, containers, path, step in outer:
                entry = scoped + before, [*containers, container] if container else containers, [*path, *sites]
                if entry not in [item[:3] for item in found]:
                    found.append((*entry, self.inside(step, container, sites, index)))
        return found or [([], [], [], Step((call.lineno, call.col_offset)))]

    def inside(self, step: Step, container: ast.Call | None, sites: tuple, index: int) -> Step:
        """Return the step of an action from the step of the action around it."""
        name = self.action(container)
        if name in TIMERS or any(self.starts(item) and self.values.name(item) != "OpaqueFunction" for item in sites):
            # The group around it has ended when the timer or event comes.
            return Step((*step.position, index), is_delayed=True)
        return Step((*step.position, index), (*step.groups, self.group(container, step)) if name == "GroupAction" else step.groups,
                    is_delayed=step.is_delayed)

    def group(self, call: ast.Call, step: Step) -> Group:
        scoped, forwarding = (True if (given := python_argument(call, KEYWORD_ONLY, name)) is None else self.values.resolve(given)[0]
                              for name in ("scoped", "forwarding"))
        return Group(step.position, scoped if isinstance(scoped, bool) else None, forwarding is not False)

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
                elif isinstance(parent, ast.ExceptHandler):
                    outer_conditions.append(f"except {ast.unparse(parent.type)}" if parent.type else "except")
                elif type(parent).__name__ == "match_case" and child in parent.body:
                    subject = ast.unparse(self.values.parent[parent].subject)
                    guard = f" if {ast.unparse(parent.guard)}" if parent.guard else ""
                    outer_conditions.append(f"match {subject}: case {ast.unparse(parent.pattern)}{guard}")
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

    def circumstances(self, call: ast.Call, containers: list, path) -> tuple[list[str], list[str], tuple[Guard, ...]]:
        conditions, loops = self.guards([*containers, *path, call])
        guards = [self.source_guard(text) for text in conditions]
        for item in filter(self.values.is_launch_call, [*containers, *path, call]):
            condition = self.values.follow(python_argument(item, KEYWORD_ONLY, "condition"))
            if condition and not (isinstance(condition, ast.Constant) and condition.value is None):
                guards.append(self.conditions.setdefault(item, self.guard(condition)))
                if (text := ast.unparse(condition)) not in conditions:
                    conditions.append(text)
        return conditions, loops, tuple(guards)

    def source_guard(self, condition: str) -> Guard:
        """Return a condition of the Python program, which the map does not work out."""
        inner = re.fullmatch(r"if not \((.*)\)", condition, re.DOTALL)
        return Guard(condition, ("unknown", inner.group(1) if inner else condition.removeprefix("if "), str(self.file.path)), bool(inner))

    def guard(self, condition: ast.expr) -> Guard:
        shown, tree = ast.unparse(condition), None
        name = self.values.name(condition) if isinstance(condition, ast.Call) else ""
        if name in {"IfCondition", "UnlessCondition"}:
            tree = self.values.tree(python_argument(condition, 0, "predicate_expression"))
        elif name in {"LaunchConfigurationEquals", "LaunchConfigurationNotEquals"}:
            variable, expected = python_argument(condition, 0, "launch_configuration_name"), python_argument(condition, 1, "expected_value")
            if variable and expected:
                tree = "equals", ("argument", self.values.tree(variable), None), self.values.tree(expected)
        return Guard(shown, tree or ("unknown", shown, str(self.file.path)), name in {"UnlessCondition", "LaunchConfigurationNotEquals"})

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
        elements = self.values.items(item)
        # ROS joins a list that holds a substitution to one text; every other list is an array.
        if not self.is_list(found) or any(isinstance(self.values.follow(element), ast.Call) for element in elements):
            return self.text(item)
        known = [None if self.is_list(element) else self.values.resolve(element)[0] for element in elements]
        return {**self.file.unknown(ast.unparse(found)), "value": None if None in known else known}

    def is_list(self, item: ast.expr | None) -> bool:
        found = self.values.follow(item)
        return isinstance(found, (ast.List, ast.Tuple)) or isinstance(found, ast.BinOp) and self.is_list(found.left)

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
            conditions, *_ = self.circumstances(call, [], sites)
            entry = self.scoped_entry(call, conditions)
            (found.namespaces if name in NAMESPACES else found.remappings if name == "SetRemap" else found.parameters).append(entry)
        return found

    def scoped_entry(self, call: ast.Call, conditions: list[str]) -> dict[str, object]:
        """Return the namespace, remapping or parameter that an action sets for later nodes."""
        name = self.action(call)
        if name in NAMESPACES:
            namespace = self.keyword(call, "namespace", 0) or self.file.unknown(ast.unparse(call))
            return {**namespace, "conditions": conditions, "evidence": self.file.at(call.lineno)}
        if name == "SetRemap":
            source, target = self.keyword(call, "src", 0), self.keyword(call, "dst", 1)
            return self.file.remapping(source, target, ast.unparse(call), call.lineno, conditions)
        if name == "SetParametersFromFile":
            path = self.keyword(call, "filename", 0) or self.file.unknown(ast.unparse(call))
            return self.file.parameter_file(path, False, call.lineno, conditions)
        item = python_argument(call, 0 if name == "SetUseSimTime" else 1, "value")
        key = "use_sim_time" if name == "SetUseSimTime" else (self.keyword(call, "name", 0) or {}).get("value")
        return self.file.parameter(key, self.parameter_value(item) if key and item else None, ast.unparse(call), call.lineno, conditions)

    def add_effects(self, call: ast.Call) -> None:
        """Record what an action changes for later actions, once for each place that uses it."""
        name = self.action(call)
        if call not in self.uses:
            return
        for _, containers, path, step in self.contexts(call):
            conditions, _, guards = self.circumstances(call, containers, path)
            step = replace(step, guards=guards)
            if name == "GroupAction":
                step = replace(step, position=(*step.position, -1), groups=(*step.groups, self.group(call, step)))
                given = python_argument(call, KEYWORD_ONLY, "launch_configurations")
                for key, value in zip(given.keys, given.values) if isinstance(given, ast.Dict) else ():
                    self.file.effect("set", step, {"name": self.values.tree(key), "value": self.values.tree(value)})
            elif name in SCOPED:
                kind = "namespace" if name in NAMESPACES else "remapping" if name == "SetRemap" else "parameter"
                self.file.effect(kind, step, self.scoped_entry(call, conditions))
            else:
                value = python_argument(call, 1, "default_value" if name == "DeclareLaunchArgument" else "value")
                self.file.effect({"D": "argument", "S": "set", "U": "unset"}[name[0]], step, {
                    "name": self.values.tree(python_argument(call, 0, "name")), "value": self.values.tree(value) if value else None,
                    "evidence": self.file.at(call.lineno)})

    def include(self, call: ast.Call, scoped: Scoped, conditions, loops, step: Step) -> None:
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
                      "tree": self.values.tree(key) if key else None, "evidence": self.file.at(item.lineno)} for key, value, item in pairs]
        self.file.include(self.text(source) or self.file.unknown(ast.unparse(call)), arguments, conditions, loops,
                          scoped, call.lineno, step)

    def process(self, call: ast.Call) -> tuple[ast.expr | None, ast.expr | None, list[ast.expr]]:
        """Return the package, the executable and its arguments, for a process that starts a package executable."""
        command = self.values.items(python_argument(call, KEYWORD_ONLY, "cmd"))
        program = self.values.follow(command[0]) if command else None
        if isinstance(program, ast.Call) and self.values.name(program) == "ExecutableInPackage":
            return python_argument(program, 1, "package"), python_argument(program, 0, "executable"), command[1:]
        if len(command) > 3 and [self.values.resolve(item)[0] for item in command[:2]] == ["ros2", "run"] \
                and not str(self.values.resolve(command[2])[0]).startswith("-"):
            return command[2], command[3], command[4:]
        return None, None, []

    def tokens(self, call: ast.Call, name: str) -> list[Tree]:
        """Return each word that an argument adds to the command line of a node."""
        return [self.values.tree(item) for item in self.values.items(python_argument(call, KEYWORD_ONLY, name))]

    def read(self) -> None:
        self.find_uses()
        calls = sorted((item for item in ast.walk(self.tree) if self.action(item)),
                       key=lambda item: (item.lineno, item.col_offset))
        for call in calls:
            name = self.action(call)
            if name in SCOPED | CONFIGURATIONS | {"GroupAction"}:
                self.add_effects(call)
            if name == "DeclareLaunchArgument":
                self.file.argument(self.keyword(call, "name", 0) or self.file.unknown(ast.unparse(call)),
                                   self.keyword(call, "default_value", 1), call.lineno)
                continue
            package, executable = self.keyword(call, "package"), self.keyword(call, "executable")
            tokens = self.tokens(call, "arguments"), self.tokens(call, "ros_arguments")
            if name in PROCESSES:
                *program, given = self.process(call)
                package, executable = map(self.text, program)
                tokens = list(map(self.values.tree, given)), []
                if not executable:
                    self.file.unresolved("the map cannot tell if this process is a node", ast.unparse(call), call.lineno)
                    continue
            elif name not in INSTANCES and name != "IncludeLaunchDescription":
                continue
            for before, containers, path, step in self.contexts(call):
                scoped = self.scoped(before)
                conditions, loops, guards = self.circumstances(call, containers, path)
                step = replace(step, guards=guards)
                if name == "IncludeLaunchDescription":
                    self.include(call, scoped, conditions, loops, step)
                    continue
                arguments, ros_arguments = (
                    ast.unparse(self.values.follow(found)) if (found := python_argument(call, KEYWORD_ONLY, key)) else None
                    for key in ("arguments", "ros_arguments"))
                self.file.instance(
                    INSTANCES.get(name, "process"), call.lineno, scoped, step, package=package,
                    executable=executable, plugin=self.keyword(call, "plugin"),
                    name=self.keyword(call, "name"), namespace=self.keyword(call, "namespace"),
                    remappings=self.remappings(python_argument(call, KEYWORD_ONLY, "remappings")),
                    parameters=self.parameters(python_argument(call, KEYWORD_ONLY, "parameters")),
                    conditions=conditions, loops=loops, container=self.container(containers),
                    arguments=arguments, ros_arguments=ros_arguments,
                    unpacked_arguments=unpacked_arguments(call), traced=call in self.uses, tokens=tokens)

    def container(self, containers: list[ast.Call]) -> dict[str, object] | None:
        """Return the name of the component container that loads a component."""
        owner = containers[-1] if containers else None
        if owner is None or self.action(owner) not in {"LoadComposableNodes", "ComposableNodeContainer"}:
            return None
        if self.action(owner) == "ComposableNodeContainer":
            return self.keyword(owner, "name")
        target = self.values.follow(python_argument(owner, KEYWORD_ONLY, "target_container"))
        return self.keyword(target, "name") if self.action(target) in INSTANCES else self.text(target)
