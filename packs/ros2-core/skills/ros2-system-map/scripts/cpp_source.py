"""Read ROS nodes and endpoints from C++ source text."""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path

from ros_source import ClassGraph, Endpoint, Expression, ROLES, SELF, written_by


CPP_CLASS = re.compile(
    r"\b(?<!enum )(?:class|struct)\s+(?:\w+\s+)*?(\w+)(?:\s+final)?\s*(?::(?!:)(.*))?$", re.DOTALL)
CPP_MEMBER = re.compile(r"(\w+)(?:<[^<>]*>)?::~?\w+\s*\(")
CPP_NAMESPACE = re.compile(r"\bnamespace\b|\bextern\s*$")
CPP_QUALIFIER = re.compile(r"(?:\w+(?:\(\))?\s*(?:\.|->)\s*|\w+(?:<[^<>;]*>)?\s*::\s*)+$")
CPP_CONSTANT = re.compile(
    r'\bconst(?:expr)?\b[^;={}()"]*?\b(\w+)\s*(?:\[\s*\])?\s*'
    r'(?:=\s*"([^"\\]*)"|\{\s*"([^"\\]*)"\s*\}|\(\s*"([^"\\]*)"\s*\))\s*;'
    r'|#[ \t]*define[ \t]+(\w+)[ \t]+"([^"\\]*)"[ \t]*(?=\n|$)')
CPP_INCLUDE = re.compile(r"^[ \t]*#[ \t]*include\s*[\"<]([^\">]+)[\">]", re.MULTILINE)
CPP_DIRECTIVE = re.compile(r"^[ \t]*#(?:[^\n]*\\\n)*[^\n]*", re.MULTILINE)
# A quote after a hex digit is a C++ digit separator (1'000), not a character literal.
CPP_COMMENT_OR_LITERAL = re.compile(
    r"//[^\n]*|/\*.*?\*/|R\"([^\s()\\]{0,16})\(.*?\)\1\"|\"(?:\\.|[^\"\\\n])*\"|(?<![0-9a-fA-F])'(?:\\.|[^'\\\n])*'",
    re.DOTALL,
)
# A type without its namespace needs a `using` for it.
CPP_NODE_TYPE = r"(?<![\w:])(?:::)?(?:(?:rclcpp::)?Node|(?:rclcpp_lifecycle::)?LifecycleNode)"
CPP_NODE_CREATED = re.compile(
    rf"(?:{CPP_NODE_TYPE}::make_shared|(?<![\w:])(?:std::)?make_(?:shared|unique)\s*<\s*{CPP_NODE_TYPE}\s*>|\bnew\s+{CPP_NODE_TYPE}"
    rf"|(?:(?<=[=(,])|(?<=\breturn))\s*{CPP_NODE_TYPE}|{CPP_NODE_TYPE}\s+(\w+))\s*[({{]\s*\"([^\"]+)\"\s*[,)}}]")
# What can stand before the creation of a node when a variable takes it: an assignment, or a declared pointer.
CPP_ASSIGNED = re.compile(r"([\w>&*]\s+)?\b(\w+)\s*=\s*$")
CPP_POINTER = re.compile(rf"{CPP_NODE_TYPE}(?:::(?:SharedPtr|UniquePtr)|\s*>)\s+(\w+)\s*[({{]\s*$")
CPP_POINTER_TYPE = re.compile(rf"(?:{CPP_NODE_TYPE}::(?:SharedPtr|UniquePtr)|std::(?:shared|unique)_ptr<{CPP_NODE_TYPE}>)")
CPP_INITIALIZER = re.compile(r"\)[^;]*(?<!:):(?!:)[^;]*[\s,:](\w+)\s*[({]\s*$", re.DOTALL)
CPP_DECLARED = r"(?:\s*>|\s*::\w+|[\s*&])*((?:\w+\s*,\s*)*\w+)\s*(?=[;({=,)])"
CPP_NOT_FUNCTIONS = {"if", "for", "while", "switch", "catch", "constexpr", "return", "operator"}
CPP_SPECIFIERS = {"decltype", "alignas", "explicit", "noexcept", "throw", "requires", "__attribute__"}
CPP_NODE_BASES = {"Node", "rclcpp::Node", "LifecycleNode", "rclcpp_lifecycle::LifecycleNode",
                  "nav2_util::LifecycleNode", "nav2::LifecycleNode"}
