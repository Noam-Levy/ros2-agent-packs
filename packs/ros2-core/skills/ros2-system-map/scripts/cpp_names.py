"""Follow topic and node names in C++ to node parameters, constructor arguments and local variables."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from cpp_qos import CppQos
from cpp_source import CPP_CLASS, CPP_NODE_BASES, CppConstants, CppFile, argument, arguments, cpp_bases, find_line, open_brackets
from launch_values import Tree, literal
from ros_source import SELF, ClassGraph, Endpoint, evidence


RECEIVER = r"((?:\w+(?:\(\))?\s*(?:->|\.)\s*)*)"
PARAMETER_CALL = re.compile(RECEIVER + r"(?:get_parameter|declare_parameter)\s*(?=[<(])")
PARAMETER_TEXT = re.compile(r"\s*(?:\.\s*(?:as_string\(\)|get_value<\s*(?:std::)?string\s*>\(\)|get_parameter_value\(\)\s*\.\s*get<\s*(?:std::)?string\s*>\(\))"
                            r"|\.\s*get<\s*(?:std::)?string\s*>\(\))?")
NODE_NAME = re.compile(r"(?:this\s*->\s*)?get_name\s*\(\s*\)")
WRAPPED = re.compile(r"(?:std::)?(?:string|move)\s*(?=[({])|(?:rclcpp::)?ParameterValue\s*(?=[({])|(?=\()")
EXPANDED = re.compile(r"(?:rclcpp::)?expand_topic_or_service_name\s*(?=\()")
CHANGES = re.compile(r"\s*(?:\+=|\.\s*(?:append|insert|replace|erase|assign|clear|push_back|pop_back|resize|swap)\b|\[)")
OWN_ARGUMENTS = re.compile(r"\buse_global_arguments\s*\(|\.\s*arguments\s*\(")
OWN_PARAMETERS = re.compile(r"\b(?:append_parameter_override|parameter_overrides)\s*\(")
SETS_PARAMETER = re.compile(r"\bset_parameters?(?:_atomically)?\s*(?=\()")
NOT_A_TEXT = re.compile(r"(?:rclcpp::)?Parameter\s*[({][^,]*,\s*(?:true|false|[-+]?[\d.]+)\s*[)}]")
NO_ARGUMENTS = re.compile(r"\binit\s*\(\s*(?:0\s*,|\w+\s*,\s*(?:nullptr|NULL)\b)")
KEEPS_ARGUMENT = re.compile(r"\b(?:string|ParameterValue|expand_topic_or_service_name|declare_\w*parameter\w*|find|count)\s*\([^()]*$")
UNPROVEN = "unknown", "", ""
OPTIONS = ("options",)  # what the component container gives to the constructor


@dataclass
class Place:
    """Where an expression is, with the arguments of the constructor around it."""
    file: CppFile
    position: int
    key: tuple | None  # the class
    bindings: dict[str, Tree] = field(default_factory=dict)


@dataclass
class NodeName:
    """The name and the namespace that the code gives to a node."""
    name: Tree
    namespace: Tree | None = None
    note: str | None = None  # why the name is not known
    has_own_arguments: bool = False  # the code decides which ROS arguments apply, so those of the launch file may not
    has_own_parameters: bool = False  # the same for the parameter values
    drops_options: bool = False  # what the launch gives to a component does not reach the node


def no_name(note: str, place: object) -> NodeName:
    return NodeName(("unknown", "?", str(place)), note=note, drops_options=True)


def split_joined(text: str, code: str) -> list[str]:
    """Split an expression at each `+` outside of brackets."""
    parts, depth, start = [], 0, 0
    for i, char in enumerate(code):
        depth += (char in "([{") - (char in ")]}")
        if char == "+" and not depth:
            parts.append(text[start:i])
            start = i + 1
    return [*parts, text[start:]]


def hide_texts(text: str) -> str:
    return re.sub(r'"(?:\\.|[^"\\])*"', lambda m: " " * len(m.group()), text)


class CppNames:
    def __init__(self, files: list[CppFile], graph: ClassGraph, qos: CppQos, root: Path) -> None:
        self.graph, self.qos, self.root = graph, qos, root
        self.constants = CppConstants(files)
        self.nodes = graph.nodes(CPP_NODE_BASES)
        self.regions: dict[tuple, list[tuple[CppFile, int, int]]] = {}
        for file in files:
            for _, start, end, name in file.classes:
                self.regions.setdefault(graph.key(file, name), []).append((file, start, end))
        # A variable that is being followed has no value yet, so a circle ends.
        self.followed: dict[tuple, Tree | None] = {}

    def related(self, key: tuple) -> list[tuple[CppFile, int, int]]:
        """Return the code of a class, and of the classes that share its members."""
        return [region for other, regions in self.regions.items()
                if self.graph.descends(other, key) or self.graph.descends(key, other) for region in regions]

    def topic(self, endpoint: Endpoint) -> Tree:
        file, position = endpoint.file, endpoint.position
        cls = file.at(file.classes, position)
        return self.tree(endpoint.expression, Place(file, position, self.graph.key(file, cls) if cls else None))

    def tree(self, written: str, place: Place) -> Tree:
        """Return the text that an expression gives, with node parameters and the node name left open."""
        written = written.strip()
        unknown = "unknown", written, str(place.file.path)
        if any(value == OPTIONS and re.search(rf"\b{name}\b", written) for name, value in place.bindings.items()):
            return OPTIONS
        parts = split_joined(written, hide_texts(written))
        if len(parts) > 1:
            return ("join", *(self.tree(part, place) for part in parts))
        if (value := self.constants.value(place.file, written)) is not None:
            return literal(value)
        if NODE_NAME.fullmatch(written):
            return ("node name",)
        written = re.sub(r"^this\s*->\s*|\s*\.\s*c_str\(\)$", "", written)
        for pattern in (WRAPPED, EXPANDED):
            if match := pattern.match(written):
                inside = arguments(hide_texts(written), written, match.end())
                whole = inside and inside[1] == len(written) - 1
                return self.tree(inside[0][0], place) if whole and inside[0] and (pattern is EXPANDED or len(inside[0]) == 1) else unknown
        if match := PARAMETER_CALL.match(written):
            return self.read_parameter(written, match, place) or unknown
        if not re.fullmatch(r"[A-Za-z_]\w*", written):
            return unknown
        if written in place.bindings:
            return place.bindings[written]
        return self.variable(written, place) or unknown

    def read_parameter(self, written: str, match: re.Match, place: Place) -> Tree | None:
        end = match.end()
        if written[end] == "<":
            template = arguments(hide_texts(written), written, end)
            end = template[1] + 1 if template else end
        given = arguments(hide_texts(written), written, end) if written[end:end + 1] == "(" else None
        if not given or not given[0] or not PARAMETER_TEXT.fullmatch(written, given[1] + 1) or not self.is_own(match.group(1), place):
            return None
        return self.parameter(given[0][0], place)

    def parameter(self, name: str, place: Place, own: Tree | None = None) -> Tree | None:
        """Return the value of a node parameter; `own` is the value when it has no default."""
        known = self.tree(name, place)
        found = self.default(known[1], place) if known[0] == "text" and not self.is_set(known[1], place) else None
        return found and ("parameter", known[1], found[0] or own, found[1])

    def areas(self, place: Place) -> list[tuple[CppFile, int, int]]:
        return self.related(place.key) if place.key else [(place.file, *self.function(place))]

    def is_own(self, receiver: str, place: Place) -> bool:
        """Tell whether `receiver->` is the node whose code is read."""
        name = re.sub(r"\s|^this->|(?:->|\.)$", "", receiver)
        if name in SELF:
            return True
        if place.key not in self.nodes:
            return len(place.file.created) <= 1
        return any(re.search(rf"\b{re.escape(name)}\s*[=({{]\s*(?:this\s*->\s*)?(?:this\b|shared_from_this\s*\(\s*\))", file.code[start:end])
                   for file, start, end in self.areas(place))

    def is_set(self, name: str, place: Place) -> bool:
        """Tell whether the code can set a parameter to another value than the launch."""
        for file, start, end in self.areas(place):
            for match in SETS_PARAMETER.finditer(file.code, start, end):
                given = arguments(file.code, file.source, match.end())
                text = ", ".join(given[0]) if given else ""
                if not NOT_A_TEXT.fullmatch(text) and ('"' not in text or f'"{name}"' in text):
                    return True
        return False

    def default(self, name: str, place: Place) -> tuple[Tree | None, dict[str, object] | None] | None:
        """Return the default that the code declares for a parameter, with its location; None when a launch value may not reach it."""
        found, areas = [], self.areas(place)
        is_declared = any("automatically_declare_parameters_from_overrides" in file.code for file, _, _ in areas)
        for file, start, end in areas:
            for match in re.finditer(rf'"{re.escape(name)}"\s*[,)]', file.source[start:end]):
                at = start + match.start()
                before = file.code[max(start, at - 200):at]
                call = re.search(r"(\w*parameter\w*)\s*(?:<[^;(]*>)?\s*\(\s*(?:[\w>()-]+\s*,\s*)?$", before)
                if not call or re.match(r"(?:get|set|has|undeclare)_", call.group(1)) \
                        or not self.is_own(re.search(RECEIVER + "$", before[:call.start(1)]).group(1), place):
                    continue
                is_declared = True
                opening = max(start, at - 200) + before.index("(", call.end(1))
                given = arguments(file.code, file.source, opening)
                names = [item for item in given[0] if item.startswith('"')] if given else []
                value = argument(given[0], given[0].index(names[0]) + 1) if names else None
                if call.group(1) == "declare_parameter" and given and argument(given[0], 3) not in {None, "false"}:
                    return None
                # A helper can take more arguments, so only a declaration of ROS or a parameter value shows the default.
                if value and (call.group(1) == "declare_parameter" or re.match(r"(?:rclcpp::)?ParameterValue\b", value)):
                    found.append((self.tree(value, Place(file, at, place.key)), evidence(file.path, self.root, find_line(file.source, at))))
        if not found:
            return (None, None) if is_declared else None
        same = all(tree == found[0][0] for tree, _ in found)
        return (found[0][0] if same else ("unknown", "more than one default", str(place.file.path))), found[0][1]

    def function(self, place: Place) -> tuple[int, int]:
        return min(((start, end) for _, start, end, _ in place.file.functions if start <= place.position < end),
                   default=(0, len(place.file.code)), key=lambda item: item[1] - item[0])

    def variable(self, name: str, place: Place) -> Tree | None:
        """Follow a local variable or a member to the only value that it can have."""
        key = place.file.path, place.position, name
        if key not in self.followed:
            self.followed[key] = None
            self.followed[key] = self.local(name, place)
        return self.followed[key]

    def local(self, name: str, place: Place) -> Tree | None:
        file, position = place.file, place.position
        start, end = self.function(place)
        inside = [item for item in file.functions if item[1] == start and item[2] == end]
        if inside and name in inside[0][3].parameters:
            return None
        if values := self.values(name, file, start, end, place, True):
            before = [item for item in values if item[0] < position]
            last = max((i for i, item in enumerate(before) if item[2]), default=None)
            # In a loop, a later statement can set the variable for the next round.
            repeats = any(first + len(header) < position < end and self.qos.is_loop(file.code, first + len(header))
                          for header, first, end, _ in file.blocks)
            if last is None or repeats and len(before) != len(values):
                return None
            return self.only([item[1:] for item in before[last:]])
        if place.key and (place.key, name) not in self.followed:
            self.followed[place.key, name] = None
            self.followed[place.key, name] = self.member(name, place)
        return self.followed.get((place.key, name))

    def member(self, name: str, place: Place) -> Tree | None:
        found = []
        for other, first, end in self.related(place.key):
            for at, value, always in self.values(name, other, first, end, Place(other, first, place.key), False):
                is_initial = other.at(other.functions, at) is None or bool(other.header_before(at))
                found.append((None if is_initial else (other.path, *self.function(Place(other, at, None))), value, always))
        found.sort(key=lambda item: item[0] is not None)
        # Only an initial value, or one in the same function, is certain to be older than the next one.
        if len(found) == 2 and found[0][0] not in {None, found[1][0]}:
            found = [(function, value, False) for function, value, _ in found]
        return self.only([item[1:] for item in found])

    def only(self, values: list[tuple[Tree, bool]]) -> Tree | None:
        """Return the value of all (value, is certain to run), when they agree. A parameter that is not set keeps the value before it."""
        trees = [value for value, _ in values]
        if len(trees) == 2 and trees[1][0] == "parameter" and values[1][1]:
            if trees[1][2]:
                return trees[1]
            if trees[0][0] == "text":
                return (*trees[1][:2], trees[0], trees[1][3])
        return trees[0] if trees and all(tree == trees[0] for tree in trees) else None

    def values(self, name: str, file: CppFile, start: int, end: int, place: Place, is_local: bool) -> list[tuple[int, Tree, bool]]:
        """Return (offset, value, is certain to run) for each place that can set a variable. An unknown change gives an unknown value."""
        found, declared = [], False
        for match in re.finditer(rf"(?<![\w.:])(?<!->){name}\b|(?<=\bthis->){name}\b", file.code[start:end]):
            at, after = start + match.start(), start + match.end()
            here = Place(file, at, place.key, place.bindings)
            owner = file.at(file.functions, at)
            prefix = re.split(r"[;{}]", file.code[start:at])[-1]
            is_direct = self.is_direct(file, start if is_local else self.function(here)[0], at)
            always = not re.search(r"\b(?:if|else|for|while|do|case|default)\b|\?|&&|\|\|", prefix) and is_direct
            rest = file.code[after:end]
            is_declared = bool(re.search(r"(?:\bstring|\bauto|\bchar|string_view)\s*(?:const\s*)?[&*]?\s*$", prefix)) and not re.search(r"\($|,\s*$", prefix)
            if not is_local and owner and name in owner.parameters or not is_local and self.is_shadowed(name, file, at):
                continue
            declared = declared or is_declared
            if re.match(r"\s*=(?!=)", rest):
                value = self.tree(self.qos.value(file, after + rest.index("=") + 1), here)
                found.append((at, value, always))
            elif is_declared and re.match(r"\s*[({]", rest) or not is_local and re.search(r"[:,]\s*$", prefix) \
                    and re.match(r"\s*[({]", rest) and file.header_before(at):
                given = arguments(file.code, file.source, after + re.match(r"\s*", rest).end())
                value = self.tree(given[0][0], here) if given and len(given[0]) == 1 else UNPROVEN if given and given[0] else literal("")
                found.append((at, value, always))
            elif is_declared:
                if re.match(r"\s*[;,]", rest) and is_local:
                    found.append((at, literal(""), always))
            elif CHANGES.match(rest) or re.search(r"&\s*$", prefix) and not re.search(r"&&\s*$", prefix) \
                    or re.search(r"(?<!&)&\s*\w+\s*[=({]\s*$", file.code[start:at]) and not re.search(r"\bconst\b", prefix):
                found.append((at, UNPROVEN, False))
            elif call := re.search(RECEIVER + r"\bget_parameter(_or)?\s*(?:<[^<>]*>)?\s*\(\s*$", self.before_argument(file, start, at)):
                opening = self.opening(file, start, at)
                given = arguments(file.code, file.source, opening) if opening is not None else None
                own = self.tree(given[0][2], here) if given and call.group(2) and len(given[0]) > 2 else None
                value = self.parameter(given[0][0], here, own) if given and given[0][0] != name and self.is_own(call.group(1), here) else None
                before = prefix[:prefix.rindex("get_parameter")]
                # The condition of an `if` runs also when its branch does not.
                runs = always or is_direct and re.fullmatch(r"\s*if\s*\([^&|?]*", before) and open_brackets(before) > 0
                found.append((at, value or UNPROVEN, bool(runs)))
            elif self.qos.can_change(file, at, after) and not KEEPS_ARGUMENT.search(prefix):
                found.append((at, UNPROVEN, False))
        return found if declared or not is_local else []

    def is_shadowed(self, name: str, file: CppFile, at: int) -> bool:
        """Tell whether a local variable hides the member with this name."""
        start, end = self.function(Place(file, at, None))
        if not start and end == len(file.code):
            return False
        return bool(re.search(rf"(?:\bstring|\bauto|\bchar)\s*[&*]?\s*(?<!\w){name}\s*[=;({{]", file.code[start:at + len(name) + 3]))

    def is_direct(self, file: CppFile, start: int, at: int) -> bool:
        """Tell whether code is in the outermost block of its function."""
        body = file.scope(at)[0]
        functions = [(first + len(header), end) for header, first, end, _ in file.blocks if first == start]
        return not functions or body in functions or body is None or body[0] < functions[0][0]

    def opening(self, file: CppFile, start: int, at: int) -> int | None:
        """Return the offset of the bracket around the argument at `at`."""
        depth = 0
        for i in range(at - 1, start - 1, -1):
            depth += (file.code[i] in ")]}") - (file.code[i] in "([{")
            if depth < 0:
                return i
        return None

    def before_argument(self, file: CppFile, start: int, at: int) -> str:
        opening = self.opening(file, start, at)
        return "" if opening is None else file.code[max(start, opening - 120):opening + 1]

    def node_name(self, key: tuple, given: list[Tree] | None, level: int = 0) -> NodeName:
        """Return the name that the constructors of a class give to the node. `given` holds the arguments when they are known."""
        found = []
        for file, start, end in self.regions.get(key, []):
            for header, first, last, _ in file.blocks:
                function = next((item[3] for item in file.functions if item[1:3] == (first, last)), None)
                if not (start <= first and last <= end and function and function.name == key[1] and f"~{key[1]}" not in header):
                    continue
                total = 1 if given is None else len(given)
                defaults = {**self.declared_defaults(key, function.parameters), **function.defaults}
                needed = [name for name in function.parameters if name not in defaults]
                if not len(needed) <= total <= len(function.parameters):
                    continue
                here = Place(file, first + len(header), key)
                bindings = {name: self.tree(text, here) for name, text in defaults.items()}
                bindings.update({name: OPTIONS if given is None else tree
                                 for name, tree in zip(function.parameters, [UNPROVEN] if given is None else given)})
                found.append(self.base_name(key, header, file, first, bindings, level))
        if not found:
            return no_name("the constructor of this node is not read", key[0])
        return found[0] if all(item == found[0] for item in found) else no_name("the constructors of this node give different names", key[0])

    def declared_defaults(self, key: tuple, parameters: list[str]) -> dict[str, str]:
        """Return the default arguments in the declaration of a constructor, which can be in another file."""
        for file, start, end in self.regions.get(key, []):
            for match in re.finditer(rf"\b{key[1]}\s*(?=\()", file.code[start:end]):
                given = arguments(file.code, file.source, start + match.end())
                if given and len(given[0]) == len(parameters) and any("=" in item for item in given[0]):
                    return {name: item.split("=", 1)[1].strip() for name, item in zip(parameters, given[0]) if "=" in item}
        return {}

    def base_name(self, key: tuple, header: str, file: CppFile, start: int, bindings: dict[str, Tree], level: int) -> NodeName:
        """Read the call of the base constructor in the header of a constructor."""
        here = Place(file, start + len(header), key, bindings)
        bases = {base for item, first, _, _ in self.declarations(key) if (match := CPP_CLASS.search(item.rstrip()))
                 for base in cpp_bases(match.group(2) or "")}
        own = re.search(rf"\b{key[1]}\s*(?=\()", header)
        parameters = own and arguments(file.code, file.source, start + own.end())
        for match in re.compile(r"(?:(?<!:):(?!:)|,)\s*((?:\w+::)*(\w+))\s*(?:<[^<>]*>)?\s*(?=[({])").finditer(header, parameters[1] - start if parameters else 0):
            called = next((base for base in sorted(bases) if base.split("::")[-1] == match.group(2)), None)
            if not called and match.group(2) != key[1]:
                continue
            given = arguments(file.code, file.source, start + match.end())
            if not given or level > 8:
                break
            trees = [self.tree(item, here) for item in given[0]]
            parent = key if not called else next((item for item in self.graph.parents(key) if item[1] == match.group(2)), None)
            if parent:
                found = self.node_name(parent, trees, level + 1)
            elif called in CPP_NODE_BASES and trees:
                found = NodeName(trees[0], self.namespace(given[0], here), drops_options=OPTIONS not in trees)
            else:
                break
            return self.with_options(found, file, given[0])
        return no_name("the call of the ROS node constructor is not read", file.path)

    def namespace(self, given: list[str], place: Place) -> Tree | None:
        """Return the second argument of a ROS node constructor, unless it holds the options of the node."""
        second = argument(given, 1)
        tree = self.tree(second, place) if second else None
        if tree is None or tree == OPTIONS or "NodeOptions" in second:
            return None
        names = "|".join(re.findall(r"[A-Za-z_]\w*", hide_texts(second)))
        declared = re.compile(rf"\bNodeOptions\b[\s&*>]*(?:const\s*)?&?\s*(?:{names})\b|\bauto\b[\s&]*(?:{names})\s*=[^;]*\bNodeOptions\b")
        files = [place.file, *place.file.included.values()]
        return None if names and any(declared.search(file.code) for file in files) else tree

    def with_options(self, found: NodeName, file: CppFile, given: list[str]) -> NodeName:
        """Add what the node options in the arguments of a constructor change."""
        # The options can be in a variable that the code around the call fills.
        text = ", ".join(given) + (file.code if any(re.fullmatch(r"\w+|(?:std::)?move\(.*\)", item) for item in given) else "")
        return replace(found, has_own_arguments=found.has_own_arguments or bool(OWN_ARGUMENTS.search(text)),
                       has_own_parameters=found.has_own_parameters or bool(OWN_PARAMETERS.search(text)))

    def methods(self, key: tuple) -> set[str]:
        """Return the functions of a class that replace those of its base class."""
        return {function.name for file, start, end in self.regions.get(key, []) for _, first, last, function in file.functions
                if start <= first and last <= end and not re.search(rf"\w::{function.name}\s*\(", file.code[file.code.index("{", first):last])}

    def declarations(self, key: tuple) -> list[tuple[str, int, int, bool]]:
        return [block for file, start, end in self.regions.get(key, []) for block in file.blocks if block[1:3] == (start, end)]

    def created(self, file: CppFile, position: int, name: str) -> NodeName:
        """Return the name of a node that is created without a class."""
        start = file.source.find(f'"{name}"', position)
        opening = self.opening(file, 0, start) if start >= 0 else None
        given = arguments(file.code, file.source, opening) if opening is not None else None
        found = NodeName(literal(name), self.namespace(given[0], Place(file, position, None)) if given else None)
        return self.with_options(found, file, given[0]) if given else found
