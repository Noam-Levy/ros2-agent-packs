"""Read QoS settings from Python expressions, variables, constants, attributes and helper parameters."""

from __future__ import annotations

import ast
import re
from dataclasses import replace

from python_source import PyCall, own_statements
from qos import DURATIONS, PROFILES, SETTINGS, SYSTEM_DEFAULT, Setting, State, join, policy, profile, seconds, unknown
from ros_source import Expression


def contains(item: ast.AST, target: ast.AST | None) -> bool:
    return target is not None and any(child is target for child in ast.walk(item))


def stores(item: ast.AST, name: str) -> bool:
    return any(isinstance(child, ast.Name) and child.id == name and isinstance(child.ctx, ast.Store) for child in ast.walk(item))


def writes(place: ast.AST, target: str) -> bool:
    """Tell whether code in `place` sets an attribute of `target`."""
    return any(isinstance(item, ast.Attribute) and isinstance(item.ctx, ast.Store) and ast.unparse(item.value) == target
               for item in ast.walk(place))


def assigned(statement: ast.stmt) -> list[ast.expr]:
    if isinstance(statement, ast.Assign):
        return statement.targets
    return [statement.target] if isinstance(statement, ast.AnnAssign) and statement.value else []


# Calls that do not change an argument. Other calls count as a change unless the file shows the function.
READERS = re.compile(r"create_\w+|Subscriber|ActionServer|ActionClient|QoSProfile|Duration|print|str|repr|int|float|len|min|max|bool"
                     r"|isinstance|format|debug|info|warn|warning|error|fatal|append|partial|copy|deepcopy|declare_parameter")