IMAGE = "sensor_msgs::msg::Image"
IMAGE_FUNCTIONS = {"create_publisher": "publisher", "create_camera_publisher": "publisher",
                   "create_subscription": "subscriber", "create_camera_subscription": "subscriber"}
# Position of the QoS argument when the default is ROS's own.
IMAGE_QOS = {"create_publisher": 2, "create_camera_publisher": 2, "create_subscription": 4, "create_camera_subscription": 4}
IMAGE_METHODS = {"advertise": "publisher", "advertiseCamera": "publisher",
                 "subscribe": "subscriber", "subscribeCamera": "subscriber"}


# These functions of rclcpp take node interfaces before the name.
FREE_NAME = {"create_publisher": 1, "create_subscription": 1, "create_service": 2, "create_client": 3}
# rclcpp_action takes one node, or four node interfaces; the number of arguments shows which.
ACTIONS = {"create_server": ("server", 8), "create_client": ("client", 5)}


def find_line(source: str, offset: int) -> int:
    return source.count("\n", 0, offset) + 1


def blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def disabled_code(code: str) -> list[tuple[int, int]]:
    """Return the ranges that a constant `#if` turns off, such as `#if 0`."""
    # Each open conditional holds [where disabled code starts or None, whether a constant decides its `#else`].
    found, stack = [], []
    for match in re.finditer(r"^[ \t]*#[ \t]*(if|ifdef|ifndef|elif|else|endif)\b[ \t]*([^\n]*)", code, re.MULTILINE):
        word, condition = match.group(1), match.group(2).strip()
        if word.startswith("if"):
            constant = condition if word == "if" and condition in {"0", "1", "false", "true"} else None
            stack.append([match.end() if constant in {"0", "false"} else None, constant])
        elif stack:
            start, constant = stack[-1]
            if start is not None:
                found.append((start, match.start()))
            if word == "endif":
                stack.pop()
            else:
                stack[-1][0] = match.end() if constant in {"1", "true"} else None
    return found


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
            follows = re.compile(r"\s*([,{)])").match(code, i + 1)
            start = header_start if follows and "(" in header else i + 1
        else:
            start = i + 1
    return blocks


def cpp_bases(clause: str) -> list[str]:
    while re.search(r"<[^<>]*>", clause):
        clause = re.sub(r"<[^<>]*>", "", clause)
    return [re.sub(r"\b(?:public|protected|private|virtual)\b|\s", "", base).removeprefix("::") for base in clause.split(",")]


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


def argument(args: list[str], index: int) -> str | None:
    return args[index] if index < len(args) else None


def parameter_name(parameter: str) -> str:
    match = re.search(r"(\w+)\s*(?:\[\s*\])?\s*(?:=.*)?$", parameter, re.DOTALL)
    return match.group(1) if match else ""


@dataclass
class CppFunction:
    name: str
    parameters: list[str]
    template: list[str]
    defaults: dict[str, str]  # parameter -> default argument
    changed: set[str] = field(default_factory=set)  # parameters that the body assigns
    writable: set[int] = field(default_factory=set)  # positions of parameters that give the body access to the argument


@dataclass
class NodeVariable:
    """A variable that holds a node with a literal name, in the scope code[start:end]."""
    name: str
    node: str
    start: int
    end: int
    cls: str | None  # class that sets it
    is_member: bool  # set by a constructor initializer; the declaration must show that it is a node


