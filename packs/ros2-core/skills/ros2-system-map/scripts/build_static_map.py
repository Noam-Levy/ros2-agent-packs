#!/usr/bin/env python3
"""Build a small, deterministic, offline ROS 2 topic map from source files."""

from __future__ import annotations

import argparse
import ast
import html
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path


CPP_CLASS = re.compile(
    r"\b(?<!enum )(?:class|struct)\s+(?:\w+\s+)*?(\w+)(?:\s+final)?\s*(?::(?!:)(.*))?$", re.DOTALL)
CPP_MEMBER = re.compile(r"(\w+)(?:<[^<>]*>)?::~?\w+\s*\(")
CPP_NAMESPACE = re.compile(r"\bnamespace\b|\bextern\s*$")
CPP_QUALIFIER = re.compile(r"(?:\w+(?:\(\))?\s*(?:\.|->)\s*|\w+(?:<[^<>;]*>)?\s*::\s*)+$")
CPP_CONSTANT = re.compile(
    r'(?:\bconst(?:expr)?\b[^;={}()"]*?\b(\w+)\s*(?:\[\s*\])?\s*[={(]\s*|#\s*define\s+(\w+)\s+)"([^"\\]*)"\s*(?=[;})\n])')
# A quote after a hex digit is a C++ digit separator (1'000), not a character literal.
CPP_COMMENT_OR_LITERAL = re.compile(
    r"//[^\n]*|/\*.*?\*/|R\"([^\s()\\]{0,16})\(.*?\)\1\"|\"(?:\\.|[^\"\\\n])*\"|(?<![0-9a-fA-F])'(?:\\.|[^'\\\n])*'",
    re.DOTALL,
)
CPP_NODE_TYPE = r"(?:rclcpp::Node|rclcpp_lifecycle::LifecycleNode)"
CPP_NODE_VARIABLE = re.compile(
    rf"(?:([\w>&*]\s+)?\b(\w+)\s*=\s*(?:{CPP_NODE_TYPE}::make_shared"
    rf"|std::make_(?:shared|unique)\s*<\s*{CPP_NODE_TYPE}\s*>|new\s+{CPP_NODE_TYPE})\s*\(\s*"
    rf"|\b{CPP_NODE_TYPE}\s+(\w+)\s*[({{]\s*)\"([^\"]+)\"\s*[,)}}]")
CPP_DECLARED = r"(?:\s*>|\s*::\w+|[\s*&])*((?:\w+\s*,\s*)*\w+)\s*(?=[;({=,)])"
CPP_NOT_FUNCTIONS = {"if", "for", "while", "switch", "catch", "constexpr", "return", "operator"}
CPP_NODE_BASES = {"Node", "rclcpp::Node", "LifecycleNode", "rclcpp_lifecycle::LifecycleNode",
                  "nav2_util::LifecycleNode"}
PY_NODE_BASES = {"Node", "LifecycleNode"}
ROLES = {"create_publisher": "publisher", "create_subscription": "subscriber"}
IMAGE = "sensor_msgs::msg::Image"
IMAGE_FUNCTIONS = {**ROLES, "create_camera_publisher": "publisher", "create_camera_subscription": "subscriber"}
IMAGE_METHODS = {"advertise": "publisher", "advertiseCamera": "publisher",
                 "subscribe": "subscriber", "subscribeCamera": "subscriber"}
SELF = {"", "this", "self", "super()", "shared_from_this()"}
RENDERER_VERSION = "1.2.0"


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


def package_for(path: Path, root: Path) -> str:
    for parent in (path.parent, *path.parents):
        manifest = parent / "package.xml"
        if manifest.is_file():
            match = re.search(r"<name>\s*([^<]+)\s*</name>", manifest.read_text(errors="replace"))
            if match:
                return match.group(1).strip()
        if parent == root:
            break
    return "(unpackaged)"


def evidence(path: Path, root: Path, line: int) -> dict[str, object]:
    return {"path": path.relative_to(root).as_posix(), "line": line}


def find_line(source: str, offset: int) -> int:
    return source.count("\n", 0, offset) + 1


def blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def cpp_blocks(code: str) -> list[tuple[str, int, int, bool]]:
    """Return (header, start, end, at namespace scope) for each brace block except namespaces."""
    blocks = []
    stack: list[tuple[str, int, bool]] = []
    start = 0
    for match in re.finditer(r"[{};]", code):
        i = match.start()
        if match.group() == "{":
            header = code[start:i]
            stack.append((header, start, bool(CPP_NAMESPACE.search(header))))
            start = i + 1
        elif match.group() == "}" and stack:
            header, header_start, is_namespace = stack.pop()
            if not is_namespace:
                blocks.append((header, header_start, i + 1, all(parent[2] for parent in stack)))
            # A brace initializer or lambda belongs to a constructor header that is still open.
            start = header_start if code[i + 1:].lstrip()[:1] in {",", "{", ")"} else i + 1
        else:
            start = i + 1
    return blocks