def can_change(scope: ast.AST, name: str, tree: ast.Module) -> bool:
    """Tell whether code in `scope` lets other code change the object that `name` refers to."""
    def same(item: ast.AST) -> bool:
        return isinstance(item, (ast.Name, ast.Attribute)) and ast.unparse(item) == name

    for item in ast.walk(scope):
        if isinstance(item, (ast.Assign, ast.AnnAssign)) and item.value and same(item.value) \
                and any(writes(tree, ast.unparse(target)) for target in assigned(item)):
            return True
        if isinstance(item, ast.Assign) and any(map(same, item.targets)) \
                and any(writes(tree, ast.unparse(target)) for target in item.targets if not same(target)):
            return True
        if isinstance(item, ast.NamedExpr) and same(item.value) or isinstance(item, (ast.List, ast.Tuple, ast.Set)) \
                and any(map(same, item.elts)) or isinstance(item, ast.Dict) and any(map(same, item.values)):
            return True
        if not isinstance(item, ast.Call):
            continue
        called = item.func.attr if isinstance(item.func, ast.Attribute) else getattr(item.func, "id", "")
        positions = [i for i, arg in enumerate(item.args) if same(arg)]
        keywords = [arg.arg for arg in item.keywords if same(arg.value)]
        if not positions and not keywords or READERS.fullmatch(called):
            continue
        functions = [each for each in ast.walk(tree) if isinstance(each, (ast.FunctionDef, ast.AsyncFunctionDef)) and each.name == called]
        for function in functions:
            parameters = [arg.arg for arg in [*function.args.posonlyargs, *function.args.args]]
            if parameters[:1] == ["self"]:
                parameters = parameters[1:]
            names = [*keywords, *(parameters[i] for i in positions if i < len(parameters))]
            # A parameter that goes on to another call is not followed.
            if any(writes(function, each) or any(
                    isinstance(call, ast.Call) and any(isinstance(arg, ast.Name) and arg.id == each for arg in
                                                       [*call.args, *(word.value for word in call.keywords)])
                    and not READERS.fullmatch(call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", ""))
                    for call in ast.walk(function)) for each in names):
                return True
        if not functions:
            return True
    return False


def python_qos(expression: Expression, kind: str = "qos", level: int = 0) -> State:
    """Return the settings of an expression. `kind` is `qos`, or one setting that the expression gives."""
    item, file, use = expression.text, expression.file, expression.position
    if isinstance(item, str):
        return profile("default", "default", "rmw_qos_profile_default", file, use.call.lineno)
    text, line = ast.unparse(item), item.lineno
    nothing = unknown(kind, text, file, line)
    if level > 12:
        return nothing
    defaults = profile("default", "default", "rmw_qos_profile_default", file, line)
    full = file.full_name(item)
    if kind in {"qos", "depth"} and isinstance(item, ast.Constant) and type(item.value) is int:
        depth = {"depth": Setting(item.value or SYSTEM_DEFAULT, "explicit", text, file, line)}
        return depth if kind == "depth" else {**defaults, **depth}
    if kind in DURATIONS and isinstance(item, ast.Call) and file.full_name(item.func) == "rclpy.duration.Duration":
        parts = {part.arg: part.value.value for part in item.keywords
                 if isinstance(part.value, ast.Constant) and type(part.value.value) in {int, float}}
        if len(parts) == len(item.keywords) and not item.args:
            value = seconds(parts.get("seconds", 0) + parts.get("nanoseconds", 0) * 1e-9)
            return {kind: Setting(value, "explicit", text, file, line)}
    if kind not in {"qos", "depth"} | DURATIONS and (value := policy(kind, full)):
        return {kind: Setting(value, "explicit", text, file, line)}
    if kind == "qos":
        named = re.fullmatch(r"rclpy\.qos\.(?:qos_profile_(\w+)|QoSPresetProfiles\.(\w+)\.value)", full)
        name = named and (named.group(1) or named.group(2).lower())
        if name in PROFILES:
            return profile(name, "profile", text, file, line)
        if isinstance(item, ast.Call) and file.full_name(item.func) == "rclpy.qos.QoSProfile":
            given = {part.arg: part.value for part in item.keywords}
            if item.args or not given.keys() <= set(SETTINGS) or not given.keys() & {"history", "depth"}:
                return nothing
            state = defaults
            for key, value in given.items():
                state.update(python_qos(replace(expression, text=value), key, level + 1))
            return state
    if isinstance(item, ast.Name):
        return read_name(expression, item.id, kind, level) or nothing
    if isinstance(item, ast.Attribute) and isinstance(item.value, ast.Name) and item.value.id == "self" and use.cls:
        return read_attribute(expression, item.attr, kind, level) or nothing
    return nothing


def read_name(expression: Expression, name: str, kind: str, level: int) -> State | None:
    use, tree = expression.position, expression.file.tree
    function = use.function
    for item in ast.walk(tree):
        # A lambda, a comprehension or an outer function can give the name another meaning.
        if item is not function and isinstance(item, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
                                                      ast.FunctionDef, ast.AsyncFunctionDef)) and contains(item, use.call) \
                and not (function and contains(function, item) and isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))):
            bound = own_statements(item) if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) else ast.walk(item)
            if any(isinstance(each, ast.Name) and each.id == name and isinstance(each.ctx, ast.Store) or
                   isinstance(each, ast.arg) and each.arg == name for each in bound):
                return None
    if function and any(isinstance(item, ast.arg) and item.arg == name for item in ast.walk(function.args)):
        value = (expression.bindings or {}).get(name)
        given = python_qos(value, kind, level + 1) if value else unknown(kind, name, expression.file, use.call.lineno)
        return follow(function.body, use.call, given, expression, name, kind, level)[0]
    if function and any(isinstance(item, ast.Name) and item.id == name and isinstance(item.ctx, ast.Store)
                        for item in own_statements(function)):
        body, stop = function.body, use.call
    else:
        body, stop = tree.body, None if function else use.call
        functions = [item for item in ast.walk(tree) if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))]
        if name in expression.file.imports or any(
                isinstance(item, ast.Attribute) and isinstance(item.ctx, ast.Store) and ast.unparse(item.value) == name
                for each in functions for item in ast.walk(each)) or any(can_change(each, name, tree) for each in functions):
            return None
        expression = replace(expression, position=replace(use, cls=None, function=None), bindings=None)
        if any(isinstance(item, ast.Global) and name in item.names for item in ast.walk(tree)):
            return None
    return follow(body, stop, None, expression, name, kind, level)[0]