@dataclass
class CppFile:
    path: Path
    package: str
    source: str  # comments blanked
    code: str  # comments and literals blanked
    blocks: list[tuple[str, int, int, bool]] = field(default_factory=list)
    classes: list[tuple[int, int, int, str]] = field(default_factory=list)
    functions: list[tuple[int, int, int, CppFunction]] = field(default_factory=list)
    created: list[tuple[str, int]] = field(default_factory=list)  # nodes with a literal name
    variables: list[NodeVariable] = field(default_factory=list)
    namespaces: list[tuple[int, int, str]] = field(default_factory=list)
    included: dict[Path, CppFile] = field(default_factory=dict)  # source files that this file includes, also through others
    unread: set[Path] = field(default_factory=set)  # the same for files of test code

    @property
    def is_header(self) -> bool:
        return self.path.suffix in {".h", ".hpp"}

    def __post_init__(self) -> None:
        self.blocks = cpp_blocks(self.code)
        for match in re.finditer(r"\bnamespace\s+((?:\w+\s*::\s*)*\w+)[^;{}=]*\{", self.code):
            end = closing(self.code, match.end() - 1)
            self.namespaces.append((match.end(), end if end > 0 else len(self.code), re.sub(r"\s", "", match.group(1))))
        for header, start, end, outer in self.blocks:
            size = end - start
            match = CPP_CLASS.search(header.rstrip())
            if match:
                self.classes.append((size, start, end, match.group(1)))
                continue
            if outer and (match := CPP_MEMBER.search(header)):
                self.classes.append((size, start, end, match.group(1)))
            if function := self.function(start, start + len(header)):
                function.changed = {name for name in function.parameters if name and re.search(
                    rf"\b{name}\s*(?:\+?=(?!=)|\.\s*(?:append|insert|replace|erase|assign)\b)",
                    self.code[start + len(header):end])}
                self.functions.append((size, start, end, function))
        for match in CPP_NODE_CREATED.finditer(self.source):
            if ("rclcpp" in match.group() or self.uses_ros_names()) and not self.is_base_initializer(match):
                self.add_created_node(match.group(2), match.start(), match.group(1))

    def add_created_node(self, name: str, position: int, variable: str | None) -> None:
        """Record a node with a literal name, and the variable that holds it when source shows one."""
        before = self.code[max(0, position - 200):position]
        local, is_member = bool(variable), False
        if not local and (match := CPP_ASSIGNED.search(before)):
            variable, local = match.group(2), bool(match.group(1))
            position -= len(before) - match.start(2)
        elif not local and (match := CPP_POINTER.search(before)):
            variable, local = match.group(1), True
        elif not local:
            variable, is_member = self.initialized_member(position), True
        self.created.append((name, position))
        if not variable:
            return
        scope = 0, len(self.code)
        if local:
            scope = min(((start, end) for header, start, end, _ in self.blocks
                         if start + len(header) < position - len(variable) - 1 and position < end),
                        default=scope, key=lambda item: item[1] - item[0])
        self.variables.append(NodeVariable(variable, name, *scope, self.at(self.classes, position), is_member))

    def initialized_member(self, position: int) -> str | None:
        """Return the member that a constructor initializes with the value at `position`."""
        header = self.header_before(position)
        match = CPP_INITIALIZER.search(header)
        # The bracket after the member must be the only open one.
        return match.group(1) if match and open_brackets(header) == 1 else None

    def header_before(self, position: int) -> str:
        """Return the part of a function header, with constructor initializers, before `position`."""
        return next((self.code[start:position] for text, start, end, _ in self.blocks
                     if start <= position < start + len(text) and self.function(start, start + len(text))), "")

    def is_base_initializer(self, match: re.Match) -> bool:
        """Tell whether a constructor passes the name to its own base class `Node`."""
        plain = re.fullmatch(rf"\s*{CPP_NODE_TYPE}\s*[({{].*", match.group(), re.DOTALL)
        header = self.header_before(match.start()) if plain else ""
        return bool(header) and open_brackets(header) == 0

    def uses_ros_names(self) -> bool:
        return bool(re.search(r"\busing\s+(?:namespace\s+rclcpp(?:_lifecycle)?|rclcpp(?:_lifecycle)?::\w+)\s*;", self.code))

    def ros_names(self, name: str) -> list[str]:
        """Return the scopes in which a `using` gives `name` the meaning of the ROS class."""
        return [self.scope_names(match.start()) for match in re.finditer(
            rf"\busing\s+(?:{name}\s*=\s*)?(?:::)?rclcpp(?:_lifecycle)?::{name}\s*;", self.code)]

    def member_types(self, name: str) -> set[str]:
        """Return the types that declarations here and in the included files give a member."""
        return {item for file in [self, *self.included.values()]
                for item in re.findall(rf"([\w:<>]*[\w>])[\s&*]+{name}\s*[;={{]", file.code)} - {"return"}

    def is_node_pointer(self, name: str) -> bool:
        types = self.member_types(name)
        return bool(types) and all(CPP_POINTER_TYPE.fullmatch(item) for item in types)

    def add_member_nodes(self) -> None:
        """Record the members of type `rclcpp::Node` that a constructor initializes with a literal name."""
        for match in re.finditer(r"[:,]\s*(\w+)\s*[({]\s*\"([^\"]+)\"\s*[,)}]", self.source):
            header = self.header_before(match.start(1))
            if not header or open_brackets(header):
                continue
            types = self.member_types(match.group(1))
            if types and all(re.fullmatch(CPP_NODE_TYPE, item) for item in types):
                self.created.append((match.group(2), match.start(1)))
                self.variables.append(NodeVariable(match.group(1), match.group(2), 0, len(self.code),
                                                   self.at(self.classes, match.start(1)), False))

    def is_changed(self, variable: NodeVariable) -> bool:
        """Tell whether the variable also gets a value that is not a node with a literal name."""
        for match in re.finditer(rf"(?:(?<![\w.>])|(?<=this->)){variable.name}\s*=(?!=)", self.code[variable.start:variable.end]):
            position = variable.start + match.end()
            value = re.compile(r"\s*").match(self.code, position).end()
            if self.at(self.classes, position) == variable.cls and not re.compile(r"nullptr\b|NULL\b").match(self.code, value) \
                    and not CPP_NODE_CREATED.match(self.source, position) and not CPP_NODE_CREATED.match(self.source, value):
                return True
        return False

    def scope_names(self, start: int) -> str:
        """Return the namespaces and classes around the block that starts at `start`, such as `robot::Arm`."""
        around = [(first, name) for first, end, name in self.namespaces if first <= start < end]
        around += [(first, name) for _, first, end, name in self.classes if first < start < end]
        return "::".join(name for _, name in sorted(around))

    def sees(self, other: CppFile, text: str = "") -> bool:
        """Tell whether this file includes the other one, or is a header that the other one includes."""
        return other.path in self.included or self.is_header and self.path in other.included

    def function(self, start: int, end: int) -> CppFunction | None:
        """Parse the function signature in the block header code[start:end]."""
        template: list[str] = []
        match = re.compile(r"\btemplate\s*(?=<)").search(self.code, start, end)
        if match and (parsed := arguments(self.code, self.source, match.end())):
            template, start = [parameter_name(item) for item in parsed[0]], parsed[1] + 1
        i, found = start, None
        while i < end:
            char = self.code[i]
            if char == "=":
                return None
            if char == ":" and self.code[i + 1] == ":":
                i += 1
            elif found and (char == ":" or self.code.startswith("->", i)):
                break
            elif char == "<":
                i = max(i, closing(self.code, i))
            elif char == "(":
                name = re.search(r"(\w+)\s*$", self.code[start:i])
                parsed = arguments(self.code, self.source, i)
                if not name or not parsed or parsed[1] >= end or name.group(1) in CPP_NOT_FUNCTIONS:
                    return None
                # An annotation macro can follow the parameters; a registration macro can precede the function.
                if name.group(1) not in CPP_SPECIFIERS and not (found and name.group(1).isupper()):
                    found = CppFunction(name.group(1), [parameter_name(item) for item in parsed[0]], template,
                                        {parameter_name(item): item.split("=", 1)[1].strip() for item in parsed[0] if "=" in item},
                                        writable={i for i, item in enumerate(parsed[0]) if re.search(r"[&*]", item.split("=")[0])
                                                  and not re.search(r"\bconst\b", item)})
                i = parsed[1]
            i += 1
        return found

    def at(self, regions: list[tuple], position: int):
        """Return the value of the smallest region around `position`."""
        found = min((item for item in regions if item[1] <= position < item[2]), key=lambda item: item[0], default=None)
        return found[3] if found else None

    def scope(self, position: int) -> tuple[tuple[int, int] | None, str | None]:
        """Return the braces around `position`, and the class when they are a class body. Namespaces do not count."""
        bodies = [(start + len(header), end) for header, start, end, _ in self.blocks if start + len(header) < position < end]
        if not bodies:
            return None, None
        body = max(bodies)
        return body, next((name for _, start, end, name in self.classes
                           if end == body[1] and CPP_CLASS.search(self.code[start:body[0]].rstrip())), None)

    def is_template_parameter(self, name: str, position: int) -> bool:
        return any(start <= position < end and re.search(rf"\btemplate\b.*\b(?:typename|class)\s+{name}\b", header, re.DOTALL)
                   for header, start, end, _ in self.blocks)

    def node_variable(self, name: str, position: int) -> str | None:
        cls = self.at(self.classes, position)
        # Another class can have its own member with this name. A test macro such as TEST_F hides the class.
        found = [item for item in self.variables if item.name == name and item.start <= position < item.end
                 and (cls is None or item.cls in {None, cls}) and (not item.is_member or self.is_node_pointer(name))]
        nearest = min((item.end - item.start for item in found), default=0)
        smallest = {item.node for item in found if item.end - item.start == nearest}
        changed = any(self.is_changed(item) for item in found if item.end - item.start == nearest)
        return smallest.pop() if len(smallest) == 1 and not changed else None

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