def cpp_bases(clause: str) -> list[str]:
    while re.search(r"<[^<>]*>", clause):
        clause = re.sub(r"<[^<>]*>", "", clause)
    return [re.sub(r"\b(?:public|protected|private|virtual)\b|\s", "", base) for base in clause.split(",")]


def node_classes(classes: list[tuple[str, list[str]]], roots: set[str]) -> set[str]:
    """Return class names that reach a ROS node base, directly or through other workspace classes."""
    found: set[str] = set()
    while True:
        more = {name for name, bases in classes if name not in found
                and any(base in roots or re.split(r"::|\.", base)[-1] in found for base in bases)}
        if not more:
            return found
        found |= more


def descends(name: str | None, ancestor: str, bases: dict[str, set[str]]) -> bool:
    pending, seen = [name], set()
    while pending:
        current = pending.pop()
        if current == ancestor:
            return True
        if current not in seen:
            seen.add(current)
            pending.extend(bases.get(current, ()))
    return False


def base_names(classes: list[tuple[str, list[str]]]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for name, bases in classes:
        result.setdefault(name, set()).update(base.split("::")[-1] for base in bases)
    return result


def closing(code: str, opening: int) -> int:
    """Return the offset of the bracket that closes code[opening], or -1."""
    stack: list[str] = []
    for i in range(opening, len(code)):
        char = code[i]
        if char in "([{" or char == "<" and (not stack or stack[-1] == "<"):
            stack.append(char)
        elif char == ">" and stack[-1] == "<" and code[i - 1] != "-":
            stack.pop()
        elif char in ")]}":
            if stack.pop() + char not in {"()", "[]", "{}"}:
                return -1
        elif char == ";" and stack[0] == "<":
            return -1
        if not stack:
            return i
    return -1


def arguments(code: str, source: str, opening: int) -> tuple[list[str], int] | None:
    """Split the bracketed list at `opening` on its top-level commas."""
    end = closing(code, opening)
    if end < 0:
        return None
    parts, start, i = [], opening + 1, opening + 1
    while i < end:
        if code[i] in "([{<":
            inner = closing(code, i)
            i = inner if 0 < inner < end else i
        elif code[i] == ",":
            parts.append(source[start:i].strip())
            start = i + 1
        i += 1
    if parts or source[start:end].strip():
        parts.append(source[start:end].strip())
    return parts, end


def parameter_name(parameter: str) -> str:
    match = re.search(r"(\w+)\s*(?:\[\s*\])?\s*(?:=.*)?$", parameter, re.DOTALL)
    return match.group(1) if match else ""


@dataclass
class CppFunction:
    name: str
    parameters: list[str]
    template: list[str]


@dataclass
class CppFile:
    path: Path
    package: str
    source: str  # comments blanked
    code: str  # comments and literals blanked
    blocks: list[tuple[str, int, int, bool]] = field(default_factory=list)
    classes: list[tuple[int, int, int, str]] = field(default_factory=list)
    functions: list[tuple[int, int, int, CppFunction]] = field(default_factory=list)
    variables: list[tuple[int, int, int, str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.blocks = cpp_blocks(self.code)
        for header, start, end, outer in self.blocks:
            size = end - start
            match = CPP_CLASS.search(header.rstrip())
            if match:
                self.classes.append((size, start, end, match.group(1)))
                continue
            if outer and (match := CPP_MEMBER.search(header)):
                self.classes.append((size, start, end, match.group(1)))
            if function := self.function(start, start + len(header)):
                self.functions.append((size, start, end, function))
        for match in CPP_NODE_VARIABLE.finditer(self.source):
            typed, assigned, constructed, name = match.groups()
            scope = (len(self.code), 0, len(self.code))
            if typed or constructed:
                scope = min(((end - start, start, end) for _, start, end, _ in self.blocks
                             if start <= match.start() < end), default=scope)
            self.variables.append((*scope, assigned or constructed, name))

    def function(self, start: int, end: int) -> CppFunction | None:
        """Parse the function signature in the block header code[start:end]."""
        template: list[str] = []
        match = re.compile(r"\btemplate\s*(?=<)").search(self.code, start, end)
        if match and (parsed := arguments(self.code, self.source, match.end())):
            template, start = [parameter_name(item) for item in parsed[0]], parsed[1] + 1
        i = start
        while i < end:
            if self.code[i] == "=":
                return None
            if self.code[i] == "<":
                i = max(i, closing(self.code, i))
            elif self.code[i] == "(":
                name = re.search(r"(\w+)\s*$", self.code[start:i])
                parsed = arguments(self.code, self.source, i)
                if not name or not parsed or parsed[1] >= end or name.group(1) in CPP_NOT_FUNCTIONS:
                    return None
                if name.group(1) not in {"decltype", "alignas", "explicit"}:
                    return CppFunction(name.group(1), [parameter_name(item) for item in parsed[0]], template)
                i = parsed[1]
            i += 1
        return None

    def at(self, regions: list[tuple], position: int):
        """Return the value of the smallest region around `position`."""
        found = min((item for item in regions if item[1] <= position < item[2]), key=lambda item: item[0], default=None)
        return found[3] if found else None

    def node_variable(self, name: str, position: int) -> str | None:
        found = [item for item in self.variables if item[3] == name and item[1] <= position < item[2]]
        smallest = {item[4] for item in found if item[0] == min(found)[0]}
        return smallest.pop() if len(smallest) == 1 else None

    def calls(self, names: str):
        """Yield (name, qualifier, template arguments, arguments, position) for calls to `names`."""
        for match in re.finditer(rf"\b({names})\s*(?=[<(])", self.code):
            i, template = match.end(), []
            if self.code[i] == "<":
                if not (parsed := arguments(self.code, self.source, i)):
                    continue
                template, i = parsed
                i = re.compile(r"\s*").match(self.code, i + 1).end()
            if self.code[i:i + 1] != "(" or not (parsed := arguments(self.code, self.source, i)):
                continue
            before = re.sub(r"\btemplate$", "", self.code[max(0, match.start() - 200):match.start()].rstrip()).rstrip()
            qualifier = CPP_QUALIFIER.search(before)
            rest = before[:qualifier.start()].rstrip() if qualifier else before
            declared = re.search(r"(?:(\w+)|(?<!-)>|(?<!&)&|\*)$", rest)
            if not template and declared and declared.group(1) not in {
                    "return", "co_return", "co_await", "co_yield", "throw", "else", "do"}:
                continue
            text = re.sub(r"\s", "", qualifier.group()) if qualifier else ""
            yield match.group(1), "?" if rest.endswith((".", "->")) else text, template, parsed[0], match.start()


def cpp_reference(text: str) -> str:
    """Reduce `this->node_.get()`, `*node_` or `node_->` to the variable that names the node."""
    text = re.sub(r"\s|^[&*]+|(?:\.|->)$|\.get\(\)$", "", text)
    return "" if text.endswith("::") else re.sub(r"^this->", "", text)


def cpp_constants(files: list[CppFile]) -> dict[str, set[str]]:
    values: dict[str, set[str]] = {}
    for file in files:
        for match in CPP_CONSTANT.finditer(file.source):
            values.setdefault(match.group(1) or match.group(2), set()).add(match.group(3))
    return values


def cpp_endpoints(files: list[CppFile], node_ids: set[str], bases: dict[str, set[str]]) -> list[Endpoint]:
    headers = [file for file in files if file.path.suffix in {".h", ".hpp"}]
    all_constants = cpp_constants(headers)
    found: list[Endpoint] = []

    def topic_value(file: CppFile, expression: str) -> str | None:
        literal = re.fullmatch(r'"((?:[^"\\]|\\.)*)"', expression)
        if literal:
            return literal.group(1)
        if not re.fullmatch(r"(?:\w+::)*[A-Za-z_]\w*", expression):
            return None
        name = expression.split("::")[-1]
        # Another declaration or assignment of the name in this file makes its value uncertain.
        rest = CPP_CONSTANT.sub("", file.source)
        for match in re.finditer(rf"(\w+|[>&*])[\s&*]*(?<!\w){name}\s*[,;)={{(\[]|\b{name}\s*=(?!=)", rest):
            if match.group(1) != "return":
                return None
        for values in (cpp_constants([file]), cpp_constants([h for h in headers if h.package == file.package]),
                       all_constants):
            if name in values:
                return next(iter(values[name])) if len(values[name]) == 1 else None
        return None

    def owner(file: CppFile, position: int, reference: str) -> str | None:
        name = file.at(file.classes, position) if reference in SELF else file.node_variable(reference, position)
        return f"{file.package}/{name}" if f"{file.package}/{name}" in node_ids else None

    def add(file: CppFile, position: int, role: str, interface: str | None, expression: str, node: str | None) -> None:
        found.append(Endpoint(file, position, role, interface, expression, node, topic_value(file, expression)))

    for file in files:
        visible = [file, *(h for h in headers if h.package == file.package and h is not file)]
        for name, qualifier, template, args, position in file.calls("|".join(IMAGE_FUNCTIONS)):
            if qualifier == "image_transport::" and len(args) > 1:
                add(file, position, IMAGE_FUNCTIONS[name], IMAGE, args[1], owner(file, position, cpp_reference(args[0])))
            elif name in ROLES and template and qualifier == "rclcpp::" and len(args) > 1:
                add(file, position, ROLES[name], template[0], args[1], owner(file, position, cpp_reference(args[0])))
            elif name in ROLES and template and args:
                add(file, position, ROLES[name], template[0], args[0], owner(file, position, cpp_reference(qualifier)))

        filters: dict[str, str] = {}
        transports: dict[str, str] = {}
        for other in visible:
            for match in re.finditer(r"\b(?:message_filters::Subscriber|image_transport::SubscriberFilter)\b\s*", other.code):
                i, interface = match.end(), IMAGE
                if other.code[i:i + 1] == "<" and (parsed := arguments(other.code, other.source, i)) and parsed[0]:
                    interface, i = parsed[0][0], parsed[1] + 1
                if declared := re.compile(CPP_DECLARED).match(other.code, i):
                    filters.update({name.strip(): interface for name in declared.group(1).split(",")})
                made = re.compile(r"\s*>\s*(?=\()").match(other.code, i)
                if other is file and made and re.search(r"make_(?:shared|unique)\s*<\s*$", file.code[:match.start()][-40:]):
                    args = arguments(file.code, file.source, made.end())
                    if args and len(args[0]) > 1:
                        add(file, match.start(), "subscriber", interface, args[0][1],
                            owner(file, match.start(), cpp_reference(args[0][0])))
            for match in re.finditer(r"\bimage_transport::ImageTransport\b" + CPP_DECLARED, other.code):
                transports[match.group(1)] = ""
        if filters:
            for match in re.finditer(rf"\b({'|'.join(filters)})\s*(?:(?:\.|->)\s*subscribe\s*)?(?=[({{])", file.code):
                args = arguments(file.code, file.source, match.end())
                if args and len(args[0]) > 1:
                    add(file, match.start(), "subscriber", filters[match.group(1)], args[0][1],
                        owner(file, match.start(), cpp_reference(args[0][0])))
        if transports:
            for match in re.finditer(rf"\b({'|'.join(transports)})\s*[({{]", file.code):
                args = arguments(file.code, file.source, match.end() - 1)
                if args and args[0]:
                    transports[match.group(1)] = cpp_reference(args[0][0])
            for match in re.finditer(rf"\b({'|'.join(transports)})\s*(?:\.|->)\s*({'|'.join(IMAGE_METHODS)})\s*(?=\()", file.code):
                args = arguments(file.code, file.source, match.end())
                if args and args[0]:
                    node = owner(file, match.start(), transports[match.group(1)]) or owner(file, match.start(), "")
                    add(file, match.start(), IMAGE_METHODS[match.group(2)], IMAGE, args[0][0], node)

    # The list grows while helpers of helpers are followed.
    seen: set[tuple] = set()
    for endpoint in found:
        file = endpoint.file
        function = file.at(file.functions, endpoint.position)
        cls = file.at(file.classes, endpoint.position)
        if not function or function.name == cls or endpoint.expression not in function.parameters:
            continue
        index = function.parameters.index(endpoint.expression)
        key = (cls or file.package, function.name, index, endpoint.role, endpoint.interface)
        if key in seen:
            endpoint.is_helper = True
            continue
        seen.add(key)
        for other in files:
            for _, qualifier, template, args, position in other.calls(re.escape(function.name)):
                caller = other.at(other.classes, position)
                if cls and not (cpp_reference(qualifier) in SELF and descends(caller, cls, bases)):
                    continue
                if not cls and (other.package != file.package or cpp_reference(qualifier)):
                    continue
                interface = endpoint.interface
                if interface in function.template:
                    at = function.template.index(interface)
                    interface = template[at] if at < len(template) else None
                references = [""] if cls else [*map(cpp_reference, args), ""]
                node = next(filter(None, (owner(other, position, item) for item in references)), None)
                add(other, position, endpoint.role, interface,
                    args[index] if index < len(args) else "<default argument>", node)
                endpoint.is_helper = True
    return [endpoint for endpoint in found if not endpoint.is_helper]


@dataclass
class PyFile:
    path: Path
    package: str
    tree: ast.Module


@dataclass
class PyCall:
    file: PyFile
    call: ast.Call
    cls: str | None
    function: ast.FunctionDef | ast.AsyncFunctionDef | None
    variables: dict[str, str]


def own_statements(item: ast.AST):
    """Yield the nodes of one scope, without entering nested functions or classes."""
    for child in ast.iter_child_nodes(item):
        yield child
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            yield from own_statements(child)


def python_scan(file: PyFile, class_names: set[str]) -> tuple[list[tuple[str, int]], list[PyCall]]:
    """Return (node name, line) declarations and every call with its class, function and node variables."""
    declared: list[tuple[str, int]] = []
    calls: list[PyCall] = []
    imports_rclpy = any(isinstance(item, ast.ImportFrom) and item.module == "rclpy.node" for item in ast.walk(file.tree))

    def created(items) -> dict[str, str]:
        variables = {}
        for item in items:
            value = getattr(item, "value", None)
            if not isinstance(item, ast.Assign) or not isinstance(value, ast.Call):
                continue
            made = ast.unparse(value.func)
            if (made.split(".")[-1] == "create_node" or made == "rclpy.node.Node" or made == "Node" and imports_rclpy) \
                    and value.args and isinstance(value.args[0], ast.Constant) and isinstance(value.args[0].value, str):
                declared.append((value.args[0].value, item.lineno))
                variables.update({ast.unparse(target): value.args[0].value for target in item.targets})
        return variables

    def visit(item: ast.AST, cls: str | None, function, variables: dict[str, str]) -> None:
        if isinstance(item, ast.ClassDef):
            cls, function = item.name, None
            if cls in class_names:
                declared.append((cls, item.lineno))
            members = created(ast.walk(item))
            variables = {**variables, **{name: node for name, node in members.items() if name.startswith("self.")}}
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            names = {arg.arg for arg in ast.walk(item.args) if isinstance(arg, ast.arg)}
            variables = {name: node for name, node in variables.items() if name not in names}
            if not isinstance(item, ast.Lambda):
                function = item
        if isinstance(item, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            variables = {**variables, **created(own_statements(item))}
        if isinstance(item, ast.Call):
            calls.append(PyCall(file, item, cls, function, variables))
        for child in ast.iter_child_nodes(item):
            visit(child, cls, function, variables)

    visit(file.tree, None, None, {})
    return declared, calls


def python_argument(call: ast.Call, index: int, keyword: str) -> ast.expr | None:
    if index < len(call.args) and not any(isinstance(arg, ast.Starred) for arg in call.args[:index + 1]):
        return call.args[index]
    return next((item.value for item in call.keywords if item.arg == keyword), None)


def python_endpoints(calls: list[PyCall], node_ids: set[str], bases: dict[str, set[str]]) -> list[Endpoint]:
    found: list[tuple[Endpoint, PyCall, ast.expr | None, ast.expr | None]] = []
    constants: dict[Path, dict[str, str]] = {}

    def topic_value(file: PyFile, topic: ast.expr | None) -> str | None:
        if isinstance(topic, ast.Constant) and isinstance(topic.value, str):
            return topic.value
        if not isinstance(topic, ast.Name):
            return None
        if file.path not in constants:
            bound = Counter(item.id for item in ast.walk(file.tree)
                            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store))
            bound.update(item.arg for item in ast.walk(file.tree) if isinstance(item, ast.arg))
            constants[file.path] = {
                target.id: item.value.value for item in ast.walk(file.tree)
                if isinstance(item, (ast.Assign, ast.AnnAssign)) and isinstance(item.value, ast.Constant)
                and isinstance(item.value.value, str)
                for target in (item.targets if isinstance(item, ast.Assign) else [item.target])
                if isinstance(target, ast.Name) and bound[target.id] == 1}
        return constants[file.path].get(topic.id)

    def owner(use: PyCall, reference: str) -> str | None:
        name = use.cls if reference in SELF else use.variables.get(reference)
        return f"{use.file.package}/{name}" if f"{use.file.package}/{name}" in node_ids else None

    def add(use: PyCall, role: str, interface: ast.expr | None, topic: ast.expr | None, node: str | None) -> None:
        found.append((Endpoint(use.file, use.call.lineno, role, ast.unparse(interface) if interface else None,
                               ast.unparse(topic) if topic else "<default argument>", node,
                               topic_value(use.file, topic)), use, interface, topic))

    for use in calls:
        call = use.call
        if isinstance(call.func, ast.Attribute) and call.func.attr in ROLES:
            topic = python_argument(call, 1, "topic")
            if topic:
                add(use, ROLES[call.func.attr], python_argument(call, 0, "msg_type"), topic,
                    owner(use, ast.unparse(call.func.value)))
        elif ast.unparse(call.func) == "message_filters.Subscriber":
            node, topic = python_argument(call, 0, "node"), python_argument(call, 2, "topic")
            if node and topic:
                add(use, "subscriber", python_argument(call, 1, "msg_type"), topic, owner(use, ast.unparse(node)))

    seen: set[tuple] = set()
    for endpoint, use, interface, topic in found:
        function = use.function
        if not function or function.name == "__init__" or not isinstance(topic, ast.Name):
            continue
        parameters = [arg.arg for arg in [*function.args.posonlyargs, *function.args.args]]
        keywords = [arg.arg for arg in function.args.kwonlyargs]
        if use.cls and parameters[:1] in (["self"], ["cls"]):
            parameters = parameters[1:]
        if topic.id not in parameters + keywords:
            continue
        key = (use.file.package, use.cls, function.name, topic.id, endpoint.role, endpoint.interface)
        if key in seen:
            endpoint.is_helper = True
            continue
        seen.add(key)

        def passed(call: ast.Call, name: str) -> ast.expr | None:
            return python_argument(call, parameters.index(name) if name in parameters else len(call.args), name)

        for other in calls:
            target = other.call.func
            if use.cls:
                if not (isinstance(target, ast.Attribute) and target.attr == function.name
                        and ast.unparse(target.value) in SELF and descends(other.cls, use.cls, bases)):
                    continue
                references = ["self"]
            else:
                if not (isinstance(target, ast.Name) and target.id == function.name
                        and other.file.package == use.file.package):
                    continue
                references = [ast.unparse(arg) for arg in [*other.call.args, *(k.value for k in other.call.keywords)]]
            kind = interface
            if isinstance(interface, ast.Name) and interface.id in parameters + keywords:
                kind = passed(other.call, interface.id)
            node = next(filter(None, (owner(other, item) for item in references)), None)
            add(other, endpoint.role, kind, passed(other.call, topic.id), node)
            endpoint.is_helper = True
    return [endpoint for endpoint, *_ in found if not endpoint.is_helper]


def extract(root: Path) -> dict[str, object]:
    nodes: dict[str, dict[str, object]] = {}
    packages: set[str] = set()
    # colcon marks its build, install and log directories with this file.
    ignored = {marker.parent for marker in root.rglob("COLCON_IGNORE")}
    files = sorted(
        (p for p in root.rglob("*") if p.is_file() and p.suffix in {".cpp", ".cc", ".cxx", ".hpp", ".h", ".py"}
         and not ignored.intersection(p.parents)),
        key=lambda p: p.relative_to(root).as_posix(),
    )
    python: list[PyFile] = []
    cpp: list[CppFile] = []
    for path in files:
        source = path.read_text(errors="replace")
        package = package_for(path, root)
        packages.add(package)
        if path.suffix == ".py":
            try:
                python.append(PyFile(path, package, ast.parse(source)))
            except (SyntaxError, ValueError) as error:
                print(f"warning: skipped {path}: {error}", file=sys.stderr)
        else:
            uncommented = CPP_COMMENT_OR_LITERAL.sub(
                lambda m: blank(m.group()) if m.group().startswith("/") else m.group(), source)
            cpp.append(CppFile(path, package, uncommented, CPP_COMMENT_OR_LITERAL.sub(lambda m: blank(m.group()), source)))

    def add_node(file: CppFile | PyFile, name: str, line: int) -> None:
        node_id = f"{file.package}/{name}"
        nodes[node_id] = {"id": node_id, "name": name, "package": file.package,
                          "evidence": evidence(file.path, root, line)}

    classes = [(item.name, [ast.unparse(base).split(".")[-1] for base in item.bases]) for file in python
               for item in ast.walk(file.tree) if isinstance(item, ast.ClassDef)]
    names = node_classes(classes, PY_NODE_BASES)
    calls: list[PyCall] = []
    for file in python:
        declared, used = python_scan(file, names)
        calls.extend(used)
        for name, line in declared:
            add_node(file, name, line)
    found = python_endpoints(calls, set(nodes), base_names(classes))

    declarations = [(file, start + match.start(), match.group(1), cpp_bases(match.group(2) or "")) for file in cpp
                    for header, start, _, _ in file.blocks if (match := CPP_CLASS.search(header.rstrip()))]
    classes = [(name, bases) for _, _, name, bases in declarations]
    names = node_classes(classes, CPP_NODE_BASES)
    cpp_ids = set()
    for file, position, name, _ in declarations:
        if name in names:
            add_node(file, name, find_line(file.source, position))
            cpp_ids.add(f"{file.package}/{name}")
    for file in cpp:
        for match in CPP_NODE_VARIABLE.finditer(file.source):
            add_node(file, match.group(4), find_line(file.source, match.start()))
            cpp_ids.add(f"{file.package}/{match.group(4)}")
    found.extend(cpp_endpoints(cpp, cpp_ids, base_names(classes)))

    endpoints: list[dict[str, object]] = []
    unattributed: list[dict[str, object]] = []
    used_ids: Counter[str] = Counter()
    for item in found:
        line = item.position if isinstance(item.file, PyFile) else find_line(item.file.source, item.position)
        endpoint = {"role": item.role, "topic": item.topic, "topic_expression": item.expression,
                    "interface": item.interface, "evidence": evidence(item.file.path, root, line)}
        if item.node:
            endpoint_id = f"{item.node}:{item.role}:{item.topic or item.expression}:{line}"
            used_ids[endpoint_id] += 1
            if used_ids[endpoint_id] > 1:
                endpoint_id += f"#{used_ids[endpoint_id]}"
            endpoints.append({"id": endpoint_id, "node": item.node, **endpoint})
        else:
            unattributed.append(endpoint)

    topics: dict[str, list[dict[str, object]]] = {}
    for endpoint in endpoints:
        # A private name depends on the runtime node name, which is not known here.
        if endpoint["topic"] and not str(endpoint["topic"]).startswith("~"):
            topics.setdefault("/" + str(endpoint["topic"]).lstrip("/"), []).append(endpoint)
    connections = []
    for topic, topic_endpoints in sorted(topics.items()):
        pubs = [e for e in topic_endpoints if e["role"] == "publisher"]
        subs = [e for e in topic_endpoints if e["role"] == "subscriber"]
        for pub in pubs:
            for sub in subs:
                if pub["node"] != sub["node"]:
                    connections.append({"id": f"{pub['id']}->{sub['id']}", "topic": topic,
                                        "publisher": pub["id"], "subscriber": sub["id"]})
    return {"schema_version": 2, "renderer_version": RENDERER_VERSION,
            "packages": sorted(packages), "nodes": sorted(nodes.values(), key=lambda n: str(n["id"])),
            "endpoints": sorted(endpoints, key=lambda e: str(e["id"])), "connections": connections,
            "unattributed": sorted(unattributed, key=lambda e: (e["evidence"]["path"], e["evidence"]["line"]))}


def render(graph: dict[str, object]) -> str:
    nodes = graph["nodes"]
    endpoints = graph["endpoints"]
    connections = graph["connections"]
    assert isinstance(nodes, list) and isinstance(endpoints, list) and isinstance(connections, list)
    ordered = sorted(nodes, key=lambda n: str(n["id"]))
    endpoint_index = {str(e["id"]): e for e in endpoints}
    node_ids = {str(node["id"]) for node in ordered}
    adjacency = {node_id: set() for node_id in node_ids}
    indegree = {node_id: 0 for node_id in node_ids}
    for edge in connections:
        source_node = str(endpoint_index[str(edge["publisher"])]["node"])
        target_node = str(endpoint_index[str(edge["subscriber"])]["node"])
        if source_node in node_ids and target_node in node_ids and target_node not in adjacency[source_node]:
            adjacency[source_node].add(target_node)
            indegree[target_node] += 1
    ready = sorted(node_id for node_id, degree in indegree.items() if degree == 0)
    ranks = {node_id: 0 for node_id in ready}
    visited = set()
    while ready:
        current = ready.pop(0)
        visited.add(current)
        for target in sorted(adjacency[current]):
            ranks[target] = max(ranks.get(target, 0), ranks[current] + 1)
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
                ready.sort()
    max_rank = max(ranks.values(), default=0)
    for node_id in sorted(node_ids - visited):
        ranks[node_id] = max_rank + 1
    columns: dict[int, list[dict[str, object]]] = {}
    for node in ordered:
        columns.setdefault(ranks[str(node["id"])], []).append(node)
    width, row, box_width = max(760, 48 + len(columns) * 420), 96, 280
    boxes = {}
    for rank, column in sorted(columns.items()):
        for i, node in enumerate(column):
            boxes[str(node["id"])] = (24 + rank * 420, 24 + i * row)
    height = max(180, 48 + max((len(column) for column in columns.values()), default=0) * row)
    unresolved = Counter(str(e["node"]) for e in endpoints if e["topic"] is None)
    unattributed = graph["unattributed"]
    node_svg = []
    for node in ordered:
        x, y = boxes[str(node["id"])]
        missing = unresolved[str(node["id"])]
        note = f'<tspan class="warn"> · {missing} unresolved</tspan>' if missing else ""
        node_svg.append(f'<g class="node" role="button" tabindex="0" aria-label="Node {html.escape(str(node["name"]), quote=True)}" data-node="{html.escape(str(node["id"]), quote=True)}"><rect x="{x}" y="{y}" width="{box_width}" height="56" rx="9"/><text x="{x+14}" y="{y+24}">{html.escape(str(node["name"]))}</text><text class="sub" x="{x+14}" y="{y+43}">{html.escape(str(node["package"]))}{note}</text></g>')
    edge_svg = []
    for i, edge in enumerate(connections):
        pub, sub = endpoint_index[str(edge["publisher"])], endpoint_index[str(edge["subscriber"])]
        x1, y1 = boxes[str(pub["node"])]
        x2, y2 = boxes[str(sub["node"])]
        y1 += 28
        y2 += 28
        if x2 > x1:
            start_x, end_x = x1 + box_width, x2
            bend = (start_x + end_x) / 2
            d = f"M {start_x} {y1} C {bend} {y1}, {bend} {y2}, {end_x} {y2}"
        elif x2 < x1:
            start_x, end_x = x1, x2 + box_width
            bend = min(x1, x2) - 70
            d = f"M {start_x} {y1} C {bend} {y1}, {bend} {y2}, {end_x} {y2}"
        else:
            start_x, end_x = x1 + box_width, x2 + box_width
            bend = start_x + 70
            d = f"M {start_x} {y1} C {bend} {y1}, {bend} {y2}, {end_x} {y2}"
        label = f"Topic {edge['topic']}: {pub['node']} to {sub['node']}"
        edge_svg.append(f'<path class="edge" role="button" tabindex="0" aria-label="{html.escape(label, quote=True)}" data-edge="{i}" d="{d}" marker-end="url(#arrow)"/>')
    summary = ""
    if unattributed:
        plural = "endpoint" if len(unattributed) == 1 else "endpoints"
        summary = (f'<details><summary>{len(unattributed)} {plural} without a known node</summary>'
                   '<div id="unattributed"></div></details>')
    graph_json = json.dumps(graph, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return f'''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ROS 2 static graph map</title>
<style>
body{{margin:0;font:15px system-ui,sans-serif;color:#17212b;background:#f3f6f8}}header{{padding:18px 24px;background:#102a43;color:white}}main{{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:16px;padding:16px}}section,.details{{background:white;border:1px solid #d8e0e7;border-radius:10px;overflow:auto}}svg{{width:100%;min-width:760px}}.node rect{{fill:#e3f2fd;stroke:#1479a8;stroke-width:2}}.node text{{font-weight:650;fill:#132f40}}.node .sub{{font-size:12px;font-weight:400;fill:#49616f}}.node .warn{{fill:#9a4b00;font-weight:650}}.edge{{fill:none;stroke:#587789;stroke-width:2}}.details{{padding:16px;min-height:180px}}button{{font:inherit;color:inherit}}.node,.edge{{cursor:pointer}}.node:focus rect,.edge:focus,.edge.selected{{stroke:#e87900;stroke-width:4}}code{{overflow-wrap:anywhere}}a{{color:#075e8b}}@media(max-width:850px){{main{{grid-template-columns:1fr}}}}
</style>
<header><strong>ROS 2 static graph map</strong><div>Source-derived nodes and topic connections</div></header>
<main><section><svg role="img" aria-label="ROS 2 node and topic graph" viewBox="0 0 {width} {height}"><defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L0,6 L8,3 z" fill="#587789"/></marker></defs>{''.join(edge_svg)}{''.join(node_svg)}</svg></section><aside class="details" id="details" aria-live="polite">Select a node or connection to inspect details.{summary}</aside></main>
<script id="graph-data" type="application/json">{graph_json}</script>
<script>
const graph=JSON.parse(document.getElementById('graph-data').textContent), details=document.getElementById('details');
function esc(s){{return String(s).replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]))}}
function source(e){{const path=e.path.split('/').map(encodeURIComponent).join('/');return `<a href="${{path}}#L${{e.line}}">${{esc(e.path)}}:${{e.line}}</a>`}}
function topic(e){{return e.topic===null?`unresolved: <code>${{esc(e.topic_expression)}}</code>`:`<code>${{esc(e.topic)}}</code>`}}
function endpoint(e){{return `<p>${{esc(e.role)}} ${{topic(e)}} (${{esc(e.interface??'unknown type')}})<br>${{source(e.evidence)}}</p>`}}
const unattributed=document.getElementById('unattributed');if(unattributed)unattributed.innerHTML=graph.unattributed.map(endpoint).join('');
function activate(el,action){{el.addEventListener('click',action);el.addEventListener('keydown',event=>{{if(event.key==='Enter'||event.key===' '){{event.preventDefault();action()}}}})}}
document.querySelectorAll('.node').forEach(el=>activate(el,()=>{{const n=graph.nodes.find(x=>x.id===el.dataset.node), eps=graph.endpoints.filter(x=>x.node===n.id);details.innerHTML=`<h2>${{esc(n.name)}}</h2><p>Package: <code>${{esc(n.package)}}</code></p><p>Implementation: ${{source(n.evidence)}}</p><h3>Topic endpoints</h3>${{eps.length?eps.map(endpoint).join(''):'<p>No statically recognized topic endpoints.</p>'}}`}}));
document.querySelectorAll('.edge').forEach(el=>activate(el,()=>{{const c=graph.connections[Number(el.dataset.edge)],p=graph.endpoints.find(x=>x.id===c.publisher),s=graph.endpoints.find(x=>x.id===c.subscriber);document.querySelectorAll('.edge').forEach(x=>x.classList.remove('selected'));el.classList.add('selected');details.innerHTML=`<h2>Topic <code>${{esc(c.topic)}}</code></h2><p>Publisher: <code>${{esc(p.node)}}</code>, type <code>${{esc(p.interface??'unknown')}}</code><br>${{source(p.evidence)}}</p><p>Subscriber: <code>${{esc(s.node)}}</code>, type <code>${{esc(s.interface??'unknown')}}</code><br>${{source(s.evidence)}}</p>`}}));
</script></html>'''


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="source tree to analyze")
    parser.add_argument("output", type=Path, help="HTML file to write")
    args = parser.parse_args()
    root = args.source.resolve()
    if not root.is_dir():
        parser.error(f"source directory does not exist: {root}")
    graph = extract(root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    output_parent = args.output.parent.resolve()
    for item in [*graph["nodes"], *graph["endpoints"], *graph["unattributed"]]:
        source_file = root / str(item["evidence"]["path"])
        item["evidence"]["path"] = Path(os.path.relpath(source_file, output_parent)).as_posix()
    args.output.write_text(render(graph), encoding="utf-8")
    print(f"Wrote {args.output} ({len(graph['nodes'])} nodes, {len(graph['connections'])} topic connections)")


if __name__ == "__main__":
    main()