def read_attribute(expression: Expression, name: str, kind: str, level: int) -> State | None:
    """Read `self.name` when its class gives it one value and does not change it later."""
    use = expression.position
    for cls in ast.walk(expression.file.tree):
        if not isinstance(cls, ast.ClassDef) or cls.name != use.cls:
            continue
        if can_change(cls, f"self.{name}", expression.file.tree):
            return None
        targets = [item for item in ast.walk(cls) if isinstance(item, ast.Attribute) and isinstance(item.ctx, ast.Store)
                   and re.match(rf"self\.{name}\b", ast.unparse(item))]
        targets += [item for statement in cls.body for item in assigned(statement)
                    if isinstance(item, ast.Name) and item.id == name]
        for function in [None, *(item for item in ast.walk(cls) if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)))]:
            for statement in own_statements(function or cls):
                if len(targets) == 1 and any(item is targets[0] for item in assigned(statement)):
                    place = PyCall(use.file, statement.value, use.cls, function, use.variables)
                    bindings = expression.bindings if function is use.function else None
                    return python_qos(Expression(statement.value, use.file, place, bindings), kind, level + 1)
    return None


def follow(body: list[ast.stmt], stop: ast.AST | None, state: State | None, expression: Expression, name: str, kind: str,
           level: int) -> tuple[State | None, bool]:
    """Run the statements for one variable. Return its state and whether `stop` was reached."""
    use = expression.position
    # A call cannot change a number.
    number = state is None and all(isinstance(item.value, ast.Constant) for statement in body for item in ast.walk(statement)
                                   if isinstance(item, ast.Assign) and any(stores(target, name) for target in item.targets))

    def run(statements: list[ast.stmt], before: State | None, until: ast.AST | None = stop) -> tuple[State | None, bool]:
        return follow(statements, until, before, expression, name, kind, level)

    def read(value: ast.expr, setting: str) -> State:
        return python_qos(replace(expression, text=value, position=replace(use, call=value)), setting, level + 1)

    for statement in body:
        nothing = unknown(kind, ast.unparse(statement).split("\n")[0], expression.file, statement.lineno)
        blocks = [getattr(statement, field) for field in ("body", "orelse") if getattr(statement, field, None)]
        blocks += [item.body for item in [*getattr(statement, "handlers", []), *getattr(statement, "cases", [])]]
        if blocks and not isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            header = [getattr(statement, field, None) for field in ("target", "iter", "test", "subject")]
            header += [part for item in getattr(statement, "items", []) for part in (item.context_expr, item.optional_vars)]
            if any(part is not None and stores(part, name) for part in header):
                state = nothing
            straight = isinstance(statement, (ast.With, ast.AsyncWith))
            if not straight and not isinstance(statement, ast.If):
                # A loop can run again, and a try block can stop after any statement.
                state = join(state, run(blocks[0], state, None)[0])
            results = [run(block, state) for block in blocks]
            if reached := next((result for result in results if result[1]), None):
                return reached
            if not straight and not (isinstance(statement, ast.If) and statement.orelse):
                results.append((state, False))
            before, state = state, None
            for result, _ in results:
                state = join(state, result)
            final = getattr(statement, "finalbody", [])
            if contains(statement, stop) and not any(contains(item, stop) for item in final):
                return before, True
            state, done = run(final, state)
            if done:
                return state, True
            continue
        if contains(statement, stop):
            return state, True
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if writes(statement, name):
                state = nothing
            continue
        for target in assigned(statement):
            if isinstance(target, ast.Name) and target.id == name:
                state = read(statement.value, kind)
                if len(assigned(statement)) > 1 and can_change(statement, name, expression.file.tree):
                    state = nothing
                break
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == name \
                    and kind == "qos":
                state = {**(state or nothing), **read(statement.value, target.attr)} if target.attr in SETTINGS else nothing
                break
        else:
            if stores(statement, name) or kind == "qos" and not number and can_change(statement, name, expression.file.tree):
                state = nothing
    return state, False