def open_brackets(text: str) -> int:
    return sum(map(text.count, "([{")) - sum(map(text.count, ")]}"))


def link_includes(files: list[CppFile], tests: dict[Path, str]) -> None:
    """Set the files that each file includes, directly or through other files. `tests` gives the package of each test file."""
    paths = {os.path.normpath(file.path): file for file in files}
    named: dict[str, list[CppFile]] = {}
    for file in files:
        named.setdefault(file.path.name, []).append(file)
    direct: dict[Path, list[CppFile]] = {}
    for file in files:
        direct[file.path] = []
        for name in map(posixpath.normpath, CPP_INCLUDE.findall(file.source)):
            beside = paths.get(os.path.normpath(file.path.parent / name))
            found = [beside] if beside else [item for item in named.get(name.split("/")[-1], ())
                                             if item.path.as_posix().endswith("/" + name)]
            direct[file.path] += [item for item in found if item.package == file.package] or found
            if not beside:
                # An include directory of the package can be a test directory.
                file.unread |= {path for path, package in tests.items() if (package == file.package or not found)
                                and path.as_posix().endswith("/" + name.split("../")[-1])}
    own = {file.path: set(file.unread) for file in files}
    for file in files:
        pending = list(direct[file.path])
        while pending:
            item = pending.pop()
            if item.path not in file.included:
                file.included[item.path] = item
                file.unread |= own[item.path]
                pending.extend(direct[item.path])
        file.add_member_nodes()


def cpp_reference(text: str) -> str:
    """Reduce `this->node_.get()`, `*node_` or `node_->` to the variable that names the node."""
    text = re.sub(r"\s|^[&*]+|(?:\.|->)$|\.get\(\)$|(?:->|\.)?get_node_base_interface\(\)$", "", text)
    if re.search(r"\(this[,)]", text):
        return ""
    return "" if text.endswith("::") else re.sub(r"^this->", "", text)


def cpp_constants(files: list[CppFile]) -> dict[str, set[str]]:
    values: dict[str, set[str]] = {}
    for file in files:
        for match in CPP_CONSTANT.finditer(file.source):
            value = next(item for item in match.group(2, 3, 4, 6) if item is not None)
            values.setdefault(match.group(1) or match.group(5), set()).add(value)
    return values


def redeclared(name: str, source: str) -> bool:
    """Return whether the name is also declared, assigned or initialized as something other than a constant."""
    pattern = (rf"(\w+|[>&*])[\s&*]*(?<!\w){name}\s*(?:[,;)={{(\[]|:(?!:))|\b{name}\s*=(?!=)|[:,]\s*{name}\s*[({{]"
               rf"|\[[^\[\];]*\b{name}\b[^\[\];]*\]\s*:(?!:)")
    return any(match.group(1) != "return" for match in re.finditer(pattern, CPP_CONSTANT.sub("", source)))


class CppConstants:
    """The texts of string constants."""

    def __init__(self, files: list[CppFile]) -> None:
        self.headers = [file for file in files if file.is_header]
        self.shared = cpp_constants(self.headers)
        self.known: dict[object, dict[str, set[str]]] = {}

    def of(self, key: object, files: list[CppFile]) -> dict[str, set[str]]:
        if key not in self.known:
            self.known[key] = cpp_constants(files)
        return self.known[key]

    def value(self, file: CppFile, expression: str) -> str | None:
        """Return the text of a string literal, or of a constant that has one value in the source."""
        literal = re.fullmatch(r'"((?:[^"\\]|\\.)*)"', expression)
        if literal:
            return literal.group(1)
        if not re.fullmatch(r"(?:\w+::)*[A-Za-z_]\w*", expression):
            return None
        name = expression.split("::")[-1]
        package_headers = [h for h in self.headers if h.package == file.package]
        own = self.of(file.path, [file])
        for values in (own, self.of(file.package, package_headers), self.shared):
            if name in values:
                if file.unread and values is not own:
                    return None
                sources = [file] if values is own else [file, *package_headers]
                certain = len(values[name]) == 1 and not any(redeclared(name, item.source) for item in sources)
                return next(iter(values[name])) if certain else None
        return None


def cpp_endpoints(files: list[CppFile], node_ids: dict[tuple, str], graph: ClassGraph) -> list[Endpoint]:
    headers = [file for file in files if file.is_header]
    constants = CppConstants(files)
    found: list[Endpoint] = []

    def owner(file: CppFile, position: int, reference: str) -> str | None:
        if reference in SELF:
            return node_ids.get(graph.key(file, file.at(file.classes, position)))
        return node_ids.get((file.path, file.node_variable(reference, position)))

    def add(file: CppFile, position: int, kind: str, role: str, interface: str | Expression | None,
            expression: str, node: str | None, qos: str | Expression | None = None) -> None:
        if isinstance(interface, str):
            interface = Expression(interface, file, position)
        if isinstance(qos, str):
            qos = Expression(qos, file, position)
        found.append(Endpoint(file, position, kind, role, interface, expression, node, constants.value(file, expression), qos))

    for file in files:
        included = {name.split("/")[-1] for name in re.findall(r'#\s*include\s*["<]([^">]+)[">]', file.source)}
        # Nearest declaration first: this file, then the headers it includes, then the rest of its package.
        visible = sorted((h for h in {id(f): f for f in [file, *headers]}.values() if h.package == file.package),
                         key=lambda h: (h is not file, h.path.name not in included))
        actions = {name for name in ACTIONS
                   if re.search(rf"\busing\s+(?:namespace\s+rclcpp_action|rclcpp_action::{name})\s*;", file.code)}
        short_names = {f"{name}::" for name in re.findall(r"\bnamespace\s+(\w+)\s*=\s*rclcpp_action\s*;", file.code)}
        for name, qualifier, template, args, position in file.calls("|".join({**ROLES, **IMAGE_FUNCTIONS, **ACTIONS})):
            # A client method takes the name first; the function of rclcpp_action takes the node first.
            if qualifier in short_names or not qualifier and name in actions and len(args) > 1 and (
                    name == "create_server" or args[1].startswith('"') or owner(file, position, cpp_reference(args[0]))
                    or args[0] in {"this", "shared_from_this()"}):
                qualifier = "rclcpp_action::"
            if qualifier == "image_transport::" and name in IMAGE_FUNCTIONS and len(args) > 1:
                add(file, position, "topic", IMAGE_FUNCTIONS[name], IMAGE, args[1],
                    owner(file, position, cpp_reference(args[0])), argument(args, IMAGE_QOS[name]) or "")
            elif name in ACTIONS and template and qualifier == "rclcpp_action::" and len(args) > 1:
                role, interface_form = ACTIONS[name]
                add(file, position, "action", role, template[0], args[4 if len(args) >= interface_form else 1],
                    owner(file, position, cpp_reference(args[0])))
            elif name in ROLES and template and qualifier == "rclcpp::" and len(args) > FREE_NAME[name]:
                add(file, position, *ROLES[name], template[0], args[FREE_NAME[name]],
                    owner(file, position, cpp_reference(args[0])), argument(args, 2) if ROLES[name][0] == "topic" else None)
            elif name in ROLES and template and args:
                add(file, position, *ROLES[name], template[0], args[0], owner(file, position, cpp_reference(qualifier)),
                    argument(args, 1) if ROLES[name][0] == "topic" else None)

        filters: dict[str, list[tuple[int, str | None, Expression, int]]] = {}
        transports: dict[str, str | None] = {}
        for other in visible:
            for match in re.finditer(r"\b(?:message_filters::Subscriber|image_transport::SubscriberFilter)\b\s*", other.code):
                # image_transport puts the transport before the QoS.
                i, interface, qos_index = match.end(), IMAGE, 3
                if other.code[i:i + 1] == "<" and (parsed := arguments(other.code, other.source, i)) and parsed[0]:
                    interface, i, qos_index = parsed[0][0], parsed[1] + 1, 2
                if declared := re.compile(CPP_DECLARED).match(other.code, i):
                    rank = 0 if other is file else 1 if other.path.name in included else 2
                    entry = (rank, other.at(other.classes, match.start()), Expression(interface, other, match.start()), qos_index)
                    for name in map(str.strip, declared.group(1).split(",")):
                        filters.setdefault(name, []).append(entry)
                before = other.code[max(0, match.start() - 40):match.start()]
                made = re.compile(r"\s*>?\s*(?=[({])").match(other.code, i)
                if other is file and made and re.search(r"make_(?:shared|unique)\s*<\s*$|\bnew\s+$", before):
                    args = arguments(file.code, file.source, made.end())
                    if args and len(args[0]) > 1:
                        add(file, match.start(), "topic", "subscriber", interface, args[0][1],
                            owner(file, match.start(), cpp_reference(args[0][0])), argument(args[0], qos_index) or "")
            for match in re.finditer(r"\bimage_transport::ImageTransport\b" + CPP_DECLARED, other.code):
                transports.update({name.strip(): None for name in match.group(1).split(",")})
            for match in re.finditer(r"\b(\w+)\s*=\s*(?:std::make_(?:shared|unique)\s*<\s*|new\s+)image_transport::ImageTransport\b",
                                     other.code):
                transports.setdefault(match.group(1), None)
        for match in re.finditer(r"\bimage_transport::ImageTransport\s*(?=\()", file.code):
            made = arguments(file.code, file.source, match.end())
            call = made and re.compile(rf"\s*\.\s*({'|'.join(IMAGE_METHODS)})\s*(?=\()").match(file.code, made[1] + 1)
            args = arguments(file.code, file.source, call.end()) if call else None
            if args and args[0] and made[0]:
                add(file, match.start(), "topic", IMAGE_METHODS[call.group(1)], IMAGE, args[0][0],
                    owner(file, match.start(), cpp_reference(made[0][0])), argument(args[0], 1))
        if filters:
            for match in re.finditer(rf"\b({'|'.join(filters)})\s*(?:(?:\.|->)\s*subscribe\s*)?(?=[({{])", file.code):
                args = arguments(file.code, file.source, match.end())
                cls = file.at(file.classes, match.start())
                nearest = min(filters[match.group(1)], key=lambda item: item[0])[0]
                known = [item for item in filters[match.group(1)] if item[0] == nearest]
                # Two classes in one near file can use the same member name.
                known = [item for item in known if nearest < 2 and cls and item[1] == cls] or known
                interface = known[0][2] if len({item[2].text for item in known}) == 1 else None
                qos_index = known[0][3]
                if args and len(args[0]) > 1:
                    add(file, match.start(), "topic", "subscriber", interface, args[0][1],
                        owner(file, match.start(), cpp_reference(args[0][0])), argument(args[0], qos_index) or "")
        if transports:
            for match in re.finditer(rf"\b({'|'.join(transports)})\s*(?:=\s*(?:std::make_(?:shared|unique)\s*<\s*|new\s+)"
                                     r"image_transport::ImageTransport\s*>?\s*)?[({]", file.code):
                args = arguments(file.code, file.source, match.end() - 1)
                if args and args[0]:
                    transports[match.group(1)] = cpp_reference(args[0][0])
            for match in re.finditer(rf"\b({'|'.join(transports)})\s*(?:\.|->)\s*({'|'.join(IMAGE_METHODS)})\s*(?=\()", file.code):
                args = arguments(file.code, file.source, match.end())
                if args and args[0]:
                    node = owner(file, match.start(), transports[match.group(1)] or "")
                    add(file, match.start(), "topic", IMAGE_METHODS[match.group(2)], IMAGE, args[0][0], node, argument(args[0], 1))

    # The list grows while helpers of helpers are followed.
    seen: set[tuple] = set()
    direct_calls = list(found)
    free_functions = {(file.package, item[3].name) for file in files for item in file.functions
                      if not file.at(file.classes, item[1] + 1)}
    overloads: dict[tuple, set[int]] = {}
    for file in files:
        for _, start, _, function in file.functions:
            overloads.setdefault((graph.key(file, file.at(file.classes, start + 1)), function.name), set()).add(len(function.parameters))
    for endpoint in found:
        file = endpoint.file
        function = file.at(file.functions, endpoint.position)
        cls = file.at(file.classes, endpoint.position)
        if not function or function.name == cls or endpoint.expression not in function.parameters \
                or endpoint.expression in function.changed:
            continue
        index = function.parameters.index(endpoint.expression)
        owned = graph.key(file, cls)
        key = (owned, function.name, index, endpoint.kind, endpoint.role,
               endpoint.interface and endpoint.interface.text, written_by(endpoint.qos),
               # One variable can have different settings at two places.
               endpoint.position if endpoint.qos and re.fullmatch(r"[A-Za-z_]\w*", str(endpoint.qos.text)) else None)
        if key in seen:
            endpoint.is_helper = True
            continue
        seen.add(key)
        followed = missed = False

        def value(other: CppFile, args: list[str], position: int, i: int) -> Expression | None:
            if i < len(args):
                return Expression(args[i], other, position)
            default = function.defaults.get(function.parameters[i])
            return Expression(default, file, endpoint.position) if default else None

        for other in files:
            for _, qualifier, template, args, position in other.calls(re.escape(function.name)):
                caller = other.at(other.classes, position)
                if cls and not (cpp_reference(qualifier) in SELF
                                and graph.descends(graph.key(other, caller), owned)):
                    missed = missed or qualifier.endswith((".", "->", "?"))
                    continue
                inside = other.at(other.functions, position)
                if inside and inside.name == function.name and caller == cls:
                    continue
                if not cls and (cpp_reference(qualifier) or other.package != file.package
                                and (other.package, function.name) in free_functions):
                    continue
                if len(args) != len(function.parameters) and len(args) in overloads.get((owned, function.name), ()):
                    continue
                interface = endpoint.interface
                if interface and interface.text in function.template:
                    at = function.template.index(interface.text)
                    interface = template[at] if at < len(template) else None
                # A wrapper with the same name as the ROS method replaces the direct reading of this call.
                for direct in direct_calls:
                    if direct.file is other and direct.position == position \
                            and (direct.kind, direct.role) == (endpoint.kind, endpoint.role):
                        direct.is_helper = True
                references = [""] if cls else [*map(cpp_reference, args), ""]
                node = next(filter(None, (owner(other, position, item) for item in references)), None)
                add(other, position, endpoint.kind, endpoint.role, interface,
                    argument(args, index) or "<default argument>", node,
                    endpoint.qos and endpoint.qos.bind({name: value(other, args, position, i) for i, name in enumerate(function.parameters)}))
                followed = True
        # A call on another object can pass a topic that is not known here, so the helper stays visible.
        endpoint.is_helper = followed and not missed
    return [endpoint for endpoint in found if not endpoint.is_helper]
